# Agents

- **Architect** - plans the task and writes the spec.
- **Worker** - executes the plan and writes code.
- **Reviewer** - verifies the work and tests.
- **Chat** - single fast answer, no chaining.

Each task runs through Architect -> Worker -> Reviewer, then Finalize.
Progress is logged to `PROGRESS.md`.
