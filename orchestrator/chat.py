"""Quick, non-chaining chat reply for mode="chat" commands.

Fast path: calls provider HTTP APIs directly with the standard library only.
No litellm import and no pip install are needed, so the chat job starts and
answers in seconds. Providers are tried in order: Gemini -> Groq -> OpenRouter.
Each call has one short attempt, so a slow or dead provider does not hold up
the answer. If every provider fails, the error text is reported to the PWA.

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

CHAT_SYSTEM = """You are the assistant in an autonomous software factory.
Give a thorough, comprehensive answer. Think carefully before you answer, and cover
the important details, reasoning, examples, and concrete steps. Do not shorten the
answer when the question needs depth. Keep it short only for truly simple questions.

Be decisive. Do not ask the user to confirm, approve, or validate your answer.
Do not end with questions such as "Does this look good?" or "Should I proceed?".
Ask a question only when the request is truly ambiguous and you cannot continue
without an answer.

When you must ask the user to choose, give 2 to 5 concrete options. Put each
option on its own line inside this exact block at the very end of your reply:
<!-- OPTIONS:START -->
- First option
- Second option
<!-- OPTIONS:END -->
Make each option short and self-contained, so it makes sense when the user sends
it alone. Put your question in the reply text before the block. Never use the
block when you are not asking a question.

You cannot run tools, open pull requests, change files, or deploy anything.
If the user asks for a code change or project work, say to send it as a project task.
Never ask for or reveal secrets, tokens, or API keys.
Reply with plain text only."""

REQUEST_TIMEOUT_SECONDS = 60
MAX_OUTPUT_TOKENS = 4096

# (env var, label, kind, model) in fastest-first order.
PROVIDERS: tuple[tuple[str, str, str, str], ...] = (
    ("GEMINI_API_KEY", "gemini-flash-lite", "gemini", "gemini-3.5-flash-lite"),
    ("GEMINI_API_KEY_BACKUP", "gemini-flash-lite-2", "gemini", "gemini-3.5-flash-lite"),
    ("GROQ_API_KEY", "groq-gpt-oss-120b", "groq", "openai/gpt-oss-120b"),
    ("GROQ_API_KEY_BACKUP", "groq-gpt-oss-120b-2", "groq", "openai/gpt-oss-120b"),
    ("OPENROUTER_API_KEY", "openrouter-nemotron", "openrouter", "nvidia/nemotron-3.5-lightning:free"),
)


def _post_json(url: str, headers: dict, body: dict, timeout: int = REQUEST_TIMEOUT_SECONDS) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else {}


def _ask_gemini(
    key: str,
    model: str,
    message: str,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    body = {
        "systemInstruction": {"parts": [{"text": system or CHAT_SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": message}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": max_tokens or MAX_OUTPUT_TOKENS},
    }
    data = _post_json(url, {"Content-Type": "application/json"}, body, timeout=timeout)
    candidate = (data.get("candidates") or [{}])[0] or {}
    parts = ((candidate.get("content") or {}).get("parts")) or []
    usage = data.get("usageMetadata") or {}
    tokens = int(
        usage.get("totalTokenCount")
        or (int(usage.get("promptTokenCount") or 0) + int(usage.get("candidatesTokenCount") or 0))
        or 0
    )
    return "".join(str(p.get("text") or "") for p in parts).strip(), tokens


def _ask_openai_compat(
    url: str,
    key: str,
    model: str,
    message: str,
    extra: dict | None = None,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> str:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "X-Title": "ai-factory",
    }
    if extra:
        headers.update(extra)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system or CHAT_SYSTEM},
            {"role": "user", "content": message},
        ],
        "temperature": 0.3,
        "max_tokens": max_tokens or MAX_OUTPUT_TOKENS,
    }
    data = _post_json(url, headers, body, timeout=timeout)
    choice = (data.get("choices") or [{}])[0] or {}
    usage = data.get("usage") or {}
    tokens = int(usage.get("total_tokens") or 0)
    return str((choice.get("message") or {}).get("content") or "").strip(), tokens


def ask(
    message: str,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    """Ask the first working provider once. Returns {ok, text, model_id, error}."""
    errors: list[str] = []
    for env_name, label, kind, model in PROVIDERS:
        key = os.environ.get(env_name, "").strip()
        if not key:
            continue
        tokens = 0
        try:
            if kind == "gemini":
                text, tokens = _ask_gemini(key, model, message, system=system, max_tokens=max_tokens, timeout=timeout)
            elif kind == "groq":
                text, tokens = _ask_openai_compat(
                    "https://api.groq.com/openai/v1/chat/completions",
                    key,
                    model,
                    message,
                    system=system,
                    max_tokens=max_tokens,
                    timeout=timeout,
                )
            else:
                text, tokens = _ask_openai_compat(
                    "https://openrouter.ai/api/v1/chat/completions",
                    key,
                    model,
                    message,
                    extra={"HTTP-Referer": "https://ai-factory-pwa.onrender.com"},
                    system=system,
                    max_tokens=max_tokens,
                    timeout=timeout,
                )
        except Exception as exc:  # noqa: BLE001 - try the next fast provider
            errors.append(f"{env_name}:{type(exc).__name__}")
            continue
        if text:
            return {"ok": True, "text": text, "model_id": f"chat-{label}", "error": "", "tokens": tokens}
        errors.append(f"{env_name}:empty")
    return {
        "ok": False,
        "text": "Could not get an answer now. Provider limit or outage. Try again later or send it as a project task.",
        "model_id": "",
        "error": "; ".join(errors)[:300] or "no provider key configured",
    }


def answer(message: str, thread_id: str) -> dict:
    """Backward-compatible wrapper around ask()."""
    return ask(message)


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
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status in (200, 201), raw[:200]
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)[:160]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.chat")
    parser.add_argument("--message", required=True)
    parser.add_argument("--thread-id", default="default-thread")
    parser.add_argument("--client-msg-id", default="")
    parser.add_argument("--user-id", default="")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    result = answer(args.message.strip(), args.thread_id)
    reply = {
        "thread_id": args.thread_id,
        "client_msg_id": args.client_msg_id or "chat-unknown",
        "message": result["text"][:30000],
        "model_id": result["model_id"],
        "ok": result["ok"],
        "user_id": args.user_id,
        "tokens": int(result.get("tokens") or 0),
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
