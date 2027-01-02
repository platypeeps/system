#!/bin/sh
# Nightly computer health review: crash and panic reports, launchd job
# exits, disk SMART, memory pressure and swap, unified-log fault spikes,
# new launch daemons/agents vs a baseline, network sanity, the `status`
# verb of every sibling tool that declares convention 6, and run state left
# in the checkout. Findings with suggested fixes go to the run's report,
# which Reports and Today show.
# Usage: health-check.sh run|check|test
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=../lib/config.sh
. "$DIR/../lib/config.sh"
# shellcheck source=../lib/bounded.sh
. "$DIR/../lib/bounded.sh"

STATE="${HEALTH_CHECK_STATE:-$HOME/.config/health-check}"
# Where the status sweep looks for sibling tools. A seam for a fixture tree,
# not a per-machine setting: on every real machine it is this checkout.
TOOLS_ROOT="${HEALTH_CHECK_TOOLS_ROOT:-$DIR/..}"
# The machine-wide crash report folder. A seam for tests, not a per-machine
# setting: a fixture run must not read the host's real crash reports.
SYSTEM_REPORTS="${HEALTH_CHECK_SYSTEM_REPORTS:-/Library/Logs/DiagnosticReports}"
# The launchd label prefix this repository's jobs and agents carry; cron jobs
# are "$LABEL_PREFIX.cron.<job>".
LABEL_PREFIX="$(st_label_prefix)"

case "${1:-}" in
  run)   REPORT=1 ;;
  check) REPORT=0 ;;
  test)
    shift
    [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" health-check "$@"
    export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: health-check.sh run|check|test

  run    run all checks and print findings + suggested fixes (what the
         health-check-nightly cron job runs). With findings it prints an
         SD_REPORT_ATTENTION line, so the run's report reaches Reports and
         Today; nothing is mailed.
  check  print the same report without that line and without the log-fault
         count, which reads 24 h of log and takes minutes. It stores nothing.
  test   run the status sweep's unittest suite (tests/) against a fixture
         tree of scratch tools; extra arguments go to unittest (-v).

checks:
  - app crash reports (.ips) from the last day, one count per process, no
    JetsamEvent and no abort a timeout sent; a process that crashed on one
    night only is a note, on two nights within a week a finding; kernel
    panics from the last week (~/Library and /Library DiagnosticReports)
  - launchd: every loaded $SYSTEM_TOOLS_LABEL_PREFIX.* (default
    local.system-tools.*) job/agent whose last exit was nonzero
  - disk0 SMART status, NVMe wear/media errors via smartctl if installed
  - memory pressure level, and swap over 8192 MB while under 50% of memory
    is free or pages come back from swap
  - unified-log fault volume: a note when it more than doubles against
    the median of the last 5 nights (the raw count is noise on macOS);
    `run` only, bounded at 10 minutes
  - new files in /Library/LaunchDaemons, /Library/LaunchAgents and
    ~/Library/LaunchAgents since the stored baseline (catches software
    that installed persistence behind your back)
  - default gateway ping and DNS resolution
  - status sweep: the `status` verb of every sibling tool that declares
    convention 6 — its `help` output contains the phrase `local-health-check`
    (as in "local-health-check reads these codes"). Exit 0 and 3 are silent,
    but a 0 whose first line starts "<tool>: NOTE: " goes to the notes;
    1 is a finding carrying the tool's own first output line, and any other
    code or no answer inside 30s is a finding naming the code or the bound.
    No tool is named here: the sweep asks each folder's entrypoint, so a
    tool joins by adding the sentence to its help. The report's notes carry
    `status sweep: N tool(s) declared, M checked`.
  - git-ignored files in the tool folders of this checkout: run state and
    logs belong under HOME (convention 4), and `checkout_state.py` lists
    the exceptions

state (fault counts, launchd baseline) lives in ~/.config/health-check;
only `run` writes it. The first one seeds it and reports "baseline seeded"
instead of findings.

environment:
  HEALTH_CHECK_STATE        state dir (default ~/.config/health-check)
  HEALTH_CHECK_TOOLS_ROOT   folder whose subfolders the status sweep and
                            the ignored-file check read (default: this
                            checkout)
  SYSTEM_TOOLS_LABEL_PREFIX launchd label prefix of this repository's jobs
                            (default local.system-tools)
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") run|check|test" >&2
    exit 1
    ;;
esac

# The status sweep's bound is overridable for one reader: tests/test_sweep.py,
# whose hang fixture would otherwise cost every CI run 30 seconds of sleep. It
# is not in the help text on purpose — a tool that needs longer than 30
# seconds to say whether it is healthy has a different problem, and the fix is
# in that tool, not in a machine's environment. So the override may shorten
# the bound and never lengthen it: whole seconds from 1 to 30. Anything else
# is refused here, before minutes of machine stages, and not handed to
# `bounded` (sd:1414). There, `0` or `abc` arms no timer and leaves a hang
# unbounded, and `5m` reads as 5 seconds. HELP_BOUND
# and the cron-jobs bound are constants and need no check.
STATUS_BOUND=${HEALTH_CHECK_STATUS_BOUND:-30}
case "$STATUS_BOUND" in
  [1-9]|[12][0-9]|30) ;;
  *)
    echo "$(basename "$0"): HEALTH_CHECK_STATUS_BOUND must be whole seconds from 1 to 30, got '$STATUS_BOUND'" >&2
    exit 1
    ;;
