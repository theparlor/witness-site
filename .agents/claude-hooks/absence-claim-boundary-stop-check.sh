#!/usr/bin/env python3
# absence-claim-boundary-stop-check.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: Core/frameworks/intent/spec/absence-claim-precision-2026-12-21.md
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/absence-claim-boundary-stop-check.sh, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.

import datetime
import json
import os
import re
import sys
import time
try:  # Witness (drift audit move 1): count this run; a catch reports one hook.catch. Fail-open, silent.
    sys.path.append(os.path.dirname(os.path.realpath(__file__)))
    import hook_witness as _hw
    _hw.hook_fire("absence-claim-boundary-stop-check")
except Exception:
    _hw = None

HOOK_NAME = "absence-claim-boundary-stop-check"
HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
BYPASS = "ABSENCE_CLAIM_BYPASSED"
SEARCH_TOOLS = ("Bash", "Grep", "Glob")
# Whole-source rule (2026-11-14): read the whole input. The one guard left is far above any real
# input and, when it is hit, the hook logs it and reports it to Witness (guard, original_size,
# limit) instead of cutting silently.
MAX_TURN_LINES = 500_000  # about 4 s of parsing, inside the 10 s timeout; the longest real turn is about 1,100 entries; a turn longer than this is parsed from its tail only, and says so

# ---------------------------------------------------------------- language

ABSENCE = re.compile(
    r"(?:"
    r"\b(?:does|did|do)\s*n[o']t\s+exist\b"
    r"|\bdoesn't\s+exist\b|\bdidn't\s+exist\b"
    r"|\bnever\s+existed\b"
    r"|\bno\s+(?!longer\b)(?:such\s+)?(?:[\w-]+\s+)?(?:record|records|file|files|folder|directory|match|matches|hit|hits|"
    r"occurrence|occurrences|result|results|reference|references|mention|mentions|trace|entry|"
    r"entries|copy|copies|instance|instances|evidence|sign|definition|repo|repository|requirement|"
    r"policy|procedure|note|notes|document|documents|artifact|artifacts|row|rows|page|pages|"
    r"signal|signals|config|configuration|test|tests|usage|usages|caller|callers|call\s*sites?)\b"
    r"(?!\s+(?:limit|cap|bound))"
    r"|\bnothing\s+(?:in|under|at|on|found|matches|matched|references|referencing|mentions|"
    r"mentioning|else|exists|there)\b"
    r"|\b(?:is|are|was|were)\s+(?:completely\s+|entirely\s+)?(?:missing|absent)\b"
    r"|\bI\s+(?:found|find|see|saw)\s+(?:no|nothing|zero)\b"
    r"|\bfound\s+nothing\b"
    r"|\bzero\s+(?:hits|matches|results|occurrences|references|mentions|instances|files)\b"
    r"|\bnot\s+(?:present|found|referenced|mentioned|defined|used|recorded|documented)\s+"
    r"(?:anywhere|in|under|across|within|elsewhere|at\s+all)\b"
    r"|\bthere\s+(?:is|are|was|were)\s+(?:no|none|nothing)\b"
    r"|\b(?:none|nothing)\s+(?:of\s+(?:them|these|those)\s+)?(?:exist|exists|existed|remain|remains)\b"
    r"|\bhas\s+(?:never\s+been|not\s+been)\s+(?:written|recorded|documented|created|defined)\b"
    r"|\bonly\s+(?:one|two|three|\d+)\s+(?:hit|hits|match|matches|occurrence|occurrences|file|files|"
    r"result|results|reference|references)\b"
    r")",
    re.IGNORECASE,
)

