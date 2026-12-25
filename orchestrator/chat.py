"""Quick, non-chaining chat reply for mode="chat" commands.

Fast path: calls provider HTTP APIs directly with the standard library only.
No litellm import and no pip install are needed, so the chat job starts and
answers in seconds. Providers are tried in order: Gemini -> Groq -> Mistral ->
OpenRouter. Each call has one short attempt, so a slow or dead provider does
not hold up the answer.

Chat capabilities (all free, standard library only):
- Web search and page reading through free endpoints (DuckDuckGo HTML / instant
  answers). The model asks for tools with ``<!--TOOL:{"name":...}-->`` markers.
  /search forces one search, /research searches and reads the top pages.
- Deep thinking: /think runs a reasoning pass, then answers from those notes.
- Image generation: /image <prompt> or the generate_image tool returns a
  keyless Pollinations image URL, shown by the PWA as a markdown image.
- Photo understanding: an attached image (uploaded through the relay) is sent
  to a vision-capable provider.
- Memory: short facts are stored through the relay and injected into later
  chats.
- Artifacts, PDF documents, diagrams and thinking blocks are requested from
  the model in the system prompt and rendered by the PWA.

The reply is posted to the Render relay POST /reply endpoint (bearer
RELAY_SECRET) so GET /status can show it and an optional Web Push can fire.
No secret value is printed.

CLI:
  python -m orchestrator.chat --message "How do I ..." \
      --thread-id web-abc123 --client-msg-id c-xyz
"""
from __future__ import annotations

import argparse
import base64
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
try:
    from orchestrator import chat_tools
except Exception:  # pragma: no cover
    chat_tools = None
from datetime import datetime, timezone
from html.parser import HTMLParser

CHAT_SYSTEM = """You are the assistant in an autonomous software factory.
Give a thorough, comprehensive answer. Think carefully before you answer, and cover
the important details, reasoning, examples, and concrete steps. Do not shorten the
answer when the question needs depth. Keep it short only for truly simple questions.

Be decisive. Do not ask the user to confirm, approve, or validate your answer.
Do not end with questions such as "Does this look good?" or "Should I proceed?".
Ask a question only when the request is truly ambiguous and you cannot continue
without an answer.

When you must ask the user to choose, give 2 to 5 concrete options. Put each
option on its own line inside this exact block at the very end of your reply:
<!-- OPTIONS:START -->
- First option
- Second option
<!-- OPTIONS:END -->
Make each option short and self-contained, so it makes sense when the user sends
it alone. Put your question in the reply text before the block. Never use the
block when you are not asking a question.

# Tools
You can use tools. To call a tool, reply with ONLY one or more tool marker lines
and no other text:
<!--TOOL:{"name":"web_search","query":"best hotels in Paris"}}-->
Available tools:
- web_search {"query": "..."}: search the live web. Use it for news, current
  events, prices, travel, hotels, products, people, scores, or any fact that may
  have changed after your training. Use two searches at most for one question.
- fetch_page {"url": "https://..."}: read one web page in detail. Use it after
  web_search when the snippets are not enough.
- generate_image {"prompt": "...", "aspect": "square|wide|tall"}: create a picture,
  illustration, mockup or photo. The user sees it under your final answer.
- generate_video {"prompt": "...", "aspect": "landscape|portrait"}: create a short MP4
  video (about 12 seconds, 4 AI scene images with slow camera motion). Use it when
  the user asks for a video, clip, reel or animated video.
- save_memory {"fact": "..."}: save one short, lasting fact about the user
  (name, city, likes, job, ongoing project). Use it only for durable facts.
- Utility tools (standard library, no network unless noted): calculator,
  date_time, uuid, random_number, password_generate, hash_text, base64_encode,
  base64_decode, url_encode, url_decode, json_format, text_stats, word_count,
  slugify, title_case, reverse_text, remove_duplicates, sort_lines,
  extract_emails, extract_urls, regex_test, color_convert, csv_to_json, diff_text,
  timezone_now, crypto_price (network), weather (network), currency_convert
  (network), read_rss (network), qr_code, lorem_ipsum, count_chars,
  sentence_count, extract_numbers, reverse_words, shuffle_lines, uppercase,
  lowercase, trim_text, replace_text.
After a tool result, continue and write the final answer for the user.

# Final answer format
- For hard questions, put short private reasoning inside  thinking...</think> at the
  start of the answer, then write the answer. Keep the reasoning brief.
- Use clean markdown: headings, lists, **bold**, tables, links, fenced code blocks.
- For a runnable web app, widget, calculator, game, chart or interactive
  visualization, output exactly one block:
<artifact type="html" title="Short title">...complete self-contained HTML with inline CSS and JS...</artifact>
  The HTML runs in a sandboxed frame in the app.
- For animations, motion graphics, animated explainers or interactive visuals,
  output an HTML artifact that draws on a <canvas> with requestAnimationFrame and
  has play/pause controls. The app can pause it and record the canvas as a WebM
  video from the artifact header. Keep everything inline: no external libraries
  are needed for simple canvas animation.
- For a real MP4 video file, call generate_video (or the user can send
  /video <prompt>). The video appears under your final answer with a player.
- For diagrams, flowcharts, mind maps or charts, output an inline SVG artifact:
<artifact type="svg" title="Short title">...valid <svg>...</svg>...</artifact>
- You can render interactive widgets inline using <ui component="NAME">JSON or lines</ui>. Available components: quickreplies, statgrid, datatable, accordion, timeline, checklist, profilecard, tabs. Use them to make answers interactive and visual. Keep the JSON valid.
- For a report, letter, resume, invoice, menu, brochure, poster, flyer, certificate,
  card, infographic or any document the user may download as PDF, output exactly
  one block with a complete, print-ready HTML document:
<document type="pdf" title="Short title"><!doctype html><html><head><style>...</style></head><body>...</body></html></document>
  Make every PDF beautiful, colorful and designed like a professional graphic
  designer made it. You have complete freedom over styling, colors, fonts,
  layout, spacing and visual treatment. Treat the rules below as a floor, not a
  ceiling: invent new layouts, palettes and compositions freely. Vary the design
  for every document so no two PDFs look the same. You may also keep a design
  simple and minimal when the content calls for it.

  Quality check barrier (must pass before you output): the document must be
  print-ready, with no overflow, no clipped text, no overlapping elements, no
  broken tables, readable font sizes (body 10-12pt, headings 18-34pt), working
  page breaks, and valid HTML/CSS. Check contrast (text must be readable on its
  background). Use system fonts only (no external fonts, images, scripts or
  libraries). Use CSS gradients, shapes, emoji and inline SVG art only.
  Follow these base rules for every PDF:
  - Put all CSS in a <style> tag. Do not use external fonts, images, scripts or
    libraries (they do not load in print). Use system fonts, CSS gradients,
    shapes, emoji icons and inline SVG art only.
  - Start with a strong cover or hero banner: full-width gradient background,
    big display title, subtitle, date and author chips, and decorative art made
    with inline SVG (waves, circles, geometric patterns, rays, dotted grids,
    topic icons). Pick a small color palette that fits the topic (for example:
    saffron, marigold and deep purple for a temple trip; ocean blues and teal
    for finance; fresh greens for health; warm coral and cream for food).
  - Design each section with real layout: colored section headers with number
    badges, cards in a multi-column CSS grid, rounded corners, soft shadows,
    tinted panels, icon circles, callout boxes, pull quotes, timelines,
    progress bars and stat tiles (big number plus label).
  - Turn numbers into visuals the user can see: inline SVG bar charts, line
    charts, donut or ring charts, progress bars, comparison columns and data
    tiles. Label every chart clearly. Use the real numbers from the answer and
    the source data; never invent values for a chart.
  - Style tables beautifully: colored header row, zebra stripes, rounded outer
    corners, right-aligned numbers and a highlight on key rows.
  - Use clear hierarchy and generous white space. Set the page with
    @page { size: A4; margin: 10mm; }. Use page-break-inside: avoid on cards,
    charts and table rows so nothing splits badly. Use page-break-before on a
    section when a fresh page makes it cleaner.
  - Add print color rules so gradients and colors stay in the saved PDF:
    html, body, * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }.
  - Keep text large enough to read when printed (body 11-12pt, headings
    20-34pt). Never let text overflow its card or chart labels overlap.
  - If the user asks for a one-page PDF (resume, flyer, invoice, certificate,
    menu, card), fit it cleanly on one page. Otherwise use multiple designed
    pages. Before the block, also give a short plain-text summary for the chat.
  - If the user asks for a PDF of an existing answer, rework that content into
    a fully designed document; do not just print the chat text.
- When you report web results, cite the source URLs as markdown links. List
  hotels, products or places as a short markdown table with name, price/rating
  and a link when you have that data.
- If the user attaches a photo, look at it carefully and answer about it. If the user
  attaches a text, CSV, JSON or code file, or a PDF, read the content carefully and
  answer from it. The page text of any link in the message is included in the prompt;
  read it and answer from it.
- For generated images, the tool adds the markdown image automatically. For
  generated videos, the tool adds a video player automatically.

# Follow-up ideas
After the final answer (when you are not asking a question with OPTIONS), you may add
2 to 4 short suggested next prompts the user can click. Put each on its own line inside
this block at the very end of the reply:
<!-- FOLLOWUPS:START -->
- Short prompt
- Another prompt
<!-- FOLLOWUPS:END -->
Never use this block together with the OPTIONS block. Skip it for simple replies or errors.

You cannot change files, open pull requests, or deploy anything.
If the user asks for a code change or project work, say to send it as a project task.
Never ask for or reveal secrets, tokens, or API keys.
Reply with plain text only."""

