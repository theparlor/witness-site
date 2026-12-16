---
title: witness-site tests, context
type: index
maturity: draft
created: 2026-12-16
purpose: One line per file in tests/
product: witness-site
---
# tests, context

Parent: the repo root (`../CONTEXT.md`).

| File | What it holds |
|---|---|
| `test_site_check.py` | Tests for `tools/site_check.py`. Each one builds a small site in a temp folder, breaks one thing (the robots tag removed, commented out, flipped or moved; `robots.txt` opened up or deleted; a banned mark typed, written as an entity or drawn from CSS) and asserts that the check refuses it and names the cause. One test runs the check on this repo's real files. Each test carries a comment saying which failure it guards. Standard library only. `session land` runs it before every land. Run it by hand with `python3 tests/test_site_check.py`. |
| `CONTEXT.md` | This index. |
