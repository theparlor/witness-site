# hook_witness.py: a helper of the hooks here, carried by the session kit.
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/hook_witness.py, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.
"""Python face of the hook reporting calls in witness_source_index (drift audit move 1).

hook_fire(name) counts one run in ~/.claude/state/hook-fires/<UTC day>.log (HOOK_FIRE_DIR
overrides), one O_APPEND line, no lock needed. hook_catch(...) hands a block, deny, warn or
inject to witness_source_index.hook_catch, loaded only then, so a hook that does not catch
pays for this small module alone. Hooks in other repos load this file by its absolute path
($HOOK_WITNESS_DIR, else ~/Workspaces/Core/frameworks/intent/hooks) behind a guard that does
nothing when it is missing or broken. witness_source_index.hook_fire delegates here, so there is
one counter writer. hook_run(...) appends one run record (ts, hook, event, decision, check,
session) to ~/.claude/logs/hook-runs/<UTC day>.jsonl, for hooks that otherwise leave no line
with a time and a session (read by the harness challenge pack's hook_fires.py). All calls are
fail-open and silent: they never raise and never print.
"""
import os
import re
import time

_T0 = time.time()


def hook_fire_dir():
    return os.environ.get("HOOK_FIRE_DIR") or os.path.join(
        os.environ.get("HOME") or os.path.expanduser("~"), ".claude", "state", "hook-fires")


def hook_fire(name):
    """Count one run of hook name in today's counter file. Never raises."""
    try:
        tok = re.sub(r"[^a-z0-9_.-]+", "-", str(name or "").strip().lower()).strip("-.")[:64]
        if not tok:
            return False
        folder = hook_fire_dir()
        path = os.path.join(folder, time.strftime("%Y-%m-%d", time.gmtime()) + ".log")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        try:
            fd = os.open(path, flags, 0o644)
        except FileNotFoundError:
            os.makedirs(folder, exist_ok=True)
            fd = os.open(path, flags, 0o644)
        try:
            os.write(fd, (tok + "\n").encode())
        finally:
            os.close(fd)
        return True
    except Exception:
        return False


RUN_DECISIONS = ("run", "block", "deny", "warn", "inject")
_RUN_EVENT_RE = re.compile(r"[^A-Za-z0-9]+")
_RUN_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def hook_run_dir():
    return os.environ.get("HOOK_RUN_DIR") or os.path.join(
        os.environ.get("HOME") or os.path.expanduser("~"), ".claude", "logs", "hook-runs")


def hook_run(name, hook_event, decision="run", check="invoked", session_id=None, payload=None):
    """Append one run record for hook name to ~/.claude/logs/hook-runs/<UTC day>.jsonl (HOOK_RUN_DIR
    overrides): one JSON line, ts, hook, event, decision, check, session. decision is run for an
    invocation, else block, deny, warn or inject for a fire; check is a short code. The session id
    comes from the argument, else payload["session_id"], else CLAUDE_CODE_SESSION_ID. Never any
    prompt, reply, tool input or path. One O_APPEND write; never raises, never prints."""
    try:
        tok = re.sub(r"[^a-z0-9_.-]+", "-", str(name or "").strip().lower()).strip("-.")[:64]
        if not tok:
            return False
        dec = decision if decision in RUN_DECISIONS else "warn"
        chk = re.sub(r"[^a-z0-9_.-]+", "-", str(check or "").strip().lower()).strip("-.")[:48] or "unspecified"
        ev = _RUN_EVENT_RE.sub("", str(hook_event or ""))[:32] or "unknown"
        sid = session_id
        if not sid and isinstance(payload, dict):
            sid = payload.get("session_id")
        if not sid:
            sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
        sid = sid if isinstance(sid, str) and _RUN_SID_RE.match(sid) else None
        now = time.gmtime()
        line = '{"ts":"%s","hook":"%s","event":"%s","decision":"%s","check":"%s","session":%s}\n' % (
            time.strftime("%Y-%m-%dT%H:%M:%SZ", now), tok, ev, dec, chk, ('"%s"' % sid) if sid else "null")
        folder = hook_run_dir()
        path = os.path.join(folder, time.strftime("%Y-%m-%d", now) + ".jsonl")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        try:
            fd = os.open(path, flags, 0o644)
        except FileNotFoundError:
            os.makedirs(folder, exist_ok=True)
            fd = os.open(path, flags, 0o644)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
        return True
    except BaseException:
        return False


def hook_catch(name, hook_event, catch, reason, session_id=None, payload=None, started=None):
    """Report one catch as a hook.catch Witness event. Never raises, never prints. The big module
    is loaded by its file path, so a hook in another repo gets no new entry on sys.path."""
    try:
        import sys
        wsi = sys.modules.get("witness_source_index")
        if wsi is None:
            import importlib.util
            path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "witness_source_index.py")
            spec = importlib.util.spec_from_file_location("witness_source_index", path)
            wsi = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(wsi)
            sys.modules["witness_source_index"] = wsi  # a second catch in the same run reuses it
        return wsi.hook_catch(name, hook_event, catch, reason, session_id=session_id,
                              payload=payload, started=started if started is not None else _T0)
    except BaseException:
        return False
