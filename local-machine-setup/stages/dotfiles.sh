# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the dotfiles stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

stage_dotfiles() {
  echo "== dotfiles"
  # Scratch for dotfile_view; the record is a hash of what the stage judges,
  # so a session line written after install does not read as a local edit.
  view=$(mktemp)
  guarded=$(mktemp)
  for f in $(dotfile_list); do
    src=$(dotfile_src "$f")
    dst="$HOME/$f"
    if [ -n "$src" ] && ! src=$(dotfile_guarded "$f" "$src" "$guarded"); then
      note_failure "guard the captured $f" 1
      continue
    fi
    if [ -z "$src" ]; then
      # Capture clears this line, and it takes a regular file (sd:16214).
      [ ! -f "$dst" ] || echo "  --      $f not captured for $PROFILE yet"
    elif [ ! -e "$dst" ]; then
      # Said out loud, same lesson as the appstore stage: dry-run lines alone
      # are invisible to status's drift count.
      echo "  MISSING $f"
      # Entries may be nested (.ssh/config, .config/gh/config.yml), so the
      # parent directory may not exist on a fresh machine.
      if run_ok mkdir -p "$(dirname "$dst")" && copy_dotfile "$f" "$src" "$dst"; then
        record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
      fi
    elif cmp -s "$src" "$(dotfile_view "$f" "$dst" "$view")"; then
      record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
      # The content alone read ok after a chmod that failed past its copy
      # (sd:5940). find -perm is POSIX; a failed probe reads as wrong.
      # -H reads a symlink's target, the file cmp and chmod act on (sd:5960).
      mode=$(dotfile_mode "$f")
      if [ -n "$mode" ] && [ -z "$(find -H "$dst" -prune -perm "$mode" 2>/dev/null)" ]; then
        echo "  DIFFERS $f — mode is not $mode"
        run chmod "$mode" "$dst"
      else
        echo "  ok      $f"
      fi
    else
      # The machine file still being what we installed means nobody here
      # touched it, so the repo is what moved.
      if matches_record "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"; then
          echo "  STALE   $f — untouched here, repo moved ahead"
          if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
            record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
          fi
      elif has_record "dotfiles/$f"; then
          if [ "$FORCE" -eq 1 ]; then
            echo "  DIFFERS $f — edited here; --force overwrites (backup kept)"
            if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
              record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
            fi
          else
            echo "  DIFFERS $f — edited here; keep it with 'capture --apply', discard it with --force"
          fi
      elif [ "$FORCE" -eq 1 ]; then
          echo "  DIFFERS $f — nothing recorded; --force overwrites (backup kept)"
          if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
            record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
          fi
      else
          echo "  DIFFERS $f — machine and repo disagree, nothing recorded says which moved; review, then 'capture --apply' or --force"
      fi
    fi
  done
  rm -f "$view" "$guarded"
  # After the loop: guarded before it, an untouched file no longer matches
  # its record and never refreshes. This reaches one edited here or not
  # captured, which the loop leaves alone.
  shell_env_loader .zshenv
  for f in $DOTFILES_DENY; do
    echo "  skip    $f (holds live credentials — never tracked)"
  done
}
