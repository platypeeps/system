#!/bin/sh
# Nightly additive copy of one disk (NAS_COPY_SRC) to a NAS share
# (NAS_COPY_DST), run by the cron job nas-full-copy at 23:00.
# Usage: nas-full-copy.sh run|help
#
# - Runs only between 23:00 and 05:00; a run launchd starts late after a
#   sleep outside that window skips. rsync is stopped at 05:00 and the next
#   night continues after the last chunk copied in full.
# - Copies a sorted list of the source's names in chunks of NAS_COPY_CHUNK,
#   not one rsync -r from the top: rsync looks up every name on the share,
#   about 14 h for 2.29M names, so each night ran out near the same 30% of
#   the tree (sd:7088). A pass now spans nights; a cursor marks its place.
# - Additive: no --delete, so no file on the NAS is removed. A file rsync
#   would overwrite moves first to <dst>/.versions/<run date>/<attempt>/;
#   date folders there older than NAS_COPY_KEEP_VERSION_DAYS (30) go
#   (sd:10993). A .versions without this script's marker, or one in the
#   source, refuses the run: it would be mirrored data, not backups.
# - Refuses (exit 1, cron failure notification) when either volume is not
#   mounted, so a missing NAS never fills the system disk under /Volumes.
# - Retries a failed rsync up to 3 times, 5 minutes apart, while more than
#   300 s of window are left and both volumes are still mounted: a passing
#   SMB stall used to end the night (sd:2268).
# - Files one brief, shown on the dashboard's Today, when a run completes
#   a pass after an incomplete one: every source file then exists on the NAS
#   with the size and mtime it had when its chunk ran. The next run starts a
#   new pass at the top. Later complete runs stay quiet until a run is
#   incomplete again. A brief that cannot be filed prints an
#   SD_REPORT_ATTENTION line, so the run's report asks for a person.
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"

case "${1:-}" in
  run) ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: nas-full-copy.sh run|help

  run   copy NAS_COPY_SRC to NAS_COPY_DST with rsync (-lt, no --delete) in
        chunks of a sorted list of names until 05:00; the next run goes on
        after the last chunk copied; exits 0 outside the 23:00-05:00 window,
        1 when a volume is not mounted, the source cannot be listed, or rsync
        still fails after 3 retries 5 minutes apart

environment (exported, or in <config>/mirror-sync/.env; see .env.example):
  NAS_COPY_SRC, NAS_COPY_DST  the disk to copy and the share to copy it to;
                              both are required
  NAS_COPY_LOG_DIR            per-file rsync logs (default
                              $NAS_COPY_SRC/repo-storage/system/nas-full-copy);
                              a folder inside the source is excluded from the copy
  NAS_COPY_EXCLUDE            comma-separated folders, relative to the
                              source, left out of the copy (default none)
  NAS_COPY_KEEP_VERSION_DAYS  days a replaced file stays under
                              $NAS_COPY_DST/.versions/<date>/ (default 30,
                              at most 3650)
  NAS_COPY_TIMEOUT, NAS_COPY_RSYNC, NAS_COPY_HOUR, NAS_COPY_SECONDS,
  NAS_COPY_SKIP_MOUNT_CHECK, NAS_COPY_RETRY_WAIT, NAS_COPY_CHUNK   test hooks

state (the last run's outcome, the pass's cursor, its source and
destination, and the lock) is in
${XDG_STATE_HOME:-~/.local/state}/system/mirror-sync/nas-full-copy/.
HELPEOF
    exit 0 ;;
  *) echo "usage: nas-full-copy.sh run|help" >&2; exit 1 ;;
esac

# An exported value wins over the file (st_source_env's one rule).
st_source_env mirror-sync
SRC="${NAS_COPY_SRC:-}"
DST="${NAS_COPY_DST:-}"
for need in SRC DST; do
  eval "val=\$$need"
  [ -n "$val" ] || { st_missing "NAS_COPY_$need" mirror-sync .env local-mirror-sync; exit 1; }
