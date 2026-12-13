# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the agents stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# A tracked plist as this machine installs it: @HOME@, @LABEL@, @ROOT@
# (this checkout) and @PACK@ (the command pack checkout) replaced, so one file serves any account name and any
# checkout location. A plist without placeholders comes out unchanged, which is
# what a captured one is. Writes into $3 and prints nothing.
sed_value() { printf '%s' "$1" | sed 's/[|&\\]/\\&/g'; }
agent_render() { # label, tracked plist, rendered plist
  sed -e "s|@HOME@|$(sed_value "$HOME")|g" \
      -e "s|@LABEL@|$(sed_value "$1")|g" \
      -e "s|@ROOT@|$(sed_value "$ROOT")|g" \
      -e "s|@PACK@|$(sed_value "$SD_PACK_ROOT")|g" "$2" > "$3"
}

# The Label a plist names; exits non-zero when it names none or cannot be
# read. python3, not plutil: the suite runs on Linux too.
plist_label() { # plist path
  python3 - "$1" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as f:
        label = plistlib.load(f).get("Label")
except Exception:
    sys.exit(2)
if not isinstance(label, str) or not label:
    sys.exit(1)
print(label)
PY
}

# LaunchAgent plists captured into launchagents/. Same never-overwrite rule
# as dotfiles: a machine-local plist edit wins until capture. A captured plist
# embeds absolute paths, so it only transplants between machines with the same
# username and checkout location; a plist written with the agent_render
# placeholders transplants anywhere.
# Boots a job out. Succeeds when launchd holds no job under the label
# afterwards: the bootout did it, or the job was never loaded, which makes
# bootout fail. A job still loaded is reported FAILED and returns 1, so the
# caller does not bootstrap over it or remove its plist. A bootout that
# succeeds can return while launchd still holds the job, and a bootstrap
# then fails with exit 5 (sd:6454), so it waits up to 10 s for the label to
# leave.
agent_bootout() { # label
  ab_rc=0
  try_run launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || ab_rc=$?
  if [ "$ab_rc" -eq 0 ]; then
    [ "$APPLY" -eq 1 ] || return 0
    ab_n=0
    while launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1; do
      if [ "$ab_n" -ge 10 ]; then
        note_failure "launchctl bootout gui/$(id -u)/$1 (still loaded after ${ab_n}s)" "$ab_rc"
        return 1
      fi
      ab_n=$((ab_n + 1))
      sleep 1
    done
    return 0
  fi
  launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1 || return 0
  note_failure "launchctl bootout gui/$(id -u)/$1" "$ab_rc"
  return 1
}

# Replaces the plist of a loaded agent; launchd holds the plist it was handed,
# so the job goes out and back in. The new plist is staged beside the old one
# first: a failed copy (a full disk can leave a part file) leaves the job and
# its plist as they were. A job that will not go out keeps its old plist too.
# A rename cannot leave a part file, so after a failed rename the old plist is
# whole and is loaded back. Every failure records nothing, so the next run
# finds the same drift and retries.
agent_replace() { # label, src, dst
  run_ok backup_file "$3" || return 0
  if ! run_ok cp "$2" "$3.new" || ! agent_bootout "$1"; then
    rm -f "$3.new"
    return 0
  fi
  if run_ok mv "$3.new" "$3"; then
    record_hash "agents/$1" "$3"
  else
    rm -f "$3.new"
  fi
  run launchctl bootstrap "gui/$(id -u)" "$3"
}

