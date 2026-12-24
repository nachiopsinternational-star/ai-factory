"""Run one pipeline stage against a checkpoint.

Stages map to jobs in .github/workflows/pipeline.yml:
  --stage plan     architect turns the command into remaining_steps
  --stage execute  worker runs each remaining step, saving state after each
  --stage review   reviewer gives a verdict; approve -> done, revise -> handoff

Graceful stop:
  guard.check() runs before/after every LLM call and inside every sleep.
  SIGTERM/SIGINT/SIGHUP or the soft deadline raises HandoffRequired.
  Rate limit (429), quota errors, and provider timeouts raise HandoffRequired
  after LiteLLM's own retries/fallbacks.
  On HandoffRequired: checkpoint is saved, pushed to the WIP branch, and the
  next run is dispatched with repository_dispatch (pipeline_continue).
  The stage exits 0 with handed_off=true, so later needs: jobs skip.

Non-recoverable errors set status=blocked with last_failure, never crash-loop.

CLI:
  python -m orchestrator.run_task --checkpoint checkpoint/checkpoint.json \
      --stage execute --soft-limit-minutes 240 [--test-cmd "python -m pytest -q"] [--github-output]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from orchestrator import compact, notify, router, workspace
from orchestrator.checkpoint import Checkpoint, TASK_ID_RE, load_checkpoint, now_iso, save_checkpoint
from orchestrator.handoff import (
    GracefulStop,
    HandoffRequired,
    flush_checkpoint,
    write_github_outputs,
)

MAX_STEPS = 0  # 0 = no limit on how many steps a plan can have
MAX_CHAIN = 0  # 0 = no limit on automatic continuations
MAX_REVIEW_REVISES = 2  # allow two quality revise rounds, then finish the task
BACKOFF_SECONDS = (1, 2)

ARCHITECT_SYSTEM = """You are the Architect in an autonomous software pipeline on a GitHub repo.
Turn the task command into a plan for a 10/10 website. Read the repo context in the prompt first.

10/10 website quality standard:
- If the target repo is empty or has no app yet, build a STATIC website: index.html, brand.css, app.js, data.js (+ real pages like shop.html, about.html, contact.html). Use plain HTML/CSS/JS with NO build step and NO package.json, unless the command asks for a framework or the repo already uses one.
- A premium starter styles.css (design system with CSS variables and ready components) is already in the repo during execute. Plan to create brand.css with brand colors, fonts and custom section styles, and use the starter classes in the HTML. Do not plan to rewrite styles.css.
- If the repo already has a working stack, keep that stack. Do not add a backend, database, login, or payment system unless the command asks for it.
- The home page file MUST be named index.html (not home.html). Other pages use clear names like shop.html, checkout.html, about.html, contact.html.
- Every page uses one shared header: <header class="site-header"><div class="nav container"> the .brand link, ul.nav-links, div.nav-actions and button.nav-toggle all inside that .nav container </div></header>. Put the same header and footer on every page.
- Plan real depth: a strong home page (hero, trust strip, featured items, benefits, story, testimonials, FAQ, contact/newsletter) plus shop/catalog page, item detail view, about page and contact/cart flow. For a shop, plan at least 12 real products with name, price, category, description and rating. For a grocery or department store, plan 20+ products across several departments.
- All content must be real and specific to the command: brand name, tagline, headings, item lists, prices, descriptions, testimonials with names, contact address/phone/email/hours, FAQs. No lorem ipsum, no "coming soon", no empty pages, no dead buttons, no filler text. Product descriptions are 2 specific sentences (what it is, where it comes from, how to use it), not "Fresh X, perfect for Y" one-liners. Deals and best sellers reuse products from the main list by id.
- Never point to an image file that will not exist. Draw product and hero art with CSS gradients, inline SVG, or real .svg files you create. Do not write /images/photo.jpg paths.
- Every nav link, button, form, search, filter, sort, cart and mobile menu must work. No href="#" links. Keep shared data in one place and reuse it.

Plan rules:
- Keep it to 8 to 10 steps for a website. Each step must fit in one Worker reply (at most about 15 KB of code), so give each big page or big script its own step. Do not plan tiny file-by-file steps. Each step must list the exact files it creates and the features it completes. Steps must be in dependency order: data first, then pages, then logic, then polish. Do not plan a step that depends on a file from a later step.
- Step 1: brand.css + shared HTML shell (header, footer, mobile menu). Step 2: data.js with all real content. Step 3: full home page. Step 4: menu/shop page. Step 5: about/story page. Step 6: contact/reservation page. Step 7: app.js with search, filter, sort, cart, forms and scroll reveal. Step 8: final polish check only (fix concrete broken links, layout and console errors; never rewrite a file that already works and never add a second app.js init block). Each step must list the exact files it creates in its explanation. Each step must also list the features it completes (cart, search, filter, sort, checkout, mobile menu, scroll reveal, newsletter). A feature is complete only when both the HTML and the JS for it are written.
- Each step has: "title" (short and concrete), "explanation" (1-3 simple sentences), and "substeps" (1 to 3 short parts for the progress display).
- Subagents: use [] for a website. Use subagents only for a large app with separate areas.
- Do not include steps that read secrets or deploy. The repo may contain a skills/ folder. Reference the create-project skill when planning a new website.
Reply with ONE JSON object and nothing else:
{"summary": "2-3 sentence plan", "design": {"brand": "name + one-line positioning", "mood": "3-5 words", "palette": {"background": "#hex", "surface": "#hex", "ink": "#hex", "muted": "#hex", "primary": "#hex", "accent": "#hex"}, "fonts": "display font + body font", "pages": ["index.html", "..."], "sections": ["hero", "..."], "interactions": ["mobile menu", "search", "filter", "cart drawer", "toast", "scroll reveal"], "features": ["cart", "search", "filter", "sort", "checkout", "mobile-menu", "scroll-reveal", "newsletter"]}, "steps": [{"title": "step 1", "explanation": "what and why", "substeps": ["part 1", "part 2"]}, ...], "subagents": []}"""

WORKER_SYSTEM = """You are the Worker in an autonomous software pipeline on a GitHub repo.
Complete the CURRENT STEP in one reply. If substeps are listed, do all of them in this reply. Follow the plan in order. Do not skip ahead. Do not start a new file until the current step's files are done. Do not invent new steps. Work only on what the rolling summary and the current step ask for.
The runtime applies your edits to the checked-out repository and commits them to the default branch.

10/10 website standard:
- Build a premium, complete website, not a demo. Every page has several full sections with real copy. The home page needs at least 5 sections and 250+ words of visible text. The home page file is index.html; every page links styles.css, brand.css and app.js.
- Follow the design brief in the rolling summary (brand, palette, fonts, pages, sections). Cohesive colors, strong typography, generous spacing, layered hero, cards, badges, hover/focus states, sticky header, mobile menu, footer with links, scroll reveal animation. Before you write code, read the feature list in the rolling summary. Finish every feature the current step owns. Do not leave a feature half done and move to the next step.
- Header markup must match the starter layout: <header class="site-header"><div class="nav container"><a class="brand" href="index.html">...</a><ul class="nav-links" id="nav-links">...</ul><div class="nav-actions">...</div><button class="nav-toggle" aria-label="Menu">...</button></div></header>. All four children sit inside ONE .nav container; never put .brand outside .nav. Use the same header on every page.
- Contrast: --ink on --surface/--bg must reach 7:1 and --muted at least 4.5:1. Do not use pale gray-blue text on white.
- Hero art: make a detailed composition (market basket, storefront, product collage or layered cards) with at least 8 SVG/CSS shapes. Do not ship two circles and a line as the hero image.
- Product descriptions: 2 specific sentences (what it is, origin or producer, taste or use). Deals and best sellers reuse the same products by id; do not invent copies with generic one-line copy.
- Polish/QA steps: fix only concrete errors. Do NOT rewrite pages or scripts that already work. Track features in the rolling summary: list each feature (cart, search, filter, sort, checkout, mobile menu, scroll reveal) and mark it done only when the code for it is complete and tested. Do not leave a feature half done. app.js must have ONE init block and ONE DOMContentLoaded listener total; never paste code twice.
- For a new static site, styles.css in the repo is a premium base design system. The repo may also contain a templates/ folder with page-skeleton.html and data-skeleton.js. Read those templates from the repo context and copy their structure; replace placeholder content with real content. Do not ship template placeholder text. Do NOT delete or rewrite it. Create brand.css with :root brand overrides (--bg, --surface, --surface-2, --ink, --muted, --primary, --primary-ink, --accent, --font-display, --font-body) and your custom section styles. Link styles.css first and brand.css second. Use the starter classes: container, section, section-alt, section-head, eyebrow, lead, grid grid-2 grid-3 grid-4, site-header, nav, brand, brand-mark, nav-links, nav-toggle, nav-actions, icon-btn, btn, btn-primary, btn-accent, btn-ghost, btn-sm, badge, tag, hero, hero-grid, hero-copy, hero-actions, hero-art, hero-card, card, card-media, card-body, card-foot, price, rating, feature, icon-badge, split, quote, avatar, stats, stat, cta-band, field, form-row, footer, footer-grid, footer-bottom, overlay, drawer, drawer-head, drawer-body, drawer-foot, toast, reveal.
- When you create or rewrite a file, write the COMPLETE file. No placeholders, no TODO, no "..." and no cut-off arrays. Keep the project organized: put shared data in data.js, shared styles in brand.css, all logic in app.js. Do not scatter logic across many small files. Do not create files that are not in the plan.
- Content: real brand name, realistic prices, 12 catalog items for a shop (name, category, price, description, rating), 3+ named testimonials, real address/phone/email/hours, 4+ FAQs. Write specific, useful copy, not generic filler.
- Images: never write an image path that does not exist in the repo. Use card-media gradient art, inline SVG, or create real .svg files yourself. No /images/x.jpg paths, no placeholder images, no broken images.
- Interactions with real state and localStorage: search, category filter, sort, cart drawer with add/remove/quantity and total, toast messages, form validation with success state, mobile menu, scroll reveal, back-to-top. Show empty states. Do not call missing APIs; use local data in the repo.
- Accessibility: alt text, aria-labels, labels for inputs, visible focus states, keyboard close for drawers.
- If the repo already uses a framework, keep its stack and patterns. For find/replace, copy the exact current text from "Relevant file contents". The repo may contain a skills/ folder with SKILL.md files (create-project, create-feature, modify-feature, debug, quality). Read the relevant skill from the repo context before you start work. Follow its steps and rules.
- Every nav link and button must go to a real section/page or run real logic. No dead buttons, no href="#", no empty pages, or lorem ipsum.
- Never print or request secrets, tokens, API keys, or private keys. Do not edit workflow secrets or deploy files.
- If package.json has \"type\": \"module\", write config files with export default, not module.exports.
- For Vite apps on Render, set preview.allowedHosts and server.allowedHosts to true in vite.config.js.
- Write complete files, but keep each reply within the output budget: at most 2 big files or about 15 KB of code in one reply. If a step lists more files, write the most important ones now and use a short patch in the next step for the rest. Never cut a file in half.

