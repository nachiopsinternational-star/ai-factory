"""Render relay: PWA -> GitHub Actions bridge.

Security rules:
- Only the PWA origin may call this API (CORS allowlist).
- Every endpoint except /health needs the Bearer RELAY_SECRET.
- POST /command validates and normalizes {mode, thread_id, message, client_msg_id},
  enforces a strict allowlist for GitHub event types / actions, and deduplicates
  retries by client_msg_id so a retry never double-spawns a job.
- GET /status is read-only. It summarizes workflow runs, checkpoints, briefs and
  chat replies. Tokens and provider keys are never included in a response.
- The relay has no keep-alive timer. Render stays cold-start-on-open.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError, field_validator
from pywebpush import WebPushException, webpush

try:
    import accounts as accounts_store
except ImportError:  # package import in tests: `import relay.app`
    from relay import accounts as accounts_store

app = FastAPI(title="nach-ai Relay")


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError):
    safe_errors = []
    for err in exc.errors():
        item = dict(err)
        inp = item.get("input")
        if isinstance(inp, str):
            item["input"] = inp.encode("utf-8", "replace").decode("utf-8")
        safe_errors.append(item)
    return JSONResponse(status_code=422, content={"detail": safe_errors})

ALLOWED_ORIGIN = os.environ.get("PWA_ORIGIN", "").strip()
# Always allow the production PWA origin plus any origin configured via PWA_ORIGIN.
ALLOWED_ORIGINS: list[str] = []
for _origin in ["https://ai-factory-pwa.onrender.com", ALLOWED_ORIGIN]:
    if _origin and _origin not in ALLOWED_ORIGINS:
        ALLOWED_ORIGINS.append(_origin)
if "," in ALLOWED_ORIGIN:
    for _origin in ALLOWED_ORIGIN.split(","):
        _origin = _origin.strip()
        if _origin and _origin not in ALLOWED_ORIGINS:
            ALLOWED_ORIGINS.append(_origin)
GITHUB_REPO = os.environ["GITHUB_REPO"]    # owner/repo
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]  # repository-scoped token (dispatches + read)
RELAY_SECRET = os.environ["RELAY_SECRET"]  # shared bearer secret for PWA -> relay
VAPID_PRIVATE_KEY = os.environ["VAPID_PRIVATE_KEY"]
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com")
GITHUB_API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")

# Target repositories this factory may work on. The workflow still dispatches in
# GITHUB_REPO, but a project task can name another repo that the pipeline checks
# out (read/write via TARGET_REPO_TOKEN) so the worker can change its code.
TARGET_REPO_ALIASES = {
    "factory": GITHUB_REPO,
    "ai-factory": GITHUB_REPO,
    "kuzapp": "Manueminence/kuzapp",
    "wewillwewill": "nachiopsinternational-star/wewillwewill",
}
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _allowed_target_repos() -> list[str]:
    repos = [GITHUB_REPO, "Manueminence/kuzapp", "nachiopsinternational-star/wewillwewill"]
    configured = os.environ.get("ALLOWED_TARGET_REPOS", "").strip()
    for entry in (item.strip() for item in configured.split(",")):
        if not entry:
            continue
        repo = TARGET_REPO_ALIASES.get(entry.lower(), entry)
        if repo not in repos:
            repos.append(repo)
    return [repo for index, repo in enumerate(repos) if REPO_NAME_RE.match(repo) and repo not in repos[:index]]


TARGET_REPOS = _allowed_target_repos()


def _normalize_target_repo(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return GITHUB_REPO
    if raw.lower() in ("new", "new-app", "new app", "new_repo"):
        return "new"
    repo = TARGET_REPO_ALIASES.get(raw.lower(), raw)
    if repo not in TARGET_REPOS:
        raise ValueError("target_repo is not in the allowed list")
    return repo

# For a single-user setup, store this JSON string in env or update via Render env.
PUSH_SUB_JSON = os.environ.get("PUSH_SUB_JSON", "")

# Strict allowlists. Anything not listed here is rejected.
ALLOWED_EVENT_TYPES = frozenset({"agent_command"})
ALLOWED_ACTIONS = frozenset({"project", "chat", "plan"})
ALLOWED_MODES = frozenset({"project", "chat", "plan"})

COMMAND_EVENT_TYPE = "agent_command"
PIPELINE_WORKFLOW = "pipeline.yml"
PLANS_BRANCH = "factory-plans"  # plans live here; main is branch-protected
MAX_MESSAGE_CHARS = 65535
MAX_THREAD_CHARS = 60
MAX_CLIENT_MSG_ID_CHARS = 80
THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$")
CLIENT_MSG_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,79}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,59}$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

IDEMPOTENCY_TTL_SECONDS = int(os.environ.get("IDEMPOTENCY_TTL_SECONDS", str(24 * 3600)))
IDEMPOTENCY_MAX_ITEMS = 2000
STATUS_CACHE_SECONDS = int(os.environ.get("STATUS_CACHE_SECONDS", "4"))
REPLY_MAX_ITEMS = 50
BRIEF_MAX_ITEMS = 50

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


class CommandRequest(BaseModel):
    mode: str = Field(min_length=1, max_length=20)
    thread_id: str = Field(min_length=2, max_length=MAX_THREAD_CHARS)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    client_msg_id: str = Field(min_length=8, max_length=MAX_CLIENT_MSG_ID_CHARS)
    plan_id: str = Field(default="", max_length=MAX_THREAD_CHARS)
    upload_key: str = Field(default="", max_length=50)
    target_repo: str = Field(default="", max_length=120)
    new_repo: str = Field(default="", max_length=100)
    extra_repos: str = Field(default="", max_length=500)

    @field_validator("new_repo")
    @classmethod
    def _new_repo(cls, value: str) -> str:
        name = (value or "").strip()
        if name and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,99}$", name):
            raise ValueError("new_repo must be 2 to 100 letters, numbers, dots, dashes or underscores")
        return name

    @field_validator("upload_key")
    @classmethod
    def _upload_key(cls, value: str) -> str:
        key = (value or "").strip()
        if key and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{4,49}$", key):
            raise ValueError("upload_key has an invalid format")
        return key

    @field_validator("target_repo")
    @classmethod
    def _target_repo(cls, value: str) -> str:
        try:
            return _normalize_target_repo(value)
        except ValueError as error:
            raise ValueError(str(error)) from None

    @field_validator("mode")
    @classmethod
    def _mode(cls, value: str) -> str:
        mode = (value or "").strip().lower()
        if mode not in ALLOWED_MODES:
            raise ValueError("mode must be 'project', 'chat', or 'plan'")
        return mode

    @field_validator("plan_id")
    @classmethod
    def _plan_id(cls, value: str) -> str:
        plan_id = (value or "").strip()
        if plan_id and not THREAD_ID_RE.match(plan_id):
            raise ValueError("plan_id must match [A-Za-z0-9][A-Za-z0-9_.-]{1,59}")
        return plan_id

    @field_validator("thread_id")
    @classmethod
    def _thread(cls, value: str) -> str:
        thread = (value or "").strip()
        if not THREAD_ID_RE.match(thread):
            raise ValueError("thread_id must match [A-Za-z0-9][A-Za-z0-9_.-]{1,59}")
        return thread

    @field_validator("client_msg_id")
    @classmethod
    def _client_id(cls, value: str) -> str:
        cid = (value or "").strip()
        if not CLIENT_MSG_ID_RE.match(cid):
            raise ValueError("client_msg_id must be 8-80 chars: letters, digits, _ . : -")
        return cid

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        text = CONTROL_CHARS_RE.sub("", value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\n{4,}", "\n\n\n", text)
        if not text:
            raise ValueError("message must not be empty")
        if len(text) > MAX_MESSAGE_CHARS:
            raise ValueError(f"message is longer than {MAX_MESSAGE_CHARS} characters")
        return text


class PushPayload(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(default="", max_length=1200)
    url: str = Field(default="./", max_length=300)
    thread_id: str = Field(default="", max_length=MAX_THREAD_CHARS)
    client_msg_id: str = Field(default="", max_length=MAX_CLIENT_MSG_ID_CHARS)
    kind: str = Field(default="notice", max_length=20)
    live_url: str = Field(default="", max_length=500)
    user_id: str = Field(default="", max_length=60)


PLAN_UPLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,80}$")
PLAN_UPLOAD_MAX_FILES = 5
PLAN_UPLOAD_MAX_CHARS = 10000000


class PlanUploadFile(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    content: str = Field(max_length=PLAN_UPLOAD_MAX_CHARS)


class PlanUploadRequest(BaseModel):
    plan_id: str = Field(min_length=2, max_length=MAX_THREAD_CHARS)
    files: list[PlanUploadFile] = Field(min_length=1, max_length=PLAN_UPLOAD_MAX_FILES)

    @field_validator("plan_id")
    @classmethod
    def _plan_id(cls, value: str) -> str:
        plan_id = (value or "").strip()
        if not THREAD_ID_RE.match(plan_id):
            raise ValueError("plan_id must match [A-Za-z0-9][A-Za-z0-9_.-]{1,59}")
        return plan_id


class ProjectUploadRequest(BaseModel):
    upload_key: str = Field(default="", max_length=50)
    files: list[PlanUploadFile] = Field(min_length=1, max_length=PLAN_UPLOAD_MAX_FILES)

    @field_validator("upload_key")
    @classmethod
    def _upload_key(cls, value: str) -> str:
        key = (value or "").strip()
        if key and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{4,49}$", key):
            raise ValueError("upload_key has an invalid format")
        return key


class ApproveRequest(BaseModel):
    task_id: str = Field(min_length=3, max_length=60)

    @field_validator("task_id")
    @classmethod
    def _task_id(cls, value: str) -> str:
        tid = (value or "").strip()
        if not TASK_ID_RE.match(tid):
            raise ValueError("task_id is not valid")
        return tid


class ReplyPayload(BaseModel):
    thread_id: str = Field(min_length=2, max_length=MAX_THREAD_CHARS)
    client_msg_id: str = Field(min_length=8, max_length=MAX_CLIENT_MSG_ID_CHARS)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    model_id: str = Field(default="", max_length=120)
    ok: bool = True
    kind: str = Field(default="chat", max_length=20)
    plan_id: str = Field(default="", max_length=MAX_THREAD_CHARS)
    goal: str = Field(default="", max_length=300)
    plan_rev: int = Field(default=0, ge=0)
    user_id: str = Field(default="", max_length=60)
    tokens: int = Field(default=0, ge=0, le=50_000_000)


class InternalUsageRequest(BaseModel):
    user_id: str = Field(min_length=3, max_length=60)
    tokens: int = Field(ge=0, le=50_000_000)


class LoginRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    password: str = Field(min_length=1, max_length=200)


class CreateUserRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    password: str = Field(min_length=6, max_length=200)
    token_limit: int = Field(default=100000, ge=0, le=1_000_000_000)


class UpdateUserRequest(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    password: str | None = Field(default=None, max_length=200)
    token_limit: int | None = Field(default=None, ge=0, le=1_000_000_000)
    disabled: bool | None = None
    reset_usage: bool | None = None


class GitHubConnect(BaseModel):
    token: str = Field(min_length=10, max_length=500)


class RenderConnect(BaseModel):
    api_key: str = Field(min_length=10, max_length=500)
    service_id: str = Field(default="", max_length=120)


class SupabaseConnect(BaseModel):
    access_token: str = Field(min_length=10, max_length=500)
    project_ref: str = Field(default="", max_length=80)


# In-memory state. Render runs one small process; a restart loses only the
# short retry cache, never repo data. No secrets are stored here.
_LOCK = asyncio.Lock()
_IDEMPOTENCY: dict[str, dict] = {}
_CANCELLED: set[str] = set()
_ACTIVITY: dict[str, list[dict]] = {}
ACTIVITY_MAX = 80


def _log_activity(task_id: str, event: str, detail: str = "", phase: str = "", user_id: str = "") -> None:
    tid = str(task_id or "").strip()
    if not TASK_ID_RE.match(tid):
        return
    event_text = str(event or "").strip()[:120]
    if not event_text:
        return
    events = _ACTIVITY.setdefault(tid, [])
    events.append(
        {
            "at": _now_iso(),
            "event": event_text,
            "detail": str(detail or "").strip()[:400],
            "phase": str(phase or "")[:20],
            "user_id": str(user_id or "")[:60],
        }
    )
    if len(events) > ACTIVITY_MAX:
        del events[: len(events) - ACTIVITY_MAX]


class ActivityRequest(BaseModel):
    task_id: str = Field(min_length=3, max_length=60)
    event: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=400)
    phase: str = Field(default="", max_length=20)
    user_id: str = Field(default="", max_length=60)
_REPLIES: list[dict] = []
_BRIEFS: list[dict] = []
_DISPATCHES: list[dict] = []
_STATUS_CACHE: dict = {"at": 0.0, "data": None}


def verify_auth(authorization: str | None) -> None:
    if not authorization or authorization != f"Bearer {RELAY_SECRET}":
        raise HTTPException(status_code=401, detail="Unauthorized")


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        return ""
    return authorization[7:].strip()


async def resolve_auth(authorization: str | None) -> dict:
    """Return owner or signed-in user context. Raises 401 on bad credentials."""
    token = _bearer(authorization)
    if token and token == RELAY_SECRET:
        return {"role": "owner", "user": None, "user_id": ""}
    if token.startswith("u."):
        user = await accounts_store.verify_session(token)
        if not user:
            raise HTTPException(status_code=401, detail="Session expired or invalid. Log in again.")
        return {"role": "user", "user": accounts_store.public_user(user), "user_id": str(user.get("id") or "")}
    raise HTTPException(status_code=401, detail="Unauthorized")


async def require_owner(authorization: str | None) -> None:
    if _bearer(authorization) != RELAY_SECRET:
        raise HTTPException(status_code=401, detail="Owner access only")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _raw_request(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    return payload


def normalize_command(raw: dict) -> dict:
    """Validate and normalize a /command body. Supports the compact legacy shape."""
    if "mode" not in raw and "command" in raw:
        # Legacy shape: {"command": "TASK: ..."} -> project mode, default thread.
        command = str(raw.get("command") or "").strip()
        mode = "project" if command.upper().startswith(("TASK:", "TASK ")) else "chat"
        raw = {
            "mode": mode,
            "thread_id": str(raw.get("thread_id") or "default-thread"),
            "message": command,
            "client_msg_id": str(raw.get("client_msg_id") or f"legacy-{uuid.uuid4().hex[:16]}"),
        }
    try:
        req = CommandRequest.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": "invalid payload", "loc": []}
        loc = ".".join(str(p) for p in first.get("loc", [])) or "body"
        raise HTTPException(status_code=422, detail=f"{loc}: {first.get('msg', 'invalid')}") from None

    message = req.message
    plan_id = req.plan_id
    if req.mode == "project":
        if not re.match(r"^(TASK:|TASK\s)", message, re.I):
            message = f"TASK: {message}"
        command = message
        # Same derivation as orchestrator.handoff._derive_task_id, so the
        # workflow concurrency group and checkpoint use one stable id.
        task_id = "t-" + hashlib.sha1(command.encode("utf-8")).hexdigest()[:10]
    elif req.mode == "plan":
        if message.upper().startswith("PLAN:"):
            message = message[5:].strip()
        if not message:
            raise HTTPException(status_code=422, detail="message: must not be empty")
        command = message
        task_id = ""
        plan_id = plan_id or req.thread_id
    else:
        command = message if message.upper().startswith("CHAT:") else f"CHAT: {message}"
        task_id = ""
        plan_id = ""
    return {
        "mode": req.mode,
        "action": req.mode,
        "thread_id": req.thread_id,
        "message": message,
        "command": command,
        "task_id": task_id,
        "client_msg_id": req.client_msg_id,
        "plan_id": plan_id,
        "upload_key": req.upload_key if req.mode == "project" else "",
        "target_repo": req.target_repo,
        "new_repo": req.new_repo if req.mode == "project" else "",
        "extra_repos": req.extra_repos if req.mode == "project" else "",
    }


def _prune_idempotency(now: float) -> None:
    expired = [key for key, item in _IDEMPOTENCY.items() if now - item.get("at_ts", 0) > IDEMPOTENCY_TTL_SECONDS]
    for key in expired:
        _IDEMPOTENCY.pop(key, None)
    if len(_IDEMPOTENCY) > IDEMPOTENCY_MAX_ITEMS:
        for key, _ in sorted(_IDEMPOTENCY.items(), key=lambda kv: kv[1].get("at_ts", 0))[: len(_IDEMPOTENCY) - IDEMPOTENCY_MAX_ITEMS]:
            _IDEMPOTENCY.pop(key, None)


def _remember(list_name: str, item: dict, limit: int) -> None:
    target = _REPLIES if list_name == "replies" else _BRIEFS
    target.insert(0, item)
    del target[limit:]


def _push_enabled() -> bool:
    return bool(PUSH_SUB_JSON.strip())


def _send_push(title: str, body: str, url: str) -> tuple[bool, str]:
    if not _push_enabled():
        return False, "PUSH_SUB_JSON not configured"
    try:
        sub = json.loads(PUSH_SUB_JSON)
    except json.JSONDecodeError:
        return False, "PUSH_SUB_JSON is not valid JSON"
    try:
        webpush(
            subscription_info=sub,
            data=json.dumps({"title": title, "body": body, "url": url}),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": VAPID_SUBJECT},
        )
        return True, ""
    except WebPushException as exc:
        return False, str(exc)[:200]


def _github_headers() -> dict:
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-factory-relay",
    }


def _safe_upload_name(name: str) -> str:
    clean = str(name or "").encode("utf-8", "replace").decode("utf-8", "replace")
    clean = clean.replace("\\", "/").split("/")[-1].strip()
    clean = clean.lstrip(".")
    if not clean or not PLAN_UPLOAD_NAME_RE.match(clean):
        raise HTTPException(status_code=422, detail=f"file name is not allowed: {str(name)[:60]}")
    return clean[:90]


async def _github_put(path: str, body: dict, allow_404_body: bool = False):
    url = f"{GITHUB_API}{path}"
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.put(url, headers=_github_headers(), json=body)
    if r.status_code in (200, 201):
        return r.json() if r.content else None
    if allow_404_body and r.status_code == 404:
        return None
    detail = r.text[:200]
    raise HTTPException(status_code=502, detail=f"GitHub write failed: {r.status_code} {detail}")


async def _ensure_plans_branch() -> None:
    ref = await _github_get(f"/repos/{GITHUB_REPO}/git/ref/heads/{PLANS_BRANCH}", allow_404=True)
    if ref:
        return
    main_ref = await _github_get(f"/repos/{GITHUB_REPO}/git/ref/heads/main")
    sha = ((main_ref or {}).get("object") or {}).get("sha")
    if not sha:
        raise HTTPException(status_code=502, detail="cannot resolve main head for plans branch")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                f"{GITHUB_API}/repos/{GITHUB_REPO}/git/refs",
                headers=_github_headers(),
                json={"ref": f"refs/heads/{PLANS_BRANCH}", "sha": sha},
            )
        if r.status_code not in (201, 422):
            raise HTTPException(status_code=502, detail=f"plans branch create failed: {r.status_code}")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"plans branch create failed: {type(exc).__name__}") from None


@app.post("/project/upload")
async def project_upload(
    payload: ProjectUploadRequest,
    authorization: str | None = Header(default=None),
):
    """Save files uploaded in the Projects tab to uploads/<key>/ on factory-plans."""
    await resolve_auth(authorization)
    key = payload.upload_key or ("up-" + uuid.uuid4().hex[:16])
    await _ensure_plans_branch()
    saved: list[str] = []
    for item in payload.files:
        name = _safe_upload_name(item.name)
        path = f"uploads/{key}/{name}"
        existing = await _github_get(
            f"/repos/{GITHUB_REPO}/contents/{path}?ref={PLANS_BRANCH}", allow_404=True
        )
        body = {
            "message": f"project upload {key}: {name}",
            "content": base64.b64encode(item.content.encode("utf-8", "replace")).decode("ascii"),
            "branch": PLANS_BRANCH,
        }
        if isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
        await _github_put(f"/repos/{GITHUB_REPO}/contents/{path}", body)
        saved.append(name)
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
    return {"upload_key": key, "uploaded": saved, "at": _now_iso()}


@app.post("/plan/upload")
async def plan_upload(
    payload: PlanUploadRequest,
    authorization: str | None = Header(default=None),
):
    """Save files uploaded in the Plan tab to plans/<plan_id>/uploads/ on factory-plans."""
    auth = await resolve_auth(authorization)
    plan_id = payload.plan_id
    if auth["role"] == "user":
        entry = await _plan_index_entry(plan_id)
        if entry and str(entry.get("user_id") or "") != auth["user_id"]:
            raise HTTPException(status_code=404, detail="plan not found")
    await _ensure_plans_branch()
    saved: list[str] = []
    for item in payload.files:
        name = _safe_upload_name(item.name)
        path = f"plans/{plan_id}/uploads/{name}"
        existing = await _github_get(
            f"/repos/{GITHUB_REPO}/contents/{path}?ref={PLANS_BRANCH}", allow_404=True
        )
        body = {
            "message": f"plan {plan_id}: upload {name}",
            "content": base64.b64encode(item.content.encode("utf-8", "replace")).decode("ascii"),
            "branch": PLANS_BRANCH,
        }
        if isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
        await _github_put(f"/repos/{GITHUB_REPO}/contents/{path}", body)
        saved.append(name)
    # Record upload names on the plans index entry for /status and the PWA.
    index = await _github_get(
        f"/repos/{GITHUB_REPO}/contents/plans/index.json?ref={PLANS_BRANCH}", allow_404=True
    )
    items: list = []
    index_sha = None
    if isinstance(index, dict) and "content" in index:
        index_sha = index.get("sha")
        try:
            parsed = json.loads(base64.b64decode(index["content"]).decode("utf-8", "replace"))
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, dict) and isinstance(parsed.get("plans"), list):
                items = parsed["plans"]
        except Exception:  # noqa: BLE001
            items = []
    entry = next((it for it in items if isinstance(it, dict) and it.get("plan_id") == plan_id), None)
    if entry is None:
        entry = {
            "plan_id": plan_id,
            "goal": "",
            "rev": 0,
            "updated_at": _now_iso(),
            "summary": "",
            "url": f"https://github.com/{GITHUB_REPO}/blob/{PLANS_BRANCH}/plans/{plan_id}.md",
            "thread_id": plan_id,
        }
        items.insert(0, entry)
    existing_names = [str(x) for x in (entry.get("uploads") or []) if isinstance(x, str)]
    entry["uploads"] = sorted(set(existing_names + saved))
    entry["updated_at"] = _now_iso()
    index_body = {
        "message": f"plan {plan_id}: record uploads ({', '.join(saved)[:80]})",
        "content": base64.b64encode(json.dumps(items[:30], indent=2).encode("utf-8")).decode("ascii"),
        "branch": PLANS_BRANCH,
    }
    if index_sha:
        index_body["sha"] = index_sha
    await _github_put(f"/repos/{GITHUB_REPO}/contents/plans/index.json", index_body)
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
    return {"uploaded": saved, "plan_id": plan_id, "at": _now_iso()}


async def _github_get(path: str, allow_404: bool = False, client: httpx.AsyncClient | None = None):
    url = f"{GITHUB_API}{path}"
    if client is None:
        async with httpx.AsyncClient(timeout=15) as own:
            r = await own.get(url, headers=_github_headers())
    else:
        r = await client.get(url, headers=_github_headers())
    if r.status_code == 404 and allow_404:
        return None
    if r.status_code not in (200, 201, 204):
        raise HTTPException(status_code=502, detail=f"GitHub read failed: {r.status_code}")
    return r.json() if r.content else None


@app.post("/approve")
async def approve_task(
    payload: ApproveRequest,
    authorization: str | None = Header(default=None),
):
    """Approve a blocked project task and resume its worker chain."""
    auth = await resolve_auth(authorization)
    task_id = payload.task_id
    branch = f"wip/chain/{task_id}"
    path = f"checkpoints/{task_id}.json"
    async with httpx.AsyncClient(timeout=20) as client:
        ref_resp = await client.get(
            f"{GITHUB_API}/repos/{GITHUB_REPO}/git/ref/heads/{branch}",
            headers=_github_headers(),
        )
        if ref_resp.status_code == 404:
            raise HTTPException(status_code=404, detail="task checkpoint not found")
        if ref_resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f"GitHub read failed: {ref_resp.status_code}")
        content_resp = await client.get(
            f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{path}?ref={branch}",
            headers=_github_headers(),
        )
        if content_resp.status_code == 404:
            raise HTTPException(status_code=404, detail="checkpoint not found")
        if content_resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f"GitHub read failed: {content_resp.status_code}")
        data = content_resp.json()
        try:
            cp = json.loads(base64.b64decode(data["content"]).decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=502, detail="checkpoint unreadable") from None
        if not isinstance(cp, dict):
            raise HTTPException(status_code=502, detail="checkpoint unreadable")
        if auth["role"] == "user" and str(cp.get("user_id") or "") != auth["user_id"]:
            raise HTTPException(status_code=403, detail="This task belongs to another account.")
        if cp.get("status") != "blocked":
            # Allow re-approve only when blocked; otherwise just report.
            return {"approved": False, "status": cp.get("status"), "at": _now_iso()}
        cp["status"] = "handed_off"
        cp.setdefault("notes", []).append(f"[approve] human approved at {_now_iso()}")
        encoded = base64.b64encode(json.dumps(cp, indent=2).encode("utf-8")).decode("ascii")
        put_body = {
            "message": f"approve {task_id}",
            "content": encoded,
            "branch": branch,
            "sha": data.get("sha"),
        }
        put_resp = await client.put(
            f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{path}",
            headers=_github_headers(),
            json=put_body,
        )
        if put_resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f"GitHub write failed: {put_resp.status_code}")
        put_data = put_resp.json() if put_resp.content else {}
        commit_sha = ((put_data.get("commit") or {}).get("sha") or "")
        payload = {
            "task_id": cp.get("task_id", task_id),
            "chain_id": cp.get("chain_id", ""),
            "seq": cp.get("chain_seq", 0),
            "phase": cp.get("phase", ""),
            "reason": "human_approval",
            "detail": "approved via PWA",
            "checkpoint_ref": {"branch": branch, "path": path, "artifact": "checkpoint", "commit": commit_sha},
            "litellm_session_id": cp.get("litellm_session_id", ""),
            "target_repo": cp.get("target_repo", ""),
            "dispatched_at": _now_iso(),
        }
        dispatch_resp = await client.post(
            f"{GITHUB_API}/repos/{GITHUB_REPO}/dispatches",
            headers=_github_headers(),
            json={"event_type": "pipeline_continue", "client_payload": payload},
        )
        if dispatch_resp.status_code not in (200, 201, 204):
            raise HTTPException(status_code=502, detail=f"dispatch failed: {dispatch_resp.status_code}")
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
    _log_activity(
        task_id, "approved", "Human approved. Worker will resume at the next job.",
        phase=str(cp.get("phase") or ""), user_id=str(cp.get("user_id") or auth.get("user_id") or ""),
    )
    return {"approved": True, "task_id": task_id, "at": _now_iso()}


@app.post("/task/{task_id}/cancel")
async def cancel_task(task_id: str, authorization: str | None = Header(default=None)):
    """Stop a project task now and mark its checkpoint cancelled."""
    auth = await resolve_auth(authorization)
    if not TASK_ID_RE.match(task_id or ""):
        raise HTTPException(status_code=422, detail="task_id is not valid")
    cp = None
    branch = f"wip/chain/{task_id}"
    path = f"checkpoints/{task_id}.json"
    async with httpx.AsyncClient(timeout=20) as client:
        ref_resp = await client.get(
            f"{GITHUB_API}/repos/{GITHUB_REPO}/git/ref/heads/{branch}",
            headers=_github_headers(),
        )
        if ref_resp.status_code == 200:
            content_resp = await client.get(
                f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{path}?ref={branch}",
                headers=_github_headers(),
            )
            if content_resp.status_code == 200:
                data = content_resp.json()
                try:
                    cp = json.loads(base64.b64decode(data["content"]).decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001
                    cp = None
                if isinstance(cp, dict):
                    if auth["role"] == "user" and str(cp.get("user_id") or "") != auth["user_id"]:
                        raise HTTPException(status_code=403, detail="This task belongs to another account.")
                    if cp.get("status") != "done":
                        cp["status"] = "blocked"
                        cp["last_failure"] = {
                            "phase": cp.get("phase") or "execute",
                            "type": "cancelled",
                            "message": "Cancelled by user",
                            "at": _now_iso(),
                        }
                        cp.setdefault("notes", []).append(f"[cancel] cancelled by user at {_now_iso()}")
                        encoded = base64.b64encode(json.dumps(cp, indent=2).encode("utf-8")).decode("ascii")
                        await client.put(
                            f"{GITHUB_API}/repos/{GITHUB_REPO}/contents/{path}",
                            headers=_github_headers(),
                            json={
                                "message": f"cancel {task_id}",
                                "content": encoded,
                                "branch": branch,
                                "sha": data.get("sha"),
                            },
                        )
        elif ref_resp.status_code != 404:
            raise HTTPException(status_code=502, detail=f"GitHub read failed: {ref_resp.status_code}")
    _CANCELLED.add(task_id)
    _log_activity(task_id, "cancel requested", "Cancel was requested on the website. Worker stops at the next step.", user_id=str(auth.get("user_id") or (cp.get("user_id") if isinstance(cp, dict) else "") or ""))
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
    return {"cancelled": True, "task_id": task_id, "at": _now_iso()}


@app.post("/internal/activity")
async def internal_activity(payload: ActivityRequest, authorization: str | None = Header(default=None)):
    """Owner-only: worker stages push live progress events for a task."""
    verify_auth(authorization)
    if not TASK_ID_RE.match(payload.task_id):
        raise HTTPException(status_code=422, detail="task_id is not valid")
    _log_activity(payload.task_id, payload.event, payload.detail, payload.phase, payload.user_id)
    return {"ok": True, "at": _now_iso()}


@app.get("/internal/cancelled/{task_id}")
async def internal_cancelled(task_id: str, authorization: str | None = Header(default=None)):
    """Owner-only: worker stages check whether a task was cancelled."""
    verify_auth(authorization)
    return {"task_id": task_id, "cancelled": task_id in _CANCELLED}


async def _create_repo(name: str, user_token: str = "") -> tuple[str, str]:
    """Create a new public GitHub repo for a new app so Render can deploy it. Returns (full_name, error)."""
    token = (user_token or "").strip() or (os.environ.get("GITHUB_CREATE_TOKEN") or "").strip() or GITHUB_TOKEN
    owner = GITHUB_REPO.split("/", 1)[0]
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-factory-relay",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{GITHUB_API}/user/repos",
                headers=headers,
                json={
                    "name": name,
                    "private": False,
                    "auto_init": True,
                    "description": "App created by nach-ai",
                },
            )
            if r.status_code == 201:
                data = r.json() if r.content else {}
                return str(data.get("full_name") or f"{owner}/{name}"), ""
            if r.status_code == 422:
                return "", "A repository with this name already exists. Choose another name."
            if r.status_code in (401, 403, 404):
                return "", "The GitHub token cannot create repositories. Use a token with repo scope and permission to create repositories."
            return "", f"GitHub repo creation failed: HTTP {r.status_code}"
    except Exception as exc:  # noqa: BLE001
        return "", f"GitHub repo creation failed: {type(exc).__name__}"


async def _plan_index_entry(plan_id: str) -> dict | None:
    res = await _github_get(
        f"/repos/{GITHUB_REPO}/contents/plans/index.json?ref={PLANS_BRANCH}", allow_404=True
    )
    if not isinstance(res, dict) or "content" not in res:
        return None
    try:
        items = json.loads(base64.b64decode(res["content"]).decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None
    if isinstance(items, dict) and isinstance(items.get("plans"), list):
        items = items["plans"]
    for entry in items if isinstance(items, list) else []:
        if isinstance(entry, dict) and str(entry.get("plan_id") or "") == plan_id:
            return entry
    return None


def _filter_status_for_user(data: dict, uid: str) -> dict:
    out = dict(data)
    out["plans"] = [p for p in (out.get("plans") or []) if str(p.get("user_id") or "") == uid]
    out["runs"] = []
    cps = [
        c for c in (out.get("checkpoints") or [])
        if isinstance(c, dict) and str(c.get("user_id") or "") == uid
    ]
    out["checkpoints"] = cps
    out["briefs"] = [
        b for b in (out.get("briefs") or [])
        if isinstance(b, dict) and str(b.get("user_id") or "") == uid
    ]
    def _is_active(cp: dict) -> bool:
        status = cp.get("status")
        if status == "running":
            return True
        if status != "handed_off":
            return False
        failure = cp.get("last_failure") or {}
        return str(failure.get("type") or "") != "chain_limit"

    out["latest_run"] = None
    out["latest_checkpoint"] = cps[0] if cps else None
    out["active_checkpoint"] = next((c for c in cps if _is_active(c)), None)
    out["gated_checkpoint"] = next((c for c in cps if c.get("status") == "blocked"), None)
    out.pop("target_repos", None)
    counts = dict(out.get("counts") or {})
    counts["runs"] = 0
    counts["checkpoints"] = len(cps)
    out["counts"] = counts
    activity = out.get("activity") or {}
    out["activity"] = {
        tid: [e for e in events if str(e.get("user_id") or "") == uid]
        for tid, events in activity.items()
        if any(str(e.get("user_id") or "") == uid for e in events)
    }
    return out


@app.post("/auth/login")
async def auth_login(payload: LoginRequest):
    try:
        user = await accounts_store.authenticate(payload.name, payload.password)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    if not user:
        raise HTTPException(status_code=401, detail="Wrong name or password")
    return {"token": accounts_store.issue_session(user), "user": accounts_store.public_user(user)}


@app.get("/me")
async def me(authorization: str | None = Header(default=None)):
    auth = await resolve_auth(authorization)
    if auth["role"] == "owner":
        return {"role": "owner", "user": None}
    return {"role": "user", "user": auth["user"]}


@app.get("/admin/users")
async def admin_list_users(authorization: str | None = Header(default=None)):
    await require_owner(authorization)
    try:
        users = await accounts_store.list_users()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"users": users}


@app.post("/admin/users")
async def admin_create_user(
    payload: CreateUserRequest,
    authorization: str | None = Header(default=None),
):
    await require_owner(authorization)
    try:
        user = await accounts_store.create_user(payload.name, payload.password, payload.token_limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.patch("/admin/users/{user_id}")
async def admin_update_user(
    user_id: str,
    payload: UpdateUserRequest,
    authorization: str | None = Header(default=None),
):
    await require_owner(authorization)
    if not TASK_ID_RE.match(user_id):
        raise HTTPException(status_code=422, detail="user_id is not valid")
    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    try:
        user = await accounts_store.update_user(user_id, fields)
    except KeyError:
        raise HTTPException(status_code=404, detail="user not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.delete("/admin/users/{user_id}")
async def admin_delete_user(user_id: str, authorization: str | None = Header(default=None)):
    await require_owner(authorization)
    if not TASK_ID_RE.match(user_id):
        raise HTTPException(status_code=422, detail="user_id is not valid")
    try:
        removed = await accounts_store.delete_user(user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    if not removed:
        raise HTTPException(status_code=404, detail="user not found")
    return {"deleted": True, "user_id": user_id}


@app.get("/me/connections")
async def my_connections(authorization: str | None = Header(default=None)):
    auth = await resolve_auth(authorization)
    if auth["role"] != "user":
        return {"connections": {}, "note": "Owner mode uses the factory connections."}
    return {"connections": auth["user"].get("connections") or {}, "user": auth["user"]}


@app.post("/me/connections/github")
async def connect_github(
    payload: GitHubConnect,
    authorization: str | None = Header(default=None),
):
    auth = await resolve_auth(authorization)
    if auth["role"] != "user":
        raise HTTPException(status_code=400, detail="Log in as a user to connect a personal account")
    token = payload.token.strip()
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "ai-factory-relay"},
            )
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="GitHub could not be reached") from None
    if r.status_code != 200:
        raise HTTPException(status_code=422, detail="GitHub token was rejected")
    info = r.json() if isinstance(r.json(), dict) else {}
    try:
        user = await accounts_store.set_connection(
            auth["user_id"],
            "github",
            {"login": str(info.get("login") or ""), "name": str(info.get("name") or ""), "token": token},
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.post("/me/connections/render")
async def connect_render(
    payload: RenderConnect,
    authorization: str | None = Header(default=None),
):
    auth = await resolve_auth(authorization)
    if auth["role"] != "user":
        raise HTTPException(status_code=400, detail="Log in as a user to connect a personal account")
    api_key = payload.api_key.strip()
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                "https://api.render.com/v1/services?limit=1",
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            )
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="Render could not be reached") from None
    if r.status_code != 200:
        raise HTTPException(status_code=422, detail="Render API key was rejected")
    try:
        user = await accounts_store.set_connection(
            auth["user_id"],
            "render",
            {"api_key": api_key, "service_id": payload.service_id.strip()},
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.post("/me/connections/supabase")
async def connect_supabase(
    payload: SupabaseConnect,
    authorization: str | None = Header(default=None),
):
    auth = await resolve_auth(authorization)
    if auth["role"] != "user":
        raise HTTPException(status_code=400, detail="Log in as a user to connect a personal account")
    token = payload.access_token.strip()
    ref = payload.project_ref.strip()
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                "https://api.supabase.com/v1/projects",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="Supabase could not be reached") from None
    if r.status_code != 200:
        raise HTTPException(status_code=422, detail="Supabase access token was rejected")
    projects = r.json() if isinstance(r.json(), list) else []
    if ref and not any(isinstance(pr, dict) and str(pr.get("id") or "") == ref for pr in projects):
        raise HTTPException(status_code=422, detail="Supabase project ref was not found for this token")
    try:
        user = await accounts_store.set_connection(
            auth["user_id"],
            "supabase",
            {"access_token": token, "project_ref": ref},
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.delete("/me/connections/{provider}")
async def disconnect_provider(provider: str, authorization: str | None = Header(default=None)):
    auth = await resolve_auth(authorization)
    if auth["role"] != "user":
        raise HTTPException(status_code=400, detail="Log in as a user to change personal connections")
    if provider not in ("github", "render", "supabase"):
        raise HTTPException(status_code=422, detail="unknown provider")
    try:
        user = await accounts_store.clear_connection(auth["user_id"], provider)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    return {"user": user}


@app.get("/health")
async def health():
    return {"ok": True, "ts": _now_iso()}


@app.get("/internal/user-tokens/{uid}")
async def internal_user_tokens(uid: str, authorization: str | None = Header(default=None)):
    """Owner-only: pipeline jobs fetch a task owner's connected provider tokens."""
    verify_auth(authorization)
    if not re.match(r"^u-[a-f0-9]{12}$", uid or ""):
        raise HTTPException(status_code=422, detail="user_id is not valid")
    try:
        user = await accounts_store.get_user(uid)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    if not isinstance(user, dict):
        raise HTTPException(status_code=404, detail="user not found")
    conns = user.get("connections") if isinstance(user.get("connections"), dict) else {}
    gh = conns.get("github") if isinstance(conns.get("github"), dict) else {}
    rnd = conns.get("render") if isinstance(conns.get("render"), dict) else {}
    sb = conns.get("supabase") if isinstance(conns.get("supabase"), dict) else {}
    return {
        "user_id": uid,
        "tokens": {
            "github": str((gh or {}).get("token") or ""),
            "render": str((rnd or {}).get("api_key") or ""),
            "render_service_id": str((rnd or {}).get("service_id") or ""),
            "supabase": str((sb or {}).get("access_token") or ""),
            "supabase_project_ref": str((sb or {}).get("project_ref") or ""),
        },
    }


