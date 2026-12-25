# Skill: Create a Complete Project

## When to use
Use this skill when the repo is empty or has no app yet. The architect plans the project and the worker builds it step by step.

## Step order (always follow this)
1. Brand foundation: brand.css with colors, fonts, and custom styles. Shared HTML shell with header, footer, and mobile menu.
2. Data: data.js with all real content (products, categories, testimonials, FAQs, contact info).
3. Home page: hero, trust strip, featured items, benefits, story, testimonials, FAQ, contact/newsletter. At least 5 sections.
4. Shop/catalog page: product grid, search, filter, sort.
5. Detail page: single product view with add-to-cart.
6. About page: brand story, team, values.
7. Contact page: form, address, map, hours.
8. App logic: search, filter, sort, cart drawer, checkout, forms, scroll reveal, mobile menu.
9. Polish: fix broken links, layout, and console errors. Do not rewrite working files.

## Rules
- Plan 8 to 10 steps. Each step fits in one worker reply (about 15 KB of code).
- Each step lists exact files and features it completes.
- Steps are in dependency order: data before pages, pages before logic, logic before polish.
- A feature is complete only when both HTML and JS are written.
- Use the templates in templates/ as a starting structure. Replace placeholder content with real content.
- Never leave a feature half done. Finish it before moving to the next step.
- Write complete files. No placeholders, no TODO, no cut-off arrays.
- Every page links styles.css, brand.css, and app.js.
- Every page has <main> and <footer> elements and a viewport meta tag.
- Every icon button and toggle has an aria-label.
- Use inline SVG or CSS art for images. No broken image paths.

## Quality bar
- Home page has 5+ sections and 250+ words of visible text.
- Catalog has 12+ items with name, price, category, description, and rating.
- All nav links, buttons, forms, search, filter, sort, and cart work.
- No href="#", no empty pages, no lorem ipsum.
- app.js has one init block and one DOMContentLoaded listener.
- Text contrast: --ink on --bg/--surface reaches 7:1, --muted reaches 4.5:1.
- Responsive: grids stack at 768px, hamburger menu works.
