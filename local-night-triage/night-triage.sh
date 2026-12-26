#!/bin/sh
# The night triage job (sd:8143): after the day's scheduled jobs, one
# unattended Sonnet run answers "any system, workflow or operational issues on
# this machine?", repairs what it may, files code bugs, and the alerts get
# updated. Usage: night-triage.sh run|test|help
#
# Design: docs/work/archive/2026-11/2026-11-08-night-triage/design.md.
# The model holds no
# alert writer: night_triage.py claims this machine's alerts before it runs
# and settles them from its reply. Each step is bounded (lib/bounded.sh); a
# failed step gives every claim back and exits non-zero, so cron's failure
# channel reports it and the alerts stay as they were.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
. "$ROOT/lib/bounded.sh"

PACK="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}"
SD="$PACK/bin/sd"
CRON="$ROOT/local-cron-jobs/cron-jobs.sh"
# Repair and file (operator ruling, sd:8143): read, rerun a job, restart a
# service, clear a stale cron log or lock, file an item. No merge, push,
# sudo, scheduled-job or permission edit, mail, Slack or credential tool, and
# no alert writer: the claim note, the settle note and `sd reports
# acknowledge` are this script's. tests/test_night_triage.py pins the list.
# ponytail: `rm -f` is held to the cron logs folder by the rule `logs/*`
# (`logs/:*` matched no file) and two denies it now rests on: `..` and a
# second operand after a space. One after a tab passes. The firm bound,
# a wrapper that proves a file stale, is system sd:15876.
# What it reads (sd:15853): --restricted keeps Read, Grep and Glob inside
# the working folders, the checkout and the state folder --add-dir names,
# and drops the operator's own Read deny rules, so DENY carries the secret
# files. It holds no `tail` or `cat`: either reads any file on the machine.
# `ps` and `pgrep` stay for the stale-file proof. The denies on them are
# best effort: a clustered flag (`-xfl`) passes, so the prompt says which
# forms to use. A firm bound is its own item.
TOOLS="Read Grep Glob Bash(sd today:*) Bash(sd task show:*) Bash(sd note list:*) \
Bash(sd reports list:*) Bash(sd gate status:*) Bash(sd task add:*) \
Bash($CRON status:*) Bash($CRON list:*) Bash($CRON logs:*) Bash($CRON run:*) \
Bash($ROOT/local-health-check/health-check.sh check:*) \
Bash(launchctl print:*) Bash(launchctl list:*) Bash(launchctl kickstart:*) \
Bash(rm -f $HOME/.local/state/system/cron-jobs/logs/*) \
Bash(df:*) Bash(du:*) Bash(ls:*) Bash(ps:*) Bash(pgrep:*) Bash(git status:*) Bash(git log:*)"
DENY="Write Edit NotebookEdit Bash(sudo:*) Bash(git push:*) Bash(gh:*) Bash(sd-ship:*) Bash(crontab:*) \
Bash(rm*..*) Bash(rm -f * *) Bash(sd today*snooze*) Bash(git*--output*) \
Bash(ps e*) Bash(ps* -E*) Bash(pgrep* -l*) Bash(pgrep* -fl*) Bash(pgrep* -a*) \
Read(//**/.env) Read(//**/.env.*) Read(//**/*.env) Read(//**/.envrc) Read(//**/secrets/**) Read(//**/*.key) Read(//**/*-key.pem) \
Read(//**/*.p12) Read(//**/*.pfx) Read(//**/id_rsa) Read(//**/id_ecdsa) Read(//**/id_ed25519) \
Read(//**/.netrc) Read(//**/.pypirc) Read(~/.ssh/**) Read(~/.config/gh/hosts.yml) Read(~/.aws/credentials)"