esac

mkdir -p "$STATE"
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT INT TERM
FINDINGS="$TMPD/findings"
INFO="$TMPD/info"
KEYS="$TMPD/keys"
: > "$FINDINGS"; : > "$INFO"; : > "$KEYS"

# finding HEADLINE FIX [KEY]
#
# KEY is the headline without a measure that moves while the finding stays
# the same (a load average, a crash count), so its attention line does not
# move with it (sd:4182). A counter that only grows as things get worse (media
# errors) stays in it: its growth is a new finding (sd:4664). One line per item where a finding lists several (a
# crashing app, a panic report), so one item gone leaves a subset (sd:4664).
# Omitted, it is the headline.
finding() {
  printf -- '- %s\n  fix: %s\n' "$1" "$2" >> "$FINDINGS"
  printf '%s\n' "${3:-$1}" >> "$KEYS"
}
info()    { printf -- '- %s\n' "$1" >> "$INFO"; }

# bounded SECS cmd... — run cmd under lib/bounded.sh's st_bounded (sd:13513):
# a process group of its own, TERM to the whole group at the bound, KILL
# after its grace. It returns 124 on expiry, the command's own code
# otherwise. A command can exit 124 on its own, so the code does not say
# which happened: BOUNDED_EXPIRED does, 1 when the bound expired and 0
# otherwise, and callers test that (sd:1224). A shell around the command
# writes its code to a mark file; no mark means the command never ended on
# its own. A 125 with no mark is a denied process group: nothing ran, and
# one finding says so. Callers redirect stdout/stderr to files, never a pipe.
bounded() {
  _secs=$1; shift
  _mark="$TMPD/bounded.done"
  rm -f "$_mark"
  BOUNDED_EXPIRED=0
  _rc=0
  # shellcheck disable=SC2016 # expanded by the inner sh
  st_bounded "$_secs" sh -c '"$@"; r=$?; echo "$r" > "$0"; exit "$r"' \
    "$_mark" "$@" || _rc=$?
  if [ -s "$_mark" ]; then
    _rc=$(cat "$_mark"); rm -f "$_mark"; return "$_rc"
  fi
  case "$_rc" in
    124) BOUNDED_EXPIRED=1 ;;
    125) [ -n "${BOUNDED_DENIED:-}" ] || finding \
           "health check: a probe was not run, its process group was denied" \
           "run health-check.sh where setpgid is allowed (launchd, a terminal), not in a sandbox"
         BOUNDED_DENIED=1 ;;
  esac
  return "$_rc"
}

# --- crash and panic reports -------------------------------------------

