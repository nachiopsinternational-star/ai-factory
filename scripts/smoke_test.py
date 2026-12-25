"""Smoke tests for the factory. Never prints secret values.

Offline (default, safe anywhere):
  python scripts/smoke_test.py
Online relay checks (wakes the relay once, cold start may take ~60s):
  python scripts/smoke_test.py --relay https://YOUR-RELAY.onrender.com --secret-env RELAY_SECRET
Add --fallback-key-env AGENT_FALLBACK_KEY to verify /v1 auth, model scope and
relay-route isolation (requires the relay release that includes relay/fallback.py).
Send one real Web Push through the relay (only with --send-push):
  python scripts/smoke_test.py --relay https://YOUR-RELAY.onrender.com --secret-env RELAY_SECRET --send-push
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orchestrator import router as llm_router  # noqa: E402
from orchestrator import schedule as sched  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    RESULTS.append((ok, label))
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f" -- {detail}" if detail and not ok else ""))


def offline_checks() -> None:
    # 1. Schedule gate: key boundaries (IST)
    schedule = sched.load_schedule()
    cases = [
        ("2026-12-21 07:30", "task", False, "weekday morning check does not allow task"),
        ("2026-12-21 07:30", "check", True, "weekday morning check allows check"),
        ("2026-12-21 11:00", "check", False, "school block denies"),
        ("2026-12-21 15:10", "task", True, "daily Codespace window allows task"),
        ("2026-12-21 15:45", "task", False, "after Codespace window denied"),
        ("2026-12-21 16:30", "check", False, "hobby block denies"),
        ("2026-12-21 23:00", "check", False, "night block denies"),
        ("2026-12-26 12:00", "check", True, "weekend daytime poll allows check"),
        ("2026-12-26 12:00", "task", False, "weekend daytime poll denies task"),
        ("2026-12-26 02:00", "check", False, "weekend night block denies"),
    ]
    for at, action, expected, label in cases:
        d = sched.evaluate(schedule, sched._parse_at(at, __import__("zoneinfo").ZoneInfo("Asia/Kolkata")), action)
        check(d.allowed == expected, f"schedule: {label}", d.reason)

    # 2. Reply grace window
    tz = __import__("zoneinfo").ZoneInfo("Asia/Kolkata")
    grace = sched.evaluate(
        schedule, sched._parse_at("2026-12-21 18:00", tz), "reply", last_sent_at="2026-12-21 17:50"
    )
    check(grace.allowed and grace.mode == "reply_window", "schedule: post-send reply grace allows reply")
    expired = sched.evaluate(
        schedule, sched._parse_at("2026-12-21 18:30", tz), "reply", last_sent_at="2026-12-21 17:50"
    )
    check(not expired.allowed, "schedule: reply grace expires")
    quiet = sched.evaluate(
        schedule, sched._parse_at("2026-12-21 23:05", tz), "reply", last_sent_at="2026-12-21 23:00"
    )
    check(not quiet.allowed, "schedule: quiet block beats reply grace")

    # 3. Router config: no hardcoded keys, roles present, sticky routing set
    import yaml

    cfg = yaml.safe_load((ROOT / "litellm" / "config.yaml").read_text(encoding="utf-8"))
    literal_keys = [
        m.get("model_info", {}).get("id")
        for m in cfg.get("model_list", [])
        if not str(m.get("litellm_params", {}).get("api_key", "")).startswith("os.environ/")
    ]
    check(not literal_keys, "litellm: every api_key comes from os.environ/", str(literal_keys))
    roles = {m["model_name"] for m in cfg.get("model_list", [])}
    check({"architect", "worker", "reviewer"} <= roles, "litellm: architect/worker/reviewer groups exist")
    rs = cfg.get("router_settings", {})
    check("session_affinity" in rs.get("optional_pre_call_checks", []), "litellm: session affinity enabled")
    check(bool(rs.get("fallbacks")), "litellm: fallbacks configured")
    plan = llm_router.plan()
    check(isinstance(plan["roles"], dict), "router: plan() reads the config")

    # 3b. External agent fallback gateway (OpenAI-compatible /v1 on relay)
    from relay import fallback as fallback_gateway
    from scripts import prepare_providers as prepare_mod

    fallback_src = (ROOT / "relay" / "fallback.py").read_text(encoding="utf-8")
    app_src = (ROOT / "relay" / "app.py").read_text(encoding="utf-8")
    chain_envs = fallback_gateway.chain_env_order()
    agent_fallbacks = next((f["agent-fallback"] for f in rs.get("fallbacks", []) if "agent-fallback" in f), [])
    by_name = {m["model_name"]: m for m in cfg.get("model_list", [])}
    yaml_chain_envs = tuple(
        by_name[name]["litellm_params"]["api_key"].split("os.environ/", 1)[1]
        for name in ["agent-fallback"] + agent_fallbacks
        if name in by_name
    )
    check(
        "agent-fallback" in roles
        and len(yaml_chain_envs) == len(chain_envs) == len(prepare_mod.AGENT_FALLBACK_PRIORITY)
        and yaml_chain_envs == chain_envs == tuple(prepare_mod.AGENT_FALLBACK_PRIORITY)
        and chain_envs[0] == "GEMINI_API_KEY"
        and chain_envs[-1] == "POLLINATIONS_API_KEY",
        "fallback: agent-fallback chain mirrors relay and prepare_providers (quality high -> low)",
        f"{len(chain_envs)} entries",
    )
    check(
        'PUBLIC_MODEL = "agent-fallback"' in fallback_src
        and 'AGENT_FALLBACK_KEY' in fallback_src
        and 'AGENT_FALLBACK_KEY' in app_src
        and '@app.get("/v1/models")' in app_src
        and '@app.post("/v1/chat/completions")' in app_src
        and 'fallback_key()' in app_src,
        "relay: OpenAI-compatible /v1 endpoints gated by dedicated AGENT_FALLBACK_KEY",
    )

    # 4. Tools registry
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "validate.py"), "--run-tests"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    check(proc.returncode == 0, "tools: registry valid and tests pass", (proc.stdout + proc.stderr)[-300:])

    # 4b. Checkpoint, graceful stop, handoff classification, rolling compaction
    import tempfile

    from orchestrator import checkpoint as ckpt
    from orchestrator import compact, handoff, run_task

    with tempfile.TemporaryDirectory() as tmp:
        cp = ckpt.Checkpoint(task_id="t-test0001", command="TASK: smoke", remaining_steps=["step one"])
        ckpt.save_checkpoint(cp, Path(tmp) / "checkpoint.json")
        loaded = ckpt.load_checkpoint(Path(tmp) / "checkpoint.json")
        check(
            loaded.task_id == "t-test0001" and len(loaded.litellm_session_id) >= 8,
            "checkpoint: save/load roundtrip",
        )
        bad = loaded.to_dict()
        bad.pop("litellm_session_id")
        try:
            ckpt.validate_checkpoint(bad)
            ok = False
        except ValueError:
            ok = True
        check(ok, "checkpoint: validate rejects a missing required field")

        loaded.summary = "x" * 5000
        loaded.notes = ["note " * 400]
        saved_keys = {
            k: os.environ.pop(k)
            for k in ("GROQ_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY")
            if k in os.environ
        }
        try:
            method = compact.compact_checkpoint(loaded, force=True)
        finally:
            os.environ.update(saved_keys)
        check(
            method in ("mechanical", "llm")
            and loaded.notes == []
            and loaded.compaction_count == 1
            and len(loaded.summary) <= compact.SUMMARY_CHAR_LIMIT,
            "compaction: rolling summary shrinks and clears notes",
            str(method),
        )

        guard = handoff.GracefulStop(soft_limit_seconds=0)
        try:
            guard.check()
            ok = False
        except handoff.HandoffRequired as stop:
            ok = stop.reason == "soft_deadline"
        check(ok, "graceful stop: soft deadline raises HandoffRequired")
        guard2 = handoff.GracefulStop()
        guard2.signal_reason = "signal_sigterm"
        try:
            guard2.check()
            ok = False
        except handoff.HandoffRequired as stop:
            ok = stop.reason == "signal_sigterm"
        check(ok, "graceful stop: SIGTERM flag raises HandoffRequired")

        class Fake429(Exception):
            status_code = 429

        class FakeTimeout(Exception):
            pass

        check(run_task.handoff_reason(Fake429("slow down")) == "rate_limit_or_quota", "handoff: 429 maps to rate_limit_or_quota")
        check(
            run_task.handoff_reason(FakeTimeout("request timed out")) == "provider_unavailable",
            "handoff: timeout maps to provider_unavailable",
        )
        check(run_task.handoff_reason(ValueError("bad prompt")) is None, "handoff: unknown error is not a handoff")

        rc = handoff.main(["init", "--command", "TASK: smoke", "--out", str(Path(tmp) / "init.json")])
        check(
            rc == 0 and ckpt.load_checkpoint(Path(tmp) / "init.json").command == "TASK: smoke",
            "handoff: init creates a checkpoint",
        )

        fb = cfg.get("router_settings", {}).get("fallbacks", [])
        for role in ("architect", "worker", "reviewer"):
            chain = next((f[role] for f in fb if role in f), [])
            check(len(chain) >= 3, f"litellm: explicit provider fallback order for {role}", str(chain))

    # 4c. Provider bootstrap + secret sync redaction (subprocess, offline)
    sentinel = "SENTINEL_DO_NOT_PRINT_9f3a"
    provider_keys = list(prepare_mod.PROVIDER_KEYS) + [
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_BASE", "CLI_OAUTH_JSON",
        "LITELLM_PROXY_URL", "LITELLM_CONFIG", "AGENT_AUTH_DIR", "AGENT_FALLBACK_KEY",
    ]
    clean_env = {k: v for k, v in os.environ.items() if k not in provider_keys}
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(clean_env)
        env["GROQ_API_KEY"] = sentinel + "-groq"
        env["CLI_OAUTH_JSON"] = json.dumps({"token": sentinel})
        env["AGENT_AUTH_DIR"] = str(Path(tmp) / "agent-auth")
        out_cfg = Path(tmp) / "runtime_config.yaml"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "prepare_providers.py"), "--out", str(out_cfg), "--materialize-cli-auth"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
        )
        combined = proc.stdout + proc.stderr
        cfg_text = out_cfg.read_text(encoding="utf-8") if out_cfg.is_file() else ""
        parsed_cfg = yaml.safe_load(cfg_text) if cfg_text else {}
        models = parsed_cfg.get("model_list", []) if parsed_cfg else []
        model_names = {m.get("model_name") for m in models}
        check(
            proc.returncode == 0
            and len(models) == 4
            and {"architect", "worker", "reviewer", "agent-fallback"} == model_names,
            "providers: runtime config built from one configured key (3 roles + agent-fallback)",
            combined[-200:],
        )
        check(
            "os.environ/GROQ_API_KEY" in cfg_text
            and "session_affinity" in str(parsed_cfg.get("router_settings", {}).get("optional_pre_call_checks"))
            and bool(parsed_cfg.get("router_settings", {}).get("fallbacks")),
            "providers: runtime config is session-sticky with fallbacks",
        )
        check(sentinel not in cfg_text and sentinel not in combined, "providers: no secret value in config or output")
        auth_file = Path(tmp) / "agent-auth" / "cli_oauth.json"
        check(
            auth_file.is_file() and sentinel in auth_file.read_text(encoding="utf-8") and sentinel not in combined,
            "providers: CLI_OAUTH_JSON materialized to ephemeral dir, value not printed",
        )

        env_home = dict(env)
        env_home["HOME"] = str(Path(tmp) / "home")
        env_home["CLI_OAUTH_JSON"] = json.dumps(
            {"gemini_cli": {"access_token": sentinel}, "freebuff": {"auth.json": sentinel}}
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "prepare_providers.py"), "--out", str(out_cfg), "--materialize-cli-auth"],
            cwd=str(ROOT), env=env_home, capture_output=True, text=True,
        )
        combined_h = proc.stdout + proc.stderr
        gem_ok = (Path(tmp) / "home" / ".gemini" / "oauth_creds.json").is_file()
        fb_ok = (Path(tmp) / "home" / ".config" / "manicode" / "auth.json").is_file()
        check(
            proc.returncode == 0 and gem_ok and fb_ok and sentinel not in combined_h,
            "providers: CLI OAuth blob unpacked to gemini_cli + freebuff paths, values not printed",
            combined_h[-200:],
        )

        secrets_json = Path(tmp) / "secrets.json"
        secrets_json.write_text(
            json.dumps({"GROQ_API_KEY": sentinel, "CLI_OAUTH_JSON": "{}", "RELAY_SECRET": sentinel + "-relay"}),
            encoding="utf-8",
        )
        env2 = dict(clean_env)
        env2.pop("GH_PAT", None)
        env2["GITHUB_REPO"] = "example/repo"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sync_secrets.py"), "--dry-run", "--from-file", str(secrets_json)],
            env=env2, capture_output=True, text=True,
        )
        combined = proc.stdout + proc.stderr
        check(
            proc.returncode == 0 and "would upsert  GROQ_API_KEY" in combined and sentinel not in combined,
            "sync_secrets: dry-run lists names and never prints values",
            combined[-200:],
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sync_secrets.py"), "--checklist"],
            env=env2, capture_output=True, text=True,
        )
        check(proc.returncode == 0 and "rotation" in proc.stdout.lower(), "sync_secrets: rotation checklist prints")

    # 4d. Pipeline workflow: chat and project modes exist; chat has no continuation
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8"))
    wf_jobs = wf.get("jobs", {}) if isinstance(wf, dict) else {}
    chat_job = wf_jobs.get("chat", {})
    chat_text = json.dumps(chat_job)
    check(
        "chat" in wf_jobs and "mode" in wf_jobs.get("prepare", {}).get("outputs", {})
        and "orchestrator.chat" in chat_text
        and "pipeline_continue" not in chat_text
        and "repository_dispatch" not in chat_text,
        "workflow: chat mode is one job with no continuation dispatch",
    )
    check(
        all(j in wf_jobs for j in ("architect", "worker", "reviewer", "finalize"))
        and "mode == 'project'" in json.dumps(wf_jobs.get("architect", {})),
        "workflow: project mode keeps the checkpointed stage chain",
    )
    plan_job = wf_jobs.get("plan", {})
    plan_wf_text = json.dumps(plan_job)
    check(
        "plan" in wf_jobs
        and "orchestrator.plan" in plan_wf_text
        and "pipeline_continue" not in plan_wf_text
        and "repository_dispatch" not in plan_wf_text,
        "workflow: plan mode is one job with no continuation dispatch",
    )

    # 4e. Plan chat helpers + subagents + relay/PWA plan wiring (offline)
    from orchestrator import plan as plan_mod

    prior_plan = "## Goal\nMake a timer app"
    raw = (
        "Great, I added voice notes.\n<!-- PLAN:START -->\n## Goal\nMake a timer app\n## Features\n- voice notes\n<!-- PLAN:END -->"
    )
    reply_text, new_plan = plan_mod.split_response(raw, prior_plan, "fallback")
    doc_md = plan_mod.render_doc("plan-smoke01", 2, "2026-12-22T00:00:00+00:00", "Make a timer app", new_plan, "### User\nhi")
    parsed = plan_mod.parse_doc(doc_md)
    check(
        "voice notes" in reply_text
        and "voice notes" in new_plan
        and parsed["rev"] == 2
        and parsed["goal"] == "Make a timer app"
        and "<!-- PLAN:START -->" in doc_md,
        "plan: response split, doc render/parse roundtrip",
        f"{reply_text!r} {parsed}",
    )
    fallback_reply, fallback_plan = plan_mod.split_response("plain reply only", prior_plan, "fallback")
    check(
        fallback_reply == "plain reply only" and fallback_plan == prior_plan,
        "plan: response without markers keeps prior plan",
    )

    sub_records, sub_steps = run_task.parse_subagents(
        {
            "subagents": [
                {"name": "Frontend UI", "task": "build form", "steps": ["make html", "wire buttons"]},
                {"name": "frontend ui", "task": "dup", "steps": ["x"]},
                {"name": "bad", "task": "", "steps": ["x"]},
            ]
        }
    )
    check(
        "subagents" in run_task.ARCHITECT_SYSTEM
        and len(sub_records) == 1
        and sub_records[0]["name"] == "frontendui"
        and sub_records[0]["total"] == 2
        and sub_steps == ["[subagent:frontendui] make html", "[subagent:frontendui] wire buttons"]
        and run_task.split_agent_step(sub_steps[0]) == ("frontendui", "make html"),
        "subagents: architect schema, parse, dedupe, queue prefix",
        f"{sub_records} {sub_steps}",
    )
    ckpt_data = ckpt.Checkpoint(task_id="t-sub00001", command="TASK: smoke", subagents=sub_records).to_dict()
    try:
        ckpt.validate_checkpoint(ckpt_data)
        sub_ok = True
    except ValueError:
        sub_ok = False
    check(sub_ok and ckpt.Checkpoint.from_dict(ckpt_data).subagents[0]["name"] == "frontendui", "checkpoint: subagents roundtrip and validate")

    relay_src = (ROOT / "relay" / "app.py").read_text(encoding="utf-8")
    check(
        'ALLOWED_MODES = frozenset({"project", "chat", "plan"})' in relay_src
        and "plan_id" in relay_src
        and "plans/index.json" in relay_src
        and 'PLANS_BRANCH = "factory-plans"' in relay_src,
        "relay: plan mode, plan_id validation and plans index support",
    )
    plan_src = (ROOT / "orchestrator" / "plan.py").read_text(encoding="utf-8")
    check(
        'PLANS_BRANCH = "factory-plans"' in plan_src
        and "plans/index.json" in plan_src
        and "_ensure_branch" in plan_src,
        "plan: saves to factory-plans branch, not protected main",
    )
    pwa_html = (ROOT / "pwa" / "index.html").read_text(encoding="utf-8")
    pwa_js = (ROOT / "pwa" / "app.js").read_text(encoding="utf-8")
    sw_src = (ROOT / "pwa" / "sw.js").read_text(encoding="utf-8")
    check(
        'id="tabPlan"' in pwa_html
        and "SpeechRecognition" in pwa_js
        and "speechSynthesis" in pwa_js
        and "exportPlan" in pwa_js
        and "let css = [" in pwa_js
        and "openPrintableTab" in pwa_js
        and 'id="deleteChat"' in pwa_html
        and '"/thread/"' in pwa_js
        and "def delete_thread" in relay_src,
        "pwa: plan tab, plan export, chat deletion, speech-to-text and text-to-speech",
    )
    check(
        'id="shortcutsBackdrop"' in pwa_html
        and 'data-theme-choice="system"' in pwa_html
        and 'class="chat-stage"' in pwa_html
        and "function openShortcuts" in pwa_js
        and "updateChatJump" in pwa_js
        and "./pages.css?v=1" in (ROOT / "pwa" / "monitor.html").read_text(encoding="utf-8")
        and "./pages.css?v=1" in (ROOT / "pwa" / "viewer.html").read_text(encoding="utf-8")
        and 'id="title"' in (ROOT / "pwa" / "monitor.html").read_text(encoding="utf-8")
        and '"./pages.css"' in sw_src
        and "nach-ai-shell-v27" in sw_src,
        "pwa: theme preferences, shortcuts, chat jump, secondary pages and shell cache",
    )

    # 5. Secret scan
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "secret_scan.py")], capture_output=True, text=True)
    check(proc.returncode == 0, "repo: secret scan clean", (proc.stdout + proc.stderr)[-300:])

    # 6. Env presence (names only)
    groups = {
        "relay (Render)": ["PWA_ORIGIN", "GITHUB_REPO", "GITHUB_TOKEN", "RELAY_SECRET", "VAPID_PRIVATE_KEY"],
        "relay fallback gateway (Render, optional)": ["AGENT_FALLBACK_KEY"],
        "at least one provider": ["GROQ_API_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "ZAI_API_KEY", "CLOUDFLARE_API_KEY"],
    }
    for group, names in groups.items():
        if group.startswith("at least one"):
            present = [n for n in names if os.environ.get(n)]
            print(f"INFO  env {group}: {len(present)}/{len(names)} set")
        else:
            missing = [n for n in names if not os.environ.get(n)]
            print(f"INFO  env {group}: {len(names) - len(missing)}/{len(names)} set" + (f" (missing: {', '.join(missing)})" if missing else ""))


def _request(method: str, url: str, headers: dict, body=None, timeout=90):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def online_checks(relay: str, secret: str, send_push: bool, fallback_key: str = "") -> None:
    relay = relay.rstrip("/")
    status, body = _request("GET", f"{relay}/health", {})
    check(status == 200 and '"ok"' in body, "relay: GET /health", f"HTTP {status}")

    if fallback_key:
        status, _ = _request("GET", f"{relay}/v1/models", {})
        check(status == 401, "relay: GET /v1/models without key returns 401", f"HTTP {status}")
        status, _ = _request("GET", f"{relay}/v1/models", {"Authorization": f"Bearer {secret}"})
        check(status == 401, "relay: RELAY_SECRET cannot call /v1/models", f"HTTP {status}")
        status, body = _request("GET", f"{relay}/v1/models", {"Authorization": f"Bearer {fallback_key}"})
        ok = (
            status == 200
            and '"agent-fallback"' in body
            and fallback_key not in body
            and secret not in body
        )
        check(ok, "relay: AGENT_FALLBACK_KEY lists only the agent-fallback model", f"HTTP {status}")
        status, _ = _request("GET", f"{relay}/v1/models/gpt-4o", {"Authorization": f"Bearer {fallback_key}"})
        check(status == 404, "relay: /v1/models rejects models other than agent-fallback", f"HTTP {status}")
        status, _ = _request("GET", f"{relay}/status", {"Authorization": f"Bearer {fallback_key}"})
        check(status == 401, "relay: AGENT_FALLBACK_KEY cannot call relay /status", f"HTTP {status}")
        status, _ = _request("POST", f"{relay}/v1/embeddings", {"Authorization": f"Bearer {fallback_key}"}, {})
        check(status == 404, "relay: fallback key is limited to models + chat completions", f"HTTP {status}")

    status, _ = _request("POST", f"{relay}/command", {"Content-Type": "application/json"}, {"command": "TASK: smoke"})
    check(status == 401, "relay: POST /command without token returns 401", f"HTTP {status}")

    status, _ = _request(
        "POST",
        f"{relay}/command",
        {"Content-Type": "application/json", "Authorization": "Bearer wrong"},
        {"command": "TASK: smoke"},
    )
    check(status == 401, "relay: POST /command with wrong token returns 401", f"HTTP {status}")

    status, _ = _request(
        "POST",
        f"{relay}/notify",
        {"Content-Type": "application/json"},
        {"title": "x", "body": "y"},
    )
    check(status == 401, "relay: POST /notify without token returns 401", f"HTTP {status}")

    status, _ = _request("GET", f"{relay}/status", {})
    check(status == 401, "relay: GET /status without token returns 401", f"HTTP {status}")

    status, body = _request("GET", f"{relay}/status", {"Authorization": f"Bearer {secret}"})
    safe = isinstance(body, str) and not any(s in body for s in (secret, "ghp_", "github_pat_", "Bearer "))
    check(status == 200 and safe, "relay: GET /status returns read-only summary without tokens", f"HTTP {status}")

    status, _ = _request(
        "POST",
        f"{relay}/command",
        {"Content-Type": "application/json", "Authorization": f"Bearer {secret}"},
        {"mode": "deploy", "thread_id": "t-1", "message": "x", "client_msg_id": "c-12345678"},
    )
    check(status == 422, "relay: POST /command rejects modes outside the allowlist", f"HTTP {status}")

    if send_push:
        status, body = _request(
            "POST",
            f"{relay}/notify",
            {"Content-Type": "application/json", "Authorization": f"Bearer {secret}"},
            {"title": "Smoke test", "body": "Relay push path works.", "url": "./"},
        )
        ok = status == 200
        hint = "" if ok else f"HTTP {status} {body[:200]} (410/404 = expired subscription: re-run Enable Push and update PUSH_SUB_JSON)"
        check(ok, "relay: POST /notify sends a Web Push", hint)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", default=None, help="relay base URL; enables online checks")
    parser.add_argument("--secret-env", default="RELAY_SECRET", help="env var name that holds the relay secret")
    parser.add_argument("--fallback-key-env", default="", help="env var name that holds AGENT_FALLBACK_KEY for optional /v1 checks")
    parser.add_argument("--send-push", action="store_true")
    args = parser.parse_args(argv)

    offline_checks()
    if args.relay:
        secret = os.environ.get(args.secret_env, "").strip()
        if not secret:
            check(False, f"relay: {args.secret_env} is not set in this shell")
        else:
            fallback_key = ""
            if args.fallback_key_env:
                fallback_key = os.environ.get(args.fallback_key_env, "").strip()
                if not fallback_key:
                    check(False, f"relay: {args.fallback_key_env} is not set in this shell")
            online_checks(args.relay, secret, args.send_push, fallback_key)

    failed = [label for ok, label in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed.")
    if failed:
        print("Failed: " + "; ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
