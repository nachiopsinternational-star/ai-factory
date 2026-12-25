# Architecture

Cost-zero factory on free tiers: public GitHub repo, GitHub Actions, GitHub
Codespaces (2-core, 120 core-hours/month = ~60 wall-clock hours), Render
(Static Site PWA + cold-start-on-open FastAPI relay), Supabase.

## File tree

```text
repo/
├── .github/
│   ├── CODEOWNERS                      # every path -> @Manueminence
│   └── workflows/
│       ├── pipeline.yml                # project: gate -> architect -> worker -> reviewer -> finalize; chat/plan: one job each (no chaining)
│       ├── scheduled_tick.yml          # every 30 min; cheap gate; work only in windows
│       ├── review.yml                  # Reviewer AI gate (pull_request_target, base code only)
│       ├── tool_registry.yml           # validates tools/ PRs, no secrets
│       ├── deploy.yml                  # human-gated Render deploy (environment: production)
│       └── supabase_migration.yml      # human-gated Supabase apply/rollback
├── control/
│   ├── github_ops.py                   # PR create/comment/list, dispatch, runs, cancel
│   ├── render_ops.py                   # deploy, status, deploys, set-env, rollback
│   └── supabase_ops.py                 # query, migrate, rollback, buckets, projects
├── docs/
│   ├── ARCHITECTURE.md  PERMISSIONS.md  SECURITY.md  SETUP.md  SECRETS.md
├── litellm/
│   └── config.yaml                     # role groups + agent-fallback, sticky routing, fallbacks, rate guards
├── orchestrator/
│   ├── schedule.py                     # Asia/Kolkata gate (CLI + library)
│   ├── router.py                       # loads litellm/config.yaml, role calls (no hardcoded keys)
│   ├── review.py                       # Reviewer AI gate for PRs
│   ├── checkpoint.py  checkpoint.schema.json  # checkpoint model, validation, atomic save
│   ├── handoff.py                      # GracefulStop (SIGTERM/soft deadline), WIP save, dispatch
│   ├── compact.py                      # rolling summary compaction (LLM, mechanical fallback)
│   ├── run_task.py                     # stage runner: plan (with subagents), execute, review
│   ├── chat.py                         # quick non-chaining Q&A reply for mode=chat
│   ├── plan.py                         # plan chat: architect + saved plans/<plan_id>.md
│   └── notify.py                       # best-effort milestone /notify to the relay
├── pwa/                                # Render Static Site (index.html, app.js, manifest.json, sw.js)
├── relay/                              # Render Web Service (app.py, fallback.py, requirements.txt)
├── scripts/
│   ├── secret_scan.py                  # token-pattern scan of the working tree
│   ├── smoke_test.py                   # offline + online smoke tests
│   ├── sync_secrets.py                 # write Actions secrets (PyNaCl sealed box, names-only verify)
│   ├── capture_cli_oauth.py            # package local gemini + freebuff CLI auth into .secrets.cli.json
│   └── prepare_providers.py            # per-job litellm/runtime_config.yaml + ephemeral CLI auth
├── supabase/migrations/                # SQL files applied only by the owner workflow
├── tools/
│   ├── registry.json                   # index of tools
│   ├── validate.py                     # manifest + static-safety checks, sandboxed test runner
│   ├── template/                       # starting point for a new tool
│   └── word_count/                     # example proposed tool
├── schedule.yml                        # single source of truth for windows
├── .env.example  .gitignore
```

## Data flow

