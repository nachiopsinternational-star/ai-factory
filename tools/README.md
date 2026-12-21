# Tools registry

Agents never add tools directly to `main`. A new tool arrives as a pull request.

## Proposal flow

1. An agent (or human) copies `tools/template/` to `tools/<name>/`.
2. Edit `tool.yaml`, `tool.py`, and `test_tool.py`. Keep `status: proposed`.
3. Add an entry to `tools/registry.json`:
   `{"name": "<name>", "status": "proposed", "path": "tools/<name>"}`.
4. Open a PR. CI runs:
   - `Tool Registry Check` (`pull_request`, no secrets, read-only token):
     `python tools/validate.py --run-tests`.
   - `Reviewer Gate` (`pull_request_target`, trusted base code): the reviewer
     role checks the diff and comments approve/reject.
5. CODEOWNERS requires the owner's review. The PR is never auto-merged.
6. After merge, a separate small PR changes `status` to `registered` in both
   `tool.yaml` and `registry.json`.

## Rules

- Tools are pure functions or repo-local file work. Allowed permissions:
  `fs:read:repo`, `fs:write:workspace`.
- `secrets` must be `[]`. Tools never receive repository secrets.
- `network: true` needs a written `justification`.
- Blocked by the validator: `os.system`, `subprocess`, `eval`, `exec`,
  `__import__`, raw sockets, `ctypes`, file deletion, cloud metadata address,
  and any secret name or token prefix.
- The validator is a guardrail, not a sandbox. The real boundary is that tool
  tests run in a workflow with no secrets and a read-only token.
