#!/bin/sh
# shellcheck disable=SC3043 # `local`: a deliberate deviation (CLAUDE.md)
# cron-jobs — run headless Claude Code jobs on a schedule via macOS launchd,
# fully independent of Claude Desktop or any open terminal.
#
# Each job is one file <name>.job in the config directory's jobs folder,
# <config>/cron-jobs/jobs/ (every machine), in its host folder
# <config>/cron-jobs/jobs/<host>/ (this machine only), or in a directory named
# by CRON_JOBS_EXTRA_DIRS (see below), as sourced shell vars. <config> is
# ${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}.
# The repository ships no jobs; examples/ holds sample job files to copy.
#   JOB_SCHEDULE   5-field cron, LOCAL time (supported: * N a,b,c */N, each N in its field's range, step N from 1, at most 1440 entries), or
#                  "manual": no calendar, it runs only when kickstarted
#   JOB_PROMPT     prompt or /skill invocation passed to `claude -p`
#   JOB_COMMAND    alternative to JOB_PROMPT: plain shell command run via
#                  `bash -c` — for jobs that don't need Claude at all
#   JOB_DIR        optional working directory for the run (default: $HOME)
#   JOB_MODEL      optional model override (JOB_PROMPT jobs only)
#   JOB_CLAUDE_ARGS optional extra flags for the claude CLI, as shell words
#   JOB_ALLOWED_TOOLS permission rules (JOB_PROMPT jobs): claude runs with
#                  --permission-mode dontAsk, --restricted and
#                  --strict-mcp-config, gets only the tools these rules name,
#                  and never --dangerously-skip-permissions (sd:13576)
#   JOB_DISALLOWED_TOOLS optional deny rules, passed as --disallowedTools
#   JOB_MCP_SERVERS optional MCP server names an allowlisted job loads, each
#                  with an mcp__<server> rule in JOB_ALLOWED_TOOLS and a
#                  definition in ~/.claude.json mcpServers (sd:14045)
#   JOB_UNRESTRICTED=1 a legacy prompt job's explicit opt-in to
#                  --dangerously-skip-permissions; `watchdog` flags a prompt
#                  job that sets neither this nor JOB_ALLOWED_TOOLS
#   JOB_RESULT_OK  optional ERE (JOB_PROMPT jobs only): the reply's last
#                  `RESULT: ` line must match it, or the run fails
#   JOB_TIMEOUT    optional run limit: seconds, or N followed by s, m or h;
#                  0 turns it off. Default: CRON_JOBS_JOB_TIMEOUT, else 2h.
#                  A run past it logs its process group's processes, has
#                  the group sent TERM, then KILL after
#                  CRON_JOBS_TIMEOUT_GRACE seconds (default 30), and fails
#                  with exit 124. The plist's ExitTimeOut is that grace
#                  plus EXIT_REPORT_ROOM.
#
# Usage:
#   cron-jobs.sh list [job]               jobs, schedules, installed/loaded state, folder
#   cron-jobs.sh dirs                     the job folders, in lookup order
#   cron-jobs.sh install <job>|--all      generate plist, load into launchd
#                                        (--all = every defined job; refused
#                                        where machine-setup records a profile)
#   cron-jobs.sh verify [job]|--all       installed plist vs the generator
#   cron-jobs.sh uninstall <job>|--all    unload and remove plist
#   cron-jobs.sh run <job>                run once now, foreground (logs too)
#   cron-jobs.sh status [job]             launchd state + last run result + log tail
#   cron-jobs.sh logs <job> [lines]       tail a job's log
#   cron-jobs.sh exec <job>               internal: what launchd invokes
#   cron-jobs.sh test                     run the unittest suite in tests/
#
# Failure reporting: on a non-zero exit the wrapper appends to
# logs/failures.log; every run's report goes to the workflow database, where
# a failure or an SD_REPORT_ATTENTION line opens a Reports row that Today shows.
# A failure that did not grade its data safe also pushes to the phone through
# local-notify, once until a run is not at risk (sd:5997).
#
# Local configuration (environment, or <config>/cron-jobs/.env; a value
# already exported wins over .env). See .env.example.
#   CRON_JOBS_EXTRA_DIRS      colon-separated extra job directories, e.g. a
#                             private repo's jobs folder. A job there overrides
#                             a same-named job in <config>/cron-jobs/jobs.
#   CRON_JOBS_HOST            the host folder's name (default `hostname -s`),
#                             lower-cased. A job in jobs/<host>/ overrides a
#                             same-named shared one; other hosts' folders are
#                             not read.
#   SYSTEM_TOOLS_LABEL_PREFIX launchd label prefix (default local.system-tools);
#                             labels are <prefix>.cron.<job>.
#   CRON_JOBS_JOB_TIMEOUT     the run limit for a job that sets no JOB_TIMEOUT
#                             (default 2h; same format as JOB_TIMEOUT).
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$ROOT/../lib/config.sh"
# shellcheck source=/dev/null
. "$ROOT/../lib/bounded.sh"
CONF_DIR="$(st_config_dir cron-jobs)"

# Read .env here, before anything resolves a job: launchd starts `exec` with
# only PATH and HOME, so a value exported in a login shell never reaches it.
# Put the values in <config>/cron-jobs/.env so install and the scheduled run
# agree. st_source_env exports what it reads, so a job inherits the values
# too: a health check or runner status a job calls needs the same label
# prefix as this script. An exported value wins over the file.
st_source_env cron-jobs
# The grace before any job file sets its own: load_job puts it back for
# each job, so one job's grace never reaches the next in `install --all`.
BASE_TIMEOUT_GRACE="${CRON_JOBS_TIMEOUT_GRACE-}"
# The ExitTimeOut the installed plist gave launchd, which a run cannot
# change: cmd_exec cuts a grace raised since install to fit it. Unset, so
# a job that runs this script is not bound by its own plist.
INSTALLED_EXIT_TIMEOUT="${CRON_JOBS_EXIT_TIMEOUT-}"
unset CRON_JOBS_EXIT_TIMEOUT
LABEL_PREFIX="$(st_label_prefix)"
# The prefix may sit in <config>/shared.env, which no job reads on its own.
SYSTEM_TOOLS_LABEL_PREFIX="$LABEL_PREFIX"; export SYSTEM_TOOLS_LABEL_PREFIX
JOBS_DIR="$CONF_DIR/jobs"
# This machine's own jobs: jobs/<host>/, lower-cased so the folder name does
# not depend on how the machine happens to capitalise itself. The same rule is
# in lib/system_tools_config.py and the pack's lib/sd_db/config.py
# (cron_job_dirs); change all three together.
JOB_HOST="$(printf '%s' "${CRON_JOBS_HOST:-$(hostname -s 2>/dev/null || hostname)}" | tr '[:upper:]' '[:lower:]')"
HOST_JOBS_DIR="$JOBS_DIR/$JOB_HOST"
EXTRA_JOB_DIRS="${CRON_JOBS_EXTRA_DIRS:-}"
# Logs and run records live under HOME, out of the checkout (sd:13544),
# beside STATE_DIR and for the same reason: never XDG_STATE_HOME.
LOG_HOME="$HOME/.local/state/system/cron-jobs/logs"
LOG_DIR="$LOG_HOME"
# lib/runtime_move.py's lock for that folder, which logs_move.py holds.
MOVE_GATE="${LOG_DIR%/*}/.${LOG_DIR##*/}.move.lock"
FAIL_LOG="$LOG_DIR/failures.log"
AGENT_DIR="$HOME/Library/LaunchAgents"
# Per-label state: a LaunchAgent belongs to the user, not to a checkout, so
# the reinstall helper's plist and the plist launchd last accepted live
# here, where every checkout's install and uninstall see them (sd:9826).
# Under HOME, never XDG_STATE_HOME: a shell's own value split one user's
# state in two, and an uninstall missed a helper the run had queued.
STATE_DIR="$HOME/.local/state/cron-jobs"
DOMAIN="gui/$(id -u)"
# The program launchd starts for every job (sd:6456); see job-launch.c.
JOB_LAUNCH="$HOME/.local/libexec/system-tools/job-launch"

# Homebrew's prefix is /opt/homebrew on Apple Silicon and /usr/local on Intel.
# Both were spelled into the plist PATH so one of them always matched, which
# left every LaunchAgent carrying two directories that do not exist. Resolve it
# here instead: the plist is rendered on the machine it is for, so the answer is
# known at install time.
if [ -x /opt/homebrew/bin/brew ]; then
  BREW_PREFIX=/opt/homebrew
elif [ -x /usr/local/bin/brew ]; then
  BREW_PREFIX=/usr/local
else
  BREW_PREFIX=""
fi

# /usr/local/bin stays on the list even when it is not the brew prefix — it is
# a standard location on both architectures — but never twice.
# ~/bin/common holds the bin-links this repo installs. A login shell adds it
# (.zshrc, .bash_profile); launchd does not, so it has to be spelled here too.
# Without it a PATH-drift check reported "PATH MISSING" every night from the
# cron job while an interactive run of the same command was clean — the drift
# was in the job's environment, not on the machine.
# Homebrew's rustup proxies go before brew bin when they are installed, as a
# login shell puts them. brew bin can hold the rust formula's cargo, a real
# binary that ignores rust-toolchain.toml, so a job ran a different cargo than
# the operator's shell and compared the wrong one (pack sd:2881).
JOB_PATH=""
[ -d "$HOME/bin/common" ] && JOB_PATH="$HOME/bin/common:"
JOB_PATH="$JOB_PATH$HOME/.local/bin"
[ -n "$BREW_PREFIX" ] && [ -d "$BREW_PREFIX/opt/rustup/bin" ] && JOB_PATH="$JOB_PATH:$BREW_PREFIX/opt/rustup/bin"
[ -n "$BREW_PREFIX" ] && JOB_PATH="$JOB_PATH:$BREW_PREFIX/bin:$BREW_PREFIX/sbin"
[ "$BREW_PREFIX" = /usr/local ] || JOB_PATH="$JOB_PATH:/usr/local/bin"
JOB_PATH="$JOB_PATH:/usr/bin:/bin:/usr/sbin:/sbin"

# A checkout whose logs/ still holds files moves them to LOG_DIR, one
# rename each under a lock; logs/ itself stays a real folder with its
# tracked .gitkeep, so an older pin checks out over it (sd:13544 review).
# A file in both places is parked beside LOG_DIR (--aside), never
# refused: after a checkout moved back (a pin a satellite follows, a
# revert) older code fills logs/ again, and a refusal would stop every
# job, the follow job too. Its logs/ stays the log folder, and nothing
# moves, when:
# - the helper is missing: an older checkout, moved back under this
#   run, whose code writes there;
# - the checkout is not under HOME: this HOME does not own it, as for a
#   test runner's temporary one, which is deleted after (sd:13544 review).
# Whether folder $1 holds an entry but .gitkeep. A glob, not ls: macOS
# ls opens its working folder, which drew Full Disk Access denials (sd:6437).
holds_files() { # folder
  local e
  for e in "$1"/* "$1"/.[!.]* "$1"/..?*; do
    [ -e "$e" ] || [ -L "$e" ] || continue
    [ "${e##*/}" = .gitkeep ] || return 0
  done
  return 1
}
home_owns=""
logs_moved=""
# The job this invocation runs, for the move and job_files_dir.
move_job=""
case "${1:-}" in
  run|exec|reinstall-after-run) move_job="${2:-}" ;;
esac
case "$ROOT/" in
  "${HOME%/}"/?*) [ -z "${HOME%/}" ] || home_owns=1 ;;
esac
# test and help read no log: a hand run of the suite moved live logs
# before its harness started (sd:14001).
case "${1:-}" in test|-h|--help|help) no_move=1 ;; *) no_move="" ;; esac
if [ -z "$no_move" ] && [ -d "$ROOT/logs" ] && [ ! -L "$ROOT/logs" ]; then
  if [ ! -f "$ROOT/../lib/runtime_move.py" ] || [ ! -f "$ROOT/logs_move.py" ]; then
    LOG_DIR="$ROOT/logs"
    FAIL_LOG="$LOG_DIR/failures.log"
  elif ! holds_files "$ROOT/logs"; then
    : # moved, or nothing to move: LOG_DIR as set
  elif [ -z "$home_owns" ]; then
    LOG_DIR="$ROOT/logs"
    FAIL_LOG="$LOG_DIR/failures.log"
  else
    # logs_move.py decides and moves in one step, with every job lock in
    # logs/ held: a probe that let go first left a window for a run to
    # take its lock, or file its report, and have it parked under it.
    # A job whose lock a run holds, or whose report waits with a file in
    # both, keeps its files there; every other job's move (sd:14065).
    # 3: this run's job kept its files, so it writes in logs/, where that
    # run and replay read. Nothing is removed.
    move_rc=0
    python3 -I "$ROOT/logs_move.py" "$ROOT/logs" "$LOG_DIR" ${move_job:+"$move_job"} || move_rc=$?
    [ "$move_rc" -ne 0 ] || logs_moved=1
    if [ "$move_rc" -eq 3 ]; then
      # Only this job's files stay; failures.log, which every job shares,
      # moved, so FAIL_LOG stays HOME's, where status reads it.
      LOG_DIR="$ROOT/logs"
    elif [ "$move_rc" -ne 0 ]; then
      echo "cron-jobs.sh: could not move $ROOT/logs to $LOG_DIR; nothing runs until it moves" >&2
      exit 1
    fi
  fi
fi
mkdir -p "$LOG_DIR"

# Where the agent is, not what it is called. Same problem as the PATH above,
# worse consequence: this one is executed, not just listed. The default once
# named the Apple Silicon cask path, so on an Intel machine — or any machine
# running the native ~/.local/bin install — every prompt-driven job died with
# "no such file". The fix resolved it from PATH and fell back to the bare name,
# which resolves only where PATH already carries ~/.local/bin: a login shell
# does, an exec'd command does not. The jobs here survived that because the
# plist spells the directory into PATH, so it stayed latent — until a nightly
# planner resolved the same binary the same way from a queue and died with
# FileNotFoundError: 'claude'. The order is an explicit CLAUDE_BIN, then PATH,
# then the claude-code@latest cask's binary under the brew prefix, then the
# native installer's ~/.local/bin/claude, kept for a machine without the cask
# yet (sd:4738) — and when none of them exists, one sentence now rather than
# an exec error later. Called where the binary is needed; list, verify and
# help never ask.
claude_binary() {
  local cask="${HOMEBREW_PREFIX:-/opt/homebrew}/bin/claude" installed="$HOME/.local/bin/claude" found
  if [ -n "${CLAUDE_BIN:-}" ]; then
    echo "$CLAUDE_BIN"
    return 0
  fi
  if found="$(command -v claude 2>/dev/null)" && [ -n "$found" ]; then
    echo "$found"
    return 0
  fi
  for found in "$cask" "$installed"; do
    if [ -x "$found" ]; then
      echo "$found"
      return 0
    fi
  done
  echo "cron-jobs.sh: no claude on PATH, none at $cask and none at $installed; export CLAUDE_BIN to the binary that should run the job, or run: brew install --cask claude-code@latest" >&2
  return 1
}

# A quarantined cask claude waits on a Gatekeeper prompt that no one answers
# under launchd, so each agent job sat to its 2 h limit: a cask installed by
# hand stays quarantined until machine-setup's nightly clears it (sd:4815).
# lib/claude_quarantine.sh clears the flag only when the binary's checks
# pass; when one fails or does not answer, the job fails now and its log
# names the check. Nothing to clear logs nothing. Sourced on first use: a
# JOB_COMMAND job never needs it. Each check's step line reaches the job log
# through fd 5, since the check's own stderr is read or discarded.
# shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
cq_check() { (ST_STEP_FD3=1; st_step "$@" 3>&5); }
cq_clear() { xattr -d com.apple.quarantine "$1"; }
agent_quarantine() { # job binary
  local out rc=0
  # shellcheck source=/dev/null
  command -v st_claude_quarantine >/dev/null 2>&1 || . "$ROOT/../lib/claude_quarantine.sh"
  out="$(st_claude_quarantine "$2" 5>&2)" || rc=$?
  printf '%s\n' "$out" | sed -n "s/^  DIFFERS /[$1] $(date '+%Y-%m-%dT%H:%M:%S%z') /p"
  return "$rc"
}

# A prompt job's `claude -p` writes its runtime trace to
# logs/<job>.debug.<run>.log (sd:972: "error: An unknown error occurred
# (Unexpected)" is the Bun runtime's, printed before any session exists, and
# the binary writes no debug log unless --debug-file asks). A passed run
# keeps its file too, so a stall can be compared with a passing run
# (sd:5293); this keeps the newest five per job, so the log dir stays bounded.
# It lists from the log dir: macOS ls opens its cwd, and a JOB_DIR in the
# vault drew a Full Disk Access denial for /bin/ls on each run (sd:6437).
# A job name may hold dots, so the glob also lists a job named
# `<job>.debug.x`'s files; only those whose middle is a run id are kept.
prune_debug_files() { # job
  local old run
  # shellcheck disable=SC2012 # the names are this script's own (job, UTC stamp, pid): no whitespace, and ls -t is the mtime order wanted
  (cd "$LOG_DIR" && ls -t "$1".debug.*.log 2>/dev/null) | while IFS= read -r old; do
    run="${old#"$1".debug.}"
    ! is_run_id "${run%.log}" || printf '%s\n' "$old"
  done | tail -n +6 | while IFS= read -r old; do
    rm -f "$LOG_DIR/$old"
  done
}

# Is this a run id as cmd_exec makes one (UTC stamp, pid)? State files
# put it after the job's name, and a job name may hold dots, so only a
# whole run id tells this job's file from another job's.
is_run_id() { # value
  case "$1" in
    [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z-[0-9]*) ;;
    *) return 1 ;;
  esac
  case "${1#*Z-}" in *[!0-9]*) return 1 ;; esac
}

label_for()  { echo "$LABEL_PREFIX.cron.$1"; }
plist_for()  { echo "$AGENT_DIR/$(label_for "$1").plist"; }

# The job directories, one per line: each CRON_JOBS_EXTRA_DIRS entry in order,
# then this host's <config>/cron-jobs/jobs/<host>, then the shared
# <config>/cron-jobs/jobs. The first directory holding <job>.job defines it, so
# an extra directory overrides the config directory and a host folder
# overrides the shared one. Other hosts' folders are never listed.
job_dirs() {
  local d old_ifs="$IFS"
  IFS=':'
  for d in $EXTRA_JOB_DIRS; do
    [ -n "$d" ] && echo "$d"
  done
  IFS="$old_ifs"
  [ -n "$JOB_HOST" ] && echo "$HOST_JOBS_DIR"
  echo "$JOBS_DIR"
}

job_file() {
  local d found
  found="$(job_dirs | while IFS= read -r d; do
    if [ -f "$d/$1.job" ]; then echo "$d/$1.job"; break; fi
  done)"
  echo "${found:-$JOBS_DIR/$1.job}"
}

# A run's limit when neither the job nor CRON_JOBS_JOB_TIMEOUT sets one. Long
# enough for the slowest prompt job; short enough that a hung run frees its
# lock the same night rather than holding it until someone looks (sd:2018).
DEFAULT_JOB_TIMEOUT=2h
# Seconds launchd's ExitTimeOut leaves past the grace for the EXIT trap's
# outcome and retry record. The report and push may run past it: the
# record is on disk before they start (save_run_record).
EXIT_REPORT_ROOM=30

# A whole number as plain decimal, or fail: digits only, at most MAX.
# Leading zeros go first, since `$(( ))` reads 010 as octal and 08 as an
# error while Perl reads both as decimal; nine digits at most, so neither
# the comparison nor a caller's `$(( ))` can overflow.
decimal() { # value max
  local n="$1"
  case "$n" in '' | *[!0-9]*) return 1 ;; esac
  n="${n#"${n%%[!0]*}"}"
  n="${n:-0}"
  [ "${#n}" -le 9 ] && [ "$n" -le "$2" ] || return 1
  echo "$n"
}

# A limit as whole seconds: N, Ns, Nm or Nh.
timeout_seconds() { # value
  local n
  n="$(decimal "${1%[smh]}" 999999999)" || return 1
  case "$1" in
    *h) echo $((n * 3600)) ;;
    *m) echo $((n * 60)) ;;
    *) echo "$n" ;;
  esac
}

# The tool names in a JOB_ALLOWED_TOOLS list, one per line: `Bash(gh pr view:*)`
# gives Bash, `mcp__srv__tool` and `Write(/tmp/a b)` give themselves and Write.
# Rules split on space, comma and tab outside parentheses; inside them a
# double-quoted span may hold a parenthesis. Exits 1 on a list it cannot read
# (an unclosed parenthesis or quote, a stray close), never guesses (sd:14085).
allowed_tool_names() { # rules
  printf '%s\n' "$1" | awk '
    function emit() { if (name != "") print name; name = "" }
    { text = text $0 "\n" }
    END {
      depth = 0; quoted = 0; name = ""
      for (i = 1; i <= length(text); i++) {
        c = substr(text, i, 1)
        if (depth > 0) {
          if (c == "\\") i++
          else if (c == "\"") quoted = !quoted
          else if (!quoted && c == "(") depth++
          else if (!quoted && c == ")") depth--
        } else if (c == "(") { emit(); depth = 1 }
        else if (c == ")") bad = 1
        else if (c ~ /[ ,\t\n]/) emit()
        else name = name c
      }
      emit()
      exit (bad || depth > 0 || quoted) ? 1 : 0
    }'
}

