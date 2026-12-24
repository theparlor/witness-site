#!/usr/bin/env python3
"""Retiring a session worktree: everything it holds goes onto a pushed archive tag, a ledger row and a manifest
land on main, then the worktree is removed. Stdlib only, Python 3.9 safe. Managed by org-design-tooling/repo-kit;
overwritten on every kit update.

One routine and one record format, shared by two callers (kit 29):
  - `session retire [--reason TEXT]`, the manual path for abandoned or superseded work;
  - the worktree reaper (org-design-tooling repo-kit/worktree_reaper.py), which imports this file from the kit for
    its landed retirements (the manifest, ledger, tag and removal helpers) and calls retire() itself for a robot's
    worktree that a later run of the same robot superseded.

Why (2026-10-23): sessions end before `session land` (killed, rate-limited, a person walked away, a scheduled job
failed). Their commits existed only on this machine's disk, and the reaper rightly refused to remove them, so
twenty worktrees sat 3 to 20 days, one holding the only copy of a client chat extract. Retiring keeps everything
and makes it recoverable from anywhere: the tag is on origin.

retire() in order, refusing before it changes anything:
  1. the worktree must be a linked worktree of `primary`, with no rebase, merge, cherry-pick, revert or bisect in
     progress and nothing kept aside by a stopped `session land` (session-kept);
  2. no uncommitted file over 100 MB (MAX_FILE_BYTES): GitHub refuses one, so each is named and nothing is done;
  3. ignored files outside the regenerable set (.venv, node_modules, caches) are moved to the primary when it has
     none there; where the primary holds a different copy, the newer of the two takes the primary's path and the
     older goes into an archive kept beside the record (keep_aside, kit 31); only more ignored bytes than
     LARGE_IGNORED_BYTES to compare refuses, naming the paths;
  4. the task record naming the branch is set to status "retired", then everything uncommitted (`git add -A`,
     ignored files excepted) becomes one snapshot commit on the branch, built with a temporary index and
     commit-tree like the reaper's record commit, so no hook can leave it half staged; it is an archive commit and
     never lands on main;
  5. the tip is tagged archive/<branch>-<date> and the tag pushed; a ledger row and a manifest are landed on
     origin/<base> as one commit built without a checkout (a pull request where the base branch requires one);
  6. the ignored files are moved, `git worktree remove` runs WITHOUT --force, the local branch is deleted only when
     the tag pins exactly its tip, and the branch's backup ref refs/wip/<branch> on origin is deleted.
An origin GitHub has archived (read-only) refuses the tag push: the tag stays local, and the ledger row and manifest
land in the Workspaces root's .intent/retirements/ instead (the first ancestor of the repository that is a git
checkout, or $WORKSPACES_ROOT), so a retirement there neither fails nor repeats.

Kit 35: `session finish` keeps ignored files with the same three helpers (ignored_plan, keep_aside, carry_ignored)
before its own `git worktree remove`, and the backup records (write_backup_record, backup_summary) live here so the
commit hook's push, the reaper and `session status` read one format.

Kit 37 (S0-07; the 2026-11-09 resilient ways of working design, T-C11 and T-SEC4): unlanded work never goes to an
origin that is public or whose visibility cannot be told. origin_visibility() reads the repository policy's
`visibility` first, then the reaper's day-long cache, then GitHub's public API without credentials (a private
repository answers 404); "unknown" is treated as public for these pushes, so a network error never pushes unlanded
work to a possibly public origin. On such an origin the commit hook's backup and retire's archive tag go to the
private backup remote when the policy names one (`private_backup_remote`); otherwise the work stays on this machine
(a local tag; the backup record says kept-local, not remotely durable) and retire's ledger row and manifest land in
the Workspaces root, as for an archived origin, never on the public repository's main.

Kit 50 (2026-12-19): a tag that carries a file over GitHub's 100 MB limit takes the archived origin's route too. The
nightly typed-edge record passed the limit on 2026-12-17, and three Core/reference worktrees could not be retired:
retire pushed the archive tag, GitHub refused it (GH001), and nothing was removed. Before the push, ensure_tag reads
the blobs the push would send (reachable from the tip, from no remote-tracking ref); one over MAX_FILE_BYTES keeps
the tag local without trying, so the file is never sent anywhere. A push GitHub refuses with its file-size text
(GH001, "exceeds GitHub's file size limit", "large files detected") is read the same way; every other refusal fails
as before. retire() then keeps the tag local, lands the ledger row and manifest in the Workspaces root, removes the
worktree, leaves the backup ref alone, and records why (tag_remote "local", tag_kept_local
"github-file-size-limit", the files and their sizes). A second retire of the same tip reuses an archive tag of the
same branch that already pins it, whatever date it carries, so a retirement stopped on an earlier day makes no
second tag.

Kit 51 (2026-12-19): a manifest never replaces another. Manifests are named for the minute (RET-<date>-<source>-
<HHMM>.md), and two Core/reference retires in one minute wrote the same name, so the second replaced the first's
manifest on main. manifest_name() adds -2, -3 while origin/<base> already holds the name, and the record commit
refuses to change a manifest already on origin (a race between the two reads), so nothing is landed and a second
run takes the next name.
"""
import filecmp
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from datetime import datetime
from pathlib import Path

GIT_TIMEOUT = 120
MAX_FILE_BYTES = 100 * 1024 * 1024  # GitHub refuses a file over 100 MB
KEEP_ASIDE_SLACK_S = 60  # copies modified within a minute of each other count as the same age: the primary's stays
LARGE_IGNORED_BYTES = 2 << 30  # comparing more ignored bytes than this against the primary is left to a person
LEDGER = ".intent/retirements/LEDGER.md"
RESIDUE = ".agents/residue"
STATE_DIR = "worktree-reaper"  # under the primary's .git: pending PR records, the temporary index
WIP_NS = "refs/wip/"  # the backup ref namespace (kit 29): pushed on every commit, triggers no workflow, is no branch
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply")
DROP_PARTS = {".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".claude"}
DROP_PREFIXES = (".entire/tmp/", ".entire/logs/")
DROP_NAMES = {".DS_Store"}
ARCHIVED_RE = re.compile(r"archived|read-only", re.I)
FILE_LIMIT_RE = re.compile(r"GH001|exceeds GitHub's file size limit|large files detected", re.I)  # kit 50
FILE_LIMIT_REASON = "github-file-size-limit"
VISIBILITY_TTL_S = 86400  # a visibility read is cached a day per clone, in the file the reaper's own read uses
GITHUB_API = "https://api.github.com"  # SESSION_GITHUB_API overrides it (tests point it at a local stand-in)
LEDGER_HEAD = """---
title: Retirement ledger
type: reference
maturity: living
created: {date}
---
# Retirement ledger

Every branch, stash, or worktree deliberately discarded from this repo, with a pointer to the tag that still holds it
and a manifest of what it contained. Nothing listed here is gone: recover any row with the command in its manifest.
Grep this directory before concluding that anything was lost.

"""
TABLE_HEAD = ("| Retired | Name | Kind | Holds it | Tip | Last real commit | Unique commits | Files | Why | Manifest |\n"
              "|---|---|---|---|---|---|---|---|---|---|\n")
RESIDUE_CONTEXT = """---
title: Worktree residue
type: reference
maturity: living
created: {date}
---
# Worktree residue

Hook output and session records that sat uncommitted in a worktree when the worktree was retired. Nothing here is work
product; it is kept because captured data is never destroyed. One folder per retired worktree, named for the worktree.
The retirement record for each worktree is in `.intent/retirements/` (grep the worktree name there).

| File | What it is |
|---|---|
| `<worktree>/<task>.json`, `<worktree>/<task>.md` | A session kit task record or handoff the session never committed (a session that started and never landed). |
| `<worktree>/forge-hook-probe.log.diff` | The lines a Forge hook probe appended to the tracked `.forge-hook-probe.log` in that worktree, as a patch against the worktree's HEAD. |
| `<worktree>/forge-hook-probe.log` | The same probe's log where the repo does not track it, copied verbatim. |

Session-end event lines from the same worktrees are not here: they were appended to the same `.intent/events/` file in
the primary checkout.
"""
REAPER_INTRO = ("The hourly worktree reaper (org-design-tooling `repo-kit/worktree_reaper.py`, LaunchAgent "
                "com.brien.worktree-reaper) retired these linked worktrees of this repo. Each one's work was already on "
                "main, nothing had touched it within the idle window, and no running process or recent Claude session "
                "was using it. Nothing was lost: each tip is pinned by a pushed archive tag, and each uncommitted file "
                "was kept as listed. The worktree folder and its local branch were removed after this record landed.\n")
RETIRE_INTRO = ("These worktrees were retired with their work NOT on main: abandoned, superseded, or a robot's run that a "
                "later run replaced (session kit `retire`, kit 29). Nothing was lost: everything uncommitted was folded "
                "into a snapshot commit, the tip is pinned by an archive tag, and the recover command below brings the "
                "branch back. The worktree folder and its local branch were removed after this record landed.\n")


class OriginArchived(RuntimeError):
    """The origin refused a push because GitHub archived the repository (read-only)."""


class FileTooLarge(RuntimeError):
    """Kit 50: the push carries a file over GitHub's 100 MB limit. Either GitHub refused it (GH001) or ensure_tag
    found such a blob among the objects the push would send and did not try. The tag then exists locally only;
    .tag names it and .files lists (path, MB) when known. A RuntimeError, so a caller that does not know it fails as
    it did before kit 50."""
    reason = FILE_LIMIT_REASON
    tag = None
    files = ()


def git(cwd, *a, timeout=GIT_TIMEOUT, env=None):
    """(rc, stdout without its trailing newline, stderr stripped). Never raises."""
    try:
        r = subprocess.run(["git", *a], cwd=str(cwd), text=True, capture_output=True, timeout=timeout, env=env)
        return r.returncode, r.stdout.rstrip("\n"), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"git {a[0] if a else ''} timed out after {timeout}s"
    except OSError as e:
        return 127, "", f"git: {e}"


def git_bytes(cwd, *a, data=None, env=None):
    """(rc, stdout bytes). Never raises."""
    try:
        r = subprocess.run(["git", *a], cwd=str(cwd), input=data, capture_output=True, timeout=GIT_TIMEOUT, env=env)
        return r.returncode, r.stdout
    except (subprocess.TimeoutExpired, OSError):
        return 1, b""


def tilde(p):
    """A path for a record: the account home written as ~, so no tracked file names it (the portability check)."""
    s, home = str(p), str(Path.home())
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def default_branch(repo):
    rc, out, _ = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.split("/", 1)[1] if rc == 0 and "/" in out else "main"


def gitdir_of(wt):
    rc, out, _ = git(wt, "rev-parse", "--path-format=absolute", "--git-dir")
    return Path(out) if rc == 0 and out else None


def workspaces_root(start):
    """$WORKSPACES_ROOT, else the first ancestor of `start` (not `start` itself) holding a .git directory."""
    env = os.environ.get("WORKSPACES_ROOT", "").strip()
    if env and (Path(env) / ".git").is_dir():
        return Path(env).resolve()
    for p in list(Path(start).resolve().parents):
        if (p / ".git").is_dir():
            return p
    return None


# ---------------------------------------------------------------------------------------------------------------
# Visibility (kit 37): where unlanded work may be pushed

def github_slug(url):
    m = re.match(r"^(?:git@github\.com:|ssh://git@github\.com/|https://(?:[^@/]+@)?github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$",
                 url or "")
    return m.group(1) if m else None


def _policy(repo):
    try:
        got = json.loads((Path(repo) / ".agents" / "repository-policy.json").read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _visibility_cache(repo):
    rc, common, _ = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common) / STATE_DIR / "visibility.json" if rc == 0 and common else None


def origin_visibility(repo):
    """"private", "public" or "unknown" for this checkout's origin. In order: the repository policy's `visibility`
    ("public" or "private"), the day-long cache in the clone's git dir (the reaper's file and format), then GitHub's
    public API asked without credentials (404 means private). An origin that is no GitHub repository (a path, another
    host) holds nothing public: "private". Never raises; any failure is "unknown". A policy that says private never
    outvotes a cached reading of public."""
    try:
        pol = str(_policy(repo).get("visibility", "")).strip().lower()
        if pol == "public":
            return "public"
        rc, url, _ = git(repo, "config", "--get", "remote.origin.url")
        if rc or not url:
            return "unknown"
        slug = github_slug(url)
        if slug is None:
            return "private"
        cache = _visibility_cache(repo)
        cached = None
        try:
            got = json.loads(cache.read_text()) if cache else {}
            if got.get("slug") == slug and time.time() - got.get("at", 0) < VISIBILITY_TTL_S:
                cached = "private" if got["private"] else "public"
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if pol == "private":
            return "public" if cached == "public" else "private"
        if cached:
            return cached
        import urllib.error
        import urllib.request
        api = os.environ.get("SESSION_GITHUB_API", "").strip() or GITHUB_API
        req = urllib.request.Request(f"{api.rstrip('/')}/repos/{slug}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "session-kit"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                private = bool(json.loads(r.read().decode()).get("private", True))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return "unknown"
            private = True
        except (OSError, ValueError):
            return "unknown"
        if cache:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"slug": slug, "private": private, "at": time.time()}))
            except OSError:
                pass
        return "private" if private else "public"
    except Exception:
        return "unknown"


