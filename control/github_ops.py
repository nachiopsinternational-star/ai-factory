"""GitHub control plane (standard library only).

Auth:  GITHUB_TOKEN (env)  -- fine-grained PAT or Actions token.
Repo:  GITHUB_REPO (env)   -- owner/repo.

Examples:
  python control/github_ops.py pr-list --state open
  python control/github_ops.py pr-create --head agent/tool-x --base main --title "Tool: x" --body-file body.md
  python control/github_ops.py pr-comment --number 7 --body-file review.md
  python control/github_ops.py dispatch --event agent_command --payload '{"command":"TASK: poll"}'
  python control/github_ops.py runs --workflow scheduled_tick.yml
  python control/github_ops.py cancel-run --id 123456

Least privilege: a PR-only agent needs Contents: read, Pull requests: write.
Only a relay or dispatcher needs Contents: write (repository_dispatch).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def _repo() -> str:
    repo = os.environ.get("GITHUB_REPO", "").strip()
    if not repo:
        raise SystemExit("GITHUB_REPO is not set (expected owner/repo)")
    return repo


def call(method: str, path: str, body=None, ok=(200, 201, 204)):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise SystemExit("GITHUB_TOKEN is not set")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-control",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            if resp.status not in ok:
                raise SystemExit(f"GitHub API {method} {path}: HTTP {resp.status} {raw[:300]}")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"GitHub API {method} {path} failed: HTTP {exc.code} {detail}") from None


def _text(args) -> str:
    if getattr(args, "body_file", None):
        with open(args.body_file, encoding="utf-8") as fh:
            return fh.read()
    if getattr(args, "body", None):
        return args.body
    return sys.stdin.read()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="control/github_ops.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pr-create")
    p.add_argument("--head", required=True)
    p.add_argument("--base", default="main")
    p.add_argument("--title", required=True)
    p.add_argument("--body", default=None)
    p.add_argument("--body-file", default=None)

    p = sub.add_parser("pr-list")
    p.add_argument("--state", default="open", choices=["open", "closed", "all"])

    p = sub.add_parser("pr-files")
    p.add_argument("--number", type=int, required=True)

    p = sub.add_parser("pr-comment")
    p.add_argument("--number", type=int, required=True)
    p.add_argument("--body", default=None)
    p.add_argument("--body-file", default=None)

    p = sub.add_parser("dispatch")
    p.add_argument("--event", default="agent_command")
    p.add_argument("--payload", default="{}", help="JSON string for client_payload")

    p = sub.add_parser("runs")
    p.add_argument("--workflow", required=True)
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("cancel-run")
    p.add_argument("--id", type=int, required=True)

    args = parser.parse_args(argv)
    repo = _repo()

    if args.cmd == "pr-create":
        res = call(
            "POST",
            f"/repos/{repo}/pulls",
            {"head": args.head, "base": args.base, "title": args.title, "body": _text(args)},
        )
        print(json.dumps({"number": res.get("number"), "url": res.get("html_url")}))
    elif args.cmd == "pr-list":
        res = call("GET", f"/repos/{repo}/pulls?state={args.state}&per_page=30") or []
        for pr in res:
            print(f"#{pr['number']} {pr['title']} ({pr['head']['ref']} -> {pr['base']['ref']})")
    elif args.cmd == "pr-files":
        res = call("GET", f"/repos/{repo}/pulls/{args.number}/files?per_page=100") or []
        for f in res:
            print(f"{f['status']:<9} {f['filename']}")
    elif args.cmd == "pr-comment":
        res = call("POST", f"/repos/{repo}/issues/{args.number}/comments", {"body": _text(args)})
        print(json.dumps({"comment": res.get("html_url")}))
    elif args.cmd == "dispatch":
        payload = json.loads(args.payload)
        call("POST", f"/repos/{repo}/dispatches", {"event_type": args.event, "client_payload": payload})
        print("dispatched")
    elif args.cmd == "runs":
        res = call("GET", f"/repos/{repo}/actions/workflows/{args.workflow}/runs?per_page={args.limit}") or {}
        for run in res.get("workflow_runs", []):
            print(f"{run['id']} {run['status']:<10} {run['conclusion'] or '-':<8} {run['created_at']} {run['head_branch']}")
    elif args.cmd == "cancel-run":
        call("POST", f"/repos/{repo}/actions/runs/{args.id}/cancel")
        print("cancel requested")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
