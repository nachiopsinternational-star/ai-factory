"""Run one pipeline stage against a checkpoint.

Stages map to jobs in .github/workflows/pipeline.yml:
  --stage plan     architect turns the command into remaining_steps
  --stage execute  worker runs each remaining step, saving state after each
  --stage review   reviewer gives a verdict; approve -> done, revise -> handoff

Graceful stop:
  guard.check() runs before/after every LLM call and inside every sleep.
  SIGTERM/SIGINT/SIGHUP or the soft deadline raises HandoffRequired.
  Rate limit (429), quota errors, and provider timeouts raise HandoffRequired
  after LiteLLM's own retries/fallbacks.
  On HandoffRequired: checkpoint is saved, pushed to the WIP branch, and the
  next run is dispatched with repository_dispatch (pipeline_continue).
  The stage exits 0 with handed_off=true, so later needs: jobs skip.

Non-recoverable errors set status=blocked with last_failure, never crash-loop.

CLI:
  python -m orchestrator.run_task --checkpoint checkpoint/checkpoint.json \
      --stage execute --soft-limit-minutes 240 [--test-cmd "python -m pytest -q"] [--github-output]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from orchestrator import compact, notify, router
from orchestrator.checkpoint import Checkpoint, TASK_ID_RE, load_checkpoint, now_iso, save_checkpoint
from orchestrator.handoff import (
    GracefulStop,
    HandoffRequired,
    flush_checkpoint,
    write_github_outputs,
)

MAX_STEPS = 12
MAX_CHAIN = int(os.environ.get("PIPELINE_MAX_CHAIN", "8") or "8")
BACKOFF_SECONDS = (1, 2)

ARCHITECT_SYSTEM = """You are the Architect in an autonomous software pipeline on a GitHub repo.
Turn the task command into a short plan, a list of concrete steps, and optional subagents.
Rules: each step is one self-contained unit of work (one file or one check). 3 to 12 main steps.
Subagents: use 0 to 5 subagents when the work splits into clear areas (for example frontend, backend, tests, docs).
Each subagent has a short name (lowercase letters, digits, dash), one specific task, and 1 to 4 concrete steps.
Total steps across main and subagents must be 3 to 16. Steps are executed in order; keep dependencies ordered.
Do not include steps that push to main, read secrets, or deploy.
Reply with ONE JSON object and nothing else:
{"summary": "2-3 sentence plan", "steps": ["step 1", "step 2", ...], "subagents": [{"name": "frontend", "task": "specific task", "steps": ["step 1", "step 2"]}]}
If no subagents are needed, use "subagents": []."""

WORKER_SYSTEM = """You are the Worker in an autonomous software pipeline on a GitHub repo.
Do only the current step. Follow the rolling summary for context.
Write complete, small, readable code. Use only free tools and standard libraries.
Never print or request secrets, tokens, API keys, or private keys.
Never push to main. Reply with the result of the step only (code or a short report)."""

REVIEWER_SYSTEM = """You are the Reviewer in an autonomous software pipeline.
Check the completed work against the task command, the rolling summary, and the test status.
Reply with ONE JSON object and nothing else:
{"verdict": "approve" | "revise" | "reject", "reasons": ["short reason", ...], "remaining_steps": ["only for revise"]}
Use "approve" when the goal is met and tests (if any) pass. Use "revise" with concrete small steps when more work fixes it.
Use "reject" when the work is unsafe, off-task, or cannot be fixed by the remaining chain budget."""


class TaskBlocked(Exception):
    """Non-recoverable problem for this task."""


def extract_json(text: str) -> dict | None:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def handoff_reason(exc: Exception) -> str | None:
    """Return a handoff reason when the error means 'try again in the next job'."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if status == 429 or any(k in name for k in ("ratelimit", "quota", "resourceexhausted")):
        return "rate_limit_or_quota"
    if any(k in text for k in ("rate limit", "rate_limit", "429", "quota", "resource_exhausted", "insufficient_quota")):
        return "rate_limit_or_quota"
    if any(k in name for k in ("timeout", "connection", "apiconnection")) or "timed out" in text:
        return "provider_unavailable"
    return None


def call_role(cp: Checkpoint, guard: GracefulStop, role: str, system: str, prompt: str, temperature: float = 0.2) -> dict:
    """Call one role with sticky session, backoff, and handoff classification."""
    last_exc: Exception | None = None
    for attempt in range(len(BACKOFF_SECONDS) + 1):
        guard.check()
        try:
            result = router.ask_sync(
                role=role,
                prompt=prompt,
                session_id=cp.litellm_session_id,
                system=system,
                temperature=temperature,
            )
            guard.check()
            return result
        except HandoffRequired:
            raise
        except Exception as exc:  # noqa: BLE001
            reason = handoff_reason(exc)
            if reason == "rate_limit_or_quota":
                # LiteLLM already tried retries and fallbacks; all providers are limited.
                raise HandoffRequired(reason, f"{role}: {str(exc)[:200]}") from None
            if reason is None:
                raise TaskBlocked(f"{role} call failed: {str(exc)[:300]}") from None
            last_exc = exc
        if attempt < len(BACKOFF_SECONDS):
            guard.sleep(BACKOFF_SECONDS[attempt])
    raise HandoffRequired("provider_unavailable", f"{role}: {str(last_exc)[:200]}")