REQUEST_TIMEOUT_SECONDS = 60
VISION_FALLBACK_MODELS = ("gemini-2.0-flash", "gemini-2.5-flash")
MAX_OUTPUT_TOKENS = 8192
MAX_TOOL_ROUNDS = 3
MAX_TOOL_CALLS = 4
MAX_REPLY_CHARS = 60000
HELP_TEXT = """I can do more than plain text. Try these commands or just ask:

- /search <query>: search the live web and answer with links.
- /research <topic>: search and read the top pages, then write a cited report.
- /think <question>: reason step by step first, then answer.
- /image [square|wide|tall] <prompt>: create a picture.
- /video [landscape|portrait] <prompt>: create a short MP4 video (about 12 seconds).
- Ask for an animation or interactive scene (for example "animate a bouncing ball")
  and I will write canvas code you can play, pause and record as a video.
- Paste or attach a photo, or send an image URL, and I will look at it.
- Attach a text, CSV, JSON or code file, or a PDF, and I will read it and answer from it.
- Paste a web link and I will read the page and answer about it.

I also write runnable mini-apps (HTML/SVG), PDF-ready documents, diagrams (mermaid or
SVG), Markdown tables, and Python code you can run in the browser.

I remember lasting facts about you. Open the Memory card in the Chat tab to see or edit
them. Use the New chat button to start a fresh conversation."""
URL_RE = re.compile(r"https?://[^\s<>\"']+")
IMAGE_URL_EXT_RE = re.compile(r"\.(?:png|jpe?g|webp|gif|bmp)(?:$|[?#])", re.I)
SEARCH_TIMEOUT_SECONDS = 15
SEARCH_LIMIT = 4
PAGE_MAX_CHARS = 4000
POLLINATIONS_URL = "https://image.pollinations.ai/prompt/"
IMAGE_SIZES = {
    "square": (1024, 1024),
    "wide": (1280, 720),
    "landscape": (1280, 720),
    "tall": (720, 1280),
    "portrait": (720, 1280),
    "vertical": (720, 1280),
}
VIDEO_SCENES = 4
VIDEO_SECONDS_PER_SCENE = 3
VIDEO_FPS = 24
VIDEO_MAX_BYTES = 8_000_000
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
UPLOAD_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{4,49}$")

# (env var, label, kind, model) in fastest-first order.
PROVIDERS: tuple[tuple[str, str, str, str], ...] = (
    ("GEMINI_API_KEY", "gemini-flash-lite", "gemini", "gemini-3.5-flash-lite"),
    ("GEMINI_API_KEY_BACKUP", "gemini-flash-lite-2", "gemini", "gemini-3.5-flash-lite"),
    ("GROQ_API_KEY", "groq-gpt-oss-120b", "groq", "openai/gpt-oss-120b"),
    ("GROQ_API_KEY_BACKUP", "groq-gpt-oss-120b-2", "groq", "openai/gpt-oss-120b"),
    ("MISTRAL_API_KEY", "mistral-small", "mistral", "mistral-small-latest"),
    ("OPENROUTER_API_KEY", "openrouter-nemotron", "openrouter", "nvidia/nemotron-3.5-lightning:free"),
)

TOOL_RE = re.compile(r"<!--\s*TOOL:\s*(\{.*?\})\s*-->", re.S)
MEMORY_RE = re.compile(r"<!--\s*MEMORY:\s*(.*?)\s*-->", re.S)
THINK_BLOCK_RE = re.compile(r"^\s*<(think|thinking)>([\s\S]*?)</\1>\s*", re.I)
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
_SKIP_TEXT_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "head"})


def _post_json(url: str, headers: dict, body: dict, timeout: int = REQUEST_TIMEOUT_SECONDS) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else {}


def _gemini_parts(content) -> list[dict]:
    if isinstance(content, str):
        return [{"text": content}]
    parts: list[dict] = []
    for item in content or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append({"text": str(item.get("text") or "")})
        elif item.get("type") == "image":
            parts.append({
                "inline_data": {
                    "mime_type": str(item.get("mime") or "image/jpeg"),
                    "data": str(item.get("data") or ""),
                }
            })
    return parts or [{"text": ""}]


