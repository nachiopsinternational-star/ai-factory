"""Rolling summary compaction between jobs/stages.

When summary + notes exceed SUMMARY_CHAR_LIMIT, the Architect role rewrites
them into one short rolling summary. If the LLM is unavailable or rate
limited, a deterministic mechanical merge is used instead, so the pipeline
never blocks on compaction.

Session id for compaction is "<task session>-summary", which keeps its own
sticky pin and does not disturb the task session.
"""
from __future__ import annotations

from orchestrator import router as llm_router
from orchestrator.checkpoint import Checkpoint, MAX_SUMMARY_CHARS

SUMMARY_CHAR_LIMIT = 6000
TARGET_SUMMARY_CHARS = 1800

COMPACT_SYSTEM = """You compact working notes for an autonomous software task.
Rewrite the prior summary and the new notes into ONE rolling summary. Keep every fact the next worker needs:
the task goal, decisions made, files changed, test results, open problems, and the next step.
Drop chatter, repeated text, and long code. Use short plain sentences.
Output only the summary text. Maximum 1800 characters."""


def context_chars(cp: Checkpoint) -> int:
    return len(cp.summary) + sum(len(n) for n in cp.notes)


def should_compact(cp: Checkpoint, limit: int = SUMMARY_CHAR_LIMIT) -> bool:
    return context_chars(cp) > limit


def mechanical_compact(prior: str, notes: list[str], limit: int = TARGET_SUMMARY_CHARS) -> str:
    """No-LLM fallback: keep the head of the old summary and the newest notes."""
    parts: list[str] = []
    if prior.strip():
        head = prior.strip()[: limit // 3]
        parts.append("Earlier summary: " + head)
    joined = "\n".join(n.strip() for n in notes if n.strip())
    room = max(0, limit - sum(len(p) for p in parts) - 40)
    if joined:
        tail = joined[-room:] if len(joined) > room else joined
        parts.append("Recent notes: " + tail)
    return "\n\n".join(parts)[:limit]


def compact_checkpoint(cp: Checkpoint, force: bool = False, limit: int = SUMMARY_CHAR_LIMIT) -> str:
    """Compact cp.summary + cp.notes in place. Returns the method used: 'none' | 'llm' | 'mechanical'."""
    if not force and not should_compact(cp, limit):
        return "none"
    if not cp.summary.strip() and not cp.notes:
        return "none"

    prompt = (
        f"Task: {cp.command}\n\n"
        f"Prior summary:\n{cp.summary or '(none)'}\n\n"
        "New notes:\n" + "\n---\n".join(cp.notes)[-16000:]
    )
    method = "mechanical"
    new_summary = ""
    try:
        result = llm_router.ask_sync(
            role="architect",
            prompt=prompt,
            session_id=f"{cp.litellm_session_id}-summary",
            system=COMPACT_SYSTEM,
            temperature=0.1,
            max_tokens=900,
        )
        new_summary = (result.get("content") or "").strip()
        if new_summary:
            method = "llm"
    except Exception:  # noqa: BLE001 - compaction must never block the pipeline
        new_summary = ""

    if not new_summary:
        new_summary = mechanical_compact(cp.summary, cp.notes)
        method = "mechanical"

    cp.summary = new_summary[: min(MAX_SUMMARY_CHARS, limit)]
    cp.notes = []
    cp.compaction_count += 1
    return method
