# Setup and verification checklist

Work top to bottom. Items marked **[REQUIRED]** have no default.

## 1. GitHub repository

1. Push this tree to the repo (`main`).
2. Settings -> Branches -> protect `main`:
   - require PR + 1 approval + Code Owners review, dismiss stale approvals
   - required status checks: `reviewer-gate`, `validate-tools`
   - block force pushes and deletion
   - allow `wip/chain/*` branches (they are agent checkpoints, never merged);
     protect `wip/**` from PR merges only if you want extra safety
3. Settings -> Environments -> new `production`:
   - required reviewers: your account
   - deployment branches: `main` only
4. Settings -> Actions -> General: default workflow permissions **Read**.

### GitHub Secrets (Settings -> Secrets and variables -> Actions)

| Secret | Required | Value / scope |
|---|---|---|
| `RELAY_URL` | [REQUIRED] | `https://<relay>.onrender.com` |
| `RELAY_SECRET` | [REQUIRED] | same value as Render relay env (`openssl rand -hex 32`) |
| `GROQ_API_KEY` | at least one provider | free tier key |
| `GEMINI_API_KEY` | at least one provider | free tier key |
| `MISTRAL_API_KEY` | optional | free tier key |
| `OPENROUTER_API_KEY` | optional | free tier key |
| `RENDER_API_KEY` | [REQUIRED] for deploy workflow | Render key: Deploys Run, Services Read |
| `SUPABASE_ACCESS_TOKEN` | [REQUIRED] for migrations | scoped PAT, project only, `database_migrations_write` |
| `SUPABASE_PROJECT_REF` | [REQUIRED] for migrations | project ref string |

### GitHub Variables (non-secret)

| Variable | Value |
|---|---|
| `RENDER_RELAY_SERVICE_ID` | `srv-...` (relay web service) |
| `RENDER_PWA_SERVICE_ID` | `srv-...` (static site) |
| `NOTIFY_ON_COMMAND` | `true` (default) or `false` to silence command pushes |
| `PIPELINE_TEST_CMD` | optional test command, e.g. `python scripts/smoke_test.py`; result goes into `test_status` |
| `PIPELINE_MAX_CHAIN` | optional max continuation jobs per task (default `8`) |

## 2. Render relay (Web Service)

Root `relay`, build `pip install -r requirements.txt`,
start `uvicorn app:app --host 0.0.0.0 --port $PORT`, auto-deploy OFF.
Env vars:

| Key | Required | Value |
|---|---|---|
| `PWA_ORIGIN` | [REQUIRED] | `https://<pwa>.onrender.com` |
| `GITHUB_REPO` | [REQUIRED] | `nachiopsinternational-star/ai-factory` |
| `GITHUB_TOKEN` | [REQUIRED] | fine-grained PAT, this repo only, Contents: read and write |
| `RELAY_SECRET` | [REQUIRED] | random hex, matches GitHub secret |
| `VAPID_PRIVATE_KEY` | [REQUIRED] | base64 DER (or PEM) private key |
| `VAPID_SUBJECT` | [REQUIRED] | `mailto:` or `https:` URL |
| `PUSH_SUB_JSON` | [REQUIRED] | subscription JSON from the PWA Push button |
| `AGENT_FALLBACK_KEY` | optional | dedicated bearer key for external agents on `/v1`; generate with `openssl rand -hex 32` (e.g. `af-fb-` + 48 hex chars); never reuse `RELAY_SECRET` |
| Provider chain keys | optional | subset of existing provider keys (`GEMINI_API_KEY`, `GEMINI_API_KEY_BACKUP`, `CEREBRAS_API_KEY`, `GROQ_API_KEY`, `GROQ_API_KEY_BACKUP`, `HMS_API_KEY`, `NARAROUTER_API_KEY`, `CLOUDFLARE_API_KEY`, `ZAI_API_KEY`, `ZAI_API_KEY_BACKUP`, `OPENCODE_API_KEY`, `NVIDIA_NIM_API_KEY`, `XKIRO_API_KEY`, `REQUESTY_API_KEY`, `KILO_API_KEY`, `AIHUBMIX_API_KEY`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `POLLINATIONS_API_KEY`) enabled for the `/v1` fallback gateway. Missing keys are skipped. Add `CLOUDFLARE_ACCOUNT_ID` or `CLOUDFLARE_API_BASE` when using Cloudflare. |

## 3. Render PWA (Static Site) and GitHub Pages alternative

Static Site: root `pwa`, publish `.`, auto-deploy ON from `main`.
In `pwa/index.html` replace `RELAY_URL` and `VAPID_PUBLIC_KEY` (public key only).
Deploy: push/merge a `pwa/` change (PR + owner approval), or run the
`Human-Gated Render Deploy` workflow with `target=pwa`.

