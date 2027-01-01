#!/bin/sh
# Copy sd-db snapshots to the NAS, each whole or not at all: the publish
# step of sd-db-backup (nightly) and sd-db-backup-hourly, moved out of
# their .job files (sd:13528). The jobs' comments give the why of each
# step; the jobs bound the whole call with st_step.
# Usage: sd-backup-publish.sh nightly|hourly SNAPSHOT_ROOT NAS_FOLDER
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

usage() {
  cat <<'EOF'
usage: sd-backup-publish.sh nightly|hourly SNAPSHOT_ROOT NAS_FOLDER

  nightly   copy the newest dated snapshot through NAS_FOLDER/.incoming,
            rename it, then copy the root additively and delete the
            .incoming parts this root owns; exits 1, after the rest,
            when a dated name there holds another run, or files and no
            run id, and changes neither copy
  hourly    copy each local snapshot the NAS folder does not hold proven
            whole (a .whole/<name>@<run id> marker), newest first, under
            7 days old; exits 1, after the rest, when the name there
            holds another run, or is marked and has no manifest, and
            changes neither copy

Share steps outside mirror-sync run under MIRROR_SYNC_PROBE_TIMEOUT
(default 60 s); past it the run exits 75, the share-down skip.
EOF
}

case "${1:-}" in
  -h|--help|help) usage; exit 0 ;;
  nightly|hourly) [ "$#" -eq 3 ] || { usage >&2; exit 1; } ;;
  *) usage >&2; exit 1 ;;
esac
mode=$1; shift
M="$DIR/mirror-sync.sh"
export MIRROR_SYNC_ADDITIVE=1
. "$DIR/../lib/bounded.sh"

# A share step under the probe bound; past it, the share-down exit 75.
share() { rc=0; st_bounded "${MIRROR_SYNC_PROBE_TIMEOUT:-60}" "$@" || rc=$?
  [ $rc -ne 124 ] || { echo "!!! NAS folder does not answer: $*" >&2; exit 75; }; return $rc; }

day="[0-9]{4}-[0-9]{2}-[0-9]{2}([.][0-9]+)?"
# Print the run a manifest on stdin names, its own top-level key alone, or
# "unknown". It reads stdin, as launchd may refuse python a path on a volume.
# An object that names a key twice reads as null: json keeps the last one.
run='import json, re, sys
once = lambda pairs: dict(pairs) if len(dict(pairs)) == len(pairs) else None
try: m = json.loads(sys.stdin.buffer.read(), object_pairs_hook=once)
except (ValueError, RecursionError): m = None
r = m.get("run_id") if isinstance(m, dict) else None
print(r if isinstance(r, str) and re.fullmatch("[0-9a-f]{32}", r) else "unknown")'
dated() { grep -E "^$day\$" | sort -t. -k1,1r -k2,2nr; }
has() { printf "%s\n" "$1" | grep -qxF -- "$2"; }
# The run a NAS copy holds: "none" with no manifest, "unknown" when its
# manifest names none. A listing that fails ends the run; it is not "none".
held_run() { share sh -c "l=\$(ls -1 \"\$1\") || exit 1
  printf \"%s\n\" \"\$l\" | grep -qx backup-manifest.json || { echo none; exit 0; }
  exec python3 -I -c \"\$2\" < \"\$1/backup-manifest.json\"" sh "$1" "$run"; }
bad=0
# Nightly: end with code $1, or 1 after a conflict: the job passes a 75 as a skip.
stop() { [ "$bad" -eq 0 ] || exit 1; exit "$1"; }
# Nightly: whether NAS copy $2 may take local snapshot $1: it holds the same
# run, or no file yet. Files with no manifest may be another run's only copy.
same_run() {
  id=$(python3 -I -c "$run" < "$1/backup-manifest.json") || id=unknown
  there=$(held_run "$2") || stop $?
  if [ "$there" = none ]; then
    f=$(share find "$2" ! -type d -print -quit) || stop $?
    [ -n "$f" ] || return 0
    there=unknown
  fi
  [ "$there" = unknown ] || [ "$there" != "$id" ] || return 0
  echo "!!! $2 holds run $there, not $id of $1; both kept, nothing copied" >&2
  return 1
}

