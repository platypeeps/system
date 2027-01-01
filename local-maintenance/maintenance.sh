#!/bin/sh
# Nightly machine maintenance: installs pending OS/App Store updates, docker prune
# (Sundays), exited containers and brew/npm/uv caches (nightly), idle cargo target/ folders in ~/worktrees and ~/repos, backup freshness,
# certificate expiry, log rotation, disk space.
# Checks come from maintenance.conf plus maintenance.<profile>.conf in
# <config>/maintenance/ (outside the checkout);
# findings go to the run's report, which Reports and Today show.
# Usage: maintenance.sh run|check|uv-prune|uv-prune-plist|move|test
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"
. "$DIR/../lib/bounded.sh"
. "$DIR/../lib/mas_app.sh"
. "$DIR/../lib/brew_python.sh"

CONF_DIR="$(st_config_dir maintenance)"
CONF="$CONF_DIR/maintenance.conf"

# Some checks only make sense on one machine, so they live in
# maintenance.<profile>.conf, read after the common file. The profile comes from
# the same state file machine-setup records, so there is one answer per machine
# and nothing new to keep in sync. Both conf files live in <config>/maintenance/;
# the committed maintenance.conf.example is the starting point.
STATE_DIR="${MACHINE_SETUP_STATE:-$HOME/.config/machine-setup}"
PROFILE="${MAINTENANCE_PROFILE:-}"
if [ -z "$PROFILE" ] && [ -f "$STATE_DIR/profile" ]; then
  PROFILE=$(head -1 "$STATE_DIR/profile")
fi
PROFILE_CONF=""
if [ -n "$PROFILE" ] && [ -f "$CONF_DIR/maintenance.$PROFILE.conf" ]; then
  PROFILE_CONF="$CONF_DIR/maintenance.$PROFILE.conf"
fi

usage() { echo "usage: $(basename "$0") run|check|probe|uv-prune|uv-prune-plist|move|test" >&2; exit 1; }

LABEL_PREFIX="$(st_label_prefix)"
UV_PRUNE_LABEL="$LABEL_PREFIX.uv-cache-prune"

# uv-prune: run at login by the uv-cache-prune LaunchAgent ($UV_PRUNE_LABEL,
# rendered from uv-cache-prune.plist.template by `uv-prune-plist`).
# `uv cache prune` needs uv's cache lock to itself, and a long-lived uv server
# holds it while it runs, so a prune taken later in the day waits and gives up.
# At login the only such server is the Google Workspace MCP, a KeepAlive
# LaunchAgent: pause it, prune only when no other uv process is left, then
# start it again whatever the prune did. Never --force: uv's lock is what
# keeps a concurrent uv safe, so a prune that cannot take it does nothing.
#
# An unloaded agent is an outage KeepAlive cannot end, because launchd no
# longer knows the agent. So each paused label is written to UV_PRUNE_STATE
# before its bootout and removed only once the agent is loaded again. A run
# that finds a record restores it first and prunes nothing. The exit status
# is nonzero only while an agent stays down, and the plist's KeepAlive
# (SuccessfulExit false) makes launchd run this again until it is restored.
# kev is not on the list: it serves from its venv's python and runs no uv
# process, so pausing it only made it reload its model (sd:9556).
UV_PRUNE_PAUSE="${UV_PRUNE_PAUSE-$LABEL_PREFIX.google-workspace-mcp}"
UV_PRUNE_STATE="${UV_PRUNE_STATE:-$HOME/.local/state/uv-prune/paused}"
# Claude sessions use their own uv cache (UV_CACHE_DIR in the
# claude_settings.py baseline, sd:9848): each session's uvx MCP proxy holds
# its cache's lock while the session lives, and is never signalled. So the
# nightly run prunes the main cache only, and the login run, when no session
# is up yet, prunes this one too. Empty: no session cache.
UV_PRUNE_SESSION_CACHE="${UV_PRUNE_SESSION_CACHE-$HOME/.cache/uv-claude}"
# Print the pids of the processes that hold a cache's lock file open. A
# holder of another cache, such as a session's, does not count.
uv_holders() {
  lsof=$(command -v lsof 2>/dev/null) || lsof=/usr/sbin/lsof
  "$lsof" -t "$1/.lock" 2>/dev/null
}
uv_prune() {
  uid=$(id -u)
  paused=""
  if [ -s "$UV_PRUNE_STATE" ]; then
    paused=$(cat "$UV_PRUNE_STATE")
    echo "uv-prune: restoring agents a previous run left down:" $paused
    uv_prune_resume || return 1
    return 0
  fi
  if ! command -v uv >/dev/null 2>&1; then
    echo "uv-prune: uv is not installed; nothing to prune"; return 0
  fi
  # The main cache, even when the caller runs inside a session's cache.
  cache=$(env -u UV_CACHE_DIR uv cache dir 2>/dev/null) || cache="$HOME/.cache/uv"
  if [ ! -d "$cache" ]; then
    echo "uv-prune: no cache at $cache; nothing to prune"; return 0
  fi
  trap 'uv_prune_resume' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # `set -e` does not reach inside a function called from `||`, so every
  # write is checked by hand: no agent is unloaded unless its label is on
  # disk first, because without the record a failed restart is never retried.
  for label in $UV_PRUNE_PAUSE; do
    launchctl print "gui/$uid/$label" >/dev/null 2>&1 || continue
    if ! { mkdir -p "$(dirname "$UV_PRUNE_STATE")" && echo "$label" >> "$UV_PRUNE_STATE"; } 2>/dev/null; then
      echo "uv-prune: cannot record $label in $UV_PRUNE_STATE; skipped" >&2
      uv_prune_resume || return 1
      return 0
    fi
    paused="$paused $label"
    launchctl bootout "gui/$uid/$label" 2>/dev/null || true
  done
  # A uvx run, such as a Claude session's MCP proxy, is never signalled:
  # nothing here proves its client is gone, and a launcher can hand its
  # pipes on (operator ruling, sd:9460). The prune skips while one holds
  # the lock; the login prune after a reboot cleans the cache.
  uv_prune_cache "$cache" "${UV_PRUNE_WAIT:-20}"
  if [ -n "$UV_PRUNE_SESSION_CACHE" ] && [ -d "$UV_PRUNE_SESSION_CACHE" ]; then
    uv_prune_cache "$UV_PRUNE_SESSION_CACHE" 0
  fi
  uv_prune_resume || return 1
  return 0
}
# Prune one cache, waiting up to $2 seconds for its lock holders (the
# paused agents' uv and uvx) to exit; skip it while one is left.
uv_prune_cache() {
  waited=0
  while [ -n "$(uv_holders "$1")" ] && [ "$waited" -lt "$2" ]; do
    sleep 1; waited=$((waited + 1))
  done
  pids=$(uv_holders "$1")
  if [ -n "$pids" ]; then
    # Name them by executable and pid, so a finding says which process to
    # stop (sd:9377). Never the arguments: they can carry a token or path.
    # Homebrew's uvx execs `uv tool uvx`, so its comm is `uv`: read the
    # first three words of a `uv`'s arguments to name it uvx (sd:10385).
    holders=$(ps -A -o pid= -o comm= 2>/dev/null | awk -v pids=" $(echo $pids) " '
      { pid = $1; if (index(pids, " " pid " ") == 0) next
        sub(/^ *[0-9]+ +/, ""); n = split($0, w, "/"); c = w[n]
        if (c == "uv") {
          a = ""; cmd = "ps -o args= -p " pid; cmd | getline a; close(cmd)
          split(a, x, " "); k = split(x[1], y, "/")
          if (y[k] == "uv" && x[2] == "tool" && (x[3] == "uvx" || x[3] == "run")) c = "uvx"
        }
        if (!(c in p)) o[++m] = c; p[c] = p[c] (p[c] == "" ? "" : " ") pid }
      END { for (i = 1; i <= m; i++) printf "%s%s pid %s", (i > 1 ? "; " : ""), o[i], p[o[i]] }')
    echo "uv-prune: holders: ${holders:-pid $(echo $pids)}"
    # Only uvx left: a session's long-lived tool run, such as an MCP
    # proxy, holds the lock for days; run skips that quietly (sd:9998).
    case $holders in
      *\;*) echo "uv-prune: another uv process holds the cache; skipped" ;;
      "uvx pid "*) echo "uv-prune: only uvx tool runs hold the cache; skipped" ;;
      *) echo "uv-prune: another uv process holds the cache; skipped" ;;
    esac
    return 0
  fi
  before=$(du -sk "$1" | cut -f1)
  prune_rc=0
  if [ "$1" = "$cache" ]; then
    env -u UV_CACHE_DIR UV_LOCK_TIMEOUT="${UV_PRUNE_LOCK_TIMEOUT:-60}" uv cache prune || prune_rc=$?
  else
    UV_CACHE_DIR="$1" UV_LOCK_TIMEOUT="${UV_PRUNE_LOCK_TIMEOUT:-60}" uv cache prune || prune_rc=$?
  fi
  after=$(du -sk "$1" | cut -f1)
  # A failed prune is logged, not returned: a nonzero exit makes launchd run
  # this again, which would pause the MCP again in a loop.
  echo "uv-prune: $1 $((before / 1024)) MB -> $((after / 1024)) MB (prune exit $prune_rc)"
}
# Start every paused agent again, retrying a failed bootstrap. An agent
# already loaded counts as restored. What stays down stays in the record and
# fails the run, naming the command that restores it by hand.
uv_prune_resume() {
  # Nothing paused: leave any record alone (the EXIT trap lands here too).
  [ -n "$paused" ] || return 0
  failed=""
  for label in $paused; do
    plist="$HOME/Library/LaunchAgents/$label.plist"
    tries=0
    until launchctl print "gui/$uid/$label" >/dev/null 2>&1 \
        || launchctl bootstrap "gui/$uid" "$plist" 2>/dev/null; do
      tries=$((tries + 1))
      if [ "$tries" -ge 3 ]; then
        echo "uv-prune: $label did not start again; run: launchctl bootstrap gui/$uid $plist" >&2
        failed="$failed $label"
        break
      fi
      sleep "${UV_PRUNE_RESUME_DELAY:-5}"
    done
  done
  paused=""
  if [ -n "$failed" ]; then
    # Replace the record only through a complete new copy, so a failed
    # write keeps the old one, which names every agent this one does.
    { printf '%s\n' $failed > "$UV_PRUNE_STATE.new" && mv "$UV_PRUNE_STATE.new" "$UV_PRUNE_STATE"; } 2>/dev/null \
      || echo "uv-prune: kept the old record in $UV_PRUNE_STATE; could not update it" >&2
    return 1
  fi
  rm -f "$UV_PRUNE_STATE"
}

