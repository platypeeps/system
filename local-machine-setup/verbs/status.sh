# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the status verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Runs one stage for its report half only. APPLY is forced off for the call:
# stages mutate when it is set, and `status --apply` must stay read-only.
# Adds the stage's drift markers to $drift — called in this shell, not a
# subshell, so the counter survives.
status_stage() {
  _apply=$APPLY
  APPLY=0
  out=$("stage_$1")
  APPLY=$_apply
  printf '%s\n' "$out"
  # Six ways a stage reports divergence: a defaults write it would have
  # made, a file that disagrees, a manifest entry the machine lacks,
  # something installed that no manifest claims, a launchd item whose
  # plist is fine but which launchd is not running, and a probe that
  # failed, so the stage checked nothing (sd:8810).
  n=$(printf '%s\n' "$out" | grep -cE 'DIFFERS|MISSING|STALE|ABSENT|UNLOADED|EXTRA|FAILED|defaults (-currentHost )?write|^  extra ' || :)
  drift=$((drift + ${n:-0}))
  # In-place drift, each line once: cmd_status asks for attention for it
  # rather than failing the run (sd:5064).
  d=$(printf '%s\n' "$out" | grep 'DIFFERS' | sed 's/^ *//' || :)
  [ -z "$d" ] || differs="$differs$d
"
}

# A drift line, printed only when it has something to say. An empty list used
# to print "missing : " with nothing after it, so a perfectly clean machine
# showed four blank-looking lines that read as a broken report rather than as
# good news.
status_line() { # label list
  [ -n "$2" ] || return 0
  printf '  %-8s: %s\n' "$1" "$(printf '%s' "$2" | tr '\n' ' ')"
}

