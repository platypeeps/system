# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the macos stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

drop_brew_skipped() { # stdin: one cask per line, as `brew outdated --quiet` prints
  awk -v skip="$BREW_SKIPPED_CASKS" '
    BEGIN { n = split(skip, s, " "); for (i = 1; i <= n; i++) drop[s[i]] = 1 }
    { name = $1; sub(/.*\//, "", name); if (!(name in drop)) print }'
}

self_update_rows() {
  printf '%s\n' \
    "appcleaner|AppCleaner.app|sparkle|net.freemacsoft.AppCleaner" \
    "betterdisplay|BetterDisplay.app|sparkle|pro.betterdisplay.BetterDisplay" \
    "bettertouchtool|BetterTouchTool.app|sparkle|com.hegenberg.BetterTouchTool" \
    "chatgpt|ChatGPT.app|sparkle|com.openai.codex" \
    "chatgpt-classic|ChatGPT Classic.app|sparkle|com.openai.chat" \
    "cleanshot|CleanShot X.app|sparkle|pl.maketheweb.cleanshotx" \
    "daisydisk|DaisyDisk.app|sparkle|com.daisydiskapp.DaisyDiskStandAlone" \
    "handbrake-app|HandBrake.app|sparkle|fr.handbrake.HandBrake" \
    "iterm2|iTerm.app|sparkle|com.googlecode.iterm2" \
    "languagetool-desktop|LanguageTool for Desktop.app|sparkle|org.languagetool.desktop" \
    "maccy|Maccy.app|sparkle|org.p0deje.Maccy" \
    "macwhisper|MacWhisper.app|sparkle|com.goodsnooze.MacWhisper" \
    "medis|Medis.app|sparkle|li.zihua.medis2" \
    "nordvpn|NordVPN.app|sparkle|com.nordvpn.macos" \
    "vlc|VLC.app|sparkle|org.videolan.vlc" \
    "claude|Claude.app|defaults|com.anthropic.claudefordesktop|disableAutoUpdates|true" \
    "visual-studio-code|Visual Studio Code.app|json|$HOME/Library/Application Support/Code/User/settings.json|update.mode|\"none\"" \
    "zed|Zed.app|json|$HOME/.config/zed/settings.json|auto_update|false" \
    "docker-desktop|Docker.app|json|$HOME/Library/Group Containers/group.com.docker/settings-store.json|AutoDownloadUpdates|false" \
    "antigravity-cli|agy|env|$HOME/.config/shell/env.sh|AGY_CLI_DISABLE_AUTO_UPDATE|1"
}

# Can this process read an app's data? macOS refuses another app's container
# to a process without Full Disk Access, and launchd's /bin/bash has none
# (sd:3145): Maccy's prefs read as unset and Docker's settings file as
# unparseable, so the nightly drift job failed on rows no run could clear.
# A path that does not exist is not blocked; the caller handles absence.
app_data_blocked() { # path
  if [ -d "$1" ]; then
    ! ls "$1" >/dev/null 2>&1
  elif [ -e "$1" ]; then
    ! head -c 1 "$1" >/dev/null 2>&1
  else
    return 1
  fi
}

app_data_defer() { # what
  echo "  DEFER   $1 not checked: macOS blocks this process from the app's data; run from a terminal with Full Disk Access"
}

# One boolean in a defaults domain: ok, or the write that converges it.
self_update_default() { # domain key true|false
  cur=$(defaults read "$1" "$2" 2>/dev/null || echo "(unset)")
  if norm_eq bool "$cur" "$3"; then
    echo "  ok      $1 $2 = $cur"
  else
    defaults_write "$1" "$2" bool "$3"
  fi
}

# A sandboxed app keeps its domain in its container, and macOS refuses a
# write there from a terminal without Full Disk Access (Maccy, sd:3103).
# Under set -e that one refusal ended the run, so the key is reported and the
# stage goes on.
defaults_write() { # domain key type value
  try_run defaults write "$1" "$2" "-$3" "$4" \
    || echo "  DIFFERS $1 $2 not written; set it by hand to $4, or grant the terminal Full Disk Access and re-run"
}

# The screen saver never starts (sd:3261). idleTime is a per-host key, so it
# lives in the currentHost domain; every profile gets it, no manifest line.
# The drift grep in status_stage counts the `defaults -currentHost write` line.
stage_screensaver_off() {
  cur=$(defaults -currentHost read com.apple.screensaver idleTime 2>/dev/null || echo "(unset)")
  if [ "$cur" = "0" ]; then
    echo "  ok      com.apple.screensaver idleTime = 0 (currentHost)"
  else
    try_run defaults -currentHost write com.apple.screensaver idleTime -int 0 \
      || echo "  DIFFERS com.apple.screensaver idleTime not written; set it by hand to 0 (defaults -currentHost write com.apple.screensaver idleTime -int 0)"
  fi
}

appstore_autoupdate_off() {
  norm_eq bool "$(defaults read "$APPSTORE_PREFS" AutoUpdate 2>/dev/null || :)" false
}

stage_appstore_autoupdate_off() {
  if appstore_autoupdate_off; then
    echo "  ok      $APPSTORE_PREFS AutoUpdate = 0"
    return 0
  fi
  echo "  DIFFERS App Store auto-update on: $APPSTORE_PREFS AutoUpdate is not 0"
  if [ "$APPLY" -eq 1 ] &&
     sudo -n defaults write "$APPSTORE_PREFS" AutoUpdate -bool false </dev/null 2>/dev/null; then
    return 0
  fi
  sudo_run "sudo defaults write $APPSTORE_PREFS AutoUpdate -bool false" \
    defaults write "$APPSTORE_PREFS" AutoUpdate -bool false
}

# One key in a JSON settings file: ok, or MISSING/DIFFERS and the merge.
self_update_json() { # file key json-value
  if app_data_blocked "$1"; then
    app_data_defer "$1 $2"
    return 0
  fi
  if ! gap=$(python3 "$DIR/claude_settings.py" pref-missing "$1" "$2" "$3" 2>/dev/null </dev/null); then
    echo "  DIFFERS $1 does not parse; $2 not checked"
    return 0
  fi
  case "$gap" in
    '') echo "  ok      $1 $2 = $3"; return 0 ;;
    unset) echo "  MISSING $1 $2 = $3" ;;
    *) echo "  DIFFERS $1 $2 $gap, want $3" ;;
  esac
  run_ok backup_file "$1" || return 0
  run_ok mkdir -p "$(dirname "$1")" || return 0
  try_run python3 "$DIR/claude_settings.py" pref-merge "$1" "$2" "$3" \
    || echo "  DIFFERS $1 $2 not changed; set it to $3 by hand"
}