# A report's age is its capture time, which the file name carries
# (<App>-YYYY-MM-DD-HHMMSS.ips, local time): a copy, a sync or an indexer
# touches the file and moves its mtime, so mtime would call an old report new
# (sd:4828). Only a name with no parseable date, or a cutoff `date` cannot
# compute, falls back to -mtime. A date-only name counts to the end of its day.
stamp_cut() { # <BSD date -v offset> <GNU date -d offset>: the cutoff as 14 digits, or nothing
  { date -v-"$1" +%Y%m%d%H%M%S 2>/dev/null || date -d "$2 ago" +%Y%m%d%H%M%S 2>/dev/null; } | grep -E '^[0-9]{14}$' || :
}
CUT_DAY=$(stamp_cut 1d "1 day")
CUT_WEEK=$(stamp_cut 7d "7 days")
recent_report() { # <file> <cutoff or empty> <mtime days>
  _s=$(basename "$1" | sed -En 's/.*([0-9]{4})-([0-9]{2})-([0-9]{2})(-([0-9]{6}))?\.[A-Za-z]+$/\1\2\3\5/p')
  if [ -n "$_s" ] && [ -n "$2" ]; then
    [ "${#_s}" -eq 8 ] && _s="${_s}235959"
    [ "$_s" -ge "$2" ]
  else
    [ -n "$(find "$1" -maxdepth 0 -mtime -"$3" 2>/dev/null)" ]
  fi
}
# An .ips report's first line names its bug_type (sd:5323): 309 is a crash,
# 109 the legacy one; 58, a weekly usage-analytics batch, is not. A header
# with no readable bug_type is unknown, so it still counts, as before.
# A simulated fault (ExcUserFault_, "is_simulated":1) left its process running (sd:6647).
# A macOS daemon is Apple's to fix and buries a real crash (sd:10016): its
# procPath is under /System/, /usr/libexec/ or a cryptex, which the report
# redacts to /Volumes/VOLUME/*/<name>.framework/ (any other path on a
# redacted volume is the operator's); JSON may escape each slash. /bin/bash stays,
# and so does an app bundle there (Finder, under /System/): only a
# path with no .app/ in it is a daemon.
SYSTEM_PROC_RE='"procPath"[[:space:]]*:[[:space:]]*"\\?/(System|usr\\?/libexec|Volumes\\?/VOLUME\\?/\*\\?/[^"/\\]+\.framework)\\?/'
SYSTEM_APP_RE='"procPath"[[:space:]]*:[[:space:]]*"[^"]*\.app\\?/'
# GNU timeout raises its child's death signal on itself, so a crashed child
# leaves a second report from (g)timeout (sd:10335). That signal, sent by its
# own pid, is the echo only beside a child's report that carries the finding:
# one from the same day (an older one names a reused pid) that names that pid
# as its parent and is itself an app crash or codex sandbox finding. A child
# report this check leaves out, or counts in the cargo note, or that is a
# timeout's own (it may be dropped in turn), carries none: the timeout's counts.
TIMEOUT_PROC_RE='"procPath"[[:space:]]*:[[:space:]]*"[^"]*\\?/g?timeout"'
self_signalled() { # <file>: byPid is the report's own pid, left in _p
  _p=$(sed -En 's/^[[:space:]]*"pid"[[:space:]]*:[[:space:]]*([0-9]+).*/\1/p' "$1" 2>/dev/null | head -n 1)
  _b=$(sed -En 's/.*"byPid"[[:space:]]*:[[:space:]]*([0-9]+).*/\1/p' "$1" 2>/dev/null | head -n 1)
  [ -n "$_p" ] && [ "$_p" = "$_b" ]
}
# A timeout that aborts its command at the bound did it on purpose: a report
# that names another process, a (g)timeout, as the sender is no crash
# (sd:15205). A subshell, as echoed_child still needs its own _p.
timeout_abort() ( # <file>
  grep -Eq '"byProc"[[:space:]]*:[[:space:]]*"g?timeout"' "$1" 2>/dev/null && ! self_signalled "$1"
)
ECHO_CUT=$CUT_DAY ECHO_DAYS=1
echoed_child() { # <file>: byPid is the report's pid, and a child's finding names it
  self_signalled "$1" || return 1
  for _d in "$HOME/Library/Logs/DiagnosticReports" "$SYSTEM_REPORTS"; do
    [ -d "$_d" ] || continue
    _c=$(find "$_d" -maxdepth 1 -name '*.ips' ! -name 'JetsamEvent*' -exec grep -El \
      "\"parentPid\"[[:space:]]*:[[:space:]]*$_p([^0-9]|\$)" {} + 2>/dev/null) || :
    while IFS= read -r _f; do
      [ -n "$_f" ] && recent_report "$_f" "$ECHO_CUT" "$ECHO_DAYS" || continue
      ! grep -Eq "$TIMEOUT_PROC_RE" "$_f" 2>/dev/null || continue
      crash_report "$_f" && [ "$(report_bucket "$_f")" != cargo-tests ] && return 0
    done <<EOF
$_c
EOF
  done
  return 1
}
crash_report() { # <file>
  _h=$(head -n 1 "$1" 2>/dev/null)
  ! printf '%s\n' "$_h" | grep -Eq '"is_simulated"[[:space:]]*:[[:space:]]*1([^0-9]|$)' || return 1
  ! grep -Eq "$SYSTEM_PROC_RE" "$1" 2>/dev/null || grep -Eq "$SYSTEM_APP_RE" "$1" 2>/dev/null || return 1
  _t=$(printf '%s\n' "$_h" | sed -En 's/.*"bug_type"[[:space:]]*:[[:space:]]*"?([0-9]+).*/\1/p')
  [ -z "$_t" ] || [ "$_t" = 309 ] || [ "$_t" = 109 ] || return 1
  ! timeout_abort "$1" || return 1
  # A bound's abort that Python's faulthandler raised again names Python as
  # its sender; a report the check cannot judge still counts (sd:15568).
  ! python3 "$DIR/reraised.py" "$1" 2>/dev/null || return 1
  # Last, on a report that would count: echoed_child reuses _h and _t.
  ! grep -Eq "$TIMEOUT_PROC_RE" "$1" 2>/dev/null || ! echoed_child "$1"
}
report_name() { # <file>: the process name its file name carries
  basename "$1" | sed 's/[-_][0-9]\{4\}-.*//; s/^ExcUserFault_//; s/-[0-9][0-9]*\(\.[A-Za-z0-9_]*\)$/\1/'
}
report_bucket() { # <file>: crashes, codex-sandbox or cargo-tests
  _to=crashes
  ! grep -Eq '"parentProc"[[:space:]]*:[[:space:]]*"codex"' "$1" || ! grep -q '(blocked by sandbox)' "$1" || _to=codex-sandbox
  ! grep -Eq '"parentProc"[[:space:]]*:[[:space:]]*"cargo(-nextest)?"' "$1" || _to=cargo-tests
  ! report_name "$1" | grep -Eq -- '-[0-9a-f]{16}$' ||
    ! grep -Eq "\"coalitionName\"[[:space:]]*:[[:space:]]*\"$DISPATCH_RE\"" "$1" || _to=cargo-tests
  printf '%s\n' "$_to"
}
DISPATCH_RE=$(printf '%s' "$LABEL_PREFIX.cron.build-dispatch" | sed 's/[][\\.*^$+?(){}|]/\\&/g')
for d in "$HOME/Library/Logs/DiagnosticReports" "$SYSTEM_REPORTS"; do
  [ -d "$d" ] || continue
  find "$d" -maxdepth 1 -name '*.panic' 2>/dev/null | while read -r p; do
    ! recent_report "$p" "$CUT_WEEK" 7 || echo "$p" >> "$TMPD/panics"
  done
  # One name per process (sd:5064): a JetsamEvent report is memory pressure,
  # not a crash, and an ExcUserFault_ report names the process it faulted.
  # A pid before the extension (.claude-mem-<pid>.tmp) is no part of the name (sd:5253).
  # A codex child that dyld aborted because the codex sandbox blocked its
  # library is that defect, not an app crash (sd:6729): a note of its own (sd:12006).
  # A test binary that aborts under cargo-nextest or cargo is a failed test
  # the test run reports (sd:8767): a note with its count, no finding.
  # Its parent may have exited first ("Exited process"): a <crate>-<16 hex>
  # binary in the build-dispatch job's coalition is one too (sd:9088).
  find "$d" -maxdepth 1 -name '*.ips' ! -name 'JetsamEvent*' 2>/dev/null | while read -r p; do
    recent_report "$p" "$CUT_DAY" 1 && crash_report "$p" || continue
    _to=$(report_bucket "$p")
    _n=$(report_name "$p")
    printf '%s\n' "$_n" >> "$TMPD/$_to"
  done
