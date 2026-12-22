"""Best-effort milestone notifications to the Render relay.

Courses: POST /notify with the shared RELAY_SECRET. Never raises, never prints
secrets. When RELAY_URL or RELAY_SECRET is missing it does nothing.

The relay stores the brief for GET /status and sends a Web Push when
PUSH_SUB_JSON is configured. The PWA also speaks new briefs when voice is on.
"""
from __future__ import annotations

import json
import os
import urllib.request


def notify(
    title: str,
    body: str = "",
    url: str = "./#projects",
    kind: str = "pipeline",
    thread_id: str = "",
    client_msg_id: str = "",
    timeout: int = 10,
) -> bool:
    relay_url = os.environ.get("RELAY_URL", "").strip()
    secret = os.environ.get("RELAY_SECRET", "").strip()
    if not relay_url or not secret:
        return False
    payload = {
        "title": (title or "Update")[:120],
        "body": (body or "")[:1200],
        "url": (url or "./#projects")[:300],
        "kind": (kind or "pipeline")[:20],
        "thread_id": (thread_id or "")[:60],
        "client_msg_id": (client_msg_id or "")[:80],
    }
    req = urllib.request.Request(
        relay_url.rstrip("/") + "/notify",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
            "User-Agent": "ai-factory-notify",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:  # noqa: BLE001 - notifications are best effort
        return False
