# Secrets bootstrap, rotation, and redaction checks

Secrets live only in GitHub repo Secrets (and, where needed, Render env vars).
Nothing in this repo stores a secret value. `scripts/sync_secrets.py` writes
Actions secrets with libsodium sealed boxes; `scripts/prepare_providers.py`
turns the provider keys that exist into a per-job LiteLLM runtime config.

Dependency for writing secrets only: `pip install "PyNaCl>=1.5"`.

## Secret names

| Group | Names | Notes |
|---|---|---|
| API keys | `CEREBRAS_API_KEY`, `GROQ_API_KEY`, `GROQ_API_KEY_BACKUP`, `NVIDIA_NIM_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `GEMINI_API_KEY_BACKUP`, `MISTRAL_API_KEY`, `FREEBUFF_API_KEY`, `OPENCODEINTERPRETER_API_KEY`, `OPENCODE_API_KEY`, `ZAI_API_KEY`, `ZAI_API_KEY_BACKUP`, `CLOUDFLARE_API_KEY`, `POLLINATIONS_API_KEY`, `HMS_API_KEY`, `KILO_API_KEY`, `XKIRO_API_KEY`, `NARAROUTER_API_KEY`, `AIHUBMIX_API_KEY`, `REQUESTY_API_KEY` | Any subset. Missing keys are skipped. The `AGENT_FALLBACK_MODELS` chain in `scripts/prepare_providers.py` (mirrored by `relay/fallback.py` and the `agent-fallback` group in `litellm/config.yaml`) orders these keys highest-quality model first, lowest last. A second key for the same provider goes in `*_BACKUP` and becomes an extra fallback deployment. `OPENCODE_API_KEY` is the optional OpenCode Zen key (https://opencode.ai/auth), routed by LiteLLM as `opencode/<model>` (free Zen models need an active OpenCode client session; paid ones use Zen balance). `FREEBUFF_API_KEY` (`fb-free-...` from https://freebuff.com/account/api) is routed by LiteLLM through the OpenAI-compatible endpoint `https://api.freebuff.page/v1` (`openai/deepseek-v4-flash*`). `ZAI_API_KEY` (and optional `ZAI_API_KEY_BACKUP` for an extra fallback) are Z.ai / GLM keys from https://z.ai/manage-apikey/apikey-list, routed by LiteLLM as `openai/glm-4.5-flash` against `https://api.z.ai/api/paas/v4` (free tier; `thinking.type: disabled` keeps reasoning from using up the role token budget; other models require a paid resource package). `CLOUDFLARE_API_KEY` (`cfut_...` User API Token with **Workers AI Read/Edit** from dash.cloudflare.com/profile/api-tokens) is routed by LiteLLM as `cloudflare/@cf/zai-org/glm-4.7-flash` and also needs the non-secret `CLOUDFLARE_ACCOUNT_ID` (32-char account ID from the Workers AI page) or `CLOUDFLARE_API_BASE` in the environment. `OPENCODEINTERPRETER_API_KEY` is for CLI agents only. |
| Control plane | `RENDER_API_KEY`, `RENDER_DEPLOY_HOOK`, `SUPABASE_ACCESS_TOKEN`, `SUPABASE_PROJECT_REF` | Optional owner/CI credentials for `control/render_ops.py` and `control/supabase_ops.py`. Keep `SUPABASE_ACCESS_TOKEN` scoped to the project. |
| CLI / OAuth | `CLI_OAUTH_JSON` | JSON blob. Worker job writes it to `/tmp/agent-auth/cli_oauth.json` (dir 0700, file 0600). Never in repo, checkpoints, artifacts, or logs. |
| Relay / push | `RELAY_URL`, `RELAY_SECRET`, `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY`, `PUSH_SUB_JSON` | Mirror the Render relay env vars. `RELAY_URL` is not sensitive; the rest are. |
| External agent fallback | `AGENT_FALLBACK_KEY` | Dedicated bearer key for the relay's OpenAI-compatible `/v1` endpoints: `GET /v1/models` (plus `/v1/models/agent-fallback`) and `POST /v1/chat/completions`, public model `agent-fallback`. Render env var only; never in the PWA, git, or GitHub Actions. It never authorizes any other relay route, and `RELAY_SECRET` never authorizes `/v1`. Generate with `openssl rand -hex 32` (or `af-fb-` plus 48 hex chars, e.g. `python -c "import secrets; print('af-fb-' + secrets.token_hex(24))"`). If unset, `/v1` returns 503. |

