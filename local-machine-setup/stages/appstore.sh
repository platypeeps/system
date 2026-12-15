# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the appstore stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

stage_appstore() {
  echo "== appstore"
  # NOT named `want`/`have`: sh functions share globals, and `want` is the
  # stage filter do_stages is iterating on. Clobbering it made every later
  # stage execute even when a single stage was requested.
  apps=$(manifest mas)
  if [ -z "$apps" ]; then
    echo "  no App Store apps in this profile"
    return 0
  fi
  command -v mas >/dev/null 2>&1 || { echo "  mas MISSING (brew install mas)"; return 0; }

  # `mas list` prints "<id>  <name>  (<version>)"; compare on the id alone,
  # since names carry spaces and versions drift.
  # A listing mas could not give is unknown, not empty: read as empty, it
  # would try every install again, each up to its bound (sd:3536).
  if ! mas_listing=$(bound_step 300 mas list 2>/dev/null); then
    echo "  FAILED  mas list did not answer; App Store apps not checked"
    return 0
  fi
  installed_apps=$(printf '%s\n' "$mas_listing" | awk '{print $1}' | sort)
  # A beta or TestFlight build lists under id 0, so the id alone reads it as
  # missing. Its name still matches: "<id>  <name>  (<version>)", name trimmed.
  installed_names=$(printf '%s\n' "$mas_listing" \
    | sed -e 's/^[[:space:]]*[0-9][0-9]*[[:space:]]*//' -e 's/[[:space:]]*([^()]*)[[:space:]]*$//')
  echo "$apps" | while read -r line; do
    id=$(echo "$line" | awk '{print $1}')
    name=$(echo "$line" | cut -d' ' -f2-)
    case "$id" in
      ''|*[!0-9]*) echo "  SKIP    malformed entry: $line"; continue ;;
    esac
    if echo "$installed_apps" | grep -qx "$id"; then
      echo "  ok      $id $name"
    elif [ -n "$name" ] && printf '%s\n' "$installed_names" | grep -qxF "$name"; then
      echo "  ok      $id $name (installed under another id, such as a beta)"
    else
      # Said out loud, not left implicit in the `run` line. A dry run printed
      # only "[dry-run] mas install <id>", which `status` does not count, so a
      # missing App Store app added nothing to the drift number.
      echo "  MISSING $id $name"
      # `mas install` can need sudo, which a nightly run under launchd does
      # not have. A failure here used to end the loop and, under set -e, the
      # whole run: every later stage was skipped. Report it and go on.
      if ! try_run bound_step 1800 mas install "$id"; then
        echo "  FAILED  mas install $id $name — install it by hand"
      fi
    fi
  done
}