# Matches that are not absence claims, measured on the 396 refusals of 2026-12-14 to 2026-12-21
# (spec/absence-claim-precision-2026-12-21.md). Each exemption removes one match, never the turn:
# a response that also asserts a real absence still blocks on that one.
#   verdict      "I found no defect", the closing line of a code review: it reports what a reading
#                turned up, not that a record is missing from a store. 165 refusals were this alone.
#                Only defect words count; "I found no caller", "I found no record" still match.
#   conditional  "Fails when: X is missing", "when the reader is absent", "if the file does not
#                exist": a failure scenario, not a finding. Limited to the missing, absent and
#                does-not-exist forms, and never when the clause carries "I" or "we" ("when I
#                listed it, the file was missing" is a finding).
VERDICT_HEAD = re.compile(r"\bI\s+(?:found|find|see|saw)\s+no$|\bfound\s+nothing$", re.IGNORECASE)
VERDICT_TAIL = re.compile(
    r"\s+(?:(?:new|other|further|real|actual|added|introduced|confirmed|important|blocking|serious|critical|major|"
    r"correctness|data-loss|functional|behaviou?r[- ]breaking)\s+){0,2}"
    r"(?:defects?|bugs?|regressions?|flaws?|logic\s+errors?)\b"
    r"(?!\s+(?:tests?|reports?|tickets?|issues?|entr(?:y|ies)|records?|files?|notes?|fix(?:es)?|cases?|logs?))",
    re.IGNORECASE,
)
VERDICT_WRONG = re.compile(r"\s+(?:wrong|broken|amiss)\b", re.IGNORECASE)
MISSING_FORM = re.compile(r"(?:missing|absent|exist)$", re.IGNORECASE)
# once and until left out: no measured scenario used them, and both open relative clauses
# ("the file the loader reads once at startup does not exist" is a finding).
CONDITIONAL_WORD = re.compile(r"\b(?:when|whenever|if|unless)\b", re.IGNORECASE)
FIRST_PERSON = re.compile(r"\b(?:I|we)\b")
CLAUSE_BREAK = re.compile(r"[,;:]")
FAILS_WHEN = re.compile(r"\bFails\s+when\b", re.IGNORECASE)


def _sentence_before(text: str, start: int) -> str:
    """The text of the current sentence up to start (at most 160 characters back)."""
    pre = text[max(0, start - 160):start]
    return re.split(r"[.!?](?:\s|$)|\n", pre)[-1]


def _exempt(text: str, m) -> str:
    """'verdict' or 'conditional' when an ABSENCE match is not an absence claim, else ''."""
    word = m.group(0)
    if VERDICT_HEAD.search(word):
        if VERDICT_TAIL.match(text, m.end()):
            return "verdict"
        if word.lower().endswith("nothing") and VERDICT_WRONG.match(text, m.end()):
            return "verdict"
    lead = _sentence_before(text, m.start())
    f = None
    for f in FAILS_WHEN.finditer(lead):
        pass
    if f is not None and ";" not in lead[f.end():]:
        return "conditional"  # inside the scenario a "Fails when" opens; a semicolon ends it
    if MISSING_FORM.search(word):
        c = None
        for c in CONDITIONAL_WORD.finditer(lead):
            pass
        if c is not None and not FIRST_PERSON.search(lead[c.start():]) and not CLAUSE_BREAK.search(lead[c.start():]):
            return "conditional"  # the condition governs the match: same clause, no I or we
    return ""


def absence_claims(text: str) -> list:
    """The ABSENCE matches that are absence claims: verdicts and failure scenarios left out."""
    return [m.group(0) for m in ABSENCE.finditer(text) if not _exempt(text, m)]


UNIVERSAL = re.compile(
    r"\b(?:anywhere|nowhere|everywhere|whole|entire|all\s+of|across\s+(?:the\s+)?(?:tree|corpus|"
    r"repo|repos|repositories|workspaces?|codebase|engagements?|products?)|"
    r"in\s+(?:the\s+)?(?:workspaces?|tree|corpus|codebase|repo|repository|monorepo|engagement)|"
    r"no\s+record|nothing\s+in|on\s+disk|in\s+canon|the\s+corpus)\b",
    re.IGNORECASE,
)

