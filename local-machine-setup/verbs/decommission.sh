# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the decommission verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Decommission helper. Read-only by default: shows unpushed/dirty repos and
# the manual sign-off list. --apply performs only the reversible cleanup
# (uninstall cron jobs, unload+remove manifest LaunchAgents). Destructive
# steps (removing ~/.ssh, wiping .env files) stay manual on purpose.
cmd_decommission() {
  echo "decommission : $(hostname -s)"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo

  # --apply dismantles the machine's automation (cron jobs, launch agents).
  # That must never happen from a stray shell history replay or a script
  # calling the wrong verb, so it demands the word typed back on a TTY.
  if [ "$APPLY" -eq 1 ]; then
    echo "  WARNING: this uninstalls ALL cron jobs and the manifest launch"
    echo "  agents on $(hostname -s). Only do this to retire the machine."
    if [ ! -t 0 ]; then
      echo "  refusing: --apply needs an interactive terminal to confirm" >&2
      exit 1
    fi
    printf '  type "decommission" to continue: '
    IFS= read -r answer
    if [ "$answer" != "decommission" ]; then
      echo "  aborted — nothing was changed" >&2
      exit 1
    fi
    echo
  fi

  echo "== repos with work that would be lost (commit/push these first)"
  found=0
  for g in "$HOME"/repos/.git "$HOME"/repos/*/.git "$HOME"/repos/*/*/.git; do
    [ -e "$g" ] || continue
    d=${g%/.git}
    dirty=$(git -C "$d" status --porcelain 2>/dev/null | head -1)
    ahead=$(git -C "$d" log --branches --not --remotes --oneline 2>/dev/null | head -1)
    if [ -n "$dirty" ] || [ -n "$ahead" ]; then
      found=1
      flags=""
      [ -n "$dirty" ] && flags="dirty"
      [ -n "$ahead" ] && flags="$flags unpushed"
      echo "  !!      ${d#"$HOME"/}: $flags"
    fi
  done
  [ "$found" -eq 0 ] && echo "  ok      everything committed and pushed"
  echo

  echo "== cron jobs (local-cron-jobs)"
  FAILED_LOG=$(mktemp)
  run "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall --all
  echo

  echo "== launch agents (manifest)"
  # load_profile dies without a recorded profile, and the cron jobs are gone by
  # now: the run must reach the sign-off list. Resolve the profile as doctor
  # does, and report an unusable one as a failure (sd:3545).
  doctor_profile
  labels=""
  if [ -d "$PROFILE_DIR" ] && [ -n "$PROFILE" ] && known_profiles | grep -qxF "$PROFILE"; then
    labels=$(manifest agent)
  else
    note_failure "launch agents not removed: no usable profile (recorded: '${PROFILE:-none}'); boot out the ${LABEL_PREFIX}.* agents by hand" 1
  fi
  for label in $labels; do
    dst="$HOME/Library/LaunchAgents/$label.plist"
    if [ -f "$dst" ]; then
      # The plist goes only once launchd holds no job under the label: a
      # removed plist under a loaded job leaves nothing to boot it out from.
      if agent_bootout "$label"; then
        run rm "$dst"
      else
        echo "  KEPT    $dst — $label is still loaded; boot it out, then remove the file"
      fi
    else
      echo "  --      $label not installed"
    fi
  done
  echo

  cat <<'DECOMEOF'
== manual sign-offs and exports (nothing below is automated)
  - export app settings nothing else keeps; back up home folders
  - make sure every ~/.ssh key and certificate is in your password manager
  - sign out of every cloud, chat and store account; deregister devices
  - remove global accounts, then: rm -rf ~/.ssh   (LAST, by hand)
  - live secrets on this machine: ~/.config/shell/env.sh,
    ~/.bash_profile and the .env files under $SYSTEM_TOOLS_CONFIG — wipe
    by hand before the disk leaves you
DECOMEOF
  if [ -f "$CONFIG_DIR/decommission.txt" ]; then
    echo
    cat "$CONFIG_DIR/decommission.txt"
  fi
  report_failures
}
