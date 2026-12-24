"""Premium base stylesheet seeded into new static website repos.

The Worker builds on this design system instead of writing plain HTML/CSS from
zero. It gives every new site a modern type scale, layout grid, components,
motion, responsive rules and accessible focus states. The Worker adds brand
colors and custom section styles in brand.css.
"""

STARTER_CSS = """/* ============================================================
   Premium base design system (starter)
   Change brand colors and fonts in brand.css. Add custom styles there.
   ============================================================ */
:root {
  --bg: #fbf9f6;
  --surface: #ffffff;
  --surface-2: #f3efe9;
  --ink: #1b1a18;
  --muted: #6b665f;
  --line: #e6e0d8;
  --primary: #1f4d3d;
  --primary-ink: #ffffff;
  --accent: #c8873a;
  --danger: #b42318;
  --success: #16794c;
  --radius-sm: 10px;
  --radius: 18px;
  --radius-lg: 28px;
  --shadow-sm: 0 1px 2px rgba(20, 18, 15, .06), 0 2px 8px rgba(20, 18, 15, .05);
  --shadow: 0 12px 34px rgba(20, 18, 15, .10);
  --shadow-lg: 0 28px 70px rgba(20, 18, 15, .16);
  --font-display: "Iowan Old Style", "Palatino Linotype", Georgia, serif;
  --font-body: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
  --container: 1160px;
  --header-h: 72px;
  --ease: cubic-bezier(.22, .61, .36, 1);
}

*, *::before, *::after { box-sizing: border-box; }
html { scroll-behavior: smooth; scroll-padding-top: calc(var(--header-h) + 16px); }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font-body);
  font-size: 17px;
  line-height: 1.65;
  -webkit-font-smoothing: antialiased;
}
img, svg, video { max-width: 100%; display: block; }
a { color: inherit; text-decoration: none; }
button, input, select, textarea { font: inherit; color: inherit; }
button { cursor: pointer; }
ul { padding-left: 1.15rem; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; border-radius: 6px; }
::selection { background: var(--accent); color: #fff; }

h1, h2, h3, h4 { font-family: var(--font-display); line-height: 1.12; margin: 0 0 .55em; letter-spacing: -.015em; }
h1, .display { font-size: clamp(2.4rem, 5.6vw, 4.4rem); }
h2 { font-size: clamp(1.8rem, 3.4vw, 2.7rem); }
h3 { font-size: clamp(1.2rem, 1.8vw, 1.45rem); }
p { margin: 0 0 1rem; }
.lead { font-size: clamp(1.05rem, 1.5vw, 1.22rem); color: var(--muted); max-width: 60ch; }
.eyebrow {
  display: inline-flex; align-items: center; gap: .5rem;
  font-size: .78rem; font-weight: 700; letter-spacing: .14em; text-transform: uppercase;
  color: var(--primary); margin-bottom: .9rem;
}
.container { width: min(100% - 40px, var(--container)); margin-inline: auto; }
.section { padding: clamp(56px, 8vw, 104px) 0; }
.section-alt { background: var(--surface-2); }
.section-head { max-width: 720px; margin-bottom: clamp(28px, 4vw, 48px); }
.section-head.center { margin-inline: auto; text-align: center; }
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}

/* ---------- Header and navigation ---------- */
.site-header {
  position: sticky; top: 0; z-index: 60; height: var(--header-h);
  background: color-mix(in srgb, var(--bg) 86%, transparent);
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  border-bottom: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
}
.site-header .nav { height: 100%; display: flex; align-items: center; justify-content: space-between; gap: 1rem; }
.brand { display: inline-flex; align-items: center; gap: .65rem; font-family: var(--font-display); font-size: 1.35rem; font-weight: 700; letter-spacing: -.01em; }
.brand-mark {
  width: 36px; height: 36px; border-radius: 11px; display: grid; place-items: center;
  background: var(--primary); color: var(--primary-ink); font-family: var(--font-display); font-size: 1.05rem;
}
.nav-links { display: flex; align-items: center; gap: .35rem; list-style: none; margin: 0; padding: 0; }
.nav-links a {
  display: inline-flex; padding: .5rem .8rem; border-radius: 999px; font-size: .95rem; font-weight: 600;
  color: var(--muted); transition: color .2s var(--ease), background .2s var(--ease);
}
.nav-links a:hover, .nav-links a[aria-current="page"] { color: var(--ink); background: var(--surface-2); }
.nav-actions { display: flex; align-items: center; gap: .6rem; }
.nav-toggle {
  display: none; width: 42px; height: 42px; border: 1px solid var(--line); border-radius: 12px;
  background: var(--surface); align-items: center; justify-content: center;
}

/* ---------- Buttons, badges, tags ---------- */
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: .5rem;
  padding: .8rem 1.25rem; border-radius: 999px; border: 1px solid transparent;
  font-weight: 650; font-size: .95rem; line-height: 1; white-space: nowrap;
  transition: transform .18s var(--ease), box-shadow .2s var(--ease), background .2s var(--ease), color .2s var(--ease);
}
.btn:hover { transform: translateY(-2px); }
.btn:active { transform: translateY(0); }
.btn-primary { background: var(--primary); color: var(--primary-ink); box-shadow: var(--shadow-sm); }
.btn-primary:hover { box-shadow: var(--shadow); }
.btn-accent { background: var(--accent); color: #fff; box-shadow: var(--shadow-sm); }
.btn-ghost { background: transparent; border-color: var(--line); color: var(--ink); }
.btn-ghost:hover { background: var(--surface); }
.btn-sm { padding: .55rem .9rem; font-size: .85rem; }
.btn-block { width: 100%; }
.icon-btn {
  width: 42px; height: 42px; border-radius: 12px; border: 1px solid var(--line); background: var(--surface);
  display: inline-grid; place-items: center; position: relative;
}
.icon-btn:hover { background: var(--surface-2); }
.badge {
  display: inline-flex; align-items: center; gap: .35rem; padding: .28rem .6rem;
  border-radius: 999px; font-size: .75rem; font-weight: 700; letter-spacing: .02em;
  background: color-mix(in srgb, var(--primary) 12%, var(--surface)); color: var(--primary);
}
.tag {
  display: inline-flex; padding: .3rem .7rem; border-radius: 999px; font-size: .8rem; font-weight: 600;
  border: 1px solid var(--line); background: var(--surface); color: var(--muted);
}
.tag[aria-pressed="true"], .tag.is-active { background: var(--ink); color: var(--bg); border-color: var(--ink); }

/* ---------- Hero ---------- */
.hero { position: relative; overflow: hidden; padding: clamp(64px, 9vw, 120px) 0 clamp(56px, 7vw, 96px); }
.hero-grid { display: grid; gap: clamp(32px, 5vw, 64px); align-items: center; grid-template-columns: 1.05fr .95fr; }
.hero-copy .lead { margin-bottom: 1.6rem; }
.hero-actions { display: flex; flex-wrap: wrap; gap: .75rem; margin-bottom: 1.8rem; }
.hero-meta { display: flex; flex-wrap: wrap; gap: 1.5rem; color: var(--muted); font-size: .9rem; }
.hero-art {
  position: relative; min-height: 380px; border-radius: var(--radius-lg); overflow: hidden;
  background:
    radial-gradient(circle at 22% 20%, color-mix(in srgb, var(--accent) 55%, transparent), transparent 52%),
    radial-gradient(circle at 80% 78%, color-mix(in srgb, var(--primary) 60%, transparent), transparent 55%),
    var(--surface-2);
  box-shadow: var(--shadow-lg);
}
.hero-art::after {
  content: ""; position: absolute; inset: 0;
  background-image: radial-gradient(rgba(255,255,255,.32) 1px, transparent 1px);
  background-size: 20px 20px; opacity: .55;
}
.hero-card {
  position: absolute; z-index: 2; padding: 1rem 1.1rem; border-radius: var(--radius);
  background: color-mix(in srgb, var(--surface) 92%, transparent); box-shadow: var(--shadow);
  backdrop-filter: blur(10px); font-size: .86rem;
}

/* ---------- Grids and cards ---------- */
.grid { display: grid; gap: clamp(16px, 2.4vw, 26px); }
.grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.grid-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.grid-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.card {
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius);
  overflow: hidden; box-shadow: var(--shadow-sm); display: flex; flex-direction: column;
  transition: transform .25s var(--ease), box-shadow .25s var(--ease);
}
.card:hover { transform: translateY(-5px); box-shadow: var(--shadow); }
.card-media {
  aspect-ratio: 4 / 3; display: grid; place-items: center; position: relative; overflow: hidden;
  background:
    radial-gradient(circle at 30% 25%, color-mix(in srgb, var(--accent) 45%, transparent), transparent 55%),
    linear-gradient(135deg, var(--surface-2), color-mix(in srgb, var(--primary) 22%, var(--surface-2)));
  color: var(--primary); font-family: var(--font-display); font-size: 2rem; font-weight: 700;
}
.card-media img { width: 100%; height: 100%; object-fit: cover; }
.card-body { padding: 1.15rem 1.2rem 1.3rem; display: flex; flex-direction: column; gap: .5rem; flex: 1; }
.card-body h3 { margin: 0; }
.card-body p { margin: 0; color: var(--muted); font-size: .94rem; }
.card-foot { margin-top: auto; padding-top: .8rem; display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.price { font-weight: 750; font-size: 1.12rem; letter-spacing: -.01em; }
.price s { color: var(--muted); font-weight: 500; font-size: .85rem; margin-left: .35rem; }
.rating { color: var(--accent); font-size: .88rem; font-weight: 650; letter-spacing: .06em; }
.feature { padding: 1.4rem; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); }
.icon-badge {
  width: 46px; height: 46px; border-radius: 14px; display: grid; place-items: center; margin-bottom: .85rem;
  background: color-mix(in srgb, var(--primary) 12%, var(--surface)); color: var(--primary);
}

/* ---------- Split, quotes, stats, CTA ---------- */
.split { display: grid; grid-template-columns: 1fr 1fr; gap: clamp(28px, 5vw, 64px); align-items: center; }
.quote { padding: 1.5rem; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow-sm); }
.quote p { font-family: var(--font-display); font-size: 1.12rem; line-height: 1.5; }
.quote footer { display: flex; align-items: center; gap: .7rem; color: var(--muted); font-size: .88rem; }
.avatar { width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; background: var(--primary); color: var(--primary-ink); font-weight: 700; }
.stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 1px; background: var(--line); border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; }
.stat { background: var(--surface); padding: 1.4rem 1.2rem; text-align: center; }
.stat strong { display: block; font-family: var(--font-display); font-size: clamp(1.6rem, 3vw, 2.3rem); line-height: 1.1; }
.stat span { color: var(--muted); font-size: .86rem; }
.cta-band {
  position: relative; overflow: hidden; border-radius: var(--radius-lg); padding: clamp(36px, 6vw, 72px);
  background: linear-gradient(135deg, var(--primary), color-mix(in srgb, var(--primary) 68%, #000));
  color: var(--primary-ink); box-shadow: var(--shadow);
}
.cta-band h2 { color: var(--primary-ink); }
.cta-band p { color: color-mix(in srgb, var(--primary-ink) 82%, transparent); max-width: 56ch; }
.cta-band .btn-ghost { border-color: color-mix(in srgb, var(--primary-ink) 40%, transparent); color: var(--primary-ink); }

/* ---------- Forms ---------- */
.field { display: flex; flex-direction: column; gap: .4rem; margin-bottom: 1rem; }
.field label { font-size: .86rem; font-weight: 650; }
.field input, .field select, .field textarea {
  width: 100%; padding: .78rem .95rem; border-radius: 12px; border: 1px solid var(--line);
  background: var(--surface); transition: border-color .2s var(--ease), box-shadow .2s var(--ease);
}
.field input:focus, .field select:focus, .field textarea:focus {
  outline: none; border-color: var(--primary); box-shadow: 0 0 0 4px color-mix(in srgb, var(--primary) 16%, transparent);
}
.field .error { color: var(--danger); font-size: .82rem; min-height: 1.1em; }
.field.is-invalid input, .field.is-invalid textarea { border-color: var(--danger); }
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
.form-note { font-size: .85rem; color: var(--muted); }
.empty { text-align: center; padding: 2.5rem 1.25rem; color: var(--muted); border: 1px dashed var(--line); border-radius: var(--radius); }

/* ---------- Footer ---------- */
.site-footer { background: #141614; color: #ded9d1; padding: clamp(48px, 6vw, 76px) 0 28px; margin-top: clamp(48px, 7vw, 96px); }
.footer-grid { display: grid; grid-template-columns: 1.4fr 1fr 1fr 1fr; gap: 2rem; padding-bottom: 2.2rem; border-bottom: 1px solid rgba(255,255,255,.12); }
.site-footer h4 { color: #fff; font-family: var(--font-body); font-size: .82rem; letter-spacing: .12em; text-transform: uppercase; }
.site-footer a { color: #c9c4bc; }
.site-footer a:hover { color: #fff; }
.site-footer ul { list-style: none; padding: 0; margin: 0; display: grid; gap: .45rem; }
.footer-bottom { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .75rem; padding-top: 1.4rem; color: #9a958d; font-size: .85rem; }

/* ---------- Cart drawer, overlay, toast ---------- */
.overlay {
  position: fixed; inset: 0; background: rgba(15, 14, 12, .5); opacity: 0; pointer-events: none;
  transition: opacity .25s var(--ease); z-index: 80;
}
.overlay.is-open { opacity: 1; pointer-events: auto; }
.drawer {
  position: fixed; top: 0; right: 0; height: 100dvh; width: min(420px, 100%);
  background: var(--surface); z-index: 90; display: flex; flex-direction: column;
  box-shadow: var(--shadow-lg); transform: translateX(105%); transition: transform .32s var(--ease);
}
.drawer.is-open { transform: translateX(0); }
.drawer-head { display: flex; align-items: center; justify-content: space-between; padding: 1.1rem 1.2rem; border-bottom: 1px solid var(--line); }
.drawer-body { flex: 1; overflow-y: auto; padding: 1.1rem 1.2rem; display: grid; gap: .9rem; align-content: start; }
.drawer-foot { padding: 1.1rem 1.2rem; border-top: 1px solid var(--line); display: grid; gap: .8rem; }
.toast-wrap { position: fixed; bottom: 22px; left: 50%; transform: translateX(-50%); z-index: 100; display: grid; gap: .5rem; width: min(92vw, 420px); }
.toast {
  padding: .85rem 1.05rem; border-radius: 14px; background: var(--ink); color: var(--bg);
  box-shadow: var(--shadow); font-size: .92rem; animation: toast-in .28s var(--ease);
}
@keyframes toast-in { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: translateY(0); } }

/* ---------- Motion ---------- */
.reveal { opacity: 0; transform: translateY(22px); transition: opacity .65s var(--ease), transform .65s var(--ease); }
.reveal.is-visible { opacity: 1; transform: none; }
@media (prefers-reduced-motion: reduce) {
  html { scroll-behavior: auto; }
  *, *::before, *::after { animation-duration: .01ms !important; transition-duration: .01ms !important; }
  .reveal { opacity: 1; transform: none; }
}

/* ---------- Responsive ---------- */
@media (max-width: 960px) {
  .hero-grid, .split { grid-template-columns: 1fr; }
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .footer-grid { grid-template-columns: 1fr 1fr; }
  .stats { grid-template-columns: repeat(2, 1fr); }
}
@media (max-width: 760px) {
  body { font-size: 16px; }
  .nav-toggle { display: inline-flex; }
  .nav-links {
    position: fixed; inset: var(--header-h) 0 auto 0; flex-direction: column; align-items: stretch;
    padding: 1rem 20px 1.4rem; background: var(--bg); border-bottom: 1px solid var(--line);
    box-shadow: var(--shadow); display: none;
  }
  .nav-links.is-open { display: flex; }
  .nav-links a { padding: .8rem 1rem; border-radius: 12px; font-size: 1rem; }
  .nav-actions .btn { display: none; }
  .grid-3, .grid-2, .grid-4 { grid-template-columns: 1fr; }
  .form-row { grid-template-columns: 1fr; }
  .footer-grid { grid-template-columns: 1fr; }
  .stats { grid-template-columns: 1fr 1fr; }
  .hero-art { min-height: 260px; }
}
"""
