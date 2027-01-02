# shellcheck shell=sh
# shellcheck disable=SC2154,SC2034 # sd-backup-publish.sh sets M, P, omit, held, due and skip, and reads bad, d and whole
# The share steps of sd-backup-publish.sh, which sources this; it defines
# functions only. P is snapshot_manifest.py, M is mirror-sync.sh, omit a pair's excludes.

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
# Set d to "$2 <file>" for the first file of the checksum lines $3 that folder $1
# does not hold by its hash. A command that fails and names no file counts too.
verify() {
  d=; [ -n "$3" ] || return 0
  rc=0; out=$(printf "%s\n" "$3" | within 600 sh -c "cd \"\$1\" && shasum -a 256 -c -" sh "$1") || rc=$?
  [ $rc -ne 75 ] || exit 75
  [ $rc -eq 0 ] || { d=$(printf "%s\n" "$out" | sed -n "s/^\.\/\(.*\): FAILED.*/\1/p" | head -n 1); d="$2 ${d:-file}"; }
}
# Set db to the database the manifest in folder $1 names, and d to "damaged
# <file>" for the first file it names that folder $2 does not hold by its hash.
hashed() {
  m=$(share cat "$1/backup-manifest.json")
  db=$(printf %s "$m" | python3 -I "$P" database)
  sums=$(printf %s "$m" | python3 -I "$P" sums)
  [ -n "$sums" ] || { d="no usable manifest"; return 0; }
  verify "$2" damaged "$sums"
}
# Set d to how folder $1 disagrees with its own manifest: its names, then in
# prove its files and what the manifest says of a compressed database.
check() { d=$(differs "$1" "$1"); [ -n "$d" ] || prove "$1"; }
prove() {
  hashed "$1" "$1"; [ -z "$d" ] || return 0
  rc=0; within 600 sh -c "python3 -I \"\$1\" proven < \"\$2/backup-manifest.json\" 3< \"\$2/\$3\"" sh "$P" "$1" "${db#* }" || rc=$?
  [ $rc -ne 75 ] || exit 75
  [ $rc -eq 0 ] || d="no proof of ${db#* }"
}

unlike() { bad=1; echo "!!! $1 does not match its manifest ($(printf "%s\n" "$2" | head -n 1)); not settled" >&2; }

# Delete $2/$3, the raw database beside its compressed form, only when the
# compressed one of $1, which hashed names in db, unpacks to exactly its bytes.
# A name proves nothing, nor do first bytes: any other file may be the only
# copy of something, so the job deletes no other file (sd:16821).
drop() {
  within 600 sh -c "python3 -I \"\$1\" unpacks < \"\$2\" 3< \"\$3\"" sh "$P" "$2/$3" "$1/${db#* }" || return 0
  share rm -f "$2/$3"
}

# Set d to a file in NAS copy $2, one local snapshot $1 names, whose bytes a sync
# would replace with others. No manifest proves whose they are, and they may be the only copy of something (sd:16821).
foreign() {
  m=$(share cat "$1/backup-manifest.json")
  l=$(within 600 sh -c "cd \"\$1\" && find . ! -type d" sh "$2")
  there_sums=$(printf "%s\0%s\n" "$m" "$l" | python3 -I "$P" held)
  verify "$2" another "$there_sums"
}

# After check of the local snapshot $1: set d when NAS copy $2 has a manifest that
# says something else of the run, the database's form apart. The files of $1 all
# hash, so its manifest may still be the damaged one.
agrees() {
  d=; theirs=$(share sh -c "[ ! -e \"\$1\" ] || cat \"\$1\"" sh "$2/backup-manifest.json")
  [ -n "$theirs" ] || return 0
  m=$(share cat "$1/backup-manifest.json")
  printf "%s\0%s" "$m" "$theirs" | python3 -I "$P" agrees || d="another backup-manifest.json"
}

# Make NAS copy $2 the local snapshot $1 of the same run, in the form
# its manifest names, and set `whole` only once the two agree (sd:16821).
# Every stop leaves a manifest whose database is there. When the pack has
# compressed $1 since, the copy may be the only whole one: its manifest stays
# until the new form is there and proven, and its old form goes last.
settle() {
  whole=
  check "$1"
  [ -z "$d" ] || { unlike "$1" "$d"; return 0; }
  foreign "$1" "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  agrees "$1" "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  d=$(differs "$1" "$2")
  twin=$(printf "%s\n" "$d" | sed -n "s/^twin //p")
  # A copy that holds anything else can never be marked, and a sync could replace it.
  d=$(printf "%s\n" "$d" | grep -v "^twin \|^lacks " || :)
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  if [ -n "$twin" ]; then
    MIRROR_SYNC_PAIRS="$1|$2|/backup-manifest.json${omit:+,$omit}" sh "$M" sync
    hashed "$1" "$2"
    [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  fi
  MIRROR_SYNC_PAIRS="$1|$2${omit:+|$omit}" sh "$M" sync
  if [ -n "$twin" ]; then
    # Proven again, as that sync wrote too: the raw form may be the last good one.
    hashed "$1" "$2"
    [ -n "$d" ] || share cmp -s "$1/backup-manifest.json" "$2/backup-manifest.json" || d="another backup-manifest.json"
    [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
    drop "$1" "$2" "$twin"
  fi
  check "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  whole=1
}

# Nightly: settle NAS copy $1, which holds the database in both forms, by its
# own manifest: no local snapshot may be left to settle it from (sd:16890).
# The raw file goes after the proof a restore asks: it may be the last good one.
settle_alone() {
  d=$(differs "$1" "$1")
  twin=$(printf "%s\n" "$d" | sed -n "s/^twin //p")
  d=$(printf "%s\n" "$d" | grep -v "^twin " || :)
  [ -n "$d" ] || prove "$1"
  [ -n "$d" ] || { drop "$1" "$1" "$twin"; d=$(differs "$1" "$1"); }
  [ -z "$d" ] || unlike "$1" "$d"
}

# Nightly, last, as it is slow: settle each dated copy in NAS folder $2, newest first. Root
# $1 holds the snapshots `due` names; a copy `skip` names and `due` does not is not touched.
settle_all() {
  end=$(($(date +%s) + 1200))
  for n in $(printf "%s\n" "$held" | dated); do
    from=
    case " $due ,$skip," in
      *" $n "*) from=$1/$n ;;
      *",/$n,"*) continue ;;
      *) l=$(share ls -1 "$2/$n") || { c=$?; [ $c -ne 75 ] || stop 75; bad=1; continue; }
         has "$l" sd.db && has "$l" sd.db.zst || continue ;;
    esac
    [ "$(date +%s)" -lt $end ] || { echo "--- settling stopped at its 1200 s bound; it goes on tomorrow"; break; }
    # A shell of its own, outside any condition: a failed step ends this copy's settling alone.
    set +e
    (set -e; if [ -n "$from" ]; then settle "$from" "$2/$n"; else settle_alone "$2/$n"; fi; exit $bad)
    c=$?; set -e
    [ $c -ne 75 ] || stop 75
    [ $c -eq 0 ] || bad=1
  done
}