usage() {
  cat <<'USAGE'
night-triage.sh — the night triage job: this machine's issues, repaired or filed.

Usage: night-triage.sh <command>

  run    1. release: a note releases any claim an earlier run left
            (state/claims).
         2. claim: `sd reports list`; each planning alert whose report names
            this machine (lower-cased `hostname -s`) is claimed with a note
            (a report takes no `sd task status`); one another session
            claimed, or a parked one, is skipped; a park this job made
            wakes the day after its wait date, or when the job fails again.
         3. triage: `claude -p` on Sonnet reads the alerts, `sd today`'s
            Operations, this machine, and local status; it may rerun a failed
            job, restart a service, clear a stale cron file and file bugs with
            `sd task add`; it replies with one answer per alert. 1680 s bound.
         4. settle: each alert gets one note, which releases the claim; a
            fix with evidence for every open followup is then acknowledged
            with `sd reports acknowledge N` and the resolve flag. Both writes
            carry --if-revision, so another writer's change is judged again.
         A read that finds the hub unreachable waits 30, 60, then 90 s
         and asks again before the run fails; a write is not asked again.
         Exits 0 when every alert is settled, non-zero when any step fails;
         a failure before step 4 leaves every alert as it was.
  test   Run this folder's tests (extra args go to unittest).
  help   This text.

SD_PACK_ROOT names the pack (default ~/repos/platypeeps/sd-workflow);
CLAUDE_BIN names the claude binary (default: claude on PATH).
USAGE
}

run() {
  host=$(hostname -s | tr '[:upper:]' '[:lower:]')
  state="$DIR/state"
  mkdir -p "$state"
  claims="$state/claims"
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/night-triage.XXXXXX")
  trap 'rm -rf "$tmp"' EXIT

  # 300 s and 480 s: a read waits up to 180 s for an unreachable hub
  # (night_triage.HUB_WAITS, sd:15466).
  st_step 300 python3 "$DIR/night_triage.py" release "$SD" "$host" "$claims"
  # Any failure from here gives back what this run claimed.
  rc=0
  count=$(st_step 480 python3 "$DIR/night_triage.py" claim "$SD" "$host" "$claims" "$tmp/alerts.json") || rc=$?
  [ "$rc" -eq 0 ] || { python3 "$DIR/night_triage.py" release "$SD" "$host" "$claims" || :; return "$rc"; }

  role=satellite
  fence=$(st_step 60 "$PACK/bin/sd" db fence 2>/dev/null) || fence=""
  case "$fence" in *"fence: holder:"*) role=hub ;; esac
  # A failed `sd today` fails the run: an empty Operations section would
  # hide the job's main input behind exit 0 (sd:8143 review).
  st_step 120 "$SD" today > "$tmp/today" || rc=$?
  [ "$rc" -eq 0 ] || { python3 "$DIR/night_triage.py" release "$SD" "$host" "$claims" || :; return "$rc"; }
  {
    cat "$DIR/prompt.md"
    printf '\nMachine: %s (%s)\nSystem checkout: %s\nPack checkout: %s\n' "$host" "$role" "$ROOT" "$PACK"
    printf '\nAlerts you answer for (%s), JSON:\n' "$count"
    cat "$tmp/alerts.json"
    printf '\n\nsd today, Operations, this machine:\n'
    sed -n '/^Operations, this machine/,/^$/p' "$tmp/today"
  } > "$tmp/prompt"

  # As in nightly-review: --restricted drops inherited settings and code
  # tools, --strict-mcp-config every MCP server (no mail, Slack or Drive),
  # --tools names all the model has. The prompt goes in on stdin.
  # --add-dir: the state folder holds the job logs and records, outside
  # the checkout; without it no file tool reads them.
  state_root="$HOME/.local/state/system"
  [ -d "$state_root" ] || state_root=""
  (cd "$ROOT" && st_step 1680 "${CLAUDE_BIN:-claude}" -p --model sonnet \
    --restricted --strict-mcp-config --tools 'Read,Grep,Glob,Bash' \
    ${state_root:+--add-dir "$state_root"} \
    --allowedTools "$TOOLS" --disallowedTools "$DENY" < "$tmp/prompt" > "$tmp/reply") || rc=$?
  [ "$rc" -eq 0 ] || { python3 "$DIR/night_triage.py" release "$SD" "$host" "$claims" || :; return "$rc"; }
  cp "$tmp/reply" "$state/$(date +%F).reply"

  st_step 300 python3 "$DIR/night_triage.py" apply "$SD" "$host" "$claims" "$tmp/alerts.json" "$tmp/reply" || rc=$?
  [ "$rc" -eq 0 ] || { python3 "$DIR/night_triage.py" release "$SD" "$host" "$claims" || :; return "$rc"; }
}

case "${1:-}" in
  run) [ "$#" -eq 1 ] || { usage >&2; exit 1; }; run ;;
  test) shift; [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" night-triage "$@"
        export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
        exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 1 ;;
esac
