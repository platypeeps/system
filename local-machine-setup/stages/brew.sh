# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the brew stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

stage_brew() {
  echo "== brew"
  command -v brew >/dev/null 2>&1 || {
    echo "  brew MISSING — install first: https://brew.sh"
    return 0
  }

  # A list brew could not give is unknown, not empty: read as empty, it would
  # install every formula again, each up to its bound (sd:3536).
  if ! taps=$(bound_step 300 brew tap 2>/dev/null) \
      || ! formulae=$(bound_step 300 brew list --formula 2>/dev/null) \
      || ! installed_casks=$(bound_step 300 brew list --cask 2>/dev/null); then
    note_failure "brew stage: brew could not list what is installed; nothing changed" 1
    return 0
  fi
  brew_cleanup_env

  manifest tap | while read -r t; do
    if printf '%s\n' "$taps" | grep -qx "$t"; then
      echo "  ok      tap $t"
    else
      echo "  MISSING tap $t"
      run bound_step 600 brew tap "$t"
    fi
  done

  # Each formula's bottle check and its install read one Homebrew state
  # (sd:7103 review): the check runs just before the install, after the
  # one before it, and both with auto-update off, so the install pulls no
  # newer version the check never saw, which might have no bottle. The
  # weekly upgrade's `brew update` refreshes that state. With the
  # dependents check off, the install rebuilds no dependent with broken
  # linkage from source; the weekly upgrade keeps that check. A subshell,
  # as the exports must not reach the stages after this one.
  (
    HOMEBREW_NO_AUTO_UPDATE=1
    HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1
    export HOMEBREW_NO_AUTO_UPDATE HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK
    manifest brew | {
      sb_tried=""
      while read -r f; do
        # shellcheck disable=SC2046 # `state name [installed]`, one word each
        set -- $(formula_state "$formulae" "$f")
        case $1 in
          ok) if [ "$3" = "${f##*/}" ]; then echo "  ok      $f"; else echo "  ok      $f ($3)"; fi ;;
          bottle) echo "  MISSING $f"
                  [ "$APPLY" -ne 1 ] || sb_tried=1
                  run bound_step 1800 brew install --formula "$f" ;;
          source) echo "  DIFFERS $f needs a source build; the weekly upgrade installs it" ;;
          *) echo "  MISSING $f"
             note_failure "brew stage: brew could not tell whether $f is installed or pours from a bottle; not installed" 1 ;;
        esac
      done
      # A failed install may have upgraded a dependency all the same.
      [ -z "$sb_tried" ] || linkage_check
    }
  )

  installed_casks=$(printf '%s\n' "$installed_casks" | sort)
  manifest cask | while read -r c; do
    if echo "$installed_casks" | grep -qx "$c"; then
      echo "  ok      cask $c"
    else
      # --adopt: a cask whose app is already sitting in /Applications from a
      # manual download aborts with "It seems there is already an App at
      # ...", and the drift never clears no matter how often setup runs.
      # Adopt takes the existing artifact under brew's management instead of
      # overwriting it; on a machine that does not have the app it changes
      # nothing. maccy and zoom were both hand-installed here and blocked the
      # brew stage until this.
      echo "  MISSING cask $c"
      run bound_step 1800 brew install --cask --adopt "$c"
    fi
  done
  # Every run, not only after an install: the nightly update clears a cask
  # moved by hand, or before this check existed.
  claude_quarantine || note_failure "brew stage: claude keeps com.apple.quarantine; launchd jobs would wait on a Gatekeeper prompt" 1
  codex_quarantine || note_failure "brew stage: codex keeps com.apple.quarantine; launchd jobs would wait on a Gatekeeper prompt" 1
  agy_quarantine || note_failure "brew stage: agy keeps com.apple.quarantine; launchd jobs would wait on a Gatekeeper prompt" 1
  unity_modules "$installed_casks"

  if ! pins=$(stale_pins); then
    note_failure "brew stage: brew could not list its pins; none unpinned" 1
    return 0
  fi
  for f in $pins; do
    echo "  DIFFERS $f pinned"
    run bound_step 300 brew unpin "$f"
  done
  # Rust comes from rustup alone (sd:7230). The rust formula's cargo in
  # $BREW_PREFIX/bin shadows the keg-only rustup proxies in a login PATH,
  # so cargo ignored rust-toolchain.toml and a gate ran the wrong clippy
  # (sd:9058). A formula that needs rust (omlx) refuses the uninstall, so
  # rust is unlinked instead: its keg stays, its cargo leaves the PATH.
  # Brew refuses for a dependent an installed keg records and for one a
  # formula declares, build-only too (omlx); `brew uses --installed`
  # lists the first, with --include-build only the second: both are read
  # (sd:10274). A brew upgrade of rust relinks it; the next run unlinks.
  if printf '%s\n' "$formulae" | grep -qx rustup &&
     printf '%s\n' "$formulae" | grep -qx rust; then
    if ! rust_users=$(bound_step 120 brew uses --installed rust) ||
       ! rust_build=$(bound_step 120 brew uses --installed --include-build rust); then
      note_failure "brew stage: brew could not list the formulae that need rust; rust kept" 1
    elif rust_users=$(printf '%s\n' "$rust_users" "$rust_build" | sed '/^$/d')
         [ -z "$rust_users" ]; then
      echo "  EXTRA   formula rust shadows rustup's cargo and rustc"
      run bound_step 600 brew uninstall rust
    else
      rust_users=$(printf '%s\n' "$rust_users" | sort -u | tr '\n' ' ' | sed 's/ *$//')
      rust_prefix=$(bound_step 60 brew --prefix 2>/dev/null) || rust_prefix=
      if [ -n "$rust_prefix" ] && [ ! -e "$rust_prefix/var/homebrew/linked/rust" ] &&
         [ ! -L "$rust_prefix/var/homebrew/linked/rust" ]; then
        echo "  ok      formula rust unlinked; $rust_users needs it"
      else
        echo "  DIFFERS formula rust shadows rustup's cargo and rustc; $rust_users needs it, unlink"
        run bound_step 300 brew unlink rust
      fi
    fi
  fi
  # Each fails on a failed probe or repair; note it, so the stage fails
  # and its report names it (sd:13879 ruling #137148).
  python_firewall || note_failure "brew stage: sd-serve's python firewall check" 1
  mosh_firewall || note_failure "brew stage: mosh-server firewall check" 1
  tailscale_cli_link
  tailscale_daemon_match || :
}

