#!/bin/sh
# Kev: a small open-weights System One model, served on this Mac by Kev's own
# server (MLX on Apple Silicon). The checkout lives in ~/.local/share/system/kev
# and the agent's logs in ~/.local/state/system/kev, out of this repository
# (sd:13544); this folder holds the wrapper and the LaunchAgent template.
# The server binds 127.0.0.1:8009.
# Usage: kev.sh install|serve|agent-install|agent-uninstall|status|test|help
#
# status exits 0 healthy, 3 not installed or not running, 1 up and broken.
# local-health-check reads these codes.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"

# <config>/kev/.env provides defaults only: a value already in the environment
# wins, an empty one too (st_source_env's one rule): KEV_API_KEY= switches auth
# off and HF_HOME= clears a cache path the file names. Read it before anything
# below uses a value it may set.
st_source_env kev

KEV_MODEL="${KEV_MODEL:-jaredpalmer/kev-4b@v1.0}"
KEV_PORT="${KEV_PORT:-8009}"
LOGS="$HOME/.local/state/system/kev"
# An unset KEV_DIR is the default one. A checkout still beside this script
# moves there once, by rename, and leaves a link: the venv's editable
# install and a loaded plist name the old path. kev/ is an ignored clone,
# so the link is no tracked path. Files in logs/ move one by one, and
# logs/ stays a real folder with its tracked .gitkeep, so an older pin
# checks out over it (sd:13544 review). A refused move exits 1. Logs in
# both places are parked, not refused (--aside): after this repository
# moved back, older code fills logs/ again. Nothing moves, and the
# folders beside this script are the ones, without the helper (an older
# checkout, moved back under this run) or with a checkout outside HOME:
# this HOME does not own it, as for a test runner's temporary one.
if [ -z "${KEV_DIR+set}" ]; then
  KEV_DIR="$HOME/.local/share/system/kev"
  case "$DIR/" in
    "${HOME%/}"/?*) [ -n "${HOME%/}" ] || KEV_DIR="" ;;
    *) KEV_DIR="" ;;
  esac
  [ -f "$DIR/../lib/runtime_move.py" ] || KEV_DIR=""
  if [ -z "$KEV_DIR" ]; then
    KEV_DIR="$DIR/kev" LOGS="$DIR/logs"
  else
    # By name, not split from one string: a path may hold a space.
    for name in kev logs; do
      old="$DIR/$name" how=--link new="$KEV_DIR"
      [ "$name" = kev ] || how=--aside new="$LOGS"
      held=""
      for e in "$old"/* "$old"/.[!.]* "$old"/..?*; do
        { [ -e "$e" ] || [ -L "$e" ]; } && [ "${e##*/}" != .gitkeep ] && held=1
      done
      # A move cut between its rename and its link: the helper makes the
      # link again, for a venv whose scripts name the old path (sd:14220).
      # A fresh install's, or another checkout's, name their own.
      if [ "$name" = kev ] && [ ! -e "$old" ] && [ ! -L "$old" ] &&
          grep -qsF -- "#!$old/.venv/" "$new"/.venv/bin/*; then
        held=1
      else
        [ -d "$old" ] && [ ! -L "$old" ] && [ -n "$held" ] || continue
      fi
      # An agent whose installed plist names logs/ keeps writing there:
      # a moved or parked file takes its open output, and its next start
      # fills logs/ again (sd:14001). Its logs move once agent-install
      # names the new folder.
      if [ "$name" = logs ] && grep -qF "<string>$old/" \
          "$HOME/Library/LaunchAgents/$(st_label_prefix).kev.plist" 2>/dev/null; then
        echo "kev: the installed agent writes to $old; run kev.sh agent-install to move its logs" >&2
        continue
      fi
      python3 -I "$DIR/../lib/runtime_move.py" "$how" "$old" "$new" || {
        echo "kev: could not move $old to $new; settle it by hand" >&2
        exit 1
      }
    done
  fi
fi
KEV_REPO_URL="${KEV_REPO_URL:-https://github.com/jaredpalmer/kev.git}"
case "${KEV_API_KEY:-}" in
  change-me|changeme) KEV_API_KEY="" ;;
esac

# On a machine with the /Volumes/models disk, weights live there and not on
# the boot volume: the rule local-llama-cpp follows. A value already set wins,
# even an empty one, which leaves Hugging Face its own default.
if [ -z "${HF_HOME+set}" ] && [ -d /Volumes/models/huggingface ]; then
  HF_HOME=/Volumes/models/huggingface
fi
if [ -n "${HF_HOME:-}" ]; then export HF_HOME; else unset HF_HOME; fi

LABEL_PREFIX="$(st_label_prefix)"
LABEL="$LABEL_PREFIX.kev"
SRC_PLIST="$DIR/kev.plist.template"
AGENT_DIR="$HOME/Library/LaunchAgents"
DST_PLIST="$AGENT_DIR/$LABEL.plist"
DOMAIN="gui/$(id -u)"
SERVICE="$DOMAIN/$LABEL"
URL="http://127.0.0.1:$KEV_PORT"

is_loaded() { launchctl print "$SERVICE" >/dev/null 2>&1; }

wait_until_unloaded() {
  i=0
  while [ "$i" -lt 50 ]; do
    is_loaded || return 0
    sleep 0.2
    i=$((i + 1))
  done
  return 1
}

usage() {
  echo "usage: kev.sh install|serve|agent-install|agent-uninstall|status|test|help" >&2
}

require_checkout() {
  [ -f "$KEV_DIR/pyproject.toml" ] || {
    echo "kev: no checkout at $KEV_DIR; run kev.sh install" >&2
    exit 3
  }
}

cmd_install() {
  command -v uv >/dev/null 2>&1 || { echo "kev: uv is not on PATH" >&2; exit 1; }
  if [ -d "$KEV_DIR/.git" ]; then
    git -C "$KEV_DIR" pull --ff-only
  else
    mkdir -p "$(dirname "$KEV_DIR")"
    git clone "$KEV_REPO_URL" "$KEV_DIR"
  fi
  # Kev pins Python 3.13 in its .python-version: torch has no 3.14 wheels.
  (cd "$KEV_DIR" && uv sync --extra serve)
  echo "kev: installed at $KEV_DIR; the first serve downloads $KEV_MODEL"
}

cmd_serve() {
  require_checkout
  cd "$KEV_DIR"
  if [ -n "${KEV_API_KEY:-}" ]; then export KEV_API_KEY; else unset KEV_API_KEY; fi
  # The venv's python, not `uv run`: a uv process lives as long as its
  # child, and uv-prune would have to boot kev out, so kev reloaded its
  # model at every prune (sd:9556). `install` keeps the venv in sync.
  [ -x .venv/bin/python ] || {
    echo "kev: no venv in $KEV_DIR; run kev.sh install" >&2
    exit 3
  }
  exec .venv/bin/python -m kev.serve --run "$KEV_MODEL" \
    --host 127.0.0.1 --port "$KEV_PORT"
}

cmd_agent_install() {
  require_checkout
  mkdir -p "$AGENT_DIR" "$LOGS"
  # launchd passes the agent only the environment the plist names, so the
  # config root this install read goes in it, or `serve` would read another.
  sed -e "s|@LABEL@|$LABEL|g" -e "s|@DIR@|$DIR|g" -e "s|@HOME@|$HOME|g" \
    -e "s|@CONFIG@|$SYSTEM_TOOLS_CONFIG|g" -e "s|@LOGS@|$LOGS|g" \
    "$SRC_PLIST" > "$DST_PLIST"
  if is_loaded; then
    launchctl bootout "$SERVICE" 2>/dev/null || true
    wait_until_unloaded || { echo "kev: $LABEL is still loaded after bootout" >&2; exit 1; }
  fi
  attempt=1
  while :; do
    if launchctl bootstrap "$DOMAIN" "$DST_PLIST" 2>/dev/null; then break; fi
    if [ "$attempt" -ge 5 ]; then
      echo "kev: bootstrap failed for $DST_PLIST" >&2
      launchctl bootstrap "$DOMAIN" "$DST_PLIST"
      exit 1
    fi
    attempt=$((attempt + 1))
    sleep 0.5
  done
  launchctl enable "$SERVICE"
  launchctl kickstart "$SERVICE" >/dev/null
  echo "kev: started $LABEL ($URL, $KEV_MODEL)"
  echo "  plist: $DST_PLIST"
  echo "  log:   $LOGS/kev.err.log"
}

cmd_agent_uninstall() {
  if is_loaded; then
    launchctl bootout "$SERVICE" || true
    wait_until_unloaded || { echo "kev: $LABEL is still loaded" >&2; exit 1; }
  fi
  rm -f "$DST_PLIST"
  echo "kev: removed $LABEL"
}

cmd_status() {
  if [ ! -f "$KEV_DIR/pyproject.toml" ]; then
    echo "kev: not installed (no checkout at $KEV_DIR)"
    exit 3
  fi
  if [ -n "${KEV_API_KEY:-}" ]; then
    # The key goes to curl on stdin as a config line, never on its argument
    # list, which any process can read (sd:13896); printf is a builtin. In
    # a quoted config value, \ and " are escaped.
    # A newline would end the line and start another curl option.
    case "$KEV_API_KEY" in *"
"*) echo "kev: KEV_API_KEY holds a newline; no request sent"; exit 1 ;; esac
    key=$(printf '%s' "$KEV_API_KEY" | sed 's/[\\"]/\\&/g')
    body=$(printf 'header = "Authorization: Bearer %s"\n' "$key" |
      curl -s --max-time 5 -K - -w '\n%{http_code}' "$URL/v1/models" 2>/dev/null) || code=$?
    unset key
  else
    body=$(curl -s --max-time 5 -w '\n%{http_code}' "$URL/v1/models" 2>/dev/null) || code=$?
  fi
  case "${code:-0}" in
    0) ;;
    7)
      # Connection refused: nothing listens, which is nothing to check.
      echo "kev: not running on $URL"
      exit 3
      ;;
    28)
      # Something accepted the connection and never answered: a hung server
      # is a broken one, and local-health-check must hear about it.
      echo "kev: $URL did not answer within 5 seconds"
      exit 1
      ;;
    *)
      echo "kev: $URL failed (curl exit $code)"
      exit 1
      ;;
  esac
  status=$(printf '%s\n' "$body" | tail -n 1)
  if [ "$status" != 200 ]; then
    echo "kev: $URL answered HTTP $status"
    exit 1
  fi
  if said=$(printf '%s\n' "$body" | sed '$d' | python3 -I "$DIR/served.py" "$KEV_MODEL"); then
    echo "kev: ok  $URL  model=$KEV_MODEL"
    exit 0
  fi
  # printf: sh's echo turns an escaped newline in a run's name into one.
  printf 'kev: %s %s\n' "$URL" "${said:-gave a reply that could not be checked}"
  exit 1
}

case "${1:-}" in
  install)          cmd_install ;;
  serve)            cmd_serve ;;
  agent-install)    cmd_agent_install ;;
  agent-uninstall)  cmd_agent_uninstall ;;
  status)           cmd_status ;;
  test)
    shift
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<HELPEOF
usage: kev.sh install|serve|agent-install|agent-uninstall|status|test|help

Kev is a small open-weights model with TypeSafe's System One API. This runs
Kev's own server on 127.0.0.1:$KEV_PORT, from the git-ignored checkout in $KEV_DIR.

  install          clone or fast-forward $KEV_DIR, then uv sync --extra serve
  serve            run the server in the foreground (what the agent runs);
                   the first run downloads $KEV_MODEL
  agent-install    install and start the LaunchAgent $LABEL
                   (RunAtLoad and KeepAlive: it starts at login)
  agent-uninstall  stop and remove the LaunchAgent
  status           GET /v1/models: exit 0 serving KEV_MODEL, 3 not installed
                   or not running, 1 up and broken or serving another model.
                   local-health-check reads these codes
  test             run the unittest suite in tests/

Defaults come from \$SYSTEM_TOOLS_CONFIG/kev/.env (copy .env.example there);
an exported value wins: KEV_MODEL, KEV_PORT, KEV_DIR, KEV_REPO_URL,
KEV_API_KEY (optional bearer token), HF_HOME, SYSTEM_TOOLS_LABEL_PREFIX.
HELPEOF
    exit 0
    ;;
  "")
    usage
    exit 1
    ;;
  *)
    usage
    exit 1
    ;;
esac