stage_agents() {
  echo "== agents"
  hub_ask
  # brew services' homebrew.mxcl.herdr starts herdr from launchd, so macOS
  # charges every session's file access to herdr, whose grant each upgrade
  # drops. With no agent, the first herdr client starts the server from a
  # terminal, whose grant covers it (sd:6466). Reported, never stopped here:
  # stopping herdr ends every session on the machine.
  # A loaded service's print names it; an exit 0 alone is no evidence.
  if launchctl print "gui/$(id -u)/homebrew.mxcl.herdr" 2>/dev/null | grep -q 'homebrew\.mxcl\.herdr'; then
    echo "  DIFFERS homebrew.mxcl.herdr is loaded — launchd starts herdr, outside the terminal's grant; run 'brew services stop herdr' (it ends every herdr session); the next herdr client starts the server"
  fi
  agents=$(role_agents)
  if [ -z "$agents" ]; then
    echo "  no launch agents in this profile"
    return 0
  fi
  rendered=$(mktemp -d)
  echo "$agents" | while read -r label; do
    # A guard: no satellite profile lists a hub-only agent today, and one
    # that adds it later must not start a second dashboard.
    # Skipped, not removed: the satellite stage reports one already here.
    if sd_hub_only "$label" && is_satellite && ! hub_holder; then
      echo "  SKIP    $label — hub only, and this machine is a satellite ($PROFILE.satellite or $SD_HUB_CONFIG)"
      continue
    fi
    src=$(agent_source "$label")
    [ -n "$src" ] || src="$AGENT_DIR/$label.plist"
    dst="$HOME/Library/LaunchAgents/$label.plist"
    if [ -f "$src" ]; then
      agent_render "$label" "$src" "$rendered/$label.plist"
      src="$rendered/$label.plist"
      # launchd loads a plist under its own Label, not its file name. One
      # that differs read UNLOADED every run, and its bootstrap failed on the
      # label already loaded (sd:3547). Not installed until it matches.
      src_label=$(plist_label "$src") || src_label=
      if [ "$src_label" != "$label" ]; then
        echo "  DIFFERS $label — $AGENT_DIR/$label.plist names Label '${src_label:-none readable}'; launchd would load it under that name; fix the Label, then rerun"
        continue
      fi
    fi
    if [ ! -f "$src" ]; then
      echo "  --      $label not captured in the repo yet"
    elif [ ! -e "$dst" ]; then
      # Every other branch below prints a word the drift counter greps for.
      # This one used to print only its `run` lines, so a launch agent that
      # was never installed showed a remediation and still counted as zero
      # drift -- how one metering agent stayed missing for a day.
      echo "  MISSING $label — no plist here yet"
      # Staged and renamed, as in agent_replace: a part file left by a failed
      # copy would read as a local edit on the next run.
      if run_ok cp "$src" "$dst.new" && run_ok mv "$dst.new" "$dst"; then
        record_hash "agents/$label" "$dst"
        run launchctl bootstrap "gui/$(id -u)" "$dst"
      else
        rm -f "$dst.new"
      fi
    # The pack's `dashboard.sh install` writes the dashboard's plist (its
    # bash start, --config and env) and verifies the server it loads, so its
    # bytes are the pack's, not drift; the template only bootstraps a
    # machine without one (sd:6707). Whether launchd runs it is still asked.
    elif [ "$label" = "$LABEL_PREFIX.sd-dashboard" ]; then
      if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
        echo "  ok      $label — the pack's dashboard installer owns this plist"
      else
        echo "  UNLOADED $label — plist present but launchd is not running it"
        run launchctl bootstrap "gui/$(id -u)" "$dst"
      fi
    elif ! cmp -s "$src" "$dst"; then
      if matches_record "agents/$label" "$dst"; then
          echo "  STALE   $label — untouched here, repo moved ahead"
          agent_replace "$label" "$src" "$dst"
      elif has_record "agents/$label"; then
          if [ "$FORCE" -eq 1 ]; then
            echo "  DIFFERS $label — edited here; --force overwrites (backup kept)"
            agent_replace "$label" "$src" "$dst"
          else
            echo "  DIFFERS $label — edited here; keep it with 'capture --apply', discard it with --force"
          fi
      elif [ "$FORCE" -eq 1 ]; then
          echo "  DIFFERS $label — nothing recorded; --force overwrites (backup kept)"
          agent_replace "$label" "$src" "$dst"
      else
          echo "  DIFFERS $label — machine and repo disagree, nothing recorded says which moved; review, then 'capture --apply' or --force"
      fi
    # Same blind spot as the cron stage: a plist present and matching says
    # nothing about whether launchd is actually running it.
    elif ! launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
      echo "  UNLOADED $label — plist current but launchd is not running it"
      run launchctl bootstrap "gui/$(id -u)" "$dst"
    else
      echo "  ok      $label"
      record_hash "agents/$label" "$dst"
    fi
  done
  rm -rf "$rendered"
}
