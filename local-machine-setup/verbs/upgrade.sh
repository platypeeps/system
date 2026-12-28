# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the upgrade verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# 0 when the login Keychain holds SUDO_KEYCHAIN, 1 when it does not, 2 when
# `security` gave no answer (its code in sk_rc): a failed probe is no "no".
# It reads the item's attributes, never its password.
sudo_keychain_item() {
  sk_rc=0
  bound_step 30 "$SECURITY" find-generic-password -a "$(id -un)" -s "$SUDO_KEYCHAIN" \
    > /dev/null 2>&1 < /dev/null || sk_rc=$?
  case $sk_rc in
    0) return 0 ;;
    44) return 1 ;;  # errSecItemNotFound
    *) return 2 ;;
  esac
}

# 0 when sudo can read its password through sudo-askpass.sh (sd:6312): an
# --apply run with no terminal, and the Keychain item holds the password.
# The item is probed once a run; ASKPASS_READY keeps the answer.
askpass_ready() {
  [ "$APPLY" -eq 1 ] && [ "$ATTENDED" -eq 0 ] || return 1
  if [ -z "$ASKPASS_READY" ]; then
    if sudo_keychain_item; then
      ASKPASS_READY=yes
    else
      ASKPASS_READY=no
      echo "  --      no askpass: Keychain item $SUDO_KEYCHAIN not read (security exit $sk_rc)"
    fi
  fi
  [ "$ASKPASS_READY" = yes ]
}

