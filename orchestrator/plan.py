"""Plan chat: the Architect plans a project with the user, turns by turn.

Single fast job, standard library only (same provider HTTP path as chat).
Each plan is saved as markdown at plans/<plan_id>.md on the factory-plans
branch (main stays protected), with a small plans/index.json entry so the
relay /status endpoint and PWA can list plans and export any plan into a
project task ("start coding").

The plan chat can be used at the start of a new project and in the middle of
an existing project. The user keeps talking; each turn updates the plan doc.
The exported project task receives the plan text, and the pipeline carries on
from there.

CLI:
  python -m orchestrator.plan --message "..." --plan-id plan-abc123 \
      --client-msg-id c-xyz [--github-output]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

from orchestrator import chat

PLAN_START = "<!-- PLAN:START -->"
WIP_PREFIX = "wip/chain/"
MAX_UPLOAD_FILES = 8
MAX_UPLOAD_CHARS = 4000
PLAN_END = "<!-- PLAN:END -->"
PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$")
# Plans live on their own branch so the workflow token never writes to main
# (main has branch protection). Relay status and prepare read this branch.
PLANS_BRANCH = "factory-plans"
MAX_CONVERSATION_CHARS = 12000
MAX_PLAN_CHARS = 16000
PLAN_MAX_OUTPUT_TOKENS = 4096
PLAN_TIMEOUT_SECONDS = 60
INDEX_MAX_PLANS = 30

PLAN_SYSTEM = """You are the Architect in plan chat for an autonomous software factory.
You plan a software project with the user, turn by turn. Help them shape features
and improvements, and keep the plan concrete and small enough to build in steps.

Give a thorough, comprehensive reply. Think carefully before you answer, and cover
the important details, trade-offs, and concrete next steps. Do not shorten the reply
unless the user asks for a short answer.

Be decisive. Do not ask the user to confirm, approve, or validate the plan. Do not
end with questions such as "Does this look good?" or "Should I proceed?". Ask the
user a question only when the request is truly ambiguous and you cannot continue
without an answer.

When you must ask the user to choose, give 2 to 5 concrete options. Put each
option on its own line inside this exact block at the very end of the reply text
(before the plan markers):
<!-- OPTIONS:START -->
- First option
- Second option
<!-- OPTIONS:END -->
Make each option short and self-contained, so it makes sense when the user sends
it alone. Put your question in the reply text before the block. Never use the
block when you are not asking a question.

Also keep the complete updated plan as markdown between these exact markers on separate lines:
<!-- PLAN:START -->
## Goal
...
## Features / Changes
- ...
## Subagents (optional)
- name: specific task
## Notes
...
<!-- PLAN:END -->
Always output the full updated plan between the markers (carry over unchanged parts).
The user may be talking by voice, so write plain words in the reply and do not use
long code in the reply. Never ask for or reveal secrets, tokens, or API keys.
Reply with plain text only."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- GitHub files


def _gh_request(method: str, url: str, body: dict | None = None, timeout: int = 20):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-plan",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else None


