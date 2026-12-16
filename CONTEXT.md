---
title: witness-site, context
type: index
maturity: draft
created: 2026-12-16
updated: 2026-12-16
purpose: One line per file and folder of the witness-site repo, and what kind of repo it is
product: witness-site
product_class: document-shaped
baseline_compliance:
  tdd: partial
  observability: waivered
  distributed_tracing: waivered
  operational_dashboards: waivered
  rationale: The repo is one static page and its notes, so the only code is a lint of that page (run with its own tests before every land), and nothing here runs as a service, calls a model or sends an event.
---
# witness-site, context

The page for Witness, an append-only record of what actually happened: raw events kept as they arrived and never
destroyed. This repo holds the page as it is served and nothing else. The product itself, its event store, its
intake paths and its tests, lives in the private repo at `Core/products/witness/`. A change to what Witness is or
does starts there. A change to how the page reads is made here, in `index.html`.

## What is here

| Path | What it holds |
|---|---|
| `index.html` | The whole site: one hand-written page with its styles in two `style` blocks, two diagrams drawn as inline SVG, no script, and its two typefaces loaded from Google Fonts. It carries a `noindex, nofollow` robots tag. No build step and no generator writes it, so an edit here is the edit. |
| `README.md` | Two lines for a visitor to the repo: what the page is for and where its source product lives. |
| `robots.txt` | Tells every crawler to stay out (`Disallow: /`) while the page is an unlisted pressure test. |
| `.nojekyll` | An empty marker that tells GitHub Pages to serve the files as they are, with no Jekyll build. |
| `.gitignore` | Keeps desktop session worktrees, per-machine session-end event shards and Python bytecode out of the repo. |
| `AGENTS.md` | Instructions for an agent working here. The block between the session-kit markers is written by the kit installer. |
| `CONTEXT.md` | This index. |
| `tools/` | The site check, the one lint this repo runs on itself. See `tools/CONTEXT.md`. |
| `tests/` | The tests that prove the site check refuses what it should. See `tests/CONTEXT.md`. |
| `.agents/` | The session kit (parallel sessions, one worktree each): its scripts, hooks, policy, task records, handoffs and the residue kept from retired worktrees. Written by the kit installer. Do not edit it by hand, apart from `repository-policy.json` and the handoff and task record of your own session. |
| `.intent/` | Machine-written records about this repo. Today it holds the retirement ledger only. See `.intent/CONTEXT.md`. |

## Working here

- Never edit the primary checkout. Start a session (`python3 .agents/bin/session start <task> --own <path>`), work in
  the worktree it prints, then `session land` and `session finish`. The standard is `.agents/SESSIONS.md`.
- This repo is public and so is its history. Nothing private goes in it: no client names, no personal paths, no
  working notes. The public repo guard reads every push and refuses one that carries a leak.
- The page is unlisted, not private: anyone with the link can read it, and search engines are asked to stay away by
  both `robots.txt` and the robots meta tag in the page. Change both together or neither.
- Page text follows the house writing rule: no em dash, en dash, arrow glyph or ellipsis character.
- A new file gets a row in the table above, or in its folder's own index, in the same commit.
- A land fills its handoff. The policy sets `"handoff": {"enforce": true}`, so `session land` refuses a blank
  Objective, Changed paths, Checks and results, Decisions made, Unresolved risks or decisions, or Safest next action.
  Write `none` where there is nothing to say.

## What runs before every land

`session land` runs two commands from `.agents/repository-policy.json` (the `pre_land` list) on the tree that would
land, and pushes nothing if either fails:

1. `python3 tools/site_check.py`, the site check. It fails when the page loses its `noindex, nofollow` robots tag,
   when `robots.txt` stops shutting out every crawler, or when a page or note carries a banned mark (typed, as an HTML
   entity or as a CSS escape).
2. `python3 tests/test_site_check.py`, the check's own tests. They break a small copy of the site one way at a time
   and assert that the check refuses each one.

Both use the standard library only, make no network or model call, and finish in about a second.

Making the page public is a decision, not an edit. When that decision is made, the two robots files and the site
check change in the same commit, so the gate keeps saying what the page is meant to be.

## Why most tests, evals and telemetry do not apply

The class above is `document-shaped`, as defined in the harness discipline spec
(`Core/frameworks/methodology-library/meta/harness-discipline-spec.md`, section 2.5). One reason per dimension:

| Dimension | State | Reason |
|---|---|---|
| Tests (`tdd`) | partial | There is no product code to unit test. A lint of the documents stands in: the site check and its tests, with the kit's portability check, its secret check and the public repo guard's leak check on every land and push. |
| Observability | waivered | A static page has no running process, so there is no action of its own to report to Witness. The site check runs only inside `session land`, and the land's own event records how many pre-land commands passed and which one failed. |
| Distributed tracing | waivered | Nothing here calls another system, so there is no trace to carry. |
| Operational dashboards | waivered | There is no runtime state to show. The page is either served or not. |

If a build step, a scheduled job or a script that runs outside a land is ever added, this declaration is wrong from
that commit on: change the class, and the tests, Witness events and outcome line that code-shaped repos owe apply
from then.