PROBE=0
case "${1:-}" in
  run)   APPLY=1 ;;
  check) APPLY=0 ;;
  probe) APPLY=1; PROBE=1 ;;
  uv-prune)
    rc=0; uv_prune || rc=$?
    exit "$rc"
    ;;
  uv-prune-plist)
    # Print the login agent's plist, filled for this checkout and this user.
    # launchd passes the agent only the environment the plist names, so the
    # config root this run read goes in it, or uv-prune would read another.
    sed -e "s|@LABEL@|$UV_PRUNE_LABEL|g" -e "s|@DIR@|$DIR|g" \
        -e "s|@HOME@|$HOME|g" -e "s|@PAUSE@|$UV_PRUNE_PAUSE|g" \
        -e "s|@CONFIG@|$SYSTEM_TOOLS_CONFIG|g" \
        "$DIR/uv-cache-prune.plist.template"
    exit 0
    ;;
  move)
    # Move a path to the bulk storage root, check the copy, then link it
    # (sd:8797). The root is the workflow database's one setting.
    shift
    [ -n "${1:-}" ] || usage
    root=$("${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}/bin/sd" config get sd.bulk_storage_root 2>/dev/null) || root=""
    if [ -z "$root" ]; then
      echo "maintenance.sh move: sd.bulk_storage_root is not set or not read; set it with: sd config set sd.bulk_storage_root <dir>" >&2
      exit 1
    fi
    SYSTEM_TOOLS_LABEL_PREFIX="$LABEL_PREFIX" python3 "$DIR/bulk_move.py" "$root" "$@"; exit $?
    ;;
  test)
    shift
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: maintenance.sh run|check|probe|uv-prune|uv-prune-plist|move|test

  run    run all checks, apply the safe fixes (rotate oversized logs; docker
         system prune on Sundays; remove exited docker containers, run
         brew cleanup -s, npm cache clean and uv-prune nightly; delete
         cargo target/ folders under
         ~/worktrees and ~/repos untouched for 3 days and used by no process), and
         print the findings that need a human
         (what the maintenance-nightly cron job runs). With findings it prints
         an SD_REPORT_ATTENTION line, so the run's report reaches Reports and
         Today; nothing is mailed.
  check  read-only: run all checks and print findings and would-be fixes
         without changing anything.
  probe  sample free space once per filesystem the disk| lines name (what
         the disk-probe cron job runs every 15 minutes). Healthy: one line
         per filesystem, nothing else. Below a threshold: the safe cleanup
         of `run` (containers, caches, build output, session logs; no
         updates), under maintenance-nightly's lock, then free bytes before
         and after; still below, an SD_REPORT_ATTENTION line.
  uv-prune
         prune uv's cache (what the uv-cache-prune login agent runs;
         `run` runs it nightly too).
         Pauses the LaunchAgents in UV_PRUNE_PAUSE (default
         $SYSTEM_TOOLS_LABEL_PREFIX.google-workspace-mcp, prefix
         default local.system-tools), skips when any other uv process is
         left, never passes --force, and starts the paused agents again.
         Exits 1 only while a paused agent stays down; its label stays in
         ~/.local/state/uv-prune/paused, and the next run restores it first.
  uv-prune-plist
         print the login agent's plist (label
         $SYSTEM_TOOLS_LABEL_PREFIX.uv-cache-prune), filled from
         uv-cache-prune.plist.template for this checkout and $HOME.
  move <path> [folder]
         copy a file or folder to <bulk root>/<folder>/<path in its
         checkout>, check size and content per file, then replace the
         source with a symlink to the copy; a mismatch removes the copy.
         <folder> defaults to the checkout's name; outside a checkout it
         is required. The root is sd.bulk_storage_root. Refuses a path
         git tracks, build output (target/, node_modules/), a path a
         process holds (lsof), a missing or full bulk root, and an
         open pack run; it holds the cron jobs' locks meanwhile.
  test   run this tool's unit tests.

Checks are configured in <config>/maintenance/maintenance.conf (<config> is
$SYSTEM_TOOLS_CONFIG, default ~/.config/system; copy
local-maintenance/maintenance.conf.example there), plus
<config>/maintenance/maintenance.<profile>.conf for the ones only one machine wants (profile as
recorded by machine-setup; override with MAINTENANCE_PROFILE). Pipe-separated
directives, # comments allowed; a leading ~/ expands to $HOME:

  disk|<path>|<min-free-percent>      free space on the filesystem of <path>
                                      (a low one names the 5 largest entries
                                      directly under <path>); two paths on one
                                      filesystem are one check, at the higher
                                      threshold
  cert|<pem>|<warn-days>              x509 expiry within <warn-days>
  mount|<path>                        path is a mounted volume
  process|<name>|<label>              process is running (pgrep -x)
  age|<file>|<max-days>|<label>       file modified within <max-days>
  logs|<dir-or-file>|<max-mb>         rotate *.log files larger than <max-mb>
                                      (tail kept in <name>.1, file truncated
                                      in place so open writers keep going)

