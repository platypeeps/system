#!/bin/sh
# Retired: the Review Queue brief (sd:13529); the dashboard's queues show
# the same rows. The entrypoint stays until the installed
# obsidian-review-daily job file goes (sd:13834): a missing script would
# fail that run each morning. Delete this folder after that.
set -e

usage() {
  echo "Usage: obsidian-review.sh run|help"
  echo "  run   retired: prints one attention line asking to delete the"
  echo "        obsidian-review-daily job file, and exits 0"
}

case "${1:-}" in
  run)
    echo "SD_REPORT_ATTENTION: obsidian-review is retired (sd:13529); delete the obsidian-review-daily job file" ;;
  help|-h|--help)
    echo "obsidian-review.sh: retired (sd:13529)"
    usage ;;
  *)
    usage >&2
    exit 1 ;;
esac
