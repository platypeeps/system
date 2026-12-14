#!/bin/sh
# Record additive profile-roster changes, unattended. Nothing else.
#
# `machine-setup.sh capture` is a mirror: it rebuilds each roster from what is
# installed right now and replaces the file wholesale. That is safe in one
# direction and not the other. Installing a cron job and having the roster
# record it is a faithful log of a deliberate act. Losing an entry is a silent
# deletion from the declared configuration, and the causes are rarely
# deliberate -- a job uninstalled to debug something, a plist that failed to
# load after an upgrade, an agent unloaded by hand. Rebuild the machine and it
# is simply not there.
#
# So this runs `capture --additive`, which writes additions and refuses
# removals. When the config folder is a git checkout, profile_commit.py then
# commits the roster files capture added to, and only those; it pushes
# nothing (sd:13556). Exit is capture's own: 0 when it
# wrote or had nothing to do, 3 when a removal was held. Removals are rare,
# which is exactly what makes them worth a notification -- the reverse of the
# daily drift banner this replaces. Any other exit is a failed capture.
#
# A held removal alerts once: while the same held set stands, later nights
# print it and exit 0, so one removal no one has ruled on fails no night after
# the first (sd:6307). A changed set alerts again, and so does one that comes
# back after a night with nothing held. A held exit whose output names nothing,
# or a record the job cannot write, alerts every night: an unknown is no repeat.
#
# It takes no arguments.
set -eu

# An argument it does not know is refused, not run: a mistyped `--help` used
# to write the profiles (sd:3546).
case "${1:-}" in
  -h|--help|help)
    echo "usage: profile-autocapture.sh   (takes no arguments)"
    echo "Record additive profile-roster changes: machine-setup.sh capture --apply --additive."
    echo "In a git config folder, commit the rosters capture added to; push nothing."
    echo "Exit 0 when it wrote or had nothing to do, 3 when a removal was held;"
    echo "the same held removal again exits 0 and says it is still held."
    exit 0 ;;
  "") ;;
  *)
    echo "usage: profile-autocapture.sh   (takes no arguments; help prints what it does)" >&2
    exit 1 ;;
esac

# Same idiom as machine-setup.sh, deliberately, so the two agree.
DIR="$(cd "$(dirname "$0")" && pwd)"
# The profile directory machine-setup.sh reads, resolved the same way.
SYSTEM_TOOLS_CONFIG="${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}"
PROFILE_DIR="${MACHINE_SETUP_PROFILE_DIR:-$SYSTEM_TOOLS_CONFIG/machine-setup/profiles}"
if [ ! -d "$PROFILE_DIR" ]; then
  echo "profile-autocapture: no profile directory at $PROFILE_DIR; nothing to capture." >&2
  exit 1
fi

# Bring the checkout that holds the profiles up to its upstream first:
# capture --apply refuses one behind it. One commit pushed from another
# machine failed 2026-11-28 (sd:11058); a local unpushed commit beside one
# from elsewhere failed 12-01 and 12-02 (sd:11552). A fast-forward when it
# can, else a merge of the upstream, as a session would make by hand; the
# job pushes nothing. It destroys nothing it does not own: merge-tree
# checks first that the merge cannot conflict, update_is_safe that it
# writes only over plainly tracked files, and the job aborts no merge, so
# one a person opens meanwhile stays theirs. Capture's refusal then names
# the fix.