BOUNDARY_STATED = re.compile(
    r"(?:"
    r"\b(?:searched|checked|covered|looked|scanned|grepped|listed)\s+only\b"
    r"|\bonly\s+(?:searched|checked|covered|looked|scanned|grepped|listed|under|within|in)\b"
    r"|\b(?:search|scan|grep|listing|check|sweep|query)\s+(?:scope|boundary|was\s+(?:bounded|limited|"
    r"scoped|capped|truncated)|covered|stopped\s+at|only\s+covered|reached|did\s+not\s+(?:reach|cover|"
    r"include|touch|enter))\b"
    r"|\b(?:scope|boundary|limit)\s*(?::|was|is|of\s+(?:the|this|that)\s+(?:search|scan|grep|listing))"
    r"|\b(?:scoped|limited|bounded|restricted|capped|truncated)\s+(?:to|at|by)\b"
    r"|\bfirst\s+\d+\s+(?:hits|results|lines|matches|entries|files|rows)\b"
    r"|\b(?:did|does)\s+not\s+(?:search|check|cover|look\s+(?:in|at|under)|include|reach|enter)\b"
    r"|\bnot\s+(?:searched|checked|covered|scanned|included|reached|examined)\b"
    r"|\bun(?:searched|checked|examined|scanned)\b"
    r"|\boutside\s+(?:the|this|that|my)\s+(?:search|scope|scan|listing)\b"
    r"|\bwithin\s+(?:the|this|that)\s+(?:search|scope|scan|listing|set|subset)\b"
    r"|\bgitignored?\s+(?:trees?|repos?|paths?)\b.*\b(?:not|unseen|skipped|excluded)\b"
    r"|\b(?:partial|incomplete|bounded|truncated)\s+(?:listing|search|scan|result|results|sweep)\b"
    r"|\bcomplete\s+listing\b|\bfull\s+listing\b|\bunbounded\b|\bre-?ran\s+(?:it\s+)?(?:without|unbounded)\b"
    r"|\bknown[- ]positive\b"
    r")",
    re.IGNORECASE,
)

# ---------------------------------------------------------------- bounded shapes in commands

TRUNC_CMD = re.compile(
    r"(?:\|\s*head\b|\bhead\s+-\s*[nc]?\s*\d|\|\s*tail\b|\btail\s+-\s*[nc]?\s*\d"
    r"|(?<![\w-])-m\s*\d+\b|--max-count|--max-results|--limit\b|\blimit=\d|-maxdepth\s*\d"
    r"|\bsed\s+-n\s+['\"]?\d+(?:,\d+)?p|--max-depth|\bsort\b[^|]*\|\s*uniq[^|]*\|\s*head)",
)
RECURSIVE_GREP = re.compile(
    r"(?:^|[|;&(]\s*|\bxargs\s+)?(?<![\w./-])(grep|rg|ugrep)\b([^|;&]*)",
)
RECURSIVE_FLAG = re.compile(r"(?:^|\s)-[a-zA-Z]*[rR][a-zA-Z]*\b|--recursive|--dereference-recursive")
UNFILTERED = re.compile(r"--no-ignore|(?<![\w-])-uu?\b|--no-ignore-files|--unrestricted|-U\b")
FIND_CMD = re.compile(r"(?<![\w./-])find\s+((?:(?!\s-)[^\s;|&])+(?:\s+(?!-)[^\s;|&-][^\s;|&]*)*)")
PATHY = re.compile(r"(?<![\w-])((?:/|\./|~/|\$HOME/|Core/|Work/|Home/|Personal/|\.intent/)[^\s'\"|;&)]*)")
TRUNC_RESULT = re.compile(
    r"\[\d+\s+characters\s+truncated\]|Results?\s+(?:are|were)\s+truncated|\(output\s+truncated\)"
    r"|\[Showing\s+results\s+with\s+pagination|output\s+truncated\s+at",
    re.IGNORECASE,
)
SWALLOWED_XARGS = re.compile(r"\bxargs\b[^|;&\n]*2>\s*(?:/dev/null|&-)")
XARGS_DASH_A = re.compile(r"\bxargs\b(?:\s+-[0-9a-zA-Z]+)*\s+-a\b|\bxargs\b[^|;&\n]*\s--arg-file\b")
TOP_TREES = ("", "Core", "Work", "Home", "Personal", "Core/products", "Core/frameworks",
             "Core/reference", "Work/Consulting", "Work/Consulting/Engagements", "Work/Advising")


