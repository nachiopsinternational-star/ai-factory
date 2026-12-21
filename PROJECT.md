# Project

This repository is the cost-zero autonomous software factory.

## Goals
- Run software tasks day and night until quotas are exhausted.
- Save progress so work resumes the next day.
- Notify on improvements.
- Accept new feature requests from the user.

## Structure
- `orchestrator/` - pipeline stages and checkpointing.
- `relay/` - command relay for the PWA.
- `pwa/` - web app (Projects and Chat tabs).
- `litellm/` - model routing config.
- `scripts/` - helpers (providers, smoke tests, progress logging).

## State files
- `PROJECT.md` - this file.
- `AGENTS.md` - agents and their roles.
- `PROGRESS.md` - task history and status.
