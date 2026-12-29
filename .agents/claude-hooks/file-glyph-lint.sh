#!/usr/bin/env python3
# file-glyph-lint.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: WS-DDR-160, with the list-marker exception of WS-DDR-121
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/file-glyph-lint.sh, kit 55; history lives in the source.
# Never edit it here: a kit update overwrites it.

import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
try:  # Witness (drift audit move 1): count this run; a catch reports one hook.catch. Fail-open, silent.
    sys.path.append(os.path.dirname(os.path.realpath(__file__)))
    import hook_witness as _hw
    _hw.hook_fire("file-glyph-lint")
except Exception:
    _hw = None

HOOK_NAME = "file-glyph-lint"
HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
BYPASS = "FILE_GLYPH_LINT_BYPASSED"
HOME = str(Path.home())
WORKSPACES = HOME + "/Workspaces"
GRANT_FILE = Path(HOME) / ".claude" / "file-glyph-lint-grant.json"
GRANT_TTL_SECONDS = 1800
MIN_REASON = 12
# Whole-source rule (2026-11-14): a file is read whole. The one guard left is a memory guard far above
# any real prose file (256 MiB, the largest in the tree is about 12 MB); when hit it is logged and
# reported to Witness (guard=max_read_bytes, original_size, limit) rather than silently skipped.
MAX_READ_BYTES = 256 * 1024 * 1024

# Every block message ends with the owner document and one plain next step (hooks/block_tail.py).
BLOCK_OWNER = "CLAUDE.md"


def _with_tail(message, what):
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import block_tail
        return block_tail.with_tail(message, BLOCK_OWNER, what)
    except Exception:
        return message

TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
PROSE_EXT = {".md", ".markdown", ".mdx", ".txt", ".html", ".htm", ".rst", ".adoc"}
ENTITY_HTML = {".html", ".htm"}                       # entities render everywhere
ENTITY_MARKUP = {".md", ".markdown", ".mdx", ".adoc", ".ipynb"}  # outside code spans and fences
_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1", re.S)

# The glyph table and the WS-DDR-121 list-marker set live in one file, glyph-table.json beside this
# hook, read through hook_data.py (one home per rule, 2026-12-05). response-lint-stop-check.sh RULE 1
# reads the same file, so the two cannot drift. When the table is missing or malformed the hook
# fails CLOSED for prose writes: it blocks each write to an in-scope prose file and names the file to
# restore (_table_block below), because a lint that cannot read its table must not pass as clean.
GLYPHS, BULLET_EXEMPT, TABLE_ERROR = {}, set(), None
try:
    if HOOK_DIR not in sys.path:
        sys.path.insert(0, HOOK_DIR)
    import hook_data
    _TABLE = hook_data.glyph_table()
    GLYPHS, BULLET_EXEMPT = _TABLE["banned"], _TABLE["bullet_exempt"]
except Exception as _e:  # DataUnavailable, or the loader itself missing
    TABLE_ERROR = f"{type(_e).__name__}: {_e}"

VERBATIM_SEGMENTS = {"from-client", "corpus", "transcripts"}
VENDOR_SEGMENTS = {"node_modules", "vendor", "third_party", "third-party", "site-packages", ".venv", "venv"}
OWNER = "theparlor"
_ORIGIN_OWNER_RE = re.compile(r"(?:github\.com[:/])([^/\s]+)/")
_ENGAGEMENT_RE = re.compile(r"(?:^|/)Work/[^/]+/Engagements/")

# Bash: the shared shell-write parser, and the cheap gate that keeps it unloaded for most commands.
PARSER_FILE = "cross-engagement-write-guard.sh"
_PARSER = None
SHELL_KINDS = {"redirect", "tee", "dest"}
COPY_CMDS = {"cp", "mv", "install", "ditto", "rsync"}
_SHELL_EXT_HINT = re.compile(r"\.(?:md|markdown|mdx|txt|html?|rst|adoc)\b", re.I)
_SHELL_TEXT_HINT = re.compile("[" + "".join(GLYPHS) + "&]|\\b(?:cp|mv|install|ditto|rsync|cat)\\b")


# ---------------------------------------------------------------- logging and Witness

def _log(name: str, msg: str) -> None:
    """Best-effort append; failures never block work."""
    try:
        d = Path(HOME) / ".claude" / name.split("/")[0]
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (d / name.split("/")[1]).open("a") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _emit(outcome: str, started: float, **fields) -> None:
    """One hook.fire event to Witness through emit.py. Never raises."""
    try:
        if HOOK_DIR not in sys.path:
            sys.path.insert(0, HOOK_DIR)
        import witness_source_index as wsi
        wsi.emit_action("hook.fire", caller="hook:" + HOOK_NAME, outcome=outcome,
                        duration_ms=(time.perf_counter() - started) * 1000, hook=HOOK_NAME, **fields)
    except Exception:
        pass