def private_backup_remote(repo):
    """The policy's `private_backup_remote` (a remote name of this clone, or a URL), or "" when none is named."""
    v = _policy(repo).get("private_backup_remote", "")
    return v.strip() if isinstance(v, str) else ""


def backup_destination(repo, visibility=None):
    """(remote or None, origin visibility): where unlanded work from this clone may be pushed. THE one gate for it
    (kit 37 for the commit hook and retire, kit 38 for the hourly reaper too). Unlanded work goes to origin only when
    origin is known to be private. A public origin, or one whose visibility cannot be told now (unknown counts as
    public, so a network error never sends unlanded work to a possibly public repository), gets nothing: the push goes
    to the policy's private_backup_remote when one is named, else nowhere (None) and the work stays on this machine.
    `visibility` is a reading already taken (the reaper's test switch); otherwise origin_visibility() is asked."""
    try:
        vis = visibility if visibility in ("private", "public", "unknown") else origin_visibility(repo)
        if vis == "private":
            return "origin", vis
        return (private_backup_remote(repo) or None), vis
    except Exception:  # noqa: BLE001 - never raises: a failure keeps the work on this machine
        return None, "unknown"


# ---------------------------------------------------------------------------------------------------------------
# Pushing, tags and the backup ref

def push(cwd, *refspecs, timeout=GIT_TIMEOUT, remote="origin"):
    """Push to origin (or `remote`). Raises OriginArchived when GitHub refuses because the repository is archived,
    FileTooLarge when it refuses a file over its 100 MB limit (kit 50), RuntimeError for any other refusal."""
    rc, _, err = git(cwd, "push", "-q", remote, *refspecs, timeout=timeout)
    if rc == 0:
        return
    msg = " ".join(err.split())
    if ARCHIVED_RE.search(msg):
        raise OriginArchived(f"origin is archived (read-only): {msg[:200]}")
    if FILE_LIMIT_RE.search(msg):
        e = FileTooLarge(f"GitHub refuses a file over its 100 MB limit (GH001): {msg[:200]}")
        e.files = tuple((p, float(mb)) for p, mb in re.findall(r"File (\S.*?) is ([\d.]+) MB; this exceeds", msg))
        raise e
    raise RuntimeError(f"push {' '.join(refspecs)}: {msg[:200]}")


def unpushed_big_blobs(cwd, sha, limit=None):
    """Kit 50: [(path, MB)] of blobs over `limit` (MAX_FILE_BYTES when None) that pushing `sha` would send, read as
    the objects reachable from it and from no remote-tracking ref. [] when there are none or when git cannot tell
    (a failure or a timeout): the push then goes ahead and GitHub's own answer is read, as before kit 50."""
    limit = MAX_FILE_BYTES if limit is None else limit
    rc, objs, _ = git(cwd, "rev-list", "--objects", sha, "--not", "--remotes")
    if rc or not objs.strip():
        return []
    rc, out = git_bytes(cwd, "cat-file", "--batch-check=%(objecttype) %(objectsize) %(rest)",
                        data=(objs + "\n").encode("utf-8", "surrogateescape"))
    if rc:
        return []
    big = []
    for line in out.decode("utf-8", "replace").splitlines():
        kind, _, rest = line.partition(" ")
        size, _, path = rest.partition(" ")
        if kind == "blob" and size.isdigit() and int(size) > limit:
            big.append((path or "?", round(int(size) / (1 << 20), 1)))
    return big


def files_text(files):
    """`a at 101.0 MB, b at 100.2 MB` for a record or a message."""
    return ", ".join(f"{p} at {mb} MB" for p, mb in files) if files else "a file"


def refused_text(files):
    """`GitHub refuses a at 101.0 MB, over its 100 MB limit` (kit 51 wording)."""
    return f"GitHub refuses {files_text(files)}, over its 100 MB limit" if files else "GitHub refuses a file over its 100 MB limit"


def tag_for_tip(primary, tag, sha):
    """Kit 50: an archive tag of the same branch as `tag` (archive/<branch>-<date>[-n]) that already pins `sha`,
    whatever date it carries; `tag` itself first, else the oldest. None when there is none. A retirement stopped on
    an earlier day then reuses its tag instead of making a second one for the same commit."""
    m = re.match(r"^(.*)-\d{4}-\d{2}-\d{2}$", tag)
    if not m:
        return None
    pat = re.compile(rf"^{re.escape(m.group(1))}-\d{{4}}-\d{{2}}-\d{{2}}(?:-\d+)?$")
    rc, out, _ = git(primary, "for-each-ref", "--format=%(refname:short) %(objectname) %(*objectname)",
                     f"refs/tags/{m.group(1)}-*")
    if rc:
        return None
    hits = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and pat.match(parts[0]) and parts[-1] == sha:
            hits.append(parts[0])
    if tag in hits:
        return tag
    return sorted(hits)[0] if hits else None


def tag_name(branch, folder, date):
    return f"archive/{branch}-{date}" if branch else f"archive/detached-{folder}-{date}"


def ensure_tag(primary, tag, sha, remote="origin"):
    """Create (or reuse when it already pins `sha`) the archive tag and push it (to origin, or `remote`; None pushes
    nothing and keeps the tag local). Returns the tag actually used.
    Raises OriginArchived with .tag set when origin is read-only: the tag then exists locally only.
    Raises FileTooLarge with .tag and .files set when the push would carry a blob over MAX_FILE_BYTES (not tried) or
    GitHub refused one (kit 50): the tag then exists locally only."""
    name, n = tag, 1
    while True:
        rc, have, _ = git(primary, "rev-parse", "-q", "--verify", f"refs/tags/{name}^{{commit}}")
        if rc or not have:
            rc, _, err = git(primary, "tag", name, sha)
            if rc:
                raise RuntimeError(f"tag {name}: {err[:200]}")
            break
        if have == sha:
            break
        n += 1
        name = f"{tag}-{n}"
    if remote is None:
        return name
    big = unpushed_big_blobs(primary, sha)
    if big:  # kit 50: never send a file GitHub refuses; the tag stays local
        e = FileTooLarge(f"{refused_text(big)}, so the tag was not pushed")
        e.tag, e.files = name, tuple(big)
        raise e
    try:
        push(primary, f"refs/tags/{name}", remote=remote)
    except (OriginArchived, FileTooLarge) as e:
        e.tag = name
        raise
    return name


def wip_ref(branch):
    return WIP_NS + branch


def drop_wip(cwd, branch, timeout=60, tips=()):
    """Delete the branch's backup ref on origin (kit 29), only when its tip is this clone's work (kit 39,
    guarded_drop). True when it is gone or never existed; False when it was left (another clone's commit, or origin
    could not be asked). Never raises."""
    if not branch:
        return True
    try:
        drop_claim(cwd, branch, timeout=timeout)  # kit 40: this clone's claim on the name goes with its backup
        return guarded_drop(cwd, branch, tips=tips, timeout=timeout)[0]
    except Exception:  # noqa: BLE001 - never raises
        return False


def wip_heads(cwd, timeout=60, remote="origin"):
    """{branch: sha} of every backup ref on origin (or `remote`), or None when it cannot be asked."""
    rc, out, _ = git(cwd, "ls-remote", remote, f"{WIP_NS}*", timeout=timeout)
    if rc:
        return None
    heads = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith(WIP_NS):
            heads[ref[len(WIP_NS):]] = sha
    return heads


