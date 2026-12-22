# Agents

- **Architect** - plans the task, writes the spec, and assigns **subagents** with
  specific tasks when the work splits into clear areas (for example frontend,
  backend, tests, docs). In Plan chat the Architect plans a project with the
  user turn by turn and saves the plan to `plans/<plan_id>.md`.
- **Worker** - executes the plan steps. Steps assigned to a subagent run under
  that subagent's name and task; progress is saved per subagent.
- **Reviewer** - verifies the work and tests.
- **Chat** - single fast answer, no chaining.

Plan chat (`mode=plan`) is the talk/plan step. It works at the start of a new
project and in the middle of a running project. The user keeps talking; each
turn updates the saved plan. "Start coding" exports the saved plan into a
project task (`mode=project`) with the plan text attached. The PWA Plan tab
supports voice: speech-to-text for talking and text-to-speech for replies and
major achievements.

Each project task runs through Architect -> Worker (with subagents) -> Reviewer,
then Finalize. Progress is logged to `PROGRESS.md`, and milestone notifications
(plan ready, subagent done, task paused/blocked/done) go to the relay for the
PWA and Web Push.
