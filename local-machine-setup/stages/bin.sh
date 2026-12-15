# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the bin stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

stage_bin() {
  echo "== bin"
  if [ -x "$ROOT/local-bin-links/bin-links.sh" ]; then
    # The profile's opt-in rows (jev), one line of words (sd:11296).
    bin_optional=$(manifest optional | tr '\n' ' ' | sed 's/ $//')
    if [ "$APPLY" -eq 1 ]; then
      # The pipe hides the tool's exit status; the braces keep it (sd:3543).
      { BIN_LINKS_OPTIONAL="$bin_optional" "$ROOT/local-bin-links/bin-links.sh" install \
          || note_failure "bin-links.sh install" "$?"; } | sed 's/^/  /'
    else
      # Not tagged [dry-run]: `status` is already read-only and reports what
      # IS, so tagging it as a would-be action misread as "would link these"
      # and hid the MISSING/DIFFERS states from the drift count.
      BIN_LINKS_OPTIONAL="$bin_optional" "$ROOT/local-bin-links/bin-links.sh" status | sed 's/^/  /'
    fi
  else
    echo "  local-bin-links missing from the repo"
  fi
  jev_profile_off
}

# Jev's kill switch file, as jev.py's flag_file finds it through jev.sh,
# which first loads Jev's tool config: a JEV_FLAG_FILE set there counts.
jev_flag_file() {
  (
    st_source_env jev >/dev/null 2>&1 || :
    echo "${JEV_FLAG_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/jev/enabled}"
  )
}

# Exit 0 when Jev's kill switch file reads off. Read the file, not `jev
# enabled`: that exits 3 when this shell lacks the key, which a later
# caller's env.sh supplies. The words are jev.py's FLAG_OFF.
jev_switched_off() {
  js_word=$(tr -d '[:space:]' 2>/dev/null < "$(jev_flag_file)" | tr '[:upper:]' '[:lower:]') || js_word=
  case $js_word in 0|off|false|no|disabled) return 0 ;; esac
  return 1
}

# Jev calls leave the machine, so it stays off unless the profile opts in.
# A removed link is not enough: notify.sh runs this checkout's jev.sh.
# So switch it off at Jev's own switch, which every caller reads
# (sd:11294). The bin stage and the satellite stage both call this:
# `update satellite` runs no bin stage. An opted-in machine keeps its
# switch: it is the operator's, as is a session's own JEV_ENABLED=1.
jev_profile_off() {
  optional_on jev && return 0
  [ -x "$ROOT/local-jev/jev.sh" ] || return 0
  jev_switched_off && return 0
  echo "  DIFFERS jev answers on this machine, and $PROFILE.optional does not name it"
  run "$ROOT/local-jev/jev.sh" off
}
