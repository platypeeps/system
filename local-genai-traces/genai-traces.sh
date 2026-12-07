#!/bin/sh
# The name local-telemetry had before sd:12652. Callers that still run this
# path (installed cron jobs, profiles, notes) reach the same tool; remove
# this folder once none names it.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
exec sh "$DIR/../local-telemetry/telemetry.sh" "$@"
