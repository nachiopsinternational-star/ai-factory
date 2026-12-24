import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.run_task import run_quality_checks

GOOD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sweet Shop</title><link rel="stylesheet" href="styles.css"></head>
<body>
<header><nav><a href="#products">Products</a><a href="#story">Story</a><a href="contact.html">Contact</a></nav></header>
<main>
<section id="hero"><h1>Fresh chocolate made by hand</h1><p>We make small batches of chocolate in our shop every morning. Pick a box for a gift or a treat for yourself.</p><button id="order">Order now</button></section>
<section id="products"><h2>Our products</h2><p>Explore truffles, bars and gift boxes. Each item has a clear price, weight and ingredients list so you can choose fast.</p>
<div class="grid"><article><h3>Dark Truffles</h3><p>Rich cocoa with a soft center.</p><span>$12</span></article></div></section>
<section id="story"><h2>Our story</h2><p>Our family started this shop in 1998 and still roasts each batch by hand. We buy beans from small farms and pay a fair price.</p><p>Every box is packed on the same day you order it. You can pick it up in the shop or ask us to send it to your door.</p></section>
<section id="visit"><h2>Visit the shop</h2><p>We are open every day of the week. Our staff can help you build a gift box for any budget, and we offer free tasting on weekends.</p></section>
</main>
<footer><p>Open daily from 9:00 to 19:00. Call us at 555-0100.</p></footer>
<script src="app.js"></script></body></html>"""

GOOD_CSS = ("body{font-family:sans-serif;color:#222;background:#fff;margin:0;padding:0;line-height:1.6}"
            ".grid{display:grid;gap:16px;padding:24px}"
            "section{padding:48px 24px;max-width:1100px;margin:0 auto}"
            "header nav a{color:#5b2c0c;text-decoration:none;padding:8px 12px}"
            "header nav a:hover{text-decoration:underline}"
            "@media (min-width:768px){.grid{grid-template-columns:repeat(3,1fr)}}") * 2


class QualityGateTests(unittest.TestCase):
    def test_good_static_site_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "index.html").write_text(GOOD_HTML, encoding="utf-8")
            (base / "contact.html").write_text(
                "<!doctype html><html><body><h1>Contact us</h1><p>Visit our shop at 12 Main Street or call us any day of the week for orders and gift boxes.</p>"
                "<p>Send us a message and we will reply within one working day. We also take orders for parties and events.</p>"
                '<a href="index.html">Home</a></body></html>', encoding="utf-8")
            (base / "styles.css").write_text(GOOD_CSS, encoding="utf-8")
            (base / "app.js").write_text("document.getElementById('order').addEventListener('click', function () {});\n", encoding="utf-8")
            res = run_quality_checks(base)
            self.assertTrue(res["passed"], res["output_tail"])

    def test_thin_site_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "index.html").write_text(
                '<!doctype html><html><body><h1>Shop</h1><a href="#">Buy</a></body></html>', encoding="utf-8")
            res = run_quality_checks(base)
            self.assertFalse(res["passed"])
            self.assertIn("real text", res["output_tail"])

    def test_dead_anchor_and_missing_image_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            html = GOOD_HTML.replace('<div class="grid">', '<img src="/images/hero.jpg"><a href="#missing">x</a><div class="grid">')
            (base / "index.html").write_text(html, encoding="utf-8")
            (base / "contact.html").write_text("<html><body><p>Contact page with enough text to pass the small page check for testing.</p></body></html>", encoding="utf-8")
            (base / "styles.css").write_text(GOOD_CSS, encoding="utf-8")
            (base / "app.js").write_text("console.log('ok');\n", encoding="utf-8")
            res = run_quality_checks(base)
            self.assertFalse(res["passed"])
            self.assertIn("missing section #missing", res["output_tail"])
            self.assertIn("missing image", res["output_tail"])

    def test_react_app_with_broken_images_and_small_catalog_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "package.json").write_text(json.dumps({"name": "shop", "scripts": {"build": "vite build"}}), encoding="utf-8")
            src = base / "src"
            (src / "data").mkdir(parents=True)
            (src / "App.jsx").write_text(
                "export default function App(){return <main><img src=\"/images/hero.jpg\"/><h1>Shop</h1></main>;}\n",
                encoding="utf-8")
            (src / "data" / "products.json").write_text(json.dumps([
                {"name": "A", "price": 1, "image": "/placeholder-a.jpg"},
                {"name": "B", "price": 2},
                {"name": "C", "price": 3},
            ]), encoding="utf-8")
            res = run_quality_checks(base)
            self.assertFalse(res["passed"])
            tail = res["output_tail"]
            self.assertIn("missing image", tail)
            self.assertIn("catalog data has only 3 items", tail)


if __name__ == "__main__":
    unittest.main()