# update_is_safe <repo> <tree>: 0 only when moving the checkout to <tree>
# writes over nothing git would not protect. Git merges overwrite an
# ignored file, and remove one where a folder goes, without asking; so
# each path the update writes, and each folder above it, that exists on
# disk must be exactly a plain index entry (`H`: tracked, not
# assume-unchanged, not skip-worktree). It fails closed: a git call that
# fails, or a name git has to quote, is "not safe".
update_is_safe() {
  _paths=$(git -C "$1" -c core.quotePath=false diff --name-only --no-renames \
             --diff-filter=d HEAD "$2") || return 1
  [ -n "$_paths" ] || return 0
  printf '%s\n' "$_paths" | while IFS= read -r _p; do
    case $_p in '"'*) exit 1 ;; esac
    _q=$_p
    while :; do
      # A real folder above the path is fine; anything else in the way
      # must be the tracked file itself.
      if [ -L "$1/$_q" ] || { [ -e "$1/$_q" ] && { [ "$_q" = "$_p" ] || [ ! -d "$1/$_q" ]; }; }; then
        _have=$(git -C "$1" --literal-pathspecs -c core.quotePath=false ls-files -v -- "$_q") || exit 1
        [ "$_have" = "H $_q" ] || exit 1
      fi
      case $_q in */*) _q=${_q%/*} ;; *) break ;; esac
    done
  done
}

repo=$(git -C "$PROFILE_DIR" rev-parse --show-toplevel 2>/dev/null || :)
if [ -n "$repo" ] && git -C "$repo" rev-parse --verify --quiet '@{u}' >/dev/null 2>&1; then
  . "$DIR/../lib/bounded.sh"
  mhead=$(git -C "$repo" rev-parse --git-path MERGE_HEAD)
  case $mhead in /*) ;; *) mhead="$repo/$mhead" ;; esac
  if [ -e "$mhead" ]; then
    # Someone's merge is open here; it is theirs to finish.
    echo "profile-autocapture: a merge is open in $repo; left as it is." >&2
  elif ! { st_step 120 env GIT_SSH_COMMAND="ssh -o ConnectTimeout=5" git -C "$repo" fetch --quiet \
           && up=$(git -C "$repo" rev-parse --verify '@{u}^{commit}') \
           && tree=$(git -C "$repo" merge-tree --write-tree HEAD "$up") \
           && update_is_safe "$repo" "$tree" \
           && { git -C "$repo" merge --ff-only --no-overwrite-ignore --quiet "$up" 2>/dev/null \
                || git -C "$repo" merge --no-edit --no-overwrite-ignore --quiet "$up"; }; }; then
    echo "profile-autocapture: could not bring $repo up to its upstream; capture decides." >&2
  fi
fi

# The held set last alerted on, in machine-setup.sh's state folder.
STATE_DIR="${MACHINE_SETUP_STATE:-$HOME/.config/machine-setup}"
HELD_RECORD="$STATE_DIR/autocapture-held"

out=$(mktemp "${TMPDIR:-/tmp}/profile-autocapture.XXXXXX")
before=$(mktemp "${TMPDIR:-/tmp}/profile-autocapture.XXXXXX")
log=$(mktemp "${TMPDIR:-/tmp}/profile-autocapture.XXXXXX")
trap 'rm -f "$out" "$before" "$log"' EXIT
# The job commits or undoes only a roster capture names in $log as written
# (sd:13554) and that was clean before; without that list it captures nothing.
if ! python3 "$DIR/profile_commit.py" dirty "$PROFILE_DIR" > "$before"; then
  echo "profile-autocapture: cannot list prior edits; nothing captured." >&2
  exit 1
fi
rc=0
MACHINE_SETUP_CAPTURE_LOG="$log" sh "$DIR/machine-setup.sh" capture --apply --additive > "$out" || rc=$?
cat "$out"
if [ "$rc" -eq 0 ]; then
  rm -f "$HELD_RECORD"
elif [ "$rc" -eq 3 ]; then
  # The held manifests and their entries, as capture names them.
  held=$(grep -E '^    (HELD|REFUSED) |^              - ' "$out" || :)
  if [ -n "$held" ] && [ "$held" = "$(cat "$HELD_RECORD" 2>/dev/null || :)" ]; then
    echo "profile-autocapture: this removal is still held, reported before; not alerting again."
    rc=0
  elif [ -n "$held" ]; then
    { mkdir -p "$STATE_DIR" && printf '%s\n' "$held" > "$HELD_RECORD"; } 2>/dev/null \
      || echo "profile-autocapture: cannot record the held removal in $HELD_RECORD; it alerts again." >&2
  fi
else
  echo "profile-autocapture: capture failed (rc=$rc)." >&2
fi
# A write the job does not commit it undoes, so the next run retries clean.
if [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]; then
  python3 "$DIR/profile_commit.py" commit "$PROFILE_DIR" "$before" "$log" || { [ "$rc" -ne 0 ] || rc=1; }
else
  python3 "$DIR/profile_commit.py" undo "$PROFILE_DIR" "$before" "$log" || :
fi
exit "$rc"
