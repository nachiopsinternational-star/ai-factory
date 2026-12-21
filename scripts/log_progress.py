"""Append a progress entry to PROGRESS.md.

Usage:
  python scripts/log_progress.py --task-id T --status done --command "TASK: ..." --summary "..."
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", default="")
    parser.add_argument("--status", default="done")
    parser.add_argument("--command", default="")
    parser.add_argument("--summary", default="")
    parser.add_argument("--file", default="PROGRESS.md")
    args = parser.parse_args()

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    line = f"- {stamp} | {args.task_id or '-'} | {args.status} | {args.command[:120]} | {args.summary[:200]}\n"

    path = Path(args.file)
    if not path.exists():
        path.write_text("# Progress\n\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
    print("logged:", line.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY