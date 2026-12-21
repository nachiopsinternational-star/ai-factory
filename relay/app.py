import json
import os
import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from pywebpush import webpush, WebPushException

app = FastAPI()

ALLOWED_ORIGIN = os.environ["PWA_ORIGIN"]  # e.g. https://your-pwa.onrender.com
GITHUB_REPO = os.environ["GITHUB_REPO"]    # owner/repo
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]  # fine-grained PAT (Actions: write, Contents: read)
RELAY_SECRET = os.environ["RELAY_SECRET"]  # shared bearer secret for PWA -> relay
VAPID_PRIVATE_KEY = os.environ["VAPID_PRIVATE_KEY"]
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com")

# For a single-user setup, store this JSON string in env or update via /subscribe
PUSH_SUB_JSON = os.environ.get("PUSH_SUB_JSON", "")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[ALLOWED_ORIGIN],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


class CommandPayload(BaseModel):
    command: str
    meta: dict = {}


class PushPayload(BaseModel):
    title: str
    body: str
    url: str = "/"


def verify_auth(authorization: str | None):
    if not authorization or authorization != f"Bearer {RELAY_SECRET}":
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/command")
async def send_command(payload: CommandPayload, authorization: str | None = Header(default=None)):
    verify_auth(authorization)
    url = f"https://api.github.com/repos/{GITHUB_REPO}/dispatches"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }
    body = {
        "event_type": "agent_command",
        "client_payload": {"command": payload.command, "meta": payload.meta},
    }
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(url, headers=headers, json=body)
    if r.status_code not in (200, 201, 204):
        raise HTTPException(status_code=502, detail=f"GitHub dispatch failed: {r.status_code}")
    return {"dispatched": True}


@app.post("/notify")
def notify(payload: PushPayload, authorization: str | None = Header(default=None)):
    verify_auth(authorization)
    if not PUSH_SUB_JSON:
        raise HTTPException(status_code=400, detail="PUSH_SUB_JSON not configured")
    sub = json.loads(PUSH_SUB_JSON)
    try:
        webpush(
            subscription_info=sub,
            data=json.dumps({"title": payload.title, "body": payload.body, "url": payload.url}),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": VAPID_SUBJECT},
        )
    except WebPushException as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"sent": True}
