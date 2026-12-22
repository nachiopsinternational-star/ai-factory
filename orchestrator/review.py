"""Reviewer AI gate for pull requests.

Runs only from the trusted base branch (workflow trigger: pull_request_target).
It never checks out or executes PR code. It reads the PR file list and patches
through the GitHub API, asks the 'reviewer' role for a verdict, comments on the
PR, and sets labels.

Fail-closed: exit 1 when the verdict is reject, OR when the AI reviewer is
unavailable or returns an unreadable answer. Exit 0 only on an explicit approve.
Protected paths always get the 'needs-human-approval' label; the actual merge
block comes from branch protection + CODEOWNERS.
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
import urllib.error
import urllib.request

from orchestrator import router as llm_router

API = "https://api.github.com"
PROTECTED = [
    ".github/**",
    "relay/**",
    "pwa/**",
    "litellm/**",
    "control/**",
    "orchestrator/**",
    "supabase/**",
    "schedule.yml",
]
MAX_PATCH_CHARS = 1800
MAX_TOTAL_CHARS = 22000

SYSTEM_PROMPT = """You are the Reviewer role in an autonomous software factory on a public GitHub repo.
The factory runs on free tiers: GitHub Actions, GitHub Codespaces, Render, Supabase.
Review the pull request diff and reply with ONE JSON object and nothing else:
{"verdict": "approve" | "reject", "risk": "low" | "medium" | "high", "summary": "one or two sentences", "reasons": ["short reason", ...]}

Reject when the change does any of these:
- adds, prints, logs, or commits a secret, token, API key, private key, or deploy hook URL
- weakens authentication, relay bearer auth, CORS origin limits, schedule gates, or quiet blocks
- auto-merges, pushes directly to main, disables branch protection, or runs untrusted PR code with secrets
- changes workflows, Render config, or Supabase schema without clear need (these need human approval)
- adds destructive SQL, drops tables, or disables row level security
- adds a tool that requests secrets, network access, or shell execution without a clear need
- is unrelated to the stated PR intent or adds hidden behavior (obfuscation, encoded payloads)

Approve only when the change is small, readable, safe, and matches its intent.
"""


def _api(method: str, path: str, body=None, allow_fail: bool = False):
    token = os.environ["GITHUB_TOKEN"]
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-reviewer",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        if allow_fail:
            return None
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"GitHub API {method} {path} failed: {exc.code} {detail}") from None


def list_pr_files(repo: str, number: int) -> list[dict]:
    files: list[dict] = []
    for page in range(1, 4):
        batch = _api("GET", f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}") or []
        files.extend(batch)
        if len(batch) < 100:
            break
    return files


def is_protected(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in PROTECTED)


def build_prompt(pr: dict, files: list[dict], protected: list[str]) -> str:
    lines = [
        f"PR: {pr['title']}",
        f"Author: {pr['author']}",
        f"Body: {(pr['body'] or '(empty)')[:1500]}",
        f"Protected files in this PR (human approval required): {', '.join(protected) if protected else 'none'}",
        "",
        "Changed files:",
    ]
    budget = MAX_TOTAL_CHARS
    for f in files:
        header = f"- {f['filename']} ({f['status']}, +{f.get('additions', 0)} -{f.get('deletions', 0)})"
        lines.append(header)
        patch = f.get("patch") or "(no patch: binary, rename, or too large)"
        if len(patch) > MAX_PATCH_CHARS:
            patch = patch[:MAX_PATCH_CHARS] + "\n... (truncated)"
        if budget - len(patch) <= 0:
            lines.append("  (diff budget reached; remaining files omitted)")
            break
        budget -= len(patch)
        lines.append(patch)
    return "\n".join(lines)


def parse_verdict(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if data.get("verdict") not in ("approve", "reject"):
        return None
    return data


def _set_labels(repo: str, number: int, labels: list[str]) -> None:
    _api("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": labels}, allow_fail=True)


def _comment(repo: str, number: int, body: str) -> None:
    _api("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body}, allow_fail=True)


def _summary(text: str) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main() -> int:
    missing = [n for n in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "PR_NUMBER") if not os.environ.get(n)]
    if missing:
        print(f"reviewer gate needs env vars: {', '.join(missing)} (run it from the review.yml workflow)", file=sys.stderr)
        return 1
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    pr = {
        "title": os.environ.get("PR_TITLE", ""),
        "author": os.environ.get("PR_AUTHOR", ""),
        "body": os.environ.get("PR_BODY", ""),
    }
    sha = os.environ.get("PR_SHA", "head")

    files = list_pr_files(repo, number)
    changed = [f["filename"] for f in files]
    protected = [p for p in changed if is_protected(p)]

    verdict = None
    error = None
    try:
        prompt = build_prompt(pr, files, protected)
        result = llm_router.ask_sync(
            role="reviewer",
            prompt=prompt,
            session_id=f"pr-{number}-{sha[:12]}",
            system=SYSTEM_PROMPT,
            temperature=0.0,
        )
        verdict = parse_verdict(result["content"])
        if verdict is None:
            error = "reviewer answer was not valid JSON with an approve/reject verdict"
        else:
            verdict["model_id"] = result.get("model_id")
    except Exception as exc:  # noqa: BLE001 - fail closed with a readable reason
        error = str(exc)[:400]

    labels: list[str] = []
    if protected:
        labels.append("needs-human-approval")

    if verdict is None:
        labels.append("reviewer-unavailable")
        body = (
            "### Reviewer gate: NOT PASSED (reviewer unavailable)\n\n"
            f"Reason: `{error}`\n\n"
            "The AI reviewer could not give a verdict. This check fails closed. "
            "Re-run the job after the provider limit clears, or review manually."
        )
        _comment(repo, number, body)
        _set_labels(repo, number, labels)
        _summary(body)
        print(body)
        return 1

    approved = verdict["verdict"] == "approve"
    labels.append("reviewer-approved" if approved else "reviewer-rejected")
    reasons = verdict.get("reasons") or []
    reason_lines = "\n".join(f"- {r}" for r in reasons) or "- (none given)"
    if approved:
        gate_line = "PASSED (AI). " + (
            "Human approval is still required: protected files were changed." if protected else ""
        )
    else:
        gate_line = "FAILED (AI rejected this PR)."
    body = (
        f"### Reviewer gate: {gate_line}\n\n"
        f"- Risk: **{verdict.get('risk', '?')}**\n"
        f"- Model deployment: `{verdict.get('model_id')}`\n"
        f"- Summary: {verdict.get('summary', '')}\n\n"
        f"Reasons:\n{reason_lines}\n"
    )
    if protected:
        body += "\nProtected files changed (human approval required):\n" + "\n".join(f"- `{p}`" for p in protected) + "\n"
    body += "\nAI review is one signal. It does not replace human review or branch protection."
    _comment(repo, number, body)
    _set_labels(repo, number, labels)
    _summary(body)
    print(body)
    return 0 if approved else 1


if __name__ == "__main__":
    raise SystemExit(main())
