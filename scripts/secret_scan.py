"""Scan the working tree for leaked secrets. Exit 1 when a match is found.

Usage: python scripts/secret_scan.py
Scans tracked-looking text files, skipping .git, .freebuff, .venv, node_modules.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".freebuff", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"}
SKIP_FILES = {".env"}  # .env is local only and must be git-ignored; do not read it
TEXT_SUFFIXES = {".py", ".yml", ".yaml", ".json", ".md", ".html", ".js", ".txt", ".sql", ".example", ".sh", ""}
MAX_BYTES = 400_000

PATTERNS = [
    ("GitHub classic token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("Supabase PAT", re.compile(r"\bsbp_[a-f0-9]{20,}\b")),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("Groq key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("Render API key", re.compile(r"\brnd_[A-Za-z0-9]{16,}\b")),
    ("Cloudflare API token", re.compile(r"\bcf(?:ut|at|k)_[A-Za-z0-9]{20,}\b")),
    ("Z.ai / BigModel API key", re.compile(r"\b[a-f0-9]{32}\.[A-Za-z0-9]{20,}\b")),
    ("Mistral API key", re.compile(r"\bmstrl_[A-Za-z0-9_-]{20,}\b")),
    ("OpenRouter key", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{20,}\b")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Render deploy hook", re.compile(r"https://api\.render\.com/deploy/srv-[A-Za-z0-9-]+\?key=[A-Za-z0-9]+")),
    ("JWT-like service key", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\b")),
]

# Placeholder names that are fine to mention in docs/templates.
ALLOW_MARKERS = ("YOUR_", "example", "xxxx", "PLACEHOLDER", "<")


def main() -> int:
    findings: list[str] = []
    for path in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file() or path.name in SKIP_FILES or path.name.startswith(".secrets."):
            continue  # local, git-ignored secret inputs are not part of the tree
        if path.suffix not in TEXT_SUFFIXES and path.name not in {"CODEOWNERS", ".gitignore"}:
            continue
        if path.stat().st_size > MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            for label, rx in PATTERNS:
                for match in rx.finditer(line):
                    snippet = match.group(0)
                    if any(marker in snippet for marker in ALLOW_MARKERS):
                        continue
                    rel = path.relative_to(ROOT).as_posix()
                    findings.append(f"{rel}:{line_no}: possible {label} ({snippet[:8]}...)")
    if findings:
        for f in findings:
            print(f"LEAK  {f}")
        print(f"\n{len(findings)} possible secret(s) found. Remove them and rotate the credential.")
        return 1
    print("Secret scan OK: no token patterns found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
