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
# path of every file it touches, and its message. Diffs are read with
# --text, through each textconv driver and raw, and grep with -a: a
# .gitattributes -diff or binary, or a driver, would otherwise hide added
# lines, and a driver can decode what the raw blob hides (sd:12876). Paths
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
           core.hooksPath and cover every linked worktree; with a
           relative core.hooksPath they are git config hooks. Another
           tool's commit-msg hook stays, and the guard runs beside it as a
           config hook; its pre-push hook is kept and the rest written,
           then exit 2;
           commit-msg is skipped while the main checkout's guard lacks
           commit-hook.
  remove   Delete the hooks and config hooks that install wrote.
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
    read_diff show --format= -p "$sha" >"$work/diff" ||
      die "git show $sha failed"
    collect_diff "$sha" <"$work/diff"
  done <"$work/commits"
  report_hits push
}

# collect_diff <label>: append each added line and path of the diff on stdin
# to $work/text, and where it came from to $work/where (see check_revs).
# The path comes from the `diff --git` header: a binary, empty or mode-only
# change has no `+++` line (sd:12871). --no-renames makes both halves the
# same path; a quoted header keeps git's quoting. A deleted file's path is
# not checked: removing a leak must pass. awk ends a record at a NUL
# byte, so a diff that holds one is read in match_lines' three forms: the
# NUL deleted, as \001 and as \377; emit drops the lines they share.
collect_diff() {
  cat >"$work/cd.in"
  {
    LC_ALL=C tr -d '\000' <"$work/cd.in"
    LC_ALL=C tr '\000' '\001' <"$work/cd.in" >"$work/cd.sub"
    LC_ALL=C tr -d '\000' <"$work/cd.in" | cmp -s - "$work/cd.sub" || {
      cat "$work/cd.sub"
      LC_ALL=C tr '\000' '\377' <"$work/cd.in"
    }
  } | LC_ALL=C awk -v s="$1" -v t="$work/text" -v w="$work/where" '
    # read_diff gives each line twice; keep the first.
    function emit(x, kind) {
      if ((path, kind, x) in seen) return
      seen[path, kind, x] = 1
      print x >> t; print s "\037" path "\037" kind >> w
    }
    function flush() {
      if (pending && !deleted && path != "") emit(path, "path")
      pending = 0
    }
    /^diff --git / {
      flush(); hdr = 1; pending = 1; deleted = 0
      h = substr($0, 12)
      if (substr(h, 1, 1) == "\"") path = substr(h, 4, (length(h) - 9) / 2)
      else path = substr(h, 3, (length(h) - 5) / 2)
      next
    }
    hdr && /^deleted file mode / { deleted = 1; next }
    /^@@ / { flush(); hdr = 0; next }
    !hdr && /^\+/ { emit(substr($0, 2), "added line") }
    END { flush() }'
}

# match_lines <file>: print the number of each line of <file> a pattern
# matches. Every line is read in the caller's locale, as the operator wrote
# the patterns (a character class, a `.` for one non-ASCII letter). A line
# that is not valid UTF-8 is read in the C locale too: grep in a UTF-8
# locale can skip it, and a forced-text diff carries such lines (sd:12876).
# A valid line is not: the C reading takes `..` for the two bytes of one
# letter and matches what the pattern does not, which would refuse clean
# text or drop a message line git keeps (review 5).
# No tool here reads a NUL: awk ends a record at one, and grep reads a
# whole file holding one as bytes, in any locale. So each line is read in
# three forms, and a hit in any counts: the NUL deleted, so a value split
# by one still joins; the NUL as \001, a valid character a `.` or a class
# matches as it would the NUL; and the NUL as \377, for a pattern that
# excludes \001 (ruling round). A line with a NUL counts as not valid.
# Returns 2 when a grep fails; its own message can quote the pattern.
match_lines() {
  LC_ALL=C tr -d '\000' <"$1" >"$work/m.del" || return 2
  LC_ALL=C tr '\000' '\001' <"$1" >"$work/m.sub" || return 2
  LC_ALL=C tr '\000' '\377' <"$1" >"$work/m.ff" || return 2
  : >"$work/m.locale"
  : >"$work/m.bytes"
  for ml_form in "$work/m.del" "$work/m.sub" "$work/m.ff"; do
    ml=0
    grep -a -n -E -f "$work/patterns" "$ml_form" >>"$work/m.locale" 2>/dev/null || ml=$?
    [ "$ml" -le 1 ] || return 2
    ml=0
    LC_ALL=C grep -a -n -E -f "$work/patterns" "$ml_form" >>"$work/m.bytes" 2>/dev/null || ml=$?
    [ "$ml" -le 1 ] || return 2
    # The forms differ only where the text holds a NUL.
    ! cmp -s "$work/m.del" "$work/m.sub" || break
  done
  LC_ALL=C awk '
    BEGIN {
      t = "[\200-\277]"
      u = "([\001-\177]|[\302-\337]" t "|\340[\240-\277]" t \
        "|[\341-\354\356\357]" t t "|\355[\200-\237]" t \
        "|\360[\220-\277]" t t "|[\361-\363]" t t t "|\364[\200-\217]" t t ")"
      re = "^" u "*$"
    }
    $0 !~ re { print NR }' "$work/m.ff" >"$work/m.invalid"
  LC_ALL=C cut -d: -f1 "$work/m.bytes" |
    LC_ALL=C awk 'NR == FNR { bad[$1] = 1; next } $1 in bad' "$work/m.invalid" - |
    LC_ALL=C cat - "$work/m.locale" | LC_ALL=C cut -d: -f1 | LC_ALL=C sort -n -u
}

