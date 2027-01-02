#!/bin/sh
# Graphiti knowledge-graph MCP server + FalkorDB backend via docker compose.
# API keys come from <config>/graphiti-mcp/.env (see lib/config.sh and
# .env.example), or the environment. st_source_env resolves `@secret:`
# references (local-secrets), so compose reads values from this process's
# environment, never the file: as env_file it took a reference as text
# (sd:13530).
# Usage: graphiti-mcp.sh start|stop|update
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
# shellcheck source=../lib/config.sh
. "$DIR/../lib/config.sh"

# /dev/null as the env file keeps compose from interpolating a ./.env
# beside docker-compose.yml.
compose() {
  docker compose --env-file /dev/null "$@"
}

# Loads the .env for `start`; `stop` and `update` read none, so a secret
# store that is down never keeps the stack from stopping. Tracing stays off
# while values load and are checked: `sh -x` printed each assignment and
# the password the placeholder check compared (review of sd:13530). After a
# file loaded, st_source_env keeps it off; only an exported password lets
# the caller's trace come back (sd:13891).
need_env() {
  # A reference that does not resolve has already named itself and both
  # remedies; nothing starts on a half-read file.
  st_source_env graphiti-mcp || exit 1
  case $- in *x*) n_x=1 ;; *) n_x= ;; esac
  set +x
  n_rc=0
  check_password || n_rc=$?
  [ -z "$n_x" ] || set -x
  [ "$n_rc" = 0 ] || exit 1
}

check_password() {
  if [ -z "${FALKORDB_PASSWORD:-}" ]; then
    st_missing FALKORDB_PASSWORD graphiti-mcp .env
    return 1
  fi
  # The example's placeholder is a known password on a service that holds data.
  case "$FALKORDB_PASSWORD" in
    change-me*)
      echo "$(basename "$0"): FALKORDB_PASSWORD is still the change-me placeholder; set a password." >&2
      return 1 ;;
  esac
}

# Without a model of its own, gemini would get the image's OpenAI default.
need_providers() {
  [ -n "${LLM__MODEL:-}" ] || unset LLM__MODEL
  case "${GRAPHITI_LLM_PROVIDER:-gemini}" in
    gemini) export LLM__MODEL="${LLM__MODEL:-gemini-3.6-flash}" ;;
    openai) ;;
    *) echo "$(basename "$0"): GRAPHITI_LLM_PROVIDER must be gemini or openai" >&2; exit 1 ;;
  esac
  compose run --rm -T --entrypoint /app/mcp/.venv/bin/python graphiti-falkordb - < effective.py && return 0 || n_rc=$?
  # Only effective.py exits 4; any other code means that it gave no verdict.
  case "$n_rc" in
    4) n_why="the image does not load the configured providers" ;;
    *) n_why="docker compose run failed (exit $n_rc), so the providers are unchecked" ;;
  esac
  echo "$(basename "$0"): $n_why; started nothing" >&2
  exit 1
}

case "$1" in
  start)
    need_env
    need_providers
    compose up -d
    ;;
  stop)
    compose down
    ;;
  update)
    compose down
    docker images -aq --filter "reference=zepai/knowledge-graph-mcp" | sort -u | xargs docker rmi
    compose pull
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: graphiti-mcp.sh start|stop|update

  start        docker compose up -d (needs FALKORDB_PASSWORD, exported or
               in <config>/graphiti-mcp/.env, where <config> is
               $SYSTEM_TOOLS_CONFIG, default ~/.config/system; copy
               .env.example there; @secret: references resolve).
               First asks the image which LLM and embedding provider it
               loads, prints them, and stops on a mismatch or missing key
  stop         docker compose down
  update       compose down, delete the knowledge-graph-mcp images by image
               ID, compose pull (next start runs the fresh image)
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") start|stop|update" >&2
    exit 1
    ;;
esac
