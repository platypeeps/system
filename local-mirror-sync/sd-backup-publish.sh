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
            .incoming parts this root owns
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

case "$mode" in
  nightly)
    n=$(for d in "$1"/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*; do
          d=${d##*/}; printf '%s\n' "$d" | grep -E "^[0-9]{4}-[0-9]{2}-[0-9]{2}([.][0-9]+)?\$"
        done | sort -t. -k1,1 -k2,2n | tail -n 1) || n=
    if [ -n "$n" ]; then
      s=0; share sh -c "set -e; [ ! -e \"\$1/\$2\" ] || exit 3; mkdir -p \"\$1/.incoming\"
        printf %s \"\$3\" > \"\$1/.incoming/\$2.owner\"; mkdir -p \"\$1/.incoming/\$2\"" sh "$2" "$n" "$1" || s=$?
      if [ $s -eq 0 ]; then
        MIRROR_SYNC_PAIRS="$1/$n|$2/.incoming/$n|runner-journal/*.lock" sh "$M" sync
        share mv "$2/.incoming/$n" "$2/$n"
        share rm -f "$2/.incoming/$n.owner"
      elif [ $s -ne 3 ]; then exit $s; fi
    fi
    MIRROR_SYNC_PAIRS="$1|$2|runner-journal/*.lock" sh "$M" sync
    c=0; st_bounded 600 sh -c "r=0; for f in \"\$1\"/.incoming/*.owner; do [ -f \"\$f\" ] || continue
      x=\${f##*/}; x=\${x%.owner}; case \$x in \"\"|[!0-9]*|*[!0-9.-]*) continue ;; esac
      [ \"\$(cat \"\$f\")\" = \"\$2\" ] || continue
      rm -rf \"\$1/.incoming/\$x\" && rm -f \"\$f\" || r=1; done; exit \$r" sh "$2" "$1" || c=$?
    [ $c -ne 124 ] || { echo "warning: .incoming cleanup stopped at its 600 s bound; it goes on tomorrow"; c=0; }
    exit $c    ;;
  hourly)
    day="[0-9]{4}-[0-9]{2}-[0-9]{2}([.][0-9]+)?"
    run='s/.*"run_id": *"\([0-9a-f]\{32\}\)".*/\1/p'
    dated() { grep -E "^$day\$" | sort -t. -k1,1r -k2,2nr; }
    has() { printf "%s\n" "$1" | grep -qxF -- "$2"; }
    # The run a NAS copy holds: "none" with no manifest, "unknown" when its
    # manifest names none. A listing that fails ends the run; it is not "none".
    held_run() { share sh -c "l=\$(ls -1 \"\$1\") || exit 1
      printf \"%s\n\" \"\$l\" | grep -qx backup-manifest.json || { echo none; exit 0; }
      r=\$(sed -n \"\$2\" \"\$1/backup-manifest.json\") || exit 1; echo \"\${r:-unknown}\"" sh "$1" "$run"; }
    cut=$(date -u -v-7d +%Y-%m-%d 2>/dev/null || date -u -d "7 days ago" +%Y-%m-%d)
    held=$(share sh -c "mkdir -p \"\$1/.whole\" \"\$1/.incoming\" && ls -1 \"\$1\"" sh "$2")
    marks=$(share ls -1 "$2/.whole")
    gone=
    for m in $(printf "%s\n" "$marks" | grep -E "^$day(@[0-9a-f]{32})?\$"); do has "$held" "${m%%@*}" || gone="$gone $m"; done
    [ -z "$gone" ] || share sh -c "cd \"\$1/.whole\" && shift && rm -f -- \"\$@\"" sh "$2" $gone
    bad=0
    for n in $(ls -1 "$1" 2>/dev/null | dated); do
      [ -f "$1/$n/backup-manifest.json" ] || continue
      expr "x${n%%.*}" ">" "x$cut" > /dev/null || continue
      id=$(sed -n "$run" "$1/$n/backup-manifest.json")
      [ -n "$id" ] || { echo "!!! $1/$n has no run id in its manifest; not copied" >&2; bad=1; continue; }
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
