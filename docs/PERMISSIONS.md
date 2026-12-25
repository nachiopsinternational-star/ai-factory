# Least-privilege permission matrix

Use one credential per job. Never reuse a broad token where a narrow one works.

## 1. GitHub

### Workflow `GITHUB_TOKEN` (set per workflow file)

| Workflow | Trigger | Token permissions | Secrets exposed | Runs PR code? |
|---|---|---|---|---|
| `pipeline.yml` prepare / finalize | `repository_dispatch`, `workflow_dispatch` | `contents: read` | `GITHUB_TOKEN` (WIP read), relay secrets in finalize | no |
| `pipeline.yml` architect / worker / reviewer | `needs:` chain + continuation | `contents: write`, worker/reviewer also `pull-requests: write` | provider keys, `GITHUB_TOKEN`, `TARGET_REPO_TOKEN` (worker/reviewer) | no |
| `scheduled_tick.yml` | `schedule`, `workflow_dispatch` | `contents: write` (WIP checkpoint resume), `actions: write` (dispatch) | `GITHUB_TOKEN` | no |
| `review.yml` | `pull_request_target` | `contents: read`, `pull-requests: write` | `GITHUB_TOKEN`, provider keys | **no** (base sha only) |
| `tool_registry.yml` | `pull_request` | `contents: read` | **none** | yes, sandboxed |
| `deploy.yml` | `workflow_dispatch` + env `production` | `contents: read` | `RENDER_API_KEY` | no |
| `supabase_migration.yml` | `workflow_dispatch` + env `production` | `contents: read` | `SUPABASE_ACCESS_TOKEN`, `SUPABASE_PROJECT_REF` | no |

### Fine-grained PATs

| Name | Used by | Repo access | Permissions |
|---|---|---|---|
| `GITHUB_TOKEN` (relay) | Render relay `/command` | only this repo | **Contents: Read and write** (needed for `repository_dispatch`) |
| PR agent token | Codespace / local `control/github_ops.py` | only this repo | Contents: read, Pull requests: write |
| `TARGET_REPO_TOKEN` | worker/reviewer on target repos | `kuzapp`, `wewillwewill` | Contents: read and write, Pull requests: read and write |
| Owner review/merge | human | this repo | normal owner access |

Branch protection rules to enable on `main`:
- Require a pull request before merging; require 1 approval; dismiss stale approvals on new commits.
- Require review from Code Owners (`CODEOWNERS` assigns every path to the owner).
- Require status checks: `reviewer-gate` (review.yml), `validate-tools` (tool_registry.yml).
- Do not allow bypassing; block force pushes and branch deletion.
- Agents commit directly to the default branch (`main`) of the target repo. Branch protection (if enabled) must allow the `TARGET_REPO_TOKEN` to push.

### GitHub API calls used

| Operation | Method + path |
|---|---|
| Create PR | `POST /repos/{repo}/pulls` |
| List PRs / files | `GET /repos/{repo}/pulls`, `GET /repos/{repo}/pulls/{n}/files` |
| Comment on PR | `POST /repos/{repo}/issues/{n}/comments` |
| Labels | `POST /repos/{repo}/issues/{n}/labels` |
| Dispatch | `POST /repos/{repo}/dispatches` (events `agent_command`, `pipeline_continue`) |
| WIP checkpoint read/write | `GET`/`PUT /repos/{repo}/contents/checkpoints/{task_id}.json` on branch `wip/chain/{task_id}` only |
| WIP branch create | `GET /git/ref/heads/...`, `POST /git/refs` |
| Workflow runs | `GET /repos/{repo}/actions/workflows/{file}/runs`, `POST /repos/{repo}/actions/runs/{id}/cancel` |

## 2. Render

Base URL `https://api.render.com/v1`, header `Authorization: Bearer $RENDER_API_KEY`.

| Operation | Method + path | Key permission |
|---|---|---|
| List / inspect services | `GET /services`, `GET /services/{id}` | Services: Read |
| List deploys | `GET /services/{id}/deploys` | Services: Read |
| Trigger deploy | `POST /services/{id}/deploys` body `{"commitId": "...", "clearCache": "clear"}` | Deploys: Run |
| Rollback | `POST /services/{id}/rollbacks` body `{"deployId": "dep-..."}` | Deploys: Run |
| Update one env var | `PUT /services/{id}/env-vars/{KEY}` body `{"value": "..."}` | env var Write |
| Deploy hook (alternative) | `POST https://api.render.com/deploy/srv-...?key=...` | hook URL is the credential |

Recommended keys:
- `RENDER_API_KEY` in GitHub Secrets: **Deploys: Run + Services: Read** only.
- Separate owner-only key (env write): keep on the owner machine; never in CI.
- `deploy.yml` triggers a deploy; it cannot read or change env vars.

Env var change flow (owner machine, value never in shell history):

```bash
export RENDER_API_KEY=...            # owner key with env write
export RENDER_RELAY_SERVICE_ID=srv-...
export NEW_PUSH_SUB_JSON='{"endpoint":"...","keys":{...}}'
python control/render_ops.py set-env --service-id "$RENDER_RELAY_SERVICE_ID" \
  --key PUSH_SUB_JSON --from-env NEW_PUSH_SUB_JSON
# Render does not redeploy after env change:
python control/render_ops.py deploy --service-id "$RENDER_RELAY_SERVICE_ID"
```

Render setup: relay = Web Service (root `relay`, build `pip install -r requirements.txt`,
start `uvicorn app:app --host 0.0.0.0 --port $PORT`, auto-deploy OFF; deploy via
`Human-Gated Render Deploy`). PWA = Static Site (root `pwa`, publish `.`,
auto-deploy ON from `main`; changes to `pwa/` are protected by CODEOWNERS).

## 3. Supabase