```text
Phone PWA open (Projects tab + Chat tab)
  -> GET /health on relay (wakes cold Render instance)
  -> GET /status (Bearer RELAY_SECRET) read-only: runs, checkpoints, briefs, chat replies
  -> PWA queue: messages wait locally while waking/busy (queued -> dispatched ->
       running -> needs-approval -> done), client_msg_id dedupes retries
  -> POST /command {mode, thread_id, message, client_msg_id, plan_id?}
       modes: project | chat | plan. Relay validates/normalizes, enforces
       allowlists, dedupes client_msg_id, then GitHub repository_dispatch
  -> pipeline.yml (repository_dispatch: agent_command)
       mode=chat    single fast job (no prepare, no pip install, standard library
                    only) -> orchestrator.chat direct provider HTTP -> POST /reply
       mode=plan    single fast job -> orchestrator.plan: load plans/<plan_id>.md,
                    call architect, save updated plan + plans/index.json on the
                    factory-plans branch (main stays protected), POST /reply
                    (kind=plan). Voice in the PWA speaks the reply.
       mode=project prepare: normalize mode, schedule gate, attach exported plan
                    text (plans/<plan_id>.md) to the command, load/create checkpoint
                    allowed -> architect (needs) -> worker (needs) -> reviewer (needs) -> finalize
                               finalize -> POST /notify -> Web Push to PWA
       denied       -> jobs skip, nothing runs
  -> external/outsourced agent (OpenAI-compatible client)
       GET /v1/models or POST /v1/chat/completions with Bearer AGENT_FALLBACK_KEY
       -> relay/fallback.py tries configured provider keys high -> low
          (missing keys skipped; failover on errors/timeouts/429/empty replies)
       -> OpenAI-shaped JSON or SSE stream (model=agent-fallback; no relay access)
  -> run_task calls router ask(role, session=litellm_session_id)
       -> litellm/config.yaml -> free-tier provider (sticky per session, ordered fallbacks)
  -> overflow (rate limit, SIGTERM, soft deadline, reviewer revise):
       handoff.py -> save checkpoint to wip/chain/<task_id> -> repository_dispatch
       (pipeline_continue), with workflow_dispatch (continuation=true) fallback
       -> new run resumes from the checkpoint, same concurrency group
  -> worker applies JSON edits, commits directly to the default branch (main), pushes
  -> reviewer approves -> next cycle starts via pipeline_continue (continuous loop)
  -> quota exhausted -> paused with backoff -> scheduled_tick resume scan dispatches again
  -> tool_registry.yml (sandbox, no secrets) + review.yml (Reviewer AI gate, trusted base code)
  -> CODEOWNERS + branch protection: human approval -> merge
  -> deploy.yml / supabase_migration.yml: workflow_dispatch + production environment approval
```

## Target repositories

A project or plan command can carry `target_repo`. The relay allows the factory
repo plus `Manueminence/kuzapp` and `nachiopsinternational-star/wewillwewill`
(aliases: `ai-factory`, `kuzapp`, `wewillwewill`; extend with the
`ALLOWED_TARGET_REPOS` relay env). The PWA header has a repository selector.
The workflow still runs in the factory repo, stores `target_repo` in the
checkpoint, and the architect, worker and reviewer jobs check the target repo
out at `target/` using the `TARGET_REPO_TOKEN` Actions secret (Contents write
and Pull requests write on the target repo). Continuation dispatches keep the
same `target_repo`.

## Worker commits and the continuous loop

The Worker replies with a JSON edit object
(`{"summary", "files": [{"path", "content"}], "deletes": [...]}`).
`orchestrator/workspace.py` applies the edits to the workspace root (`target/`
for a target repo, else the factory repo), refuses unsafe paths (absolute, `..`,
`.git`, `.env`), commits each step directly to the default branch (main) and pushes. No separate
agent branch or pull request is created.

After the Reviewer approves, the factory does not stop: it starts the next
cycle of the same task (`cycle_count` + 1, phase back to `plan`, summary kept)
and dispatches `pipeline_continue` with reason `cycle_done`. The Architect then
plans the next useful improvements against the current repo state. In this way
the project keeps working until the provider quota is used up or the chain cap
(`PIPELINE_MAX_CHAIN`, default 500) is hit; set repo variable
`PIPELINE_AUTO_CONTINUE=false` to stop after one cycle.

When every provider reports rate limit or quota, the task is paused
(`status=paused`, `paused_until` = now + 30/60/120/240/360 min backoff,
`quota_failures` resets on the next successful call) instead of spinning.
`scheduled_tick.yml` runs `python -m orchestrator.resume scan` on every tick:
it finds paused checkpoints on `wip/chain/*` whose pause ended, sets them back
to `handed_off` and dispatches `pipeline_continue`. A chain-cap pause also uses
the same resume window.

## Schedule enforcement

`schedule.yml` is the only timetable. `orchestrator.schedule` reads it; all
workflows call the CLI. Precedence: quiet blocks > windows > post-send reply grace.

