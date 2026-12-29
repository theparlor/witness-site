#!/usr/bin/env python3
# workflow_model_gate.py: a helper of the hooks here, carried by the session kit.
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/workflow_model_gate.py, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.
"""workflow_model_gate.py: find every agent() dispatch in a Workflow script that names no model.

Imported by workflow-agent-model-gate.sh (the PreToolUse hook beside it), and runnable as a
scanner over scripts on disk:

    python3 workflow_model_gate.py scan <script.js> [<script.js> ...]

Why. A Workflow script's agent(prompt, opts) call with no opts.model inherits the session's
main-loop model. On 2026-11-10 a session on Fable ran two scripts that way, so page checks,
package scans and slide reviews all ran on Fable, and its weekly allowance went from 0 to 100
percent in about four hours. Brien's rule: the right model for the right problem, chosen by fit,
not budget. Code cannot judge fit; this module makes the choice visible at each dispatch and holds
Fable to the suitability rubric's bar of two or more criteria.

How it reads. A JavaScript lexer good enough for workflow scripts (strings, template literals with
nested substitutions, comments, regex literals told from division by the token before them, with a
fall back to division when a regex would cross a line end, unicode-escaped identifiers), bracket
matching, and a small reader for call arguments and object literals. No JavaScript runtime is
needed, so it runs on every machine, Legatus included (Python 3.9 and up, standard library only).

The policy, for each agent() call site:
  - no options, or options with no model key: refused (no-model)
  - model undefined, null, void 0, '', 'inherit' or 'default': refused (model-none)
  - a model string this gate does not know, such as 'sonet': refused (unknown-model)
  - options it cannot see (a function parameter, a call result, a spread of either, a computed
    key, spread arguments): refused (unverifiable); the fix is to write model: at the call
  - properties are read in order, as JavaScript applies them: a spread or computed key the gate
    cannot see AFTER model: may replace it, so it is refused (put model last); a getter or method
    named model is refused; cond ? { model: 'a' } : { model: 'b' } passes when both branches choose
  - 'haiku', 'sonnet', 'opus', 'fable' or a claude-* id, as a literal or a const: accepted
  - model: args.model (any plain args.a.b path): looked up in the args this Workflow call passes;
    unset there, the agent inherits, so it is refused (model-none)
  - model: a && 'x' (no || or ?? fallback): refused, because a false left side leaves model unset
  - another dynamic value, such as t.model from a routing table: accepted (see limits)
For the script as a whole:
  - agent used as a value (aliased, passed to pipeline, destructured, .call or .apply, eval or
    new Function, a local function named agent): refused (indirect)
  - each string that names Fable as a model, outside the meta block, needs a fit comment
    (// fit: or /* fit: */) naming two or more rubric criteria, on its own line, the line above,
    inside the agent() call that holds it, or on the line above that call: refused otherwise
    (fable-no-fit, fable-weak-fit)
  - a Fable model in the Workflow args needs a valid fit comment somewhere in the script
    (args-fable-no-fit)
  - workflow({ scriptPath: '...' }) and workflow('name') children are read and checked the same
    way; one the gate cannot resolve is a warning, never a refusal
A script the lexer cannot read raises ParseError, and the hook fails open with a logged warning.

Rubric criteria a fit comment can name (reference_fable_suitability_rubric.md):
  long-horizon, whole-corpus, novel-synthesis, adversarial, cost-of-error. Blast radius is the
  rubric's multiplier on cost-of-error, so naming it counts as cost-of-error, not a second one.

Known limits, stated rather than hidden:
  - a dynamic model value other than a plain args path is trusted; if t.model is missing at run
    time that agent inherits, and so does a wrapper (p, model) => agent(p, { model }) called
    without one
  - the gate prevents accidents, not deliberate evasion: a model name assembled at run time from
    pieces ('fa' + 'ble', a template substitution) is trusted like any dynamic value, so it escapes
    the Fable fit rule; every fire's tiers land in Witness, where such a run shows up
  - scopes are not analyzed: a parameter that shadows a const of the same name reads as the const
  - a mutation after the literal (opts.model = 'x') is not seen, so that call is refused; the
    fix is to put model in the literal
  - built-in workflows live inside the CLI binary and cannot be read
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Set, Tuple

GUARD = "workflow-agent-model-gate"
MAX_DEPTH = 2          # a workflow() child may not nest again (the runtime refuses it); 2 is slack
# Whole-source rule (2026-11-14): a script is read whole. This is a memory guard far above any real
# script (the largest saved one is tens of KB; 8 MiB is 100 times that); a script over it fails open and the wrapper logs and
# reports it to Witness (reason=too-large, with the size and the limit).
MAX_BYTES = 8 * 1024 * 1024  # about 7 s to analyze, inside the 10 s registered timeout


class ParseError(Exception):
    """The script is not JavaScript this lexer can read."""


# ----------------------------------------------------------------------------- tokens

@dataclass
class Tok:
    kind: str   # id num str tpl tpl_head tpl_mid tpl_tail regex punc
    value: str  # identifier name (escapes decoded), punctuator, decoded string, raw template text
    line: int
    pos: int = 0  # offset of the token's first character in the script


# Keywords a regex literal may follow. Not `of`: in valid code a regex never follows it (a RegExp
# is not iterable), and a variable named `of` followed by division must stay division (a misread
# regex there swallowed a same-line dispatch in the adversarial pass of 2026-11-10).
_KEYWORDS_BEFORE_EXPR = frozenset(
    "return typeof instanceof in new delete void throw case do else yield await export default "
    "extends".split())
_GLOBALS = frozenset(("globalThis", "window", "self", "this", "global"))
_PUNCT4 = (">>>=",)
_PUNCT3 = ("...", "===", "!==", "**=", "<<=", ">>=", ">>>", "&&=", "||=", "??=")
_PUNCT2 = ("=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=",
           "/=", "%=", "&=", "|=", "^=", "**", "<<", ">>")
_PUNCT1 = frozenset("{}()[];,<>+-*/%&|^!~?:=.@")
_SPACE = frozenset(" \t\f\v ﻿  ")
_ID_ASCII = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUM = re.compile(r"0[xXoObB][0-9a-fA-F_]+n?|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d[\d_]*)?n?")
_PLAIN = {"'": re.compile(r"[^'\\\n]*"), '"': re.compile(r'[^"\\\n]*')}
_TPL_PLAIN = re.compile(r"[^`\\$\n]*")
_SIMPLE_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _decode_u(s: str, j: int, line: int) -> Tuple[str, int]:
    """Decode the \\uXXXX or \\u{X...} escape at s[j]; return (char, index after it)."""
    if s[j + 2:j + 3] == "{":
        end = s.find("}", j + 3)
        digits = s[j + 3:end] if end > 0 else ""
        nxt = end + 1
    else:
        digits = s[j + 2:j + 6]
        nxt = j + 6
    if not digits or len(digits) > 6 or any(c not in "0123456789abcdefABCDEF" for c in digits):
        raise ParseError(f"line {line}: bad unicode escape")
    try:
        return chr(int(digits, 16)), nxt
    except (ValueError, OverflowError):
        raise ParseError(f"line {line}: bad unicode escape")


def _is_id_start(c: str) -> bool:
    return c.isalpha() or c in "_$"


def _scan_ident(s: str, i: int, line: int) -> Tuple[int, str]:
    m = _ID_ASCII.match(s, i)
    if m and (m.end() >= len(s) or (s[m.end()] != "\\" and s[m.end()] < "\x80")):
        return m.end(), m.group()
    out: List[str] = []
    j = i
    if s[j] == "#":
        out.append("#")
        j += 1
    first = True
    n = len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            if s[j + 1:j + 2] != "u":
                raise ParseError(f"line {line}: stray backslash")
            ch, j = _decode_u(s, j, line)
            out.append(ch)
            first = False
            continue
        if (_is_id_start(c) if first else (c.isalnum() or c in "_$‌‍")):
            out.append(c)
            j += 1
            first = False
            continue
        break
    if not out or out == ["#"]:
        raise ParseError(f"line {line}: unexpected character {s[i]!r}")
    return j, "".join(out)


def _scan_string(s: str, i: int, q: str, line: int) -> Tuple[int, str, int]:
    """(index after the closing quote, decoded value, newlines inside)."""
    plain = _PLAIN[q]
    j = i + 1
    out: List[str] = []
    nl = 0
    n = len(s)
    while True:
        m = plain.match(s, j)
        out.append(m.group())
        j = m.end()
        if j >= n:
            raise ParseError(f"line {line}: unterminated string")
        c = s[j]
        if c == q:
            return j + 1, "".join(out), nl
        if c == "\n":
            raise ParseError(f"line {line}: unterminated string")
        e = s[j + 1:j + 2]
        if e == "\n":
            nl += 1
            j += 2
        elif e == "u":
            ch, j = _decode_u(s, j, line + nl)
            out.append(ch)
        elif e == "x" and re.match(r"[0-9a-fA-F]{2}", s[j + 2:j + 4]):
            out.append(chr(int(s[j + 2:j + 4], 16)))
            j += 4
        else:
            out.append(_SIMPLE_ESC.get(e, e))
            j += 2


def _scan_regex(s: str, i: int) -> Optional[int]:
    """Index after a regex literal starting at s[i], or None when no closing slash comes before the
    line ends (then the slash was a division and the caller reads it as one)."""
    j = i + 1
    n = len(s)
    in_class = False
    while j < n:
        c = s[j]
        if c == "\n":
            return None
        if c == "\\":
            j += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "/":
            j += 1
            while j < n and (s[j].isalnum() or s[j] in "_$"):
                j += 1
            return j
        j += 1
    return None


def _regex_allowed(toks: List[Tok]) -> bool:
    if not toks:
        return True
    t = toks[-1]
    if t.kind in ("num", "str", "tpl", "tpl_tail", "regex"):
        return False
    if t.kind == "id":
        if t.value in _KEYWORDS_BEFORE_EXPR:
            # a property named like a keyword (x.return) is a value, so a slash after it divides
            return not (len(toks) >= 2 and toks[-2].kind == "punc" and toks[-2].value in (".", "?."))
        return False
    if t.kind == "punc":
        return t.value not in (")", "]", "}", "++", "--")
    return True  # tpl_head, tpl_mid: the start of a substitution expression


def _scan_template(s: str, i: int, line: int, toks: List[Tok], braces: List[str], head: bool) -> Tuple[int, int]:
    """Read template text from s[i] (just after a backtick or a substitution's closing brace)."""
    n = len(s)
    start, start_line = i, line
    j = i
    while j < n:
        m = _TPL_PLAIN.match(s, j)
        j = m.end()
        if j >= n:
            break
        c = s[j]
        if c == "\n":
            line += 1
            j += 1
        elif c == "\\":
            if s[j + 1:j + 2] == "\n":
                line += 1
            j += 2
        elif c == "`":
            toks.append(Tok("tpl" if head else "tpl_tail", s[start:j], start_line, start - 1))
            return j + 1, line
        elif c == "$" and s[j + 1:j + 2] == "{":
            toks.append(Tok("tpl_head" if head else "tpl_mid", s[start:j], start_line, start - 1))
            braces.append("`")
            return j + 2, line
        else:  # a lone dollar sign
            j += 1
    raise ParseError(f"line {start_line}: unterminated template literal")


def lex(text: str) -> Tuple[List[Tok], List[Tuple[int, int, str]]]:
    """Tokens (comments left out) and comments as (first line, last line, text)."""
    s = text
    n = len(s)
    i = 0
    line = 1
    toks: List[Tok] = []
    comments: List[Tuple[int, int, str]] = []
    braces: List[str] = []
    if s.startswith("#!"):
        j = s.find("\n")
        i = n if j < 0 else j
    while i < n:
        c = s[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in _SPACE or (c > "\x7f" and c.isspace()):
            i += 1
            continue
        if c == "/":
            nx = s[i + 1:i + 2]
            if nx == "/":
                j = s.find("\n", i)
                j = n if j < 0 else j
                comments.append((line, line, s[i:j]))
                i = j
                continue
            if nx == "*":
                j = s.find("*/", i + 2)
                if j < 0:
                    raise ParseError(f"line {line}: unterminated block comment")
                body = s[i:j + 2]
                end = line + body.count("\n")
                comments.append((line, end, body))
                line = end
                i = j + 2
                continue
            if _regex_allowed(toks):
                r = _scan_regex(s, i)
                if r is not None:
                    toks.append(Tok("regex", s[i:r], line, i))
                    i = r
                    continue
        if c == "'" or c == '"':
            j, val, nl = _scan_string(s, i, c, line)
            toks.append(Tok("str", val, line, i))
            line += nl
            i = j
            continue
        if c == "`":
            i, line = _scan_template(s, i + 1, line, toks, braces, head=True)
            continue
        if c == "}" and braces and braces[-1] == "`":
            braces.pop()
            i, line = _scan_template(s, i + 1, line, toks, braces, head=False)
            continue
        if c.isdigit() or (c == "." and s[i + 1:i + 2].isdigit()):
            m = _NUM.match(s, i)
            j = m.end() if m and m.end() > i else i + 1
            toks.append(Tok("num", s[i:j], line, i))
            i = j
            continue
        if _is_id_start(c) or c == "\\" or c == "#":
            j, name = _scan_ident(s, i, line)
            toks.append(Tok("id", name, line, i))
            i = j
            continue
        p = None
        for group in (_PUNCT4, _PUNCT3, _PUNCT2):
            for cand in group:
                if s.startswith(cand, i):
                    p = cand
                    break
            if p:
                break
        if p == "?." and s[i + 2:i + 3].isdigit():
            p = "?"  # a ? b?.5:c is a conditional, not optional chaining
        if p is None:
            if c not in _PUNCT1:
                raise ParseError(f"line {line}: unexpected character {c!r}")
            p = c
        if p == "{":
            braces.append("{")
        elif p == "}" and braces:
            braces.pop()
        toks.append(Tok("punc", p, line, i))
        i += len(p)
    if "`" in braces:
        raise ParseError("unterminated template substitution")
    return toks, comments


def _is_p(t: Optional[Tok], *values: str) -> bool:
    return t is not None and t.kind == "punc" and t.value in values


def _is_open(t: Tok) -> bool:
    return (t.kind == "punc" and t.value in ("(", "[", "{")) or t.kind == "tpl_head"


_PAIRS = {")": "(", "]": "[", "}": "{"}


def match_brackets(toks: List[Tok]) -> Tuple[List[int], List[int]]:
    """(match, parent): match[k] pairs each bracket with its partner (a template head with its
    tail); parent[k] is the innermost opener around token k, or -1."""
    match = [-1] * len(toks)
    parent = [-1] * len(toks)
    stack: List[int] = []
    for k, t in enumerate(toks):
        parent[k] = stack[-1] if stack else -1
        if _is_open(t):
            stack.append(k)
        elif t.kind == "tpl_mid":
            if not stack or toks[stack[-1]].kind != "tpl_head":
                raise ParseError(f"line {t.line}: unbalanced template substitution")
        elif t.kind == "tpl_tail":
            if not stack or toks[stack[-1]].kind != "tpl_head":
                raise ParseError(f"line {t.line}: unbalanced template substitution")
            o = stack.pop()
            match[o], match[k] = k, o
        elif t.kind == "punc" and t.value in _PAIRS:
            if not stack or not _is_p(toks[stack[-1]], _PAIRS[t.value]):
                raise ParseError(f"line {t.line}: unbalanced {t.value!r}")
            o = stack.pop()
            match[o], match[k] = k, o
    if stack:
        t = toks[stack[-1]]
        raise ParseError(f"line {t.line}: {t.value or 'template'} is never closed")
    return match, parent


def split_commas(toks: List[Tok], match: List[int], start: int, end: int) -> List[Tuple[int, int]]:
    """Ranges [s, e) between depth-zero commas in [start, end); a trailing empty range is dropped."""
    parts: List[Tuple[int, int]] = []
    s = k = start
    while k < end:
        t = toks[k]
        if _is_open(t):
            k = match[k] + 1
            continue
        if _is_p(t, ","):
            parts.append((s, k))
            s = k + 1
        k += 1
    parts.append((s, end))
    if parts[-1][0] >= parts[-1][1]:
        parts.pop()
    return parts


# ----------------------------------------------------------------------------- models and fit

_NONE_MODELS = frozenset(("", "inherit", "default", "undefined", "null", "none"))
TIERS = ("haiku", "sonnet", "opus", "fable")
# An alias or a model id: haiku, opus[1m], claude-sonnet-5-5, fable-5-2, claude-opus-4-8-20260101.
# A label that only starts like one (fable-whole-corpus) is not a model name.
_MODEL_SHAPE = re.compile(r"^(?:claude-)?(haiku|sonnet|opus|fable)(?:-\d+)*(?:\[[a-z0-9]+\])?$")
# A provider-shaped id is one token with no spaces: us.anthropic.claude-opus-4-8-v1:0, claude-sonnet-4-5@20250929.
# Prompt text that only mentions a model id has spaces and is not a model name.
_VENDOR_ID = re.compile(r"^[a-z0-9.:@-]*claude-(haiku|sonnet|opus|fable)(?:-\d+)+[a-z0-9.:@-]*$")
_CLAUDE_ID = re.compile(r"^claude-[a-z0-9][a-z0-9.\-]*(?:\[[a-z0-9]+\])?$")


def classify_model(value: str) -> str:
    """haiku, sonnet, opus or fable; other for an unrecognized claude-* id; none for a value
    that names no model; unknown for anything else."""
    v = (value or "").strip().lower()
    if v in _NONE_MODELS:
        return "none"
    m = _MODEL_SHAPE.match(v)
    if m:
        return m.group(1)
    if v == "opusplan":
        return "opus"
    m = _VENDOR_ID.match(v)
    if m:
        return m.group(1)
    if _CLAUDE_ID.match(v):
        return "other"
    return "unknown"


def is_fable(value: str) -> bool:
    return isinstance(value, str) and "fable" in value.lower() and classify_model(value) == "fable"


CRITERIA = (
    ("long-horizon", re.compile(r"long[\s_-]*horizon|multi[\s_-]*hour|long[\s_-]*running", re.I)),
    ("whole-corpus", re.compile(r"whole[\s_-]*corpus|entire[\s_-]*corpus|\b1m\b", re.I)),
    ("novel-synthesis", re.compile(r"novel[\s_-]*synthesis|hard[\s_-]*novel", re.I)),
    ("adversarial", re.compile(r"adversarial|falsif|refutation", re.I)),
    ("cost-of-error", re.compile(r"cost[\s_-]*of[\s_-]*error|weak[\s_-]*catch[\s_-]*net|"
                                 r"blast[\s_-]*radius|high[\s_-]*cost", re.I)),
)
_FIT = re.compile(r"^\s*\**\s*fit\s*:(.*)$", re.I | re.S)


def fit_criteria(reason: str) -> Set[str]:
    """The distinct rubric criteria a fit reason names."""
    return {name for name, rx in CRITERIA if rx.search(reason or "")}


def _fit_reason(comment: str) -> Optional[str]:
    body = comment[2:-2] if comment.startswith("/*") else comment[2:]
    m = _FIT.match(body)
    return m.group(1) if m else None


# ----------------------------------------------------------------------------- report

@dataclass
class Finding:
    kind: str     # no-model model-none unknown-model unverifiable indirect fable-no-fit fable-weak-fit args-fable-no-fit
    line: int
    origin: str   # '' for the script itself, a path for a child script, 'args' for the Workflow args
    detail: str
    excerpt: str = ""


@dataclass
class Report:
    calls: int = 0
    routed: int = 0
    tiers: Dict[str, int] = field(default_factory=dict)
    findings: List[Finding] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    parse_error: Optional[str] = None
    nested: int = 0

    @property
    def decision(self) -> str:
        if self.parse_error:
            return "fail-open"
        return "deny" if self.findings else "allow"

    def count(self, *kinds: str) -> int:
        return sum(1 for f in self.findings if f.kind in kinds)

    def merge(self, child: "Report") -> None:
        self.calls += child.calls
        self.routed += child.routed
        for k, v in child.tiers.items():
            self.tiers[k] = self.tiers.get(k, 0) + v
        self.findings.extend(child.findings)
        self.warnings.extend(child.warnings)
        self.nested += child.nested


@dataclass
class _Ctx:
    cwd: str
    home: str
    visited: Set[str] = field(default_factory=set)


# ----------------------------------------------------------------------------- saved workflows

def sanitize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower()).strip("-")


def saved_workflow_dirs(cwd: str, home: str) -> List[str]:
    """Where Claude Code keeps saved workflows: <project>/.claude/workflows (looked for from the
    session folder up to the root) and ~/.claude/workflows."""
    dirs: List[str] = []
    d = os.path.abspath(cwd) if cwd else ""
    while d:
        dirs.append(os.path.join(d, ".claude", "workflows"))
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    user = os.path.join(home, ".claude", "workflows")
    if user not in dirs:
        dirs.append(user)
    return dirs


_META_NAME = re.compile(r"""\bname\s*:\s*(['"`])(.*?)\1""")


def resolve_saved(name: str, cwd: str, home: str) -> Optional[str]:
    """The file a saved workflow name runs, or None (a built-in, or not on this machine)."""
    name = (name or "").strip()
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    stems = [name] + ([sanitize_name(name)] if sanitize_name(name) != name else [])
    dirs = saved_workflow_dirs(cwd, home)
    for d in dirs:
        for stem in stems:
            p = os.path.join(d, stem + ".js")
            if os.path.isfile(p):
                return p
    for d in dirs:  # a file saved under another stem whose meta.name is this name
        try:
            entries = sorted(os.listdir(d))[:200]
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".js"):
                continue
            p = os.path.join(d, entry)
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    head = fh.read(4000)
            except OSError:
                continue
            m = _META_NAME.search(head)
            if m and m.group(2) == name:
                return p
    return None


