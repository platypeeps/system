#!/bin/sh
# The name local-telemetry had before sd:12652. Callers that still run this
# path (installed cron jobs, profiles, notes) reach the same tool; remove
# this folder once none names it.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
case "${1:-}" in
  # Help names the tool and stops: a passed-through help carries the
  # convention-6 sentence, and the health-check sweep then ran the same
  # status twice and reported one fault twice (sd:12797).
  -h|--help|help)
    echo "genai-traces.sh: the old name of local-telemetry/telemetry.sh;"
    echo "it takes the same subcommands. Run local-telemetry/telemetry.sh help."
    exit 0 ;;
esac
exec sh "$DIR/../local-telemetry/telemetry.sh" "$@"