def _workspaces() -> str:
    return os.environ.get("WORKSPACES_ROOT") or os.path.join(os.path.expanduser("~"), "Workspaces")


def _is_top_tree(path: str, cwd: str) -> bool:
    """True when path (absolute, or relative to cwd) is the Workspaces root or a top-level tree
    whose nested repos the harness grep and the Grep tool cannot see."""
    try:
        p = os.path.expanduser(path or ".")
        if not os.path.isabs(p):
            p = os.path.normpath(os.path.join(cwd or "", p))
        p = os.path.normpath(p)
        ws = os.path.normpath(_workspaces())
        if p == ws:
            return True
        if not p.startswith(ws + os.sep):
            return False
        return p[len(ws) + 1:] in TOP_TREES
    except Exception:
        return False


def _command_segments(cmd: str) -> list:
    out = []
    for seg in re.split(r"(?<!\|)\|(?!\|)|&&|\|\||;|\n", cmd):
        seg = seg.strip()
        if seg:
            out.append(seg)
    return out


def _bash_shapes(cmd: str, cwd: str) -> list:
    """[(shape, short_label)] for one Bash command."""
    shapes = []
    if TRUNC_CMD.search(cmd):
        shapes.append(("truncated", "Bash pipeline capped (head, tail, -m, --limit, -maxdepth or sed -n)"))
    for seg in _command_segments(cmd):
        if "xargs" in seg:
            if sys.platform == "darwin" and XARGS_DASH_A.search(seg):
                shapes.append(("swallowed", "xargs -a is GNU-only (BSD xargs rejects it): the search step "
                                            "never ran"))
            elif SWALLOWED_XARGS.search(seg):
                shapes.append(("swallowed", "an xargs search step with its errors discarded (2>/dev/null): a "
                                            "rejected flag or a failed step yields a silent zero"))
        m = re.match(r"(?:command\s+|\\)?\s*(grep|rg|ugrep)\b(.*)$", seg)
        if not m:
            m2 = re.search(r"(?<![\w./-])(?:command\s+)?(grep|rg|ugrep)\b(.*)$", seg)
            if not m2:
                continue
            m = m2
        tool, rest = m.group(1), m.group(2)
        bypassed = seg.lstrip().startswith("command ") or seg.lstrip().startswith("\\") \
            or "xargs" in seg or UNFILTERED.search(rest)
        recursive = tool == "rg" or RECURSIVE_FLAG.search(rest) is not None
        all_paths = PATHY.findall(rest)
        roots = [p for p in all_paths if not p.endswith((".py", ".md", ".sh", ".json", ".txt", ".yaml", ".yml", ".jsonl"))]
        if all_paths and not roots:
            continue  # aimed at named files: not a tree search
        if recursive and not bypassed:
            if any(_is_top_tree(r, cwd) for r in roots) or (not roots and _is_top_tree(".", cwd)):
                shapes.append(("gitignored", "recursive %s from the Workspaces root or a top-level tree "
                                             "(harness grep honors .gitignore: nested repos unseen)" % tool))
        if recursive and roots and not any(_is_top_tree(r, cwd) and r.rstrip("/") in ("", ".", _workspaces()) for r in roots):
            shapes.append(("subset", "recursive %s rooted at %d explicit path(s)" % (tool, len(roots))))
    for m in FIND_CMD.finditer(cmd):
        roots = [p for p in m.group(1).split() if not p.startswith("-")]
        if roots and not any(os.path.normpath(os.path.expanduser(r)) == os.path.normpath(_workspaces()) for r in roots):
            shapes.append(("subset", "find rooted at %d explicit path(s)" % len(roots)))
    return shapes


