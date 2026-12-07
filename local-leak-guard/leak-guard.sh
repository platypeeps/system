#!/bin/sh
# Refuse a push whose new commits add a line that matches a private pattern,
# and a commit that would add one (sd:12843): the commit-msg hook checks the
# staged diff and the message before the commit exists, in every worktree,
# since linked worktrees share the main checkout's hooks folder.
#
# The patterns are extended regular expressions, one per line, in
# <config>/privacy-patterns (see lib/config.sh). They never enter the
# repository: the file names exactly what must stay out of it. Blank lines and
# lines starting with `#` are ignored. With no file, the guard warns and passes,
# so a machine without the file can still push.
#
# What is checked, per commit being pushed: every added line of its diff, the
# path of every file it touches, and its message. Diffs are read with --text
# and --no-textconv, and grep with -a: a .gitattributes -diff, binary or
# textconv driver would otherwise hide the added lines (sd:12876). Paths
# are read unquoted (core.quotepath=off), so a pattern matches a non-ASCII
# path as committed, not as git's octal escapes. Author and committer fields
# are not checked; they carry the copyright holder's name by design.
#
# A hit prints the commit, the file and the kind of line, never the line
# itself: hook output ends up in terminals, logs and agent transcripts.
#
# Exit codes:
#   0  clean, or no pattern file
#   1  a pushed commit, or the commit being made, matches a pattern
#   2  usage error, git failure, or a pattern grep cannot compile
set -eu