# ---------------------------------------------------------------------------------------------------------------
# Two people, one repository (kit 39)
#
# A trial on 2026-11-17 (wow-acceptance harness/two_person, eleven probes, two clones of one scratch repository) found
# that a backup ref is a shared name with no owner: two clones that start the same task name write one refs/wip/<branch>,
# the commit hook force-pushed over the other clone's commit, and land, finish, retire and the reaper deleted the ref
# whoever wrote it, so one person's unlanded work left origin while that person's own status still read "current".
# Now every write and every removal of a backup ref is guarded:
#   - guarded_push() never overwrites blind: it reads the remote ref, pushes with a lease on the value it read, and
#     refuses when the remote holds a commit this clone did not write (not in this clone's own-work log or backup
#     records, and not reachable from the local branch, its reflog or the commit being pushed);
#   - guarded_drop() removes a backup ref only when its tip is this clone's work by the same test, with a lease;
#   - the own-work log (session-own.jsonl in the clone's common git dir, never committed) records each backup this
#     clone pushed and each task it started, so `session start` can tell its own earlier name from someone else's.
# A push or delete with a `+` refspec bypasses the lease (checked with git 2.56), so neither ever uses one.
OWN_LOG = "session-own.jsonl"
FOREIGN = "refused-foreign"  # a backup push refused: the remote ref holds a commit this clone did not write
REFLOG_DEPTH = 500


def common_dir(cwd):
    rc, out, _ = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(out) if rc == 0 and out else None


def own_note(cwd, kind, **fields):
    """Append one line to this clone's own-work log (kind "wip": a backup pushed; "start": a task started). Never raises."""
    try:
        cd = common_dir(cwd)
        if cd is None:
            return
        rec = {"kind": kind, "at": datetime.now().astimezone().isoformat(timespec="seconds"), **fields}
        with open(cd / OWN_LOG, "a") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except Exception:
        pass


def own_log(cwd):
    """Every record of this clone's own-work log; [] when there is none."""
    cd = common_dir(cwd)
    try:
        lines = (cd / OWN_LOG).read_text().splitlines() if cd else []
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def own_started(cwd, branch):
    """True when this clone started a task on `branch` (its own-work log, or the branch exists here)."""
    if any(d.get("kind") == "start" and d.get("branch") == branch for d in own_log(cwd)):
        return True
    return git(cwd, "rev-parse", "-q", "--verify", f"refs/heads/{branch}")[0] == 0


def own_pushed(cwd, ref, sha, gitdirs=()):
    """True when this clone pushed `sha` to `ref`: its own-work log, or a good backup record in one of `gitdirs`
    (the record a kit 38 commit hook or reaper left before the log existed)."""
    if not sha:
        return False
    if any(d.get("kind") == "wip" and d.get("ref") == ref and d.get("sha") == sha for d in own_log(cwd)):
        return True
    for gd in gitdirs:
        for rec in (read_backup_records(gd).values() if gd else []):
            if rec.get("ref") in ("", ref) and sha in (rec.get("target"), rec.get("last_ok_head")):
                return True
    return False


def has_commit(cwd, sha):
    return bool(sha) and git(cwd, "cat-file", "-e", f"{sha}^{{commit}}")[0] == 0


def sha_owned(cwd, ref, sha, branch=None, tips=(), gitdirs=()):
    """True when `sha` (a remote backup tip) is this clone's work: pushed by this clone, or reachable from the local
    branch, any commit the branch's reflog names, or one of `tips` (the commit being pushed, a tag just made)."""
    if own_pushed(cwd, ref, sha, gitdirs):
        return True
    if not has_commit(cwd, sha):
        return False
    cands = [t for t in tips if t]
    if branch:
        rc, out, _ = git(cwd, "rev-parse", "-q", "--verify", f"refs/heads/{branch}")
        if rc == 0 and out:
            cands.append(out)
        rc, out, _ = git(cwd, "reflog", "show", "--format=%H", f"refs/heads/{branch}")
        if rc == 0:
            cands += out.split()[:REFLOG_DEPTH]
    cands = list(dict.fromkeys(cands))
    for c in cands:
        if c == sha or git(cwd, "merge-base", "--is-ancestor", sha, c)[0] == 0:
            return True
    # A reaper snapshot pushed before the own-work log existed (kit 38): a "wip snapshot" commit by this clone's own
    # git identity whose first parent is this clone's work. Without this rule every upgraded clone's first backup
    # after a reaper run would be refused as someone else's.
    rc, out, _ = git(cwd, "log", "-1", "--format=%P%x1f%ce%x1f%s", sha)
    parts = out.split("\x1f") if rc == 0 else []
    me = git(cwd, "config", "--get", "user.email")[1]
    if len(parts) == 3 and parts[2].startswith("wip snapshot") and me and parts[1] == me and parts[0]:
        first = parts[0].split()[0]
        return any(c == first or git(cwd, "merge-base", "--is-ancestor", first, c)[0] == 0 for c in cands)
    return False


def remote_sha(cwd, ref, remote="origin", timeout=60, env=None):
    """(asked, sha): `ref`'s commit on `remote`, "" when it has none; asked is False when the remote cannot be read."""
    rc, out, _ = git(cwd, "ls-remote", remote, ref, timeout=timeout, env=env)
    if rc:
        return False, ""
    for line in out.splitlines():
        s, _, r = line.partition("\t")
        if r == ref:
            return True, s
    return True, ""


def fetch_tip(cwd, ref, remote="origin", timeout=60, env=None):
    """Fetch the objects of `ref` without writing any ref or FETCH_HEAD, so its tip can be read and compared."""
    git(cwd, "fetch", "-q", "--no-write-fetch-head", remote, ref, timeout=timeout, env=env)


def tip_owner(cwd, sha):
    """(author, committer date in ISO form) of a commit this clone holds; ("an unknown author", "") otherwise."""
    rc, out, _ = git(cwd, "log", "-1", "--format=%an%x1f%cI", sha)
    if rc or "\x1f" not in out:
        return "an unknown author", ""
    a, d = out.split("\x1f", 1)
    return a or "an unknown author", d


def age_text(iso):
    try:
        s = max(0.0, time.time() - datetime.fromisoformat(iso).timestamp())
    except (TypeError, ValueError):
        return "of unknown age"
    return f"{round(s / 60)} min old" if s < 3600 else f"{s / 3600:.1f} h old" if s < 172800 else f"{s / 86400:.1f} d old"


def foreign_text(cwd, ref, sha, remote="origin"):
    who, when = tip_owner(cwd, sha)
    return (f"{remote}'s {ref} holds {sha[:10]} by {who}" + (f", committed {when} ({age_text(when)})" if when else "")
            + ", a commit this clone did not write")


def guarded_push(cwd, target, ref, remote="origin", branch=None, tips=(), gitdirs=(), timeout=GIT_TIMEOUT, env=None):
    """Push `target` to `ref` on `remote` without overwriting blind (kit 39). Returns (result, detail): "pushed",
    "current" (the remote already holds it), FOREIGN (the remote holds a commit this clone did not write: nothing was
    pushed, the detail names its author and date) or "error"."""
    asked, have = remote_sha(cwd, ref, remote, env=env)
    if not asked:
        return "error", f"{remote} could not be asked for {ref}"
    if have == target:
        own_note(cwd, "wip", ref=ref, sha=target, remote=remote)
        return "current", ""
    if have and not sha_owned(cwd, ref, have, branch, (target, *tips), gitdirs):
        if not has_commit(cwd, have):
            fetch_tip(cwd, ref, remote, env=env)
        if not sha_owned(cwd, ref, have, branch, (target, *tips), gitdirs):
            return FOREIGN, foreign_text(cwd, ref, have, remote) + "; nothing was pushed, this work stays on this machine"
    rc, _, err = git(cwd, "push", "-q", f"--force-with-lease={ref}:{have}", remote, f"{target}:{ref}", timeout=timeout,
                     env=env)
    if rc == 0:
        own_note(cwd, "wip", ref=ref, sha=target, remote=remote)
        return "pushed", ""
    if "stale info" in err or "rejected" in err:  # someone wrote the ref between the read and the push
        asked, now = remote_sha(cwd, ref, remote, env=env)
        if asked and now:
            fetch_tip(cwd, ref, remote, env=env)
            return FOREIGN, foreign_text(cwd, ref, now, remote) + "; nothing was pushed, this work stays on this machine"
    return "error", " ".join(err.split())[:200]


def guarded_drop(cwd, branch, remote="origin", tips=(), gitdirs=(), ref=None, timeout=60, env=None):
    """Delete a backup ref (refs/wip/<branch>, or `ref`) only when its tip is this clone's work (kit 39), with a lease
    on that tip. Returns (gone, detail): gone is True when the ref is gone or never existed; detail says why it was
    left (another clone's commit, or the remote could not be asked)."""
    ref = ref or wip_ref(branch)
    asked, have = remote_sha(cwd, ref, remote, timeout=timeout, env=env)
    if not asked:
        return False, f"{remote} could not be asked for {ref}; it was left as it is"
    if not have:
        return True, ""
    if not sha_owned(cwd, ref, have, branch, tips, gitdirs):
        if not has_commit(cwd, have):
            fetch_tip(cwd, ref, remote, timeout=timeout, env=env)
        if not sha_owned(cwd, ref, have, branch, tips, gitdirs):
            return False, f"left {ref}: " + foreign_text(cwd, ref, have, remote)
    rc, _, err = git(cwd, "push", "-q", f"--force-with-lease={ref}:{have}", remote, f":{ref}", timeout=timeout, env=env)
    if rc == 0 or "remote ref does not exist" in err:
        return True, ""
    return False, f"left {ref}: the delete was refused ({' '.join(err.split())[:160]})"


# ---------------------------------------------------------------------------------------------------------------
# A task name is claimed on the remote at start (kit 40)
#
# Kit 39's start check reads what origin holds, and origin holds nothing for a task until its first commit is backed
# up. Two clones that started one name inside that window both started (kit-39-trial-2026-11-18.md, "Not verified").
# `session start` now writes refs/claims/<branch> before it creates anything: one small commit (the empty tree, no
# parent) whose author is this clone's git identity and whose message names the branch, the task, the person slug
# when one is set and a random nonce, so two clones never make the same commit. The push is create-only
# (`--force-with-lease=<ref>:` with an empty expected value: the ref must not exist), and the remote settles two of
# them in one ref update: exactly one lands. The loser reads the ref and is told the holder. This clone's own-work
# log records the claim BEFORE the push, so a start that dies between the claim and the worktree leaves a claim this
# clone recognises as its own the next time, and one every other clone can read (holder, age) and step past by name
# with SESSION_ALLOW_NAME_IN_USE=1: never a lock without an owner or a way round. A claim is removed with the backup
# ref, by the clone that wrote it, with a lease on the commit it wrote.
CLAIM_NS = "refs/claims/"
CLAIM_SUBJECT = "session claim: "


def claim_ref(branch):
    return CLAIM_NS + branch


def own_claimed(cwd, ref, sha):
    """True when this clone made the claim commit `sha` for `ref` (its own-work log)."""
    return bool(sha) and any(d.get("kind") == "claim" and d.get("ref") == ref and d.get("sha") == sha
                             for d in own_log(cwd))