# The .unity kind: editor modules Homebrew has no cask for, such as Mac
# IL2CPP (sd:10302). A line is `<receipt> <installer>`: the module is ok
# when the receipt com.unity3d.<receipt>-<version> is there and every
# file it lists; else --apply installs UnitySetup-<installer>-Support-for-
# Editor-<version>.pkg for the unity cask's version and changeset. The
# weekly upgrade moves the cask; the next run installs the modules of the
# new version. Pass the installed casks, one per line.
unity_modules() { # installed casks
  um_mods=$(manifest unity)
  [ -n "$um_mods" ] || return 0
  if ! printf '%s\n' "$1" | grep -qx unity; then
    echo "  MISSING unity modules: the unity cask is not installed; the next run installs them"
    return 0
  fi
  if ! um_v=$(bound_step 120 brew list --cask --versions unity 2>/dev/null); then
    note_failure "brew stage: brew could not read the unity cask's version; no Unity module installed" 1
    return 0
  fi
  um_ver=$(printf '%s\n' "$um_v" | sed -n 's/^unity \([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*[abfp][0-9][0-9]*\),\([0-9a-f]\{12\}\)$/\1/p')
  um_cs=$(printf '%s\n' "$um_v" | sed -n 's/^unity [^,]*,\([0-9a-f]\{12\}\)$/\1/p')
  if [ -z "$um_ver" ] || [ -z "$um_cs" ] || [ "$(printf '%s\n' "$um_v" | grep -c '^')" -ne 1 ]; then
    note_failure "brew stage: cannot read the unity cask's version '$um_v' (want unity <version>,<changeset>); no Unity module installed" 1
    return 0
  fi
  if [ ! -d "$UNITY_ROOT/Unity-$um_ver/Unity.app" ]; then
    note_failure "brew stage: no Unity $um_ver editor at $UNITY_ROOT/Unity-$um_ver; no Unity module installed" 1
    return 0
  fi
  # A here-document, not a pipe: DEFERRED must outlive the loop.
  while read -r um_id um_stem um_rest; do
    if [ -n "$um_rest" ] || ! printf '%s\n' "$um_id" | grep -Eqx '[A-Za-z0-9]+' ||
       ! printf '%s\n' "$um_stem" | grep -Eqx '[A-Za-z0-9]+(-[A-Za-z0-9]+)*'; then
      note_failure "unity: cannot read the line '$um_id $um_stem${um_rest:+ $um_rest}' (want <receipt> <installer>, as MacStandaloneSupportIL2CPP Mac-IL2CPP)" 1
      continue
    fi
    um_pkg="com.unity3d.$um_id-$um_ver"
    if unity_module_present "$um_pkg"; then
      echo "  ok      unity $um_id $um_ver"
      continue
    fi
    echo "  MISSING unity $um_id $um_ver"
    um_url="$UNITY_BASE/$um_cs/MacEditorTargetInstaller/UnitySetup-$um_stem-Support-for-Editor-$um_ver.pkg"
    um_shown="unity_module_install $um_pkg $um_url"
    if [ "$APPLY" -ne 1 ]; then
      printf '  [dry-run] %s\n' "$um_shown"
    elif um_ask=; sudo -n true 2>/dev/null || { askpass_ready && um_ask=1; } || sudo -v; then
      # The nightly run has no terminal: sudo reads the password through
      # sudo-askpass.sh, as the weekly upgrade's casks do (sd:6312).
      um_rc=0
      unity_module_install "$um_pkg" "$um_url" "$um_ask" || um_rc=$?
      [ "$um_rc" -eq 0 ] || note_failure "$um_shown" "$um_rc"
    else
      # The download is gone by the time the operator reads this, so the
      # command to paste is the stage that fetches and installs it.
      DEFERRED="$DEFERRED    sh $DIR/machine-setup.sh update brew --apply
"
      printf '  DEFER   needs sudo: install %s\n' "$um_pkg"
    fi
  done <<EOF
$um_mods
EOF
}

