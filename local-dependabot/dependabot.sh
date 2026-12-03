#!/bin/sh
# The Dependabot sweep's one entrypoint: the held-bump watcher's mechanical
# pass, and this folder's suite. The daily sweep itself stays prompt-driven
# (the sd routine row `dependabot-daily`, run by local-cron-jobs); nothing
# here merges.
# Usage: dependabot.sh holds [--dry-run] [--repo OWNER/NAME]...|allowed|test|help
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"

usage() {
    cat <<'USAGE'
dependabot.sh — the Dependabot sweep's held bumps, watched.

Usage: dependabot.sh <command>

  holds       The watcher's mechanical pass, as the routine's contract
              states it: enumerate the fleet through the daily sweep's two
              gates, find every `sd-hold:` record on a Dependabot pull
              request, evaluate its probes, and on a lift edit the record,
              comment, ask for the rebase, and log it. Prints one line per
              record (HELD, LIFTED, LIFTED-EARLIER, LIFTED (resumed),
              CARRIED, UNKNOWN, MALFORMED, IGNORED) and one per repository
              skipped, naming the gate. Exits 0 unless it cannot run at all.
                --dry-run          read and report; write nothing
                --repo OWNER/NAME  watch this repository instead of the
                                   fleet (repeatable)
  allowed     The repositories outside platypeeps the sweep may take, one
              owner/name per line: the repo rows with `dependabot` set in
              the workflow database (Management, or `sd-db repo dependabot
              PATH yes`). Exits 1 naming the reason when the list cannot be
              read; the sweep then takes none of them.
  test        Run this folder's tests.
  help        This text.

The daily sweep is not here: it is prompt-driven, and its contract is
`sd store get sys.routine dependabot-daily --field body`. `holds` is the part of the watcher a test can pin; writing a hold
in the first place is still the agent's judgement.
USAGE
}

# An interpreter loop: under launchd `python3` is Xcode's 3.9, and `holds.py` is written
# against 3.11 (`str | None` in signatures, `datetime` and dataclass idioms
# the older runtime rejects at import). Pin the provisioned interpreter the
# pack ships, fall back to PATH for CI and machines without the pack, and
# check the version here so a too-old Python is one sentence and not a
# traceback three imports deep. An explicitly set PYTHON is honoured, but
# still checked. Only the commands that run Python pick one: help and usage
# answer on a machine with no 3.11 at all.
python_is_new_enough() {
    command -v "$1" >/dev/null 2>&1 || return 1
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null
}

pick_python() {
    if [ -n "${PYTHON:-}" ]; then
        python_is_new_enough "$PYTHON" || {
            echo "dependabot: $PYTHON is too old; holds.py needs Python 3.11 or newer" >&2
            exit 1
        }
    else
        for candidate in \
            "${SD_HOLDS_PYTHON:-}" \
            "$HOME/repos/platypeeps/sd-workflow/.venv/bin/python" \
            /opt/homebrew/bin/python3 \
            python3
        do
            [ -n "$candidate" ] || continue
            if python_is_new_enough "$candidate"; then
                PYTHON="$candidate"
                break
            fi
        done
        [ -n "${PYTHON:-}" ] || {
            echo "dependabot: no Python 3.11 or newer found; holds.py needs one" >&2
            exit 1
        }
    fi
}

case "${1:-}" in
    holds)
        shift
        pick_python
        exec "$PYTHON" "$DIR/holds.py" "$@"
        ;;
    allowed)
        pick_python
        exec "$PYTHON" "$DIR/holds.py" allowed
        ;;
    test)
        shift
        [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" dependabot "$@"
        export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
        pick_python
        exec "$PYTHON" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
        ;;
    -h|--help|help)
        usage
        exit 0
        ;;
    *)
        usage >&2
        exit 1
        ;;
esac