@app.post("/internal/usage")
async def internal_usage(payload: InternalUsageRequest, authorization: str | None = Header(default=None)):
    """Owner-only: pipeline stages add project-task token usage for a user."""
    verify_auth(authorization)
    if not re.match(r"^u-[a-f0-9]{12}$", payload.user_id or ""):
        raise HTTPException(status_code=422, detail="user_id is not valid")
    try:
        await accounts_store.add_usage(payload.user_id, int(payload.tokens))
        user = await accounts_store.get_user(payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
    if not isinstance(user, dict):
        raise HTTPException(status_code=404, detail="user not found")
    limit = int(user.get("token_limit") or 0)
    used = int(user.get("tokens_used") or 0)
    return {
        "ok": True,
        "user_id": payload.user_id,
        "tokens_used": used,
        "token_limit": limit,
        "exceeded": bool(limit > 0 and used >= limit),
    }


@app.post("/command")
async def send_command(
    payload: object = Body(...),
    authorization: str | None = Header(default=None),
):
    auth = await resolve_auth(authorization)
    raw = _raw_request(payload)
    item = normalize_command(raw)
    if auth["role"] == "user":
        user = auth["user"]
        limit = int(user.get("token_limit") or 0)
        used = int(user.get("tokens_used") or 0)
        if limit > 0 and used >= limit:
            raise HTTPException(
                status_code=429,
                detail="Token limit reached. Ask the owner to raise your limit.",
            )

    if item["mode"] == "project" and item.get("task_id") and item["task_id"] in _CANCELLED:
        # A new command with the same text starts fresh after a cancel.
        tid = item["task_id"]
        _CANCELLED.discard(tid)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                await client.delete(
                    f"{GITHUB_API}/repos/{GITHUB_REPO}/git/refs/heads/wip/chain/{tid}",
                    headers=_github_headers(),
                )
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass

    if item["mode"] == "project" and (item["target_repo"] == "new" or item.get("new_repo")):
        repo_name = str(item.get("new_repo") or "").strip()
        if not repo_name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,99}$", repo_name):
            raise HTTPException(
                status_code=422,
                detail="new_repo: give a valid repository name (2-100 letters, numbers, dots, dashes or underscores)",
            )
        create_token = ""
        if auth["role"] == "user":
            try:
                raw_user = await accounts_store.get_user(auth["user_id"])
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=502, detail=f"accounts unavailable: {type(exc).__name__}") from None
            conns = (raw_user or {}).get("connections") or {}
            gh = conns.get("github") if isinstance(conns.get("github"), dict) else {}
            create_token = str((gh or {}).get("token") or "").strip()
            if not create_token:
                raise HTTPException(
                    status_code=400,
                    detail="Connect your GitHub account in My connections first. New apps are created in your GitHub account.",
                )
        full_name, create_error = await _create_repo(repo_name, create_token)
        if create_error:
            raise HTTPException(status_code=502, detail=create_error)
        item["target_repo"] = full_name
        if full_name not in TARGET_REPOS:
            TARGET_REPOS.append(full_name)

    event_type = str(raw.get("event_type") or COMMAND_EVENT_TYPE).strip()
    action = str(raw.get("action") or item["action"]).strip().lower()
    if event_type not in ALLOWED_EVENT_TYPES:
        raise HTTPException(status_code=422, detail="event_type is not allowed")
    if action not in ALLOWED_ACTIONS or action != item["mode"]:
        raise HTTPException(status_code=422, detail="action is not allowed for this mode")

    client_msg_id = item["client_msg_id"]
    now = time.time()
    async with _LOCK:
        _prune_idempotency(now)
        cached = _IDEMPOTENCY.get(client_msg_id)
        if cached:
            cached["response"]["duplicate"] = True
            return cached["response"]

    client_payload = {
        "action": action,
        "mode": item["mode"],
        "thread_id": item["thread_id"],
        "message": item["message"],
        "command": item["command"],
        "client_msg_id": client_msg_id,
    }
    if item["task_id"]:
        client_payload["task_id"] = item["task_id"]
    elif item["mode"] == "plan":
        client_payload["concurrency_key"] = f"plan-{item['thread_id']}"
    else:
        client_payload["concurrency_key"] = f"chat-{item['thread_id']}"
    if item.get("plan_id"):
        client_payload["plan_id"] = item["plan_id"]
    if item.get("target_repo"):
        client_payload["target_repo"] = item["target_repo"]
    if item.get("upload_key"):
        client_payload["upload_key"] = item["upload_key"]
    if item.get("extra_repos"):
        client_payload["extra_repos"] = item["extra_repos"]
    if auth["user_id"]:
        client_payload["user_id"] = auth["user_id"]

    url = f"{GITHUB_API}/repos/{GITHUB_REPO}/dispatches"
    body = {"event_type": event_type, "client_payload": client_payload}
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(url, headers=_github_headers(), json=body)
    if r.status_code not in (200, 201, 204):
        raise HTTPException(status_code=502, detail=f"GitHub dispatch failed: {r.status_code}")

    response = {
        "dispatched": True,
        "duplicate": False,
        "mode": item["mode"],
        "action": action,
        "thread_id": item["thread_id"],
        "task_id": item["task_id"],
        "plan_id": item.get("plan_id", ""),
        "target_repo": item.get("target_repo", ""),
        "client_msg_id": client_msg_id,
        "at": _now_iso(),
    }
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
        _IDEMPOTENCY[client_msg_id] = {"at_ts": now, "response": dict(response)}
        _DISPATCHES.insert(
            0,
            {
                "client_msg_id": client_msg_id,
                "mode": item["mode"],
                "thread_id": item["thread_id"],
                "task_id": item["task_id"],
                "user_id": auth["user_id"],
                "at": response["at"],
            },
        )
        del _DISPATCHES[REPLY_MAX_ITEMS:]
    if item["task_id"]:
        _log_activity(
            item["task_id"], "dispatched",
            f"{item['mode']} command sent to GitHub Actions. Waiting for a runner to pick it up.",
            user_id=str(auth.get("user_id") or ""),
        )
    return response


