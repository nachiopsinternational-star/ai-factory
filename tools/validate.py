"""Validate the tools registry and run tool tests in a sandbox.

Usage (from repo root):
  python tools/validate.py              # structural + static checks
  python tools/validate.py --run-tests  # also run each tool's test script

Rules enforced here:
- every registered tool is a folder under tools/<name>/ with tool.yaml
- manifest name/status matches registry.json
- secrets must be empty; tools never receive repository secrets
- permissions limited to fs:read:repo and fs:write:workspace
- network: true requires a written justification
- static scan blocks shell exec, eval/exec, cloud metadata address, secret names
- network libraries require network: true

This validator is a guardrail, not a sandbox. Real isolation comes from running
tool tests in a workflow with no secrets and a read-only token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
REGISTRY = TOOLS / "registry.json"

EXCLUDED_DIRS = {"template", "__pycache__"}
ALLOWED_PERMS = {"fs:read:repo", "fs:write:workspace"}
REQUIRED_FIELDS = [
    "name",
    "version",
    "status",
    "description",
    "entrypoint",
    "permissions",
    "network",
    "secrets",
    "tests",
]

FORBIDDEN = [
    (r"\bos\.system\s*\(", "os.system"),
    (r"\bsubprocess\b", "subprocess"),
    (r"\beval\s*\(", "eval()"),
    (r"\bexec\s*\(", "exec()"),
    (r"__import__\s*\(", "__import__()"),
    (r"\bshutil\.rmtree\b", "shutil.rmtree"),
    (r"\bos\.remove\b|\bos\.unlink\b|\bos\.rmdir\b", "file deletion"),
    (r"169\.254\.169\.254", "cloud metadata address"),
    (r"\bsocket\b", "raw socket"),
    (r"\bctypes\b", "ctypes"),
]

SECRET_MARKERS = [
    "GITHUB_TOKEN",
    "RELAY_SECRET",
    "SUPABASE_",
    "VAPID_",
    "RENDER_API_KEY",
    "LITELLM_MASTER_KEY",
    "_API_KEY",
    "SERVICE_ROLE",
    "ghp_",
    "github_pat_",
    "sbp_",
]

NETWORK_RE = re.compile(r"\b(urllib|requests|httpx|aiohttp|http\.client)\b")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")


def _inside(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def validate_tool(entry: dict, errors: list[str], warnings: list[str]) -> Path | None:
    name = entry.get("name", "")
    if not NAME_RE.match(name):
        errors.append(f"registry: bad tool name '{name}'")
        return None
    expected_dir = TOOLS / name
    if entry.get("path") != f"tools/{name}":
        errors.append(f"{name}: path must be 'tools/{name}'")
    if not expected_dir.is_dir():
        errors.append(f"{name}: folder {expected_dir} does not exist")
        return None

    manifest_path = expected_dir / "tool.yaml"
    if not manifest_path.is_file():
        errors.append(f"{name}: missing tool.yaml")
        return None
    try:
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        errors.append(f"{name}: tool.yaml is not valid YAML: {exc}")
        return None

    for field in REQUIRED_FIELDS:
        if field not in manifest:
            errors.append(f"{name}: tool.yaml missing '{field}'")

    if manifest.get("name") != name:
        errors.append(f"{name}: manifest name '{manifest.get('name')}' != registry name")
    if manifest.get("status") not in ("proposed", "registered"):
        errors.append(f"{name}: status must be 'proposed' or 'registered'")
    elif manifest.get("status") != entry.get("status"):
        errors.append(f"{name}: registry status '{entry.get('status')}' != manifest status '{manifest.get('status')}'")
    if not str(manifest.get("description", "")).strip():
        errors.append(f"{name}: description is empty")

    perms = manifest.get("permissions")
    if not isinstance(perms, list) or any(p not in ALLOWED_PERMS for p in perms):
        errors.append(f"{name}: permissions must be a list drawn from {sorted(ALLOWED_PERMS)}")

    secrets = manifest.get("secrets")
    if secrets != []:
        errors.append(f"{name}: secrets must be [] (tools never receive secrets)")

    network = manifest.get("network")
    if not isinstance(network, bool):
        errors.append(f"{name}: network must be true or false")
    elif network and not str(manifest.get("justification", "")).strip():
        errors.append(f"{name}: network: true requires a non-empty 'justification'")

    for key in ("entrypoint", "tests"):
        rel = manifest.get(key)
        if not isinstance(rel, str) or not rel:
            continue
        target = expected_dir / rel
        if not _inside(expected_dir, target):
            errors.append(f"{name}: {key} '{rel}' escapes the tool folder")
        elif not target.is_file():
            errors.append(f"{name}: {key} file '{rel}' does not exist")

    for py in expected_dir.rglob("*.py"):
        try:
            text = py.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"{name}: {py.name} is not UTF-8 text")
            continue
        rel = py.relative_to(expected_dir)
        for pattern, label in FORBIDDEN:
            if re.search(pattern, text):
                errors.append(f"{name}: {rel} uses forbidden construct: {label}")
        for marker in SECRET_MARKERS:
            if marker in text:
                errors.append(f"{name}: {rel} references secret marker '{marker}'")
        if NETWORK_RE.search(text) and network is not True:
            errors.append(f"{name}: {rel} imports a network library but network is false")
        if re.search(r"/eval/|/api/|/v1/", text) and network is not True:
            warnings.append(f"{name}: {rel} contains an API-like path but network is false")

    return expected_dir


def load_registry(errors: list[str]) -> list[dict]:
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"registry.json unreadable: {exc}")
        return []
    if data.get("schema_version") != 1:
        errors.append("registry.json: schema_version must be 1")
    tools = data.get("tools")
    if not isinstance(tools, list):
        errors.append("registry.json: 'tools' must be a list")
        return []
    names = [t.get("name") for t in tools]
    if len(names) != len(set(names)):
        errors.append("registry.json: duplicate tool names")
    return tools


def run_tests(dir_path: Path, manifest: dict) -> tuple[bool, str]:
    test_rel = manifest.get("tests")
    if not isinstance(test_rel, str) or not _inside(dir_path, dir_path / test_rel):
        return False, "bad tests path"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    try:
        proc = subprocess.run(
            [sys.executable, test_rel],
            cwd=str(dir_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False, "timeout after 60s"
    out = (proc.stdout + proc.stderr).strip()
    return proc.returncode == 0, out[-400:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-tests", action="store_true")
    args = parser.parse_args(argv)

    errors: list[str] = []
    warnings: list[str] = []
    entries = load_registry(errors)
    registered_dirs = {e.get("name") for e in entries}

    for entry in entries:
        validate_tool(entry, errors, warnings)

    for child in TOOLS.iterdir():
        if child.is_dir() and child.name not in EXCLUDED_DIRS and child.name not in registered_dirs:
            errors.append(f"tools/{child.name}: folder has no registry.json entry")

    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    if errors:
        print(f"\n{len(errors)} error(s). Registry is invalid.")
        return 1
    print(f"Registry OK: {len(entries)} tool(s).")

    if args.run_tests:
        failed = 0
        for entry in entries:
            dir_path = TOOLS / entry["name"]
            manifest = yaml.safe_load((dir_path / "tool.yaml").read_text(encoding="utf-8"))
            ok, out = run_tests(dir_path, manifest)
            print(f"{'PASS' if ok else 'FAIL'}  {entry['name']}" + (f"\n{out}" if not ok else ""))
            failed += 0 if ok else 1
        if failed:
            print(f"\n{failed} tool test(s) failed.")
            return 1
        print("All tool tests passed (no secrets in test environment).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
