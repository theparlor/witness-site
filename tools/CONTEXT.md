---
title: witness-site tools, context
type: index
maturity: draft
created: 2026-12-16
purpose: One line per file in tools/
product: witness-site
---
# tools, context

Parent: the repo root (`../CONTEXT.md`).

| File | What it holds |
|---|---|
| `site_check.py` | The site check. It reads the repo and exits 1, with one line per finding, when `index.html` lacks its `noindex, nofollow` robots tag, when `robots.txt` stops shutting out every crawler, or when a page or note carries an em dash, en dash, arrow or ellipsis character (typed, as an HTML entity or as an escape). It skips `.agents/` and `.intent/`, which machines write. `session land` runs it before every land. Run it by hand with `python3 tools/site_check.py`. |
| `CONTEXT.md` | This index. |
