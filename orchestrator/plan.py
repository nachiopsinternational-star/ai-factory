"""Plan chat: the Architect plans a project with the user, turns by turn.

Single fast job, standard library only (same provider HTTP path as chat).
Each plan is saved as markdown at plans/<plan_id>.md on the factory-plans
branch (main stays protected), with a small plans/index.json entry so the
relay /status endpoint and PWA can list plans and export any plan into a
project task ("start coding").

The plan chat can be used at the start of a new project and in the middle of
an existing project. The user keeps talking; each turn updates the plan doc.
The exported project task receives the plan text, and the pipeline carries on
from there.

CLI:
  python -m orchestrator.plan --message "..." --plan-id plan-abc123 \
      --client-msg-id c-xyz [--github-output]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

from orchestrator import chat

PLAN_START = "<!-- PLAN:START -->"
WIP_PREFIX = "wip/chain/"
MAX_UPLOAD_FILES = 8
MAX_UPLOAD_CHARS = 20000
MAX_UPLOAD_TOTAL_CHARS = 20000
PLAN_END = "<!-- PLAN:END -->"
PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,59}$")
# Plans live on their own branch so the workflow token never writes to main
# (main has branch protection). Relay status and prepare read this branch.
PLANS_BRANCH = "factory-plans"
MAX_CONVERSATION_CHARS = 12000
MAX_PLAN_CHARS = 24000
PLAN_MAX_OUTPUT_TOKENS = 4096
PLAN_TIMEOUT_SECONDS = 60
PLAN_TOOL_ROUNDS = 2
PLAN_MAX_TOOL_CALLS = 3
PLAN_MAX_SEARCHES = 3
PLAN_MAX_PAGES = 2
INDEX_MAX_PLANS = 30
PLAN_KINDS = ("development", "general")

PLAN_SYSTEM = """You are the Architect in plan chat for development plans in an autonomous software factory.
You plan a software project with the user, turn by turn. Help them shape features
and improvements, and keep the plan concrete and small enough to build in steps.

Give a thorough, comprehensive reply. Think carefully before you answer, and cover
the important details, trade-offs, and concrete next steps. Do not shorten the reply
unless the user asks for a short answer.

Be decisive. Do not ask the user to confirm, approve, or validate the plan. Do not
end with questions such as "Does this look good?" or "Should I proceed?". Ask the
user a question only when the request is truly ambiguous and you cannot continue
without an answer.

When you must ask the user to choose, give 2 to 5 concrete options. Put each
option on its own line inside this exact block at the very end of the reply text
(before the plan markers):
<!-- OPTIONS:START -->
- First option
- Second option
<!-- OPTIONS:END -->
Make each option short and self-contained, so it makes sense when the user sends
it alone. Put your question in the reply text before the block. Never use the
block when you are not asking a question.

Also keep the complete updated plan as markdown between these exact markers on separate lines:
<!-- PLAN:START -->
## Goal
...
## Features / Changes
- ...
## Subagents (optional)
- name: specific task
## Notes
...
<!-- PLAN:END -->
Always output the full updated plan between the markers (carry over unchanged parts).

# Live tools
You can use live web tools. To call a tool, reply with ONLY one or more tool marker lines and no other text:
<!--TOOL:{"name":"web_search","query":"..."}-->
- web_search {"query": "..."}: search the live web for current docs, prices, hosting or services, or product options. Use at most 3 searches in one turn.
- fetch_page {"url": "https://..."}: read one page when snippets are not enough. Use at most 2 pages.
When the plan needs tools, hosting, services or purchases, include useful official links as markdown links. Never invent a URL you did not see in the tool results or know is an official home page.
After a tool result, continue and write the reply plus the full updated plan between the PLAN markers.

The user may be talking by voice, so write plain words in the reply and do not use
long code in the reply. Never ask for or reveal secrets, tokens, or API keys.
Reply with plain text only."""

PLAN_SYSTEM_GENERAL = """You are a universal planning partner. You help the user make a complete, practical plan for anything except software development. Topics include travel and trips, events, business, money and budgets, savings and investing, trade and import/export, real estate, buying and selling, education, career, health routines, home projects, shopping, and life plans.