| IST (Asia/Kolkata)        | Days      | Kind            | Allowed actions          |
|---------------------------|-----------|-----------------|--------------------------|
| 22:00-06:30               | all       | quiet `night`   | none                     |
| 10:00-14:30               | Mon-Fri   | quiet `school`  | none                     |
| 16:00-17:30               | Mon-Fri   | quiet `hobby`   | none                     |
| 07:00-10:00               | Mon-Fri   | `check` window  | check, reply             |
| 15:00-15:40               | all       | `execute` window| check, reply, task, codespace |
| 09:00-21:00               | Sat, Sun  | `poll` window   | check, reply (cron every 8 min) |
| +20 min after a send      | any       | reply grace     | reply (never in quiet block) |

Commands map to actions in `classify_command()`: `TASK:` -> task,
`APPROVE` / `REVISE` -> reply, anything else -> check.

## Plan chat, export, subagents, voice

Plan chat (`mode=plan`) uses one fast job like chat (standard library, direct
provider HTTP, 25 s timeout, 900 token cap). The Plan id is the chat
`thread_id` (for example `plan-abc123`). Each turn:

1. Load `plans/<plan_id>.md` from `factory-plans` (contents API).
2. Ask the Architect with the current plan and recent conversation; the model
   replies in plain text and returns the full plan between
   `<!-- PLAN:START -->` / `<!-- PLAN:END -->` markers.
3. Save the updated doc (revision, goal, plan, trimmed conversation) and upsert
   `plans/index.json` on branch `factory-plans` (created from main head when
   missing). The workflow token never writes to protected `main`.
4. POST `/reply` with `kind=plan`, `plan_id`, `plan_rev`, `goal`.

Projects also accept file uploads from the PWA (`POST /project/upload` on
the relay). Text files are saved on `factory-plans` at `uploads/<upload_key>/`,
the upload key travels with the project command, the prepare job appends
excerpts to the task command, and the architect and worker prompts get the
uploaded reference text. The project worker now commits its code changes directly to the default branch
(main).

Plans accept file uploads from the PWA (`POST /plan/upload` on the relay):
text files (max 5 files, 1 MB each) are saved on `factory-plans` at
`plans/<plan_id>/uploads/<name>` and listed in `plans/index.json`. Uploaded
excerpts are added to every plan-chat prompt and appended to an exported
task's command by the prepare job.

Each saved plan revision also updates linked project tasks: idle or paused
checkpoints with `plan_id` (or "plan <id>" in the command) are reset to the
`plan` phase and dispatched, and a running task checks the plan revision at each
step (`plan_rev`) and hands off to re-plan when the plan changes. The new plan
text is added to the checkpoint summary and command.

`GET /status` reads `plans/index.json` from `factory-plans` in parallel with runs/branches, so the
PWA can list saved plans and their uploaded files. The PWA Plan tab can be used at the start of a new
project, or mid-project while a task runs; talking more updates the same plan.
"Start coding" queues a project task:
`TASK: Start coding plan <plan_id> (rev <n>): <goal>` with `plan_id` in the
dispatch payload. The prepare job fetches `plans/<plan_id>.md` from `factory-plans` and appends the
plan text to the checkpoint command (up to 8000 chars). Re-exporting after more
plan chat makes a new command (new `rev`), so a new task starts.

Subagents: the Architect returns optional
`subagents: [{name, task, steps: [...]}]`. The orchestrator stores them in the
checkpoint (`subagents`: name, task, total, done, status), queues their steps as
`[subagent:<name>] <step>`, runs those steps with a worker prompt scoped to the
subagent's name and task, and logs `agent` in `step_log`. Subagent completion
posts a milestone notification.

Milestones: `orchestrator/notify.py` posts to relay `/notify` (kind=pipeline)
on plan ready, subagent done, task paused (handoff) and blocked; finalize posts
the done/blocked notice. `/notify` stores the brief even if Web Push is not
configured.

Voice (PWA, no keys, free browser APIs): the Plan tab has Talk
(Web Speech Recognition, `en-IN`), Live talk (auto-send when you stop
speaking, speak the reply, then listen again), and Voice replies (Web Speech
Synthesis; speaks plan replies and new major briefs). Browsers without speech
support show a note and keep text chat working.

