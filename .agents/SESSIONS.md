---
title: Sessions and branching in this repo
type: standard
maturity: ratified
created: 2026-09-23
managed_by: org-design-tooling/repo-kit (this file is overwritten on every kit update; put repo-specific rules in .agents/WORKFLOW.md)
authority: WS-DDR-131 in theparlor/workspaces-governance, ratified 2026-09-23
---

# Sessions and branching in this repo

## Why this exists

Two sessions can work on this repo at the same time, on two different questions, and both
can land. That only works when neither session writes to the shared checkout. Each one works
in its own copy (a git worktree) on its own short-lived branch. When a session is done, it
rebases onto whatever main now holds, including anything the other session already landed,
runs the checks on the machine, and lands as one squashed commit on main.

## The rules

1. **Main is the only long-lived branch.** The primary checkout stays on main. Nobody edits
   it, human or agent. It only ever moves forward by `git pull --ff-only`.
2. **One session, one worktree, one branch.** A session worktree lives in one of two places
   and nowhere else. A worktree the kit makes (`session start <task>`) is a sibling of the
   primary checkout named `<repo>-wt-<task>`, on branch `agent/<provider>/<yyyy-mm-dd>-<task>`,
   cut from `origin/main`. A repository whose parent folder sits outside the governed tree names
   a folder inside its own checkout as `worktree_home` in `.agents/repository-policy.json` (kit
   43), and the kit makes the same `<repo>-wt-<task>` there instead: the Workspaces root repo
   uses `.worktrees`, because its sibling would land in the home folder, outside every placement
   rule. The folder must stay inside the checkout and be one git ignores, or `start` refuses
   before anything is created. A worktree the Claude desktop app makes when a session opens from
   the repo's own folder lives at `<repo>/.claude/worktrees/<name>`, on the app's branch name;
   it is already isolated and gitignored, and it is the worktree that session uses. Inside it,
   `session start <task> --here` writes the task file and handoff of rule 3 without cutting a
   second worktree. A worktree anywhere else (a session scratchpad, `/tmp`, a copy outside the
   repo's folder) is not a session worktree and the hooks refuse it. A gate that refuses one of
   the two valid places is wrong; correct the gate, never move the work to satisfy it.
3. **Say what you own.** `session start` writes a task file under `.agents/tasks/` and a
   handoff under `.agents/handoffs/`. Name the paths you expect to change with `--own`.
   Overlap between two live sessions shows up in `session status` before either lands.
4. **Land small and the same day.** A branch lives for one unit of work. Anything that
   cannot land the day it starts is scoped too big: split it.
5. **Settling two sessions.** Whoever lands second rebases onto the first one's result.
   A conflict is analysis work, not a text merge: read what both sessions meant, keep both
   intents, then continue. Never discard the other session's change to make yours apply.
6. **Land locally by default, as one squashed commit.** `session land` squashes the branch onto
   `origin/main` and pushes it as a fast-forward: no pull request and no pull-request CI run,
   because the checks already ran on the machine (WS-DDR-143 amendment 2026-09-24). It uses a
   pull request (squash merge, branch deleted on merge) only when the change touches an ask
   path (rule 7), when main has a ruleset or protection that requires a pull request or status
   checks, or when you pass `--pr`. A direct push GitHub refuses as protected falls back to a PR.
7. **Ship, show, ask.** Changes inside your owned paths ship: they land locally, or the PR
   merges when checks pass. Paths listed in `ask_paths` in `.agents/repository-policy.json`
   go through a PR that waits for a human.
8. **Regenerable output is not committed from a working branch.** If a pipeline can rebuild
   it, it is gitignored or landed by that pipeline's own snapshot step.
9. **Never destroy another session's work.** No `reset --hard`, no `clean`, no stash of
   changes you did not make, no worktree removal while it has uncommitted changes.

## The commands

Run from inside the repo: the primary checkout or any of its worktrees. The repo is the one the script
lives in (the parent of `.agents/`), never merely the one the shell is standing in. A shell in a
different repository gets one line naming both, exit status 2, and nothing changes: `cd` into the repo
and run it again, or pass `--here` to act on the repository the shell is in (`start --here` also adopts
the worktree, rule 2). A shell in no repository uses the script's own. Each run reports one event to
Witness when Witness is on the machine (WS-DDR-150); a missing or failing Witness changes nothing.

```bash
python3 .agents/bin/session start <task> --own <path> --objective "<one line>"
```

Creates the worktree and branch and prints the worktree path. Do all your work there. It first
checks free disk, and refuses when the new checkout would leave too little (kit 21, below). A
batch that runs lanes in parallel passes `--batch <id>` on each lane and asks `session capacity`
first (kit 41, below).

```bash
python3 .agents/bin/session status
```

Lists every live session on this repo: its branch, what it has changed, how far behind main
it is, and any file two sessions both touch. It also prints how far behind `origin/main` the
primary checkout is (`primary: N behind`), so a landed change that has not reached the shared
checkout is visible before anyone opens a stale file from it. Since kit 35 it also gives each
session's backup on origin (current, behind, failing or none, with its age), names a land stopped
at a rebase conflict by its branch, and says first when backups are off in the shell.

```bash
python3 .agents/bin/session status --all
```

The same, plus what the remote holds for every clone: each claimed or backed-up task, its holder,
its age and whether it is ahead of main. Read-only, and it needs no person to be set (kit 40, below).

```bash
python3 .agents/bin/session resume <task, branch or backup ref>
```

Continues another clone's unlanded task as a new attempt of your own: a new branch, worktree and
task record that cite the attempt they continue. The earlier attempt is only read (kit 40, below).

```bash
python3 .agents/bin/session land
```

Run inside your worktree once your work is committed. It closes your task file (folded into
your last commit when that commit has not been pushed yet, so there is no separate
`session: close` commit to pay CI for), rebases onto `origin/main`, runs the audit, the
repository's own pre-land commands (if it declares any) and the portability check, then lands:
by default as one squashed commit pushed straight to main
(retrying the rebase if another session landed in between), and through a PR where rule 6
says so, squash-merging it or leaving it open for a human when it touches an ask path.
`--pr` forces a PR; `--no-merge` opens one and leaves it. When the landing completes in line,
`land` also fast-forwards the primary checkout; when a PR's auto-merge is armed (checks still
running) the primary lags until `finish` runs or the hub's primary-ff sweep passes, and `land`
says so. If the rebase hits a conflict with another of your own sessions it stops and lists
the files: resolve them by meaning, `git add` them, `git rebase --continue`, run `land` again.
A conflict with another person's landing is refused instead, and the two owners decide (kit 40, below).