# The casks that need sudo and that brew calls outdated, upgraded with
# SUDO_ASKPASS set to sudo-askpass.sh (sd:6312): an unattended run has no
# terminal for sudo's password, and the Keychain item holds it. Only on a
# run with no terminal; without the item, the greedy sweep after it defers
# them for sudo, as before. sudo_casks names them (sd:6927).
askpass_upgrade() {
  askpass_ready || return 0
  if ! au_want=$(sudo_casks); then
    failed="$failed, brew cask info"
    return 0
  fi
  [ -n "$au_want" ] || return 0
  if ! au_out=$(bound_step 300 brew outdated --cask --greedy --quiet 2>/dev/null); then
    failed="$failed, brew cask list"
    return 0
  fi
  au_casks=$(printf '%s\n' "$au_out" | drop_brew_skipped | awk -v want="$au_want" '
      BEGIN { n = split(want, w, " "); for (i = 1; i <= n; i++) ok[w[i]] = 1 }
      { name = $1; sub(/.*\//, "", name); if (name in ok) print name }' | tr '\n' ' ' | sed 's/ $//')
  [ -n "$au_casks" ] || return 0
  SUDO_ASKPASS="$DIR/sudo-askpass.sh"
  export SUDO_ASKPASS
  # shellcheck disable=SC2086 # one word per cask name
  sweep_step "brew upgrade --cask (askpass)" 1800 brew upgrade --cask --greedy $au_casks
  unset SUDO_ASKPASS
}

# sudo_casks: the installed casks whose upgrade calls sudo, space-separated
# (sd:6927): a pkg installer, an uninstall that runs pkgutil or unloads a
# kext, any uninstall delete, which brew always runs under sudo (sdm's
# socket in its own app, sd:8101), or an artifact target or uninstall rmdir
# outside the brew prefix, $HOME and /Applications, such as docker-desktop's
# /usr/local/bin on Apple silicon and dropbox's /Library/DropboxHelperTools
# (sd:7248). A zap runs only on `brew uninstall --zap`. Plus the optional
# MACHINE_SETUP_SUDO_CASKS, for a cask the rule misses. Exit 1 when brew
# info does not answer.
sudo_casks() {
  sc_prefix=$(bound_step 60 brew --prefix 2>/dev/null) || return 1
  sc_info=$(bound_step 300 brew info --json=v2 --installed --cask 2>/dev/null) || return 1
  printf '%s' "$sc_info" | python3 -c '
import json, sys
extra = sys.argv[1].split() if sys.argv[1] != "change-me" else []
roots = [r.rstrip("/") + "/" for r in sys.argv[2:] if r]
def outside(path):
    return isinstance(path, str) and path.startswith("/") and not any(path.startswith(r) for r in roots)
def needs_sudo(artifacts):
    for a in artifacts:
        if not isinstance(a, dict):
            continue
        if "pkg" in a:
            return True
        for u in a.get("uninstall", []):
            if not isinstance(u, dict):
                continue
            if "pkgutil" in u or "kext" in u or u.get("delete"):
                return True
            paths = u.get("rmdir", [])
            if any(outside(p) for p in ([paths] if isinstance(paths, str) else paths)):
                return True
        if outside(a.get("target")):
            return True
    return False
casks = [c["token"] for c in json.load(sys.stdin).get("casks", []) if needs_sudo(c.get("artifacts", []))]
print(" ".join(casks + [c for c in extra if c not in casks]))' \
    "${MACHINE_SETUP_SUDO_CASKS:-}" "$sc_prefix" "$HOME" /Applications
}

# Whether $ds_list, sudo's listing of this user's rules, allows command $1
# with no password: a rule line that ends in "NOPASSWD: $1".
ds_allows() {
  printf '%s\n' "$ds_list" | awk -v want="NOPASSWD: $1" '{ sub(/[ \t]+$/, "") }
    substr($0, length($0) - length(want) + 1) == want { found = 1 } END { exit !found }'
}

# Doctor's lines for unattended sudo (sd:6312), on each machine: the operator
# makes the Keychain item and installs the repair drop-in there. A missing one
# is a finding naming that step, not a failure.
doctor_unattended_sudo() {
  if sudo_keychain_item; then
    echo "  ok      Keychain item $SUDO_KEYCHAIN (sudo askpass)"
  elif [ "$sk_rc" -eq 44 ]; then
    echo "  WARN    no Keychain item $SUDO_KEYCHAIN — run in a terminal: security add-generic-password -a \"\$(id -un)\" -s $SUDO_KEYCHAIN -T /usr/bin/security -w"
  else
    echo "  WARN    Keychain item $SUDO_KEYCHAIN unknown: security exited $sk_rc"
  fi
  if [ ! -e "$REPAIRS_SUDOERS" ]; then
    # The whole command, as the Keychain line above prints its own (sd:8607):
    # the two substitutions stay unexpanded, so the operator's own shell fills
    # in this machine's account and brew prefix. visudo -cf checks the file
    # before install puts it where sudo reads it.
    ds_tmp=/tmp/machine-setup-repairs
    echo "  WARN    no repair sudoers drop-in at $REPAIRS_SUDOERS — run in a terminal: sed -e \"s/change-me/\$(id -un)/\" -e \"s|HOMEBREW_PREFIX|\$(brew --prefix)|\" $DIR/machine-setup-repairs.sudoers.example > $ds_tmp && sudo visudo -cf $ds_tmp && sudo install -m 440 -o root -g wheel $ds_tmp $REPAIRS_SUDOERS"
    return 0
  fi
  # sudo lists the user's rules; `sudo -n -l <command>` passes any command
  # that (ALL) ALL allows, password or not, so the listing is read instead.
  # -n: doctor never prompts.
  ds_rc=0
  ds_list=$(bound_step 30 sudo -n -l 2>/dev/null) || ds_rc=$?
  if [ "$ds_rc" -ne 0 ]; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS unknown: sudo -n -l exited $ds_rc"
    return 0
  fi
  # local-fseventsd's TERM (sd:8579): a drop-in installed before it has no
  # such line, and the hourly repair then asks for a password (sd:8598).
  # The line names no brew path, so it needs no brew --prefix.
  ds_term="/usr/bin/pkill -TERM -x fseventsd"
  if ds_allows "$ds_term"; then
    echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS allows $ds_term"
  else
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS does not allow $ds_term without a password — add its line from $DIR/machine-setup-repairs.sudoers.example: sudo visudo -f $REPAIRS_SUDOERS"
  fi
  # The brew stage restarts tailscaled through launchd, under whichever
  # brew label runs it, so both lines name no brew path (sd:13549). The
  # old root brew restart left root-owned files in the keg; the stage
  # falls back to it only while the kickstart line is missing.
  ds_kicks="/bin/launchctl kickstart -k system/sh.brew.tailscale
/bin/launchctl kickstart -k system/homebrew.mxcl.tailscale"
  if printf '%s\n' "$ds_list" | grep -qF "services restart tailscale"; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS allows brew services restart tailscale, a root brew the restart takes only while no kickstart line is there — drop that line once both are: sudo visudo -f $REPAIRS_SUDOERS"
  fi
  if tailscale_runs_app; then
    # The app's daemon is no brew service: the lines repair nothing here
    # (sd:6475), so their absence is ok and their presence dead lines.
    ds_dead=$(printf '%s\n' "$ds_kicks" | while IFS= read -r ds_k; do
      if ds_allows "$ds_k"; then printf '%s, ' "$ds_k"; fi; done)
    if [ -n "$ds_dead" ]; then
      echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS allows ${ds_dead%, }, dead with the tailscale-app cask — drop that line: sudo visudo -f $REPAIRS_SUDOERS"
    else
      echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS (tailscale-app: no restart line)"
    fi
    return 0
  fi
  ds_missing=$(printf '%s\n' "$ds_kicks" | while IFS= read -r ds_k; do
    if ! ds_allows "$ds_k"; then printf '%s, ' "$ds_k"; fi; done)
  if [ -n "$ds_missing" ]; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS does not allow ${ds_missing%, } without a password — add its lines from $DIR/machine-setup-repairs.sudoers.example: sudo visudo -f $REPAIRS_SUDOERS"
  else
    echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS"
  fi
}

# Rust comes from rustup alone. Brew upgrades rustup itself, so no
# self-update; nothing else moved the stable toolchain (sd:7230). No outdated
# list tracks it, so upgrade-report calls it in a quiet week too.
rustup_sweep() {
  if command -v rustup >/dev/null 2>&1; then
    sweep_step "rustup update stable" 600 rustup update stable --no-self-update
  fi
}

# `sudo brew services start|restart tailscale` leaves root-owned files in
# its keg, and brew, which refuses to run as root, cannot remove them: the
# cleanup failed every week (sd:8241). Upgrades and installs clean up too,
# and the brew stage restarts tailscaled (sd:9282). Keeps the operator's
# own list, and adds tailscale once.
# ponytail: old tailscale kegs stay; remove them by hand with sudo.
# An install or upgrade removes no old keg either: a process may run from
# one. The cleanups that ask first (st_keep_running_python) do (sd:14143).
brew_cleanup_env() {
  HOMEBREW_NO_INSTALL_CLEANUP=1
  export HOMEBREW_NO_INSTALL_CLEANUP
  case ",${HOMEBREW_NO_CLEANUP_FORMULAE:-}," in
    *,tailscale,*) ;;
    *) HOMEBREW_NO_CLEANUP_FORMULAE="${HOMEBREW_NO_CLEANUP_FORMULAE:+$HOMEBREW_NO_CLEANUP_FORMULAE,}tailscale"
       export HOMEBREW_NO_CLEANUP_FORMULAE ;;
  esac
  echo "  SKIP    brew cleanup of tailscale: sudo brew services leaves root-owned files"
}

# The tailscale-app cask's upgrade can leave the app stopped or hung, and a
# satellite then loses the hub until someone runs `tailscale up` (sd:15242).
# Not tied to the cask list: the askpass sweep upgrades it before that list
# is read. The app's own CLI is asked, as another `tailscale` on PATH may
# answer for another daemon.
tailscale_app_up() {
  tailscale_runs_app || return 0
  ta_cli="$APPLICATIONS_DIR/Tailscale.app/Contents/MacOS/Tailscale"
  [ -x "$ta_cli" ] || { echo "  SKIP    tailscale-app check: no $ta_cli"; return 0; }
  if ! tailscale_app_running; then
    echo "  DIFFERS tailscale-app is not connected"
    run_ok bound_step 60 "$ta_cli" up || return 1
    [ "$APPLY" -eq 1 ] || return 0
    tailscale_app_running || { note_failure "tailscale-app still not connected after tailscale up" 1; return 1; }
  fi
  echo "  ok      tailscale-app connected"
}

tailscale_app_running() {
  bound_step 20 "$ta_cli" status --json 2>/dev/null | grep -q '"BackendState": *"Running"'
}

# Maintenance sweep: refresh what is already installed. Dry run by default
# like every other mutating verb. A step that fails or times out does not stop
# the sweep; the steps after it still run, and the sweep exits 1 naming it.
# A step that needs sudo is deferred, not failed (sweep_step).
cmd_upgrade() {
  echo "upgrade : brew, App Store and .release maintenance sweep"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  failed=""
  ASKPASS_READY=""
  if command -v brew >/dev/null 2>&1; then
    brew_cleanup_env
    run_step 600 brew update || failed="$failed, brew update"
    # The brew stage's unpin (sd:6433) first: the weekly sweep can run
    # before the nightly update --apply, and a stale python pin fails
    # `brew upgrade` on a dependent that needs a newer one (sd:6448).
    if pins=$(stale_pins); then
      for f in $pins; do
        echo "  DIFFERS $f pinned"
        run_step 300 brew unpin "$f" || failed="$failed, brew unpin $f"
      done
    else
      failed="$failed, brew pin list"
    fi
    # Formulae only: bare `brew upgrade` takes casks too, with no askpass and
    # past BREW_SKIPPED_CASKS, and failed the step on them (sd:8101).
    sweep_step "brew upgrade" "$SOURCE_BUILD_BOUND" brew upgrade --formula
    tailscale_daemon_match || failed="$failed, tailscaled"
    # The profile's missing formulae: the brew stage leaves one that needs a
    # source build to this sweep (sd:7103).
    fw=$(formula_wants) || failed="$failed, brew formula list"
    # shellcheck disable=SC2086 # one word per formula name
    [ -z "$fw" ] || sweep_step "brew install" "$SOURCE_BUILD_BOUND" brew install --formula $fw
    python_firewall || failed="$failed, python firewall"
    mosh_firewall || failed="$failed, mosh firewall"
    # After python_firewall, which says whether sd-serve may restart onto
    # the new python; before the cleanup, which asks again.
    python_services || failed="$failed, python services"
    # --greedy takes casks with `auto_updates true` too, whose own updaters
    # stage_macos turns off where the app holds a TCC grant (sd:3062). It
    # moves Claude Code too, the claude-code@latest cask, whose own updater
    # the settings baseline turns off (sd:3033, sd:4738).
    # The cask names are listed, not left to brew, so that
    # BREW_SKIPPED_CASKS stay out of the sweep (sd:7058).
    askpass_upgrade
    if cu_out=$(bound_step 300 brew outdated --cask --greedy --quiet 2>/dev/null); then
      cu_casks=$(printf '%s\n' "$cu_out" | drop_brew_skipped | tr '\n' ' ' | sed 's/ $//')
      # shellcheck disable=SC2086 # one word per cask name
      [ -z "$cu_casks" ] || sweep_step "brew upgrade --cask --greedy" 1800 brew upgrade --cask --greedy $cu_casks
    else
      failed="$failed, brew cask list"
    fi
    # Bounded from a terminal too: a hung app CLI never ends, and it asks
    # for no password (sd:15242).
    (ATTENDED=0; tailscale_app_up) || failed="$failed, tailscale-app"
    claude_quarantine || failed="$failed, claude quarantine"
    codex_quarantine || failed="$failed, codex quarantine"
    brew_python_lib
    if ! mark_profile_formulae; then
      failed="$failed, brew tab"
      echo "  SKIP    brew cleanup: a profile formula is not marked installed on request"
    elif [ "$APPLY" -eq 1 ] && ! st_keep_running_python; then
      failed="$failed, brew cleanup"
    else
      run_step 600 brew cleanup --prune=all || failed="$failed, brew cleanup"
    fi
  else
    echo "  brew MISSING — https://brew.sh"
  fi
  if command -v mas >/dev/null 2>&1; then
    # One bounded call per app, by id (sd:7199): in one call for all, an
    # update storedownloadd never finishes held every other app behind it
    # until the bound (sd:7188). A line with no id is skipped, as `mas
    # upgrade` with no id takes every app at once.
    # Each upgrade needs root; mas asks sudo itself, which has no terminal
    # in an unattended run. With the askpass item, each runs as root
    # through sudo -A instead (sd:7248); without it, sweep_step defers it.
    if mas_list=$(bound_step 300 mas outdated 2>/dev/null); then
      mas_ids=$(printf '%s\n' "$mas_list" | awk '$1 ~ /^[0-9]+$/ { print $1 }')
      mas_path=
      if [ -n "$mas_ids" ] && askpass_ready; then
        mas_path=$(command -v mas)
        SUDO_ASKPASS="$DIR/sudo-askpass.sh"
        export SUDO_ASKPASS
      fi
      # A running app makes the installer ask, and no one answers in an
      # unattended run (sd:7330): lib/mas_app.sh quits one the operator
      # listed in MAS_QUIT_APP_IDS first and opens it again after. A dry
      # run quits nothing.
      command -v st_bounded >/dev/null 2>&1 || . "$ROOT/lib/bounded.sh"
      command -v st_mas_quit >/dev/null 2>&1 || . "$ROOT/lib/mas_app.sh"
      mas_bad=$(st_mas_bad_ids)
      if [ -n "$mas_bad" ]; then
        printf '%s\n' "$mas_bad" | sed 's/^/  FAILED  MAS_QUIT_APP_IDS in shared.env: not an App Store id: /'
        failed="$failed, MAS_QUIT_APP_IDS"
      fi
      for mas_id in $mas_ids; do
        mas_name=$(printf '%s\n' "$mas_list" | awk -v id="$mas_id" '$1 == id { print; exit }' |
          sed -e 's/^ *[0-9]* *//' -e 's/ *([^()]*)$//')
        # An Xcode install swaps the compiler under a gate or a build
        # (sd:14358). Skipped, not failed: it stays outdated for the next run.
        # lib/reclaim.py: any exit but 0 is busy, a crash too (sd:14456).
        if [ "$APPLY" -eq 1 ] && ! mas_busy=$(python3 "$ROOT/lib/reclaim.py" idle --mas-id "$mas_id" < /dev/null); then
          echo "  SKIP    mas upgrade $mas_id ($mas_name): ${mas_busy:-the busy check failed}; the next run tries again"
          continue
        fi
        quit_rc=0
        [ "$APPLY" -ne 1 ] || st_mas_quit "$APPLICATIONS_DIR" "$mas_id" "$mas_name" || quit_rc=$?
        if [ "$quit_rc" -eq 1 ]; then
          echo "  FAILED  $mas_name did not quit within ${ST_MAS_QUIT_WAIT:-15} s; mas upgrade $mas_id skipped"
          failed="$failed, mas upgrade $mas_id ($mas_name did not quit)"
        elif [ "$quit_rc" -ne 0 ]; then
          # Not listed: a TERM can lose its unsaved state.
          echo "  FAILED  $mas_name is running; quit it and the next run upgrades it"
          failed="$failed, mas upgrade $mas_id ($mas_name is running)"
        elif [ -n "$mas_path" ]; then
          sweep_step "mas upgrade $mas_id (askpass)" "$MAS_APP_BOUND" sudo -A "$mas_path" upgrade "$mas_id"
        else
          sweep_step "mas upgrade $mas_id" "$MAS_APP_BOUND" mas upgrade "$mas_id"
        fi
        if ! st_mas_reopen; then
          echo "  FAILED  $mas_name not reopened after its upgrade"
          failed="$failed, reopen $mas_name"
        fi
      done
      unset SUDO_ASKPASS
    else
      failed="$failed, mas outdated"
    fi
  else
    echo "  mas MISSING (brew install mas)"
  fi
  rustup_sweep
  release_sweep
  echo
  report_deferred upgrade
  echo "  afterwards: $(basename "$0") status   # drift check"
  if [ -n "$failed" ]; then
    echo "  failed steps: ${failed#, }"
    return 1
  fi
}

# outdated_lists before|after: what brew and mas call outdated, one sorted
# file per kind under $tmp. Each query is a bounded step; one that fails or
# times out leaves its file empty and names its kind in unknown.<when>: an
# unknown list is not "nothing outdated" (sd:3536). Casks are asked with
# --greedy, as cmd_upgrade upgrades them, so a self-updating cask is in both.
outdated_lists() {
  : > "$tmp/unknown.$1"
  run_step 300 brew outdated --formula --quiet > "$tmp/raw" 2>/dev/null || echo formula >> "$tmp/unknown.$1"
  sort "$tmp/raw" > "$tmp/formula.$1"
  run_step 300 brew outdated --cask --greedy --quiet > "$tmp/raw" 2>/dev/null || echo cask >> "$tmp/unknown.$1"
  drop_brew_skipped < "$tmp/raw" | sort > "$tmp/cask.$1"
  : > "$tmp/mas.$1"
  if command -v mas >/dev/null 2>&1; then
    run_step 300 mas outdated > "$tmp/raw" 2>/dev/null || echo mas >> "$tmp/unknown.$1"
    # mas pads its columns to the longest name listed: a line changes when
    # another app leaves the list, so compare the trimmed line (sd:7199).
    sed -e 's/^ *//' -e 's/  */ /g' "$tmp/raw" | sort > "$tmp/mas.$1"
  fi
  # The .release entries whose latest tag is not the one installed (sd:4853).
  release_outdated > "$tmp/raw" || echo release >> "$tmp/unknown.$1"
  awk '$2 != "unknown" { print $1 }' "$tmp/raw" | sort > "$tmp/release.$1"
}

# sudo_kind formula|cask|mas: true when the sweep deferred that kind's upgrade
# for sudo (sweep_step); its leftovers are then commands to run in a terminal.
sudo_kind() {
  case $1 in
    formula) printf '%s' "$DEFERRED" | grep -q '^    brew upgrade --formula$' ;;
    cask) printf '%s' "$DEFERRED" | grep -q '^    brew upgrade --cask' ;;
    mas) printf '%s' "$DEFERRED" | grep -q '^    mas upgrade' ;;
    *) return 1 ;;
  esac
}

