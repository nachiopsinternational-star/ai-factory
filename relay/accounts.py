"""User accounts for the AI Factory relay.

The owner keeps using RELAY_SECRET. The owner can create named users with a
password and a token limit. Users log in and get a signed session token.

Accounts, password hashes and connected-service credentials are stored as one
AES-GCM encrypted blob at ``accounts/accounts.json`` on the ``factory-plans``
branch of the factory repo. The key comes from RELAY_SECRET, which lives only
in the Render relay environment. The repo can be public; the blob is not
readable without that key.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

import httpx

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:  # pragma: no cover - dependency is in relay/requirements.txt
    AESGCM = None  # type: ignore

REPO = os.environ.get("GITHUB_REPO", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
RELAY_SECRET = os.environ.get("RELAY_SECRET", "")
GH_API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
BRANCH = "factory-plans"
PATH = "accounts/accounts.json"
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{1,39}$")
PBKDF2_ITERS = 200_000
SESSION_TTL_SECONDS = 7 * 24 * 3600
_LOCK = asyncio.Lock()
_CACHE: dict = {"at": 0.0, "data": None, "sha": None}
_BRANCH_OK = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _gh_headers() -> dict:
    return {
        "Authorization": f"Bearer {GH_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-factory-accounts",
        "Content-Type": "application/json",
    }


def _key() -> bytes:
    if not RELAY_SECRET:
        raise RuntimeError("RELAY_SECRET is not set")
    return hashlib.pbkdf2_hmac("sha256", RELAY_SECRET.encode("utf-8"), b"ai-factory-accounts-v1", 120_000, 32)


def _encrypt(data: dict) -> str:
    if AESGCM is None:
        raise RuntimeError("cryptography is not installed")
    nonce = os.urandom(12)
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(_key()).encrypt(nonce, raw, b"ai-factory-accounts-v1")
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def _decrypt(blob: str) -> dict:
    if AESGCM is None:
        raise RuntimeError("cryptography is not installed")
    raw = base64.urlsafe_b64decode(blob.encode("ascii"))
    if len(raw) < 13:
        raise ValueError("bad accounts blob")
    plain = AESGCM(_key()).decrypt(raw[:12], raw[12:], b"ai-factory-accounts-v1")
    data = json.loads(plain.decode("utf-8"))
    return data if isinstance(data, dict) else {"users": {}}


async def _ensure_branch() -> None:
    global _BRANCH_OK
    if _BRANCH_OK:
        return
    if not REPO or not GH_TOKEN:
        raise RuntimeError("GITHUB_REPO / GITHUB_TOKEN not set")
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(f"{GH_API}/repos/{REPO}/git/ref/heads/{BRANCH}", headers=_gh_headers())
        if r.status_code == 200:
            _BRANCH_OK = True
            return
        main = await client.get(f"{GH_API}/repos/{REPO}/git/ref/heads/main", headers=_gh_headers())
        if main.status_code != 200:
            raise RuntimeError(f"cannot read main ref: {main.status_code}")
        sha = ((main.json() or {}).get("object") or {}).get("sha", "")
        if not sha:
            raise RuntimeError("main ref has no sha")
        created = await client.post(
            f"{GH_API}/repos/{REPO}/git/refs",
            headers=_gh_headers(),
            json={"ref": f"refs/heads/{BRANCH}", "sha": sha},
        )
        if created.status_code not in (200, 201, 422):
            raise RuntimeError(f"cannot create accounts branch: {created.status_code}")
        _BRANCH_OK = True


async def _load(force: bool = False) -> tuple[dict, str | None]:
    if not force and _CACHE["data"] is not None and time.time() - float(_CACHE["at"] or 0) < 5.0:
        return _CACHE["data"], _CACHE["sha"]
    await _ensure_branch()
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(f"{GH_API}/repos/{REPO}/contents/{PATH}", headers=_gh_headers(), params={"ref": BRANCH})
        if r.status_code == 404:
            data, sha = {"users": {}}, None
        elif r.status_code == 200:
            item = r.json()
            sha = str(item.get("sha") or "")
            try:
                text = base64.b64decode(item.get("content") or "").decode("utf-8", "replace")
                env = json.loads(text)
                data = _decrypt(str(env.get("data") or ""))
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"accounts blob unreadable: {type(exc).__name__}") from None
            if not isinstance(data.get("users"), dict):
                data["users"] = {}
        else:
            raise RuntimeError(f"accounts read failed: {r.status_code}")
    _CACHE.update({"at": time.time(), "data": data, "sha": sha})
    return data, sha


async def _save(data: dict, sha: str | None, message: str) -> None:
    env = {"v": 1, "updated_at": _now(), "data": _encrypt(data)}
    body = {
        "message": message,
        "content": base64.b64encode(json.dumps(env, indent=2).encode("utf-8")).decode("ascii"),
        "branch": BRANCH,
    }
    if sha:
        body["sha"] = sha
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.put(f"{GH_API}/repos/{REPO}/contents/{PATH}", headers=_gh_headers(), json=body)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"accounts write failed: {r.status_code}")
        put = r.json() if r.content else {}
    _CACHE.update({"at": time.time(), "data": data, "sha": str((put.get("content") or {}).get("sha") or sha or "")})


def normalize_login(name: str) -> str:
    return " ".join((name or "").strip().split()).lower()


def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
    return f"pbkdf2${PBKDF2_ITERS}${base64.b64encode(salt).decode('ascii')}${base64.b64encode(digest).decode('ascii')}"


def _check_password(password: str, stored: str) -> bool:
    try:
        scheme, iters, salt_b64, hash_b64 = stored.split("$", 3)
        if scheme != "pbkdf2":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(hash_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters))
        return hmac.compare_digest(actual, expected)
    except Exception:  # noqa: BLE001
        return False


def public_user(user: dict) -> dict:
    conns = user.get("connections") if isinstance(user.get("connections"), dict) else {}
    status: dict[str, dict] = {}
    for provider in ("github", "render", "supabase"):
        c = conns.get(provider) if isinstance(conns.get(provider), dict) else None
        if not c:
            status[provider] = {"connected": False}
            continue
        if provider == "github":
            status[provider] = {"connected": True, "login": str(c.get("login") or ""), "name": str(c.get("name") or "")}
        elif provider == "render":
            status[provider] = {"connected": True, "service_id": str(c.get("service_id") or "")}
        else:
            status[provider] = {"connected": True, "project_ref": str(c.get("project_ref") or "")}
    return {
        "id": str(user.get("id") or ""),
        "name": str(user.get("name") or ""),
        "login": str(user.get("login") or ""),
        "token_limit": int(user.get("token_limit") or 0),
        "tokens_used": int(user.get("tokens_used") or 0),
        "disabled": bool(user.get("disabled")),
        "created_at": str(user.get("created_at") or ""),
        "updated_at": str(user.get("updated_at") or ""),
        "connections": status,
    }


def _find_by_login(data: dict, login: str) -> dict | None:
    for user in data.get("users", {}).values():
        if isinstance(user, dict) and user.get("login") == login:
            return user
    return None


async def create_user(name: str, password: str, token_limit: int) -> dict:
    name = " ".join((name or "").strip().split())
    login = normalize_login(name)
    if not LOGIN_RE.match(name or "") or not LOGIN_RE.match(login):
        raise ValueError("name must be 2 to 40 letters, numbers, spaces, dots, dashes or underscores")
    if len(password or "") < 6:
        raise ValueError("password must be at least 6 characters")
    if token_limit < 0:
        raise ValueError("token_limit must be 0 or more")
    async with _LOCK:
        data, sha = await _load(force=True)
        if _find_by_login(data, login):
            raise ValueError("a user with this name already exists")
        uid = "u-" + secrets.token_hex(6)
        user = {
            "id": uid,
            "name": name,
            "login": login,
            "password": _hash_password(password),
            "token_limit": int(token_limit),
            "tokens_used": 0,
            "disabled": False,
            "session_version": 1,
            "created_at": _now(),
            "updated_at": _now(),
            "connections": {},
        }
        data["users"][uid] = user
        await _save(data, sha, f"accounts: create user {login}")
        return public_user(user)


async def list_users() -> list[dict]:
    data, _ = await _load()
    users = [public_user(u) for u in data.get("users", {}).values() if isinstance(u, dict)]
    users.sort(key=lambda u: u.get("created_at") or "")
    return users


async def get_user(uid: str) -> dict | None:
    data, _ = await _load()
    user = data.get("users", {}).get(uid)
    return user if isinstance(user, dict) else None


async def update_user(uid: str, fields: dict) -> dict:
    async with _LOCK:
        data, sha = await _load(force=True)
        user = data.get("users", {}).get(uid)
        if not isinstance(user, dict):
            raise KeyError("user not found")
        if "name" in fields:
            name = " ".join(str(fields["name"] or "").strip().split())
            login = normalize_login(name)
            if not LOGIN_RE.match(name) or not LOGIN_RE.match(login):
                raise ValueError("name must be 2 to 40 letters, numbers, spaces, dots, dashes or underscores")
            other = _find_by_login(data, login)
            if other is not None and other.get("id") != uid:
                raise ValueError("a user with this name already exists")
            user["name"] = name
            user["login"] = login
        if "password" in fields:
            password = str(fields["password"] or "")
            if len(password) < 6:
                raise ValueError("password must be at least 6 characters")
            user["password"] = _hash_password(password)
            user["session_version"] = int(user.get("session_version") or 1) + 1
        if "token_limit" in fields:
            limit = int(fields["token_limit"])
            if limit < 0:
                raise ValueError("token_limit must be 0 or more")
            user["token_limit"] = limit
        if "disabled" in fields:
            user["disabled"] = bool(fields["disabled"])
            if user["disabled"]:
                user["session_version"] = int(user.get("session_version") or 1) + 1
        if "reset_usage" in fields and fields["reset_usage"]:
            user["tokens_used"] = 0
        user["updated_at"] = _now()
        await _save(data, sha, f"accounts: update user {user.get('login')}")
        return public_user(user)


async def delete_user(uid: str) -> bool:
    async with _LOCK:
        data, sha = await _load(force=True)
        if uid not in data.get("users", {}):
            return False
        user = data["users"].pop(uid)
        await _save(data, sha, f"accounts: delete user {user.get('login')}")
        return True


async def authenticate(name: str, password: str) -> dict | None:
    login = normalize_login(name)
    data, _ = await _load()
    user = _find_by_login(data, login)
    if not isinstance(user, dict) or user.get("disabled"):
        return None
    if not _check_password(password or "", str(user.get("password") or "")):
        return None
    return user


def _sign(payload: str) -> str:
    return hmac.new(RELAY_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest().hex()


def issue_session(user: dict) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(8)
    payload = f"{user['id']}.{int(user.get('session_version') or 1)}.{exp}.{nonce}"
    token = f"u.{payload}.{_sign(payload)}"
    return token


async def verify_session(token: str) -> dict | None:
    try:
        if not token.startswith("u."):
            return None
        parts = token.split(".")
        if len(parts) != 6:
            return None
        _, uid, sv, exp, nonce, sig = parts
        payload = f"{uid}.{sv}.{exp}.{nonce}"
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        if int(exp) < int(time.time()):
            return None
        user = await get_user(uid)
        if not isinstance(user, dict) or user.get("disabled"):
            return None
        if int(user.get("session_version") or 1) != int(sv):
            return None
        return user
    except Exception:  # noqa: BLE001
        return None


async def add_usage(uid: str, tokens: int) -> None:
    if not uid or tokens <= 0:
        return
    async with _LOCK:
        data, sha = await _load(force=True)
        user = data.get("users", {}).get(uid)
        if not isinstance(user, dict):
            return
        user["tokens_used"] = int(user.get("tokens_used") or 0) + int(tokens)
        user["updated_at"] = _now()
        await _save(data, sha, f"accounts: usage +{int(tokens)} for {user.get('login')}")


async def set_connection(uid: str, provider: str, connection: dict) -> dict:
    if provider not in ("github", "render", "supabase"):
        raise ValueError("unknown provider")
    async with _LOCK:
        data, sha = await _load(force=True)
        user = data.get("users", {}).get(uid)
        if not isinstance(user, dict):
            raise KeyError("user not found")
        conns = user.get("connections") if isinstance(user.get("connections"), dict) else {}
        conns[provider] = dict(connection, connected_at=_now())
        user["connections"] = conns
        user["updated_at"] = _now()
        await _save(data, sha, f"accounts: connect {provider} for {user.get('login')}")
        return public_user(user)


async def clear_connection(uid: str, provider: str) -> dict:
    async with _LOCK:
        data, sha = await _load(force=True)
        user = data.get("users", {}).get(uid)
        if not isinstance(user, dict):
            raise KeyError("user not found")
        conns = user.get("connections") if isinstance(user.get("connections"), dict) else {}
        conns.pop(provider, None)
        user["connections"] = conns
        user["updated_at"] = _now()
        await _save(data, sha, f"accounts: disconnect {provider} for {user.get('login')}")
        return public_user(user)