@app.post("/notify")
async def notify(
    payload: PushPayload,
    authorization: str | None = Header(default=None),
):
    verify_auth(authorization)
    stored_body = payload.body[:1200]
    thread_ok = bool(payload.thread_id and THREAD_ID_RE.match(payload.thread_id))
    if thread_ok or payload.kind == "pipeline":
        async with _LOCK:
            _STATUS_CACHE["at"] = 0.0
            _remember(
                "briefs",
                {
                    "title": payload.title,
                    "body": stored_body,
                    "url": payload.url,
                    "live_url": payload.live_url,
                    "user_id": payload.user_id,
                    "thread_id": payload.thread_id if thread_ok else "",
                    "client_msg_id": payload.client_msg_id,
                    "kind": payload.kind,
                    "at": _now_iso(),
                },
                BRIEF_MAX_ITEMS,
            )
    if not _push_enabled():
        raise HTTPException(status_code=400, detail="PUSH_SUB_JSON not configured")
    sent, error = _send_push(payload.title, stored_body, payload.url)
    if not sent:
        raise HTTPException(status_code=502, detail=error)
    return {"sent": True}


@app.post("/reply")
async def reply(
    payload: ReplyPayload,
    authorization: str | None = Header(default=None),
):
    """Store a chat/brief reply for GET /status and send a best-effort push."""
    verify_auth(authorization)
    if not THREAD_ID_RE.match(payload.thread_id):
        raise HTTPException(status_code=422, detail="thread_id is not valid")
    plan_id = payload.plan_id.strip()
    if plan_id and not THREAD_ID_RE.match(plan_id):
        raise HTTPException(status_code=422, detail="plan_id is not valid")
    kind = payload.kind if payload.kind in ("chat", "plan") else "chat"
    if kind == "plan" and not plan_id:
        plan_id = payload.thread_id
    uid = payload.user_id.strip()
    if not uid:
        for dispatch in _DISPATCHES:
            if dispatch.get("client_msg_id") == payload.client_msg_id and dispatch.get("user_id"):
                uid = str(dispatch["user_id"])
                break
    item = {
        "thread_id": payload.thread_id,
        "client_msg_id": payload.client_msg_id,
        "message": payload.message[:30000],
        "model_id": payload.model_id[:120],
        "ok": bool(payload.ok),
        "kind": kind,
        "plan_id": plan_id,
        "goal": payload.goal[:300],
        "plan_rev": int(payload.plan_rev or 0),
        "user_id": uid,
        "at": _now_iso(),
    }
    async with _LOCK:
        _STATUS_CACHE["at"] = 0.0
        _remember("replies", item, REPLY_MAX_ITEMS)
    if uid and payload.tokens:
        try:
            await accounts_store.add_usage(uid, int(payload.tokens))
        except Exception:  # noqa: BLE001 - usage accounting must not drop a reply
            pass
    if kind == "plan":
        title = "Plan update" if payload.ok else "Plan unavailable"
        url = f"./#plan-{plan_id or payload.thread_id}"
    else:
        title = "Chat reply" if payload.ok else "Chat unavailable"
        url = f"./#chat-{payload.thread_id}"
    push_body = payload.message[:800]
    sent, error = _send_push(title, push_body, url) if _push_enabled() else (False, "push not configured")
    return {"stored": True, "sent": sent, "push_error": error or None, "at": item["at"]}


