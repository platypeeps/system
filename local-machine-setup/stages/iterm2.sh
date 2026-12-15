# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the iterm2 stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# iTerm2 keeps everything — profiles, keymaps, colors — in one nested plist,
# so per-key `defaults write` is useless here. iTerm2's own answer is a custom
# prefs folder: point it at a synced directory and the whole plist travels
# with the machine. The manifest holds that one path, profile-scoped because
# the Drive mount differs per machine.
stage_iterm2() {
  echo "== iterm2"
  dir=$(manifest iterm2 | head -1)
  if [ -z "$dir" ]; then
    echo "  ok      iTerm2 prefs stay local (no synced folder in $PROFILE.iterm2)"
    return 0
  fi
  if [ ! -d "$APPLICATIONS_DIR/iTerm.app" ]; then
    echo "  SKIP    iTerm.app not installed (cask iterm2)"
    return 0
  fi
  # Exit 3 is no folder, 4 a folder with no plist. Bounded like the vault
  # read: the folder sits on a synced mount that stalls (sd:4832); a timeout
  # or a failed read is no answer, not a folder that is not there.
  py="${MACHINE_SETUP_PYTHON:-python3}"
  it_rc=0
  bound_step 30 "$py" -c 'import os, stat, sys
def mode(path):
    try:
        return os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0
if not stat.S_ISDIR(mode(sys.argv[1])):
    sys.exit(3)
if not stat.S_ISREG(mode(os.path.join(sys.argv[1], "com.googlecode.iterm2.plist"))):
    sys.exit(4)' "$dir" 2>/dev/null || it_rc=$?
  if [ "$it_rc" -eq 3 ]; then
    echo "  MISSING prefs folder $dir — not synced down yet; re-run once it is"
    return 0
  fi
  # Repointing iTerm2 at an empty folder makes it write fresh defaults there,
  # and the synced settings are what get lost. Stop before touching prefs.
  if [ "$it_rc" -eq 4 ]; then
    echo "  MISSING $dir/com.googlecode.iterm2.plist — folder is empty, not repointing iTerm2"
    return 0
  fi
  if [ "$it_rc" -ne 0 ]; then
    it_why="could not be read"
    [ "$it_rc" -ne 124 ] || it_why="did not answer in time"
    echo "  DIFFERS prefs folder $dir $it_why, state unknown; iTerm2 not repointed"
    return 0
  fi
  echo "  ok      com.googlecode.iterm2.plist present"

  changed=0
  cur=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || echo "(unset)")
  if [ "$cur" = "$dir" ]; then
    echo "  ok      PrefsCustomFolder = $cur"
  else
    defaults_write com.googlecode.iterm2 PrefsCustomFolder string "$dir"
    changed=1
  fi
  cur=$(defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null || echo "(unset)")
  if [ "$cur" = "1" ]; then
    echo "  ok      LoadPrefsFromCustomFolder = 1"
  else
    defaults_write com.googlecode.iterm2 LoadPrefsFromCustomFolder bool true
    changed=1
  fi

  if [ "$changed" -eq 1 ]; then
    echo "  NOTE    quit iTerm2 before applying: it rewrites its plist on quit"
    echo "          and a running instance would overwrite these keys"
  fi
}
