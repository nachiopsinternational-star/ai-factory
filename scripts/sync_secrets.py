"""Provision GitHub Actions secrets from your machine. Never prints secret values.

Auth:   GH_PAT (env)       -- classic or fine-grained PAT. NEVER pass it as an argument.
Repo:   GITHUB_REPO (env)  -- owner/repo, or use --repo owner/repo.

Dependency: PyNaCl (libsodium sealed boxes), needed only when writing secrets:
    pip install "PyNaCl>=1.5"
(--dry-run, --verify, --checklist do not need PyNaCl.)

Usage:
    export GH_PAT=...            # set in your shell only, never commit
    export GITHUB_REPO=owner/repo

    python scripts/sync_secrets.py --checklist
    python scripts/sync_secrets.py --dry-run --from-file .secrets.local.json
    python scripts/sync_secrets.py --from-file .secrets.local.json      # writes all known names
    python scripts/sync_secrets.py --from-env --groups api              # values from env vars of same name
    python scripts/sync_secrets.py --interactive --groups relay         # hidden prompt per name
    python scripts/sync_secrets.py --verify                             # names + presence only
    python scripts/sync_secrets.py --revoke OLD_SECRET_NAME --yes

Input JSON format: {"GROQ_API_KEY": "...", "RELAY_SECRET": "..."}.
Two keys for one provider go in NAME and NAME_BACKUP (e.g. GROQ_API_KEY_BACKUP):
the router adds backups as extra fallback deployments.
Keep that file out of git (.secrets.local.json is git-ignored).

How it works: GET /repos/{repo}/actions/secrets/public-key, encrypt each value
with a libsodium sealed box, PUT /repos/{repo}/actions/secrets/{name}.
Secret values are write-only in GitHub: --verify only lists names.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"

GROUPS: dict[str, list[str]] = {
    "api": [
        "POLLINATIONS_API_KEY",
        "HMS_API_KEY",
        "KILO_API_KEY",
        "XKIRO_API_KEY",
        "NARAROUTER_API_KEY",
        "AIHUBMIX_API_KEY",
        "REQUESTY_API_KEY",
        "CEREBRAS_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEY_BACKUP",
        "NVIDIA_NIM_API_KEY",
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_API_KEY_BACKUP",
        "MISTRAL_API_KEY",
        "FREEBUFF_API_KEY",
        "OPENCODEINTERPRETER_API_KEY",
        "OPENCODE_API_KEY",
        "ZAI_API_KEY",
        "ZAI_API_KEY_BACKUP",
        "CLOUDFLARE_API_KEY",
    ],
    "cli": ["CLI_OAUTH_JSON"],
    "relay": [
        "RELAY_URL",
        "RELAY_SECRET",
        "VAPID_PRIVATE_KEY",
        "VAPID_PUBLIC_KEY",
        "PUSH_SUB_JSON",
    ],
    "control": [
        "RENDER_API_KEY",
        "RENDER_DEPLOY_HOOK",
        "SUPABASE_ACCESS_TOKEN",
        "SUPABASE_PROJECT_REF",
    ],
}

CHECKLIST = """Safe rotation / revocation checklist
=====================================
Rotate one credential at a time; never paste a secret into chat, an issue, or a commit.

1. Before writing
   - [ ] Use a fine-grained PAT limited to this repo (Secrets read/write, Metadata read).
         Classic PATs with 'repo' + 'workflow' are account-wide: rotate them often.
   - [ ] Put values in .secrets.local.json (git-ignored) or type them at the hidden prompt.
   - [ ] Run: python scripts/sync_secrets.py --dry-run --from-file .secrets.local.json
   - [ ] Run: python scripts/sync_secrets.py --checklist
2. Write and verify (values are never printed)
   - [ ] python scripts/sync_secrets.py --from-file .secrets.local.json
   - [ ] python scripts/sync_secrets.py --verify
   - [ ] Check logs: no value appears. Only names and status appear.
3. Rotate a provider key (e.g. GROQ_API_KEY)
   - [ ] Create the new key at the provider console.
   - [ ] Sync the single secret: python scripts/sync_secrets.py --from-env --groups api
         (set only the rotated env var in the shell before running).
   - [ ] Re-run a pipeline job to confirm the router uses it.
   - [ ] Revoke the old key at the provider console.
4. Rotate relay / push secrets
   - [ ] RELAY_SECRET: generate new (openssl rand -hex 32), sync it, then update Render env
         and redeploy the relay, then re-enter it in the PWA.
   - [ ] VAPID keys: generate a new pair. Sync VAPID_PRIVATE_KEY and VAPID_PUBLIC_KEY,
         update Render env, rebuild/redeploy the PWA with the new public key.
         Old push subscriptions become invalid: press Enable Push again and re-sync PUSH_SUB_JSON.
   - [ ] PUSH_SUB_JSON: replace in Render env, redeploy the relay.