# sudo_commands formula|cask|mas: each leftover of that kind as the command
# that upgrades it. A `mas outdated` line is `<id> <name> (<versions>)`.
sudo_commands() {
  case $1 in
    formula) sed 's/^/brew upgrade /' "$tmp/formula.after" ;;
    cask) sed 's/^/brew upgrade --cask /' "$tmp/cask.after" ;;
    mas) awk '{ id = $1; $1 = ""; sub(/^ /, "")
                if (id ~ /^[0-9]+$/) print "mas upgrade " id "  # " $0; else print "mas upgrade  # " id " " $0 }' "$tmp/mas.after" ;;
  esac
}

# grant_paths before|after: the paths whose change drops a macOS grant, one
# file per kind under $tmp. The claude-code@latest cask links `claude` on PATH
# to a versioned Caskroom binary, and `brew upgrade python` moves the Cellar
# path (.claude/rules/macos-tcc.md).
grant_paths() {
  readlink "$(command -v claude 2>/dev/null)" > "$tmp/claude.$1" 2>/dev/null || :
  : > "$tmp/python.$1"
  if command -v brew >/dev/null 2>&1; then
    _cellar=$(bound_step 60 brew --cellar 2>/dev/null) || _cellar=""
    if [ -n "$_cellar" ]; then
      ls -d "$_cellar"/python@*/* 2>/dev/null | sort > "$tmp/python.$1" || :
    fi
  fi
}

# The AI-app inventory, captured after the upgrades and before the grants
# probe, in both paths: this run holds the only capture (sd:3062). Writes
# $tmp/inventory, the mail's section, and returns capture's code; the
# caller reports a failure and goes on to the probe.
inventory_capture() {
  i_rc=0
  run_step 600 sh "$ROOT/local-ai-apps/ai-apps.sh" capture > "$tmp/inventory.out" 2>&1 || i_rc=$?
  {
    if [ "$i_rc" -eq 0 ]; then
      printf '\nai-apps inventory:\n'
    else
      printf '\nai-apps inventory capture FAILED (exit %s); the inventory was not rewritten:\n' "$i_rc"
    fi
    sed 's/^/  /' "$tmp/inventory.out"
  } > "$tmp/inventory"
  return "$i_rc"
}

# The workspace server's own update (sd:16253), after the inventory in both
# paths. Writes $tmp/workspace, the report's section, and
# $tmp/workspace.finding, one line with the reason when it failed; returns
# its code. 3600 s holds both the update's bounded steps and its rollback's.
workspace_update() {
  w_rc=0
  run_step 3600 sh "$ROOT/local-workspace-mcp/workspace-mcp.sh" update > "$tmp/workspace.out" 2>&1 || w_rc=$?
  {
    printf '\nworkspace-mcp update (exit %s):\n' "$w_rc"
    sed 's/^/  /' "$tmp/workspace.out"
  } > "$tmp/workspace"
  : > "$tmp/workspace.finding"
  [ "$w_rc" -ne 0 ] || return 0
  w_why=$(sed -n 's/^workspace-mcp: //p' "$tmp/workspace.out" | tail -1)
  echo "workspace-mcp update failed (exit $w_rc): ${w_why:-no reason given}" > "$tmp/workspace.finding"
  return "$w_rc"
}

# The MCP servers, kev, llama.cpp and prism (sd:16256), after the workspace
# server in both paths. Adds its section to $tmp/workspace and one line per
# failed tool to $tmp/workspace.finding; returns its code. A run the bound
# ends leaves nothing broken: the next one puts back what it finds.
tools_update() {
  t_rc=0
  run_step 14400 python3 "$DIR/tool_updates.py" > "$tmp/tools.out" 2>&1 || t_rc=$?
  [ -s "$tmp/tools.out" ] || [ "$t_rc" -ne 0 ] || return 0
  {
    printf '\nweekly tool updates (exit %s):\n' "$t_rc"
    sed 's/^/  /' "$tmp/tools.out"
  } >> "$tmp/workspace"
  [ "$t_rc" -ne 0 ] || return 0
  sed -n 's/^FAILED /weekly update failed: /p' "$tmp/tools.out" > "$tmp/tools.finding"
  # 1 is the updater's own code for a tool it named; any other ended it.
  [ "$t_rc" -eq 1 ] && [ -s "$tmp/tools.finding" ] ||
    echo "weekly tool updates ended early (exit $t_rc)" >> "$tmp/tools.finding"
  cat "$tmp/tools.finding" >> "$tmp/workspace.finding"
  return "$t_rc"
}

# After the sweep, in both paths (sd:3062): run the dashboard's vault-grant
# probe and write $tmp/grants, the mail's section. $tmp/regrant gets one line
# per binary that lost Full Disk Access, and $tmp/changed the grant droppers
# that moved. This job runs under launchd, where the probe's answer is the
# binary's own. A missing grant is a push, not a failed job.
grants_report() {
  grant_paths after
  : > "$tmp/changed"
  if [ -s "$tmp/claude.after" ] && ! cmp -s "$tmp/claude.before" "$tmp/claude.after"; then
    printf '  Claude Code: %s -> %s\n' "$(cat "$tmp/claude.before")" "$(cat "$tmp/claude.after")" >> "$tmp/changed"
  fi
  comm -13 "$tmp/python.before" "$tmp/python.after" | sed 's/^/  new python Cellar path: /' >> "$tmp/changed"
  # A satellite runs no dashboard (SD_HUB_ONLY_AGENTS) and has no vault, so
  # the probe could never pass there (sd:8248).
  if (load_profile) >/dev/null 2>&1; then load_profile; fi
  if is_satellite && ! hub_holder; then
    : > "$tmp/regrant"
    g_head='TCC grants: skipped: satellite runs no dashboard'
    : > "$tmp/grants.out"
  else
    g_rc=0
    run_step 300 sh "$SD_PACK_ROOT/dashboard/dashboard.sh" grants > "$tmp/grants.out" 2>&1 || g_rc=$?
    sed -n 's/.*Grant Full Disk Access to \(.*\) in System Settings.*/  Full Disk Access: \1/p' \
      "$tmp/grants.out" > "$tmp/regrant"
    g_head="TCC grants (dashboard.sh grants, exit $g_rc):"
  fi
  {
    printf '\n%s\n' "$g_head"
    sed 's/^/  /' "$tmp/grants.out"
    if [ -s "$tmp/changed" ]; then
      printf '\ngrant droppers that changed — check their grants:\n'
      cat "$tmp/changed"
    fi
  } > "$tmp/grants"
}