done
if [ -s "$TMPD/panics" ]; then
  finding "kernel panic report(s) in the last 7 days: $(tr '\n' ' ' < "$TMPD/panics")" \
    "open the .panic file in Console.app; recurring panics usually mean bad RAM, a kext, or failing hardware — run Apple Diagnostics (hold D at boot)" \
    "$(sed 's|.*/||; s/^/kernel panic report(s) in the last 7 days: /' "$TMPD/panics")"
fi
if [ -s "$TMPD/crashes" ]; then
  # A process that also crashed on an earlier night this week is the
  # finding. One night's crashes, however many, are nothing to act on, and
  # each night's other one-off changed the report's reason: a note, which
  # the job log keeps (sd:15853, sd:16806). The earlier night is read from
  # its reports, which macOS keeps longer than a week: no state of our own.
  : > "$TMPD/crashed-before"
  ECHO_CUT=$CUT_WEEK ECHO_DAYS=7
  for d in "$HOME/Library/Logs/DiagnosticReports" "$SYSTEM_REPORTS"; do
    [ -d "$d" ] || continue
    find "$d" -maxdepth 1 -name '*.ips' ! -name 'JetsamEvent*' 2>/dev/null | while read -r p; do
      _n=$(report_name "$p")
      grep -Fxq -- "$_n" "$TMPD/crashes" && ! grep -Fxq -- "$_n" "$TMPD/crashed-before" || continue
      recent_report "$p" "$CUT_WEEK" 7 && ! recent_report "$p" "$CUT_DAY" 1 || continue
      crash_report "$p" && [ "$(report_bucket "$p")" = crashes ] || continue
      printf '%s\n' "$_n" >> "$TMPD/crashed-before"
    done
  done
  # The whole name: a process name can hold spaces.
  sort "$TMPD/crashes" | uniq -c | sort -rn | sed 's/^ *//' > "$TMPD/crash-counts"
  grep -Fxf "$TMPD/crashed-before" "$TMPD/crashes" | sort | uniq -c | sort -rn | sed 's/^ *//' > "$TMPD/crash-again" || :
  apps=$(awk '{ n = $1; sub(/^[0-9]+ /, ""); printf "%s(%s) ", $0, n }' "$TMPD/crash-again")
  once=$(grep -Fxvf "$TMPD/crash-again" "$TMPD/crash-counts" |
    awk '{ n = $1; sub(/^[0-9]+ /, ""); printf "%s(%s) ", $0, n }')
  [ -z "$apps" ] || finding "app crash report(s) in the last day, and on an earlier night this week: $apps" \
    "read the report in Console.app > Crash Reports; update or reinstall the app" \
    "$(sed 's/^[0-9]* /app crash report(s) in the last day: /' "$TMPD/crash-again")"
  [ -z "$once" ] || info "app crash report(s) in the last day, on one night only: $once"
fi
# An upstream codex defect nothing here can fix: a note with the names and
# counts, no finding, so it raises no nightly alert (sd:12006).
[ ! -s "$TMPD/codex-sandbox" ] ||
  info "codex sandbox blocked a child's library load in the last day: $(sort "$TMPD/codex-sandbox" | uniq -c | sort -rn | awk '{ n = $1; sub(/^ *[0-9]+ /, ""); printf "%s(%s) ", $0, n }')"

[ ! -s "$TMPD/cargo-tests" ] ||
  info "test binary abort(s) under cargo in the last day: $(wc -l < "$TMPD/cargo-tests" | tr -d ' ')"

# --- launchd job health --------------------------------------------------