# 0 when the receipt is there and every file it lists is on disk: a
# reinstall of the editor at one version deletes the files, not the
# receipt, and an install cut short or a cleanup can keep the first file
# and lose a later one, which a check of the first alone called ok for
# good (sd:10302 review). A file list pkgutil cannot give is not ok.
unity_module_present() { # package id
  up_info=$(pkgutil --pkg-info "$1" 2>/dev/null) || return 1
  up_loc=$(printf '%s\n' "$up_info" | sed -n 's/^location: //p')
  up_files=$(pkgutil --only-files --files "$1" 2>/dev/null) || return 1
  [ -n "$up_files" ] || return 1
  while IFS= read -r up_file; do
    [ -e "/${up_loc%/}/$up_file" ] || return 1
  done <<EOF
$up_files
EOF
}

# Downloads the pkg, checks it carries Unity's Developer ID Installer
# signature, installs it, and fails unless the receipt is there after.
unity_module_install() { # package id, url, [1: sudo through askpass]
  ui_tmp=$(mktemp -d) || return 1
  ui_rc=0
  unity_module_fetch "$1" "$2" "${3:-}" || ui_rc=$?
  rm -rf "$ui_tmp"
  return "$ui_rc"
}

unity_module_fetch() { # package id, url, askpass (into $ui_tmp)
  if ! bound_step 3600 curl -fsSL --max-time 3600 -o "$ui_tmp/m.pkg" "$2"; then
    echo "  unity: cannot download $2"
    return 1
  fi
  if ! ui_sig=$(pkgutil --check-signature "$ui_tmp/m.pkg" 2>&1) ||
     ! printf '%s\n' "$ui_sig" | grep -Eq "^[[:space:]]*1\. Developer ID Installer: [^()]+ \($UNITY_TEAM\)$"; then
    echo "  unity: $2 is not signed by Unity's Developer ID Installer ($UNITY_TEAM); not installed"
    return 1
  fi
  if [ -n "$3" ]; then
    bound_step 1800 env SUDO_ASKPASS="$DIR/sudo-askpass.sh" sudo -A installer -pkg "$ui_tmp/m.pkg" -target / || return 1
  else
    bound_step 1800 sudo installer -pkg "$ui_tmp/m.pkg" -target / || return 1
  fi
  if ! unity_module_present "$1"; then
    echo "  unity: the installer finished, but $1 is not installed"
    return 1
  fi
  echo "  installed unity $1"
}