## External agent fallback API (`/v1`)

The relay exposes an OpenAI-compatible endpoint for external/outsourced
agents, gated by a dedicated `AGENT_FALLBACK_KEY` that never authorizes
PWA/relay routes:

- `GET /v1/models` (and `GET /v1/models/agent-fallback`) -> lists only `agent-fallback`
- `POST /v1/chat/completions` -> JSON or SSE (`stream: true`)
- Any other `/v1/*` path -> 404; wrong/missing key -> 401; key unset -> 503

`relay/fallback.py` holds the single ordered chain (`FALLBACK_CHAIN`), highest
quality model first, lowest last, one deployment per pre-existing provider
key. `litellm/config.yaml` has the matching `agent-fallback` group and
fallback list; `scripts/prepare_providers.py` generates the same group per job
from `AGENT_FALLBACK_PRIORITY`. Provider keys for the relay gateway live in
Render server-side env vars only; missing keys are skipped and each failed
attempt falls through to the next provider. Upstream models/keys/errors are
hidden; clients always see `model: agent-fallback`. Timeouts/body limits are
configurable via `FALLBACK_ATTEMPT_TIMEOUT_SECONDS`, `FALLBACK_DEADLINE_SECONDS`
and `FALLBACK_MAX_BODY_BYTES`.

## Provider bootstrap

