#!/bin/sh
# hand-run.sh SUITE [ARGS...]: a tool's `test` run by hand, with
# SD_ACCEPTANCE_PACK unset (sd:11317). The suite reads the pinned pack,
# which `make test SUITE=<suite>` fetches into .ci/pack, so a bare run or
# -v hands off to it. make test runs the whole suite and takes no
# unittest options, so other arguments are refused, never dropped. The
# refusal names no variable to set: a hand-set pack is not the gate's run.
#
# A *_TEST_SCRIPT override aims the suite at old code, to see a
# regression test fail there first. make test runs under `env -i` and
# would drop it, so the suite would test the current script. With one
# set, `make pack` fetches the pin and the tool's own `test` verb runs
# unittest against it, the override and every argument kept.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
suite="${1:?usage: hand-run.sh SUITE [ARGS...]}"; shift
if env | grep -qE '^[A-Za-z0-9_]+_TEST_SCRIPT=.'; then
  entry="$ROOT/local-$suite/$suite.sh"
  [ -f "$entry" ] || { echo "hand-run.sh: no entrypoint $entry for suite $suite" >&2; exit 2; }
  make -C "$ROOT" pack >&2
  SD_ACCEPTANCE_PACK="$ROOT/.ci/pack" exec sh "$entry" test "$@"
fi
case "$*" in
  ''|-v) exec make -C "$ROOT" test SUITE="$suite" ;;
esac
cat >&2 <<MSG
$suite test: make test SUITE=$suite runs the whole suite against the
pinned pack and takes no unittest options. Run it without them.
MSG
exit 2