Beyond the conf: pending macOS updates (softwareupdate), pending App Store
updates (mas outdated); `run` installs both through sudo -A and
local-machine-setup's askpass, except a macOS update that needs a
restart, which stays a finding, and Xcode or the Command Line Tools while a
gate or a build runs, which the next run tries again. Also AI session logs past their retention (deleted via
scan-for-secrets.sh prune, which owns the retention and the directory list;
~/.claude/projects is not on it -- Claude Code deletes its own transcripts),
on Sundays `docker system prune -f` (images and containers only — volumes
are never pruned), and cargo target/ folders under ~/worktrees and ~/repos that nothing
wrote or ran for 3 days (only a folder holding CACHEDIR.TAG; the checkout
stays).
HELPEOF
    exit 0
    ;;
  *) usage ;;
esac

if [ ! -f "$CONF" ]; then
  echo "maintenance.sh: missing $CONF (copy local-maintenance/maintenance.conf.example to $CONF)" >&2
  exit 1
fi

TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT INT TERM
FINDINGS="$TMPD/findings"   # needs a human — the report needs attention
ACTIONS="$TMPD/actions"     # fixed automatically — listed in the report
KEYS="$TMPD/keys"           # what each finding is, for the report's reason
: > "$FINDINGS"; : > "$ACTIONS"; : > "$KEYS"

# finding TEXT [KEY]: KEY is TEXT without a measure that moves while the
# finding stays the same (a free-space percentage), so the reason's checksum
# does not move with it (sd:4182). Omitted, it is TEXT.
finding() { echo "- $1" >> "$FINDINGS"; echo "${2:-$1}" >> "$KEYS"; }
action()  { echo "- $1" >> "$ACTIONS"; }

# attention: one SD_REPORT_ATTENTION line per finding key; see the report's
# end for how the ingest folds them.
attention() {
  [ "$APPLY" -eq 1 ] && [ -s "$FINDINGS" ] || return 0
  awk -v p="SD_REPORT_ATTENTION: maintenance on $(hostname -s): " '
    /^[ \t]/ { sub(/^[ \t]+/, ""); if (NF) print p h " " $0; next }
    NF { h = $0; print p $0 }' "$KEYS"
}

expand() {
  # shellcheck disable=SC2088  # matching a literal leading ~/ on purpose
  case "$1" in
    "~/"*) echo "$HOME/${1#\~/}" ;;
    *)     echo "$1" ;;
  esac
}

# --- conf-driven checks ------------------------------------------------

# disk|<path>|<pct> lines collect here, and are checked together after the
# conf: two paths on one filesystem are one sample (sd:10426).
DISKS="$TMPD/disks"
: > "$DISKS"
disk_add() { # path min-free-percent
  case "$2" in
    ''|*[!0-9]*) finding "conf: bad disk threshold in $conf_name line $lineno: $raw"; return 0 ;;
  esac
  [ "$2" -le 100 ] || { finding "conf: bad disk threshold in $conf_name line $lineno: $raw"; return 0; }
  printf '%s\t%s\n' "$2" "$1" >> "$DISKS"
}

# df_line PATH: "<free %>\t<available KB>\t<mount point>", or nothing when
# df cannot stat it. Capacity is the first N% field after three numbers, so
# a filesystem name or mount point with a space in it still parses.
df_line() {
  df -Pk "$1" 2>/dev/null | awk 'NR == 2 {
    for (i = 5; i <= NF; i++)
      if ($i ~ /^[0-9]+%$/ && $(i-1) ~ /^[0-9]+$/ && $(i-2) ~ /^[0-9]+$/ && $(i-3) ~ /^[0-9]+$/) break
    if (i > NF) exit
    m = $(i+1); for (j = i + 2; j <= NF; j++) m = m " " $j
    c = $i; sub("%", "", c)
    printf "%d\t%s\t%s\n", 100 - c, $(i-1), m }'
}

# disk_sample: one line per filesystem, in conf order, as
# "low|ok\t<free %>\t<free bytes>\t<threshold>\t<path>", the path the
# first that names it and the threshold the highest; "error\t-\t-\t-\t<path>"
# for a path df cannot stat. One df per path, and no du.
disk_sample() {
  while IFS="$(printf '\t')" read -r pct path; do
    line=$(df_line "$path")
    if [ -z "$line" ]; then printf 'error\t%s\n' "$path"; else printf '%s\t%s\t%s\n' "$pct" "$line" "$path"; fi
  done < "$DISKS" | awk -F '\t' '
    { n++ }
    $1 == "error" { p = $2; for (i = 3; i <= NF; i++) p = p "\t" $i; out[n] = "error\t-\t-\t-\t" p; next }
    { p = $5; for (i = 6; i <= NF; i++) p = p "\t" $i
      if ($4 in at) { n--; if ($1 + 0 > t[at[$4]]) t[at[$4]] = $1 + 0; next }
      at[$4] = n; t[n] = $1 + 0; free[n] = $2; kb[n] = $3; path[n] = p }
    END { for (i = 1; i <= n; i++)
            if (i in out) print out[i]
            else printf "%s\t%d\t%.0f\t%d\t%s\n", (free[i] < t[i] ? "low" : "ok"), free[i], kb[i] * 1024, t[i], path[i] }'
}

# disk_report: the nightly check. A low filesystem is one finding, and one
# bounded du names its largest entries (sd:8799).
disk_report() {
  disk_sample > "$TMPD/disk.now"
  while IFS="$(printf '\t')" read -r state free bytes pct path; do
    case "$state" in
      error) finding "disk: cannot stat filesystem of $path" ;;
      low)   finding "disk: only ${free}% free on $path (threshold ${pct}%)$(largest "$path")" "disk: under ${pct}% free on $path" ;;
    esac
  done < "$TMPD/disk.now"
}

# largest PATH: "; largest: a 12G, b 3.1G, ..." for the 5 biggest entries
# directly under PATH, so the finding says what to clean (sd:8799). du's
# root line comes last and is dropped. Unreadable entries are skipped; a
# bounded du that times out prints nothing extra.
largest() {
  st_step 600 du -k -x -d 1 "$1" 2>/dev/null | sed '$d' | sort -rn | head -5 |
    awk -F '\t' '
      { n = $2; sub(/.*\//, "", n); k = $1
        if (k >= 1048576) s = sprintf("%.1fG", k / 1048576)
        else if (k >= 1024) s = sprintf("%.1fM", k / 1024)
        else s = k "K"
        out = out (NR > 1 ? ", " : "") n " " s }
      END { if (out != "") printf "; largest: %s", out }' || true
}

check_cert() { # pem warn-days
  if [ ! -f "$1" ]; then
    finding "cert: $1 missing"
    return 0
  fi
  if ! openssl x509 -checkend $(( $2 * 86400 )) -noout -in "$1" >/dev/null 2>&1; then
    end=$(openssl x509 -enddate -noout -in "$1" 2>/dev/null | sed 's/notAfter=//')
    finding "cert: $1 expires within $2 days (${end:-unreadable})"
  fi
}

check_mount() { # path
  # The mountpoint ends where the options start: " (opts)" on macOS, " type T (opts)" on Linux. A space alone
  # does not end it, or "/Volumes/Offsite Disk" counts as /Volumes/Offsite (sd:3718; mirror-sync's unmounted_volume).
  mount 2>/dev/null | ST_MNT=" on $1" awk '{ sub(/ \([^()]*\)$/, ""); sub(/ type [^ ]+$/, "")
    if (substr($0, length($0) - length(ENVIRON["ST_MNT"]) + 1) == ENVIRON["ST_MNT"]) found = 1 }
    END { exit !found }' || finding "mount: $1 is not mounted"
}