load_job() {
  local f; f="$(job_file "$1")"
  [ -f "$f" ] || { echo "ERROR: no such job '$1' (expected $f)" >&2; exit 1; }
  JOB_SCHEDULE="" JOB_PROMPT="" JOB_COMMAND="" JOB_DIR="" JOB_MODEL="" JOB_CLAUDE_ARGS=""
  JOB_RESULT_OK="" JOB_TIMEOUT="" CRON_JOBS_TIMEOUT_GRACE="$BASE_TIMEOUT_GRACE"
  JOB_ALLOWED_TOOLS="" JOB_DISALLOWED_TOOLS="" JOB_UNRESTRICTED="" JOB_MCP_SERVERS=""
  # shellcheck source=/dev/null
  # shellcheck disable=SC1090
  . "$f"
  [ -n "$JOB_SCHEDULE" ] && { [ -n "$JOB_PROMPT" ] || [ -n "$JOB_COMMAND" ]; } || {
    echo "ERROR: $f must set JOB_SCHEDULE and JOB_PROMPT or JOB_COMMAND" >&2; exit 1;
  }
  if [ -n "$JOB_PROMPT" ] && [ -n "$JOB_COMMAND" ]; then
    echo "ERROR: $f sets both JOB_PROMPT and JOB_COMMAND — pick one" >&2; exit 1
  fi
  if [ -n "$JOB_ALLOWED_TOOLS" ] && [ -n "$JOB_UNRESTRICTED" ]; then
    echo "ERROR: $f sets both JOB_ALLOWED_TOOLS and JOB_UNRESTRICTED — pick one" >&2; exit 1
  fi
  # --restricted loads no skills, so a Skill rule can never match (sd:14085).
  local rule_names
  rule_names="$(allowed_tool_names "$JOB_ALLOWED_TOOLS")" || {
    echo "ERROR: $f: JOB_ALLOWED_TOOLS cannot be read (an unclosed parenthesis or quote, or a stray ')'): $JOB_ALLOWED_TOOLS" >&2
    exit 1
  }
  if printf '%s\n' "$rule_names" | grep -qx 'Skill'; then
    echo "ERROR: $f: JOB_ALLOWED_TOOLS names Skill, but an allowlisted job runs --restricted, which loads no skills; drop the rule and have the prompt read the skill's file, or set JOB_UNRESTRICTED=1 instead" >&2
    exit 1
  fi
  case "$JOB_UNRESTRICTED" in
    ""|1) ;;
    *) echo "ERROR: $f: JOB_UNRESTRICTED is '$JOB_UNRESTRICTED'; set it to 1 or leave it unset" >&2; exit 1 ;;
  esac
  # One decimal value for all three waits: Perl's, stop_workload's (cut
  # to the installed plist, keep_grace_in_plist) and the plist's ExitTimeOut. Checked here, before any plist is opened.
  JOB_GRACE="$(decimal "${CRON_JOBS_TIMEOUT_GRACE:-30}" 3600)" || {
    echo "ERROR: $f: CRON_JOBS_TIMEOUT_GRACE '${CRON_JOBS_TIMEOUT_GRACE}' is not a whole number of seconds from 0 to 3600" >&2
    exit 1
  }
  local limit="${JOB_TIMEOUT:-${CRON_JOBS_JOB_TIMEOUT:-$DEFAULT_JOB_TIMEOUT}}"
  JOB_TIMEOUT_SECONDS="$(timeout_seconds "$limit")" || {
    echo "ERROR: $f: JOB_TIMEOUT (or CRON_JOBS_JOB_TIMEOUT) '$limit' is not N, Ns, Nm or Nh, N at most nine digits" >&2
    exit 1
  }
  # cmd_exec evals JOB_CLAUDE_ARGS as shell words, so a quoted path keeps
  # its spaces (sd:14587); a value that could run, redirect or comment
  # anything is refused, and a newline separates words as it did before.
  case "$JOB_CLAUDE_ARGS" in
    *[\;\&\|\<\>\`\$\(\)\#]*)
      echo "ERROR: $f: JOB_CLAUDE_ARGS holds one of ; & | < > \` \$ ( ) #; give it words and quotes only: $JOB_CLAUDE_ARGS" >&2
      exit 1 ;;
  esac
  JOB_CLAUDE_ARGS="$(printf '%s' "$JOB_CLAUDE_ARGS" | tr '\n' ' ')"
  sh -n -c "set -- $JOB_CLAUDE_ARGS" 2>/dev/null || {
    echo "ERROR: $f: JOB_CLAUDE_ARGS has an unclosed quote: $JOB_CLAUDE_ARGS" >&2
    exit 1
  }
}

# Does the installed plist still match what the generator produces? A setup
# stage that installs cron jobs could only ever install a job whose plist was ABSENT, so a
# plist whose content had gone stale reported ok forever — every one of the 9
# jobs here read healthy while carrying a PATH that #109 had already fixed.
# Renders to a scratch AGENT_DIR and compares; never touches launchd.
cmd_verify() {
  local job="$1" tmp installed accepted rc=0
  installed="$(plist_for "$job")"
  if [ ! -f "$installed" ]; then
    echo "  missing $job"
    return 1
  fi
  tmp="$(mktemp -d)"
  # A definition that will not load has no plist to compare: say so, rather
  # than read as a differing plist, and leave no scratch folder (sd:14085).
  if ! job_loads "$job" || ! ( AGENT_DIR="$tmp"; load_job "$job"; write_plist "$job" ); then
    echo "  INVALID $job — its definition does not load (cron-jobs.sh list $job)"
    rm -rf "$tmp"
    return 1
  fi
  accepted="$(accepted_plist_for "$job")"
  if ! cmp -s "$tmp/$(label_for "$job").plist" "$installed"; then
    echo "  STALE   $job — installed plist differs from the generator"
    rc=1
  # An install killed after replacing the plist leaves launchd on the old
  # one: the disk matches, the label is loaded, and only the accepted copy
  # shows the new plist never loaded (sd:9826 review).
  elif [ -f "$accepted" ] && ! cmp -s "$accepted" "$installed"; then
    echo "  STALE   $job — installed plist is not the one launchd last loaded"
    rc=1
  else
    echo "  ok      $job"
  fi
  rm -rf "$tmp"
  return $rc
}

# Where a job's file sits, as `list` shows it: `jobs` (shared), `jobs/<host>`,
# or an extra directory's full path.
job_origin() {
  local d; d="$(dirname "$(job_file "$1")")"
  case "$d" in
    "$CONF_DIR"/*) echo "${d#"$CONF_DIR"/}" ;;
    *) echo "$d" ;;
  esac
}

all_jobs() {
  local d f
  job_dirs | while IFS= read -r d; do
    for f in "$d"/*.job; do
      [ -e "$f" ] || continue
      basename "$f" .job
    done
  done | sort -u
}

is_loaded() { launchctl print "$DOMAIN/$(label_for "$1")" >/dev/null 2>&1; }

# --- cron -> launchd StartCalendarInterval ---------------------------------
# Supports per field: "*", a number, a comma list, or "*/N".
# Emits the cross-product of minute x hour x (day|weekday|month) entries.

# Fails on a step that is not `*/N` with N from 1, and on a value outside
# min..top (top defaults to max - 1; weekday
# takes 7 for Sunday): launchd never fires a plist that names minute 60
# or month 13, and plutil -lint reads it fine (sd:10805). Under
# calendar_xml's set -f; IFS ends with its `$( )`.
expand_field() { # value, max (exclusive upper bound for */N stepping), min, [top]
  local val="$1" max="$2" min="$3" top="${4:-$(($2 - 1))}" step i out n
  case "$val" in
    "*")
      echo ""
      ;;
    */*)
      # Only `*/N`, N a whole number from 1: a step of 0, a negative or
      # an empty one never reached max, so the render looped for ever,
      # and list, install and promote readiness hung (sd:10772 review).
      # Text before the slash was dropped, so `5/2` read as `*/2`.
      case "$val" in "*/"*) ;; *) return 1 ;; esac
      step="$(decimal "${val#\*/}" 999999999)" && [ "$step" -ge 1 ] || return 1
      i="$min"
      out=""
      while [ "$i" -lt "$max" ]; do
        out="$out$i,"
        i=$((i + step))
      done
      echo "${out%,}"
      ;;
    *)
      IFS=','
      for n in $val; do
        case "$n" in '' | *[!0-9]*) return 1 ;; esac
        # Decimal: a leading zero is no octal here, and no overflow.
        n="${n#"${n%%[!0]*}"}"
        [ ${#n} -le 2 ] && [ "${n:-0}" -ge "$min" ] && [ "${n:-0}" -le "$top" ] || return 1
      done
      echo "$val"
      ;;
  esac
}

calendar_xml() { # cron expression -> StartCalendarInterval plist XML
  local cron="$1" c_min c_hour c_dom c_mon c_dow had_noglob
  # Field splitting below is deliberate, but pathname expansion is NOT: a cron
  # "*" would otherwise glob against the working directory.
  case $- in *f*) had_noglob=1 ;; *) had_noglob=0 ;; esac
  set -f
  # shellcheck disable=SC2086
  set -- $cron
  c_min="$1" c_hour="$2" c_dom="$3" c_mon="$4" c_dow="$5"
  local mins hours doms mons dows
  mins="$(expand_field "$c_min" 60 0)" && hours="$(expand_field "$c_hour" 24 0)" &&
    doms="$(expand_field "$c_dom" 32 1)" && mons="$(expand_field "$c_mon" 13 1)" &&
    dows="$(expand_field "$c_dow" 7 0 7)" || {
    [ "$had_noglob" = 1 ] || set +f
    echo "ERROR: JOB_SCHEDULE '$cron' has a value outside its field (minute 0-59, hour 0-23, day 1-31, month 1-12, weekday 0-7) or a step other than */N, N from 1" >&2
    return 1
  }
  # The entries are the fields' cross-product, rendered one by one: every
  # field stepped by 1 is 3.7 million, which ran for hours (sd:10772
  # review). At most one a minute for a day; a field that is `*` adds none.
  local count=1 f
  for f in "$mins" "$hours" "$doms" "$mons" "$dows"; do
    [ -z "$f" ] || count=$((count * ($(printf '%s' "$f" | tr -cd ',' | wc -c) + 1)))
  done
  if [ "$count" -gt 1440 ]; then
    [ "$had_noglob" = 1 ] || set +f
    echo "ERROR: JOB_SCHEDULE '$cron' names $count calendar entries; launchd takes at most 1440 here" >&2
    return 1
  fi

  # Cross-product of the five fields. Splitting is done by setting IFS to a
  # comma and leaving the expansions unquoted on purpose; "x" stands for a
  # field that was "*", i.e. one the plist must not pin down.
  local entries="" e m h d mo w wd old_ifs="$IFS"
  IFS=','
  for m in ${mins:-x}; do
  for h in ${hours:-x}; do
  for d in ${doms:-x}; do
  for mo in ${mons:-x}; do
  for w in ${dows:-x}; do
    e="        <dict>\n"
    [ "$m"  = x ] || e="$e            <key>Minute</key><integer>$m</integer>\n"
    [ "$h"  = x ] || e="$e            <key>Hour</key><integer>$h</integer>\n"
    [ "$d"  = x ] || e="$e            <key>Day</key><integer>$d</integer>\n"
    [ "$mo" = x ] || e="$e            <key>Month</key><integer>$mo</integer>\n"
    if [ "$w" != x ]; then
      # cron allows 0 and 7 for Sunday; launchd only takes 0.
      if [ "$w" -eq 7 ]; then wd=0; else wd="$w"; fi
      e="$e            <key>Weekday</key><integer>$wd</integer>\n"
    fi
    e="$e        </dict>"
    entries="$entries$e\n"
  done; done; done; done; done
  IFS="$old_ifs"
  [ "$had_noglob" = 1 ] || set +f

  printf '    <key>StartCalendarInterval</key>\n    <array>\n'
  printf "%b" "$entries"
  printf '    </array>\n'
}

# The Label and the ProgramArguments below are how local-machine-setup's cron
# stage knows a plist as ours (cron_plist_ours): change them together.
xml_escape() { # text: the text with &, < and > as XML entities
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

write_plist() { # job name [path, default the installed plist]
  local job="$1" label plist x_label x_root x_job x_log x_path x_home x_config x_launch exit_timeout
  label="$(label_for "$job")"
  plist="${2:-$(plist_for "$job")}"
  # Every value below is XML text: a path holding `&` or `<` made a plist
  # launchd cannot parse (sd:2562).
  x_label="$(xml_escape "$label")"; x_root="$(xml_escape "$ROOT")"; x_job="$(xml_escape "$job")"
  x_log="$(xml_escape "$LOG_DIR/$job.log")"; x_path="$(xml_escape "$JOB_PATH")"
  x_home="$(xml_escape "$HOME")"; x_config="$(xml_escape "$SYSTEM_TOOLS_CONFIG")"
  x_launch="$(xml_escape "$JOB_LAUNCH")"
  # Every value is computed before the plist is opened, and the plist is
  # written beside it and moved in whole: each step returns its failure,
  # since a caller in an `||` list runs this with errexit off, and a half
  # written plist must not replace the one launchd holds.
  exit_timeout=$((JOB_GRACE + EXIT_REPORT_ROOM))
  {
    cat <<EOF || return 1
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$x_label</string>

    <key>ProgramArguments</key>
    <array>
        <string>$x_launch</string>
        <string>/bin/bash</string>
        <string>$x_root/cron-jobs.sh</string>
        <string>exec</string>
        <string>$x_job</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$x_root</string>

EOF
    # A manual job has no calendar: only `launchctl kickstart` starts it.
    [ "$JOB_SCHEDULE" = manual ] || calendar_xml "$JOB_SCHEDULE" || return 1
    cat <<EOF

    <key>RunAtLoad</key>
    <false/>

    <key>StandardOutPath</key>
    <string>$x_log</string>
    <key>StandardErrorPath</key>
    <string>$x_log</string>

    <key>EnvironmentVariables</key>
    <dict>
        <!-- launchd starts jobs from launchd, not from a login shell, so
             ~/.bash_profile is never read and this is the whole PATH a job
             gets. It has to be spelled out here; editing a shell rc file
             does not reach a LaunchAgent. The brew sbin directory was
             missing, which is what made brew-doctor-nightly warn about it
             every night while an interactive "brew doctor" stayed clean.
             \$JOB_PATH is built above from whichever Homebrew prefix this
             machine actually has, so the two entries for the other
             architecture are no longer carried here.
             NB: this heredoc is unquoted, because the template needs
             \$label/\$job/\$ROOT/\$HOME expanded. Backticks expand too — the
             word above used to be in backticks, so rendering a plist ran
             brew doctor and pasted its output into this comment. -->
        <key>PATH</key>
        <string>$x_path</string>
        <key>HOME</key>
        <string>$x_home</string>
        <!-- ExitTimeOut below, so a run keeps its grace inside it. -->
        <key>CRON_JOBS_EXIT_TIMEOUT</key>
        <string>$exit_timeout</string>
        <!-- The config root, always: under a root that is not the default
             one below HOME, exec would otherwise look for the job file in
             an empty folder (sd:2519). -->
        <key>SYSTEM_TOOLS_CONFIG</key>
        <string>$x_config</string>
    </dict>

    <!-- Unset (Standard) throttles the job; lane gates ran ~8x slow (sd:6504). -->
    <key>ProcessType</key>
    <string>Interactive</string>

    <!-- On bootout or shutdown launchd TERMs the runner and KILLs it after
         this. The runner waits the job's grace, then writes its outcome;
         unset (20 s) under a 30 s grace left no outcome at all (sd:7105). -->
    <key>ExitTimeOut</key>
    <integer>$exit_timeout</integer>
</dict>
</plist>
EOF
  } > "$plist.tmp" && mv "$plist.tmp" "$plist" || { rm -f "$plist.tmp"; return 1; }
}

# Records the failure only. The run's report carries it to Reports and Today,
# so nothing is posted or pushed (sd:3454). failures.log gets the first
# failure of a streak and its recovery, not every failing tick: one job filled
# 260 of 1509 lines (sd:13133). logs/.<job>.failing marks an open streak; it
# is written after the line, so a run cut between the two logs the next
# failure again rather than none.
notify_failure() { # job, exit code
  local job="$1" rc="$2" ts
  [ ! -f "$LOG_DIR/.$job.failing" ] || return 0
  ts="$(date '+%Y-%m-%dT%H:%M:%S%z')"
  echo "$ts $job FAILED rc=$rc (log: logs/$job.log)" >> "$FAIL_LOG"
  : > "$LOG_DIR/.$job.failing" || true
}

# The run that ends a streak notify_failure opened. The marker goes after
# the line, so a cut run logs the recovery again rather than none.
notify_recovery() { # job
  local job="$1"
  [ -f "$LOG_DIR/.$job.failing" ] || return 0
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') $job recovered rc=0 (log: logs/$job.log)" >> "$FAIL_LOG"
  rm -f "$LOG_DIR/.$job.failing"
}

# The timeout breaker (sd:6831). A hung volume held build-dispatch to its
# limit for 12.6 hours: every two-minute slot spawned a run that timed out,
# 383 failures.log lines. logs/.<job>.timeouts holds "<count> <epoch>" of
# the timeouts (rc=124) in a row; any other outcome removes it. From the
# third, a slot runs only as a probe, once BREAKER_PROBE_SECONDS have passed
# since the last timeout; the others skip and exit 0. failures.log gets one
# `breaker open` line and no line for a probe's timeout. A daily job never
# waits on it: its next slot is always past the probe time.
BREAKER_AFTER=3
BREAKER_PROBE_SECONDS=1800
BREAKER_COUNT=0
breaker_allows() { # job; sets BREAKER_COUNT
  local count=0 last=0
  read -r count last 2>/dev/null < "$LOG_DIR/.$1.timeouts" || true
  case "$count$last" in ''|*[!0-9]*) return 0 ;; esac
  BREAKER_COUNT="$count"
  [ "$count" -lt "$BREAKER_AFTER" ] || [ "$(($(date +%s) - last))" -ge "$BREAKER_PROBE_SECONDS" ]
}

breaker_record() { # job, exit code; logs the failure unless the breaker is open
  local job="$1" rc="$2" state="$LOG_DIR/.$1.timeouts" count=0 last=0
  if [ "$rc" -ne 124 ]; then
    rm -f "$state"
    if [ "$rc" -eq 0 ]; then notify_recovery "$job"; else notify_failure "$job" "$rc"; fi
    return 0
  fi
  read -r count last 2>/dev/null < "$state" || true
  case "$count" in ''|*[!0-9]*) count=0 ;; esac
  count=$((count + 1))
  echo "$count $(date +%s)" > "$state" || true
  if [ "$count" -le "$BREAKER_AFTER" ]; then
    notify_failure "$job" "$rc"
  fi
  if [ "$count" -eq "$BREAKER_AFTER" ]; then
    echo "$(date '+%Y-%m-%dT%H:%M:%S%z') $job breaker open: $count timeouts in a row; one probe run per ${BREAKER_PROBE_SECONDS}s until one ends otherwise" >> "$FAIL_LOG"
  fi
}

# A failed run's last error line, as a finding in its report: the alert
# said `job exited 1` and no more (sd:14613). Appended after stop_tee, so
# the run's output is all in the log; last_error.py prints nothing on a
# failure of its own, and the run's exit code stays its own.
# Not for a runner job (sd_steps.py runner): its log holds its steps'
# output, with clock times and other jobs' findings, so a quoted line
# opened a new report each run. Each step files its own report; the
# runner's holds its own fixed lines alone (sd:15853).
error_mark() { # job, log offset of this run's own output, exit code
  [ -f "$ROOT/last_error.py" ] || return 0
  case "${JOB_COMMAND:-}" in *sd_steps.py*" runner "*) return 0 ;; esac
  python3 -I "$ROOT/last_error.py" "$1" "$LOG_DIR/$1.log" "$2" "$3" \
    >> "$LOG_DIR/$1.log" 2>/dev/null 8>&- 9>&- || true
}

# The one push a run makes: to the phone, when a failure puts data at risk
# (sd:5997). The report still carries every failure to Today (sd:3454). A run
# that proved its data safe prints `SD_REPORT_ATTENTION: data safe, one step
# failed: <step>`; any other failure is at risk (ruling on sd:6030). Only this
# run's own lines grade it: a lost report starts the report at an older run.
# logs/.<job>.pushed holds it to one push until a run is not at risk; it is
# written after a push that went out, so a failed push is tried again.
push_at_risk() { # job, exit code, log offset of this run's own output, [cause; ]
  local job="$1" rc="$2" cause="${4:-}" pushed="$LOG_DIR/.$1.pushed"
  if [ "$rc" -eq 0 ] || tail -c "+$(($3 + 1))" "$LOG_DIR/$job.log" 2>/dev/null \
      | grep -q '^SD_REPORT_ATTENTION: data safe, one step failed: '; then
    rm -f "$pushed"
    return 0
  fi
  [ ! -f "$pushed" ] || return 0
  # -c and -p: the channels and priority are this job's own choice.
  # ntfy alone and no -b, so exit 0 means the phone push went out: notify.sh
  # counts a banner, or a skipped channel beside one, as delivered.
  # Without the job's lock (fd 8), as tee: a notifier child left behind must
  # not hold the next run off.
  if st_bounded 60 sh "$ROOT/../local-notify/notify.sh" \
      -t "$job failed on $(hostname -s): data at risk" -p high -c ntfy \
      "${cause}exit $rc, and the run did not grade its data safe. Today has the report; log: ~/.local/state/system/cron-jobs/logs/$job.log" \
      >/dev/null 2>&1 8>&- 9>&-; then
    date '+%Y-%m-%dT%H:%M:%S%z' > "$pushed" || true
  else
    echo "[$job] the at-risk push did not go out; the next failing run tries again" >&2
  fi
}

# launchd points a job's stdout at its log (StandardOutPath in the plist); a
# hand-run points it at the terminal, so nothing reached the log. The gap was
# one-sided: notify_failure appends to failures.log on ANY run, while the
# "[job] <ts> done" line that failure_resolved and cmd_watchdog read only ever
# landed in the log under launchd. So a job run by hand could RAISE a failure
# that only the next launchd firing could clear, and still read as stale to the
# watchdog afterwards. A hand-run now mirrors its output into the same log.
#
# A FIFO, not `cmd_exec | tee`: an EXIT trap set inside a pipeline subshell does
# not fire in this shell, and the outcome line cmd_exec owes is written by
# exactly such a trap. This keeps cmd_exec in the main shell, where its trap
# works.
TEE_PID=""
TEE_FIFO=""
start_tee() { # log path
  # Is stdout already this file? Device+inode is the obvious test, but
  # /dev/fd/1 reports the devfs device rather than the file's, so compare
  # inodes. Read through a duplicate on fd 6: inside $( ) fd 1 is the
  # substitution's pipe, and stat'ing that compares the pipe to the log and
  # always disagrees — which duplicated every line of a launchd run.
  # Not isatty: `run` redirected into a file or piped to a pager is still a
  # hand-run and still has to reach the log.
  # Not fd 9, which holds HOME's lock (home_lock).
  exec 6>&1
  tee_fd=$(stat -f '%i' /dev/fd/6 2>/dev/null || true)
  exec 6>&-
  if [ -f "$1" ] && [ -n "$tee_fd" ] &&
     [ "$tee_fd" = "$(stat -f '%i' "$1" 2>/dev/null)" ]; then
    return 0
  fi
  mkdir -p "$(dirname "$1")"
  TEE_FIFO="$1.fifo.$$"
  if ! mkfifo "$TEE_FIFO" 2>/dev/null; then TEE_FIFO=""; return 0; fi
  # Without the job's lock (fd 8): tee is a helper, not the job, and one left
  # blocked after a killed runner would otherwise hold the lock for good.
  tee -a "$1" < "$TEE_FIFO" 8>&- 9>&- &
  TEE_PID=$!
  exec 3>&1 4>&2 > "$TEE_FIFO" 2>&1
}

# Restores the saved descriptors and waits, so the last lines are in the file
# before the process goes away. Called from cmd_exec's EXIT trap, which is what
# a failing job reaches.
#
# Closing the last writer is what hands tee its EOF, and on macOS that wakeup
# is sometimes lost: tee stays blocked in read() on a FIFO no process holds
# open for writing, a second reader of the same FIFO reads EOF at once, and
# the bare `wait` that used to follow never returned (sd:773; about one run in
# three hundred in a local loop under load). Opening and closing the FIFO
# again delivers the EOF. `<>` opens it read-write, which does not block even
# once tee is gone; on `true` and not `:`, whose failed redirection would end
# the shell.
# Bounded, because a reaped tee's pid can be reused; `wait` still follows, so
# a tee that is slow rather than stuck keeps every line.
#
# Read-write and not write-only, and that is the load-bearing half: tee can
# exit between the liveness test above and this open, and a write-only open of
# a FIFO no one is reading blocks until a reader arrives, which is for ever
# here. So `1>` would turn the rare lost wakeup into a certain hang on every
# run whose tee happens to die in that window. `1<>` is also O_RDWR|O_CREAT,
# so on a path that has gone it creates a zero-byte regular file (through a
# symlink, the target) rather than failing; it never truncates one that is
# there. Harmless because TEE_FIFO is always "$LOG_DIR/$job.log.fifo.$$" and
# the `rm -f` below removes whatever the open left.
#
# What the bound does NOT do is bound the hang. If 50 nudges over 5 s fail to
# release tee, control falls through to the `wait` below and the run blocks for
# ever, which is sd:773's own symptom. The nudge makes that much less likely and
# not impossible: measured at sd:773 on one machine, 4 hangs in 3000 runs
# without it against 0 in 3000 with it, and 6 in 2500 against 0 in 2500 in the
# run before that. A `kill "$TEE_PID"` once the bound is spent would trade the
# residual hang for a lost tail; that trade is not made here, because the tail
# is the half of the log an operator reads. The bare `wait` is the only
# unbounded wait I can find in this path, which is an argument from reading it
# rather than a proof.
#
# The loop adds time to a hand-run, and most of it is the one sleep after tee
# has already died. That delta is not a fixed figure: it is the real wall time
# of `sleep 0.1`, which overshoots by an amount that varies with timer behaviour
# and load. One machine, two sessions: +0.165 s at sd:808 (load 5.5-8.6) and
# +0.237 s at the verification of system #357 (load 3.9-5.1, where `sleep 0.1`
# took a median 0.23 s). The sd:808 session, 30 runs of a three-line job per
# variant, three repeats: every loop run did exactly one iteration -- one nudge,
# one sleep, then `kill -0` fails -- at `sleep 0.1` and at `sleep 0.01` alike,
# so tee is gone before even a 0.01 s sleep returns. Per run, the mean of the
# three in that session: no loop 0.043 s; this loop 0.208 s; `sleep 0.01`
# instead 0.083 s; 0.02 s for the first five tries and 0.1 s after, with the
# bound raised to 54, 0.120 s. Testing liveness again straight after the nudge
# saves nothing (0.276 s against 0.272 s, one pair of 30-run sides at another
# load), because tee takes well under a millisecond to be scheduled and exit
# (about 0.1-0.2 ms: with no sleep, `kill -0` failed after 2-4 tries of about
# 45 us each at the #357 verification) and that test comes sooner than that.
# The 0.1 s sleep and the bound of 50 are kept by owner decision (sd:808,
# 2026-09-14). The measured cuts saved 0.085-0.165 s a hand-run in those two
# sessions (sd:808: 0.125 s with `sleep 0.01`, 0.088 s with the bound-54 form
# below; the #357 verification: 0.165 s and 0.085 s), on hand-runs only. The
# alternative, five sleeps of 0.02 s and 49 of 0.1 s with a bound of 54, keeps
# the 5.0 s window by arithmetic only and was not timed against a stuck tee. A
# scheduled job pays none of this -- launchd already has the job's stdout on the
# log, start_tee returns before it makes a FIFO, TEE_PID stays empty and this
# function returns at its first line.
stop_tee() {
  [ -n "$TEE_PID" ] || return 0
  exec 1>&3 2>&4 3>&- 4>&-
  local nudges=0
  while [ "$nudges" -lt 50 ] && kill -0 "$TEE_PID" 2>/dev/null; do
    true 2>/dev/null 1<>"$TEE_FIFO" || true
    nudges=$((nudges + 1))
    sleep 0.1
  done
  wait "$TEE_PID" 2>/dev/null || true
  rm -f "$TEE_FIFO"
  TEE_PID=""; TEE_FIFO=""
}

# Bounded (sd:3292): the job is over and the lock still held, so a hung
# database call held the next slots off for as long as it hung. A timeout or
# failure is logged, returns 1 and leaves the job's exit code alone.
# CRON_JOBS_REPORT_TIMEOUT is the bound in seconds (default 60).
# REPORT_REFUSED is 1 after a call the hub answered with its refusal of a
# run it already filed with other text: the one failure no later call can
# pass. Its exit code is 1, as for a hub that is down, so the words are
# the answer (the pack's reporting.py). A bound that expired, any other
# answer and words that have changed are a failure, which keeps the run.
REPORT_REFUSED=""
# LOG END, which only a replay passes, is the byte the run's own lines stop
# at; without it the report reads to the log's end (sd:16040).
record_run_report() { # job, run identity, start, end, exit, log offset, [log end]
  local report_sd said rc=0
  REPORT_REFUSED=""
  report_sd="${SD_REPORT_BIN:-$(command -v sd 2>/dev/null || true)}"
  said="$(mktemp 2>/dev/null || echo /dev/stderr)"
  if [ -z "$report_sd" ]; then
    rc=1
  else
    st_bounded "${CRON_JOBS_REPORT_TIMEOUT:-60}" \
      "$report_sd" reports ingest "$1" --run-id "$2" \
      --started "$3" --ended "$4" --exit-code "$5" --offset "$6" \
      ${7:+--end "$7"} --log "$LOG_DIR/$1.log" --json >/dev/null 2>"$said" || rc=$?
  fi
  if [ "$said" != /dev/stderr ]; then
    cat "$said" >&2
    [ "$rc" -eq 0 ] || [ "$rc" -eq 124 ] ||
      ! grep -q 'this report identity already has different evidence' "$said" || REPORT_REFUSED=1
    rm -f "$said"
  fi
  [ "$rc" -ne 0 ] || return 0
  echo "[$1] report was not recorded in the workflow database; source remains in $LOG_DIR/$1.log (offset $6, run $2)" >&2
  return 1
}

# A report that did not reach the database carries findings nothing else
# holds: a producer has already moved its baseline or acted (sd:3537). The
# run is kept whole, one line per run (offset, run id, start, end, exit),
# and the next run replays it under its own exit before it starts: an
# offset alone made a later clean run file the failure as healthy
# (sd:8808). A push says so meanwhile. The record is written before the
# push, so a push that hangs or fails cannot lose it.
report_unrecorded() { # job, log offset, run identity, start, end, exit
  local saved=0
  queue_append "$LOG_DIR/.$1.unreported" "$2 $3 $4 $5 $6
" || saved=1
  osascript -e "display notification \"Job '$1': report not recorded. See ~/.local/state/system/cron-jobs/logs/$1.log.\" with title \"cron-jobs report\"" 2>/dev/null || true
  # Optional phone push via ntfy.sh: set NTFY_TOPIC in <config>/cron-jobs/notify.conf.
  local NTFY_TOPIC=""
  # shellcheck source=/dev/null
  [ ! -f "$CONF_DIR/notify.conf" ] || . "$CONF_DIR/notify.conf"
  [ -z "$NTFY_TOPIC" ] || curl -s -m 10 -H "Title: cron-jobs: $1 report not recorded" -H "Priority: high" \
    -d "On $(hostname -s). Log: ~/.local/state/system/cron-jobs/logs/$1.log from byte $2." \
    "https://ntfy.sh/$NTFY_TOPIC" >/dev/null || true
  return "$saved"
}

# Prints a record file's whole lines. A line without its newline is a
# write cut short: `12` of `124` reads as a valid exit code, so it is
# dropped and logged, never ended with a newline.
whole_records() { # file
  local last
  last="$(tail -c 1 "$1")" || return 1
  [ -n "$last" ] || { cat "$1"; return; }
  echo "[$(basename "$1")] dropped a torn retry record: $(tail -n 1 "$1")" >&2
  sed '$d' "$1"
}

# Adds whole lines to the retry queue. The new queue is written aside
# and renamed into place, so a short write or a kill leaves the old one
# whole; a torn last line, from a runner before this, is dropped.
queue_append() { # file, newline-terminated text
  local tmp="$1.tmp"
  [ ! -e "$1" ] || [ -f "$1" ] || return 1
  # A subshell, so its `exit` ends only the copy, not the runner.
  (
    [ ! -s "$1" ] || whole_records "$1" || exit 1
    printf '%s' "$2"
  ) > "$tmp" && mv -f "$tmp" "$1" || { rm -f "$tmp"; return 1; }
}

# This run's retry record, .<job>.reporting.<run>, saved before the run
# prints its outcome line. A runner reads that line as "a record or a
# report holds this step's run" and drops the step's lines (sd_steps.py):
# printed first, a step that stopped before its record lost its finding
# (sd:15853). launchd's KILL during the report's bound leaves the record
# for the next run's replay too. One file per run: an older record the
# replay could not move never shares a name with this run's.
save_run_record() { # job, log offset, run identity, start, end, exit
  local inflight="$LOG_DIR/.$1.reporting.$3"
  if printf '%s %s %s %s %s\n' "$2" "$3" "$4" "$5" "$6" > "$inflight.tmp" \
      && mv -f "$inflight.tmp" "$inflight"; then
    drop_carry "$1"
  else
    rm -f "$inflight.tmp"
  fi
}

# Files this run's report, whose retry record save_run_record wrote.
# .unreported takes the record only once the report fails, and stays
# untouched by a report that lands.
file_run_report() { # job, log offset, run identity, start, end, exit
  if record_run_report "$1" "$3" "$4" "$5" "$6" "$2" \
      || report_unrecorded "$1" "$2" "$3" "$4" "$5" "$6"; then
    rm -f "$LOG_DIR/.$1.reporting.$3"
    drop_carry "$1"
  fi
}

# Files each pending run's report, oldest first, under the lock. The first
# that fails stops the replay and keeps itself and every later line, with
# one exception: a run the hub refuses because it already filed it with
# other text (REPORT_REFUSED). No later call can pass, so that record held
# the log's rotation and every later lost report for good (sd:15853). That
# one line goes, named in the log, and the rest files on.
# Each run files under its own id. The hub grades a failed run by the
# marks after that run's own start line, and it answers a run id it
# already holds with the old result: one report for the whole queue hid
# an older run's finding.
# A run's slice ends where the next pending run starts, the last one's at
# the log's size before this run (sd:16040). An end that is not past the
# run's own offset (a later record that took a bare offset), or is past the
# log (one someone emptied), is not passed: the slice then runs to the
# log's end. Too long a slice files a line too many, too short a one loses
# a finding, and the hub refuses an end past the log on every replay.
# A bare offset, from a runner before sd:8808, leaves the file in
# REPLAY_CARRY.
replay_unrecorded() { # job
  local pending="$LOG_DIR/.$1.unreported" offset run started ended code left="" bare="" used="" size end
  REPLAY_CARRY=""
  # A run killed while it filed its report left its line in its own
  # file. Run ids sort by time, so the glob's order is the runs'; the
  # first that cannot move stops the rest, which keeps that order.
  # Only a whole run id after the prefix is this job's: a job named
  # `<job>.reporting.x` has files under the same glob.
  local inflight name text
  for inflight in "$LOG_DIR/.$1.reporting".*; do
    [ -f "$inflight" ] || continue
    name="${inflight#"$LOG_DIR/.$1.reporting."}"
    # A temp file is a write a kill cut short; under the lock no writer
    # of this job is left.
    case "$name" in *.tmp) ! is_run_id "${name%.tmp}" || rm -f "$inflight"; continue ;; esac
    is_run_id "$name" || continue
    # A failed read moves nothing: its record stays for the next run.
    text="$(whole_records "$inflight")" || break
    [ -n "$text" ] || { rm -f "$inflight"; continue; }
    queue_append "$pending" "$text
" && rm -f "$inflight" || break
  done
  [ -s "$pending" ] || { rm -f "$pending"; return 0; }
  size="$(wc -c 2>/dev/null < "$LOG_DIR/$1.log" | tr -d ' ')" || size=""
  while read -r offset run started ended code; do
    case "$offset" in ''|*[!0-9]*) used=1; continue ;; esac
    [ -n "$run" ] || { REPLAY_CARRY="$offset"; bare="$bare$offset
"; continue; }
    # A partial record, cut short by a runner before whole-queue writes,
    # is refused by ingest and would hold every later run behind it.
    if ! is_run_id "$run" || [ -z "$ended" ] || case "$code" in ''|*[!0-9]*) true ;; *) false ;; esac; then
      echo "[$1] dropped a malformed retry record: $offset $run $started $ended $code" >&2
      used=1; continue
    fi
    if [ -z "$left" ]; then
      end="$(awk -v run="$run" '$2 == run { seen = 1; next } seen && NF == 5 { print $1; exit }' "$pending")" || end=""
      end="${end:-$size}"
      { [ "$end" -gt "$offset" ] && [ "$end" -le "$size" ]; } 2>/dev/null || end=""
      if record_run_report "$1" "$run" "$started" "$ended" "$code" "$offset" "$end"; then
        used=1; continue
      fi
      if [ -n "$REPORT_REFUSED" ]; then
        # To the log itself, not stderr: a hand run attaches the log
        # after this replay, and a runner drops a step's `[<step>] ` lines.
        echo "[$1] dropped the retry record of run $run: the hub already holds its report, with other text" >> "$LOG_DIR/$1.log"
        used=1; continue
      fi
    fi
    left="$left$offset $run $started $ended $code
