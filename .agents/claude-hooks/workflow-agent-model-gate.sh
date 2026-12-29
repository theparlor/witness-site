#!/usr/bin/env python3
# workflow-agent-model-gate.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: .intent/signals/SIG-WORKFLOW-AGENTS-INHERIT-THE-SESSION-MODEL-2026-11-10.md
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/workflow-agent-model-gate.sh, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
try:  # Witness (drift audit move 1): count this run; a catch reports one hook.catch. Fail-open, silent.
    sys.path.append(os.path.dirname(os.path.realpath(__file__)))
    import hook_witness as _hw
    _hw.hook_fire("workflow-agent-model-gate")
except Exception:
    _hw = None

HOOK_NAME = "workflow-agent-model-gate"
HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
TOOLS = ("Workflow", "RunWorkflow")

# Every block message ends with the owner document and one plain next step (hooks/block_tail.py).
BLOCK_OWNER = ".intent/signals/SIG-WORKFLOW-AGENTS-INHERIT-THE-SESSION-MODEL-2026-11-10.md"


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


def _home() -> str:
    return os.environ.get("HOME") or os.path.expanduser("~")


def _log(msg: str) -> None:
    try:
        d = Path(_home()) / ".claude" / "logs"
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (d / (HOOK_NAME + ".log")).open("a") as fh:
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
    except (Exception, SystemExit):
        pass


def _under(path: str, root: str) -> bool:
    try:
        p, r = os.path.realpath(path), os.path.realpath(root)
        return p == r or p.startswith(r + os.sep)
    except Exception:
        return False


def decide(payload: dict, home: str) -> dict:
    """The decision for one Workflow call, with what it was based on."""
    if HOOK_DIR not in sys.path:
        sys.path.insert(0, HOOK_DIR)
    import workflow_model_gate as wmg

    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        return {"decision": "fail-open", "outcome": "error", "source": "none", "reason": "bad-input",
                "detail": "tool_input is not an object"}
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else os.getcwd()
    res = {"cwd": cwd, "resume": bool(ti.get("resumeFromRunId"))}
    script, script_path, name = ti.get("script"), ti.get("scriptPath"), ti.get("name")
    if isinstance(script, str) and script.strip():
        res.update(source="script", path="")
        text = script
    elif isinstance(script_path, str) and script_path.strip():
        path = wmg.expand_path(script_path, cwd, home)
        res.update(source="scriptPath", path=path)
        text, err = wmg.read_text(path)
        if text is None:
            res.update(decision="fail-open", outcome="error", reason="unreadable-path", detail=err)
            return res
    elif isinstance(name, str) and name.strip():
        path = wmg.resolve_saved(name, cwd, home)
        res.update(source="name", path=path or "", name=name.strip())
        if path is None:
            res.update(decision="fail-open", outcome="skipped", reason="unresolved-name",
                       detail=f"saved workflow {name.strip()!r} is not on disk (a built-in, or saved elsewhere)")
            return res
        text, err = wmg.read_text(path)
        if text is None:
            res.update(decision="fail-open", outcome="error", reason="unreadable-path", detail=err)
            return res
    else:
        res.update(decision="pass", outcome="skipped", source="none")
        return res
    raw = text.encode("utf-8", errors="replace")
    res.update(sha=hashlib.sha256(raw).hexdigest()[:12], nbytes=len(raw))
    if len(raw) > wmg.MAX_BYTES:
        res.update(decision="fail-open", outcome="error", reason="too-large",
                   detail=f"{len(raw)} bytes, over the {wmg.MAX_BYTES} byte limit")
        return res
    rep = wmg.analyze_script(text, origin="", cwd=cwd, home=home, args=ti.get("args"))
    res["report"] = rep
    if rep.parse_error:
        res.update(decision="fail-open", outcome="error", reason="parse-error", detail=rep.parse_error)
    elif rep.findings:
        res.update(decision="deny", outcome="blocked")
    else:
        res.update(decision="allow", outcome="ok")
    return res