def _where(path: str) -> dict:
    """Path-free event fields: tree, hashed target, and redaction_level for engagement work."""
    out = {"target": "sha256:" + hashlib.sha256(path.encode()).hexdigest()[:16]}
    try:
        rel = os.path.relpath(path, WORKSPACES)
        top = rel.split(os.sep)[0]
        out["tree"] = top if top in ("Core", "Work", "Home") and not rel.startswith("..") else "other"
        if _ENGAGEMENT_RE.search(path):
            out["redaction_level"] = "client-confidential"
    except Exception:
        out["tree"] = "other"
    return out


# ---------------------------------------------------------------- the scan

def _decode(text: str, ext: str, in_fence: bool) -> str:
    """Entities decoded where this file type renders them (see the header)."""
    try:
        if ext in ENTITY_HTML:
            return html.unescape(text)
        if ext in ENTITY_MARKUP and not in_fence and "&" in text:
            parts, last = [], 0
            for m in _CODE_SPAN.finditer(text):
                parts.append(html.unescape(text[last:m.start()]))
                parts.append(m.group(0))
                last = m.end()
            parts.append(html.unescape(text[last:]))
            return "".join(parts)
    except Exception:
        pass
    return text


def violations(text: str, ext: str = ".md") -> dict:
    """{glyph name: count} of banned glyphs in text, entities decoded, WS-DDR-121 applied."""
    if not text:
        return {}
    scan_lines, in_fence = [], False
    for ln in text.split("\n"):
        if ln.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        ln = _decode(ln, ext, in_fence)
        stripped = ln.lstrip()
        if in_fence and stripped[:1] in BULLET_EXEMPT:
            scan_lines.append(stripped[1:])
        else:
            scan_lines.append(ln)
    scan = "\n".join(scan_lines)
    return {name: scan.count(g) for g, name in GLYPHS.items() if g in scan}


def added(before: str, after: str, ext: str = ".md") -> dict:
    """{glyph name: net increase} for every glyph whose count goes up."""
    b, a = violations(before, ext), violations(after, ext)
    return {k: a[k] - b.get(k, 0) for k in a if a[k] > b.get(k, 0)}


def _read(path: str):
    """Current file text, or None when absent, too large or unreadable."""
    try:
        if not os.path.isfile(path):
            return None
        size = os.path.getsize(path)
        if size > MAX_READ_BYTES:
            _log("logs/file-glyph-lint.log", f"GUARD-HIT max_read_bytes original_size={size} limit={MAX_READ_BYTES} (file not read)")
            _emit("skipped", time.perf_counter(), guard="max_read_bytes", original_size=size,
                  limit=MAX_READ_BYTES, size_unit="bytes", window_truncated=True)
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:
        return None


def _replay(current, edits):
    """(before, after) for a list of {old_string, new_string, replace_all} edits.
    Replays on the file's real text when every old_string is found; else compares fragments."""
    if current is not None:
        text, ok = current, True
        for e in edits:
            old, new = e.get("old_string") or "", e.get("new_string") or ""
            if not old or old not in text:
                ok = False
                break
            text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1)
        if ok:
            return current, text
    before = "\n".join(e.get("old_string") or "" for e in edits)
    after = "\n".join(e.get("new_string") or "" for e in edits)
    return before, after


def _cell(nb_path: str, cell_id):
    """(cell_type, source) of the notebook cell with this id, or (None, '')."""
    try:
        nb = json.loads(_read(nb_path) or "{}")
        for c in nb.get("cells", []):
            if cell_id is not None and c.get("id") == cell_id:
                src = c.get("source", "")
                return c.get("cell_type"), "".join(src) if isinstance(src, list) else str(src)
    except Exception:
        pass
    return None, ""


# ---------------------------------------------------------------- scope

def _git_config_text(checkout: str, git_entry: str) -> str:
    """Text of the checkout's shared git config (follows a worktree's gitdir to its commondir)."""
    try:
        if os.path.isdir(git_entry):
            gitdir = git_entry
        else:
            first = Path(git_entry).read_text().strip()
            gitdir = first.split("gitdir:", 1)[1].strip()
            if not os.path.isabs(gitdir):
                gitdir = os.path.normpath(os.path.join(checkout, gitdir))
            common = os.path.join(gitdir, "commondir")
            if os.path.isfile(common):
                c = Path(common).read_text().strip()
                gitdir = c if os.path.isabs(c) else os.path.normpath(os.path.join(gitdir, c))
        return Path(gitdir, "config").read_text()
    except Exception:
        return ""


def _third_party_checkout(path: str) -> bool:
    """True when the nearest enclosing checkout is a clone of someone else's repo."""
    d = os.path.dirname(path)
    while True:
        g = os.path.join(d, ".git")
        if os.path.lexists(g):
            cfg = _git_config_text(d, g)
            if re.search(r'^\[remote "upstream"\]', cfg, re.M):
                return True
            m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', cfg, re.S)
            if m:
                owner = _ORIGIN_OWNER_RE.search(m.group(1))
                return bool(owner) and owner.group(1).lower() != OWNER
            return False
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


