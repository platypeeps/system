# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the system stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Root-owned one-off system state, formerly checklist-only. Needs sudo, so
# it prompts once under --apply (the sudoers grace period keeps it to once);
# everything already in the wanted state is skipped without sudo.
stage_system() {
  echo "== system"
  if [ -e /var/db/useLS ]; then
    echo "  ok      /var/db/useLS"
  else
    echo "  MISSING /var/db/useLS"
    sudo_run "sudo touch /var/db/useLS" sudo touch /var/db/useLS
  fi
  if [ -e "$TIMEOUT_SUDOERS" ]; then
    echo "  ok      sudo timestamp_timeout drop-in"
  else
    echo "  MISSING sudo timestamp_timeout drop-in"
    # Held in a variable so the command shown in the deferred summary cannot
    # drift from the command actually run.
    # The Spotlight drop-in's shape: checked before it goes in, so a failed
    # check leaves no drop-in behind (sd:3548). sudo skips the dotted name.
    ts_tmp="$(dirname "$TIMEOUT_SUDOERS")/.$(basename "$TIMEOUT_SUDOERS").tmp"
    sudoers_cmd="echo \"Defaults timestamp_timeout=60\" > $ts_tmp && chmod 440 $ts_tmp && visudo -cf $ts_tmp && mv $ts_tmp $TIMEOUT_SUDOERS || { rm -f $ts_tmp; exit 1; }"
    sudo_run "sudo sh -c '$sudoers_cmd'" sudo sh -c "$sudoers_cmd"
  fi
  # Reading Spotlight's exclusions needs root on every run, and a nightly run
  # or an agent shell has no ticket (sd:3232). This rule allows that one read
  # without a password and nothing else; adding a path still asks. visudo
  # checks the file before it goes in, and sudo skips names with a dot, so a
  # bad or half-written rule never takes effect.
  if [ -n "$(spotlight_wanted)" ]; then
    if [ -e "$SPOTLIGHT_SUDOERS" ]; then
      echo "  ok      Spotlight read sudoers drop-in"
    else
      # The one sign of this gap: without the drop-in the Spotlight read
      # below prints DEFER, which is not a drift word.
      echo "  MISSING Spotlight read sudoers drop-in"
      sr_rule="$(id -un) ALL=(root) NOPASSWD: /usr/bin/plutil -convert xml1 -o - $SPOTLIGHT_PLIST"
      sr_tmp="$(dirname "$SPOTLIGHT_SUDOERS")/.$(basename "$SPOTLIGHT_SUDOERS").tmp"
      sr_cmd="printf '%s\\n' '$sr_rule' > $sr_tmp && chmod 440 $sr_tmp && visudo -cf $sr_tmp && mv $sr_tmp $SPOTLIGHT_SUDOERS || { rm -f $sr_tmp; exit 1; }"
      sudo_run "sudo sh -c \"$sr_cmd\"" sudo sh -c "$sr_cmd"
    fi
  fi
  # One on PATH wins, so a test can stand in for it.
  fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then fw=$(command -v socketfilterfw); fi
  if [ -x "$fw" ]; then
    if "$fw" --getglobalstate 2>/dev/null | grep -q enabled; then
      echo "  ok      application firewall on"
    else
      echo "  DIFFERS application firewall off"
      sudo_run "sudo $fw --setglobalstate on" sudo "$fw" --setglobalstate on
    fi
    if "$fw" --getstealthmode 2>/dev/null | grep -q on; then
      echo "  ok      firewall stealth mode on"
    else
      echo "  DIFFERS firewall stealth mode off"
      sudo_run "sudo $fw --setstealthmode on" sudo "$fw" --setstealthmode on
    fi
  fi
  # Owned by the user, so no sudo — a refused password does not skip this.
  for d in $HARDEN_DIRS; do
    hp="$HOME/$d"
    [ -d "$hp" ] || continue
    if [ "$(stat -f '%Lp' "$hp")" = "700" ]; then
      echo "  ok      ~/$d is 700"
    else
      echo "  DIFFERS ~/$d is not 700"
      run chmod 700 "$hp"
    fi
  done
  # /Users is root-owned, so this one does need sudo — and defers cleanly on a
  # machine where the user is not an admin.
  # Command substitution rather than a pipe into `while`: sudo_run records what
  # it could not run in DEFERRED, and a pipeline would run it in a subshell
  # where that assignment dies with the loop.
  aliases=$(missing_home_aliases)
  if [ -z "$aliases" ]; then
    echo "  ok      repo config symlinks resolve"
  else
    for alias_path in $aliases; do
      echo "  MISSING home alias $alias_path"
      sudo_run "sudo ln -s $(basename "$HOME") $alias_path" \
        sudo ln -s "$(basename "$HOME")" "$alias_path"
    done
  fi
  system_nsmb
  system_spotlight
}