uid=$(id -u)
for plist in "$HOME"/Library/LaunchAgents/"$LABEL_PREFIX".*.plist; do
  [ -e "$plist" ] || continue
  label=$(basename "$plist" .plist)
  out=$(launchctl print "gui/$uid/$label" 2>/dev/null) || {
    finding "launchd: $label has a plist but is not loaded" \
      "launchctl bootstrap gui/$uid $plist — or remove the plist if retired"
    continue
  }
  # A cron job's exit code is not launchd's to report — when a later run has
  # demonstrably succeeded. launchd counts only the runs it spawned, so a job
  # that failed at its slot and was re-run by hand keeps `last exit code = 1`
  # until the next scheduled fire: three of the six jobs flagged on 2026-09-20
  # had a log ending in "done" (sd:1201). A run through either path records its
  # own exit code beside its log, so that record can supersede the counter.
  #
  # Superseding is what it has to prove, per label, before the counter is
  # dropped. `cron-jobs.sh status <job>` exits 0 only on positive evidence: a
  # completed run that recorded exit 0 AND recorded itself as the run launchd
  # last spawned, counted through launchd's own `runs`, since `launchctl print`
  # gives no time for the exit it reports. So a 0 here is the demonstration and
  # anything else is not — including the absence of a record, which proves no
  # recovery and is left to launchd's own exit code. The three ways a job goes
  # quiet all land on "anything else": a run that died before recording an
  # outcome, a run launchd never got as far as starting, and a job whose `.job`
  # definition was deleted while its plist stayed loaded — the sweep enumerates
  # definitions, so it cannot see the last at all and exits 3 without naming
  # it. All three keep launchd's evidence, which is the only evidence left for
  # them.
  #
  # A record that says FAILURE is the fourth case. `status` has three
  # returns -- 0 healthy, 1 broken, 3 nothing installed. A job run by hand
  # that failed records `exit=3` while launchd's last SPAWNED run exited 0.
  # A 1 is the job's own answer and needs no second opinion, so the launchd
  # fall-through is skipped. It is no finding here when the job has a job
  # file: the status sweep below asks the same `status` and names every
  # such job in one line, and the failed run filed its own report. A line
  # here stood a failed job in three places (sd:15853). The sweep lists job
  # files, so a plist whose file is gone is in no sweep line: that one is
  # named here. `list <job>` prints the file the lookup picks, then exits 0
  # or 1 as the job loads or not; a path that cannot be read counts as no
  # file, so the job is named twice, not never. A `list` that printed no
  # file, or ended in any other code (124 at its bound), did not answer,
  # whatever path it printed first: that is no evidence either way, so
  # the finding names the failed job and advises no uninstall. The exit
  # code is read before the path.
  #
  # Only 0 and 1 are the job's answers. Anything else falls through, which is
  # right for the 3 above and necessary for `bounded`, which returns 124 of
  # its own when it kills a `status` that hung -- a timeout is not a verdict,
  # and reading it as one would manufacture a finding out of a hang.
  #
  # The not-loaded finding above still applies either way: that one launchd
  # alone knows.
  case "$label" in
    "$LABEL_PREFIX".cron.*)
      cron_job=${label#"$LABEL_PREFIX".cron.}
      cron_rc=0
      bounded 15 sh "$TOOLS_ROOT/local-cron-jobs/cron-jobs.sh" status \
        "$cron_job" >/dev/null 2>&1 || cron_rc=$?
      case "$cron_rc" in
        0) continue ;;
        1) cron_lrc=0
           cron_said=$(bounded 15 sh "$TOOLS_ROOT/local-cron-jobs/cron-jobs.sh" list \
             "$cron_job" 2>/dev/null) || cron_lrc=$?
           cron_file=$(printf '%s\n' "$cron_said" | sed -n 's/^file: //p' | head -1)
           cron_read="read ~/.local/state/system/cron-jobs/logs/$cron_job.log and the outcome recorded beside it in logs/.$cron_job.runs"
           if [ -z "$cron_file" ] || [ "$cron_lrc" -gt 1 ]; then
             finding "launchd: $label reports a failed run, and the lookup of its job file did not answer" \
               "$cron_read; cron-jobs.sh list $cron_job says whether a job file defines it"
           elif [ ! -f "$cron_file" ]; then
             finding "launchd: $label reports a failed run, and no job file defines it" \
               "$cron_read; then restore $cron_job.job in the config folder's cron-jobs/jobs/, or remove the agent: cron-jobs.sh uninstall $cron_job"
           fi
           continue ;;
      esac ;;
  esac
  code=$(echo "$out" | sed -n 's/.*last exit code = \([0-9-]*\).*/\1/p' | head -1)
  # `last exit code` describes the PREVIOUS instance. For a KeepAlive service
  # any restart (SIGTERM at sleep, a manual kickstart) leaves a nonzero code
  # behind forever, so a job that currently holds a pid has already recovered
  # and is not a finding. Scheduled jobs have no pid once they finish, so
  # their exit codes are still reported. Caveat: a service crash-looping fast
  # enough to always hold a pid at check time slips through this.
  pid=$(echo "$out" | awk -F'= ' '/^\tpid = /{print $2; exit}')
  case "$code" in
    ''|0) ;;
    *) [ -n "$pid" ] || finding "launchd: $label last exited $code" \
         "check its log — cron jobs: ~/.local/state/system/cron-jobs/logs/, others: the plist's StandardErrorPath" ;;
  esac
done

# --- disk SMART ----------------------------------------------------------

smart=$(diskutil info disk0 2>/dev/null | sed -n 's/.*SMART Status: *//p')
case "$smart" in
  Verified|"Not Supported"|"") ;;
  *) finding "disk0 SMART status: $smart" \
       "back up NOW (CCC) and plan a disk replacement — 'Failing' is terminal" ;;
esac