The Render relay needs its own env vars (`PWA_ORIGIN`, `GITHUB_REPO`,
`GITHUB_TOKEN`, `RELAY_SECRET`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`,
`PUSH_SUB_JSON`). To enable the external-agent fallback gateway it also
needs `AGENT_FALLBACK_KEY` plus the subset of existing provider keys you
want in the `agent-fallback` chain (and `CLOUDFLARE_ACCOUNT_ID` or
`CLOUDFLARE_API_BASE` if `CLOUDFLARE_API_KEY` is included). Those provider
keys stay server-side in Render for `/v1` only; they are never sent to the
PWA, logged, returned to agents, or committed. GitHub masks every secret
in logs, but never echo one anyway.

## External agent fallback gateway (`/v1`)

External/outsourced agents use an OpenAI-compatible client:

- Base URL: `https://<relay>.onrender.com/v1`
- API key: `AGENT_FALLBACK_KEY` (send as `Authorization: Bearer <key>`)
- Model: `agent-fallback` (the only model exposed; `/v1/models` lists only it)

The key can only call `GET /v1/models` and `POST /v1/chat/completions`
(with optional `stream: true` SSE). Other `/v1/*` paths return 404, and all
PWA/relay routes reject the fallback key (401). `RELAY_SECRET` and
signed-in user session tokens are rejected on `/v1` (401).

Each request runs through one ordered fallback chain over the pre-existing
provider keys configured in Render, highest-quality model first, lowest
last: see `relay/fallback.py` (`FALLBACK_CHAIN`), `litellm/config.yaml`
(`agent-fallback` group and fallbacks), and `AGENT_FALLBACK_PRIORITY` in
`scripts/prepare_providers.py`. Missing keys are skipped. A provider that
errors, times out, rate-limits, or returns an empty reply falls through to
the next one. Responses always report `model: agent-fallback`; upstream
provider names, models, keys, prompts, and error bodies are never returned
or logged. See `docs/SECURITY.md` for the full boundary list.

### Public chat endpoint on the PWA host

To serve `POST https://ai-factory-pwa.onrender.com/v1/chat/completions`:

1. Set `AGENT_FALLBACK_KEY` on the **relay** Render service (and trigger a
   relay deploy). Example: `sk-nach-...` from the owner's key store.
2. Add a **rewrite** rule on the **PWA** Render static site (Dashboard →
   Redirects/Rewrites, or `python control/render_ops.py add-route --service-id
   <pwa-service-id> --type rewrite --source '/v1/*' --destination
   'https://ai-factory-relay.onrender.com/v1/*'`), then deploy the PWA site.
   The static site itself cannot execute API code; the rule proxies `/v1/*`
   to the relay while keeping the PWA URL visible to callers.
3. Optional: `AGENT_PUBLIC_ENDPOINT` sets the endpoint URL named in replies
   (defaults to `https://ai-factory-pwa.onrender.com/v1/chat/completions`).

By default, the relay's built-in local responder (`relay/fallback.py`,
`local_completion`) handles `POST /v1/chat/completions` (including
`stream: true`) and returns a valid OpenAI chat completion with a text message
carrying the configured `AGENT_FALLBACK_KEY` and `AGENT_PUBLIC_ENDPOINT`, plus
an acknowledgement of the caller's message. Set `FALLBACK_LOCAL_REPLY=0` on
the relay to use the ordered upstream provider chain instead (with strict
429/503 errors when no provider is available).

```bash
curl https://ai-factory-pwa.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer $AGENT_FALLBACK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"agent-fallback","messages":[{"role":"user","content":"hello"}]}'
```

## Target repositories

`TARGET_REPO_TOKEN` is a fine-grained PAT with **Contents: read and write** and
**Pull requests: read and write** on the target repositories (currently
`Manueminence/kuzapp` and `nachiopsinternational-star/wewillwewill`). The
pipeline checks a selected target repo out at `target/` for the architect,
worker and reviewer jobs. The worker commits directly to the default branch
(main) of the target repo; it no longer opens a pull request. The
workflow still runs and commits checkpoints in the factory repo. Add the secret
in GitHub → Settings → Secrets and variables → Actions, and deploy the updated
relay with `ALLOWED_TARGET_REPOS` if you want extra repos beyond the defaults.

