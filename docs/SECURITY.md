# Security boundaries and secret hygiene

The repo is public. Treat every commit, PR, log, and workflow run as visible
to the world.

## Hard boundaries

1. **No secret in git.** Secrets exist only in: GitHub Secrets, GitHub Actions
   Variables (non-secret), Codespaces secrets, Render env vars, the owner's
   local `.env`. `.gitignore` blocks `.env*`, `*.pem`, `*.key`. `scripts/secret_scan.py`
   scans for token patterns; run `python scripts/smoke_test.py` before pushing.
2. **No secret in the PWA.** The static site holds only the relay URL, VAPID
   public key, and the relay secret typed by the owner into `localStorage`.
   That secret only authorizes `POST /command` and `POST /notify` on the relay.
3. **Relay is the only holder of `GITHUB_TOKEN`, `VAPID_PRIVATE_KEY`, and any
   provider keys enabled for the `/v1` fallback gateway**, plus
   `AGENT_FALLBACK_KEY`. They stay in Render env vars. PWA-facing routes keep
   the strict `PWA_ORIGIN` CORS allowlist and accept only `RELAY_SECRET` or
   signed-in user sessions; `/v1` is a separate OpenAI-compatible gateway with
   its own key (see "Fallback gateway hygiene" below). Both keys use
   constant-time-style comparison; wrong or missing token -> 401 (503 on `/v1`
   when `AGENT_FALLBACK_KEY` is unset). Use 32-byte random hex secrets.
4. **Single-user Web Push.** One subscription in `PUSH_SUB_JSON`. There is no
   subscribe endpoint. The Push button shows the JSON; the owner pastes it into
   Render with `render_ops.py set-env`. Subscription values are credentials
   (endpoint + keys): never commit them, never log them.
5. **Agents never touch `main`.** Agents push a branch and open a PR. Branch
   protection + CODEOWNERS require human approval.
   Pipeline stage jobs hold `contents: write` for the `GITHUB_TOKEN`, but
   `orchestrator/handoff.py` only writes branch `wip/chain/<task_id>` at path
   `checkpoints/<task_id>.json` (validated `task_id`), plus `repository_dispatch`.
   Stage jobs do not run PR code. Do not add steps that run untrusted PR code
   in these jobs.
   `pipeline_continue` events skip the window check (the task was already
   admitted) and are capped by `PIPELINE_MAX_CHAIN`; keep that cap small.
   Checkpoints on WIP branches are data only: never execute their contents.
   WIP branches are not merged; delete them after a task ends.
6. **Untrusted PR code never sees secrets.**
   - `tool_registry.yml` (`pull_request`): no secrets referenced, token is
     `contents: read` only, tool tests run in a clean environment.
   - `review.yml` (`pull_request_target`): checks out `base.sha` only, never
     executes PR code. It must never be changed to check out PR head code.
   - Never use `pull_request_target` together with `actions/checkout` of the PR
     head in the same job as secrets.
7. **Mandatory human approval** for:
   - `.github/**` (workflow edits) and `orchestrator/**`, `control/**`
   - `relay/**` and `pwa/**` (Render deploys)
   - `supabase/**` (schema / migrations)
   - `litellm/**`, `schedule.yml`
   Enforced by CODEOWNERS + branch protection, plus the protected `production`
   GitHub Environment (required reviewers) on `deploy.yml` and
   `supabase_migration.yml`. Agents cannot approve these.
8. **Reviewer AI gate is advisory + fail-closed, not an authority.** Exit 0
   only on explicit JSON `approve`; reject or unavailable -> exit 1. It adds
   `needs-human-approval` when protected paths change. A human still reviews.
9. **Tools registry guardrails.** `tools/validate.py` blocks shell, `eval`,
   `exec`, `__import__`, raw sockets, ctypes, file deletion, cloud metadata
   address, secret names, and undeclared network use. Tools declare
   `permissions` limited to `fs:read:repo`, `fs:write:workspace`; `secrets`
   must be `[]`. Tool status starts as `proposed`; a human marks `registered`.
10. **Handoff payload is data.** The continuation payload is read only for
    `task_id` (validated) and routing. The checkpoint is always reloaded from
    the WIP branch through the GitHub API, never from the payload body.
11. **Least-privilege credentials** (details in `PERMISSIONS.md`): one PAT per
    job, scoped Supabase PAT per project, Render deploy key without env access,
    shortest expiry.

## Fallback gateway hygiene (`/v1`)