# message_text <file>: the lines of <file> git may record (sd:12871, review
# rounds 1 to 7). The hook cannot ask git for its cleanup: a --cleanup flag
# beats commit.cleanup and no hook sees it. So it reads what git itself
# wrote, and takes every line it cannot prove dropped as kept:
#   not edited (git exports GIT_EDITOR=: to the hook): every line is read;
#     `git commit -m` keeps a `#` line, a Markdown heading.
#   edited, and git's template says lines starting with its comment string
#     "will be ignored": those lines are skipped. The template names the
#     string, so core.commentChar=auto needs no guess. No such template
#     line (another cleanup, another language, a deleted line): all read.
#     git appends its template below the text, so only the last such line
#     counts; one in an amended or -F message decides nothing. A git cut
#     line below it is `commit -v`, or scissors under a typed template
#     line, and scissors keeps comment lines. They are skipped only in
#     the -v shape: nothing but comment lines between the two, and no
#     comment line right after the cut block (rounds 6 and 7).
#   edited, from git's own cut line on: every line is skipped, as
#     `commit -v` or scissors cleanup cuts there. git's line is its comment
#     string, then the cut text, then its two fixed explanation lines; a
#     cut line with another prefix, or with no explanation below, cuts
#     nothing, nor does one above git's template line: without -v git
#     keeps what follows it. No line is skipped for looking like diff
#     text (round 5).
message_text() {
  if [ "${GIT_EDITOR-}" = ":" ]; then
    cat "$1"
    return
  fi
  LC_ALL=C awk -v st="${2:-/dev/null}" -v sn="${3:-/dev/null}" '
    { line[NR] = $0 }
    END {
      # git appends its template below the text, so the last line that
      # says what happens to comment lines is from git; an earlier one is
      # text (an amended or -F message) and decides nothing (round 6).
      drop = "\047 will be ignored, and an empty message aborts"
      keep = "\047 will be kept; you may remove them"
      # cs: the comment string git names in either template line; cc: the
      # same, set only when git drops comment lines.
      cs = ""; cc = ""; m = 0
      for (i = 1; i <= NR; i++) {
        p = index(line[i], drop); k = index(line[i], keep)
        if (!p && !k) continue
        m = i; cs = ""; cc = ""
        head = substr(line[i], 1, (p ? p : k) - 1)
        q = 0
        for (j = 1; j <= length(head); j++) if (substr(head, j, 1) == "\047") q = j
        c = substr(head, q + 1)
        if (q && c != "" && index(line[i], c) == 1) cs = c
        if (p) cc = cs
      }
      cut = " ------------------------ >8 ------------------------"
      end = NR + 1
      for (i = 1; i + 2 <= NR; i++) {
        n = length(line[i]) - length(cut)
        if (n <= 0 || substr(line[i], n + 1) != cut) continue
        # git writes its cut line with its comment string; with none
        # known, no line is from git (lead ruling past round 4).
        c = substr(line[i], 1, n)
        if (cs == "" || c != cs) continue
        if (line[i + 1] != c " Do not modify or remove the line above." ||
            line[i + 2] != c " Everything below it will be ignored.") continue
        # git cuts at its first block, but one above its template line
        # is text: without -v git keeps what follows it.
        if (end > NR && i > m) end = i
      }
      # A cut block below the template line: commit -v, or scissors with
      # that line typed above it, and scissors keeps comment lines. Under
      # -v the block ends the comments git wrote, with the diff after it;
      # under scissors it starts them. Any other shape: read them (round 7).
      if (cc != "" && end <= NR) {
        for (i = m + 1; i < end; i++) if (index(line[i], cc) != 1) cc = ""
        if (end + 3 <= NR && index(line[end + 3], cc) == 1) cc = ""
      }
      # Each skipped line goes to st, its line number to sn.
      for (i = 1; i <= NR; i++) {
        # The three lines of the cut block are fixed text from git and
        # are never removed: without them git records what follows.
        if (i >= end && i <= end + 2) continue
        if (i > end || (cc != "" && index(line[i], cc) == 1)) {
          print line[i] > st; print i > sn
          continue
        }
        print line[i]
      }
    }' "$1"
}