## 4. Codespaces secrets

Settings -> Codespaces -> Secrets: the same provider keys
(`GROQ_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `OPENROUTER_API_KEY`).
Do not add `RELAY_SECRET`, `RENDER_API_KEY`, or the Supabase PAT to Codespaces.
Leaf task usage inside the 15:00-15:40 IST window:

```bash
python -m orchestrator.schedule check --action task --quiet
python -m orchestrator.router plan
python -m orchestrator.router ask --role worker --session task-2026-12-21 \
  --prompt "Draft tools/foo per tools/template and open a PR, do not push main."
```

## 4b. Bootstrap secrets from the terminal (optional, replaces UI clicking)

See `docs/SECRETS.md` for the full list, rotation checklist, and PAT scopes.

```bash
pip install "PyNaCl>=1.5"                 # needed only to write secrets
export GITHUB_REPO=nachiopsinternational-star/ai-factory
python scripts/sync_secrets.py --checklist
python scripts/sync_secrets.py --dry-run --from-file .secrets.local.json
export GH_PAT=...                           # fine-grained: Secrets read/write, Metadata read
python scripts/sync_secrets.py --from-file .secrets.local.json
python scripts/sync_secrets.py --verify     # names only
```

Provider keys: `CEREBRAS_API_KEY`, `GROQ_API_KEY`, `NVIDIA_NIM_API_KEY`,
`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `FREEBUFF_API_KEY`,
`OPENCODEINTERPRETER_API_KEY`, `POLLINATIONS_API_KEY`, `HMS_API_KEY`,
`KILO_API_KEY`, `XKIRO_API_KEY`, `NARAROUTER_API_KEY`, `AIHUBMIX_API_KEY`,
`REQUESTY_API_KEY`, `ZAI_API_KEY` / `ZAI_API_KEY_BACKUP`,
`CLOUDFLARE_API_KEY`; CLI blob: `CLI_OAUTH_JSON`; relay/push:
`RELAY_URL`, `RELAY_SECRET`, `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY`,
`PUSH_SUB_JSON`. Any subset works; `prepare_providers.py` skips missing keys
and builds `litellm/runtime_config.yaml` for the stage jobs.

`AGENT_FALLBACK_KEY` is **not** a GitHub Actions secret: set it only in Render
(and in the external agent's key store, plus local `.env` for testing). The
`/v1` fallback gateway also needs the desired provider keys set in Render as
server-side env vars; see `docs/SECRETS.md` and `docs/PERMISSIONS.md`.

## 5. Supabase

1. Create project; copy ref to `SUPABASE_PROJECT_REF`.
2. Create a scoped PAT for this project only (database_migrations_write,
   database_read). Store as GitHub secret `SUPABASE_ACCESS_TOKEN`.
3. Add SQL files under `supabase/migrations/` in PRs. Apply them through
   Actions -> `Human-Gated Supabase Migration` (approval required).

## 6. Verification (smoke tests)

```bash
# Local, offline: schedule boundaries, litellm config, router plan, tools, secret scan
python scripts/smoke_test.py

# Cron-style gate checks (IST)
python -m orchestrator.schedule explain
python -m orchestrator.schedule check --action task --at "2026-12-21 15:10"
python -m orchestrator.schedule check --action check --at "2026-12-21 11:00"   # expect exit 3

# Online relay (wakes the relay once; cold start can take ~60 s)
export RELAY_SECRET=...            # same value as Render
python scripts/smoke_test.py --relay https://<relay>.onrender.com --secret-env RELAY_SECRET
# Add --send-push to test Web Push end-to-end (needs PUSH_SUB_JSON set)
# Add --fallback-key-env AGENT_FALLBACK_KEY to verify /v1 auth/scoping

# Manual dispatch through the GitHub control plane
GITHUB_REPO=nachiopsinternational-star/ai-factory GITHUB_TOKEN=<PR token> \
  python control/github_ops.py dispatch --event agent_command \
  --payload '{"command":"TASK: smoke test"}'

# Render status (needs RENDER_API_KEY)
python control/render_ops.py list-services
python control/render_ops.py deploys --service-id "$RENDER_RELAY_SERVICE_ID"
```

## 6b. External agent fallback API (`/v1`)

After deploying the relay with `AGENT_FALLBACK_KEY` and the desired provider
keys set in Render, point an OpenAI-compatible client at:

```text
base_url = https://<relay>.onrender.com/v1
api_key  = <AGENT_FALLBACK_KEY>
model    = agent-fallback
```

```bash
curl https://<relay>.onrender.com/v1/models \
  -H "Authorization: Bearer $AGENT_FALLBACK_KEY"

curl https://<relay>.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer $AGENT_FALLBACK_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"agent-fallback","messages":[{"role":"user","content":"Reply with OK"}]}'
```

The key only authorizes `/v1/models` and `/v1/chat/completions` (optional
`"stream": true`). Requests for any other model return 404; relay/PWA
routes reject the key with 401. The chain tries configured provider keys
highest-quality first, lowest last, skipping missing keys and failing over on
errors, timeouts, rate limits, and empty replies. If no chain key is set,
`/v1` returns 503 `fallback_not_configured`.

CI acceptance:
- open a draft PR touching `tools/`: `Tool Registry Check` passes.
- mark ready: `Reviewer Gate` comments a verdict and sets a label; touching a
  protected path adds `needs-human-approval`.
- the PR cannot merge without your approval and both checks.

## 7. Rollback

| Plane | How |
|---|---|
| Code | `git revert <sha>` through a PR (owner approves), or reset the branch before merge |
| Relay / PWA | `python control/render_ops.py rollback --service-id <srv> --deploy-id <dep>` (find ids with `deploys`), or Render Dashboard -> Deploys -> Rollback |
| Env var | Set the old value with `set-env --from-env`, then deploy |
| Supabase | Actions -> `Human-Gated Supabase Migration` -> `mode=rollback`, `rollback_version=<timestamp prefix>` |
| Workflow | Disable the workflow in Actions tab, or merge a PR that reverts `.github/workflows/<file>` |
| Secrets | Rotate at source, update store, re-run deploy workflow |
| Tool | Set `status: proposed` (or remove the registry entry) in a PR; tools are not auto-executed anywhere |

## 8. Failure modes and responses

| Symptom | Cause | Response |
|---|---|---|
| PWA shows "Cold starting..." for ~50-60 s | Render free instance asleep | Expected. The page retries `/health` every 4 s and queues commands. Do not add keep-alive pings. |
| `/notify` returns 502 with 410/404 from push service | Push subscription expired or rotated | PWA -> Enable Push -> copy new JSON -> `set-env PUSH_SUB_JSON` -> redeploy relay |
| `/command` returns 401 | Wrong or missing relay secret in PWA localStorage | Re-enter secret in PWA and Save |
| `/command` returns 502 "GitHub dispatch failed: 403/404" | PAT lacks Contents: write, or wrong `GITHUB_REPO` | Fix PAT permission / repo env var |
| PR gate says "reviewer unavailable" | All free provider keys missing or rate limited | Wait for cooldown, add another provider key, re-run the job |
| Provider 429 / cooldown | Free-tier rpm/tpm hit | Router cools the deployment and falls over. Lower rpm or add a key. |
| GitHub Actions job skipped `handle-command` | Schedule gate denied (quiet block / outside window) | Expected. Check the gate job output for `reason` and `next_open`. |
| Codespaces quota low | 120 core-hours/month on 2-core = ~60 h | Stop idle Codespaces; use only 15:00-15:40 IST; prefer Actions leaf tasks |
| Render free hours running out | Relay awake too long (750 instance-hours/month) | Keep cold-start-on-open; no monitors; check Render usage page |
| Supabase project paused | Free project idle for 7 days | Resume in dashboard; run a read-only `query` during an allowed window |
| `schedule gate error` | `pyyaml` missing or bad `schedule.yml` | `pip install pyyaml`; run `python -m orchestrator.schedule explain` |
| Pipeline run ends with `handed_off=true`, next run pending | Overflow continuation (429/quota, SIGTERM, soft deadline, reviewer revise) | Expected. The continuation runs in the same concurrency group after the current run ends; inspect the checkpoint on `wip/chain/<task_id>` |
| Continuation never starts | Token lacked Contents: write, or concurrency group key differs | Check the handoff JSON in the stage log for `dispatch_error`; keep the same `task_id` |
| Checkpoint `status=blocked` | Reviewer rejected, chain cap hit, or a non-recoverable error | Read `last_failure` in the checkpoint; fix the cause; start a new task with a fresh `task_id` |
| Stage job ends at ~270 min | `timeout-minutes` hard guard | Reduce `SOFT_LIMIT_MINUTES` in `pipeline.yml`; the soft deadline must stay below it |
| Reviewer keeps revising forever | `PIPELINE_MAX_CHAIN` too high or reviewer too strict | Lower `PIPELINE_MAX_CHAIN`; the task stops as `blocked` with `type=chain_limit` |
| `tools/validate.py` error | Manifest/registry mismatch or forbidden construct | Fix the tool; see message per file |
| Secret scan finding | Token-like string in tree | Remove it, rotate the credential, never just amend the file |
