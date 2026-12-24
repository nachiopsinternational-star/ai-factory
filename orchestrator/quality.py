"""Quality gate: checks for build, tests, accessibility, and visual issues.

Extracted from run_task.py to allow independent evolution of the quality gate.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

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
        site_has_aria = False
        all_pages_link_js = True
        all_pages_have_viewport = True
        index_has_main = False
        index_has_footer = False
        has_any_form = False
        has_required_input = False
        for page in html_files[:20]:
            html = page.read_text(encoding="utf-8", errors="replace")
            visible = _visible_text(html)
            if "aria-label" in html.lower() or "aria-labelledby" in html.lower():
                site_has_aria = True
            if "<form" in html.lower():
                has_any_form = True
                if "required" in html.lower():
                    has_required_input = True
            if not re.search(r'<script[^>]+src=["\'][^"\']+\.js', html, re.I):
                all_pages_link_js = False
            if 'name="viewport"' not in html.lower() and "name='viewport'" not in html.lower():
                all_pages_have_viewport = False
            if page.name == "index.html":
                if "<main" in html.lower() and "</main>" in html.lower():
                    index_has_main = True
                if "<footer" in html.lower():
                    index_has_footer = True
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
            # Reject placeholder image URLs; use real images (Pollinations or uploaded).
            for img_src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.I):
                low = img_src.lower()
                if any(p in low for p in ("placeholder", "placehold.co", "via.placeholder", "dummyimage", "picsum.photos/seed/placeholder")):
                    fail(f"{page.name} uses a placeholder image URL: {img_src}; use a real image (Pollinations or uploaded)")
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
            if not site_has_aria:
                fail("no aria-label found on any page; add aria-label to buttons and controls for accessibility")
            if not all_pages_link_js:
                fail("some pages do not link a JavaScript file; every page should link app.js")
            if not all_pages_have_viewport:
                fail("some pages are missing the viewport meta tag; add <meta name=\"viewport\" ...> for responsive layout")
            if not index_has_main:
                fail("index.html is missing a <main> element; wrap the page content in <main>")
            if not index_has_footer:
                fail("index.html is missing a <footer>; add the shared footer")
            if has_any_form and not has_required_input:
                fail("forms have no required inputs; add required attributes for validation")
            if not has_any_form:
                fail("no form found; add a contact or newsletter form with validation")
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
            if css_text.count("{") < 15:
                fail("the stylesheet has too few rules; add a full design system with components and states")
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
            if "localStorage" not in js_text:
                fail("app.js does not use localStorage; cart and preferences must persist across reloads")
            if "addEventListener" not in js_text or "submit" not in js_text.lower():
                fail("app.js has no form submit handling; forms must validate and show a success state")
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