def claim_info(cwd, sha):
    """What a claim commit this clone holds says: author, email, date (ISO), task, person, branch. {} when unread."""
    rc, out, _ = git(cwd, "log", "-1", "--format=%an%x1f%ae%x1f%cI%x1f%B", sha)
    parts = out.split("\x1f", 3) if rc == 0 else []
    if len(parts) < 4:
        return {}
    info = {"author": parts[0] or "an unknown author", "email": parts[1], "date": parts[2]}
    for line in parts[3].splitlines():
        k, sep, v = line.partition(": ")
        if sep and k in ("branch", "task", "person") and v.strip() not in ("", "-"):
            info[k] = v.strip()
    return info


def claim_text(cwd, ref, sha, remote="origin"):
    i = claim_info(cwd, sha)
    who = i.get("author", "an unknown author") + (f" (person {i['person']})" if i.get("person") else "")
    return f"{remote}'s {ref} is a claim by {who}" + (f", made {i['date']} ({age_text(i['date'])})" if i.get("date") else "")


def claim_name(cwd, branch, task="", person="", remote="origin", timeout=60, env=None):
    """Claim `branch` on `remote` with a create-only push of a small claim commit. Returns (result, detail):
    "claimed" (this call made it; detail is the commit), "own" (this clone already holds it: an earlier start of the
    same name, or one that died after its claim), "held" (another clone holds it; detail names the holder and the
    claim's age; nothing was written) or "unasked" (the remote could not be asked or took no claim; detail says why).
    Never raises."""
    ref = claim_ref(branch)
    try:
        rc, tree, err = git(cwd, "hash-object", "-w", "-t", "tree", os.devnull)
        if rc == 0 and tree:
            msg = (f"{CLAIM_SUBJECT}{task or branch}\n\nbranch: {branch}\ntask: {task or '-'}\nperson: {person or '-'}\n"
                   f"nonce: {os.urandom(8).hex()}\n")
            rc, sha, err = git(cwd, "commit-tree", tree, "-m", msg)
        if rc or not sha:
            return "unasked", f"the claim commit could not be made ({' '.join(err.split())[:120]})"
        own_note(cwd, "claim", ref=ref, sha=sha, branch=branch, task=task, remote=remote)
        rc, _, err = git(cwd, "push", "-q", f"--force-with-lease={ref}:", remote, f"{sha}:{ref}", timeout=timeout, env=env)
        if rc == 0:
            return "claimed", sha
        asked, have = remote_sha(cwd, ref, remote, timeout=timeout, env=env)
        if not asked:
            return "unasked", f"{remote} could not be asked for {ref}"
        if not have:
            return "unasked", f"{remote} took no claim ({' '.join(err.split())[:120]})"
        if own_claimed(cwd, ref, have):
            return "own", have
        if not has_commit(cwd, have):
            fetch_tip(cwd, ref, remote, timeout=timeout, env=env)
        return "held", claim_text(cwd, ref, have, remote)
    except Exception as e:  # noqa: BLE001 - never raises
        return "unasked", f"{type(e).__name__}: {e}"


def drop_claim(cwd, branch, remote="origin", timeout=60, env=None):
    """Remove this clone's claim on `branch` (kit 40), with a lease on the claim commit this clone wrote. Returns
    (gone, detail): gone is True when the ref is gone or never existed; a claim another clone wrote is left, and the
    detail names its holder. Never raises."""
    ref = claim_ref(branch)
    try:
        asked, have = remote_sha(cwd, ref, remote, timeout=timeout, env=env)
        if not asked:
            return False, f"{remote} could not be asked for {ref}; it was left as it is"
        if not have:
            return True, ""
        if not own_claimed(cwd, ref, have):
            if not has_commit(cwd, have):
                fetch_tip(cwd, ref, remote, timeout=timeout, env=env)
            return False, f"left {ref}: " + claim_text(cwd, ref, have, remote)
        rc, _, err = git(cwd, "push", "-q", f"--force-with-lease={ref}:{have}", remote, f":{ref}", timeout=timeout, env=env)
        if rc == 0 or "remote ref does not exist" in err:
            return True, ""
        return False, f"left {ref}: the delete was refused ({' '.join(err.split())[:160]})"
    except Exception as e:  # noqa: BLE001 - never raises
        return False, f"left {ref}: {type(e).__name__}: {e}"



# ---------------------------------------------------------------------------------------------------------------
# Backup records (kit 35): what this machine knows about each worktree's backup on origin
#
# A failed backup was silent (the 2026-11-10 check of the kit's implicit states, U10, U11 and U29): the commit hook's
# push is quiet and always exits 0, and the reaper's results lived only in its log, so a person could walk away
# believing work was on GitHub that was on one disk. Each writer now leaves its newest result in the worktree's own git
# dir, one file per writer so the two never race on one file: session-backup.json (the commit hook's `session
# wip-backup`) and worktree-reaper-backup.json (the hourly reaper). `session status` and the reaper's stuck file read
# them. A record holds a result word, times, commit ids, a ref name and a short error: never a path or file content.

BACKUP_RECORDS = {"commit": "session-backup.json", "reaper": "worktree-reaper-backup.json"}
BACKUP_OK = ("pushed", "backed-up", "current", "on-origin",  # origin (a backup ref or a branch) holds `head`
             "pushed-private")  # kit 37: the private backup remote holds it (origin is public or unknown)
KEPT_LOCAL = "kept-local"  # kit 37: origin is public or unknown and no private backup remote is named: this machine only


def _epoch(s):
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return None


def write_backup_record(gitdir, writer, result, head="", target="", ref="", detail="", when=None):
    """Leave this writer's newest backup result in the worktree's git dir by atomic replace. It carries the last good
    result forward (last_ok, last_ok_head) and, while pushes fail, when the failing began (failing_since). Returns the
    record, or None when it could not be written; never raises (a report must never break a backup)."""
    try:
        p = Path(gitdir) / BACKUP_RECORDS[writer]
        try:
            prev = json.loads(p.read_text())
            prev = prev if isinstance(prev, dict) else {}
        except (OSError, ValueError):
            prev = {}
        at = (when or datetime.now().astimezone()).isoformat(timespec="seconds")
        rec = {"writer": writer, "result": result, "at": at, "head": head or "", "target": target or "",
               "ref": ref or "", "detail": " ".join(str(detail or "").split())[:200]}
        if result in BACKUP_OK:
            rec.update(last_ok=at, last_ok_head=head or "", failing_since=None)
        else:
            rec.update(last_ok=prev.get("last_ok"), last_ok_head=prev.get("last_ok_head"),
                       failing_since=prev.get("failing_since") or at)
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(rec, indent=1) + "\n")
        os.replace(tmp, p)
        return rec
    except Exception:
        return None


def read_backup_records(gitdir):
    """{writer: record} for each backup record present in the worktree's git dir."""
    out = {}
    for writer, name in BACKUP_RECORDS.items():
        try:
            rec = json.loads((Path(gitdir) / name).read_text())
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(rec, dict):
            out[writer] = rec
    return out


def stopped_rebase_branch(gitdir):
    """The branch a rebase left open in this worktree is rebasing (rebase-merge/head-name, or rebase-apply/head-name),
    or "" when none is open. A `session land` stopped at a conflict leaves exactly this: while the rebase is open git
    lists the worktree as detached (checked 2026-11-10), so nothing else names the branch the work belongs to."""
    for d in ("rebase-merge", "rebase-apply"):
        try:
            name = (Path(gitdir) / d / "head-name").read_text().strip()
        except (OSError, TypeError):
            continue
        if name.startswith("refs/heads/"):
            return name[len("refs/heads/"):]
    return ""


def backup_summary(gitdir, head, now=None):
    """One reading of a worktree's backup from both writers' records:
    {"state", "age_h", "failing_h", "result", "writer", "detail", "ref"}.
    state: "current" (a writer's last good copy holds this HEAD's commits), "failing" (none does, and the newest attempt
    failed: the work is on this machine only), "behind" (none does, and nothing has tried since HEAD moved: commits made
    with SESSION_WIP_BACKUP=0, by land's own steps, or on a branch the commit hook skips), "local" (kit 37: none does,
    and the newest attempt withheld the push on purpose because origin is public or of unknown visibility), or "none"
    (no record yet).
    age_h is the age of the newest good copy; failing_h how long the newest attempt's writer has been failing."""
    recs = read_backup_records(gitdir) if gitdir else {}
    now = now or time.time()
    res = {"state": "none", "age_h": None, "failing_h": None, "result": "", "writer": "", "detail": "", "ref": ""}
    if not recs:
        return res
    newest = max(recs.values(), key=lambda r: _epoch(r.get("at")) or 0)
    res.update(result=newest.get("result", ""), writer=newest.get("writer", ""), detail=newest.get("detail", ""),
               ref=newest.get("ref", ""))
    good = [(_epoch(r.get("last_ok")), r) for r in recs.values() if _epoch(r.get("last_ok"))]
    if good:
        res["age_h"] = round((now - max(t for t, _ in good)) / 3600, 1)
    if newest.get("result") not in BACKUP_OK and _epoch(newest.get("failing_since")):
        res["failing_h"] = round((now - _epoch(newest["failing_since"])) / 3600, 1)
    if head and any(r.get("last_ok_head") == head for _, r in good):
        res["state"] = "current"
    elif newest.get("result") == KEPT_LOCAL:
        res["state"] = "local"
    elif newest.get("result") not in BACKUP_OK:
        res["state"] = "failing"
    else:
        res["state"] = "behind"
    return res


# ---------------------------------------------------------------------------------------------------------------
# The record: manifest, ledger rows, residue, landed as one commit with no checkout

def commit_info(wt, base):
    up = f"origin/{base}"
    _, last, _ = git(wt, "log", "-1", "--format=%cs", "HEAD")
    _, mb, _ = git(wt, "merge-base", "HEAD", up)
    _, commits, _ = git(wt, "log", "--format=%h %cs %s", f"{up}..HEAD")
    files = []
    if mb:
        _, out, _ = git(wt, "diff", "--name-only", "--no-renames", "-z", mb, "HEAD")
        files = [p for p in out.split("\0") if p]
    return {"last": last, "commits": [c for c in commits.splitlines() if c], "files": files}


def empty_residue():
    return {"shard": [], "record": [], "probe": [], "on_main": [], "carry": [], "dup": [], "replace": [], "aside": [],
            "dropped": 0, "work": [], "snapshot": []}


def residue_count(r):
    return sum(len(r.get(k, [])) for k in ("shard", "record", "probe", "carry", "snapshot"))


