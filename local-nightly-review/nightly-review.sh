#!/bin/sh
# The nightly review job (sd:3638): settle the queue's rulings, ask Sonnet for
# up to five suggestions from the past day, and file them as one review batch
# the operator approves or rejects in the dashboard.
# Usage: nightly-review.sh run|test|help
#
# Design: docs/work/archive/2026-10/2026-10-12-review-queue/design.md, "Nightly review job".
# The store is the pack's (`sd-db review file|export|apply`); this script
# opens no database. Each step is bounded (lib/bounded.sh), and a step that
# fails stops the run with its exit code: a failed run is unknown, never
# "no suggestions".
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
. "$ROOT/lib/bounded.sh"

PACK="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}"
QUEUE=nightly
# Read-only tools only: the model holds no write tool and no `sd` writer.
TOOLS='Read Grep Glob Bash(sd today:*) Bash(sd task show:*) Bash(sd gate status:*) Bash(df:*) Bash(du:*) Bash(ls:*)'
# `sd today` has one writer, snooze, so DENY names it.
# --restricted drops the operator's own Read deny rules, and the model's
# file tools reach the checkout, the job logs and every session log, so
# DENY names the secret files they must never read (sd:15853).
DENY="Write Edit NotebookEdit Bash(sd today*snooze*) \
Read(//**/.env) Read(//**/.env.*) Read(//**/secrets/**) Read(//**/*.key) Read(//**/*-key.pem) \
Read(//**/*.p12) Read(//**/*.pfx) Read(//**/id_rsa) Read(//**/id_ecdsa) Read(//**/id_ed25519) \
Read(//**/.netrc) Read(//**/.pypirc) Read(~/.ssh/**) Read(~/.config/gh/hosts.yml) Read(~/.aws/credentials)"

usage() {
  cat <<'USAGE'
nightly-review.sh — the nightly review job: suggestions to approve in the dashboard.

Usage: nightly-review.sh <command>

  run    Takes the bulk root's lock first; a run that finds it held exits 0.
         1. apply: `sd-db review apply nightly` files a task for each approval,
            expires suggestions unruled after 7 days, and closes settled batches;
            `sd-db review priorities` applies priority rulings, closes items
            unranked 30 days, and files one batch of P1-P4 questions.
         2. review: unless today's batch file exists, `claude -p` on Sonnet with
            read-only tools reads the past day and replies with suggestions; the
            reply becomes <bulk root>/system/nightly-review/<date>.json.
            It reads the transcripts, the cron job logs and each repository's
            lane/logs folder under the pack's lane root. Each try has 300 s; a
            try that hits the bound gets another, three in all.
         3. file: `sd-db review file` files that batch, at most 5 suggestions,
            dropping a subject rejected in the last 90 days.
         Exits 0 when the batch is filed, already filed, or empty; non-zero
         when any step fails, and then nothing is filed.
  test   Run this folder's tests (extra args go to unittest).
  help   This text.

The bulk root is `sd config get sd.bulk_storage_root`. SD_PACK_ROOT names the
pack (default ~/repos/platypeeps/sd-workflow); CLAUDE_BIN names the
claude binary (default: claude on PATH).
USAGE
}

# Every run, by hand or by cron, from any checkout, takes one lock beside the
# batch in the bulk root, so two runs never overlap, call the model twice or
# write one day's batch twice (sd:10418). The cron runner's own lock is per
# checkout, so a worktree's run would miss it. Held: skip, exit 0. A
# filesystem that cannot lock is an error, never "held".
take_lock() { # lock file
  exec 9>>"$1" || { echo "nightly-review: cannot open the lock file $1" >&2; return 1; }
  taken=0
  # shellcheck disable=SC2016 # perl source
  perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", 9) or exit 2; flock($fh, LOCK_EX|LOCK_NB) and exit 0; exit($!{EWOULDBLOCK} ? 1 : 3)' || taken=$?
  case "$taken" in
    0) return 0 ;;
    1) echo "nightly-review: another run holds $1; this one does nothing"; exit 0 ;;
    *) echo "nightly-review: could not take the lock on $1 (perl exit $taken)" >&2; return 1 ;;
  esac
}