def _summarize_run(run: dict) -> dict:
    return {
        "id": run.get("id"),
        "name": run.get("name") or run.get("display_title") or "",
        "display_title": run.get("display_title") or "",
        "event": run.get("event") or "",
        "status": run.get("status") or "",
        "conclusion": run.get("conclusion"),
        "branch": run.get("head_branch") or "",
        "created_at": run.get("created_at") or "",
        "updated_at": run.get("updated_at") or "",
        "url": run.get("html_url") or "",
        "run_number": run.get("run_number"),
    }


def _summarize_checkpoint(task_id: str, cp: dict, branch: str, updated_at: str = "") -> dict:
    remaining = cp.get("remaining_steps") or []
    completed = cp.get("completed_steps") or []
    step_log = [s for s in (cp.get("step_log") or []) if isinstance(s, dict)]
    models_used: list[str] = []
    chars_total = 0
    tokens_total = 0
    for entry in step_log:
        mid = str(entry.get("model_id") or "").strip()
        if mid and mid not in models_used:
            models_used.append(mid)
        try:
            chars_total += int(entry.get("chars") or 0)
        except (TypeError, ValueError):
            pass
        try:
            tokens_total += int(entry.get("tokens") or 0)
        except (TypeError, ValueError):
            pass
    test_status = cp.get("test_status") if isinstance(cp.get("test_status"), dict) else {}
    notes = [str(n)[:300] for n in (cp.get("notes") or [])[-3:]]
    return {
        "task_id": task_id,
        "branch": branch,
        "user_id": str(cp.get("user_id") or ""),
        "command": str(cp.get("command") or "")[:500],
        "phase": cp.get("phase") or "",
        "status": cp.get("status") or "",
        "chain_seq": cp.get("chain_seq") or 0,
        "current_step": str(remaining[0])[:300] if remaining else "",
        "remaining_steps": len(remaining),
        "remaining_steps_list": [str(s)[:200] for s in remaining[:20]],
        "completed_steps": len(completed),
        "step_total": len(completed) + len(remaining),
        "step_log_count": len(step_log),
        "models_used": models_used[:10],
        "chars_generated": chars_total,
        "tokens_used": tokens_total,
        "target_repo": str(cp.get("target_repo") or ""),
        "target_branch": str(cp.get("target_branch") or ""),
        "pr_url": str(cp.get("pr_url") or ""),
        "created_at": str(cp.get("created_at") or ""),
        "paused_until": str(cp.get("paused_until") or ""),
        "quota_failures": int(cp.get("quota_failures") or 0),
        "compaction_count": int(cp.get("compaction_count") or 0),
        "test_status": {
            "ran": bool(test_status.get("ran")),
            "passed": test_status.get("passed"),
            "exit_code": test_status.get("exit_code"),
            "output_tail": str(test_status.get("output_tail") or "")[:600],
        },
        "notes": notes,
        "summary": str(cp.get("summary") or "")[:1200],
        "subagents": [
            {
                "name": str(s.get("name") or "")[:40],
                "task": str(s.get("task") or "")[:200],
                "status": str(s.get("status") or "")[:20],
                "done": int(s.get("done") or 0),
                "total": int(s.get("total") or 0),
            }
            for s in (cp.get("subagents") or [])[:8]
            if isinstance(s, dict)
        ],
        "test_passed": (cp.get("test_status") or {}).get("passed"),
        "last_failure": cp.get("last_failure"),
        "completed_steps_list": [str(s)[:160] for s in completed[:15]],
        "step_details": [
            {
                "step": str(d.get("step") or "")[:200],
                "explanation": str(d.get("explanation") or "")[:600],
                "status": str(d.get("status") or "")[:20],
                "substeps": [
                    {
                        "text": str(s.get("text") or "")[:200],
                        "status": str(s.get("status") or "")[:20],
                    }
                    for s in (d.get("substeps") or [])[:12]
                    if isinstance(s, dict)
                ],
            }
            for d in (cp.get("step_details") or [])[:30]
            if isinstance(d, dict)
        ],
        "files_touched": [str(f)[:120] for f in (cp.get("files_touched") or [])[:20]],
        "cycle_count": int(cp.get("cycle_count") or 0),
        "plan_id": str(cp.get("plan_id") or ""),
        "updated_at": cp.get("updated_at") or updated_at or "",
    }


