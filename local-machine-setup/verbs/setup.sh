# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the setup verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# defaults read prints bools as 1/0; manifests may say true/false. Normalize
# before comparing so `autohide bool true` matches a read of `1`.
norm_eq() {
  typ="$1"; a="$2"; b="$3"
  if [ "$typ" = "bool" ]; then
    case "$a" in true|TRUE|yes|YES) a=1 ;; false|FALSE|no|NO) a=0 ;; esac
    case "$b" in true|TRUE|yes|YES) b=1 ;; false|FALSE|no|NO) b=0 ;; esac
  fi
  [ "$a" = "$b" ]
}

cmd_setup() {
  valid_profile "$1"
  PROFILE="$1"
  echo "profile : $PROFILE (new machine)"
  echo "repo    : $ROOT"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  if [ "$APPLY" -eq 1 ]; then
    mkdir -p "$STATE_DIR"
    echo "$PROFILE" > "$STATE_FILE"
  fi
  do_stages "$2"
}

# Homebrew runs `sudo --reset-timestamp` at the start of every brew command
# (brew.sh), unless HOMEBREW_NO_SUDO is set. A read-only run's own `brew list`
# therefore erased the ticket the operator cached with `sudo -v`, and the
# Spotlight read, which runs later, deferred on "no sudo ticket". A run that
# changes nothing needs no brew sudo, so it keeps the ticket.
keep_sudo_ticket() {
  HOMEBREW_NO_SUDO=1
  export HOMEBREW_NO_SUDO
}

cmd_update() {
  load_profile
  [ "$APPLY" -eq 1 ] || keep_sudo_ticket
  echo "profile : $PROFILE (recorded in $STATE_FILE)"
  echo "repo    : $ROOT"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  prune_backups
  do_stages "$1"
}
