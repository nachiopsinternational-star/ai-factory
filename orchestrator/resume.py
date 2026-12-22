"""Resume paused task chains after their pause window ends.

A task pauses (status=paused, paused_until=<ISO UTC>) when all providers report
rate limits or quota errors, or when it hits the chain cap. This scan runs from
scheduled_tick.yml: for each wip/chain/<task_id> branch whose pause has ended,
it sets status back to handed_off and dispatches pipeline_continue.

Auth: GITHUB_TOKEN with contents: write and actions: write.
Repo: GITHUB_REPOSITORY.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

from orchestrator.checkpoint import now_iso

API = "https://api.github.com"


def _call(method: str, path: str, body=None):
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not tok or not repo:
        raise RuntimeError("GITHUB_TOKEN / GITHUB_REPOSITORY not set")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-resume",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"{method} {path}: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"{method} {path}: {exc}") from None


def _parse_time(value: str) -> datetime | None:
    try:
        t = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t


def scan() -> int:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    refs = _call("GET", f"/repos/{repo}/git/matching-refs/heads/wip/chain/") or []
    now = datetime.now(timezone.utc)
    resumed: list[str] = []
    waiting: list[str] = []
    for ref in refs if isinstance(refs, list) else []:
        full = str(ref.get("ref") or "").replace("refs/heads/", "", 1)
        task_id = full.split("wip/chain/", 1)[-1]
        if not full.startswith("wip/chain/") or not task_id:
            continue
        path = f"checkpoints/{task_id}.json"
        item = _call("GET", f"/repos/{repo}/contents/{path}?ref={full}")
        if not isinstance(item, dict) or "content" not in item:
            continue
        cp = json.loads(base64.b64decode(item["content"]).decode("utf-8", "replace"))
        if cp.get("status") != "paused":
            continue
        until = _parse_time(str(cp.get("paused_until") or ""))
        if until is not None and until > now:
            waiting.append(task_id)
            continue
        cp["status"] = "handed_off"
        encoded = base64.b64encode(json.dumps(cp, indent=2).encode("utf-8")).decode("ascii")
        put = _call(
            "PUT",
            f"/repos/{repo}/contents/{path}",
            {"message": f"resume {task_id} after pause", "content": encoded, "branch": full, "sha": item.get("sha")},
        )
        commit = ((put or {}).get("commit") or {}).get("sha", "")
        payload = {
            "task_id": cp.get("task_id", task_id),
            "chain_id": cp.get("chain_id", ""),
            "seq": cp.get("chain_seq", 0),
            "phase": cp.get("phase", ""),
            "reason": "quota_resume",
            "detail": "pause window ended",
            "checkpoint_ref": {"branch": full, "path": path, "artifact": "checkpoint", "commit": commit},
            "litellm_session_id": cp.get("litellm_session_id", ""),
            "target_repo": cp.get("target_repo", ""),
            "dispatched_at": now_iso(),
            "dispatched_by_run": os.environ.get("GITHUB_RUN_ID", ""),
        }
        _call("POST", f"/repos/{repo}/dispatches", {"event_type": "pipeline_continue", "client_payload": payload})
        resumed.append(task_id)
    print(json.dumps({"paused_resumed": resumed, "paused_waiting": waiting}))
    return 0


def main(argv: list[str] | None = None) -> int:
    cmd = (argv or sys.argv[1:] or ["scan"])[0]
    if cmd != "scan":
        print("usage: python -m orchestrator.resume scan", file=sys.stderr)
        return 2
    try:
        return scan()
    except RuntimeError as exc:
        print(f"resume error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