check_process() { # name label
  pgrep -xq "$1" 2>/dev/null || finding "process: $2 ($1) is not running"
}

# moved_home PATH: where a checkout log folder's files live since they
# moved under HOME (sd:13544), or the file of that name there; nothing
# for any other path. A maintenance.conf copied from the example before
# the move names the checkout's local-cron-jobs/logs, which then holds
# only its .gitkeep: its rules apply to both places.
moved_home() { # path
  case "$1" in
    */local-cron-jobs/logs|*/local-cron-jobs/logs/) echo "$HOME/.local/state/system/cron-jobs/logs" ;;
    */local-cron-jobs/logs/*) echo "$HOME/.local/state/system/cron-jobs/logs/${1##*/local-cron-jobs/logs/}" ;;
    */local-kev/logs|*/local-kev/logs/) echo "$HOME/.local/state/system/kev" ;;
    */local-kev/logs/*) echo "$HOME/.local/state/system/kev/${1##*/local-kev/logs/}" ;;
    */network-testing/logs|*/network-testing/logs/) echo "$HOME/.local/state/system/network-testing" ;;
    */network-testing/logs/*) echo "$HOME/.local/state/system/network-testing/${1##*/network-testing/logs/}" ;;
    */local-codebase-memory-mcp/codebase-memory-mcp.log) echo "$HOME/.local/state/system/codebase-memory-mcp/codebase-memory-mcp.log" ;;
  esac
}

check_age() { # file max-days label [moved-to]
  # A path whose files moved (moved_home) counts as touched when either
  # place is.
  if [ -n "${4:-}" ] && [ -e "$4" ]; then
    set -- "$1" "$2" "$3" "$4"
  else
    set -- "$1" "$2" "$3" ""
  fi
  if [ ! -e "$1" ] && [ -z "$4" ]; then
    finding "age: $3 — $1 missing"
    return 0
  fi
  # -H: a conf path that is a link reads its folder, not the link's own
  # mtime.
  if [ -z "$(find -H "$1" ${4:+"$4"} -mtime -"$2" 2>/dev/null)" ]; then
    finding "age: $3 — $1 not touched in over $2 day(s)"
  fi
}

# Rotation keeps the writer's open file descriptor valid: the tail is copied
# aside to <name>.1 (overwriting the previous archive) and the file is then
# truncated in place, never unlinked.
check_logs() { # dir-or-file max-mb
  max_bytes=$(( $2 * 1024 * 1024 ))
  if [ -f "$1" ]; then
    set -- "$1" "$2"; targets="$1"
  elif [ -d "$1" ]; then
    # -H: a conf path that is a link reads its folder's logs.
    targets=$(find -H "$1" -maxdepth 1 -name '*.log' 2>/dev/null)
  else
    finding "logs: $1 missing"
    return 0
  fi
  [ -n "$targets" ] || return 0
  echo "$targets" | while read -r f; do
    [ -f "$f" ] || continue
    size=$(wc -c < "$f" | tr -d ' ')
    [ "$size" -gt "$max_bytes" ] || continue
    mb=$(( size / 1024 / 1024 ))
    if [ "$APPLY" -eq 1 ]; then
      # A cron job's log rotates under the job's lock, and not while a lost
      # run report still points into it: truncation took the report's slice
      # (sd:8808). The lock is cron-jobs' `.<job>.flock`, taken as it takes it.
      # `.reporting.<run>` is a run killed while it filed its report.
      job_lock="$(dirname "$f")/.$(basename "$f" .log).flock"
      pending="$(dirname "$f")/.$(basename "$f" .log).unreported"
      inflight="$(dirname "$f")/.$(basename "$f" .log).reporting"
      # A job that runs every minute holds its lock at 03:45:00 too: one
      # attempt deferred its log every night (sd:11861). Retry for up to
      # MAINTENANCE_LOCK_WAIT seconds (default 10; the tests shorten it).
      lock_wait=${MAINTENANCE_LOCK_WAIT:-10}
      case "$lock_wait" in ''|*[!0-9]*) lock_wait=10 ;; esac
      rot_rc=0
      # The lock counts only while its path still names the file locked:
      # the move of cron-jobs' logs/ (sd:13544) can park it between the
      # open and the lock, and then the rotation waits for the next run.
      ( if [ -f "$job_lock" ]; then
          exec 8>>"$job_lock" || exit 9
          perl -e 'use Fcntl ":flock"; use Time::HiRes qw(sleep time); open(my $fh, ">&=", 8) or exit 2; my $end = time + $ARGV[0]; while (1) { last if flock($fh, LOCK_EX|LOCK_NB); time < $end or exit 1; sleep 0.5 } my @held = stat($fh); my @named = stat($ARGV[1]); exit(@held && @named && $held[0] == $named[0] && $held[1] == $named[1] ? 0 : 1)' "$lock_wait" "$job_lock" || exit 9
        fi
        [ ! -e "$pending" ] || exit 9
        # A whole run id only: a job named `<job>.reporting.x` has files
        # under the same glob.
        for r in "$inflight".*; do
          r="${r#"$inflight".}"
          case "$r" in
            [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z-[0-9]*)
              case "${r#*Z-}" in *[!0-9]*) ;; *) exit 9 ;; esac ;;
          esac
        done
        tail -n 2000 "$f" > "$f.1" && : > "$f" ) 2>/dev/null || rot_rc=$?
      if [ "$rot_rc" -eq 9 ]; then
        action "rotation of $f deferred: its job runs or holds an unrecorded report (${mb}MB)"
      elif [ "$rot_rc" -eq 0 ]; then
        action "rotated $f (${mb}MB > ${2}MB cap; tail kept in $(basename "$f").1)"
      else
        finding "logs: failed to rotate $f (${mb}MB)" "logs: failed to rotate $f"
      fi
    else
      action "[dry-run] would rotate $f (${mb}MB > ${2}MB cap)"
    fi
  done
}

# Not a pipeline: the check_* functions append to $FINDINGS through shell
# variables, and a subshell would swallow half of that.
read_conf() { # file
  conf_name=$(basename "$1")
  lineno=0
  while IFS= read -r raw; do
    lineno=$((lineno + 1))
    line=$(echo "$raw" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    case "$line" in ''|'#'*) continue ;; esac
    kind=${line%%|*}; rest=${line#*|}
    a1=${rest%%|*}; rest2=${rest#*|}
    a2=${rest2%%|*}; a3=${rest2#*|}
    a1=$(expand "$a1")
    # A probe reads only the disk lines; the nightly run checks the rest.
    [ "$PROBE" -eq 0 ] || [ "$kind" = disk ] || continue
    case "$kind" in
      disk)    disk_add "$a1" "$a2" ;;
      cert)    check_cert "$a1" "$a2" ;;
      mount)   check_mount "$a1" ;;
      process) check_process "$a1" "$a2" ;;
      age)     check_age "$a1" "$a2" "$a3" "$(moved_home "$a1")" ;;
      logs)    # Retired: nothing writes there, but an older conf names it (sd:16326).
               case "$a1" in */local-cswap/logs) [ -e "$a1" ] || continue ;; esac
               moved=$(moved_home "$a1")
               # A moved file is no longer in the checkout: only its HOME
               # copy is checked, or the rule reads missing (sd:14001).
               [ -n "$moved" ] && [ ! -e "$a1" ] && [ -e "$moved" ] ||
                 check_logs "$a1" "$a2"
               [ -z "$moved" ] || [ ! -e "$moved" ] || check_logs "$moved" "$a2" ;;
      *)       finding "conf: unknown directive in $conf_name line $lineno: $raw" ;;
    esac
  done < "$1"
}