HEAD_TAIL = re.compile(r"(?<![\w./-])(head|tail)\b([^|;&\n)]*)(\|\||\||\)|)")
GREP_HEADER = re.compile(r"^(?:Found\s+\d+\s+\w+|No\s+(?:matches|files)\s+found)", re.IGNORECASE)


def _printed_lines(result: str) -> int:
    """Lines the call printed, blank ones included (head -20 prints 20 lines, blank or not)."""
    return len(result.rstrip("\n").splitlines())


SEARCH_FAILED = re.compile(
    r"No such file or directory|Permission denied|command not found|Operation not permitted|"
    r"(?:invalid|illegal|unrecognized|unknown) option|^usage:|^Exit code [1-9]",
    re.IGNORECASE | re.MULTILINE,
)
# Output too large for the transcript is replaced by a short preview the model saw instead.
PERSISTED = re.compile(r"<persisted-output>|Output too large|Full output saved to|Preview \(first", re.IGNORECASE)


def cap_not_reached(name: str, inp: dict, result) -> bool:
    """True when a capped call's cap cut nothing: its output stayed under the cap.

    Bash: every cap in the command is a head or tail that ends its pipeline (not fed onward, not
    inside a substitution) and the whole output has fewer lines than the smallest cap. The whole
    output holds each capped stage's output, so none of them filled. Any other cap (-m, --limit,
    -maxdepth, sed -n, head -c) keeps the call bounded. Grep: head_limit set, no pagination
    notice, and fewer result lines than the limit. A result the harness cut is never complete.
    Measured 2026-12-21: 25 refusals rested only on caps that cut nothing.
    """
    if not isinstance(result, str) or TRUNC_RESULT.search(result) or SEARCH_FAILED.search(result) \
            or PERSISTED.search(result):
        return False  # a cut or previewed result, or a search that failed, is never a complete zero
    if name == "Grep":
        try:
            cap = int(inp.get("head_limit"))
        except Exception:
            return False
        try:
            if int(inp.get("offset") or 0):
                return False  # the skipped results were never seen
        except Exception:
            return False
        body = [x for x in result.splitlines() if x.strip() and not GREP_HEADER.match(x.strip())]
        return cap > 0 and len(body) < cap
    if name != "Bash":
        return False
    cmd = str(inp.get("command") or "")
    for m in TRUNC_CMD.finditer(cmd):
        if not re.match(r"\|?\s*(?:head|tail)\b", m.group(0)):
            return False
    caps = []
    for m in HEAD_TAIL.finditer(cmd):
        args, nxt = m.group(2), m.group(3)
        if nxt in ("|", ")") or ">" in args or "`" in args:
            return False  # fed onward, captured or redirected: the output shows nothing of it
        if re.search(r"-c\b|--bytes|-f\b|-F\b|--follow|\+\d", args):
            return False
        n = re.search(r"(?:-n\s*|-)(\d+)", args)
        caps.append(int(n.group(1)) if n else 10)
    return bool(caps) and _printed_lines(result) < min(caps)


def _tool_shapes(name: str, inp: dict, cwd: str) -> list:
    shapes = []
    if name == "Bash":
        return _bash_shapes(str(inp.get("command") or ""), cwd)
    if name == "Grep":
        if inp.get("head_limit") not in (None, "", 0):
            shapes.append(("truncated", "Grep tool call with head_limit"))
        path = str(inp.get("path") or "")
        if _is_top_tree(path, cwd):
            shapes.append(("gitignored", "Grep tool rooted at the Workspaces root or a top-level tree "
                                         "(honors .gitignore: nested repos unseen)"))
        elif path:
            shapes.append(("subset", "Grep tool rooted at one explicit path"))
    if name == "Glob":
        if inp.get("path"):
            shapes.append(("subset", "Glob tool rooted at one explicit path"))
    return shapes


