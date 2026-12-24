"""Deploy a target app repo to Render and print its live URL.

Standard library only, so it runs in the finalize job without pip install.

Auth: RENDER_API_KEY (Render API key with Services Read & Write + Deploys Run).
      GITHUB_TOKEN / TARGET_REPO_TOKEN to read the target repo tree (private repos).

Usage:
  python -m orchestrator.deploy --repo owner/name --branch main --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

RENDER_API = "https://api.render.com/v1"
GITHUB_API = "https://api.github.com"


def _request(method: str, url: str, token: str, body=None, timeout: int = 30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "ai-factory-deploy",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        return exc.code, {"error": detail}


def _gh_get(repo: str, path: str, token: str):
    url = f"{GITHUB_API}/repos/{repo}/{path}"
    code, data = _request(
        "GET", url, token or os.environ.get("GITHUB_TOKEN", ""),
    )
    if code == 200:
        return data
    return None


def _gh_text(repo: str, path: str, ref: str, token: str) -> str:
    data = _gh_get(repo, f"contents/{path}?ref={ref}", token)
    if not isinstance(data, dict) or "content" not in data:
        return ""
    import base64
    try:
        return base64.b64decode(data["content"]).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def _parse_render_yaml(text: str) -> dict:
    """Minimal parser for the first service block in render.yaml."""
    info: dict = {}
    in_services = False
    block_indent = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if line.startswith("services:"):
            in_services = True
            continue
        if not in_services:
            continue
        if indent == 0:
            break
        if line.startswith("- "):
            if info:
                break
            info["_started"] = True
            line = line[2:].strip()
            block_indent = indent + 2
        elif block_indent is None:
            block_indent = indent
        if indent > block_indent:
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key in ("type", "name", "runtime", "buildCommand", "startCommand", "rootDir", "staticPublishPath", "publishPath", "branch"):
            info[key] = value
    return info


def _detect_service(repo: str, branch: str, token: str) -> dict:
    """Guess Render service settings from the repo tree."""
    tree = _gh_get(repo, f"git/trees/{branch}?recursive=1", token) or {}
    paths = [str(item.get("path") or "") for item in (tree.get("tree") or []) if isinstance(item, dict)]
    if not paths:
        return {"error": "could not read repository files"}

    if "render.yaml" in paths:
        cfg = _parse_render_yaml(_gh_text(repo, "render.yaml", branch, token))
        if cfg.get("type") in ("web_service", "static_site") or cfg.get("runtime"):
            return {"source": "render.yaml", "cfg": cfg}

    if "Dockerfile" in paths or "dockerfile" in [p.lower() for p in paths]:
        return {"source": "docker", "type": "web_service", "runtime": "docker", "build": "", "start": "", "dockerfile": "./Dockerfile"}

    if "package.json" in paths:
        pkg = _gh_text(repo, "package.json", branch, token)
        build = "npm install"
        start = "npm start"
        if '"build"' in pkg:
            build = "npm install && npm run build"
            if "vite" in pkg.lower():
                start = "npx vite preview --host 0.0.0.0 --port $PORT"
        return {"source": "node", "type": "web_service", "runtime": "node", "build": build, "start": start, "publish": "dist"}

    if "requirements.txt" in paths:
        start = ""
        for fname in ("main.py", "app.py", "server.py"):
            if fname in paths:
                text = _gh_text(repo, fname, branch, token)
                mod = fname[:-3]
                if "FastAPI" in text or "fastapi" in text:
                    start = f"uvicorn {mod}:app --host 0.0.0.0 --port $PORT"
                elif "Flask" in text or "flask" in text:
                    start = f"python {fname}"
                else:
                    start = f"python {fname}"
                break
        if not start:
            return {"error": "python repo has no app entry file (main.py/app.py/server.py)"}
        return {"source": "python", "type": "web_service", "runtime": "python",
                "build": "pip install -r requirements.txt", "start": start}

    if "index.html" in paths:
        return {"source": "static", "type": "static_site", "build": "", "publish": "."}

    return {"error": "could not guess how to run this repo; add a render.yaml blueprint"}


def _service_url(svc: dict) -> str:
    if not isinstance(svc, dict):
        return ""
    details = svc.get("serviceDetails") or {}
    url = str(details.get("url") or "").strip()
    if url:
        return url if url.startswith("https://") else "https://" + url
    name = str(svc.get("name") or "").strip()
    return f"https://{name}.onrender.com" if name else ""


def _match_service(service: dict, repo: str) -> bool:
    want = f"github.com/{repo}".lower().rstrip("/")
    remote = str(service.get("repo") or "").rstrip("/").lower()
    remote = re.sub(r"\.git$", "", remote).replace("https://", "").replace("http://", "")
    if remote == want:
        return True
    name = str(service.get("name") or "").strip().lower()
    return name == repo.split("/", 1)[-1].lower()


def _repo_is_private(repo: str, token: str) -> bool:
    data = _gh_get(repo, "", token)
    return bool(isinstance(data, dict) and data.get("private"))


def _make_repo_public(repo: str, token: str) -> bool:
    """Let Render clone the repo without a GitHub connection. Needs admin on the repo."""
    if not token:
        return False
    code, _ = _request("PATCH", f"{GITHUB_API}/repos/{repo}", token, {"private": False})
    return code == 200


def deploy(repo: str, branch: str) -> dict:
    key = os.environ.get("RENDER_API_KEY", "").strip()
    if not key:
        return {"ok": False, "error": "RENDER_API_KEY is not set"}
    gh_token = (os.environ.get("TARGET_REPO_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()

    code, services = _request("GET", f"{RENDER_API}/services?limit=100", key)
    if code != 200 or not isinstance(services, list):
        return {"ok": False, "error": f"Render list services failed (HTTP {code})"}
    flat = []
    for item in services:
        svc = item.get("service", item) if isinstance(item, dict) else None
        if isinstance(svc, dict):
            flat.append(svc)
    existing = next((svc for svc in flat if _match_service(svc, repo)), None)

    service_id = ""
    url = ""
    deploy_id = ""
    created = False
    if existing:
        service_id = str(existing.get("id") or "")
        url = _service_url(existing)
        # Never auto-deploy work-in-progress commits. Only the final pipeline
        # deploy step should publish a site, after the quality gate passes.
        if str(existing.get("autoDeploy") or "").lower() in ("yes", "true"):
            _request("PATCH", f"{RENDER_API}/services/{service_id}", key, {"autoDeploy": "no"})
    else:
        detected = _detect_service(repo, branch, gh_token)
        if detected.get("error"):
            return {"ok": False, "error": detected["error"]}

        code, owners = _request("GET", f"{RENDER_API}/owners?limit=1", key)
        owner_id = ""
        if code == 200 and isinstance(owners, list) and owners:
            first = owners[0] if isinstance(owners[0], dict) else {}
            owner = first.get("owner", first) if isinstance(first, dict) else {}
            owner_id = str((owner.get("id") if isinstance(owner, dict) else "") or first.get("id") or "")
        if not owner_id:
            return {"ok": False, "error": "could not read the Render workspace id"}

        cfg = detected.get("cfg") or {}
        stype = cfg.get("type") if cfg else detected.get("type", "web_service")
        name = re.sub(r"[^a-z0-9-]", "-", (cfg.get("name") or repo.split("/", 1)[-1]).lower()).strip("-")[:50] or "app"
        branch = cfg.get("branch") or branch
        details: dict = {}
        if stype == "static_site":
            details["buildCommand"] = cfg.get("buildCommand", "") if cfg else detected.get("build", "")
            details["publishPath"] = cfg.get("staticPublishPath") or cfg.get("publishPath") or detected.get("publish", ".")
            if cfg.get("rootDir"):
                details["rootDir"] = cfg["rootDir"]
        else:
            details["plan"] = "free"
            details["region"] = "oregon"
            runtime = cfg.get("runtime") or detected.get("runtime", "python")
            build = cfg.get("buildCommand", "") if cfg else detected.get("build", "")
            start = cfg.get("startCommand", "") if cfg else detected.get("start", "")
            details["runtime"] = runtime
            details["envSpecificDetails"] = {
                "buildCommand": build,
                "startCommand": start,
            }
            if runtime == "docker":
                details["envSpecificDetails"]["dockerfilePath"] = detected.get("dockerfile", "./Dockerfile")
                details["envSpecificDetails"]["dockerContext"] = "."
            if cfg.get("rootDir"):
                details["rootDir"] = cfg["rootDir"]

        payload = {
            "type": stype,
            "name": name,
            "ownerId": owner_id,
            "repo": f"https://github.com/{repo}",
            "branch": branch,
            "autoDeploy": "no",
            "serviceDetails": details,
        }
        code, svc = _request("POST", f"{RENDER_API}/services", key, payload)
        if code not in (200, 201) or not isinstance(svc, dict):
            first_err = svc.get("error") if isinstance(svc, dict) else str(svc)
            # Render cannot clone a private repo without the GitHub app. Make
            # the generated app repo public if our token has admin, then retry.
            if _repo_is_private(repo, gh_token) and _make_repo_public(repo, gh_token):
                code, svc = _request("POST", f"{RENDER_API}/services", key, payload)
            if code not in (200, 201) or not isinstance(svc, dict):
                err = svc.get("error") if isinstance(svc, dict) else str(svc)
                hint = ""
                if _repo_is_private(repo, gh_token):
                    hint = (
                        " The repo is private and not connected to Render. Install Render's GitHub app: "
                        "https://github.com/apps/render/installations/new"
                    )
                return {
                    "ok": False,
                    "error": f"Render create service failed (HTTP {code}): {str(err or first_err)[:300]}.{hint}",
                }
        created = True
        created_svc = svc.get("service") if isinstance(svc.get("service"), dict) else svc
        service_id = str(created_svc.get("id") or svc.get("id") or "")
        url = _service_url(created_svc) or f"https://{name}.onrender.com"
        deploy_id = str(svc.get("deployId") or svc.get("deploy_id") or created_svc.get("deployId") or "")
        if not service_id:
            # Some Render responses nest the service. Find the new service by repo.
            c2, svcs2 = _request("GET", f"{RENDER_API}/services?limit=100", key)
            if c2 == 200 and isinstance(svcs2, list):
                for item in svcs2:
                    cand = item.get("service", item) if isinstance(item, dict) else None
                    if isinstance(cand, dict) and _match_service(cand, repo):
                        service_id = str(cand.get("id") or "")
                        url = _service_url(cand) or url
                        break

    if deploy_id:
        return {"ok": True, "url": url, "service_id": service_id, "deploy_id": deploy_id, "created": created}
    if not service_id:
        return {"ok": True, "url": url, "service_id": "", "deploy_id": "", "created": created,
                "error": "service created but its id could not be read"}
    code, res = _request("POST", f"{RENDER_API}/services/{service_id}/deploys", key, {})
    if code in (200, 201, 202) and isinstance(res, dict):
        deploy_id = str(res.get("id") or (res.get("deploy") or {}).get("id") or "")
    else:
        return {"ok": True, "url": url, "service_id": service_id, "deploy_id": "", "created": created,
                "error": f"Render deploy trigger failed (HTTP {code})"}
    return {"ok": True, "url": url, "service_id": service_id, "deploy_id": deploy_id, "created": created}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchestrator.deploy")
    parser.add_argument("--repo", required=True, help="target repo owner/name")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", args.repo):
        print(json.dumps({"ok": False, "error": "repo must be owner/name"}))
        return 2
    try:
        result = deploy(args.repo, args.branch)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