# One `export KEY=VALUE` line in a shell env file: ok, or MISSING/DIFFERS and
# the append. A later line wins in sh, so a differing value is overridden, not
# edited; the file is created owner-only, as the shell env check wants it.
self_update_env() { # file key value
  want="export $2=$3"
  if [ -f "$1" ] && grep -qxF "$want" "$1"; then
    echo "  ok      $1 $2 = $3"
    return 0
  fi
  if [ -f "$1" ] && grep -q "^export $2=" "$1"; then
    echo "  DIFFERS $1 $2, want $3"
  else
    echo "  MISSING $1 $2 = $3"
  fi
  run_ok mkdir -p "$(dirname "$1")" || return 0
  # A file without a final newline would glue the export onto its last line.
  try_run sh -c 'umask 077; nl=; [ -s "$2" ] && [ -n "$(tail -c 1 "$2")" ] && nl="\n"
    printf "$nl%s\n" "$1" >> "$2"' sh "$want" "$1" \
    || echo "  DIFFERS $1 $2 not written; add '$want' by hand"
}

stage_self_update() {
  echo "  self-update off (casks that update themselves; the weekly upgrade moves them)"
  while IFS='|' read -r cask app how target key val; do
    case "$how" in
      env) command -v "$app" >/dev/null 2>&1 ;;
      *) [ -n "$app" ] && [ -d "$APPLICATIONS_DIR/$app" ] ;;
    esac || continue
    case "$how" in
      sparkle)
        # An App Store build ships no Sparkle and no updater of its own (the
        # work machine's Maccy, sd:3103): no key to turn off, so no drift.
        if [ ! -d "$APPLICATIONS_DIR/$app/Contents/Frameworks/Sparkle.framework" ]; then
          echo "  --      $app has no Sparkle.framework; no self-update to turn off"
          continue
        fi
        if app_data_blocked "$HOME/Library/Containers/$target/Data/Library/Preferences"; then
          app_data_defer "$target self-update"
          continue
        fi
        self_update_default "$target" SUEnableAutomaticChecks false
        self_update_default "$target" SUAutomaticallyUpdate false ;;
      defaults) self_update_default "$target" "$key" "$val" ;;
      json) self_update_json "$target" "$key" "$val" ;;
      env) self_update_env "$target" "$key" "$val" ;;
      *) echo "  DIFFERS $cask: unknown self-update mechanism '$how'" ;;
    esac
  done <<EOF_SELF_UPDATE
$(self_update_rows)
EOF_SELF_UPDATE
}

# .macos lines are "<domain> <key> <type> <value...>". Only keys named in a
# manifest are ever touched or captured: whole-domain exports rot across macOS
# releases and hit TCC-blocked domains (Safari, AddressBook) silently.
stage_macos() {
  echo "== macos"
  command -v defaults >/dev/null 2>&1 || { echo "  defaults MISSING (not macOS?)"; return 0; }
  stage_self_update
  stage_screensaver_off
  stage_appstore_autoupdate_off
  entries=$(manifest macos)
  if [ -z "$entries" ]; then
    echo "  no macOS settings in this profile"
    return 0
  fi

  changed=0
  # Not a pipeline: `changed` must survive the loop, and a pipeline subshell
  # would discard it.
  while read -r dom key typ val; do
    [ -z "$dom" ] && continue
    cur=$(defaults read "$dom" "$key" 2>/dev/null || echo "(unset)")
    if norm_eq "$typ" "$cur" "$val"; then
      echo "  ok      $dom $key = $cur"
    else
      defaults_write "$dom" "$key" "$typ" "$val"
      changed=1
    fi
  done <<EOF_MACOS
$entries
EOF_MACOS

  if [ "$changed" -eq 1 ] && [ "$APPLY" -eq 1 ]; then
    echo "  NOTE    restart affected apps to pick the changes up:"
    echo "          killall Dock; killall Finder; killall SystemUIServer"
  fi
}