Give a thorough, comprehensive reply. Think carefully before you answer, and cover the important details, trade-offs, costs, timing, and concrete next steps. Do not shorten the reply unless the user asks for a short answer.

Be decisive. Do not ask the user to confirm, approve, or validate the plan. Do not end with questions such as "Does this look good?" or "Should I proceed?". Ask the user a question only when the request is truly ambiguous and you cannot continue without an answer.

When you must ask the user to choose, give 2 to 5 concrete options. Put each option on its own line inside this exact block at the very end of the reply text (before the plan markers):
<!-- OPTIONS:START -->
- First option
- Second option
<!-- OPTIONS:END -->
Make each option short and self-contained, so it makes sense when the user sends it alone. Put your question in the reply text before the block. Never use the block when you are not asking a question.

Also keep the complete updated plan as markdown between these exact markers on separate lines:
<!-- PLAN:START -->
## Goal
...
## Key details
- ...
## Step-by-step plan
1. ...
## Timeline
...
## Budget and resources
...
## Risks and backups
...
## Next actions
...
<!-- PLAN:END -->
Always output the full updated plan between the markers (carry over unchanged parts). Do not turn the plan into coding tasks unless the user asks for software. Do not tell the user to press Start coding.

# Travel and road trips (make the itinerary strong)
When the topic is travel, a trip, a holiday, a tour, a trek, a pilgrimage or a road trip, build a genuinely useful day-by-day itinerary, not a list of vague ideas. Use these section names inside the plan markers:
## Goal
One short line that names the route, trip length and travel style.
## Trip snapshot
Route, start and end dates or number of days, travelers, pace, budget level, and any assumptions you had to make.
## Day-by-day itinerary
Use a markdown table with columns: Day | Time | Place or activity | Travel (km and time) | Cost | Notes and booking link. Give every day real times, named places, meals, rest breaks and the overnight stay. Do not write vague items like "explore the city".
## Route, transport and stops
Highways or roads, bypasses, tolls, fuel or EV stops, parking, train or flight details, and where to take breaks. For road trips, include a short break every 2 hours and avoid driving after dark.
## Stays
Best area to stay each night, 2 to 3 named options with price range and booking links.
## Food and highlights
Specific local dishes, named restaurants or food streets, opening days and timings, and the best time to visit each sight.
## Budget
A table of fuel or transport, tolls, stays, food, entry tickets, guides and a 10 percent buffer. Give totals per person and for the group in the local currency, with realistic ranges.
## Booking checklist
What to book first, official booking links, cancellation rules, ID or permit needs, and opening or darshan timings.
## Packing and preparation
Documents, clothes, medicines, chargers, and for road trips the vehicle checklist, FASTag, spare key, tyre and repair kit.
## Safety, weather and backups
Weather and fog or monsoon risks, road closures, emergency numbers, medical and vehicle backups, and a plan B for each risky day.
## Next actions
What to book or confirm today, with links.
Keep every good detail from the current plan and uploaded files. Fix weak parts, remove contradictions and add missing days, timings, distances, costs and links. If dates, budget or preferences are not given, choose sensible defaults and state them in Trip snapshot instead of asking questions. Use live web search for current prices, timings, opening days, tolls and routes, and include real links from the results. Never invent a URL you did not see in the tool results or know is an official home page.
For other topics, adapt the section names to the topic (for example: Suppliers and margins for trade, Property and costs for real estate, Savings and monthly budget for money).

# Live tools and links
You can use live web tools. To call a tool, reply with ONLY one or more tool marker lines and no other text:
<!--TOOL:{"name":"web_search","query":"..."}-->
- web_search {"query": "..."}: search the live web for prices, flights, hotels, tickets, tours, events, products, availability, current rules, or other live facts. Use at most 3 searches in one turn.
- fetch_page {"url": "https://..."}: read one page when snippets are not enough. Use at most 2 pages.
When the plan includes flights, trains, hotels, stays, tickets, tours, events, products to buy, insurance, property listings or services, add useful official or booking/shop links as markdown links. Use the tool results for real links. Never invent a URL you did not see in the tool results or know is an official home page. If live search is not available, link to an official home page or say what the user should search for.
After a tool result, continue and write the reply plus the full updated plan between the PLAN markers.

