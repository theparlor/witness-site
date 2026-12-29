#!/usr/bin/env bash
# closure-discipline-signal-check.sh: a blocking Claude Code hook, carried by the session kit.
# Rule: Core/frameworks/intent/spec/closure-discipline-enforcement.md
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/closure-discipline-signal-check.sh, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.

# Block tail (hooks/block_tail.py): every block message ends with the owner document and one next step.
BLOCK_OWNER="Core/frameworks/intent/spec/closure-discipline-enforcement.md"
_block_tail_json() { local _in _out; _in=$(cat); [ -z "$_in" ] && return 0; _out=$(printf '%s\n' "$_in" | python3 "$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")/block_tail.py" json "$BLOCK_OWNER" "$1" 2>/dev/null); if [ -n "$_out" ]; then printf '%s\n' "$_out"; else printf '%s\n' "$_in"; fi; }

set -u
# Witness (drift audit move 1): count this run; a catch reports one hook.catch. Fail-open, silent.
_hw_src=${BASH_SOURCE[0]:-$0}; [ -L "$_hw_src" ] && _hw_src=$(readlink -f "$_hw_src" 2>/dev/null || true)
. "${_hw_src%/*}/hook_witness.sh" 2>/dev/null || { hw_fire() { :; }; hw_catch() { :; }; }; hw_fire closure-discipline-signal-check

AUDIT_LOG="$HOME/.claude/audit/closure-discipline-signal-detections.log"
mkdir -p "$(dirname "$AUDIT_LOG")" 2>/dev/null || true

# Bypass
if [ "${CLOSURE_DISCIPLINE_SIGNAL_BYPASSED:-0}" = "1" ]; then
  echo "[bypassed]" >> "$AUDIT_LOG"
  exit 0
fi

# Read input JSON from stdin
INPUT=$(cat)

# Extract tool name, file_path, content (defensive parse, fail open)
read -r SESSION_ID TOOL_NAME FILE_PATH CONTENT_LEN <<< "$(python3 -c "
import json, sys
try:
    d = json.loads(sys.stdin.read() or '{}')
    sid = d.get('session_id', 'unknown')
    tn = d.get('tool_name', 'unknown')
    ti = d.get('tool_input', {}) or {}
    # Write tool: file_path + content; Edit tool: file_path + new_string
    fp = ti.get('file_path', '') or ''
    fp = fp.replace(' ', '\\\\ ')
    content = ti.get('content', '') or ti.get('new_string', '') or ''
    print(sid, tn, fp or 'NONE', len(content))
except Exception:
    print('unknown', 'unknown', 'NONE', 0)
" <<< "$INPUT")"

# Only inspect Write/Edit on signal files
case "$TOOL_NAME" in
  Write|Edit) ;;
  *) exit 0 ;;
esac

if [ "$FILE_PATH" = "NONE" ]; then
  exit 0
fi