"
  done < "$pending"
  # read fails on a last line without its newline, so the loop never
  # files it; a torn record is dropped, not left for an append to end.
  if [ -n "$offset$run" ]; then
    echo "[$1] dropped a torn retry record: $offset $run $started $ended $code" >&2
    used=1
  fi
  # Rewrite only when a line was filed or skipped as malformed, through a
  # temp file renamed over the record: a failed write keeps the old record
  # whole, and its filed runs replay again, which ingest folds by run id.
  # A bare offset stays until this run's report takes it (drop_carry).
  [ -n "$used" ] || return 0
  if [ -z "$bare$left" ]; then rm -f "$pending"; return 0; fi
  { printf '%s' "$bare$left" > "$pending.tmp" && mv -f "$pending.tmp" "$pending"; } || rm -f "$pending.tmp"
}

# After this run's report is filed, or recorded as a full line that holds
# the carried offset, the bare offset it carried is no longer needed.
drop_carry() { # job
  local pending="$LOG_DIR/.$1.unreported" keep
  [ -n "$REPLAY_CARRY" ] && [ -f "$pending" ] || return 0
  REPLAY_CARRY=""
  # grep exits 1 for no full line; any other failure keeps the queue.
  keep="$(whole_records "$pending")" || return 0
  keep="$(printf '%s\n' "$keep" | grep ' ')" || [ $? -eq 1 ] || return 0
  if [ -z "$keep" ]; then rm -f "$pending"; return 0; fi
  { printf '%s\n' "$keep" > "$pending.tmp" && mv -f "$pending.tmp" "$pending"; } || rm -f "$pending.tmp"
}

# launchd KILLs the runner ExitTimeOut seconds after its TERM, a value the
# plist fixed at install, while the grace is read from the job file at each
# run: a grace raised since install is cut to fit, until a reinstall. Only
# the shutdown wait (stop_workload) is cut: after JOB_TIMEOUT no launchd
# KILL comes, so perl keeps the job's own grace.
# A plist from before ExitTimeOut has launchd's 20 s and no budget key;
# launchd names the run by its label (XPC_SERVICE_NAME), and the grace
# keeps the 10 s that plist was rendered for. A hand run is not capped.
LEGACY_GRACE=10
SHUTDOWN_GRACE=""
keep_grace_in_plist() { # job
  local budget cap
  SHUTDOWN_GRACE="$JOB_GRACE"
  if budget="$(decimal "$INSTALLED_EXIT_TIMEOUT" 999999999)"; then
    cap=$((budget > EXIT_REPORT_ROOM ? budget - EXIT_REPORT_ROOM : 0))
  elif [ "${XPC_SERVICE_NAME:-}" = "$(label_for "$1")" ]; then
    budget=20 cap="$LEGACY_GRACE"
  else
    return 0
  fi
  [ "$JOB_GRACE" -gt "$cap" ] || return 0
  echo "[$1] $(date '+%Y-%m-%dT%H:%M:%S%z') shutdown grace ${JOB_GRACE}s cut to ${cap}s: the installed plist's ExitTimeOut is ${budget}s; reinstall the job"
  SHUTDOWN_GRACE="$cap"
}

# A skip taken under the lock: the run itself does not happen, but the
# reports earlier runs could not file still go, before the skip line, as a
# run's replay goes before its first line; no skip may hold them back
# (sd:12279, sd:12320). A bare offset stays for the next run. Exits 0.
skip_run() { # job, reason
  replay_unrecorded "$1"
  echo "[$1] $(date '+%Y-%m-%dT%H:%M:%S%z') skipped: $2" >&2
  exit 0
}

# The outcome line every run that started owes its log. cmd_exec writes "done"
# or "FAILED rc=N" itself on the paths that reach the end; an earlier exit
# reaches none of them. An unreadable JOB_DIR under `set -e`, a sourced env.sh
# that exits, a signal: each one left the log ending in "starting", and
# `last_outcome` answered with the PREVIOUS run's line. `status` then called a
# job healthy that had just died. That was survivable while launchd's counter
# was a second opinion; sd:1201 removed it for cron labels, so the log is now
# the only record and it has to be complete.
#
# Set while a run owns the log and owes it an outcome; cleared by whoever
# writes one. Global, not `local` to cmd_exec: a trap that fires on the way
# out of the shell cannot read a function's locals. EXEC_STARTED is the run's
# start, which the stamp's end is written beside, for the same reason.
# EXEC_RUN and EXEC_OFFSET are the run report's identity and log offset.
EXEC_JOB=""
EXEC_STARTED=""
EXEC_RUN=""
EXEC_OFFSET=0
EXEC_OWN_OFFSET=0
# Set while a run owes an outcome but has not started its workload: what
# fails then touched no data (sd:14085).
EXEC_PRESTART=""
# Set once this run printed its `starting` line.
EXEC_START_LOGGED=""

# A step that failed before the workload started grades the run's data
# safe, once, so push_at_risk pages no phone for a job file to fix
# (sd:14085 lane review). Clears EXEC_PRESTART. The pack's ingest reads
# only the marks after the run's one `starting` line (reporting._grade)
# and files a run with none at risk, so a run refused before that line
# prints one first.
prestart_safe() { # step
  [ -n "$EXEC_PRESTART" ] || return 0
  EXEC_PRESTART=""
  [ -n "$EXEC_START_LOGGED" ] \
    || echo "[$EXEC_JOB] $(date '+%Y-%m-%dT%H:%M:%S%z') starting (refused: $1)"
  echo "SD_REPORT_ATTENTION: data safe, one step failed: $1, before the job started"
}