read_conf "$CONF"
if [ -n "$PROFILE_CONF" ]; then
  read_conf "$PROFILE_CONF"
fi

# The probe (sd:10426): one sample per filesystem. Healthy, it prints that
# and stops: no du, no update, no cleanup. Under pressure it runs only the
# safe cleanup below, under maintenance-nightly's own lock so the two never
# clean at once, and remeasures at the end.
# ponytail: a cleanup that frees too little runs again each 15 minutes;
# add a back-off if that churn shows in the job log.
if [ "$PROBE" -eq 0 ]; then
  disk_report
else
  disk_sample > "$TMPD/disk.before"
  while IFS="$(printf '\t')" read -r state free bytes pct path; do
    if [ "$state" = error ]; then
      finding "disk: cannot stat filesystem of $path"
    else
      echo "disk: ${free}% free ($bytes bytes) on $path (threshold ${pct}%)"
    fi
  done < "$TMPD/disk.before"
  [ -s "$DISKS" ] || [ -s "$FINDINGS" ] || finding "disk: no disk| line to probe"
  # A probe that measured no filesystem is a failed run, never a pass.
  if ! grep -q '^low' "$TMPD/disk.before"; then
    if [ -s "$FINDINGS" ]; then
      echo "findings (need a human):"
      cat "$FINDINGS"
      attention
    fi
    grep -q '^ok' "$TMPD/disk.before" || exit 1
    exit 0
  fi
  # cron-jobs.sh's run lock for the job, in its LOG_DIR (sd:13544). Until
  # cron-jobs moves the files out of the checkout's logs/, the lock is the
  # checkout's: one made under HOME first would be a file in both, and the
  # move would park it. Once moved, logs/ stays a real folder holding only
  # its .gitkeep, and the lock is HOME's.
  # 3: the path no longer names the file locked. The move of cron-jobs'
  # logs/ (sd:13544) parked or moved it between the open and the lock,
  # and a lock the nightly run does not look at excludes nothing: choose
  # the folder again, then open and take (sd:14001).
  tries=0
  while [ "$tries" -lt 3 ]; do
    tries=$((tries + 1))
    lock_dir="$DIR/../local-cron-jobs/logs"
    held=""
    for e in "$lock_dir"/* "$lock_dir"/.[!.]* "$lock_dir"/..?*; do
      { [ -e "$e" ] || [ -L "$e" ]; } && [ "${e##*/}" != .gitkeep ] && held=1
    done
    if [ ! -d "$lock_dir" ] || [ -L "$lock_dir" ] || [ -z "$held" ]; then
      lock_dir="$HOME/.local/state/system/cron-jobs/logs"
      mkdir -p "$lock_dir"
    fi
    lock="$lock_dir/.maintenance-nightly.flock"
    exec 9>>"$lock" || { echo "maintenance.sh probe: cannot open the lock file $lock" >&2; exit 1; }
    taken=0
    # shellcheck disable=SC2016 # perl source
    perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", 9) or exit 2; flock($fh, LOCK_EX|LOCK_NB) or exit 1; my @held = stat($fh); my @named = stat($ARGV[0]); exit 3 unless @held && @named && $held[0] == $named[0] && $held[1] == $named[1]; exit 0' "$lock" || taken=$?
    [ "$taken" -eq 3 ] || break
  done
  if [ "$taken" -eq 1 ]; then
    echo "disk: below threshold, and maintenance-nightly holds its lock; its cleanup runs now"
    if [ -s "$FINDINGS" ]; then
      echo "findings (need a human):"
      cat "$FINDINGS"
      attention
    fi
    exit 0
  elif [ "$taken" -ne 0 ]; then
    echo "maintenance.sh probe: could not take the lock on $lock (perl exit $taken)" >&2
    exit 1
  fi
fi

# --- built-in checks ---------------------------------------------------

# softwareupdate and mas can hang on a night macOS stops answering permission
# checks (sd:2660), so each runs under a bound. Its step line goes to fd 3, the
# job log, and not into the output captured below (sd:3536).
exec 3>&2
# shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
ST_STEP_FD3=1