## PAT for syncing

Use a **fine-grained PAT** limited to this repo:
- Repository permissions: **Secrets: Read and write**, **Metadata: Read**
  (add **Actions: Read** only if you also run `--verify` on workflows).
- Short expiry.

A classic PAT (`ghp_...`) usually carries `repo` + `workflow`: account-wide code
and workflow write. The script warns when it sees one or when live scopes are
broad. Rotate or revoke it right after use. Never paste a PAT into chat, an
issue, or a commit. Pass it only through `GH_PAT` in your shell.

## Dry-run and verification sequence

```bash
export GITHUB_REPO=nachiopsinternational-star/ai-factory
# Do NOT export GH_PAT yet for the offline steps.

# 1. Offline checks: no network, no writes
python scripts/sync_secrets.py --checklist
python scripts/sync_secrets.py --dry-run --from-file .secrets.local.json
python scripts/prepare_providers.py --dry-run --summary-json

# 2. Redaction checks (must print NO secret values)
python scripts/sync_secrets.py --dry-run --from-file .secrets.local.json | grep -c "set ("   # only counts, names only
python scripts/secret_scan.py
python scripts/smoke_test.py

# 3. Write secrets (token from env only)
export GH_PAT=...            # fine-grained PAT, this repo only
python scripts/sync_secrets.py --from-file .secrets.local.json
unset GH_PAT

# 4. Verify names only (never values)
export GH_PAT=...
python scripts/sync_secrets.py --verify
unset GH_PAT
python scripts/github_ops.py ...   # optional: list secrets names via API only

# 5. Confirm the runtime config contains references only
GROQ_API_KEY=... OPENROUTER_API_KEY=... python scripts/prepare_providers.py --out litellm/runtime_config.yaml --summary-json
grep -n "api_key:" litellm/runtime_config.yaml     # must show os.environ/<NAME> only
```

Other input flows:

```bash
# values already exported in the shell (same names as the secret names)
python scripts/sync_secrets.py --from-env --groups api

# hidden prompt per name, relay group only
python scripts/sync_secrets.py --interactive --groups relay
```

`.secrets.local.json` is git-ignored. Delete it after syncing.

## CLI OAuth blob (`CLI_OAUTH_JSON`)

Sign-in is interactive and must be done by you in your own browser.

1. **Gemini CLI (Google account)**: install `npm install -g @google/gemini-cli`,
   run `gemini`, choose **Sign in with Google**, finish in the browser. The
   credentials are cached at `~/.gemini/oauth_creds.json`. A paid Code Assist
   licence is usually required; the free path is a Gemini API key
   (`GEMINI_API_KEY`, already synced). Recent Google responses may reject
   individual Code Assist clients and point to Antigravity; the saved refresh
   token is still materialized for CLI use. Do not store Gemini CLI credentials
   as a provider API key.
2. **Freebuff CLI**: install `npm install -g freebuff`, run `freebuff login`,
   finish in the browser (Google/GitHub/email sign-in; the account owner must
   complete it). The CLI keeps its config in `~/.config/manicode`
   (or `FREEBUFF_CONFIG_DIR`); `auth.json` / `credentials.json` appear there
   after sign-in.
3. Package both into one JSON blob (local file is git-ignored; values are not printed):

```bash
python scripts/capture_cli_oauth.py          # writes .secrets.cli.json, prints section names only
export GH_PAT=...   # fine-grained PAT for nachiopsinternational-star/ai-factory
export GITHUB_REPO=nachiopsinternational-star/ai-factory
python scripts/sync_secrets.py --from-file .secrets.cli.json --groups cli
rm -f .secrets.cli.json
```

In the worker job, `prepare_providers.py --materialize-cli-auth` writes the whole
blob to `/tmp/agent-auth/cli_oauth.json`, the `gemini_cli` section to
`~/.gemini/oauth_creds.json`, and each `freebuff` file to
`~/.config/manicode/<filename>`; all files 0600. Nothing is printed except paths
and sizes, and none of it is stored in checkpoints or artifacts. Freebuff's
public model API (`https://api.freebuff.page/v1`, key `fb-free-...` from the
account Developer API page) can be stored separately as `FREEBUFF_API_KEY`.

