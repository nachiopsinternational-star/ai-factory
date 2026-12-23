"""Load a task owner's connected GitHub/Render tokens into GITHUB_ENV.

Used by pipeline jobs. Reads checkpoint/checkpoint.json, asks the relay for the
user's connections (relay secret auth), masks the values, and exports
USER_GITHUB_TOKEN / USER_RENDER_API_KEY. Owner tasks keep using repo secrets.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

UID_RE = re.compile(r"^u-[a-f0-9]{12}$")


def main() -> int:
    cp_path = Path(sys.argv[1] if len(sys.argv) > 1 else "checkpoint/checkpoint.json")
    if not cp_path.exists():
        return 0
    try:
        cp = json.loads(cp_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    uid = str(cp.get("user_id") or "").strip() if isinstance(cp, dict) else ""
    if not UID_RE.match(uid):
        return 0
    relay = (os.environ.get("RELAY_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("RELAY_SECRET") or "").strip()
    if not relay or not secret:
        return 0
    req = urllib.request.Request(
        f"{relay}/internal/user-tokens/{uid}",
        headers={"Authorization": "Bearer " + secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except Exception as exc:  # noqa: BLE001
        print(f"warn: user tokens unavailable: {type(exc).__name__}", file=sys.stderr)
        return 0
    tokens = data.get("tokens") if isinstance(data, dict) else {}
    tokens = tokens if isinstance(tokens, dict) else {}
    pairs = {
        "USER_GITHUB_TOKEN": str(tokens.get("github") or "").strip(),
        "USER_RENDER_API_KEY": str(tokens.get("render") or "").strip(),
    }
    out_path = os.environ.get("GITHUB_ENV")
    if not out_path:
        return 0
    with open(out_path, "a", encoding="utf-8") as fh:
        for key, value in pairs.items():
            if not value:
                continue
            print(f"::add-mask::{value}")
            fh.write(f"{key}={value}\n")
    print("user tokens loaded: " + ", ".join(k for k, v in pairs.items() if v))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