# NVMe wear via smartmontools when installed (diskutil SMART is binary).
if command -v smartctl >/dev/null 2>&1; then
  sm=$(smartctl -a disk0 2>/dev/null || true)
  wear=$(echo "$sm" | sed -n 's/^Percentage Used:[[:space:]]*\([0-9]*\)%.*/\1/p')
  media=$(echo "$sm" | sed -n 's/^Media and Data Integrity Errors:[[:space:]]*\([0-9]*\).*/\1/p')
  cw=$(echo "$sm" | sed -n 's/^Critical Warning:[[:space:]]*\(0x[0-9a-fA-F]*\).*/\1/p')
  if [ -n "$wear" ] && [ "$wear" -ge 85 ] 2>/dev/null; then
    # Wear only grows: its key steps by 5% from 85 to 100, so growth after an
    # acknowledgement re-raises it and a 1% creep does not (sd:4682).
    # awk, not $(( )): sh reads a leading zero (085) as octal.
    wear_step=$(awk -v w="$wear" 'BEGIN { s = int(w / 5) * 5; print (s > 100 ? 100 : s) }')
    finding "SSD wear at ${wear}% of rated life" \
      "plan a replacement/new machine before it hits 100; keep backups tight" \
      "SSD wear at ${wear_step}% of rated life or more"
  fi
  if [ -n "$media" ] && [ "$media" -gt 0 ] 2>/dev/null; then
    finding "SSD media/data integrity errors: $media" \
      "back up NOW and watch this number — any growth means the disk is dying"
  fi
  case "$cw" in ''|0x00) ;; *)
    finding "SSD critical warning flag: $cw" \
      "smartctl -a disk0 for details; treat as pre-failure" ;;
  esac
fi

# --- memory pressure and swap ---------------------------------------------

pressure=$(sysctl -n kern.memorystatus_vm_pressure_level 2>/dev/null || echo 1)
if [ "$pressure" -gt 1 ] 2>/dev/null; then
  finding "memory pressure level $pressure (1=normal, 2=warning, 4=critical)" \
    "check Activity Monitor > Memory for the culprit; a leaking process grows without bound"
fi
ncpu=$(sysctl -n hw.ncpu 2>/dev/null || echo 8)
load5=$(sysctl -n vm.loadavg 2>/dev/null | awk '{ print int($3) }')
if [ -n "$load5" ] && [ "$load5" -gt $(( ncpu * 2 )) ] 2>/dev/null; then
  finding "5-minute load average $load5 on $ncpu cores" \
    "something is pegging the CPU — Activity Monitor > CPU, sort by % CPU" \
    "5-minute load average over $(( ncpu * 2 )) on $ncpu cores"
fi
if ! swap=$(python3 "$DIR/swap.py"); then
  finding "swap check did not run" "run python3 $DIR/swap.py by hand and read its error"
elif [ -n "$swap" ]; then
  finding "$swap" \
    "something is leaking or the workload outgrew RAM — Activity Monitor > Memory, sort by memory" \
    "swap in use over 8192MB"
fi

# --- unified-log fault volume ---------------------------------------------

# Absolute fault counts are meaningless on macOS (a healthy day logs six
# figures), so only a big jump against the median of the last nights is a
# note, and never a finding (sd:16806): against the last night alone, one
# quiet day made the next usual one a jump (sd:16041).
# Reading the day of log takes minutes, so a hand `check` leaves it to `run`
# (sd:15255). A read that fails or hits the bound leaves the counts alone.
# Each line is `<date> <count>`; one from before sd:16041 is a bare count. A
# second run on one day replaces its line, so a day never counts twice. The
# file holds today beside the five nights before, so that run judges by the
# same five.
# Two messages are left out: every sandboxed git or osascript logs them once,
# so they counted the day's builds and tests, not faults (sd:16507).
# The older fault-count file held them, so it is no baseline and goes.
today=$(date +%Y-%m-%d); rc=0
nights=$(awk -v d="$today" '/^([0-9-]+ )?[0-9]+$/ && $1 != d' "$STATE/fault-count-filtered" 2>/dev/null | tail -5)
prev=$(printf '%s\n' "$nights" | awk 'NF { print $NF }' | sort -n |
  awk '{ n[NR] = $1 } END { if (NR) printf "%d", (n[int((NR + 1) / 2)] + n[int(NR / 2) + 1]) / 2 }')
if [ "$REPORT" -eq 1 ]; then
  st_bounded 600 log show --last 24h --predicate 'messageType == fault
    AND NOT eventMessage BEGINSWITH "forcing direct access mode on for this process"
    AND NOT eventMessage BEGINSWITH "checkinWithServer: Failed bootstrap_lookup"' --style compact \
    > "$TMPD/faults" || rc=$?
  faults=$(wc -l < "$TMPD/faults" | tr -d ' ')
fi
if [ "$REPORT" -eq 0 ]; then
  info "log faults not counted: only \`run\` reads the 24 h log"
elif [ "$rc" -ne 0 ]; then
  finding "log fault count did not finish (exit $rc)" \
    "124 is the 10-minute bound; else run log show --last 1h by hand and read its error"
elif [ -z "$prev" ]; then
  info "fault baseline seeded: $faults faults/24h"
