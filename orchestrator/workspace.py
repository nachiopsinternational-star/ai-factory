"""File edits and commits for the pipeline worker.

The worker model returns JSON edits. This module applies them to the checked-out
repository (the target repo at ``target/`` when TARGET_REPO is another repo,
otherwise the factory repo), commits them directly to the default branch of that
repository, and pushes. No separate agent branch or pull request is created.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
MAX_FILES = 20
MAX_FILE_CHARS = 200_000


def _target() -> str:
    return (os.environ.get("TARGET_REPO") or "").strip()


def _current() -> str:
    return (os.environ.get("GITHUB_REPOSITORY") or "").strip()


def workspace_root() -> Path:
    target, current = _target(), _current()
    if target and target.lower() != current.lower():
        return Path("target")
    return Path(".")


def repo_name() -> str:
    return _target() or _current()


def token() -> str:
    target, current = _target(), _current()
    if target and target.lower() != current.lower():
        return (os.environ.get("TARGET_REPO_TOKEN") or "").strip()
    return (os.environ.get("GITHUB_TOKEN") or "").strip()


def default_branch() -> str:
    """Name of the default branch of the workspace repo (usually main)."""
    repo, tok = repo_name(), token()
    if repo and tok:
        info = _api("GET", f"/repos/{repo}", None, tok)
        if isinstance(info, dict) and info.get("default_branch"):
            return str(info["default_branch"])
    # Git fallback for an already-checked-out repo.
    try:
        import subprocess
        proc = subprocess.run(
            ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
            capture_output=True, text=True, timeout=10,
            cwd=str(workspace_root()),
        )
        if proc.returncode == 0:
            ref = proc.stdout.strip()
            if ref.startswith("refs/remotes/origin/"):
                return ref[len("refs/remotes/origin/"):]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "main"


def _safe_rel(path: object) -> str | None:
    raw = str(path or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/"):
        return None
    if len(raw) > 300:
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(p == ".git" for p in parts):
        return None
    if parts[-1] == ".env" or parts[-1].startswith(".env.") and parts[-1] != ".env.example":
        return None
    return "/".join(parts)


def apply_edits(root: Path | str, data: object) -> dict:
    """Apply {"files": [{"path", "content"}], "deletes": ["path"]} under root."""
    if not isinstance(data, dict):
        return {"ok": False, "changed": [], "errors": ["edits must be a JSON object"]}
    if not data.get("files") and not data.get("edits") and any(k in data for k in ("path", "content", "find", "replace", "append")):
        data = {"files": [{k: data[k] for k in ("path", "content", "find", "replace", "append", "delete") if k in data}], "deletes": data.get("deletes")}
    files = data.get("files") or data.get("edits") or []
    deletes = data.get("deletes") or []
    if not isinstance(files, list) or not isinstance(deletes, list):
        return {"ok": False, "changed": [], "errors": ["files and deletes must be lists"]}
    if len(files) + len(deletes) > MAX_FILES:
        return {"ok": False, "changed": [], "errors": [f"too many changes (max {MAX_FILES})"]}

    base = Path(root).resolve()
    changed: list[str] = []
    errors: list[str] = []
    for item in files:
        if not isinstance(item, dict):
            errors.append("file entry is not an object")
            continue
        rel = _safe_rel(item.get("path"))
        if not rel:
            errors.append(f"unsafe path: {str(item.get('path'))[:80]}")
            continue
        if base.name == "target" and rel.startswith("target/"):
            rel = rel[len("target/"):]
        dest = (base / rel).resolve()
        if base not in dest.parents:
            errors.append(f"{rel}: escapes repo root")
            continue
        content = item.get("content")
        find = item.get("find")
        replace = item.get("replace")
        append = item.get("append")
        try:
            if item.get("delete") is True:
                if dest.is_file():
                    dest.unlink()
                    if rel not in changed:
                        changed.append(rel)
            elif isinstance(content, str):
                if len(content) > MAX_FILE_CHARS:
                    errors.append(f"{rel}: content too large")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
                if rel not in changed:
                    changed.append(rel)
            elif isinstance(find, str) and isinstance(replace, str):
                if not dest.is_file():
                    errors.append(f"{rel}: file does not exist for find/replace")
                    continue
                current = dest.read_text(encoding="utf-8", errors="replace")
                if find not in current:
                    errors.append(f"{rel}: find text not found in current file")
                    continue
                dest.write_text(current.replace(find, replace, 1), encoding="utf-8")
                if rel not in changed:
                    changed.append(rel)
            elif isinstance(append, str):
                if len(append) > MAX_FILE_CHARS:
                    errors.append(f"{rel}: append text too large")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, "a", encoding="utf-8") as fh:
                    fh.write(append)
                if rel not in changed:
                    changed.append(rel)
            else:
                errors.append(f"{rel}: give content, find+replace, append, or delete")
        except OSError as exc:
            errors.append(f"{rel}: {exc}")

    for item in deletes:
        rel = _safe_rel(item if isinstance(item, str) else "")
        if not rel:
            errors.append(f"unsafe delete path: {str(item)[:80]}")
            continue
        dest = (base / rel).resolve()
        if base not in dest.parents:
            errors.append(f"{rel}: escapes repo root")
            continue
        try:
            if dest.is_file():
                dest.unlink()
                if rel not in changed:
                    changed.append(rel)
        except OSError as exc:
            errors.append(f"{rel}: {exc}")

    return {"ok": not errors, "changed": changed, "errors": errors}


def _scrub(text: str, secrets: list[str]) -> str:
    out = text or ""
    for value in secrets:
        if value:
            out = out.replace(value, "[redacted]")
    return out


def _run_git(root: Path | str, args: list[str], tok: str = "", timeout: int = 120) -> tuple[int, str]:
    cmd = ["git", "-C", str(root)]
    secrets: list[str] = []
    if tok:
        basic = base64.b64encode(f"x-access-token:{tok}".encode("utf-8")).decode("ascii")
        cmd += ["-c", f"http.extraheader=AUTHORIZATION: basic {basic}"]
        secrets = [tok, basic]
    cmd += args
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, _scrub(str(exc), secrets)
    return proc.returncode, _scrub((proc.stdout + "\n" + proc.stderr).strip(), secrets)


def ensure_branch(root: Path | str, branch: str, tok: str) -> dict:
    """Check out ``branch``; resume its remote commits when the branch exists."""
    _run_git(root, ["config", "user.name", "nach-ai_forever"])
    _run_git(root, ["config", "user.email", "nach-ai_forever@users.noreply.github.com"])
    if tok:
        code, _ = _run_git(root, ["fetch", "--no-tags", "origin", branch], tok)
        if code == 0:
            code2, out2 = _run_git(root, ["checkout", "-B", branch, "FETCH_HEAD"], tok)
            if code2 == 0:
                return {"branch": branch, "resumed": True}
            return {"branch": branch, "resumed": False, "error": out2[-300:]}
    code, out = _run_git(root, ["checkout", "-B", branch], tok)
    if code != 0:
        return {"branch": branch, "resumed": False, "error": out[-300:]}
    return {"branch": branch, "resumed": False, "new": True}


def _add_local_excludes(root: Path | str) -> None:
    """Keep build output and installed packages out of local commits."""
    git_dir = Path(root) / ".git"
    if not git_dir.is_dir():
        return
    exclude = git_dir / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        current = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
        wanted = ["node_modules/", "dist/", "build/", ".next/", ".vite/", "coverage/"]
        lines = [line.strip() for line in current.splitlines()]
        missing = [item for item in wanted if item not in lines]
        if missing:
            add = ("" if not current or current.endswith("\n") else "\n") + "\n".join(missing) + "\n"
            with open(exclude, "a", encoding="utf-8") as fh:
                fh.write(add)
    except OSError:
        pass


def commit_and_push(
    root: Path | str, message: str, branch: str, tok: str, paths: list[str] | None = None
) -> dict:
    _add_local_excludes(root)
    if paths:
        safe_paths = [str(p).replace("\\", "/") for p in paths if str(p).strip()]
        code, out = _run_git(root, ["add", "-A", "--"] + safe_paths) if safe_paths else (0, "")
    else:
        code, out = _run_git(root, ["add", "-A"])
    if code != 0:
        return {"committed": False, "error": out[-300:]}
    code, _ = _run_git(root, ["diff", "--cached", "--quiet"])
    if code == 0:
        return {"committed": False}
    code, out = _run_git(root, ["commit", "-m", message[:200]])
    if code != 0:
        return {"committed": False, "error": out[-300:]}
    sha_code, sha = _run_git(root, ["rev-parse", "--short", "HEAD"])
    result = {"committed": True, "pushed": False, "commit": sha.strip() if sha_code == 0 else ""}
    if not tok:
        result["error"] = "no token for push"
        return result
    code, out = _run_git(root, ["push", "origin", f"HEAD:refs/heads/{branch}"], tok, timeout=180)
    if code != 0:
        result["error"] = out[-300:]
        return result
    result["pushed"] = True
    return result


def _api(method: str, path: str, body: object | None, tok: str) -> object:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-worker",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = _scrub(exc.read().decode("utf-8", "replace")[:300], [tok])
        return {"error": f"HTTP {exc.code} {detail}"}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"error": _scrub(str(exc), [tok])[:300]}


def ensure_pr(repo: str, branch: str, tok: str, title: str, body: str) -> dict:
    """Return the open PR for ``branch``, or create one. Never raises."""
    if not repo or not tok or not branch:
        return {"error": "missing repo, branch or token"}
    owner = repo.split("/", 1)[0]
    found = _api("GET", f"/repos/{repo}/pulls?state=open&head={owner}:{branch}", None, tok)
    if isinstance(found, list) and found:
        pr = found[0]
        return {"number": pr.get("number"), "url": pr.get("html_url"), "created": False}
    info = _api("GET", f"/repos/{repo}", None, tok)
    base = (info.get("default_branch") if isinstance(info, dict) else None) or "main"
    created = _api(
        "POST",
        f"/repos/{repo}/pulls",
        {"title": title[:200], "head": branch, "base": base, "body": body[:8000]},
        tok,
    )
    if isinstance(created, dict) and created.get("html_url"):
        return {"number": created.get("number"), "url": created["html_url"], "created": True}
    err = created.get("error") if isinstance(created, dict) else str(created)
    return {"error": str(err)[:300]}