5. Revoke a GitHub secret or a leaked token
   - [ ] Leaked PAT: delete it in GitHub Settings -> Developer settings -> Tokens.
         Create a replacement, update GH_PAT locally, then re-run --verify.
   - [ ] Leaked secret value: rotate it at the source first, sync the new value,
         then remove old names: python scripts/sync_secrets.py --revoke OLD_NAME --yes
   - [ ] Remove the leaked value from local files (.secrets.local.json) and local env.
   - [ ] If it reached git: rotate first; history rewrite alone does not unpublish a public repo.
6. CLI_OAUTH_JSON
   - [ ] Store only as a GitHub Actions secret. Jobs write it to /tmp/agent-auth (0600).
   - [ ] Never add it to checkpoints, artifacts, workflow logs, or repo files.
   - [ ] Rotate by re-running the CLI login, updating the secret, and verifying no old copy remains.
"""


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "[redacted]") if token else text


def _mask(value: str) -> str:
    return f"set ({len(value)} chars)" if value else "empty"


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-factory-secret-sync",
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, token: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers=_headers(token))
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"GitHub API {method} {path} failed: HTTP {exc.code} {_scrub(detail, token)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"GitHub API unreachable: {_scrub(str(exc), token)}") from None


def pat_warnings(token: str, live: bool = False) -> list[str]:
    warnings: list[str] = []
    if token.startswith("github_pat_"):
        warnings.append(
            "fine-grained PAT: confirm it is limited to this repo and needs only "
            "'Secrets' read/write and 'Metadata' read (plus optional 'Actions' read)."
        )
    elif token[:4] in ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"):
        warnings.append(
            "classic PAT detected: classic tokens are account-wide and often carry "
            "'repo' and 'workflow' (full code and workflow write). Prefer a fine-grained, "
            "repo-scoped PAT, and revoke this token (or rotate it) when you are done."
        )
    else:
        warnings.append("unknown token format: cannot classify scopes; prefer a fine-grained, repo-scoped PAT.")

    if live:
        try:
            _, headers, _ = _request("GET", "/", token)
            scopes = [s.strip() for s in (headers.get("x-oauth-scopes") or "").split(",") if s.strip()]
            broad = sorted(
                set(scopes)
                & {"repo", "workflow", "admin:org", "admin:public_key", "admin:repo_hook", "delete_repo", "gist", "write:packages", "user"}
            )
            if broad:
                warnings.append("this token has broad permissions: " + ", ".join(broad))
            elif not scopes and not token.startswith("github_pat_"):
                warnings.append("could not read OAuth scopes from GitHub; check the token permissions by hand.")
        except RuntimeError as exc:
            warnings.append(f"could not read token scopes live: {exc}")
    return warnings


def print_warnings(warnings: list[str]) -> None:
    for w in warnings:
        print(f"WARN  {w}")


def selected_names(groups_arg: str | None) -> list[str]:
    if not groups_arg or groups_arg == "all":
        selected = list(GROUPS)
    else:
        selected = [g.strip() for g in groups_arg.split(",") if g.strip()]
        bad = [g for g in selected if g not in GROUPS]
        if bad:
            raise SystemExit(f"unknown group(s): {', '.join(bad)}. Use: all, {', '.join(GROUPS)}")
    names: list[str] = []
    for group in selected:
        names.extend(GROUPS[group])
    return names


def collect_values(args, names: list[str]) -> dict[str, str]:
    allowed = {n for g in GROUPS.values() for n in g}
    values: dict[str, str] = {}

    if args.from_file:
        path = Path(args.from_file)
        if not path.is_file():
            raise SystemExit(f"input file not found: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"input file is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise SystemExit("input JSON must be an object of NAME -> value")
        for key, value in data.items():
            if key not in allowed:
                print(f"WARN  ignoring unknown secret name: {key}")
                continue
            if key in names and value not in (None, ""):
                values[key] = str(value)

    if args.from_env:
        for name in names:
            value = os.environ.get(name, "")
            if value != "":
                values[name] = value

    if args.interactive:
        print("Type each value (hidden). Press Enter to skip.")
        for name in names:
            if name in values:
                continue
            value = getpass.getpass(f"{name}: ")
            if value != "":
                values[name] = value

    return values


def target_repo(args) -> str:
    repo = (args.repo or os.environ.get("GITHUB_REPO") or os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if repo.count("/") != 1:
        raise SystemExit("set GITHUB_REPO=owner/repo or pass --repo owner/repo")
    return repo


def get_token() -> str:
    token = os.environ.get("GH_PAT", "").strip()
    if not token:
        raise SystemExit("GH_PAT is not set. Export it in your shell; never pass it as an argument.")
    return token


def encrypt_secret(public_key_b64: str, value: str) -> str:
    try:
        from nacl.public import PublicKey, SealedBox
    except ImportError:
        raise SystemExit("PyNaCl is required to write secrets: pip install \"PyNaCl>=1.5\"") from None
    box = SealedBox(PublicKey(base64.b64decode(public_key_b64)))
    return base64.b64encode(box.encrypt(value.encode("utf-8"))).decode("ascii")


def list_secret_names(repo: str, token: str) -> set[str]:
    names: set[str] = set()
    for page in range(1, 21):
        _, _, data = _request("GET", f"/repos/{repo}/actions/secrets?per_page=100&page={page}", token)
        batch = (data or {}).get("secrets", [])
        names.update(s["name"] for s in batch)
        if len(batch) < 100:
            break
    return names


def cmd_verify(repo: str, token: str) -> int:
    names = list_secret_names(repo, token)
    known = [n for g in GROUPS.values() for n in g]
    print(f"Secrets in {repo} (names only, {len(names)} total):")
    for name in known:
        print(f"  {'PRESENT' if name in names else 'missing':<8} {name}")
    extra = sorted(names - set(known))
    for name in extra:
        print(f"  {'PRESENT' if True else '':<8} {name}  (not in the known list)")
    present = sum(1 for n in known if n in names)
    print(f"Known secrets present: {present}/{len(known)}")
    return 0


def cmd_sync(args, repo: str, token: str, values: dict[str, str]) -> int:
    if not values:
        print("No secret values supplied. Nothing to sync.")
        return 0
    print_warnings(pat_warnings(token, live=True))

    _, _, info = _request("GET", f"/repos/{repo}", token)
    if info.get("private") is False:
        print("INFO  repo is public. Actions secrets stay write-only; never echo values in workflow logs.")

    _, _, key = _request("GET", f"/repos/{repo}/actions/secrets/public-key", token)
    key_id, pub = key.get("key_id"), key.get("key")
    if not key_id or not pub:
        raise SystemExit("GitHub returned no public key for this repo")

    failed = 0
    for name, value in values.items():
        try:
            encrypted = encrypt_secret(pub, value)
            _request("PUT", f"/repos/{repo}/actions/secrets/{name}", token, {"encrypted_value": encrypted, "key_id": key_id})
            print(f"upserted {name}: {_mask(value)}")
        except RuntimeError as exc:
            failed += 1
            print(f"FAILED   {name}: {_scrub(str(exc), token)}")
    print(f"Done: {len(values) - failed} upserted, {failed} failed.")
    cmd_verify(repo, token)
    return 1 if failed else 0


def cmd_dry_run(repo: str, values: dict[str, str], names: list[str]) -> int:
    print(f"DRY RUN for {repo}: no network call, nothing is written.")
    token = os.environ.get("GH_PAT", "").strip()
    if token:
        print_warnings(pat_warnings(token, live=False))
    else:
        print("INFO  GH_PAT is not set. A real run needs it.")
    print("Plan (names only; values are never printed):")
    for name in names:
        if name in values:
            print(f"  would upsert  {name:<30} {_mask(values[name])}")
        else:
            print(f"  skip (no value) {name}")
    return 0


def cmd_revoke(repo: str, token: str, name: str, yes: bool) -> int:
    if name not in {n for g in GROUPS.values() for n in g} and not name.replace("_", "").isalnum():
        raise SystemExit("refusing: invalid secret name")
    if not yes:
        print(f"Would delete secret {name} in {repo}. Re-run with --yes to confirm.")
        return 0
    _request("DELETE", f"/repos/{repo}/actions/secrets/{name}", token)
    print(f"deleted {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/sync_secrets.py", formatter_class=argparse.RawDescriptionHelpFormatter, description=__doc__)
    parser.add_argument("--repo", default=None, help="owner/repo (default: GITHUB_REPO env)")
    parser.add_argument("--from-file", default=None, help="JSON file with NAME -> value (keep it git-ignored)")
    parser.add_argument("--from-env", action="store_true", help="read values from env vars with the same names")
    parser.add_argument("--interactive", action="store_true", help="hidden prompt per secret name")
    parser.add_argument("--groups", default="all", help="all, or a comma list of: " + ", ".join(GROUPS))
    parser.add_argument("--dry-run", action="store_true", help="show the plan; no network, no writes")
    parser.add_argument("--verify", action="store_true", help="list secret names and presence only")
    parser.add_argument("--revoke", default=None, metavar="NAME", help="delete one secret by name")
    parser.add_argument("--yes", action="store_true", help="confirm --revoke")
    parser.add_argument("--checklist", action="store_true", help="print the rotation and revocation checklist")
    args = parser.parse_args(argv)

    if args.checklist:
        print(CHECKLIST)
        return 0

    repo = target_repo(args)
    names = selected_names(args.groups)
    token = os.environ.get("GH_PAT", "").strip()

    try:
        if args.revoke:
            token = get_token()
            return cmd_revoke(repo, token, args.revoke, args.yes)
        if args.verify:
            token = get_token()
            print_warnings(pat_warnings(token, live=True))
            return cmd_verify(repo, token)

        if not (args.from_file or args.from_env or args.interactive):
            print("No input selected. Use --from-file, --from-env, or --interactive (see --help).")
            return 2
        values = collect_values(args, names)
        if args.dry_run:
            return cmd_dry_run(repo, values, names)
        token = get_token()
        return cmd_sync(args, repo, token, values)
    except RuntimeError as exc:
        print(f"error: {_scrub(str(exc), token)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