cmd_status() {
  drift=0
  differs=""
  # No profile directory: nothing to compare, convention 6's 3 and not drift's 1.
  require_config 3
  # Nor is there with no profile recorded (sd:3548).
  if [ -z "${MACHINE_SETUP_PROFILE:-}" ] && [ ! -f "$STATE_FILE" ]; then
    echo "machine-setup.sh: no profile recorded; nothing to compare. Run: $(basename "$0") setup <profile>" >&2
    exit 3
  fi
  load_profile
  keep_sudo_ticket
  echo "profile : $PROFILE"
  echo "repo    : $ROOT"
  echo "state   : $STATE_FILE"
  # Backup copies per machine, outside the drift count (sd:6731).
  for sb in "$CONFIG_DIR"/backups/*/; do
    [ -d "$sb" ] || continue
    echo "backups : $(basename "$sb") $(find "$sb" -mindepth 1 -maxdepth 1 | grep -c . || :)"
  done
  echo

  if command -v brew >/dev/null 2>&1; then
    # Temp files rather than <(...): process substitution is a bashism and this
    # script is POSIX sh per convention #2.
    tmp=$(mktemp -d)
    trap_tmp

    # Missing only: the brew stage adds a tap and never removes one.
    bound_step 300 brew tap 2>/dev/null | sort -u > "$tmp/have.tap"
    manifest tap > "$tmp/want.tap"
    echo "taps"
    mt=$(comm -13 "$tmp/have.tap" "$tmp/want.tap")
    status_line missing "$mt"
    [ -n "$mt" ] || echo "  ok      in sync"

    # `brew list --formula`, not `brew leaves`: a manifest entry can be
    # installed as another formula's dependency (ripgrep is), and leaves omits
    # those, which reported them as missing when they were present.
    # Both sides normalized to bare names: brew list usually prints bare
    # names but tap-qualifies a formula whose name is ambiguous, and
    # manifests carry tap-qualified entries.
    # `sort -u`, not `sort`: manifest dedupes before this strips the tap, so a
    # profile naming one formula both ways left the same bare name twice and
    # comm reported the duplicate as missing for a formula that was installed.
    # formula_plan resolves the rest: an alias, as `python`, is installed as
    # python@3.15, which is then wanted, not extra (sd:7093). A list brew
    # could not give is unknown, not every formula missing.
    echo "brew formulae"
    ub=""
    if fl=$(bound_step 300 brew list --formula 2>/dev/null); then
      fp=$(formula_plan "$fl")
    else
      fp=""
      ub="brew list --formula did not answer"
    fi
    { manifest brew; printf '%s\n' "$fp" | awk '$1 == "ok" { print $3 }'; } | sed 's|.*/||' | sort -u > "$tmp/want.brew"
    mb=$(printf '%s\n' "$fp" | awk '$1 == "bottle" { sub(/.*\//, "", $2); print $2 }')
    # Waits for the weekly upgrade, by ruling (sd:7103): in-place drift, an
    # attention line, not a nightly failure.
    sb=$(printf '%s\n' "$fp" | awk '$1 == "source" { print $2 }')
    ub="$ub$(printf '%s\n' "$fp" | awk '$1 == "unknown" { sub(/.*\//, "", $2); print $2 }')"
    # Extra is what someone installed by name: a build-only dependency is a
    # leaf too, and was reported as drift (sd:5049).
    bound_step 300 brew leaves --installed-on-request 2>/dev/null | sed 's|.*/||' | sort -u > "$tmp/leaves.brew"
    xb=$(comm -23 "$tmp/leaves.brew" "$tmp/want.brew")
    status_line missing "$mb"
    status_line unknown "$ub"
    status_line extra "$xb"
    for f in $sb; do
      echo "  DIFFERS $f needs a source build; the weekly upgrade installs it"
      differs="${differs}DIFFERS $f needs a source build; the weekly upgrade installs it
"
    done
    [ -n "$mb$ub$xb$sb" ] || echo "  ok      in sync"

    bound_step 300 brew list --cask 2>/dev/null | sort > "$tmp/have.cask"
    manifest cask > "$tmp/want.cask"
    echo "casks"
    mc=$(comm -13 "$tmp/have.cask" "$tmp/want.cask")
    xc=$(comm -23 "$tmp/have.cask" "$tmp/want.cask")
    status_line missing "$mc"
    status_line extra "$xc"
    [ -n "$mc$xc" ] || echo "  ok      in sync"
    sp=$(stale_pins) || sp="unknown (brew could not list its pins)"
    status_line pinned "$sp"
    bp=$(unallowed_python) || bp="unknown (sd-serve's python3 did not answer)"
    status_line "not allowed" "$bp"
    # Its report half only: status --apply stays read-only. A probe that
    # fails is unknown, not clean (sd:14458).
    mo=$(APPLY=0; mosh_firewall) || mo="$mo
  UNKNOWN mosh firewall probe exited $?"
    mf=$(printf '%s\n' "$mo" | grep -E 'DIFFERS|UNKNOWN' || :)
    [ -z "$mf" ] || printf '%s\n' "$mf"
    # A stale or silent tailscaled is drift too (sd:9282).
    td=$(APPLY=0; tailscale_daemon_match | grep -E 'DIFFERS|FAILED' || :)
    [ -z "$td" ] || printf '%s\n' "$td"
    for v in "$mt" "$mb" "$ub" "$sb" "$xb" "$mc" "$xc" "$sp" "$bp" "$mf" "$td"; do
      drift=$((drift + $(printf '%s' "$v" | grep -c . || :)))
    done
  else
    echo "brew    : MISSING"
  fi
  echo
  # Every reporting stage folds into the drift count. Before this, status
  # covered brew, casks and dotfiles only, so the nightly drift cron could not
  # see a macOS key, an Obsidian plugin or an iTerm2 prefs folder that had
  # diverged — and reported 0 while three macos keys were unset.
  # Every stage that compares something goes in. It used to be these six,
  # so the nightly drift job could not see a cron plist, a launch agent, an
  # App Store app, a bin link, a tooling hook or a system setting that had
  # diverged — including, for weeks, nine plists that were all stale.
  #
  # `repos` was the last one out, for want of a read-only verb — `list`
  # printed the configured fleet without touching disk and `sync` clones.
  # repo-sync grew `check` for exactly this, so every comparing stage is now
  # here and the nightly job sees all of them.
  # `sd` is the database and the dashboard's route: two of criterion 22's four
  # drift items (the one-database design, sd:234); the other
  # two were the agents stage's rows for <prefix>.sd-dashboard and the
  # runner, which is gone.
  # Every stage but brew, which has its block above; read from STAGES, as a
  # hand copy of it drifts (sd:3548).
  for st in $STAGES; do
    [ "$st" != brew ] || continue
    status_stage "$st"
    echo
  done
  # Read-only and outside the drift count: see hub_ready.
  if [ -e "$SD_HUB_CONFIG" ] || [ -f "$PROMOTE_MARKER" ] || [ -f "$UNDO_MARKER" ] || [ -e "$DRILL_HOME" ] || hub_role; then
    if no_standby; then
      echo "== hub-ready"
      echo "  skip    not a standby: no $STANDBY_JOBS job file outside the shared cron-jobs/jobs, and no hourly backup root set here; nothing checked"
    else
      hub_ready stamp
    fi
    echo
  fi
  # A 02:xx cron job runs only on a repeating wake (.claude/rules/cron-wake.md).
  # pmset lists it as "wakepoweron at"; a failed read is unknown, not clean.
  if ! sched=$(pmset -g sched 2>/dev/null); then
    echo "wake    : UNKNOWN (pmset -g sched failed)"; drift=$((drift + 1))
  elif ! printf '%s\n' "$sched" | sed -n '/^Repeating/,/^[^ ]/p' | grep -qE 'wake(poweron)? at'; then
    echo "wake    : MISSING (sudo pmset repeat wakeorpoweron MTWRFSU 02:40:00)"; drift=$((drift + 1))
  fi
  echo "drift   : $drift item(s)"
  # --fail-on-drift turns drift into exit 1, which is what lets a cron job
  # (as its last step) route "this machine drifted" into a failure report
  # that Today shows. In-place drift (DIFFERS: a file edited here, a setting
  # changed by hand) waits for a person to pick a side, so it failed the
  # nightly every night until then: 8 of 10 nightly failures (sd:5064). It
  # prints one SD_REPORT_ATTENTION line per finding instead, with no date, so
  # the same lines fold into the open report; the rest of the drift is what
  # the update before it could not fix, and still exits 1.
  [ "$FAIL_ON_DRIFT" -eq 1 ] || return 0
  printf '%s' "$differs" | awk -v p="SD_REPORT_ATTENTION: drift on $(hostname -s): " 'NF { print p $0 }'
  if [ "$drift" -gt "$(printf '%s' "$differs" | grep -c . || :)" ]; then
    exit 1
  fi
}