def classify(path: str, cwd=None) -> str:
    """'scan', or the reason a path is out of scope."""
    if not path:
        return "no-path"
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(os.path.expanduser(cwd) if cwd else os.getcwd(), path)
    path = os.path.normpath(path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in PROSE_EXT and ext != ".ipynb":
        return "code-or-data"
    parts = path.split(os.sep)
    if VERBATIM_SEGMENTS & set(parts):
        return "verbatim-source"
    if VENDOR_SEGMENTS & set(parts):
        return "third-party"
    ext_root = os.path.join(WORKSPACES, "Core", "external") + os.sep
    if path.startswith(ext_root) or os.path.realpath(path).startswith(os.path.realpath(ext_root[:-1]) + os.sep):
        return "third-party"
    if _third_party_checkout(path):
        return "third-party"
    return "scan"


def _abs(path: str, cwd=None) -> str:
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(os.path.expanduser(cwd) if cwd else os.getcwd(), path)
    return os.path.normpath(path)


def evaluate(tool: str, ti: dict, cwd=None):
    """(path, {glyph: net added}) for this write, or (path, {}) when nothing new or out of scope."""
    raw = ti.get("notebook_path") if tool == "NotebookEdit" else ti.get("file_path")
    if not raw:
        return "", {}
    path = _abs(raw, cwd)
    if classify(path, cwd) != "scan":
        return path, {}
    ext = os.path.splitext(path)[1].lower()
    if tool == "NotebookEdit":
        if ext != ".ipynb" or ti.get("edit_mode") == "delete":
            return path, {}
        old_type, old_src = _cell(path, ti.get("cell_id"))
        if ti.get("edit_mode") == "insert":
            old_type, old_src = None, ""
        if (ti.get("cell_type") or old_type) != "markdown":
            return path, {}
        return path, added(old_src, ti.get("new_source") or "", ext)
    if ext == ".ipynb":  # a whole notebook through Write is JSON, not prose
        return path, {}
    current = _read(path)
    if tool == "Write":
        return path, added(current or "", ti.get("content") or "", ext)
    if tool == "Edit":
        edits = [{"old_string": ti.get("old_string"), "new_string": ti.get("new_string"),
                  "replace_all": ti.get("replace_all")}]
    else:  # MultiEdit
        edits = [e for e in (ti.get("edits") or []) if isinstance(e, dict)]
    before, after = _replay(current, edits)
    return path, added(before, after, ext)


def _parser():
    """The shared shell-write parser (cross-engagement-write-guard.sh), loaded once."""
    global _PARSER
    if _PARSER is None:
        import importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("cross_engagement_write_guard", os.path.join(HOOK_DIR, PARSER_FILE))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        _PARSER = mod
    return _PARSER


def _literal(path: str) -> bool:
    return bool(path) and "$" not in path and "`" not in path


def _relocated(src: str) -> bool:
    """A mv source that is already a governed prose file in the tree: its glyphs are the record."""
    root = os.path.realpath(WORKSPACES) + os.sep
    return os.path.realpath(src).startswith(root) and classify(src) == "scan"


def shell_evaluate(cmd: str, cwd=None):
    """[(path, {glyph: net added}, kind)] for each prose file a Bash command adds glyphs to."""
    if not cmd or not _SHELL_EXT_HINT.search(cmd) or not _SHELL_TEXT_HINT.search(cmd):
        return []
    ops, _sources = _parser().bash_write_ops(cmd, cwd)
    state, orig, kinds = {}, {}, {}

    def write(path, text, kind, append=False, baseline=False):
        before = state[path] if path in state else (_read(path) or "")
        orig.setdefault(path, text if baseline else before)
        state[path] = before + text if append else text
        if not baseline:
            kinds.setdefault(path, []).append(kind)

    for o in ops:
        if o["kind"] not in SHELL_KINDS or not _literal(o["path"]):
            continue
        if o["kind"] != "dest":
            if o["content"] is not None:
                write(o["path"], o["content"], o["kind"], o["append"])
            continue
        if o["cmd"] not in COPY_CMDS:
            continue
        srcs = o["sources"]
        for src in srcs:
            if not _literal(src) or not os.path.isfile(src):
                continue
            dst = o["path"]
            if len(srcs) > 1 or os.path.isdir(dst):
                dst = os.path.join(dst, os.path.basename(src))
            text = state.get(src, _read(src))
            if text is None:
                continue
            write(dst, text, "dest", baseline=o["cmd"] == "mv" and _relocated(src))
    found = []  # net-new over the whole command: each file's text before it vs after it
    for path, kind in kinds.items():
        ext = os.path.splitext(path)[1].lower()
        if ext == ".ipynb" or classify(path, cwd) != "scan":
            continue
        new = added(orig[path], state[path], ext)
        if new:
            found.append((path, new, ",".join(dict.fromkeys(kind))))
    return found


# ---------------------------------------------------------------- valves and decision

def _consume_grant(path: str) -> str:
    """Reason string if a live grant covers this path, else ''. Single use."""
    try:
        if not GRANT_FILE.is_file():
            return ""
        grant = json.loads(GRANT_FILE.read_text())
        age = time.time() - float(grant.get("granted_at", 0))
        if age > GRANT_TTL_SECONDS or age < -60:
            return ""
        gp = str(grant.get("path", ""))
        if gp != "*" and _abs(gp) != path:
            return ""
        reason = str(grant.get("reason", "")).strip()
        if len(reason) < MIN_REASON:
            return ""
        try:
            GRANT_FILE.unlink()
        except Exception:
            pass
        return reason
    except Exception:
        return ""


def _block(tool: str, path: str, found: dict, started: float, sid: str, kind=None) -> int:
    names = sorted(found)
    _log("audit/file-glyph-detections.log",
         f"CAUGHT session={sid} tool={tool}{'/' + kind if kind else ''} glyphs={','.join(names)} path={path}")
    _emit("blocked", started, decision="block", tool=tool, ext=os.path.splitext(path)[1].lower(),
          glyphs=",".join(names), added=sum(found.values()), **({"kind": kind} if kind else {}),
          **_where(path))
    detail = ", ".join(f"{n} (+{found[n]})" for n in names)
    redo = ("then run the command again (a shell write is checked like a Write: a source file you\n"
            "  copy counts as text you add, so fix the glyphs in the source first)"
            if tool == "Bash" else "then repeat the write")
    _msg = "\n".join([
        "",
        "BLOCKED: file-glyph-lint: this write adds glyphs Brien's peers read as an AI tell",
        "",
        f"  File:  {path}",
        f"  Tool:  {tool}" + (f" ({kind})" if kind else ""),
        f"  Added: {detail}",
        "",
        "  Rule 8 (no dash glyphs) covers every drafted or shareable file, not only chat.",
        "  Rewrite using periods, commas, colons, parentheses, the words 'to' or 'vs', or a",
        f"  plain hyphen (-), {redo}. Glyphs already in the file are not counted;",
        "  only the ones this write adds. Line-initial arrow or bullet markers inside a fenced",
        "  block are allowed (WS-DDR-121); dashes and the ellipsis never are.",
        "",
        "  QUOTING A SOURCE VERBATIM? Write a single-use grant from Bash, then retry:",
        "",
        "    python3 - <<'EOF'",
        "    import json, time, pathlib",
        "    p = pathlib.Path.home() / '.claude' / 'file-glyph-lint-grant.json'",
        f"    p.write_text(json.dumps({{'path': {path!r},",
        "        'reason': 'NAME THE SOURCE BEING QUOTED, min 12 chars',",
        "        'granted_at': time.time()}))",
        "    EOF",
        "",
        "  Single use, 30 minute TTL, logged with the reason.",
        "",
    ])
    print(_with_tail(_msg, "Replace the added glyphs with a period, comma, colon or plain hyphen, then repeat the write."),
          file=sys.stderr)
    return 2


def _table_targets(tool: str, ti: dict, cwd=None) -> list:
    """In-scope prose files this write touches, found without the glyph table (for the fail-closed path)."""
    if tool == "Bash":
        cmd = ti.get("command") or ""
        if not cmd or not _SHELL_EXT_HINT.search(cmd):
            return []
        ops, _sources = _parser().bash_write_ops(cmd, cwd)
        out = []
        for o in ops:
            if o["kind"] in SHELL_KINDS and _literal(o["path"]):
                p = _abs(o["path"], cwd)
                if os.path.splitext(p)[1].lower() != ".ipynb" and classify(p, cwd) == "scan" and p not in out:
                    out.append(p)
        return out
    raw = ti.get("notebook_path") if tool == "NotebookEdit" else ti.get("file_path")
    if not raw:
        return []
    p = _abs(raw, cwd)
    return [p] if classify(p, cwd) == "scan" else []


def _table_block(tool: str, ti: dict, payload: dict, started: float) -> int:
    """Fail closed: the glyph table is unreadable, so no prose write can be judged; block it."""
    targets = _table_targets(tool, ti, payload.get("cwd"))
    if not targets:
        return 0
    if os.environ.get(BYPASS) == "1":
        _log("logs/file-glyph-lint.log", f"ENV-BYPASS table-unavailable tool={tool} path={targets[0]}")
        return 0
    _log("logs/file-glyph-lint.log", f"TABLE-UNAVAILABLE block tool={tool} path={targets[0]} error={TABLE_ERROR}")
    _emit("blocked", started, decision="table-unavailable", tool=tool, ext=os.path.splitext(targets[0])[1].lower(),
          **_where(targets[0]))
    msg = "\n".join([
        "",
        "BLOCKED: file-glyph-lint cannot read its glyph table, so it cannot judge this write",
        "",
        f"  File:  {targets[0]}",
        f"  Error: {TABLE_ERROR}",
        "",
        "  The table lives in one file, glyph-table.json beside this hook (hooks/hook_data.py loads it).",
        "  A lint that cannot read its table must not pass a write as clean, so every prose write is",
        "  held until the table is back. Restore it from the intent repo, then repeat the write.",
        "",
    ])
    print(_with_tail(msg, "Restore hooks/glyph-table.json in the intent repo (git checkout of that one file), then repeat the write."),
          file=sys.stderr)
    return 2


def _handle(payload: dict, started: float) -> int:
    tool = payload.get("tool_name") or ""
    if tool not in TOOLS and tool != "Bash":
        return 0
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return 0
    if TABLE_ERROR:
        return _table_block(tool, ti, payload, started)
    if tool == "Bash":
        checks = shell_evaluate(ti.get("command") or "", payload.get("cwd"))
    else:
        path, found = evaluate(tool, ti, payload.get("cwd"))
        checks = [(path, found, None)] if found else []
    if not checks:
        return 0
    if os.environ.get(BYPASS) == "1":
        for path, found, _kind in checks:
            _log("logs/file-glyph-lint.log",
                 f"ENV-BYPASS tool={tool} glyphs={','.join(sorted(found))} path={path}")
        return 0
    sid = payload.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or "unknown"
    for path, found, kind in checks:
        reason = _consume_grant(path)
        if not reason:
            return _block(tool, path, found, started, sid, kind)
        _log("logs/file-glyph-lint.log",
             f"GRANT tool={tool} glyphs={','.join(sorted(found))} path={path} reason={reason}")
        _emit("ok", started, decision="grant", tool=tool, ext=os.path.splitext(path)[1].lower(),
              glyphs=",".join(sorted(found)), added=sum(found.values()),
              **({"kind": kind} if kind else {}), **_where(path))
        print(f"[file-glyph-lint] ALLOWED via single-use grant: {path}\n"
              f"  Reason on record: {reason}. Grant consumed.", file=sys.stderr)
    return 0


# ---------------------------------------------------------------- selftest

def _selftest() -> int:
    global WORKSPACES, GRANT_FILE
    results = []
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="file-glyph-lint-selftest-"))
    real_ws, real_grant = WORKSPACES, GRANT_FILE
    real_emit = os.environ.get("WITNESS_EMIT") or os.path.join(
        HOME, "Workspaces", "Core", "products", "witness", "src", "emit.py")
    by_name = {n: g for g, n in GLYPHS.items()}  # the cases use the one table, never a copy of it
    EM, EN, RA, ELL = by_name["em-dash"], by_name["en-dash"], by_name["right-arrow"], by_name["ellipsis"]
    try:
        ws = os.path.join(tmp, "Workspaces")
        WORKSPACES = ws
        GRANT_FILE = Path(tmp, "grant.json")
        own = os.path.join(ws, "Core", "products", "own")
        third = os.path.join(ws, "Core", "products", "forked")
        for repo, cfg in ((own, '[remote "origin"]\n\turl = git@github.com:theparlor/own.git\n'),
                          (third, '[remote "origin"]\n\turl = https://github.com/someone/forked.git\n')):
            os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
            Path(repo, ".git", "config").write_text(cfg)
        fork = os.path.join(ws, "Core", "products", "fork-of-upstream")
        os.makedirs(os.path.join(fork, ".git"), exist_ok=True)
        Path(fork, ".git", "config").write_text(
            '[remote "origin"]\n\turl = git@github.com:theparlor/x.git\n[remote "upstream"]\n\turl = https://github.com/obra/x.git\n')
        old = os.path.join(own, "old.md")
        Path(old).write_text(f"History {EM} kept as written.\nSecond line.\n")
        fenced = os.path.join(own, "linkedin.md")
        Path(fenced).write_text("Intro.\n\n```\nplaceholder\n```\n")

        def case(label, tool, ti, want_rc, extra_env=None, overrides=None):
            payload = {"tool_name": tool, "cwd": tmp, "tool_input": ti}
            sets = dict({"WORKSPACES": ws, "GRANT_FILE": GRANT_FILE}, **(overrides or {}))
            env = dict(os.environ, WITNESS_INBOX=os.path.join(tmp, "witness-inbox"), HOME=tmp,
                       WITNESS_EMIT=real_emit)
            env.pop(BYPASS, None)
            env.update(extra_env or {})
            r = subprocess.run([sys.executable, "-c",
                                "import sys,runpy;from pathlib import Path;g=runpy.run_path(%r,run_name='selftest_e2e');"
                                "s=%r;s['GRANT_FILE']=Path(s['GRANT_FILE']);"
                                "g['main'].__globals__.update(s);sys.exit(g['main']())"
                                % (os.path.abspath(__file__), {k: str(v) for k, v in sets.items()})],
                               input=json.dumps(payload), capture_output=True, text=True, timeout=30, env=env)
            first = next((ln for ln in r.stderr.splitlines() if ln.strip()), "")
            results.append((r.returncode == want_rc, label, want_rc, r.returncode, first[:90]))
            return r

        p = lambda *a: os.path.join(own, *a)
        case("Write em-dash into new .md blocks", "Write", {"file_path": p("new.md"), "content": f"A {EM} B"}, 2)
        case("Write en-dash into .txt blocks", "Write", {"file_path": p("n.txt"), "content": f"1{EN}2"}, 2)
        case("Write ellipsis into .html blocks", "Write", {"file_path": p("n.html"), "content": f"wait{ELL}"}, 2)
        case("Write &mdash; entity into .html blocks", "Write", {"file_path": p("e.html"), "content": "a &mdash; b"}, 2)
        case("Write &#8594; entity into .md blocks", "Write", {"file_path": p("e2.md"), "content": "a &#8594; b"}, 2)
        case("Write &mdash; in a .md code span allows (names the entity)", "Write",
             {"file_path": p("e3.md"), "content": "Use `&mdash;` or ``&rarr;`` to name it."}, 0)
        case("Write &mdash; in a .md fence allows", "Write",
             {"file_path": p("e4.md"), "content": "```\na &mdash; b\n```\n"}, 0)
        case("Write &mdash; outside the span in .md still blocks", "Write",
             {"file_path": p("e5.md"), "content": "`code` then a &mdash; b"}, 2)
        case("Write &mdash; in .txt allows (never rendered)", "Write",
             {"file_path": p("e6.txt"), "content": "a &mdash; b"}, 0)
        case("Write literal em-dash inside a .md code span blocks", "Write",
             {"file_path": p("e7.md"), "content": f"`a {EM} b`"}, 2)
        case("Write clean .md allows", "Write", {"file_path": p("clean.md"), "content": "A - B, then C."}, 0)
        case("Write glyph into .py allows (code)", "Write", {"file_path": p("x.py"), "content": f"# {EM}"}, 0)
        case("Write glyph into .json allows (data)", "Write", {"file_path": p("x.json"), "content": f'"{EM}"'}, 0)
        case("Write fenced line-initial arrow allows (WS-DDR-121)", "Write",
             {"file_path": p("li.md"), "content": f"```\n{RA} Led the team\n{RA} Shipped it\n```\n"}, 0)
        case("Write fenced em-dash after the bullet still blocks", "Write",
             {"file_path": p("li2.md"), "content": f"```\n{RA} Led {EM} the team\n```\n"}, 2)
        case("Write unfenced line-initial arrow blocks", "Write", {"file_path": p("li3.md"), "content": f"{RA} item\n"}, 2)
        case("Write mid-sentence arrow in fence blocks", "Write",
             {"file_path": p("li4.md"), "content": f"```\nA {RA} B\n```\n"}, 2)
        case("Write rewrite keeping existing glyph allows (net-new only)", "Write",
             {"file_path": old, "content": f"History {EM} kept as written.\nEdited line.\n"}, 0)
        case("Write rewrite adding a second em-dash blocks", "Write",
             {"file_path": old, "content": f"History {EM} kept {EM} twice.\n"}, 2)
        case("Edit near an existing glyph allows", "Edit",
             {"file_path": old, "old_string": "Second line.", "new_string": "Second line, edited."}, 0)
        case("Edit that adds an em-dash blocks", "Edit",
             {"file_path": old, "old_string": "Second line.", "new_string": f"Second {EM} line."}, 2)
        case("Edit replacing a glyph line keeps count allows", "Edit",
             {"file_path": old, "old_string": f"History {EM} kept", "new_string": f"Record {EM} kept"}, 0)
        case("Edit adding a fenced bullet arrow allows (file fence state)", "Edit",
             {"file_path": fenced, "old_string": "placeholder", "new_string": f"{RA} Led the team"}, 0)
        case("Edit with old_string absent falls back to fragments", "Edit",
             {"file_path": old, "old_string": "nope", "new_string": f"x {EM} y"}, 2)
        case("MultiEdit second edit adds a glyph blocks", "MultiEdit",
             {"file_path": old, "edits": [{"old_string": "Second", "new_string": "2nd"},
                                         {"old_string": "line.", "new_string": f"line{ELL}"}]}, 2)
        case("from-client verbatim original allows", "Write",
             {"file_path": os.path.join(ws, "Work", "C", "Engagements", "X", "from-client", "a.md"), "content": EM}, 0)
        case("corpus transcript allows", "Write",
             {"file_path": os.path.join(ws, "Core", "products", "cast", "farm", "corpus", "p", "transcripts", "t.md"),
              "content": EM}, 0)
        case("Core/external clone allows", "Write",
             {"file_path": os.path.join(ws, "Core", "external", "lib", "README.md"), "content": EM}, 0)
        case("node_modules allows", "Write", {"file_path": p("node_modules", "pkg", "README.md"), "content": EM}, 0)
        case("non-theparlor origin clone allows", "Write", {"file_path": os.path.join(third, "README.md"), "content": EM}, 0)
        case("fork with upstream remote allows", "Write", {"file_path": os.path.join(fork, "README.md"), "content": EM}, 0)
        case("own-repo README blocks", "Write", {"file_path": p("README.md"), "content": EM}, 2)
        nb = p("n.ipynb")
        Path(nb).write_text(json.dumps({"cells": [{"id": "m1", "cell_type": "markdown", "source": ["Intro"]},
                                                  {"id": "c1", "cell_type": "code", "source": ["x = 1"]}]}))
        case("NotebookEdit markdown cell glyph blocks", "NotebookEdit",
             {"notebook_path": nb, "cell_id": "m1", "new_source": f"Intro {EM} more"}, 2)
        case("NotebookEdit code cell glyph allows", "NotebookEdit",
             {"notebook_path": nb, "cell_id": "c1", "new_source": f"# {EM}"}, 0)
        case("NotebookEdit insert markdown glyph blocks", "NotebookEdit",
             {"notebook_path": nb, "edit_mode": "insert", "cell_type": "markdown", "new_source": EM}, 2)
        case("Read tool is ignored", "Read", {"file_path": p("x.md")}, 0)
        case("bypass env allows", "Write", {"file_path": p("b.md"), "content": EM}, 0, {BYPASS: "1"})
        grant = lambda path, reason="quoting the source verbatim here": GRANT_FILE.write_text(
            json.dumps({"path": path, "reason": reason, "granted_at": time.time()}))
        grant(p("g.md"))
        case("grant for this path allows once", "Write", {"file_path": p("g.md"), "content": EM}, 0)
        case("grant is single use", "Write", {"file_path": p("g.md"), "content": EM}, 2)
        grant(p("other.md"))
        case("grant for another path does not apply", "Write", {"file_path": p("g.md"), "content": EM}, 2)
        grant("*", reason="short")
        case("grant with a short reason does not apply", "Write", {"file_path": p("g.md"), "content": EM}, 2)
        case("internal error fails open", "Write", {"file_path": 12345, "content": EM}, 0)
        crash = os.path.join(tmp, "crash_emit.py")
        Path(crash).write_text("raise RuntimeError('selftest emitter crash')\n")
        case("block survives a crashing emitter", "Write", {"file_path": p("c.md"), "content": EM}, 2,
             {"WITNESS_EMIT": crash})
        case("allow survives a crashing emitter", "Write", {"file_path": p("c.md"), "content": "ok"}, 0,
             {"WITNESS_EMIT": crash})

        # Bash: shell writes through the shared parser (cross-engagement-write-guard.sh).
        sh = lambda label, cmd, rc, **kw: case(label, "Bash", {"command": cmd}, rc, **kw)
        scratch = os.path.join(tmp, "scratch")
        os.makedirs(scratch)
        Path(scratch, "draft.md").write_text(f"Draft {EM} from the scratchpad.\n")
        Path(scratch, "clean.md").write_text("Draft, clean.\n")
        Path(scratch, "notes").write_text(f"no extension {EM}\n")
        Path(own, "archive").mkdir()
        Path(own, "dest").mkdir()
        sh("Bash heredoc em-dash into new .md blocks", f"cat > {p('h1.md')} <<'EOF'\nPlan {EM} ship\nEOF", 2)
        sh("Bash heredoc opener after the redirect blocks", f"cat <<EOF > {p('h2.md')}\nwait{ELL}\nEOF", 2)
        sh("Bash clean heredoc allows", f"cat > {p('h3.md')} <<'EOF'\nPlan, then ship.\nEOF", 0)
        sh("Bash heredoc decoy redirect in the body allows", f"cat > {p('h4.py')} <<'EOF'\nx = 1 > 0 {EM} ok.md\nEOF", 0)
        sh("Bash heredoc fenced line-initial arrow allows (WS-DDR-121)",
           f"cat > {p('h5.md')} <<'EOF'\n```\n{RA} Led the team\n```\nEOF", 0)
        sh("Bash echo em-dash redirect blocks", f"echo \"A {EM} B\" > {p('e1.md')}", 2)
        sh("Bash printf en-dash into .txt blocks", f"printf '%s\\n' \"1{EN}2\" > {p('e2.txt')}", 2)
        sh("Bash echo &mdash; entity into .html blocks", f"echo 'a &mdash; b' > {p('e3.html')}", 2)
        sh("Bash echo glyph into .py allows (code)", f"echo '# {EM}' > {p('e4.py')}", 0)
        sh("Bash echo glyph to stderr file allows (not the text written)", f"echo \"{EM}\" 2> {p('e5.txt')}", 0)
        sh("Bash quoted redirect is not a write", f"echo 'a {EM} b > {p('e6.md')}'", 0)
        sh("Bash rewrite keeping the existing glyph allows (net-new only)",
           f"printf 'History {EM} kept as written.\\nSecond line.\\n' > {old}", 0)
        sh("Bash append adding a glyph blocks", f"echo 'more {EM}' >> {old}", 2)
        sh("Bash append without a glyph allows", f"echo 'more, plain' >> {p('linkedin.md')}", 0)
        sh("Bash clean write then glyph append in one command blocks",
           f"cat > {p('h6.md')} <<'EOF'\nclean\nEOF\necho \"{EM}\" >> {p('h6.md')}", 2)
        sh("Bash heredoc piped to tee blocks", f"cat <<'EOF' | tee {p('t1.md')}\nA {EM} B\nEOF", 2)
        sh("Bash tee -a then redirect blocks on the tee target",
           f"echo \"x {EM}\" | tee -a {p('t2.md')} > /dev/null", 2)
        sh("Bash grep piped to tee allows (text unknown)", f"grep -h x {old} | tee {p('t3.md')}", 0)
        sh("Bash cat of a glyph file into a new .md blocks", f"cat {scratch}/draft.md > {p('c1.md')}", 2)
        sh("Bash from-client target allows",
           f"echo '{EM}' > {os.path.join(ws, 'Work', 'C', 'Engagements', 'X', 'from-client', 'b.md')}", 0)
        sh("Bash node_modules target allows", f"echo '{EM}' > {p('node_modules', 'pkg', 'R.md')}", 0)
        sh("Bash $VAR target is skipped", f"echo '{EM}' > \"$OUT/v.md\"", 0)
        sh("Bash backtick target is skipped", f"echo '{EM}' > `pwd`/v.md", 0)
        sh("Bash cp scratchpad draft into the tree blocks", f"cp {scratch}/draft.md {p('cp1.md')}", 2)
        sh("Bash cp into a directory destination blocks", f"cp {scratch}/draft.md {p('dest')}/", 2)
        sh("Bash cp a clean source allows", f"cp {scratch}/clean.md {p('cp2.md')}", 0)
        Path(own, "twin.md").write_text(Path(old).read_text())
        sh("Bash cp over a file holding the same glyphs allows (net-new only)", f"cp {old} {p('twin.md')}", 0)
        sh("Bash cp a governed glyph file to a new file blocks (as a Write would)", f"cp {old} {p('copy.md')}", 2)
        sh("Bash cp extensionless source to .md blocks", f"cp {scratch}/notes {p('cp3.md')}", 2)
        sh("Bash mv scratchpad draft into the tree blocks", f"mv {scratch}/draft.md {p('mv1.md')}", 2)
        sh("Bash mv a governed file to archive allows (relocation)", f"mv {old} {p('archive', 'old.md')}", 0)
        sh("Bash ln is not gated", f"ln -s {scratch}/notes {p('ln1.md')}", 0)
        sh("Bash python write is not gated (documented residual)",
           f"python3 -c \"open('{p('py1.md')}', 'w').write('x {EM}')\"", 0)
        sh("Bash with no prose extension allows", f"echo '{EM}' > {p('x.log')}", 0)
        sh("Bash missing parser fails open", f"echo '{EM}' > {p('mp.md')}", 0,
           overrides={"PARSER_FILE": "no-such-parser.sh"})
        sh("Bash bypass env allows", f"echo '{EM}' > {p('bp.md')}", 0, extra_env={BYPASS: "1"})
        grant(p("bg.md"))
        sh("Bash grant for the target allows once", f"echo '{EM}' > {p('bg.md')}", 0)
        sh("Bash grant is single use", f"echo '{EM}' > {p('bg.md')}", 2)
        grant(p("bg3.md"))
        sh("Bash grant covers its target only; the next target blocks",
           f"echo '{EM}' > {p('bg3.md')} && echo '{EM}' > {p('bg4.md')}", 2)
        sh("Bash block survives a crashing emitter", f"echo '{EM}' > {p('cr.md')}", 2,
           extra_env={"WITNESS_EMIT": crash})

        inbox = os.path.join(tmp, "witness-inbox")
        events = []
        for f in sorted(Path(inbox).glob("*.jsonl")) if os.path.isdir(inbox) else []:
            events += [json.loads(ln) for ln in f.read_text().splitlines() if ln.strip()]
        mine = [e for e in events if e.get("attributes", {}).get("caller") == "hook:" + HOOK_NAME]
        blocked = [e for e in mine if e["attributes"].get("outcome") == "blocked"]
        want = sum(1 for r in results if r[2] == 2) - 2  # the two crashing-emitter blocks record nothing
        results.append((len(blocked) == want, "witness: one blocked hook.fire per block", want, len(blocked), inbox))
        kinds = {e["attributes"].get("kind") for e in blocked if e["attributes"].get("tool") == "Bash"}
        results.append(({"redirect", "tee", "dest"} <= kinds, "witness: Bash blocks carry the write kind",
                         "redirect,tee,dest", ",".join(sorted(k or "-" for k in kinds)), ""))
        granted = [e for e in mine if e["attributes"].get("decision") == "grant"]
        results.append((len(granted) == 3, "witness: one event per grant use", 3, len(granted), ""))
        errors = [e for e in mine if e["attributes"].get("outcome") == "error"]
        results.append((len(errors) == 2, "witness: one error event per fail-open", 2, len(errors), ""))
        leaked = [e for e in mine if tmp in json.dumps(e) or EM in json.dumps(e, ensure_ascii=False)]
        results.append((not leaked, "witness: no path or file text in any event", 0, len(leaked), ""))
    finally:
        WORKSPACES, GRANT_FILE = real_ws, real_grant
        subprocess.run(["rm", "-rf", tmp], timeout=30)

    bad = 0
    for ok, label, want, got, detail in results:
        bad += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL'} {label}: want={want} got={got} :: {detail}")
    print(f"selftest {len(results) - bad}/{len(results)}")
    return 0 if bad == 0 else 1


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    started = time.perf_counter()
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return 0
        return _handle(json.loads(raw), started)
    except Exception as e:  # fail open, always
        _log("logs/file-glyph-lint.log", f"ERROR fail-open {type(e).__name__}: {e}")
        _emit("error", started, decision="fail-open", error=type(e).__name__)
        return 0


if __name__ == "__main__":
    sys.exit(main())