# local-bin-links may link this script into ~/bin; walk $0 to the real file so
# DIR is this folder and ../lib resolves.
SELF="$0"
while [ -L "$SELF" ]; do
  link="$(readlink "$SELF")"
  case "$link" in
    /*) SELF="$link" ;;
    *) SELF="$(dirname "$SELF")/$link" ;;
  esac
done
DIR="$(cd "$(dirname "$SELF")" && pwd)"
. "$DIR/../lib/config.sh"

ME="leak-guard"
PATTERNS="${LEAK_GUARD_PATTERNS:-$(st_config_file "$ME" privacy-patterns)}"
MARKER="# installed by local-leak-guard"
ZERO="0000000000000000000000000000000000000000"

usage() {
  cat <<'USAGE'
leak-guard.sh — refuse a push that adds a line matching a private pattern.

Usage:
  leak-guard.sh check [--range A..B]
  leak-guard.sh scan                   (text on stdin)
  leak-guard.sh hook REMOTE [URL]      (git pre-push; refs on stdin)
  leak-guard.sh commit-hook MSGFILE    (git commit-msg)
  leak-guard.sh install [REPO [HOOK...]]
  leak-guard.sh remove [REPO]
  leak-guard.sh test [-v]
  leak-guard.sh help

Verbs:
  check    Check the commits in A..B. Without --range, check the commits on
           HEAD that no remote-tracking ref has.
  scan     Check the text on stdin. Prints the number of each line that
           matches a pattern, never the line. Exit 0 clean, 1 a match,
           2 a pattern grep cannot compile, 3 no pattern file or no pattern:
           unknown, not clean. The dashboard's File issue action runs it.
  hook     What the pre-push hook runs. Reads git's pre-push lines on stdin
           and checks each pushed ref's new commits.
  commit-hook
           What the commit-msg hook runs. Checks the staged diff's added
           lines and paths, and the message in MSGFILE, before the commit
           exists. A merge checks only the lines new against every
           parent: each side's were checked or published already.
  install  Write REPO's pre-push and commit-msg hooks (default: the
           current repository), or the HOOKs named. They honour
           core.hooksPath and cover every linked worktree. A hook another
           tool wrote is kept and the rest written, then exit 2;
           commit-msg is skipped while the main checkout's guard lacks
           commit-hook.
  remove   Delete the hooks that install wrote.
  test     Run the unittest suite.

Patterns:
  <config>/privacy-patterns, one extended regular expression per line, as
  `grep -E -f` reads them. <config> is SYSTEM_TOOLS_CONFIG, default
  ${XDG_CONFIG_HOME:-$HOME/.config}/system. LEAK_GUARD_PATTERNS names another
  file. A missing file prints a warning and passes.

Exit codes: 0 clean, 1 a match, 2 usage, git or pattern error; scan
adds 3.
USAGE
}

die() {
  printf '%s: %s\n' "$ME" "$1" >&2
  exit 2
}

# Print the pattern file without blank or comment lines into $1. A blank line
# given to grep -f matches every line, so it must never reach grep. Returns 1
# when the file is missing or holds no pattern.
load_patterns() {
  if [ ! -f "$PATTERNS" ]; then
    printf '%s: warning: no pattern file at %s; push not checked.\n' "$ME" "$PATTERNS" >&2
    printf '  Create it with one extended regular expression per line.\n' >&2
    return 1
  fi
  LC_ALL=C grep -Ev '^[[:space:]]*(#|$)' "$PATTERNS" >"$1" || true
  if [ ! -s "$1" ]; then
    printf '%s: warning: %s holds no pattern; push not checked.\n' "$ME" "$PATTERNS" >&2
    return 1
  fi
}

# check_revs <rev-list args...>: check every commit those arguments select.
# Prints one line per hit to stderr and returns 1 on any hit.
check_revs() {
  work="$(mktemp -d "${TMPDIR:-/tmp}/leak-guard.XXXXXX")"
  # shellcheck disable=SC2064
  trap "rm -rf '$work'" EXIT
  if ! load_patterns "$work/patterns"; then
    return 0
  fi
  git rev-list "$@" >"$work/commits" || die "git rev-list $* failed"

  # Two parallel files: text holds what grep reads, one item per line; where
  # holds, on the same line number, what a hit reports instead of the text:
  # <sha> US <path> US <kind>, split on the unit separator (\037) because a
  # tab is IFS whitespace and two in a row would collapse an empty path.
  # awk runs under LC_ALL=C: git cuts hunk headers mid UTF-8 character,
  # and awk in a UTF-8 locale exits 2 on the cut bytes (sd:8069).
  : >"$work/text"
  : >"$work/where"
  while read -r sha; do
    git log -1 --format=%B "$sha" | LC_ALL=C tr -d '\000' |
      LC_ALL=C awk -v s="$sha" -v t="$work/text" -v w="$work/where" '
        { print >> t; print s "\037\037message" >> w }'
    git -c core.quotepath=off show --no-color --no-ext-diff --no-textconv --text --no-renames --format= -p "$sha" |
      collect_diff "$sha"
  done <"$work/commits"
  report_hits push
}

# collect_diff <label>: append each added line and path of the diff on stdin
# to $work/text, and where it came from to $work/where (see check_revs).
# awk ends a record at a NUL byte, so drop each NUL first: the bytes after
# one on its line are still read, and a value split by one still matches.
collect_diff() {
  LC_ALL=C tr -d '\000' | LC_ALL=C awk -v s="$1" -v t="$work/text" -v w="$work/where" '
    /^diff --git / { hdr = 1; path = ""; next }
    hdr && /^\+\+\+ / {
      # git ends the header of a path with a space in a tab; a path that
      # ends in one itself is quoted, so that tab is never part of the path.
      path = substr($0, 5); sub(/^b\//, "", path); sub(/\t$/, "", path)
      if (path == "/dev/null") path = ""
      else { print path >> t; print s "\037" path "\037path" >> w }
      next
    }
    /^@@ / { hdr = 0; next }
    !hdr && /^\+/ { print substr($0, 2) >> t; print s "\037" path "\037added line" >> w }'
}

# match_lines <file>: print the number of each line of <file> a pattern
# matches, read twice: in the caller's locale, as the operator wrote the
# patterns (a character class, a `.` for one non-ASCII letter), and in the
# C locale, since grep in a UTF-8 locale skips a line with invalid bytes,
# which a forced-text diff carries (sd:12876). Returns 2 when either grep
# fails; its own message can quote the pattern, so drop it.
match_lines() {
  ml=0
  grep -a -n -E -f "$work/patterns" "$1" >"$work/m.locale" 2>/dev/null || ml=$?
  [ "$ml" -le 1 ] || return 2
  ml=0
  LC_ALL=C grep -a -n -E -f "$work/patterns" "$1" >"$work/m.bytes" 2>/dev/null || ml=$?
  [ "$ml" -le 1 ] || return 2
  LC_ALL=C cut -d: -f1 "$work/m.locale" "$work/m.bytes" | LC_ALL=C sort -n -u
}

# report_hits <push|commit>: grep $work/text against $work/patterns, name
# each hit from $work/where, and return 1 on any hit.
report_hits() {
  # A pattern grep cannot compile: fail closed, not clean (sd:8803).
  match_lines "$work/text" >"$work/hits" ||
    die "grep could not apply $PATTERNS; fix the file"
  [ -s "$work/hits" ] || return 0
  count="$(wc -l <"$work/hits" | tr -d ' ')"
  printf '%s: %s line(s) match a pattern in %s:\n' "$ME" "$count" "$PATTERNS" >&2
  LC_ALL=C awk 'NR == FNR { hit[$1] = 1; next } FNR in hit' "$work/hits" "$work/where" |
    LC_ALL=C sort -u >"$work/report"
  us="$(printf '\037')"
  while IFS="$us" read -r sha path kind; do
    # A path that matches is itself the leak; name the commit, not the path.
    # Print it only when both readings ran and neither matched.
    if [ -n "$path" ]; then
      printf '%s\n' "$path" >"$work/path"
      if ! match_lines "$work/path" >"$work/pathhit" || [ -s "$work/pathhit" ]; then
        path="(path withheld: it matches)"
      fi
    fi
    printf '  %s %s %s\n' "$sha" "$kind" "$path" >&2
  done <"$work/report"
  if [ "$1" = commit ]; then
    printf '%s: commit refused. Remove those values, or move them to the config folder.\n' "$ME" >&2
  else
    printf '%s: push refused. Rewrite those commits, or move the values to the config folder.\n' "$ME" >&2
  fi
  return 1
}

cmd_check() {
  range=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --range)
        [ $# -ge 2 ] || die "--range needs A..B"
        range="$2"
        shift 2
        ;;
      *) die "unknown option: $1" ;;
    esac
  done
  git rev-parse --git-dir >/dev/null 2>&1 || die "not a git repository"
  if [ -n "$range" ]; then
    check_revs "$range"
  else
    check_revs HEAD --not --remotes
  fi
}

# scan: the text on stdin, through the same reader and `grep -E -f` as a push.
# A missing or empty pattern file is exit 3, not 0: a caller filing text
# outside this machine must not read "no patterns" as "clean" (sd:5103).
# grep's own messages are dropped: a compile error can quote the pattern.
cmd_scan() {
  [ $# -eq 0 ] || die "scan reads stdin and takes no argument"
  work="$(mktemp -d "${TMPDIR:-/tmp}/leak-guard.XXXXXX")"
  # shellcheck disable=SC2064
  trap "rm -rf '$work'" EXIT
  load_patterns "$work/patterns" || exit 3
  cat >"$work/text"
  match_lines "$work/text" >"$work/hits" ||
    die "grep could not apply $PATTERNS; fix the file"
  [ -s "$work/hits" ] || exit 0
  cat "$work/hits"
  exit 1
}

# git runs pre-push with the remote name and URL as arguments and one line per
# ref on stdin: <local ref> <local sha> <remote ref> <remote sha>.
cmd_hook() {
  [ $# -ge 1 ] || die "hook needs the remote name"
  url="${2:-$1}"
  # What the push destination itself holds, asked of the destination: a
  # remote-tracking ref may come from another fetch URL or be stale, so it
  # proves nothing about this destination. A branch that merges main pushes
  # main's commits here first; they are already published there, so skip them.
  # If the destination cannot be asked, skip nothing beyond the ref's own tip.
  published="$(git ls-remote "$url" 2>/dev/null | while read -r sha _ref; do
    git cat-file -e "$sha^{commit}" 2>/dev/null && echo "$sha"
  done | sort -u)" || published=""
  status=0
  while read -r _lref lsha _rref rsha; do
    [ -n "${lsha:-}" ] || continue
    # A deleted ref pushes no commit.
    [ "$lsha" = "$ZERO" ] && continue
    tip=""
    if [ "$rsha" != "$ZERO" ] && git cat-file -e "$rsha^{commit}" 2>/dev/null; then
      tip="$rsha"
    fi
    # Unquoted on purpose: $tip and $published are lists of shas, or empty.
    # With neither, this checks everything: a first push to an unreadable
    # destination.
    # shellcheck disable=SC2086
    ( check_revs "$lsha" --not $tip $published ) || status=1
  done
  return "$status"
}

# git runs commit-msg with the message file; the index holds what the commit
# records. --no-verify skips it; the pre-push hook still checks.
cmd_commit_hook() {
  [ $# -eq 1 ] || die "commit-hook needs the commit message file"
  [ -f "$1" ] || die "no commit message file at $1"
  work="$(mktemp -d "${TMPDIR:-/tmp}/leak-guard.XXXXXX")"
  # shellcheck disable=SC2064
  trap "rm -rf '$work'" EXIT
  load_patterns "$work/patterns" || return 0
  : >"$work/text"
  : >"$work/where"
  LC_ALL=C tr -d '\000' <"$1" | LC_ALL=C awk -v t="$work/text" -v w="$work/where" '
    { print >> t; print "(new commit)\037\037message" >> w }'
  git -c core.quotepath=off diff --cached --no-color --no-ext-diff --no-textconv --text --no-renames -p >"$work/diff" ||
    die "git diff --cached failed"
  collect_diff "(new commit)" <"$work/diff"
  # A merge stages each side's lines, checked at their own commit or
  # published already. A line new against every parent, typed while
  # resolving a conflict, is new in this commit (review round 1).
  merge="$(git rev-parse --git-path MERGE_HEAD)" || die "git rev-parse failed"
  if [ -f "$merge" ]; then
    while read -r parent _; do
      [ -n "$parent" ] || continue
      git -c core.quotepath=off diff --cached --no-color --no-ext-diff --no-textconv --text --no-renames -p "$parent" -- >"$work/diff" ||
        die "git diff --cached $parent failed"
      mv "$work/text" "$work/all.text"
      mv "$work/where" "$work/all.where"
      : >"$work/text"
      : >"$work/where"
      collect_diff "(new commit)" <"$work/diff"
      mv "$work/text" "$work/side.text"
      mv "$work/where" "$work/side.where"
      keep_new_lines
    done <"$merge"
  fi
  report_hits commit
}

# keep_new_lines: of $work/all.{text,where}, keep in $work/{text,where} the
# message and each path or added line that $work/side.* holds as well, for
# the same path: added against that parent too.
keep_new_lines() {
  LC_ALL=C awk -v st="$work/side.text" -v sw="$work/side.where" \
    -v ot="$work/text" -v ow="$work/where" '
    BEGIN {
      while ((getline a < st) > 0) {
        if ((getline b < sw) <= 0) break
        split(b, f, "\037"); seen[f[2] "\037" a] = 1
      }
      printf "" > ot; printf "" > ow
    }
    FNR == NR { txt[FNR] = $0; next }
    {
      split($0, f, "\037")
      if (f[3] == "message" || (f[2] "\037" txt[FNR]) in seen) {
        print txt[FNR] > ot; print $0 > ow
      }
    }' "$work/all.text" "$work/all.where"
}

# hook_text <guard> <verb>: the hook file install writes; machine-setup's
# leak_guards compares against the same bytes.
hook_text() {
  printf '#!/bin/sh\n%s\nexec sh '\''%s'\'' %s "$@"\n' "$MARKER" "$1" "$2"
}

hooks_dir() {
  git -C "$1" rev-parse --git-path hooks 2>/dev/null ||
    die "not a git repository: $1"
}

cmd_install() {
  repo="${1:-.}"
  # The hook names the main checkout's script: a linked worktree's path fails
  # every push once the worktree is removed (sd:3390). machine-setup's repos
  # stage compares against the same path.
  root="$(st_main_checkout "$(cd "$DIR/.." && pwd)")" ||
    die "git cannot name the main checkout of $DIR/.."
  guard="$root/local-leak-guard/leak-guard.sh"
  [ -f "$guard" ] ||
    die "$guard is missing; check out local-leak-guard in the main checkout, then install again"
  [ $# -eq 0 ] || shift
  names="${*:-pre-push commit-msg}"
  for name in $names; do
    case "$name" in
      pre-push | commit-msg) ;;
      *) die "unknown hook: $name (pre-push or commit-msg)" ;;
    esac
  done
  dir="$(hooks_dir "$repo")"
  case "$dir" in /*) ;; *) dir="$(cd "$repo" && pwd)/$dir" ;; esac
  # Each hook on its own: another tool's commit-msg hook must not leave the
  # push unguarded, nor its pre-push hook the commit (review round 1).
  status=0
  mkdir -p "$dir"
  for name in $names; do
    hook="$dir/$name"
    verb=hook
    if [ "$name" = commit-msg ]; then
      verb=commit-hook
      # The hook runs the main checkout's guard: one older than this
      # script lacks the verb and would refuse every commit (round 1).
      if ! guard_has_commit_hook "$guard"; then
        printf '%s: warning: %s has no commit-hook verb; commit-msg not installed. Update that checkout, then install again.\n' "$ME" "$guard" >&2
        continue
      fi
    fi
    if [ -f "$hook" ] && ! grep -qF "$MARKER" "$hook"; then
      printf '%s: %s exists and was not written by %s; add `%s %s "$@"` to it by hand\n' \
        "$ME" "$hook" "$ME" "$guard" "$verb" >&2
      status=2
      continue
    fi
    hook_text "$guard" "$verb" >"$hook"
    chmod +x "$hook"
    printf '%s: installed %s\n' "$ME" "$hook"
  done
  [ -f "$PATTERNS" ] || printf '%s: warning: no pattern file at %s yet.\n' "$ME" "$PATTERNS" >&2
  return "$status"
}

# guard_has_commit_hook <guard>: whether that copy of this script knows the
# commit-hook verb; machine-setup's leak_guards asks the same of its help.
guard_has_commit_hook() {
  sh "$1" help 2>/dev/null | grep -qF 'leak-guard.sh commit-hook MSGFILE'
}

cmd_remove() {
  repo="${1:-.}"
  dir="$(hooks_dir "$repo")"
  case "$dir" in /*) ;; *) dir="$(cd "$repo" && pwd)/$dir" ;; esac
  # Each hook on its own: a foreign one stays, ours still goes; exit 2 then.
  status=0
  for name in pre-push commit-msg; do
    hook="$dir/$name"
    if [ ! -f "$hook" ]; then
      printf '%s: no %s hook in %s\n' "$ME" "$name" "$dir"
    elif grep -qF "$MARKER" "$hook"; then
      rm -f "$hook"
      printf '%s: removed %s\n' "$ME" "$hook"
    else
      printf '%s: %s was not written by %s; left in place\n' "$ME" "$hook" "$ME" >&2
      status=2
    fi
  done
  return "$status"
}

if [ $# -eq 0 ]; then
  usage >&2
  exit 1
fi

cmd="$1"
shift
case "$cmd" in
  check) cmd_check "$@" ;;
  scan) cmd_scan "$@" ;;
  hook) cmd_hook "$@" ;;
  commit-hook) cmd_commit_hook "$@" ;;
  install) cmd_install "$@" ;;
  remove) cmd_remove "$@" ;;
  test) exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@" ;;
  -h|--help|help) usage; exit 0 ;;
  *) usage >&2; exit 1 ;;
esac
