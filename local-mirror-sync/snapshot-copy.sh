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
# How folder $2 disagrees with the manifest in folder $1, a line per name; nothing when it agrees.
differs() { m=$(share cat "$1/backup-manifest.json") || exit $?
  l=$(within 600 sh -c "cd \"\$1\" && find . -mindepth 1" sh "$2") || exit $?
  printf '%s\0%s\n' "$m" "$l" | python3 -I "$P" differs; }
# Set d to "damaged <file>" unless folder $2 holds the database the manifest in folder $1 names, by its hash.
hashed() {
  m=$(share cat "$1/backup-manifest.json")
  db=$(printf %s "$m" | python3 -I "$P" database)
  sum=$(within 600 sh -c "shasum -a 256 < \"\$1\"" sh "$2/${db#* }")
  d=; [ "${sum%% *}" = "${db%% *}" ] || d="damaged ${db#* }"
}
# Set d to how folder $1 disagrees with its own manifest: its names, then its database.
check() { d=$(differs "$1" "$1"); [ -n "$d" ] || hashed "$1" "$1"; }

unlike() { bad=1; echo "!!! $1 does not match its manifest ($(printf "%s\n" "$2" | head -n 1)); not marked" >&2; }

# Delete $2/$3, the database's other form or what a stopped rsync left, only
# when its bytes begin the file of $1 it was made from: a name proves nothing,
# and a file with any other byte may be the only one (sd:16821).
drop() {
  from=$(python3 -I "$P" source "$3" < "$1/backup-manifest.json") || return 0
  within 600 sh -c "python3 -I \"\$1\" begins \"\$2\" < \"\$3\" 3< \"\$4\"" \
    sh "$P" "${from%% *}" "$2/$3" "$1/${from#* }" || return 0
  share rm -f "$2/$3"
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
  d=$(differs "$1" "$2")
  spare=$(printf "%s\n" "$d" | sed -nE "s/^(twin|temp) //p")
  case "$d" in *"twin "*)
    MIRROR_SYNC_PAIRS="$1|$2|/backup-manifest.json" sh "$M" sync
    hashed "$1" "$2"
    [ -z "$d" ] || { unlike "$2" "$d"; return 0; } ;;
  esac
  MIRROR_SYNC_PAIRS="$1|$2" sh "$M" sync
  [ -z "$spare" ] || printf "%s\n" "$spare" | while IFS= read -r f; do drop "$1" "$2" "$f"; done
  check "$2"
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  whole=1
}
