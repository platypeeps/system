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

need_env() {
  # A reference that does not resolve has already named itself and both
  # remedies; nothing starts on a half-read file.
  st_source_env graphiti-mcp || exit 1
  if [ -z "${FALKORDB_PASSWORD:-}" ]; then
    st_missing FALKORDB_PASSWORD graphiti-mcp .env
    exit 1
  fi
  # The example's placeholder is a known password on a service that holds data.
  case "$FALKORDB_PASSWORD" in
    change-me*)
      echo "$(basename "$0"): FALKORDB_PASSWORD is still the change-me placeholder; set a password." >&2
      exit 1 ;;
  esac
}

case "$1" in
  start)
    need_env
    compose up -d
    ;;
  stop)
    need_env
    compose down
    ;;
  update)
    need_env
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
               .env.example there; @secret: references resolve)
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