def manifest_section(c):
    w, info, r = c["wt"], c["info"], c["residue"]
    kept = []
    if r.get("snapshot"):
        kept.append(f"{len(r['snapshot'])} uncommitted path(s) folded into the snapshot commit the tag pins: "
                    + ", ".join(f"`{p}`" for p in r["snapshot"][:20]) + (" and more" if len(r["snapshot"]) > 20 else ""))
    if r.get("shard"):
        kept.append(f"{len(r['shard'])} session event file(s) appended to the same path in the primary checkout")
    if r.get("record"):
        kept.append(f"{len(r['record'])} uncommitted session record(s) or hook log(s) landed in "
                    f"{RESIDUE}/{w['path'].name}/")
    if r.get("probe"):
        kept.append(f"the Forge hook probe log's lines landed as {RESIDUE}/{w['path'].name}/forge-hook-probe.log.diff")
    if r.get("carry"):
        kept.append(f"{len(r['carry'])} gitignored file(s) moved to the same path in the primary checkout: "
                    + ", ".join(f"`{p}`" for p in r["carry"][:20]) + (" and more" if len(r["carry"]) > 20 else ""))
    if r.get("replace") or r.get("aside"):
        kept.append(f"{len(r.get('replace', []))} gitignored file(s) newer in the worktree took their place in the "
                    f"primary checkout and {len(r.get('aside', []))} older worktree copy(ies) were set aside; every "
                    f"copy that lost its place is in `{c.get('aside_archive', '')}` (local, excluded from git; "
                    "replaced-in-primary/ and from-worktree/ inside)")
    if r.get("on_main") or r.get("dup"):
        kept.append(f"{len(r.get('on_main', [])) + len(r.get('dup', []))} file(s) already identical on main or in "
                    "the primary")
    branch = w["branch"] or "DETACHED"
    recover = (f"git checkout -b {w['branch']} {c['tag']}" if w["branch"] else f"git checkout --detach {c['tag']}")
    lines = [f"## {w['path'].name}", ""]
    if c.get("repo_note"):
        lines.append(f"- Repository: {c['repo_note']}")
    lines += [f"- Path: `{tilde(w['path'])}` ({c['kind']} worktree)",
              f"- Branch: `{branch}`, tip `{w['head'][:8]}`, last commit {info['last'] or 'unknown'}",
              f"- Tag: `{c['tag']}`" + (" (local to this machine's clone: origin is archived)" if c.get("archived")
                                        else f" (local to this machine's clone: {c['tag_local']})"
                                        if c.get("tag_local") else ""),
              f"- Landing on main: {c['how']}"]
    if c.get("why_retired"):
        lines.append(f"- Why retired: {c['why_retired']}")
    if c.get("idle_h") is not None:
        lines.append(f"- Idle: {c['idle_h']:.1f} hours when retired")
    lines += ["- Residue: " + ("; ".join(kept) if kept else "nothing uncommitted"),
              "- Commits not on main by hash:" + ("" if info["commits"] else " none")]
    lines += [f"  - {x}" for x in info["commits"][:50]]
    lines.append("- Files those commits touched:" + ("" if info["files"] else " none"))
    lines += [f"  - `{f}`" for f in info["files"][:100]]
    if len(info["files"]) > 100:
        lines.append(f"  - and {len(info['files']) - 100} more (`git diff --stat` against the tag)")
    lines += [f"- Recover: `{recover}`", ""]
    return "\n".join(lines)


def append_rows(cur, rows, date):
    """The ledger's bytes with `rows` added at the end of its table (the table and the file made when absent)."""
    doc = cur.decode("utf-8", "surrogateescape") if cur else LEDGER_HEAD.format(date=date)
    if not doc.endswith("\n"):
        doc += "\n"
    last = next((l for l in reversed(doc.splitlines()) if l.strip()), "")
    if not last.startswith("|"):
        doc += ("\n" if doc.strip() and not doc.endswith("\n\n") else "") + TABLE_HEAD
    return (doc + "\n".join(rows) + "\n").encode("utf-8", "surrogateescape")


NOT_FINISHED = "NOT FINISHED"


def ledger_note(repo, base, date, name, tag, tip, text, manifest=""):
    """One more ledger row about a retirement already recorded (kit 42): that it stopped with the worktree still
    there, or that a later run finished it. The ledger is only ever added to, so the row that said "retired" too
    early is corrected by the row after it, never rewritten."""
    cell = " ".join(str(text).split()).replace("|", "/")
    row = f"| {date} | {name} | worktree | tag `{tag}` | {tip[:8]} | | | | {cell} | {manifest} |"
    return land_record(repo, base, {LEDGER: lambda cur: append_rows(cur, [row], date)},
                       f"retire: {name}: {cell[:60]}")


def manifest_name(repo, base, date, source, stamp):
    """Kit 51: RET-<date>-<source>-<stamp>.md, with -2, -3 added while origin/<base> already holds that name."""
    stem = f"RET-{date}-{source}-{stamp}"
    name, n = f"{stem}.md", 1
    while git_bytes(repo, "cat-file", "-e", f"origin/{base}:.intent/retirements/{name}")[0] == 0:
        n += 1
        name = f"{stem}-{n}.md"
    return name


def new_manifest(name, text):
    """Kit 51: the record commit's maker for a manifest. A different manifest already on origin under the name
    stops the land (RuntimeError) instead of being replaced; the same bytes again are fine."""
    data = text.encode()

    def make(cur):
        if cur is not None and cur != data:
            raise RuntimeError(f"{name} already holds another manifest on origin; nothing was landed, run again")
        return data
    return make


def build_record(primary, base, cands, date, stamp, source="worktree-reaper", intro=None, name=None):
    """{repo-relative path: function(origin's bytes or None) -> new bytes} for the one record commit. `name` is the
    manifest's file name; by default the first free one for the minute (kit 51)."""
    name = name or manifest_name(primary, base, date, source, stamp)
    label = "Worktree reaper pass" if source == "worktree-reaper" else "Worktree retirement"
    body = [f"---\ntitle: {label} {date} {stamp[:2]}:{stamp[2:]}\ntype: retirement-manifest\n"
            f"maturity: final\ncreated: {date}\n---\n",
            f"# {label}, {date} {stamp[:2]}:{stamp[2:]}\n",
            intro or REAPER_INTRO]
    body += [manifest_section(c) for c in cands]
    text = "\n".join(body)
    files = {f".intent/retirements/{name}": new_manifest(name, text)}
    rows = []
    for c in cands:
        n = residue_count(c["residue"])
        why = c.get("why") or (f"Worktree reaper: {c['kind']} worktree, work on main ({c['how']}), idle "
                               f"{c['idle_h']:.0f} h" + (f"; residue kept ({n} path(s))" if n else ""))
        rows.append(f"| {date} | {c.get('name') or c['wt']['path'].name} | worktree | tag `{c['tag']}` | "
                    f"{c['wt']['head'][:8]} | {c['info']['last']} | {len(c['info']['commits'])} | "
                    f"{len(c['info']['files'])} | {why}. | [{name}]({name}) |")

    files[LEDGER] = lambda cur: append_rows(cur, rows, date)
    any_residue = False
    for c in cands:
        wt, folder = c["wt"]["path"], f"{RESIDUE}/{c['wt']['path'].name}"
        for rel in c["residue"].get("record", []):
            data = (Path(wt) / rel).read_bytes()
            dest = f"{folder}/{Path(rel).name.lstrip('.')}"
            files[dest] = lambda cur, d=data: d
            c.setdefault("landed_residue", []).append((rel, dest, data))
            any_residue = True
        for rel in c["residue"].get("probe", []):
            _, diff = git_bytes(wt, "diff", "--no-ext-diff", "HEAD", "--", rel)
            files[f"{folder}/{Path(rel).name.lstrip('.')}.diff"] = lambda cur, d=diff: d
            any_residue = True
    if any_residue:
        files[f"{RESIDUE}/CONTEXT.md"] = lambda cur: cur if cur else RESIDUE_CONTEXT.format(date=date).encode()
    return files


def land_record(primary, base, files, message):
    """Land `files` as one commit on origin/<base> without touching any checkout. Returns ("pushed", sha),
    ("pr", url) when the base branch's rules require a pull request, or raises RuntimeError (OriginArchived when
    the repository is archived)."""
    gd = gitdir_of(primary)
    if gd is None:
        raise RuntimeError("cannot find the primary's git dir")
    state = gd / STATE_DIR
    state.mkdir(exist_ok=True)
    last = ""
    for _ in range(3):
        rc, _, err = git(primary, "fetch", "-q", "origin", base)
        if rc:
            raise RuntimeError(f"fetch origin {base}: {err[:200]}")
        idx = str(state / f"index-{os.getpid()}")
        env = dict(os.environ, GIT_INDEX_FILE=idx)
        up = f"origin/{base}"
        try:
            if git_bytes(primary, "read-tree", up, env=env)[0]:
                raise RuntimeError("read-tree failed")
            for rel, make in files.items():
                rc, cur = git_bytes(primary, "cat-file", "blob", f"{up}:{rel}")
                data = make(cur if rc == 0 else None)
                rc, sha = git_bytes(primary, "hash-object", "-w", "--stdin", data=data)
                if rc:
                    raise RuntimeError(f"hash-object {rel} failed")
                if git_bytes(primary, "update-index", "--add", "--cacheinfo",
                             f"100644,{sha.decode().strip()},{rel}", env=env)[0]:
                    raise RuntimeError(f"update-index {rel} failed")
            rc, tree = git_bytes(primary, "write-tree", env=env)
            if rc:
                raise RuntimeError("write-tree failed")
        finally:
            try:
                os.unlink(idx)
            except OSError:
                pass
        _, parent, _ = git(primary, "rev-parse", up)
        rc, commit, err = git(primary, "commit-tree", tree.decode().strip(), "-p", parent, "-m", message)
        if rc:
            raise RuntimeError(f"commit-tree failed: {err[:200]}")
        rc, _, err = git(primary, "push", "-q", "origin", f"{commit}:refs/heads/{base}")
        if rc == 0:
            return "pushed", commit
        last = " ".join(err.split())
        if ARCHIVED_RE.search(last):
            raise OriginArchived(f"origin is archived (read-only): {last[:200]}")
        if re.search(r"protected branch|GH006|GH013|rule violations|required status check|pull request", last, re.I):
            return "pr", open_pr(primary, base, commit, message)
        if not re.search(r"fetch first|non-fast-forward|rejected", last):
            break
    raise RuntimeError(f"push to {base} failed: {last[:200]}")