nsmb_scan() { # file
  [ -e "$1" ] || set -- /dev/null
  awk -v mode=scan -v want="$NSMB_WANT" "$NSMB_AWK" "$1"
}

nsmb_merge() { # file, "key=value ..."
  [ -e "$1" ] || set -- /dev/null "$2"
  awk -v mode=merge -v want="$2" "$NSMB_AWK" "$1"
}

system_nsmb() {
  # A failed read is unknown, not clean, so it counts as drift.
  if ! nc_scan=$(nsmb_scan "$NSMB_CONF" 2>&1); then
    echo "  DIFFERS nsmb.conf soft mounts: cannot read $NSMB_CONF, state unknown"
    return 0
  fi
  if [ "$nc_scan" = unknown ]; then
    echo "  DIFFERS nsmb.conf soft mounts: $NSMB_CONF has a [ with no ] or a line over 2000 bytes, state unknown; edit by hand"
    return 0
  fi
  nc_add=$(printf '%s\n' "$nc_scan" | sed -n 's/^missing //p' | tr '\n' ' ' | sed 's/ $//')
  nc_differs=$(printf '%s\n' "$nc_scan" | sed -n 's/^differs //p' | tr '\n' ' ' | sed 's/ $//')
  if [ -z "$nc_add" ] && [ -z "$nc_differs" ]; then
    echo "  ok      nsmb.conf soft mounts"
    return 0
  fi
  # The operator's own value stays: only a missing key is added.
  [ -z "$nc_differs" ] ||
    echo "  DIFFERS nsmb.conf soft mounts: [default] has $nc_differs in $NSMB_CONF; want $NSMB_WANT, edit by hand"
  [ -n "$nc_add" ] || return 0
  if [ -e "$NSMB_CONF" ]; then
    echo "  MISSING nsmb.conf soft mounts: $nc_add under [default] (applies at the next mount: eject and reconnect, or reboot)"
  else
    echo "  MISSING nsmb.conf soft mounts: no $NSMB_CONF (applies at the next mount: eject and reconnect, or reboot)"
  fi
  # Merged here as this user, then written by root beside the target and
  # moved over it, after a dated copy of the old file: a stop at any point
  # leaves the old file or the new one, and the next run finishes the job.
  #
  # The command carries the merged content itself, the way the two sudoers
  # drop-ins above carry their rule (sd:8609 review). It reads no file this
  # run left behind: the operator pastes a deferred line days later, by
  # which time the periodic cleaner has pruned anything under TMPDIR, and a
  # dry run prints the same string, which would then make the dated backup
  # and fail at a file no run ever built. The merge runs in both modes for
  # that reason, and a merge that cannot answer is a failure, not an empty
  # file.
  #
  # That content is a snapshot, so the command refuses rather than write it
  # over a file that moved since it was printed (lane review of b4eda792).
  # The operator may add a server section between reading `status` and
  # pasting the line, and an unconditional write would drop it. cksum, not
  # a digest: this catches an edit of the operator's own, and no hostile
  # local user is in scope. The backup stamp is left for the pasting shell,
  # so a second paste cannot overwrite the first paste's backup.
  if ! nc_body=$(nsmb_merge "$NSMB_CONF" "$nc_add"); then
    note_failure "build the new $NSMB_CONF" 1
    return 0
  fi
  if [ -e "$NSMB_CONF" ]; then
    nc_sum=$(cksum < "$NSMB_CONF")
  else
    nc_sum=absent
  fi
  nc_new="$(dirname "$NSMB_CONF")/.$(basename "$NSMB_CONF").tmp"
  # One single-quoted printf argument per line, each embedded `'` closed,
  # escaped and reopened, so no value already in the file can end the
  # quoting, expand, or run a command when the line is pasted.
  nc_args=$(printf '%s\n' "$nc_body" | sed "s/'/'\\\\''/g; s/^/'/; s/\$/'/" | tr '\n' ' ')
  # 2>/dev/null before the input redirect, not after: redirections are
  # applied left to right, so a missing file reports through the one already
  # in place and the `absent` fallback answers for it.
  nc_cmd="nc_now=\$(cksum 2>/dev/null < $NSMB_CONF || echo absent); [ \"\$nc_now\" = \"$nc_sum\" ] || { echo \"$NSMB_CONF changed since this line was printed; re-run machine-setup.sh update system for a current one\" >&2; exit 1; }; { [ ! -e $NSMB_CONF ] || cp -p $NSMB_CONF $NSMB_CONF.bak-\$(date +%Y%m%d%H%M%S); } && printf '%s\n' ${nc_args}> $nc_new && chmod 644 $nc_new && mv $nc_new $NSMB_CONF || { rm -f $nc_new; exit 1; }"
  # Single quotes around the whole command, not double: the content can
  # hold a $ or a backtick, and a double-quoted paste would expand it.
  nc_shown=$(printf '%s' "$nc_cmd" | sed "s/'/'\\\\''/g")
  sudo_run "sudo sh -c '$nc_shown'" sh -c "$nc_cmd"
}

