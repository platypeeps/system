# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: shared run helpers. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# ds_ names: every stage shares these globals, and a stage that set `want`
# skipped every stage after it (sd:7041).
do_stages() {
  ds_want="$1"
  if [ -n "$ds_want" ]; then
    case " $STAGES " in
      *" $ds_want "*) ;;
      *) die "unknown stage '$ds_want' (stages: $STAGES)" ;;
    esac
  fi
  FAILED_LOG=$(mktemp)
  # A full run pulls a config clone before the stages read its profile, so
  # brew installs a formula new upstream in the same run (sd:16844). repos
  # then skips its sync. A root that is no clone yet still joins there.
  if [ -z "$ds_want" ] && [ "$APPLY" -eq 1 ] && [ -e "$SYSTEM_TOOLS_CONFIG/.git" ]; then
    echo "== config"
    config_clone
    CONFIG_SYNCED=1
    echo
  fi
  for ds_stage in $STAGES; do
    if [ -n "$ds_want" ] && [ "$ds_want" != "$ds_stage" ]; then continue; fi
    "stage_$ds_stage"
    echo
  done
  report_deferred
  report_failures
}

# Anything sudo_run could not run. Printed once, at the end, where it is still
# on screen after a long run — a DEFER line 200 lines up is a line nobody sees.
# Exit stays 0: deferring is the expected outcome on a machine where the user
# cannot sudo, and doctor reports these same items independently, so the drift
# stays visible without an exit code that would surprise a caller. $1 is the
# verb to re-run, `update system` by default.
report_deferred() {
  [ -n "$DEFERRED" ] || return 0
  n=$(printf '%s' "$DEFERRED" | grep -c '^' || :)
  echo "deferred — $n action(s) still need sudo. Run these, then re-run:"
  printf '%s' "$DEFERRED"
  echo "    $(basename "$0") ${1:-update system} --apply"
  echo
}