After a landing your branch points at the commit that landed it (same files, so nothing in the
worktree changes), and you can keep working in the same worktree and land again: the next `land`
replays only the new commits. A branch that still carries commits that already landed (a PR that
auto-merged after main moved, or a branch landed by a kit before version 12) has them skipped
before the rebase, and `land` says how many. Without that skip, the old commits were replayed onto
their own squash, and batches that touched the same lines conflicted with themselves under a
message that blamed another session. `finish` counts a merged PR as done only when it merged the
branch's current head.

A file your branch stops tracking (`git rm --cached`, usually with a `.gitignore` entry) stays on
disk through `land`. Without help it would not: the rebase checks out a main that still tracks the
file, git replaces an ignored file there without asking, and replaying your untrack commit then
deletes it. So before rebasing, `land` copies each such file into this worktree's git dir
(`session-kept/`, where no checkout, rebase or clean reaches) and puts it back afterwards. If a
conflict stops the rebase first, the copy waits there and the next `land` restores it. A copy is
never put over a file something has written since: `land` names both, and `finish` refuses to
remove the worktree, which would delete the kept copy, until you have merged them by hand and
deleted the kept one.

```bash
python3 .agents/bin/session finish
```

After the merge: fast-forwards the primary checkout, removes your worktree (only if it is
clean) and deletes the local branch. Before the removal it keeps every ignored file the way
`retire` does (kit 35, below), and stops with nothing removed when one cannot be kept.

```bash
python3 .agents/bin/session retire --reason "<why, in a few words>"
```

For work that will not land: abandoned, superseded, or a run that failed half way. Run inside the
worktree (or from the primary with `--task`). Everything uncommitted becomes one snapshot commit, the
tip is tagged `archive/<branch>-<date>` and the tag pushed, a ledger row and manifest land on main, and
the worktree and its local branch are removed. Nothing is lost: the manifest names the recover command
(`git checkout -b <branch> <tag>`). `--dry-run` checks and changes nothing. Kit 29, below.

```bash
python3 .agents/bin/agent_repo_audit.py --check
```

Read-only checks: read-only roots untouched (a byte-identical move that stays inside the root, a
deletion whose bytes remain at another path under it, and an index file such as CONTEXT.md at any
depth are not edits of an original; kit v16), generated output has its source, no session
scratch paths in code, no two live tasks own the same path. A new path filed under a date-named
folder of a read-only root is a warning, never an error (kit 36, below).

## Checks run on this machine, before the push

`.agents/bin/portability-check` is the check GitHub Actions used to run on every push: the
repo's own no-hardcoded-home test (`test_no_hardcoded_home.py` or `test-no-hardcoded-home.sh`,
wherever it is tracked; pytest is not needed; module-level `test_*` functions and
`unittest.TestCase` classes both run, and a file that runs no test fails) and a syntax check
of every tracked `*.sh` and `*.bash` by its shebang. Paths under `external_read_only_roots` and `portability_exclude` in
`.agents/repository-policy.json` are skipped. It runs in three places:

1. **Before every push**, as a git pre-push hook: `.agents/hooks/pre-push`, turned on per clone
   by `session start`, `session land` and the kit installer as a config hook
   (`hook.session-kit-portability.*`, git 2.54 or later). A config hook runs beside any pre-push
   hook the repo or a tool already has; it never replaces one. On an older git the kit writes a
   `.git/hooks/pre-push` shim, but only where no pre-push hook exists.
2. **In `session land`**, after the audit and before the push. A failure stops the land.
3. **In CI, as a backstop only.** Where the kit manages `.github/workflows/portability.yml`, it
   runs on pushes to main and on pull requests, only when a file the check reads changed, and a
   newer run on the same ref cancels the older one. A hand-customized workflow is left alone.

Fix a failure here; do not push around it.

### The repository's own pre-land commands (kit 18)

A repository can name commands that must pass before anything reaches its main branch: a list
under `pre_land` in `.agents/repository-policy.json`, each entry
`{"name": "...", "run": ["{python}", "path/to/check.py"], "timeout_s": 300}`. `{python}` is the
interpreter running `session`; a relative path is relative to the worktree. `session land` runs
them in the session worktree, in order, on the tree that would land: after the rebase onto
`origin/main` and the audit, before the portability check and the push, and again whenever
another session lands first and the land rebases a second time. A command that exits non-zero
stops the land with exit status 1: nothing is pushed, and the branch and the worktree stay as
they were. A command that outlives its timeout is killed with its whole process group and run
again (kit 45), up to `SESSION_PRE_LAND_RETRIES` more times (default 2) after a pause of
`SESSION_PRE_LAND_RETRY_PAUSE_S` seconds (default 120): a timeout on a loaded machine has found
nothing wrong, and on 2026-12-02 Cast's gate timed out at a load average near 110, stopped an
unattended run, and passed unchanged two hours later. A command that stops itself at an inner
time limit says so by exiting 75 (EX_TEMPFAIL, "could not finish judging") and is retried the
same way. Only when every attempt times out does the land stop, with exit status 1, as for a
failure. The last 40
lines of its output are shown either way. A policy file that does not parse, or an entry with
no name, no `run` list or a timeout outside 1 to 1800 seconds, stops the land too, so a broken
declaration never turns the gate off without a word. The default is none (`"pre_land": []`).

Keep them fast and local: they run on every land of every session. Cast's is its
`gate`-marked tests (`engine/scripts/gate_tests.py`, under a minute, no model call, no
network), added after a test encoding a pipeline invariant stayed red on every branch for
four days in September 2026.

### Declared registers keep a unique key (kit 27)

A repository that keeps registers as CSV files (one row per thing, a key in one column) can
declare them under `csv_unique_key` in `.agents/repository-policy.json`:

```json
"csv_unique_key": [{"glob": "Inventory/photos/index.csv", "key_column": 1}, "Inventory/*.csv"]
```

A plain glob keys on the first column; the first entry a path matches wins, so list the specific
ones first. The audit that `session land` runs then refuses any declared CSV the change touches
that has a key used twice, its header again as a data row (judged on the cells beside the key,
because a resolver may have renumbered it), or one row kept twice under two keys. Those are the
three marks a rebase conflict over a whole appended register leaves: on 2026-09-26 a land pushed
a plan register with its header as a data row and 31 rows kept twice, and the audit reported no
findings. The audit line reads `checked: csv_unique_key: N declared register(s) in this change
checked`. Registers the change did not touch are not judged, so older debt never blocks an
unrelated land. The default is none.

### A land never reverts another session's landing (kit 19)

Every worktree of a repository shares `refs/remotes/origin/main`, and each session's `git push`
moves it. Through kit 18, `land` rebased onto `origin/main`, ran its checks (about a minute with
a pre-land gate), then built the squash with `origin/main` read again as its parent. When a
sibling session landed in that minute, its landing became the parent while the tree was still
the older base plus this branch: the push was a fast-forward, the retry never ran, and main lost
the sibling's files (Cast e2bcc5811, 466d01305, 51487a026 and 7f6dfcbaf, 30 September 2026).