done
STATE_DIR="${NAS_COPY_STATE:-$(st_state_dir mirror-sync)/nas-full-copy}"
# Per-file logs are large; they live on the source disk, excluded from the copy.
LOG_DIR="${NAS_COPY_LOG_DIR:-$SRC/repo-storage/system/nas-full-copy}"
case "$LOG_DIR" in
  "$SRC"/*) LOG_EXCLUDE="${LOG_DIR#"$SRC"/}"; LOG_EXCLUDE="${LOG_EXCLUDE%/}" ;;
  *) LOG_EXCLUDE="" ;;
esac
# Folders the copy leaves out, one per line: the log folder and
# NAS_COPY_EXCLUDE, such as regenerable output rsync timed out on (sd:8932).
SKIP=$(printf '%s,%s' "$LOG_EXCLUDE" "${NAS_COPY_EXCLUDE:-}" | tr ',' '\n')
# ponytail: 26 to 45 names a second went by on the share (2026-10-30 and
# 2026-11-01 logs), so a chunk takes 20 to 30 minutes: the 05:00 stop
# repeats at most that much the next night.
CHUNK="${NAS_COPY_CHUNK:-50000}"
END_HOUR=5
START_HOUR=23
KEEP_LOG_DAYS=14
# ponytail: 3 retries 5 minutes apart ride out a passing SMB stall; a share
# still failing after 15 minutes is down, and the cron failure says so.
RETRIES=3
RETRY_WAIT="${NAS_COPY_RETRY_WAIT:-300}"
# The first timeout this machine has (sd:15779): Homebrew's coreutils links `gtimeout` alone once the system ships
# /usr/bin/timeout, so one fixed path went missing after an upgrade. Each takes --kill-after and exits 124.
TIMEOUT="${NAS_COPY_TIMEOUT:-}"
for found in /opt/homebrew/bin/timeout /opt/homebrew/bin/gtimeout /usr/bin/timeout; do
  if [ -z "$TIMEOUT" ] && [ -x "$found" ]; then TIMEOUT=$found; fi
done
RSYNC="${NAS_COPY_RSYNC:-/usr/bin/rsync}"
VERSIONS="$DST/.versions"
KEEP_VERSION_DAYS="${NAS_COPY_KEEP_VERSION_DAYS:-30}"
# At most 3650: a huge value wrapped date's cutoff into the future and
# pruned every folder.
case "$KEEP_VERSION_DAYS" in
  ''|*[!0-9]*|0*|?????*) KEEP_VERSION_DAYS=bad ;;
esac
[ "$KEEP_VERSION_DAYS" != bad ] && [ "$KEEP_VERSION_DAYS" -le 3650 ] || {
  echo "[nas-full-copy] refused: NAS_COPY_KEEP_VERSION_DAYS='${NAS_COPY_KEEP_VERSION_DAYS:-}' is not a whole number of days from 1 to 3650"
  exit 1; }
# Proves a .versions on the share is this script's, not mirrored data.
VERSIONS_MARK=.nas-full-copy-versions

say() { echo "[nas-full-copy] $(date '+%Y-%m-%dT%H:%M:%S%z') $*"; }

# A completed copy is news, not an alarm: one brief in the workflow database,
# shown on the dashboard's Today (operator ruling 2026-10-17), not a push.
file_brief() { # text
  bdir=$(mktemp -d) || return 1
  brief="$bdir/$(date +%Y-%m-%d) - NAS Full Copy.md"
  printf -- '---\njob: nas-full-copy\n---\n\n%s\n' "$1" > "$brief" \
    && sd reports brief add --belongs-to "$(cd "$DIR/.." && pwd)" --replace "$brief"
  filed=$?
  rm -rf "$bdir"
  return "$filed"
}

mounted() { # path fstype
  [ -n "${NAS_COPY_SKIP_MOUNT_CHECK:-}" ] && return 0
  # index() matches the path literally; grep read "." and "[" in a volume name as pattern characters.
  mount | awk -v needle=" on $1 ($2," 'index($0, needle) { found = 1 } END { exit !found }'
}

# The source's own top-level .versions, in any case: a case-insensitive
# share folds .Versions into the copy's backups, where the prune deletes.
source_versions() { (cd "$SRC" && find . -mindepth 1 -maxdepth 1 -iname .versions); }

# Every source name, one per line in byte order, without the volume's own
# folders. A newline in a name travels as \001, so each name stays one line;
# next_chunk's caller turns the chunk back into NUL-separated names for -0.
# A name that holds \001 would come back with a newline, so the same find
# leaves it, and a folder's contents with it, out of the list, and stderr
# counts them and shows the first three (sd:7136).
# A link to a missing target stays out the same way: openrsync stats each
# --files-from name through its link, and that one error ends the chunk, so
# the link failed every night (sd:7185). It holds no data to copy.
# Exits non-zero when find or sort fails: a short list is not a full pass.
list_source() ( # file
  LC_ALL=C; export LC_ALL
  a=$(printf '\001')
  (cd "$SRC" && find . -mindepth 1 \( -path ./.Spotlight-V100 -o -path ./.Trashes \
      -o -path ./.fseventsd -o -path ./.TemporaryItems -o -path ./.DocumentRevisions-V100 \
      -o -ipath ./.versions \) \
      -prune -o -name "*$a*" -prune -exec sh -c 'printf "%s\0" "$@" >&3' sh {} + \
      -o -type l -exec sh -c 'for f; do [ -e "$f" ] || printf "%s\0" "$f"; done >&4' sh {} + -false \
      -o -print0) > "$1.find" 3> "$1.refused" 4> "$1.dead" \
    && tr '\n\0' '\001\n' < "$1.find" > "$1.lines" \
    && if [ -s "$1.dead" ]; then
         tr '\n\0' '\001\n' < "$1.dead" > "$1.deadlines" \
           && { grep -vxF -f "$1.deadlines" "$1.lines" > "$1.kept" || [ $? -eq 1 ]; } \
           && mv "$1.kept" "$1.lines"
       fi \
    && sort -o "$1" "$1.lines"
  listed=$?
  if [ -s "$1.refused" ]; then
    echo "left out $(tr -cd '\0' < "$1.refused" | wc -c | tr -d ' ') names that hold a 0x01 byte; the first:" >&2
    tr '\0\n' '\n\037' < "$1.refused" | head -n 3 | cat -v >&2
  fi
  # Made after the run's own check: never copied into the share's backups.
  [ -z "$(source_versions)" ] || echo "left out the source's own .versions: the share keeps the copy's backups there" >&2
  if [ -s "$1.dead" ]; then
    echo "left out $(tr -cd '\0' < "$1.dead" | wc -c | tr -d ' ') links whose target is missing; the first:" >&2
    tr '\0\n' '\n\037' < "$1.dead" | head -n 3 | cat -v >&2
  fi
  rm -f "$1.find" "$1.lines" "$1.refused" "$1.dead" "$1.deadlines" "$1.kept"
  exit "$listed"
)

# The next CHUNK names after the cursor, without the skipped folders. The
# cursor and the skip list go in through the environment: -v reads "\" as an
# escape. Concatenating "" makes awk compare names as strings, not numbers.
next_chunk() ( # list cursor out
  LC_ALL=C; export LC_ALL
  NAS_COPY_AFTER="$2" NAS_COPY_SKIP="$SKIP" awk -v max="$CHUNK" '
    BEGIN { after = ENVIRON["NAS_COPY_AFTER"] ""
            ns = split(ENVIRON["NAS_COPY_SKIP"], skip, "\n")
            for (i = 1; i <= ns; i++) sub(/\/+$/, "", skip[i]) }
    { name = substr($0, 3) "" }
    { for (i = 1; i <= ns; i++)
        if (skip[i] != "" && (name == skip[i] || index(name, skip[i] "/") == 1)) next }
    name > after { print name; if (++n >= max) exit }' "$1" > "$3"
)

# The names a chunk's rsync errors say went missing, when that is all they
# say: openrsync's "rsync(<pid>): error: <name>: stat: No such file or
# directory" or rsync's 'file has vanished: "<name>"'. A Google Drive file
# can go between the listing and its chunk; openrsync copies the rest of the
# chunk and exits 23 (sd:7321). Fails on any other line, on no name, on a
# name not in the chunk, and on a name the source holds again: a read error
# the source can still answer is a failure, not a vanished file.
vanished_names() ( # err chunk
  LC_ALL=C; export LC_ALL
  awk '
    /^rsync\([0-9]+\): error: .*: stat: No such file or directory$/ {
      sub(/^rsync\([0-9]+\): error: /, ""); sub(/: stat: No such file or directory$/, ""); print; next }
    /^file has vanished: ".*"$/ { print substr($0, 21, length($0) - 21); next }
    /^rsync warning: some files vanished before they could be transferred / { next }
    { bad = 1; exit }
    END { exit bad }' "$1" > "$1.names" || exit 1
  [ -s "$1.names" ] || exit 1
  while IFS= read -r name; do
    name=${name#"$SRC"/}
    grep -qxF -e "$name" "$2" || exit 1
    [ ! -e "$SRC/$name" ] || exit 1
    printf '%s\n' "$name"
  done < "$1.names"
)

hour=$(date +%H | sed 's/^0//'); hour="${NAS_COPY_HOUR:-$hour}"
if [ "$hour" -lt "$START_HOUR" ] && [ "$hour" -ge "$END_HOUR" ]; then
  say "skipped: ${hour}h is outside the ${START_HOUR}:00-0${END_HOUR}:00 window"
  exit 0
fi

mounted "$SRC" apfs || { say "refused: $SRC is not mounted (apfs)"; exit 1; }
mounted "$DST" smbfs || { say "refused: $DST is not mounted (smbfs)"; exit 1; }
[ -x "$TIMEOUT" ] || { say "refused: ${TIMEOUT:-a timeout command} missing (brew install coreutils)"; exit 1; }

mkdir -p "$STATE_DIR" "$LOG_DIR"
lock="$STATE_DIR/lock"
if ! mkdir "$lock" 2>/dev/null; then
  pid=$(cat "$lock/pid" 2>/dev/null || echo "")
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    say "skipped: run $pid still active"; exit 0
  fi
  say "removing stale lock (pid ${pid:-unknown})"
  rm -rf "$lock"; mkdir "$lock" || exit 1
fi
echo $$ > "$lock/pid"
trap 'rm -rf "$lock"' EXIT
# $! is the retry wait's sleep, the one background job: a group TERM that
# lands while the shell forks it misses it, and it held the output for the
# whole wait (sd:11420). KILL, as a TERM before its exec is swallowed by the
# child's copy of this trap. `set +u`: $! is unset before the first wait,
# and bash 3.2 reads `${!:-}` as an indirect expansion.
trap 'set +u; [ -z "$!" ] || kill -KILL "$!" 2>/dev/null || :; exit 143' INT TERM

# The cursor and the state belong to one resolved source and destination: a
# retargeted copy resumed from the old cursor and called the new share
# complete (sd:8813). A change starts a new pass, and so does a missing
# or unreadable target file: no cursor is kept that names no target.
resolved() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s\n' "$1"; }
target=$(printf '%s\n%s' "$(resolved "$SRC")" "$(resolved "$DST")")
if [ "$(cat "$STATE_DIR/target" 2>/dev/null)" != "$target" ]; then
  [ ! -e "$STATE_DIR/cursor" ] && [ ! -e "$STATE_DIR/state" ] ||
    say "source or destination changed since the last run; starting a new pass"
  rm -f "$STATE_DIR/cursor" "$STATE_DIR/state"
fi
printf '%s\n' "$target" > "$STATE_DIR/target"

# The window ends at the next END_HOUR:00 (epoch seconds).
if [ -z "${NAS_COPY_SECONDS:-}" ]; then
  if [ "$hour" -ge "$START_HOUR" ]; then day="-v+1d"; else day="-v+0d"; fi
  deadline=$(date -j "$day" -v"${END_HOUR}"H -v0M -v0S +%s)
else
  deadline=$(( $(date +%s) + NAS_COPY_SECONDS ))
fi
secs=$(( deadline - $(date +%s) ))
[ "$secs" -gt 300 ] || { say "skipped: only ${secs}s left in the window"; exit 0; }

stamp=$(date +%Y-%m-%dT%H%M%S)
# A source .versions would land in the share's backups and be pruned.
if [ -n "$(source_versions)" ]; then
  say "refused: $SRC/.versions exists; it would mix with $VERSIONS, the copy's backups"
  exit 1
fi
# Dated names only, compared as YYYYMMDD numbers (date -d: GNU, the gate).
cutoff=$(date -v-"${KEEP_VERSION_DAYS}"d +%Y%m%d 2>/dev/null \
  || date -d "-$KEEP_VERSION_DAYS days" +%Y%m%d)
case "$cutoff" in
  [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) ;;
  *) say "refused: no prune cutoff for $KEEP_VERSION_DAYS days ('$cutoff')"; exit 1 ;;
esac
# The prune reads the share, so it runs under timeout like rsync: a stalled
# share held it past 05:00. Exit 3: a .versions that holds names but no
# marker (or a link); 4: the marker could not be written; 1: a folder was
# not removed. It prints "marked" once the marker is there: without that
# line rsync must not run, as --backup-dir would make an unmarked .versions
# or write into another's. An empty unmarked .versions is a first run
# stopped before its marker; it holds no data, so this run takes it.
# clear_empty: two nights the share kept an empty folder rm could not remove,
# and its parents with it, until it had another name (sd:16897). It removes
# the empty folders under $1, deepest first, then $1, and renames one only
# when rmdir refuses it. The new name is date-shaped, so the next prune takes
# a folder a stop left under it. rmdir alone: a folder with a file stays.
# ponytail: 600 s bound; a share that slow fails rsync's bound too.
bound=$secs; [ "$bound" -le 600 ] || bound=600
prune_out=$("$TIMEOUT" --kill-after=30 "$bound" sh -c '
  v=$1 cutoff=$2 mark=$1/$3
  if [ -L "$v" ]; then exit 3; fi
  if [ -e "$v" ] && [ ! -f "$mark" ]; then rmdir "$v" 2>/dev/null || exit 3; fi
  if [ ! -e "$v" ]; then
    mkdir "$v" || exit 4
    : > "$mark" || { rmdir "$v"; exit 4; }
  fi
  [ -f "$mark" ] || exit 3
  echo marked
  clear_empty() {
    for sub in "$1"/* "$1"/.[!.]* "$1"/..?*; do
      if [ -d "$sub" ] && [ ! -L "$sub" ]; then clear_empty "$sub"; fi
    done
    rmdir "$1" 2>/dev/null && return
    [ -z "$(ls -A "$1")" ] || return 1
    aside=${1%/*}/0000-00-00
    [ ! -e "$aside" ] || aside=${1%/*}/0000-00-01
    [ ! -e "$aside" ] && mv "$1" "$aside" || return 1
    rmdir "$aside" && return
    mv "$aside" "$1"
    return 1
  }
  pruned=0 rc=0
  for old in "$v"/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]; do
    [ -d "$old" ] && [ ! -L "$old" ] || continue
    [ "$(printf "%s" "${old##*/}" | tr -d -)" -lt "$cutoff" ] || continue
    if rm -rf "$old" || clear_empty "$old"; then pruned=$((pruned + 1)); else echo "not pruned: $old"; rc=1; fi
  done
  echo "pruned $pruned"
  exit "$rc"' sh "$VERSIONS" "$cutoff" "$VERSIONS_MARK")
