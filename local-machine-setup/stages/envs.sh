# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the envs stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Does the live .env still honour every assignment its template defines?
#
# This used to be `cmp -s`, byte equality, and it could never hold. The
# template deliberately omits NTFY_TOPIC — that value doubles as the ntfy.sh
# secret and this template is committed — while the live .env must carry it.
# So the check was red whether the machine was right or wrong, including for
# the entire period EMAIL_FROM pointed at the wrong Google account. A check
# that reads the same in both states cannot detect anything; that drift is
# precisely what it existed to catch.
#
# Keys the template does not mention are ignored: carrying a secret the
# template refuses to hold is the normal, intended state. Values ARE compared,
# because a template default silently replaced on the machine is the case worth
# a human look. Prints the offending key names, never their values.
env_template_diff() {
  _src=$1; _dst=$2; _bad=""
  while IFS= read -r _line || [ -n "$_line" ]; do
    case "$_line" in *=*) ;; *) continue ;; esac
    _k=${_line%%=*}
    _k=$(printf '%s' "$_k" | tr -d '[:space:]')
    case "$_k" in ''|\#*) continue ;; esac
    _want=${_line#*=}
    _have=$(sed -n "s/^[[:space:]]*$_k=//p" "$_dst" 2>/dev/null | head -1)
    if [ "$_have" != "$_want" ]; then _bad="$_bad $_k"; fi
  done < "$_src"
  [ -z "$_bad" ] && return 0
  printf '%s' "${_bad# }"
  return 1
}

# The live .env a repository folder's tool reads: the tool's config folder
# ($SYSTEM_TOOLS_CONFIG/<folder minus local->/.env), or the folder's own .env
# where an older checkout still keeps one and the config file does not exist.
live_env() {
  le="$SYSTEM_TOOLS_CONFIG/${1#local-}/.env"
  if [ ! -f "$le" ] && [ -f "$ROOT/$1/.env" ]; then
    le="$ROOT/$1/.env"
  fi
  echo "$le"
}

# Appends each key's template line to the live file, after one backup. Run
# under `if`, where set -e is off, so each step returns its own failure.
env_append() { # src, dst, key...
  ea_src=$1
  ea_dst=$2
  shift 2
  backup_file "$ea_dst" || return
  # One sed, no pipe: a pipe into head reported head's status, so a failed
  # read of the template counted as an append.
  for k in "$@"; do
    sed -n "/^[[:space:]]*$k=/{s/^[[:space:]]*//p;q;}" "$ea_src" >> "$ea_dst" || return
  done
}

# Tool .env files, seeded from the templates in envs/. Always 0600: they sit
# exactly where a secret would go, and the .env is what every tool here reads
# first.
stage_envs() {
  echo "== envs"
  for f in $ENVS; do
    src=$(env_src "$f")
    dst=$(live_env "$f")
    if [ -z "$src" ]; then
      # Which values refused the example, not just "no template" (sd:8609
      # review): a template is right there, and the operator cannot see why
      # it was passed over. doctor's envs listing names the folder too.
      se_keys=""
      [ ! -f "$ROOT/$f/.env.example" ] ||
        se_keys=$(env_placeholder_keys "$ROOT/$f/.env.example" | tr '\n' ' ')
      if [ -n "$se_keys" ]; then
        echo "  --      $f/.env no template for $PROFILE, and $f/.env.example is not one: placeholder value(s) for ${se_keys% }"
      else
        echo "  --      $f/.env no template for $PROFILE"
      fi
    elif [ ! -d "$ROOT/$f" ]; then
      echo "  --      $f/ not in this repo"
    elif [ ! -e "$dst" ]; then
      echo "  MISSING $dst"
      # install -m 600: the file holds credentials, so it is never readable
      # by others, not even between a copy and a chmod. Recorded only once
      # it is in place; a failed step leaves it MISSING for the next run.
      if run_ok mkdir -p "$(dirname "$dst")" && run_ok install -m 600 "$src" "$dst"; then
        record_hash "envs/$f" "$src"
      fi
    elif bad=$(env_template_diff "$src" "$dst"); then
      echo "  ok      $f/.env"
      record_hash "envs/$f" "$src"
    else
      # This one cannot be a copy. A live .env holds credentials the committed
      # template deliberately omits, so overwriting it destroys them — the
      # recorded hash is of the TEMPLATE, and "repo moved" means the template
      # changed since this machine last agreed with it. The only safe repair is
      # to add keys the live file lacks; a key it already has keeps its value,
      # whatever the template now says.
      if ! has_record "envs/$f"; then
        echo "  DIFFERS $f/.env — differs from template at:$(printf ' %s' "$bad") (nothing recorded says which moved)"
      elif matches_record "envs/$f" "$src"; then
        # Template unchanged since this machine agreed with it, so the live
        # file is what differs — a filled-in value, or an edit. Left alone.
        echo "  DIFFERS $f/.env — differs from template at:$(printf ' %s' "$bad")"
      else
        missing=""
        for k in $bad; do
          grep -q "^[[:space:]]*$k=" "$dst" || missing="$missing $k"
        done
        if [ -n "$missing" ]; then
          echo "  STALE   $f/.env — template added:$missing"
          if [ "$APPLY" -eq 1 ]; then
            # Recorded only when every key went in: the record is what tells
            # the next run the repo moved, so a failed append retries.
            # shellcheck disable=SC2086 # a space-separated key list
            if env_append "$src" "$dst" $missing; then
              echo "          appended from the template; fill in any placeholder"
              record_hash "envs/$f" "$src"
            else
              note_failure "append$missing to $dst" "$?"
            fi
          else
            printf '  [dry-run] append%s to %s\n' "$missing" "$dst"
          fi
        else
          echo "  STALE   $f/.env — template changed values this machine overrides:$(printf ' %s' "$bad")"
          echo "          left alone; a live value outranks a template default"
          record_hash "envs/$f" "$src"
        fi
      fi
    fi
  done
}
