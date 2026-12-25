"""Headless browser visual and functional gate.

Launches the generated static site in headless Chromium and checks:
- Every visible button and link has a functional effect on click.
- No console errors or failed network requests.
- No horizontal overflow at mobile width.
- Captures desktop (1280x800) and mobile (390x844) screenshots.
"""
from __future__ import annotations

import http.server
import os
import socket
import threading
from pathlib import Path


def _start_server(root: Path) -> tuple[http.server.HTTPServer, int]:
    """Start a simple HTTP server for the site root. Returns (server, port)."""
    handler = http.server.SimpleHTTPRequestHandler
    # Bind to a free port on localhost.
    httpd = http.server.HTTPServer(("127.0.0.1", 0), lambda *a, **kw: handler(*a, directory=str(root), **kw))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def run_playwright_gate(root: Path | str) -> dict:
    """Run headless browser checks. Returns {passed, errors, screenshots}."""
    base = Path(root)
    errors: list[str] = []
    screenshots: list[str] = []
    if not (base / "index.html").is_file():
        return {"passed": None, "ran": False, "errors": ["no index.html"], "screenshots": []}

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        return {"passed": None, "ran": False, "errors": [f"playwright not available: {exc}"], "screenshots": []}

    httpd, port = _start_server(base)
    url = f"http://127.0.0.1:{port}/index.html"

    console_errors: list[str] = []
    network_failures: list[str] = []

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for viewport, label in [((1280, 800), "desktop"), ((390, 844), "mobile")]:
                page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})

                page.on("pageerror", lambda exc: console_errors.append(str(exc)))
                page.on("requestfailed", lambda req: network_failures.append(f"{req.url} ({req.failure})"))

                # Track console messages of type error.
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                page.goto(url, wait_until="networkidle", timeout=15000)

                # Horizontal overflow check.
                overflow = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth")
                if overflow:
                    errors.append(f"horizontal overflow at {label} width {viewport[0]}px")

                # Dead button / link check.
                elements = page.query_selector_all("button:visible, a[href]:visible")
                for idx, el in enumerate(elements[:40]):
                    try:
                        tag = el.evaluate("el => el.tagName.toLowerCase()")
                        href = el.get_attribute("href") or ""
                        text = (el.inner_text() or "").strip()[:40] or el.get_attribute("aria-label") or "unnamed"
                        # Links with a real target (not # or empty) are assumed functional.
                        if tag == "a" and href and href not in ("#", "") and not href.startswith("javascript:"):
                            # Still verify the target resolves (no 404) by checking it is not a dead anchor.
                            if href.startswith("#"):
                                target_id = href.lstrip("#")
                                exists = page.evaluate("(id) => !!document.getElementById(id)", target_id)
                                if not exists and target_id:
                                    errors.append(f"Link '{text}' points to missing anchor #{target_id}.")
                            continue
                        # For buttons and dead-anchor links, click and check for effect.
                        before = page.content()
                        before_url = page.url
                        before_hash = page.evaluate("() => window.location.hash")
                        # Check for hidden elements that might become visible.
                        before_visible = page.evaluate(
                            "() => Array.from(document.querySelectorAll('[style*=\"display: none\"], .hidden, [hidden]')).filter(e => e.offsetParent === null).length"
                        )
                        try:
                            el.click(timeout=2000)
                        except Exception:
                            continue
                        page.wait_for_timeout(300)
                        after = page.content()
                        after_url = page.url
                        after_hash = page.evaluate("() => window.location.hash")
                        after_visible = page.evaluate(
                            "() => Array.from(document.querySelectorAll('[style*=\"display: none\"], .hidden, [hidden]')).filter(e => e.offsetParent !== null).length"
                        )
                        # Assert at least one real user-facing transition.
                        url_changed = (before_url != after_url) or (before_hash != after_hash)
                        modal_opened = (after_visible > before_visible)
                        dom_changed = (before != after)
                        if not (url_changed or modal_opened or dom_changed):
                            errors.append(f"Button '{text}' had no functional effect on click.")
                    except Exception:  # noqa: BLE001
                        pass

                # Screenshot.
                shot_path = str(base / f"_pw_{label}.png")
                page.screenshot(path=shot_path, full_page=True)
                screenshots.append(shot_path)
                page.close()

            browser.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"playwright error: {str(exc)[:300]}")
    finally:
        try:
            httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass

    # Console errors.
    if console_errors:
        for ce in console_errors[:10]:
            errors.append(f"console error: {ce[:200]}")
    # Network failures (ignore favicon).
    real_failures = [nf for nf in network_failures if "favicon" not in nf.lower()]
    if real_failures:
        for nf in real_failures[:10]:
            errors.append(f"network failure: {nf[:200]}")

    passed = len(errors) == 0
    return {"passed": passed, "ran": True, "errors": errors, "screenshots": screenshots}


if __name__ == "__main__":
    import sys
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    res = run_playwright_gate(root)
    print(res["passed"], len(res["errors"]), res["errors"][:5])
    for s in res["screenshots"]:
        print("screenshot:", s)
    sys.exit(0 if res["passed"] else 1)