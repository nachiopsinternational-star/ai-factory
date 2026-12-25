"""Dispatch one self-improvement task when the factory is idle.

Runs in the scheduled tick. Exits 0 without dispatching when:
- a pipeline run is already in progress or queued, or
- a self-improvement task ran in the last 6 hours.

Env:
  GITHUB_TOKEN, GITHUB_REPOSITORY (required)
  SELF_IMPROVE_COOLDOWN_HOURS (optional, default 6)
  SELF_IMPROVE_COMMAND (optional override)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

GITHUB_API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
REPO = os.environ.get("GITHUB_REPOSITORY", "").strip()
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
COOLDOWN_HOURS = int(os.environ.get("SELF_IMPROVE_COOLDOWN_HOURS", "6"))
DEFAULT_COMMAND = (
    "TASK: Self-improve the factory. Review the repository for bugs, "
    "performance issues, UX problems and missing tests. Pick ONE small, safe "
    "improvement, implement it with tests, run the existing checks, and commit "
    "the change. Do not change secrets, deploy files or user data. "
    "Summarize what you changed and why."
)


def _api(path: str):
    req = urllib.request.Request(
        f"{GITHUB_API}{path}",
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-self-improve",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def main() -> int:
    if not REPO or not TOKEN:
        print("missing GITHUB_REPOSITORY or GITHUB_TOKEN", file=sys.stderr)
        return 0

    # 1. Any pipeline run in progress or queued?
    try:
        data = _api(f"/repos/{REPO}/actions/workflows/pipeline.yml/runs?per_page=30")
    except Exception as exc:
        print(f"could not list runs: {type(exc).__name__}", file=sys.stderr)
        return 0
    runs = data.get("workflow_runs") or []
    now = datetime.now(timezone.utc)
    cooldown = timedelta(hours=COOLDOWN_HOURS)
    recent_self_improve = False
    for run in runs:
        status = run.get("status")
        if status in ("in_progress", "queued", "waiting", "requested", "pending"):
            print(f"skip: pipeline run {run.get('id')} is {status}")
            return 0
        # cooldown: any run created recently whose name/title mentions self-improve
        created = run.get("created_at")
        try:
            created_dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except Exception:
            created_dt = None
        if created_dt and (now - created_dt) < cooldown:
            title = (run.get("display_title") or run.get("name") or "").lower()
            if "self-improve" in title or "self improve" in title:
                recent_self_improve = True
    if recent_self_improve:
        print(f"skip: self-improvement ran within the last {COOLDOWN_HOURS} hours")
        return 0

    command = os.environ.get("SELF_IMPROVE_COMMAND", "").strip() or DEFAULT_COMMAND
    payload = {
        "event_type": "agent_command",
        "client_payload": {
            "mode": "project",
            "command": command,
            "thread_id": "",
            "client_msg_id": "",
            "target_repo": "factory",
        },
    }
    req = urllib.request.Request(
        f"{GITHUB_API}/repos/{REPO}/dispatches",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "ai-factory-self-improve",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"dispatched self-improvement task: HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        print(f"dispatch failed: HTTP {exc.code} {exc.reason}", file=sys.stderr)
        return 0
    except Exception as exc:
        print(f"dispatch failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY