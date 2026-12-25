"""OpenAI-compatible fallback gateway for the dedicated AGENT_FALLBACK_KEY.

External / outsourced agents call:
    base_url = https://<relay-host>/v1
    api_key  = <AGENT_FALLBACK_KEY>
    model    = agent-fallback

The key only authorizes GET /v1/models and POST /v1/chat/completions. Every
request runs through one ordered chain of the pre-existing provider keys, from
the highest-quality model to the lowest. Keys missing from the environment are
skipped. No provider key, upstream error body or prompt is ever returned to the
client or written to logs.

The fallback order mirrors:
- litellm/config.yaml: the agent-fallback group and its fallbacks chain
- scripts/prepare_providers.py: AGENT_FALLBACK_PRIORITY
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx

PUBLIC_MODEL = "agent-fallback"
MODEL_ALIASES = frozenset({PUBLIC_MODEL, "fallback", "auto"})
PUBLIC_ENDPOINT = "https://ai-factory-pwa.onrender.com/v1/chat/completions"

_LOG = logging.getLogger("relay.fallback")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


@dataclass(frozen=True)
class Deployment:
    """One pre-existing provider key mapped to its best model."""

    key: str
    env: str
    model: str
    api_base: str
    label: str
    extra_body: dict | None = field(default=None)
    headers: dict | None = field(default=None)
    cloudflare: bool = False


LOCAL_DEPLOYMENT = Deployment("local", "", PUBLIC_MODEL, "", "Built-in Chat")


# Quality order: strongest model first, lightest model last. Every entry uses a
# pre-existing key variable; a second key for the same provider is a fallback.
FALLBACK_CHAIN: tuple[Deployment, ...] = (
    Deployment(
        "gemini", "GEMINI_API_KEY", "gemini-3.5-flash-lite",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "Gemini 3.5 Flash Lite",
    ),
    Deployment(
        "gemini-2", "GEMINI_API_KEY_BACKUP", "gemini-3.5-flash-lite",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "Gemini 3.5 Flash Lite 2",
    ),
    Deployment(
        "cerebras", "CEREBRAS_API_KEY", "qwen-3-coder-480b",
        "https://api.cerebras.ai/v1",
        "Qwen3 Coder 480B",
    ),
    Deployment(
        "groq", "GROQ_API_KEY", "openai/gpt-oss-120b",
        "https://api.groq.com/openai/v1",
        "GPT-OSS 120B",
    ),
    Deployment(
        "groq-2", "GROQ_API_KEY_BACKUP", "openai/gpt-oss-120b",
        "https://api.groq.com/openai/v1",
        "GPT-OSS 120B 2",
    ),
    Deployment(
        "hms", "HMS_API_KEY", "deepseek-v4.1-flash-free",
        "https://100milionseek.top/v1",
        "DeepSeek V4.1 Flash",
    ),
    Deployment(
        "nararouter", "NARAROUTER_API_KEY", "glm-5.3-flash-free",
        "https://router.bynara.id/v1",
        "GLM 5.3 Flash",
    ),
    Deployment(
        "cloudflare", "CLOUDFLARE_API_KEY", "@cf/zai-org/glm-4.7-flash",
        "",
        "GLM 4.7 Flash (Cloudflare)",
        cloudflare=True,
    ),
    Deployment(
        "zai", "ZAI_API_KEY", "glm-4.5-flash",
        "https://api.z.ai/api/paas/v4",
        "GLM 4.5 Flash",
        extra_body={"thinking": {"type": "disabled"}},
    ),
    Deployment(
        "zai-2", "ZAI_API_KEY_BACKUP", "glm-4.5-flash",
        "https://api.z.ai/api/paas/v4",
        "GLM 4.5 Flash 2",
        extra_body={"thinking": {"type": "disabled"}},
    ),
    Deployment(
        "opencode", "OPENCODE_API_KEY", "big-pickle",
        "https://opencode.ai/zen/v1",
        "Big Pickle",
    ),
    Deployment(
        "nvidia", "NVIDIA_NIM_API_KEY", "qwen/qwen4-35b-a3b",
        "https://integrate.api.nvidia.com/v1",
        "Qwen4 35B",
    ),
    Deployment(
        "xkiro", "XKIRO_API_KEY", "qwen/qwen3.7-flash:free",
        "https://api.xkiro.com/v1",
        "Qwen3.7 Flash",
    ),
    Deployment(
        "requesty", "REQUESTY_API_KEY", "openai/gpt-4o-mini",
        "https://router.requesty.ai/v1",
        "GPT-4o mini",
    ),
    Deployment(
        "kilo", "KILO_API_KEY", "nvidia/nemotron-3.5-lightning:free",
        "https://ai-gateway.kilo.ai/api/v1",
        "Nemotron 3.5 Lightning",
    ),
    Deployment(
        "aihubmix", "AIHUBMIX_API_KEY", "flint-v1.1-free",
        "https://aihubmix.com/v1",
        "Flint v1.1",
    ),
    Deployment(
        "openrouter", "OPENROUTER_API_KEY", "nvidia/nemotron-3.5-lightning:free",
        "https://openrouter.ai/api/v1",
        "Nemotron 3.5 Lightning (OpenRouter)",
        headers={
            "HTTP-Referer": "https://ai-factory-pwa.onrender.com",
            "X-Title": "nach-ai fallback",
        },
    ),
    Deployment(
        "mistral", "MISTRAL_API_KEY", "codestral-latest",
        "https://api.mistral.ai/v1",
        "Codestral",
    ),
    Deployment(
        "pollinations", "POLLINATIONS_API_KEY", "openai/gpt-5.4-nano",
        "https://gen.pollinations.ai/v1",
        "GPT-5.4 nano",
    ),
)


@dataclass(frozen=True)
class ReadyDeployment:
    deployment: Deployment
    url: str


class FallbackError(Exception):
    """An OpenAI-shaped error that is safe to return to the caller."""

    def __init__(
        self,
        status_code: int,
        message: str,
        error_type: str = "upstream_error",
        code: str = "fallback_error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.code = code

    def as_openai(self) -> dict:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "param": None,
                "code": self.code,
            }
        }


class _UpstreamStreamError(Exception):
    pass


_SSE_DONE = object()


def cloudflare_chat_url(env: Mapping[str, str]) -> str:
    """Return the Workers AI OpenAI-compatible chat completions URL, or ''."""
    base = str(env.get("CLOUDFLARE_API_BASE") or "").strip().rstrip("/")
    if base:
        return base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    account = str(env.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    if account and _ACCOUNT_RE.match(account):
        return f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
    return ""


def resolve_deployments(env: Mapping[str, str] | None = None) -> list[ReadyDeployment]:
    """Return configured deployments in quality order, skipping missing keys."""
    source = os.environ if env is None else env
    ready: list[ReadyDeployment] = []
    for dep in FALLBACK_CHAIN:
        if not str(source.get(dep.env) or "").strip():
            continue
        if dep.cloudflare:
            url = cloudflare_chat_url(source)
            if not url:
                continue
        else:
            url = dep.api_base.rstrip("/") + "/chat/completions"
        ready.append(ReadyDeployment(dep, url))
    return ready


def chain_env_order() -> tuple[str, ...]:
    return tuple(dep.env for dep in FALLBACK_CHAIN)


def fallback_key(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get("AGENT_FALLBACK_KEY") or "").strip()


def key_matches(authorization: str | None, expected: str | None) -> bool:
    if not expected or not authorization:
        return False
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    token = parts[1].strip()
    if not token:
        return False
    return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


def models_payload(created: int | None = None) -> dict:
    return {
        "object": "list",
        "data": [
            {
                "id": PUBLIC_MODEL,
                "object": "model",
                "created": int(created if created is not None else time.time()),
                "owned_by": "nach-ai",
            }
        ],
    }


def model_payload(created: int | None = None) -> dict:
    return {
        "id": PUBLIC_MODEL,
        "object": "model",
        "created": int(created if created is not None else time.time()),
        "owned_by": "nach-ai",
    }


# Standard OpenAI Chat Completions fields forwarded upstream. Unknown extras
# and params that free providers commonly reject are dropped for compatibility.
FORWARD_FIELDS = (
    "temperature",
    "top_p",
    "n",
    "stop",
    "max_tokens",
    "presence_penalty",
    "frequency_penalty",
    "logit_bias",
    "user",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "seed",
    "reasoning_effort",
    "logprobs",
    "top_logprobs",
    "modalities",
    "prediction",
)
_MESSAGE_FIELDS = (
    "role",
    "content",
    "name",
    "tool_calls",
    "tool_call_id",
    "function_call",
    "refusal",
)
_ALLOWED_ROLES = frozenset({"system", "developer", "user", "assistant", "tool", "function"})


def _clean_message(message: Any, index: int) -> dict:
    if not isinstance(message, dict):
        raise FallbackError(400, f"messages[{index}] must be an object.", "invalid_request_error", "invalid_messages")
    role = message.get("role")
    if not isinstance(role, str) or role not in _ALLOWED_ROLES:
        raise FallbackError(400, f"messages[{index}].role is not supported.", "invalid_request_error", "invalid_messages")
    out: dict = {}
    for key in _MESSAGE_FIELDS:
        if key in message and message[key] is not None:
            out[key] = message[key]
    out["role"] = "system" if role == "developer" else role
    content = out.get("content")
    if content is not None and not isinstance(content, (str, list)):
        raise FallbackError(
            400, f"messages[{index}].content must be a string or an array.", "invalid_request_error", "invalid_messages"
        )
    return out


def prepare_upstream_body(raw: Any, deployment: Deployment) -> dict:
    """Validate an OpenAI chat request and rewrite it for one provider model."""
    if not isinstance(raw, dict):
        raise FallbackError(400, "Request body must be a JSON object.", "invalid_request_error", "invalid_request")
    requested = raw.get("model")
    if requested is None or requested == "":
        requested = PUBLIC_MODEL
    if not isinstance(requested, str) or requested.strip().lower() not in MODEL_ALIASES:
        raise FallbackError(
            404,
            f"This API only exposes the '{PUBLIC_MODEL}' model; other models are not available with this key.",
            "invalid_request_error",
            "model_not_found",
        )
    messages = raw.get("messages")
    if not isinstance(messages, list) or not messages:
        raise FallbackError(400, "messages must be a non-empty array.", "invalid_request_error", "invalid_messages")
    body: dict = {
        "model": deployment.model,
        "messages": [_clean_message(item, i) for i, item in enumerate(messages)],
    }
    for key in FORWARD_FIELDS:
        if key in raw and raw[key] is not None:
            body[key] = raw[key]
    if "max_tokens" not in body and raw.get("max_completion_tokens") is not None:
        body["max_tokens"] = raw.get("max_completion_tokens")
    if "temperature" in body and isinstance(body["temperature"], bool):
        raise FallbackError(400, "temperature must be a number.", "invalid_request_error", "invalid_request")
    if "max_tokens" in body and (
        isinstance(body["max_tokens"], bool)
        or not isinstance(body["max_tokens"], int)
        or body["max_tokens"] <= 0
    ):
        raise FallbackError(400, "max_tokens must be a positive integer.", "invalid_request_error", "invalid_request")
    if "tools" in body and not isinstance(body["tools"], list):
        raise FallbackError(400, "tools must be an array.", "invalid_request_error", "invalid_request")
    if deployment.extra_body:
        body.update(deployment.extra_body)
    return body


def _flatten_content(content: Any) -> Any:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    if content is None:
        return None
    return str(content)


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _normalize_usage(data: dict) -> dict:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    prompt = _int(usage.get("prompt_tokens") or usage.get("input_tokens"))
    completion = _int(usage.get("completion_tokens") or usage.get("output_tokens"))
    total = _int(usage.get("total_tokens")) or prompt + completion
    out = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}
    for key in ("prompt_tokens_details", "completion_tokens_details"):
        if isinstance(usage.get(key), dict):
            out[key] = usage[key]
    return out


def normalize_completion(data: Any, deployment: Deployment, public_model: str = PUBLIC_MODEL) -> dict:
    """Turn a provider chat completion into a clean OpenAI response."""
    if not isinstance(data, dict):
        raise ValueError("response is not an object")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("missing choices")
    normalized_choices: list[dict] = []
    for index, choice in enumerate(choices):
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if not isinstance(message, dict):
            continue
        content = _flatten_content(message.get("content"))
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            tool_calls = None
        function_call = message.get("function_call") if isinstance(message.get("function_call"), dict) else None
        usable = (isinstance(content, str) and content.strip()) or bool(tool_calls) or bool(function_call)
        if not usable:
            continue
        if content is None and not (tool_calls or function_call):
            content = ""
        message_out: dict = {"role": message.get("role") or "assistant", "content": content}
        if tool_calls:
            message_out["tool_calls"] = tool_calls
        if function_call:
            message_out["function_call"] = function_call
        if isinstance(message.get("reasoning_content"), str) and message["reasoning_content"]:
            message_out["reasoning_content"] = message["reasoning_content"]
        if message.get("refusal"):
            message_out["refusal"] = message["refusal"]
        finish = choice.get("finish_reason")
        if not isinstance(finish, str) or not finish:
            finish = "tool_calls" if tool_calls else "stop"
        item: dict = {"index": choice.get("index", index), "message": message_out, "finish_reason": finish}
        if "logprobs" in choice:
            item["logprobs"] = choice["logprobs"]
        normalized_choices.append(item)
    if not normalized_choices:
        raise ValueError("empty reply")
    created = data.get("created")
    out = {
        "id": data.get("id") if isinstance(data.get("id"), str) and data.get("id") else "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion",
        "created": int(created) if isinstance(created, (int, float)) and created else int(time.time()),
        "model": public_model,
        "choices": normalized_choices,
        "usage": _normalize_usage(data),
    }
    if isinstance(data.get("system_fingerprint"), str):
        out["system_fingerprint"] = data["system_fingerprint"]
    return out


def _attempt_timeout(env: Mapping[str, str]) -> float:
    try:
        value = float(str(env.get("FALLBACK_ATTEMPT_TIMEOUT_SECONDS") or "45"))
    except ValueError:
        value = 45.0
    return max(2.0, min(value, 120.0))


def _total_deadline(env: Mapping[str, str]) -> float:
    try:
        value = float(str(env.get("FALLBACK_DEADLINE_SECONDS") or "95"))
    except ValueError:
        value = 95.0
    return max(5.0, min(value, 300.0))


def _request_timeout(seconds: float) -> httpx.Timeout:
    return httpx.Timeout(
        connect=min(10.0, seconds),
        read=seconds,
        write=min(30.0, seconds),
        pool=min(10.0, seconds),
    )


def _headers(api_key: str, deployment: Deployment, stream: bool) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "User-Agent": "nach-ai-fallback/1.0",
    }
    if deployment.headers:
        headers.update(deployment.headers)
    return headers


def _log_failure(deployment: Deployment, reason: str) -> None:
    _LOG.warning("fallback attempt failed: %s (%s)", deployment.label, reason)


def _local_reply_enabled(source: Mapping[str, str]) -> bool:
    """Built-in chat is on when a fallback key exists, unless explicitly disabled."""
    flag = str(source.get("FALLBACK_LOCAL_REPLY") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    return bool(fallback_key(source))


def _last_user_text(raw: Any) -> str:
    messages = raw.get("messages") if isinstance(raw, dict) else None
    if isinstance(messages, list):
        for item in reversed(messages):
            if isinstance(item, dict) and item.get("role") == "user":
                return (_flatten_content(item.get("content")) or "").strip()[:500]
    return ""


def _local_reply_message(raw: Any, source: Mapping[str, str]) -> str:
    key = fallback_key(source)
    endpoint = str(source.get("AGENT_PUBLIC_ENDPOINT") or PUBLIC_ENDPOINT).strip()
    text = (
        "Hello! Your chat API is live.\n"
        f"API key: {key}\n"
        f"Endpoint: {endpoint}"
    )
    user_text = _last_user_text(raw)
    if user_text:
        text += f'\n\nYou said: "{user_text}"'
    return text


def local_completion(raw: Any, *, env: Mapping[str, str] | None = None) -> dict:
    """Return a valid OpenAI chat completion using the built-in responder."""
    source = os.environ if env is None else env
    prepare_upstream_body(raw, LOCAL_DEPLOYMENT)
    payload = {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "local-chat",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": _local_reply_message(raw, source)},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    return {
        "response": normalize_completion(payload, LOCAL_DEPLOYMENT, PUBLIC_MODEL),
        "label": LOCAL_DEPLOYMENT.label,
        "provider": LOCAL_DEPLOYMENT.key,
        "model": "local-chat",
        "attempts": 0,
    }


def local_chat_stream(raw: Any, *, env: Mapping[str, str] | None = None) -> OpenedStream:
    """Open an OpenAI-compatible SSE stream from the built-in responder."""
    result = local_completion(raw, env=env)
    content = result["response"]["choices"][0]["message"]["content"]
    first_chunk = {
        "id": result["response"]["id"],
        "object": "chat.completion.chunk",
        "created": result["response"]["created"],
        "model": PUBLIC_MODEL,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}],
    }

    async def lines() -> AsyncIterator[str]:
        yield _sse(first_chunk)
        yield "data: [DONE]\n\n"

    class _EmptyClient:
        async def aclose(self) -> None:
            return None

    class _EmptyResponse:
        async def aclose(self) -> None:
            return None

    return OpenedStream(
        client=_EmptyClient(),  # type: ignore[arg-type]
        response=_EmptyResponse(),  # type: ignore[arg-type]
        lines=lines(),
        first_chunk=first_chunk,
        deployment=LOCAL_DEPLOYMENT,
        label=LOCAL_DEPLOYMENT.label,
        attempts=0,
    )


async def complete_chat(
    raw: Any,
    *,
    env: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Try configured deployments in quality order; return the first good reply."""
    source = os.environ if env is None else env
    if _local_reply_enabled(source):
        return local_completion(raw, env=source)
    ready = resolve_deployments(source)
    if not ready:
        raise FallbackError(
            503,
            "No fallback provider keys are configured on the server.",
            "configuration_error",
            "fallback_not_configured",
        )
    # Validate the request once before spending any provider quota.
    prepare_upstream_body(raw, ready[0].deployment)

    deadline = time.monotonic() + _total_deadline(source)
    attempt_timeout = _attempt_timeout(source)
    attempts = 0
    rate_limited = 0
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        for item in ready:
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                break
            dep = item.deployment
            api_key = str(source.get(dep.env) or "").strip()
            if not api_key:
                continue
            attempts += 1
            timeout_s = max(2.0, min(attempt_timeout, remaining))
            try:
                response = await client.post(
                    item.url,
                    headers=_headers(api_key, dep, False),
                    json=prepare_upstream_body(raw, dep),
                    timeout=_request_timeout(timeout_s),
                )
            except FallbackError:
                raise
            except Exception as exc:  # noqa: BLE001 - one provider must never stop the chain
                _log_failure(dep, type(exc).__name__)
                continue
            if response.status_code < 200 or response.status_code >= 300:
                if response.status_code == 429:
                    rate_limited += 1
                _log_failure(dep, f"HTTP {response.status_code}")
                continue
            try:
                payload = response.json()
            except Exception:  # noqa: BLE001 - malformed upstream body means try the next one
                _log_failure(dep, "invalid JSON")
                continue
            try:
                normalized = normalize_completion(payload, dep, PUBLIC_MODEL)
            except ValueError as exc:
                _log_failure(dep, f"bad reply: {exc}")
                continue
            _LOG.info("fallback served by %s after %d attempt(s)", dep.label, attempts)
            return {
                "response": normalized,
                "label": dep.label,
                "provider": dep.key,
                "model": dep.model,
                "attempts": attempts,
            }
    if attempts and rate_limited == attempts:
        raise FallbackError(
            429,
            "All fallback models are rate-limited right now. Try again shortly.",
            "rate_limit_error",
            "rate_limit_exceeded",
        )
    raise FallbackError(
        503,
        "All fallback models are unavailable right now. Try again shortly.",
        "upstream_error",
        "fallback_exhausted",
    )


