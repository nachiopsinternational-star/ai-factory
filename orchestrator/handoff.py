"""Graceful-stop handler and continuation handoff for GitHub Actions jobs.

What lives here:
- GracefulStop: SIGTERM / SIGINT / SIGHUP flag handler plus a soft deadline
  check. Safe points call guard.check(), which raises HandoffRequired.
- flush_checkpoint(): saves the checkpoint to the WIP branch
  wip/chain/<task_id> at checkpoints/<task_id>.json, and dispatches a
  repository_dispatch event "pipeline_continue" that carries the exact
  checkpoint reference (branch, path, artifact name, commit, seq, session id).
- CLI:
    init     --command TEXT --task-id ID --out FILE
    prepare  --command TEXT --task-id ID --file FILE [--github-output]
    show     --file FILE
    validate --file FILE
    flush    --file FILE --reason R [--dispatch] [--detail TEXT]
    load     --task-id ID --out FILE

Token: GITHUB_TOKEN with contents: write (WIP branch + repository_dispatch).
Repo:  GITHUB_REPOSITORY (owner/repo), set automatically in Actions.
Writes are limited in code to branch wip/chain/<task_id> and path
checkpoints/<task_id>.json. main is never touched.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from orchestrator.checkpoint import (
    TASK_ID_RE,
    Checkpoint,
    load_checkpoint,
    new_session_id,
    now_iso,
    save_checkpoint,
    validate_checkpoint,
)

API = "https://api.github.com"
WIP_PREFIX = "wip/chain/"
CHECKPOINT_DIR = "checkpoints"
CONTINUE_EVENT = "pipeline_continue"


class HandoffRequired(Exception):
    """Raised at a safe point when this job must stop and hand off."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class GitHubUnavailable(Exception):
    """GitHub API is not reachable or not configured."""


class GracefulStop:
    """Stop flag for signals + soft deadline. Call check() at every safe point."""

    def __init__(self, soft_limit_seconds: float | None = None):
        self.soft_limit = soft_limit_seconds
        self.started = time.monotonic()
        self.signal_reason: str | None = None
        self._old: dict = {}

    def _on_signal(self, signum, _frame) -> None:
        try:
            name = signal.Signals(signum).name.lower()
        except ValueError:
            name = str(signum)
        self.signal_reason = f"signal_{name}"

    def __enter__(self) -> "GracefulStop":
        for sig in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None)):
            if sig is None:
                continue
            try:
                self._old[sig] = signal.getsignal(sig)
                signal.signal(sig, self._on_signal)
            except (ValueError, OSError):
                pass  # not main thread or signal unsupported
        return self

    def __exit__(self, *_exc) -> bool:
        for sig, handler in self._old.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        return False

    def remaining(self) -> float | None:
        if self.soft_limit is None:
            return None
        return self.soft_limit - (time.monotonic() - self.started)

    def check(self) -> None:
        if self.signal_reason:
            raise HandoffRequired(self.signal_reason, "stop signal received")
        rem = self.remaining()
        if rem is not None and rem <= 0:
            raise HandoffRequired("soft_deadline", f"soft limit of {self.soft_limit:.0f}s reached")

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            self.check()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.5, left))


# ---------------------------------------------------------------- GitHub API