def detect_files() -> list[str]:
    """Files changed in the working tree (if this is a git repo)."""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    files: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line[3:].strip().strip('"')
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        if rel and rel not in files:
            files.append(rel)
    return files[:100]


def run_tests(cmd: str) -> dict:
    try:
        proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=300)
        tail = (proc.stdout + "\n" + proc.stderr).strip()[-1500:]
        return {"ran": True, "passed": proc.returncode == 0, "exit_code": proc.returncode, "output_tail": tail}
    except subprocess.TimeoutExpired:
        return {"ran": True, "passed": False, "exit_code": 124, "output_tail": "test command timed out after 300s"}
    except OSError as exc:
        return {"ran": True, "passed": False, "exit_code": 127, "output_tail": str(exc)[:500]}


def persist(cp: Checkpoint, path: str, push_wip: bool) -> None:
    save_checkpoint(cp, path)
    if push_wip:
        record = flush_checkpoint(cp, reason="checkpoint", dispatch=False)
        if "wip_error" in record:
            print(f"warn: WIP checkpoint push failed: {record['wip_error']}", file=sys.stderr)


SUBAGENT_STEP_RE = re.compile(r"^\[subagent:([a-z0-9-]+)\]\s*(.*)$")
MAX_SUBAGENTS = 5
MAX_TOTAL_STEPS = 16


def split_agent_step(step: str) -> tuple[str, str]:
    """Split '[subagent:name] step text' into (name, step text); ('', step) if plain."""
    match = SUBAGENT_STEP_RE.match((step or "").strip())
    if not match:
        return "", (step or "").strip()
    return match.group(1), match.group(2).strip()


def parse_subagents(data: dict) -> tuple[list[dict], list[str]]:
    """Read architect subagents into checkpoint records plus prefixed queue steps."""
    records: list[dict] = []
    queue: list[str] = []
    raw = data.get("subagents")
    if not isinstance(raw, list):
        return records, queue
    seen: set[str] = set()
    for item in raw[:MAX_SUBAGENTS]:
        if not isinstance(item, dict):
            continue
        name = re.sub(r"[^a-z0-9-]", "", str(item.get("name") or "").lower())[:24].strip("-")
        task = str(item.get("task") or "").strip()[:300]
        steps = [str(s).strip() for s in (item.get("steps") or []) if str(s).strip()][:4]
        if not name or not task or not steps or name in seen:
            continue
        seen.add(name)
        records.append(
            {"name": name, "task": task, "total": len(steps), "done": 0, "status": "pending"}
        )
        queue.extend(f"[subagent:{name}] {s}" for s in steps)
    return records, queue


def do_plan(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool) -> None:
    guard.check()
    prompt = (
        f"Task command: {cp.command}\n\n"
        f"Target repository: {cp.target_repo or 'current repo'}\n\n"
        f"Existing summary (may be empty):\n{cp.summary or '(none)'}\n\n"
        "Produce the plan JSON now."
    )
    res = call_role(cp, guard, "architect", ARCHITECT_SYSTEM, prompt)
    data = extract_json(res.get("content", ""))
    if not data or not isinstance(data.get("steps"), list) or not data["steps"]:
        raise TaskBlocked("architect returned no usable plan JSON")
    steps = [str(s).strip() for s in data["steps"] if str(s).strip()][:MAX_STEPS]
    if not steps:
        raise TaskBlocked("architect plan had no steps")
    subagent_records, subagent_steps = parse_subagents(data)
    queue = (steps + subagent_steps)[:MAX_TOTAL_STEPS]
    cp.summary = str(data.get("summary", "")).strip()[:2000]
    cp.notes = []
    cp.subagents = subagent_records
    cp.remaining_steps = queue
    cp.phase = "execute"
    cp.last_failure = None
    persist(cp, path, push_wip)
    names = ", ".join(s["name"] for s in subagent_records)
    body = f"{cp.task_id}: {cp.summary[:280] or 'plan ready'}"
    if names:
        body += f" · subagents: {names}"
    notify.notify("Plan ready", body, url="./#projects", kind="pipeline")


