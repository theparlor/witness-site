---
title: witness-site .intent folder, context
type: index
maturity: draft
created: 2026-12-16
purpose: One line per file and folder under .intent in the witness-site repo
product: witness-site
---
# witness-site .intent folder, context

Parent: the repo root, indexed in `../CONTEXT.md`. The repo's class declaration (`product_class: document-shaped`)
is in that file's frontmatter, since this repo has no INTENT.md of its own.

| Path | What it holds |
|---|---|
| `retirements/` | The retirement ledger. `LEDGER.md` has one row for every branch, worktree or history rewrite deliberately discarded from this repo, and each `RET-*.md` file is the manifest for one row, with the tag or bundle that still holds the content. Nothing listed there is gone. The session kit writes the rows; do not edit them by hand. |
| `CONTEXT.md` | This index. |

The site check (`tools/site_check.py`) skips this folder, because machines write it: a banned mark in a record here
is fixed where the record is written, never by refusing an unrelated land.