# When a grant is missing, print what to re-grant; the caller's
# SD_REPORT_ATTENTION line takes the run's report to Reports and Today (sd:3454).
grants_push() {
  [ -s "$tmp/regrant" ] || return 0
  {
    printf 'Re-grant in System Settings > Privacy & Security on %s:\n' "$(hostname -s)"
    cat "$tmp/regrant"
    if [ -s "$tmp/changed" ]; then
      printf '\nChanged this run:\n'
      cat "$tmp/changed"
    fi
  } > "$tmp/push"
  cat "$tmp/push"
}

# One SD_REPORT_ATTENTION line per finding: each line of $tmp/findings (what
# is left, and a failed step with a checksum of its output) and each grant to
# redo, not the date. It leaves out $tmp/changed, the update that dropped a
# grant: it names only the night of the update, and the grant stays to redo
# after it. The ingest's reason is the run's set of lines: the same set folds
# into the open report, a smaller one folds into it too (pack sd:4658), and a
# new finding opens its own report and closes the older one on this host, with
# the exceptions local-cron-jobs/README.md names (pack sd:4641). The host
# stays in each line, as every host files under one job name.
upgrade_attention() {
  { cat "$tmp/findings"; sed 's/^ */TCC re-grant needed: /' "$tmp/regrant"; } |
    awk -v p="SD_REPORT_ATTENTION: upgrade on $(hostname -s): " 'NF { print p $0 }'
}