## What prepare_providers.py produces

- `litellm/runtime_config.yaml` (git-ignored): role groups `architect`,
  `worker`, `reviewer`, plus the external-agent `agent-fallback` group in
  quality order (`AGENT_FALLBACK_PRIORITY`, highest first, lowest last);
  primary from the first configured provider in the role
  priority order; extra configured providers become `<role>-fb1`, `<role>-fb2`
  and form ordered fallback chains; session-sticky routing
  (`optional_pre_call_checks: ["session_affinity"]`,
  `deployment_affinity_ttl_seconds: 3600`), retry/backoff and rate guards.
  `api_key` entries are `os.environ/<NAME>` only. The stage jobs set
  `LITELLM_CONFIG` to this file, so `orchestrator/router.py` loads it instead
  of the checked-in base config.
- `/tmp/agent-auth/cli_oauth.json` (mode 0600) only when `--materialize-cli-auth`
  is passed (worker job only) and `CLI_OAUTH_JSON` is set and valid JSON.
- A validation preview of `checkpoint/checkpoint.json` (read-only, hash-checked
  unchanged). Provider bootstrap never writes into the checkpoint, so the
  multi-job handoff (`checkpoint/checkpoint.json` artifact +
  `wip/chain/<task_id>` branch) keeps working with no credentials inside.
- It refuses to write or print when any sensitive env value would appear in the
  output (redaction self-check).

## Rotation / revocation checklist

1. **Before writing**: fine-grained PAT, repo only; values in
   `.secrets.local.json` or hidden prompt; run `--dry-run` and `--checklist`.
2. **Write**: `--from-file` (or `--from-env` / `--interactive`), then `--verify`.
   Check the log: names and status only.
3. **Rotate a provider key**: create new key at the provider → set only that env
   var in the shell → `python scripts/sync_secrets.py --from-env --groups api`
   → run one pipeline job → revoke the old key.
4. **Rotate `RELAY_SECRET`**: `openssl rand -hex 32` → sync → update Render env
   (`render_ops.py set-env --key RELAY_SECRET --from-env NEW_RELAY_SECRET`) →
   redeploy relay → re-enter secret in the PWA.
5. **Rotate VAPID keys**: generate a new pair → sync `VAPID_PRIVATE_KEY` and
   `VAPID_PUBLIC_KEY` → update Render env + redeploy relay → rebuild PWA with
   the new public key → press Enable Push → sync the new `PUSH_SUB_JSON` →
   redeploy relay. Old subscriptions stop working (they return 410/404).
6. **Revoke a leaked PAT**: delete it in GitHub Settings → Developer settings →
   Tokens. Create a replacement, set `GH_PAT`, re-run `--verify`.
7. **Remove a secret name**: `python scripts/sync_secrets.py --revoke OLD_NAME --yes`.
   Rotate the value at the source first; deleting the Actions secret does not
   revoke it.
8. **If a value reached git**: rotate first. History rewrite does not unpublish
   a public repo. Run `python scripts/secret_scan.py` after cleanup.
9. **`CLI_OAUTH_JSON`**: rotate by re-running the CLI login, updating the
   secret, and confirming no old copy remains in checkpoints, artifacts, or WIP
   branches (`wip/chain/*` holds checkpoints only; they never include env values).
10. **Rotate `AGENT_FALLBACK_KEY`**: generate a new value (see above) -> update
    Render env (`render_ops.py set-env --key AGENT_FALLBACK_KEY --from-env NEW_AGENT_FALLBACK_KEY`)
    -> redeploy relay -> update `.env` and the outsourced agent's key store ->
    verify `GET /v1/models` succeeds with the new key and returns 401 with the
    old one. Rotating it does not require touching `RELAY_SECRET` or the
    provider keys, and it is intentionally not synced by `sync_secrets.py`.

## Workflow boundaries kept

- Render stays cold-start-on-open: no keep-alive pings anywhere.
- Stage jobs never upload `litellm/runtime_config.yaml` or `agent-auth/`;
  only the `checkpoint/` artifact is uploaded.
- Workflow files, Render deploys, and Supabase migrations still need a PR and
  the protected `production` environment approval.
