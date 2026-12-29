#!/usr/bin/env python3
# git-reset-hard-dirty-tree-block.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: .agents/SESSIONS.md
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/git-reset-hard-dirty-tree-block.sh, kit 55; history lives in the source.
# Never edit it here: a kit update overwrites it.

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
try:  # Witness (drift audit move 1): count this run; a catch reports one hook.catch. Fail-open, silent.
    sys.path.append(os.path.dirname(os.path.realpath(__file__)))
    import hook_witness as _hw
    _hw.hook_fire("git-reset-hard-dirty-tree-block")
except Exception:
    _hw = None

BYPASS = "GIT_RESET_HARD_GUARD_BYPASSED"

# Every block message ends with the owner document and one plain next step (hooks/block_tail.py).
BLOCK_OWNER = ".agents/SESSIONS.md"


def _with_tail(message, what):
    """Append the Owner and What to do lines. Never raises: on any failure the old message stands."""
    try:
        d = os.path.dirname(os.path.realpath(__file__))
        if d not in sys.path:
            sys.path.insert(0, d)
        import block_tail
        return block_tail.with_tail(message, BLOCK_OWNER, what)
    except Exception:
        return message


def _log(msg: str) -> None:
    try:
        d = Path.home() / ".claude" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (d / "git-reset-hard-guard.log").open("a") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _strip_heredocs(cmd: str) -> str:
    """Drop heredoc BODIES before matching. The line carrying `<<MARKER` is kept;
    every line up to and including the terminator is dropped. Over-stripping only
    under-blocks, which matches the fail-open posture."""
    out, term = [], None
    for line in cmd.split("\n"):
        if term is not None:
            if line.strip() == term:
                term = None
            continue
        m = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
        out.append(line)
        if m:
            term = m.group(2)
    return "\n".join(out)


# `git` in command position: start of command/line, after ; & | ( { `, or through
# wrapper/env/VAR=val prefixes. Never fires on the word inside an argument.
_CMDPOS = (
    r"(?:^|[;&|({`])\s*"
    r"(?:(?:sudo|env|command|exec|nohup|time|timeout|xargs|nice|stdbuf|caffeinate)\s+"
    r"|-\S+\s+"
    r"|\d+[smh]?\s+"
    r"|[A-Za-z_][A-Za-z0-9_]*=\S*\s+"
    r")*"
)
# `git [-C <path>] [other global flags] reset ... --hard ...`
_GIT_RESET_HARD = _CMDPOS + r"git\b(?P<g>(?:\s+-\S+(?:\s+\S+)?)*)\s+reset\b(?P<a>[^;&|\n]*)"
_GIT_CHECKOUT_F = _CMDPOS + r"git\b(?P<g2>(?:\s+-\S+(?:\s+\S+)?)*)\s+checkout\b(?P<a2>[^;&|\n]*)"
# `git [-C <path>] stash [subcommand ...]`
_GIT_STASH = _CMDPOS + r"git\b(?P<g3>(?:\s+-\S+(?:\s+\S+)?)*)\s+stash\b(?P<a3>[^;&|\n]*)"
_STASH_READONLY = ("list", "show")


def _repo_dirs(cmd: str, cwd, m) -> list:
    """Candidate directories for the repo, most specific first."""
    cands = []
    # `git -C <path>` on the matched invocation wins.
    g = (m.groupdict().get("g") or m.groupdict().get("g2") or m.groupdict().get("g3") or "")
    gm = re.search(r"-C\s+(\S+)", g)
    if gm:
        cands.append(gm.group(1).strip("\"'"))
    # a leading `cd <path> && ...` in the same command
    cm = re.search(r"(?:^|[;&|\n])\s*cd\s+([^\s;&|]+)", cmd)
    if cm:
        cands.append(cm.group(1).strip("\"'"))
    if cwd:
        cands.append(cwd)
    return [os.path.expanduser(c) for c in cands]


def _dirty_tracked(repo_dir: str):
    """Return (repo_root, [porcelain lines]) for TRACKED changes, or None if this
    is not a repo / git is unavailable / anything is unresolvable (fail open)."""
    try:
        root = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10)
        if root.returncode != 0:
            return None
        top = root.stdout.strip()
        st = subprocess.run(
            ["git", "-C", top, "status", "--porcelain"],
            capture_output=True, text=True, timeout=15)
        if st.returncode != 0:
            return None
        # `??` is untracked; `reset --hard` leaves those alone.
        lines = [ln for ln in st.stdout.splitlines()
                 if ln.strip() and not ln.startswith("??")]
        return top, lines
    except Exception:
        return None