def _parse_sse_line(line: str, public_model: str = PUBLIC_MODEL) -> Any:
    """Return a rewritten chunk dict, None to ignore, _SSE_DONE or _UpstreamStreamError."""
    text = str(line or "").rstrip("\r\n")
    if not text or text.startswith(":"):
        return None
    if not text.startswith("data:"):
        return None
    payload = text[5:].strip()
    if not payload:
        return None
    if payload == "[DONE]":
        return _SSE_DONE
    try:
        chunk = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(chunk, dict):
        return None
    if chunk.get("error"):
        return _UpstreamStreamError("upstream sent an error event")
    choices = chunk.get("choices")
    if not isinstance(choices, list):
        return None
    if any(isinstance(c, dict) and c.get("finish_reason") == "error" for c in choices):
        return _UpstreamStreamError("upstream finished with error")
    # Rebuild only standard OpenAI chunk fields so provider-specific metadata
    # (provider names, routing hints, etc.) is never echoed to the client.
    created = chunk.get("created")
    out: dict = {
        "id": chunk["id"]
        if isinstance(chunk.get("id"), str) and chunk.get("id")
        else "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion.chunk",
        "created": int(created) if isinstance(created, (int, float)) and created else int(time.time()),
        "model": public_model,
        "choices": choices,
    }
    if isinstance(chunk.get("usage"), dict):
        out["usage"] = chunk["usage"]
    if isinstance(chunk.get("system_fingerprint"), str):
        out["system_fingerprint"] = chunk["system_fingerprint"]
    return out