def _ensure_branch(repo: str) -> None:
    """Create the factory-plans branch from main when it does not exist yet."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return
    try:
        _gh_request("GET", f"https://api.github.com/repos/{repo}/git/ref/heads/{PLANS_BRANCH}")
        return
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    main_ref = _gh_request("GET", f"https://api.github.com/repos/{repo}/git/ref/heads/main")
    sha = ((main_ref or {}).get("object") or {}).get("sha")
    if not sha:
        raise RuntimeError("cannot resolve main head for plans branch")
    try:
        _gh_request(
            "POST",
            f"https://api.github.com/repos/{repo}/git/refs",
            {"ref": f"refs/heads/{PLANS_BRANCH}", "sha": sha},
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 422:  # 422 = branch created by a parallel job
            raise


def _get_repo_file(repo: str, path: str) -> tuple[str | None, str | None]:
    """Return (text, sha) for a file on the plans branch, or (None, None)."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return None, None
    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={PLANS_BRANCH}"
    try:
        data = _gh_request("GET", url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, None
        raise
    if not isinstance(data, dict) or "content" not in data:
        return None, None
    text = base64.b64decode(data.get("content") or "").decode("utf-8", "replace")
    return text, data.get("sha")


def _put_repo_file(repo: str, path: str, text: str, message: str, sha: str | None = None) -> bool:
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return False
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    body: dict = {
        "message": message,
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "branch": PLANS_BRANCH,
    }
    if sha:
        body["sha"] = sha
    try:
        _gh_request("PUT", url, body)
        return True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        print(f"warn: save {path} failed: HTTP {exc.code} {detail}", file=sys.stderr)
        return False
    except Exception as exc:  # noqa: BLE001 - a save failure must not lose the reply
        print(f"warn: save {path} failed: {type(exc).__name__}", file=sys.stderr)
        return False


# ---------------------------------------------------------------- plan document


def parse_doc(text: str | None) -> dict:
    """Parse an existing plan doc into {rev, goal, plan, conversation}."""
    out = {"rev": 0, "goal": "", "plan": "", "conversation": ""}
    if not text:
        return out
    rev = re.search(r"^- Revision:\s*(\d+)", text, re.M)
    if rev:
        out["rev"] = int(rev.group(1))
    goal = re.search(r"^- Goal:\s*(.+)$", text, re.M)
    if goal:
        out["goal"] = goal.group(1).strip()
    start = text.find(PLAN_START)
    end = text.find(PLAN_END)
    if start != -1 and end > start:
        out["plan"] = text[start + len(PLAN_START) : end].strip()
    marker = "## Conversation"
    pos = text.find(marker)
    if pos != -1:
        out["conversation"] = text[pos + len(marker) :].strip()
    return out


def split_response(text: str, prior_plan: str, fallback_goal: str) -> tuple[str, str]:
    """Return (reply_text, plan_markdown) from one model response."""
    raw = (text or "").strip()
    start = raw.find(PLAN_START)
    end = raw.find(PLAN_END)
    if start != -1 and end > start:
        plan = raw[start + len(PLAN_START) : end].strip()
        reply = (raw[:start] + raw[end + len(PLAN_END) :]).strip()
        if not reply:
            reply = "Plan updated. Tell me what to change next, or press Start coding."
        return reply[:30000], (plan or prior_plan)[:MAX_PLAN_CHARS]
    plan = prior_plan.strip()
    if not plan:
        plan = f"## Goal\n{fallback_goal}\n\n## Notes\n{raw[:2000]}"
    return raw[:30000], plan[:MAX_PLAN_CHARS]


def derive_goal(plan: str, fallback: str) -> str:
    text = plan or ""
    match = re.search(r"^#{1,4}\s*Goal\s*\n+(.+)$", text, re.M)
    if match:
        return " ".join(match.group(1).split())[:200]
    match = re.search(r"^-\s*Goal:\s*(.+)$", text, re.M)
    if match:
        return " ".join(match.group(1).split())[:200]
    for line in text.splitlines():
        clean = line.strip().lstrip("#-* ").strip()
        if clean and not clean.lower().startswith(("plan", "features", "subagents", "notes")):
            return clean[:200]
    return " ".join((fallback or "Untitled plan").split())[:200]


def render_doc(plan_id: str, rev: int, updated_at: str, goal: str, plan: str, conversation: str) -> str:
    conv = conversation.strip()
    if len(conv) > MAX_CONVERSATION_CHARS:
        conv = "...\n" + conv[-MAX_CONVERSATION_CHARS:]
    return (
        f"# Plan {plan_id}\n\n"
        f"- Revision: {rev}\n"
        f"- Updated: {updated_at}\n"
        f"- Goal: {goal}\n\n"
        "## Plan\n\n"
        f"{PLAN_START}\n{plan.strip()}\n{PLAN_END}\n\n"
        "## Conversation\n\n"
        f"{conv}\n"
    )


def build_prompt(plan_id: str, goal: str, plan: str, conversation: str, message: str, uploads: str = "") -> str:
    recent = conversation[-MAX_CONVERSATION_CHARS:] if conversation else "(none)"
    upload_block = f"Uploaded project files (reference):\n{uploads}\n\n" if uploads.strip() else ""
    return (
        f"Plan id: {plan_id}\n"
        f"Goal: {goal or '(not set yet)'}\n\n"
        f"Current plan markdown:\n{plan or '(empty)'}\n\n"
        f"{upload_block}"
        f"Recent conversation:\n{recent}\n\n"
        f"User's new message:\n{message}\n\n"
        "Use the uploaded files as reference and include their important details in the plan. "
        "Reply to the user and output the complete updated plan between the "
        f"{PLAN_START} and {PLAN_END} markers now."
    )


def _list_upload_names(repo: str, plan_id: str) -> list[str]:
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return []
    url = f"https://api.github.com/repos/{repo}/contents/plans/{plan_id}/uploads?ref={PLANS_BRANCH}"
    try:
        items = _gh_request("GET", url)
    except Exception:  # noqa: BLE001 - missing folder is normal
        return []
    if not isinstance(items, list):
        return []
    return [str(it.get("name") or "") for it in items if isinstance(it, dict) and it.get("name")][:MAX_UPLOAD_FILES]


def load_uploads(repo: str, plan_id: str) -> str:
    """Return text excerpts of uploaded plan files for the Architect prompt."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return ""
    url = f"https://api.github.com/repos/{repo}/contents/plans/{plan_id}/uploads?ref={PLANS_BRANCH}"
    try:
        items = _gh_request("GET", url)
    except Exception:  # noqa: BLE001
        return ""
    parts: list[str] = []
    for item in (items if isinstance(items, list) else [])[:MAX_UPLOAD_FILES]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        download = str(item.get("download_url") or "")
        if not name or not download:
            continue
        try:
            req = urllib.request.Request(
                download,
                headers={
                    "Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '')}",
                    "User-Agent": "ai-factory-plan",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", "replace")[:MAX_UPLOAD_CHARS]
        except Exception:  # noqa: BLE001
            continue
        parts.append(f"--- {name} ---\n{body}")
    return "\n\n".join(parts)[:6000]


def _push_plan_change_to_projects(repo: str, plan_id: str, rev: int, aim: str, plan: str) -> list[str]:
    """Apply a new plan revision to linked project checkpoints.

    Idle/paused tasks are reset to the plan phase and dispatched now. If a task
    is running, its stage detects the newer plan rev and hands off to re-plan.
    """
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return []
    try:
        refs = _gh_request("GET", f"https://api.github.com/repos/{repo}/git/matching-refs/heads/{WIP_PREFIX}")
    except Exception:  # noqa: BLE001
        return []
    updated: list[str] = []
    for ref in refs if isinstance(refs, list) else []:
        full = str(ref.get("ref") or "").replace("refs/heads/", "", 1)
        if not full.startswith(WIP_PREFIX):
            continue
        task_id = full[len(WIP_PREFIX):]
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,59}$", task_id):
            continue
        path = f"checkpoints/{task_id}.json"
        try:
            item = _gh_request("GET", f"https://api.github.com/repos/{repo}/contents/{path}?ref={full}")
            cp = json.loads(base64.b64decode(item.get("content") or "").decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(cp, dict):
            continue
        linked = str(cp.get("plan_id") or "") == plan_id or f"plan {plan_id}" in str(cp.get("command") or "")
        if not linked:
            continue
        if str(cp.get("status") or "") == "running":
            continue  # running stage watches the plan revision itself
        cp["plan_id"] = plan_id
        cp["plan_rev"] = rev
        cp["phase"] = "plan"
        cp["status"] = "handed_off"
        cp["completed_steps"] = []
        cp["remaining_steps"] = []
        cp["subagents"] = []
        cp["notes"] = []
        cp["files_touched"] = []
        cp["paused_until"] = ""
        cp["last_failure"] = None
        cp["chain_seq"] = int(cp.get("chain_seq") or 0) + 1
        cp["test_status"] = {"ran": False, "passed": None, "exit_code": None, "output_tail": ""}
        marker = f"Latest plan {plan_id} rev {rev}"
        command = str(cp.get("command") or "")
        if marker not in command:
            cp["command"] = (command + f"\n\n{marker}:\n{plan[:2500]}").strip()
        summary = str(cp.get("summary") or "")
        cp["summary"] = (summary + f"\nPlan {plan_id} updated to rev {rev}. Re-plan and apply the plan changes.")[:7500]
        try:
            put = _gh_request(
                "PUT",
                f"https://api.github.com/repos/{repo}/contents/{path}",
                {
                    "message": f"plan {plan_id} rev {rev}: update running task {task_id}",
                    "content": base64.b64encode(json.dumps(cp, indent=2).encode("utf-8")).decode("ascii"),
                    "branch": full,
                    "sha": item.get("sha"),
                },
            )
        except Exception as exc:  # noqa: BLE001
            print(f"warn: update task {task_id} failed: {type(exc).__name__}", file=sys.stderr)
            continue
        commit = ((put or {}).get("commit") or {}).get("sha", "")
        payload = {
            "task_id": task_id,
            "chain_id": cp.get("chain_id", task_id),
            "seq": cp.get("chain_seq", 0),
            "phase": "plan",
            "reason": "plan_updated",
            "detail": f"plan {plan_id} rev {rev}",
            "checkpoint_ref": {"branch": full, "path": path, "artifact": "checkpoint", "commit": commit},
            "litellm_session_id": cp.get("litellm_session_id", ""),
            "target_repo": cp.get("target_repo", ""),
            "dispatched_at": _now(),
        }
        try:
            _gh_request("POST", f"https://api.github.com/repos/{repo}/dispatches", {"event_type": "pipeline_continue", "client_payload": payload})
            updated.append(task_id)
        except Exception as exc:  # noqa: BLE001
            print(f"warn: dispatch task {task_id} failed: {type(exc).__name__}", file=sys.stderr)
    return updated


def _post_reply(relay_url: str, secret: str, payload: dict) -> tuple[bool, str]:
    url = relay_url.rstrip("/") + "/reply"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
            "User-Agent": "ai-factory-plan",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status in (200, 201), raw[:200]
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)[:160]


def _update_index(repo: str, entry: dict) -> bool:
    text, sha = _get_repo_file(repo, "plans/index.json")
    items: list = []
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, dict) and isinstance(parsed.get("plans"), list):
                items = parsed["plans"]
        except json.JSONDecodeError:
            items = []
    items = [it for it in items if isinstance(it, dict) and it.get("plan_id") != entry.get("plan_id")]
    items.insert(0, entry)
    items = sorted(items, key=lambda it: str(it.get("updated_at") or ""), reverse=True)[:INDEX_MAX_PLANS]
    return _put_repo_file(
        repo,
        "plans/index.json",
        json.dumps(items, indent=2),
        f"chore: update plan index ({entry.get('plan_id')})",
        sha=sha,
    )


def run_turn(plan_id: str, message: str, repo: str, user_id: str = "") -> dict:
    """Run one plan chat turn: load doc, call provider, save doc, return result."""
    try:
        _ensure_branch(repo)
    except Exception as exc:  # noqa: BLE001 - proceed; save will report if it cannot write
        print(f"warn: plans branch ensure failed: {type(exc).__name__}", file=sys.stderr)
    doc_text, doc_sha = _get_repo_file(repo, f"plans/{plan_id}.md")
    doc = parse_doc(doc_text)
    uploads = load_uploads(repo, plan_id)
    prompt = build_prompt(plan_id, doc["goal"], doc["plan"], doc["conversation"], message, uploads=uploads)

    result = chat.ask(
        prompt,
        system=PLAN_SYSTEM,
        max_tokens=PLAN_MAX_OUTPUT_TOKENS,
        timeout=PLAN_TIMEOUT_SECONDS,
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "reply": result.get("text", ""),
            "model_id": "",
            "error": result.get("error", ""),
            "plan_id": plan_id,
            "rev": doc["rev"],
            "goal": doc["goal"],
            "saved": False,
            "tokens": int(result.get("tokens") or 0),
        }

    reply, plan = split_response(result.get("text", ""), doc["plan"], message[:200])
    goal = derive_goal(plan, doc["goal"] or message)
    rev = doc["rev"] + 1
    stamp = _now()
    turn = f"### User\n{message[:1500]}\n\n### Architect\n{reply[:4000]}\n"
    conversation = (doc["conversation"] + "\n\n" + turn).strip()
    doc_md = render_doc(plan_id, rev, stamp, goal, plan, conversation)
    saved = _put_repo_file(
        repo,
        f"plans/{plan_id}.md",
        doc_md,
        f"chore: update plan {plan_id} rev {rev}",
        sha=doc_sha,
    )
    updated_tasks: list[str] = []
    if saved:
        summary = " ".join(plan.replace(PLAN_START, "").replace(PLAN_END, "").split())[:500]
        _update_index(
            repo,
            {
                "plan_id": plan_id,
                "user_id": user_id,
                "goal": goal,
                "rev": rev,
                "updated_at": stamp,
                "summary": summary,
                "url": f"https://github.com/{repo}/blob/{PLANS_BRANCH}/plans/{plan_id}.md",
                "thread_id": plan_id,
                "uploads": _list_upload_names(repo, plan_id),
            },
        )
        updated_tasks = _push_plan_change_to_projects(repo, plan_id, rev, goal, plan)
    model = str(result.get("model_id") or "")
    return {
        "ok": True,
        "reply": reply,
        "model_id": ("plan-" + model[5:]) if model.startswith("chat-") else model,
        "error": "",
        "plan_id": plan_id,
        "rev": rev,
        "goal": goal,
        "saved": saved,
        "projects_updated": updated_tasks,
        "tokens": int(result.get("tokens") or 0),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.plan")
    parser.add_argument("--message", required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--client-msg-id", default="")
    parser.add_argument("--user-id", default="")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    plan_id = args.plan_id.strip()
    if not PLAN_ID_RE.match(plan_id):
        print("error: plan_id must match [A-Za-z0-9][A-Za-z0-9_.-]{1,59}", file=sys.stderr)
        return 1
    message = args.message.strip()
    if not message:
        print("error: message is required", file=sys.stderr)
        return 1

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    result = run_turn(plan_id, message, repo, user_id=args.user_id)

    payload = {
        "thread_id": plan_id,
        "client_msg_id": args.client_msg_id or "plan-unknown",
        "message": result["reply"][:30000],
        "model_id": result["model_id"],
        "ok": bool(result["ok"]),
        "kind": "plan",
        "plan_id": plan_id,
        "goal": result.get("goal", ""),
        "plan_rev": int(result.get("rev") or 0),
        "user_id": args.user_id,
        "tokens": int(result.get("tokens") or 0),
    }
    relay_url = os.environ.get("RELAY_URL", "").strip()
    relay_secret = os.environ.get("RELAY_SECRET", "").strip()
    delivered = False
    delivery_note = ""
    if relay_url and relay_secret:
        delivered, delivery_note = _post_reply(relay_url, relay_secret, payload)
    else:
        delivery_note = "RELAY_URL or RELAY_SECRET not set; reply not posted"

    summary = {
        "ok": result["ok"],
        "plan_id": plan_id,
        "rev": result.get("rev", 0),
        "goal": result.get("goal", ""),
        "saved": result.get("saved", False),
        "model_id": result["model_id"],
        "chars": len(result["reply"]),
        "delivered": delivered,
        "note": delivery_note,
    }
    print(json.dumps(summary))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write("### Plan chat\n\n")
                fh.write(f"- Plan: `{plan_id}` rev `{result.get('rev', 0)}`\n")
                fh.write(f"- Goal: {result.get('goal', '')}\n")
                fh.write(f"- Saved: `{result.get('saved', False)}`\n")
                fh.write(f"- Delivered to relay: `{delivered}`\n\n")
                fh.write(result["reply"] + "\n")
        except OSError:
            pass
    target = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"ok={'true' if result['ok'] else 'false'}\n")
            fh.write(f"saved={'true' if result.get('saved') else 'false'}\n")
            fh.write(f"delivered={'true' if delivered else 'false'}\n")
    if not result["ok"] and result.get("error"):
        print(f"plan note: {result['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