async def _collect_status() -> dict:
    errors: list[str] = []
    runs: list[dict] = []
    checkpoints: list[dict] = []
    plans: list[dict] = []
    # One client = one TLS connection reused; all reads run in parallel.
    async with httpx.AsyncClient(timeout=15) as client:
        runs_res, br_res, plans_res = await asyncio.gather(
            _github_get(f"/repos/{GITHUB_REPO}/actions/runs?per_page=12", client=client),
            _github_get(f"/repos/{GITHUB_REPO}/branches?per_page=100", client=client),
            _github_get(f"/repos/{GITHUB_REPO}/contents/plans/index.json?ref={PLANS_BRANCH}", allow_404=True, client=client),
            return_exceptions=True,
        )
    if isinstance(plans_res, BaseException):
        errors.append("plans unavailable")
    elif isinstance(plans_res, dict) and "content" in plans_res:
        try:
            raw_index = base64.b64decode(plans_res["content"]).decode("utf-8", "replace")
            parsed_plans = json.loads(raw_index)
            if isinstance(parsed_plans, list):
                for entry in parsed_plans[:20]:
                    if not isinstance(entry, dict):
                        continue
                    pid = str(entry.get("plan_id") or "")
                    if not THREAD_ID_RE.match(pid):
                        continue
                    plans.append(
                        {
                            "plan_id": pid,
                            "user_id": str(entry.get("user_id") or ""),
                            "goal": str(entry.get("goal") or "")[:200],
                            "rev": int(entry.get("rev") or 0),
                            "updated_at": str(entry.get("updated_at") or ""),
                            "summary": str(entry.get("summary") or "")[:500],
                            "url": str(entry.get("url") or "")[:300],
                            "thread_id": pid,
                            "uploads": [str(x) for x in (entry.get("uploads") or []) if isinstance(x, str)][:10],
                        }
                    )
        except Exception:  # noqa: BLE001 - bad index must not break status
            errors.append("plans index unreadable")
    if isinstance(runs_res, BaseException):
        detail = getattr(runs_res, "detail", None)
        errors.append(str(detail) if detail else "workflow runs unavailable")
    else:
        runs = [_summarize_run(r) for r in ((runs_res or {}).get("workflow_runs") or [])]

    if isinstance(br_res, BaseException):
        detail = getattr(br_res, "detail", None)
        errors.append(str(detail) if detail else "checkpoints unavailable")
    else:
        branches = br_res or []
        wip_pairs: list[tuple[dict, str, str]] = []
        for branch in branches:
            if len(wip_pairs) >= 12:
                break
            branch_name = str(branch.get("name") or "")
            if not branch_name.startswith("wip/chain/"):
                continue
            task_id = branch_name.split("wip/chain/", 1)[1]
            if not TASK_ID_RE.match(task_id):
                continue
            wip_pairs.append((branch, branch_name, task_id))
        if wip_pairs:
            async with httpx.AsyncClient(timeout=15) as client:
                cp_results = await asyncio.gather(
                    *[
                        _github_get(
                            f"/repos/{GITHUB_REPO}/contents/checkpoints/{task_id}.json?ref={branch_name}",
                            allow_404=True,
                            client=client,
                        )
                        for _branch, branch_name, task_id in wip_pairs
                    ],
                    return_exceptions=True,
                )
            for (branch, branch_name, task_id), res in zip(wip_pairs, cp_results):
                try:
                    if isinstance(res, BaseException) or not res or "content" not in res:
                        continue
                    raw = base64.b64decode(res["content"]).decode("utf-8", "replace")
                    cp = json.loads(raw)
                    if isinstance(cp, dict):
                        commit = ((branch.get("commit") or {}).get("commit") or {})
                        checkpoints.append(
                            _summarize_checkpoint(
                                task_id, cp, branch_name, str(commit.get("committer", {}).get("date") or "")
                            )
                        )
                except Exception:  # noqa: BLE001 - one bad checkpoint must not break status
                    continue
        checkpoints.sort(key=lambda c: c.get("updated_at") or "", reverse=True)

    pipeline_runs = [r for r in runs if PIPELINE_WORKFLOW in (r.get("name") or "").lower() or r.get("event") in ("repository_dispatch", "workflow_dispatch")]
    latest_run = pipeline_runs[0] if pipeline_runs else (runs[0] if runs else None)
    briefs = list(_BRIEFS)
    for run in runs[:4]:
        if run.get("status") == "completed" and run.get("conclusion"):
            briefs.append(
                {
                    "title": f"{run.get('name') or 'Workflow'}: {run.get('conclusion')}",
                    "body": run.get("display_title") or run.get("event") or "",
                    "url": run.get("url") or "",
                    "at": run.get("updated_at") or run.get("created_at") or "",
                    "kind": "run",
                    "thread_id": "",
                }
            )
    briefs.sort(key=lambda b: b.get("at") or "", reverse=True)
    def _is_active(cp: dict) -> bool:
        status = cp.get("status")
        if status == "running":
            return True
        if status != "handed_off":
            return False
        # A handed_off checkpoint that stopped on the chain cap is not running.
        failure = cp.get("last_failure") or {}
        return str(failure.get("type") or "") != "chain_limit"

    active_cp = next((c for c in checkpoints if _is_active(c)), None)
    gated_cp = next((c for c in checkpoints if c.get("status") == "blocked"), None)
    return {
        "ok": True,
        "generated_at": _now_iso(),
        "latest_run": latest_run,
        "active_checkpoint": active_cp,
        "latest_checkpoint": checkpoints[0] if checkpoints else None,
        "gated_checkpoint": gated_cp,
        "runs": runs[:12],
        "checkpoints": checkpoints[:12],
        "plans": plans[:20],
        "briefs": briefs[:12],
        "replies": list(_REPLIES)[:25],
        "dispatches": list(_DISPATCHES)[:20],
        "counts": {"runs": len(runs), "checkpoints": len(checkpoints), "replies": len(_REPLIES)},
        "errors": errors,
    }