run() {
  today=$(date +%F)
  bulk=$("$PACK/bin/sd" config get sd.bulk_storage_root) || {
    echo "nightly-review: sd.bulk_storage_root is not set; set it with: sd config set sd.bulk_storage_root <folder>" >&2
    return 1
  }
  # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
  case "$bulk" in "~"|"~/"*) bulk="$HOME${bulk#"~"}" ;; esac
  [ -d "$bulk" ] || {
    echo "nightly-review: the bulk storage root $bulk is not a folder; is its volume mounted?" >&2
    return 1
  }
  batch="$bulk/system/nightly-review/$today.json"
  mkdir -p "$(dirname "$batch")"
  take_lock "$(dirname "$batch")/.nightly-review.lock" || return 1

  st_step 120 "$PACK/bin/sd" db review apply "$QUEUE"
  # The pack's priority sweep (pack sd:6726): rulings, stale closes, questions.
  st_step 120 "$PACK/bin/sd" db review priorities

  # Once a day: a batch file in place means the model ran, so a rerun only
  # files it. A `.part` is a reply never renamed, and is asked for again.
  if [ -e "$batch" ]; then
    echo "nightly-review: $batch exists; the model does not run again today"
  else
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/nightly-review.XXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    lanes=$(st_step 60 python3 "$DIR/nightly_review.py" lane-root "$PACK/bin/sd")
    st_step 120 python3 "$DIR/nightly_review.py" rejected "$PACK/bin/sd" > "$tmp/rejected"
    {
      cat "$DIR/prompt.md"
      printf '\nDate: %s\nSystem checkout: %s\nBulk storage root: %s\nLane root: %s\n' "$today" "$ROOT" "$bulk" "$lanes"
      printf '\nSubjects rejected in the last 90 days:\n'
      if [ -s "$tmp/rejected" ]; then cat "$tmp/rejected"; else echo "(none)"; fi
    } > "$tmp/prompt"
    # --allowedTools only adds grants: --restricted drops the inherited settings files and code-running tools,
    # --strict-mcp-config the MCP servers, and --tools names all the model has (sd:3638 review).
    # The prompt goes in on stdin, a file at EOF, so st_step logs the flags and not the prompt.
    # A good run took 14-53 s; the three that hit the old 1200 s bound hung before any tool
    # call, and a rerun passed each time. So 300 s a try, and one more try after a hang (sd:7269).
    # 2026-11-23 hung twice in a row, so three tries: 15 m fits the 30 m job bound (sd:10387).
    # The logs the prompt names and no more (sd:15608): never a lane's worktrees, nor the bulk
    # root, where a grep -r outlived a try's bound and lost a finished reply (sd:10387).
    set -- "$HOME/.claude/projects"
    for logs in "$HOME/.local/state/system/cron-jobs/logs" "$lanes"/*/lane/logs; do
      [ -d "$logs" ] && set -- "$@" "$logs"
    done
    for try in 1 2 3; do
      rc=0
      (cd "$ROOT" && st_step 300 "${CLAUDE_BIN:-claude}" -p --model sonnet \
        --restricted --strict-mcp-config --tools 'Read,Grep,Glob,Bash' --add-dir "$@" \
        --allowedTools "$TOOLS" --disallowedTools "$DENY" < "$tmp/prompt" > "$tmp/reply") || rc=$?
      [ "$rc" -eq 124 ] && [ "$try" -lt 3 ] || break
      echo "nightly-review: the model hung; trying once more" >&2
    done
    [ "$rc" -eq 0 ] || return "$rc"
    # The raw reply stays beside the batch, so a refused one can be read the next morning (sd:5732).
    cp "$tmp/reply" "${batch%.json}.reply"
    source="system@$(git -C "$ROOT" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)"
    st_step 60 python3 "$DIR/nightly_review.py" batch "$tmp/reply" "$batch" "$today" "$source"
  fi

  count=$(python3 "$DIR/nightly_review.py" check "$batch" "$today")
  if [ "$count" -eq 0 ]; then
    echo "nightly-review: no suggestions today; nothing filed"
    return 0
  fi
  st_step 120 "$PACK/bin/sd" db review file "$batch"
}

case "${1:-}" in
  run) [ "$#" -eq 1 ] || { usage >&2; exit 1; }; run ;;
  test) shift; [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" nightly-review "$@"
        export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
        exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 1 ;;
esac
