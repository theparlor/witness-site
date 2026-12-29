#!/usr/bin/env python3
# block_tail.py: a helper of the hooks here, carried by the session kit.
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/block_tail.py, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.
"""block_tail: the last two lines of every blocking hook's message.

Every hook that can stop an action ends its block message with two lines:

    Owner: <absolute path of the document that owns the rule>
    What to do: <one plain sentence>

The owner path is computed at run time from the workspaces root (WORKSPACES_ROOT when set,
otherwise the home folder plus Workspaces), never written into a hook as a literal. The tail is
appended only: the message a hook already gave is left exactly as it was, and the helper never
changes whether a hook blocks. Any failure here returns the message unchanged (fail open on the
tail, never on the block).

Use from Python:
    import block_tail
    message = block_tail.with_tail(message, "Core/frameworks/intent/spec/x.md", "Do the thing.")

Use from shell (the hook has its own message on stdin or already printed):
    printf '%s' "$JSON" | python3 block_tail.py json OWNER_REL "What to do sentence."   # JSON in, JSON out
    python3 block_tail.py text OWNER_REL "What to do sentence." >&2                      # the two lines

Rule: .context/RULES-INDEX.md (every hook, the document that owns its rule, blocks or advises).
Test: hooks/tests/test_block_message_tail.py
"""
import json
import os
import sys

_GLYPHS = tuple(chr(c) for c in (0x2014, 0x2013, 0x2192, 0x2026))


def workspaces_root(env=None) -> str:
    env = os.environ if env is None else env
    root = env.get("WORKSPACES_ROOT") or ""
    if not root:
        home = env.get("HOME") or os.path.expanduser("~")
        root = os.path.join(home, "Workspaces")
    return root.rstrip("/")


def owner_path(owner_rel: str, env=None) -> str:
    return workspaces_root(env) + "/" + owner_rel.lstrip("/")


def _clean(what: str) -> str:
    what = " ".join(str(what).split())
    for g in _GLYPHS:
        what = what.replace(g, "-")
    return what


def lines(owner_rel: str, what: str, env=None) -> str:
    """The two tail lines, no leading or trailing newline."""
    return "Owner: " + owner_path(owner_rel, env) + "\nWhat to do: " + _clean(what)


def tail(owner_rel: str, what: str, env=None) -> str:
    """Tail to append to a message: a newline then the two lines."""
    return "\n" + lines(owner_rel, what, env)


def with_tail(message: str, owner_rel: str, what: str, env=None) -> str:
    try:
        return str(message).rstrip() + tail(owner_rel, what, env)
    except Exception:
        return str(message)


def _json_with_tail(raw: str, owner_rel: str, what: str) -> str:
    obj = json.loads(raw)
    t = tail(owner_rel, what)
    done = False
    if isinstance(obj, dict):
        if isinstance(obj.get("reason"), str):
            obj["reason"] = obj["reason"].rstrip() + t
            done = True
        hso = obj.get("hookSpecificOutput")
        if isinstance(hso, dict) and isinstance(hso.get("permissionDecisionReason"), str):
            hso["permissionDecisionReason"] = hso["permissionDecisionReason"].rstrip() + t
            done = True
    if not done:
        return raw
    return json.dumps(obj, ensure_ascii=False)


def main(argv) -> int:
    if len(argv) < 4 or argv[1] not in ("text", "json"):
        sys.stderr.write("usage: block_tail.py text|json OWNER_REL WHAT\n")
        return 0
    mode, owner_rel, what = argv[1], argv[2], argv[3]
    if mode == "text":
        sys.stdout.write(lines(owner_rel, what) + "\n")
        return 0
    raw = sys.stdin.read()
    try:
        out = _json_with_tail(raw, owner_rel, what)
    except Exception:
        out = raw
    sys.stdout.write(out if out.endswith("\n") else out + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception:
        sys.exit(0)