# A probe runs none of this: only the safe cleanup below (sd:10426).
if [ "$PROBE" -eq 0 ]; then
  # `run` installs what is pending (sd:6927) as root through sudo -A, which
  # asks machine-setup's askpass for the Keychain item's password (sd:6312).
  # Without the item sudo refuses, and the update stays a finding with
  # sudo's reason. An update that needs a restart stays a finding: a restart
  # is the operator's call.
  SUDO_ASKPASS="$DIR/../local-machine-setup/sudo-askpass.sh"
  export SUDO_ASKPASS

  # Pending macOS updates. softwareupdate needs the network and ~10-60s.
  SU="$TMPD/su"
  if st_step 300 softwareupdate -l > "$SU" 2>&1; then :; fi
  if grep -q '^\* Label' "$SU"; then
    # One line per update, "restart <label>" or "- <label>": the Title line
    # under a label says "Action: restart" when it needs one.
    awk '/^\* Label: / { if (l != "") print r " " l; l = substr($0, 10); r = "-"; next }
         l != "" && /Action: restart/ { r = "restart" }
         END { if (l != "") print r " " l }' "$SU" > "$TMPD/su.labels"
    : > "$TMPD/su.left"
    while read -r act label; do
      tools=0
      case $label in "Command Line Tools"*|Xcode*) tools=1 ;; esac
      # lib/reclaim.py: any exit but 0 is busy, a crash too (sd:14456).
      if [ "$APPLY" -eq 1 ] && [ "$act" != restart ] && [ "$tools" -eq 1 ] &&
        ! busy=$(python3 "$DIR/../lib/reclaim.py" idle < /dev/null); then
        action "deferred macOS update $label: ${busy:-the busy check failed}; the next run tries again"
      elif [ "$APPLY" -eq 1 ] && [ "$act" != restart ]; then
        if st_step 1800 sudo -A softwareupdate -i "$label" > "$TMPD/su.out" 2>&1; then
          action "installed macOS update $label"
          continue
        fi
        finding "macOS update install failed: $label: $(grep -v '^\[step ' "$TMPD/su.out" | tail -1)" \
          "macOS update install failed: $label"
      fi
      echo "    $label" >> "$TMPD/su.left"
    done < "$TMPD/su.labels"
    if [ -s "$TMPD/su.left" ]; then
      finding "macOS updates pending:"
      tee -a "$KEYS" < "$TMPD/su.left" >> "$FINDINGS"
    fi
  elif ! grep -q 'No new software available' "$SU"; then
    finding "softwareupdate check failed: $(grep -v '^\[step ' "$SU" | tail -1)"
  fi

  # Pending App Store updates. A check that failed or timed out found nothing,
  # which is not the same as nothing pending.
  if command -v mas >/dev/null 2>&1; then
    MAS="$TMPD/mas"
    mas_rc=0
    st_step 120 mas outdated > "$MAS" 2>/dev/null || mas_rc=$?
    if [ "$mas_rc" -eq 0 ] && [ "$APPLY" -eq 1 ] && [ -s "$MAS" ]; then
      # One app at a time, by the id in the first field (sd:7188): an update
      # storedownloadd never finishes holds mas at 0% until its bound, and
      # with all apps in one call every other app waited behind it.
      # ponytail: 600 s per app, enough for an Xcode-sized download; a night
      # with more than about ten stuck apps reaches the job's 2 h limit.
      # MAINTENANCE_MAS_BOUND is for the tests.
      mas_bound=${MAINTENANCE_MAS_BOUND:-600}
      # MAINTENANCE_APPLICATIONS_DIR is for the tests too.
      mas_apps=${MAINTENANCE_APPLICATIONS_DIR:-/Applications}
      # The apps it may quit, by id, are the operator's list (sd:7330).
      st_mas_bad_ids > "$TMPD/mas.bad"
      while IFS= read -r bad; do
        finding "MAS_QUIT_APP_IDS in shared.env: not an App Store id: $bad"
      done < "$TMPD/mas.bad"
      while IFS= read -r app; do
        id=$(echo "$app" | awk '{ print $1 }')
        # No id would make `mas upgrade` take every app at once again.
        case $id in ''|*[!0-9]*) continue ;; esac
        name=$(echo "$app" | sed -e 's/^ *[0-9]* *//' -e 's/ *([^()]*)$//')
        if ! busy=$(python3 "$DIR/../lib/reclaim.py" idle --mas-id "$id" < /dev/null); then
          action "deferred App Store upgrade $name: ${busy:-the busy check failed}; the next run tries again"
          continue
        fi
        # A running app makes the installer ask, and no one answers under
        # launchd (sd:7330): one the operator listed quits first, and opens
        # again after.
        quit_rc=0
        st_mas_quit "$mas_apps" "$id" "$name" || quit_rc=$?
        if [ "$quit_rc" -eq 1 ]; then
          finding "App Store upgrade skipped: $name: it did not quit within ${ST_MAS_QUIT_WAIT:-15} s" \
            "App Store upgrade skipped: $name"
        elif [ "$quit_rc" -ne 0 ]; then
          # Not listed: a TERM can lose its unsaved state.
          finding "App Store upgrade skipped: $name is running; quit it and the next run upgrades it" \
            "App Store upgrade skipped: $name"
        # mas upgrades as root and reads SUDO_UID for whose apps they are.
        elif ! st_step "$mas_bound" sudo -A mas upgrade "$id" < /dev/null > "$TMPD/mas.out" 2>&1; then
          finding "App Store upgrade failed: $name: $(grep -v '^\[step ' "$TMPD/mas.out" | tail -1)" \
            "App Store upgrade failed: $name"
        fi
        st_mas_reopen || finding "App Store app not reopened: $name" "App Store app not reopened: $name"
      done < "$MAS"
      mv "$MAS" "$MAS.before"
      st_step 120 mas outdated > "$MAS" 2>/dev/null || mas_rc=$?
      # An app the check no longer lists by id was upgraded. mas pads its
      # columns to the longest name listed, so a line can change while its
      # app stays pending. A failed check lists nothing and proves nothing.
      if [ "$mas_rc" -eq 0 ]; then
        while IFS= read -r app; do
          id=$(echo "$app" | awk '{ print $1 }')
          case $id in ''|*[!0-9]*) continue ;; esac
          awk -v id="$id" '$1 == id { found = 1 } END { exit !found }' "$MAS" ||
            echo "- upgraded App Store app $app"
        done < "$MAS.before" >> "$ACTIONS"
      fi
    fi
    if [ "$mas_rc" -ne 0 ]; then
      finding "App Store update check failed (mas outdated exit $mas_rc)"
    elif [ -s "$MAS" ]; then
      finding "App Store updates pending:"
      # mas pads its columns to the longest name listed; a key that kept the
      # padding moved when another app left the list (sd:7199).
      sed -e 's/^ *//' -e 's/  */ /g' -e 's/^/    /' "$MAS" | tee -a "$KEYS" >> "$FINDINGS"
    fi
  fi

  # Weekly docker prune, Sundays only: unused containers and dangling images.
  # Volumes are NEVER pruned — several local services keep state in them.
  if [ "$(date +%u)" = "7" ]; then
    if docker info >/dev/null 2>&1; then
      if [ "$APPLY" -eq 1 ]; then
        reclaimed=$(docker system prune -f 2>&1 | tail -1)
        action "docker system prune: $reclaimed"
      else
        action "[dry-run] would run docker system prune -f (Sunday)"
      fi
    else
      action "docker prune skipped — daemon not running"
    fi
  fi
fi

# Caches no other job cleans (sd:8746): a hub at 97% full held 25.7 GB of
# exited gate test containers, 8.6 GB of Homebrew cache, 5.5 GB of npm
# cache and 82 GB of uv cache. Exited containers go every night; only
# exited ones, as a created container may be a run about to start.
if st_step 30 docker info >/dev/null 2>&1; then
  if ! exited=$(st_step 60 docker ps -a --filter status=exited --format '{{.Names}}'); then
    finding "docker: could not list exited containers"
  elif [ -n "$exited" ]; then
    n=$(echo "$exited" | wc -l | tr -d ' ')
    names=$(echo "$exited" | tr '\n' ' ' | sed 's/ $//')
    if [ "$APPLY" -eq 0 ]; then
      action "[dry-run] would remove $n exited docker container(s): $names"
    elif echo "$exited" | st_step 300 xargs docker rm >/dev/null; then
      action "removed $n exited docker container(s): $names"
    else
      finding "docker: could not remove exited containers"
    fi
  fi
fi

if command -v brew >/dev/null 2>&1; then
  # `sudo brew services` leaves root-owned files in old tailscale kegs,
  # which brew cannot remove: keep them, as machine-setup's sweep does
  # (sd:13193). The operator's own list stays.
  case ",${HOMEBREW_NO_CLEANUP_FORMULAE:-}," in
    *,tailscale,*) ;;
    *) HOMEBREW_NO_CLEANUP_FORMULAE="${HOMEBREW_NO_CLEANUP_FORMULAE:+$HOMEBREW_NO_CLEANUP_FORMULAE,}tailscale"
       export HOMEBREW_NO_CLEANUP_FORMULAE ;;
  esac
  if [ "$APPLY" -eq 0 ]; then
    action "[dry-run] would run brew cleanup -s"
  elif ! st_keep_running_python > "$TMPD/python"; then
    finding "brew cleanup -s skipped: lsof did not say which python kegs run"
  elif sed -n 's/^  KEEP    /- brew cleanup keeps /p' "$TMPD/python" >> "$ACTIONS"
       st_step 600 brew cleanup -s > "$TMPD/brew" 2>&1; then
    freed=$(grep -o 'freed approximately [^ ]*' "$TMPD/brew" | tail -1)
    if [ -n "$freed" ]; then
      action "brew cleanup -s: $freed"
    fi
  else
    finding "brew cleanup -s failed: $(grep -v '^\[step ' "$TMPD/brew" | tail -1)" "brew cleanup -s failed"
  fi
fi

# npm's cache clean takes the whole cache, so it waits for a night no npm
# runs: an install reading the cache would fail.
npm_cache=""
if command -v npm >/dev/null 2>&1; then
  npm_cache=$(st_step 60 npm config get cache 2>/dev/null) || npm_cache=""
fi
if [ -n "$npm_cache" ] && [ -d "$npm_cache/_cacache" ]; then
  before=$(du -sk "$npm_cache/_cacache" | cut -f1)
  if [ "$APPLY" -eq 0 ]; then
    action "[dry-run] would clean npm's cache ($((before / 1024)) MB)"
  elif ! st_step 30 ps -A -o command= > "$TMPD/ps" 2>/dev/null; then
    action "npm cache clean skipped: could not list processes"
  # npm sets process.title, so an install shows as "npm install", not as
  # node running npm-cli.js. A process is npm when its first word is npm
  # or npx, by basename, or a word is npm's or npx's cli script.
  elif awk '{ n = split($1, w, "/"); if (w[n] == "npm" || w[n] == "npx") f = 1
              for (i = 2; i <= NF; i++) if ($i ~ /\/np[mx]-cli\.js$/) f = 1 }
            END { exit !f }' "$TMPD/ps"; then
    action "npm cache clean skipped: npm runs"
  elif st_step 300 npm cache clean --force > "$TMPD/npm" 2>&1; then
    after=0
    [ ! -d "$npm_cache/_cacache" ] || after=$(du -sk "$npm_cache/_cacache" | cut -f1)
    action "npm cache: $((before / 1024)) MB -> $((after / 1024)) MB"
  else
    finding "npm cache clean failed: $(grep -v '^\[step ' "$TMPD/npm" | tail -1)" "npm cache clean failed"
  fi
