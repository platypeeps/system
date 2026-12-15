# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the satellite stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# A satellite of the sd hub (step 9 of the second-machine plan): the
# profile's `.satellite` names the hub as `host` or `host:port`. The checks
# run in the pack's lib/ (`sd_db.satellite`, under `-I`), because the build
# that must match the hub's is the one every caller runs, not this checkout
# and not a copy in the pack's venv (sd:3279). The stage installs no
# LaunchAgent and no sd cron job.
stage_satellite() {
  echo "== satellite"
  hubs=$(manifest satellite)
  # A satellite runs no hub service (prd R5). Detect only: the operator
  # decides which role is wrong. On a hub profile the sd stage's one EXTRA
  # for hub.json names the conflict instead (criterion 7).
  if ! plain_hub && hub_holder; then
    echo "  SKIP    this machine holds the hub role (promoted): no hub.json, the database is here, and sd-db fence reads holder"
    return 0
  fi
  if ! sd_in_profile && is_satellite; then
    for sho in $SD_HUB_ONLY_AGENTS; do
      sho_label="$LABEL_PREFIX.$sho"
      sho_plist="$HOME/Library/LaunchAgents/$sho_label.plist"
      if [ -e "$sho_plist" ]; then
        echo "  EXTRA   $sho_plist — hub only, and this machine is a satellite; remove it by hand"
      elif launchctl print "gui/$(id -u)/$sho_label" >/dev/null 2>&1; then
        echo "  EXTRA   $sho_label loaded with no plist — hub only, and this machine is a satellite; boot it out by hand"
      fi
    done
  fi
  if [ -z "$hubs" ]; then
    echo "  SKIP    no sd hub in this profile ($PROFILE.satellite)"
    return 0
  fi
  if [ "$(printf '%s\n' "$hubs" | wc -l | tr -d ' ')" -gt 1 ]; then
    echo "  DIFFERS $PROFILE.satellite names more than one hub: $(printf '%s' "$hubs" | tr '\n' ' ')"
    return 0
  fi
  if sd_in_profile; then
    echo "  DIFFERS $PROFILE.satellite names the hub $hubs, and $PROFILE.agent runs the hub's agents; the hub cannot be its own satellite — remove $PROFILE.satellite"
    return 0
  fi
  host=${hubs%%:*}
  port=
  case "$hubs" in *:*) port=${hubs##*:} ;; esac
  # `update satellite` runs no bin stage; Jev's own switch goes off here too.
  # No shadow file: jev.sh defaults to the local Kev; no file, shadow off.
  jev_profile_off
  if [ ! -x "$SD_DB_PYTHON" ]; then
    echo "  MISSING sd_db: no interpreter at $SD_DB_PYTHON — install the pack (python3 bin/sd_install.py --user), then rerun"
    return 0
  fi
  # Without it the import falls through to a copy installed in the interpreter.
  if [ ! -f "$SD_PACK_ROOT/lib/sd_db/__init__.py" ]; then
    echo "  MISSING sd_db: no $SD_PACK_ROOT/lib/sd_db/__init__.py — move the pack to the hub's pin: local-repo-sync/repo-sync.sh follow"
    return 0
  fi
  set -- --hub "$host"
  [ -z "$port" ] || set -- "$@" --port "$port"
  # The hub's tailnet IP goes in hub.json beside the name: sd dials it, and
  # the Codex sandbox lets only it through (sd:10754). No answer passes no
  # --address, and the pack keeps the one hub.json holds.
  if command -v tailscale >/dev/null 2>&1 && sa_ip=$(bound_step 30 tailscale ip -4 "$host" 2>/dev/null); then
    sa_ip=$(printf '%s\n' "$sa_ip" | sed -n 1p)
    [ -z "$sa_ip" ] || set -- "$@" --address "$sa_ip"
  fi
  if [ "$APPLY" -eq 1 ]; then set -- "$@" --apply; fi
  # On a build mismatch the remedy is `repo-sync.sh follow`, which moves the
  # pack to the hub's pin. No source checkout is named: self-install (sd:2802)
  # exported a source checkout, not the hub's build, and from lib/ it finds no
  # venv to install into, so it refuses (sd:3279).
  if out=$("$SD_DB_PYTHON" -I -c "$SD_DB_RUN_LIB" "$SD_PACK_ROOT/lib" sd_db.satellite "$@" 2>&1 </dev/null); then
    printf '%s\n' "$out"
  else
    rc=$?
    printf '%s\n' "$out" | sed 's/^/          /'
    echo "  DIFFERS sd_db satellite check failed under $SD_DB_PYTHON (exit $rc)"
  fi
  stage_satellite_codex
}

# Codex's sandbox reaches the hub and nothing else: a permissions profile
# whose SOCKS5 proxy allows only the IP hub.json's `address` names, the one
# sd dials, read after the run above wrote it (sd:10754). Codex 0.171 checks
# the host, not the port; loopback stays shut. The rest of the file stays.
stage_satellite_codex() {
  sc_toml="$HOME/.codex/config.toml"
  command -v codex >/dev/null 2>&1 && [ -f "$sc_toml" ] || return 0
  sc_gap=$(python3 "$DIR/claude_settings.py" codex-hub-missing "$sc_toml" "$SD_HUB_CONFIG" 2>/dev/null) \
    || sc_gap="DIFFERS codex config.toml does not read; sd-hub profile not checked"
  case $sc_gap in
    '') echo "  ok      codex config.toml sd-hub profile" ;;
    SKIP*) echo "  SKIP    codex sd-hub profile: ${sc_gap#SKIP }" ;;
    DIFFERS*) echo "  $sc_gap" ;;
    *)
      case $sc_gap in MISSING*) echo "  $sc_gap" ;; *) echo "  STALE   ${sc_gap#STALE }" ;; esac
      if run_ok backup_file "$sc_toml"; then
        run python3 "$DIR/claude_settings.py" codex-hub-merge "$sc_toml" "$SD_HUB_CONFIG"
      fi
      ;;
  esac
}