# The job's lock is a kernel `flock` on `logs/.<job>.flock`, taken on fd 8
# (sd:1251). The kernel releases it when the last process holding the file
# open exits, however it exits, so a killed run leaves no stale lock to judge
# and nothing to reclaim. The workload inherits fd 8, so the lock stays held
# while `bash -c` or claude outlives a runner killed alone; a run that ends
# releases it (LOCK_RELEASE, sd:15435). A lock directory
# with a pid in it needed a liveness guess and a remove-and-retake that two
# runs could both win. Perl, because macOS ships no flock(1); `>&=` locks the
# shell's own open file, so the lock outlives the perl that took it.
# CRON_JOBS_LOCK_FD names fd 9 for home_lock alone; one from the
# environment would move every fd 8 lock.
unset CRON_JOBS_LOCK_FD
# shellcheck disable=SC2016 # perl source, expanded by perl
LOCK_TAKE='use Fcntl ":flock"; open(my $fh, ">&=", $ENV{CRON_JOBS_LOCK_FD} || 8) or exit 2; flock($fh, LOCK_EX|LOCK_NB) or exit 1; if (@ARGV) { my @held = stat($fh); my @named = stat($ARGV[0]); exit 3 unless @held && @named && $held[0] == $named[0] && $held[1] == $named[1]; } exit 0'
# Takes the lock on file $1, already open on fd 8. LOCK_TAKE, given the
# path, exits 3 when the path no longer names the file it locked: the
# move of logs/ parked or moved it between the open and the lock
# (sd:13544), and a lock no later run looks at excludes nothing. So the
# path is opened again, which lets the other go, and taken once more.
# A lock in the checkout's logs/, where a run the move made wait writes,
# is taken under MOVE_GATE, the mover's own lock: a mover that listed the
# locks before this one existed would park it and this run's log. With
# the gate held no mover runs, and the next finds this lock held.
take_lock() { # lock file
  local rc=0 tries=0 gated=""
  case "$1" in
    "$ROOT/logs/"*)
      # No helper, no mover from this checkout: nothing to exclude.
      if [ ! -L "$ROOT/logs" ] && [ -f "$ROOT/logs_move.py" ] && [ -f "$ROOT/../lib/runtime_move.py" ]; then
        mkdir -p "${MOVE_GATE%/*}" && exec 6>>"$MOVE_GATE" || return 2
        perl -e "$GATE_TAKE" || { exec 6>&-; return 2; }
        gated=1
      fi ;;
  esac
  while [ "$tries" -lt 3 ]; do
    tries=$((tries + 1))
    rc=0
    perl -e "$LOCK_TAKE" "$1" || rc=$?
    [ "$rc" -eq 3 ] || break
    exec 8>>"$1" || { rc=2; break; }
  done
  [ -z "$gated" ] || exec 6>&-
  [ "$rc" -eq 0 ] || return "$rc"
  home_lock "$1"
}
# A lock in a moving checkout's logs/ (logs_move.py beside it, under
# HOME) is not the only one: a run that started after the move holds
# HOME's. So such a lock comes with HOME's, on fd 9, or a hand rerun
# while the move waits, or an install through a legacy plist naming
# logs/, missed a run in progress (sd:13917). Never moved: the move
# parks logs/' copy of an entry in both, never HOME's.
home_lock() { # lock file, held on fd 8
  local dir="${1%/*}" rc=0
  [ "$dir" != "$LOG_HOME" ] && [ ! -L "$dir" ] && [ -f "$dir/../logs_move.py" ] || return 0
  case "$dir/" in
    "${HOME%/}"/?*) [ -n "${HOME%/}" ] || return 0 ;;
    *) return 0 ;;
  esac
  mkdir -p "$LOG_HOME" && exec 9>>"$LOG_HOME/${1##*/}" || return 2
  CRON_JOBS_LOCK_FD=9 perl -e "$LOCK_TAKE" || rc=$?
  [ "$rc" -eq 0 ] || exec 9>&-
  return "$rc"
}
GATE_TAKE='use Fcntl ":flock"; open(my $fh, ">&=", 6) or exit 2; $SIG{ALRM} = sub { exit 1 }; alarm 120; flock($fh, LOCK_EX) or exit 1; exit 0'
# The install lock on fd 7 waits, bounded: installs and uninstalls are short.
INSTALL_LOCK_TAKE='use Fcntl ":flock"; open(my $fh, ">&=", 7) or exit 2; $SIG{ALRM} = sub { exit 1 }; alarm 120; flock($fh, LOCK_EX) or exit 1; exit 0'

# Is a run holding this job's lock? Asked by taking it on a fresh open in a
# subshell, which releases it again on exit. Only perl's own "held" (1) is a
# yes: a file it cannot open or a perl that cannot run says nothing, and
# reading that as held would call an abandoned run one in progress.
lock_is_live() { # lock file
  local rc=0
  [ -f "$1" ] && [ -w "$1" ] || return 1
  ( exec 8>>"$1" && perl -e "$LOCK_TAKE" ) 2>/dev/null || rc=$?
  [ "$rc" -eq 1 ]
}

# The job's workload, bounded by its JOB_TIMEOUT (sd:2018). Before this a
# hung run held the lock above for as long as it hung, and every later slot
# logged "skipped: previous run still active" and exited 0 -- hours of
# silence with nothing failing. Perl, for the reason the lock uses it: macOS
# ships no timeout(1).
#
# The workload runs in a process group of its own, so the limit ends all of
# it: a `bash -c` whose children run on, or claude's MCP servers, would
# otherwise keep the lock after their shell was killed. TERM first, then KILL
# for whatever is left after the grace period, and exit 124, the code GNU
# timeout uses. The lines go to stderr, which is the log, and never into the
# reply file a JOB_RESULT_OK run sends stdout to.
#
# A group of its own also leaves the group launchd signals on `bootout`, and
# a terminal's ^C. So perl passes INT, TERM and HUP on to the job's group and
# waits for it as before. A SIGKILL to perl itself cannot be passed on: the
# job then runs on, holding the lock, as it did before this.
#
# Perl closes its copy of the lock (fd 8) once the job has its own: it is a
# helper, like tee, and the job alone decides how long the lock is held.
#
# A terminal on stdin is swapped for /dev/null: a background group that reads
# it is stopped, and a hand-run would hang where a scheduled one, whose stdin
# is /dev/null already, does not.
#
# The job shares the log's open file with the runner, and claude leaves it
# O_NONBLOCK. With tee behind, the next write then got EAGAIN: `cat` cut a
# long reply, and `set -e` failed a good run (sd:14355). So whoever writes
# to the log after a job started clears the flag first: perl before its own
# lines, unblock_log for the shell.
#
# Such a write can then wait on a stuck tee for ever, so none stands before
# a step that ends the job (sd:14355 review): perl keeps its timeout lines,
# each with the time it was made, and writes them once the group is ended;
# exec_exit stops the job before it logs the interruption.
# shellcheck disable=SC2016 # perl source, expanded by perl
UNBLOCK_LOG='use Fcntl ();
sub unblock_log {
  for my $fh (*STDOUT, *STDERR) {
    my $flags = fcntl($fh, Fcntl::F_GETFL(), 0) or next;
    fcntl($fh, Fcntl::F_SETFL(), $flags & ~Fcntl::O_NONBLOCK()) if $flags & Fcntl::O_NONBLOCK();
  }
}'
unblock_log() { perl -e "$UNBLOCK_LOG unblock_log();" || true; }
# shellcheck disable=SC2016 # perl source, expanded by perl
RUN_BOUNDED="$UNBLOCK_LOG"'
use strict; use POSIX (); use Time::HiRes ();
my ($job, $limit, $grace, @cmd) = @ARGV;
sub log_line { sprintf "[%s] %s %s\n", $job, POSIX::strftime("%Y-%m-%dT%H:%M:%S%z", localtime), $_[0] }
sub say_log { unblock_log(); print STDERR log_line($_[0]) }
my $pid = fork;
defined $pid or do { say_log("cannot start the job: $!"); exit 1 };
if (!$pid) {
  # A denied setpgid (sd:7901) leaves the job in the runner group, where no
  # signal reaches what it forks: refuse before the exec, exit 125. Only the
  # job sets its group: a runner setpgrp raced it into EPERM.
  setpgrp(0, 0) or do {
    say_log("process group denied ($!); the job limit needs its own process group, nothing was run");
    POSIX::_exit(125);
  };
  open(STDIN, "<", "/dev/null") if -t STDIN;
  exec { $cmd[0] } @cmd;
  say_log("cannot run $cmd[0]: $!");
  POSIX::_exit(127);
}
POSIX::close(8);
# The limit is armed at once, as an exec can stall. Until its setpgrp the
# job has no group and has forked nothing: a signal finding no group goes
# to the job itself.
# Once reaped, the PID may be another process: only the group is signalled.
my $reaped = 0;
sub reap { my $got = waitpid($pid, $_[0]); $reaped = 1 if $got == $pid; $got }
sub hit { kill($_[0], -$pid) or $reaped or kill($_[0], $pid) }
for my $sig (qw(INT TERM HUP)) { $SIG{$sig} = sub { hit($sig) } }
my $status;
eval {
  local $SIG{ALRM} = sub { die "limit\n" };
  alarm $limit;
  $status = $? if reap(0) == $pid;
  alarm 0;
};
if (defined $status) { exit($status & 127 ? 128 + ($status & 127) : $status >> 8) }
my @late = log_line("timed out after ${limit}s (JOB_TIMEOUT); sending TERM to process group $pid");
# What hung: each process of the group, before TERM changes it (sd:5064).
my @tree;
if (open(my $ps, "-|", "ps", "-A", "-o", "pid=,ppid=,pgid=,etime=,command=")) {
  chomp(my @all = <$ps>);
  close $ps;
  @tree = grep { (split " ", $_)[2] == $pid } @all;
}
push @late, @tree ? map { "  " . substr(join(" ", split(" ", $_, 5)), 0, 300) . "\n" }
                        "PID PPID PGID ELAPSED COMMAND", @tree
                  : log_line("process tree of group $pid unknown: ps listed none of it");
hit("TERM");
my $end = Time::HiRes::time() + $grace;
while (1) {
  # Reap first: an unreaped zombie leader answers the group probe on Linux.
  my $running = reap(POSIX::WNOHANG()) == 0;
  last unless kill(0, -$pid) or $running;
  if (Time::HiRes::time() >= $end) {
    push @late, log_line("process group $pid still running ${grace}s after TERM; sending KILL");
    hit("KILL");
    last;
  }
  Time::HiRes::sleep(0.1);
}
reap(0);
unblock_log();
print STDERR @late;
exit 124;'

# Runs a command under the job's limit. 0 sets no limit; it still runs
# under perl, so a runner a signal ended can stop it (stop_workload).
#
# EXEC_IN_JOB is set while the runner waits on the workload (sd:7105). The
# wait sits in an `||` list, so `set -e` cannot end the runner there: an exit
# that finds it set is a signal to the runner itself, such as launchd's TERM
# at shutdown or bootout, or a HUP. Bash runs the EXIT trap then with `$?`
# 0. A TERM trap would tell the signal apart, but bash defers a trap until
# the foreground child exits, and the job then runs on until launchd's
# SIGKILL leaves no outcome at all. An INT to the runner alone does not end
# it: bash waits for the job and goes on.
# Seconds a job's folder gets to answer its first read (folder_ready.py).
# The recorded stalls outlasted 60 s (sd:16059).
FOLDER_BOUND=300
# Seconds the look for an open access dialog gets after that (sd:16926).
DIALOG_BOUND=10
EXEC_IN_JOB=""
INTERRUPTED="interrupted by a signal to the runner (shutdown, unload or ^C)"
run_bounded() { # job, seconds, command...
  local job="$1" limit="$2" rc=0
  shift 2
  EXEC_IN_JOB=1
  perl -e "$RUN_BOUNDED" "$job" "$limit" "$JOB_GRACE" "$@" || rc=$?
  EXEC_IN_JOB=""
  unblock_log
  return "$rc"
}

# The workload of a runner a signal ended (sd:7105). Left alone it ran on
# with nobody to report how it ended. TERM to the perl of run_bounded, which
# passes it on to the job's group, and wait the grace period for it; a job
# still running then is named in the log. The perl is a zombie once it
# exits, as this shell is in its trap and reaps nothing, so `ps` and not
# `kill -0` tells whether it is gone. The wait ends on the clock, not a
# count of polls: under load each poll ran long, and a 10 s grace took 15 s
# of launchd's 20 s ExitTimeOut (sd:10299). The +1 keeps a whole grace
# despite date's one-second steps; ExitTimeOut leaves room past it.
stop_workload() { # job
  local pid end grace="${SHUTDOWN_GRACE:-$JOB_GRACE}"
  pid="$(pgrep -P "$$" -x perl 2>/dev/null | head -n 1)" || true
  [ -n "$pid" ] || return 0
  kill -TERM "$pid" 2>/dev/null || true
  end=$(($(date +%s) + grace + 1))
  while [ "$(date +%s)" -lt "$end" ]; do
    case "$(ps -o stat= -p "$pid" 2>/dev/null)" in '' | Z*) return 0 ;; esac
    sleep 0.1
  done
  unblock_log
  echo "[$1] $(date '+%Y-%m-%dT%H:%M:%S%z') the job still runs ${grace}s after TERM (perl pid $pid); its end goes unreported"
  return 1
}

# The run's end releases its locks (sd:15435). The workload inherits fd 8
# and 9, so a daemon it started (1Password's op) held them after the run,
# and every later run skipped and every reinstall refused until it exited.
# LOCK_UN releases the open file itself, in every process that holds it.
# A workload stop_workload could not end keeps them: it still runs.
# shellcheck disable=SC2016 # perl source, expanded by perl
LOCK_RELEASE='use Fcntl ":flock"; for my $fd (8, 9) { open(my $fh, ">&=", $fd) or next; flock($fh, LOCK_UN) }'

exec_exit() {
  local code=$? owed="$EXEC_JOB" keep_lock="" ended=""
  if [ -n "$EXEC_JOB" ]; then
    # A run that still owes an outcome here did not reach the end of
    # `cmd_exec`, so it failed whatever the shell's status happens to be. The
    # record carries that code now, and `FAILED rc=0` beside a recorded 0
    # would be the log and the record disagreeing about the same run -- which
    # is the class of defect the record exists to end.
    [ "$code" -ne 0 ] || code=1
    # A signal ended the runner mid-job (sd:7105). The cause is named in the
    # log, the report and the push; the grade stays the job's own: at risk
    # unless it already logged its data-safe line (ruling on sd:6030).
    if [ -n "$EXEC_IN_JOB" ]; then
      stop_workload "$EXEC_JOB" || keep_lock=1
      unblock_log
      echo "[$EXEC_JOB] $(date '+%Y-%m-%dT%H:%M:%S%z') $INTERRUPTED"
      echo "SD_REPORT_ATTENTION: $INTERRUPTED"
    fi
    prestart_safe "job setup"
    ended="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    save_run_record "$owed" "$EXEC_OFFSET" "$EXEC_RUN" "$EXEC_STARTED" "$ended" "$code"
    echo "[$EXEC_JOB] $(date '+%Y-%m-%dT%H:%M:%S%z') FAILED rc=$code"
    notify_failure "$EXEC_JOB" "$code" || true
    record_outcome "$EXEC_JOB" "$code"
    EXEC_JOB=""
  fi
  stop_tee
  [ -z "$owed" ] || error_mark "$owed" "$EXEC_OWN_OFFSET" "$code"
  # The report, once: the normal end clears EXEC_JOB before it files its own.
  [ -z "$owed" ] || file_run_report "$owed" "$EXEC_OFFSET" "$EXEC_RUN" "$EXEC_STARTED" "$ended" "$code"
  [ -z "$owed" ] || push_at_risk "$owed" "$code" "$EXEC_OWN_OFFSET" \
    "${EXEC_IN_JOB:+$INTERRUPTED; }" || true
  [ -n "$keep_lock" ] || perl -e "$LOCK_RELEASE" 2>/dev/null || true
}

# launchd's own fields for a job, one `name = value` a line. launchd prints
# them one tab in; an argument or an environment value sits in a block, and
# may itself read `state = ` or `runs = ` (sd:16004).
launchd_fields() { # job
  launchctl print "$DOMAIN/$(label_for "$1")" 2>/dev/null | awk '
    /^\t[^\t].* = [{]$/ { block = 1 }
    /^\t[}]$/ { block = 0 }
    !block && /^\t(state|job state|last exit code|runs) = / { print substr($0, 2) }'
}

# launchd's own spawn counter for a job, or "" when launchd does not hold the
# label at all. It counts a run from the moment launchd spawns it, so a run
# reading this sees itself counted -- which is the whole reason the comparison
# below works, and it was measured rather than assumed: a probe agent
# kickstarted three times wrote `runs = 1`, `runs = 2`, `runs = 3` from inside
# its own three runs.
launchd_runs() { # job
  launchd_fields "$1" | sed -n 's/^runs = *//p'
}

# launchd's verdict on the last run it spawned of this label, verbatim. It is
# a number for a run that exited, and `(never exited)` for a label that has
# been bootstrapped and not yet spawned -- measured here rather than assumed:
# a probe agent bootstrapped and never kickstarted printed
# `runs = 0` with `last exit code = (never exited)`, and printed it again
# after `bootout` plus `bootstrap` reset the counter of a label that had
# already exited 7. Empty when launchd does not hold the label at all.
launchd_last_exit() { # job
  launchd_fields "$1" | sed -n 's/^last exit code = *//p'
}

# Does launchd report a failed run? Only a plain zero and launchd's own
# non-answers are read as "no failure"; anything else counts, including a
# form this has not seen. That is the safe direction for this file: launchd's
# failure is what stands unless something proves a later success, so an
# unparsed value must not become a silent pass.
launchd_failed() { # job
  case "$(launchd_last_exit "$1")" in
    '' | 0 | '('* ) return 1 ;;
    *) return 0 ;;
  esac
}

# The launchd lifetime this job's counter belongs to. `runs` restarts at 1
# whenever the label is bootstrapped again: a reboot does it to every label,
# and `launchctl bootout` followed by `bootstrap` does it to one of them
# without rebooting anything. The number alone therefore cannot tell this
# lifetime's first run from the last one's.
#
# The resource coalition the label's processes are placed in does move, and
# exactly there. Measured, not assumed: three kickstarts of a probe agent read
# `runs = 1`, `3`, `5` with the same coalition ID 85948, while a bootout and
# bootstrap of that label read `runs = 1` under 85942 and then `runs = 1`
# under 85944. The ID changes when and only when the counter restarts.
#
# It is not an identity on its own, and the seventh round of the #486 review
# is where that showed. The id is a boot-local counter: it restarts low at
# every boot, so a label bootstrapped after a reboot can be handed the id a
# record written before that reboot already names, and a stale success then
# matches a fresh startup failure on both fields. Measured here rather than
# assumed: daemons bootstrapped at boot carry ids 329 and 339 while a label
# loaded four days into the same uptime carries 16294. `boot_token` below
# separates the boots this id cannot, and the record carries both.
#
# `launchctl print` names two coalitions, `resource` first and `jetsam` after
# it, each an `ID = ...` line inside its own block. This takes the first `ID`
# after the `resource coalition` header and stops there, so the jetsam block
# below it is never the one read.
launchd_lifetime() { # job
  launchctl print "$DOMAIN/$(label_for "$1")" 2>/dev/null | awk '
    /resource coalition/ { in_resource = 1; next }
    in_resource && /ID = / { sub(/.*ID = */, ""); sub(/[^0-9].*/, ""); print; exit }'
}

# The boot the coalition id was counted in. Neither token is an identity by
# itself: boot time does not move when one label is reloaded by hand, and the
# coalition id repeats across boots because it counts from near zero at each
# of them. Together they do -- a reload changes the id, a reboot changes both
# -- so the record holds the pair and a match needs both.
boot_token() {
  # `[^u]sec`, because the line carries `usec` as well and a greedy `.*`
  # otherwise walks past `sec` to it and reads the microseconds.
  sysctl -n kern.boottime 2>/dev/null | sed -n 's/.*[^u]sec = *\([0-9][0-9]*\).*/\1/p'
}

# Has launchd bootstrapped this label and not yet spawned it? launchd reports
# that state explicitly, and this is the eleventh round of the #486 review:
# `(never exited)` is not a verdict, it is launchd saying it has no verdict,
# and a job it has never run owes no outcome yet. Reported as a failure, a
# newly installed job was a finding every night until its first slot -- weeks
# for a monthly job -- with nothing anyone could act on.
#
# Both readings of the one state are required. `runs = 0` and
# `last exit code = (never exited)` were measured together on this machine, on
# a probe label bootstrapped and never kickstarted, and again after `bootout`
# plus `bootstrap` reset a label that had already exited 7. Requiring both
# keeps this away from the case it must not touch: a label launchd does not
# hold at all prints neither field, and an installed job whose plist is not
# loaded stays reported, which is round 3's rule and health-check's own
# separate finding.
launchd_never_spawned() { # job
  [ "$(launchd_runs "$1")" = "0" ] || return 1
  case "$(launchd_last_exit "$1")" in
    '('*) return 0 ;;
  esac
  return 1
}

# Is launchd running this job at this moment? `state = running` is that field;
# `job state = running|exited` a few lines further down is a different one, and
# the anchor separates them.
launchd_is_running() { # job
  [ "$(launchd_fields "$1" | sed -n 's/^state = *//p')" = "running" ]
}

