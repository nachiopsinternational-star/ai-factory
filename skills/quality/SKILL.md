# Skill: Quality Checklist

## When to use
Use this skill before marking a task as done. Run through every item.

## Checklist
- [ ] Every page links styles.css, brand.css, and app.js.
- [ ] Every page has <main> and <footer> elements.
- [ ] Every page has a viewport meta tag.
- [ ] Header markup matches the canonical layout: .brand, .nav-links, .nav-actions, .nav-toggle inside one .nav container.
- [ ] Every icon button and toggle has an aria-label.
- [ ] Cart persists to localStorage.
- [ ] Forms validate and show a success state.
- [ ] CSS has at least 15 rules and @media for responsive design.
- [ ] No href="#" links. Every link goes to a real page or section.
- [ ] No empty pages. Every page has real content.
- [ ] No lorem ipsum or placeholder text.
- [ ] Every image path exists in the repo or is inline SVG/CSS art.
- [ ] Home page has 5+ sections and 250+ words of visible text.
- [ ] Catalog has 12+ items with name, price, category, description, and rating.
- [ ] Product descriptions are 2 specific sentences, not generic one-liners.
- [ ] Deals and best sellers reuse products from the main list by id.
- [ ] app.js has one init block and one DOMContentLoaded listener.
- [ ] Text contrast: --ink on --bg/--surface reaches 7:1, --muted reaches 4.5:1.
- [ ] Responsive: grids stack at 768px, hamburger menu works.
- [ ] Forms validate and show success state.
- [ ] Cart drawer opens, adds, removes, totals, persists to localStorage.
- [ ] Mobile menu opens and closes.
- [ ] Scroll reveal works.
- [ ] No console errors.
- [ ] Quality gate passes (run_quality_checks returns passed=True).

## Rules
- If any item fails, fix it before marking done.
- Do not skip items. Check every one.
- If a check cannot be verified (no browser), note it and move on.
