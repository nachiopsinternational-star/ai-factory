"""Supabase control plane via the Management API (standard library only).

Auth: SUPABASE_ACCESS_TOKEN (env) -- scoped personal access token.
      Project ref in SUPABASE_PROJECT_REF (env).

Least-privilege scopes for the token:
  - query --read-only      -> database read permission
  - query (write), migrate -> database_write / database_migrations_write
  - buckets                -> storage read
Never put the project service_role key in GitHub. It bypasses row level
security and must stay server-side only.

Examples:
  python control/supabase_ops.py query --sql "select count(*) from public.jobs" --read-only
  python control/supabase_ops.py migrate --file supabase/migrations/202612210001_init.sql --name init
  python control/supabase_ops.py rollback --version 202612210001
  python control/supabase_ops.py buckets
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.supabase.com/v1"
ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "supabase" / "migrations"
DESTRUCTIVE_RE = re.compile(r"\b(drop\s+(table|schema|column|policy)|truncate|delete\s+from)\b", re.I)


def _token() -> str:
    token = os.environ.get("SUPABASE_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("SUPABASE_ACCESS_TOKEN is not set")
    return token


def _ref(required: bool = True) -> str:
    ref = os.environ.get("SUPABASE_PROJECT_REF", "").strip()
    if required and not ref:
        raise SystemExit("SUPABASE_PROJECT_REF is not set")
    return ref


def call(method: str, path: str, body=None, ok=(200, 201, 204)):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/json",
            "User-Agent": "ai-factory-control",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            if resp.status not in ok:
                raise SystemExit(f"Supabase API {method} {path}: HTTP {resp.status} {raw[:300]}")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"Supabase API {method} {path} failed: HTTP {exc.code} {detail}") from None


def _migration_file(path_text: str) -> Path:
    path = Path(path_text)
    if not path.is_absolute():
        path = ROOT / path
    try:
        path.resolve().relative_to(MIGRATIONS.resolve())
    except ValueError:
        raise SystemExit(f"refusing: migration file must live under supabase/migrations/ ({path})") from None
    if path.suffix != ".sql" or not path.is_file():
        raise SystemExit(f"refusing: not a .sql file: {path}")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="control/supabase_ops.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("query")
    p.add_argument("--sql", default=None)
    p.add_argument("--file", default=None)
    p.add_argument("--read-only", action="store_true")

    p = sub.add_parser("migrate")
    p.add_argument("--file", required=True)
    p.add_argument("--name", default="migration")
    p.add_argument("--allow-destructive", action="store_true")

    p = sub.add_parser("rollback")
    p.add_argument("--version", required=True, help="migration version prefix (timestamp), rolled back with >= match")

    sub.add_parser("buckets")
    sub.add_parser("projects")

    args = parser.parse_args(argv)

    if args.cmd == "query":
        sql = args.sql
        if args.file:
            sql = Path(args.file).read_text(encoding="utf-8")
        if not sql:
            raise SystemExit("give --sql or --file")
        ref = _ref()
        res = call(
            "POST",
            f"/projects/{ref}/database/query",
            {"query": sql, "read_only": bool(args.read_only)},
        )
        print(json.dumps(res, indent=2)[:8000])
    elif args.cmd == "migrate":
        path = _migration_file(args.file)
        sql = path.read_text(encoding="utf-8")
        if DESTRUCTIVE_RE.search(sql) and not args.allow_destructive:
            raise SystemExit(
                "refusing: migration contains DROP/TRUNCATE/DELETE. "
                "Review it, then re-run with --allow-destructive."
            )
        ref = _ref()
        res = call("POST", f"/projects/{ref}/database/migrations", {"query": sql, "name": args.name})
        print(json.dumps(res, indent=2)[:4000])
    elif args.cmd == "rollback":
        if not re.match(r"^\d{6,}$", args.version):
            raise SystemExit("--version must be a numeric migration version prefix")
        ref = _ref()
        res = call("DELETE", f"/projects/{ref}/database/migrations?{urllib.parse.urlencode({'gte': args.version})}")
        print(json.dumps(res, indent=2)[:4000])
    elif args.cmd == "buckets":
        ref = _ref()
        res = call("GET", f"/projects/{ref}/storage/buckets")
        for b in res or []:
            print(f"{b.get('name')}  public={b.get('public')}  id={b.get('id')}")
    elif args.cmd == "projects":
        res = call("GET", "/projects")
        for proj in res or []:
            print(f"{proj.get('ref')}  {proj.get('name')}  {proj.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