def read_text(path: str) -> Tuple[Optional[str], Optional[str]]:
    """(text, None) or (None, why)."""
    try:
        size = os.path.getsize(path)
        if size > MAX_BYTES:
            return None, f"{size} bytes, over the {MAX_BYTES} byte limit"
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(), None
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc.strerror or exc}"


def expand_path(path: str, cwd: str, home: str) -> str:
    p = path.strip()
    if p == "~" or p.startswith("~/"):
        p = home + p[1:]
    if not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    return os.path.normpath(p)


_MISSING = object()
ARGS_UNKNOWN = object()  # pass as args when the call's args are not known (the scanner over saved scripts)


def _walk_args(value, chain: List[str]):
    """The value at args.<chain> in the Workflow args, or _MISSING. A JSON-encoded string is read."""
    for name in chain:
        if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
            try:
                value = json.loads(value)
            except ValueError:
                return _MISSING
        if isinstance(value, dict) and name in value:
            value = value[name]
        else:
            return _MISSING
    return value


def _fable_paths(value, path: str = "args") -> Iterator[str]:
    if isinstance(value, str):
        if is_fable(value):
            yield path
        elif value.lstrip()[:1] in ("{", "["):  # args sent as a JSON-encoded string
            try:
                parsed = json.loads(value)
            except ValueError:
                return
            if isinstance(parsed, (dict, list)):
                yield from _fable_paths(parsed, path)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _fable_paths(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _fable_paths(v, f"{path}[{i}]")


# ----------------------------------------------------------------------------- the script

_COMPUTED = object()
_CONTINUERS = frozenset((".", "?.", "[", "(", "+", "-", "*", "/", "%", "**", "?", ":", "||", "&&", "??",
                         "==", "===", "!=", "!==", "<", ">", "<=", ">=", "|", "&", "^", "<<", ">>",
                         ">>>", "=", "=>"))


class _Script:
    def __init__(self, text: str, origin: str):
        self.text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.origin = origin
        self.lines = self.text.split("\n")
        self.line_starts = [0]
        for ln in self.lines[:-1]:
            self.line_starts.append(self.line_starts[-1] + len(ln) + 1)
        self.toks, comments = lex(self.text)
        self.match, self.parent = match_brackets(self.toks)
        self.fits: Dict[int, List[str]] = {}
        for first, last, body in comments:
            reason = _fit_reason(body)
            if reason is not None:
                for ln in range(first, last + 1):
                    self.fits.setdefault(ln, []).append(reason)
        self.meta = self._meta_span()
        self.decls: Dict[str, List[int]] = {}
        self.reassigned: Set[str] = set()
        self._index_names()

    # --- indexes

    def _meta_span(self) -> Optional[Tuple[int, int]]:
        T = self.toks
        for k in range(len(T) - 3):
            if (T[k].kind == "id" and T[k].value == "const" and T[k + 1].kind == "id"
                    and T[k + 1].value == "meta" and _is_p(T[k + 2], "=") and _is_p(T[k + 3], "{")):
                return k + 3, self.match[k + 3]
        return None

    def _in_meta(self, k: int) -> bool:
        return self.meta is not None and self.meta[0] <= k <= self.meta[1]

    def _index_names(self) -> None:
        T = self.toks
        for k in range(len(T) - 1):
            t = T[k]
            if t.kind != "id":
                continue
            prev = T[k - 1] if k else None
            if t.value in ("const", "let", "var") and T[k + 1].kind == "id" and k + 2 < len(T) and _is_p(T[k + 2], "="):
                self.decls.setdefault(T[k + 1].value, []).append(k + 3)
            elif (_is_p(T[k + 1], "=", "+=", "||=", "??=", "&&=") and not _is_p(prev, ".", "?.")
                  and not (prev is not None and prev.kind == "id" and prev.value in ("const", "let", "var"))):
                self.reassigned.add(t.value)

    def excerpt(self, line: int, pos: Optional[int] = None) -> str:
        """The source line, or on a long line the stretch around the token at pos."""
        if not 0 < line <= len(self.lines):
            return ""
        text = self.lines[line - 1]
        if pos is None or len(text.strip()) <= 110:
            return text.strip()[:110]
        col = max(0, pos - self.line_starts[line - 1])
        lo = max(0, col - 30)
        return text[lo:lo + 110].strip()

    def _is_member(self, k: int) -> bool:
        return k > 0 and _is_p(self.toks[k - 1], ".", "?.")

    # --- values

    def _initializer(self, k: int):
        """What the declaration whose initializer starts at token k holds."""
        T = self.toks
        n = len(T)
        if k >= n:
            return ("other",)
        t = T[k]
        if _is_p(t, "{"):
            end = self.match[k] + 1
        elif t.kind == "id" and t.value == "void" and k + 1 < n and T[k + 1].kind == "num":
            end = k + 2
        elif t.kind in ("str", "tpl", "id"):
            end = k + 1
        else:
            return ("other",)
        if end < n:
            nt = T[end]
            ends = (_is_p(nt, ";", ",", ")", "]", "}") or nt.kind in ("tpl_mid", "tpl_tail")
                    or (nt.line > T[end - 1].line and not (nt.kind == "punc" and nt.value in _CONTINUERS)
                        and nt.kind not in ("tpl", "tpl_head")
                        and not (nt.kind == "id" and nt.value in ("instanceof", "in"))))
            if not ends:
                return ("other",)
        if _is_p(t, "{"):
            return ("object", k, self.match[k])
        if t.kind in ("str", "tpl"):
            return ("string", t.value, k)
        if t.value in ("undefined", "null", "void"):
            return ("none",)
        return ("ident", t.value)

    def resolve(self, name: str, depth: int = 0):
        """Every initializer the name is declared with, following plain aliases; None when the name
        has no declaration this gate can read, is reassigned, or is computed."""
        if depth > 4 or name in self.reassigned:
            return None
        sites = self.decls.get(name)
        if not sites:
            return None
        out = []
        for k in sites:
            init = self._initializer(k)
            if init[0] == "ident":
                sub = self.resolve(init[1], depth + 1)
                if sub is None:
                    return None
                out.extend(sub)
            elif init[0] == "other":
                return None
            else:
                out.append(init)
        return out

    def _literal_status(self, value: str, line: int):
        tier = classify_model(value)
        if tier == "none":
            return ("none", f"model is {value!r}, which names no model, so the agent inherits")
        if tier == "unknown":
            return ("unknown", f"model {value!r} is not a model this gate knows")
        return ("model", tier, line)

    def _ident_model(self, name: str, line: int):
        inits = self.resolve(name)
        if inits and all(i[0] == "string" for i in inits):
            statuses = [self._literal_status(i[1], self.toks[i[2]].line) for i in inits]
            for st in statuses:
                if st[0] != "model":
                    return st
            return statuses[0]
        if inits and all(i[0] == "none" for i in inits):
            return ("none", f"model is {name}, which holds no model, so the agent inherits")
        return ("model", "dynamic", line)

    def value_status(self, vs: Optional[int], e: int, s: int):
        """Status of a model property whose value is tokens [vs, e); vs == s for a shorthand
        property and None for a getter or method."""
        T = self.toks
        if vs is None:
            return ("unverifiable", "a getter or method named model is not a model name; write model: '<the model "
                                    "that fits>'")
        if vs == s:
            return self._ident_model(T[s].value, T[s].line)
        while vs < e and _is_p(T[vs], "(") and self.match[vs] == e - 1:
            vs, e = vs + 1, e - 1
        if vs >= e:
            return ("missing", "the model property has no value")
        t = T[vs]
        if e - vs == 1:
            if t.kind in ("str", "tpl"):
                return self._literal_status(t.value, t.line)
            if t.kind == "id":
                if t.value in ("undefined", "null"):
                    return ("none", f"model is {t.value}, so the agent inherits")
                return self._ident_model(t.value, t.line)
            return ("unknown", f"model {t.value} is not a model name")
        if t.kind == "id" and t.value == "void":
            return ("none", "model is void, so the agent inherits")
        chain = self._args_chain(vs, e)
        if chain is not None:
            return ("args", chain, t.line)
        ops = self._top_level_ops(vs, e)
        if "&&" in ops and not ({"||", "??", "?"} & ops):
            return ("unverifiable", "model: a && 'x' leaves the model unset when a is false, so the agent inherits; "
                                    "give both branches: a ? 'x' : 'y'")
        return ("model", "dynamic", t.line)

    def _top_level_ops(self, start: int, end: int) -> Set[str]:
        """The punctuators in [start, end) outside any bracket."""
        T = self.toks
        ops: Set[str] = set()
        k = start
        while k < end:
            if _is_open(T[k]):
                k = self.match[k] + 1
                continue
            if T[k].kind == "punc":
                ops.add(T[k].value)
            k += 1
        return ops

    def _ternary(self, start: int, end: int) -> Optional[Tuple[int, int]]:
        """(question mark, its colon) of a conditional at the top level of [start, end), or None."""
        T = self.toks
        q = None
        depth = 0
        k = start
        while k < end:
            t = T[k]
            if _is_open(t):
                k = self.match[k] + 1
                continue
            if _is_p(t, "?"):
                if q is None:
                    q = k
                depth += 1
            elif _is_p(t, ":") and q is not None:
                depth -= 1
                if depth == 0:
                    return q, k
            k += 1
        return None

    def _args_chain(self, vs: int, e: int) -> Optional[List[str]]:
        """['a', 'b'] when tokens [vs, e) are exactly args.a.b (optional chaining allowed)."""
        T = self.toks
        if not (T[vs].kind == "id" and T[vs].value == "args") or e - vs < 3 or (e - vs) % 2 == 0:
            return None
        names = []
        for k in range(vs + 1, e, 2):
            if not _is_p(T[k], ".", "?.") or T[k + 1].kind != "id":
                return None
            names.append(T[k + 1].value)
        return names

    def _args_status(self, chain: List[str], line: int, args, depth: int):
        """A model read from args.<path>, checked against the args this Workflow call passes."""
        if depth > 0 or args is ARGS_UNKNOWN:
            return ("model", "dynamic", line)  # a child's args come from its parent's workflow() call
        path = "args." + ".".join(chain)
        value = _walk_args(args, chain)
        if value is _MISSING or value is None:
            return ("none", f"model comes from {path}, which this call's args do not set, so the agent inherits")
        if isinstance(value, str):
            return self._literal_status(value, line)
        return ("unknown", f"model comes from {path}, which is not a model name")

    def _prop_key(self, s: int, e: int):
        T = self.toks
        t = T[s]
        if t.kind in ("id", "str", "num", "tpl") and s + 1 < e and _is_p(T[s + 1], ":"):
            return t.value, s + 2
        if _is_p(t, "["):
            m = self.match[s]
            if m - s == 2 and T[s + 1].kind in ("str", "tpl"):
                key = T[s + 1].value
            else:
                return _COMPUTED, None
            if m + 1 < e and _is_p(T[m + 1], ":"):
                return key, m + 2
            return key, None
        if t.kind == "id" and e - s == 1:
            return t.value, s
        if t.kind == "id" and t.value in ("get", "set", "async") and s + 1 < e and T[s + 1].kind in ("id", "str"):
            return T[s + 1].value, None
        if t.kind == "id" and s + 1 < e and _is_p(T[s + 1], "("):
            return t.value, None
        return None, None

    def object_status(self, o: int, c: int, depth: int):
        """Read the properties in order, as JavaScript applies them: a later property that sets
        model replaces an earlier one, and a later property the gate cannot see may."""
        T = self.toks
        current = None    # the model as of the latest property that sets it
        unseen = None     # what came after it that may replace it
        for s, e in split_commas(T, self.match, o + 1, c):
            if _is_p(T[s], "..."):
                st = self.opts_status(s + 1, e, depth + 1)
                if st[0] in ("model", "none", "unknown", "args"):
                    current, unseen = st, None
                elif st[0] == "unverifiable":
                    unseen = "a spread the gate cannot see"
                continue  # a spread with no model leaves the model as it was
            key, vs = self._prop_key(s, e)
            if key is _COMPUTED:
                unseen = "a computed key"
            elif key == "model":
                current, unseen = self.value_status(vs, e, s), None
        if unseen is not None:
            if current is None:
                return ("unverifiable", f"{unseen} in the options may or may not set model")
            return ("unverifiable", f"{unseen} after model: may replace it; put model last, for example "
                                    "{ ...over, model: over.model || 'opus' }")
        if current is not None:
            return current
        return ("missing", "the options name no model")

    def opts_status(self, start: int, end: int, depth: int = 0):
        T = self.toks
        if depth > 6:
            return ("unverifiable", "the options nest too deep to read")
        while start < end and _is_p(T[start], "(") and self.match[start] == end - 1:
            start, end = start + 1, end - 1
        if start >= end:
            return ("missing", "the options name no model")
        t = T[start]
        if end - start == 1 and t.kind == "id":
            if t.value in ("undefined", "null"):
                return ("missing", f"the options are {t.value}")
            inits = self.resolve(t.value)
            if not inits:
                return ("unverifiable", f"{t.value} is not an object literal this gate can read "
                                        "(a parameter, a call result, or reassigned)")
            statuses = []
            for init in inits:
                if init[0] == "object":
                    statuses.append(self.object_status(init[1], init[2], depth + 1))
                elif init[0] == "none":
                    statuses.append(("missing", f"{t.value} holds no options"))
                else:
                    statuses.append(("unverifiable", f"{t.value} is not an object literal"))
            for kind in ("unverifiable", "missing", "none", "unknown"):
                for st in statuses:
                    if st[0] == kind:
                        return st
            return statuses[0]
        if t.kind == "id" and t.value == "void" and end - start == 2:
            return ("missing", "the options are void")
        if _is_p(t, "{") and self.match[start] == end - 1:
            return self.object_status(start, end - 1, depth)
        tern = self._ternary(start, end)
        if tern is not None:  # cond ? { model: 'opus' } : { model: 'sonnet' }: both branches must choose
            q, colon = tern
            branches = (self.opts_status(q + 1, colon, depth + 1), self.opts_status(colon + 1, end, depth + 1))
            for st in branches:
                if st[0] not in ("model", "args"):
                    return (st[0], f"a branch of the conditional: {st[1]}") if len(st) == 2 else st
            return branches[0]
        return ("unverifiable", "the options are an expression, not an object literal this gate can read")

    def _literal_prop(self, o: int, c: int, key_name: str) -> Optional[str]:
        T = self.toks
        for s, e in split_commas(T, self.match, o + 1, c):
            key, vs = self._prop_key(s, e)
            if key == key_name and vs is not None and vs != s and e - vs == 1 and T[vs].kind in ("str", "tpl"):
                return T[vs].value
        return None

    # --- the pass

    def _is_pattern(self, k: int) -> bool:
        """True when token k sits directly in a destructuring pattern ({...} = or const {...})."""
        o = self.parent[k]
        if o < 0 or not _is_p(self.toks[o], "{"):
            return False
        before = self.toks[o - 1] if o else None
        after = self.toks[self.match[o] + 1] if self.match[o] + 1 < len(self.toks) else None
        return ((before is not None and before.kind == "id" and before.value in ("const", "let", "var"))
                or _is_p(after, "="))

    def run(self, rep: Report, ctx: _Ctx, depth: int, args) -> None:
        T = self.toks
        n = len(T)
        spans: List[Tuple[int, int, int]] = []

        def add(kind: str, line: int, detail: str, pos: Optional[int] = None) -> None:
            rep.findings.append(Finding(kind, line, self.origin, detail, self.excerpt(line, pos)))

        def indirect(k: int, detail: str) -> None:
            add("indirect", T[k].line, detail, T[k].pos)

        def call(k: int, p: int) -> None:
            close = self.match[p]
            spans.append((k, p, close))
            rep.calls += 1
            line, pos = T[k].line, T[k].pos
            parts = split_commas(T, self.match, p + 1, close)
            if parts and _is_p(T[parts[0][0]], "..."):
                add("unverifiable", line, "agent(...) spreads its arguments, so the options cannot be seen", pos)
                return
            if len(parts) < 2:
                add("no-model", line, "agent() call names no model (no options)", pos)
                return
            s, e = parts[1]
            if _is_p(T[s], "..."):
                add("unverifiable", line, "the options are spread from an array, so they cannot be seen", pos)
                return
            st = self.opts_status(s, e)
            if st[0] == "args":
                st = self._args_status(st[1], st[2], args, depth)
            if st[0] == "model":
                rep.routed += 1
                rep.tiers[st[1]] = rep.tiers.get(st[1], 0) + 1
            elif st[0] == "missing":
                add("no-model", line, f"agent() call names no model ({st[1]})", pos)
            elif st[0] == "none":
                add("model-none", line, st[1], pos)
            elif st[0] == "unknown":
                add("unknown-model", line, st[1], pos)
            else:
                add("unverifiable", line, f"the model cannot be seen: {st[1]}", pos)

        for k, t in enumerate(T):
            if self._in_meta(k):
                continue
            prev = T[k - 1] if k else None
            nxt = T[k + 1] if k + 1 < n else None
            if t.kind == "id" and t.value == "agent":
                if _is_p(prev, ".", "?."):
                    if not (k >= 2 and T[k - 2].kind == "id" and T[k - 2].value in _GLOBALS
                            and not self._is_member(k - 2)):
                        continue  # somebody else's agent property
                elif prev is not None and prev.kind == "id" and prev.value in ("function", "class"):
                    indirect(k, "a local function named agent shadows the runtime's agent()")
                    continue
                elif _is_p(prev, "{", ","):
                    if _is_p(nxt, ":"):
                        if self._is_pattern(k):
                            indirect(k, "agent is destructured into another name, which hides its calls")
                        continue  # a property key
                    if (_is_p(nxt, "(") and self.match[k + 1] + 1 < n
                            and _is_p(T[self.match[k + 1] + 1], "{")):
                        continue  # a method named agent
                    if _is_p(nxt, "}", ","):
                        indirect(k, "agent is used as a value (a shorthand property or a destructured name)")
                        continue
                if _is_p(nxt, "("):
                    call(k, k + 1)
                elif _is_p(nxt, "?.") and k + 2 < n and _is_p(T[k + 2], "("):
                    call(k, k + 2)
                else:
                    indirect(k, "agent is used as a value, not called directly, so its calls cannot be seen")
            elif (t.kind == "str" and t.value == "agent" and _is_p(prev, "[") and _is_p(nxt, "]")
                  and k >= 2 and T[k - 2].kind == "id" and T[k - 2].value in _GLOBALS):
                after = T[k + 2] if k + 2 < n else None
                if _is_p(after, "("):
                    call(k, k + 2)
                elif _is_p(after, "?.") and k + 3 < n and _is_p(T[k + 3], "("):
                    call(k, k + 3)
                else:
                    indirect(k, "agent is used as a value, not called directly, so its calls cannot be seen")
            elif (t.kind == "id" and t.value in ("eval", "Function") and not self._is_member(k)
                  and (_is_p(nxt, "(") or (prev is not None and prev.kind == "id" and prev.value == "new"))):
                indirect(k, f"{t.value}() runs code this gate cannot read")
            elif t.kind == "id" and t.value == "workflow" and not self._is_member(k) and _is_p(nxt, "("):
                self._child(k, k + 1, rep, ctx, depth)

        # Fable: every string that names it as a model needs a fit comment near it. A string that
        # is only compared against (lane === 'fable', case 'fable':, .includes('fable')) or is a
        # property key chooses nothing and is skipped.
        for k, t in enumerate(T):
            if t.kind not in ("str", "tpl") or not is_fable(t.value) or self._in_meta(k):
                continue
            prev = T[k - 1] if k else None
            nxt = T[k + 1] if k + 1 < n else None
            if _is_p(nxt, ":") and _is_p(prev, "{", ","):
                continue
            if _is_p(prev, "===", "!==", "==", "!=") or _is_p(nxt, "===", "!==", "==", "!="):
                continue
            if prev is not None and prev.kind == "id" and prev.value == "case":
                continue
            if (_is_p(prev, "(") and k >= 3 and T[k - 2].kind == "id" and _is_p(T[k - 3], ".", "?.")
                    and T[k - 2].value in ("includes", "startsWith", "endsWith", "indexOf", "lastIndexOf")):
                continue
            verdict, best = self._fit_verdict(k, spans)
            if verdict == "none":
                add("fable-no-fit", t.line, "names Fable with no // fit: comment naming the rubric criteria that fire",
                    t.pos)
            elif verdict == "weak":
                add("fable-weak-fit", t.line,
                    f"the // fit: comment names {best} rubric criterion{'' if best == 1 else 'a'}; Fable needs two or more",
                    t.pos)

        if args is not None and depth == 0:
            paths = list(_fable_paths(args))
            if paths and not any(len(fit_criteria(r)) >= 2 for rs in self.fits.values() for r in rs):
                rep.findings.append(Finding(
                    "args-fable-no-fit", 0, "args",
                    f"args names Fable at {paths[0]}, and no // fit: comment in the script names two or more "
                    "rubric criteria"))

    def _fit_verdict(self, k: int, spans: List[Tuple[int, int, int]]) -> Tuple[str, int]:
        T = self.toks
        line = T[k].line
        reasons = list(self.fits.get(line, [])) + list(self.fits.get(line - 1, []))
        inner = None
        for a, p, close in spans:
            if p < k < close and (inner is None or p > inner[1]):
                inner = (a, p, close)
        if inner is not None:
            for ln in range(T[inner[0]].line - 1, T[inner[2]].line + 1):
                reasons.extend(self.fits.get(ln, []))
        if not reasons:
            return "none", 0
        best = max(len(fit_criteria(r)) for r in reasons)
        return ("ok" if best >= 2 else "weak"), best

    def _child(self, k: int, p: int, rep: Report, ctx: _Ctx, depth: int) -> None:
        T = self.toks
        close = self.match[p]
        line = T[k].line
        parts = split_commas(T, self.match, p + 1, close)
        if not parts:
            return
        s, e = parts[0]
        target = None
        if e - s == 1 and T[s].kind in ("str", "tpl"):
            name = T[s].value
            target = resolve_saved(name, ctx.cwd, ctx.home)
            if target is None:
                rep.warnings.append(f"line {line}: workflow('{name}') is not a saved workflow on disk (a built-in?), "
                                    "so its agents were not checked")
                return
        elif _is_p(T[s], "{") and self.match[s] == e - 1:
            sp = self._literal_prop(s, e - 1, "scriptPath")
            if sp is None:
                rep.warnings.append(f"line {line}: workflow() names no literal scriptPath, so its agents were not checked")
                return
            target = expand_path(sp, ctx.cwd, ctx.home)
        else:
            rep.warnings.append(f"line {line}: the workflow() target is computed at run time, so its agents were not checked")
            return
        if depth + 1 > MAX_DEPTH or target in ctx.visited:
            return
        ctx.visited.add(target)
        text, err = read_text(target)
        if text is None:
            rep.warnings.append(f"line {line}: could not read {target} ({err}), so its agents were not checked")
            return
        child = analyze_script(text, origin=target, _ctx=ctx, _depth=depth + 1)
        if child.parse_error:
            rep.warnings.append(f"line {line}: could not read the child script {target} ({child.parse_error}), "
                                "so its agents were not checked")
            return
        rep.nested += 1
        rep.merge(child)


def analyze_script(text: str, origin: str = "", cwd: Optional[str] = None, home: Optional[str] = None,
                   args=None, _ctx: Optional[_Ctx] = None, _depth: int = 0) -> Report:
    """Read a Workflow script and report every dispatch that does not choose its model."""
    rep = Report()
    ctx = _ctx or _Ctx(cwd or os.getcwd(), home or os.path.expanduser("~"))
    try:
        script = _Script(text, origin)
        script.run(rep, ctx, _depth, args)
    except ParseError as exc:
        rep.parse_error = str(exc)
    except RecursionError:
        rep.parse_error = "the script nests too deep to read"
    rep.findings.sort(key=lambda f: (f.origin not in ("",), f.origin == "args", f.origin, f.line))
    return rep


# ----------------------------------------------------------------------------- the refusal

FIT_TABLE = """Fit table, one choice per agent() call (by fit, not budget):
  a script            when a script can do it (a grep, a count, a format or link check), run the script; dispatch nothing
  'claude-haiku-4-5'  Haiku 4.5: short checks whose result a script or schema verifies (classification, triage,
                      link and format checks, short field extraction). Pin the id: the bare 'haiku' alias follows the newest Haiku.
  'sonnet'            Sonnet 5.5: structured extraction, digests, verbatim quote work, specified edits
  'opus'              Opus 5.5: judgment (design, review verdicts, diagnosis, coordination and judge seats)
  'fable'             Fable only when two or more rubric criteria fire, marked on the call, for example
                      // fit: whole-corpus, novel-synthesis
                      criteria: long-horizon, whole-corpus, novel-synthesis, adversarial, cost-of-error"""

HOW_TO = """How to comply, one edit per call: add model to the options object at the call, for example
  agent(prompt, { label: 'verify', schema: VERDICT, model: 'claude-haiku-4-5' })
A model from a routing table (model: t.model) or a const counts. Options this gate cannot see (a function
parameter, a call result, a spread of either) do not: write model: in the object literal at the call.
This machine's rule overrides the Workflow guidance to omit model. Canon: memory files
feedback_explicit_model_routing_on_artifacts.md and reference_fable_suitability_rubric.md."""


def refusal_text(rep: Report, resume: bool = False, limit: int = 25) -> str:
    n = len(rep.findings)
    lines = [
        f"Refused by {GUARD}: {n} dispatch problem{'' if n == 1 else 's'} in this Workflow script "
        f"({rep.calls} agent() call{'' if rep.calls == 1 else 's'} found, {rep.routed} with a model chosen). "
        "An agent() call with no model inherits this session's model whatever its problem; on 2026-11-10 that "
        "sent page checks and slide reviews to Fable and spent its weekly allowance in four hours.",
        "",
    ]
    for f in rep.findings[:limit]:
        if f.origin == "args":
            where = "args"
        elif f.origin:
            where = f"{f.origin} line {f.line}"
        else:
            where = f"line {f.line}"
        lines.append(f"  {where}: {f.detail}")
        if f.excerpt:
            lines.append(f"      {f.excerpt}")
    if n > limit:
        lines.append(f"  and {n - limit} more")
    if rep.warnings:
        lines.append("")
        lines.append("Not checked (warnings, not refusals):")
        lines.extend(f"  {w}" for w in rep.warnings[:5])
    lines += ["", FIT_TABLE, "", HOW_TO]
    if resume:
        lines += ["", "This is a resume: changing a call's options (adding model) re-runs that call live instead "
                      "of returning its cached result. That is the cost of routing a script written before this gate."]
    lines += ["", f"(guard: {GUARD})"]
    return "\n".join(lines)


# ----------------------------------------------------------------------------- scanner

def _scan(paths: List[str]) -> int:
    totals = Report()
    failed = 0
    for path in paths:
        text, err = read_text(path)
        if text is None:
            print(f"unreadable  {path}  {err}")
            failed += 1
            continue
        rep = analyze_script(text, origin="", cwd=os.path.dirname(os.path.abspath(path)), args=ARGS_UNKNOWN)
        counts = " ".join(f"{k}={rep.count(k)}" for k in ("no-model", "model-none", "unknown-model", "unverifiable",
                                                          "indirect", "fable-no-fit", "fable-weak-fit") if rep.count(k))
        tail = f"  parse_error={rep.parse_error}" if rep.parse_error else ""
        print(f"{rep.decision:9}  calls={rep.calls} routed={rep.routed} {counts}  {path}{tail}")
        if rep.parse_error:
            failed += 1
        totals.merge(rep)
    print(f"TOTAL files={len(paths)} unreadable_or_parse_error={failed} calls={totals.calls} routed={totals.routed} "
          + " ".join(f"{k}={totals.count(k)}" for k in ("no-model", "model-none", "unknown-model", "unverifiable",
                                                        "indirect", "fable-no-fit", "fable-weak-fit")))
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "scan":
        sys.exit(_scan(sys.argv[2:]))
    print("usage: workflow_model_gate.py scan <script.js> [<script.js> ...]", file=sys.stderr)
    sys.exit(2)