prune_rc=$?
case $prune_rc in 3|4) ;; *)
  printf '%s\n' "$prune_out" | grep -qx marked || {
    say "refused: $VERSIONS did not answer the marker check (rc=$prune_rc, bound ${bound}s); no copy without it"
    exit 1; } ;;
esac
case $prune_rc in
  0|1)
    pruned=$(printf '%s\n' "$prune_out" | sed -n 's/^pruned //p')
    [ "${pruned:-0}" -eq 0 ] || say "pruned $pruned version folders older than $KEEP_VERSION_DAYS days"
    if [ "$prune_rc" -eq 1 ]; then
      printf '%s\n' "$prune_out" | grep '^not pruned: '
      echo "SD_REPORT_ATTENTION: nas-full-copy: a version folder was not pruned"
    fi ;;
  3) say "refused: $VERSIONS has no $VERSIONS_MARK; it is not this copy's backups"; exit 1 ;;
  4) say "refused: could not create $VERSIONS/$VERSIONS_MARK"; exit 1 ;;
  124|137) echo "SD_REPORT_ATTENTION: nas-full-copy: the version prune timed out after ${bound}s" ;;
  *) echo "SD_REPORT_ATTENTION: nas-full-copy: the version prune failed rc=$prune_rc" ;;
esac
find "$LOG_DIR" -type f -name '*.log*' -mtime +"$KEEP_LOG_DAYS" -delete 2>/dev/null
find "$LOG_DIR" -type f -name '*.err' -mtime +"$KEEP_LOG_DAYS" -delete 2>/dev/null