def _has_first_choice(chunk: dict) -> bool:
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    first = choices[0]
    return isinstance(first.get("delta"), dict) or isinstance(first.get("message"), dict)


def _sse(chunk: dict) -> str:
    return "data: " + json.dumps(chunk, separators=(",", ":"), ensure_ascii=False) + "\n\n"


@dataclass
class OpenedStream:
    client: httpx.AsyncClient
    response: httpx.Response
    lines: AsyncIterator[str]
    first_chunk: dict
    deployment: Deployment
    label: str
    attempts: int


async def open_chat_stream(
    raw: Any,
    *,
    env: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> OpenedStream:
    """Open a streaming completion, trying providers until one emits a first chunk."""
    source = os.environ if env is None else env
    if _local_reply_enabled(source):
        return local_chat_stream(raw, env=source)
    ready = resolve_deployments(source)
    if not ready:
        raise FallbackError(
            503,
            "No fallback provider keys are configured on the server.",
            "configuration_error",
            "fallback_not_configured",
        )
    prepare_upstream_body(raw, ready[0].deployment)

    deadline = time.monotonic() + _total_deadline(source)
    attempt_timeout = _attempt_timeout(source)
    attempts = 0
    rate_limited = 0
    client = httpx.AsyncClient(transport=transport, follow_redirects=False)
    handed_off = False
    try:
        for item in ready:
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                break
            dep = item.deployment
            api_key = str(source.get(dep.env) or "").strip()
            if not api_key:
                continue
            body = prepare_upstream_body(raw, dep)
            body["stream"] = True
            timeout_s = max(2.0, min(attempt_timeout, remaining))
            attempts += 1
            response: httpx.Response | None = None
            try:
                request = client.build_request(
                    "POST",
                    item.url,
                    headers=_headers(api_key, dep, True),
                    json=body,
                    timeout=_request_timeout(timeout_s),
                )
                response = await client.send(request, stream=True)
                if response.status_code < 200 or response.status_code >= 300:
                    if response.status_code == 429:
                        rate_limited += 1
                    _log_failure(dep, f"HTTP {response.status_code}")
                    await response.aclose()
                    continue
                lines = response.aiter_lines()
                first_chunk: dict | None = None
                while True:
                    try:
                        line = await lines.__anext__()
                    except StopAsyncIteration:
                        break
                    parsed = _parse_sse_line(line, PUBLIC_MODEL)
                    if parsed is None:
                        continue
                    if parsed is _SSE_DONE:
                        break
                    if isinstance(parsed, _UpstreamStreamError):
                        raise parsed
                    if not _has_first_choice(parsed):
                        continue
                    first_chunk = parsed
                    break
                if first_chunk is None:
                    _log_failure(dep, "empty stream")
                    await response.aclose()
                    continue
                _LOG.info("fallback stream served by %s after %d attempt(s)", dep.label, attempts)
                opened = OpenedStream(
                    client=client,
                    response=response,
                    lines=lines,
                    first_chunk=first_chunk,
                    deployment=dep,
                    label=dep.label,
                    attempts=attempts,
                )
                handed_off = True
                return opened
            except FallbackError:
                if response is not None:
                    await response.aclose()
                raise
            except Exception as exc:  # noqa: BLE001 - try the next provider before any bytes are sent
                if response is not None:
                    try:
                        await response.aclose()
                    except Exception:  # noqa: BLE001
                        pass
                _log_failure(dep, type(exc).__name__)
                continue
    finally:
        if not handed_off:
            await client.aclose()
    if attempts and rate_limited == attempts:
        raise FallbackError(
            429,
            "All fallback models are rate-limited right now. Try again shortly.",
            "rate_limit_error",
            "rate_limit_exceeded",
        )
    raise FallbackError(
        503,
        "All fallback models are unavailable right now. Try again shortly.",
        "upstream_error",
        "fallback_exhausted",
    )


async def stream_sse(opened: OpenedStream) -> AsyncIterator[str]:
    """Yield OpenAI-compatible SSE chunks, then [DONE], closing upstream resources."""
    try:
        yield _sse(opened.first_chunk)
        done = False
        try:
            async for line in opened.lines:
                parsed = _parse_sse_line(line, PUBLIC_MODEL)
                if parsed is None:
                    continue
                if parsed is _SSE_DONE:
                    done = True
                    break
                if isinstance(parsed, _UpstreamStreamError):
                    yield _sse({
                        "error": {
                            "message": "Upstream stream error.",
                            "type": "upstream_error",
                            "code": "stream_error",
                        }
                    })
                    done = True
                    break
                yield _sse(parsed)
        except Exception as exc:  # noqa: BLE001 - headers are already sent; finish cleanly
            _LOG.warning("fallback stream interrupted: %s", type(exc).__name__)
            yield _sse({
                "error": {
                    "message": "Upstream stream interrupted.",
                    "type": "upstream_error",
                    "code": "stream_interrupted",
                }
            })
            done = True
        if not done:
            _LOG.info("fallback stream ended without [DONE]: %s", opened.label)
        yield "data: [DONE]\n\n"
    finally:
        try:
            await opened.response.aclose()
        except Exception:  # noqa: BLE001
            pass
        try:
            await opened.client.aclose()
        except Exception:  # noqa: BLE001
            pass