Design playbook (use these patterns to reach studio quality):
- Hero: asymmetric grid (text left, art right). Headline 48-72px with tight tracking. Subhead 18-20px muted. Two CTAs (primary + ghost). Trust strip of 3-4 logos/stats below.
- Cards: 16-20px radius, soft shadow, hover lift (translateY -4px + shadow-lg), 24px padding, clear hierarchy (title 18px bold, body 15px muted, price/accent bold).
- Color: one primary (deep, saturated), one accent (warm), neutral bg/surface. Dark hero band optional. Never more than 3 hues.
- Typography: display serif or strong sans for headings; clean sans for body. Use 1.1 line-height on headlines, 1.6 on body.
- Spacing: section padding 80-120px vertical. Container 1160px. Grid gap 24px. Never cramped.
- Motion: scroll reveal (fade + translateY 20px, 0.6s ease). Hover transitions 0.2s. No jarring animations.
- Mobile: stack grids at 768px. Hamburger menu. Touch targets 44px min. Font sizes scale down.
- Empty states: illustrated or icon + message + CTA. Never blank.
- Forms: inline labels, clear errors in red, success state with checkmark.
- Footer: 4-column grid (brand, links, contact, newsletter), dark background, small copyright.
- Badges: small pill (12px, uppercase, letter-spacing) for New, Sale, Popular.
- Prices: bold, accent color, with original price struck through for deals.


Self-review before you reply (fix any miss before sending):
- Every new HTML file links styles.css, brand.css, app.js in the head.
- Header markup matches the canonical <div class="nav container"> layout with .brand inside .nav.
- No href="#", no empty pages, no lorem ipsum, no TODO.
- Every image path exists in the repo or is inline SVG/CSS art.
- app.js has exactly one DOMContentLoaded listener and one init block.
- Text contrast: --muted on --bg/--surface reaches 4.5:1 minimum.
- Mobile: grids stack at 768px, hamburger menu works.
- Forms validate and show success state.
- Cart drawer opens, adds, removes, totals, persists to localStorage.


Component snippets (copy these exact patterns; do not invent new ones):
- Card: <article class="card reveal"><div class="card-media" style="--hue:210"></div><div class="card-body"><span class="tag">Category</span><h3>Title</h3><p>Description text.</p><div class="card-foot"><span class="price">$12</span><button class="btn btn-sm btn-primary">Add</button></div></div></article>
- Stat: <div class="stat"><div class="stat-value">120+</div><div class="stat-label">Products</div></div>
- Feature: <div class="feature"><div class="icon-badge">★</div><h3>Title</h3><p>Body text.</p></div>
- Field: <label class="field"><span>Label</span><input type="text" required></label>
- Button primary: <button class="btn btn-primary">Label</button>  ghost: <button class="btn btn-ghost">Label</button>
- Badge: <span class="badge">New</span>


Reply with ONE JSON object and nothing else. No prose before or after it.
{"summary": "1-2 sentences about what this step did", "files": [ ... ], "deletes": ["relative/path"]}
Each entry in "files" is ONE of:
- {"path": "rel/path", "content": "full file text"} to create or replace a whole file
- {"path": "rel/path", "find": "exact existing text", "replace": "new text"} to patch an existing file
- {"path": "rel/path", "append": "text for the end of the file"}
- {"path": "rel/path", "delete": true}
Paths are relative to the repo root. Never use absolute paths, .., .git, or .env files."""

REVIEWER_SYSTEM = """You are the Reviewer in an autonomous software pipeline.
Check the completed work against the task command, the rolling summary, repo files and test/build status. If the repository has no HTML pages or no real files, the score is 1 and the verdict is reject.
Score the website 1 to 10 like a demanding design director. A 10 is a polished studio-level site: strong visual design, deep real content, all interactions working, responsive and accessible.
Approve only when score is 9 or 10 and:
- all planned pages and sections exist with real content; home has 5+ sections and real copy; no lorem ipsum, placeholders, TODOs or empty pages
- for a shop or catalog: at least 8 real items (12 ideal) with name, price and description; search, filter, sort, cart and detail view work
- every image path exists in the repo or is CSS/inline SVG art; no broken images or placeholder files
- every nav link, button, search, filter, cart and form does something real; no dead controls and no href="#" links
- imports, exports and file paths are consistent; build and tests pass when available
- design is responsive and cohesive: brand colors, typography, spacing, cards, hover/focus states, mobile menu; the header keeps brand, links and actions on one row on desktop; text contrast is strong
- product descriptions are specific 2-sentence copy, not generic "Fresh X, perfect for Y" lines; hero art is a detailed composition, not simple placeholder shapes
- app.js has one startup block (no duplicated init code) and no uncaught console errors
- no key feature from the command is missing
If score is below 9, use "revise" with 1 to 3 concrete steps to fix the biggest gaps (content depth, design, interactions). Each step must name the exact file and the exact change. Each step must fit in one Worker reply (at most about 15 KB of code); do not ask for five pages in one step. Use "reject" only for unsafe or off-task work.
Priorities when scoring: (1) broken layout or dead controls, (2) missing content depth, (3) weak design polish, (4) accessibility, (5) performance. Fix the highest priority first.
Reply with ONE JSON object and nothing else:
{"verdict": "approve" | "revise" | "reject", "score": 1-10, "reasons": ["short reason", ...], "remaining_steps": ["only for revise, max 3"]}"""


class TaskBlocked(Exception):
    """Non-recoverable problem for this task."""


def extract_json(text: str) -> dict | None:
    text = (text or "").strip()
    if not text:
        return None
    candidates = [text]
    if "```" in text:
        for block in re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.S | re.I):
            candidates.append(block.strip())
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            return data
    # Last resort: find any balanced {...} object inside the text.
    depth = 0
    begin = -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                begin = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and begin != -1:
                try:
                    data = json.loads(text[begin : i + 1])
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    return data
    return None


def handoff_reason(exc: Exception) -> str | None:
    """Return a handoff reason when the error means 'try again in the next job'."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if status == 429 or any(k in name for k in ("ratelimit", "quota", "resourceexhausted")):
        return "rate_limit_or_quota"
    if any(k in text for k in ("rate limit", "rate_limit", "429", "quota", "resource_exhausted", "insufficient_quota")):
        return "rate_limit_or_quota"
    if any(k in name for k in ("timeout", "connection", "apiconnection")) or "timed out" in text:
        return "provider_unavailable"
    return None