Now `land` reads `origin/main` once, rebases onto that commit and builds the squash on that
same commit. If main moved meanwhile, the push is refused as non-fast-forward and the land
fetches, rebases and runs the checks again. A guard also refuses, before the push, any squash
that changes a path none of the branch's own commits touched: that can only be another
session's landing being undone. Nothing is pushed; land again.

### Reading another session's worktree never takes its lock (kit 20)

`session status` reads every live session's worktree, and `session start` does the same to list
them. A plain `git status` refreshes the index as a side effect: it takes that worktree's
`index.lock` and holds it while it walks the worktree. Through kit 19, the session that owned the
worktree could have its own `git add` fail in that moment ("index.lock: File exists"); a land
that did not check its add committed half of its files (Cast, 30 September 2026).

Now every read the kit makes of a worktree runs with `GIT_OPTIONAL_LOCKS=0`. Git then skips the
optional refresh and takes no lock; what the read reports is the same. The kit's own writes
(fetch, rebase, commit, the primary's fast-forward) take their locks as before. A script of your
own that inspects another session's worktree should do the same:
`GIT_OPTIONAL_LOCKS=0 git -C <worktree> status`.

### Free disk before a new worktree (kit 21)

Every session worktree is a full checkout: 0.65 to 3.5 GB each across these repos. On 2 October
2026 about 105 of them had piled up on one machine, the disk fell to 2 GB free, and nothing had
said a word as each one was cut.

Now `start` measures the disk that will hold the new worktree before `git worktree add`, and
estimates the checkout from the sizes git records for the base tree (`git ls-tree -r -l`, under a
second even for the largest repo; it never walks the primary). Then:

- If the checkout would leave less than 10 GB free, `start` refuses: exit status 1, no worktree,
  no branch, no task file. The message gives the free space, the estimate, the floor and how many
  worktrees this repo already has, and says what to do: `session status` to see them, `session
  finish` in each one that has landed. The hourly worktree reaper (`com.brien.worktree-reaper`)
  retires landed, idle worktrees on its own.
- If it would leave less than 25 GB, `start` goes ahead and prints a line beginning
  `session: WARNING: LOW DISK` on stderr.
- `start --here` checks nothing out, so it only ever warns.
- Anything that goes wrong while measuring prints one note and the start goes ahead unguarded.

`SESSION_MIN_FREE_GB` and `SESSION_WARN_FREE_GB` move the two lines. `SESSION_ALLOW_LOW_DISK=1`
starts anyway, for that one command. The Witness event of a `start` carries the numbers
(`free_gb`, `estimate_gb`) and the result (`disk_guard`: `guard_ok`, `guard_warn`,
`guard_refused`, `guard_overridden`, or `guard_skipped` when measuring failed); a refusal is
reported as `blocked` with reason `low_disk`.

### Batch lanes wait above a batch line (kit 41)

The floor judges one start at a time. On 18 November 2026 a persona batch cut fourteen
worktrees of one repository at once, and its fetch step cut one more for each landing. Every
start passed the floor on its own, but the checkout grew from 1.4 to 5 GB within a day as the
batch's pages landed. The next day ten such worktrees held 44 GB and the disk had 6.9 GB free.

A lane a batch cuts for width is optional, so it may only use the space above a higher line:

```bash
python3 .agents/bin/session capacity --lanes <N> --json
python3 .agents/bin/session start <task> --batch <batch id> --own <path>
```

- `capacity` measures free space and what one more lane takes (each file rounded up to the
  4 KiB block the disk gives it, which matched a measured 5.0 GB lane to within 1 percent), and
  says how many of N lanes fit above the batch line now: `start` that many, `queue` the rest.
  Exit 0 when all fit, 75 when some must wait, 1 when it could not measure. It changes nothing.
- `start --batch` cuts the lane only if the disk stays above the batch line after it. If not,
  it exits 75 and creates nothing: no worktree, no branch, no claim, no task file. Exit 75 means
  the lane is queued, not failed. `SESSION_ALLOW_LOW_DISK=1` does not admit a batch lane.
- A queued lane starts once a running lane has landed and `session finish` has freed its
  checkout. Ask `capacity` again then.
- The batch line is the warning line (25 GB) unless `SESSION_BATCH_FREE_GB` moves it. The room
  between it and the 10 GB floor stays for the worktrees that land work (a fetch step's land
  worktree, a batch's close) and for swap, which uses the same disk. Those start without
  `--batch` and are judged by the floor alone, so a batch's own lanes never take the space its
  landings need.
- The task record of a batch lane carries `batch: <id>`. The Witness event carries `lane_gb`,
  `batch_line_gb` and `batch_guard` (`batch_admitted`, `batch_queued`, or `batch_skipped` when
  measuring failed, which lets the start go on to the floor); a queued lane is reported as
  `blocked` with reason `batch_line`. The batch name is not in the event.

### A worktree can share the primary checkout's disk blocks (kit 48)

A session worktree is a full checkout. In a repository whose tree is large and mostly unchanged
from one session to the next, every worktree pays for all of it again: on 15 December 2026 two
or three worktrees of one repository at once (7.5 GB each, 7.2 GB of it a corpus the sessions
read but rarely change) took the main machine's disk to 0 GB free, and the containers running
on it broke.

A repository opts in with one key in `.agents/repository-policy.json`:

```json
{"worktree_clone": true}
```

Then `start` and `resume` fill each new worktree from the primary checkout:

- Every regular file whose blob and mode at the base are the ones the primary's index holds is
  cloned (`clonefile`, on APFS): the clone shares the primary file's disk blocks until either
  copy is written, so it costs about 1 KiB of metadata, not its size. Writing to the clone never
  changes the primary's copy.
- Git then proves every clone: the worktree's index is built from HEAD and `git update-index
  --refresh` hashes each clone against it. A primary file that was edited, or is mid-write, fails
  that proof. Then the `git reset --hard` that `git worktree add` itself runs writes every file
  that was not proven, and the post-checkout hook runs as it would after `git worktree add`.
- The result is a whole checkout. Nothing is left out, so every tool, test and robot reads and
  writes it as before, and `land` sees every change. `start` prints one line: how many of the
  checked-out files are clones and how many git wrote.
- The free-disk guard (kit 21) and the batch line (kit 41) count only what git will write plus
  the clones' metadata, and the Witness event of the start says so (`estimate_by_clone`), with
  `clone_files`, `clone_planned`, `checkout_files` and `fill_s`.
- A volume that cannot clone (another volume than the primary's, a filesystem that is not APFS)
  gets a plain checkout with one note; so does a run in which cloning fails part way.
  `SESSION_WORKTREE_CLONE=0` turns it off for one command. Without the key nothing changes.

The cost is time: git hashes every cloned file once, so a start takes longer than a plain
checkout (measured on that repository: 78 s against 37 s, for 104 MB of disk against 8.2 GB). `finish`
removes the worktree as before; removing a clone frees only its own metadata and whatever the
session wrote.

### Content changes over 25 files land as a reviewed diff (KF-11, kits 23, 34, 52 and 53)

On 2 October 2026 agents rewrote about 1,450 private files in place across many repos and landed
them the same day, unread. Rule KF-11 of the knowledge farm rules
(`Core/products/_intake/2026-10-03-knowledge-farm-projection/rules/knowledge-farm-rules.md`, under
the Workspaces root) says a content change over 25 files, counted per session and per day, lands
only as a reviewed diff.

`land` counts content files: the prose and data files the landing changes. Prose is markdown
(`.md`, `.markdown`, `.mdx`), plain text (`.txt`, `.rst`, `.adoc`, `.org`) and the extensionless
`README`, `CHANGELOG`, `LICENSE` and the like; data is YAML, JSON (`.json`, `.jsonl`, `.ndjson`),
CSV and TSV. Code, images and binaries are not content (kit 34: in its first four weeks the count
fired five times in one product repo, every time on new code and test fixtures, never on rewritten
words). Nor is JSON or YAML a program wrote: under a `fixtures/` or `__fixtures__/` folder, named
`*.gen.*` or `*.generated.*`, or naming its generator in its first kilobyte (a top-level
`generated_by:` or `generated_from:` key, or a `# generated by`, `# @generated` or `# DO NOT EDIT`
comment line; a bare `# Generated: <date>` note is not a stamp). Every earlier exclusion still
applies: `.agents/`, lockfiles (`package-lock.json`, `uv.lock`, `go.sum` and the like) and generated
output (the repository's `generated_patterns`, any `kf11.exclude` globs in
`.agents/repository-policy.json`, files marked `linguist-generated` in `.gitattributes`, and
`node_modules`, `__pycache__`, `.venv`, `dist`, `generated`, minified and map files,
`.intent/observability/`). A repository whose words live in another format counts them with
`kf11.include` globs (`"kf11": {"include": ["**/*.html"]}`, same matcher as `exclude`). A deletion
of a prose or data file counts. It adds up two totals, so splitting the work into small lands does
not dodge them:

- this session: this land plus every earlier landing of the same branch;
- today: this land plus every landing today in this repository by the same agent (`AGENT_NAME`,
  else the task's provider), read from main's history and from this clone's ledger
  (`session-kf11.jsonl` in the common git dir, which also holds PR landings).

When either passes 25, `land` prints a `KF-11 ADVISORY` naming the counts and the rule, writes a
per-file table (path, change, lines added and removed) between `<!-- kf11:start -->` and
`<!-- kf11:end -->` in the session's handoff, commits it with the work, and reports `kf11` in its
Witness event (`under`, `advisory`, `reviewed_pr`, `refused`, `approved`, `reviewed` or `rejected`,
with the three counts, `kf11_verdict`, `kf11_not_prose_files`, the paths left out as code or
machine-written data, and `kf11_review`, what the automated review answered). The handoff is the PR
description on the PR route, so the reviewer reads the table there.

The block carries the reviewer's answer on one line (kit 34). Until someone answers it reads
`- Reviewer verdict: (blank)`. The reviewer's yes or no is written back by the land that follows
the review:

    python3 .agents/bin/session land --kf11-verdict yes --kf11-reviewer "Brien"

`land` rewrites the block with `- Reviewer verdict: yes, by Brien, at <time with offset>`, commits
it with the work and reads the line back from the file before it goes on. Both flags are needed
together; one without the other refuses before anything changes. A `no` is recorded the same way,
committed on the session branch, and refuses the land (exit status 1, nothing pushed). A verdict
on a land under the threshold has no block to go in: a `no` still refuses, a `yes` is noted and
not recorded. The reviewer's name stays in the handoff; Witness gets only `yes`, `no` or `blank`.

With no verdict and no `--no-merge`, the review is the repository's automated land review (kit 53).
Brien ruled this on 24 December 2026: no person reads diffs at the rate agents land them, and the
land review had been skipping changes that were only documents, which are what the rule is about.
When the land holds content, `land` writes a request file (the land's content files, and where the
answer goes) and names it to the pre-land commands in `SESSION_KF11_REQUEST`. A land review that
knows the contract reads the prose and data with the code and writes one JSON answer. After the
pre-land commands, `land` writes that answer into the block on its own line, `- Automated review:`,
and takes one of these routes:

- **A full read with nothing important about the content.** That is the review. The land goes on
  and nobody else is asked; the verdict line stays blank and the block says no person was asked
  to answer it. Under enforcement the land goes through a PR and merges.
- **An important finding about the content.** A person is asked: the land takes the PR route and
  the PR is left open, whatever flags were passed. The block names the report and the numbers of
  the findings. Their words stay in the report, on the machine that ran the land, because a
  finding can name people. The person answers with the verdict flags, as on any review route, and
  what the review found stays in the block beside the answer. The finding stands until a person
  answers yes, or the content changes and a full read of it comes back clean. A later read that
  fails, is skipped or does not raise the finding again does not lift it, and neither does a
  change to the code alone or a person's no (which refuses that land). Auto-merge that an
  earlier land armed on the PR is turned off before the branch is pushed, as it is on any land
  left open for a person, and on a person's no.
- **No full read.** No answer (the repository declares no land review, or it was off), a review
  that failed or was skipped, or a read the reviewer could not finish is written as
  `- Automated review: none.` with the reason, never as a review. The land then goes on as advice
  or is refused under enforcement.

A land that holds no content files of its own (over the threshold only by the session's or the
day's count) sends no request, and its block says there was nothing to read. A land stopped by a
pre-land command before the answer is read leaves `- Automated review: not recorded yet`, and the
next land asks again; if the answer already names a content finding, that is written before the
land stops. A verdict and `--no-merge` send no request: there a person is the reviewer. Each
settled line ends with a content mark, a short hash of the land's content files as they stand. On
a person's route an earlier clean read stays in the block only while the mark still matches, so a
read is never shown beside content it did not read; an earlier finding always stays, and says so
when the content has moved on. A finding that stands is kept in the block and in this clone's
ledger, so a handoff written again without its block does not lose it, and while it stands the
land stays on the review path even when taking files out has put the change under the threshold.
A land that reuses an open PR rewrites its description from the handoff, so the person asked reads
the block as it is now.

Where no full read came back, the rule is advisory today and the land goes on. Such a land asks
nobody (kit 52): its block says that it went through without a person reading it, and its blank
verdict line is the record of that, never a question waiting for anyone. The only writer of the verdict line is a `land`, so once the change is
in there is nothing for a person to fill. On a review route (`--no-merge`, enforcement, a verdict
passed, a change that touches an ask path) the block tells the reviewer how to answer, as before.
A change that touches an ask path keeps the instruction under `--local` too, because a refused push
still leaves its PR open for a person. To land for review, run
`python3 .agents/bin/session land --no-merge`: it opens a PR and leaves it for a human, with the
verdict line blank. After the review, `session land --kf11-verdict yes --kf11-reviewer NAME` from
the same worktree records the answer and merges that same PR (a yes on a branch that is on origin
takes the PR route). `SESSION_KF11_ENFORCE=1`, or `"kf11": {"enforce": true}` in
`.agents/repository-policy.json`, turns the advisory into a refusal (exit status 1, nothing pushed)
of every route but `--no-merge`, unless the verdict is yes or the automated review read the content
in full and found nothing important in it: then the land goes through a PR (the route the rule
names) and merges.

### No commit on the primary, and one session per working tree (kit 28)

Two failures the kit's own hooks did not reach until now, both recorded as signals first.

On 23 September 2026 a session committed directly on a primary main. The commit was meant to carry
one file; it carried nine, because an earlier session had staged a pre-fix state of eight paths and
walked away, and `git commit` commits whatever is staged. Fixes already on origin were reverted
locally and every fast-forward pull on that machine refused until main was re-pointed. The Claude
Code write guard blocks edits into a primary, but a commit is a git command, which it never gates.

On 27 August 2026 two sessions worked one clone. A checkout in the second moved HEAD under the
first, and from then on 25 commits from both sessions landed on one branch in strict alternation,
each authored believing it was on its own branch, while `git push <branch>` reported success for an
hour pushing a branch that had not moved.

Now `.agents/hooks/pre-commit` runs `session commit-guard` before every commit, activated per clone
beside the pre-push check (config hook `session-kit-commit-guard`; a shim on an older git only where
no pre-commit hook exists). It refuses, exit status 1, nothing written, the index as it was:

- **a commit in the primary checkout** (rule 1), naming how many paths are staged there and the
  `session start` to run instead. A repository with no `origin/<base>` yet (one being seeded) is not
  judged. `session status` now also names paths staged on the primary, so a stale index is a
  visible finding and not a trap for the next commit.
- **a commit on a branch this worktree was not started on.** `start` pins the worktree to its branch
  and to the session that started it (`<git dir>/session-pin.json`, for a sibling worktree and an
  adopted desktop-app worktree alike). A commit on any other branch is the 27 August move, and the
  message says how to go back (`git switch <pinned branch>`).
- **a commit from a second session** while the pin names the first (Claude Code's
  `CLAUDE_CODE_SESSION_ID`; `SESSION_KIT_SESSION_ID` for any other harness). With no identity on
  either side nothing is judged.

Each bypass is for one command, named in the refusal, and reported to Witness:
`SESSION_ALLOW_PRIMARY_COMMIT=1`; `SESSION_ALLOW_BRANCH_CHANGE=1` (re-pins to the branch you are
on); `SESSION_ALLOW_SHARED_WORKTREE=1` (re-pins the worktree to you: a hand-off from a session that
is gone). `session land` run by a session other than the one that started the worktree treats its
close commit as that hand-off, says so, and goes on. Since kit 42 the pin also carries the owning
session's process (Claude Code's `CLAUDE_PID`; `SESSION_KIT_SESSION_PID` beside
`SESSION_KIT_SESSION_ID` for any other harness), and `land`, `finish` and `retire` run by another
session are refused, with nothing changed, while that process is still running: a hand-off is for a
lane that is gone. A session that was resumed runs as a new process, and its pin follows it at its
next commit or kit command there. `SESSION_ALLOW_SHARED_WORKTREE=1` passes the check for one
command. Not judged: a pin with no process on it, and a caller with no session identity (a person's
terminal, the hourly sweep). The kit sees its own commands and commits only: it cannot stop another
session writing files into the folder. A worktree without a pin (made before kit 28,
or by hand) commits as before. The guard fails open on its own errors and when python3 is missing;
its Witness event (`org_design_tooling.session_kit`, verb `commit-guard`) carries the outcome, the
reason or bypass, whether the checkout is linked and the staged count, never a path.

### Unlanded work is backed up, retired on purpose, and never stuck in silence (kit 29)

On 23 October 2026 twenty session worktrees had sat 3 to 20 days with commits that existed only on one
machine's disk; one held the only copy of a client chat extract. Their sessions had ended before
`session land` (killed, rate-limited, a person walked away, a scheduled job failed), a session branch is
never pushed before land, and the hourly worktree reaper rightly refused to remove unlanded work but said
so only in a log nobody reads. Four changes:

- **A backup after every commit.** `.agents/hooks/post-commit` (config hook `session-kit-wip-backup`,
  beside any post-commit hook the repo has) starts `session wip-backup` in the background after every
  commit on an `agent/*` or `claude/*` branch. It pushes the branch tip to origin as
  `refs/wip/<branch>`. That is a backup, not a landing: GitHub lists a ref outside `refs/heads` as no
  branch and runs no workflow for it (probed 2026-10-23 on a repo whose workflow runs on every push), and
  the pre-push check skips backup refs and archive tags. A commit never waits for it and never fails for
  it; offline the push simply fails, quietly, and since kit 35 its result is recorded where `session
  status` shows it. It needs only `git push` (no `gh`).
  `SESSION_WIP_BACKUP=0` turns it off for one command. `land`, `finish` and `retire` delete the ref.
- **`session retire`** (the command above) is the manual path for work that will not land. It refuses,
  changing nothing, while a rebase or merge is in progress, while a stopped land keeps copies aside, when
  an uncommitted file is over 100 MB (GitHub refuses one; each is named), or when more than 2 GB of ignored
  files would need comparing. Ignored files the primary lacks are moved there; where both hold a different
  copy, the newer takes the primary's path and the older is archived (kit 31, below); regenerable ones (`.venv`,
  `node_modules`, caches) go with the worktree. The task record is marked `retired` inside the snapshot.
  The snapshot is built with a temporary index, so no hook can leave it half staged; it never lands on
  main. Where GitHub has archived the origin (read-only), the tag stays local and the ledger row and
  manifest land in the Workspaces root's `.intent/retirements/` instead. The routine and record format
  live in `.agents/bin/retirement.py`, shared with the reaper. Since kit 42 the record lands only
  after a last look at the ignored files that are to move; when a later step still stops, a second
  ledger row says NOT FINISHED and names where the worktree is, and running `retire` again finishes
  it with no second manifest and a row that says it finished. Since kit 50 a committed file over
  GitHub's 100 MB limit takes the archived origin's route: retire finds it among what the tag push
  would send and does not push (a push GitHub refuses with GH001 is read the same way), keeps the tag
  local, lands the record in the Workspaces root, and removes the worktree; the record says
  `github-file-size-limit` and names the file. A second retire of the same tip reuses the archive tag an
  earlier day made for it. Since kit 51 a manifest named for a minute that already has one takes -2,
  -3, and the record commit never replaces a manifest already on origin.
- **Robot runs.** A scheduled job's session is a robot's when its task name (the branch's last segment
  without the `YYYY-MM-DD-` the kit adds) starts with a prefix listed in this repo's
  `.agents/repository-policy.json`, or when it was started with `session start <task> --robot`
  (which writes `"robot": true` into the task record):

  ```json
  "robot_tasks": ["nightly-freshen", "auto-library-watch"]
  ```

  The reaper reads the list from `origin/main`, so land the policy change first. A robot's worktree that
  is unlanded (or holds uncommitted work), idle a day and superseded (a later run of the same job
  has landed: its task record is on main and says complete) is retired by the reaper through the
  same routine, with a ledger row, and named in the session block for a week (kit 56), because its work is on
  the tag and not on main. One that is not superseded is reported as stuck (next point), within half
  a day and with the reason its last commit gives after "kept, not landed:" (kit 56), so a job that keeps work
  it could not land should commit it with those words.
- **Stuck worktrees are said out loud.** Every reaper run rewrites
  `<Workspaces>/.intent/observability/stuck-worktrees.json` with each worktree left unlanded or refused for
  over 48 hours (a scheduled run's after 12): where it is, its branch, how long idle, why, how many commits are on
  no origin branch, whether its backup ref is current, and the next command (`session land`, or
  `session retire` for leftover files on landed work). A Claude Code SessionStart hook prints a block of
  at most 12 lines from it, headed `STUCK WORKTREES (N)`, at the start of every session.

Kit 30: a worktree the reaper fails on for over 48 hours is listed too, and an empty folder that git's
untracked cache still lists no longer blocks a retirement.

Kit 31: when a worktree and the primary hold different copies of an ignored file, the newer copy takes the
primary's path at retirement (by `session retire` or the reaper), and the older is kept in a local archive,
`.agents/residue/<worktree>/ignored-copies-<date>.tar.gz`, which git ignores through this clone's
`info/exclude`. Nothing is dropped, and the manifest names the archive.

The reaper also counts more landings as landed: every commit patch-equivalent to one on main
(`git cherry`), or the branch's whole change equal by patch id to one commit on main (a squash pull
request that later commits changed again).

### A land with decisions in its handoff leaves a signal beside it (kit 33)

On 2026-10-31 a sweep listed five products as busy with commits and silent on signals. Reading their records
showed one cause: the session routine writes a handoff and a task file and never a signal. Sessions filled the
handoff's "Decisions made" field about a quarter of the time, and even then the decision stayed in a file the
sweeps never read; one 45-file land that day had a handoff with every field blank. A decision reached the record
only when someone chose to write a signal.

Now `land` puts the path at the source. After the rebase and before the checks, it reads this session's handoff.
When "Decisions made" or "Unresolved risks or decisions" is filled (not blank, not `none`, `n/a`, `tbd` or the
like) and the change itself adds or changes no `.intent/signals/*.md`, it writes
`.intent/signals/SIG-<repo>-<task>-<date>.md`: frontmatter (`id`, `title`, `type: signal`, `status: open`,
`severity: low`, `created`, `source_handoff`, `derived_by: session land`, the branch and the commit range), then
the two fields' lines copied verbatim and the commit range. It creates `.intent/signals/` and a short
`CONTEXT.md` (when to add a signal, the naming, the closure token) when they are absent, and lands them with the
work: folded into the last commit when that commit has not been pushed, else as `session: signal stub ...`. The kit
writes nothing of its own beyond that frame.

Skipped, and the reason reported to Witness (`signal_stub`): a robot session (`start --robot`, or a task name
under the policy's `robot_tasks`); a handoff that is missing or whose two fields are empty; a change that already
carries a signal; the same words already in a stub this kit wrote for the task (a second land of one session adds
a stub only when the fields changed; it is then `...-<date>-2.md`). There is never a prompt: sessions are often
unattended. The stub is written before the KF-11 count, so it is counted and the gates judge it. It is fail-open:
an error leaves the index as it was, prints one note, reports `signal_stub: error` with the exception's name, and
the land goes on. Treat a stub like any signal: triage it, raise its severity, or resolve it with
`upstream_control_path` and `catch_mechanism`.

### The handoff is filled and checked when a land closes it (kit 47)

On 2026-12-14 a count of four repositories' handoffs found most of them landed with `Changed paths` blank
(between 57 and 74 percent in each; 405 of 636 in all), and the land reviewer
flagged the empty record on nearly every land it read. `start` writes the template and `land` marks it complete;
nothing between them filled it or looked at it.

Now the close that marks the handoff complete first fills what the kit knows, only where the field is blank, never
over an agent's words: `Changed paths` from the branch's diff against `origin/<base>` (the session's own task record
and handoff left out, at most 40 named, marked `(filled by session land)`), and `Objective` from the task record
when `start --objective` set it. Then it names every field still blank among Objective, Changed paths, Checks and
results, Decisions made, Unresolved risks or decisions, and Safest next action, in one `HANDOFF:` line. Write
`none` where there is nothing to say: a `none` is an answer, a blank is not. Fill the named fields, commit, and land
again before `session finish`; the second land carries only the new commit.

It is advisory. `SESSION_HANDOFF_ENFORCE=1`, or `"handoff": {"enforce": true}` in `.agents/repository-policy.json`,
makes a blank field refuse the land before anything is written, so the worktree stays as the agent left it. A
robot session is filled, never warned or refused. The Witness event counts `handoff_filled` and `handoff_blank`.
It is fail-open: an error leaves the handoff as it was, prints one note, and the land goes on.

### A land whose handoff records a decision and adds no signal asks for one (kit 49)

Kit 39 turned the land-time stub off by default (with the nightly sweep that had made 175 signals into tasks), and on 2026-12-15 four
repositories had landed 73 work commits with their decisions only in handoffs. Now, when "Decisions made" or
"Unresolved risks or decisions" says more than none and the change adds or changes no `.intent/signals/*.md`, `land`
prints one `SIGNAL:` line with a starting frame and writes nothing. Answer it one of three ways, then commit and land
again before `session finish`:

- write the signal (one file per decision or open risk, in `.intent/signals/`, plain words; an open one carries a lane);
- add `- Signal: none, <why>` to the handoff (a bare `none` is not an answer; the reason is);
- name a `SIG-` id in the filled fields whose file already exists in `.intent/signals/`.

A robot session is never asked. `SESSION_HANDOFF_ENFORCE=1` or `"handoff": {"enforce": true}` in
`.agents/repository-policy.json` refuses the land before anything is written. A repository can also set
`"signal_stub": "unanswered"`: when the line goes unanswered, `land` quotes the handoff into
`.intent/signals/SIG-<repo>-<task>-<date>.md` with status `observed`, which the nightly sweep never turns into a
task. Without the key nothing is written. The Witness event carries `signal_advice` (`unanswered`, `has_signal`,
`answered_reason`, `answered_named`, `empty`, `robot`, `error`). It is fail-open.

### Three ways work could be lost in silence, closed (kit 35)

On 2026-11-10 a check of the kit's implicit states
(`Core/products/_intake/2026-11-09-resilient-ways-of-working/31-session-kit-implicit-states.md`, under the Workspaces
root) found three ways work could be lost without a word, and confirmed each in a throwaway repository. Each fix adds a
preserving step or a report; none removes access, and every refusal says what to do.

- **`finish` keeps ignored files.** `git worktree remove`, even without `--force`, deletes gitignored files and exits 0:
  a local credentials file, a client original kept out of git for its size, a pulled dataset. `retire` and the reaper
  moved them first; `finish` did not. Now `finish` keeps them the same way, with the same code (`retirement.py`): a file
  the primary lacks is moved there, an identical one is left to go, and where the primary holds a different copy the
  newer takes the primary's path and the older goes into `.agents/residue/<worktree>/ignored-copies-<date>.tar.gz`
  (ignored through this clone's `info/exclude`). Regenerable files (`.venv`, `node_modules`, caches) go with the
  worktree. More than 2 GB of ignored files to compare, or a copy that cannot be confirmed, stops the finish with exit
  status 1 and nothing removed, naming the files. A desktop-app worktree is still left in place for the app; the reaper
  keeps its ignored files when it retires it.
- **A backup that fails says so.** The backup push after each commit now records its result in the worktree's git dir
  (`session-backup.json`), and the hourly reaper records its own beside it (`worktree-reaper-backup.json`). `session
  status` reads both and gives each session one line: `current` (origin holds this HEAD), `BEHIND` (HEAD has commits no
  backup holds: made with `SESSION_WIP_BACKUP=0`, by a land's own steps, or on a branch outside `agent/` and `claude/`;
  the hourly reaper catches up), `FAILING` and for how long (the work is on this machine only), or none recorded, each
  with the age of the newest good copy; `--json` carries the same under `backup`. When `SESSION_WIP_BACKUP=0` is set in
  the shell, `status` says so on its first line. The reaper's stuck file gains `backup_failing`, every worktree whose
  backup push failed in that run, at any age, and `fetch_failed`, every repository whose fetch failed, with how many
  worktrees it left unjudged and the error. Until now a failed fetch dropped that repository's worktrees from the stuck
  file and from the backup, so a failing credential hid all of them; they are backed up regardless now. The SessionStart
  block prints both as short blocks (`BACKUP FAILING`, `REPOS NOT CHECKED`) beside the stuck list, and each stuck row
  says how old its backup is.
- **A stopped land is reported, and backed up under its branch.** A land that stops at a rebase conflict leaves the
  worktree detached until the rebase finishes. The reaper listed it nowhere and backed it up only as
  `refs/wip/detached/<folder>`, a name no command deletes and no resume looks for. Now `status` names it (`LAND STOPPED
  at a rebase conflict on <branch>`; `stopped_land` in `--json`), the reaper lists it as stuck past the 48-hour line
  with the commands that finish it, and it is also pushed as `refs/wip/<branch>`: a commit whose first parent is the
  rebase so far (its tree holds every uncommitted file, conflict resolutions included, on a private repository) and
  whose other parents are the branch's own tip and whatever that ref held before, so nothing the ref held is dropped.
  The detached copy is still pushed. A worktree held by a `git worktree lock` and idle for a week is listed as well,
  with the lock's reason, and never removed.

The Witness events carry the new counts, never a path: `ignored_moved`, `ignored_replaced`, `ignored_aside`,
`ignored_same` and `ignored_dropped` on `finish` (reason `finish_ignored_refused` when it stops); `recorded` on
`wip-backup`; `backup_current`, `backup_behind`, `backup_failing`, `backup_none`, `backup_off` and `stopped_lands` on
`status`; and on the reaper's run event `backup_failing`, `fetch_failed`, `stuck_stopped_lands` and
`stopped_land_backup_error`, with one `org_design_tooling.worktree_backup` event per push, a stopped land's second push
marked `stopped_land`.

### A date-named folder under a read-only root is named at the land (kit 36)

Folders are named for what they hold, never for the day they arrived (WS-DDR-152). The governance root's daily audit
(Check 31) finds a date-named folder the next morning; this is the same test at the moment of filing. When
`agent_repo_audit.py --check --against <ref>` sees a path ADDED under an `external_read_only_roots` entry (`git diff
--name-status`, status A) whose first folder below the root starts with a date (`YYYY-MM` or `YYYY-MM-DD`) or carries
an ISO date (`Screenshots_2025-11-21`), and that folder is not `archive/`, it prints one line per folder:

```
WARNING: date-named folder from-client/2026-11-12-pull (2 added paths): WS-DDR-152 names folders for what they hold, ...
```

It is a warning and never refuses the land: `session land` prints it with the other audit output and goes on. File the
paths by purpose (`from-client/brand/`, `from-client/planning/`), keep the received date in the folder's `CONTEXT.md`
row, and put superseded editions under `archive/<date>/`. A file directly under the root has no folder and is not
named; a date deeper than the first folder is not named (a client's own subfolder keeps the name it arrived with); an
edit or deletion is the existing error. The two patterns are Check 31's, held identical by a test in the kit's suite.
The land's Witness event carries `date_folder_warnings`, a count (0 when the audit ran and found none), never a
folder name.

### Two people in one repository cannot overwrite or remove one another's work (kit 39)

A trial with two clones of one scratch repository standing for two people (2026-11-17) found that a backup ref is a
shared name with no owner. Two clones that start the same task name get one branch name, one task id and one
`refs/wip/<branch>`; the commit hook's forced push replaced the other clone's commit, and land, finish, retire and the
reaper deleted the ref whoever wrote it, while the other person's `status` still read `current`. Now:

- **A backup is never overwritten blind.** The backup push reads the remote ref first and pushes with a lease on that
  value. When the ref holds a commit this clone did not write (not in this clone's own-work log or backup records, and
  not reachable from the local branch, its reflog or the commit being pushed), nothing is pushed, the work stays on
  this machine, and the record names the remote tip's author and date (`refused-foreign`; `status` shows it as
  FAILING). The hourly reaper's backup uses the same guard. A `+` refspec bypasses a lease, so neither uses one.
- **A backup is removed only when its tip is this clone's work,** by the same test, with a lease on that tip: `land`,
  `finish`, `retire` and the reaper's retirements. Another clone's commit under the same name is left, and `land` or
  `finish` says whose it is.
- **`status` reads the remote.** One read of the backup refs per call. `current` means the remote ref held this HEAD in
  that read (or this clone's own snapshot on top of it). `NOT CHECKED` means the remote could not be asked, so nothing
  proves a copy is there; it is never shown as current. `MISSING` means a copy was recorded and the ref is gone;
  `OVERWRITTEN` means the ref holds a commit this clone did not write, with its author and date.
- **`start` refuses a name someone else holds.** Before it creates anything it looks on origin for a branch or backup
  ref of the new branch's name, and for the task's record on the base branch. One this clone did not make refuses the
  start, naming the holder and its age. The same clone restarting its own task passes (this clone's own-work log,
  `session-own.jsonl` in the common git dir, never committed). `SESSION_ALLOW_NAME_IN_USE=1` starts anyway, once. An
  origin that cannot be asked prints a note and the start goes on.
- **A person in the names, when one is set.** `git config session.person <slug>` in a clone (or `SESSION_PERSON=<slug>`
  for one command; lowercase letters, digits and hyphens) puts the person into every name: branch
  `agent/<provider>/<person>/<date>-<task>`, task id `<date>-<provider>-<task>@<person>`, worktree
  `<repo>-wt-<date>-<task>@<person>`, backup ref `refs/wip/<that branch>`, and a `person` field in the task record.
  With no slug set every name and record is exactly what kit 38 made. The reaper reads a task name from either shape.
- **A combined landing names its other authors.** The squash carries a `Co-authored-by:` trailer for every distinct
  commit author in the landed range other than the lander. These names are the commits' own git config: supplied,
  not verified.

What this does not do: reserve a landing for one attempt. Seeing another person's open work, continuing it, and two
starts of one name in the same moment are covered by kit 40, next.

### Two people can see and continue one another's work, and neither is chosen over the other (kit 40)

Four gaps the two-person trial left open after kit 39, closed.

- **A task name is claimed on the remote at start.** Kit 39's start check reads what origin holds, and origin holds
  nothing for a task until its first commit is backed up, so two clones that started one name inside that window both
  started. `start` now writes `refs/claims/<branch>` as its last step before it creates anything: one small commit
  (the empty tree, no parent) whose author is this clone's git identity and whose message names the branch, the task
  and the person slug when one is set. The push is create-only (a lease that says the ref must not exist), so of two
  clones the remote takes exactly one. The other is refused before anything is created and is told the holder and the
  claim's age. The claim is written to this clone's own-work log before the push. A start that dies between its claim
  and its worktree therefore leaves a claim its own clone takes up again the next time it starts the name, and one any
  other clone can read and, by name, step past once with `SESSION_ALLOW_NAME_IN_USE=1`. It is never a lock without a
  named holder or a way round. A claim is removed with the backup ref (`land`, `finish`, `retire`, the reaper), only by
  the clone that wrote it, with a lease on the commit it wrote. Like the backup, a claim goes only where unlanded work
  may go (kit 37): a public origin with no private backup remote gets none. A remote that cannot be asked prints one
  note and the start goes on.
- **`status --all` shows what every clone holds on the remote.** One fetch of the hidden refs (`refs/wip/*` and
  `refs/claims/*`) into `refs/session-seen/` in this clone, then local reads. For each task: `CLAIMED` (started,
  nothing saved yet) or `BACKED UP`, its holder (the author of the backup's tip, or of the claim; the person slug when
  the task record, the claim or the branch name carries one), the age of that commit, how many commits it is ahead of
  and behind main, how many files it changes, its objective when the record is in the backup, and whether it is this
  clone's own. Other clones' work is listed first. Nothing is pushed and no branch or worktree changes; the copy under
  `refs/session-seen/` is pruned to what the remote holds on each call. `--json` adds a `remote` key. When the remote
  cannot be asked the view says `NOT CHECKED` and lists nothing. A holder is the name on a commit: supplied, not
  verified.
- **`resume` continues another clone's task as a new attempt.** `session resume <task>` finds the task on the remote by
  its backup ref, branch, task id or bare task name (more than one match is listed, never guessed). It cuts a new
  branch from the backed-up tip, so the earlier commits are in it unchanged with their authors, under this clone's own
  names: task `<task>-cont` unless `--as` gives another, its own worktree, claim and backup ref. The new task record
  has a `continues` field (the earlier task id, branch, backup ref, the commit read, its holder and date), and the new
  handoff says the same and quotes the earlier handoff, so the resumer need not ask the first owner anything. The
  earlier attempt's refs are only read. Its own record and handoff file are taken out of the new branch in the resume
  commit, because two live records owning the same paths fail the audit; they stay in the earlier attempt's commits.
  The first owner's later commits keep going to their own ref. A task with only a claim, or with nothing ahead of main,
  has nothing to continue and `resume` says so. The landing of the new attempt names the earlier author in a
  `Co-authored-by:` trailer (kit 39).
- **A land that conflicts with another person's landing is refused, and the two owners decide.** When the rebase stops
  on lines a landing by someone else changed (an author whose email and name both differ from this clone's), `land`
  names that landing's author, commit, date and branch, undoes the rebase so the branch is as it was, and exits 3. It
  tells no one to resolve it: two owners' intents cannot both hold, and no agent chooses between them. The task record
  is reopened as `blocked`, never left reading complete, with a `land_refused` field naming the landing and the files,
  and the branch is backed up at once, so `status` here and `status --all` in the other owner's clone both show
  `LAND REFUSED` and whom it is against. When the owners have decided, `land --owners-decided "<who decided, and
  what>"` writes the decision into the record (`conflict_decision`) and stops at the same lines with the rebase open,
  to apply that decision and nothing else; `git rebase --continue` and the same `land` again then land it. A conflict
  between one person's own sessions keeps the earlier path: the rebase stays open and is resolved by meaning.

What this does not do: tell the first owner at the moment a second landing is refused against theirs (they see it
when they next run `status --all`), flag two changes that merge cleanly but aim at goals that cannot both hold, or
reserve a landing. A person is still a name a clone supplies; nothing here verifies it.

## A land that was stopped half way (kit 56)

`land` writes the session's own task record and handoff, stages them, then commits. If it is killed in between, run
`land` again: when those two files are the only tracked changes and read exactly as the kit left them, it says so,
finishes that close and goes on. Any other tracked change, a hand edit of the handoff included, is refused as before:
commit it, then land.

## What the hooks enforce

A Claude Code hook blocks Write and Edit into the primary checkout of any repo that carries
this file. Another blocks `git worktree add` to anywhere but the sibling pattern (the desktop
app makes its worktrees outside that hook, which is why they are the second valid place). Both
print the command to run instead. The kit's own git pre-commit hook (kit 28, above) is the
commit-time backstop for every clone: it admits both valid places and refuses the primary. A repo
may add a pre-commit of its own beside it (one engagement repo's checks ownership); a config hook
runs beside it, never instead of it.

Where a repository has `.agents/claude-hooks/` (kit 54), it also carries copies of the rules' blocking Claude Code
hooks, registered in `.claude/settings.json`, so a session in a plain clone meets them too. They stay silent where the
home settings already register the same hook. To turn them off, set `CARRIED_HOOKS=off` or put a file named `OFF` in
that folder. The copies are managed: a kit update overwrites them.