elif [ "$faults" -gt $(( prev * 2 )) ] && [ "$faults" -gt 50000 ]; then
  # compact format is: <date> <time> <type> <process>[<pid>:<tid>] ... and
  # the process name can contain spaces ("Google Drive"), so column-splitting
  # truncates it. Take everything between the type letter and the [pid:tid].
  top=$(sed -E 's/^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:.]+ +[A-Za-z]+ +(.+)\[[0-9a-f]+:[0-9a-f]+\].*/\1/' \
    "$TMPD/faults" | sort | uniq -c | sort -rn \
    | head -3 | awk '{ n=$1; $1=""; sub(/^ /,""); printf "%s(%s) ", $0, n }')
  info "log faults jumped: $faults in 24h (baseline $prev); top: $top"
fi
if [ "$REPORT" -eq 1 ] && [ "$rc" -eq 0 ]; then
  # Renamed into place: a run cut short here keeps the earlier nights.
  rm -f "$STATE/fault-count"
  printf '%s\n' "$nights" "$today $faults" | awk NF > "$STATE/fault-count-filtered.new"
  mv "$STATE/fault-count-filtered.new" "$STATE/fault-count-filtered"
fi

# --- persistence baseline ---------------------------------------------------

# New launch daemons/agents are how software (wanted or not) survives
# reboots. Anything appearing since the baseline gets flagged by one `run`,
# which takes it into the baseline at its end; a hand `check` only compares
# (sd:16112). Sort and compare under C: launchd runs this under C
# and a hand run under UTF-8, and the two orders differ (sd:8115).
for d in /Library/LaunchDaemons /Library/LaunchAgents "$HOME/Library/LaunchAgents"; do
  [ -d "$d" ] && find "$d" -maxdepth 1 -mindepth 1 2>/dev/null