fi

# The login agent's uv-prune never runs again on an always-on hub, so run
# takes it too. In a subshell: its traps would replace this run's. It skips
# while another uv holds the cache; the third such night in a row is a
# finding, as the cache then only grows. It names the holders, and each
# later night of the streak raises the same finding, which folds into the
# open report instead of a new alert (sd:9377).
UV_SKIPS="$HOME/.local/state/maintenance/uv-prune-skips"
if [ "$APPLY" -eq 0 ]; then
  if command -v uv >/dev/null 2>&1 && uv_cache=$(uv cache dir 2>/dev/null) && [ -d "$uv_cache" ]; then
    action "[dry-run] would prune uv's cache $uv_cache (uv-prune)"
  fi
else
  uv_rc=0
  # The main cache only: sessions hold theirs all night (sd:9848).
  ( UV_PRUNE_SESSION_CACHE=""; uv_prune ) > "$TMPD/uv" 2>&1 || uv_rc=$?
  if grep -q '^uv-prune: only uvx tool runs hold the cache; skipped$' "$TMPD/uv"; then
    # Expected while a session runs: no finding, and the streak stays.
    holders=$(sed -n 's/^uv-prune: holders: //p' "$TMPD/uv" | tail -1)
    action "uv-prune: only uvx tool runs hold the cache; skipped ($holders)"
  elif grep -q '; skipped$' "$TMPD/uv"; then
    skips=$(cat "$UV_SKIPS" 2>/dev/null) || skips=0
    case $skips in ''|*[!0-9]*) skips=0 ;; esac
    skips=$((skips + 1))
    # Written only after the report is out (end of run): a run that dies
    # between the two must not count the third night and skip its alert.
    UV_SKIPS_NEXT=$skips
    why=$(grep '; skipped$' "$TMPD/uv" | tail -1 | sed -e 's/^uv-prune: //' -e 's/; skipped$//')
    holders=$(sed -n 's/^uv-prune: holders: //p' "$TMPD/uv" | tail -1)
    # From the third night on, every run raises the same finding: its
    # reason line stays the same, so it folds into the open report and
    # keeps it open until a prune succeeds (sd:9282 bundle review).
    if [ "$skips" -ge 3 ]; then
      finding "uv cache prune skipped $skips nights running: $why${holders:+ ($holders)}" \
        "uv cache prune skipped 3 or more nights running: $why"
    else
      action "uv-prune: $why; skipped${holders:+ ($holders)}"
    fi
  elif grep -q ' MB -> .*(prune exit 0)$' "$TMPD/uv"; then
    rm -f "$UV_SKIPS"
    action "$(grep ' MB -> ' "$TMPD/uv" | tail -1)"
  elif grep -q ' MB -> ' "$TMPD/uv"; then
    # uv_prune returns 0 on a failed prune (launchd would loop), so read
    # its exit here; a failure keeps the skip streak (sd:8809).
    prune_rc=$(grep ' MB -> ' "$TMPD/uv" | tail -1 | sed 's/.*(prune exit \([0-9]*\))$/\1/')
    finding "uv cache prune failed (exit $prune_rc)" "uv cache prune failed"
  fi
  if [ "$uv_rc" -ne 0 ]; then
    finding "uv-prune: a paused agent did not start again: $(tail -1 "$TMPD/uv")" \
      "uv-prune: a paused agent did not start again"
  fi
fi

# Idle cargo build output in worktrees and main checkouts (sd:5994,
# sd:8779). A builder leaves a target/ of several GB in each worktree, and
# the worktree stays until its branch lands; a main checkout under ~/repos
# keeps one from its last build. A target/ nothing wrote or ran for 3 days
# goes; the checkout and its commits stay, and the next build makes it
# again. An exec sets a file's
# access time on APFS, so a file's atime counts as a run: a trial ran a
# binary there each evening that nothing rebuilt (sd:6128). A folder's does
# not: this walk reads each folder, which sets it. Only a folder holding cargo's
# CACHEDIR.TAG counts, at depth 2 or 3 (depth 1 is a checkout), and find
# follows no link. A probe that fails or hits its bound is no answer: the
# folder stays. The delete runs only inside PRUNE_TRASH, which this step owns.
PRUNE_TRASH="$HOME/.local/state/maintenance/prune-trash"
# A run stopped during a delete leaves its entry in the trash; the next run
# deletes it, unless a build that started during a move still holds a lock
# there. Only entries in the trash go, never a path under a checkout.
if [ -d "$PRUNE_TRASH" ]; then
  if ! st_step 60 find "$PRUNE_TRASH" -mindepth 1 -maxdepth 1 -print > "$TMPD/trash"; then
    finding "build output prune: could not list all of $PRUNE_TRASH"
  fi
  while IFS= read -r entry; do
    if [ "$APPLY" -eq 0 ]; then
      action "[dry-run] would remove $entry, left in the prune trash"
      continue
    fi
    free_rc=0
    python3 "$DIR/prune_move.py" "$entry/target" 2> "$TMPD/move.err" || free_rc=$?
    if [ "$free_rc" -eq 75 ]; then
      continue
    elif [ "$free_rc" -ne 0 ]; then
      finding "build output prune: could not read the locks in $entry ($(tail -1 "$TMPD/move.err")); kept"
    elif st_step 600 rm -rf "$entry"; then
      action "removed $entry, left in the prune trash"
    else
      finding "build output prune: could not remove $entry"
    fi
  done < "$TMPD/trash"
fi
TARGETS="$TMPD/targets"
: > "$TARGETS"
for root in "$HOME/worktrees" "$HOME/repos"; do
  [ -d "$root" ] || continue
  # A walk that fails partway still listed real folders; each is checked
  # again below, and the failure is a finding of its own.
  if ! st_step 120 find "$root" -mindepth 2 -maxdepth 3 -type d \
      -name target -prune -print >> "$TARGETS"; then
    finding "build output prune: could not list all of $root"
  fi
