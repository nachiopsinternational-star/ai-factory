"""Role-based LLM calls backed by litellm/config.yaml.

No API key is ever stored in code. Deployments whose key variable is missing
are skipped, so the router works with whichever provider secrets exist.

Two modes:
- SDK mode (default): litellm.Router built from litellm/config.yaml. The
  session id is passed as metadata.session_id for sticky routing.
- Proxy mode: set LITELLM_PROXY_URL (and LITELLM_MASTER_KEY). Calls go to the
  LiteLLM proxy with the header x-litellm-session-id, so a proxy with Redis
  shares session pins across jobs.

The Router instance is cached per process, so cooldowns and usage counters
carry across steps inside one job.

CLI:
  python -m orchestrator.router plan
  python -m orchestrator.router ask --role worker --session s-001 --prompt "Write ..."
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "litellm" / "config.yaml"

# Per-role output budget. Keeps free-tier token spend bounded.
ROLE_MAX_TOKENS = {"architect": 3000, "worker": 8000, "reviewer": 1200}
# Hard wall-clock cap per call, including provider fallbacks. A slow provider
# must never hold a task for many minutes.
ROLE_DEADLINE_SECONDS = {"architect": 90, "worker": 180, "reviewer": 90}

# router_settings keys that the LiteLLM Router constructor accepts.
ROUTER_KEYS = {
    "routing_strategy",
    "routing_strategy_args",
    "enable_pre_call_checks",
    "optional_pre_call_checks",
    "deployment_affinity_ttl_seconds",
    "session_affinity_repin_on_failover",
    "model_group_affinity_config",
    "num_retries",
    "timeout",
    "allowed_fails",
    "cooldown_time",
    "default_max_parallel_requests",
    "retry_policy",
    "fallbacks",
    "context_window_fallbacks",
    "allowed_fails_policy",
    "disable_cooldowns",
}

_ROUTER_CACHE: dict[str, object] = {}


def _resolve(value):
    if isinstance(value, str) and value.startswith("os.environ/"):
        return os.environ.get(value.split("/", 1)[1], "")
    return value


def load_config(path: str | os.PathLike | None = None):
    """Return (model_list, router_kwargs, skipped_ids, key_status)."""
    p = Path(path or os.environ.get("LITELLM_CONFIG", DEFAULT_CONFIG))
    cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    models: list[dict] = []
    skipped: list[str] = []
    key_status: dict[str, bool] = {}

    for entry in cfg.get("model_list", []):
        params = dict(entry.get("litellm_params", {}))
        info = dict(entry.get("model_info", {}))
        model_id = info.get("id") or params.get("model", "?")
        for value in params.values():
            if isinstance(value, str) and value.startswith("os.environ/"):
                var = value.split("/", 1)[1]
                key_status[var] = key_status.get(var, False) or bool(os.environ.get(var))
        resolved = {k: _resolve(v) for k, v in params.items()}
        if "api_key" in resolved and not resolved["api_key"]:
            skipped.append(model_id)
            continue
        models.append({"model_name": entry["model_name"], "litellm_params": resolved, "model_info": info})

    raw_settings = cfg.get("router_settings", {}) or {}
    router_kwargs = {k: v for k, v in raw_settings.items() if k in ROUTER_KEYS}
    return models, router_kwargs, skipped, key_status


def build_router(config_path: str | os.PathLike | None = None):
    key = str(Path(config_path or os.environ.get("LITELLM_CONFIG", DEFAULT_CONFIG)).resolve())
    if key in _ROUTER_CACHE:
        return _ROUTER_CACHE[key], []
    models, router_kwargs, skipped, _ = load_config(config_path)
    roles = {m["model_name"] for m in models}
    if not roles:
        raise RuntimeError(
            "No LLM deployment is usable: set at least one of GEMINI_API_KEY, GROQ_API_KEY, "
            "MISTRAL_API_KEY, OPENROUTER_API_KEY, ZAI_API_KEY, CLOUDFLARE_API_KEY."
        )
    from litellm import Router  # imported lazily so 'plan' and '--help' work without litellm

    router = Router(model_list=models, **router_kwargs)
    _ROUTER_CACHE[key] = router
    return router, skipped


def _usage_of(response) -> int:
    try:
        usage = getattr(response, "usage", None)
        if usage is None and isinstance(response, dict):
            usage = response.get("usage")
        total = getattr(usage, "total_tokens", None) if usage is not None else None
        if total is None and isinstance(usage, dict):
            total = usage.get("total_tokens") or usage.get("totalTokens")
        return int(total or 0)
    except Exception:  # noqa: BLE001 - usage must never break a model call
        return 0


def _content_of(response) -> tuple[str, str | None, int]:
    content = response.choices[0].message.content or ""
    hidden = getattr(response, "_hidden_params", None) or {}
    model_id = hidden.get("model_id") or getattr(response, "model", None)
    return content, model_id, _usage_of(response)


async def _ask_proxy(role: str, messages: list[dict], session_id: str, max_tokens: int, temperature: float):
    from litellm import acompletion

    response = await acompletion(
        model=role,
        messages=messages,
        api_base=os.environ["LITELLM_PROXY_URL"].rstrip("/"),
        api_key=os.environ.get("LITELLM_MASTER_KEY", ""),
        extra_headers={"x-litellm-session-id": session_id},
        metadata={"session_id": session_id},
        max_tokens=max_tokens,
        temperature=temperature,
    )
    return _content_of(response)


async def _with_deadline(awaitable, role: str):
    budget = ROLE_DEADLINE_SECONDS.get(role, 120)
    try:
        return await asyncio.wait_for(awaitable, timeout=budget)
    except asyncio.TimeoutError:
        raise TimeoutError(f"{role} call timed out after {budget}s") from None


async def ask(
    role: str,
    prompt: str,
    session_id: str,
    system: str | None = None,
    max_tokens: int | None = None,
    temperature: float = 0.2,
    config_path: str | os.PathLike | None = None,
) -> dict:
    """Send one prompt to a role model group. Sticky within session_id."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    budget = max_tokens or ROLE_MAX_TOKENS.get(role, 2000)

    if os.environ.get("LITELLM_PROXY_URL"):
        content, model_id, tokens = await _with_deadline(
            _ask_proxy(role, messages, session_id, budget, temperature), role
        )
    else:
        router, _ = build_router(config_path)
        response = await _with_deadline(
            router.acompletion(
                model=role,
                messages=messages,
                metadata={"session_id": session_id},
                max_tokens=budget,
                temperature=temperature,
            ),
            role,
        )
        content, model_id, tokens = _content_of(response)
    return {"role": role, "session_id": session_id, "model_id": model_id, "content": content, "tokens": tokens}