done | LC_ALL=C sort > "$TMPD/launchd.now"
if [ -f "$STATE/launchd-baseline" ]; then
  LC_ALL=C comm -13 "$STATE/launchd-baseline" "$TMPD/launchd.now" > "$TMPD/launchd.new" || :
  # A cron plist local-cron-jobs rendered from a job file is ours: `verify`
  # exits 0 only when the installed plist matches its job file (sd:8765).
  while IFS= read -r p; do
    case "$p" in
      "$HOME/Library/LaunchAgents/$LABEL_PREFIX".cron.*.plist)
        j=${p##*/"$LABEL_PREFIX".cron.}; j=${j%.plist}
        ! bounded 15 sh "$TOOLS_ROOT/local-cron-jobs/cron-jobs.sh" verify "$j" >/dev/null 2>&1 || continue ;;
    esac
    echo "$p"
  done < "$TMPD/launchd.new" > "$TMPD/launchd.theirs"
  mv "$TMPD/launchd.theirs" "$TMPD/launchd.new"
  if [ -s "$TMPD/launchd.new" ]; then
    finding "new launch daemon(s)/agent(s) since last run: $(tr '\n' ' ' < "$TMPD/launchd.new")" \
      "if you did not install this, inspect the plist and the binary it points at before removing it"
  fi
elif [ "$REPORT" -eq 0 ]; then
  info "launchd persistence baseline missing: \`run\` seeds it"
else
  info "launchd persistence baseline seeded: $(wc -l < "$TMPD/launchd.now" | tr -d ' ') entries"
fi

# --- network sanity ----------------------------------------------------------

gw=$(route -n get default 2>/dev/null | awk '/gateway/ { print $2 }')
if [ -z "$gw" ]; then
  finding "no default gateway" \
    "network is down or DHCP failed — check the cable/Wi-Fi and the router"
elif ! ping -c 1 -t 3 "$gw" >/dev/null 2>&1; then
  finding "default gateway $gw not answering ping" \
    "local network problem — check switch/router (some gateways drop ICMP; verify before rebooting anything)"
fi
if ! dscacheutil -q host -a name apple.com 2>/dev/null | grep -q ip_address; then
  finding "DNS cannot resolve apple.com" \
    "check DNS servers in System Settings > Network; try dscacheutil -flushcache"
fi

# --- status sweep ------------------------------------------------------------

# Convention 6: a tool whose `status` exits 0 healthy / 3 nothing to check /
# 1 up and broken says so in its `help` — the sentence contains
# `local-health-check` — and that sentence is how this sweep finds it. There
# is no list of tools here, on purpose: the previous stage named three paths,
# and a fourth tool that implemented the contract went unchecked for as long
# as nobody remembered to edit the list. Every sibling folder's convention-1
# entrypoint is asked `help` (bounded, because a probe that runs arbitrary
# entrypoints runs arbitrary code); the ones that answer with the phrase are
# asked `status` (bounded again). Only 1 is a finding, so a machine holding
# no credentials for a service stays silent instead of raising something it
# could never act on. A code outside {0, 1, 3} and a bound that expires are
# findings too: the first is a contract the tool declared and does not keep,
# the second is a hang, and both are worth one line naming the tool.
#
# A 0 may still have something to say: a first line that starts
# "<tool>: NOTE: " goes under the notes, which raise no attention (sd:15702).
#
# The remedy line is the tool's own first output line. Nothing here knows
# what a 401 means for one tool and a dead container for another.
HELP_BOUND=5
# STATUS_BOUND is set and validated at the top, before the machine stages.
TOOLS_ROOT=$(cd "$TOOLS_ROOT" && pwd)
declared=0; checked=0
for d in "$TOOLS_ROOT"/*/; do
  d=${d%/}
  name=$(basename "$d")
  # Its own help now describes the phrase, so it would match itself.
  [ "$name" != "local-health-check" ] || continue
  stem=${name#local-}
  e="$d/$stem.sh"
  # A vendor folder drops its own prefix too (convention 1), and one that
  # keeps a helper beside its entrypoint was never swept (sd:3552).
  [ -f "$e" ] || e="$d/${name#*-}.sh"
  # A folder with no <stem>.sh and exactly one *.sh at its root is taken to
  # mean that one; anything else is skipped as before.
  if [ ! -f "$e" ]; then
    n=0
    for f in "$d"/*.sh; do [ -f "$f" ] && { e=$f; n=$((n + 1)); }; done
    [ "$n" -eq 1 ] || continue
  fi
  rc=0
  bounded "$HELP_BOUND" sh "$e" help > "$TMPD/sweep.help" 2>&1 || rc=$?
  if [ "$BOUNDED_EXPIRED" -eq 1 ]; then
    finding "$name: help did not answer in ${HELP_BOUND}s" \
      "sh $e help should print a heredoc and exit 0; whatever it is doing first belongs behind a subcommand"
    continue
  fi
  grep -q 'local-health-check' "$TMPD/sweep.help" || continue
  declared=$((declared + 1))
  tool=$(basename "$e" .sh)
  rc=0
  bounded "$STATUS_BOUND" sh "$e" status > "$TMPD/sweep.out" 2> "$TMPD/sweep.err" || rc=$?
  if [ "$BOUNDED_EXPIRED" -eq 1 ]; then
    finding "$name: status did not answer in ${STATUS_BOUND}s" \
      "run $e status by hand and see what it waits on; a nightly check cannot wait for it"
    continue
  fi
  checked=$((checked + 1))
  first=$(head -1 "$TMPD/sweep.out")
  [ -n "$first" ] || first=$(head -1 "$TMPD/sweep.err")
  # Tools prefix their verdict with their own name; do not print it twice.
  case "$first" in "$name: "*) first=${first#"$name: "} ;; esac
  case "$rc" in
    0) case "$first" in "$tool: NOTE: "*) info "$name: ${first#"$tool: "}" ;; esac ;;
    3) ;;
    1) finding "$name: ${first:-status exited 1 without a word}" \
         "run $e status by hand for the full response" ;;
    *) finding "$name: status exited $rc, which convention 6 does not define (0 healthy, 3 nothing to check, 1 broken)${first:+ — $first}" \
         "run $e status by hand; the tool declares the contract in its help and should keep it" ;;
  esac
done
info "status sweep: $declared tool(s) declared, $checked checked"

# --- run state in the checkout -----------------------------------------------

# Convention 4: runs write under HOME. What a tool left in its checkout folder
# is git-ignored, so nothing else names it (sd:16244); checkout_state.py holds
# the list of exceptions. After the sweep: a tool's `status` may move its files.
if [ ! -e "$TOOLS_ROOT/.git" ]; then
  info "checkout state not checked: $TOOLS_ROOT is no git checkout"
elif ! python3 "$DIR/checkout_state.py" "$TOOLS_ROOT" > "$TMPD/checkout-state"; then
  finding "checkout state check did not run" \
    "run python3 $DIR/checkout_state.py $TOOLS_ROOT by hand and read its error"
elif [ -s "$TMPD/checkout-state" ]; then
  finding "git-ignored files in the checkout's tool folders: $(awk 'NR > 1 { printf ", " } { printf "%s", $0 }' "$TMPD/checkout-state")" \
    "a tool that still writes there moves to ~/.local/state/system/<tool>/ (AGENTS.md convention 4), and a config file to the config folder; remove by hand what no tool writes any more" \
    "$(sed "s/^/git-ignored file in the checkout's tool folders: /" "$TMPD/checkout-state")"
fi

# --- report ------------------------------------------------------------------

uptime_s=$(uptime | sed 's/^ *//')
echo "health check — $(hostname -s), $(date '+%Y-%m-%d %H:%M')"
echo "uptime: $uptime_s"
echo
if [ -s "$FINDINGS" ]; then
  echo "findings:"
  cat "$FINDINGS"
else
  echo "no findings — system healthy"
fi
if [ -s "$INFO" ]; then
  echo
  echo "notes:"
  cat "$INFO"
fi

# The report above is the job log; this line makes the run's report one that
# needs attention, so Reports and Today carry the findings (sd:3454).
# One line per finding, its key, not the date and not the printed list.
# The ingest's reason is the run's set of lines: the
# same set folds into the open report, a smaller one folds into it too (pack
# sd:4658), and a new finding opens its own report and closes the older one on
# this host, with the exceptions local-cron-jobs/README.md names (pack
# sd:4641). The host stays in each line, as every host files under the one job
# name.
if [ "$REPORT" -eq 1 ] && [ -s "$FINDINGS" ]; then
  awk -v p="SD_REPORT_ATTENTION: health check on $(hostname -s): " 'NF { print p $0 }' "$KEYS"
fi
# Last, so a run cut short before its report flags the new entries again.
if [ "$REPORT" -eq 1 ]; then
  cp "$TMPD/launchd.now" "$STATE/launchd-baseline.new"
  mv "$STATE/launchd-baseline.new" "$STATE/launchd-baseline"
fi