Base URL `https://api.supabase.com/v1`, header `Authorization: Bearer $SUPABASE_ACCESS_TOKEN`.

| Operation | Method + path | Scoped PAT permission |
|---|---|---|
| List projects | `GET /projects` | projects read |
| Read-only SQL | `POST /projects/{ref}/database/query` `{"query": "...", "read_only": true}` | database read |
| Write SQL | same endpoint, `read_only: false` | database write |
| Apply migration | `POST /projects/{ref}/database/migrations` `{"query": "...", "name": "..."}` | database_migrations write |
| Roll back migrations | `DELETE /projects/{ref}/database/migrations?gte={version}` | database_migrations write |
| List storage buckets | `GET /projects/{ref}/storage/buckets` | storage read |

Rules:
- Use a **scoped PAT**, one project only, shortest expiry. Prefer a read-only
  token for agents; `database_migrations_write` goes only in GitHub Secrets
  used by `supabase_migration.yml` (human approval required).
- Never put the Supabase `service_role` key or `SUPABASE_DB_PASSWORD` in the
  repo, PWA, relay public env, or agent environment. Storage object uploads
  from agents are out of scope; do them from a server-side script with a
  key stored outside git.
- `supabase/migrations/**` is a protected path. All changes arrive by PR.

## 4. Static PWA

- Served by Render Static Site from `pwa/`. No build step.
- The PWA holds only: relay URL, VAPID **public** key, and the relay secret in
  browser `localStorage`. No provider keys, no `AGENT_FALLBACK_KEY`, no
  Supabase keys, no GitHub token.
- Publish flow: PR -> `review.yml` (protected path -> `needs-human-approval`)
  -> owner approval -> merge -> Render auto-deploys the PWA.

## 5. LLM providers

| Key | Used by | Where it lives |
|---|---|---|
| `GROQ_API_KEY` | router (architect, worker, reviewer) | GitHub Secrets, local `.env` |
| `GEMINI_API_KEY` | router (architect, reviewer) | same |
| `CEREBRAS_API_KEY` | router (worker, reviewer) | same |
| `NVIDIA_NIM_API_KEY` | router (architect, worker) | same |
| `OPENROUTER_API_KEY` | router (all roles) | same |
| `MISTRAL_API_KEY` | router (worker) | same |
| `ZAI_API_KEY`, `ZAI_API_KEY_BACKUP` | router (all roles, Z.ai GLM free `glm-4.5-flash`) | GitHub Secrets, local `.env` |
| `CLOUDFLARE_API_KEY` | router (all roles, Cloudflare Workers AI) | GitHub Secrets, local `.env` |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_BASE` | non-secret companion to `CLOUDFLARE_API_KEY`; LiteLLM builds the Workers AI URL from them | GitHub Actions variables/secrets, local `.env` |
| `FREEBUFF_API_KEY`, `OPENCODEINTERPRETER_API_KEY` | CLI agents only (not routed by LiteLLM) | same |
| `CLI_OAUTH_JSON` | CLI agents; worker job writes it to `/tmp/agent-auth/cli_oauth.json` (0600) | GitHub Secrets only; never in artifacts, checkpoints, or Render |
| `LITELLM_MASTER_KEY` | LiteLLM proxy only | optional; not needed for SDK router |
| `AGENT_FALLBACK_KEY` | external/outsourced agents via relay `/v1` | Render relay env, local `.env` for testing, and the agent's own secret store; never in the PWA, git, or GitHub Actions (pipeline jobs do not need it) |
| Provider keys enabled for `/v1` (subset of the existing keys above, including `POLLINATIONS_API_KEY`, `HMS_API_KEY`, `KILO_API_KEY`, `XKIRO_API_KEY`, `NARAROUTER_API_KEY`, `AIHUBMIX_API_KEY`, `REQUESTY_API_KEY`) | relay `/v1` fallback gateway | GitHub Secrets/local `.env` as before, plus the subset enabled in the chain as server-side Render relay env vars; never in the PWA, responses, logs, or committed files |

Provider keys are never placed in the PWA, committed files, or returned to
clients. Pipeline jobs read provider keys from GitHub Secrets; the relay also
holds the subset enabled for its server-side `/v1` fallback gateway in Render
env vars, where they are only used to call upstream providers.
`litellm/runtime_config.yaml` is generated per job and holds env references
only.

### External agent fallback key boundaries (`/v1`)

- `AGENT_FALLBACK_KEY` is a dedicated bearer key for external/outsourced agents.
- Allowed: `GET /v1/models`, `GET /v1/models/agent-fallback`, and
  `POST /v1/chat/completions` (non-stream or SSE stream).
- Denied: every other `/v1/*` path (404) and every PWA/relay route (`/command`,
  `/status`, `/notify`, `/reply`, `/thread`, `/plan/upload`,
  `/internal/activity`, account routes, etc.) returns 401.
- `RELAY_SECRET` and signed-in user sessions are never accepted on `/v1`;
  `AGENT_FALLBACK_KEY` is never accepted on relay routes.
- `/v1` allows any browser origin (`Access-Control-Allow-Origin: *`) because
  the key is a bearer secret, not a cookie; PWA-facing routes keep the strict
  `PWA_ORIGIN` allowlist.
- `AGENT_FALLBACK_KEY` is Render-only (plus the agent's key store and local
  `.env`); it is intentionally not a GitHub Actions secret. Rotate it
  independently from `RELAY_SECRET`.
- The chain only reads pre-existing provider keys from Render env vars. Missing
  keys are skipped; requests cannot select another model, provider, or any
  relay/GitHub/Supabase/Render operation.
The sync tool PAT (`GH_PAT`) is a local shell variable: fine-grained, this repo
only, Secrets read/write + Metadata read. Never stored in the repo.
