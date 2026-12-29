# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: shared steps helpers. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Every brew, mas, curl and remote git call runs bounded (sd:2660, sd:3536):
# it logs the step as it starts and stops it after SECONDS, or after
# MACHINE_SETUP_STEP_TIMEOUT seconds when that is set. A call that hangs then
# names itself in the log and ends, where it used to run until the job's limit
# killed the whole job. A call to change the machine goes through `run
# bound_step N ...` or run_step, which keep the dry run; a read calls
# bound_step itself. A run from a terminal is not bounded (ATTENDED above).
# lib/bounded.sh is sourced on first use, not at the top:
# suites run copies of this script with only lib/config.sh beside them.
bound_step() { # seconds, command...
  _step_seconds=${MACHINE_SETUP_STEP_TIMEOUT:-$1}
  shift
  if [ "$ATTENDED" -eq 1 ]; then "$@" </dev/null; return; fi
  command -v st_step >/dev/null 2>&1 || . "$ROOT/lib/bounded.sh"
  # shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
  (ST_STEP_FD3=1; st_step "$_step_seconds" "$@" </dev/null 3>&4)
}

# bound_step for the upgrade sweep, which prints its own dry run.
run_step() { # seconds, command...
  if [ "$APPLY" -eq 1 ]; then
    bound_step "$@"
  else
    shift
    printf '  [dry-run] %s\n' "$*"
  fi
}

# The cask claude, each file in the codex cask's bin/, and the cask agy keep no
# Gatekeeper quarantine that a launchd job would wait on, cleared only when
# its checks pass: lib/claude_quarantine.sh (sd:4787, sd:7095, sd:16347), which the
# cron runner runs for claude too (sd:4815). Sourced on first use like
# lib/bounded.sh. A check runs bounded and the clear keeps the dry run.
cq_check() { bound_step "$@"; }
cq_clear() { try_run xattr -d com.apple.quarantine "$1"; }
claude_quarantine() {
  # shellcheck source=/dev/null
  command -v st_claude_quarantine >/dev/null 2>&1 || . "$ROOT/lib/claude_quarantine.sh"
  st_claude_quarantine "$(command -v claude 2>/dev/null)"
}
codex_quarantine() {
  # shellcheck source=/dev/null
  command -v st_codex_quarantine >/dev/null 2>&1 || . "$ROOT/lib/claude_quarantine.sh"
  st_codex_quarantine "$(command -v codex 2>/dev/null)"
}
agy_quarantine() {
  # shellcheck source=/dev/null
  command -v st_agy_quarantine >/dev/null 2>&1 || . "$ROOT/lib/claude_quarantine.sh"
  st_agy_quarantine "$(command -v agy 2>/dev/null)"
}

# build_error FILE...: the first `Error:` line that does not name sudo, with
# the line after it when it ends in a colon; empty when there is none.
build_error() {
  cat "$@" | awk '
    /^Error:/ && tolower($0) !~ /sudo/ && !n { n = 1; line = $0; want = ($0 ~ /:$/); next }
    want { sub(/^[ \t]+/, ""); if ($0 != "") { line = line " " $0; want = 0 } }
    END { print line }'
}

# build_failure KIND: the error line a step of that kind recorded, or nothing.
build_failure() {
  printf '%s' "$BUILD_FAILED" | sed -n "s/^$1 //p" | head -n 1
}

sweep_step() { # name, seconds, command...
  ss_name=$1; shift
  if [ "$ATTENDED" -eq 1 ]; then
    run_step "$@" || failed="$failed, $ss_name"
    return 0
  fi
  ss_out=$(mktemp)
  ss_rc=0
  run_step "$@" > "$ss_out.1" 2> "$ss_out.2" || ss_rc=$?
  cat "$ss_out.1"; cat "$ss_out.2" >&2
  # The command without its bound: matched on the bound, every error was a
  # formula's (sd:7071).
  shift
  ss_err=
  if [ "$ss_rc" -ne 0 ] && [ "$ss_rc" -ne 124 ]; then
    ss_err=$(build_error "$ss_out.1" "$ss_out.2")
  fi
  if [ -n "$ss_err" ]; then
    case "$*" in
      mas\ *|sudo\ -A\ */mas\ *) ss_kind=mas ;;
      brew\ upgrade\ --cask*) ss_kind=cask ;;
      *) ss_kind=formula ;;
    esac
    BUILD_FAILED="$BUILD_FAILED$ss_kind $ss_err
"
    failed="$failed, $ss_name"
  fi
  if [ "$ss_rc" -ne 0 ] && [ "$ss_rc" -ne 124 ] && cat "$ss_out.1" "$ss_out.2" | grep -Eq "$SUDO_REFUSED"; then
    DEFERRED="$DEFERRED    $*
"
    # printf, as in sudo_run: echo here would read a backslash in the
    # command as an escape (sd:8609 review).
    printf '  DEFER   needs sudo: %s\n' "$*"
  elif [ "$ss_rc" -ne 0 ] && [ -z "$ss_err" ]; then
    failed="$failed, $ss_name"
  fi
  rm -f "$ss_out" "$ss_out.1" "$ss_out.2"
}