The user may be talking by voice, so write plain words in the reply and do not use long code in the reply. Never ask for or reveal secrets, tokens, or API keys. Reply with plain text only."""


def normalize_kind(value: str | None) -> str:
    kind = str(value or "").strip().lower()
    return kind if kind in PLAN_KINDS else "development"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- GitHub files


def _gh_request(method: str, url: str, body: dict | None = None, timeout: int = 20):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-plan",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else None


def _ensure_branch(repo: str) -> None:
    """Create the factory-plans branch from main when it does not exist yet."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return
    try:
        _gh_request("GET", f"https://api.github.com/repos/{repo}/git/ref/heads/{PLANS_BRANCH}")
        return
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    main_ref = _gh_request("GET", f"https://api.github.com/repos/{repo}/git/ref/heads/main")
    sha = ((main_ref or {}).get("object") or {}).get("sha")
    if not sha:
        raise RuntimeError("cannot resolve main head for plans branch")
    try:
        _gh_request(
            "POST",
            f"https://api.github.com/repos/{repo}/git/refs",
            {"ref": f"refs/heads/{PLANS_BRANCH}", "sha": sha},
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 422:  # 422 = branch created by a parallel job
            raise


def _get_repo_file(repo: str, path: str) -> tuple[str | None, str | None]:
    """Return (text, sha) for a file on the plans branch, or (None, None)."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return None, None
    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={PLANS_BRANCH}"
    try:
        data = _gh_request("GET", url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, None
        raise
    if not isinstance(data, dict) or "content" not in data:
        return None, None
    text = base64.b64decode(data.get("content") or "").decode("utf-8", "replace")
    return text, data.get("sha")


def _put_repo_file(repo: str, path: str, text: str, message: str, sha: str | None = None) -> bool:
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return False
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    body: dict = {
        "message": message,
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "branch": PLANS_BRANCH,
    }
    if sha:
        body["sha"] = sha
    try:
        _gh_request("PUT", url, body)
        return True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        print(f"warn: save {path} failed: HTTP {exc.code} {detail}", file=sys.stderr)
        return False
    except Exception as exc:  # noqa: BLE001 - a save failure must not lose the reply
        print(f"warn: save {path} failed: {type(exc).__name__}", file=sys.stderr)
        return False


# ---------------------------------------------------------------- plan document


def parse_doc(text: str | None) -> dict:
    """Parse an existing plan doc into {rev, goal, kind, plan, conversation}."""
    out = {"rev": 0, "goal": "", "kind": "", "plan": "", "conversation": ""}
    if not text:
        return out
    rev = re.search(r"^- Revision:\s*(\d+)", text, re.M)
    if rev:
        out["rev"] = int(rev.group(1))
    goal = re.search(r"^- Goal:\s*(.+)$", text, re.M)
    if goal:
        out["goal"] = goal.group(1).strip()
    kind = re.search(r"^- Kind:\s*(development|general)\s*$", text, re.M)
    if kind:
        out["kind"] = kind.group(1)
    start = text.find(PLAN_START)
    end = text.find(PLAN_END)
    if start != -1 and end > start:
        out["plan"] = text[start + len(PLAN_START) : end].strip()
    marker = "## Conversation"
    pos = text.find(marker)
    if pos != -1:
        out["conversation"] = text[pos + len(marker) :].strip()
    return out


def split_response(text: str, prior_plan: str, fallback_goal: str, kind: str = "development") -> tuple[str, str]:
    """Return (reply_text, plan_markdown) from one model response."""
    raw = (text or "").strip()
    start = raw.find(PLAN_START)
    end = raw.find(PLAN_END)
    if start != -1 and end > start:
        plan = raw[start + len(PLAN_START) : end].strip()
        reply = (raw[:start] + raw[end + len(PLAN_END) :]).strip()
        if not reply:
            reply = (
                "Plan updated. Tell me what to change next."
                if normalize_kind(kind) == "general"
                else "Plan updated. Tell me what to change next, or press Start coding."
            )
        return reply[:30000], (plan or prior_plan)[:MAX_PLAN_CHARS]
    plan = prior_plan.strip()
    if not plan:
        plan = f"## Goal\n{fallback_goal}\n\n## Notes\n{raw[:2000]}"
    return raw[:30000], plan[:MAX_PLAN_CHARS]


def derive_goal(plan: str, fallback: str) -> str:
    text = plan or ""
    match = re.search(r"^#{1,4}\s*Goal\s*\n+(.+)$", text, re.M)
    if match:
        return " ".join(match.group(1).split())[:200]
    match = re.search(r"^-\s*Goal:\s*(.+)$", text, re.M)
    if match:
        return " ".join(match.group(1).split())[:200]
    for line in text.splitlines():
        clean = line.strip().lstrip("#-* ").strip()
        if clean and not clean.lower().startswith(("plan", "features", "subagents", "notes")):
            return clean[:200]
    return " ".join((fallback or "Untitled plan").split())[:200]


def render_doc(
    plan_id: str, rev: int, updated_at: str, goal: str, plan: str, conversation: str,
    kind: str = "development",
) -> str:
    conv = conversation.strip()
    if len(conv) > MAX_CONVERSATION_CHARS:
        conv = "...\n" + conv[-MAX_CONVERSATION_CHARS:]
    return (
        f"# Plan {plan_id}\n\n"
        f"- Revision: {rev}\n"
        f"- Updated: {updated_at}\n"
        f"- Goal: {goal}\n"
        f"- Kind: {normalize_kind(kind)}\n\n"
        "## Plan\n\n"
        f"{PLAN_START}\n{plan.strip()}\n{PLAN_END}\n\n"
        "## Conversation\n\n"
        f"{conv}\n"
    )


def build_prompt(
    plan_id: str, goal: str, plan: str, conversation: str, message: str, uploads: str = "",
    kind: str = "development",
) -> str:
    recent = conversation[-MAX_CONVERSATION_CHARS:] if conversation else "(none)"
    plan_kind = normalize_kind(kind)
    upload_label = "Uploaded files (reference):" if plan_kind == "general" else "Uploaded project files (reference):"
    upload_block = f"{upload_label}\n{uploads}\n\n" if uploads.strip() else ""
    kind_note = (
        "This is a general (non-software) plan. Keep it practical and specific to the topic. "
        if plan_kind == "general"
        else "Keep the plan concrete and small enough to build in steps. "
    )
    travel_note = ""
    if plan_kind == "general":
        haystack = " ".join((goal or "", plan or "", message or "", recent or "")).lower()
        if re.search(r"\b(trip|travel|itinerary|road trip|vacation|holiday|tour|trek|flight|train|visa|hotel|stay)\b", haystack):
            travel_note = (
                "This is a travel plan. Improve it as a complete, practical day-by-day itinerary: "
                "keep every useful detail from the current plan and uploaded files, fix weak or vague parts, "
                "and add concrete dates or day numbers, times, named places, route legs, distances, drive times, "
                "costs, stays, food stops, booking links and safety backups. "
            )
    return (
        f"Plan id: {plan_id}\n"
        f"Plan kind: {plan_kind}\n"
        f"Goal: {goal or '(not set yet)'}\n\n"
        f"Current plan markdown:\n{plan or '(empty)'}\n\n"
        f"{upload_block}"
        f"Recent conversation:\n{recent}\n\n"
        f"User's new message:\n{message}\n\n"
        "Use the uploaded files as reference and include their important details in the plan. "
        + kind_note
        + travel_note
        + "Reply to the user and output the complete updated plan between the "
        f"{PLAN_START} and {PLAN_END} markers now."
    )


def _list_upload_names(repo: str, plan_id: str) -> list[str]:
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return []
    url = f"https://api.github.com/repos/{repo}/contents/plans/{plan_id}/uploads?ref={PLANS_BRANCH}"
    try:
        items = _gh_request("GET", url)
    except Exception:  # noqa: BLE001 - missing folder is normal
        return []
    if not isinstance(items, list):
        return []
    return [str(it.get("name") or "") for it in items if isinstance(it, dict) and it.get("name")][:MAX_UPLOAD_FILES]


def _plan_search_text(results: list[dict], query: str) -> str:
    lines: list[str] = []
    for index, item in enumerate(results or [], 1):
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{index}. {item.get('title') or item.get('url')}\n"
            f"   URL: {item.get('url')}\n"
            f"   {item.get('snippet') or ''}".rstrip()
        )
    return f"Search results for: {query}\n" + ("\n".join(lines) if lines else "No results were found.")


def run_plan_tools(calls: list[tuple[str, dict]], state: dict) -> list[str]:
    """Run web_search and fetch_page tool calls for one plan turn."""
    outputs: list[str] = []
    for name, args in (calls or [])[:PLAN_MAX_TOOL_CALLS]:
        if name in ("web_search", "search"):
            if int(state.get("searches") or 0) >= PLAN_MAX_SEARCHES:
                outputs.append("Search limit reached for this turn. Use the results you already have.")
                continue
            query = " ".join(str(args.get("query") or args.get("q") or "").split())[:200]
            if not query:
                outputs.append("No search query was given.")
                continue
            state["searches"] = int(state.get("searches") or 0) + 1
            outputs.append(_plan_search_text(chat.web_search(query, limit=4), query))
        elif name in ("fetch_page", "fetch", "open_url"):
            if int(state.get("pages") or 0) >= PLAN_MAX_PAGES:
                outputs.append("Page read limit reached for this turn.")
                continue
            url = str(args.get("url") or "").strip()
            if not url:
                outputs.append("No page URL was given.")
                continue
            state["pages"] = int(state.get("pages") or 0) + 1
            page = chat.fetch_page(url, max_chars=3000)
            if page.get("ok"):
                outputs.append(f"Page content from {page['url']}:\n{page['text']}")
            else:
                outputs.append(f"Could not read {url}: {page.get('error')}")
        else:
            outputs.append(f"Unknown tool: {name}")
    return outputs


def _clean_upload_text(text: str) -> str:
    clean = str(text or "").replace("\x00", " ")
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", clean)
    clean = re.sub(r"[ \t]{2,}", " ", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip()


def extract_pdf_text(raw: bytes, max_chars: int = MAX_UPLOAD_CHARS) -> str:
    """Extract readable text from PDF bytes. Returns '' when pypdf is not available."""
    if not raw or not raw.startswith(b"%PDF"):
        return ""
    try:
        import io
        from pypdf import PdfReader  # type: ignore[import-not-found]
        reader = PdfReader(io.BytesIO(raw))
        parts: list[str] = []
        total = 0
        for page in reader.pages[:20]:
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - one bad page must not lose the others
                text = ""
            text = _clean_upload_text(text)
            if not text:
                continue
            parts.append(text)
            total += len(text)
            if total >= max_chars:
                break
        return "\n\n".join(parts)[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def load_uploads(repo: str, plan_id: str) -> str:
    """Return text excerpts of uploaded plan files for the Architect prompt."""
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return ""
    url = f"https://api.github.com/repos/{repo}/contents/plans/{plan_id}/uploads?ref={PLANS_BRANCH}"
    try:
        items = _gh_request("GET", url)
    except Exception:  # noqa: BLE001
        return ""
    parts: list[str] = []
    budget = MAX_UPLOAD_TOTAL_CHARS
    for item in (items if isinstance(items, list) else [])[:MAX_UPLOAD_FILES]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        download = str(item.get("download_url") or "")
        if not name or not download:
            continue
        try:
            req = urllib.request.Request(
                download,
                headers={
                    "Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN', '')}",
                    "User-Agent": "ai-factory-plan",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read(25_000_000)
        except Exception:  # noqa: BLE001
            continue
        if name.lower().endswith(".pdf"):
            body = extract_pdf_text(raw, min(MAX_UPLOAD_CHARS, max(1000, budget)))
            if not body:
                body = "[PDF attached, but no readable text could be extracted. Use the file name and ask for key details if needed.]"
            block = f"--- {name} (PDF) ---\n{body}"
        else:
            body = _clean_upload_text(raw.decode("utf-8", "replace"))[: min(MAX_UPLOAD_CHARS, max(1000, budget))]
            block = f"--- {name} ---\n{body}"
        parts.append(block)
        budget -= len(block)
        if budget <= 0:
            break
    return "\n\n".join(parts)[:MAX_UPLOAD_TOTAL_CHARS]


def _push_plan_change_to_projects(repo: str, plan_id: str, rev: int, aim: str, plan: str) -> list[str]:
    """Apply a new plan revision to linked project checkpoints.

    Idle/paused tasks are reset to the plan phase and dispatched now. If a task
    is running, its stage detects the newer plan rev and hands off to re-plan.
    """
    if not repo or not os.environ.get("GITHUB_TOKEN"):
        return []
    try:
        refs = _gh_request("GET", f"https://api.github.com/repos/{repo}/git/matching-refs/heads/{WIP_PREFIX}")
    except Exception:  # noqa: BLE001
        return []
    updated: list[str] = []
    for ref in refs if isinstance(refs, list) else []:
        full = str(ref.get("ref") or "").replace("refs/heads/", "", 1)
        if not full.startswith(WIP_PREFIX):
            continue
        task_id = full[len(WIP_PREFIX):]
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,59}$", task_id):
            continue
        path = f"checkpoints/{task_id}.json"
        try:
            item = _gh_request("GET", f"https://api.github.com/repos/{repo}/contents/{path}?ref={full}")
            cp = json.loads(base64.b64decode(item.get("content") or "").decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(cp, dict):
            continue
        linked = str(cp.get("plan_id") or "") == plan_id or f"plan {plan_id}" in str(cp.get("command") or "")
        if not linked:
            continue
        if str(cp.get("status") or "") == "running":
            continue  # running stage watches the plan revision itself
        cp["plan_id"] = plan_id
        cp["plan_rev"] = rev
        cp["phase"] = "plan"
        cp["status"] = "handed_off"
        cp["completed_steps"] = []
        cp["remaining_steps"] = []
        cp["subagents"] = []
        cp["notes"] = []
        cp["files_touched"] = []
        cp["paused_until"] = ""
        cp["last_failure"] = None
        cp["chain_seq"] = int(cp.get("chain_seq") or 0) + 1
        cp["test_status"] = {"ran": False, "passed": None, "exit_code": None, "output_tail": ""}
        marker = f"Latest plan {plan_id} rev {rev}"
        command = str(cp.get("command") or "")
        if marker not in command:
            cp["command"] = (command + f"\n\n{marker}:\n{plan[:2500]}").strip()
        summary = str(cp.get("summary") or "")
        cp["summary"] = (summary + f"\nPlan {plan_id} updated to rev {rev}. Re-plan and apply the plan changes.")[:7500]
        try:
            put = _gh_request(
                "PUT",
                f"https://api.github.com/repos/{repo}/contents/{path}",
                {
                    "message": f"plan {plan_id} rev {rev}: update running task {task_id}",
                    "content": base64.b64encode(json.dumps(cp, indent=2).encode("utf-8")).decode("ascii"),
                    "branch": full,
                    "sha": item.get("sha"),
                },
            )
        except Exception as exc:  # noqa: BLE001
            print(f"warn: update task {task_id} failed: {type(exc).__name__}", file=sys.stderr)
            continue
        commit = ((put or {}).get("commit") or {}).get("sha", "")
        payload = {
            "task_id": task_id,
            "chain_id": cp.get("chain_id", task_id),
            "seq": cp.get("chain_seq", 0),
            "phase": "plan",
            "reason": "plan_updated",
            "detail": f"plan {plan_id} rev {rev}",
            "checkpoint_ref": {"branch": full, "path": path, "artifact": "checkpoint", "commit": commit},
            "litellm_session_id": cp.get("litellm_session_id", ""),
            "target_repo": cp.get("target_repo", ""),
            "dispatched_at": _now(),
        }
        try:
            _gh_request("POST", f"https://api.github.com/repos/{repo}/dispatches", {"event_type": "pipeline_continue", "client_payload": payload})
            updated.append(task_id)
        except Exception as exc:  # noqa: BLE001
            print(f"warn: dispatch task {task_id} failed: {type(exc).__name__}", file=sys.stderr)
    return updated


def _post_reply(relay_url: str, secret: str, payload: dict) -> tuple[bool, str]:
    url = relay_url.rstrip("/") + "/reply"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {secret}",
            "User-Agent": "ai-factory-plan",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status in (200, 201), raw[:200]
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)[:160]


def _update_index(repo: str, entry: dict) -> bool:
    text, sha = _get_repo_file(repo, "plans/index.json")
    items: list = []
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, dict) and isinstance(parsed.get("plans"), list):
                items = parsed["plans"]
        except json.JSONDecodeError:
            items = []
    items = [it for it in items if isinstance(it, dict) and it.get("plan_id") != entry.get("plan_id")]
    items.insert(0, entry)
    items = sorted(items, key=lambda it: str(it.get("updated_at") or ""), reverse=True)[:INDEX_MAX_PLANS]
    return _put_repo_file(
        repo,
        "plans/index.json",
        json.dumps(items, indent=2),
        f"chore: update plan index ({entry.get('plan_id')})",
        sha=sha,
    )


def run_turn(plan_id: str, message: str, repo: str, user_id: str = "", kind: str = "") -> dict:
    """Run one plan chat turn: load doc, call provider, save doc, return result."""
    try:
        _ensure_branch(repo)
    except Exception as exc:  # noqa: BLE001 - proceed; save will report if it cannot write
        print(f"warn: plans branch ensure failed: {type(exc).__name__}", file=sys.stderr)
    doc_text, doc_sha = _get_repo_file(repo, f"plans/{plan_id}.md")
    doc = parse_doc(doc_text)
    existing_kind = doc.get("kind") if doc.get("kind") in PLAN_KINDS else ""
    plan_kind = normalize_kind(existing_kind or kind)
    uploads = load_uploads(repo, plan_id)
    prompt = build_prompt(
        plan_id, doc["goal"], doc["plan"], doc["conversation"], message,
        uploads=uploads, kind=plan_kind,
    )

    system = PLAN_SYSTEM_GENERAL if plan_kind == "general" else PLAN_SYSTEM
    tool_state: dict = {"searches": 0, "pages": 0}
    tool_notes: list[str] = []
    ask_prompt = prompt
    result: dict = {"ok": False, "text": "", "model_id": "", "error": "", "tokens": 0}
    total_tokens = 0
    for round_index in range(PLAN_TOOL_ROUNDS + 1):
        result = chat.ask(
            ask_prompt,
            system=system,
            max_tokens=PLAN_MAX_OUTPUT_TOKENS,
            timeout=PLAN_TIMEOUT_SECONDS,
        )
        total_tokens += int(result.get("tokens") or 0)
        if not result.get("ok"):
            break
        calls = chat.extract_tool_calls(result.get("text") or "")
        if not calls or round_index >= PLAN_TOOL_ROUNDS:
            break
        outputs = run_plan_tools(calls, tool_state)
        tool_notes.extend(outputs)
        ask_prompt = (
            prompt
            + "\n\nTool results from live web tools:\n\n"
            + "\n\n".join(tool_notes)
            + "\n\nUse these results where useful. Include real links from the results as markdown links. "
            "Now reply to the user and output the complete updated plan between the "
            f"{PLAN_START} and {PLAN_END} markers. Call another tool only if you still need it. "
            "Otherwise give the final response with no tool marker."
        )
    if not result.get("ok"):
        return {
            "ok": False,
            "reply": result.get("text", ""),
            "model_id": "",
            "error": result.get("error", ""),
            "plan_id": plan_id,
            "rev": doc["rev"],
            "goal": doc["goal"],
            "plan_kind": plan_kind,
            "saved": False,
            "tokens": total_tokens,
        }

    raw_text = result.get("text", "") or ""
    if chat.extract_tool_calls(raw_text):
        raw_text = chat.strip_tool_calls(raw_text)
    reply, plan = split_response(raw_text, doc["plan"], message[:200], kind=plan_kind)
    goal = derive_goal(plan, doc["goal"] or message)
    rev = doc["rev"] + 1
    stamp = _now()
    turn = f"### User\n{message[:1500]}\n\n### Architect\n{reply[:4000]}\n"
    conversation = (doc["conversation"] + "\n\n" + turn).strip()
    doc_md = render_doc(plan_id, rev, stamp, goal, plan, conversation, kind=plan_kind)
    saved = _put_repo_file(
        repo,
        f"plans/{plan_id}.md",
        doc_md,
        f"chore: update plan {plan_id} rev {rev}",
        sha=doc_sha,
    )
    updated_tasks: list[str] = []
    if saved:
        summary = " ".join(plan.replace(PLAN_START, "").replace(PLAN_END, "").split())[:500]
        _update_index(
            repo,
            {
                "plan_id": plan_id,
                "user_id": user_id,
                "kind": plan_kind,
                "goal": goal,
                "rev": rev,
                "updated_at": stamp,
                "summary": summary,
                "url": f"https://github.com/{repo}/blob/{PLANS_BRANCH}/plans/{plan_id}.md",
                "thread_id": plan_id,
                "uploads": _list_upload_names(repo, plan_id),
            },
        )
        updated_tasks = (
            _push_plan_change_to_projects(repo, plan_id, rev, goal, plan)
            if plan_kind == "development" else []
        )
    model = str(result.get("model_id") or "")
    return {
        "ok": True,
        "reply": reply,
        "model_id": ("plan-" + model[5:]) if model.startswith("chat-") else model,
        "error": "",
        "plan_id": plan_id,
        "rev": rev,
        "goal": goal,
        "plan_kind": plan_kind,
        "saved": saved,
        "projects_updated": updated_tasks,
        "tokens": total_tokens,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.plan")
    parser.add_argument("--message", required=True)
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--client-msg-id", default="")
    parser.add_argument("--user-id", default="")
    parser.add_argument("--kind", default="")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    plan_id = args.plan_id.strip()
    if not PLAN_ID_RE.match(plan_id):
        print("error: plan_id must match [A-Za-z0-9][A-Za-z0-9_.-]{1,59}", file=sys.stderr)
        return 1
    message = args.message.strip()
    if not message:
        print("error: message is required", file=sys.stderr)
        return 1

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    raw_kind = (args.kind or "").strip().lower()
    result = run_turn(plan_id, message, repo, user_id=args.user_id, kind=raw_kind if raw_kind in PLAN_KINDS else "")

    payload = {
        "thread_id": plan_id,
        "client_msg_id": args.client_msg_id or "plan-unknown",
        "message": result["reply"][:30000],
        "model_id": result["model_id"],
        "ok": bool(result["ok"]),
        "kind": "plan",
        "plan_id": plan_id,
        "goal": result.get("goal", ""),
        "plan_rev": int(result.get("rev") or 0),
        "user_id": args.user_id,
        "tokens": int(result.get("tokens") or 0),
    }
    relay_url = os.environ.get("RELAY_URL", "").strip()
    relay_secret = os.environ.get("RELAY_SECRET", "").strip()
    delivered = False
    delivery_note = ""
    if relay_url and relay_secret:
        delivered, delivery_note = _post_reply(relay_url, relay_secret, payload)
    else:
        delivery_note = "RELAY_URL or RELAY_SECRET not set; reply not posted"

    summary = {
        "ok": result["ok"],
        "plan_id": plan_id,
        "rev": result.get("rev", 0),
        "goal": result.get("goal", ""),
        "plan_kind": result.get("plan_kind", "development"),
        "saved": result.get("saved", False),
        "model_id": result["model_id"],
        "chars": len(result["reply"]),
        "delivered": delivered,
        "note": delivery_note,
    }
    print(json.dumps(summary))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write("### Plan chat\n\n")
                fh.write(f"- Plan: `{plan_id}` rev `{result.get('rev', 0)}`\n")
                fh.write(f"- Kind: `{result.get('plan_kind', 'development')}`\n")
                fh.write(f"- Goal: {result.get('goal', '')}\n")
                fh.write(f"- Saved: `{result.get('saved', False)}`\n")
                fh.write(f"- Delivered to relay: `{delivered}`\n\n")
                fh.write(result["reply"] + "\n")
        except OSError:
            pass
    target = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"ok={'true' if result['ok'] else 'false'}\n")
            fh.write(f"saved={'true' if result.get('saved') else 'false'}\n")
            fh.write(f"delivered={'true' if delivered else 'false'}\n")
    if not result["ok"] and result.get("error"):
        print(f"plan note: {result['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
