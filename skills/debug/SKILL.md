# Skill: Debug and Fix Issues

## When to use
Use this skill when a page is broken, a feature does not work, or the quality check fails.

## Steps
1. Reproduce: open the page in a browser and check the console for errors.
2. Read the error message. Find the file and line it points to.
3. Read the relevant code. Understand the root cause.
4. Fix the root cause. Do not patch symptoms.
5. Test: reload the page and confirm the error is gone.
6. Check that the fix did not break other features.
7. Update the rolling summary with what was fixed.

## Common issues
- Broken layout: check header markup. .brand must be inside .nav container.
- Dead button: check that the button has an event listener or href.
- Missing image: check that the image path exists in the repo.
- Low contrast: check --ink and --muted values against --bg/--surface.
- Duplicate init: check that app.js has only one DOMContentLoaded listener.
- Empty page: check that the page has real content, not just a shell.
- JS error: check for syntax errors with node --check.

## Rules
- Fix one issue at a time. Do not bundle unrelated fixes.
- Do not rewrite a file that already works. Patch only the broken part.
- After fixing, run the quality check to confirm.
- If the fix requires new code, keep it small and focused.