class _GitHub:
    def __init__(self) -> None:
        self.token = os.environ.get("GITHUB_TOKEN", "").strip()
        self.repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if not self.token or not self.repo:
            raise GitHubUnavailable("GITHUB_TOKEN / GITHUB_REPOSITORY not set")

    def call(self, method: str, path: str, body=None, allow_404: bool = False):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            API + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ai-factory-handoff",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return None
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise GitHubUnavailable(f"{method} {path}: HTTP {exc.code} {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubUnavailable(f"{method} {path}: {exc}") from None


def checkpoint_branch(task_id: str) -> str:
    if not TASK_ID_RE.match(task_id):
        raise ValueError(f"invalid task_id: {task_id!r}")
    return f"{WIP_PREFIX}{task_id}"


def checkpoint_path(task_id: str) -> str:
    return f"{CHECKPOINT_DIR}/{task_id}.json"


def _ensure_branch(gh: _GitHub, branch: str) -> None:
    if gh.call("GET", f"/repos/{gh.repo}/git/ref/heads/{branch}", allow_404=True):
        return
    main_ref = gh.call("GET", f"/repos/{gh.repo}/git/ref/heads/main", allow_404=True)
    sha = ((main_ref or {}).get("object") or {}).get("sha")
    if not sha:
        raise GitHubUnavailable("cannot resolve main head to create the WIP branch")
    try:
        gh.call("POST", f"/repos/{gh.repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
    except GitHubUnavailable as exc:
        if "422" not in str(exc):  # 422 = branch created by a parallel job
            raise


def save_to_wip(cp: Checkpoint) -> dict:
    gh = _GitHub()
    branch = checkpoint_branch(cp.task_id)
    path = checkpoint_path(cp.task_id)
    _ensure_branch(gh, branch)
    existing = gh.call("GET", f"/repos/{gh.repo}/contents/{path}?ref={branch}", allow_404=True)
    body = {
        "message": f"checkpoint {cp.task_id} seq={cp.chain_seq} phase={cp.phase} status={cp.status}",
        "content": base64.b64encode(json.dumps(cp.to_dict(), indent=2).encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if existing and existing.get("sha"):
        body["sha"] = existing["sha"]
    res = gh.call("PUT", f"/repos/{gh.repo}/contents/{path}", body) or {}
    return {"branch": branch, "path": path, "commit": ((res.get("commit") or {}).get("sha"))}


def get_remote_checkpoint(task_id: str) -> Checkpoint | None:
    gh = _GitHub()
    branch = checkpoint_branch(task_id)
    res = gh.call(
        "GET", f"/repos/{gh.repo}/contents/{checkpoint_path(task_id)}?ref={branch}", allow_404=True
    )
    if not res or "content" not in res:
        return None
    text = base64.b64decode(res["content"]).decode("utf-8", "replace")
    data = json.loads(text)
    validate_checkpoint(data)
    return Checkpoint.from_dict(data)


def flush_checkpoint(cp: Checkpoint, reason: str, dispatch: bool = False, detail: str = "") -> dict:
    """Persist the checkpoint to the WIP branch and optionally dispatch the next job."""
    ref = {
        "branch": checkpoint_branch(cp.task_id),
        "path": checkpoint_path(cp.task_id),
        "artifact": "checkpoint",
    }
    record: dict = {
        "task_id": cp.task_id,
        "chain_id": cp.chain_id,
        "seq": cp.chain_seq,
        "phase": cp.phase,
        "reason": reason,
        "detail": detail[:300],
        "at": now_iso(),
        "checkpoint_ref": ref,
        "dispatched": False,
    }
    try:
        wip = save_to_wip(cp)
        ref["commit"] = wip.get("commit")
    except (GitHubUnavailable, ValueError) as exc:
        record["wip_error"] = str(exc)[:200]

    if dispatch:
        try:
            gh = _GitHub()
            payload = {
                "task_id": cp.task_id,
                "chain_id": cp.chain_id,
                "seq": cp.chain_seq,
                "phase": cp.phase,
                "reason": reason,
                "detail": detail[:300],
                "checkpoint_ref": ref,
                "litellm_session_id": cp.litellm_session_id,
                "target_repo": cp.target_repo,
                "dispatched_at": record["at"],
                "dispatched_by_run": os.environ.get("GITHUB_RUN_ID", ""),
            }
            try:
                gh.call("POST", f"/repos/{gh.repo}/dispatches", {"event_type": CONTINUE_EVENT, "client_payload": payload})
                record["dispatched"] = True
                record["dispatch_method"] = "repository_dispatch"
            except GitHubUnavailable as exc:
                # Fallback: workflow_dispatch with continuation=true, so the
                # gate is bypassed the same way as pipeline_continue.
                record["dispatch_error"] = str(exc)[:200]
                try:
                    gh.call(
                        "POST",
                        f"/repos/{gh.repo}/actions/workflows/pipeline.yml/dispatches",
                        {
                            "ref": os.environ.get("GITHUB_REF_NAME") or "main",
                            "inputs": {
                                "command": cp.command,
                                "task_id": cp.task_id,
                                "mode": "project",
                                "thread_id": "",
                                "client_msg_id": "",
                                "continuation": "true",
                            },
                        },
                    )
                    record["dispatched"] = True
                    record["dispatch_method"] = "workflow_dispatch"
                    record.pop("dispatch_error", None)
                except GitHubUnavailable as exc2:
                    record["dispatch_error"] = str(exc2)[:200]
        except GitHubUnavailable as exc:
            record["dispatch_error"] = str(exc)[:200]
    return record


def write_github_outputs(values: dict) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            text = str(value).replace("\n", " ")
            fh.write(f"{key}={text}\n")


# ---------------------------------------------------------------- CLI


def _cmd_init(args) -> int:
    cp = Checkpoint(task_id=args.task_id or _derive_task_id(args.command), command=args.command or "")
    cp.litellm_session_id = new_session_id()
    save_checkpoint(cp, args.out)
    write_github_outputs({"task_id": cp.task_id, "phase": cp.phase, "status": cp.status, "done": "false", "resumed": "false"})
    print(json.dumps({"task_id": cp.task_id, "phase": cp.phase, "status": cp.status, "file": str(args.out)}))
    return 0


def _cmd_prepare(args) -> int:
    task_id = (args.task_id or "").strip()
    cp: Checkpoint | None = None
    resumed = False
    if task_id and TASK_ID_RE.match(task_id):
        try:
            cp = get_remote_checkpoint(task_id)
        except GitHubUnavailable as exc:
            print(f"warn: remote checkpoint load failed: {exc}", file=sys.stderr)
    if cp is None:
        if not TASK_ID_RE.match(task_id):
            task_id = _derive_task_id(args.command or task_id)
        cp = Checkpoint(task_id=task_id, command=args.command or "")
    else:
        resumed = True
        if cp.status not in ("done", "blocked"):
            cp.status = "running"
    if getattr(args, "target_repo", "") and not cp.target_repo:
        cp.target_repo = args.target_repo
    if getattr(args, "plan_id", "") and not cp.plan_id:
        cp.plan_id = args.plan_id
    if getattr(args, "uploads_key", "") and not cp.uploads_key:
        cp.uploads_key = args.uploads_key
    if getattr(args, "user_id", "") and not cp.user_id:
        cp.user_id = args.user_id
    save_checkpoint(cp, args.file)
    done = cp.status in ("done", "blocked")
    write_github_outputs(
        {"task_id": cp.task_id, "phase": cp.phase, "status": cp.status, "done": "true" if done else "false", "resumed": "true" if resumed else "false", "target_repo": cp.target_repo, "plan_id": cp.plan_id}
    )
    print(json.dumps({"task_id": cp.task_id, "phase": cp.phase, "status": cp.status, "resumed": resumed, "target_repo": cp.target_repo, "plan_id": cp.plan_id}))
    return 0


def _cmd_show(args) -> int:
    cp = load_checkpoint(args.file)
    print(json.dumps(cp.to_dict(), indent=2))
    return 0


def _cmd_validate(args) -> int:
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    validate_checkpoint(data)
    print("checkpoint OK")
    return 0


def _cmd_flush(args) -> int:
    cp = load_checkpoint(args.file)
    if args.dispatch:
        cp.status = "handed_off"
    save_checkpoint(cp, args.file)
    record = flush_checkpoint(cp, args.reason, dispatch=args.dispatch, detail=args.detail)
    write_github_outputs({"handed_off": "true" if args.dispatch else "false", "phase": cp.phase, "status": cp.status})
    print(json.dumps(record, indent=2))
    return 0


def _cmd_load(args) -> int:
    cp = get_remote_checkpoint(args.task_id)
    if cp is None:
        print("no checkpoint found", file=sys.stderr)
        return 4
    save_checkpoint(cp, args.out)
    print(json.dumps({"task_id": cp.task_id, "phase": cp.phase, "status": cp.status}))
    return 0


def _derive_task_id(seed: str) -> str:
    return "t-" + hashlib.sha1((seed or "task").encode("utf-8")).hexdigest()[:10]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.handoff")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("--command", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--out", required=True)
    p.add_argument("--github-output", action="store_true")

    p = sub.add_parser("prepare")
    p.add_argument("--command", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--target-repo", default="")
    p.add_argument("--plan-id", default="")
    p.add_argument("--uploads-key", default="")
    p.add_argument("--user-id", default="")
    p.add_argument("--file", required=True)
    p.add_argument("--github-output", action="store_true")

    p = sub.add_parser("show")
    p.add_argument("--file", required=True)

    p = sub.add_parser("validate")
    p.add_argument("--file", required=True)

    p = sub.add_parser("flush")
    p.add_argument("--file", required=True)
    p.add_argument("--reason", default="manual")
    p.add_argument("--detail", default="")
    p.add_argument("--dispatch", action="store_true")
    p.add_argument("--github-output", action="store_true")

    p = sub.add_parser("load")
    p.add_argument("--task-id", required=True)
    p.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    handlers = {
        "init": _cmd_init,
        "prepare": _cmd_prepare,
        "show": _cmd_show,
        "validate": _cmd_validate,
        "flush": _cmd_flush,
        "load": _cmd_load,
    }
    try:
        return handlers[args.cmd](args)
    except ValueError as exc:
        print(f"checkpoint error: {exc}", file=sys.stderr)
        return 1
    except (GitHubUnavailable, FileNotFoundError) as exc:
        print(f"handoff error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