def do_execute(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool, test_cmd: str) -> None:
    while cp.remaining_steps:
        guard.check()
        step = cp.remaining_steps[0]
        agent_name, step_text = split_agent_step(step)
        agent_record = None
        system = WORKER_SYSTEM
        agent_block = ""
        if agent_name:
            agent_record = next((s for s in cp.subagents if s.get("name") == agent_name), None)
            if agent_record:
                agent_record["status"] = "working"
                system = (
                    WORKER_SYSTEM
                    + f"\nYou are acting as subagent '{agent_name}' for this step. Focus only on its task."
                )
                agent_block = (
                    f"Subagent assignment:\n- Name: {agent_name}\n- Task: {agent_record.get('task', '')}\n\n"
                )
        recent = "\n---\n".join(cp.notes[-3:])[-6000:] if cp.notes else "(none)"
        prompt = (
            f"Task command: {cp.command}\n\n"
            f"Target repository: {cp.target_repo or 'current repo'}"
            + (" (checked out at target/)" if cp.target_repo else "")
            + f"\n\nRolling summary:\n{cp.summary or '(none)'}\n\n"
            f"Recent step notes:\n{recent}\n\n"
            f"{agent_block}"
            f"Current step:\n{step_text}\n\n"
            "Do this step now. Reply with the result only."
        )
        res = call_role(cp, guard, "worker", system, prompt)
        content = (res.get("content") or "").strip()
        cp.notes.append(f"[{step}]\n{content[:4000]}")
        cp.completed_steps.append(step)
        cp.remaining_steps.pop(0)
        log_entry = {
            "step": step,
            "role": "worker",
            "model_id": str(res.get("model_id") or ""),
            "chars": len(content),
        }
        if agent_name:
            log_entry["agent"] = agent_name
        cp.step_log.append(log_entry)
        if agent_record:
            agent_record["done"] = int(agent_record.get("done") or 0) + 1
            if agent_record["done"] >= int(agent_record.get("total") or 0):
                agent_record["status"] = "done"
                notify.notify(
                    f"Subagent done: {agent_name}",
                    f"{cp.task_id}: {agent_record.get('task', '')[:400]}",
                    url="./#projects",
                    kind="pipeline",
                )
        cp.files_touched = detect_files()
        if test_cmd:
            cp.test_status = run_tests(test_cmd)
        cp.last_failure = None
        persist(cp, path, push_wip)
        if compact.should_compact(cp):
            compact.compact_checkpoint(cp)
            persist(cp, path, push_wip)
    cp.phase = "review"
    persist(cp, path, push_wip)


