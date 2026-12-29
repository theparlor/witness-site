# hook_witness.sh: a helper of the hooks here, carried by the session kit.
# Managed copy of $WORKSPACES_ROOT/Core/frameworks/intent/hooks/hook_witness.sh, kit 54; history lives in the source.
# Never edit it here: a kit update overwrites it.

HW_DIR=${BASH_SOURCE[0]%/*}
HW_T0_US=${EPOCHREALTIME:-}
HW_T0_US=${HW_T0_US/./}

hw_fire() {
  local d="" f
  [ -n "${1:-}" ] && [ -n "${HOME:-}" ] || return 0
  if [ "${BASH_VERSINFO[0]:-0}" -ge 5 ] || { [ "${BASH_VERSINFO[0]:-0}" -eq 4 ] && [ "${BASH_VERSINFO[1]:-0}" -ge 2 ]; }; then
    { TZ=UTC0 printf -v d '%(%Y-%m-%d)T' -1; } 2>/dev/null || true
  fi
  d=${d:-}
  case "$d" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
    *) d=$(date -u +%Y-%m-%d 2>/dev/null || true) ;;
  esac
  [ -n "${d:-}" ] || return 0
  f="${HOOK_FIRE_DIR:-$HOME/.claude/state/hook-fires}/$d.log"
  { printf '%s\n' "$1" >> "$f"; } 2>/dev/null && return 0
  { mkdir -p "${f%/*}" && printf '%s\n' "$1" >> "$f"; } 2>/dev/null || true
  return 0
}

#   hw_run NAME EVENT [DECISION] [CHECK] [HOOK_INPUT_JSON]
#                                        one run record, the shape hook_witness.hook_run writes:
#                                        one JSON line (ts, hook, event, decision, check, session)
#                                        appended to ~/.claude/logs/hook-runs/<UTC day>.jsonl, or
#                                        HOOK_RUN_DIR when set. DECISION is run (default) for an
#                                        invocation, else block, deny, warn or inject for a fire;
#                                        CHECK a short code. Session id from the hook input when it
#                                        carries one, else CLAUDE_CODE_SESSION_ID. Fail-open, silent.
# _hw_tok RAW: lowercase, every character outside [a-z0-9_.-] becomes -, into _HW_TOK. No fork on bash 4
# and later; bash 3.2 forks one tr only when RAW holds an upper-case letter.
_hw_tok() {
  _HW_TOK=${1:-}
  if [ "${BASH_VERSINFO[0]:-0}" -ge 4 ]; then
    _HW_TOK=${_HW_TOK,,}
  elif [[ $_HW_TOK == *[A-Z]* ]]; then
    _HW_TOK=$(printf '%s' "$_HW_TOK" | tr 'A-Z' 'a-z' 2>/dev/null) || _HW_TOK=""
  fi
  _HW_TOK=${_HW_TOK//[^a-z0-9_.-]/-}
  while [[ $_HW_TOK == [-.]* ]]; do _HW_TOK=${_HW_TOK#?}; done
  while [[ $_HW_TOK == *[-.] ]]; do _HW_TOK=${_HW_TOK%?}; done
  return 0
}

hw_run() {
  local d="" ts="" f tok ev dec chk sid="" sidj=null re='"session_id"[[:space:]]*:[[:space:]]*"([A-Za-z0-9_-]{1,80})"'
  [ -n "${1:-}" ] && [ -n "${HOME:-}" ] || return 0
  _hw_tok "$1"; tok=${_HW_TOK:0:64}
  [ -n "$tok" ] || return 0
  ev=${2:-unknown}; ev=${ev//[^A-Za-z0-9]/}
  ev=${ev:0:32}; ev=${ev:-unknown}
  case "${3:-run}" in run|block|deny|warn|inject) dec=${3:-run} ;; *) dec=warn ;; esac
  _hw_tok "${4:-invoked}"; chk=${_HW_TOK:0:48}; chk=${chk:-unspecified}
  if [[ ${5:-} =~ $re ]]; then sid=${BASH_REMATCH[1]}; else sid=${CLAUDE_CODE_SESSION_ID:-}; fi
  [[ $sid =~ ^[A-Za-z0-9_-]{1,80}$ ]] && sidj="\"$sid\""
  if [ "${BASH_VERSINFO[0]:-0}" -ge 5 ] || { [ "${BASH_VERSINFO[0]:-0}" -eq 4 ] && [ "${BASH_VERSINFO[1]:-0}" -ge 2 ]; }; then
    { TZ=UTC0 printf -v ts '%(%Y-%m-%dT%H:%M:%SZ)T' -1; } 2>/dev/null || true
  fi
  case "${ts:-}" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*Z) ;;
    *) ts=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true) ;;
  esac
  [ -n "${ts:-}" ] || return 0
  d=${ts:0:10}
  f="${HOOK_RUN_DIR:-$HOME/.claude/logs/hook-runs}/$d.jsonl"
  local line="{\"ts\":\"$ts\",\"hook\":\"$tok\",\"event\":\"$ev\",\"decision\":\"$dec\",\"check\":\"$chk\",\"session\":$sidj}"
  { printf '%s\n' "$line" >> "$f"; } 2>/dev/null && return 0
  { mkdir -p "${f%/*}" && printf '%s\n' "$line" >> "$f"; } 2>/dev/null || true
  return 0
}

hw_catch() {
  local sid="" re='"session_id"[[:space:]]*:[[:space:]]*"([A-Za-z0-9_-]{1,80})"'
  [ -f "$HW_DIR/witness_source_index.py" ] || return 0
  if [[ ${5:-} =~ $re ]]; then sid=${BASH_REMATCH[1]}; fi
  { ( python3 "$HW_DIR/witness_source_index.py" --hook-catch "${1:-}" "${2:-}" "${3:-}" "${4:-}" \
      "$sid" "$HW_T0_US" </dev/null >/dev/null 2>&1 & ) ; } 2>/dev/null
  return 0
}