# The paths <profile>.spotlight wants kept out of the index, one per line.
# A leading `~` is this account's home, so one list serves any user name.
spotlight_wanted() {
  manifest spotlight | spotlight_expand
}

# Manifest entries on stdin, as the absolute paths the live list holds.
# capture runs common.spotlight through it too, so `~/repos/` in common and
# <users>/<name>/repos in the live list are the same entry.
spotlight_expand() {
  while IFS= read -r sw; do
    # The quoted `~` is the literal the manifest holds, matched on purpose.
    # shellcheck disable=SC2088
    case "$sw" in
      "~") sw="$HOME" ;;
      # ${sw#??} drops the two characters `~/`.
      "~/"*) sw="$HOME/${sw#??}" ;;
    esac
    # The store holds no trailing slash; `~/repos/` must still match.
    case "$sw" in /) ;; */) sw="${sw%/}" ;; esac
    printf '%s\n' "$sw"
  done
}

# Reads the live list into $1, one path per line, and returns 0. On failure it
# returns 1 with SPOTLIGHT_WHY and SPOTLIGHT_FIX set to the cause and the
# remedy. SPOTLIGHT_KEY says whether the plist has an Exclusions array at all.
#
# Runs in the caller's shell, not in $(...), so those globals survive. It is
# called inside `if`, where set -e is off, so every step checks for itself.
#
# One sudo call converts the store to XML in a 0600 temp file; PlistBuddy then
# reads the copy without sudo. PlistBuddy alone cannot tell an unreadable file
# from a missing key: it reports both as "Does Not Exist".
#
# Without --apply this never prompts: `sudo -n` has a cached ticket, the
# sudoers drop-in allows the read (sd:3232), or the read defers. The nightly
# `status` run is non-interactive.
spotlight_read() { # outfile
  SPOTLIGHT_KEY=0; SPOTLIGHT_WHY=""; SPOTLIGHT_FIX=""
  : > "$1"
  if ! sudo -n true 2>/dev/null &&
     ! sudo -n -l plutil -convert xml1 -o - "$SPOTLIGHT_PLIST" >/dev/null 2>&1; then
    if [ "$APPLY" -ne 1 ] || ! sudo -v; then
      SPOTLIGHT_WHY="reading $SPOTLIGHT_PLIST needs sudo, and no sudo ticket is cached"
      SPOTLIGHT_FIX="run 'sudo -v', then re-run (or re-run with --apply)"
      return 1
    fi
  fi
  sr_xml=$(mktemp); sr_err=$(mktemp)
  # The redirects run as this user on purpose: the copy is ours to delete.
  # shellcheck disable=SC2024
  if ! sudo -n plutil -convert xml1 -o - "$SPOTLIGHT_PLIST" > "$sr_xml" 2> "$sr_err"; then
    # Some plutil builds print the error on stdout (the CI runner's does), so
    # stderr first, then stdout.
    sr_msg=$(cat "$sr_err" "$sr_xml" | grep -m 1 . || :)
    # A plutil that says nothing at all: ask whether the file is there.
    if [ -z "$sr_msg" ] && ! sudo -n test -e "$SPOTLIGHT_PLIST"; then
      sr_msg="No such file"
    fi
    rm -f "$sr_xml" "$sr_err"
    case "$sr_msg" in
      *"no such file"*|*"No such file"*)
        SPOTLIGHT_WHY="$SPOTLIGHT_PLIST does not exist"
        SPOTLIGHT_FIX="check that Spotlight indexes this volume: mdutil -s /" ;;
      # Root that cannot open a file has hit TCC, not a file mode. The
      # message says "Operation not permitted" or "don't have permission".
      *"not permitted"*|*"permission"*)
        SPOTLIGHT_WHY="sudo cannot open $SPOTLIGHT_PLIST without Full Disk Access"
        SPOTLIGHT_FIX="grant this terminal Full Disk Access (System Settings > Privacy & Security > Full Disk Access), then re-run" ;;
      *)
        SPOTLIGHT_WHY="could not read $SPOTLIGHT_PLIST: ${sr_msg:-plutil failed}"
        SPOTLIGHT_FIX="read it by hand: sudo plutil -p $SPOTLIGHT_PLIST" ;;
    esac
    return 1
  fi
  # A missing key is an empty list, not an error: a volume that never had an
  # exclusion has no array. PlistBuddy prints an array as `Array {`, one
  # indented value per line, then `}`.
  if "$PLISTBUDDY" -c 'Print :Exclusions' "$sr_xml" > "$sr_err" 2>/dev/null; then
    SPOTLIGHT_KEY=1
    sed -e '1d' -e '$d' -e 's/^[[:space:]]*//' "$sr_err" | grep -v '^$' > "$1" || :
  fi
  rm -f "$sr_xml" "$sr_err"
  return 0
}