case "$mode" in
  nightly)
    skip="runner-journal/*.lock"
    n=$(ls -1 "$1" 2>/dev/null | dated | head -n 1)
    if [ -n "$n" ]; then
      held=$(share sh -c "mkdir -p \"\$1/.incoming\" && ls -1 \"\$1\"" sh "$2")
      parts=$(share ls -1 "$2/.incoming")
      part=$2/.incoming/$n
      if has "$held" "$n"; then :
      # Disown the part before the check: no cleanup, tonight's or a later one,
      # may delete a part reported as kept. Staging writes the owner file again.
      elif has "$parts" "$n" && {
        share sh -c "[ ! -e \"\$1.owner\" ] || { o=\$(cat \"\$1.owner\") || exit 1
          [ \"\$o\" != \"\$2\" ] || rm -f \"\$1.owner\"; }" sh "$part" "$1" || stop $?
        ! same_run "$1/$n" "$part"; }; then bad=1; skip="$skip,/$n"
      else
        share sh -c "printf %s \"\$2\" > \"\$1.owner\" && mkdir -p \"\$1\"" sh "$part" "$1"
        MIRROR_SYNC_PAIRS="$1/$n|$part|runner-journal/*.lock" sh "$M" sync
        # A name taken since the listing: mv would move the part into it.
        s=0; share sh -c "[ ! -e \"\$2\" ] || exit 3; mv \"\$1\" \"\$2\"" sh "$part" "$2/$n" || s=$?
        case $s in 0) share rm -f "$part.owner" ;; 3) ;; *) exit $s ;; esac
      fi
      # The root copy writes every dated name, so ask each one the NAS holds.
      held=$(share ls -1 "$2") || stop $?
      for d in $(ls -1 "$1" | dated); do
        has "$held" "$d" || continue
        if [ ! -f "$1/$d/backup-manifest.json" ]; then
          # No snapshot: a stopped one, or a name promote holds as an empty folder.
          echo "--- $1/$d has no manifest; the NAS copy stays as it is"
        elif same_run "$1/$d" "$2/$d"; then continue
        else bad=1; fi
        skip="$skip,/$d"
      done
    fi
    MIRROR_SYNC_PAIRS="$1|$2|$skip" sh "$M" sync || stop $?
    c=0; st_bounded 600 sh -c "r=0; for f in \"\$1\"/.incoming/*.owner; do [ -f \"\$f\" ] || continue
      x=\${f##*/}; x=\${x%.owner}; case \$x in \"\"|[!0-9]*|*[!0-9.-]*) continue ;; esac
      [ \"\$(cat \"\$f\")\" = \"\$2\" ] || continue
      rm -rf \"\$1/.incoming/\$x\" && rm -f \"\$f\" || r=1; done; exit \$r" sh "$2" "$1" || c=$?
    [ $c -ne 124 ] || { echo "warning: .incoming cleanup stopped at its 600 s bound; it goes on tomorrow"; c=0; }
    stop $c    ;;
  hourly)
    cut=$(date -u -v-7d +%Y-%m-%d 2>/dev/null || date -u -d "7 days ago" +%Y-%m-%d)
    held=$(share sh -c "mkdir -p \"\$1/.whole\" \"\$1/.incoming\" && ls -1 \"\$1\"" sh "$2")
    marks=$(share ls -1 "$2/.whole")
    gone=
    for m in $(printf "%s\n" "$marks" | grep -E "^$day(@[0-9a-f]{32})?\$"); do has "$held" "${m%%@*}" || gone="$gone $m"; done
    [ -z "$gone" ] || share sh -c "cd \"\$1/.whole\" && shift && rm -f -- \"\$@\"" sh "$2" $gone
    for n in $(ls -1 "$1" 2>/dev/null | dated); do
      [ -f "$1/$n/backup-manifest.json" ] || continue
      expr "x${n%%.*}" ">" "x$cut" > /dev/null || continue
      id=$(python3 -I -c "$run" < "$1/$n/backup-manifest.json")
      [ "$id" != unknown ] || { echo "!!! $1/$n has no run id in its manifest; not copied" >&2; bad=1; continue; }
      old=
      if has "$held" "$n"; then
        ! has "$marks" "$n@$id" || continue
        at=$2/$n; ! has "$marks" "$n" || old=1
      else at=$2/.incoming/$n; share mkdir -p "$at"; fi
      there=$(held_run "$at")
      # A marked copy is whole; without its manifest its run is unknown, not none.
      [ "$at$there" != "$2/${n}none" ] || ! has "$(printf "%s\n" "$marks" | sed "s/@.*//")" "$n" || there=unknown
      case "$there" in
        "$id"|none) ;;
        *) echo "!!! $at holds run $there, not $id of $1/$n; both kept, nothing copied" >&2; bad=1; continue ;;
      esac
      # A name-only marker over this run needs no sync: local may be compressed since.
      [ "$old$there" = "1$id" ] || MIRROR_SYNC_PAIRS="$1/$n|$at" sh "$M" sync
      [ "$at" = "$2/$n" ] || share mv "$at" "$2/$n"
      share sh -c ": > \"\$1@\$2\" && rm -f \"\$1\"" sh "$2/.whole/$n" "$id"
    done
    exit $bad    ;;
esac