def open_pr(primary, base, commit, message):
    branch = f"reaper/{datetime.now().strftime('%Y-%m-%d-%H%M%S')}"
    rc, _, err = git(primary, "push", "-q", "origin", f"{commit}:refs/heads/{branch}")
    if rc:
        raise RuntimeError(f"push {branch}: {err[:200]}")
    try:
        r = subprocess.run(["gh", "pr", "create", "--head", branch, "--base", base, "--title", message.splitlines()[0],
                            "--body", message + "\n\nOpened by the worktree reaper because this branch's rules "
                            "require a pull request; the worktrees are removed on the run after it merges."],
                           cwd=str(primary), capture_output=True, text=True, timeout=120)
        url = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
        if not url:
            raise RuntimeError(f"gh pr create failed: {r.stderr.strip()[:200]}")
        subprocess.run(["gh", "pr", "merge", url, "--squash", "--auto", "--delete-branch"], cwd=str(primary),
                       capture_output=True, text=True, timeout=120)
        return url
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"gh: {e}")


def recorded(repo, base, tag):
    rc, ledger = git_bytes(repo, "cat-file", "blob", f"origin/{base}:{LEDGER}")
    return rc == 0 and f"`{tag}`".encode() in ledger


# ---------------------------------------------------------------------------------------------------------------
# Reading a worktree