- One dedicated key: `AGENT_FALLBACK_KEY`. It only authorizes `/v1/models`
  (plus `/v1/models/agent-fallback`) and `/v1/chat/completions`; every other
  `/v1/*` path returns 404, and the key is rejected on every PWA/relay route
  (401). `RELAY_SECRET` and signed-in user session tokens are rejected on
  `/v1` (401).
- Only one public model is exposed: `agent-fallback`. Requests for any other
  model return 404 `model_not_found`; upstream model names and providers are
  never echoed. Responses always report `model: agent-fallback`.
- The key has no access to GitHub, Render, Supabase, relay state, threads,
  commands, notifications, accounts, or push subscriptions.
- The chain is defined once in `relay/fallback.py` (`FALLBACK_CHAIN`), mirrored
  in `litellm/config.yaml` (`agent-fallback`) and
  `scripts/prepare_providers.py` (`AGENT_FALLBACK_MODELS` /
  `AGENT_FALLBACK_PRIORITY`), and unit-tested for exact high-quality-first,
  lowest-last order. It uses only pre-existing provider keys (server-side
  Render env vars); missing keys are skipped.
- Requests are validated before spending quota; body size is capped
  (`FALLBACK_MAX_BODY_BYTES`), each upstream attempt is bounded
  (`FALLBACK_ATTEMPT_TIMEOUT_SECONDS`), and a total deadline
  (`FALLBACK_DEADLINE_SECONDS`) stops runaway chains. Logs include only
  provider labels, HTTP status codes, and exception types -- never keys,
  prompt text, or upstream error bodies. Error responses are generic and
  OpenAI-shaped.
- Streaming (`stream: true`) is supported; fallback happens before the first
  chunk is committed, and a mid-stream upstream error ends with a generic SSE
  error event and `[DONE]`.
- `/v1` accepts browser origins because the key is an explicit bearer header
  (no cookies/ambient auth). CORS preflight echoes only safe requested header
  names. PWA-facing routes keep the strict `PWA_ORIGIN` allowlist.
- `AGENT_FALLBACK_KEY` is intentionally not in `sync_secrets.py` / GitHub
  Actions. Rotate it in Render and the agent's key store independently.

## Provider bootstrap hygiene

- `scripts/sync_secrets.py` encrypts values with libsodium sealed boxes and
  prints only secret names and presence. It warns on classic or broad-scope
  PATs. Do not pass a PAT as a command argument; use `GH_PAT` in the shell.
- `litellm/runtime_config.yaml` is generated per job, git-ignored, mode 0600,
  and contains `os.environ/<NAME>` references only. Jobs never upload it.
  `prepare_providers.py` refuses to write or print output that contains a
  sensitive env value (redaction self-check).
- `CLI_OAUTH_JSON` is materialized only in the worker job, only as
  `/tmp/agent-auth/cli_oauth.json` (dir 0700, file 0600). Never echo it, never
  store it in the checkpoint, artifacts, or WIP branches. Checkpoints hold step
  text and summaries only; do not paste credentials into prompts or step output.
- Never paste a PAT or key into a chat, issue, or commit. If one is exposed,
  revoke it at the source first, then create a replacement.

## Cost and availability hygiene

- **No keep-alive.** Nothing pings the Render relay on a timer. Cold start is
  triggered only by the PWA opening (`GET /health` loop) or a real `/notify`.
- **Actions cost:** public repos get free standard runners. `scheduled_tick.yml`
  is a gate-only job most of the day.
- **Codespaces:** 120 core-hours/month on 2-core = ~60 wall hours. Use the
  Codespace only in the 15:00-15:40 IST window and stop it when idle (idle
  timeout 30 min).
- **Free-tier providers only** in `litellm/config.yaml`; `telemetry: false`;
  per-deployment `rpm`/`tpm`; `default_max_parallel_requests: 2`; role
  `max_tokens` capped. The external-agent `/v1` chain also consumes these
  free-tier keys, so keep `AGENT_FALLBACK_KEY` private and rotate it if leaked.

## If a secret leaks

1. Rotate it immediately at the source (GitHub PAT, Render key, Supabase PAT,
   provider key, relay secret, `AGENT_FALLBACK_KEY`, VAPID keys, deploy hook).
2. Update the secret store (Render env var / GitHub Secrets / Codespaces secrets /
   the outsourced agent's key store for `AGENT_FALLBACK_KEY`).
3. Purge from history only if needed: rewriting a public repo does not unpublish
   the old commit. Rotation is the real fix.
4. Check Actions logs and relay access for misuse; review open PRs and branches.
