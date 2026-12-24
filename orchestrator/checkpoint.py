"""Checkpoint model: create, validate, save, load. Standard library only.

The JSON shape is defined in orchestrator/checkpoint.schema.json. Validation is
implemented here without external dependencies so checkpoints can be checked
inside any job.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,59}$")
PHASES = ("plan", "execute", "review", "done", "blocked")
STATUSES = ("running", "handed_off", "done", "blocked", "paused")
MAX_SUMMARY_CHARS = 8000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_session_id() -> str:
    return f"sid-{uuid.uuid4().hex}"


@dataclass
class Checkpoint:
    task_id: str
    command: str = ""
    target_repo: str = ""
    schema_version: int = SCHEMA_VERSION
    chain_id: str = ""
    chain_seq: int = 0
    cycle_count: int = 0
    review_revises: int = 0
    quota_failures: int = 0
    paused_until: str = ""
    target_branch: str = ""
    pr_url: str = ""
    plan_id: str = ""
    plan_rev: int = 0
    uploads_key: str = ""
    user_id: str = ""
    phase: str = "plan"
    status: str = "running"
    completed_steps: list[str] = field(default_factory=list)
    remaining_steps: list[str] = field(default_factory=list)
    subagents: list[dict] = field(default_factory=list)
    step_details: list[dict] = field(default_factory=list)
    files_touched: list[str] = field(default_factory=list)
    test_status: dict = field(
        default_factory=lambda: {"ran": False, "passed": None, "exit_code": None, "output_tail": ""}
    )
    litellm_session_id: str = ""
    last_failure: dict | None = None
    summary: str = ""
    notes: list[str] = field(default_factory=list)
    compaction_count: int = 0
    step_log: list[dict] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not TASK_ID_RE.match(self.task_id or ""):
            raise ValueError(f"invalid task_id: {self.task_id!r}")
        if not self.chain_id:
            self.chain_id = self.task_id
        if not self.litellm_session_id:
            self.litellm_session_id = new_session_id()
        stamp = now_iso()
        if not self.created_at:
            self.created_at = stamp
        if not self.updated_at:
            self.updated_at = stamp

    def touch(self) -> None:
        self.updated_at = now_iso()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Checkpoint":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def validate_checkpoint(data: dict) -> None:
    """Raise ValueError with all problems found."""
    problems: list[str] = []
    if not isinstance(data, dict):
        raise ValueError("checkpoint must be a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version must be {SCHEMA_VERSION}")
    for key in ("task_id", "chain_id"):
        if not TASK_ID_RE.match(str(data.get(key, ""))):
            problems.append(f"{key} is missing or has an invalid format")
    if not isinstance(data.get("chain_seq"), int) or data.get("chain_seq", -1) < 0:
        problems.append("chain_seq must be a non-negative integer")
    for key in ("cycle_count", "review_revises", "quota_failures", "plan_rev"):
        if key in data and (not isinstance(data.get(key), int) or data.get(key, -1) < 0):
            problems.append(f"{key} must be a non-negative integer")
    if data.get("phase") not in PHASES:
        problems.append(f"phase must be one of {PHASES}")
    if data.get("status") not in STATUSES:
        problems.append(f"status must be one of {STATUSES}")
    for key in ("completed_steps", "remaining_steps", "files_touched", "notes"):
        value = data.get(key)
        if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
            problems.append(f"{key} must be a list of strings")
    ts = data.get("test_status")
    if not isinstance(ts, dict) or not {"ran", "passed", "exit_code", "output_tail"} <= set(ts):
        problems.append("test_status must have ran, passed, exit_code, output_tail")
    if len(str(data.get("litellm_session_id", ""))) < 8:
        problems.append("litellm_session_id must be at least 8 characters")
    lf = data.get("last_failure")
    if lf is not None and (not isinstance(lf, dict) or not {"phase", "type", "message", "at"} <= set(lf)):
        problems.append("last_failure must be null or have phase, type, message, at")
    if not isinstance(data.get("summary"), str) or len(data.get("summary", "")) > MAX_SUMMARY_CHARS:
        problems.append(f"summary must be a string of at most {MAX_SUMMARY_CHARS} characters")
    if not isinstance(data.get("compaction_count"), int) or data.get("compaction_count", -1) < 0:
        problems.append("compaction_count must be a non-negative integer")
    if not isinstance(data.get("step_log"), list):
        problems.append("step_log must be a list")
    subagents = data.get("subagents", [])
    if not isinstance(subagents, list) or any(not isinstance(s, dict) for s in subagents):
        problems.append("subagents must be a list of objects")
    step_details = data.get("step_details", [])
    if not isinstance(step_details, list) or any(not isinstance(s, dict) for s in step_details):
        problems.append("step_details must be a list of objects")
    for key in ("command", "target_repo", "paused_until", "target_branch", "pr_url", "plan_id", "uploads_key", "created_at", "updated_at"):
        value = data.get(key, "" if key == "target_repo" else None)
        if not isinstance(value, str):
            problems.append(f"{key} must be a string")
    target_repo = str(data.get("target_repo") or "")
    if target_repo and not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", target_repo):
        problems.append("target_repo must be owner/repo or empty")
    if problems:
        raise ValueError("; ".join(problems))


def save_checkpoint(cp: Checkpoint, path: str | os.PathLike) -> None:
    cp.touch()
    data = cp.to_dict()
    validate_checkpoint(data)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def load_checkpoint(path: str | os.PathLike) -> Checkpoint:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    validate_checkpoint(data)
    return Checkpoint.from_dict(data)