done
while IFS= read -r t; do
  [ -d "$t" ] && [ ! -L "$t" ] || continue
  [ -f "$t/CACHEDIR.TAG" ] || continue
  if ! recent=$(st_step 300 find "$t" '(' -mmin -4320 -o -type f -amin -4320 ')' -print -quit); then
    finding "build output prune: could not read $t; kept"
    continue
  fi
  [ -z "$recent" ] || continue
  # An old atime is no proof nothing runs there: a paid run used a binary
  # built over 3 days before and lost target/ (sd:8240). lsof lists every
  # open file, cwd and running binary (txt); one under $t keeps it.
  # lsof escapes names it cannot print; in_use.py compares the escaped form.
  if ! st_step 60 lsof -nP -F n > "$TMPD/open" 2>/dev/null; then
    finding "build output prune: could not tell whether a process uses $t; kept"
    continue
  fi
  use_rc=0
  python3 "$DIR/in_use.py" "$t" "$TMPD/open" 2> "$TMPD/use.err" || use_rc=$?
  if [ "$use_rc" -eq 0 ]; then
    action "kept idle build output $t: a process uses it"
    continue
  elif [ "$use_rc" -ne 3 ]; then
    # Name in_use.py's own error, so the report says why (sd:8271).
    use_why=$(sed -n '$p' "$TMPD/use.err")
    # The key leaves the error out: it can name a per-run temp path, and
    # a key that moves opens a new report each night (sd:8333, sd:4182).
    finding "build output prune: could not tell whether a process uses $t; kept${use_why:+: $use_why}" \
      "build output prune: could not tell whether a process uses $t; kept"
    continue
  fi
  if [ "$APPLY" -eq 0 ]; then
    action "[dry-run] would remove idle build output $t (untouched 3 days)"
    continue
  fi
  # An old mtime is no proof cargo is idle, so the move uses cargo's own
  # lock: flock(2) on each target/<profile>/.cargo-lock. prune_move.py takes
  # them all without waiting and, while it holds them, renames target/ into
  # the trash. A busy lock is a running build: skip it, no finding. A cargo
  # that starts during the hold waits on the lock, then builds a fresh
  # target/, and never sees the files being deleted. A build that locked a
  # new profile before the rename gets target/ back (76); if target/ exists
  # again, the copy stays in the trash (77). rename(2), not mv: mv copies
  # across volumes. A rename that fails keeps the folder.
  # A cargo that opened a .cargo-lock before the move and waits on it gets
  # the moved copy once the lock frees. So while cargo or rustc runs, this
  # run prunes nothing more, with no finding. ponytail: a build that starts
  # between this check and the rename fails once and reruns; target/ is a
  # cache. The operator accepted that window (sd:5994 round 7).
  cargo_rc=0
  st_step 30 pgrep -x 'cargo|rustc' > /dev/null || cargo_rc=$?
  if [ "$cargo_rc" -eq 0 ]; then
    break
  elif [ "$cargo_rc" -ne 1 ]; then
    finding "build output prune: could not tell whether cargo runs; skipped"
    break
  fi
  if ! { mkdir -p "$PRUNE_TRASH" && bin=$(mktemp -d "$PRUNE_TRASH/XXXXXXXX"); } 2> "$TMPD/move.err"; then
    finding "build output prune: could not make a folder in $PRUNE_TRASH; kept $t"
    continue
  fi
  # $bin is a new mktemp folder each run, and the move's error names it:
  # the keys below leave both out, or each run opens a new finding (sd:9489).
  move_rc=0
  python3 "$DIR/prune_move.py" "$t" "$bin/target" 2> "$TMPD/move.err" || move_rc=$?
  if [ "$move_rc" -eq 0 ]; then
    if st_step 600 rm -rf "$bin"; then
      action "removed idle build output $t (untouched 3 days)"
    else
      finding "build output prune: could not finish deleting $t; the next run deletes $bin" \
        "build output prune: could not finish deleting $t; the next run deletes it"
    fi
  elif ! rmdir "$bin" 2>/dev/null; then
    # Not empty: target/ moved and could not come back.
    finding "build output prune: $t did not come back from $bin ($(tail -1 "$TMPD/move.err")); kept until no build holds a lock there" \
      "build output prune: $t did not come back from the prune trash; kept until no build holds a lock there"
  elif [ "$move_rc" -eq 76 ]; then
    action "kept idle build output $t: a build started during the move"
  elif [ "$move_rc" -ne 75 ]; then
    finding "build output prune: could not move $t into $PRUNE_TRASH ($(tail -1 "$TMPD/move.err")); kept" \
      "build output prune: could not move $t into $PRUNE_TRASH; kept"
  fi
done < "$TARGETS"

# AI session logs. They accumulate every day and hold whatever scrolled past —
# a weekly secret scan found ~20 live API keys sitting in codex shell snapshots
# here. Retention (per directory) and the list of directories that hold nothing
# but session data live in scan-for-secrets.sh, which is also what masks them;
# this only schedules the deletion half. Note what it does NOT reach: those
# keys are in current work, not old files, so this prune bounds accumulation
# and remediates no exposure (sd:1254).
S4S="$DIR/../local-scan-for-secrets/scan-for-secrets.sh"
if [ -x "$S4S" ]; then
  # if, not `[ -n "$x" ] && action ...`: under set -e an AND-list that ends
  # false at statement level takes the whole script with it, and on a night
  # with nothing to prune that would kill the report before it is printed.
  s4s_rc=0
  if [ "$APPLY" -eq 1 ]; then
    sh "$S4S" prune --apply > "$TMPD/s4s" 2> "$TMPD/s4s.err" || s4s_rc=$?
    pruned=$(sed -n 's/^  pruned //p' "$TMPD/s4s")
    if [ -n "$pruned" ]; then
      action "AI session logs: pruned $pruned"
    fi
  else
    sh "$S4S" prune > "$TMPD/s4s" 2> "$TMPD/s4s.err" || s4s_rc=$?
    pruned=$(sed -n 's/^  would prune \(.*\) (dry run.*/\1/p' "$TMPD/s4s")
    if [ -n "$pruned" ]; then
      action "[dry-run] would prune $pruned of AI session logs"
    fi
  fi
  # The job log gets every error, the finding the last one, and the key
  # none: the folder in it can change each night (sd:16718). The pruner
  # names no path in them, as one can hold a credential.
  if [ "$s4s_rc" -ne 0 ]; then
    cat "$TMPD/s4s.err" >&2
    finding "AI session logs: prune failed (exit $s4s_rc): $(sed -n '$s/^ *//p' "$TMPD/s4s.err")" \
      "AI session logs: prune failed"
  fi
fi

# --- report ------------------------------------------------------------
if [ "$PROBE" -eq 1 ]; then
  disk_sample > "$TMPD/disk.after"
  while IFS="$(printf '\t')" read -r state free bytes pct path; do
    [ "$state" = low ] || continue
    now=$(awk -F '\t' -v p="$path" '{ q = $5; for (i = 6; i <= NF; i++) q = q "\t" $i } q == p { print; exit }' "$TMPD/disk.after")
    now_state=$(printf '%s' "$now" | cut -f1)
    now_free=$(printf '%s' "$now" | cut -f2)
    now_bytes=$(printf '%s' "$now" | cut -f3)
    if [ -z "$now_state" ] || [ "$now_state" = error ]; then
      finding "disk: cannot stat filesystem of $path after safe cleanup"
      continue
    fi
    action "disk: free on $path: $bytes -> $now_bytes bytes (${free}% -> ${now_free}%, threshold ${pct}%)"
    [ "$now_state" = low ] || continue
    finding "disk: only ${now_free}% free on $path after safe cleanup (threshold ${pct}%)" "disk: under ${pct}% free on $path"
  done < "$TMPD/disk.before"
fi

if [ -s "$FINDINGS" ]; then
  echo "findings (need a human):"
  cat "$FINDINGS"
fi
if [ -s "$ACTIONS" ]; then
  echo "actions:"
  cat "$ACTIONS"
fi
if [ ! -s "$FINDINGS" ] && [ ! -s "$ACTIONS" ]; then
  echo "all checks clean"
fi

# The report above is the job log; this line makes the run's report one that
# needs attention, so Reports and Today carry the findings (sd:3454).
# One line per finding, its key, not the date; an indented key (a pending
# update) goes under the finding above it. The ingest's reason is the run's set
# of lines: the same set folds into the open report, a smaller one folds into
# it too (pack sd:4658), and a new finding opens its own report and closes the
# older one on this host, with the exceptions local-cron-jobs/README.md names
# (pack sd:4641). The host stays in each line, as every host files under the
# one job name.
attention

# The uv skip streak, persisted once the report above is out (sd:9377).
if [ -n "${UV_SKIPS_NEXT:-}" ]; then
  { mkdir -p "$(dirname "$UV_SKIPS")" && echo "$UV_SKIPS_NEXT" > "$UV_SKIPS"; } 2>/dev/null ||
    echo "uv-prune: could not record skip $UV_SKIPS_NEXT in $UV_SKIPS; the streak starts again"
fi