# The record a completed run writes beside its log: the outcome of that run,
# together with the identity of the run it was.
#
# The outcome is IN the record, and that is the ninth round of the #486
# review. Until it was, the record carried the run's identity and `status`
# re-derived the outcome by parsing the log text with an anchored pattern --
# two independent readings of one run, which disagree the moment the job's own
# output does not end in a newline. `JOB_COMMAND='printf error; exit 7'`
# writes `error[demo] ... FAILED rc=7`, the anchor does not match it, and the
# identity fields still advanced, so a stale `done` read as this run's
# outcome. A run knows its own exit code; it writes that down, and where
# launchd holds the label nothing parses log text to decide pass or fail any
# more. The log decides only at step 5 of `job_is_broken`'s ladder.
#
# Nothing is written at spawn, and that is the sixth round's correction read
# the other way round. A start is not a completion: recording one made a run
# that was killed afterwards indistinguishable from one that finished, and a
# probe SIGKILLed mid-run read `status_exit=0` beside a `done` from the run
# before it. The reader below stops comparing a job that is running instead,
# which needs no record to say so.
#
# `exit=` is always written; the three identity fields are written when
# launchd can supply them and left out when it cannot. That is the tenth
# round of the #486 review, and it follows from the ninth. Until it landed,
# an identity that could not be read aborted the write, which was right while
# the record's whole job was to name a launchd run -- and wrong the moment the
# record became the outcome itself. launchd holds no coalition for a label it
# has bootstrapped and not yet spawned, which is every label after a reboot
# or a `bootstrap`, so a run by hand in that window recorded NOTHING and the
# previous lifetime's record answered for it. Both directions bit: a manual
# failure after a recorded success read `exec_exit=7 status_exit=0`, and a
# manual success after a recorded failure read `exec_exit=0 status_exit=1`,
# so a hand-run recovery could not clear a finding until the next scheduled
# run. Every completed run has an outcome; only some have a launchd identity.
#
# The identity is all or nothing, because it is checked all or nothing: a
# record naming two of the three fields can supersede launchd's verdict no
# more than one naming none of them, and writing a part of it would only
# suggest otherwise.
#
# One `key=value` per line, because the fields are read back together and a
# fifth one added later must not change how these parse. A record with `exit=`
# and no identity is NOT a format of its own -- it is this format with fields
# absent, and every reader treats an absent field as absent rather than as a
# different file. A file written before `exit=` existed -- the bare number
# this began as, the `runs=`/`boot=` pair after it, the `runs=`/`lifetime=`
# pair after that, or the three-field record -- carries no outcome at all and
# reads as no record. That is the SILENT direction, not the reporting one: no
# record means no opinion, and launchd's own evidence decides.
#
# The record is written to a temp file and renamed over the old one, so a
# reader sees the previous record or this one, never a part of either (sd:1265).
# The attempt marker goes only once the rename succeeded: a run that could not
# record its outcome still owes one, and the marker withdraws the earlier
# record's claim instead of letting it answer for this run.
record_outcome() { # job, exit code
  local seen lifetime boot record
  record_stamp "$1" "$EXEC_STARTED" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$2"
  seen="$(launchd_runs "$1")"
  lifetime="$(launchd_lifetime "$1")"
  boot="$(boot_token)"
  record="$LOG_DIR/.$1.runs"
  if [ -n "$seen" ] && [ -n "$lifetime" ] && [ -n "$boot" ]; then
    printf 'exit=%s\nruns=%s\nlifetime=%s\nboot=%s\n' "$2" "$seen" "$lifetime" "$boot" \
      > "$record.tmp" 2>/dev/null || return 0
  else
    printf 'exit=%s\n' "$2" > "$record.tmp" 2>/dev/null || return 0
  fi
  mv -f "$record.tmp" "$record" 2>/dev/null || return 0
  # The run owed an outcome and has now written one, so it owes nothing.
  rm -f "$LOG_DIR/.$1.attempt" 2>/dev/null || true
}

# An invocation that started and has not finished. Written before the command
# runs and removed by `record_outcome`, which every path that finishes calls,
# including the EXIT trap that catches a failure. What survives it is a run
# no trap could catch: SIGKILL, a power cut, a panic.
#
# This exists because launchd's identity cannot see a hand run. `runs` does
# not move for one, so two successive hand runs carry the same identity and
# the first one's record keeps proving it is "the run launchd last spawned"
# after a second one died without writing. A file the second run created and
# could not remove is the only evidence that there WAS a second run.
record_attempt() { # job
  boot_token > "$LOG_DIR/.$1.attempt" 2>/dev/null || true
}

# The run's times, for readers that want when a job last ran (sd:2210):
# launchd keeps no run time, and a log's write time is not one. `started=` is
# written when the run takes its lock, and `ended=` and `exit=` join it when
# the run records an outcome, so a start with no end is a run in progress or
# one no trap saw end. UTC, written to a temp file and renamed into place. A
# stamp that cannot be written costs the run nothing: `status` reads no time.
record_stamp() { # job, started, [ended, exit]
  local stamp="$LOG_DIR/.$1.stamp"
  {
    printf 'started=%s\n' "$2"
    [ -z "${3:-}" ] || printf 'ended=%s\nexit=%s\n' "$3" "$4"
  } > "$stamp.tmp" 2>/dev/null || return 0
  mv -f "$stamp.tmp" "$stamp" 2>/dev/null || return 0
}

# The marker carries the boot it was written in, and a marker from an earlier
# boot is debris rather than an unfinished run: the process that owed the
# outcome is gone and nothing will ever write it. It costs nothing to ignore,
# because a reboot moves `boot_token` and the record's own identity stops
# matching at the same moment.
# Whether folder $1, a checkout's logs/, holds an entry of job $2's
# unit: a name whose first dot-separated part is the job's. logs_move.py
# keeps or moves a unit whole, as a job name may hold dots and no parse
# tells `a.b`'s file from a kind of `a`'s (sd:14065 review). A glob,
# not ls, as for holds_files.
unit_waits_in() { # folder, job
  local unit="${2%%.*}" e
  for e in "$1/$unit".* "$1/.$unit".*; do
    if [ -e "$e" ] || [ -L "$e" ]; then return 0; fi
  done
  return 1
}

# The folder that holds a job's files, for a reader that is not the
# job's own run (status, watchdog, logs). A unit a run held at the move
# keeps every file in the checkout's logs/ until they can move
# (sd:14065). A run reads where it writes: LOG_DIR, set once at its
# start, never a folder an entry arriving mid-run would switch it to.
job_files_dir() { # job
  if [ "$LOG_DIR" != "$ROOT/logs" ] && [ "$1" != "$move_job" ] && unit_waits_in "$ROOT/logs" "$1"; then
    printf '%s\n' "$ROOT/logs"
  else
    printf '%s\n' "$LOG_DIR"
  fi
}

attempt_is_dangling() { # job
  set -- "$(cat "$(job_files_dir "$1")/.$1.attempt" 2>/dev/null)"
  [ -n "$1" ] || return 1
  [ "$1" = "$(boot_token)" ] || return 1
  return 0
}

recorded_field() { # job, key
  sed -n "s/^$2=//p" "$(job_files_dir "$1")/.$1.runs" 2>/dev/null | tail -1
}

# The exit code of the run launchd last spawned, when the record proves the
# record IS that run. Prints nothing otherwise, and printing nothing is the
# whole point: it is the absence of evidence, and the caller turns that into
# silence rather than into a verdict of its own.
#
# The three identity fields are what "is that run" means, and each closes a
# hole the others leave. `runs` is launchd's own spawn counter, which it
# increments at spawn -- measured, not assumed: a probe agent kickstarted
# three times read `runs = 1`, `2`, `3` from inside its own three runs -- so a
# counter ahead of the recorded number is a run that recorded nothing. The
# test is equality, not "not behind": a counter BEHIND the record is a record
# from a lifetime the tokens failed to separate, and that is not this run
# either.
#
# A hand run is why the counting works both ways. `run` and `exec` from a
# shell never reach launchd, so they leave `runs` untouched and record the
# number the previous scheduled run already had. The re-run that fixed a job
# therefore records launchd's current count with its own exit code, which is
# sd:1201's whole complaint and the one thing that may retire launchd's
# failure.
#
# The coalition id changes on every bootstrap, including a reload inside one
# boot, which boot time cannot see. The boot token changes on every reboot,
# including the one that hands a fresh label a coalition id a pre-reboot
# record already names, which the id cannot see. Either alone leaves a class
# of stale success accepted; the pair leaves none.
#
# A lifetime launchd has spawned nothing in answers nothing. `runs = 0` is a
# label bootstrapped and not yet fired -- every label, for a while, after
# every reboot -- and launchd prints no coalition block and
# `last exit code = (never exited)` for it. There is no run here to be the
# record's, and no launchd verdict either.
current_run_exit() { # job
  local job="$1" now lifetime boot code
  now="$(launchd_runs "$job")"
  [ -n "$now" ] && [ "$now" != "0" ] || return 0
  [ "$now" = "$(recorded_field "$job" runs)" ] || return 0
  lifetime="$(launchd_lifetime "$job")"
  boot="$(boot_token)"
  [ -n "$lifetime" ] && [ -n "$boot" ] || return 0
  [ "$lifetime" = "$(recorded_field "$job" lifetime)" ] || return 0
  [ "$boot" = "$(recorded_field "$job" boot)" ] || return 0
  code="$(recorded_field "$job" exit)"
  [ -n "$code" ] || return 0
  printf '%s\n' "$code"
}

# Is this job broken? Prints the evidence for the answer it gives.
#
# launchd's failure stands by default, and this is the ninth round of the #486
# review turning the question the right way up. Every round before it asked
# when launchd's non-zero exit could be SUPPRESSED, and hardened the evidence
# that fed the suppression; each hardening closed the hole in front of it and
# opened the next one, because absence of recovery evidence was still being
# read as recovery. A failure is retired only by positive, self-contained
# evidence that a later run succeeded: a record that says which run it is and
# what that run exited with. Anything else -- no record, a record in an
# earlier format, a record from another lifetime, a fresh lifetime, a label
# launchd does not hold -- is silence, and silence neither suppresses a
# failure nor invents one.
#
# The ladder, in order:
#   1. the record, when it proves it is launchd's last spawned run;
#   2. the record on its own, when the outcome it holds is a failure;
#   3. launchd's own `last exit code`;
#   4. the record on its own, when launchd holds no verdict;
#   5. the job's own log, when there is nothing else at all.
#
# Steps 2 and 4 are the same record read under the two halves of one rule,
# and the asymmetry between them is the point. A recorded FAILURE needs no
# identity: the record holds the last completed run there was, a later
# completed run would have replaced the file, and reporting is the safe
# direction anyway. A recorded SUCCESS needs identity before it may retire
# launchd's failure, because "later than launchd's last spawn" is exactly
# what the three fields prove and nothing else does. Without them a success
# waits behind launchd's verdict at step 3 and is only reached at step 4,
# where launchd has no verdict to contradict it.
#
# A recorded success is also withdrawn by a run that started after it and
# recorded nothing -- steps 1 and 4 both ask `attempt_is_dangling` before they
# let a success retire anything. The withdrawal is not a failure of its own:
# it takes the success out of the ladder and leaves launchd's evidence to
# decide, which is a verdict of broken only where launchd already held one.
#
# The log reaches the verdict only at step 5, where the label is not loaded
# and no run has ever recorded one. Everywhere launchd holds the label -- which
# is every installed cron job -- pass and fail come from a recorded exit code,
# never from a pattern matched against job output.
job_is_broken() { # job
  # No `local`: this file is POSIX sh and every `local` in it is a shellcheck
  # SC3043 already. $1 stays the job and $2 carries whatever the step above
  # produced.
  set -- "$1" "$(current_run_exit "$1")"
  if [ -n "$2" ] && [ "$2" != "0" ]; then
    echo "  the run launchd last spawned recorded exit $2"
    return 0
  fi
  if [ -n "$2" ] && ! attempt_is_dangling "$1"; then
    return 1
  fi
  # A recorded failure stands on its own. The run that failed wrote it, and
  # no identity is needed to report what nothing has superseded.
  set -- "$1" "$(recorded_field "$1" exit)"
  if [ -n "$2" ] && [ "$2" != "0" ]; then
    echo "  this job's last completed run recorded exit $2"
    return 0
  fi
  if launchd_failed "$1"; then
    echo "  launchd's last run of this job exited $(launchd_last_exit "$1")," \
         "and no completed run has recorded a success for it since: either a" \
         "run wrote nothing, or the label was reloaded, or the machine" \
         "rebooted, or no run has recorded an outcome yet"
    return 0
  fi
  # launchd reports no failure. A plain `0` is a run that exited cleanly and
  # is a verdict, so it ends the ladder here.
  [ "$(launchd_last_exit "$1")" != "0" ] || return 1
  # No verdict from launchd: it does not hold the label, or it has spawned
  # nothing in this lifetime. The last completed run stands, and by here it
  # can only be a success -- step 2 took every failure.
  if [ -n "$(recorded_field "$1" exit)" ] && ! attempt_is_dangling "$1"; then
    return 1
  fi
  # Nothing has ever recorded an outcome for this job. The log is the only
  # record there is.
  case "$(last_outcome "$1")" in
    done) return 1 ;;
    FAILED)
      echo "  this job's log ends in a failed run and nothing has recorded a" \
           "success since"
      return 0 ;;
    *)
      # No outcome anywhere: no record, no log, no launchd verdict. That is
      # unknown, and unknown is reported -- 0 here retires launchd's counter
      # in local-health-check, so a 0 with nothing behind it retires the only
      # evidence left (round 3). The one exception is launchd saying, itself,
      # that it has not run this job yet: then there is no outcome BECAUSE
      # there has been no run, which is pending rather than unknown.
      if launchd_never_spawned "$1"; then
        echo "  installed and not spawned yet; launchd has run this job no" \
             "times and nothing has recorded an outcome for it"
        return 1
      fi
      echo "  no run recorded in this job's log, and launchd holds no verdict" \
           "for it either"
      return 0 ;;
  esac
}

# The one `sys.routine` row a job's file reads or names, or nothing: the
# word after `sd store get sys.routine`, and the `the '<name>' routine`
# intro, the two patterns Health > Jobs resolves a job's routine by (pack
# sd:11887, ROUTINE_READ and ROUTINE_NAMED). Two names that disagree are no
# answer there, so none here. The file is read as text, never sourced.
routine_name() { # job
  local file names
  file="$(job_file "$1")"
  [ -f "$file" ] || return 0
  names="$( {
    grep -oE "sd store get sys\.routine [^[:space:]'\"\`;|&<>()\\]+" "$file" |
      sed 's/^sd store get sys\.routine //'
    grep -oE "the '[a-z0-9][a-z0-9_-]{0,99}' routine" "$file" |
      sed "s/^the '//; s/' routine\$//"
  } 2>/dev/null | sort -u)"
  [ -n "$names" ] && [ "$(printf '%s\n' "$names" | wc -l)" -eq 1 ] || return 0
  printf '%s\n' "$names"
}

# That row's status, or nothing when it cannot be read: no sd, no row, a
# failed or hung read (bounded at 30 s). SD_REPORT_BIN is the sd the run
# report uses. The shell profile's environment reaches the database, as
# for the report; a subshell keeps it out of the run's own.
routine_status() { # routine
  local sd status
  sd="${SD_REPORT_BIN:-$(command -v sd 2>/dev/null || true)}"
  [ -n "$sd" ] || return 0
  status="$(st_shell_env; st_bounded 30 "$sd" store get sys.routine "$1" --field status 2>/dev/null)" || return 0
  printf '%s\n' "$status"
}