# A brew upgrade replaces tailscale's binary under a running tailscaled,
# which keeps the old one; the mismatch dropped a satellite's control link
# twice (sd:9245). launchd restarts it through the repair drop-in's
# sudo -n, which allows `launchctl kickstart -k` of each brew label: a
# root brew left root-owned files in the keg (sd:13549). The app cask's
# daemon is no brew service. Fails when the restart does, so the sweep
# counts it.
# The full versions are compared, build id too: an upgrade that keeps the
# short version still swaps the binary (sd:9245 review). Only brew's own
# system service is restarted: its plist must run the keg's tailscaled,
# so another daemon on the socket is never restarted for (lane review).
tailscale_daemon_match() {
  # The upgrade sweep calls this before it loads the profile; without it
  # the manifest reads common alone (sd:9245 lane review).
  [ -n "${PROFILE:-}" ] || { (load_profile) >/dev/null 2>&1 && load_profile; } || return 0
  manifest brew | sed 's|.*/||' | grep -qx tailscale || return 0
  tm_brew=$(bound_step 60 brew --prefix 2>/dev/null) || tm_brew=
  # A skipped check says so: silence read as a daemon that matched
  # (sd:9348).
  [ -n "$tm_brew" ] || { echo "  SKIP    tailscaled check: brew --prefix gave no answer"; return 0; }
  [ -x "$tm_brew/opt/tailscale/bin/tailscaled" ] || return 0
  # Each plist that names the keg's tailscaled is asked of launchd, and
  # the one that runs is the service: the plist on disk is not (sd:9282
  # lead review), and a stale second plist must not hide the live one.
  # A print that fails or times out is no answer, said aloud.
  tm_keg="$tm_brew/opt/tailscale/bin/tailscaled"
  tm_label='' tm_other='' tm_skip=''
  for f in "$LAUNCHDAEMONS_DIR/sh.brew.tailscale.plist" "$LAUNCHDAEMONS_DIR/homebrew.mxcl.tailscale.plist"; do
    if grep -qF "<string>$tm_keg</string>" "$f" 2>/dev/null; then
      tm_l=${f##*/}
      tm_l=${tm_l%.plist}
      if ! tm_svc=$(bound_step 30 launchctl print "system/$tm_l" 2>/dev/null); then
        tm_skip="${tm_skip:+$tm_skip; }launchd holds no system/$tm_l"
      elif printf '%s\n' "$tm_svc" | grep -qx "	state = running" &&
        printf '%s\n' "$tm_svc" | grep -qxF "	program = $tm_keg"; then
        tm_label=$tm_l
        break
      else
        tm_skip="${tm_skip:+$tm_skip; }system/$tm_l is not running $tm_keg"
      fi
    elif [ -e "$f" ]; then
      tm_other=$f
    fi
  done
  if [ -z "$tm_label" ]; then
    # A plist that names a Cellar path or another binary is no service
    # this restarts; no plist at all is a machine with no brew service.
    if [ -n "$tm_skip" ]; then
      echo "  SKIP    tailscaled check: $tm_skip"
    elif [ -n "$tm_other" ]; then
      echo "  SKIP    tailscaled check: $tm_other runs no $tm_keg"
    fi
    return 0
  fi
  # The socket is the one the running service was started with (sd:9282
  # lane review): its arguments name it as -socket or --socket, with = or
  # as the next argument, as Go's flag package takes it; with none named,
  # tailscaled's default. A flag with no value is a socket this cannot
  # read, so nothing is probed or restarted.
  tm_sock=$(printf '%s\n' "$tm_svc" | awk '
    /^\targuments = [{]$/ { inside = 1; next }
    inside && /^\t[}]$/ { exit }
    inside { sub(/^\t\t/, ""); arg[++n] = $0 }
    END {
      s = "/var/run/tailscaled.socket"
      for (i = 1; i <= n; i++) {
        if (arg[i] ~ /^--?socket=/) { s = arg[i]; sub(/^--?socket=/, "", s) }
        else if (arg[i] ~ /^--?socket$/) s = (i < n) ? arg[++i] : ""
      }
      print s
    }')
  if [ -z "$tm_sock" ]; then
    echo "  SKIP    tailscaled check: system/$tm_label names a socket this cannot read"
    return 0
  fi
  tailscale_daemon_versions
  if [ -z "$tm_cli" ] || [ -z "$tm_dmn" ]; then
    # FAILED, a drift word: a probe that failed checked nothing (sd:9282),
    # and a failure: the run must not stay green (sd:9282 round 1).
    note_failure "tailscaled version unknown: tailscale version --daemon gave no answer" 1
    return 1
  fi
  if [ "$tm_cli" = "$tm_dmn" ]; then
    echo "  ok      tailscaled $tm_dmn matches its binary"
    return 0
  fi
  echo "  DIFFERS tailscaled runs $tm_dmn, its binary is $tm_cli"
  # A drop-in installed before the kickstart lines allows only the root
  # brew restart: until it is reinstalled, that line restarts the daemon,
  # and says so (sd:13549 review). The listing, read once here, picks
  # one restart; sudo -n -l <command> would pass any (ALL) ALL command.
  tm_kick="/bin/launchctl kickstart -k system/$tm_label"
  tm_old="$tm_brew/bin/brew services restart tailscale"
  ds_list=$(bound_step 30 sudo -n -l 2>/dev/null) || ds_list=
  if ! ds_allows "$tm_kick" && ds_allows "$tm_old"; then
    run_ok bound_step 120 sudo -n "$tm_brew/bin/brew" services restart tailscale || return 1
    echo "  WARN    tailscaled restarted through the drop-in's old brew line; reinstall it from machine-setup-repairs.sudoers.example"
  else
    run_ok bound_step 120 sudo -n /bin/launchctl kickstart -k "system/$tm_label" || return 1
  fi
  [ "$APPLY" -eq 1 ] || return 0
  # A restart that did not take must say so, not repeat silently each
  # night (lane review). The binary's version is the one from before:
  # a CLI that does not answer clears tm_cli (sd:9282 round 1).
  # Both waits below take TM_WAIT probes a second apart: a restart that
  # takes longer than the backend wait failed where that wait warned
  # (sd:9348).
  tm_want=$tm_cli
  for _ in $TM_WAIT; do
    tailscale_daemon_versions
    # An empty answer is a daemon still down, never a match.
    if [ -n "$tm_dmn" ] && [ "$tm_want" = "$tm_dmn" ]; then
      echo "  ok      tailscaled restarted on $tm_dmn"
      # It answers its version before its backend runs, and the sd
      # stage's `tailscale status` then SKIPs the serve routes (sd:9282).
      # `status` exits 0 while BackendState is still Starting, so only
      # Running is up (sd:9348). A backend still down after the wait
      # (logged out, say) is that stage's SKIP, not a failed restart; a
      # WARN says so here.
      for _ in $TM_WAIT; do
        bound_step 30 "$tm_brew/opt/tailscale/bin/tailscale" \
          --socket="$tm_sock" status --json 2>/dev/null |
          grep -q '"BackendState": *"Running"' && return 0
        sleep 1
      done
      echo "  WARN    tailscaled backend not running 10 s after the restart; the sd stage skips its serve checks"
      return 0
    fi
    sleep 1
  done
  note_failure "tailscaled still runs ${tm_dmn:-an unknown version} after the restart, not $tm_want" 1
  return 1
}

# Sets tm_cli and tm_dmn from the formula's own CLI: another tailscale
# earlier on PATH can match the stale daemon (sd:9245 lane review). The
# socket is the brew service's, tm_sock: by default the CLI may ask the
# app's.
tailscale_daemon_versions() {
  tm_out=$(bound_step 30 "$tm_brew/opt/tailscale/bin/tailscale" \
    --socket="$tm_sock" \
    version --daemon 2>/dev/null) || tm_out=
  tm_cli=$(printf '%s\n' "$tm_out" | sed -n 's/^ *long version: //p')
  tm_dmn=$(printf '%s\n' "$tm_out" | sed -n 's/^Daemon: //p')
}

# True when the profile runs Tailscale as the tailscale-app cask, not the
# brew formula (sd:6475).
tailscale_runs_app() {
  ! manifest brew | sed 's|.*/||' | grep -qx tailscale &&
    manifest cask | grep -qx tailscale-app
}

# The tailscale-app cask ships no CLI, and sd-db, repo-sync.sh and this
# script call `tailscale` from PATH (sd:6554). A wrapper goes in
# ~/.local/bin, first on JOB_PATH and the login PATH: through a symlink the
# app dies, its bundle identifier unknown (sd:6583). The wrapper is the
# user's own file, so no sudo; mv reported a link root-owned because it
# stats the app binary behind it. The formula's own CLI replaces it.
tailscale_cli_link() {
  tl_link="$HOME/.local/bin/tailscale"
  tl_app="$APPLICATIONS_DIR/Tailscale.app/Contents/MacOS/Tailscale"
  tl_exec="exec \"$tl_app\" \"\$@\""
  tl_ours=0 tl_stale=0
  if [ -L "$tl_link" ]; then
    [ "$(readlink "$tl_link")" != "$tl_app" ] || tl_stale=1
  elif [ -f "$tl_link" ] &&
       [ "$(cat "$tl_link")" = "$(printf '#!/bin/sh\n%s' "$tl_exec")" ]; then
    # Only the whole wrapper this writes is ours: one with the operator's
    # own lines around the exec line stays theirs, never deleted.
    tl_ours=1
  fi
  if tailscale_runs_app; then
    if [ "$tl_ours" -eq 1 ]; then
      echo "  ok      tailscale CLI wrapper $tl_link"
    elif [ "$tl_stale" -eq 0 ] && { [ -e "$tl_link" ] || [ -L "$tl_link" ]; }; then
      echo "  DIFFERS $tl_link is not a wrapper for $tl_app; move it aside"
    else
      if [ "$tl_stale" -eq 1 ]; then
        echo "  STALE   tailscale CLI link $tl_link; the app dies through a symlink, so a wrapper replaces it"
      else
        echo "  MISSING tailscale CLI wrapper $tl_link: $tl_exec"
      fi
      # rm first: a write through the old symlink would land in the app.
      run sh -c 'mkdir -p "${1%/*}" && rm -f "$1" &&
        printf "#!/bin/sh\n%s\n" "$2" > "$1" && chmod 755 "$1"' sh "$tl_link" "$tl_exec"
    fi
  elif [ "$tl_ours" -eq 1 ] || [ "$tl_stale" -eq 1 ]; then
    echo "  EXTRA   tailscale CLI wrapper $tl_link; the profile runs no tailscale-app cask"
    run rm "$tl_link"
  fi
}
