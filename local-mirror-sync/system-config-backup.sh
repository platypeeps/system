#!/bin/sh
# Copy the config folder the tools read (SYSTEM_TOOLS_CONFIG, resolved by
# lib/config.sh; sd:16745) to a backup disk as a dated tarball named
# for this host; moved out of system-config-backup.job (sd:13528), whose
# comments give the why of each step.
# Usage: system-config-backup.sh run
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

case "${1:-}" in
  run) ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: system-config-backup.sh run

  run   tar the config folder to SYSTEM_CONFIG_BACKUP_DESTINATION as
        system-config-<host>-<date>.tar.gz, written to a temp name and
        renamed. The folder is SYSTEM_TOOLS_CONFIG, default
        ${XDG_CONFIG_HOME:-$HOME/.config}/system; it is system/ in the
        tarball, and a missing one fails. Then prune this host's tarballs over 90 days old, in that
        folder only. Refuses the change-me placeholder, and a /Volumes
        path that is on the boot disk.
HELPEOF
    exit 0 ;;
  *) echo "usage: $(basename "$0") run" >&2; exit 1 ;;
esac

D="${SYSTEM_CONFIG_BACKUP_DESTINATION:-/Volumes/change-me-backup-disk/Backup Local/system-config}"
case "$D" in
  *change-me*)
    echo "set SYSTEM_CONFIG_BACKUP_DESTINATION to the backup folder; refusing the change-me placeholder" >&2
    exit 1 ;;
  /Volumes|/Volumes/*)
    # The nearest part that exists, links and '..' resolved, must not be
    # on the boot disk's device: a detached disk leaves a plain folder.
    E="$D"
    while [ ! -e "$E" ]; do E=$(dirname "$E"); done
    d=$(stat -L -f %d "$E" 2>/dev/null) || d=
    if [ -z "$d" ] || [ "$d" = "$(stat -L -f %d /)" ]; then
      echo "$D is not on a mounted disk; refusing to write a backup to the boot disk" >&2
      exit 1
    fi ;;
esac
. "$DIR/../lib/config.sh"
C=$(cd "$SYSTEM_TOOLS_CONFIG" >/dev/null 2>&1 && pwd -P) || {
  echo "no config folder at $SYSTEM_TOOLS_CONFIG (SYSTEM_TOOLS_CONFIG); nothing backed up" >&2
  exit 1
}
H=$(hostname -s | tr "[:upper:]" "[:lower:]")
DD="20[0-9][0-9]-[0-1][0-9]-[0-3][0-9]"
OUT="$D/system-config-$H-$(date +%Y-%m-%d).tar.gz"
mkdir -p "$D"
T="$D/.partial-$$.tar.gz"
trap 'rm -f "$T"' EXIT # a stopped tar leaves no part with secrets in it
# Any root is system/ in the tarball; S leaves symlink targets alone.
if tar --version 2>/dev/null | grep -q GNU; then set -- --transform 's,^\.,system,S'; else set -- -s ',^\.,system,S'; fi
tar -czf "$T" -C "$C" "$@" .
mv "$T" "$OUT"
find "$D" -maxdepth 1 -name "system-config-$H-$DD.tar.gz" -mtime +90 -delete
ls -l "$OUT"
