# shellcheck shell=sh
# shellcheck disable=SC2154,SC2034 # sd-backup-publish.sh sets M and P, and reads bad, d and whole
# The share steps of sd-backup-publish.sh, which sources this; it defines
# functions only. P is snapshot_manifest.py, M is mirror-sync.sh.

# A share step under the probe bound, or its own; past it, the share-down exit 75.
share() { within "${MIRROR_SYNC_PROBE_TIMEOUT:-60}" "$@"; }
within() { rc=0; st_bounded "$@" || rc=$?; shift
  [ $rc -ne 124 ] || { echo "!!! NAS folder does not answer: $*" >&2; exit 75; }; return $rc; }

# The run a NAS copy holds: "none" with no file yet, "unknown" when no manifest
# names one: such files may be another run's only copy. A listing that fails
# ends the run; it is not "none".
held_run() { share sh -c "l=\$(ls -1 \"\$1\") || exit 1
  printf \"%s\n\" \"\$l\" | grep -qx backup-manifest.json || {
    f=\$(find \"\$1\" ! -type d -print -quit) || exit 1
    [ -z \"\$f\" ] && echo none || echo unknown; exit 0; }
  exec python3 -I \"\$2\" run < \"\$1/backup-manifest.json\"" sh "$1" "$P"; }
# How folder $2 disagrees with the manifest in folder $1, a line per name; nothing
# when it agrees. A folder is listed as name/, and what is no plain file as name//.
differs() { m=$(share cat "$1/backup-manifest.json") || exit $?
  l=$(within 600 sh -c "cd \"\$1\" && find . -mindepth 1 \\( -type f -print \
    -o -type d -exec printf '%s/\n' {} \\; -o -exec printf '%s//\n' {} \\; \\)" sh "$2") || exit $?
  printf '%s\0%s\n' "$m" "$l" | python3 -I "$P" differs; }
# Set db to the database the manifest in folder $1 names, and d to "damaged
# <file>" for the first file it names that folder $2 does not hold by its hash.
hashed() {
  m=$(share cat "$1/backup-manifest.json")
  db=$(printf %s "$m" | python3 -I "$P" database)
  sums=$(printf %s "$m" | python3 -I "$P" sums)
  [ -n "$sums" ] || { d="no usable manifest"; return 0; }
  rc=0; out=$(printf "%s\n" "$sums" | within 600 sh -c "cd \"\$1\" && shasum -a 256 -c -" sh "$2") || rc=$?
  [ $rc -ne 75 ] || exit 75
  d=; [ $rc -eq 0 ] || { d=$(printf "%s\n" "$out" | sed -n "s/^\.\/\(.*\): FAILED.*/\1/p" | head -n 1); d="damaged ${d:-files}"; }
}
# Set d to how folder $1 disagrees with its own manifest: its names, then its files.
check() { d=$(differs "$1" "$1"); [ -n "$d" ] || hashed "$1" "$1"; }

unlike() { bad=1; echo "!!! $1 does not match its manifest ($(printf "%s\n" "$2" | head -n 1)); not marked" >&2; }

# Delete $2/$3, the raw database beside its compressed form, only when the
# compressed one of $1, which hashed names in db, unpacks to exactly its bytes.
# A name proves nothing, nor do first bytes: any other file may be the only
# copy of something, so the job deletes no other file (sd:16821).
drop() {
  within 600 sh -c "python3 -I \"\$1\" unpacks < \"\$2\" 3< \"\$3\"" sh "$P" "$2/$3" "$1/${db#* }" || return 0
  share rm -f "$2/$3"
}

# After check of the local snapshot, which sets sums: set d to a file in NAS copy
# $1 whose bytes a sync would replace with others. No manifest proves whose they
# are, and they may be the only copy of something (sd:16821).
foreign() {
  rc=0; out=$(printf "%s\n" "$sums" | within 600 sh -c "cd \"\$1\" && shasum -a 256 --ignore-missing -c - 2>/dev/null" sh "$1") || rc=$?
  [ $rc -ne 75 ] || exit 75
  d=$(printf "%s\n" "$out" | sed -n "s/^\.\/\(.*\): FAILED.*/another \1/p" | head -n 1)
}

# After check of the local snapshot $1, which sets db: set d when NAS copy $2 has
# a manifest that says something else of the run, the database's form apart. The
# files of $1 all hash, so its manifest may still be the damaged one.
agrees() {
  d=; theirs=$(share sh -c "[ ! -e \"\$1\" ] || cat \"\$1\"" sh "$2/backup-manifest.json")
  [ -n "$theirs" ] || return 0
  m=$(share cat "$1/backup-manifest.json")
  size=$(share sh -c "wc -c < \"\$1\"" sh "$1/${db#* }" | tr -d " ")
  printf "%s\0%s" "$m" "$theirs" | python3 -I "$P" agrees "$size" || d="another backup-manifest.json"
}

# Hourly: make NAS copy $2 the local snapshot $1 of the same run, in the form
# its manifest names, and set `whole` only once the two agree (sd:16821).
# Every stop leaves a manifest whose database is there. When the pack has
# compressed $1 since, the copy may be the only whole one: its manifest stays
# until the new form is there and proven, and its old form goes last.
settle() {
  whole=
  check "$1"
  [ -z "$d" ] || { unlike "$1" "$d"; return 0; }
  foreign "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  agrees "$1" "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  d=$(differs "$1" "$2")
  twin=$(printf "%s\n" "$d" | sed -n "s/^twin //p")
  # A copy that holds anything else can never be marked, and a sync could replace it.
  d=$(printf "%s\n" "$d" | grep -v "^twin \|^lacks " || :)
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  if [ -n "$twin" ]; then
    MIRROR_SYNC_PAIRS="$1|$2|/backup-manifest.json" sh "$M" sync
    hashed "$1" "$2"
    [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  fi
  MIRROR_SYNC_PAIRS="$1|$2" sh "$M" sync
  [ -z "$twin" ] || drop "$1" "$2" "$twin"
  check "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  whole=1
}
