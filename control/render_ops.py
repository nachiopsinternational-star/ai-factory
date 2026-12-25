"""Render control plane (standard library only).

Auth: RENDER_API_KEY (env) -- scoped Render API key.
      For deploys only, the key needs: Deploys: Run, Services: Read.
      For set-env, the key needs: Services: Read & Write (env vars). Keep that
      stronger key for manual owner use, not for CI.

Examples:
  python control/render_ops.py list-services
  python control/render_ops.py status --service-id srv-xxxx
  python control/render_ops.py deploys --service-id srv-xxxx
  python control/render_ops.py deploy --service-id srv-xxxx [--commit SHA] [--clear-cache]
  python control/render_ops.py deploy --hook-url https://api.render.com/deploy/srv-...?key=...
  python control/render_ops.py set-env --service-id srv-xxxx --key PUSH_SUB_JSON --from-env NEW_PUSH_SUB_JSON
  python control/render_ops.py list-routes --service-id srv-xxxx
  python control/render_ops.py add-route --service-id srv-xxxx --type rewrite --source /v1/* --destination https://relay.example/v1/*
  python control/render_ops.py rollback --service-id srv-xxxx --deploy-id dep-xxxx

Never print secret values. set-env reads the value from an environment variable
(--from-env) so it does not land in shell history.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

API = "https://api.render.com/v1"


def call(method: str, path: str, body=None, token: str | None = None, ok=(200, 201, 202, 204)):
    token = token or os.environ.get("RENDER_API_KEY", "").strip()
    if not token:
        raise SystemExit("RENDER_API_KEY is not set")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "ai-factory-control",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            if resp.status not in ok:
                raise SystemExit(f"Render API {method} {path}: HTTP {resp.status} {raw[:300]}")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"Render API {method} {path} failed: HTTP {exc.code} {detail}") from None


def trigger_hook(url: str) -> None:
    req = urllib.request.Request(url, method="POST", data=b"")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"deploy hook accepted: HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"deploy hook failed: HTTP {exc.code}") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="control/render_ops.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-services")

    p = sub.add_parser("status")
    p.add_argument("--service-id", required=True)

    p = sub.add_parser("deploys")
    p.add_argument("--service-id", required=True)

    p = sub.add_parser("deploy")
    p.add_argument("--service-id", default=None)
    p.add_argument("--commit", default=None)
    p.add_argument("--clear-cache", action="store_true")
    p.add_argument("--hook-url", default=None, help="use a deploy hook instead of the API key")

    p = sub.add_parser("set-env")
    p.add_argument("--service-id", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--from-env", required=True, help="name of the local env var that holds the value")

    p = sub.add_parser("list-routes")
    p.add_argument("--service-id", required=True)

    p = sub.add_parser("add-route")
    p.add_argument("--service-id", required=True)
    p.add_argument("--type", choices=["redirect", "rewrite"], default="rewrite")
    p.add_argument("--source", required=True, help="path pattern, e.g. /v1/*")
    p.add_argument("--destination", required=True, help="path or full URL, e.g. https://relay.example/v1/*")

    p = sub.add_parser("rollback")
    p.add_argument("--service-id", required=True)
    p.add_argument("--deploy-id", required=True)

    args = parser.parse_args(argv)

    if args.cmd == "list-services":
        rows = call("GET", "/services?limit=50") or []
        for item in rows:
            svc = item.get("service", item)
            print(f"{svc.get('id')}  {svc.get('type','?'):<12} {svc.get('name')}  {svc.get('serviceDetails', {}).get('url') or ''}")
    elif args.cmd == "status":
        svc = call("GET", f"/services/{args.service_id}")
        info = {
            "id": svc.get("id"),
            "name": svc.get("name"),
            "type": svc.get("type"),
            "suspended": svc.get("suspended"),
            "autoDeploy": svc.get("autoDeploy"),
            "url": (svc.get("serviceDetails") or {}).get("url"),
        }
        print(json.dumps(info, indent=2))
    elif args.cmd == "deploys":
        rows = call("GET", f"/services/{args.service_id}/deploys?limit=10") or []
        for item in rows:
            d = item.get("deploy", item)
            print(f"{d.get('id')}  {d.get('status'):<10} {d.get('createdAt')}  commit={(d.get('commit') or {}).get('id', '-')[:10]}")
    elif args.cmd == "deploy":
        hook = args.hook_url or os.environ.get("RENDER_DEPLOY_HOOK")
        if hook:
            trigger_hook(hook)
        else:
            if not args.service_id:
                raise SystemExit("give --service-id or --hook-url / RENDER_DEPLOY_HOOK")
            body: dict = {}
            if args.commit:
                body["commitId"] = args.commit
            if args.clear_cache:
                body["clearCache"] = "clear"
            res = call("POST", f"/services/{args.service_id}/deploys", body)
            res = res if isinstance(res, dict) else {}
            print(json.dumps({"deploy_id": res.get("id"), "status": res.get("status") or "requested"}))
    elif args.cmd == "set-env":
        value = os.environ.get(args.from_env)
        if not value:
            raise SystemExit(f"local env var {args.from_env} is empty or not set")
        call("PUT", f"/services/{args.service_id}/env-vars/{args.key}", {"value": value})
        print(f"env var {args.key} updated. Render does NOT redeploy automatically; trigger a deploy next.")
    elif args.cmd == "list-routes":
        rows = call("GET", f"/services/{args.service_id}/routes?limit=100") or []
        for item in rows:
            route = item.get("route", item)
            print(f"{route.get('priority')}  {route.get('type'):<8} {route.get('source')} -> {route.get('destination')}")
    elif args.cmd == "add-route":
        res = call("POST", f"/services/{args.service_id}/routes", {
            "type": args.type,
            "source": args.source,
            "destination": args.destination,
        }, ok=(201, 200))
        print(json.dumps(res, indent=2))
    elif args.cmd == "rollback":
        call("POST", f"/services/{args.service_id}/rollbacks", {"deployId": args.deploy_id})
        print("rollback requested")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
