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
            run id, and changes neither copy. Last, it settles each dated
            copy that holds sd.db beside sd.db.zst, newest first: the raw
            file goes once the compressed one unpacks to its bytes. It
            starts none after 1200 s; the next night goes on
  hourly    copy each local snapshot the NAS folder does not hold proven
            whole (a .whole/<name>@<run id> marker), newest first, under
            7 days old; exits 1, after the rest, when the name there
            holds another run, or files and no manifest, or when
            a copy does not match its manifest, and marks none of these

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
M="$DIR/mirror-sync.sh" P="$DIR/snapshot_manifest.py"
export MIRROR_SYNC_ADDITIVE=1
. "$DIR/../lib/bounded.sh"
. "$DIR/snapshot-copy.sh"

day="[0-9]{4}-[0-9]{2}-[0-9]{2}([.][0-9]+)?"
dated() { grep -E "^$day\$" | sort -t. -k1,1r -k2,2nr; }
has() { printf "%s\n" "$1" | grep -qxF -- "$2"; }
bad=0 omit=
# Nightly: end with code $1, or 1 after a conflict: the job passes a 75 as a skip.
stop() { [ "$bad" -eq 0 ] || exit 1; exit "$1"; }
# Nightly: whether NAS copy $2 may take local snapshot $1: it holds the same
# run, or no file yet.
same_run() {
  id=$(python3 -I "$P" run < "$1/backup-manifest.json") || id=unknown
  there=$(held_run "$2") || stop $?
  [ "$there" != none ] || return 0
  [ "$there" = unknown ] || [ "$there" != "$id" ] || return 0
  echo "!!! $2 holds run $there, not $id of $1; both kept, nothing copied" >&2
  return 1
}

case "$mode" in
  nightly)
    omit="runner-journal/*.lock" skip=$omit held='' due=''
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
        elif same_run "$1/$d" "$2/$d"; then
          # Compressed here since: the root copy would put sd.db.zst beside
          # the copy's sd.db, under a manifest no check has proven (sd:16890).
          [ -e "$1/$d/sd.db.zst" ] || [ ! -e "$1/$d/sd.db" ] || continue
          l=$(share ls -1 "$2/$d") || stop $?
          has "$l" sd.db || continue
          due="$due $d"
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
    [ $c -eq 0 ] || stop $c
    settle_all "$1" "$2"
    stop 0    ;;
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
      id=$(python3 -I "$P" run < "$1/$n/backup-manifest.json")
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
      # A name-only marker over this run needs no sync once the copy is proven against its own manifest.
      d=sync; [ "$old$there" != "1$id" ] || check "$at"
      # Alone on its line: in a condition the shell ignores a failed step inside it.
      whole=1; [ -z "$d" ] || settle "$1/$n" "$at"
      [ -n "$whole" ] || continue
      [ "$at" = "$2/$n" ] || share mv "$at" "$2/$n"
      share sh -c ": > \"\$1@\$2\" && rm -f \"\$1\"" sh "$2/.whole/$n" "$id"
    done
    exit $bad    ;;
esac