# One list per attempt, each attempt with its own .log and .err, then one
# rsync per chunk after the cursor, until the list ends (rc 0), the window
# closes, or a chunk fails. A failed attempt is retried until the retries
# run out, too little window is left after the wait, or a volume is gone.
# The cursor moves only after a chunk ends with 0, or with only vanished
# files: a stop between the two copies that chunk again, which costs lookups
# and skips nothing.
attempt=0
files=0
names="$LOG_DIR/names"; chunk="$LOG_DIR/chunk"
while :; do
  suffix=""; [ "$attempt" -eq 0 ] || suffix="-retry$attempt"
  log="$LOG_DIR/$stamp$suffix.log"; err="$LOG_DIR/$stamp$suffix.err"
  # One folder per attempt and pid under the start date (sd:10993): a
  # second run or a retry that replaces a file again keeps the earlier
  # backup, even when two runs start in the same second.
  backup_dir="$VERSIONS/${stamp%%T*}/$stamp-$$$suffix"
  say "copying $SRC/ -> $DST/ for up to $(( secs / 60 )) minutes; log $log"
  rc=0
  if ! list_source "$names" 2> "$err"; then
    rc=1; say "could not list $SRC"
  fi
  while [ "$rc" -eq 0 ]; do
    # A cursor that cannot be read starts the pass again: more lookups, no gap.
    cursor=$(cat "$STATE_DIR/cursor" 2>/dev/null) || cursor=""
    next_chunk "$names" "$cursor" "$chunk" 2>> "$err" || { rc=1; break; }
    [ -s "$chunk" ] || break
    secs=$(( deadline - $(date +%s) ))
    [ "$secs" -gt 0 ] || { rc=124; break; }
    tr '\n\001' '\0\n' < "$chunk" > "$chunk.0" || { rc=1; break; }
    # No -r: the list names every folder and file. No -o/-g: neither the
    # noowners source nor the SMB share keeps owners, and one failed fchownat
    # stopped the whole 2026-09-28 run (openrsync aborts on any error).
    # No -p: the SMB share keeps no modes, so -p re-set every file's mode each
    # night (134k of 187k changes on 2026-10-10) and the window closed before new files.
    # --backup-dir keeps the file rsync replaces, the only earlier version.
    caffeinate -i "$TIMEOUT" --kill-after=120 "$secs" "$RSYNC" -lt -0 --files-from="$chunk.0" \
      --backup --backup-dir="$backup_dir" \
      --itemize-changes --stats "$SRC/" "$DST/" >> "$log" 2> "$chunk.stderr"
    rc=$?
    cat "$chunk.stderr" >> "$err"
    # rc 24 is rsync's "some files vanished"; a 23 counts only when every
    # error is a vanished file (sd:7321). The next pass lists them again.
    case $rc in 23|24)
      if gone=$(vanished_names "$chunk.stderr" "$chunk"); then
        count=$(printf '%s\n' "$gone" | wc -l | tr -d ' ')
        { echo "vanished before rsync read them, left for the next pass: $count names"
          printf '%s\n' "$gone" | cat -v; } >> "$err"
        say "rsync rc=$rc: $count names vanished before rsync read them; listed in $err"
        rc=0
      elif [ "$rc" -eq 24 ]; then
        say "rsync rc=24: some files vanished before rsync read them; see $err"
        rc=0
      fi ;;
    esac
    [ "$rc" -eq 0 ] || break
    tail -n 1 "$chunk" > "$STATE_DIR/cursor.new" && mv "$STATE_DIR/cursor.new" "$STATE_DIR/cursor" \
      || { rc=1; break; }
  done
  n=$(grep -c '^>f' "$log" 2>/dev/null) || :
  files=$(( files + ${n:-0} ))
  case $rc in 0|124|137) break ;; esac
  [ "$attempt" -lt "$RETRIES" ] || break
  [ $(( deadline - $(date +%s) - RETRY_WAIT )) -gt 300 ] || break
  attempt=$(( attempt + 1 ))
  say "rsync failed rc=$rc; retry $attempt of $RETRIES in ${RETRY_WAIT}s"
  # In the background, so a TERM from the job's limit ends the wait at once.
  sleep "$RETRY_WAIT" & wait $!
  mounted "$SRC" apfs || { say "refused: $SRC is not mounted (apfs)"; break; }
  mounted "$DST" smbfs || { say "refused: $DST is not mounted (smbfs)"; break; }
  secs=$(( deadline - $(date +%s) ))
done
last=$(cat "$STATE_DIR/state" 2>/dev/null || echo incomplete)

case $rc in
  0)
    # State first: a stop before the cursor goes finds an empty chunk and
    # completes again, quietly.
    echo synced > "$STATE_DIR/state"
    rm -f "$STATE_DIR/cursor"
    say "complete: $files files copied this run; every source file is on the NAS"
    if [ "$last" != synced ]; then
      file_brief "$SRC is fully copied to $DST ($files files in the last run)." \
        || echo "SD_REPORT_ATTENTION: nas-full-copy: the completed copy's brief was not filed"
    fi
    exit 0 ;;
  124|137)
    echo incomplete > "$STATE_DIR/state"
    say "window closed at 0${END_HOUR}:00: $files files copied; continues tomorrow night"
    exit 0 ;;
  *)
    echo incomplete > "$STATE_DIR/state"
    say "FAILED rc=$rc after $files files; last errors:"
    tail -5 "$err"
    exit 1 ;;
esac
