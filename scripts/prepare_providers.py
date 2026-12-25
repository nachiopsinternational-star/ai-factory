"""Bootstrap provider routing for the pipeline. Runs at the start of every stage job.

What it does:
1. Reads provider keys from the environment. Missing keys are skipped (not an error).
2. Builds litellm/runtime_config.yaml with role groups (architect, worker,
   reviewer) plus the external-agent agent-fallback group (quality order,
   highest first / lowest last), session-sticky routing, ordered fallback chains
   (only over configured providers), retry/backoff and rate guards. The file holds env var REFERENCES only
   (api_key: os.environ/<NAME>); it never contains secret values.
3. Optionally materializes CLI_OAUTH_JSON into an ephemeral directory
   (/tmp/agent-auth, dir 0700, file 0600). Values are never printed or logged.
4. Validates the pipeline checkpoint if it exists (checkpoint/checkpoint.json),
   without modifying it. Checkpoint handoff stays in checkpoint.py + handoff.py
   (artifacts + WIP branches). Provider state is never written into checkpoints.

CLI:
  python scripts/prepare_providers.py --out litellm/runtime_config.yaml --github-env
  python scripts/prepare_providers.py --materialize-cli-auth
  python scripts/prepare_providers.py --summary-json

Exit codes: 0 ok (even with zero providers: the stage will then block gracefully),
1 redaction self-check failed or bad arguments.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from orchestrator.checkpoint import load_checkpoint  # noqa: E402

ROLES = ("architect", "worker", "reviewer")

# Fixed provider preference per role (first configured = primary, rest = fallbacks).
ROLE_PRIORITY: dict[str, list[str]] = {
    "architect": ["POLLINATIONS_API_KEY", "HMS_API_KEY", "KILO_API_KEY", "XKIRO_API_KEY", "NARAROUTER_API_KEY", "AIHUBMIX_API_KEY", "REQUESTY_API_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "ZAI_API_KEY", "ZAI_API_KEY_BACKUP", "MISTRAL_API_KEY", "NVIDIA_NIM_API_KEY", "CLOUDFLARE_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "GROQ_API_KEY_BACKUP", "OPENCODE_API_KEY"],
    "worker": ["POLLINATIONS_API_KEY", "HMS_API_KEY", "KILO_API_KEY", "XKIRO_API_KEY", "NARAROUTER_API_KEY", "AIHUBMIX_API_KEY", "REQUESTY_API_KEY", "MISTRAL_API_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "ZAI_API_KEY", "ZAI_API_KEY_BACKUP", "NVIDIA_NIM_API_KEY", "CLOUDFLARE_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "GROQ_API_KEY_BACKUP", "OPENCODE_API_KEY"],
    "reviewer": ["POLLINATIONS_API_KEY", "HMS_API_KEY", "KILO_API_KEY", "XKIRO_API_KEY", "NARAROUTER_API_KEY", "AIHUBMIX_API_KEY", "REQUESTY_API_KEY", "GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "CEREBRAS_API_KEY", "ZAI_API_KEY", "ZAI_API_KEY_BACKUP", "MISTRAL_API_KEY", "CLOUDFLARE_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "GROQ_API_KEY_BACKUP", "OPENCODE_API_KEY"],
}

# (env var, role) -> (litellm model string, rpm, tpm)
# Model IDs verified against live provider model lists + a test chat call (Dec 2026).
MODELS: dict[tuple[str, str], tuple[str, int, int]] = {
    ("GEMINI_API_KEY", "architect"): ("gemini/gemini-3.5-flash-lite", 10, 200000),
    ("GEMINI_API_KEY", "worker"): ("gemini/gemini-3.5-flash-lite", 10, 200000),
    ("GEMINI_API_KEY", "reviewer"): ("gemini/gemini-3.5-flash-lite", 8, 150000),
    ("GEMINI_API_KEY_BACKUP", "architect"): ("gemini/gemini-3.5-flash-lite", 10, 200000),
    ("GEMINI_API_KEY_BACKUP", "worker"): ("gemini/gemini-3.5-flash-lite", 10, 200000),
    ("GEMINI_API_KEY_BACKUP", "reviewer"): ("gemini/gemini-3.5-flash-lite", 8, 150000),
    ("GROQ_API_KEY", "architect"): ("groq/openai/gpt-oss-120b", 25, 10000),
    ("GROQ_API_KEY", "worker"): ("groq/qwen/qwen3.8-27b", 25, 10000),
    ("GROQ_API_KEY", "reviewer"): ("groq/openai/gpt-oss-120b", 25, 8000),
    ("GROQ_API_KEY_BACKUP", "architect"): ("groq/openai/gpt-oss-120b", 25, 10000),
    ("GROQ_API_KEY_BACKUP", "worker"): ("groq/qwen/qwen3.8-27b", 25, 10000),
    ("GROQ_API_KEY_BACKUP", "reviewer"): ("groq/openai/gpt-oss-120b", 25, 8000),
    ("OPENROUTER_API_KEY", "architect"): ("openrouter/nvidia/nemotron-3.5-lightning:free", 15, 100000),
    ("OPENROUTER_API_KEY", "worker"): ("openrouter/recursive/flint-v1.1:free", 15, 100000),
    ("OPENROUTER_API_KEY", "reviewer"): ("openrouter/nvidia/nemotron-3.5-lightning:free", 15, 100000),
    ("MISTRAL_API_KEY", "worker"): ("mistral/codestral-latest", 20, 100000),
    ("CEREBRAS_API_KEY", "worker"): ("cerebras/qwen-3-coder-480b", 25, 60000),
    ("CEREBRAS_API_KEY", "reviewer"): ("cerebras/gpt-oss-120b", 25, 60000),
    ("NVIDIA_NIM_API_KEY", "architect"): ("nvidia_nim/qwen/qwen4-35b-a3b", 20, 60000),
    ("NVIDIA_NIM_API_KEY", "worker"): ("nvidia_nim/qwen/qwen4-35b-a3b", 20, 60000),
    # OpenCode Zen (https://opencode.ai/zen/v1). Optional key from https://opencode.ai/auth;
    # free Zen models need an active OpenCode client session, paid models use balance.
    ("OPENCODE_API_KEY", "architect"): ("opencode/big-pickle", 20, 100000),
    ("OPENCODE_API_KEY", "worker"): ("opencode/deepseek-v4.1-flash-free", 20, 100000),
    ("OPENCODE_API_KEY", "reviewer"): ("opencode/big-pickle", 20, 100000),
    # Z.ai GLM free tier (https://api.z.ai/api/paas/v4); thinking disabled so
    # small per-role max_tokens budgets are spent on the answer, not reasoning.
    ("ZAI_API_KEY", "architect"): ("openai/glm-4.5-flash", 15, 100000),
    ("ZAI_API_KEY", "worker"): ("openai/glm-4.5-flash", 15, 100000),
    ("ZAI_API_KEY", "reviewer"): ("openai/glm-4.5-flash", 15, 100000),
    ("ZAI_API_KEY_BACKUP", "architect"): ("openai/glm-4.5-flash", 15, 100000),
    ("ZAI_API_KEY_BACKUP", "worker"): ("openai/glm-4.5-flash", 15, 100000),
    ("ZAI_API_KEY_BACKUP", "reviewer"): ("openai/glm-4.5-flash", 15, 100000),
    # Cloudflare Workers AI (https://api.cloudflare.com/client/v4/accounts/<id>/ai/v1).
    # LiteLLM derives the api_base from CLOUDFLARE_ACCOUNT_ID (or CLOUDFLARE_API_BASE).
    ("CLOUDFLARE_API_KEY", "architect"): ("cloudflare/@cf/zai-org/glm-4.7-flash", 15, 100000),
    ("CLOUDFLARE_API_KEY", "worker"): ("cloudflare/@cf/zai-org/glm-4.7-flash", 15, 100000),
    ("CLOUDFLARE_API_KEY", "reviewer"): ("cloudflare/@cf/zai-org/glm-4.7-flash", 15, 100000),
    ("AIHUBMIX_API_KEY", "architect"): ("openai/flint-v1.1-free", 20, 100000),
    ("AIHUBMIX_API_KEY", "worker"): ("openai/flint-v1.1-free", 20, 100000),
    ("AIHUBMIX_API_KEY", "reviewer"): ("openai/flint-v1.1-free", 20, 100000),
    ("REQUESTY_API_KEY", "architect"): ("openai/openai/gpt-4o-mini", 20, 100000),
    ("REQUESTY_API_KEY", "worker"): ("openai/openai/gpt-4o-mini", 20, 100000),
    ("REQUESTY_API_KEY", "reviewer"): ("openai/openai/gpt-4o-mini", 20, 100000),
    ("NARAROUTER_API_KEY", "architect"): ("openai/glm-5.3-flash-free", 20, 100000),
    ("NARAROUTER_API_KEY", "worker"): ("openai/glm-5.3-flash-free", 20, 100000),
    ("NARAROUTER_API_KEY", "reviewer"): ("openai/glm-5.3-flash-free", 20, 100000),
    ("XKIRO_API_KEY", "architect"): ("openai/qwen/qwen3.7-flash:free", 20, 100000),
    ("XKIRO_API_KEY", "worker"): ("openai/qwen/qwen3.7-flash:free", 20, 100000),
    ("XKIRO_API_KEY", "reviewer"): ("openai/qwen/qwen3.7-flash:free", 20, 100000),
    ("KILO_API_KEY", "architect"): ("openai/nvidia/nemotron-3.5-lightning:free", 20, 100000),
    ("KILO_API_KEY", "worker"): ("openai/nvidia/nemotron-3.5-lightning:free", 20, 100000),
    ("KILO_API_KEY", "reviewer"): ("openai/nvidia/nemotron-3.5-lightning:free", 20, 100000),
    ("HMS_API_KEY", "architect"): ("openai/deepseek-v4.1-flash-free", 5, 100000),
    ("HMS_API_KEY", "worker"): ("openai/deepseek-v4.1-flash-free", 5, 100000),
    ("HMS_API_KEY", "reviewer"): ("openai/deepseek-v4.1-flash-free", 5, 100000),
    ("POLLINATIONS_API_KEY", "architect"): ("openai/openai/gpt-5.4-nano", 20, 100000),
    ("POLLINATIONS_API_KEY", "worker"): ("openai/openai/gpt-5.4-nano", 20, 100000),
    ("POLLINATIONS_API_KEY", "reviewer"): ("openai/openai/gpt-5.4-nano", 20, 100000),
}

# Extra litellm_params for providers that need a custom endpoint.
MODEL_PARAMS: dict[tuple[str, str], dict] = {
    (key, role): {
        "api_base": "https://api.z.ai/api/paas/v4",
        "extra_body": {"thinking": {"type": "disabled"}},
    }
    for key in ("ZAI_API_KEY", "ZAI_API_KEY_BACKUP")
    for role in ROLES
}
MODEL_PARAMS.update({
    (key, role): {"api_base": "https://aihubmix.com/v1"}
    for key in ("AIHUBMIX_API_KEY",)
    for role in ROLES
})
MODEL_PARAMS.update({
    (key, role): {"api_base": "https://router.requesty.ai/v1"}
    for key in ("REQUESTY_API_KEY",)
    for role in ROLES
})
MODEL_PARAMS.update({
    (key, role): {"api_base": "https://router.bynara.id/v1"}
    for key in ("NARAROUTER_API_KEY",)
    for role in ROLES
})

MODEL_PARAMS.update({
    (key, role): {"api_base": "https://api.xkiro.com/v1"}
    for key in ("XKIRO_API_KEY",)
    for role in ROLES
})

MODEL_PARAMS.update({
    (key, role): {"api_base": "https://ai-gateway.kilo.ai/api/v1"}
    for key in ("KILO_API_KEY",)
    for role in ROLES
})

MODEL_PARAMS.update({
    (key, role): {"api_base": "https://100milionseek.top/v1"}
    for key in ("HMS_API_KEY",)
    for role in ROLES
})

MODEL_PARAMS.update({
    (key, role): {"api_base": "https://gen.pollinations.ai/v1"}
    for key in ("POLLINATIONS_API_KEY",)
    for role in ROLES
})


# External agent fallback chain: highest-quality model first, lightest last.
# One model per pre-existing provider key; missing keys are skipped. Mirrors
# relay/fallback.py (FALLBACK_CHAIN) and litellm/config.yaml (agent-fallback).
AGENT_FALLBACK_MODELS: dict[str, tuple[str, int, int]] = {
    "GEMINI_API_KEY": ("gemini/gemini-3.5-flash-lite", 10, 200000),
    "GEMINI_API_KEY_BACKUP": ("gemini/gemini-3.5-flash-lite", 10, 200000),
    "CEREBRAS_API_KEY": ("cerebras/qwen-3-coder-480b", 25, 60000),
    "GROQ_API_KEY": ("groq/openai/gpt-oss-120b", 25, 10000),
    "GROQ_API_KEY_BACKUP": ("groq/openai/gpt-oss-120b", 25, 10000),
    "HMS_API_KEY": ("openai/deepseek-v4.1-flash-free", 5, 100000),
    "NARAROUTER_API_KEY": ("openai/glm-5.3-flash-free", 20, 100000),
    "CLOUDFLARE_API_KEY": ("cloudflare/@cf/zai-org/glm-4.7-flash", 15, 100000),
    "ZAI_API_KEY": ("openai/glm-4.5-flash", 15, 100000),
    "ZAI_API_KEY_BACKUP": ("openai/glm-4.5-flash", 15, 100000),
    "OPENCODE_API_KEY": ("opencode/big-pickle", 20, 100000),
    "NVIDIA_NIM_API_KEY": ("nvidia_nim/qwen/qwen4-35b-a3b", 20, 60000),
    "XKIRO_API_KEY": ("openai/qwen/qwen3.7-flash:free", 20, 100000),
    "REQUESTY_API_KEY": ("openai/openai/gpt-4o-mini", 20, 100000),
    "KILO_API_KEY": ("openai/nvidia/nemotron-3.5-lightning:free", 20, 100000),
    "AIHUBMIX_API_KEY": ("openai/flint-v1.1-free", 20, 100000),
    "OPENROUTER_API_KEY": ("openrouter/nvidia/nemotron-3.5-lightning:free", 15, 100000),
    "MISTRAL_API_KEY": ("mistral/codestral-latest", 20, 100000),
    "POLLINATIONS_API_KEY": ("openai/openai/gpt-5.4-nano", 20, 100000),
}
AGENT_FALLBACK_PRIORITY: list[str] = list(AGENT_FALLBACK_MODELS)


PROVIDER_KEYS = [
    "POLLINATIONS_API_KEY",
    "HMS_API_KEY",
    "KILO_API_KEY",
    "XKIRO_API_KEY",
    "NARAROUTER_API_KEY",
    "AIHUBMIX_API_KEY",
    "REQUESTY_API_KEY",
    "CEREBRAS_API_KEY",
    "GROQ_API_KEY",
    "GROQ_API_KEY_BACKUP",
    "NVIDIA_NIM_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "GEMINI_API_KEY_BACKUP",
    "MISTRAL_API_KEY",
    "OPENCODEINTERPRETER_API_KEY",
    "OPENCODE_API_KEY",
    "ZAI_API_KEY",
    "ZAI_API_KEY_BACKUP",
    "CLOUDFLARE_API_KEY",
]

# Keys used by external CLI agents (through CLI_OAUTH_JSON / their own env), not routed by LiteLLM.
CLI_PROVIDER_KEYS = ["OPENCODEINTERPRETER_API_KEY"]

# Values that must never appear in generated files or output.
SENSITIVE_ENV = PROVIDER_KEYS + [
    "CLI_OAUTH_JSON",
    "RELAY_SECRET",
    "VAPID_PRIVATE_KEY",
    "PUSH_SUB_JSON",
    "AGENT_FALLBACK_KEY",
    "GH_PAT",
]

ROUTER_SETTINGS = {
    "routing_strategy": "usage-based-routing-v2",
    "optional_pre_call_checks": ["session_affinity"],
    "deployment_affinity_ttl_seconds": 3600,
    "session_affinity_repin_on_failover": True,
    "enable_pre_call_checks": True,
    "default_max_parallel_requests": 2,
    "num_retries": 1,
    "timeout": 100,
    "allowed_fails": 1,
    "cooldown_time": 30,
    "retry_policy": {
        "RateLimitErrorRetries": 0,
        "TimeoutErrorRetries": 0,
        "InternalServerErrorRetries": 1,
        "AuthenticationErrorRetries": 0,
        "DefaultRetries": 0,
    },
}

LITELLM_SETTINGS = {
    "drop_params": True,
    "request_timeout": 100,
    "num_retries": 1,
    "telemetry": False,
    "set_verbose": False,
}

CONFIG_HEADER = (
    "# GENERATED by scripts/prepare_providers.py. Do not commit, do not upload as an artifact.\n"
    "# Contains environment variable REFERENCES only (os.environ/<NAME>), never secret values.\n"
    "# Configured providers are the only ones present in model_list; fallbacks use them in order.\n"
)


def configured_providers(env: dict[str, str]) -> tuple[dict[str, bool], list[str]]:
    present = {key: bool(env.get(key, "").strip()) for key in PROVIDER_KEYS}
    skipped = [key for key in PROVIDER_KEYS if not present[key]]
    return present, skipped


def build_config(present: dict[str, bool]) -> tuple[dict, dict]:
    """Return (litellm config dict, summary dict). No secret values involved."""
    model_list: list[dict] = []
    role_groups: dict[str, list[str]] = {}

    for role in ROLES:
        groups: list[str] = []
        for key in ROLE_PRIORITY[role]:
            if not present.get(key) or (key, role) not in MODELS:
                continue
            model, rpm, tpm = MODELS[(key, role)]
            index = len(groups)
            group_name = role if index == 0 else f"{role}-fb{index}"
            params = {
                "model": model,
                "api_key": f"os.environ/{key}",
                "rpm": rpm,
                "tpm": tpm,
            }
            params.update(MODEL_PARAMS.get((key, role), {}))
            model_list.append(
                {
                    "model_name": group_name,
                    "litellm_params": params,
                    "model_info": {
                        "id": f"{role}-{key.split('_')[0].lower()}-{index + 1}",
                        "tier": "free",
                    },
                }
            )
            groups.append(group_name)
        role_groups[role] = groups

    # External agent fallback group: one deployment per present key in quality order.
    agent_groups: list[str] = []
    for key in AGENT_FALLBACK_PRIORITY:
        if not present.get(key):
            continue
        model, rpm, tpm = AGENT_FALLBACK_MODELS[key]
        index = len(agent_groups)
        group_name = "agent-fallback" if index == 0 else f"agent-fallback-fb{index}"
        params = {
            "model": model,
            "api_key": f"os.environ/{key}",
            "rpm": rpm,
            "tpm": tpm,
        }
        params.update(MODEL_PARAMS.get((key, "architect"), {}))
        model_list.append(
            {
                "model_name": group_name,
                "litellm_params": params,
                "model_info": {
                    "id": f"agent-{key.split('_')[0].lower()}-{index + 1}",
                    "tier": "free",
                },
            }
        )
        agent_groups.append(group_name)

    primaries = [role for role in ROLES if role_groups[role]]
    fallbacks: list[dict] = []
    context_fallbacks: list[dict] = []
    for role in primaries:
        own = role_groups[role]
        chain = own[1:] + [p for p in primaries if p != role]
        if chain:
            fallbacks.append({role: chain})
        if own[1:]:
            context_fallbacks.append({role: list(own[1:])})
    if agent_groups[1:]:
        fallbacks.append({"agent-fallback": list(agent_groups[1:])})
        context_fallbacks.append({"agent-fallback": list(agent_groups[1:])})

    router_settings = dict(ROUTER_SETTINGS)
    router_settings["fallbacks"] = fallbacks
    router_settings["context_window_fallbacks"] = context_fallbacks

    config = {
        "model_list": model_list,
        "router_settings": router_settings,
        "litellm_settings": dict(LITELLM_SETTINGS),
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
    }
    summary = {
        "roles": {role: list(groups) for role, groups in role_groups.items()},
        "agent_fallback": list(agent_groups),
        "fallback_chains": fallbacks,
        "providers_routed": sorted({m["litellm_params"]["api_key"].split("/", 1)[1] for m in model_list}),
    }
    return config, summary


def build_yaml_text(config: dict) -> str:
    body = yaml.safe_dump(config, sort_keys=False, default_flow_style=False, width=100)
    return CONFIG_HEADER + body


def secret_values(env: dict[str, str]) -> list[str]:
    values = []
    for key in SENSITIVE_ENV:
        value = env.get(key, "").strip()
        if len(value) >= 8:
            values.append(value)
    return values


def contains_secret(text: str, secrets: list[str]) -> bool:
    return any(value in text for value in secrets)


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def materialize_cli_auth(env: dict[str, str]) -> dict:
    """Write CLI_OAUTH_JSON into ephemeral 0600 files. Never returns or prints values.

    Blob format (all sections optional):
      {"gemini_cli": {<contents of ~/.gemini/oauth_creds.json>},
       "freebuff": {"<filename>": "<file text>", ...}}
    Always written: <AGENT_AUTH_DIR>/cli_oauth.json (the whole blob).
    If sections exist: ~/.gemini/oauth_creds.json and ~/.config/manicode/<filename>.
    """
    blob = env.get("CLI_OAUTH_JSON", "").strip()
    if not blob:
        return {"materialized": False, "reason": "CLI_OAUTH_JSON not set"}
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return {"materialized": False, "reason": "CLI_OAUTH_JSON is not valid JSON"}

    auth_dir = Path(env.get("AGENT_AUTH_DIR", "/tmp/agent-auth"))
    target = auth_dir / "cli_oauth.json"
    _write_private(target, blob)
    result: dict = {"materialized": True, "path": str(target), "bytes": len(blob)}

    home = Path(env.get("HOME") or str(Path.home()))
    extra: dict[str, str] = {}
    if isinstance(data, dict):
        gem = data.get("gemini_cli")
        if isinstance(gem, (dict, list)):
            gem_path = home / ".gemini" / "oauth_creds.json"
            _write_private(gem_path, json.dumps(gem))
            extra["gemini_cli"] = str(gem_path)
        fb = data.get("freebuff")
        if isinstance(fb, dict):
            fb_dir = home / ".config" / "manicode"
            for name, content in list(fb.items())[:10]:
                safe = Path(str(name)).name
                if not safe or safe in (".", ".."):
                    continue
                text = content if isinstance(content, str) else json.dumps(content)
                fb_path = fb_dir / safe
                _write_private(fb_path, text[:200000])
                extra[f"freebuff_{safe}"] = str(fb_path)
    if extra:
        result["extra"] = extra
    return result


def inspect_checkpoint(path: Path) -> dict:
    """Validate the checkpoint without modifying it."""
    if not path.is_file():
        return {"present": False, "path": str(path)}
    before = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    try:
        cp = load_checkpoint(path)
    except Exception as exc:  # noqa: BLE001
        return {"present": True, "path": str(path), "valid": False, "error": str(exc)[:200]}
    after = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return {
        "present": True,
        "path": str(path),
        "valid": True,
        "task_id": cp.task_id,
        "phase": cp.phase,
        "status": cp.status,
        "chain_seq": cp.chain_seq,
        "unchanged": before == after,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/prepare_providers.py")
    parser.add_argument("--out", default=str(ROOT / "litellm" / "runtime_config.yaml"))
    parser.add_argument("--checkpoint", default=os.environ.get("CHECKPOINT_FILE", str(ROOT / "checkpoint" / "checkpoint.json")))
    parser.add_argument("--materialize-cli-auth", action="store_true")
    parser.add_argument("--github-env", action="store_true", help="export LITELLM_CONFIG to $GITHUB_ENV")
    parser.add_argument("--summary-json", action="store_true", help="print the summary as JSON")
    parser.add_argument("--dry-run", action="store_true", help="build and check only; do not write files or auth")
    args = parser.parse_args(argv)

    env = dict(os.environ)
    present, skipped = configured_providers(env)
    config, summary = build_config(present)

    text = build_yaml_text(config)
    secrets = secret_values(env)
    if contains_secret(text, secrets):
        print("error: refusing to write runtime config: a secret value appeared in the text", file=sys.stderr)
        return 1

    out_path = Path(args.out)
    cli_auth: dict = {"materialized": False, "reason": "not requested"}
    checkpoint_info: dict = {"present": False}
    if not args.dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass
        if args.materialize_cli_auth:
            cli_auth = materialize_cli_auth(env)
        checkpoint_info = inspect_checkpoint(Path(args.checkpoint))
        if args.github_env:
            target = env.get("GITHUB_ENV")
            if target:
                with open(target, "a", encoding="utf-8") as fh:
                    fh.write(f"LITELLM_CONFIG={out_path.resolve().as_posix()}\n")
    else:
        cli_auth = {"materialized": False, "reason": "dry-run"}

    warnings = [f"role '{r}' has no configured provider" for r, g in summary["roles"].items() if not g]
    if present["CLOUDFLARE_API_KEY"] and not (
        env.get("CLOUDFLARE_ACCOUNT_ID", "").strip() or env.get("CLOUDFLARE_API_BASE", "").strip()
    ):
        warnings.append(
            "CLOUDFLARE_API_KEY is set but CLOUDFLARE_ACCOUNT_ID (or CLOUDFLARE_API_BASE) is missing; "
            "Cloudflare Workers AI deployments will fail until it is set"
        )
    summary.update(
        {
            "out": str(out_path),
            "written": not args.dry_run,
            "skipped_providers": skipped,
            "cli_only_present": [k for k in CLI_PROVIDER_KEYS if present[k]],
            "cli_auth": cli_auth,
            "checkpoint": checkpoint_info,
            "warnings": warnings,
        }
    )
    summary_text = json.dumps(summary)
    if contains_secret(summary_text, secrets):
        print("error: refusing to print summary: a secret value appeared in it", file=sys.stderr)
        return 1

    if args.materialize_cli_auth and not args.dry_run and not (cli_auth.get("materialized") or cli_auth.get("reason") in ("CLI_OAUTH_JSON not set", "not requested")):
        summary["warnings"].append(f"CLI auth not materialized: {cli_auth.get('reason')}")

    if args.summary_json:
        print(json.dumps(summary, indent=2))
    else:
        providers = " ".join(f"{k.split('_')[0].lower()}={'on' if v else 'off'}" for k, v in present.items())
        print(f"providers: {providers}")
        for role in ROLES:
            groups = summary["roles"][role]
            print(f"  {role}: {len(groups)} deployment(s)" + (f" -> fallbacks {groups[1:]}" if len(groups) > 1 else ""))
        agent_groups = summary["agent_fallback"]
        print(
            f"  agent-fallback: {len(agent_groups)} deployment(s)"
            + (f" -> fallbacks {agent_groups[1:]}" if len(agent_groups) > 1 else "")
        )
        print(f"skipped (key not set): {', '.join(skipped) if skipped else 'none'}")
        print(f"cli-only keys present: {', '.join(summary['cli_only_present']) or 'none'}")
        if cli_auth.get("materialized"):
            print(f"cli auth: materialized at {cli_auth['path']} ({cli_auth['bytes']} bytes, mode 0600)")
        else:
            print(f"cli auth: skipped ({cli_auth.get('reason')})")
        if checkpoint_info.get("present"):
            if checkpoint_info.get("valid"):
                print(
                    f"checkpoint: {checkpoint_info['task_id']} phase={checkpoint_info['phase']} "
                    f"status={checkpoint_info['status']} unchanged={checkpoint_info['unchanged']}"
                )
            else:
                print(f"checkpoint: INVALID ({checkpoint_info.get('error')})")
        else:
            print("checkpoint: not present yet (will be created by handoff prepare)")
        print(f"runtime config: {'written to ' + str(out_path) if not args.dry_run else 'dry-run, not written'}")
        for w in summary["warnings"]:
            print(f"WARN  {w}")
        if not any(present[k] for k in ROLE_PRIORITY["architect"] + ROLE_PRIORITY["worker"] + ROLE_PRIORITY["reviewer"]):
            print("WARN  no routed provider key is set; the LLM stage will block gracefully until keys are added")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
