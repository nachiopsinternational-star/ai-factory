# Project

This repository is the cost-zero autonomous software factory.

## Goals
- Run software tasks day and night until quotas are exhausted.
- Save progress so work resumes the next day.
- Notify on improvements.
- Accept new feature requests from the user.

## Structure
- `orchestrator/` - pipeline stages and checkpointing (`chat.py` quick chat, `plan.py` plan chat, `run_task.py` stages with subagents).
- `relay/` - command relay for the PWA (modes: project, chat, plan).
- `pwa/` - web app (Projects, Chat and Plan tabs; voice talk and voice replies).
- `litellm/` - model routing config.
- `plans/` - saved plan markdown files + `plans/index.json`.
- `scripts/` - helpers (providers, smoke tests, progress logging).

## State files
- `PROJECT.md` - this file.
- `AGENTS.md` - agents and their roles.
- `PROGRESS.md` - task history and status.
- `plans/<plan_id>.md` - plan chat output; export it to start coding.
