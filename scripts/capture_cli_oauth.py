"""Package local CLI OAuth credentials into a git-ignored secrets file.

Reads only the documented CLI config paths and never prints values:
  - ~/.gemini/oauth_creds.json          -> blob["gemini_cli"]
  - <FREEBUFF_CONFIG_DIR or ~/.config/manicode>/*.json
                                        -> blob["freebuff"] = {file name: text}

The output file (default .secrets.cli.json) is git-ignored and holds
{"CLI_OAUTH_JSON": "<json string>"} so scripts/sync_secrets.py can upload it:

  python scripts/sync_secrets.py --from-file .secrets.cli.json --groups cli
  rm -f .secrets.cli.json

Interactive sign-in must be done by the account owner in their own browser:
  gemini                      -> Sign in with Google
  freebuff login              -> finish sign-in, auth is stored in ~/.config/manicode
"""
from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path


def build_blob(freebuff_dir: Path | None = None) -> dict:
    home = Path.home()
    blob: dict = {}

    gem = home / ".gemini" / "oauth_creds.json"
    if gem.is_file():
        try:
            blob["gemini_cli"] = json.loads(gem.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    fb_dir = freebuff_dir or Path(os.environ.get("FREEBUFF_CONFIG_DIR") or (home / ".config" / "manicode"))
    files: dict[str, str] = {}
    if fb_dir.is_dir():
        # Only top-level JSON files; skip project history and binary helpers.
        for path in sorted(fb_dir.glob("*.json")):
            if not path.is_file():
                continue
            try:
                files[path.name] = path.read_text(encoding="utf-8", errors="replace")[:200000]
            except OSError:
                continue
    if files:
        blob["freebuff"] = files
    return blob


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/capture_cli_oauth.py")
    parser.add_argument("--out", default=".secrets.cli.json")
    parser.add_argument("--freebuff-dir", default=None)
    args = parser.parse_args(argv)

    blob = build_blob(Path(args.freebuff_dir) if args.freebuff_dir else None)
    sections = sorted(blob)
    freebuff_files = sorted((blob.get("freebuff") or {}).keys())
    print("sections:", ", ".join(sections) if sections else "(none)")
    if freebuff_files:
        print("freebuff files:", ", ".join(freebuff_files))
    if not blob:
        print("No CLI OAuth files found. Run 'gemini' and/or 'freebuff login' in your own browser first.")
        return 1

    out = Path(args.out)
    data = {"CLI_OAUTH_JSON": json.dumps(blob)}
    out.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.chmod(out, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    print(f"wrote {out} (git-ignored; values not printed)")
    if "freebuff" not in blob:
        print("note: no freebuff section yet. Run 'freebuff login' interactively, then run this script again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