def status(wt):
    """[(XY, path)] for every modified, staged, deleted or untracked path; never writes the index."""
    rc, out, err = git(wt, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all")
    if rc:
        raise RuntimeError(f"git status failed: {err[:200]}")
    entries, fields, i = [], out.split("\0"), 0
    while i < len(fields):
        e = fields[i]
        i += 1
        if len(e) < 4:
            continue
        entries.append((e[:2], e[3:]))
        if "R" in e[:2] or "C" in e[:2]:
            if i < len(fields) and fields[i]:
                entries.append(("D ", fields[i]))  # the rename's source: a change in its own right
            i += 1
    return entries


def ignored(wt):
    """Ignored files and folders on disk, folders collapsed (".venv/")."""
    rc, out, _ = git(wt, "--no-optional-locks", "ls-files", "--others", "--ignored", "--exclude-standard",
                     "--directory", "-z")
    return [p for p in out.split("\0") if p] if rc == 0 else []


def dropping(rel):
    parts = rel.rstrip("/").split("/")
    return (bool(DROP_PARTS.intersection(parts)) or parts[-1] in DROP_NAMES or rel.endswith(".pyc")
            or any(rel.startswith(x) for x in DROP_PREFIXES))


def walk(wt, rel):
    """The files (and symlinks) under an ignored path git listed, repo-relative."""
    p = Path(wt) / rel.rstrip("/")
    if p.is_symlink() or not p.is_dir():
        return [rel.rstrip("/")]
    out = []
    for dirpath, dirnames, filenames in os.walk(p):
        for n in list(dirnames):
            if os.path.islink(os.path.join(dirpath, n)):
                filenames.append(n)
                dirnames.remove(n)
        for n in filenames:
            out.append(os.path.relpath(os.path.join(dirpath, n), wt))
    return out


def same_file(a, b):
    try:
        if os.path.islink(a) or os.path.islink(b):
            return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def ignored_plan(primary, wt):
    """{"carry", "dup", "replace", "aside": [...], "dropped": n, "work": [...]}: what happens to each ignored file.
    carry: moved to the primary, which has none there; dup: the primary's copy is identical; replace: the primary
    holds a different, older copy, so the worktree's takes its place and the older is archived; aside: the primary
    holds a different copy at least as new, so it stays and the worktree's is archived; dropped: regenerable; work:
    too much to compare (a person decides). Newer means a later modification time by more than KEEP_ASIDE_SLACK_S.
    Until kit 31 every different copy was work, and the copy kept in place was whichever was in the primary, so a
    newer build could end up archived while an older one stayed live (an engagement repo, 2026-10-23: 153 files)."""
    res = {"carry": [], "dup": [], "replace": [], "aside": [], "dropped": 0, "work": []}
    budget, planned = 0, set()
    for rel in ignored(wt):
        if dropping(rel):
            res["dropped"] += 1
            continue
        for f in walk(wt, rel):
            if dropping(f):
                res["dropped"] += 1
                continue
            if f in planned:  # kit 42: a path git lists twice is planned once
                continue
            planned.add(f)
            mine, theirs = Path(wt) / f, Path(primary) / f
            if not os.path.lexists(theirs):
                res["carry"].append(f)
                continue
            try:
                budget += os.lstat(mine).st_size
            except OSError:
                pass
            if budget > LARGE_IGNORED_BYTES:
                res["work"].append(f"{f} (more than {LARGE_IGNORED_BYTES >> 30} GB of ignored files to compare)")
                return res
            if same_file(mine, theirs):
                res["dup"].append(f)
            elif newer(mine, theirs):
                res["replace"].append(f)
            else:
                res["aside"].append(f)
    return res


def newer(a, b):
    """True when `a` was modified more than KEEP_ASIDE_SLACK_S after `b`."""
    try:
        return os.lstat(a).st_mtime > os.lstat(b).st_mtime + KEEP_ASIDE_SLACK_S
    except OSError:
        return False


ASIDE_GLOB = "/.agents/residue/*/ignored-copies-*.tar.gz"


def aside_archive(primary, label, date):
    """Repo-relative path of the archive keep_aside() writes: one per worktree and day, never over an existing one."""
    base = f"{RESIDUE}/{label}"
    rel, n = f"{base}/ignored-copies-{date}.tar.gz", 2
    while (Path(primary) / rel).exists():
        rel, n = f"{base}/ignored-copies-{date}-{n}.tar.gz", n + 1
    return rel


def exclude_aside(primary, rel):
    """Keep the archive out of git in this clone (info/exclude in the common git dir), and prove it."""
    rc, common, _ = git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc:
        raise RuntimeError("could not find the primary's git dir to exclude the kept-aside archive")
    ex = Path(common) / "info" / "exclude"
    ex.parent.mkdir(parents=True, exist_ok=True)
    have = ex.read_text().splitlines() if ex.exists() else []
    if ASIDE_GLOB not in have:
        with open(ex, "a") as f:
            f.write(("\n" if have and not ex.read_text().endswith("\n") else "")
                    + "# session kit 31: copies of ignored files kept aside at retirement (local only)\n"
                    + ASIDE_GLOB + "\n")
    if git(primary, "check-ignore", "-q", "--no-index", rel)[0] != 0:
        raise RuntimeError(f"{rel} would not be ignored by git; nothing was changed")


def _digest(path):
    if os.path.islink(path):
        return "link:" + os.readlink(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def keep_aside(primary, wt, replace, aside, rel):
    """Of two different copies of an ignored file, the newer stays in place and the older is kept (kit 31; Brien,
    2026-10-23: "change the retire rule so the newer copy wins in place"). Every copy that loses its place is written
    to the archive `rel` in the primary and read back byte for byte BEFORE anything in the primary changes:
    replace: the primary's older copy goes in as replaced-in-primary/<path>, then the worktree's newer copy is moved
    into the primary (its modification time kept); aside: the worktree's older copy goes in as from-worktree/<path>
    and leaves with the worktree. Returns how many files took a new place. Raises RuntimeError when a copy cannot be
    confirmed or the primary's copy changed in the meantime; the primary is then as it was."""
    if not replace and not aside:
        return 0
    primary, wt = Path(primary), Path(wt)
    exclude_aside(primary, rel)
    members = ([(primary / r, f"replaced-in-primary/{r}") for r in replace]
               + [(wt / r, f"from-worktree/{r}") for r in aside])
    want = {name: _digest(src) for src, name in members}
    dest = primary / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with tarfile.open(part, "w:gz", format=tarfile.PAX_FORMAT) as t:
        for src, name in members:
            t.add(str(src), arcname=name, recursive=False)
    with tarfile.open(part) as t:
        for m in t.getmembers():
            got = ("link:" + m.linkname) if m.issym() else hashlib.sha256(t.extractfile(m).read()).hexdigest()
            if want.get(m.name) != got:
                part.unlink()
                raise RuntimeError(f"{m.name}: its copy in the archive does not match; nothing was changed")
        if len(t.getmembers()) != len(members):
            part.unlink()
            raise RuntimeError("the archive is missing copies; nothing was changed")
    os.replace(part, dest)
    placed = 0
    for r in replace:
        src, to = wt / r, primary / r
        if _digest(to) != want[f"replaced-in-primary/{r}"]:
            raise RuntimeError(f"{r}: the primary's copy changed after it was archived; both kept, worktree left")
        mine = _digest(src)
        try:
            os.replace(src, to)
        except OSError:
            shutil.copy2(src, to, follow_symlinks=False)
            os.unlink(src)
        if _digest(to) != mine:
            raise RuntimeError(f"{r}: the newer copy did not arrive intact; the older is in {rel}")
        placed += 1
    return placed


def carry_conflicts(primary, wt, rels):
    """The ignored files that can no longer simply move: the primary now holds a different copy at that path."""
    out = []
    for rel in dict.fromkeys(rels):
        src, dest = Path(wt) / rel, Path(primary) / rel
        if os.path.lexists(src) and os.path.lexists(dest) and not same_file(src, dest):
            out.append(rel)
    return out


def carry_ignored(primary, wt, rels):
    """Move each ignored file to the same path in the primary. Returns how many moved; raises RuntimeError when the
    primary has since gained a different copy (both kept, the worktree left). A path named twice moves once, and a
    file already moved by an earlier run (gone from the worktree, present in the primary) is passed over (kit 42:
    until then the second mention found no source, read that as "a different copy", and stopped the retirement
    after its ledger row had landed)."""
    moved = 0
    for rel in dict.fromkeys(rels):
        src, dest = Path(wt) / rel, Path(primary) / rel
        if not os.path.lexists(src) and os.path.lexists(dest):
            continue
        if os.path.lexists(dest):
            if not same_file(src, dest):
                raise RuntimeError(f"{rel}: the primary now has a different copy; both kept, worktree left")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        moved += 1
    return moved


def inside(child, parent):
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c == p or c.startswith(p + os.sep)


def unlink_pruning(wt, rel):
    """Remove a kept file, then every folder it leaves empty up to the worktree. An emptied folder left behind reads
    as untracked to `git worktree remove` when core.untrackedCache is on (seen 2026-10-02 in three worktrees: the
    cache still remembered the folder's file), so removal refused a worktree whose status was otherwise empty."""
    path = Path(wt) / rel
    os.unlink(path)
    top, d = Path(wt).resolve(), path.parent
    while d.resolve() != top and inside(d, top):
        try:
            d.rmdir()
        except OSError:
            break
        d = d.parent


def empty_dir(p):
    """True for a real folder (not a link) with no file or link anywhere under it."""
    if p.is_symlink() or not p.is_dir():
        return False
    for dp, dirs, files in os.walk(p):
        if files or any(os.path.islink(os.path.join(dp, d)) for d in dirs):
            return False
    return True


def prune_empty(p):
    """Remove an empty folder tree, deepest first."""
    for d, _, _ in sorted(os.walk(p), key=lambda t: len(t[0]), reverse=True):
        try:
            os.rmdir(d)
        except OSError:
            pass


def du_mb(path):
    try:
        r = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, timeout=600)
        return round(int(r.stdout.split()[0]) / 1024, 1)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def remove_worktree(primary, wt, branch, tag):
    """Confirm the worktree is clean, `git worktree remove` it WITHOUT --force, then delete the local branch when
    the tag pins exactly its tip. Returns the MB freed (None when unmeasured); raises RuntimeError."""
    left = status(wt)
    # and the exact check `git worktree remove` makes (default untracked mode, which consults the untracked cache)
    rc, plain, _ = git(wt, "status", "--porcelain", "--ignore-submodules=none")
    if not left and plain:
        left = [(l[:2], l[3:]) for l in plain.splitlines()]
        # A folder that holds no file is nothing to keep: the untracked cache can list one for weeks after its
        # last file went (two landed worktrees errored every hour for a week, 2026-10-16 to 10-23). Remove it.
        if all(xy == "??" and empty_dir(Path(wt) / p) for xy, p in left):
            for _, p in left:
                prune_empty(Path(wt) / p)
            git(wt, "update-index", "--untracked-cache")
            _, plain, _ = git(wt, "-c", "core.untrackedCache=false", "status", "--porcelain", "--ignore-submodules=none")
            left = [(l[:2], l[3:]) for l in plain.splitlines()]
    if left:
        raise RuntimeError(f"{len(left)} path(s) still uncommitted after keeping the residue: "
                           + ", ".join(p for _, p in left[:5]))
    freed = du_mb(wt)
    rc, _, err = git(primary, "worktree", "remove", str(wt))
    if rc:
        raise RuntimeError(f"git worktree remove refused: {' '.join(err.split())[:200]}")
    if branch:
        _, tip, _ = git(primary, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}")
        _, now, _ = git(primary, "rev-parse", "-q", "--verify", f"refs/heads/{branch}")
        if now and now == tip:  # the tag pins exactly what the branch holds
            git(primary, "branch", "-D", branch)
    return freed


# ---------------------------------------------------------------------------------------------------------------
# Retiring work that is not on main

def big_files(wt, entries, limit=MAX_FILE_BYTES):
    """[(path, MB)] of uncommitted files over `limit`."""
    out = []
    for _, rel in entries:
        p = Path(wt) / rel
        try:
            if p.is_file() and not p.is_symlink() and p.stat().st_size > limit:
                out.append((rel, round(p.stat().st_size / (1 << 20), 1)))
        except OSError:
            continue
    return out


def mark_task_retired(wt, branch, reason, when):
    """Set the task record naming `branch` to status "retired" before the snapshot, so the archived record says
    what happened. Returns the record's path relative to the worktree, or None."""
    d = Path(wt) / ".agents" / "tasks"
    if not branch or not d.is_dir():
        return None
    for p in sorted(d.glob("*.json")):
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("branch") == branch:
            if rec.get("status") == "retired":  # kit 42: a second run changes nothing, so its tag is the first run's
                return str(p.relative_to(wt))
            rec.update(status="retired", retired=when, retired_reason=reason)
            p.write_text(json.dumps(rec, indent=2) + "\n")
            return str(p.relative_to(wt))
    return None


def index_file(wt):
    """The worktree's own index file as git resolves it (GIT_INDEX_FILE in this process's environment included)."""
    rc, out, _ = git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index")
    return Path(out) if rc == 0 and out else None


def hidden_by_flags(wt, env):
    """(assume_unchanged, skip_worktree): paths, as bytes, in the index `env` names whose flag would keep
    `git add -A` from reading the file. assume-unchanged hides any edit; skip-worktree hides one only while the file
    is on disk (one that is not is outside a sparse checkout, not a deletion, and keeps its flag). Unmerged entries
    are left as they are."""
    rc, out = git_bytes(wt, "ls-files", "-v", "-z", env=env)
    if rc:
        raise RuntimeError("git ls-files -v failed on the snapshot's index")
    assume, skip, top = {}, {}, os.fsencode(str(wt))
    for item in out.split(b"\0"):
        tag, path = item[:1], item[2:]
        if not path or tag in (b"M", b"m"):
            continue
        if tag.islower():
            assume[path] = None
        if tag in (b"S", b"s") and os.path.lexists(os.path.join(top, path)):
            skip[path] = None
    return list(assume), list(skip)


def set_flag(wt, env, flag, paths):
    """`git update-index <flag>` on `paths` in the index `env` names; raises RuntimeError."""
    if paths and git_bytes(wt, "update-index", flag, "-z", "--stdin", data=b"\0".join(paths) + b"\0", env=env)[0]:
        raise RuntimeError(f"git update-index {flag} failed on the snapshot's index")


def adopt_index(wt, env, idx, real, assume, skip):
    """Make the snapshot's index `idx` the worktree's own index `real`, the flags it cleared set back first, by git's
    own protocol: take `<index>.lock`, put the new file there, rename it over the index. Its entries carry the file
    details `add -A` read, so git hashes nothing again. A flag goes back only on a path the index still holds (`add -A`
    drops a deleted file's entry, and update-index refuses a path it does not hold). False, the index untouched, when
    another git process holds the lock or any step fails."""
    try:
        if assume or skip:
            rc, out = git_bytes(wt, "ls-files", "-z", env=env)
            if rc:
                return False
            held = set(out.split(b"\0"))
            set_flag(wt, env, "--assume-unchanged", [p for p in assume if p in held])
            set_flag(wt, env, "--skip-worktree", [p for p in skip if p in held])
        lock = real.with_name(real.name + ".lock")
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
    except (RuntimeError, OSError):
        return False
    try:
        os.replace(idx, lock)
        os.replace(lock, real)
        return True
    except OSError:
        try:
            os.unlink(lock)
        except OSError:
            pass
        return False


def snapshot(wt, message):
    """Fold everything uncommitted (git add -A, ignored files excepted) into one commit on the worktree's HEAD.
    Built with a temporary index and commit-tree, then HEAD moved by compare-and-swap and the real index set to the
    new tree (the working files already match it), so a failure at any step leaves the worktree as it was.
    Returns the new commit, or None when nothing was uncommitted.

    The temporary index is a copy of the worktree's own, so `add -A` hashes only the files that changed. Until
    2026-12-16 it was read from HEAD, which carries no file details, so `add -A` hashed every tracked file again (in a
    repository of 156,742 files, 7.24 GB, past GIT_TIMEOUT at load 57 to 71, so retire failed every time), and
    rebuilding the real index from the snapshot hashed them all a second time; now the snapshot's index becomes the
    real one. The copy
    also keeps a file force-added past .gitignore and not yet committed (HEAD's index dropped it, and the worktree's
    removal then deleted it) and does not record a file outside a sparse checkout as deleted. A file flagged
    assume-unchanged, or skip-worktree while on disk, is read all the same and its flag set back afterwards. A
    worktree with no index of its own starts from HEAD as before."""
    gd = gitdir_of(wt)
    if gd is None:
        raise RuntimeError("cannot find the worktree's git dir")
    _, head, _ = git(wt, "rev-parse", "HEAD")
    real = index_file(wt)
    idx = (real.parent if real else gd) / f"retire-index-{os.getpid()}"
    env = dict(os.environ, GIT_INDEX_FILE=str(idx))
    assume, skip, seeded = [], [], False
    try:
        if real is not None and real.is_file():
            try:
                shutil.copyfile(real, idx)
                seeded = True
            except OSError:
                pass
        if seeded:
            assume, skip = hidden_by_flags(wt, env)
            set_flag(wt, env, "--no-assume-unchanged", assume)
            set_flag(wt, env, "--no-skip-worktree", skip)
        for args in (("add", "-A"),) if seeded else (("read-tree", "HEAD"), ("add", "-A")):
            rc, _, err = git(wt, *args, env=env)
            if rc:
                raise RuntimeError(f"git {' '.join(args)} failed: {err[:200]}")
        rc, tree, err = git(wt, "write-tree", env=env)
        if rc:
            raise RuntimeError(f"write-tree failed: {err[:200]}")
        _, head_tree, _ = git(wt, "rev-parse", "HEAD^{tree}")
        if tree == head_tree:
            return None
        rc, sha, err = git(wt, "commit-tree", tree, "-p", head, "-m", message)
        if rc:
            raise RuntimeError(f"commit-tree failed: {err[:200]}")
        rc, _, err = git(wt, "update-ref", "-m", "retire: snapshot of uncommitted work", "HEAD", sha, head)
        if rc:
            raise RuntimeError(f"update-ref failed: {err[:200]}")
        if not (seeded and adopt_index(wt, env, idx, real, assume, skip)):
            for args in (("read-tree", sha), ("update-index", "-q", "--refresh")):
                git(wt, *args)
        return sha
    finally:
        try:
            os.unlink(idx)
        except OSError:
            pass


def retire(primary, wt, *, base=None, reason="", source="session-retire", kind="kit", how=None, idle_h=None,
           dry_run=False, root=None, now=None):
    """Retire one linked worktree whose work may not be on main. Returns a dict: action (retired, would-retire,
    refused, error), reason, tag, snapshot (paths folded in), archived, route, freed_mb, moved_files, wip_dropped, and
    (kit 50) tag_kept_local "github-file-size-limit" with too_large_files [(path, MB)] when GitHub refuses a file the
    tag carries. Never raises for a refusal: the dict says why and nothing was changed."""
    primary, wt = Path(primary), Path(wt)
    base = base or default_branch(primary)
    rec = {"action": "refused", "reason": "", "worktree": str(wt), "tag": None, "snapshot": [], "archived": False}
    if not wt.is_dir() or os.path.realpath(wt) == os.path.realpath(primary):
        rec["reason"] = "not a linked worktree of this repository (the primary checkout is never retired)"
        return rec
    gd = gitdir_of(wt)
    busy = [m for m in IN_PROGRESS if gd and (gd / m).exists()]
    if busy:
        rec["reason"] = "an operation is in progress: " + ", ".join(busy) + "; finish or abort it first"
        return rec
    kept = gd / "session-kept" if gd else None
    if kept and kept.is_dir() and any(kept.iterdir()):
        rec["reason"] = (f"a stopped session land kept copies in {kept}; run `session land` to put them back, "
                         "then retire")
        return rec
    rc, branch, _ = git(wt, "symbolic-ref", "--short", "-q", "HEAD")
    branch = branch if rc == 0 and branch else None
    rec["branch"] = branch or ""
    try:
        entries = status(wt)
    except RuntimeError as e:
        rec["action"], rec["reason"] = "error", str(e)
        return rec
    big = big_files(wt, entries)
    if big:
        rec["reason"] = ("files over 100 MB, which GitHub refuses, are not snapshotted; move them out of the worktree "
                         "(or into git LFS) first: " + ", ".join(f"{p} ({mb} MB)" for p, mb in big))
        return rec
    plan = ignored_plan(primary, wt)
    if plan["work"]:
        rec["reason"] = ("too many ignored bytes to compare against the primary (a person decides which copies to "
                         "keep): " + ", ".join(plan["work"][:8]))
        return rec
    rec["snapshot"] = sorted({p for _, p in entries})
    # kit 50: a file over GitHub's limit among what the tag push would send keeps the tag local (read-only here)
    _, head0, _ = git(wt, "rev-parse", "HEAD")
    big0 = unpushed_big_blobs(primary, head0) if head0 else []
    if dry_run:
        rec["action"] = "would-retire"
        rec["reason"] = (reason or "retired") + f"; {len(rec['snapshot'])} uncommitted path(s) to snapshot"
        if plan["replace"] or plan["aside"]:
            rec["reason"] += (f"; {len(plan['replace'])} newer ignored copy(ies) would take the primary's place and "
                              f"{len(plan['aside'])} older one(s) would be set aside, both sides archived")
        day = (datetime.fromtimestamp(now) if now else datetime.now()).strftime("%Y-%m-%d")
        again = tag_for_tip(primary, tag_name(branch, wt.name, day), head0) if head0 and not rec["snapshot"] else None
        if again:
            rec["reason"] += f"; the archive tag {again} already pins its tip and would be reused"
        if big0:
            rec["reason"] += (f"; the archive tag would stay local, because {refused_text(big0)}, and the ledger row "
                              "and manifest would go to the Workspaces root")
            rec.update(tag_remote="local", tag_kept_local=FILE_LIMIT_REASON, too_large_files=big0)
        return rec
    # kit 37: unlanded work goes to origin only when origin is known to be private. Read before anything changes, so a
    # public or unknown origin with nowhere private for the record refuses with the worktree exactly as it was.
    dest, vis = backup_destination(primary)
    withheld = vis != "private"  # the record of unlanded work stays off a public main too
    rec.update(origin_visibility=vis, tag_remote=("origin" if dest == "origin" else "private_backup_remote"
                                                  if dest else "local"), remote_durable=dest is not None)
    if withheld:
        ws0 = Path(root) if root else workspaces_root(primary)
        if ws0 is None or os.path.realpath(ws0) == os.path.realpath(primary) or origin_visibility(ws0) != "private":
            rec["reason"] = (f"origin is {vis}, so this unlanded work is not pushed there, and no Workspaces root with a "
                             "private origin was found to hold its ledger row and manifest; nothing was changed")
            return rec
    if big0 and dest is not None:  # kit 50: the record will need the Workspaces root; refuse now if there is none
        ws0 = Path(root) if root else workspaces_root(primary)
        if ws0 is None or os.path.realpath(ws0) == os.path.realpath(primary):
            rec["reason"] = (f"{refused_text(big0)}, so this work's archive tag would stay local, and no Workspaces "
                             "root was found to hold its ledger row and manifest; nothing was changed")
            return rec
    os.environ["SESSION_WIP_BACKUP"] = "0"  # this process's own commits push no backup ref
    note = {}  # where the ledger row went, once it has (kit 42)
    when = datetime.fromtimestamp(now) if now else datetime.now()
    date = when.strftime("%Y-%m-%d")
    try:
        mark_task_retired(wt, branch, reason, when.astimezone().isoformat(timespec="seconds"))
        rec["snapshot"] = sorted({p for _, p in status(wt)})
        snap = snapshot(wt, f"retire: snapshot of uncommitted work in {wt.name}\n\n{reason or 'retired'}\n\n"
                            "Folded in by the session kit's retire routine (kit 29) so nothing is lost; this commit "
                            "never lands on main. Recover from the archive tag.") if rec["snapshot"] else None
        _, head, _ = git(wt, "rev-parse", "HEAD")
        tag = tag_name(branch, wt.name, date)
        tag = tag_for_tip(primary, tag, head) or tag  # kit 50: an earlier day's tag for this tip is reused
        archived, too_large = False, None
        try:
            tag = ensure_tag(primary, tag, head, remote=dest)
        except OriginArchived as e:
            tag, archived = getattr(e, "tag", None) or tag, True
        except FileTooLarge as e:
            tag, too_large = getattr(e, "tag", None) or tag, e
        rec.update(tag=tag, archived=archived, withheld=withheld, snapshot_commit=snap or "")
        if too_large is not None:
            big = list(too_large.files) or unpushed_big_blobs(primary, head)
            rec.update(tag_remote="local", remote_durable=False, tag_kept_local=FILE_LIMIT_REASON,
                       too_large_files=big)
            too_large_text = f"{refused_text(big)}, so the tag was not pushed"
        residue = empty_residue()
        residue["snapshot"], residue["carry"], residue["dup"] = rec["snapshot"], plan["carry"], plan["dup"]
        residue["replace"], residue["aside"] = plan["replace"], plan["aside"]
        aside_rel = aside_archive(primary, wt.name, date) if plan["replace"] or plan["aside"] else None
        w = {"path": wt, "branch": branch, "head": head}
        c = {"wt": w, "kind": kind, "how": how or "not on main", "idle_h": idle_h, "residue": residue, "tag": tag,
             "info": commit_info(wt, base), "why_retired": reason or "retired by hand", "archived": archived,
             "aside_archive": aside_rel,
             "why": f"Retired, work not on main: {reason or 'retired by hand'}"
                    + (f"; {len(rec['snapshot'])} uncommitted path(s) in its snapshot" if rec["snapshot"] else "")
                    + (f"; tag kept local ({FILE_LIMIT_REASON}: {files_text(rec['too_large_files'])})"
                       if too_large is not None else "")}
        if too_large is not None:
            c["tag_local"] = too_large_text
        stamp = when.strftime("%H%M")
        message = (f"retire: {wt.name}, work not on main, kept on {tag}\n\n{reason or 'retired by hand'}")
        # kit 42: the last look before the record lands. Until then the record landed first and the file moves after
        # it could still stop, so main's ledger said "retired" for a worktree that was still there (2026-11-20).
        clash = carry_conflicts(primary, wt, plan["carry"])
        if clash:
            raise RuntimeError(f"{clash[0]}" + (f" and {len(clash) - 1} more" if len(clash) > 1 else "")
                               + ": the primary gained a different copy while this ran; no ledger row was written, "
                               f"the tag {tag} holds the tip, and the worktree is left. Run retire again")
        if archived or withheld or too_large is not None:
            ws = Path(root) if root else workspaces_root(primary)
            if ws is None or os.path.realpath(ws) == os.path.realpath(primary):
                raise RuntimeError(("origin is archived" if archived else f"origin is {vis}" if withheld
                                    else "GitHub refuses a file over its 100 MB limit in this work")
                                   + " and no Workspaces root was found to hold the ledger row; the "
                                   f"tag {tag} is local; nothing else was changed")
            if withheld and origin_visibility(ws) != "private":
                raise RuntimeError(f"origin is {vis} and the Workspaces root's origin is not known to be private, so "
                                   f"there is nowhere private for the ledger row; the tag {tag} is local; nothing else "
                                   "was changed")
            rel = os.path.relpath(primary, ws)
            c["repo_note"] = (f"`{rel}` (its origin on GitHub is archived, read-only, so the tag lives only in this "
                              "machine's clone and this record is kept in the Workspaces root)" if archived else
                              f"`{rel}` ({too_large_text}; the tag lives only in this machine's clone, not remotely "
                              "durable, and this record is kept in the Workspaces root)" if too_large is not None else
                              f"`{rel}` (its origin is {vis}, so this unlanded work is not pushed there: the tag is "
                              + ("on the private backup remote" if dest else "only in this machine's clone, not "
                                 "remotely durable") + ", and this record is kept in the Workspaces root)")
            c["name"] = f"{Path(rel).name}/{wt.name}"
            led = (ws, default_branch(ws))
        else:
            led = (primary, base)
        note.update(repo=led[0], base=led[1], date=date, name=c.get("name") or wt.name, tag=tag, tip=head)
        git(led[0], "fetch", "-q", "origin", led[1])
        if recorded(led[0], led[1], tag):  # an earlier run recorded this tag and stopped: one record, not two
            route, ref, note["again"] = "already-recorded", "", True
        else:
            mname = manifest_name(led[0], led[1], date, source, stamp)  # kit 51: never another retire's name
            route, ref = land_record(led[0], led[1], build_record(led[0], led[1], [c], date, stamp, source=source,
                                                                  intro=RETIRE_INTRO, name=mname), message)
            note["manifest"] = f"[{mname}]({mname})"
        note["landed"] = True
        rec.update(route=route, record=ref)
        rec["newer_placed"] = keep_aside(primary, wt, plan["replace"], plan["aside"], aside_rel) if aside_rel else 0
        rec["kept_aside"] = aside_rel or ""
        rec["moved_files"] = carry_ignored(primary, wt, plan["carry"])
        rec["freed_mb"] = remove_worktree(primary, wt, branch, tag)
        # kit 50: a tag kept local leaves the backup ref alone too; it may hold the only remote copy of earlier commits
        rec["wip_dropped"] = (False if archived or withheld or too_large is not None
                              else drop_wip(primary, branch, tips=(head,)))
        rec["action"] = "retired"
        rec["reason"] = reason or "retired by hand"
        if note.get("again"):
            try:
                ledger_note(note["repo"], note["base"], date, note["name"], tag, head,
                            "Finished: the worktree was removed by a later run of retire.")
            except (RuntimeError, OSError):
                pass  # the worktree is gone and the tag holds it; the next reader sees the removal in git itself
    except (RuntimeError, OSError) as e:
        rec["action"], rec["reason"] = "error", str(e)[:400]
        if note.get("landed") and wt.is_dir():
            # kit 42: the record is on main and the worktree is still here. Say so in the ledger and to the caller.
            rec["record_landed"] = True
            said = "a second ledger row says so"
            try:
                ledger_note(note["repo"], note["base"], note["date"], note["name"], note["tag"], note["tip"],
                            f"{NOT_FINISHED}: {str(e)[:200]}. The worktree is still at {tilde(wt)}; the tag holds "
                            "its tip. Run retire again to finish.", note.get("manifest", ""))
            except (RuntimeError, OSError) as e2:
                said = f"the row correcting it could not be written ({str(e2)[:120]})"
            rec["reason"] += (f"; its ledger row had already landed and reads as retired, {said}; the worktree is "
                              "still here, and running retire again finishes it without a second record")
    return rec
