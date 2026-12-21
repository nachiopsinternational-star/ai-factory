"""Schedule gate for the autonomous factory (timezone from schedule.yml).

CLI:
  python -m orchestrator.schedule check --action auto --command "TASK: ..."
  python -m orchestrator.schedule check --action task --at "2026-12-21 15:10"
  python -m orchestrator.schedule explain

Exit codes: 0 = allowed, 3 = denied, 1 = error.
With --github-output the exit code is 0 unless an internal error occurs; the
decision is written as step outputs: allowed, mode, reason, window.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from zoneinfo import ZoneInfo

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
ACTIONS = ("check", "reply", "task", "codespace")
DEFAULT_SCHEDULE = Path(__file__).resolve().parent.parent / "schedule.yml"


def _hm(text: str) -> int:
    hours, minutes = str(text).split(":")
    return int(hours) * 60 + int(minutes)


def _in_block(now: datetime, days: list[str], start: str, end: str) -> bool:
    if DAY_NAMES[now.weekday()] not in days:
        return False
    t = now.hour * 60 + now.minute
    s, e = _hm(start), _hm(end)
    if s == e:
        return False
    if s < e:
        return s <= t < e
    return t >= s or t < e  # crosses midnight


def load_schedule(path: str | os.PathLike | None = None) -> dict:
    p = Path(path) if path else DEFAULT_SCHEDULE
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "windows" not in data:
        raise ValueError(f"{p}: missing 'windows'")
    return data


def _parse_at(value: str | None, tz: ZoneInfo) -> datetime:
    if not value:
        return datetime.now(tz)
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def classify_command(command: str) -> str:
    text = (command or "").strip().upper()
    if text.startswith("TASK:") or text.startswith("TASK "):
        return "task"
    if text.startswith("APPROVE") or text.startswith("REVISE"):
        return "reply"
    return "check"


@dataclass
class Decision:
    allowed: bool
    action: str
    mode: str
    window: str | None
    reason: str
    now: str
    next_open: str | None
    allowed_actions: list[str] = field(default_factory=list)


def _quiet_block(schedule: dict, now: datetime) -> str | None:
    for block in schedule.get("quiet_blocks", []):
        if _in_block(now, block["days"], block["start"], block["end"]):
            return block["name"]
    return None


def _active_window(schedule: dict, now: datetime) -> dict | None:
    for win in schedule.get("windows", []):
        if _in_block(now, win["days"], win["start"], win["end"]):
            return win
    return None


def _reply_grace(schedule: dict, now: datetime, last_sent_at: str | None) -> bool:
    minutes = int(schedule.get("reply", {}).get("post_send_window_minutes", 0))
    if not last_sent_at or minutes <= 0:
        return False
    sent = _parse_at(last_sent_at, now.tzinfo)  # type: ignore[arg-type]
    delta = (now - sent).total_seconds() / 60.0
    return 0 <= delta <= minutes


def _decide(schedule: dict, now: datetime, action: str, last_sent_at: str | None):
    quiet = _quiet_block(schedule, now)
    if quiet:
        return False, "quiet", None, f"quiet block: {quiet}", []

    win = _active_window(schedule, now)
    if win and action in win.get("allows", []):
        return True, win.get("mode", "check"), win["name"], f"inside window: {win['name']}", list(win["allows"])

    if action == "reply" and _reply_grace(schedule, now, last_sent_at):
        return True, "reply_window", None, "inside post-send reply window", ["reply"]

    if win:
        reason = f"action '{action}' not allowed in window '{win['name']}'"
        return False, win.get("mode", "check"), win["name"], reason, list(win.get("allows", []))

    return False, "closed", None, "outside all windows", []


def _next_open(schedule: dict, now: datetime, action: str) -> datetime | None:
    probe = now.replace(second=0, microsecond=0)
    for _ in range(1, 7 * 24 * 60 + 1):
        probe += timedelta(minutes=1)
        allowed, _, _, _, _ = _decide(schedule, probe, action, None)
        if allowed:
            return probe
    return None


def evaluate(
    schedule: dict,
    now: datetime | None = None,
    action: str = "check",
    last_sent_at: str | None = None,
) -> Decision:
    if action not in ACTIONS:
        raise ValueError(f"unknown action '{action}'. Use one of: {', '.join(ACTIONS)}")
    tz = ZoneInfo(schedule.get("timezone", "Asia/Kolkata"))
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    allowed, mode, window, reason, allowed_actions = _decide(schedule, now, action, last_sent_at)
    nxt = None if allowed else _next_open(schedule, now, action)
    return Decision(
        allowed=allowed,
        action=action,
        mode=mode,
        window=window,
        reason=reason,
        now=now.isoformat(timespec="seconds"),
        next_open=nxt.isoformat(timespec="seconds") if nxt else None,
        allowed_actions=allowed_actions,
    )


def explain(schedule: dict) -> str:
    lines = [f"timezone: {schedule.get('timezone', 'Asia/Kolkata')}", "", "quiet blocks (deny everything):"]
    for b in schedule.get("quiet_blocks", []):
        lines.append(f"  - {b['name']:<20} {','.join(b['days']):<28} {b['start']}-{b['end']}")
    lines.append("windows (allow listed actions):")
    for w in schedule.get("windows", []):
        extra = ""
        if "max_minutes" in w:
            extra += f" max={w['max_minutes']}min"
        if "poll_interval_minutes" in w:
            extra += f" poll every {w['poll_interval_minutes']}min"
        lines.append(
            f"  - {w['name']:<24} {','.join(w['days']):<28} {w['start']}-{w['end']} "
            f"mode={w.get('mode', 'check')} allows={','.join(w.get('allows', []))}{extra}"
        )
    minutes = schedule.get("reply", {}).get("post_send_window_minutes", 0)
    lines.append(f"reply grace: {minutes} minutes after a send (never inside a quiet block)")
    return "\n".join(lines)


def _write_github_output(decision: Decision) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(f"allowed={'true' if decision.allowed else 'false'}\n")
        fh.write(f"mode={decision.mode}\n")
        fh.write(f"window={decision.window or ''}\n")
        fh.write(f"reason={decision.reason}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.schedule")
    sub = parser.add_subparsers(dest="cmd", required=True)

    check = sub.add_parser("check", help="decide if an action is allowed now")
    check.add_argument("--action", default="auto", help="check | reply | task | codespace | auto")
    check.add_argument("--command", default="", help="raw command text, used when --action auto")
    check.add_argument("--at", default=None, help="override current time, ISO format in IST (tests)")
    check.add_argument("--last-sent", default=None, help="ISO time of the last send, for reply grace")
    check.add_argument("--schedule", default=None)
    check.add_argument("--github-output", action="store_true", help="write step outputs; deny does not fail")
    check.add_argument("--quiet", action="store_true", help="print one line instead of JSON")

    exp = sub.add_parser("explain", help="print the weekly timetable")
    exp.add_argument("--schedule", default=None)

    args = parser.parse_args(argv)

    try:
        schedule = load_schedule(args.schedule)
        if args.cmd == "explain":
            print(explain(schedule))
            return 0

        action = classify_command(args.command) if args.action == "auto" else args.action
        tz = ZoneInfo(schedule.get("timezone", "Asia/Kolkata"))
        now = _parse_at(args.at, tz)
        decision = evaluate(schedule, now, action, args.last_sent)
        _write_github_output(decision)
        if args.quiet:
            print(f"{'ALLOW' if decision.allowed else 'DENY'} [{action}] {decision.reason}")
        else:
            print(json.dumps(asdict(decision), indent=2))
        if args.github_output:
            return 0
        return 0 if decision.allowed else 3
    except Exception as exc:  # noqa: BLE001 - gate must fail closed with a clear message
        print(f"schedule gate error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