def _with_live(data: dict) -> dict:
    out = dict(data)
    out["replies"] = list(_REPLIES)[:25]
    out["dispatches"] = list(_DISPATCHES)[:20]
    out["activity"] = {tid: list(events)[-40:] for tid, events in list(_ACTIVITY.items())[-30:]}
    counts = dict(out.get("counts") or {})
    counts["replies"] = len(_REPLIES)
    out["counts"] = counts
    out["target_repos"] = TARGET_REPOS
    return out


@app.get("/plan/{plan_id}")
async def get_plan(plan_id: str, authorization: str | None = Header(default=None)):
    """Return a saved plan's markdown text for the PWA plan viewer."""
    auth = await resolve_auth(authorization)
    pid = (plan_id or "").strip()
    if not THREAD_ID_RE.match(pid):
        raise HTTPException(status_code=422, detail="plan_id is not valid")
    if auth["role"] == "user":
        entry = await _plan_index_entry(pid)
        if not isinstance(entry, dict) or str(entry.get("user_id") or "") != auth["user_id"]:
            raise HTTPException(status_code=404, detail="plan not found")
    res = await _github_get(
        f"/repos/{GITHUB_REPO}/contents/plans/{pid}.md?ref={PLANS_BRANCH}",
        allow_404=True,
    )
    if not isinstance(res, dict) or "content" not in res:
        raise HTTPException(status_code=404, detail="plan not found")
    try:
        text = base64.b64decode(res["content"]).decode("utf-8", "replace")
    except Exception:
        raise HTTPException(status_code=502, detail="plan could not be read")
    return {"plan_id": pid, "text": text[:200000], "sha": str(res.get("sha") or "")}


@app.get("/status")
async def status(authorization: str | None = Header(default=None)):
    auth = await resolve_auth(authorization)
    now = time.time()
    cached = _STATUS_CACHE.get("data")
    if cached and now - float(_STATUS_CACHE.get("at") or 0) < STATUS_CACHE_SECONDS:
        data = cached
    else:
        data = await _collect_status()
        _STATUS_CACHE["at"] = now
        _STATUS_CACHE["data"] = data
    out = _with_live(data)
    if auth["role"] == "user":
        uid = auth["user_id"]
        out = _filter_status_for_user(out, uid)
        out["replies"] = [r for r in _REPLIES if str(r.get("user_id") or "") == uid][:25]
        out["dispatches"] = [d for d in _DISPATCHES if str(d.get("user_id") or "") == uid][:20]
        counts = dict(out.get("counts") or {})
        counts["replies"] = len(out["replies"])
        out["counts"] = counts
    return out