# Compares <profile>.spotlight with the live list: `ok` per present path,
# `MISSING` per absent one, `EXTRA` per path the profile does not name. Under
# --apply it adds each missing path and restarts mds once, all through sudo_run
# so a refused sudo defers. It never removes a path: an exclusion someone added
# by hand is a decision, and capture is how it reaches the profile.
#
# mds reads the list when it starts, so an edit without the restart does
# nothing until the next boot. After the restart the list is read again; a path
# still absent then means something wrote the file back.
system_spotlight() {
  wanted=$(spotlight_wanted)
  if [ -z "$wanted" ]; then
    echo "  --      no Spotlight exclusions in this profile"
    return 0
  fi
  ss_cur=$(mktemp)
  if ! spotlight_read "$ss_cur"; then
    rm -f "$ss_cur"
    echo "  DEFER   Spotlight exclusions not read: $SPOTLIGHT_WHY; $SPOTLIGHT_FIX"
    if [ "$APPLY" -eq 1 ]; then
      DEFERRED="$DEFERRED    $SPOTLIGHT_FIX  (Spotlight exclusions)
"
    fi
    return 0
  fi
  missing=""
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    if grep -Fxq -- "$p" "$ss_cur"; then
      echo "  ok      Spotlight excludes $p"
    else
      echo "  MISSING Spotlight exclusion $p"
      missing="$missing$p
"
    fi
  done <<EOF_SPOTLIGHT
$wanted
EOF_SPOTLIGHT
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    printf '%s\n' "$wanted" | grep -Fxq -- "$p" \
      || echo "  EXTRA   Spotlight exclusion $p (not in the profile; left in place, capture records it)"
  done < "$ss_cur"
  rm -f "$ss_cur"
  [ -n "$missing" ] || return 0

  added=0
  if [ "$SPOTLIGHT_KEY" -eq 0 ]; then
    sudo_run "sudo $PLISTBUDDY -c 'Add :Exclusions array' $SPOTLIGHT_PLIST" \
      "$PLISTBUDDY" -c 'Add :Exclusions array' "$SPOTLIGHT_PLIST"
  fi
  # A heredoc, not a pipe: `added` and DEFERRED must outlive the loop.
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    # PlistBuddy parses its -c string itself: an apostrophe is "Unclosed
    # Quotes" (and it still exits 0), a double quote is dropped from the
    # value. The path stays MISSING, and the add is left to a person.
    case "$p" in
      *\'*|*\"*|*\\*)
        echo "  SKIP    cannot add $p: PlistBuddy mangles quotes and backslashes; add it in System Settings > Spotlight"
        continue ;;
    esac
    # `:Exclusions:` with no index appends to the array.
    ss_before="$DEFERRED"
    sudo_run "sudo $PLISTBUDDY -c 'Add :Exclusions: string $p' $SPOTLIGHT_PLIST" \
      "$PLISTBUDDY" -c "Add :Exclusions: string $p" "$SPOTLIGHT_PLIST"
    [ "$DEFERRED" = "$ss_before" ] && added=$((added + 1))
  done <<EOF_SPOTLIGHT
$missing
EOF_SPOTLIGHT
  [ "$added" -gt 0 ] || return 0
  sudo_run "sudo launchctl kickstart -k system/com.apple.metadata.mds" \
    launchctl kickstart -k system/com.apple.metadata.mds
  [ "$APPLY" -eq 1 ] || return 0
  ss_cur=$(mktemp)
  if spotlight_read "$ss_cur"; then
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      grep -Fxq -- "$p" "$ss_cur" \
        || echo "  MISSING Spotlight exclusion $p (still absent after the add and the mds restart)"
    done <<EOF_SPOTLIGHT
$missing
EOF_SPOTLIGHT
  fi
  rm -f "$ss_cur"
}
