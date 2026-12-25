import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.run_task import run_quality_checks
from orchestrator.static_starter import STARTER_CSS

GOOD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sweet Shop</title><link rel="stylesheet" href="styles.css"><link rel="stylesheet" href="brand.css"></head>
<body>
<header class="site-header"><nav class="nav container"><a class="brand" href="index.html">Sweet Shop</a>
<ul class="nav-links"><li><a href="#products">Products</a></li><li><a href="#story">Story</a></li><li><a href="#faq">FAQ</a></li><li><a href="contact.html">Contact</a></li></ul></nav></header>
<main>
<section id="hero"><h1>Fresh chocolate made by hand every morning</h1>
<p class="lead">We make small batches of chocolate in our shop every day. Pick a box for a gift or a treat for yourself, and taste the difference fresh cocoa makes.</p>
<button class="btn btn-primary" id="order" aria-label="Order now">Order now</button></section>
<section id="products"><h2>Our products</h2><p>Explore truffles, bars and gift boxes. Each item has a clear price, weight and ingredients list so you can choose fast and order with confidence.</p>
<div class="grid grid-3"><article class="card"><h3>Dark Truffles</h3><p>Rich cocoa with a soft center, rolled in bitter cocoa powder for a deep finish.</p><span class="price">$12</span></article></div></section>
<section id="story"><h2>Our story</h2><p>Our family started this shop in 1998 and still roasts each batch by hand. We buy beans from small farms and pay a fair price for every harvest.</p>
<p>Every box is packed on the same day you order it. You can pick it up in the shop or ask us to send it to your door across the city.</p></section>
<section id="reviews"><h2>What guests say</h2><p>More than 400 regular guests visit us each week. They come for the dark truffles, the seasonal gift boxes and the free tasting table on Saturdays.</p>
<p>Our staff know most guests by name and always pack a small sample with every order. Bring a friend and try the hot cocoa on the house.</p></section>
<section id="faq"><h2>Common questions</h2><p>We ship every weekday and offer same day pickup. Gift notes are free, and we can wrap any box for a birthday or a holiday.</p></section>
<section id="contact"><h2>Contact</h2><form><label class="field"><span>Email</span><input type="email" required></label><button type="submit">Send</button></form></section>
</main>
<footer class="site-footer"><p>Open daily from 9:00 to 19:00. Call us at 555-0100.</p></footer>
<script src="app.js"></script></body></html>"""

BRAND_CSS = """
:root { --primary: #4a2511; --accent: #d49a45; --bg: #fffaf3; --font-display: Georgia, serif; }
#hero { background: linear-gradient(180deg, #fffaf3, #f5e9da); }
"""

GOOD_JS = """
(function () {
  var products = [
    { id: 1, name: 'Dark Truffles', price: 12 },
    { id: 2, name: 'Cocoa Bar', price: 8 }
  ];
  var cart = JSON.parse(localStorage.getItem('sweet-cart') || '[]');
  function saveCart() { localStorage.setItem('sweet-cart', JSON.stringify(cart)); }
  function addToCart(id) {
    var found = cart.find(function (item) { return item.id === id; });
    if (found) { found.qty += 1; } else { cart.push({ id: id, qty: 1 }); }
    saveCart();
    showToast('Added to your box');
  }
  function showToast(text) {
    var wrap = document.querySelector('.toast-wrap');
    if (!wrap) { return; }
    var node = document.createElement('div');
    node.className = 'toast';
    node.textContent = text;
    wrap.appendChild(node);
    setTimeout(function () { node.remove(); }, 2600);
  }
  function toggleMenu() {
    var links = document.querySelector('.nav-links');
    if (links) { links.classList.toggle('is-open'); }
  }
  document.getElementById('order').addEventListener('click', function () { addToCart(products[0].id); });
  var form = document.querySelector('form');
  if (form) { form.addEventListener('submit', function (e) { e.preventDefault(); showToast('Sent'); }); }
})();
"""


class QualityGateTests(unittest.TestCase):
    def test_good_static_site_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "index.html").write_text(GOOD_HTML, encoding="utf-8")
            (base / "contact.html").write_text(
                "<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"></head><body><header class=\"site-header\"><nav class=\"nav container\">"
                '<a class="brand" href="index.html">Sweet Shop</a><ul class="nav-links"><li><a href="index.html">Home</a></li></ul></nav></header>'
                "<main><h1>Contact us</h1><p>Visit our shop at 12 Main Street or call us any day of the week for orders and gift boxes.</p>"
                "<p>Send us a message and we will reply within one working day. We also take orders for parties and events.</p>"
                '<a href="index.html">Home</a></main><footer class="site-footer"><p>Footer</p></footer><script src="app.js"></script></body></html>', encoding="utf-8")
            (base / "styles.css").write_text(STARTER_CSS, encoding="utf-8")
            (base / "brand.css").write_text(BRAND_CSS, encoding="utf-8")
            (base / "app.js").write_text(GOOD_JS, encoding="utf-8")
            res = run_quality_checks(base)
            self.assertTrue(res["passed"], res["output_tail"])

    def test_broken_header_low_contrast_and_duplicate_init_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            broken = GOOD_HTML.replace('href="contact.html"', 'href="#faq"').replace(
                '<nav class="nav container"><a class="brand" href="index.html">Sweet Shop</a>\n<ul class="nav-links">',
                '<a class="brand" href="index.html">Sweet Shop</a><nav class="nav">\n<ul class="nav-links">',
            )
            (base / "index.html").write_text(broken, encoding="utf-8")
            (base / "styles.css").write_text(STARTER_CSS, encoding="utf-8")
            (base / "brand.css").write_text(
                ":root { --muted: #b8c4d0; --surface: #ffffff; --ink: #2c3e50; }\n", encoding="utf-8")
            (base / "app.js").write_text(
                GOOD_JS
                + "\ndocument.addEventListener('DOMContentLoaded', function () { console.log('one'); });\n"
                + "document.addEventListener('DOMContentLoaded', function () { console.log('two'); });\n",
                encoding="utf-8",
            )
            res = run_quality_checks(base)
            self.assertFalse(res["passed"])
            tail = res["output_tail"]
            self.assertIn("header layout is broken", tail)
            self.assertIn("low contrast", tail)
            self.assertIn("repeats its startup code", tail)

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
            html = GOOD_HTML.replace('<div class="grid grid-3">', '<img src="/images/hero.jpg"><a href="#missing">x</a><div class="grid grid-3">')
            (base / "index.html").write_text(html, encoding="utf-8")
            (base / "contact.html").write_text("<html><body><p>Contact page with enough text to pass the small page check for testing.</p></body></html>", encoding="utf-8")
            (base / "styles.css").write_text(STARTER_CSS, encoding="utf-8")
            (base / "brand.css").write_text(BRAND_CSS, encoding="utf-8")
            (base / "app.js").write_text(GOOD_JS, encoding="utf-8")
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
