"""Quick, non-chaining chat reply for mode="chat" commands.

One prompt, one answer, one notify. There is no checkpoint, no artifact, no
overflow continuation, and no repository_dispatch. If every provider is
unavailable or rate limited, the error text is reported back to the PWA and
the job stops.

The reply is posted to the Render relay POST /reply endpoint (bearer
RELAY_SECRET) so GET /status can show it and an optional Web Push can fire.
No secret value is printed.

CLI:
  python -m orchestrator.chat --message "How do I ..." \
      --thread-id web-abc123 --client-msg-id c-xyz
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

from orchestrator import router

CHAT_SYSTEM = """You are the quick-answer assistant in an autonomous software factory.
Answer the user's question directly and briefly (at most 180 words unless code is needed).
You cannot run tools, open pull requests, change files, or deploy anything.
If the user asks for a code change or project work, say to send it as a project task.
Never ask for or reveal secrets, tokens, or API keys.
Reply with plain text only."""


def _post_reply(relay_url: str, secret: str, payload: dict) -> tuple[bool, str]:
    url = relay_url.rstrip("/") + "/reply"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
            "User-Agent": "ai-factory-chat",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status in (200, 201), raw[:200]
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)[:160]


def answer(message: str, thread_id: str) -> dict:
    """Ask the architect role once. Returns {ok, text, model_id, error}."""
    session_id = f"chat-{thread_id}"[:80]
    try:
        result = router.ask_sync(
            role="architect",
            prompt=message,
            session_id=session_id,
            system=CHAT_SYSTEM,
            temperature=0.3,
            max_tokens=1200,
        )
        text = (result.get("content") or "").strip()
        if not text:
            return {"ok": False, "text": "The model returned an empty answer. Try again later.", "model_id": "", "error": "empty_answer"}
        return {"ok": True, "text": text, "model_id": str(result.get("model_id") or ""), "error": ""}
    except Exception as exc:  # noqa: BLE001 - keep chat non-fatal and short
        return {
            "ok": False,
            "text": "Could not get an answer now. Provider limit or outage. Try again later or send it as a project task.",
            "model_id": "",
            "error": str(exc)[:200],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.chat")
    parser.add_argument("--message", required=True)
    parser.add_argument("--thread-id", default="default-thread")
    parser.add_argument("--client-msg-id", default="")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    result = answer(args.message.strip(), args.thread_id)
    reply = {
        "thread_id": args.thread_id,
        "client_msg_id": args.client_msg_id or "chat-unknown",
        "message": result["text"][:4000],
        "model_id": result["model_id"],
        "ok": result["ok"],
    }

    relay_url = os.environ.get("RELAY_URL", "").strip()
    relay_secret = os.environ.get("RELAY_SECRET", "").strip()
    delivered = False
    delivery_note = ""
    if relay_url and relay_secret:
        delivered, delivery_note = _post_reply(relay_url, relay_secret, reply)
    else:
        delivery_note = "RELAY_URL or RELAY_SECRET not set; reply not posted"

    summary = {
        "ok": result["ok"],
        "thread_id": args.thread_id,
        "client_msg_id": reply["client_msg_id"],
        "model_id": result["model_id"],
        "chars": len(result["text"]),
        "delivered": delivered,
        "note": delivery_note,
    }
    print(json.dumps(summary))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write("### Chat reply\n\n")
                fh.write(f"- Thread: `{args.thread_id}`\n")
                fh.write(f"- Model: `{result['model_id'] or 'n/a'}`\n")
                fh.write(f"- Delivered to relay: `{delivered}`\n\n")
                fh.write(result["text"] + "\n")
        except OSError:
            pass
    target = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"ok={'true' if result['ok'] else 'false'}\n")
            fh.write(f"delivered={'true' if delivered else 'false'}\n")
    if not result["ok"] and result["error"]:
        print(f"chat note: {result['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