# ---------------------------------------------------------------- transcript

def _is_user_prompt(obj: dict) -> bool:
    if obj.get("type") != "user":
        return False
    content = (obj.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    return False


def _read_turn(tpath: str) -> list:
    """The transcript entries of the current turn, oldest first, parsed lazily from the tail."""
    with open(tpath, "rb") as fh:
        raw = fh.read()
    lines = raw.splitlines()
    turn = []
    scanned = 0
    for line in reversed(lines):
        scanned += 1
        if scanned > MAX_TURN_LINES:
            _audit("GUARD-HIT max_turn_lines original_size=%d limit=%d (older entries of the turn not read)"
                   % (len(lines), MAX_TURN_LINES))
            _emit("skipped", time.perf_counter(), guard="max_turn_lines", original_size=len(lines),
                  limit=MAX_TURN_LINES, size_unit="entries", window_truncated=True)
            break
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line.decode("utf-8", "replace"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        turn.append(obj)
        if _is_user_prompt(obj):
            break
    turn.reverse()
    return turn


def _result_text(cc) -> str:
    """A tool result as the text the call printed: a list of blocks joins its text blocks."""
    if isinstance(cc, str):
        return cc
    if isinstance(cc, list):
        return "\n".join(str(b.get("text") or "") for b in cc if isinstance(b, dict) and b.get("type") == "text")
    return json.dumps(cc) if cc is not None else ""


def analyze(turn: list, cwd: str) -> dict:
    """Pure analysis of one turn: the final text, its absence claims, the bounded searches."""
    tool_uses = {}
    results = {}
    truncated_results = 0
    final_texts = []
    for obj in turn:
        t = obj.get("type")
        content = (obj.get("message") or {}).get("content")
        if t == "assistant" and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") in SEARCH_TOOLS:
                    tool_uses[b.get("id") or str(len(tool_uses))] = (b.get("name"), b.get("input") or {})
                    final_texts = []
                elif b.get("type") == "text":
                    final_texts.append(b.get("text") or "")
        elif t == "assistant" and isinstance(content, str):
            final_texts.append(content)
        elif t == "user" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    final_texts = []
                    cc = b.get("content")
                    s = cc if isinstance(cc, str) else json.dumps(cc) if cc is not None else ""
                    if b.get("tool_use_id") in tool_uses:
                        results[b.get("tool_use_id")] = _result_text(cc)
                        if TRUNC_RESULT.search(s):
                            truncated_results += 1
    text = "\n".join(final_texts).strip()
    raw_claims = ABSENCE.findall(text)
    claims = absence_claims(text)
    universal = bool(UNIVERSAL.search(text))
    bounded = []
    bounded_all = []
    unreached = 0
    for tid, (name, inp) in tool_uses.items():
        shapes = _tool_shapes(name, inp, cwd)
        bounded_all += [(s, lb) for s, lb in shapes if s != "subset" or universal]
        if not universal and any(s == "truncated" for s, _ in shapes) and cap_not_reached(name, inp, results.get(tid)):
            shapes = [(s, lb) for s, lb in shapes if s != "truncated"]
            unreached += 1
        for shape, label in shapes:
            if shape == "subset" and not universal:
                continue
            bounded.append((shape, label))
    if truncated_results:
        bounded.append(("truncated", "%d tool result(s) cut by the harness" % truncated_results))
    stated = bool(BOUNDARY_STATED.search(text))
    if truncated_results:
        bounded_all.append(("truncated", "harness cut"))
    before = bool(raw_claims) and bool(bounded_all) and not stated  # the verdict without the exemptions
    return {"text": text, "claims": claims, "bounded": bounded, "stated": stated, "before": before,
            "universal": universal, "searches": len(tool_uses),
            "exempt": len(raw_claims) - len(claims), "unreached": unreached}


def decide(a: dict) -> bool:
    return bool(a["claims"]) and bool(a["bounded"]) and not a["stated"]


# ---------------------------------------------------------------- side effects

def _audit(msg: str) -> None:
    try:
        path = os.path.join(os.path.expanduser("~"), ".claude", "audit", "absence-claim-detections.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (ts, msg))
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


# Block tail (hooks/block_tail.py): every block message ends with the owner document and one next step.
BLOCK_OWNER = ".context/RULES-INDEX.md"
BLOCK_WHAT = "Re-run the search with no cap or state inside the claim which paths were searched and which were not, then answer again."


def _with_tail(message: str) -> str:
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import block_tail
        return block_tail.with_tail(message, BLOCK_OWNER, BLOCK_WHAT)
    except Exception:
        return message


def reason_for(a: dict) -> str:
    shapes = sorted({s for s, _ in a["bounded"]})
    labels = []
    for _, label in a["bounded"]:
        if label not in labels:
            labels.append(label)
    claim = a["claims"][0]
    return (
        "ABSENCE-CLAIM BOUNDARY (feedback_absence_claims_need_full_listings): your response asserts "
        "absence (\"%s\"%s) and the search that produced it this turn was bounded: %s. An absence "
        "claim inherits the boundary of the search that produced it. This is the recorded failure "
        "shape of SIG-ABSENCE-CLAIM-PARTIAL-GREP-2026-09-06 (five reproductions: a head-capped find, "
        "a tier-clamped result, a grep that skipped Personal/, a head -50 grep full of worktree "
        "mirrors, a silently failed xargs -a step). Before answering do ONE of two things. (1) Widen: re-run with no head, tail, -m, "
        "--limit or -maxdepth; use command grep or find plus xargs so .gitignore does not hide nested "
        "repos, or point the Grep tool at each nested repo in turn; prefer a per-path check (ls, git "
        "rev-parse, ls-files --error-unmatch) over scanning a list; confirm the pattern hits a known "
        "positive before trusting a zero. (2) Or state the boundary inside the claim itself: which "
        "paths were searched, which were not, where the listing was cut. Shapes: %s. Bypass with "
        "ABSENCE_CLAIM_BYPASSED=1 only when the listing was genuinely complete."
        % (claim, " and %d more" % (len(a["claims"]) - 1) if len(a["claims"]) > 1 else "",
           "; ".join(labels), ",".join(shapes))
    )


def main() -> int:
    started = time.perf_counter()
    if os.environ.get(BYPASS, "0") == "1":
        return 0
    try:
        d = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return 0
    if not isinstance(d, dict) or d.get("stop_hook_active"):
        return 0
    tpath = d.get("transcript_path") or ""
    if not tpath or not os.path.exists(tpath):
        return 0
    sid = str(d.get("session_id") or "unknown")
    cwd = str(d.get("cwd") or os.getcwd())
    try:
        turn = _read_turn(tpath)
        a = analyze(turn, cwd)
    except Exception as exc:
        _emit("error", started, error=type(exc).__name__)
        return 0
    if not decide(a):
        if a.get("before"):
            _audit("RELEASED session=%s exempt=%d unreached=%d claims=%d bounded=%d searches=%d"
                   % (sid, a["exempt"], a["unreached"], len(a["claims"]), len(a["bounded"]), a["searches"]))
        return 0
    shapes = sorted({s for s, _ in a["bounded"]})
    _audit("CAUGHT session=%s shapes=%s claims=%d bounded=%d searches=%d exempt=%d unreached=%d"
           % (sid, ",".join(shapes), len(a["claims"]), len(a["bounded"]), a["searches"], a["exempt"],
              a["unreached"]))
    try:  # one hook.catch per block, the shape names as the reason; fail-open, silent
        if _hw is not None:
            _hw.hook_catch(HOOK_NAME, "Stop", "block", "+".join(shapes), payload=d)
    except Exception:
        pass
    print(json.dumps({"decision": "block", "reason": _with_tail(reason_for(a))}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