cmd_exec() { # invoked by launchd (and by `run`)
  local job="$1"

  # The lock, the log and the trap come before `load_job`, not after it.
  # `load_job` exits when the definition is unreadable or gone, and a plist
  # outlives its `.job` file easily -- delete the definition and launchd keeps
  # firing the label. Loading first meant that run wrote nothing at all: no
  # outcome in the log, and `status` never names the job, because the sweep
  # enumerates definitions. Everything below needs only $job and $LOG_DIR,
  # both of which are known without the definition.
  #
  # No overlapping runs of the same job.
  # Never deleted: a file unlinked while held lets the next run lock a new
  # inode beside it. Perl failing to run at all must not read as "held", or
  # every run would skip itself quietly. A step run inherits its runner's
  # fd 9, which this run's end would release (LOCK_RELEASE): closed here.
  local lock="$LOG_DIR/.$job.flock" taken=0
  exec 9>&-
  exec 8>>"$lock" || {
    echo "[$job] cannot open the lock file $lock" >&2
    exit 1
  }
  take_lock "$lock" || taken=$?
  if [ "$taken" -eq 1 ]; then
    echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') skipped: previous run still active" >&2
    exit 0
  elif [ "$taken" -ne 0 ]; then
    echo "[$job] could not take the lock on $lock (perl exit $taken)" >&2
    exit 1
  fi
  [ -z "$logs_moved" ] || requeue_moved_logs
  if ! breaker_allows "$job"; then
    skip_run "$job" "breaker open after $BREAKER_COUNT timeouts in a row; next probe after ${BREAKER_PROBE_SECONDS}s"
  fi
  # build-dispatch off the hub (a hub.json, as the pack reads it) ticks only
  # on a pack with host scoping, or it dispatches the hub's lanes a second
  # time (sd:7932). Here, not in the job file, so a config folder's older
  # copy keeps the guard. A skip is no failure: like the lock's, it logs one
  # line and exits 0 before the trap, so it writes no outcome, report or
  # push. machine-setup's cron stage removes the job on such a pack.
  if [ "$job" = build-dispatch ] && [ -e "$HOME/.config/sd/hub.json" ]; then
    local pack
    pack="$(st_shell_env; printf '%s' "${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}")"
    command -v st_dispatch_pack_held >/dev/null 2>&1 || . "$ROOT/../lib/dispatch_pack.sh"
    if ! st_dispatch_pack_held "$pack"; then
      skip_run "$job" "the pack at $pack does not hold $SD_DISPATCH_PACK_MIN, or git could not read it (pack sd:7933); this tick dispatches nothing"
    fi
  fi
  # A routine paused on Health > Jobs (sd:12279): Pause writes only the
  # routine's row, as machine-setup would reinstall an uninstalled plist.
  # Only a read that succeeded and printed exactly `paused` skips; no
  # routine, no row or a failed read runs the job as before, so a database
  # outage pauses nothing. Logged like the lock's skip, before the trap:
  # no outcome, report or push; the watchdog counts the line as a tick.
  local routine
  routine="$(routine_name "$job")"
  if [ -n "$routine" ] && [ "$(routine_status "$routine")" = paused ]; then
    skip_run "$job" "paused (routine sys.routine $routine)"
  fi
  trap exec_exit EXIT

  # Mirror a hand-run into the job log; no-op when launchd already points
  # stdout there.
  local report_offset=0 report_started report_run
  # Reports earlier runs could not record go first, before this run writes
  # a line, so each slice ends where its run ended (report_unrecorded).
  # This run's offset is read after the replay: under launchd the replay's
  # own stderr lands in this log, and a run that then failed with no line
  # of its own quoted an earlier run's `sd` error as its last error line.
  # A bare offset, from a runner before sd:8808, starts this run's report.
  replay_unrecorded "$job"
  [ ! -f "$LOG_DIR/$job.log" ] || report_offset="$(wc -c < "$LOG_DIR/$job.log" | tr -d ' ')"
  local own_offset="$report_offset"
  [ -z "$REPLAY_CARRY" ] || [ "$REPLAY_CARRY" -gt "$report_offset" ] || report_offset="$REPLAY_CARRY"
  report_started="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  report_run="$(date -u '+%Y%m%dT%H%M%SZ')-$$"
  start_tee "$LOG_DIR/$job.log"
  EXEC_OWN_OFFSET="$own_offset"
  EXEC_JOB="$job"
  EXEC_STARTED="$report_started"
  EXEC_RUN="$report_run"
  EXEC_OFFSET="$report_offset"
  EXEC_PRESTART=1 EXEC_START_LOGGED=""
  # From here the run owes an outcome, and the trap above writes one for every
  # exit it can see. The marker is what a run that dies unseen leaves behind.
  record_attempt "$job"
  record_stamp "$job" "$EXEC_STARTED"

  # launchd starts jobs from launchd, not from a login shell, so no rc file is
  # read and the plist's PATH and HOME are the entire environment. Every
  # credential lived in ~/.bash_profile, which meant a job — and the Claude it
  # spawns — saw none of them: the MCP servers that authenticate by ${VAR}
  # resolved to empty. The exports now live in their own file that both a login
  # shell and this runner source, so the two cannot drift.
  # Not fatal when absent: a machine that has not split its profile yet still
  # runs its jobs exactly as before. st_shell_env (lib/config.sh) sources it
  # and maps its CUSTOM_CLAUDE_CODE_OAUTH_TOKEN to the name claude reads
  # (sd:5791). It comes before load_job: a job file reads its settings
  # (SD_DB_BACKUP_NAS_FOLDER) when it loads.
  st_shell_env

  load_job "$job"
  keep_grace_in_plist "$job"

  # launchd hands a job 256 open files (`launchctl limit maxfiles`), where a
  # login shell gets 1048576. Claude needs more than 256 and aborts at startup
  # with "possibly due to low max file descriptors", so every prompt-driven job
  # failed overnight while the same job passed by hand. The hard limit is
  # unlimited, so raising the soft one needs no privilege and no sudo
  # `launchctl limit` change; -S is required, since a bare `ulimit -n` lowers
  # the hard limit too and that direction is one-way.
  # shellcheck disable=SC3045 # macOS sh is bash, which has ulimit -S
  ulimit -S -n 65536 2>/dev/null || true

  # macOS can hold each read under a protected folder and end it with
  # EINTR, and the job died on its first one (sd:16059). folder_ready.py
  # repeats a read of the folder until it answers, so the job still runs
  # once. The bound's own 124 fails the run, and so does a signal (^C on a
  # hand run); a helper that could not run at all leaves the job as it was.
  # EXEC_IN_JOB: a signal to the runner ends this wait as it ends a job.
  local ready=0 dialogs=""
  EXEC_IN_JOB=1
  st_bounded "$FOLDER_BOUND" python3 "$ROOT/folder_ready.py" "${JOB_DIR:-$HOME}" || ready=$?
  if [ "$ready" -eq 124 ]; then
    dialogs="$(st_bounded "$DIALOG_BOUND" python3 "$ROOT/folder_ready.py" --dialogs)" || dialogs=""
  fi
  EXEC_IN_JOB=""
  if [ "$ready" -eq 124 ]; then
    # The cure leads: an alert cuts a long line at its end (last_error.py).
    [ -z "$dialogs" ] || dialogs="answer the access dialogs on $(hostname -s)'s screen ($dialogs open): "
    echo "${dialogs}cannot read JOB_DIR ${JOB_DIR:-$HOME}: no answer in ${FOLDER_BOUND}s (macOS holds the read or ends it with 'Interrupted system call'); the job did not start" >&2
    exit 1
  fi
  [ "$ready" -le 128 ] || exit "$ready"

  cd "${JOB_DIR:-$HOME}" || {
    echo "[$job] JOB_DIR is not a usable directory: ${JOB_DIR:-$HOME}" >&2
    exit 1
  }
  # Each run tags its OTel resource with sd.job (sd:6944). A command job and
  # its children read OTEL_RESOURCE_ATTRIBUTES from the environment; claude
  # reads it from settings.json's env, which beats the environment, so a
  # prompt job hands claude the tagged value through --settings, set only
  # when settings.json carries the attributes (the hub's telemetry block).
  local otel_settings=""
  otel_settings="$(python3 -c 'import json, sys
attrs = json.load(open(sys.argv[1])).get("env", {}).get("OTEL_RESOURCE_ATTRIBUTES", "")
if attrs:
    print(json.dumps({"env": {"OTEL_RESOURCE_ATTRIBUTES": attrs + ",sd.job=" + sys.argv[2]}}))' \
    "$HOME/.claude/settings.json" "$job" 2>/dev/null)" || otel_settings=""
  OTEL_RESOURCE_ATTRIBUTES="${OTEL_RESOURCE_ATTRIBUTES:+$OTEL_RESOURCE_ATTRIBUTES,}sd.job=$job"
  export OTEL_RESOURCE_ATTRIBUTES
  # The workload knows which job it runs: a reinstall of that job from
  # inside it is handed to a helper (defer_install, sd:9826). A runner's
  # step (`run` inside a run, sd:13527) appends its name, so it defers
  # the runner's reinstall too: the runner holds its lock.
  CRON_JOBS_RUN="${CRON_JOBS_RUN:+$CRON_JOBS_RUN }$job"; export CRON_JOBS_RUN
  echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') starting (cwd: $PWD)"
  EXEC_START_LOGGED=1
  local rc=0 claude_bin debug_file="$LOG_DIR/$job.debug.$report_run.log"
  if [ -n "$JOB_COMMAND" ]; then
    EXEC_PRESTART=""
    run_bounded "$job" "$JOB_TIMEOUT_SECONDS" bash -c "$JOB_COMMAND" || rc=$?
  # Resolved here and not at the top of the script: a missing agent is this
  # job's failure, and it reaches the log, failures.log and the report
  # like any other non-zero exit instead of killing the script before the
  # lock and the tee are in place.
  elif claude_bin="$(claude_binary)"; then
    # The binary and what it links to: the cask's `claude` is a symlink into
    # a versioned Caskroom folder that each upgrade moves, so a version flip
    # between two runs is readable from the log (sd:972, sd:4738).
    echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') agent: $claude_bin -> $(readlink -f "$claude_bin" 2>/dev/null || echo "$claude_bin")"
    # SD_HANDOFF_RESTORE=0 for this one call: the pack's SessionStart hook
    # (sd-workflow bin/sd-handoff-restore, which reads it at ~:535)
    # restores a pending handoff packet into whatever session starts in that
    # repository, and an unattended `-p` job is not the session the packet
    # was written for -- a 3 a.m. run would consume it. The pack's SKILL.md
    # has said since the hook shipped that this script exports the variable;
    # until 2026-09-11 nothing here did. On this command and not `export`ed
    # for the whole run: a JOB_COMMAND job runs whatever it names, and what
    # that inherits is its own business. Through `env`, because an
    # assignment before a shell function such as run_bounded is not scoped
    # to that call in sh.
    # CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0: claude -p stops background
    # agents 10 m after the last turn, and dependabot-daily lost its RESULT
    # line while a repository agent still ran (sd:13176). JOB_TIMEOUT
    # bounds the run, so a second, shorter limit only cuts work mid-way.
    # JOB_RESULT_OK: `claude -p` exits 0 whatever the prompt concluded, so a
    # job whose prompt ends its reply with a `RESULT: ` line can have that
    # line judged. The reply is kept in a file for the check and printed
    # after the agent exits, so such a job's log fills at the end, not live.
    # The runner states the rule itself (sd:15610): a run ended on "Writing
    # the final report now.", its work done, and failed. In the system
    # prompt, as text after a /skill prompt becomes the skill's arguments.
    local reply="$LOG_DIR/.$job.reply"
    local result_rule="This run is unattended, and only your last message is read. Your last message must end with the RESULT: line your instructions define, on a line of its own, stating what really happened. Never end on a message that announces a report: write the report and its RESULT: line in that same message."
    # JOB_ALLOWED_TOOLS: dontAsk denies what the rules do not name, and
    # --restricted drops the inherited settings files (their Bash and MCP
    # grants) and every code-running tool --tools does not name, so --tools
    # is the rules' tool names: `Bash(gh pr view:*) Read` gives Bash,Read.
    # --strict-mcp-config drops every MCP server (sd:13576) but the ones
    # JOB_MCP_SERVERS names, which mcp_servers.py checks against the rules
    # and writes to --mcp-config (sd:14045). --tools names built-in tools
    # only, so an mcp__ rule stays out of it.
    local skip_permissions="--dangerously-skip-permissions" job_tools="" mcp_config=""
    if [ -n "$JOB_ALLOWED_TOOLS" ]; then
      skip_permissions=""
      job_tools="$(allowed_tool_names "$JOB_ALLOWED_TOOLS" | grep -v '^mcp__' \
        | sort -u | paste -sd, -)"
    else
      echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') permissions: unrestricted (no JOB_ALLOWED_TOOLS)"
    fi
    # The child opens the reply, not this shell: a signal to the runner runs
    # exec_exit with this shell's stdout, which has to be the log, and a
    # hand-run's tee waited for ever on the copy of the FIFO that bash kept
    # while a redirect on run_bounded stood (sd:7105).
    # A refusal here comes before claude starts and touches no data, so it
    # grades its data safe: no at-risk push for a job file to fix. So does
    # a quarantine that does not clear (prestart_safe at the end).
    if [ -n "$JOB_MCP_SERVERS" ]; then
      mcp_config="$STATE_DIR/$job.mcp.json"
      if ! { mkdir -p "$STATE_DIR" && python3 "$ROOT/mcp_servers.py" "$job" "$HOME/.claude.json" \
          "$mcp_config" "$JOB_MCP_SERVERS" "$JOB_ALLOWED_TOOLS"; }; then
        prestart_safe "JOB_MCP_SERVERS check"
        rc=1
      fi
    fi
    # load_job refused any value that could run or redirect, so this eval
    # only splits words, honours quotes and expands globs (sd:14587).
    eval "set -- $JOB_CLAUDE_ARGS"
    # shellcheck disable=SC2016 # sh -c source
    if [ "$rc" -ne 0 ]; then
      :
    elif ! agent_quarantine "$job" "$claude_bin"; then
      rc=1
    elif [ -n "$JOB_RESULT_OK" ]; then
      EXEC_PRESTART=""
      run_bounded "$job" "$JOB_TIMEOUT_SECONDS" \
        sh -c 'reply="$1"; shift; exec "$@" > "$reply"' sh "$reply" \
        env SD_HANDOFF_RESTORE=0 CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 \
        "$claude_bin" -p "$JOB_PROMPT" \
        ${skip_permissions:+"$skip_permissions"} \
        ${JOB_ALLOWED_TOOLS:+--permission-mode dontAsk --restricted --strict-mcp-config --tools "$job_tools" --allowedTools "$JOB_ALLOWED_TOOLS"} \
        ${JOB_DISALLOWED_TOOLS:+--disallowedTools "$JOB_DISALLOWED_TOOLS"} \
        ${mcp_config:+--mcp-config "$mcp_config"} \
        --append-system-prompt "$result_rule" \
        --debug-file "$debug_file" \
        ${JOB_MODEL:+--model "$JOB_MODEL"} \
        ${otel_settings:+--settings "$otel_settings"} \
        "$@" || rc=$?
      cat "$reply"
      if [ "$rc" -eq 0 ]; then
        local result
        result="$(grep '^RESULT: ' "$reply" | tail -n 1)" || true
        if [ -z "$result" ]; then
          echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') no RESULT: line in the reply"
          rc=1
        elif ! printf '%s\n' "$result" | grep -Eq -- "$JOB_RESULT_OK"; then
          echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') $result does not match JOB_RESULT_OK"
          rc=1
        fi
      fi
      rm -f "$reply"
    else
      EXEC_PRESTART=""
      run_bounded "$job" "$JOB_TIMEOUT_SECONDS" \
        env SD_HANDOFF_RESTORE=0 CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 \
        "$claude_bin" -p "$JOB_PROMPT" \
        ${skip_permissions:+"$skip_permissions"} \
        ${JOB_ALLOWED_TOOLS:+--permission-mode dontAsk --restricted --strict-mcp-config --tools "$job_tools" --allowedTools "$JOB_ALLOWED_TOOLS"} \
        ${JOB_DISALLOWED_TOOLS:+--disallowedTools "$JOB_DISALLOWED_TOOLS"} \
        ${mcp_config:+--mcp-config "$mcp_config"} \
        --debug-file "$debug_file" \
        ${JOB_MODEL:+--model "$JOB_MODEL"} \
        ${otel_settings:+--settings "$otel_settings"} \
        "$@" || rc=$?
    fi
    # Every run keeps its trace, pruned to five per job; the job log never
    # quotes it.
    prune_debug_files "$job"
  else
    rc=1
  fi

  # The retry record first: the outcome line below says one holds this run.
  local report_ended
  report_ended="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  if [ "$rc" -ne 0 ]; then
    # No agent, or one whose quarantine did not clear: none started.
    prestart_safe "agent check"
    save_run_record "$job" "$report_offset" "$report_run" "$report_started" "$report_ended" "$rc"
    echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') FAILED rc=$rc"
    breaker_record "$job" "$rc"
  else
    breaker_record "$job" "$rc"
    save_run_record "$job" "$report_offset" "$report_run" "$report_started" "$report_ended" "$rc"
    echo "[$job] $(date '+%Y-%m-%dT%H:%M:%S%z') done"
  fi
  # The exit code this run reached, written down by the run that reached it.
  # `status` reads it back rather than re-deriving the outcome from the text
  # above, which the two cannot disagree about any more.
  record_outcome "$job" "$rc"
  EXEC_JOB=""
  stop_tee
  [ "$rc" -eq 0 ] || error_mark "$job" "$own_offset" "$rc"
  # A bare offset this run carried goes only once its report is filed or
  # saved as a full line, which holds that offset (drop_carry).
  file_run_report "$job" "$report_offset" "$report_run" "$report_started" "$report_ended" "$rc"
  push_at_risk "$job" "$rc" "$own_offset" || true
  [ "$rc" -eq 0 ] || exit "$rc"
}

# `bootout` returns before launchd has torn a running label down, and a
# `bootstrap` in that window fails with `5: Input/output error` (sd:2574).
# Wait, bounded at about ten seconds, until `launchctl print` no longer finds it.
wait_unloaded() { # job
  local tries=0
  while is_loaded "$1" && [ "$tries" -lt 20 ]; do
    sleep 0.5
    tries=$((tries + 1))
  done
}

# Take the job's own lock on fd 8, the one a run holds (above), and keep it
# until the label is back (sd:3317). `bootout` sends TERM to a running job, so
# a reinstall while a run was mid-work killed it. Held, not just tested: a slot
# that fires between `bootout` and `bootstrap` then skips instead of starting a
# run the next step would kill. A run in progress, or a lock this cannot test,
# leaves the job as it is and returns 1; a failed probe is not a free lock.
# The caller closes fd 8 once launchd holds the label again.
#
# The lock is the one beside the log the loaded label writes: a plist that
# another checkout installed (a worktree, a moved clone) runs that checkout's
# cron-jobs.sh, and its runs lock that checkout's logs/. launchd names the log
# as `stdout path`, and every plist this script has written sets one. A loaded
# label without one is not ours to guess about. A label `print` cannot find is
# not loaded, so `bootout` is skipped and this checkout's lock serves. Nor does
# a log folder that is gone: launchd cannot start a run there.
# Prints the lock file a run of the job takes, by the rule above; fails,
# saying why, when a loaded label names no log. The reinstall helper waits
# on the same file install then tests (sd:9826 review).
# A job's files the move kept in a checkout's logs/ (sd:14065) are
# where its run writes and locks: with no label loaded, the folder
# job_files_dir names; for a label logging to HOME, the logs/ of the
# checkout launchd runs, its working directory (lane review of sd:14065).
job_lock_path() { # job
  local lock out stdout wd
  lock="$(job_files_dir "$1")/.$1.flock"
  if out=$(launchctl print "$DOMAIN/$(label_for "$1")" 2>/dev/null); then
    stdout=$(printf '%s\n' "$out" | sed -n 's/^[[:space:]]*stdout path = //p' | head -1)
    if [ -z "$stdout" ]; then
      echo "cron-jobs.sh: $1: launchd names no log for $(label_for "$1"), so its lock is unknown; nothing changed" >&2
      return 1
    fi
    if [ -d "${stdout%/*}" ]; then
      lock="${stdout%/*}/.$1.flock"
      # A plist from before sd:13544 names a checkout's logs/. Once that
      # checkout's code (logs_move.py beside it) moved the job's files
      # out, its runs lock under HOME; logs/ stays a real folder, so no
      # link leads there (sd:13544 review). Another unit's files may stay
      # there while a run holds its lock (sd:14065).
      if [ ! -L "${stdout%/*}" ] && [ -f "${stdout%/*}/../logs_move.py" ] &&
          ! unit_waits_in "${stdout%/*}" "$1"; then
        lock="$LOG_HOME/.$1.flock"
      fi
      if [ "${stdout%/*}" = "$LOG_HOME" ]; then
        wd=$(printf '%s\n' "$out" | sed -n 's/^[[:space:]]*working directory = //p' | head -1)
        wd="${wd:-$ROOT}/logs"
        if [ -d "$wd" ] && [ ! -L "$wd" ] && unit_waits_in "$wd" "$1"; then
          lock="$wd/.$1.flock"
        fi
      fi
    fi
  fi
  printf '%s\n' "$lock"
}
# One per user and label, in STATE_DIR, taken by every install and
# uninstall before the run lock: with no label loaded each checkout's
# run lock is its own logs/, so a helper read its marker and bootstrapped
# after another checkout's uninstall returned (sd:9826 review).
hold_install_lock() { # job
  local lock taken=0
  lock="$STATE_DIR/$(label_for "$1").install.flock"
  if ! mkdir -p "$STATE_DIR" || ! exec 7>>"$lock"; then
    echo "cron-jobs.sh: $1: could not open the install lock $lock; nothing changed" >&2
    return 1
  fi
  perl -e "$INSTALL_LOCK_TAKE" || taken=$?
  [ "$taken" -ne 0 ] || return 0
  exec 7>&-
  if [ "$taken" -eq 1 ]; then
    echo "cron-jobs.sh: $1: another install or uninstall holds $lock; nothing changed" >&2
  else
    echo "cron-jobs.sh: $1: could not test the lock on $lock (perl exit $taken); nothing changed" >&2
  fi
  return 1
}

hold_job_lock() { # job
  local lock taken=0
  lock="$(job_lock_path "$1")" || return 1
  exec 8>>"$lock" || {
    echo "cron-jobs.sh: $1: could not test the lock on $lock; nothing changed" >&2
    return 1
  }
  take_lock "$lock" || taken=$?
  [ "$taken" -ne 0 ] || return 0
  exec 8>&- 9>&-
  if [ "$taken" -eq 1 ]; then
    echo "cron-jobs.sh: $1: a run is in progress; retry after it ends" >&2
  else
    echo "cron-jobs.sh: $1: could not test the lock on $lock (perl exit $taken); nothing changed" >&2
  fi
  return 1
}

# Builds the job launcher once. Never rebuilt: its Full Disk Access grant is
# keyed by its code hash, so a rebuild drops the grant (sd:6456). After a
# change to job-launch.c, delete the binary, install, and grant it again.
ensure_job_launch() {
  [ ! -x "$JOB_LAUNCH" ] || return 0
  mkdir -p "$(dirname "$JOB_LAUNCH")"
  if ! cc -O2 -o "$JOB_LAUNCH" "$ROOT/job-launch.c"; then
    echo "cron-jobs.sh: cannot build $JOB_LAUNCH from $ROOT/job-launch.c (cc failed); nothing installed" >&2
    return 1
  fi
  echo "built: $JOB_LAUNCH; grant it Full Disk Access (System Settings > Privacy & Security)"
}

