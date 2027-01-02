# shellcheck shell=sh
# shellcheck disable=SC2154,SC2034 # sd-backup-publish.sh sets M and P, and reads bad and whole
# The share steps of sd-backup-publish.sh, which sources this; it defines
# functions only. P is snapshot_manifest.py, M is mirror-sync.sh.

# A share step under the probe bound, or its own; past it, the share-down exit 75.
share() { within "${MIRROR_SYNC_PROBE_TIMEOUT:-60}" "$@"; }
within() { rc=0; st_bounded "$@" || rc=$?; shift
  [ $rc -ne 124 ] || { echo "!!! NAS folder does not answer: $*" >&2; exit 75; }; return $rc; }

# The run a NAS copy holds: "none" with no manifest, "unknown" when its
# manifest names none. A listing that fails ends the run; it is not "none".
held_run() { share sh -c "l=\$(ls -1 \"\$1\") || exit 1
  printf \"%s\n\" \"\$l\" | grep -qx backup-manifest.json || { echo none; exit 0; }
  exec python3 -I \"\$2\" run < \"\$1/backup-manifest.json\"" sh "$1" "$P"; }
# How folder $2 disagrees with the manifest in folder $1, a line per name; nothing when it agrees.
differs() { m=$(share cat "$1/backup-manifest.json") || exit $?
  l=$(within 600 sh -c "cd \"\$1\" && find . -mindepth 1" sh "$2") || exit $?
  printf '%s\0%s\n' "$m" "$l" | python3 -I "$P" differs; }

unlike() { bad=1; echo "!!! $1 does not match its manifest ($(printf "%s\n" "$2" | head -n 1)); not marked" >&2; }

# Hourly: make NAS copy $2 the local snapshot $1 of the same run, in the form
# its manifest names, and set `whole` only once the two agree (sd:16821).
# Every stop leaves a manifest whose database is there. When the pack has
# compressed $1 since, the copy may be the only whole one: its manifest stays
# until the new form is there and proven, and its old form goes last.
settle() {
  whole=
  d=$(differs "$1" "$1")
  [ -z "$d" ] || { unlike "$1" "$d"; return 0; }
  d=$(differs "$1" "$2")
  case "$d" in *"twin "*)
    MIRROR_SYNC_PAIRS="$1|$2|/backup-manifest.json" sh "$M" sync
    db=$(python3 -I "$P" database < "$1/backup-manifest.json")
    sum=$(within 600 sh -c "shasum -a 256 < \"\$1\"" sh "$2/${db#* }")
    [ "${sum%% *}" = "${db%% *}" ] || { bad=1
      echo "!!! $2/${db#* } is not the database $1 names; both forms kept, not marked" >&2; return 0; } ;;
  esac
  MIRROR_SYNC_PAIRS="$1|$2" sh "$M" sync
  printf "%s\n" "$d" | sed -nE "s/^(twin|temp) //p" | while IFS= read -r f; do share rm -f "$2/$f"; done
  d=$(differs "$2" "$2")
  [ -z "$d" ] || { unlike "$2" "$d"; return 0; }
  whole=1
}