def do_review(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool) -> str:
    """Returns 'done', 'revise' (needs continuation), or 'blocked'."""
    guard.check()
    compact.compact_checkpoint(cp, force=True)  # rolling compaction between stages
    persist(cp, path, push_wip)

    prompt = (
        f"Task command: {cp.command}\n\n"
        f"Rolling summary:\n{cp.summary or '(none)'}\n\n"
        f"Completed steps:\n" + "\n".join(f"- {s}" for s in cp.completed_steps) + "\n\n"
        f"Test status: {json.dumps(cp.test_status)}\n\n"
        f"Files touched: {', '.join(cp.files_touched) or '(none detected)'}\n\n"
        f"Latest notes:\n" + "\n---\n".join(cp.notes[-2:])[-4000:] + "\n\n"
        "Give the verdict JSON now."
    )
    res = call_role(cp, guard, "reviewer", REVIEWER_SYSTEM, prompt, temperature=0.0)
    data = extract_json(res.get("content", ""))
    if not data or data.get("verdict") not in ("approve", "revise", "reject"):
        raise TaskBlocked("reviewer returned no usable verdict JSON")

    verdict = data["verdict"]
    reasons = [str(r) for r in (data.get("reasons") or [])][:10]
    cp.step_log.append({"step": "review", "role": "reviewer", "model_id": str(res.get("model_id") or ""), "chars": 0})

    if verdict == "approve":
        cp.phase = "done"
        cp.status = "done"
        cp.last_failure = None
        persist(cp, path, push_wip)
        return "done"

    steps = [str(s).strip() for s in (data.get("remaining_steps") or []) if str(s).strip()][:MAX_STEPS]
    if verdict == "revise" and steps:
        if cp.chain_seq >= MAX_CHAIN:
            cp.status = "blocked"
            cp.last_failure = {
                "phase": "review",
                "type": "chain_limit",
                "message": f"revise requested after {cp.chain_seq} continuations (max {MAX_CHAIN})",
                "model_id": str(res.get("model_id") or ""),
                "at": now_iso(),
            }
            persist(cp, path, push_wip)
            return "blocked"
        cp.phase = "execute"
        cp.remaining_steps = steps
        cp.summary = (cp.summary + "\nReviewer revise requests: " + "; ".join(reasons))[:6000]
        cp.chain_seq += 1
        persist(cp, path, push_wip)
        return "revise"

    cp.status = "blocked"
    cp.last_failure = {
        "phase": "review",
        "type": f"reviewer_{verdict}",
        "message": "; ".join(reasons)[:900] or "no reason given",
        "model_id": str(res.get("model_id") or ""),
        "at": now_iso(),
    }
    persist(cp, path, push_wip)
    return "blocked"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.run_task")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--stage", required=True, choices=["plan", "execute", "review", "auto"])
    parser.add_argument("--soft-limit-minutes", type=float, default=240.0)
    parser.add_argument("--test-cmd", default=os.environ.get("PIPELINE_TEST_CMD", ""))
    parser.add_argument("--no-wip", action="store_true", help="do not push checkpoints to the WIP branch")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    push_wip = not args.no_wip
    cp = load_checkpoint(args.checkpoint)
    # A stage can resume at a later phase than its own; only act when the phase matches.
    stage_phase = {"plan": "plan", "execute": "execute", "review": "review"}.get(args.stage, cp.phase)
    stage_for = {"plan": "plan", "execute": "execute", "review": "review"}.get(args.stage, cp.phase)

    def finish(handed_off: bool, status: str | None = None) -> int:
        values = {
            "handed_off": "true" if handed_off else "false",
            "phase": cp.phase,
            "status": status or cp.status,
            "task_id": cp.task_id,
        }
        write_github_outputs(values)
        print(json.dumps(values))
        return 0

    with GracefulStop(args.soft_limit_minutes * 60) as guard:
        try:
            if cp.phase != stage_phase and not (cp.phase in ("done", "blocked")):
                print(f"stage {args.stage}: phase is {cp.phase}, nothing to do")
                return finish(False)

            if cp.phase == "plan" and stage_for == "plan":
                do_plan(cp, guard, args.checkpoint, push_wip)
            elif cp.phase == "execute" and stage_for == "execute":
                do_execute(cp, guard, args.checkpoint, push_wip, args.test_cmd)
            elif cp.phase == "review" and stage_for == "review":
                outcome = do_review(cp, guard, args.checkpoint, push_wip)
                if outcome == "revise":
                    cp.status = "handed_off"
                    save_checkpoint(cp, args.checkpoint)
                    flush_checkpoint(cp, reason="review_revise", dispatch=push_wip and _can_dispatch())
                    return finish(True)
                return finish(False, "done" if outcome == "done" else "blocked")

            # Stage finished cleanly: persist and push WIP snapshot (best effort).
            persist(cp, args.checkpoint, push_wip)
            return finish(False)

        except HandoffRequired as stop:
            # Graceful stop: flush state and dispatch the next job with the exact reference.
            cp.status = "handed_off"
            if cp.chain_seq < MAX_CHAIN:
                cp.chain_seq += 1
            cp.last_failure = {
                "phase": cp.phase,
                "type": stop.reason,
                "message": stop.detail[:900] or stop.reason,
                "model_id": None,
                "at": now_iso(),
            }
            save_checkpoint(cp, args.checkpoint)
            record = flush_checkpoint(
                cp, reason=stop.reason, dispatch=push_wip and _can_dispatch(), detail=stop.detail
            )
            print(json.dumps({"handoff": record}, indent=2), file=sys.stderr)
            if not record.get("dispatched") and push_wip:
                print("error: continuation dispatch failed; checkpoint saved locally only", file=sys.stderr)
            notify.notify(
                "Task paused",
                f"{cp.task_id} saved at {cp.phase} ({stop.reason}). It will continue automatically when the next job starts.",
                url="./#projects",
                kind="pipeline",
            )
            return finish(record.get("dispatched", False))

        except TaskBlocked as exc:
            cp.status = "blocked"
            cp.last_failure = {
                "phase": cp.phase,
                "type": "task_blocked",
                "message": str(exc)[:900],
                "model_id": None,
                "at": now_iso(),
            }
            persist(cp, args.checkpoint, push_wip)
            print(f"task blocked: {exc}", file=sys.stderr)
            notify.notify(
                "Task blocked",
                f"{cp.task_id} stopped at {cp.phase}: {str(exc)[:300]}",
                url="./#projects",
                kind="pipeline",
            )
            return finish(False, "blocked")

        except Exception as exc:  # noqa: BLE001 - never crash-loop; record and stop
            cp.status = "blocked"
            cp.last_failure = {
                "phase": cp.phase,
                "type": f"unexpected_{type(exc).__name__}",
                "message": str(exc)[:900],
                "model_id": None,
                "at": now_iso(),
            }
            persist(cp, args.checkpoint, push_wip)
            print(f"unexpected error, task blocked: {exc}", file=sys.stderr)
            return finish(False, "blocked")


def _can_dispatch() -> bool:
    return bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"))


if __name__ == "__main__":
    raise SystemExit(main())