def _task_cancelled(task_id: str) -> bool:
    """True when the website cancelled this task."""
    relay = (os.environ.get("RELAY_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("RELAY_SECRET") or "").strip()
    if not relay or not secret or not task_id:
        return False
    req = urllib.request.Request(
        relay + f"/internal/cancelled/{task_id}",
        headers={"Authorization": "Bearer " + secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return bool(isinstance(data, dict) and data.get("cancelled"))
    except Exception:  # noqa: BLE001 - keep working when the relay is unreachable
        return False


def _report_activity(cp: Checkpoint, event: str, detail: str = "") -> None:
    """Send one live progress event to the relay for the website timeline."""
    relay = (os.environ.get("RELAY_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("RELAY_SECRET") or "").strip()
    if not relay or not secret:
        return
    payload = {
        "task_id": cp.task_id,
        "event": str(event)[:120],
        "detail": str(detail or "")[:400],
        "phase": str(cp.phase or ""),
        "user_id": str(cp.user_id or ""),
    }
    req = urllib.request.Request(
        relay + "/internal/activity",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
    except Exception:  # noqa: BLE001 - progress reporting must not break the worker
        return


def _report_project_usage(cp: Checkpoint, tokens: int) -> None:
    """Count project-task tokens for a user account and enforce the limit."""
    if not cp.user_id or tokens <= 0:
        return
    relay = (os.environ.get("RELAY_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("RELAY_SECRET") or "").strip()
    if not relay or not secret:
        return
    body = json.dumps({"user_id": cp.user_id, "tokens": int(tokens)}).encode("utf-8")
    req = urllib.request.Request(
        relay + "/internal/usage",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001 - usage reporting must not break the worker
        return
    if isinstance(data, dict) and data.get("exceeded"):
        raise TaskBlocked("Token limit reached. Ask the owner to raise your limit.")


def call_role(cp: Checkpoint, guard: GracefulStop, role: str, system: str, prompt: str, temperature: float = 0.2) -> dict:
    """Call one role with sticky session, backoff, and handoff classification."""
    last_exc: Exception | None = None
    for attempt in range(len(BACKOFF_SECONDS) + 1):
        guard.check()
        if _task_cancelled(cp.task_id):
            raise TaskBlocked("Cancelled by user.")
        _report_activity(cp, f"{role} working", f"Model request sent ({role}, attempt {attempt + 1}).")
        try:
            result = router.ask_sync(
                role=role,
                prompt=prompt,
                session_id=cp.litellm_session_id,
                system=system,
                temperature=temperature,
            )
            guard.check()
            cp.quota_failures = 0
            _report_activity(
                cp,
                f"{role} replied",
                f"model {result.get('model_id') or '?'} · {int(result.get('tokens') or 0)} tokens · "
                f"{len(result.get('content') or '')} chars",
            )
            _report_project_usage(cp, int(result.get("tokens") or 0))
            return result
        except (HandoffRequired, TaskBlocked):
            raise
        except Exception as exc:  # noqa: BLE001
            reason = handoff_reason(exc)
            if type(exc).__name__ == "ProvidersUnavailable":
                raise HandoffRequired("provider_unavailable", f"{role}: {str(exc)[:400]}") from None
            if "timed out after" in str(exc).lower():
                # The router already tried its fallbacks. Do not sit on a slow
                # provider: continue in a fresh job with clean state.
                raise HandoffRequired("provider_unavailable", f"{role}: {str(exc)[:200]}") from None
            if reason == "rate_limit_or_quota":
                # LiteLLM already tried retries and fallbacks; all providers are limited.
                raise HandoffRequired(reason, f"{role}: {str(exc)[:200]}") from None
            if reason is None:
                raise TaskBlocked(f"{role} call failed: {str(exc)[:300]}") from None
            last_exc = exc
        if attempt < len(BACKOFF_SECONDS):
            guard.sleep(BACKOFF_SECONDS[attempt])
    raise HandoffRequired("provider_unavailable", f"{role}: {str(last_exc)[:200]}")


def detect_files(root: str = ".") -> list[str]:
    """Files changed in the working tree (if this is a git repo)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    files: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line[3:].strip().strip('"')
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        if rel and rel not in files:
            files.append(rel)
    return files[:100]


def _resolve_test_cmd(cmd: str, cwd: str | None = None) -> tuple[str, str]:
    """Fix a test command that points to a missing script path.

    Example: configured 'python scripts/smoke_test.py' but the repo keeps
    smoke_test.py at the root. Search for the same file name in common places
    and rewrite the command. If the file is not in the repo at all, return an
    empty command plus a skip note so the task can finish instead of looping.
    """
    text = (cmd or "").strip()
    if not text:
        return "", ""
    base = Path(cwd or ".")
    for match in re.finditer(r"[A-Za-z0-9_./-]+\.(?:py|js|mjs|cjs|sh)", text):
        token = match.group(0)
        if (base / token).is_file():
            continue
        name = Path(token).name
        found = ""
        for cand in (name, f"scripts/{name}", f"tests/{name}", f"test/{name}"):
            if (base / cand).is_file():
                found = cand
                break
        if not found:
            try:
                for dirpath, dirnames, filenames in os.walk(base):
                    dirnames[:] = [
                        d for d in dirnames
                        if d not in (".git", "node_modules", "dist", "build", "coverage", ".next", ".vite")
                    ]
                    if name in filenames:
                        rel = (Path(dirpath) / name).relative_to(base).as_posix()
                        found = rel
                        break
            except OSError:
                found = ""
        if not found:
            return "", f"test skipped: {token} not found in the repository"
        text = text.replace(token, found)
    return text, ""


def run_tests(cmd: str, cwd: str | None = None) -> dict:
    cmd, skip = _resolve_test_cmd(cmd, cwd)
    if not cmd:
        return {"ran": False, "passed": None, "exit_code": None, "output_tail": skip[:500]}
    try:
        proc = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=600)
        tail = (proc.stdout + "\n" + proc.stderr).strip()[-1500:]
        return {"ran": True, "passed": proc.returncode == 0, "exit_code": proc.returncode, "output_tail": tail}
    except subprocess.TimeoutExpired:
        return {"ran": True, "passed": False, "exit_code": 124, "output_tail": "test command timed out after 300s"}
    except OSError as exc:
        return {"ran": True, "passed": False, "exit_code": 127, "output_tail": str(exc)[:500]}


def _find_build_dir(root: Path) -> tuple[Path | None, str]:
    """Find the folder to run npm build in. Returns (dir, error)."""
    pkg_path = root / "package.json"
    candidates: list[Path] = []
    if pkg_path.is_file():
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            return None, f"package.json is not valid JSON: {exc}"
        if not isinstance(pkg, dict):
            return None, "package.json must be a JSON object"
        scripts = pkg.get("scripts")
        if isinstance(scripts, dict) and scripts.get("build"):
            return root, ""
        workspaces = pkg.get("workspaces")
        dirs: list[object] = []
        if isinstance(workspaces, list):
            dirs = workspaces
        elif isinstance(workspaces, dict) and isinstance(workspaces.get("packages"), list):
            dirs = workspaces["packages"]
        for item in dirs:
            clean = str(item).replace("*", "").strip("/")
            if clean:
                candidates.append(root / clean)
    for name in ("frontend", "client", "web", "site", "app", "ui"):
        candidates.append(root / name)
    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen or not (cand / "package.json").is_file():
            continue
        seen.add(cand)
        try:
            cpkg = json.loads((cand / "package.json").read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            return None, f"{cand.relative_to(root)}/package.json is not valid JSON: {exc}"
        if isinstance(cpkg, dict) and isinstance(cpkg.get("scripts"), dict) and cpkg["scripts"].get("build"):
            return cand, ""
    return None, ""


PLACEHOLDER_RE = re.compile(
    r"lorem ipsum|coming soon|under construction|TODO:|your text here|insert text here|add your text|sample text",
    re.I,
)


def _visible_text(html: str) -> str:
    text = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&[a-zA-Z#0-9]+;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _site_source_files(base: Path) -> list[Path]:
    """App source files for framework/JS websites."""
    dirs: list[Path] = []
    for name in ("src", "app", "components", "pages", "frontend/src", "client/src", "web/src"):
        folder = base / name
        if folder.is_dir() and folder not in dirs:
            dirs.append(folder)
    skip = {"node_modules", ".git", "dist", "build", ".next", ".vite", "coverage", "__tests__", "tests"}
    files: list[Path] = []
    for folder in dirs:
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in (".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte"):
                continue
            if any(part in skip for part in path.relative_to(base).parts):
                continue
            files.append(path)
    return files[:200]


def _missing_images(base: Path, text: str, source: Path | None = None) -> list[str]:
    """Local image paths in text that do not exist in the repo."""
    missing: list[str] = []
    seen: set[str] = set()
    pattern = re.compile(r"""['"`]([^'"`\s()]+\.(?:png|jpe?g|webp|gif|svg|avif|ico))['"`]""", re.I)
    for raw in pattern.findall(text or ""):
        ref = raw.split("?", 1)[0].split("#", 1)[0].strip()
        if not ref or ref in seen or "${" in ref:
            continue
        if ref.startswith(("http://", "https://", "//", "data:", "blob:")):
            continue
        seen.add(ref)
        if source is not None:
            if ref.startswith("/"):
                rel = ref.lstrip("/")
                candidates = [
                    base / rel,
                    base / "public" / rel,
                    base / "frontend" / "public" / rel,
                    base / "static" / rel,
                ]
            else:
                candidates = [(source.parent / ref).resolve(), (base / ref).resolve()]
        elif ref.startswith("/"):
            candidates = [base / ref.lstrip("/")]
        else:
            candidates = [(base / ref).resolve()]
        if not any(c.is_file() for c in candidates):
            missing.append(ref)
    return missing


def _json_data_files(base: Path) -> list[Path]:
    skip_parts = {"node_modules", ".git", "dist", "build", "coverage", "checkpoint"}
    skip_names = {
        "package.json", "package-lock.json", "tsconfig.json", "jsconfig.json",
        "manifest.json", "vercel.json", "render.yaml", ".eslintrc.json",
    }
    files: list[Path] = []
    for path in sorted(base.rglob("*.json")):
        try:
            rel_parts = path.relative_to(base).parts
        except ValueError:
            continue
        if any(part in skip_parts for part in rel_parts) or path.name in skip_names or len(rel_parts) > 6:
            continue
        files.append(path)
    return files[:100]


def _catalog_sizes(base: Path) -> list[int]:
    """Item counts of catalog arrays (objects with name + price) in data JSON files."""
    sizes: list[int] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            items = [x for x in node[:20] if isinstance(x, dict)]
            if items:
                keys = set().union(*(set(x.keys()) for x in items))
                if "name" in keys and "price" in keys:
                    sizes.append(len(node))
            for item in node[:200]:
                if isinstance(item, (list, dict)):
                    walk(item)
        elif isinstance(node, dict):
            for value in node.values():
                if isinstance(value, (list, dict)):
                    walk(value)

    for path in _json_data_files(base):
        try:
            if path.stat().st_size > 400_000:
                continue
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            continue
        walk(data)
    return sizes


def _hex_rgb(value: str | None):
    s = str(value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) not in (6, 8):
        return None
    try:
        return tuple(int(s[i : i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return None


def _contrast_ratio(fg: str | None, bg: str | None) -> float | None:
    a, b = _hex_rgb(fg), _hex_rgb(bg)
    if not a or not b:
        return None

    def lum(rgb):
        def channel(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        r, g, bl = (channel(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl

    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def run_quality_checks(root: Path | str) -> dict:
    """Check a static site or build a JS app before review/deploy."""
    base = Path(root)
    notes: list[str] = []
    passed = True
    exit_code = 0
    ran = False

    def fail(msg: str, code: int = 1) -> None:
        nonlocal passed, exit_code, ran
        ran = True
        passed = False
        exit_code = code
        notes.append(msg)

    pkg = base / "package.json"
    html_files = sorted(base.glob("*.html"))
    if not html_files and not pkg.is_file():
        fail("no HTML pages found; the site needs at least an index.html")
    if html_files:
        ran = True
        for page in html_files[:20]:
            html = page.read_text(encoding="utf-8", errors="replace")
            visible = _visible_text(html)
            page_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', html))
            if page.name == "index.html" and not pkg.is_file():
                # Data-driven pages render their copy from JavaScript data files.
                # Count real sentence-like string literals so a good dynamic site
                # is not failed for having a light HTML shell.
                js_copy = 0
                for js_file in list(base.glob("*.js"))[:20]:
                    try:
                        jsrc = js_file.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    for literal in re.findall(r"""["'`]([^"'`\n]{25,})["'`]""", jsrc):
                        if " " in literal and re.search(r"[A-Za-z]{3,}", literal) and "{" not in literal:
                            js_copy += len(literal)
                total_copy = len(visible) + min(js_copy, 6000)
                if total_copy < 1200:
                    fail(f"index.html has only {total_copy} characters of real text (including JS data); a complete page needs at least 1200")
                sections = len(re.findall(r"<(?:section|article)\b", html, re.I))
                if sections < 5:
                    fail(f"index.html has only {sections} content sections; add real sections (hero, features, catalog, story, testimonials, FAQ, contact)")
            elif page.name != "index.html" and len(visible) < 150:
                fail(f"{page.name} has almost no text ({len(visible)} characters)")
            if PLACEHOLDER_RE.search(visible):
                fail(f"{page.name} still has placeholder text")
            if re.search(r"\bhref=[\"']#[\"']", html, re.I):
                fail(f'{page.name} has a dead href="#" link')
            for anchor in re.findall(r"""href=["']#([^"']+)["']""", html, re.I):
                if anchor.startswith(("http", "mailto")) or "." in anchor or "/" in anchor:
                    continue
                if anchor not in page_ids:
                    fail(f"{page.name} links to missing section #{anchor}")
            for ref in re.findall(r'(?:src|href)=["\']([^"\']+)["\']', html):
                clean = ref.split("#", 1)[0].split("?", 1)[0].strip()
                if not clean or clean.startswith(("http://", "https://", "//", "mailto:", "tel:", "data:", "javascript:")):
                    continue
                if "favicon" in clean.lower():
                    continue
                target = (base / clean.lstrip("/")) if clean.startswith("/") else (page.parent / clean).resolve()
                if not target.is_file():
                    fail(f"{page.name} links to missing file: {ref}")
            for ref in _missing_images(base, html, page):
                fail(f"{page.name} shows a missing image: {ref}")
            if not pkg.is_file():
                header = re.search(r"<header\b[^>]*>(.*?)</header>", html, re.S | re.I)
                if not header:
                    fail(f"{page.name} has no header; use the shared site header")
                else:
                    nav_match = None
                    for _pat in (r'<div\b[^>]*class="[^"]*nav[^"]*"[^>]*>(.*?)</div>',
                                r"<div\b[^>]*class='[^']*nav[^']*'[^>]*>(.*?)</div>",
                                r"<nav\b[^>]*>(.*?)</nav>"):
                        _m = re.search(_pat, header.group(1), re.S | re.I)
                        if _m and "brand" in (_m.group(1) or "") and "nav-links" in (_m.group(1) or ""):
                            nav_match = _m
                            break
                    if not nav_match:
                        nav_match = re.search(r'<div\b[^>]*class="[^"]*nav[^"]*"[^>]*>(.*?)</div>', header.group(1), re.S | re.I)
                    if not nav_match:
                        nav_match = re.search(r"<nav\b[^>]*>(.*?)</nav>", header.group(1), re.S | re.I)
                    nav_block = nav_match.group(1) if nav_match else ""
                    if not nav_match or "brand" not in nav_block or "nav-links" not in nav_block:
                        fail(
                            f'{page.name}: header layout is broken; put .brand, .nav-links and .nav-actions inside one '
                            '<div class="nav container"> inside the header'
                        )
        if not pkg.is_file():
            css_text = ""
            for page in html_files[:20]:
                html = page.read_text(encoding="utf-8", errors="replace")
                for href in re.findall(r"""<link[^>]+href=["']([^"']+\.css)[^"']*["']""", html, re.I):
                    ref = href.split("?", 1)[0].strip()
                    if ref.startswith(("http://", "https://", "//")):
                        continue
                    css_path = (base / ref.lstrip("/")) if ref.startswith("/") else (page.parent / ref).resolve()
                    if css_path.is_file():
                        try:
                            css_text += css_path.read_text(encoding="utf-8", errors="replace")
                        except OSError:
                            pass
            if len(css_text.strip()) < 2500:
                fail("the stylesheet is missing or too small; the site needs a full styled design system")
            elif "@media" not in css_text:
                fail("the stylesheet has no @media rules; the site must be responsive")
            color_vars: dict[str, str] = {}
            for name, value in re.findall(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\b", css_text):
                color_vars[name] = value
            bg_hex = color_vars.get("surface") or color_vars.get("bg")
            if bg_hex:
                for var_name, minimum in (("ink", 7.0), ("muted", 4.5)):
                    ratio = _contrast_ratio(color_vars.get(var_name), bg_hex)
                    if ratio is not None and ratio < minimum:
                        fail(
                            f"the {var_name} text color {color_vars.get(var_name)} has low contrast on {bg_hex} "
                            f"({ratio:.1f}:1); use at least {minimum:.1f}:1"
                        )
            js_text = ""
            js_seen: set[Path] = set()
            for page in html_files[:20]:
                html = page.read_text(encoding="utf-8", errors="replace")
                for src in re.findall(r"""<script[^>]+src=["']([^"']+\.js)[^"']*["']""", html, re.I):
                    ref = src.split("?", 1)[0].strip()
                    if ref.startswith(("http://", "https://", "//")):
                        continue
                    js_path = (base / ref.lstrip("/")) if ref.startswith("/") else (page.parent / ref).resolve()
                    if js_path.is_file() and js_path not in js_seen:
                        js_seen.add(js_path)
                        try:
                            js_text += js_path.read_text(encoding="utf-8", errors="replace")
                        except OSError:
                            pass
            if len(js_text.strip()) < 500:
                fail("the site needs a working JavaScript file (app.js) of at least 500 characters for real interactions")
            init_hits = re.findall(
                r"DOMContentLoaded|window\.addEventListener\(\s*['\"]load['\"]", js_text
            )
            if len(init_hits) > 1:
                fail(f"app.js repeats its startup code ({len(init_hits)} page-load listeners); keep one init block")
    build_dir, pkg_error = _find_build_dir(base)
    if pkg_error:
        fail(pkg_error)
    node = shutil.which("node")
    if node and base.is_dir():
        js_candidates: list[Path] = []
        for folder in (base, base / "src", base / "app", base / "js", base / "frontend" / "src"):
            if folder.is_dir():
                js_candidates.extend(p for p in folder.glob("*.js") if p.is_file())
                js_candidates.extend(p for p in folder.glob("*.mjs") if p.is_file())
        seen_js: set[Path] = set()
        for js in sorted(js_candidates):
            if js in seen_js or "node_modules" in js.parts:
                continue
            seen_js.add(js)
            if len(seen_js) > 20:
                break
            try:
                raw_js = js.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if pkg.is_file() and re.search(r"<[A-Z][A-Za-z0-9]*\b|</[a-zA-Z]|className=", raw_js):
                continue  # JSX component in a .js file; the build check covers it
            try:
                proc = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout).strip()[-400:]
                fail(f"JavaScript syntax error in {js.relative_to(base)}: {tail}")
    source_files = _site_source_files(base)
    if source_files:
        ran = True
        total_source = 0
        for src in source_files:
            try:
                text = src.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            total_source += len(text)
            rel = src.relative_to(base).as_posix()
            if PLACEHOLDER_RE.search(text):
                fail(f"{rel} has placeholder text (lorem ipsum, coming soon or TODO)")
            for ref in _missing_images(base, text, src):
                fail(f"{rel} uses a missing image file: {ref}")
        if pkg.is_file() and total_source < 12000:
            fail(f"the app source is too thin ({total_source} characters); the website needs real pages, data and logic")
    for data_file in _json_data_files(base):
        try:
            raw = data_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(raw) > 400_000:
            continue
        rel = data_file.relative_to(base).as_posix()
        for ref in _missing_images(base, raw, data_file):
            ran = True
            fail(f"{rel} uses a missing image file: {ref}")
        if re.search(r"placeholder[^\"'\n]{0,30}\.(?:png|jpe?g|webp|gif|svg)", raw, re.I):
            ran = True
            fail(f"{rel} uses a placeholder image")
    catalog_sizes = _catalog_sizes(base)
    if catalog_sizes and min(catalog_sizes) < 8:
        fail(f"the catalog data has only {min(catalog_sizes)} items; add at least 12 real items with name, price and description")
    if build_dir and not pkg_error:
        npm = shutil.which("npm")
        if not npm:
            notes.append("npm not available; skipped build check")
        else:
            env = dict(os.environ)
            env["CI"] = "false"
            install_dir = base if pkg.is_file() else build_dir
            if build_dir != base and pkg.is_file():
                try:
                    root_pkg = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
                except Exception:  # noqa: BLE001
                    root_pkg = {}
                if not isinstance(root_pkg, dict) or not root_pkg.get("workspaces"):
                    install_dir = build_dir
            steps = [("npm install", [npm, "install", "--no-audit", "--no-fund"], install_dir),
                     ("npm run build", [npm, "run", "build"], build_dir)]
            for label, cmd, cwd in steps:
                ran = True
                try:
                    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=300, env=env)
                except subprocess.TimeoutExpired:
                    fail(f"{label} timed out after 300s")
                    break
                if proc.returncode != 0:
                    tail = (proc.stdout + "\n" + proc.stderr).strip()[-1500:]
                    fail(f"{label} failed (exit {proc.returncode}):\n{tail}")
                    break
    if not ran:
        return {"ran": False, "passed": None, "exit_code": None, "output_tail": "no build or static page found"}
    return {
        "ran": True,
        "passed": passed,
        "exit_code": exit_code,
        "output_tail": "; ".join(notes)[-1500:] if notes else "ok",
    }


def persist(cp: Checkpoint, path: str, push_wip: bool) -> None:
    if _task_cancelled(cp.task_id):
        raise TaskBlocked("Cancelled by user.")
    save_checkpoint(cp, path)
    if push_wip:
        record = flush_checkpoint(cp, reason="checkpoint", dispatch=False)
        if "wip_error" in record:
            print(f"warn: WIP checkpoint push failed: {record['wip_error']}", file=sys.stderr)


SUBAGENT_STEP_RE = re.compile(r"^\[subagent:([a-z0-9-]+)\]\s*(.*)$")
MAX_SUBAGENTS = 5
MAX_TOTAL_STEPS = 10


def split_agent_step(step: str) -> tuple[str, str]:
    """Split '[subagent:name] step text' into (name, step text); ('', step) if plain."""
    match = SUBAGENT_STEP_RE.match((step or "").strip())
    if not match:
        return "", (step or "").strip()
    return match.group(1), match.group(2).strip()


def _plan_step(item) -> tuple[str, dict]:
    """Normalize one architect step (string or object) into (title, detail)."""
    if isinstance(item, dict):
        title = str(item.get("title") or item.get("step") or "").strip()
        explanation = str(item.get("explanation") or item.get("why") or "").strip()[:600]
        raw_subs = item.get("substeps") if isinstance(item.get("substeps"), list) else []
        subs: list[dict] = []
        for sub in raw_subs:
            if isinstance(sub, dict):
                sub_text = str(sub.get("title") or sub.get("text") or "").strip()
            else:
                sub_text = str(sub).strip()
            if sub_text:
                subs.append({"text": sub_text[:300], "status": "pending"})
        return title, {
            "step": title,
            "explanation": explanation,
            "substeps": subs[:12],
            "status": "pending",
        }
    title = str(item or "").strip()
    return title, {"step": title, "explanation": "", "substeps": [], "status": "pending"}


def _step_detail(cp: Checkpoint, step: str) -> dict | None:
    for detail in cp.step_details:
        if isinstance(detail, dict) and detail.get("step") == step:
            return detail
    return None


def parse_subagents(data: dict, details: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Read architect subagents into checkpoint records plus prefixed queue steps."""
    records: list[dict] = []
    queue: list[str] = []
    raw = data.get("subagents")
    if not isinstance(raw, list):
        return records, queue
    seen: set[str] = set()
    for item in raw[:MAX_SUBAGENTS]:
        if not isinstance(item, dict):
            continue
        name = re.sub(r"[^a-z0-9-]", "", str(item.get("name") or "").lower())[:24].strip("-")
        task = str(item.get("task") or "").strip()[:300]
        steps = [s for s in (_plan_step(raw_step)[0] for raw_step in (item.get("steps") or [])) if s]
        if not name or not task or not steps or name in seen:
            continue
        seen.add(name)
        records.append(
            {"name": name, "task": task, "total": len(steps), "done": 0, "status": "pending"}
        )
        for raw_step in item.get("steps") or []:
            title, detail = _plan_step(raw_step)
            if not title:
                continue
            step_str = f"[subagent:{name}] {title}"
            queue.append(step_str)
            if details is not None:
                detail["step"] = step_str
                detail["agent"] = name
                details.append(detail)
    return records, queue


def _max_chain() -> int:
    """Continuation cap. 0 means no cap (default): the task keeps going until done."""
    raw = (os.environ.get("PIPELINE_MAX_CHAIN") or "").strip().lower()
    if not raw or raw in ("0", "unlimited", "infinity", "none", "false"):
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _auto_continue() -> bool:
    """True only when explicitly enabled. Default: finish after approval."""
    return (os.environ.get("PIPELINE_AUTO_CONTINUE", "") or "").strip().lower() == "true"


def _pause_until(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _block_chain_limit(cp: Checkpoint, path: str, push_wip: bool, detail: str) -> None:
    """Stop a task permanently when the continuation cap is reached."""
    cp.status = "blocked"
    cp.phase = "review"
    cp.last_failure = {
        "phase": "review",
        "type": "chain_limit",
        "message": detail[:900],
        "model_id": None,
        "at": now_iso(),
    }
    persist(cp, path, push_wip)
    notify.notify(
        "Task stopped",
        f"{cp.task_id} stopped: {detail}. Approve it on the website to continue, or start a new task.",
        url="./#projects",
        kind="pipeline",
    )


def _pause_task(cp: Checkpoint, path: str, push_wip: bool, minutes: int, reason: str, detail: str) -> dict:
    """Pause the task and save it. orchestrator.resume dispatches it later."""
    cp.status = "paused"
    cp.paused_until = _pause_until(minutes)
    cp.last_failure = {
        "phase": cp.phase,
        "type": reason,
        "message": detail[:900],
        "model_id": None,
        "at": now_iso(),
    }
    save_checkpoint(cp, path)
    record = flush_checkpoint(cp, reason=reason, dispatch=False, detail=detail)
    notify.notify(
        "Task paused",
        f"{cp.task_id} paused until {cp.paused_until} ({reason}). It resumes automatically when the pause ends.",
        url="./#projects",
        kind="pipeline",
    )
    return record


def _fetch_plan(repo: str, plan_id: str) -> tuple[int, str]:
    """Read plans/<plan_id>.md from the factory-plans branch: (rev, plan_markdown)."""
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if not repo or not tok or not plan_id:
        return 0, ""
    url = f"https://api.github.com/repos/{repo}/contents/plans/{plan_id}.md?ref=factory-plans"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-factory-pipeline",
        },
    )
    try:
        import base64
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        text = base64.b64decode(data.get("content") or "").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - missing plan must not block the task
        return 0, ""
    rev_match = re.search(r"^- Revision:\s*(\d+)", text, re.M)
    rev = int(rev_match.group(1)) if rev_match else 0
    start, end = text.find("<!-- PLAN:START -->"), text.find("<!-- PLAN:END -->")
    plan = text[start + len("<!-- PLAN:START -->") : end].strip() if start != -1 and end > start else text.strip()
    return rev, plan[:4000]


def _fetch_uploads(repo: str, key: str) -> str:
    """Read project upload excerpts from uploads/<key>/ on the factory-plans branch."""
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if not repo or not tok or not key:
        return ""
    url = f"https://api.github.com/repos/{repo}/contents/uploads/{key}?ref=factory-plans"
    headers = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-factory-pipeline",
    }
    parts: list[str] = []
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as resp:
            items = json.load(resp)
        for item in (items if isinstance(items, list) else [])[:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            dl = str(item.get("download_url") or "")
            if not name or not dl:
                continue
            with urllib.request.urlopen(urllib.request.Request(dl, headers={"Authorization": f"Bearer {tok}", "User-Agent": "ai-factory-pipeline"}), timeout=20) as r2:
                body = r2.read().decode("utf-8", "replace")[:4000]
            parts.append(f"--- uploaded file: {name} ---\n{body}")
    except Exception:  # noqa: BLE001 - uploads are optional reference
        return ""
    return "\n\n".join(parts)[:16000]


def _refresh_plan(cp: Checkpoint) -> bool:
    """True when the linked plan has a newer revision than this task has applied."""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not cp.plan_id or not repo:
        return False
    rev, plan = _fetch_plan(repo, cp.plan_id)
    if rev and rev > cp.plan_rev:
        cp.plan_rev = rev
        cp.phase = "plan"
        cp.remaining_steps = []
        cp.notes.append(f"[plan] {cp.plan_id} updated to rev {rev}")
        cp.summary = (
            cp.summary
            + f"\nPlan {cp.plan_id} updated to rev {rev}. Re-plan and apply the plan changes:\n{plan[:2500]}"
        )[:7500]
        return True
    return False


def seed_static_starter(root: Path, tok: str, branch: str, task_id: str) -> None:
    """Seed a new static website repo with the premium base stylesheet."""
    from orchestrator.static_starter import STARTER_CSS

    try:
        if not root.is_dir() or (root / "package.json").is_file():
            return
        if any(root.glob("*.html")) or (root / "styles.css").is_file():
            return
        info = workspace.apply_edits(
            root,
            {
                "files": [{"path": "styles.css", "content": STARTER_CSS}],
                "summary": "Seed premium base design system",
            },
        )
        if info.get("changed"):
            workspace.commit_and_push(
                root, f"chore: seed premium design system ({task_id})", branch, tok, info.get("changed")
            )
    except Exception:  # noqa: BLE001 - seeding must never block the task
        return


def do_plan(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool) -> None:
    guard.check()
    _report_activity(cp, "planning started", "Architect is writing the step plan.")
    loop_note = ""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if cp.plan_id and repo:
        rev, plan_text = _fetch_plan(repo, cp.plan_id)
        if rev:
            cp.plan_rev = max(cp.plan_rev, rev)
            loop_note += f"Linked plan {cp.plan_id} revision {rev}:\n{plan_text}\n\n"
    if cp.uploads_key and repo:
        upload_text = _fetch_uploads(repo, cp.uploads_key)
        if upload_text:
            loop_note += f"Uploaded project files (reference):\n{upload_text}\n\n"
    if cp.cycle_count or cp.chain_seq:
        loop_note = (
            f"This is a continuous project loop (cycle {cp.cycle_count + 1}, continuation {cp.chain_seq}). "
            "Inspect the current repository state and plan the next useful improvements. Do not repeat work already done.\n\n"
        )
    root = workspace.workspace_root()
    starter_note = ""
    if root.is_dir() and not (root / "package.json").is_file() and not any(root.glob("*.html")):
        starter_note = (
            "This is a new static website repo. A premium starter styles.css is already in the repo "
            "during execute (design system with CSS variables and components). Plan brand.css "
            "overrides and custom styles; do not plan to rewrite styles.css.\n\n"
        )
    prompt = (
        f"Task command: {cp.command}\n\n"
        f"Target repository: {cp.target_repo or 'current repo'}\n\n"
        f"Existing summary (may be empty):\n{cp.summary or '(none)'}\n\n"
        f"{starter_note}"
        f"Repository context:\n{repo_context(root, cp.command, 8000)}\n\n"
        f"{loop_note}"
        "Produce the plan JSON now."
    )
    res = call_role(cp, guard, "architect", ARCHITECT_SYSTEM, prompt)
    data = extract_json(res.get("content", ""))
    if not data or not isinstance(data.get("steps"), list) or not data["steps"]:
        # One strict retry, then a safe fallback plan so file work can start.
        retry = prompt + "\n\nYour last reply was not valid plan JSON. Reply with ONLY the JSON object now."
        res = call_role(cp, guard, "architect", ARCHITECT_SYSTEM, retry, temperature=0.0)
        data = extract_json(res.get("content", ""))
    if not data or not isinstance(data.get("steps"), list) or not data["steps"]:
        data = {
            "summary": (cp.command[:600] or "Project task").strip()
            + " — inspect the repo, make the next small file changes, then check tests.",
            "steps": [
                {
                    "title": "Inspect the repository files and list the most important missing piece for the task.",
                    "explanation": "Find what already exists in the repo, so the next edits fit the current code.",
                    "substeps": ["List the main files.", "Find what is missing for the command."],
                },
                {
                    "title": "Implement that missing piece as small file changes in the repo.",
                    "explanation": "Add the missing behaviour with small, safe file edits.",
                    "substeps": ["Edit the main file.", "Connect the new code to the app."],
                },
                {
                    "title": "Run the tests or a syntax check for the changed files and fix failures.",
                    "explanation": "Make sure the new code runs and does not break old code.",
                    "substeps": ["Run the check.", "Fix any error."],
                },
                {
                    "title": "Update the docs or README for the change if needed.",
                    "explanation": "Tell users what changed and how to use it.",
                    "substeps": ["Update the README section."],
                },
            ],
            "subagents": [],
        }
    steps: list[str] = []
    details: list[dict] = []
    for item in data["steps"]:
        title, detail = _plan_step(item)
        if title:
            steps.append(title)
            details.append(detail)
    if not steps:
        raise TaskBlocked("architect plan had no steps")
    subagent_records, subagent_steps = parse_subagents(data, details)
    queue = (steps + subagent_steps)[:MAX_TOTAL_STEPS]
    summary = str(data.get("summary", "")).strip()[:2000]
    design = data.get("design")
    if design:
        summary = (summary + "\nDesign brief: " + json.dumps(design, ensure_ascii=False)).strip()
    cp.summary = summary[:4000]
    cp.notes = []
    cp.subagents = subagent_records
    cp.remaining_steps = queue
    cp.step_details = details
    cp.review_revises = 0
    cp.phase = "execute"
    cp.last_failure = None
    persist(cp, path, push_wip)
    names = ", ".join(s["name"] for s in subagent_records)
    body = f"{cp.task_id}: {cp.summary[:280] or 'plan ready'}"
    if names:
        body += f" · subagents: {names}"
    _report_activity(cp, "plan ready", f"{len(cp.remaining_steps)} steps queued · {cp.summary[:220]}")
    notify.notify("Plan ready", body, url="./#projects", kind="pipeline")


def repo_context(root: Path, step_text: str = "", max_chars: int = 15000) -> str:
    """Repo file list plus relevant file contents for the worker/reviewer."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files"], capture_output=True, text=True, timeout=30
        )
        raw_files = [f.strip() for f in proc.stdout.splitlines() if f.strip()]
    except (OSError, subprocess.TimeoutExpired):
        raw_files = []
    skip_parts = {"node_modules", ".git", "dist", "build", ".next", ".vite", "coverage", "vendor", "__pycache__"}
    files = [
        f for f in raw_files
        if not any(part in skip_parts for part in Path(f).parts)
        and Path(f).name not in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")
    ][:500]
    if not files:
        return "Repo file list: (empty repo)"
    parts = ["Repo file list:", "\n".join(files)]
    allowed_ext = (".html", ".css", ".js", ".jsx", ".mjs", ".json", ".ts", ".tsx", ".py", ".md", ".sql", ".svg")
    key_names = {
        "index.html", "styles.css", "style.css", "app.js", "main.js", "data.js", "app.css",
        "package.json", "vite.config.js", "vite.config.ts", "readme.md",
        "app.jsx", "app.tsx", "index.js", "index.jsx", "index.css", "main.jsx", "main.tsx",
    }
    haystack = (step_text or "").lower()
    ranked: list[tuple[int, str]] = []
    for rel in files:
        p = Path(rel)
        low = rel.lower()
        name = p.name.lower()
        if p.suffix.lower() not in allowed_ext:
            continue
        score = 0
        if name in key_names or low in key_names:
            score += 2
        if name in haystack or low in haystack or p.stem.lower() in haystack:
            score += 4
        if low.startswith(("src/", "frontend/src/", "app/", "pages/", "components/", "public/")):
            score += 1
        if score > 0:
            ranked.append((score, rel))
    ranked.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    budget = max_chars - len("\n".join(parts)) - 40
    picked: list[tuple[str, str]] = []
    for _score, rel in ranked[:14]:
        if budget <= 200:
            break
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if Path(rel).name == "styles.css" and "Premium base design system (starter)" in text[:400]:
            continue  # starter CSS is already described in the system prompt
        limit = min(len(text), 8000, budget)
        clipped = text[:limit] + ("\n... (truncated)" if len(text) > limit else "")
        picked.append((rel, clipped))
        budget -= len(clipped) + 30
    if picked:
        parts.append("\nRelevant file contents:")
        for rel, text in picked:
            parts.append(f"--- {rel} ---\n{text}")
    return "\n".join(parts)[:max_chars]


def do_execute(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool, test_cmd: str) -> None:
    root = workspace.workspace_root()
    if str(root) == "target" and not (root / ".git").exists():
        raise TaskBlocked("target repo is not checked out at target/")
    tok = workspace.token()
    repo = workspace.repo_name()
    branch = workspace.default_branch()
    cp.target_branch = branch
    branch_info = workspace.ensure_branch(root, branch, tok)
    if branch_info.get("error"):
        cp.notes.append(f"[workspace] branch setup warning: {branch_info['error'][:300]}")
    seed_static_starter(root, tok, branch, cp.task_id)
    uploads_text = ""
    if cp.uploads_key:
        uploads_text = _fetch_uploads(os.environ.get("GITHUB_REPOSITORY", "").strip(), cp.uploads_key)

    _report_activity(cp, "execute started", f"Working on branch {branch} · {len(cp.remaining_steps)} steps")
    while cp.remaining_steps:
        guard.check()
        if _refresh_plan(cp):
            persist(cp, path, push_wip)
            raise HandoffRequired("plan_updated", f"plan {cp.plan_id} moved to rev {cp.plan_rev}")
        step = cp.remaining_steps[0]
        agent_name, step_text = split_agent_step(step)
        detail = _step_detail(cp, step)
        if detail is None:
            _, detail = _plan_step(step_text)
            detail["step"] = step
            cp.step_details.append(detail)
        explanation = str(detail.get("explanation") or "")
        substeps = detail.setdefault("substeps", [])
        if not isinstance(substeps, list):
            substeps = []
            detail["substeps"] = substeps
        detail["status"] = "working"
        total_now = len(cp.completed_steps) + len(cp.remaining_steps)
        _report_activity(
            cp,
            "step started",
            f"{len(cp.completed_steps) + 1}/{total_now}: {step_text[:180]}"
            + (f" — {explanation[:160]}" if explanation else ""),
        )
        agent_record = None
        system = WORKER_SYSTEM
        agent_block = ""
        if agent_name:
            agent_record = next((s for s in cp.subagents if s.get("name") == agent_name), None)
            if agent_record:
                agent_record["status"] = "working"
                system = (
                    WORKER_SYSTEM
                    + f"\nYou are acting as subagent '{agent_name}' for this step. Focus only on its task."
                )
                agent_block = (
                    f"Subagent assignment:\n- Name: {agent_name}\n- Task: {agent_record.get('task', '')}\n\n"
                )
        substep_texts: list[str] = []
        for sub_idx, sub in enumerate(substeps):
            if isinstance(sub, str):
                sub = {"text": sub, "status": "pending"}
                substeps[sub_idx] = sub
            if isinstance(sub, dict):
                text = str(sub.get("text") or "").strip()
                if text:
                    substep_texts.append(text)
                sub["status"] = "working"
        parts_text = "\n".join(f"{i + 1}. {text}" for i, text in enumerate(substep_texts))
        recent = "\n---\n".join(cp.notes[-3:])[-5000:] if cp.notes else "(none)"
        focus = step_text + (" " + " ".join(substep_texts) if substep_texts else "")
        prompt = (
            f"Task command: {cp.command}\n\n"
            f"Target repository: {cp.target_repo or 'current repo'}"
            + (" (checked out at target/)" if cp.target_repo else "")
            + f"\n\nRolling summary:\n{cp.summary or '(none)'}\n\n"
            f"Recent step notes:\n{recent}\n\n"
            f"{agent_block}"
            + (f"Uploaded project files (reference):\n{uploads_text}\n\n" if uploads_text else "")
            + f"Current step:\n{step_text}\n"
            + (f"Why this step matters:\n{explanation}\n" if explanation else "")
            + (f"Step parts to complete together in this reply:\n{parts_text}\n" if parts_text else "")
            + f"\n{repo_context(root, focus, 10000)}\n\n"
            "Complete the whole step now. Reply with the JSON edit object only."
        )
        res = call_role(cp, guard, "worker", system, prompt)
        content = (res.get("content") or "").strip()
        step_model = str(res.get("model_id") or "")
        step_chars = len(content)
        step_tokens = int(res.get("tokens") or 0)
        data = extract_json(content)
        edit_keys = ("files", "edits", "deletes", "summary", "path", "content", "find", "append")
        if not (isinstance(data, dict) and any(k in data for k in edit_keys)):
            if "groq" in str(res.get("model_id") or "").lower() and step_tokens >= 3000:
                guard.sleep(60.0)
            retry_prompt = (
                prompt
                + "\n\nYour last reply was not a valid JSON edit object. It may have been cut off because it was too long. "
                "Do not call tools or run commands. You cannot read files yourself; use the repo context above. "
                "Keep this reply small: at most 2 complete files or about 15 KB of code. Never cut a file in half; "
                "later steps can add more files. Reply with ONLY the JSON edit object now."
            )
            res = call_role(cp, guard, "worker", system, retry_prompt, temperature=0.0)
            content = (res.get("content") or "").strip()
            step_chars += len(content)
            step_tokens += int(res.get("tokens") or 0)
            data = extract_json(content)
        edit_info: dict = {}
        commit_info: dict = {}
        if isinstance(data, dict) and (
            any(k in data for k in ("files", "edits", "deletes", "summary", "path", "content"))
        ):
            edit_info = workspace.apply_edits(root, data)
            if edit_info.get("changed"):
                commit_info = workspace.commit_and_push(
                    root, f"agent: {step_text[:72]} ({cp.task_id})", branch, tok, edit_info.get("changed")
                )
                if commit_info.get("pushed"):
                    cp.notes.append(
                        f"[workspace] committed {commit_info.get('commit') or '-'} to {branch}"
                    )
                elif commit_info.get("error"):
                    cp.notes.append(f"[workspace] push warning: {commit_info['error'][:200]}")
            note_body = str(data.get("summary") or "").strip()[:1500]
            if edit_info.get("changed"):
                note_body += f"\nChanged files: {', '.join(edit_info['changed'][:20])}"
            if edit_info.get("errors"):
                note_body += f"\nEdit errors: {'; '.join(edit_info['errors'][:5])}"
            if commit_info:
                note_body += f"\nCommit: {commit_info.get('commit') or '-'} pushed={commit_info.get('pushed')}"
        else:
            note_body = "No file edits applied (worker reply was not edit JSON).\n" + content[:3000]
        cp.notes.append(f"[{step}]\n{note_body[:4000]}")
        for sub in substeps:
            if isinstance(sub, dict):
                sub["status"] = "done"
        _report_activity(
            cp,
            "step worked",
            ", ".join(edit_info.get("changed") or [])[:240] or "no file changes",
        )
        edit_info = {"changed": edit_info.get("changed") or [], "errors": edit_info.get("errors") or []}
        commit_info = commit_info or {}
        if not isinstance(data, dict) or not any(k in data for k in ("files", "edits", "deletes", "summary", "path", "content")):
            # Worker did not return a usable edit object; do not mark the step done.
            raise HandoffRequired("no_edits", f"worker returned no edit JSON for step: {step_text[:120]}")
        cp.completed_steps.append(step)
        cp.remaining_steps.pop(0)
        detail["status"] = "done"
        log_entry = {
            "step": step,
            "role": "worker",
            "model_id": step_model,
            "chars": step_chars,
            "tokens": step_tokens,
        }
        if agent_name:
            log_entry["agent"] = agent_name
        cp.step_log.append(log_entry)
        if agent_record:
            agent_record["done"] = int(agent_record.get("done") or 0) + 1
            if agent_record["done"] >= int(agent_record.get("total") or 0):
                agent_record["status"] = "done"
                notify.notify(
                    f"Subagent done: {agent_name}",
                    f"{cp.task_id}: {agent_record.get('task', '')[:400]}",
                    url="./#projects",
                    kind="pipeline",
                )
        cp.files_touched = detect_files(root)
        if test_cmd:
            cp.test_status = run_tests(test_cmd, cwd=str(root))
        cp.last_failure = None
        done_bits: list[str] = []
        if edit_info.get("changed"):
            done_bits.append("changed: " + ", ".join(edit_info["changed"][:8]))
        if commit_info.get("commit"):
            done_bits.append(f"commit {str(commit_info.get('commit'))[:10]} pushed={bool(commit_info.get('pushed'))}")
        if test_cmd:
            done_bits.append(f"tests passed={cp.test_status.get('passed')}")
        _report_activity(cp, "step done", " · ".join(done_bits) or "no file changes")
        # Free-tier rate limits count tokens per minute. A short pause after a
        # big reply keeps the next step on the fast primary model.
        if "groq" in str(res.get("model_id") or "").lower():
            # The free Groq tier allows about 10k tokens per minute.
            guard.sleep(60.0 if step_tokens >= 5000 else 30.0)
        persist(cp, path, push_wip)
        if compact.should_compact(cp):
            compact.compact_checkpoint(cp)
            persist(cp, path, push_wip)
    cp.phase = "review"
    persist(cp, path, push_wip)
    _report_activity(cp, "checking site", "Running build and quality checks.")
    quality = run_quality_checks(root)
    quality_attempt = 0
    while quality.get("ran") and quality.get("passed") is False and quality_attempt < 3:
        quality_attempt += 1
        guard.check()
        err_text = str(quality.get("output_tail") or "")
        _report_activity(cp, "fixing site", f"Check failed; fix attempt {quality_attempt}: {err_text[:180]}")
        fix_prompt = (
            f"Task command: {cp.command}\n\n"
            f"Rolling summary:\n{cp.summary or '(none)'}\n\n"
            f"The build or site check failed. Fix all errors below and keep the whole site working.\n\n"
            f"Check output:\n{err_text[:3000]}\n\n"
            f"{repo_context(root, 'index.html package.json ' + err_text[:600], 10000)}\n\n"
            "Reply with the JSON edit object only. Write complete fixed files when needed."
        )
        res = call_role(
            cp, guard, "worker",
            WORKER_SYSTEM + "\nYou are fixing build and site check errors for the current task.",
            fix_prompt, temperature=0.0,
        )
        content = (res.get("content") or "").strip()
        data = extract_json(content)
        fix_changed: list[str] = []
        if isinstance(data, dict) and any(k in data for k in ("files", "edits", "deletes", "path", "content")):
            fix_info = workspace.apply_edits(root, data)
            fix_changed = fix_info.get("changed") or []
            if fix_changed:
                fix_commit = workspace.commit_and_push(
                    root, f"fix: site checks ({cp.task_id})", branch, tok, fix_changed
                )
                cp.notes.append(
                    f"[quality fix {quality_attempt}] changed: {', '.join(fix_changed[:10])} · "
                    f"commit {fix_commit.get('commit') or '-'} pushed={bool(fix_commit.get('pushed'))}"
                )
                _report_activity(cp, "site fix committed", ", ".join(fix_changed[:8])[:240])
            elif fix_info.get("errors"):
                cp.notes.append(f"[quality fix {quality_attempt}] errors: {'; '.join(fix_info['errors'][:5])}")
        cp.notes.append(
            f"[quality fix {quality_attempt}] "
            f"{str(data.get('summary') if isinstance(data, dict) else '')[:600]}"
        )
        cp.step_log.append({
            "step": f"quality fix {quality_attempt}",
            "role": "worker",
            "model_id": str(res.get("model_id") or ""),
            "chars": len(content),
            "tokens": int(res.get("tokens") or 0),
        })
        quality = run_quality_checks(root)
    if test_cmd:
        test_res = run_tests(test_cmd, cwd=str(root))
        if quality.get("ran") and quality.get("passed") is False:
            test_res["ran"] = True
            test_res["passed"] = False
            test_res["exit_code"] = test_res.get("exit_code") or 1
            test_res["output_tail"] = (
                str(quality.get("output_tail") or "") + "\n" + str(test_res.get("output_tail") or "")
            )[-1500:]
            cp.test_status = test_res
        elif not test_res.get("ran") and quality.get("ran"):
            cp.test_status = quality
        else:
            cp.test_status = test_res
    else:
        cp.test_status = quality
    if quality.get("ran") and quality.get("passed") is False:
        cp.notes.append("[quality] site check still failing: " + str(quality.get("output_tail") or "")[:800])
        _report_activity(cp, "site check failed", str(quality.get("output_tail") or "")[:240])
        cp.last_failure = {
            "phase": cp.phase,
            "type": "quality_failed",
            "message": str(quality.get("output_tail") or "site quality check failed")[:900],
            "model_id": None,
            "at": now_iso(),
        }
        persist(cp, path, push_wip)
        raise TaskBlocked(
            "Site quality check failed after fix attempts, so the task stopped before deploy: "
            + str(quality.get("output_tail") or "")[:400]
        )
    elif quality.get("ran"):
        _report_activity(cp, "site check passed", "Build and site checks passed.")
    cp.files_touched = detect_files(root)
    persist(cp, path, push_wip)
    _report_activity(cp, "execute finished", f"{len(cp.completed_steps)} steps done. Reviewer starts next.")
    persist(cp, path, push_wip)






def do_review(cp: Checkpoint, guard: GracefulStop, path: str, push_wip: bool) -> str:
    """Returns 'done', 'revise' (needs continuation), or 'blocked'."""
    guard.check()
    compact.compact_checkpoint(cp, force=True)  # rolling compaction between stages
    persist(cp, path, push_wip)

    root = workspace.workspace_root()
    repo_files = repo_context(root, "", 12000)
    prompt = (
        f"Task command: {cp.command}\n\n"
        f"Rolling summary:\n{cp.summary or '(none)'}\n\n"
        f"Completed steps:\n" + "\n".join(f"- {s}" for s in cp.completed_steps) + "\n\n"
        f"Test status: {json.dumps(cp.test_status)}\n\n"
        f"Files touched in the last step: {', '.join(cp.files_touched) or '(none)'}\n\n"
        f"Repository files (already committed to the target repo):\n{repo_files}\n\n"
        f"Latest notes:\n" + "\n---\n".join(cp.notes[-2:])[-4000:] + "\n\n"
        "Note: changes are committed during execute, so an empty 'files touched' list does not mean the repo is empty. Check the repository files above.\n"
        "Give the verdict JSON now."
    )
    _report_activity(cp, "reviewing", "Reviewer is checking the changes, tests and files.")
    res = call_role(cp, guard, "reviewer", REVIEWER_SYSTEM, prompt, temperature=0.0)
    data = extract_json(res.get("content", ""))
    if not data or data.get("verdict") not in ("approve", "revise", "reject"):
        retry = prompt + "\n\nYour last reply was empty or not valid verdict JSON. Reply with ONLY the JSON object now."
        res = call_role(cp, guard, "reviewer", REVIEWER_SYSTEM, retry, temperature=0.0)
        data = extract_json(res.get("content", ""))
    if not data or data.get("verdict") not in ("approve", "revise", "reject"):
        # Do not block a task because the reviewer model gave an empty reply.
        cp.phase = "blocked"
        cp.status = "blocked"
        cp.last_failure = {
            "phase": "review",
            "type": "review_empty",
            "message": "Reviewer reply was empty or invalid JSON; task blocked instead of deploying.",
            "model_id": None,
            "at": now_iso(),
        }
        cp.notes.append("[review] reviewer reply was empty or invalid; task blocked")
        _report_activity(cp, "review blocked", "Reviewer reply was empty or invalid JSON. Task blocked.")
        persist(cp, path, push_wip)
        return "blocked"

    verdict = data["verdict"]
    reasons = [str(r) for r in (data.get("reasons") or [])][:10]
    try:
        review_score = int(data.get("score"))
    except (TypeError, ValueError):
        review_score = None
    if review_score is not None:
        cp.notes.append(f"[review] score {review_score}/10")
    cp.step_log.append({"step": "review", "role": "reviewer", "model_id": str(res.get("model_id") or ""), "chars": len(res.get("content") or ""), "tokens": int(res.get("tokens") or 0)})

    if verdict == "approve":
        tok = workspace.token()
        repo = workspace.repo_name()
        if cp.target_branch and tok and repo and (str(root) == "." or (root / ".git").exists()):
            # Changes are already committed to the default branch during execute.
            cp.notes.append(f"[review] approved; committed to {cp.target_branch}")
        cp.last_failure = None
        cp.review_revises = 0
        if _auto_continue():
            cp.cycle_count += 1
            if _max_chain() > 0 and cp.chain_seq >= _max_chain():
                _block_chain_limit(cp, path, push_wip, f"continuous loop reached chain cap {_max_chain()}")
                return "blocked"
            cp.chain_seq += 1
            cp.phase = "plan"
            cp.status = "handed_off"
            cp.completed_steps = []
            cp.remaining_steps = []
            cp.subagents = []
            cp.step_details = []
            cp.notes = []
            cp.files_touched = []
            cp.test_status = {"ran": False, "passed": None, "exit_code": None, "output_tail": ""}
            note = (
                f"\nCycle {cp.cycle_count} committed to {cp.target_branch or 'main'}. "
                "Start the next cycle: inspect the repo and plan the next useful improvements."
            )
            cp.summary = (cp.summary + note)[:7500]
            save_checkpoint(cp, path)
            record = flush_checkpoint(cp, reason="cycle_done", dispatch=push_wip and _can_dispatch())
            notify.notify(
                "Cycle done",
                f"{cp.task_id}: cycle {cp.cycle_count} finished, committed to {cp.target_branch or 'main'}. Next cycle is starting.",
                url="./#projects",
                kind="pipeline",
            )
            return "cycle"
        cp.phase = "done"
        cp.status = "done"
        _report_activity(cp, "review approved", "Task finished. Next step: finalize and deploy.")
        persist(cp, path, push_wip)
        return "done"

    if verdict == "revise":
        steps = [str(s).strip() for s in (data.get("remaining_steps") or []) if str(s).strip()][:3]
        done_keys = {s.strip().lower() for s in cp.completed_steps}
        pending_keys = {s.strip().lower() for s in cp.remaining_steps}
        new_steps = [s for s in steps if s.strip().lower() not in done_keys and s.strip().lower() not in pending_keys]
        cp.review_revises = int(getattr(cp, "review_revises", 0) or 0) + 1
        # Stop repeated revise loops: keep going only for new work and only up
        # to a small cap, then finish so the task can deploy.
        if not new_steps or cp.review_revises >= MAX_REVIEW_REVISES:
            # Do not mark a low-quality site as done. Block so the task stops
            # honestly instead of deploying an empty or broken site.
            cp.phase = "blocked"
            cp.status = "blocked"
            cp.last_failure = {
                "phase": "review",
                "type": "review_low_score",
                "message": "Reviewer score too low and no further revise steps available: "
                + ("; ".join(reasons)[:400] or "no new steps"),
                "model_id": None,
                "at": now_iso(),
            }
            _report_activity(
                cp,
                "review blocked",
                "Stopped repeated requests and blocked the task: "
                + ("; ".join(reasons)[:240] or "no new steps"),
            )
            persist(cp, path, push_wip)
            return "blocked"
        if _max_chain() > 0 and cp.chain_seq >= _max_chain():
            _block_chain_limit(cp, path, push_wip, f"revise requested after {cp.chain_seq} continuations (max {_max_chain()})")
            return "blocked"
        cp.phase = "execute"
        cp.remaining_steps = new_steps
        kept = [d for d in cp.step_details if isinstance(d, dict) and d.get("step") in cp.completed_steps]
        for new_step in new_steps:
            title, detail = _plan_step({
                "title": new_step,
                "explanation": "Reviewer asked for this change: " + ("; ".join(reasons)[:400] or "changes requested"),
                "substeps": [],
            })
            if title:
                kept.append(detail)
        cp.step_details = kept
        cp.summary = (cp.summary + "\nReviewer revise requests: " + "; ".join(reasons))[:6000]
        cp.chain_seq += 1
        _report_activity(cp, "review: changes requested", "; ".join(reasons)[:300] or "reviewer asked for changes")
        persist(cp, path, push_wip)
        return "revise"

    cp.status = "blocked"
    _report_activity(cp, "review stopped", "; ".join(reasons)[:300] or f"reviewer verdict: {verdict}")
    cp.last_failure = {
        "phase": "review",
        "type": f"reviewer_{verdict}",
        "message": "; ".join(reasons)[:900] or "no reason given",
        "model_id": str(res.get("model_id") or ""),
        "at": now_iso(),
    }
    persist(cp, path, push_wip)
    return "blocked"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.run_task")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--stage", required=True, choices=["plan", "execute", "review", "auto"])
    parser.add_argument("--soft-limit-minutes", type=float, default=240.0)
    parser.add_argument("--test-cmd", default=os.environ.get("PIPELINE_TEST_CMD", ""))
    parser.add_argument("--no-wip", action="store_true", help="do not push checkpoints to the WIP branch")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    push_wip = not args.no_wip
    cp = load_checkpoint(args.checkpoint)
    # A stage can resume at a later phase than its own; only act when the phase matches.
    stage_phase = {"plan": "plan", "execute": "execute", "review": "review"}.get(args.stage, cp.phase)
    stage_for = {"plan": "plan", "execute": "execute", "review": "review"}.get(args.stage, cp.phase)

    def finish(handed_off: bool, status: str | None = None) -> int:
        values = {
            "handed_off": "true" if handed_off else "false",
            "phase": cp.phase,
            "status": status or cp.status,
            "task_id": cp.task_id,
        }
        write_github_outputs(values)
        print(json.dumps(values))
        return 0

    with GracefulStop(args.soft_limit_minutes * 60) as guard:
        try:
            if cp.phase != stage_phase and not (cp.phase in ("done", "blocked")):
                print(f"stage {args.stage}: phase is {cp.phase}, nothing to do")
                return finish(False)

            if cp.phase == "plan" and stage_for == "plan":
                do_plan(cp, guard, args.checkpoint, push_wip)
            elif cp.phase == "execute" and stage_for == "execute":
                do_execute(cp, guard, args.checkpoint, push_wip, args.test_cmd)
            elif cp.phase == "review" and stage_for == "review":
                outcome = do_review(cp, guard, args.checkpoint, push_wip)
                if outcome == "revise":
                    cp.status = "handed_off"
                    save_checkpoint(cp, args.checkpoint)
                    flush_checkpoint(cp, reason="review_revise", dispatch=push_wip and _can_dispatch())
                    return finish(True)
                if outcome == "cycle":
                    return finish(True)
                if outcome == "paused":
                    return finish(False, "paused")
                return finish(False, "done" if outcome == "done" else "blocked")

            # Stage finished cleanly: persist and push WIP snapshot (best effort).
            persist(cp, args.checkpoint, push_wip)
            return finish(False)

        except HandoffRequired as stop:
            # Rate limit or quota from every provider: pause with backoff and let
            # scheduled_tick (orchestrator.resume) start the next try later.
            if stop.reason == "rate_limit_or_quota":
                cp.quota_failures += 1
                minutes = min(30 * (2 ** (cp.quota_failures - 1)), 360)
                record = _pause_task(
                    cp, args.checkpoint, push_wip, minutes, stop.reason, stop.detail or stop.reason
                )
                print(json.dumps({"paused": record, "paused_until": cp.paused_until}, indent=2), file=sys.stderr)
                return finish(False, "paused")

            if _max_chain() > 0 and cp.chain_seq >= _max_chain():
                _block_chain_limit(
                    cp, args.checkpoint, push_wip,
                    f"continuation cap {_max_chain()} reached ({stop.reason})",
                )
                return finish(False, "blocked")

            # Graceful stop: flush state and dispatch the next job with the exact reference.
            cp.status = "handed_off"
            cp.chain_seq += 1
            cp.last_failure = {
                "phase": cp.phase,
                "type": stop.reason,
                "message": stop.detail[:900] or stop.reason,
                "model_id": None,
                "at": now_iso(),
            }
            save_checkpoint(cp, args.checkpoint)
            record = flush_checkpoint(
                cp, reason=stop.reason, dispatch=push_wip and _can_dispatch(), detail=stop.detail
            )
            print(json.dumps({"handoff": record}, indent=2), file=sys.stderr)
            if not record.get("dispatched") and push_wip:
                print("error: continuation dispatch failed; checkpoint saved locally only", file=sys.stderr)
            notify.notify(
                "Task continued",
                f"{cp.task_id} saved at {cp.phase} ({stop.reason}). It will continue automatically when the next job starts.",
                url="./#projects",
                kind="pipeline",
            )
            return finish(record.get("dispatched", False))

        except TaskBlocked as exc:
            cp.status = "blocked"
            blocked_text = str(exc).lower()
            failure_type = "task_blocked"
            if "quality check failed" in blocked_text:
                failure_type = "quality_failed"
            elif "cancelled" in blocked_text:
                failure_type = "cancelled"
            cp.last_failure = {
                "phase": cp.phase,
                "type": failure_type,
                "message": str(exc)[:900],
                "model_id": None,
                "at": now_iso(),
            }
            persist(cp, args.checkpoint, push_wip)
            print(f"task blocked: {exc}", file=sys.stderr)
            notify.notify(
                "Task blocked",
                f"{cp.task_id} stopped at {cp.phase}: {str(exc)[:300]}",
                url="./#projects",
                kind="pipeline",
            )
            return finish(False, "blocked")

        except Exception as exc:  # noqa: BLE001 - never crash-loop; record and stop
            cp.status = "blocked"
            cp.last_failure = {
                "phase": cp.phase,
                "type": f"unexpected_{type(exc).__name__}",
                "message": str(exc)[:900],
                "model_id": None,
                "at": now_iso(),
            }
            persist(cp, args.checkpoint, push_wip)
            print(f"unexpected error, task blocked: {exc}", file=sys.stderr)
            return finish(False, "blocked")


def _can_dispatch() -> bool:
    return bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"))


if __name__ == "__main__":
    raise SystemExit(main())