# Cron flavor of upgrade: forces --apply, diffs the outdated lists before and
# after the sweep, and prints what got upgraded / what failed / what is still
# pending, with the AI-app inventory capture and the TCC grants probe's
# result. When nothing is outdated it only captures the inventory, updates the
# workspace server and the weekly tools, and probes the grants. Leftovers, a
# failed capture or update, or a missing grant print an SD_REPORT_ATTENTION
# line, so the run's report reaches Reports and Today; nothing is mailed
# (sd:3454). Exits 1 when the quiet-week capture or an update failed.
cmd_upgrade_report() {
  APPLY=1
  tmp=$(mktemp -d)
  trap_tmp
  # fd 3 is the job log. The sweep's output goes into the report, and each step
  # names itself here as it starts, so a hang names its step.
  exec 3>&2
  # shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
  ST_STEP_FD3=1

  # `brew update` first so the outdated snapshot is accurate; cmd_upgrade
  # repeats it, but the second run is a fast no-op.
  run_step 600 brew update >/dev/null 2>&1 || :
  outdated_lists before
  grant_paths before
  # A formula the brew stage left to this sweep is no quiet week (sd:7103).
  formula_wants > "$tmp/wants.before" || echo missing >> "$tmp/unknown.before"

  if [ ! -s "$tmp/formula.before" ] && [ ! -s "$tmp/cask.before" ] \
      && [ ! -s "$tmp/mas.before" ] && [ ! -s "$tmp/release.before" ] \
      && [ ! -s "$tmp/wants.before" ] && [ ! -s "$tmp/unknown.before" ]; then
    rc=0
    echo "nothing outdated — no upgrade"
    # The rustup toolchain is in no inventory, so a quiet week still moves
    # it. Nor is a daemon older than its binary: a restart that failed
    # after an earlier upgrade stays stale (sd:9282, sd:14143).
    failed=""
    {
      rustup_sweep
      tailscale_daemon_match || failed="$failed, tailscaled"
      # The firewall first, as in cmd_upgrade: sd-serve restarts only
      # onto a python it allows (sd:13879).
      python_firewall || failed="$failed, python firewall"
      python_services || failed="$failed, python services"
    } > "$tmp/out" 2>&1
    cat "$tmp/out"
    inventory_capture || rc=1
    cat "$tmp/inventory"
    workspace_update || rc=1
    tools_update || rc=1
    cat "$tmp/workspace"
    grants_report
    cat "$tmp/grants"
    grants_push
    cat "$tmp/workspace.finding" > "$tmp/findings"
    if [ -n "$failed" ]; then
      rc=1
      echo "upgrade sweep failed [$(grep -v '^\[step ' "$tmp/out" | cksum | cut -d' ' -f1)]" >> "$tmp/findings"
    fi
    upgrade_attention
    return "$rc"
  fi

  rc=0
  cmd_upgrade > "$tmp/out" 2>&1 || rc=1
  cat "$tmp/out"
  inv_rc=0
  inventory_capture || inv_rc=1
  workspace_update || :
  tools_update || :

  outdated_lists after
  : > "$tmp/wants.after"
  [ ! -s "$tmp/wants.before" ] || formula_wants > "$tmp/wants.after" || echo missing >> "$tmp/unknown.after"
  grants_report

  {
    printf 'machine-setup upgrade report — %s on %s\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$(hostname -s)"
    for kind in formula cask mas release; do
      # A list that did not answer, before or after, has no upgraded diff.
      if grep -qx "$kind" "$tmp/unknown.before" "$tmp/unknown.after"; then
        printf '\noutdated (%s): unknown, the list did not answer\n' "$kind"
        continue
      fi
      comm -23 "$tmp/$kind.before" "$tmp/$kind.after" > "$tmp/$kind.done"
      if [ -s "$tmp/$kind.done" ]; then
        printf '\nupgraded (%s):\n' "$kind"
        sed 's/^/  /' "$tmp/$kind.done"
      fi
      bf=$(build_failure "$kind")
      if [ -s "$tmp/$kind.after" ] && [ -n "$bf" ]; then
        printf '\nbuild failure (%s) — %s:\n' "$kind" "$bf"
        sed 's/^/  /' "$tmp/$kind.after"
      elif [ -s "$tmp/$kind.after" ] && sudo_kind "$kind"; then
        printf '\nneeds sudo (%s) — run in a terminal:\n' "$kind"
        sudo_commands "$kind" | sed 's/^/  /'
      elif [ -s "$tmp/$kind.after" ]; then
        printf '\nstill outdated (%s) — held back or failed:\n' "$kind"
        sed 's/^/  /' "$tmp/$kind.after"
      fi
    done
    # A snapshot that did not answer leaves out what it could not tell:
    # diffed, a failed install read as installed (sd:7132).
    if grep -qx missing "$tmp/unknown.before" "$tmp/unknown.after"; then
      printf '\nmissing (formula): unknown, the list did not answer\n'
      : > "$tmp/wants.done"
      : > "$tmp/wants.after"
    else
      comm -23 "$tmp/wants.before" "$tmp/wants.after" > "$tmp/wants.done"
    fi
    if [ -s "$tmp/wants.done" ]; then
      printf '\ninstalled (formula):\n'
      sed 's/^/  /' "$tmp/wants.done"
    fi
    if [ -s "$tmp/wants.after" ]; then
      printf '\nstill missing (formula):\n'
      sed 's/^/  /' "$tmp/wants.after"
    fi
    if [ "$rc" -ne 0 ]; then
      printf '\nupgrade sweep exited nonzero; last output:\n'
      tail -30 "$tmp/out" | sed 's/^/  /'
    fi
    cat "$tmp/inventory"
    cat "$tmp/workspace"
    cat "$tmp/grants"
  } > "$tmp/body"

  cat "$tmp/body"
  grants_push
  # A clean upgrade is a receipt, not a problem: leftovers, a failed sweep
  # step (brew cleanup) or a failed capture need attention.
  # One finding per line: each package left under its list's name, and a
  # failed step with a checksum of its output without its step lines, which
  # carry the time of day.
  unknown=$(sort -u "$tmp/unknown.before" "$tmp/unknown.after" | tr '\n' ' ' | sed 's/ $//')
  {
    for kind in formula cask mas release; do
      bf=$(build_failure "$kind")
      if [ -n "$bf" ]; then
        awk -v k="$kind" -v e="$bf" '{ print "build failure (" k "): " $0 ": " e }' "$tmp/$kind.after"
      elif sudo_kind "$kind"; then
        sudo_commands "$kind" | sed 's/^/needs sudo, run in a terminal: /'
      else
        sed "s/^/still outdated ($kind): /" "$tmp/$kind.after"
      fi
    done
    sed 's/^/still missing (formula): /' "$tmp/wants.after"
    if [ "$rc" -ne 0 ]; then
      echo "upgrade sweep failed [$(tail -30 "$tmp/out" | grep -v '^\[step ' | cksum | cut -d' ' -f1)]"
    fi
    if [ "$inv_rc" -ne 0 ]; then
      echo "inventory capture failed [$(grep -v '^\[step ' "$tmp/inventory.out" | cksum | cut -d' ' -f1)]"
    fi
    cat "$tmp/workspace.finding"
    [ -z "$unknown" ] || echo "outdated list failed ($unknown)"
  } > "$tmp/findings"
  upgrade_attention
}
