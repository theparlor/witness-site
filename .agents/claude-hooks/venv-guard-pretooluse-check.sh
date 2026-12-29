#!/usr/bin/env python3
# venv-guard-pretooluse-check.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: memory/feedback_use_project_venv.md
# Managed copy of $HOME/.claude/hooks/venv-guard-pretooluse-check.sh, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


_hw = None


def _hw_catch(*a, **k):  # Witness (drift audit move 1): report one catch. Fail-open, silent.
    try:
        return _hw.hook_catch(*a, **k) if _hw is not None else None
    except BaseException:
        return None


if __name__ == "__main__":  # Witness: count this run (not an import). Helper missing or broken: nothing.
    try:
        import contextlib as _hwc, importlib.util as _hwu, io as _hwio, os as _hwos
        with _hwc.redirect_stdout(_hwio.StringIO()), _hwc.redirect_stderr(_hwio.StringIO()):
            _hws = _hwu.spec_from_file_location("hook_witness", _hwos.path.join(
                _hwos.environ.get("HOOK_WITNESS_DIR") or _hwos.path.join(
                    _hwos.environ.get("HOME") or _hwos.path.expanduser("~"), "Workspaces", "Core",
                    "frameworks", "intent", "hooks"), "hook_witness.py"))
            _hw = _hwu.module_from_spec(_hws)
            _hws.loader.exec_module(_hw)
            _hw.hook_fire("venv-guard-pretooluse-check")
    except BaseException:
        _hw = None

BYPASS = "VENV_GUARD_BYPASSED"


def _log(msg: str) -> None:
    try:
        d = Path.home() / ".claude" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (d / "venv-guard.log").open("a") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _strip_heredocs(cmd: str) -> str:
    """Remove heredoc BODIES from the command text before matching.

    The line carrying `<<MARKER` is kept (its command tokens are real); every
    line up to and including the terminator line is dropped. Over-stripping
    only under-blocks, which matches the hook's fail-open posture.
    """
    out = []
    term = None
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


def _find_venv(start_dir: str):
    """Walk up from start_dir looking for a sibling .venv. Stop at home, fs root,
    or one level above a repo root (.git). Returns the .venv path or None."""
    home = os.path.realpath(os.path.expanduser("~"))
    try:
        cur = os.path.realpath(start_dir)
    except Exception:
        return None
    for _ in range(12):  # bounded walk
        venv = os.path.join(cur, ".venv")
        if os.path.isdir(venv):
            return venv
        if os.path.isdir(os.path.join(cur, ".git")):
            return None  # reached repo root with no .venv above the target
        parent = os.path.dirname(cur)
        if parent == cur or cur == home or len(parent) < len(home):
            return None
        cur = parent
    return None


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

    # Documented bypass, inline form: an env prefix on the user command never
    # reaches this hook's own environment; honor the marker in the command
    # string itself (logged, same as the env-var form).
    if re.search(r"\bVENV_GUARD_BYPASSED=1\b", cmd):
        _log(f"BYPASS-inline cmd={cmd[:120]!r}")
        return 0

    # Heredoc bodies are data, not command tokens: never match inside them.
    cmd = _strip_heredocs(cmd)

    # Already in a venv / managed env: allow.
    if re.search(r"\.venv|/venv/|virtualenv|VIRTUAL_ENV=", cmd):
        return 0
    if re.search(r"(?:^|[;&|]\s*|\b)(?:source|\.)\s+\S*/?activate\b", cmd):
        return 0
    if re.search(r"(?:^|[\s;&|])(?:conda|uv|pipx|poetry|hatch|pdm|tox)\b", cmd):
        return 0

    # Trigger ONLY on pytest or running a .py FILE (never -c / - / bare python),
    # and ONLY when the interpreter token is in COMMAND POSITION: at the start
    # of the command (or a line), right after ; & | ( { ` , or reached through
    # wrapper commands (env/sudo/command/exec/nohup/time/timeout/xargs/nice/
    # stdbuf/caffeinate), their flags, numeric args (timeout 30), or VAR=val
    # assignment prefixes. Tokens that merely APPEAR in the text (filenames
    # (pytest.ini), grep patterns, echo/quoted text) are arguments to OTHER
    # commands and must never fire (2026-07-19 false positive: `sed ...; grep ...;
    # ls pytest.ini pyproject.toml setup.cfg` blocked as "bare python").
    _CMDPOS = (
        r"(?:^|[;&|({`])\s*"
        r"(?:(?:sudo|env|command|exec|nohup|time|timeout|xargs|nice|stdbuf|caffeinate)\s+"
        r"|-\S+\s+"
        r"|\d+[smh]?\s+"
        r"|[A-Za-z_][A-Za-z0-9_]*=\S*\s+"
        r")*"
    )
    # Bare `python`/`python3[.x]`, or an explicit non-venv path to one
    # (/usr/bin/python3); venv paths were already allowed above.
    _PYBIN = r"(?:[^-\s\"';|&(){}`]\S*/)?python3?(?:\.\d+)?"
    _END = r"(?=\s|$|[;&|)])"  # token must END here: `pytest.ini` is not `pytest`
    runs_pytest = bool(re.search(_CMDPOS + r"(?:pytest|py\.test)" + _END, cmd, re.M)) or \
        bool(re.search(_CMDPOS + _PYBIN + r"\s+(?:-\S+\s+)*-m\s+pytest" + _END, cmd, re.M))
    pyfile_m = re.search(_CMDPOS + _PYBIN + r"\s+(?:-[A-Za-z]\S*\s+)*([^\s\"';|&()-]\S*\.py)\b", cmd, re.M)
    if not (runs_pytest or pyfile_m):
        return 0

    # Resolve candidate dir(s) for the venv walk.
    cands = []
    if pyfile_m:
        tgt = pyfile_m.group(1)
        if os.path.isabs(tgt):
            cands.append(os.path.dirname(tgt))
    cwd = payload.get("cwd")
    if cwd:
        cands.append(cwd)
    m = re.search(r"\bcd\s+([^\s;&|]+)", cmd)  # leading `cd <path> && ...`
    if m:
        cands.append(m.group(1).strip("\"'"))
    for tok in re.findall(r"/[^\s\"';|&()]+", cmd):  # any absolute path token
        cands.append(tok if os.path.isdir(tok) else os.path.dirname(tok))

    venv = None
    for d in cands:
        d = os.path.expanduser(d)
        if not os.path.isabs(d):
            continue
        venv = _find_venv(d)
        if venv:
            break
    if not venv:
        return 0  # no nearby component venv: not a project-python run, allow

    vpy = os.path.join(venv, "bin", "python")
    _hw_catch("venv-guard-pretooluse-check", "PreToolUse", "block", "bare-system-python", payload=payload)
    _log(f"BLOCK cmd={cmd[:120]!r} venv={venv}")
    print(
        "\n".join([
            "",
            "BLOCKED: venv-guard: bare system python on project code/tests",
            "",
            f"  A component venv exists: {venv}",
            f"  System python lacks its deps: you'll get false ModuleNotFoundError.",
            "",
            f"  Use the component interpreter instead, e.g.:",
            f"    {vpy} -m pytest ...",
            f"    {vpy} <script>.py",
            "",
            "  (A ModuleNotFound from system python is the WRONG interpreter, not a broken build.)",
            "",
            "  Bypass only if you deliberately need system python:",
            "    VENV_GUARD_BYPASSED=1 <retry-command>",
            "",
            "  Memory: feedback_use_project_venv.md",
            "",
        ]),
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