# A run cannot reinstall its own job (sd:9826): it holds the job's lock, and
# the `bootout` would stop the run asking. machine-setup-update-nightly met
# its own stale plist each night, the install was refused, and its last step,
# status --fail-on-drift, failed the job. So a run that asks for its own job
# bootstraps a one-shot helper label, outside the job's, which waits for the
# run to end and then installs. Its plist sits in STATE_DIR, not in
# LaunchAgents, so no login loads it again and no sweep reads it as a job.
reinstall_label() { echo "$LABEL_PREFIX.cron-reinstall.$1"; }
# Copies whole or not at all: a killed cp leaves only <dst>.tmp, never a
# partial file a later rollback would load.
copy_whole() { # src dst
  cp -p "$1" "$2.tmp" && mv "$2.tmp" "$2" || { rm -f "$2.tmp"; return 1; }
}
helper_plist_for() { echo "$STATE_DIR/$(reinstall_label "$1").plist"; }
accepted_plist_for() { echo "$STATE_DIR/$(label_for "$1").accepted"; }
failed_record_for() { echo "$STATE_DIR/$(label_for "$1").reinstall.failed"; }
defer_install() { # job
  local job="$1" label plist err d dirs="" old_ifs="$IFS"
  label="$(reinstall_label "$job")"
  plist="$(helper_plist_for "$job")"
  # launchd starts the helper in another folder: a relative extra job
  # directory would name another one there (sd:9826 review).
  IFS=':'
  for d in $EXTRA_JOB_DIRS; do
    case $d in ''|/*) ;; *) d="$PWD/$d" ;; esac
    dirs="$dirs${dirs:+:}$d"
  done
  IFS="$old_ifs"
  # Checked by hand: under `install --all` errexit is off.
  if ! mkdir -p "$STATE_DIR" || ! cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$(xml_escape "$label")</string>
    <!-- Under job-launch, as every job: bare /bin/bash may not read a
         checkout under ~/Documents (sd:6456). -->
    <key>ProgramArguments</key>
    <array>
        <string>$(xml_escape "$JOB_LAUNCH")</string>
        <string>/bin/bash</string>
        <string>$(xml_escape "$ROOT")/cron-jobs.sh</string>
        <string>reinstall-after-run</string>
        <string>$(xml_escape "$job")</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$(xml_escape "$LOG_DIR/$job.log")</string>
    <key>StandardErrorPath</key>
    <string>$(xml_escape "$LOG_DIR/$job.log")</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>$(xml_escape "$JOB_PATH")</string>
        <key>HOME</key>
        <string>$(xml_escape "$HOME")</string>
        <key>SYSTEM_TOOLS_CONFIG</key>
        <string>$(xml_escape "$SYSTEM_TOOLS_CONFIG")</string>
        <!-- The values this install resolved: launchd hands the helper
             only these, and without them it could install another
             definition of the job or look for another label. -->
        <key>CRON_JOBS_EXTRA_DIRS</key>
        <string>$(xml_escape "$dirs")</string>
        <key>CRON_JOBS_HOST</key>
        <string>$(xml_escape "$JOB_HOST")</string>
        <key>SYSTEM_TOOLS_LABEL_PREFIX</key>
        <string>$(xml_escape "$LABEL_PREFIX")</string>
        <!-- The grace sets the plist's ExitTimeOut: without the run's
             value the helper rendered another plist than verify expects,
             and every update queued the reinstall again. The wait is the
             helper's own bound. Empty means the default, as unset does.
             CRON_JOBS_RUN stays out: the helper would defer to itself. -->
        <key>CRON_JOBS_TIMEOUT_GRACE</key>
        <string>$(xml_escape "$BASE_TIMEOUT_GRACE")</string>
        <key>CRON_JOBS_REINSTALL_WAIT</key>
        <string>$(xml_escape "${CRON_JOBS_REINSTALL_WAIT:-}")</string>
    </dict>
</dict>
</plist>
EOF
  then
    rm -f "$plist"
    echo "cron-jobs.sh: $job: could not write the reinstall helper $plist; nothing changed" >&2
    return 1
  fi
  # A helper a failed run left loaded is replaced, not added to. bootout
  # returns before launchd lets the label go, and a bootstrap of the
  # occupied label is refused: wait, as wait_unloaded does for a job.
  if launchctl print "$DOMAIN/$label" >/dev/null 2>&1; then
    launchctl bootout "$DOMAIN/$label" 2>/dev/null || true
    local tries=0
    while launchctl print "$DOMAIN/$label" >/dev/null 2>&1 && [ "$tries" -lt 20 ]; do
      sleep 0.5
      tries=$((tries + 1))
    done
  fi
  if ! err=$(launchctl bootstrap "$DOMAIN" "$plist" 2>&1); then
    rm -f "$plist"
    echo "failed: $job (helper $label: $(printf '%s' "$err" | tr '\n' ' ' | sed 's/ *$//'))" >&2
    return 1
  fi
  echo "deferred: $job  (this run is the job's own; $label reinstalls it once the run ends)"
}

# The helper's half: wait, bounded, for the run to let the lock go, install,
# then remove the helper. A run that outlasts the wait keeps the old plist,
# so verify still reads it STALE and the next update retries.
# A failure lands after the night's report, so it is also written to
# <state>/<label>.reinstall.failed; machine-setup's cron stage prints it as a
# FAILED line, which status --fail-on-drift counts, and a later success
# removes it. An uninstall in between cancels: the helper's plist is gone.
cmd_reinstall_after_run() { # job
  local job="$1" waited=0 rc=0 wait="${CRON_JOBS_REINSTALL_WAIT:-14400}" why=""
  local errs="$LOG_DIR/.$job.reinstall.err" lock own="$LOG_DIR/.$job.flock"
  # Two locks. The requesting run's, in this checkout's logs/: the helper
  # runs the cron-jobs.sh of the run that asked, and a manual run there
  # under a label another checkout loaded holds only this one (sd:9826
  # review). And the lock install will test: a label another checkout
  # loaded locks that checkout's logs/; unknown, install refuses.
  lock="$(job_lock_path "$job" 2>/dev/null)" || lock="$own"
  while { lock_is_live "$own" || lock_is_live "$lock"; } && [ "$waited" -lt "$wait" ]; do
    sleep 1
    waited=$((waited + 1))
  done
  if lock_is_live "$own" || lock_is_live "$lock"; then
    why="cron-jobs.sh: $job: a run still holds the lock after $wait s; not reinstalled, the next update retries"
    echo "$why" >&2
    rc=1
  else
    # A child process, not a function call: under `||` errexit is off for
    # the whole call, so a job file that failed while read still installed
    # under bash 5. The child keeps errexit; its exit on a missing or
    # broken job file cannot skip the cleanup below either.
    # BASH names the running bash when there is one; plain sh falls back to /bin/bash (sd:12910).
    # shellcheck disable=SC3028
    REINSTALL_HELPER=1 "${BASH:-/bin/bash}" "$ROOT/cron-jobs.sh" install "$job" 2> "$errs" || rc=$?
    cat "$errs" >&2
    [ "$rc" -eq 0 ] || why="$(tail -n 1 "$errs")"
    rm -f "$errs"
  fi
  if [ "$rc" -ne 0 ]; then
    printf '%s\n' "${why:-cron-jobs.sh: $job: install exited $rc}" > "$(failed_record_for "$job")"
  else
    rm -f "$(failed_record_for "$job")"
  fi
  rm -f "$(helper_plist_for "$job")"
  # Last: the bootout ends this process with its label.
  launchctl bootout "$DOMAIN/$(reinstall_label "$job")" 2>/dev/null || true
  return $rc
}

# Every failure after the old label went out loads the plist launchd last
# accepted, never the file on disk: an install that died between replace
# and bootstrap left an untested one there (sd:9826 review). Prints the
# clause the caller appends to its failed: line; none when nothing is saved.
# The pending record goes only once the accepted plist loads: it is the
# next install's trigger to restore, so a kill before that keeps it.
restore_accepted() { # job plist accepted
  [ -f "$3" ] || return 0
  wait_unloaded "$1"
  if ! copy_whole "$3" "$2"; then
    # Not a refusal: the copy stays the next install's rollback copy.
    printf '; could not copy the previous plist back: run cron-jobs.sh install %s' "$1"
  elif launchctl bootstrap "$DOMAIN" "$2" >/dev/null 2>&1; then
    rm -f "$3.pending"
    printf '; restored the previous plist'
  else
    # Kept even when it is the first seed: bootstrap's error cannot tell
    # a transient launchd fault from a refusal, and it is the only
    # rollback copy (review). A later install's load replaces it.
    printf '; the previous plist did not load either: run cron-jobs.sh install %s' "$1"
  fi
}

# A pending record is an install that did not end: it is written before
# the bootout and goes only once a plist launchd accepted is loaded. The
# caller holds the install lock (fd 7), so the install that wrote it is
# dead, and this runs before the job file is read: a definition broken
# since (JOB_TIMEOUT=invalid) or a candidate that fails lint still leaves
# the job loaded (round 10, lane prepare notes #71413, #72617).
# `print` right after a bootout can still find a label launchd is tearing
# down, so a loaded label proves nothing: it is booted out and the
# accepted plist loaded again. With no accepted copy no label was booted out (the seed needs a
# loaded one), so `print` is read as it is. The run lock is released
# after: the restored label may log to another checkout, whose lock the
# install then takes.
recover_interrupted() { # job
  local job="$1" plist accepted pending err
  plist="$(plist_for "$job")"
  accepted="$(accepted_plist_for "$job")"
  pending="$accepted.pending"
  [ -f "$pending" ] || return 0
  if [ ! -f "$accepted" ]; then
    if ! is_loaded "$job" || ! cmp -s "$pending" "$plist"; then
      rm -f "$pending"
    elif ! mv "$pending" "$accepted"; then
      echo "cron-jobs.sh: $job: could not save the loaded plist to $accepted; nothing changed" >&2
      return 1
    fi
    return 0
  fi
  hold_job_lock "$job" || return 1
  # Loaded and matching, the record is a plist launchd accepted: the
  # bootstrap ran, or the candidate equals the plist it replaced. Saved
  # first, checked: refused, nothing is unloaded and the record stays.
  # Copied, not moved: the record goes only once the reload below loads,
  # so a recovery killed after its bootout leaves the next one a trigger.
  if is_loaded "$job" && cmp -s "$pending" "$plist" && ! copy_whole "$pending" "$accepted"; then
    exec 8>&- 9>&-
    echo "cron-jobs.sh: $job: could not save the loaded plist to $accepted; nothing changed" >&2
    return 1
  fi
  if is_loaded "$job"; then
    launchctl bootout "$DOMAIN/$(label_for "$job")" 2>/dev/null || true
    wait_unloaded "$job"
    if is_loaded "$job"; then
      exec 8>&- 9>&-
      echo "cron-jobs.sh: $job: launchd still holds the label after bootout; an interrupted install is not recovered yet, retry" >&2
      return 1
    fi
  fi
  err="$(restore_accepted "$job" "$plist" "$accepted")"
  case "$err" in
    # A record kept stays the trigger; the install below may still load
    # its candidate, and a refused one tries the accepted plist again.
    *"did not load"*) echo "failed: $job (interrupted install)$err" >&2 ;;
    *) echo "recovered: $job (an interrupted install)$err" ;;
  esac
  exec 8>&- 9>&-
}

cmd_install() {
  local job="$1" err plist new accepted pending unrecorded
  if case " ${CRON_JOBS_RUN:-} " in *" $job "*) true ;; *) false ;; esac; then
    load_job "$job"
    ensure_job_launch || return 1
    defer_install "$job"
    return
  fi
  # One install lock from recovery to activation: an install that died
  # while this one waited is recovered under it (note #72617).
  hold_install_lock "$job" || return 1
  recover_interrupted "$job" || { exec 7>&-; return 1; }
  load_job "$job"
  ensure_job_launch || { exec 7>&-; return 1; }
  # Before the plist is written: a refused install leaves the file launchd
  # holds, so `verify` still reads it STALE and the next install retries.
  hold_job_lock "$job" || { exec 7>&-; return 1; }
  # The helper's cancellation, read under the lock uninstall takes too.
  if [ -n "${REINSTALL_HELPER:-}" ] && [ ! -f "$(helper_plist_for "$job")" ]; then
    exec 8>&- 9>&- 7>&-
    echo "cancelled: $job: reinstall cancelled; uninstalled or installed since its run asked for it"
    return 0
  fi
  # Checked by hand: under `||` (each_or_one) errexit is off, and a failed
  # write went on to unload the working agent. The new plist is rendered
  # and linted beside the installed one first. <state>/<label>.accepted
  # is the last plist launchd loaded, promoted only after a bootstrap
  # succeeds, so a refused bootstrap puts it back even when an earlier
  # install died between replace and bootstrap (sd:9826 review).
  plist="$(plist_for "$job")"
  new="$plist.new"
  accepted="$(accepted_plist_for "$job")"
  pending="$accepted.pending"
  # Seeds the rollback point on the first install that keeps one. The
  # installer before this one wrote the plist before its bootout, so the
  # seed may be a plist launchd never loaded; it is still the best copy
  # there is, and a refused restore keeps it. Without it a refused
  # bootstrap has nothing to restore, so a failed copy changes nothing.
  if [ ! -f "$accepted" ] && is_loaded "$job" && [ -f "$plist" ] &&
     ! { mkdir -p "$STATE_DIR" && copy_whole "$plist" "$accepted"; }; then
    echo "cron-jobs.sh: $job: could not save the loaded plist to $accepted; nothing changed" >&2
    exec 8>&- 9>&- 7>&-
    return 1
  fi
  if ! { mkdir -p "$AGENT_DIR" "$STATE_DIR" && write_plist "$job" "$new" &&
         { ! command -v plutil >/dev/null 2>&1 || plutil -lint -s "$new"; } &&
         copy_whole "$new" "$pending"; }; then
    # Not the pending record: a recovery that failed above left it as
    # the next install's trigger, and this run wrote none.
    rm -f "$new"
    echo "cron-jobs.sh: $job: could not write $plist; nothing changed" >&2
    exec 8>&- 9>&- 7>&-
    return 1
  fi
  # The pending copy goes in before the old label goes out: a pending copy
  # that does not match the plist on disk is then one that never loaded.
  if is_loaded "$job"; then
    launchctl bootout "$DOMAIN/$(label_for "$job")" 2>/dev/null || true
    wait_unloaded "$job"
  fi
  # Replaced under a label still loaded, the plist on disk would match the
  # pending copy, and a crash then had the next install promote it untested.
  # The pending record stays: the teardown may still end, and then it is
  # the next install's trigger to reload the accepted plist (#72617).
  if is_loaded "$job"; then
    rm -f "$new"
    echo "cron-jobs.sh: $job: launchd still holds the old label after bootout; nothing changed" >&2
    exec 8>&- 9>&- 7>&-
    return 1
  fi
  if ! mv "$new" "$plist"; then
    rm -f "$new"
    err="failed: $job (could not replace $plist)$(restore_accepted "$job" "$plist" "$accepted")"
    echo "$err" >&2
    exec 8>&- 9>&- 7>&-
    return 1
  fi
  # One retry: a refused bootstrap is reported, never followed by `installed:`.
  if ! err=$(launchctl bootstrap "$DOMAIN" "$plist" 2>&1); then
    sleep 1
    wait_unloaded "$job"
    if ! err=$(launchctl bootstrap "$DOMAIN" "$plist" 2>&1); then
      err="failed: $job ($(printf '%s' "$err" | tr '\n' ' ' | sed 's/ *$//'))"
      err="$err$(restore_accepted "$job" "$plist" "$accepted")"
      echo "$err" >&2
      exec 8>&- 9>&- 7>&-
      return 1
    fi
  fi
  # A failed promote drops the older copy: kept, a later refused install
  # would restore that obsolete plist. The next install saves the plist
  # launchd now holds before it replaces anything, or refuses.
  unrecorded=""
  if ! mv "$pending" "$accepted"; then
    if rm -f "$accepted"; then
      unrecorded="could not record the loaded plist in $accepted; the next install saves it first"
    else
      unrecorded="could not record the loaded plist in $accepted, nor remove the older copy; remove it, then run cron-jobs.sh install $job"
    fi
  fi
  # Checked: a refused enable is a failed install, never `installed:`.
  # The plist is loaded and matches, so only the record makes the next
  # update install again (sd:9826 review).
  if ! err=$(launchctl enable "$DOMAIN/$(label_for "$job")" 2>&1); then
    err="failed: $job (launchctl enable $(printf '%s' "$err" | tr '\n' ' ' | sed 's/ *$//'))"
    printf '%s\n' "$err" > "$(failed_record_for "$job")" || true
    echo "$err" >&2
    exec 8>&- 9>&- 7>&-
    return 1
  fi
  # Any install that loads the job repairs what a failed deferred reinstall
  # recorded: the helper's, by hand, or a hand-run update (sd:9826).
  # It supersedes a queued helper too, under the install lock: that one
  # would put its older request back once its run ends (review).
  rm -f "$(failed_record_for "$job")" "$(helper_plist_for "$job")"
  exec 8>&- 9>&- 7>&-
  if [ -n "$unrecorded" ]; then
    echo "failed: $job ($unrecorded)" >&2
    return 1
  fi
  # No record is written here, and that is the ninth round of the #486 review.
  # `install` bootstraps the label, so launchd is at `runs = 0` and
  # `last exit code = (never exited)`: it holds no verdict, the stale record
  # names a lifetime that has ended, and neither says anything. Writing a
  # record here would have to claim an exit code for a run that has not
  # happened, which is exactly the fabricated positive evidence the inverted
  # default exists to refuse. Silence needs no repair.
  if [ "$JOB_SCHEDULE" = manual ]; then
    echo "installed: $job  (schedule: manual, runs only when started, plist: $(plist_for "$job"))"
  else
    echo "installed: $job  (schedule: $JOB_SCHEDULE local, plist: $(plist_for "$job"))"
  fi
}

# The run lock only where there is a label to boot out: a job never loaded
# here has no run to kill, and `uninstall --all` leaves it no run lock file.
# The install lock always: it orders this against a helper's install.
cmd_uninstall() {
  local job="$1" helper
  helper="$(helper_plist_for "$job")"
  hold_install_lock "$job" || return 1
  if is_loaded "$job" || [ -f "$helper" ]; then
    hold_job_lock "$job" || { exec 7>&-; return 1; }
    # A pending reinstall is cancelled under the lock the helper's install
    # takes, so it cannot load the job again after this.
    if [ -f "$helper" ]; then
      rm -f "$helper"
      launchctl bootout "$DOMAIN/$(reinstall_label "$job")" 2>/dev/null || true
    fi
    if is_loaded "$job"; then
      launchctl bootout "$DOMAIN/$(label_for "$job")" 2>/dev/null || true
      wait_unloaded "$job"
    fi
    exec 8>&- 9>&-
    # A refused bootout leaves the job scheduled: the plist stays, so the
    # next uninstall retries, and the exit says so; a caller that read
    # success installed a renamed job beside its old name (sd:14591).
    if is_loaded "$job"; then
      exec 7>&-
      echo "cron-jobs.sh: $job: launchd still holds the label after bootout; its plist stays, retry the uninstall" >&2
      return 1
    fi
  fi
  # Still under the install lock: an install waiting on it sees no state.
  rm -f "$(plist_for "$job")" "$(failed_record_for "$job")" "$(accepted_plist_for "$job")" \
    "$(accepted_plist_for "$job").pending"
  exec 7>&-
  echo "uninstalled: $job"
}

# Load one job and render its plist to a scratch folder, as install does;
# nothing else is written. Its own subshell: a job file that runs `exit 0`
# ended list there, with exit 0, and a JOB_SCHEDULE install refuses listed
# fine, so promote readiness read ok for a job install trips on (sd:10772).
# errexit stays on inside, as install has it: set +e around the capture.
# Only for cmd_list_one, which no condition calls: see job_loads.
load_and_render() { # job
  local tmp out rc
  tmp="$(mktemp -d)" || return 1
  set +e
  out="$( (set -e; AGENT_DIR="$tmp"; load_job "$1" >/dev/null
    write_plist "$1" >/dev/null || exit 1; echo reached) )"
  rc=$?
  set -e
  rm -rf "$tmp"
  if [ "$rc" != 0 ]; then
    echo "ERROR: job $1 does not load or render (exit $rc)" >&2; return 1
  fi
  [ "$out" = reached ] || {
    echo "ERROR: $(job_file "$1") ended before its end (an exit in the job file); install would leave it uninstalled" >&2
    return 1
  }
}

# With a job: the file the lookup picks, then whether it loads as install
# loads it; exits 1 when not. Read only.
cmd_list_one() { # job
  echo "file: $(job_file "$1")"
  load_and_render "$1"
  list_missing_programs "$1"
}

# A program JOB_COMMAND runs that is gone exits 127 at the next run, as a
# pack delete left one (sd:14872): one `missing program: <path>` line each,
# which machine-setup's doctor fails on. The job still loads, so install is
# not refused; a check that cannot run says `programs unchecked:`.
list_missing_programs() { # job
  local cmd out rc=0
  cmd="$( (set -e; load_job "$1" >/dev/null; printf '%s' "$JOB_COMMAND") )"
  [ -n "$cmd" ] || return 0
  out="$(printf '%s' "$cmd" | python3 "$ROOT/../lib/program_paths.py" command)" || rc=$?
  case "$rc" in
    0) ;;
    1) printf '%s\n' "$out" | sed 's/^/missing program: /' ;;
    *) echo "programs unchecked: lib/program_paths.py exited $rc" ;;
  esac
}

# load_and_render's answer for a caller that tests it. A child process, not
# a call: in a condition bash 5 keeps errexit off, in a subshell too, so a
# job file was read on past a line that fails (sd:14220). The grace is the
# one no job file has set: an exported one holds the last job's.
job_loads() { # job
  # shellcheck disable=SC3028 # BASH unset falls back
  CRON_JOBS_TIMEOUT_GRACE="$BASE_TIMEOUT_GRACE" \
    "${BASH:-/bin/bash}" "$ROOT/cron-jobs.sh" list "$1" >/dev/null
}

# The job folders, one per line, in lookup order: machine-setup asks this
# rather than model the .env and host rules a second time (sd:10797). A
# name holding a newline would read as two folders, so it is refused.
cmd_dirs() {
  local nl='
'
  case "$EXTRA_JOB_DIRS$HOST_JOBS_DIR$JOBS_DIR" in
    *"$nl"*) echo "cron-jobs.sh: a job folder name holds a newline; rename it" >&2; return 1 ;;
  esac
  job_dirs
}

cmd_list() {
  local job state rc=0
  printf "%-28s %-18s %-10s %-16s %s\n" "JOB" "SCHEDULE (local)" "INSTALLED" "FROM" "PROMPT"
  [ -n "$(all_jobs)" ] ||
    echo "cron-jobs.sh: no jobs in $JOBS_DIR or $HOST_JOBS_DIR; copy one from $ROOT/examples/ to start" >&2
  for job in $(all_jobs); do
    job_loads "$job" || { rc=1; continue; }
    load_job "$job"
    if is_loaded "$job"; then state="loaded"; elif [ -f "$(plist_for "$job")" ]; then state="stale"; else state="no"; fi
    printf "%-28s %-18s %-10s %-16s %.60s\n" "$job" "$JOB_SCHEDULE" "$state" "$(job_origin "$job")" "${JOB_PROMPT:-$JOB_COMMAND}"
  done
  return $rc
}

# The last outcome this job's own log recorded, "done" or "FAILED", for any
# run — scheduled or by hand. Empty when the job has never written one.
#
# This is the answer launchd cannot give. `last exit code` counts the runs
# launchd spawned and nothing else, so a hand-run that fixed a job leaves it
# reading the failed scheduled run for ever: a weekly job failed at its 05:30
# slot on 2026-09-19, was re-run by hand at 11:32 and finished, and launchd
# still said "runs = 1, last exit code = 1" the next day while the log ended
# in "done" (sd:1201). Reading the log makes the exit code and the log agree,
# because the log is the one record both paths write.
last_outcome() { # job
  last_log_line "$1" '(done|FAILED rc=[0-9]+)' | awk '{print $3}'
}

# The newest "[job] <time> <outcome>" line, outcome being an ERE. local-maintenance
# rotates an oversized log by copying its tail to <job>.log.1 and emptying
# <job>.log, so a run that finished just before the rotation is on record only
# in the .1 file (sd:7235: a nightly job that exited 0 at 02:50 was called
# "never finished" after the 03:45 rotation). The live log is newer than the
# .1 file, so it answers first and the .1 file only when the live log has no
# such line. The job's `.stamp` holds a run's times too, but not what the
# log records for a run that skipped or died, and its time is UTC where the
# log's carries the offset the callers compare; the log stays the one source.
last_log_line() { # job, outcome ERE
  local f line log
  log="$(job_files_dir "$1")/$1.log"
  for f in "$log" "$log.1"; do
    line=$(grep -oE "^\[$1\] [0-9T:+-]+ $2" "$f" 2>/dev/null | tail -1)
    if [ -n "$line" ]; then printf '%s\n' "$line"; return 0; fi
  done
}

# Exit codes are CLAUDE.md convention 6, and local-health-check reads them:
# 0 healthy, 3 nothing to check (no job in this list is installed here), 1 a
# job whose evidence says its last run failed and nothing has recorded a
# success since.
#
# launchd's failure is the default, and only a recorded success retires it;
# see `job_is_broken` for the ladder and the round it came from. An installed
# job that nothing has an opinion about -- no launchd verdict, no record, an
# empty log -- is not healthy, it is unknown, and 0 is the one answer it must
# not give: local-health-check drops launchd's counter for a <prefix>.cron.*
# label on a 0 here, so a 0 with nothing behind it retires the only evidence
# left (the #486 review, third round). An empty log is the state a job has
# after `install` and before its first slot, and also after someone truncates
# the log of a job that is failing. Those two are indistinguishable from here,
# so this reports the second and accepts the false positive on the first.
#
# A job launchd is running right now is named rather than judged. launchd
# counted that run when it spawned it and the run has not recorded an outcome
# yet, and a sweep asking about the job it is itself running -- which is what
# local-health-check does -- would otherwise read its own slot as a run nobody
# recorded.
#
# The verdict is the first line of stdout. local-health-check quotes that line
# as the finding text when this exits 1, and a per-job heading there read
# "local-cron-jobs: === <job> ===", naming no fault (sd:1387). So
# the per-job detail goes to a scratch file and prints after the verdict.
#
# An abandoned run is its own verdict, neither broken nor healthy (sd:1259).
# A run that started, recorded nothing and whose process is gone left no
# evidence the job fails -- `job_is_broken` rightly says so -- but hiding it
# made a killed hand run invisible whenever launchd's last scheduled exit was
# 0. It is named in the verdict line and the exit code stays 0: reporting it
# as broken is how 41 of 41 jobs once read as failing.
cmd_status() {
  local jobs="${1:-}" job installed=0 broken=0 broken_jobs="" abandoned_jobs="" body
  [ -n "$jobs" ] || jobs="$(all_jobs)"
  body="$(mktemp)"
  {
  for job in $jobs; do
    echo "=== $job ==="
    if [ -f "$(plist_for "$job")" ]; then
      installed=$((installed + 1))
      # The installed plist decides, not the job file: it is what launchd runs.
      grep -q StartCalendarInterval "$(plist_for "$job")" ||
        echo "  schedule: manual; runs only when started (launchctl kickstart)"
      if launchd_is_running "$job"; then
        echo "  a run is in progress; launchd has counted it and it has" \
             "not recorded an outcome yet"
      # A live hand run first: it is the recovery from whatever the last run
      # recorded, and a failure verdict would hide it behind FAIL.
      elif attempt_is_dangling "$job" && lock_is_live "$(job_files_dir "$job")/.$job.flock"; then
        echo "  a hand run is in progress; it has not recorded an outcome yet"
      elif job_is_broken "$job"; then
        broken=$((broken + 1))
        broken_jobs="$broken_jobs $job"
      elif attempt_is_dangling "$job"; then
        echo "  abandoned: a run started, recorded no outcome, and its" \
             "process is gone (killed, or the machine lost power)"
        abandoned_jobs="$abandoned_jobs $job"
      fi
    # A runner's step has no plist, and its run holds the same lock (sd:16007).
    elif lock_is_live "$(job_files_dir "$job")/.$job.flock"; then
      echo "  a run is in progress; it has not recorded an outcome yet"
    fi
    if is_loaded "$job"; then
      # These are launchd's own counters, and they count only what launchd
      # spawned. A scheduled fire is counted: the plist runs this script's
      # `exec` verb, so launchd owns that process. A hand-run `run` or `exec`
      # executes in the caller's shell instead and never reaches launchd, so
      # it leaves `runs` untouched -- which read as "this job has never run"
      # to someone who had just run it by hand, and to an audit that concluded
      # a newly installed mail job was not sending. Label them rather than
      # keeping a second counter: a script-side tally would drift from both
      # launchd and the log, and the log below already records every run
      # through either path.
      echo "  --- launchd, scheduled runs only (a hand-run does not count) ---"
      launchd_fields "$job" | sed 's/^/  /'
    else
      echo "  not loaded"
    fi
    if [ -f "$(job_files_dir "$job")/$job.log" ]; then
      echo "  --- job log, every run (hand or scheduled) ---"
      tail -n 3 "$(job_files_dir "$job")/$job.log" | sed 's/^/  /'
    fi
  done
  if [ -s "$FAIL_LOG" ]; then
    echo "=== recent failures ==="
    local unresolved
    unresolved=$(grep ' FAILED rc=' "$FAIL_LOG" | tail -n 20 | while read -r line; do
      failure_resolved "$(echo "$line" | awk '{print $2}')" \
                       "$(echo "$line" | awk '{print $1}')" || echo "$line"
    done)
    if [ -n "$unresolved" ]; then
      echo "$unresolved" | tail -5
    else
      echo "  none outstanding — $(grep -c . "$FAIL_LOG") logged, every one followed by a successful run"
    fi
  fi
  } > "$body"
  if [ "$broken" -gt 0 ]; then
    echo "local-cron-jobs: FAIL — $broken job(s) whose last run failed:$broken_jobs${abandoned_jobs:+; abandoned run(s):$abandoned_jobs}"
  elif [ "$installed" -eq 0 ]; then
    echo "local-cron-jobs: SKIP — no job in this list is installed here"
  else
    echo "local-cron-jobs: OK — $installed job(s) installed, none failing${abandoned_jobs:+; abandoned run(s):$abandoned_jobs}"
  fi
  cat "$body"
  rm -f "$body"
  [ "$installed" -gt 0 ] || return 3
  [ "$broken" -eq 0 ] || return 1
  return 0
}

# A failure the job has since recovered from is history, not a problem. Three
# jobs failed one morning here, all three were fixed within the hour, and
# every status for the rest of the day still led with them — which is how a
# real failure gets read as more of the same. Compares against the last
# "[job] <ts> done" the job's own log recorded.
#
# String comparison, not date arithmetic: the timestamps are ISO 8601 with the
# same machine's UTC offset on both lines, so lexicographic order is
# chronological order. It would not be across an offset change (a DST shift
# mid-day), and the cost of being wrong there is showing a resolved failure
# for one day — cheaper than parsing dates in POSIX sh.
failure_resolved() { # job, failure-timestamp
  local job="$1" ts="$2" last
  # No plist here: the job was retired or uninstalled and will never log
  # `done` again, so its old failure is nothing to act on (sd:3212).
  [ -f "$AGENT_DIR/$(label_for "$job").plist" ] || return 0
  last=$(last_log_line "$job" 'done' | awk '{print $2}')
  # shellcheck disable=SC3012 # macOS sh is bash, which has [ \> ]
  [ -n "$last" ] && [ "$last" \> "$ts" ]
}

cmd_logs() {
  local job="$1" lines="${2:-40}"
  lines="$(decimal "$lines" 999999999)" || {
    echo "usage: cron-jobs.sh logs <job> [lines]: [lines] is a whole number" >&2
    return 1
  }
  tail -n "$lines" "$(job_files_dir "$job")/$job.log"
}

# Is the automation layer itself alive? For every job installed on this
# machine, compare the age of its last finished run against the cadence
# implied by its schedule (weekday pinned = weekly, day-of-month pinned =
# monthly, else daily, each with slack). A job whose LaunchAgent silently
# stopped firing — machine asleep/off at its slot, plist unloaded, launchd
# wedged — never writes a failure; this is the check that notices the
# silence. A stale job prints an SD_REPORT_ATTENTION line, so the run's
# report reaches Reports and Today.
#
# The age is the last "done" or "FAILED rc=N" line, not the log's mtime: a
# run skipped on the lock still writes a line, and kept a wedged job green
# (sd:3538). With no such line, the age is the install time (plist mtime).
#
# One line per stale job: its name and the run or install it is stale since,
# not its age and not the date. The ingest's reason is the run's set of lines:
# a job still stale a night later folds into the open report, a smaller set
# folds into it too (pack sd:4658), and a new stale job, or one that ran and
# stopped again, opens its own report and closes the older one on this host,
# with the exceptions the README names (pack sd:4641). The host stays in each
# line, as every host files under one job name.
# The widest gap between two hours that hold a slot, in seconds, from a
# job's hour field alone: 1 h for `*`, N h for `*/N`, the widest gap of
# a list. The minute field is not read, so a job with several slots in
# an hour has a gap of one hour. Fails for one slot a day and for a
# field it cannot read.
slot_gap() { # hour field
  local hours h first="" prev="" gap=0
  hours="$(expand_field "$1" 24 0)" || return 1
  [ -n "$hours" ] || { echo 3600; return 0; }
  for h in $(printf '%s\n' "$hours" | tr ',' '\n' | sort -n -u); do
    h="${h#"${h%%[!0]*}"}"; h="${h:-0}"
    [ -n "$first" ] || first="$h"
    [ -z "$prev" ] || [ $((h - prev)) -le "$gap" ] || gap=$((h - prev))
    prev="$h"
  done
  [ "$prev" != "$first" ] || return 1
  [ $((first + 24 - prev)) -le "$gap" ] || gap=$((first + 24 - prev))
  echo $((gap * 3600))
}

# When this machine last booted or woke, as an epoch; 0 when neither reads.
awake_since() {
  local at latest=0
  for at in $(sysctl -n kern.waketime kern.boottime 2>/dev/null \
      | sed -n 's/.*[^u]sec = *\([0-9][0-9]*\).*/\1/p'); do
    [ "${#at}" -gt 12 ] || [ "$at" -le "$latest" ] || latest="$at"
  done
  echo "$latest"
}

cmd_watchdog() {
  local job dom dow max age ref now last at reason since="" gap short woke
  now=$(date +%s)
  woke="$(awake_since)"
  for job in $(all_jobs); do
    [ -f "$(plist_for "$job")" ] || continue  # not installed on this machine
    [ "$job" = "watchdog-daily" ] && continue # its own log is this run
    # One job that will not load (a refused rule list, a bad schedule) is
    # named, not allowed to end the run before the others report (sd:14085).
    if reason="$(job_loads "$job" 2>&1)"; then :; else
      reason="$(printf '%s\n' "$reason" | sed -n '1s|^ERROR: [^ ]*\.job: ||p;1q')"
      since="$since$job: job definition does not load
"
      echo "INVALID $job (${reason:-see cron-jobs.sh list $job})"
      continue
    fi
    load_job "$job"
    # A prompt job that neither names its tools nor opts in runs with every
    # permission skipped: flag it until it migrates (sd:13576).
    if [ -n "$JOB_PROMPT" ] && [ -z "$JOB_ALLOWED_TOOLS" ] && [ -z "$JOB_UNRESTRICTED" ]; then
      since="$since$job: unrestricted prompt job, no JOB_ALLOWED_TOOLS
"
      echo "UNRESTRICTED $job"
    fi
    # A manual job has no cadence to fall behind.
    if [ "$JOB_SCHEDULE" = manual ]; then echo "manual  $job"; continue; fi
    set -f
    # shellcheck disable=SC2086
    set -- $JOB_SCHEDULE
    set +f
    dom="$3"; dow="$5"
    short=""
    if [ "$dow" != "*" ]; then max=$((8 * 86400))
    elif [ "$dom" != "*" ]; then max=$((32 * 86400))
    else
      max=$((26 * 3600))
      # Several slots a day: 26 h let a 5-minute or hourly job that
      # stopped read `ok` for up to two days of 10:00 runs. Its age is
      # the widest gap between two hours that hold a slot, its limit (a
      # run may last that long while later slots skip) and an hour for a
      # late start: 4 h for an hourly job with the default limit, and
      # 2 h 5 m for a 5-minute job with a 5-minute limit, as the gap
      # counts hours. No limit keeps 26 h: such a run may last any time.
      if gap="$(slot_gap "$2")" && [ "$JOB_TIMEOUT_SECONDS" -gt 0 ] \
          && [ $((gap + JOB_TIMEOUT_SECONDS + 3600)) -lt "$max" ]; then
        max=$((gap + JOB_TIMEOUT_SECONDS + 3600)) short=1
      fi
    fi
    # A paused routine's skip is a tick: launchd still fires it (sd:12279).
  last=$(last_log_line "$job" '(done|FAILED rc=[0-9]+|skipped: paused)' | awk '{print $2}')
    if [ -z "$last" ]; then
      at=$(stat -f %m "$(plist_for "$job")")
      ref="never finished a run, installed"
    elif at=$(date -j -f '%Y-%m-%dT%H:%M:%S%z' "$last" +%s 2>/dev/null); then
      ref="last finished run"
    else
      # An unreadable time is unknown, not fresh: name it.
      echo "STALE   $job (cannot read the time of its last run: $last)"
      since="$since$job: cannot read $last
"
      continue
    fi
    age=$(( now - at ))
    # A machine that slept through the slots owes them only once it has
    # been awake that long: on wake, launchd starts this run and the
    # missed slots together. 26 h stays the ceiling whatever the wake
    # time: a laptop's watchdog runs at wake, so without it a job that
    # stopped a week ago read `ok` every morning.
    if [ "$age" -gt "$max" ] && { [ -z "$short" ] || [ $((now - woke)) -gt "$max" ] || [ "$age" -gt $((26 * 3600)) ]; }; then
      since="$since$job: $ref $(date -r "$at" '+%Y-%m-%d %H:%M')
"
      echo "STALE   $job ($ref $(( age / 3600 ))h ago)"
    else
      echo "ok      $job"
    fi
  done
  if [ -z "$since" ]; then
    echo "watchdog: all installed jobs alive"
    return 0
  fi
  echo "fix: cron-jobs.sh status <job>; if the plist is stale, cron-jobs.sh install <job>. If the machine was off/asleep at the slot, launchd coalesces on wake — a still-stale job here means it did not."
  printf '%s' "$since" | awk -v p="SD_REPORT_ATTENTION: watchdog on $(hostname -s): " 'NF { print p $0 }'
}

# Has machine-setup recorded a profile here? Its cron stage then owns the set
# of jobs this machine runs: <profile>.cron, common.cron and the host folder.
# --all reads every shared job instead, so a satellite loaded every hub job
# (sd:3186). The state folder is machine-setup's
# STATE_DIR. One this run cannot search may hold a profile, so it counts as one.
profile_recorded() {
  local state="${MACHINE_SETUP_STATE:-$HOME/.config/machine-setup}"
  [ -z "${MACHINE_SETUP_PROFILE:-}" ] || return 0
  [ ! -e "$state/profile" ] || return 0
  [ -d "$state" ] && [ ! -x "$state" ]
}

each_or_one() { # cmd, target
  local cmd="$1" target="$2" j
  if [ "$target" = "--all" ]; then
    # --all is every job in the job folders: the shared jobs folder plus this
    # host's folder (and any extra directory); other hosts' folders are never
    # read. install and verify refuse it where a profile names the set;
    # uninstall still clears all.
    if [ "$cmd" != cmd_uninstall ] && profile_recorded; then
      echo "cron-jobs.sh: ${cmd#cmd_} --all ignores this machine's profile, so it is refused here (sd:3186)" >&2
      echo "  run: local-machine-setup/machine-setup.sh update cron   (a dry run; add --apply to change)" >&2
      echo "  or name one job: cron-jobs.sh ${cmd#cmd_} <job>" >&2
      return 1
    fi
    local rc=0 failed=""
    for j in $(all_jobs); do "$cmd" "$j" || { rc=1; failed="$failed $j"; }; done
    [ -z "$failed" ] || echo "${cmd#cmd_} failed for:$failed" >&2
    return $rc
  else
    "$cmd" "$target"
  fi
}

# After a move, a plist still naming the checkout's logs/ has launchd
# open <job>.log there before each run, and the next move parks it
# (sd:14080: 40 park folders in an hour). Each such job goes to the
# reinstall helper, which waits for its run, then installs a plist that
# logs to HOME. A queue that fails is retried at the next move, which
# launchd's next run of that job brings; a loaded helper is left alone.
# Only a run queues, once it holds its lock (cmd_exec): a read-only or
# refused command reinstalled jobs, and a queue before the lock let the
# helper find it free and boot out the run that asked (review).
requeue_moved_logs() {
  local j plist old
  old="<string>$(xml_escape "$ROOT/logs/")"
  for j in $(all_jobs); do
    plist="$(plist_for "$j")"
    { [ -f "$plist" ] && grep -qF "$old" "$plist"; } || continue
    if [ -f "$(helper_plist_for "$j")" ] &&
       launchctl print "$DOMAIN/$(reinstall_label "$j")" >/dev/null 2>&1; then
      continue
    fi
    # A child: load_job exits on a broken job file, and errexit is off here.
    ( load_job "$j" && ensure_job_launch && defer_install "$j" ) >&2 ||
      echo "cron-jobs.sh: $j: its plist still logs to $ROOT/logs; reinstall not queued, the next move retries" >&2
  done
}

# One usage line for help and the no-arg error, so neither drifts (sd:3541).
USAGE="usage: cron-jobs.sh list [job]|dirs|install <job>|--all|verify [job]|uninstall <job>|--all|run <job>|exec <job>|status [job]|logs <job> [lines]|watchdog|test"

# A job's name, never a path (sd:15853): `logs ../../x` and `status
# ../../x` printed any .log file on the machine, and `list ../../x`
# loaded any .job file, which runs its text. The night triage's model
# holds these verbs.
# A space or a wildcard too: `status` splits its argument on spaces, so
# `x .hidden` passed as one string and then named a dot file.
plain_job() { # name, the verb's usage words
  case "$1" in
    */* | .* | *[[:space:]]* | *\** | *\?* | *\[*)
      echo "usage: cron-jobs.sh $2: <job> is one job's name: no path, space or wildcard" >&2; return 1 ;;
  esac
}

case "${1:-}" in
  list)      plain_job "${2:-}" "list [job]" || exit 1
             if [ -n "${2:-}" ]; then cmd_list_one "$2"; else cmd_list; fi ;;
  dirs)      cmd_dirs ;;
  watchdog)  cmd_watchdog ;;
  install)   [ -n "${2:-}" ] || { echo "usage: cron-jobs.sh install <job>|--all" >&2; exit 1; }
             each_or_one cmd_install "$2" ;;
  verify)    each_or_one cmd_verify "${2:---all}" ;;
  uninstall) [ -n "${2:-}" ] || { echo "usage: cron-jobs.sh uninstall <job>|--all" >&2; exit 1; }
             each_or_one cmd_uninstall "$2" ;;
  reinstall-after-run)
             [ -n "${2:-}" ] || { echo "usage: cron-jobs.sh reinstall-after-run <job>" >&2; exit 1; }
             cmd_reinstall_after_run "$2" ;;
  run|exec)  [ -n "${2:-}" ] || { echo "usage: cron-jobs.sh $1 <job>" >&2; exit 1; }
             plain_job "$2" "$1 <job>" || exit 1
             cmd_exec "$2" ;;
  status)    plain_job "${2:-}" "status [job]" || exit 1
             cmd_status "${2:-}" ;;
  logs)      [ -n "${2:-}" ] || { echo "usage: cron-jobs.sh logs <job> [lines]" >&2; exit 1; }
             plain_job "$2" "logs <job> [lines]" || exit 1
             cmd_logs "$2" "${3:-}" ;;
  test)      shift
             [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$ROOT/../lib/hand-run.sh" cron-jobs "$@"
             export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
             exec "${PYTHON:-python3}" -m unittest discover -s "$ROOT/tests" -t "$ROOT" "$@" ;;
  -h|--help|help)
    echo "$USAGE"
    cat <<'HELPEOF'

  list         jobs, schedules, installed state, the folder each came from;
               exits 1, naming it, for a job install could not install.
               With <job>: `file: <path>` the lookup picks, then exits 1
               unless the job loads and renders as install does. Read only.
  dirs         the job folders, one per line, in lookup order
  install      generate plist + load into launchd (<job>, or --all for
               every job in the job directories: shared plus this host's)
  verify       compare each installed plist against what the generator
               produces now (<job> or --all); exits 1 on any STALE. Read
               only — never touches launchd.
               install --all and verify --all ignore the machine-setup
               profile, so they refuse and exit 1 where one is recorded
               (MACHINE_SETUP_STATE/profile or MACHINE_SETUP_PROFILE);
               there `machine-setup.sh update cron` owns the job set.
  uninstall    unload + remove plist (<job> or --all)
               install and uninstall refuse and exit 1 while a run holds
               the job's lock: `bootout` would stop it. Retry after it ends.
               Asked from inside that job's own run, install instead loads
               a one-shot helper, <prefix>.cron-reinstall.<job>, and exits 0
               with `deferred:`; the helper installs once the run ends.
  run          run a job once now, foreground — output goes to the terminal
               and to the job's log, so a hand-run clears an outstanding
               failure the same way a scheduled run does; where launchd
               prints no coalition for the label, only the next passing
               scheduled run clears it (sd:4920). A job whose routine (the
               `sys.routine` row its file reads) is `paused` skips, run
               or exec, logs `skipped: paused` and exits 0 (sd:12279)
  status       launchd state, last exit, log tail, recent failures. Exits 0
               healthy, 3 when no job asked about is installed here, 1 when
               the evidence says a job's last run failed and nothing has
               recorded a success since.
               local-health-check reads these codes.
               launchd's `last exit code` stands by default, and only a
               recorded later success retires it. That counter moves when
               launchd spawns a run and never when a hand-run fixes a job,
               which is what sd:1201 is about -- so a completed run writes its
               own exit code beside the log, in `logs/.<job>.runs`:
               `exit=<code>`, always, plus
               `runs=<n>`/`lifetime=<coalition id>`/
               `boot=<kern.boottime sec>` when launchd can supply them.
               `exit=` is the outcome, written by the run that reached it;
               the log's last line decides only for a label that is not
               loaded and has no record. The other three
               say which run it was, and all three must match launchd before
               the record may supersede launchd's verdict: the counter, the
               coalition id, which changes on every bootstrap including a
               reload inside one boot, and the boot token, which separates the
               boots across which that id repeats. A record without them still
               reports a failure it holds, and still outranks the log; it just
               cannot retire launchd's.
               Anything else is silence, not a verdict: no record, a record in
               an earlier format, a record from another lifetime, a lifetime
               launchd has spawned nothing in, a label launchd does not hold.
               A job with no outcome anywhere is unknown and is reported,
               except where launchd itself reports `runs = 0` and
               `last exit code = (never exited)`: it has not run the job, so
               the job is pending rather than unknown.
               Silence suppresses no failure and invents none -- launchd's own
               exit decides, and where launchd holds no verdict either the
               last recorded outcome does, and failing that the log. A job
               launchd reports as running is named rather than judged, because
               its run has recorded no outcome yet.
               A run that started and recorded nothing withdraws a
               recorded success, because launchd's counter cannot see a hand
               run and two of them carry the same identity. `logs/.<job>.attempt`
               is written before the command runs and removed when an outcome
               is recorded; what survives it is a run no trap could see. It
               adds no failure of its own -- it leaves launchd's evidence to
               decide -- and a marker from an earlier boot is debris.
  logs         tail a job's log (default 40 lines)
  watchdog     flag installed jobs with no finished run within their cadence
               (daily/weekly/monthly from the schedule; a job with slots
               in several hours of a day: the widest gap between two such
               hours, one hour at least, its limit and an hour, counted
               only while the machine is awake, 26 h at most); a stale job
               prints an SD_REPORT_ATTENTION line, so its report reaches
               Reports and Today
  exec         internal: what the LaunchAgent invokes
  reinstall-after-run
               internal: what the reinstall helper invokes; waits up to
               CRON_JOBS_REINSTALL_WAIT seconds (14400) for the run to end
  test         run the unittest suite in tests/ (extra args go to unittest)

configuration: <config> is ${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}
  <config>/cron-jobs/jobs/*.job  the shared job definitions, every machine
                                 (examples/ has samples)
  <config>/cron-jobs/jobs/<host>/*.job
                                 this machine's own jobs; one here overrides
                                 a same-named shared job. Other hosts'
                                 folders are ignored. `list` shows the FROM
                                 folder of each job.
  <config>/cron-jobs/.env        the variables below; an exported value wins
                                 (copy local-cron-jobs/.env.example)
  CRON_JOBS_EXTRA_DIRS       colon-separated extra job directories; a job
                             there overrides a same-named one in
                             <config>/cron-jobs/jobs
  CRON_JOBS_HOST             <host> above (default `hostname -s`), lower-cased
  SYSTEM_TOOLS_LABEL_PREFIX  launchd label prefix (default local.system-tools)
HELPEOF
    exit 0
    ;;
  *)
    echo "$USAGE" >&2
    exit 1
    ;;
esac
