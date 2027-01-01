#!/bin/sh
# Selectively mirror WAV, MP3 and MP4 files from a source folder into a backup.
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"

case "${1:-}" in
  sync|plan|list)
    MODE="$1"
    ;;
  test)
    shift
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: ai-songs-backup.sh sync|plan|list|test

  list   show the source, destination, and matching-file count
  plan   show a dry run without changing the destination
  sync   create an exact selective mirror of WAV, MP3 and MP4 files
  test   run this folder's tests (extra args go to unittest)

AI_SONGS_SOURCE and AI_SONGS_DESTINATION come from the environment or from
$SYSTEM_TOOLS_CONFIG/ai-songs-backup/.env (see .env.example).

Relative paths below the source are preserved. Files in the destination that
are absent from the source, or are not WAV, MP3 or MP4 files, are deleted.
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") sync|plan|list|test" >&2
    exit 1
    ;;
esac

st_source_env ai-songs-backup
for var in AI_SONGS_SOURCE AI_SONGS_DESTINATION; do
  eval "val=\${$var:-}"
  [ -n "$val" ] || { st_missing "$var" ai-songs-backup .env; exit 1; }
done
SOURCE="$AI_SONGS_SOURCE"
DESTINATION="$AI_SONGS_DESTINATION"

[ -d "$SOURCE" ] || {
  echo "ai-songs-backup.sh: source missing: $SOURCE" >&2
  exit 1
}
[ -d "$DESTINATION" ] || {
  echo "ai-songs-backup.sh: destination missing: $DESTINATION" >&2
  exit 1
}
# Everything below uses the physical paths: a link, a `..` or another letter
# case can name the source again, and rsync --delete would empty it (sd:16688).
# `$(...)` drops trailing newlines, which a folder name can end in, and then
# names another folder: a dot guards them. `./` keeps `-` and CDPATH out of cd.
physical() {
  case "$1" in /*) at="$1" ;; *) at="./$1" ;; esac
  cd -P "$at" && pwd -P && printf .
}
SOURCE="$(physical "$SOURCE")"
SOURCE="${SOURCE%?.}"
DESTINATION="$(physical "$DESTINATION")"
DESTINATION="${DESTINATION%?.}"

# Is the folder $1 the folder $2, or below it? Each parent is compared by
# device and inode, which a second name for one folder shares.
within() {
  at="$1"
  while [ -n "$at" ]; do
    # shellcheck disable=SC3013 # every sh this runs under has -ef
    [ "$at" -ef "$2" ] && return 0
    at="${at%/*}"
  done
  [ "$2" = / ]
}
if within "$DESTINATION" "$SOURCE"; then
  if within "$SOURCE" "$DESTINATION"; then
    echo "ai-songs-backup.sh: source equals destination" >&2
  else
    echo "ai-songs-backup.sh: destination is inside source" >&2
  fi
  exit 1
fi
if within "$SOURCE" "$DESTINATION"; then
  echo "ai-songs-backup.sh: source is inside destination" >&2
  exit 1
fi

MATCH_COUNT=$(find "$SOURCE" -type f \
  \( -iname '*.wav' -o -iname '*.mp3' -o -iname '*.mp4' \) \
  -print | wc -l | tr -d ' ')
[ "$MATCH_COUNT" -gt 0 ] || {
  echo "ai-songs-backup.sh: no WAV, MP3 or MP4 files found; refusing to empty destination" >&2
  exit 1
}

if [ "$MODE" = "list" ]; then
  echo "$SOURCE  ->  $DESTINATION"
  echo "media files: $MATCH_COUNT"
  exit 0
fi

RSYNC_FLAGS="-a --delete --delete-excluded --prune-empty-dirs"
if [ "$MODE" = "plan" ]; then
  RSYNC_FLAGS="$RSYNC_FLAGS --dry-run -v"
fi

# shellcheck disable=SC2086
rsync $RSYNC_FLAGS \
  --include '*/' \
  --include '*.[mM][pP]3' \
  --include '*.[mM][pP]4' \
  --include '*.[wW][aA][vV]' \
  --exclude '*' \
  "$SOURCE/" "$DESTINATION/"

if [ "$MODE" = "plan" ]; then
  echo "plan complete: $MATCH_COUNT media file(s)"
else
  echo "backed up: $MATCH_COUNT media file(s)"
fi