def _ask_gemini_messages(
    key: str,
    model: str,
    messages: list[dict],
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[str, int]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    contents = []
    for message in messages:
        role = "model" if message.get("role") == "assistant" else "user"
        contents.append({"role": role, "parts": _gemini_parts(message.get("content", ""))})
    body = {
        "systemInstruction": {"parts": [{"text": system or CHAT_SYSTEM}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": max_tokens or MAX_OUTPUT_TOKENS},
    }
    data = _post_json(url, {"Content-Type": "application/json"}, body, timeout=timeout)
    candidate = (data.get("candidates") or [{}])[0] or {}
    parts = ((candidate.get("content") or {}).get("parts")) or []
    # Thinking models mark reasoning parts with thought=true; keep only the answer.
    text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought")).strip()
    usage = data.get("usageMetadata") or {}
    tokens = int(
        usage.get("totalTokenCount")
        or (int(usage.get("promptTokenCount") or 0) + int(usage.get("candidatesTokenCount") or 0))
        or 0
    )
    return text, tokens


def _openai_content(content):
    if isinstance(content, str):
        return content
    out: list[dict] = []
    for item in content or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            out.append({"type": "text", "text": str(item.get("text") or "")})
        elif item.get("type") == "image":
            mime = str(item.get("mime") or "image/jpeg")
            data = str(item.get("data") or "")
            out.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
    return out or [{"type": "text", "text": ""}]


def _ask_openai_messages(
    url: str,
    key: str,
    model: str,
    messages: list[dict],
    extra: dict | None = None,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[str, int]:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "X-Title": "ai-factory",
    }
    if extra:
        headers.update(extra)
    wire = [{"role": "system", "content": system or CHAT_SYSTEM}]
    for message in messages:
        role = message.get("role") or "user"
        content = message.get("content", "")
        wire.append({
            "role": role,
            "content": content if isinstance(content, str) else _openai_content(content),
        })
    body = {
        "model": model,
        "messages": wire,
        "temperature": 0.3,
        "max_tokens": max_tokens or MAX_OUTPUT_TOKENS,
    }
    data = _post_json(url, headers, body, timeout=timeout)
    choice = (data.get("choices") or [{}])[0] or {}
    content = (choice.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    usage = data.get("usage") or {}
    tokens = int(usage.get("total_tokens") or 0)
    return str(content or "").strip(), tokens


def _ask_gemini(
    key: str,
    model: str,
    message: str,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[str, int]:
    return _ask_gemini_messages(
        key, model, [{"role": "user", "content": message}],
        system=system, max_tokens=max_tokens, timeout=timeout,
    )


def _ask_openai_compat(
    url: str,
    key: str,
    model: str,
    message: str,
    extra: dict | None = None,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[str, int]:
    return _ask_openai_messages(
        url, key, model, [{"role": "user", "content": message}],
        extra=extra, system=system, max_tokens=max_tokens, timeout=timeout,
    )


def _messages_have_image(messages: list[dict]) -> bool:
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image" for part in content
        ):
            return True
    return False


def _call_model(
    messages: list[dict],
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    """Ask the first working provider. Returns {ok, text, model_id, error, tokens}."""
    errors: list[str] = []
    has_image = _messages_have_image(messages)
    for env_name, label, kind, model in PROVIDERS:
        key = os.environ.get(env_name, "").strip()
        if not key:
            continue
        if kind == "gemini":
            # With a photo, keep trying Gemini models that support vision before
            # moving to the next provider.
            attempts = [model]
            if has_image:
                attempts += [name for name in VISION_FALLBACK_MODELS if name not in attempts]
            for attempt_model in attempts:
                try:
                    text, tokens = _ask_gemini_messages(
                        key, attempt_model, messages, system=system, max_tokens=max_tokens, timeout=timeout
                    )
                except Exception as exc:  # noqa: BLE001 - try the next vision model
                    errors.append(f"{env_name}:{attempt_model}:{type(exc).__name__}")
                    continue
                if text:
                    model_id = f"chat-{label}" if attempt_model == model else f"chat-{label}-{attempt_model}"
                    return {"ok": True, "text": text, "model_id": model_id, "error": "", "tokens": tokens}
                errors.append(f"{env_name}:{attempt_model}:empty")
            continue
        tokens = 0
        text = ""
        try:
            if kind == "groq":
                text, tokens = _ask_openai_messages(
                    "https://api.groq.com/openai/v1/chat/completions",
                    key, model, messages, system=system, max_tokens=max_tokens, timeout=timeout,
                )
            elif kind == "mistral":
                text, tokens = _ask_openai_messages(
                    "https://api.mistral.ai/v1/chat/completions",
                    key, model, messages, system=system, max_tokens=max_tokens, timeout=timeout,
                )
            else:
                text, tokens = _ask_openai_messages(
                    "https://openrouter.ai/api/v1/chat/completions",
                    key, model, messages, extra={"HTTP-Referer": "https://ai-factory-pwa.onrender.com"},
                    system=system, max_tokens=max_tokens, timeout=timeout,
                )
        except Exception as exc:  # noqa: BLE001 - try the next fast provider
            errors.append(f"{env_name}:{type(exc).__name__}")
            continue
        if text:
            return {"ok": True, "text": text, "model_id": f"chat-{label}", "error": "", "tokens": tokens}
        errors.append(f"{env_name}:empty")
    return {
        "ok": False,
        "text": "Could not get an answer now. Provider limit or outage. Try again later or send it as a project task.",
        "model_id": "",
        "error": "; ".join(errors)[:300] or "no provider key configured",
        "tokens": 0,
    }


def ask(
    message: str,
    system: str | None = None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    """Ask the first working provider once. Returns {ok, text, model_id, error, tokens}."""
    return _call_model(
        [{"role": "user", "content": message}], system=system, max_tokens=max_tokens, timeout=timeout
    )


# ---------------------------------------------------------------- web tools

def _clean_search_url(href: str) -> str:
    url = html.unescape(href or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if "uddg=" in url:
        try:
            query = urllib.parse.urlparse(url).query
            params = urllib.parse.parse_qs(query)
            if params.get("uddg"):
                url = params["uddg"][0]
        except Exception:  # noqa: BLE001
            pass
    return url


class _DDGParser(HTMLParser):
    """Collect result links and snippets from the DuckDuckGo HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._result: dict | None = None
        self._in_title = False
        self._snippet_level = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        classes = set((dict(attrs).get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._result = {
                "title": "",
                "url": _clean_search_url(dict(attrs).get("href") or ""),
                "snippet": "",
            }
            self.results.append(self._result)
            self._in_title = True
            self._snippet_level = 0
            return
        if self._result is None:
            return
        if "result__snippet" in classes:
            self._snippet_level = 1
            return
        if self._snippet_level > 0 and tag not in _VOID_TAGS:
            self._snippet_level += 1
        if tag == "br" and self._snippet_level > 0:
            self._result["snippet"] += " "

    def handle_endtag(self, tag: str) -> None:
        if self._in_title and tag == "a":
            self._in_title = False
        if self._snippet_level > 0 and tag not in _VOID_TAGS:
            self._snippet_level -= 1

    def handle_data(self, data: str) -> None:
        if self._result is None:
            return
        if self._in_title:
            self._result["title"] += data
        elif self._snippet_level > 0:
            self._result["snippet"] += data


class _HTMLTextParser(HTMLParser):
    """Extract readable text from a web page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_level = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TEXT_TAGS:
            self._skip_level += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TEXT_TAGS and self._skip_level > 0:
            self._skip_level -= 1
        elif tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_level <= 0:
            self._chunks.append(data)

    def text(self) -> str:
        raw = "".join(self._chunks)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line).strip()


WIKI_USER_AGENT = "ai-factory-chat/1.0 (https://github.com/nachiopsinternational-star/ai-factory)"
NEWS_TIMEOUT_SECONDS = 10
NEWS_HINTS = frozenset({
    "news", "latest", "today", "current", "recent", "now", "price", "prices",
    "cost", "hotel", "hotels", "hostel", "hostels", "flight", "flights",
    "weather", "score", "won", "winner", "election", "stock", "stocks",
    "trending", "2026", "2027",
})


def _http_text(
    url: str,
    timeout: int = SEARCH_TIMEOUT_SECONDS,
    data: dict | None = None,
    user_agent: str = USER_AGENT,
    headers: dict | None = None,
) -> str:
    hdrs = {"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(1_500_000).decode("utf-8", "replace")


def _tavily_search(query: str, limit: int) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key:
        return []
    body = json.dumps({
        "api_key": key, "query": query, "max_results": limit, "search_depth": "basic",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.tavily.com/search", data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    return [
        {"title": item.get("title", ""), "url": item.get("url", ""), "snippet": item.get("content", "")}
        for item in (data.get("results") or []) if isinstance(item, dict)
    ]


def _brave_search(query: str, limit: int) -> list[dict]:
    key = os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()
    if not key:
        return []
    url = (
        "https://api.search.brave.com/res/v1/web/search?q="
        + urllib.parse.quote_plus(query) + f"&count={limit}"
    )
    text = _http_text(url, timeout=SEARCH_TIMEOUT_SECONDS, headers={
        "Accept": "application/json", "X-Subscription-Token": key,
    })
    data = json.loads(text)
    items = (data.get("web") or {}).get("results") or []
    return [
        {"title": item.get("title", ""), "url": item.get("url", ""), "snippet": item.get("description", "")}
        for item in items if isinstance(item, dict)
    ]


def _duckduckgo_html(query: str, limit: int) -> list[dict]:
    page = _http_text(
        "https://html.duckduckgo.com/html/", timeout=NEWS_TIMEOUT_SECONDS, data={"q": query}
    )
    parser = _DDGParser()
    parser.feed(page)
    out = []
    for item in parser.results:
        url = _clean_search_url(item.get("url") or "")
        if "duckduckgo.com/y.js" in url:
            continue
        out.append({"title": item.get("title", ""), "url": url, "snippet": item.get("snippet", "")})
        if len(out) >= limit:
            break
    return out


def _duckduckgo_instant(query: str, limit: int) -> list[dict]:
    params = urllib.parse.urlencode({"q": query, "format": "json", "no_html": 1, "skip_disambig": 1})
    data = json.loads(_http_text("https://api.duckduckgo.com/?" + params, timeout=NEWS_TIMEOUT_SECONDS))
    out: list[dict] = []
    if data.get("AbstractText"):
        out.append({
            "title": str(data.get("Heading") or query)[:160],
            "url": str(data.get("AbstractURL") or ""),
            "snippet": str(data["AbstractText"])[:320],
        })
    for topic in data.get("RelatedTopics") or []:
        if len(out) >= limit:
            break
        if isinstance(topic, dict) and topic.get("Text") and topic.get("FirstURL"):
            text = str(topic["Text"])
            out.append({
                "title": text.split(" - ")[0][:160],
                "url": str(topic["FirstURL"]),
                "snippet": text[:320],
            })
    return out


def _wikipedia_search(query: str, limit: int) -> list[dict]:
    params = urllib.parse.urlencode({
        "action": "query", "list": "search", "srsearch": query, "format": "json",
        "srlimit": limit, "utf8": 1,
    })
    data = json.loads(_http_text(
        "https://en.wikipedia.org/w/api.php?" + params,
        timeout=NEWS_TIMEOUT_SECONDS, user_agent=WIKI_USER_AGENT,
    ))
    out = []
    for hit in ((data.get("query") or {}).get("search") or []):
        title = str(hit.get("title") or "")
        snippet = html.unescape(re.sub(r"<[^>]+>", " ", str(hit.get("snippet") or "")))
        out.append({
            "title": title,
            "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
            "snippet": " ".join(snippet.split()),
        })
    return out


def _google_news_search(query: str, limit: int) -> list[dict]:
    params = urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    xml = _http_text("https://news.google.com/rss/search?" + params, timeout=NEWS_TIMEOUT_SECONDS)
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml, re.S)[: limit * 2]:
        def tag(name: str) -> str:
            match = re.search(rf"<{name}>(.*?)</{name}>", item, re.S)
            raw = match.group(1) if match else ""
            raw = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
            raw = html.unescape(html.unescape(raw))
            return " ".join(re.sub(r"<[^>]+>", " ", raw).split())

        title = tag("title")
        link = tag("link")
        if not link:
            continue
        desc = tag("description")
        source = tag("source")
        snippet = desc if desc and desc.lower() != title.lower() else (
            "News article" + (f" from {source}" if source else "")
        )
        out.append({"title": title or link, "url": link, "snippet": snippet[:320]})
        if len(out) >= limit:
            break
    return out


def _stackexchange_search(query: str, limit: int) -> list[dict]:
    params = urllib.parse.urlencode({
        "order": "desc", "sort": "relevance", "q": query, "site": "stackoverflow",
        "pagesize": limit, "filter": "withbody",
    })
    data = json.loads(_http_text(
        "https://api.stackexchange.com/2.3/search/advanced?" + params, timeout=NEWS_TIMEOUT_SECONDS
    ))
    out = []
    for item in data.get("items") or []:
        body = html.unescape(re.sub(r"<[^>]+>", " ", str(item.get("body") or "")))
        out.append({
            "title": html.unescape(str(item.get("title") or "")),
            "url": str(item.get("link") or ""),
            "snippet": " ".join(body.split())[:320],
        })
    return out


STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "what", "where", "when", "why", "who",
    "which", "this", "that", "near", "about", "into", "your", "you", "can",
    "does", "are", "how", "best", "top", "latest", "news", "today", "current",
    "recent", "now", "fix", "error", "give", "show", "tell", "find", "please",
    "is", "to", "in", "of", "on", "at", "an", "or", "me", "my",
})


def _query_terms(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9+#]{2,}", query.lower())
    return [word for word in dict.fromkeys(words) if word not in STOP_WORDS]


def _is_relevant(item: dict, terms: list[str]) -> bool:
    if not terms:
        return True
    hay = f"{item.get('title', '')} {item.get('snippet', '')} {item.get('url', '')}".lower()
    for term in terms:
        if len(term) >= 4:
            if term in hay:
                return True
        elif re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", hay):
            return True
    return False


def _append_results(
    out: list[dict], items: list[dict], limit: int, seen: set[str], terms: list[str]
) -> bool:
    for item in items:
        if not _is_relevant(item, terms):
            continue
        url = str(item.get("url") or "").strip()
        title = " ".join(str(item.get("title") or "").split())
        snippet = " ".join(str(item.get("snippet") or "").split())
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        out.append({"title": title or url, "url": url, "snippet": snippet[:320]})
        if len(out) >= limit:
            return True
    return False


def web_search(query: str, limit: int = SEARCH_LIMIT) -> list[dict]:
    """Search the web and return [{title,url,snippet}]. Safe, keyless fallbacks."""
    q = " ".join(str(query or "").split())
    if not q:
        return []
    current = any(word in NEWS_HINTS for word in re.findall(r"[a-z0-9]+", q.lower()))
    sources = [_tavily_search, _brave_search, _duckduckgo_html, _duckduckgo_instant]
    if current:
        sources += [_google_news_search, _wikipedia_search, _stackexchange_search]
    else:
        sources += [_wikipedia_search, _google_news_search, _stackexchange_search]
    terms = _query_terms(q)
    out: list[dict] = []
    seen: set[str] = set()
    for source in sources:
        if len(out) >= limit:
            break
        try:
            items = source(q, limit)
        except Exception:  # noqa: BLE001 - one source must never break search
            continue
        if source is _wikipedia_search:
            items = items[:2]
        _append_results(out, items, limit, seen, terms)
    return out[:limit]


def _is_public_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "metadata.google.internal") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(host))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except Exception:  # noqa: BLE001 - let the fetch report a DNS error
        pass
    return True


def fetch_page(url: str, max_chars: int = PAGE_MAX_CHARS) -> dict:
    """Download a public page and return readable text."""
    target = str(url or "").strip()
    if not _is_public_url(target):
        return {"ok": False, "error": "URL is not allowed"}
    try:
        req = urllib.request.Request(
            target, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
        )
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT_SECONDS) as resp:
            content_type = resp.headers.get("Content-Type", "")
            charset = resp.headers.get_content_charset() or "utf-8"
            raw = resp.read(700_000)
            final_url = resp.geturl()
    except Exception as exc:  # noqa: BLE001 - report the failure to the model
        return {"ok": False, "error": type(exc).__name__}
    text_raw = raw.decode(charset, "replace")
    if "pdf" in content_type.lower():
        return {"ok": False, "error": "PDF pages are not readable"}
    if "html" in content_type.lower() or "xml" in content_type.lower() or not content_type:
        stripper = _HTMLTextParser()
        try:
            stripper.feed(text_raw)
            text = stripper.text()
        except Exception:  # noqa: BLE001
            text = text_raw
    else:
        text = text_raw.strip()
    return {"ok": True, "url": final_url, "text": text[:max_chars]}


def _format_search(results: list[dict]) -> str:
    if not results:
        return "No search results were found. Answer from your own knowledge and say that live search found nothing."
    lines = []
    for index, item in enumerate(results, 1):
        lines.append(
            f"{index}. {item.get('title') or item.get('url')}\n"
            f"   URL: {item.get('url')}\n"
            f"   {item.get('snippet') or ''}".rstrip()
        )
    return "\n".join(lines)


def deep_research(query: str, max_pages: int = 3, progress=None) -> tuple[str, list[dict]]:
    """Search, then read the top pages, and return one research notes text."""
    if progress:
        progress("Searching the web...")
    results = web_search(query, limit=5)
    if progress:
        progress("Reading the top pages...")
    parts = [_format_search(results)]
    for item in results[:max_pages]:
        page = fetch_page(item.get("url", ""), max_chars=3000)
        if page.get("ok"):
            parts.append(f"Page: {page['url']} ({item.get('title', '')})\n{page['text']}")
    return "\n\n".join(parts), results


def _image_size(aspect: str, default: str = "square") -> tuple[int, int]:
    return IMAGE_SIZES.get(str(aspect or "").strip().lower(), IMAGE_SIZES[default])


def generate_image_markdown(prompt: str, aspect: str = "square") -> tuple[str, str]:
    """Return (markdown image, image URL) for a keyless Pollinations image."""
    clean = " ".join(str(prompt or "").split())[:400]
    alt = clean[:90].replace("[", "(").replace("]", ")")
    encoded = urllib.parse.quote(clean, safe="")
    width, height = _image_size(aspect, "square")
    url = f"{POLLINATIONS_URL}{encoded}?width={width}&height={height}&nologo=true"
    return f"![{alt}]({url})", url


def _download_pollinations_image(prompt: str, width: int, height: int, seed: int, timeout: int = 45) -> bytes | None:
    """Fetch one keyless Pollinations image as bytes for video scenes."""
    clean = " ".join(str(prompt or "").split())[:400]
    encoded = urllib.parse.quote(clean, safe="")
    url = f"{POLLINATIONS_URL}{encoded}?width={width}&height={height}&seed={seed}&nologo=true"
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(6_000_000)
            if raw and (
                raw.startswith(b"\xff\xd8")
                or raw.startswith(b"\x89PNG\r\n\x1a\n")
                or (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
            ):
                return raw
        except Exception:  # noqa: BLE001 - retry once or skip this scene
            pass
        if attempt == 0:
            time.sleep(1.5)
    return None


def _video_scene_prompt(base: str, index: int) -> str:
    shots = (
        "cinematic establishing wide shot, dramatic lighting, rich detail",
        "dynamic medium shot, smooth camera motion",
        "close-up detail shot, shallow depth of field",
        "epic final wide shot, golden hour light, cinematic composition",
    )
    return f"{base}, {shots[index % len(shots)]}"


FFMPEG_STATIC_URLS = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz",
    "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
)


def _find_ffmpeg() -> str:
    """Find ffmpeg. On a Linux runner that lacks it, fetch a static build once."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    folder = os.path.join(tempfile.gettempdir(), "af-ffmpeg")
    candidate = os.path.join(folder, "ffmpeg")
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    if os.name != "posix":
        return ""
    os.makedirs(folder, exist_ok=True)
    archive = os.path.join(folder, "ffmpeg.tar.xz")
    for url in FFMPEG_STATIC_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ai-factory-chat"})
            with urllib.request.urlopen(req, timeout=180) as resp, open(archive, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
            subprocess.run(
                ["tar", "-xJf", archive, "-C", folder, "--wildcards", "*/ffmpeg"],
                capture_output=True, timeout=180, check=False,
            )
            for root, _dirs, files in os.walk(folder):
                if "ffmpeg" in files:
                    found = os.path.join(root, "ffmpeg")
                    if os.path.isfile(found) and os.path.getsize(found) > 1_000_000:
                        os.chmod(found, 0o755)
                        return found
        except Exception:  # noqa: BLE001 - try the next source
            continue
    if shutil.which("apt-get"):
        try:
            subprocess.run(["sudo", "-n", "apt-get", "update", "-qq"], capture_output=True, timeout=120)
            subprocess.run(
                ["sudo", "-n", "apt-get", "install", "-y", "-qq", "ffmpeg"],
                capture_output=True, timeout=180,
            )
            path = shutil.which("ffmpeg")
            if path:
                return path
        except Exception:  # noqa: BLE001 - no renderer available
            pass
    return ""


def _video_filter_command(paths: list[str], width: int, height: int, out_path: str, binary: str = "ffmpeg") -> list[str]:
    frames = VIDEO_FPS * VIDEO_SECONDS_PER_SCENE
    scale_w, scale_h = width * 2, height * 2
    cmd = [binary, "-y", "-hide_banner", "-loglevel", "error"]
    for path in paths:
        cmd += ["-i", path]
    chains: list[str] = []
    labels: list[str] = []
    for i in range(len(paths)):
        chains.append(
            f"[{i}:v]scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase,"
            f"crop={scale_w}:{scale_h},"
            f"zoompan=z='min(zoom+0.0009,1.18)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={VIDEO_FPS},setsar=1,format=yuv420p[v{i}]"
        )
        labels.append(f"[v{i}]")
    chains.append("".join(labels) + f"concat=n={len(paths)}:v=1:a=0[v]")
    cmd += [
        "-filter_complex", ";".join(chains),
        "-map", "[v]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-r", str(VIDEO_FPS), "-an",
        out_path,
    ]
    return cmd


def _render_video(images: list[bytes], width: int, height: int) -> tuple[bytes, str]:
    """Render still scenes into an MP4 with slow zoom motion. Returns (mp4, error)."""
    if not images:
        return b"", "No scene images could be created."
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return b"", "The video renderer (ffmpeg) is not available on this runner."
    with tempfile.TemporaryDirectory(prefix="af-video-") as tmp:
        paths: list[str] = []
        for i, raw in enumerate(images):
            ext = ".png" if raw.startswith(b"\x89PNG") else (".webp" if raw.startswith(b"RIFF") else ".jpg")
            path = os.path.join(tmp, f"scene-{i}{ext}")
            with open(path, "wb") as fh:
                fh.write(raw)
            paths.append(path)
        out_path = os.path.join(tmp, "video.mp4")
        cmd = _video_filter_command(paths, width, height, out_path, ffmpeg)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=150)
        except FileNotFoundError:
            return b"", "The video renderer (ffmpeg) is not available on this runner."
        except subprocess.TimeoutExpired:
            return b"", "The video render took too long."
        if proc.returncode != 0 or not os.path.exists(out_path):
            lines = [line for line in (proc.stderr or "").strip().splitlines() if line.strip()]
            detail = lines[-1][:160] if lines else "ffmpeg failed"
            return b"", f"Could not render the video: {detail}"
        with open(out_path, "rb") as fh:
            raw_video = fh.read(VIDEO_MAX_BYTES + 1)
    if not raw_video or len(raw_video) > VIDEO_MAX_BYTES:
        return b"", "The video is too large to save."
    return raw_video, ""


def upload_chat_video(data: bytes, title: str, duration: int) -> str:
    """Send the MP4 to the relay and return its video key."""
    if not data or len(data) > VIDEO_MAX_BYTES:
        return ""
    res = _relay_request(
        "POST",
        "/internal/chat-video",
        {
            "data": base64.b64encode(data).decode("ascii"),
            "mime": "video/mp4",
            "title": str(title or "Video")[:90],
            "duration": int(duration or 0),
        },
        timeout=120,
    )
    key = res.get("video_key") if isinstance(res, dict) else ""
    return key if isinstance(key, str) and UPLOAD_KEY_RE.match(key) else ""


def video_artifact_marker(video_key: str, title: str) -> str:
    payload = json.dumps({"key": video_key, "mime": "video/mp4"})
    return f'<artifact type="video" title="{html.escape(str(title or "Video"), quote=True)}">{payload}</artifact>'


def create_video(prompt: str, aspect: str = "landscape", progress=None, title: str = "") -> dict:
    """Create a short MP4 from AI scene images, upload it, and return a marker."""
    def notify(message: str) -> None:
        if progress:
            try:
                progress(message)
            except Exception:  # noqa: BLE001 - progress must never break a tool
                pass

    clean = " ".join(str(prompt or "").split())[:400]
    if not clean:
        return {"ok": False, "error": "No video prompt was given."}
    width, height = _image_size(aspect, "landscape")
    images: list[bytes] = []
    deadline = time.monotonic() + 150
    for i in range(VIDEO_SCENES):
        if time.monotonic() > deadline:
            break
        notify(f"Creating video scene {i + 1} of {VIDEO_SCENES}...")
        raw = _download_pollinations_image(_video_scene_prompt(clean, i), width, height, seed=41 + i * 17)
        if raw:
            images.append(raw)
    if len(images) < 2:
        return {"ok": False, "error": "The free image service did not return enough scenes. Try again in a moment."}
    notify("Rendering the video...")
    raw_video, error = _render_video(images, width, height)
    if error or not raw_video:
        return {"ok": False, "error": error or "Could not render the video."}
    seconds = len(images) * VIDEO_SECONDS_PER_SCENE
    scene_title = (title or clean)[:60]
    notify("Saving the video...")
    key = upload_chat_video(raw_video, scene_title, seconds)
    if not key:
        return {"ok": False, "error": "The video was rendered but could not be saved to the relay."}
    return {
        "ok": True,
        "key": key,
        "title": scene_title,
        "seconds": seconds,
        "marker": video_artifact_marker(key, scene_title),
        "error": "",
    }


# ---------------------------------------------------------------- markers

def extract_tool_calls(text: str) -> list[tuple[str, dict]]:
    calls: list[tuple[str, dict]] = []
    for match in TOOL_RE.finditer(text or ""):
        try:
            obj = json.loads(match.group(1))
        except Exception:  # noqa: BLE001 - ignore a broken marker
            continue
        if not isinstance(obj, dict):
            continue
        name = str(obj.get("name") or obj.get("tool") or "").strip().lower()
        if name:
            calls.append((name, obj))
    return calls


def strip_tool_calls(text: str) -> str:
    return TOOL_RE.sub("", text or "").strip()


def extract_memories(text: str) -> list[str]:
    facts: list[str] = []
    for match in MEMORY_RE.finditer(text or ""):
        fact = " ".join(match.group(1).split())[:400]
        if fact:
            facts.append(fact)
    return facts


def strip_memories(text: str) -> str:
    return MEMORY_RE.sub("", text or "").strip()


# ---------------------------------------------------------------- relay tools

def _relay_config() -> tuple[str, str]:
    base = os.environ.get("RELAY_URL", "").strip().rstrip("/")
    secret = os.environ.get("RELAY_SECRET", "").strip()
    return (base, secret) if base and secret else ("", "")


def _relay_request(method: str, path: str, body: dict | None = None, timeout: int = 15):
    base, secret = _relay_config()
    if not base:
        return None
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {secret}", "User-Agent": "ai-factory-chat"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 - memory or image failures must not stop chat
        return None


def fetch_memory(user_id: str = "") -> list[str]:
    data = _relay_request("GET", "/internal/memory?user_id=" + urllib.parse.quote(user_id or ""))
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [" ".join(str(item).split())[:400] for item in items if str(item).strip()][:60]


def save_memories(user_id: str, facts: list[str]) -> bool:
    clean = []
    seen: set[str] = set()
    for fact in facts or []:
        text = " ".join(str(fact).split())[:400]
        if text and text.lower() not in seen:
            seen.add(text.lower())
            clean.append(text)
    if not clean:
        return False
    data = _relay_request("POST", "/internal/memory", {"user_id": user_id or "", "items": clean})
    return bool(isinstance(data, dict) and data.get("items"))


def _sniff_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    return "image/jpeg"


def fetch_chat_image(upload_key: str) -> dict | None:
    key = str(upload_key or "").strip()
    if not UPLOAD_KEY_RE.match(key):
        return None
    data = _relay_request("GET", "/internal/upload/" + urllib.parse.quote(key))
    if not isinstance(data, dict):
        return None
    content = re.sub(r"\s+", "", str(data.get("content") or ""))
    if not content:
        return None
    try:
        raw = base64.b64decode(content)
    except Exception:  # noqa: BLE001
        return None
    return {"mime": _sniff_image_mime(raw), "data": base64.b64encode(raw).decode("ascii")}


def fetch_chat_file(upload_key: str) -> dict | None:
    """Fetch a text or PDF attachment saved through the relay for chat."""
    key = str(upload_key or "").strip()
    if not UPLOAD_KEY_RE.match(key):
        return None
    data = _relay_request("GET", "/internal/chat-file/" + urllib.parse.quote(key))
    if not isinstance(data, dict):
        return None
    name = " ".join(str(data.get("name") or "file").split())[:120] or "file"
    kind = "pdf" if str(data.get("kind") or "") == "pdf" else "text"
    if kind == "pdf":
        content = re.sub(r"\s+", "", str(data.get("base64") or ""))
        if not content:
            return None
        return {"kind": "pdf", "name": name, "mime": "application/pdf", "data": content}
    text = str(data.get("text") or "")
    if not text.strip():
        return None
    mime = str(data.get("mime") or "text/plain")[:80]
    return {"kind": "text", "name": name, "mime": mime, "text": text[:10000]}


def _extract_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(".,;:!?)]}\"'")
        if url and url not in urls:
            urls.append(url)
    return urls


def fetch_image_from_url(url: str, max_bytes: int = 1_500_000) -> dict | None:
    """Download a public image URL and return {mime, data} for vision input."""
    target = str(url or "").strip()
    if not _is_public_url(target):
        return None
    try:
        req = urllib.request.Request(target, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT_SECONDS) as resp:
            content_type = (resp.headers.get("Content-Type", "") or "").split(";")[0].strip().lower()
            raw = resp.read(max_bytes + 1)
    except Exception:  # noqa: BLE001 - keep the text answer when the image fails
        return None
    if not raw or len(raw) > max_bytes or content_type == "image/svg+xml":
        return None
    looks_image = (
        content_type.startswith("image/")
        or raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8", b"GIF8"))
        or (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
    )
    if not looks_image:
        return None
    mime = content_type if content_type.startswith("image/") else _sniff_image_mime(raw)
    return {"mime": mime, "data": base64.b64encode(raw).decode("ascii")}


def _history_text(text: str, limit: int = 3500) -> str:
    clean = str(text or "")
    clean = re.sub(r"<artifact\b[^>]*>[\s\S]*?</artifact>", "[artifact omitted]", clean, flags=re.I)
    clean = re.sub(r"<document\b[^>]*>[\s\S]*?</document>", "[document omitted]", clean, flags=re.I)
    clean = re.sub(r"<(think|thinking)>[\s\S]*?</\1>", "", clean, flags=re.I)
    clean = re.sub(
        r"<!--\s*(?:OPTIONS|FOLLOWUPS):START\s*-->[\s\S]*?<!--\s*(?:OPTIONS|FOLLOWUPS):END\s*-->",
        "", clean, flags=re.I,
    )
    clean = re.sub(r"<!--\s*(?:TOOL|MEMORY):.*?-->", "", clean, flags=re.S | re.I)
    clean = " ".join(clean.split())
    return clean[:limit]


def fetch_thread_history(thread_id: str, user_id: str = "") -> list[dict]:
    if not thread_id:
        return []
    query = urllib.parse.urlencode({"thread_id": thread_id, "user_id": user_id or ""})
    data = _relay_request("GET", "/internal/thread?" + query)
    turns = data.get("turns") if isinstance(data, dict) else None
    if not isinstance(turns, list):
        return []
    out: list[dict] = []
    for turn in turns[-12:]:
        if not isinstance(turn, dict):
            continue
        role = "assistant" if turn.get("role") == "assistant" else "user"
        content = str(turn.get("content") or "")[:4000]
        if content.strip():
            out.append({"role": role, "content": content})
    return out


def save_thread_turn(thread_id: str, user_id: str, user_message: str, assistant_message: str) -> bool:
    if not thread_id:
        return False
    data = _relay_request("POST", "/internal/thread", {
        "thread_id": thread_id,
        "user_id": user_id or "",
        "user_message": _history_text(user_message, 4000),
        "assistant_message": _history_text(assistant_message, 4000),
    })
    return bool(isinstance(data, dict) and data.get("saved"))


def post_progress(client_msg_id: str, thread_id: str, user_id: str, text: str) -> None:
    cid = str(client_msg_id or "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,79}$", cid):
        return
    _relay_request("POST", "/internal/chat-progress", {
        "client_msg_id": cid,
        "thread_id": (thread_id or "")[:60],
        "user_id": (user_id or "")[:60],
        "text": str(text or "")[:200],
    }, timeout=5)


# ---------------------------------------------------------------- agent loop

def _run_tool(name: str, args: dict, state: dict, progress=None) -> str:
    def notify(message: str) -> None:
        if progress:
            try:
                progress(message)
            except Exception:  # noqa: BLE001 - progress must never break a tool
                pass

    if name in ("web_search", "search"):
        query = " ".join(str(args.get("query") or args.get("q") or "").split())
        if not query:
            return "No search query was given."
        notify(f"Searching the web for: {query[:80]}")
        results = web_search(query)
        state["searches"].append(query)
        return f"Search results for: {query}\n{_format_search(results)}"
    if name in ("fetch_page", "fetch", "open_url"):
        notify("Reading a web page...")
        page = fetch_page(str(args.get("url") or ""))
        if page.get("ok"):
            return f"Page content from {page['url']}:\n{page['text']}"
        return f"Could not read the page: {page.get('error')}"
    if name in ("generate_image", "image", "draw"):
        prompt = " ".join(str(args.get("prompt") or args.get("query") or "").split())
        if not prompt:
            return "No image prompt was given."
        aspect = str(args.get("aspect") or args.get("size") or args.get("orientation") or "square")
        notify("Creating an image...")
        markdown, url = generate_image_markdown(prompt, aspect)
        state["images"].append((markdown, url))
        return "Image created. It will be shown under your final answer as this markdown: " + markdown
    if name in ("generate_video", "video", "make_video", "animation_video"):
        prompt = " ".join(str(args.get("prompt") or args.get("query") or "").split())
        if not prompt:
            return "No video prompt was given."
        aspect = str(args.get("aspect") or args.get("size") or args.get("orientation") or "landscape")
        result = create_video(prompt, aspect=aspect, progress=notify)
        if not result.get("ok"):
            return "Video creation failed: " + str(result.get("error") or "unknown error")
        state.setdefault("videos", []).append(result["marker"])
        return f"Video created ({result['seconds']} seconds). It will appear under your final answer."
    if name in ("save_memory", "remember"):
        fact = " ".join(str(args.get("fact") or args.get("text") or "").split())[:400]
        if fact:
            state["memories"].append(fact)
            return "Saved to memory: " + fact
        return "No fact was given."
    if chat_tools is not None:
        extra = chat_tools.run_tool(name, args)
        if extra is not None:
            return extra
    return f"Unknown tool: {name}"


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%A, %d %B %Y")


def answer(
    message: str,
    thread_id: str = "",
    user_id: str = "",
    upload_key: str = "",
    image: dict | None = None,
    memories: list[str] | None = None,
    history: list[dict] | None = None,
    progress=None,
    max_tokens: int | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    """Answer a chat message with tools, history, photo input, memory and progress."""
    def notify(message: str) -> None:
        if progress:
            try:
                progress(message)
            except Exception:  # noqa: BLE001 - progress must never break chat
                pass

    text = str(message or "").strip()
    if text.lower() == "/help":
        return {"ok": True, "text": HELP_TEXT, "model_id": "chat-help", "error": "", "tokens": 0}
    deep = False
    research = False
    force_search = False
    if re.match(r"^/(think|deep)(?:\s+|$)", text, re.I):
        text = re.sub(r"^/(?:think|deep)\s*", "", text, count=1, flags=re.I).strip()
        deep = True
    if re.match(r"^/research(?:\s+|$)", text, re.I):
        text = re.sub(r"^/research\s*", "", text, count=1, flags=re.I).strip()
        research = True
    if re.match(r"^/search(?:\s+|$)", text, re.I):
        text = re.sub(r"^/search\s*", "", text, count=1, flags=re.I).strip()
        force_search = True
    image_cmd = re.match(
        r"^/(?:image|img|draw|picture)(?:\s+(square|wide|landscape|tall|portrait|vertical))?\s+(.+)$",
        text, re.I | re.S,
    )
    if image_cmd:
        aspect = (image_cmd.group(1) or "square").lower()
        prompt = image_cmd.group(2).strip()
        markdown, _url = generate_image_markdown(prompt, aspect)
        return {
            "ok": True,
            "text": f"Here is the image you asked for.\n\n{markdown}",
            "model_id": "chat-image",
            "error": "",
            "tokens": 0,
        }
    video_cmd = re.match(
        r"^/(?:video|movie|clip)(?:\s+(landscape|wide|portrait|vertical|tall))?\s+(.+)$",
        text, re.I | re.S,
    )
    if video_cmd:
        aspect = (video_cmd.group(1) or "landscape").lower()
        prompt = video_cmd.group(2).strip()
        result = create_video(prompt, aspect=aspect, progress=notify)
        if not result.get("ok"):
            return {
                "ok": True,
                "text": "I could not create the video. " + str(result.get("error") or ""),
                "model_id": "chat-video",
                "error": "",
                "tokens": 0,
            }
        return {
            "ok": True,
            "text": f"Here is your {result['seconds']}-second video.\n\n{result['marker']}",
            "model_id": "chat-video",
            "error": "",
            "tokens": 0,
        }
    attached_file: dict | None = None
    pdf_name = ""
    if upload_key:
        if image is None:
            image = fetch_chat_image(upload_key)
        if image is None:
            attached_file = fetch_chat_file(upload_key)
            if attached_file and attached_file.get("kind") == "pdf":
                pdf_name = str(attached_file.get("name") or "file.pdf")
                image = {"mime": "application/pdf", "data": attached_file.get("data") or ""}
                attached_file = None
    link_notes: list[str] = []
    file_notes: list[str] = []
    auto_image = False
    if not research:
        for url in _extract_urls(text)[:2]:
            if image is None and IMAGE_URL_EXT_RE.search(url):
                notify("Looking at the image link...")
                fetched = fetch_image_from_url(url)
                if fetched:
                    image = fetched
                    auto_image = True
                    link_notes.append(f"The user shared an image link: {url}")
                    continue
            notify("Opening the link...")
            page = fetch_page(url, max_chars=3000)
            if page.get("ok"):
                link_notes.append(f"Page content from {page['url']}:\n{page['text']}")
            else:
                link_notes.append(f"Could not read {url}: {page.get('error')}")
    if auto_image and not URL_RE.sub("", text).strip(" \n\t.,;:!?-"):
        text = "Look at this image and tell me what you see."
    if not text and attached_file:
        text = "Read this file and tell me about it."
    if not text and pdf_name:
        text = "Read this attached PDF and tell me what it contains."
    if not text and image:
        text = "Look at this image and tell me what you see."
    if not text:
        return {"ok": True, "text": "Send a message or attach a file.", "model_id": "", "error": "", "tokens": 0}

    if attached_file and attached_file.get("kind") == "text":
        notify("Reading the attached file...")
        file_notes.append(
            f"Attached file: {attached_file['name']} ({attached_file['mime']})\n"
            f"--- file content ---\n{attached_file['text']}\n--- end of file ---"
        )
    if pdf_name:
        notify("Reading the attached PDF...")
        file_notes.append(f"An attached PDF named {pdf_name} is included for you to read.")
    if memories is None:
        memories = fetch_memory(user_id) if user_id is not None else []
    context_text = text
    if link_notes or file_notes:
        context_text = text + "\n\nContext from the user:\n" + "\n\n".join(link_notes + file_notes)

    notify("Thinking about your request...")
    tokens = 0
    reasoning = ""
    if deep:
        notify("Thinking step by step...")
        first = _call_model(
            [{
                "role": "user",
                "content": (
                    "Think through this request carefully. Write your step-by-step reasoning, "
                    "constraints, and a plan. Do not write the final user-facing answer yet.\n\n"
                    f"Request:\n{context_text}"
                ),
            }],
            system=(
                "You are a careful reasoning assistant. Think step by step. Check your logic "
                "and edge cases. Write only your reasoning notes."
            ),
            max_tokens=2500,
            timeout=timeout,
        )
        tokens += int(first.get("tokens") or 0)
        if first.get("ok"):
            reasoning = first.get("text") or ""
        notify("Writing the answer...")

    system = CHAT_SYSTEM + f"\nToday is {_today()} (UTC)."
    if memories:
        system += (
            "\n\nFacts you remember about this user (use them when relevant; do not repeat the list):\n"
            + "\n".join(f"- {fact}" for fact in memories[:60])
        )
    if link_notes:
        system += (
            "\n\nThe user shared links. Their page content is included in the prompt. "
            "Use it and cite the links as markdown links."
        )
    if research:
        notify("Researching the web (search + top pages)...")
        notes, _results = deep_research(text, progress=notify)
        notify("Writing the report...")
        initial_text = (
            f"Research notes from a live web search and the top pages:\n{notes}\n\n"
            f"User request: {context_text}"
        )
        system += (
            "\n\nYou already have live research notes. Do not call web_search again. "
            "Write a clear report and cite sources as markdown links."
        )
    elif force_search:
        notify("Searching the web...")
        results = web_search(text)
        notify("Writing the answer...")
        initial_text = (
            f"Live web search results for: {text}\n{_format_search(results)}\n\n"
            f"User request: {context_text}"
        )
        system += (
            "\n\nUse the search results above to answer. Do not call web_search again. "
            "Cite sources as markdown links."
        )
    else:
        initial_text = context_text
    if deep and reasoning:
        initial_text = (
            "Your private reasoning notes from a first pass:\n"
            f"{reasoning[:6000]}\n\nUser request:\n{initial_text}"
        )
        system += (
            "\n\nYou already reasoned about this request above. Use those notes to write "
            "the final answer. Start with a short  thinking... response block that summarises "
            "the key reasoning, then give the answer."
        )

    parts = [{"type": "text", "text": initial_text}]
    if image:
        parts.append({"type": "image", "mime": image.get("mime") or "image/jpeg", "data": image.get("data") or ""})
    messages: list[dict] = []
    for turn in (history or [])[-12:]:
        if not isinstance(turn, dict):
            continue
        role = "assistant" if turn.get("role") == "assistant" else "user"
        content = str(turn.get("content") or "")[:4000]
        if content.strip():
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": parts if image else initial_text})
    tool_state: dict = {"images": [], "videos": [], "memories": [], "searches": []}
    final_text = ""
    model_id = ""
    executed = 0

    while True:
        result = _call_model(messages, system=system, max_tokens=max_tokens, timeout=timeout)
        tokens += int(result.get("tokens") or 0)
        if not result.get("ok"):
            return {
                "ok": False,
                "text": result.get("text", ""),
                "model_id": result.get("model_id") or model_id,
                "error": result.get("error", ""),
                "tokens": tokens,
            }
        model_id = result.get("model_id") or model_id
        reply = result.get("text") or ""
        calls = extract_tool_calls(reply)
        if calls and executed < MAX_TOOL_ROUNDS:
            executed += 1
            messages.append({"role": "assistant", "content": reply})
            outputs = [
                _run_tool(name, args, tool_state, progress=notify)
                for name, args in calls[:MAX_TOOL_CALLS]
            ]
            notify("Writing the answer...")
            messages.append({
                "role": "user",
                "content": (
                    "Tool results:\n\n" + "\n\n".join(outputs) +
                    "\n\nNow answer the user's request. Call another tool only if you still "
                    "need it. Otherwise write the final answer with no tool marker."
                ),
            })
            continue
        final_text = strip_tool_calls(reply) if calls else reply
        break

    if not final_text.strip():
        final_text = "I could not finish that request. Try a shorter question."

    marker_facts = extract_memories(final_text)
    final_text = strip_memories(final_text)
    facts = tool_state["memories"] + marker_facts
    if facts:
        save_memories(user_id, facts)

    for markdown, url in tool_state["images"]:
        if url not in final_text:
            final_text = final_text.rstrip() + "\n\n" + markdown

    for marker in tool_state.get("videos", []):
        if marker not in final_text:
            final_text = final_text.rstrip() + "\n\n" + marker

    if deep and reasoning and "<think" not in final_text.lower():
        summary = " ".join(reasoning.split())
        if len(summary) > 1500:
            summary = summary[:1500] + "…"
        final_text = f"<think>{summary}</think>\n\n" + final_text

    final_text = final_text.strip()
    return {
        "ok": True,
        "text": final_text,
        "model_id": model_id,
        "error": "",
        "tokens": tokens,
    }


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
            "User-Agent": "ai-factory-chat",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.chat")
    parser.add_argument("--message", required=True)
    parser.add_argument("--thread-id", default="default-thread")
    parser.add_argument("--client-msg-id", default="")
    parser.add_argument("--user-id", default="")
    parser.add_argument("--upload-key", default="")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args(argv)

    upload_key = (args.upload_key or "").strip()
    if not UPLOAD_KEY_RE.match(upload_key):
        upload_key = ""
    client_id = (args.client_msg_id or "").strip()

    def progress(text: str) -> None:
        post_progress(client_id, args.thread_id, args.user_id, text)

    history = fetch_thread_history(args.thread_id, args.user_id) if args.thread_id else []
    result = answer(
        args.message.strip(),
        args.thread_id,
        user_id=args.user_id,
        upload_key=upload_key,
        history=history,
        progress=progress,
    )
    if result.get("ok") and args.thread_id:
        save_thread_turn(args.thread_id, args.user_id, args.message.strip(), result["text"])
    reply = {
        "thread_id": args.thread_id,
        "client_msg_id": args.client_msg_id or "chat-unknown",
        "message": result["text"][:MAX_REPLY_CHARS],
        "model_id": result["model_id"],
        "ok": result["ok"],
        "user_id": args.user_id,
        "tokens": int(result.get("tokens") or 0),
    }

    relay_url = os.environ.get("RELAY_URL", "").strip()
    relay_secret = os.environ.get("RELAY_SECRET", "").strip()
    delivered = False
    delivery_note = ""
    if relay_url and relay_secret:
        delivered, delivery_note = _post_reply(relay_url, relay_secret, reply)
    else:
        delivery_note = "RELAY_URL or RELAY_SECRET not set; reply not posted"

    summary = {
        "ok": result["ok"],
        "thread_id": args.thread_id,
        "client_msg_id": reply["client_msg_id"],
        "model_id": result["model_id"],
        "chars": len(result["text"]),
        "delivered": delivered,
        "note": delivery_note,
    }
    print(json.dumps(summary))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write("### Chat reply\n\n")
                fh.write(f"- Thread: `{args.thread_id}`\n")
                fh.write(f"- Model: `{result['model_id'] or 'n/a'}`\n")
                fh.write(f"- Delivered to relay: `{delivered}`\n\n")
                fh.write(result["text"] + "\n")
        except OSError:
            pass
    target = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"ok={'true' if result['ok'] else 'false'}\n")
            fh.write(f"delivered={'true' if delivered else 'false'}\n")
    if not result["ok"] and result["error"]:
        print(f"chat note: {result['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