# diff_git <args>: git with the diff output collect_diff parses whatever the
# config says: diff.noprefix, diff.mnemonicPrefix and diff.srcPrefix change
# the header it reads the path from, and diff.relative (DIFF_OPTS
# --no-relative) drops files outside the cwd (review round 1, sd:12871).
diff_git() {
  git -c diff.noprefix=false -c diff.mnemonicPrefix=false \
    -c core.quotepath=off "$@"
}

# --text: a .gitattributes -diff or binary would hide the added lines.
DIFF_OPTS="--no-color --no-ext-diff --text --no-renames --no-relative --src-prefix=a/ --dst-prefix=b/"

# read_diff <verb> <args>: the diff twice, through each file's textconv
# driver and raw: a driver can print nothing for a line, or decode one the
# raw blob hides (sd:12876, review 5). collect_diff drops the repeats.
read_diff() {
  rd_verb="$1"
  shift
  # shellcheck disable=SC2086 # fixed options, no spaces
  diff_git "$rd_verb" --textconv $DIFF_OPTS "$@" &&
    diff_git "$rd_verb" --no-textconv $DIFF_OPTS "$@"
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
  : >"$work/skip.text"
  : >"$work/skip.nr"
  message_text "$1" "$work/skip.text" "$work/skip.nr" >"$work/message" ||
    die "could not read $1"
  LC_ALL=C tr -d '\000' <"$work/message" |
    LC_ALL=C awk -v t="$work/text" -v w="$work/where" '
      { print >> t; print "(new commit)\037\037message" >> w }'
  read_diff diff --cached -p >"$work/diff" ||
    die "git diff --cached failed"
  collect_diff "(new commit)" <"$work/diff"
  # A merge stages each side's lines, checked at their own commit or
  # published already. A line new against every parent, typed while
  # resolving a conflict, is new in this commit (review round 1).
  merge="$(git rev-parse --git-path MERGE_HEAD)" || die "git rev-parse failed"
  if [ -f "$merge" ]; then
    while read -r parent _; do
      [ -n "$parent" ] || continue
      read_diff diff --cached -p "$parent" -- >"$work/diff" ||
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
  report_hits commit || return 1
  # Every marker message_text trusts is text the editor can type, so a
  # skipped line may be one git keeps. One that matches a pattern is
  # removed from the file, and said so: git cleans the file after this
  # hook and can only drop more. No other line is touched, so a forged
  # marker costs no text git keeps (review at 2d7964f3, last round).
  # match_lines reads them as bytes too: an invalid byte must not hide one.
  match_lines "$work/skip.text" >"$work/skip.hits" ||
    die "grep could not apply $PATTERNS; fix the file"
  [ -s "$work/skip.hits" ] || return 0
  LC_ALL=C awk 'NR == FNR { hit[$1] = 1; next } FNR in hit' \
    "$work/skip.hits" "$work/skip.nr" >"$work/skip.drop"
  # A rename beside the file: a crash leaves the typed message whole.
  LC_ALL=C awk 'NR == FNR { drop[$1] = 1; next } !(FNR in drop)' \
    "$work/skip.drop" "$1" >"$1.leak-guard" && mv -f "$1.leak-guard" "$1" || {
    rm -f "$1.leak-guard"
    die "could not write $1"
  }
  printf '%s: removed %s message line(s) that match a pattern, from the part git\047s template marks as dropped.\n' \
    "$ME" "$(wc -l <"$work/skip.drop" | tr -d ' ')" >&2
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
  # A relative core.hooksPath resolves in each worktree's own root, so a
  # hook file there misses linked worktrees, and an absolute path breaks
  # once the clone moves. git's config hooks run in every worktree from
  # the shared config, wherever the clone sits (sd:12871).
  relative=0
  dir=""
  if hooks_path_is_relative "$repo"; then
    relative=1
  else
    dir="$(hooks_dir "$repo")"
    case "$dir" in /*) ;; *) dir="$(cd "$repo" && pwd)/$dir" ;; esac
  fi
  # Each hook on its own: another tool's commit-msg hook must not leave the
  # push unguarded, nor its pre-push hook the commit (review round 1).
  status=0
  [ -z "$dir" ] || mkdir -p "$dir"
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
    # Each mechanism replaces the other: retire the old one only once
    # the new one is in, so a crash between leaves both, not neither.
    if [ "$relative" -eq 1 ]; then
      if config_hook "$repo" "$name" "$guard" "$verb"; then
        retire_hook_files "$repo" "$name" || status=2
      else
        status=2
      fi
      continue
    fi
    # Another tool's commit-msg hook (the pack's `make hooks` links its
    # own and refuses any other file there) stays as it is: the guard
    # runs beside it as git's config hook (sd:12935). A file it wrote
    # earlier there is the guard's own and gets replaced below.
    if [ "$name" = commit-msg ] && { [ -L "$hook" ] ||
      { [ -e "$hook" ] && ! grep -qF "$MARKER" "$hook"; }; }; then
      config_hook "$repo" "$name" "$guard" "$verb" || status=2
      continue
    fi
    # A link there is another tool's, whatever it points at, a file the
    # guard wrote for another clone or nothing: writing would go
    # through it (review round 2).
    # Only a file in hook_text's shape is replaced, which heals one that
    # names an older guard path or verb; one someone added lines to keeps
    # the marker, and overwriting it loses their lines (sd:12929).
    if [ -e "$hook" ] && [ ! -L "$hook" ] && ! guard_wrote "$hook" &&
      grep -qF "$MARKER" "$hook"; then
      printf '%s: %s was edited; left as it is. Restore or remove it, then install again.\n' \
        "$ME" "$hook" >&2
      status=2
      continue
    fi
    if [ -L "$hook" ] || { [ -e "$hook" ] && ! grep -qF "$MARKER" "$hook"; }; then
      printf '%s: %s exists and was not written by %s; add `%s %s "$@"` to it by hand\n' \
        "$ME" "$hook" "$ME" "$guard" "$verb" >&2
      status=2
      continue
    fi
    # Write beside it, then rename: a crash mid-write leaves no
    # truncated hook, which install would keep as edited (sd:12929).
    hook_text "$guard" "$verb" >"$hook.leak-guard.$$"
    chmod +x "$hook.leak-guard.$$"
    mv -f "$hook.leak-guard.$$" "$hook"
    printf '%s: installed %s\n' "$ME" "$hook"
    drop_config_hook "$repo" "$name" || status=2
  done
  [ -f "$PATTERNS" ] || printf '%s: warning: no pattern file at %s yet.\n' "$ME" "$PATTERNS" >&2
  return "$status"
}

# hooks_path_is_relative <repo>: whether core.hooksPath is set and
# relative, which git resolves in each worktree's own root.
hooks_path_is_relative() {
  hp="$(git -C "$1" config --get core.hooksPath)" || return 1
  case "$hp" in "" | /* | "~"*) return 1 ;; esac
}

# config_hook <repo> <event> <guard> <verb>: register the guard as git's
# config hook leak-guard-<event>, then check git lists it; a git that
# runs no config hooks gets the keys removed and a failure.
config_hook() {
  key="hook.$ME-$2"
  if ! owns_config_hook "$1" "$2"; then
    printf '%s: config hook %s in %s was edited; left as it is. Remove that section or restore it, then install again.\n' \
      "$ME" "$key" "$1" >&2
    return 1
  fi
  git -C "$1" config --local "$key.event" "$2" &&
    git -C "$1" config --local "$key.command" "sh '$3' $4" ||
    die "could not set $key in $1"
  if git -C "$1" hook list "$2" 2>/dev/null | grep -qxF "$ME-$2"; then
    printf '%s: installed %s as a config hook in %s\n' "$ME" "$2" "$1"
    return 0
  fi
  git -C "$1" config --local --remove-section "$key" 2>/dev/null || :
  printf '%s: this git runs no config hooks; %s not installed. Update git, then install again.\n' \
    "$ME" "$2" >&2
  return 1
}

# guard_wrote <file>: whether <file> is exactly what hook_text writes,
# for a guard in any checkout (.../local-leak-guard/leak-guard.sh). The marker alone does not say so: a file someone
# added lines to keeps it, and deleting that file loses their lines.
guard_wrote() {
  # install writes a file, never a link: a link is not the guard's.
  [ ! -L "$1" ] || return 1
  LC_ALL=C awk -v m="$MARKER" '
    NR == 1 && $0 != "#!/bin/sh" { bad = 1 }
    NR == 2 && $0 != m { bad = 1 }
    NR == 3 && $0 !~ /^exec sh \047[^\047]*\/local-leak-guard\/leak-guard\.sh\047 (hook|commit-hook) "\$@"$/ { bad = 1 }
    END { exit (bad || NR != 3) }' "$1"
}

# owns_config_hook <repo> <hook>: whether the section hook.leak-guard-<hook>
# is absent or holds only what config_hook writes, for any guard path.
owns_config_hook() {
  git -C "$1" config --local --get-regexp "^hook[.]$ME-$2[.]" 2>/dev/null |
    LC_ALL=C awk -v k="hook.$ME-$2." -v n="$2" '
      { val = substr($0, length($1) + 2) }
      $1 == k "event" && val == n { next }
      $1 == k "command" && val ~ /^sh \047[^\047]*\/local-leak-guard\/leak-guard\.sh\047 (hook|commit-hook)$/ { next }
      { bad = 1 }
      END { exit bad }'
}

# drop_config_hook <repo> <hook>: remove the guard's config hook; an
# edited one stays, with a message and status 1.
drop_config_hook() {
  git -C "$1" config --local --get-regexp "^hook[.]$ME-$2[.]" >/dev/null 2>&1 || return 0
  if ! owns_config_hook "$1" "$2"; then
    printf '%s: config hook hook.%s-%s in %s was edited; left as it is. Remove that section by hand.\n' \
      "$ME" "$ME" "$2" "$1" >&2
    return 1
  fi
  git -C "$1" config --local --remove-section "hook.$ME-$2" ||
    die "could not remove hook.$ME-$2 in $1"
  printf '%s: removed config hook %s\n' "$ME" "$2"
}

# retire_hook_files <repo> <hook>: delete the guard's <hook> file from
# the relative core.hooksPath folder of every worktree: the config hook
# replaces it. Another tool's file stays; so does one the guard wrote
# and someone edited, with a message and status 1.
retire_hook_files() {
  hp="$(git -C "$1" config --get core.hooksPath)" || return 0
  # The loop runs in a subshell: it prints one line per file it kept.
  kept="$(git -C "$1" worktree list --porcelain | sed -n 's/^worktree //p' |
    while IFS= read -r wt; do
      f="$wt/$hp/$2"
      [ -f "$f" ] && [ ! -L "$f" ] && grep -qF "$MARKER" "$f" || continue
      if guard_wrote "$f"; then
        rm -f "$f"
        printf '%s: removed %s; the config hook replaces it\n' "$ME" "$f" >&2
      else
        printf '%s: %s was edited; left as it is. It runs beside the config hook: remove its guard line by hand.\n' \
          "$ME" "$f" >&2
        echo kept
      fi
    done)"
  [ -z "$kept" ]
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
    drop_config_hook "$repo" "$name" || status=2
    hook="$dir/$name"
    if [ ! -e "$hook" ] && [ ! -L "$hook" ]; then
      printf '%s: no %s hook in %s\n' "$ME" "$name" "$dir"
    elif guard_wrote "$hook"; then
      rm -f "$hook"
      printf '%s: removed %s\n' "$ME" "$hook"
    elif [ ! -L "$hook" ] && grep -qF "$MARKER" "$hook" 2>/dev/null; then
      printf '%s: %s was edited; left in place. Remove its guard line by hand.\n' "$ME" "$hook" >&2
      status=2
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
