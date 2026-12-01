#!/bin/sh
# hand-run.sh SUITE [ARGS...]: a tool's `test` run by hand, with
# SD_ACCEPTANCE_PACK unset (sd:11317). The suite reads the pinned pack,
# which `make test SUITE=<suite>` fetches into .ci/pack, so a bare run or
# -v hands off to it. make test runs the whole suite and takes no
# unittest options, so other arguments are refused, never dropped.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
suite="${1:?usage: hand-run.sh SUITE [ARGS...]}"; shift
case "$*" in
  ''|-v) exec make -C "$ROOT" test SUITE="$suite" ;;
esac
cat >&2 <<MSG
$suite test: unittest options need SD_ACCEPTANCE_PACK, a pack at the pin.
Run make test SUITE=$suite once, which fetches it into .ci/pack, then
repeat this run with SD_ACCEPTANCE_PACK=$ROOT/.ci/pack set.
MSG
exit 2
