"""Extra chat tools (standard library + a few free endpoints).

Each function returns a string result. Names are matched case-insensitively.
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import string
import uuid
from datetime import datetime, timezone, timedelta
from urllib.parse import quote, unquote
from urllib.request import urlopen


def _arg(args, *keys, default=""):
    for k in keys:
        v = args.get(k)
        if v not in (None, ""):
            return v
    return default


def calculator(args):
    expr = str(_arg(args, "expression", "expr", "input", default=""))
    if not expr.strip():
        return "No expression given."
    try:
        # safe eval: only digits and math ops
        allowed = set("0123456789+-*/(). %")
        if any(c not in allowed for c in expr):
            return "Invalid characters in expression."
        result = eval(expr, {"__builtins__": {}}, {})
        return f"{expr} = {result}"
    except Exception as e:
        return f"Calc error: {e}"


def date_time(args):
    now = datetime.now(timezone.utc)
    return f"UTC: {now.isoformat()}\nLocal: {datetime.now().isoformat()}"


def uuid_generate(args):
    n = int(_arg(args, "count", "n", default="1") or 1)
    n = max(1, min(n, 20))
    return "\n".join(str(uuid.uuid4()) for _ in range(n))


def random_number(args):
    lo = int(_arg(args, "min", "low", default="1") or 1)
    hi = int(_arg(args, "max", "high", default="100") or 100)
    count = int(_arg(args, "count", "n", default="1") or 1)
    count = max(1, min(count, 50))
    return ", ".join(str(random.randint(lo, hi)) for _ in range(count))


def password_generate(args):
    length = int(_arg(args, "length", default="16") or 16)
    length = max(4, min(length, 64))
    chars = string.ascii_letters + string.digits + "!@#$%^&*"
    return "".join(random.choice(chars) for _ in range(length))


def hash_text(args):
    text = str(_arg(args, "text", "input", default=""))
    if not text:
        return "No text given."
    return "\n".join(f"{algo}: {hashlib.new(algo, text.encode()).hexdigest()}" for algo in ("md5", "sha1", "sha256", "sha512"))


def base64_encode(args):
    text = str(_arg(args, "text", "input", default=""))
    return base64.b64encode(text.encode()).decode()


def base64_decode(args):
    text = str(_arg(args, "text", "input", default=""))
    try:
        return base64.b64decode(text).decode("utf-8", "replace")
    except Exception as e:
        return f"Decode error: {e}"


def url_encode(args):
    return quote(str(_arg(args, "text", "input", default="")), safe="")


def url_decode(args):
    return unquote(str(_arg(args, "text", "input", default="")))


def json_format(args):
    text = str(_arg(args, "text", "input", "json", default=""))
    try:
        obj = json.loads(text)
        return json.dumps(obj, indent=2, ensure_ascii=False)
    except Exception as e:
        return f"Invalid JSON: {e}"


def text_stats(args):
    text = str(_arg(args, "text", "input", default=""))
    words = text.split()
    sentences = re.split(r"[.!?]+", text)
    sentences = [s for s in sentences if s.strip()]
    return (f"Chars: {len(text)}\nWords: {len(words)}\nSentences: {len(sentences)}\n"
            f"Lines: {text.count(chr(10)) + (1 if text else 0)}")


def word_count(args):
    return str(len(str(_arg(args, "text", "input", default="")).split()))


def slugify(args):
    text = str(_arg(args, "text", "input", default=""))
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s


def title_case(args):
    return str(_arg(args, "text", "input", default="")).title()


def reverse_text(args):
    return str(_arg(args, "text", "input", default=""))[::-1]


def remove_duplicates(args):
    text = str(_arg(args, "text", "input", default=""))
    lines = text.splitlines()
    seen = set()
    out = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            out.append(line)
    return "\n".join(out)


def sort_lines(args):
    text = str(_arg(args, "text", "input", default=""))
    reverse = str(_arg(args, "reverse", default="")).lower() in ("1", "true", "yes")
    lines = text.splitlines()
    lines.sort(reverse=reverse)
    return "\n".join(lines)


def extract_emails(args):
    text = str(_arg(args, "text", "input", default=""))
    return "\n".join(sorted(set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text))))


def extract_urls(args):
    text = str(_arg(args, "text", "input", default=""))
    return "\n".join(sorted(set(re.findall(r"https?://[^\s)\"]+", text))))


def regex_test(args):
    pattern = str(_arg(args, "pattern", "regex", default=""))
    text = str(_arg(args, "text", "input", default=""))
    if not pattern:
        return "No pattern given."
    try:
        matches = re.findall(pattern, text)
        return f"Matches ({len(matches)}): " + ", ".join(str(m) for m in matches[:50])
    except Exception as e:
        return f"Regex error: {e}"


def color_convert(args):
    hexv = str(_arg(args, "hex", "color", "input", default="")).strip().lstrip("#")
    if len(hexv) == 3:
        hexv = "".join(c * 2 for c in hexv)
    if len(hexv) != 6:
        return "Provide a 6-digit hex color."
    try:
        r, g, b = int(hexv[0:2], 16), int(hexv[2:4], 16), int(hexv[4:6], 16)
    except ValueError:
        return "Invalid hex."
    # rgb to hsl
    rn, gn, bn = r / 255, g / 255, b / 255
    mx, mn = max(rn, gn, bn), min(rn, gn, bn)
    h = (mx + mn) / 2
    s = 0
    l = h
    if mx != mn:
        d = mx - mn
        s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
        if mx == rn:
            h = (gn - bn) / d + (6 if gn < bn else 0)
        elif mx == gn:
            h = (bn - rn) / d + 2
        else:
            h = (rn - gn) / d + 4
        h /= 6
    return f"Hex: #{hexv}\nRGB: {r}, {g}, {b}\nHSL: {round(h*360)}, {round(s*100)}%, {round(l*100)}%"


def csv_to_json(args):
    text = str(_arg(args, "text", "input", "csv", default=""))
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "No CSV given."
    import csv, io
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return "No rows."
    headers = rows[0]
    out = [dict(zip(headers, r)) for r in rows[1:]]
    return json.dumps(out, indent=2, ensure_ascii=False)


def diff_text(args):
    a = str(_arg(args, "a", "text1", default=""))
    b = str(_arg(args, "b", "text2", default=""))
    import difflib
    diff = difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="")
    return "\n".join(diff) or "No differences."


def timezone_now(args):
    tz = str(_arg(args, "timezone", "tz", default="UTC"))
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(tz))
        return f"{tz}: {now.isoformat()}"
    except Exception as e:
        return f"Unknown timezone: {e}"


def crypto_price(args):
    symbol = str(_arg(args, "symbol", "coin", default="bitcoin")).lower()
    try:
        url = f"https://api.coingecko.com/api/v3/simple/price?ids={quote(symbol)}&vs_currencies=usd"
        with urlopen(url, timeout=10) as r:
            data = json.load(r)
        if symbol in data:
            return f"{symbol}: ${data[symbol].get('usd')}"
        return f"No price for {symbol}."
    except Exception as e:
        return f"Price lookup failed: {e}"


def weather(args):
    city = str(_arg(args, "city", "location", "q", default=""))
    if not city:
        return "No city given."
    try:
        url = f"https://wttr.in/{quote(city)}?format=3"
        with urlopen(url, timeout=10) as r:
            return r.read().decode("utf-8", "replace").strip()
    except Exception as e:
        return f"Weather lookup failed: {e}"


def currency_convert(args):
    amount = float(_arg(args, "amount", default="1") or 1)
    frm = str(_arg(args, "from", "source", default="USD")).upper()
    to = str(_arg(args, "to", "target", default="EUR")).upper()
    try:
        url = f"https://open.er-api.com/v6/latest/{quote(frm)}"
        with urlopen(url, timeout=10) as r:
            data = json.load(r)
        rate = data.get("rates", {}).get(to)
        if rate is None:
            return f"No rate {frm}->{to}."
        return f"{amount} {frm} = {round(amount*rate, 4)} {to} (rate {rate})"
    except Exception as e:
        return f"Currency lookup failed: {e}"


def read_rss(args):
    url = str(_arg(args, "url", "feed", default=""))
    if not url:
        return "No URL given."
    try:
        with urlopen(url, timeout=15) as r:
            raw = r.read().decode("utf-8", "replace")
        titles = re.findall(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        titles = [re.sub(r"<[^>]+>", "", t).strip() for t in titles]
        return "\n".join(f"- {t}" for t in titles[:20]) or "No titles found."
    except Exception as e:
        return f"RSS read failed: {e}"


def qr_code(args):
    text = str(_arg(args, "text", "input", default=""))
    if not text:
        return "No text given."
    return f"https://api.qrserver.com/v1/create-qr-code/?size=200x200&data={quote(text)}"


def lorem_ipsum(args):
    n = int(_arg(args, "paragraphs", "n", default="1") or 1)
    n = max(1, min(n, 10))
    base = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod "
            "tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam, "
            "quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat.")
    return "\n\n".join(base for _ in range(n))


def count_chars(args):
    return str(len(str(_arg(args, "text", "input", default=""))))


def sentence_count(args):
    text = str(_arg(args, "text", "input", default=""))
    parts = re.split(r"[.!?]+", text)
    return str(len([p for p in parts if p.strip()]))


def extract_numbers(args):
    text = str(_arg(args, "text", "input", default=""))
    return ", ".join(re.findall(r"-?\d+(?:\.\d+)?", text))


def reverse_words(args):
    return " ".join(str(_arg(args, "text", "input", default="")).split()[::-1])


def shuffle_lines(args):
    lines = str(_arg(args, "text", "input", default="")).splitlines()
    random.shuffle(lines)
    return "\n".join(lines)


def uppercase(args):
    return str(_arg(args, "text", "input", default="")).upper()


def lowercase(args):
    return str(_arg(args, "text", "input", default="")).lower()


def trim_text(args):
    return str(_arg(args, "text", "input", default="")).strip()


def replace_text(args):
    text = str(_arg(args, "text", "input", default=""))
    old = str(_arg(args, "old", "find", default=""))
    new = str(_arg(args, "new", "replace", default=""))
    return text.replace(old, new)


TOOLS = {
    "calculator": calculator,
    "calc": calculator,
    "date_time": date_time,
    "datetime": date_time,
    "uuid": uuid_generate,
    "uuid_generate": uuid_generate,
    "random_number": random_number,
    "rand": random_number,
    "password": password_generate,
    "password_generate": password_generate,
    "hash": hash_text,
    "hash_text": hash_text,
    "base64_encode": base64_encode,
    "base64_decode": base64_decode,
    "url_encode": url_encode,
    "url_decode": url_decode,
    "json_format": json_format,
    "text_stats": text_stats,
    "word_count": word_count,
    "slugify": slugify,
    "title_case": title_case,
    "reverse_text": reverse_text,
    "remove_duplicates": remove_duplicates,
    "sort_lines": sort_lines,
    "extract_emails": extract_emails,
    "extract_urls": extract_urls,
    "regex": regex_test,
    "regex_test": regex_test,
    "color_convert": color_convert,
    "csv_to_json": csv_to_json,
    "diff": diff_text,
    "diff_text": diff_text,
    "timezone": timezone_now,
    "timezone_now": timezone_now,
    "crypto_price": crypto_price,
    "weather": weather,
    "currency_convert": currency_convert,
    "rss": read_rss,
    "read_rss": read_rss,
    "qr_code": qr_code,
    "lorem_ipsum": lorem_ipsum,
    "count_chars": count_chars,
    "sentence_count": sentence_count,
    "extract_numbers": extract_numbers,
    "reverse_words": reverse_words,
    "shuffle_lines": shuffle_lines,
    "uppercase": uppercase,
    "lowercase": lowercase,
    "trim": trim_text,
    "trim_text": trim_text,
    "replace": replace_text,
    "replace_text": replace_text,
}


def run_tool(name: str, args: dict) -> str | None:
    fn = TOOLS.get(str(name).lower().strip())
    if not fn:
        return None
    try:
        return fn(args or {})
    except Exception as e:  # noqa: BLE001
        return f"Tool error: {type(e).__name__}: {e}"