def ask_sync(role: str, prompt: str, session_id: str, **kwargs) -> dict:
    """Blocking wrapper around ask() for scripts and CI."""
    return asyncio.run(ask(role=role, prompt=prompt, session_id=session_id, **kwargs))


def plan(config_path: str | os.PathLike | None = None) -> dict:
    models, router_kwargs, skipped, key_status = load_config(config_path)
    roles: dict[str, list[str]] = {}
    for m in models:
        roles.setdefault(m["model_name"], []).append(m["model_info"].get("id", "?"))
    return {
        "roles": roles,
        "skipped_missing_key": skipped,
        "provider_keys_present": key_status,
        "router_settings": router_kwargs,
        "role_max_tokens": ROLE_MAX_TOKENS,
        "mode": "proxy" if os.environ.get("LITELLM_PROXY_URL") else "sdk",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.router")
    parser.add_argument("--config", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("plan", help="show resolved roles and fallback order (no network call)")

    ask_p = sub.add_parser("ask", help="call one role")
    ask_p.add_argument("--role", required=True, choices=["architect", "worker", "reviewer"])
    ask_p.add_argument("--session", required=True, help="session id; pins the deployment")
    ask_p.add_argument("--prompt", default=None)
    ask_p.add_argument("--prompt-file", default=None)
    ask_p.add_argument("--system-file", default=None)
    ask_p.add_argument("--max-tokens", type=int, default=None)
    ask_p.add_argument("--temperature", type=float, default=0.2)
    ask_p.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "plan":
        print(json.dumps(plan(args.config), indent=2))
        return 0

    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt:
        print("error: give --prompt or --prompt-file", file=sys.stderr)
        return 1
    system = Path(args.system_file).read_text(encoding="utf-8") if args.system_file else None

    try:
        result = asyncio.run(
            ask(
                role=args.role,
                prompt=prompt,
                session_id=args.session,
                system=system,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
                config_path=args.config,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(f"router error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["content"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