def _fields(res: dict, home: str) -> dict:
    f = {"decision": res["decision"], "source": res.get("source", "none"), "resume": res.get("resume", False)}
    if res.get("reason"):
        f["reason"] = res["reason"]
    if res.get("sha"):
        f.update(script_sha=res["sha"], script_bytes=res.get("nbytes"), target="workflow-script:" + res["sha"])
    rep = res.get("report")
    if rep is not None:
        f.update(calls=rep.calls, routed=rep.routed, no_model=rep.count("no-model"),
                 model_none=rep.count("model-none"), unknown_model=rep.count("unknown-model"),
                 unverifiable=rep.count("unverifiable"), indirect=rep.count("indirect"),
                 fable_unfit=rep.count("fable-no-fit", "fable-weak-fit", "args-fable-no-fit"),
                 nested=rep.nested, warnings=len(rep.warnings),
                 tiers=",".join(f"{k}:{v}" for k, v in sorted(rep.tiers.items())))
    work = os.path.join(home, "Workspaces", "Work")
    if any(_under(p, work) for p in (res.get("cwd") or "", res.get("path") or "") if p):
        f["redaction_level"] = "client-confidential"
    return f


def _summary(f: dict) -> str:
    keys = ("source", "calls", "routed", "no_model", "model_none", "unknown_model", "unverifiable", "indirect",
            "fable_unfit", "nested", "warnings", "tiers", "resume", "script_sha", "reason")
    return " ".join(f"{k}={f[k]}" for k in keys if k in f and f[k] not in (None, "", 0, False))


def main() -> int:
    started = time.perf_counter()
    home = _home()
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else None
        if not isinstance(payload, dict):
            raise ValueError("the hook input is not a JSON object")
    except Exception as exc:
        _log(f"FAIL-OPEN reason=bad-input {type(exc).__name__}")
        _emit("error", started, decision="fail-open", source="none", reason="bad-input")
        return 0
    if (payload.get("tool_name") or "") not in TOOLS:
        return 0
    try:
        res = decide(payload, home)
        fields = _fields(res, home)
    except Exception as exc:
        _log(f"FAIL-OPEN reason=internal-error {type(exc).__name__}: {exc}")
        _emit("error", started, decision="fail-open", source="unknown", reason="internal-error")
        print(f"{HOOK_NAME}: internal error ({type(exc).__name__}); this Workflow was allowed without a model "
              "check, logged.", file=sys.stderr)
        return 0
    decision = res["decision"]
    if decision == "pass":
        _emit("skipped", started, **fields)
        return 0
    if decision == "fail-open":
        tag = "WARN" if res.get("reason") == "unresolved-name" else "FAIL-OPEN"
        name = f" name={res['name']}" if res.get("name") and tag == "WARN" else ""
        _log(f"{tag} {_summary(fields)}{name} detail={res.get('detail', '')}")
        _emit(res["outcome"], started, **fields)
        if res.get("reason") == "unresolved-name":
            print(f"{HOOK_NAME}: {res.get('detail')}, so its agent() calls were not checked; allowed, logged.",
                  file=sys.stderr)
        else:
            print(f"{HOOK_NAME}: could not read this Workflow script ({res.get('reason')}: {res.get('detail')}); "
                  "allowed without a model check, logged.", file=sys.stderr)
        return 0
    rep = res["report"]
    if decision == "allow":
        _log(f"ALLOW {_summary(fields)}")
        _emit("ok", started, **fields)
        for w in rep.warnings[:5]:
            print(f"{HOOK_NAME}: warning: {w}", file=sys.stderr)
        return 0
    _log(f"DENY {_summary(fields)}")
    _emit("blocked", started, **fields)
    import workflow_model_gate as wmg
    text = wmg.refusal_text(rep, resume=res.get("resume", False))
    if res.get("path"):
        text = f"Script: {res['path']}\n" + text
    print(_with_tail(text, "Name a model on every agent call in the script, with a fit comment for Fable, and launch the Workflow again."),
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
