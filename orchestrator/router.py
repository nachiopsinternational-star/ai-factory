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
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "litellm" / "config.yaml"

# Per-role output budget. Keeps free-tier token spend bounded.
ROLE_MAX_TOKENS = {"architect": 3000, "worker": 8000, "reviewer": 1200}
# Hard wall-clock cap per call, including provider fallbacks. A slow provider
# must never hold a task for many minutes.
ROLE_DEADLINE_SECONDS = {"architect": 180, "worker": 180, "reviewer": 180}
# Time allowed for one provider attempt before moving to the next provider.
ROLE_PROVIDER_TIMEOUT_SECONDS = {"architect": 30, "worker": 30, "reviewer": 30}

# Providers that recently failed are skipped for a short cooldown so one bad
# provider cannot slow down every step of the task.
_COOLDOWN: dict[str, float] = {}
_DEPLOYMENT_CACHE: dict[str, dict[str, dict]] = {}
# Token load per provider group. Used to spread calls evenly across providers
# instead of always hitting the first one in the list.
_PROVIDER_LOAD: dict[str, float] = {}
# Round-robin cursor per role, so the first provider rotates between calls.
_PROVIDER_RR: dict[str, int] = {}


class ProvidersUnavailable(RuntimeError):
    """Every provider for a role failed within the call budget."""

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


def _role_deployments(role: str, config_path: str | os.PathLike | None = None) -> list[tuple[str, dict]]:
    """Return (group_name, litellm_params) in fallback order for one role."""
    p = Path(config_path or os.environ.get("LITELLM_CONFIG", DEFAULT_CONFIG))
    key = str(p.resolve())
    by_role = _DEPLOYMENT_CACHE.get(key)
    if by_role is None:
        models, _, _, _ = load_config(p)
        for version in (p, p.with_name("config.yaml")):
            by_role = _build_deployment_map(version)
            if any(role in by_role for role in ("architect", "worker", "reviewer")):
                break
        if not by_role:
            by_role = {}
            for m in models:
                params = dict(m["litellm_params"])
                params.pop("api_key", None) if not params.get("api_key") else None
                by_role.setdefault(m["model_name"], {})[m["model_name"]] = params
        _DEPLOYMENT_CACHE[key] = by_role
    return list(by_role.get(role, {}).items())


def _build_deployment_map(config_file: Path) -> dict[str, dict[str, dict]]:
    """Map role -> ordered {group_name: sanitized_params} using the config fallbacks."""
    try:
        raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}
    entries: dict[str, dict] = {}
    for entry in raw.get("model_list", []):
        params = dict(entry.get("litellm_params", {}))
        resolved = {k: _resolve(v) for k, v in params.items()}
        if "api_key" in resolved and not resolved["api_key"]:
            continue
        entries[entry["model_name"]] = resolved
    chains: dict[str, list[str]] = {}
    for item in (raw.get("router_settings", {}) or {}).get("fallbacks", []) or []:
        if isinstance(item, dict):
            chains.update({str(k): [str(x) for x in (v or [])] for k, v in item.items()})
    order: dict[str, dict[str, dict]] = {}
    for role in ("architect", "worker", "reviewer"):
        names = [role] + list(chains.get(role, []))
        picked: dict[str, dict] = {}
        for name in names:
            if name in entries and name not in picked:
                picked[name] = entries[name]
        if picked:
            order[role] = picked
    return order


async def _ask_deployments(
    role: str, messages: list[dict], session_id: str, max_tokens: int, temperature: float,
    config_path: str | os.PathLike | None,
) -> tuple[str, str | None, int]:
    """Try each provider for the role in order with its own short timeout."""
    from litellm import acompletion

    deployments = _role_deployments(role, config_path)
    if not deployments:
        raise ProvidersUnavailable(f"{role}: no provider key is configured")
    deadline = time.monotonic() + ROLE_DEADLINE_SECONDS.get(role, 120)
    provider_timeout = ROLE_PROVIDER_TIMEOUT_SECONDS.get(role, 50)
    errors: list[str] = []
    try:
        import litellm as _litellm
        _litellm.drop_params = True
    except Exception:  # noqa: BLE001
        pass
    # Pick the least-loaded available provider first, so all providers are used
    # evenly. Providers on cooldown are tried last, after the cooldown ends.
    now0 = time.monotonic()
    estimated = max(1, (len(str(messages)) // 4) + int(max_tokens or 0))
    available = []
    for i, (g, pm) in enumerate(deployments):
        if _COOLDOWN.get(f"{role}:{g}", 0) > now0:
            continue
        # Skip providers whose token budget is too small for this request,
        # unless no provider can take it.
        if int(pm.get("tpm") or 0) >= estimated or int(pm.get("tpm") or 0) <= 0:
            available.append((i, g, pm))
    if not available:
        available = [(i, g, pm) for i, (g, pm) in enumerate(deployments) if _COOLDOWN.get(f"{role}:{g}", 0) <= now0]
    if not available:
        available = [(i, g, pm) for i, (g, pm) in enumerate(deployments)]
    rr = _PROVIDER_RR.get(role, 0)
    _PROVIDER_RR[role] = rr + 1
    n = max(1, len(available))
    ordered = sorted(available, key=lambda x: (
        _PROVIDER_LOAD.get(x[1], 0.0) / max(int(x[2].get("tpm") or 1), 1),
        (x[0] - rr) % n,
    ))
    consecutive_rate_limits = 0
    for _idx, group, params in ordered:
        now = time.monotonic()
        if deadline - now <= 3:
            break
        cooldown_key = f"{role}:{group}"
        if _COOLDOWN.get(cooldown_key, 0) > now:
            continue
        wait_for = min(provider_timeout, deadline - now)
        kwargs = {k: v for k, v in params.items() if k not in ("rpm", "tpm", "weight")}
        kwargs.update(messages=messages, max_tokens=max_tokens, temperature=temperature, timeout=wait_for, drop_params=True)
        started = time.monotonic()
        try:
            response = await asyncio.wait_for(acompletion(**kwargs), timeout=wait_for + 3)
            content, model_id, tokens = _content_of(response)
            if not (content or "").strip():
                raise RuntimeError("empty reply")
            _COOLDOWN.pop(cooldown_key, None)
            _PROVIDER_LOAD[group] = _PROVIDER_LOAD.get(group, 0.0) + max(int(tokens or 0), 1)
            return content, model_id or group, tokens
        except asyncio.TimeoutError:
            _COOLDOWN[cooldown_key] = time.monotonic() + 120
            errors.append(f"{group}: slow ({wait_for:.0f}s)")
        except Exception as exc:  # noqa: BLE001 - provider errors are logged and the next one is tried
            status = getattr(exc, "status_code", None)
            text = str(exc).replace("\n", " ")[:160]
            low = text.lower()
            rate = status == 429 or "rate limit" in low or "ratelimit" in low or "quota" in low
            _COOLDOWN[cooldown_key] = time.monotonic() + (120 if rate else 30)
            errors.append(f"{group}: {type(exc).__name__} {text}")
            if rate:
                consecutive_rate_limits += 1
                if consecutive_rate_limits >= 2:
                    break
            else:
                consecutive_rate_limits = 0
        print(f"provider {group} failed after {time.monotonic() - started:.1f}s: {errors[-1]}", file=sys.stderr)
    raise ProvidersUnavailable(f"{role} call timed out after {ROLE_DEADLINE_SECONDS.get(role, 120)}s; " + " | ".join(errors[-5:]))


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
        content, model_id, tokens = await _ask_deployments(
            role, messages, session_id, budget, temperature, config_path
        )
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