def _linked_worktree(repo_dir: str):
    """Return the worktree root if repo_dir is inside a LINKED git worktree (or a path that
    names one), else None. Fail open on anything unresolvable."""
    try:
        top = subprocess.run(["git", "-C", repo_dir, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if top.returncode != 0:
            return None
        top_s = top.stdout.strip()
        if "/.worktrees/" in top_s + "/" or "/.claude/worktrees/" in top_s + "/":
            return top_s
        gd = subprocess.run(["git", "-C", repo_dir, "rev-parse", "--git-dir", "--git-common-dir"],
                            capture_output=True, text=True, timeout=10)
        if gd.returncode != 0:
            return None
        parts = gd.stdout.split()
        if len(parts) >= 2:
            git_dir = os.path.realpath(os.path.join(repo_dir, parts[0]))
            common = os.path.realpath(os.path.join(repo_dir, parts[1]))
            if git_dir != common and "/worktrees/" in git_dir:
                return top_s
        return None
    except Exception:
        return None


def _block_worktree(verb: str, wt: str, cmd: str) -> int:
    _log(f"BLOCK-WORKTREE verb={verb} worktree={wt} cmd={cmd[:140]!r}")
    _hw and _hw.hook_catch("git-reset-hard-dirty-tree-block", "PreToolUse", "block", "linked-worktree")
    print(
        _with_tail("\n".join([
            "",
            f"BLOCKED: git-reset-hard-guard: `git {verb}` inside a linked worktree",
            "",
            f"  Worktree: {wt}",
            "",
            "  The stash stack is shared with the main checkout and every other session's",
            "  worktree. A stash made here can be popped by someone else, and a stash left",
            "  behind becomes an orphan nobody owns (one sat unnoticed from 2026-05-28 to",
            "  2026-09-13). reset --hard and checkout -f have no place in a worktree either:",
            "  the tree is disposable, the commits are not.",
            "",
            "  If origin/main moved under you:",
            "    git rebase origin/main",
            "",
            "  If you must set work aside:",
            "    git add <specific files> && git commit -m 'wip: <what>'",
            "    (a commit on your own branch; squash or drop it before the PR)",
            "",
            "  git stash list / git stash show are read-only and always allowed.",
            "",
            "  Bypass only with a reason you would put in the commit message:",
            f"    {BYPASS}=1 <retry-command>",
            "",
            "  Signal: SIG-SUBAGENT-BRIEF-PROHIBITIONS-IGNORED-UNDER-DRIFT-2026-09-13",
            "",
        ]), "Rebase on origin/main, or commit your edits as a wip commit on your own branch, instead of stashing, resetting hard or forcing a checkout."),
        file=sys.stderr,
    )
    return 2


def main() -> int:
    if os.environ.get(BYPASS) == "1":
        _log(f"BYPASS session={os.environ.get('CLAUDE_SESSION_ID', 'unknown')}")
        return 0

    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except Exception:
        return 0
    if (payload.get("tool_name") or "") != "Bash":
        return 0
    cmd = ((payload.get("tool_input") or {}).get("command") or "")
    if not cmd.strip():
        return 0
    if re.search(r"\b" + BYPASS + r"=1\b", cmd):
        _log(f"BYPASS-inline cmd={cmd[:140]!r}")
        return 0

    cmd_stripped = _strip_heredocs(cmd)

    cwd = payload.get("cwd")

    # Linked-worktree rule: mutating stash is blocked outright; reset --hard and
    # checkout -f are blocked even on a clean tree.
    for m in re.finditer(_GIT_STASH, cmd_stripped, re.M):
        sub = (m.group("a3") or "").strip().split()
        if sub and sub[0] in _STASH_READONLY:
            continue
        for d in _repo_dirs(cmd_stripped, cwd, m):
            if os.path.isdir(d):
                wt = _linked_worktree(d)
                if wt:
                    return _block_worktree("stash " + (sub[0] if sub else "(push)"), wt, cmd)
                break

    hit, verb = None, None
    for m in re.finditer(_GIT_RESET_HARD, cmd_stripped, re.M):
        if re.search(r"(?:^|\s)--hard(?:\s|$|=)", m.group("a")):
            hit, verb = m, "reset --hard"
            break
    if hit is None:
        for m in re.finditer(_GIT_CHECKOUT_F, cmd_stripped, re.M):
            if re.search(r"(?:^|\s)(?:-f|--force)(?:\s|$)", m.group("a2")):
                hit, verb = m, "checkout --force"
                break
    if hit is None:
        return 0

    info = None
    for d in _repo_dirs(cmd_stripped, cwd, hit):
        if not os.path.isdir(d):
            continue
        wt = _linked_worktree(d)
        if wt:
            return _block_worktree(verb, wt, cmd)
        info = _dirty_tracked(d)
        if info is not None:
            break
    if info is None:
        return 0  # cannot resolve a repo: allow

    top, lines = info
    if not lines:
        return 0  # clean tree: the call destroys nothing, allow

    shown = "\n".join(f"      {ln}" for ln in lines[:12])
    more = f"\n      ... and {len(lines) - 12} more" if len(lines) > 12 else ""
    _log(f"BLOCK verb={verb} repo={top} dirty={len(lines)} cmd={cmd[:140]!r}")
    _hw and _hw.hook_catch("git-reset-hard-dirty-tree-block", "PreToolUse", "block", "dirty-tree", payload=payload)
    print(
        _with_tail("\n".join([
            "",
            f"BLOCKED: git-reset-hard-guard: `git {verb}` on a DIRTY tree",
            "",
            f"  Repo: {top}",
            f"  {len(lines)} uncommitted tracked change(s) this call would DELETE:",
            shown + more,
            "",
            "  Unstaged changes have no git object. Once this runs they are gone:",
            "  `git fsck` has nothing, and reflog only covers commits.",
            "  This exact call destroyed work on 2026-07-23 (8 files, 6 repos) and",
            "  again on 2026-07-24 (5,440 bytes, recovered only from a transcript).",
            "",
            "  If you are realigning local main after a PR merged (the usual cause):",
            "    git reset --soft origin/main",
            "",
            "  If you genuinely want the remote's tree AND the local edits kept, commit",
            "  the edits first (a wip commit on a branch is recoverable; a stash is shared",
            "  with every other session and gets orphaned):",
            "    git add <specific files> && git commit -m 'wip: <what>' && git reset --hard origin/main",
            "",
            "  If the local edits belong to someone else's session, leave them alone:",
            "  a scheduled task should commit only its own artifacts.",
            "",
            "  Bypass only if you have looked at the diff and mean to discard it:",
            f"    {BYPASS}=1 <retry-command>",
            "",
            "  Signals: SIG-RESET-HARD-DESTROYED-UNCOMMITTED-WORK-2026-07-23 / -07-24",
            "",
        ]), "Commit your uncommitted edits first, or realign with git reset --soft origin/main, then retry without discarding work."),
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
