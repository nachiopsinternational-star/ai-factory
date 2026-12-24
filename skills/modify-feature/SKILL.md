# Skill: Modify an Existing Feature

## When to use
Use this skill when the user asks to change, fix, or improve an existing feature.

## Steps
1. Read the current code for the feature (HTML, CSS, JS, data).
2. Understand what works and what does not. Check the browser console for errors.
3. Make the smallest change that fixes or improves the feature.
4. Do not rewrite files that already work. Patch only what needs to change.
5. Test: check that the feature works and existing features still work.
6. Update the rolling summary with what changed.

## Rules
- Change as little code as possible. Prefer find-and-replace over full rewrites.
- Keep the same component structure and class names.
- Do not remove features the user did not ask to remove.
- If the change affects data, update data.js and all pages that use it.
- If the change affects styles, update brand.css only, not styles.css.
- Run the quality check after the change.