Each stage job (architect, worker, reviewer) runs `scripts/prepare_providers.py`
before `run_task`. It reads whichever provider keys exist
(`GEMINI_API_KEY`, `GROQ_API_KEY`, `CEREBRAS_API_KEY`, `NVIDIA_NIM_API_KEY`,
`OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `OPENCODE_API_KEY` (OpenCode Zen),
`ZAI_API_KEY` / `ZAI_API_KEY_BACKUP` (Z.ai GLM free `glm-4.5-flash`), `CLOUDFLARE_API_KEY`
(Cloudflare Workers AI; also needs `CLOUDFLARE_ACCOUNT_ID` or
`CLOUDFLARE_API_BASE`), `FREEBUFF_API_KEY` (OpenAI-compatible at
`https://api.freebuff.page/v1`); `OPENCODEINTERPRETER_API_KEY` is CLI-only),
skips missing ones, and writes
`litellm/runtime_config.yaml` (git-ignored) with role groups plus the
`agent-fallback` external-agent group, ordered fallback chains, session-sticky
routing, and `os.environ/<NAME>` references only. `LITELLM_CONFIG` points
`orchestrator/router.py` at that file. The relay `/v1` gateway executes the same
ordered provider chain directly over the server-side keys in Render env.

In the worker job only, `CLI_OAUTH_JSON` is written to
`/tmp/agent-auth/cli_oauth.json` (dir 0700, file 0600). It is never printed,
never added to the checkpoint, and never uploaded as an artifact.

The checkpoint file path stays `checkpoint/checkpoint.json` (artifact
`checkpoint`, WIP branch `wip/chain/<task_id>` at `checkpoints/<task_id>.json`).
`prepare_providers.py` only validates it (hash-checked unchanged). Details and
secret commands: `docs/SECRETS.md`.

## Checkpoint and handoff protocol

Schema: `orchestrator/checkpoint.schema.json`. Saved as the `checkpoint`
artifact (inside a run) and on branch `wip/chain/<task_id>` at
`checkpoints/<task_id>.json` (across runs, after every step).

| Field | Meaning |
|---|---|
| `task_id`, `chain_id` | stable id across all continuation jobs; also the concurrency group key |
| `chain_seq` | continuation count; capped by `PIPELINE_MAX_CHAIN` (default 500) |
| `cycle_count`, `quota_failures`, `paused_until` | continuous loop cycles, quota pause backoff, resume time |
| `target_branch` | worker branch used for commits (default branch) |
| `phase` | `plan` -> `execute` -> `review` -> `done` or `blocked` |
| `status` | `running`, `handed_off`, `done`, `blocked` |
| `completed_steps` / `remaining_steps` | Worker queue; remaining is popped after each saved step |
| `files_touched` | from `git status --porcelain` after each step |
| `test_status` | `{ran, passed, exit_code, output_tail}` from `PIPELINE_TEST_CMD` |
| `litellm_session_id` | sticky session id sent on every role call for this task |
| `last_failure` | `{phase, type, message, model_id?, at}` or null |
| `summary` / `notes` | rolling compacted summary + raw notes since last compaction |
| `compaction_count`, `step_log` | compaction count and per-step model record |

Graceful stop: `run_task.py` wraps work in `GracefulStop(soft_limit_minutes*60)`.
SIGTERM/SIGINT/SIGHUP set a flag; `guard.check()` at every safe point raises
`HandoffRequired`. A 429/quota error (after LiteLLM retries and fallbacks) or
provider timeout after backoff (2s, 5s, 10s) also raises `HandoffRequired`.
The handler saves the checkpoint, pushes it to the WIP branch, and dispatches
`pipeline_continue` with the exact reference:

```json
{"task_id":"t-...","chain_id":"t-...","seq":2,"phase":"execute","reason":"rate_limit_or_quota",
 "checkpoint_ref":{"branch":"wip/chain/t-...","path":"checkpoints/t-....json","artifact":"checkpoint","commit":"<sha>"},
 "litellm_session_id":"sid-...","dispatched_at":"...","dispatched_by_run":"123"}
```

Job soft limit is 235 minutes with `timeout-minutes: 270` as the hard guard,
inside GitHub's 6-hour job limit. Non-recoverable errors set `blocked` and stop
(never crash-loop).

Rolling compaction: `orchestrator/compact.py` runs when `summary + notes`
exceed 6000 chars (after a step) and once between stages. It calls the
`architect` role with session `<task session>-summary`; if the LLM is down or
limited it falls back to a deterministic mechanical merge. Notes are cleared
after each compaction.

## Render cold start rule

No scheduler, workflow, or script pings `/health` on a timer. The only wake is
the PWA opening, or a command handler calling `/notify` (which wakes the relay
only when there is a real message). Do not add external uptime monitors.

## LiteLLM role routing

- `architect` (plan): Gemini 2.5 Flash -> Groq Llama 3.3 70B -> OpenRouter DeepSeek -> worker.
- `worker` (code): Mistral Codestral -> Groq Qwen3 32B -> OpenRouter Qwen3 Coder -> architect.
- `reviewer` (gate): OpenRouter DeepSeek R1 -> Groq GPT-OSS 120B -> Gemini 2.5 Flash -> architect.
  Fallback groups (`architect-fb1`, `worker-fb1`, ...) make the provider order explicit.
- Proxy mode: set `LITELLM_PROXY_URL` to send `x-litellm-session-id` instead of SDK metadata.
- Sticky sessions: `routing_strategy: usage-based-routing-v2`,
  `optional_pre_call_checks: ["session_affinity"]`, `deployment_affinity_ttl_seconds: 3600`,
  `session_affinity_repin_on_failover: true`. Pass `metadata.session_id`
  (SDK) or `x-litellm-session-id` (proxy).
- Speed guards: per-deployment `rpm`/`tpm`, `default_max_parallel_requests: 2`,
  `num_retries: 1`, `timeout: 45`, `allowed_fails: 1`, `cooldown_time: 30`,
  relaxed `retry_policy`, per-role `max_tokens` in `orchestrator/router.py`.
  Chat skips the router and calls provider HTTP directly with a 20 s timeout.
- Fallbacks: `architect <-> worker`, `reviewer -> architect`, plus context-window fallbacks.
- Z.ai GLM: `openai/glm-4.5-flash` at `https://api.z.ai/api/paas/v4` on every
  role as the second-to-last fallback, with `extra_body.thinking.type: disabled`
  so the role token budgets are not spent on reasoning.
- Cloudflare Workers AI: `cloudflare/@cf/zai-org/glm-4.7-flash` on every role
  as the last fallback; uses `CLOUDFLARE_API_KEY` plus `CLOUDFLARE_ACCOUNT_ID`
  (or `CLOUDFLARE_API_BASE`) to reach `/client/v4/accounts/<id>/ai/v1`.
- Keys: `os.environ/<NAME>` only. Missing key = deployment skipped.
- Model IDs are editable in one file if a provider renames one.