# Fixtures-path exemption (SIG-2026-07-19-fixtures-exemption-ruled): a write
# is exempt ONLY when BOTH hold: the target path contains a fixtures
# directory segment (a component named `fixtures`, `__fixtures__`, or the
# `tests/fixtures` sequence) AND the content carries an explicit
# inert-test-data marker line. Either alone still falls through to full
# enforcement below. Exemption use is logged (FIXTURE-EXEMPT) so it stays
# observable, never a silent, untracked bypass.
FIXTURE_VERDICT=$(printf '%s' "$INPUT" | python3 -c '
import json, sys
try:
    raw = json.loads(sys.stdin.read() or "{}")
    ti = raw.get("tool_input", {}) or {}
    fp = ti.get("file_path", "") or ""
    content = ti.get("content", "") or ti.get("new_string", "") or ""

    comps = [c for c in fp.split("/") if c]
    has_fixtures = False
    for i, c in enumerate(comps):
        if c in ("fixtures", "__fixtures__"):
            has_fixtures = True
            break
        if c == "tests" and i + 1 < len(comps) and comps[i + 1] == "fixtures":
            has_fixtures = True
            break

    markers = ("inert-test-data", "inert fixture", "deliberately-malformed test fixture")
    content_lower = content.lower()
    has_marker = any(m in content_lower for m in markers)

    print("EXEMPT" if (has_fixtures and has_marker) else "NOEXEMPT")
except Exception:
    print("NOEXEMPT")
')

if [ "$FIXTURE_VERDICT" = "EXEMPT" ]; then
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  echo "[$TIMESTAMP] FIXTURE-EXEMPT session=$SESSION_ID tool=$TOOL_NAME file=$FILE_PATH" >> "$AUDIT_LOG"
  exit 0
fi

# Path filter: must be in `.intent/signals/*.md`
case "$FILE_PATH" in
  */.intent/signals/*.md) ;;
  */intent/signals/*.md) ;;
  *) exit 0 ;;
esac

# Inspect content via stdin-piped python (avoids heredoc-substitution brittleness)
VERDICT=$(printf '%s' "$INPUT" | python3 -c '
import json, sys, re
try:
    raw = json.loads(sys.stdin.read() or "{}")
    ti = raw.get("tool_input", {}) or {}
    content = ti.get("content", "") or ti.get("new_string", "") or ""
    if not content:
        print("OK")
        sys.exit(0)

    # Locate frontmatter (between first two --- delimiters)
    m = re.match(r"^\s*---\s*\n(.*?)\n---", content, re.DOTALL)
    if not m:
        # No frontmatter: cannot enforce; fail open
        print("OK")
        sys.exit(0)
    fm = m.group(1)

    # Vocabulary guard (WS-DDR-113): the intermediate closure token is
    # canonically spelled "symptom-repaired, upstream-pending" (comma +
    # space) per spec/signal-stream.md. The run-on hyphen variant diverged
    # organically (26 files by 2026-06-12, normalized that day); block new
    # writes of it so status greps stay trustworthy.
    if re.search(r"^status:\s*symptom-repaired-upstream-pending\b", fm, re.MULTILINE):
        print("VOCAB")
        sys.exit(0)

    # Find status:
    sm = re.search(r"^status:\s*([a-zA-Z][a-zA-Z_-]*)", fm, re.MULTILINE)
    if not sm:
        print("OK")
        sys.exit(0)
    status = sm.group(1).lower()

    # Trigger statuses
    TRIGGER = {"resolved", "closed", "done", "complete", "completed", "fixed"}
    if status not in TRIGGER:
        print("OK")
        sys.exit(0)

    # Required fields for resolved status
    has_upstream = bool(re.search(r"^upstream_control(_path)?:\s*\S", fm, re.MULTILINE | re.IGNORECASE))
    has_catch = bool(re.search(r"^catch_mechanism:\s*\S", fm, re.MULTILINE | re.IGNORECASE))

    # Either field satisfies, though policy prefers BOTH, single-field
    # allows mid-evolution signals where catch-net is intentionally
    # captured inside upstream_control_path body.
    if has_upstream or has_catch:
        print("OK")
        sys.exit(0)

    print("BLOCK " + status)
except Exception:
    # Fail open on any parse error
    print("OK")
')

if [ "$VERDICT" = "VOCAB" ]; then
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  echo "[$TIMESTAMP] VOCAB session=$SESSION_ID tool=$TOOL_NAME file=$FILE_PATH" >> "$AUDIT_LOG"
  hw_catch closure-discipline-signal-check PreToolUse block closure-status-vocabulary "$INPUT"
  cat <<EOF | _block_tail_json "Write the status as symptom-repaired, upstream-pending with a comma and a space, then redo the write."
{"decision": "block", "reason": "CLOSURE-STATUS VOCABULARY (WS-DDR-113): 'symptom-repaired-upstream-pending' is the non-canonical run-on variant. Write the canonical token: 'status: symptom-repaired, upstream-pending' (comma + space) per Core/frameworks/intent/spec/signal-stream.md. The corpus was normalized to the comma form on 2026-06-12; one spelling keeps status greps trustworthy. Bypass: CLOSURE_DISCIPLINE_SIGNAL_BYPASSED=1 (logged)."}
EOF
  exit 0
fi

case "$VERDICT" in
  OK) exit 0 ;;
  BLOCK*) ;;
  *) exit 0 ;;
esac

STATUS=$(echo "$VERDICT" | sed 's/^BLOCK //')
TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
echo "[$TIMESTAMP] CAUGHT session=$SESSION_ID tool=$TOOL_NAME file=$FILE_PATH status=$STATUS" >> "$AUDIT_LOG"

hw_catch closure-discipline-signal-check PreToolUse block closure-without-upstream-control "$INPUT"
cat <<EOF | _block_tail_json "Add upstream_control_path and catch_mechanism to the signal frontmatter, or downgrade the status to symptom-repaired, upstream-pending, then redo the write."
{"decision": "block", "reason": "CLOSURE-DISCIPLINE DRIFT (Layer 5 detector): you are about to write a signal file with status: ${STATUS} but neither upstream_control_path: nor catch_mechanism: frontmatter field is populated. Per the closure-DoD at Core/frameworks/intent/spec/signal-stream.md, status: resolved/closed/done requires upstream control + catch mechanism. Either: (a) add 'upstream_control_path: <file path of the resolver in the pipeline>' and 'catch_mechanism: <chain_audit invariant ID or test>' to the frontmatter, OR (b) downgrade the status to 'symptom-repaired, upstream-pending' (no required fields) and add a follow-up signal capturing what the upstream control would need to be. Bypass for legitimate cases: CLOSURE_DISCIPLINE_SIGNAL_BYPASSED=1 (logged)."}
EOF
exit 0
