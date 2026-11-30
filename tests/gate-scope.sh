# shellcheck shell=sh
# The gate's scope (sd:11314): which suites a change needs. Sourced by
# tests/check.sh and tests/ci-native.sh; POSIX sh, so both can.
#
# gate_scope ROOT prints `*` for a full run, else the tool folders whose
# suites run, space-separated, maybe none. The change is every path that
# differs from the merge base with CHECK_BASE (default origin/main), the
# working tree's edits and untracked files too. A path maps to:
#   docs/, .claude/, .vale/, and a root *.md, LICENSE or .vale.ini: no suite;
#     the preflight and the always-run suites read them
#   any other root file, lib/ or tests/: the full run
#   a tool folder: its suites, and the suites of every folder whose
#     tracked files name it as a word: its callers and fixtures
# A path it cannot read as one of these (a quoted name, a deleted folder
# no file names), or a base it cannot find, is the full run: a wrong
# narrowing is a missed failure, a wrong widening is only time. The
# nightly full run (doctor gate) catches what a narrowing still misses.
gate_scope() (
  # A subshell: the IFS and noglob below stay in it.
  set -f
  IFS='
'
  gs_root=$1
  gs_base=$(git -C "$gs_root" merge-base HEAD "${CHECK_BASE:-origin/main}" 2>/dev/null) || { echo '*'; exit 0; }
  gs_changed=$(git -C "$gs_root" diff --no-renames --name-only "$gs_base" --) || { echo '*'; exit 0; }
  gs_untracked=$(git -C "$gs_root" ls-files --others --exclude-standard) || { echo '*'; exit 0; }
  gs_folders=" "
  for gs_path in $gs_changed $gs_untracked; do
    case "$gs_path" in
      docs/*|.claude/*|.vale/*|LICENSE|.vale.ini) continue ;;
      */*) ;;
      *.md) continue ;;
      *) echo '*'; exit 0 ;;
    esac
    gs_top=${gs_path%%/*}
    case "$gs_top" in lib|tests|.*|*[!A-Za-z0-9._-]*) echo '*'; exit 0 ;; esac
    case "$gs_folders" in *" $gs_top "*) continue ;; esac
    # git grep exits 1 on no match; anything else is an error, not "none".
    gs_rc=0
    gs_hits=$(git -C "$gs_root" grep -lwF -e "$gs_top" -- ':!docs') || gs_rc=$?
    [ "$gs_rc" -le 1 ] || { echo '*'; exit 0; }
    gs_users=$(printf '%s\n' "$gs_hits" | sed 's,/.*,,' | sort -u)
    if [ ! -d "$gs_root/$gs_top" ] && [ -z "$gs_users" ]; then echo '*'; exit 0; fi
    for gs_user in "$gs_top" $gs_users; do
      case "$gs_user" in lib|tests|.*) continue ;; esac
      [ "$gs_user" = "$gs_top" ] || [ -d "$gs_root/$gs_user" ] || continue
      case "$gs_folders" in *" $gs_user "*) ;; *) gs_folders="$gs_folders$gs_user " ;; esac
    done
  done
  gs_folders=${gs_folders# }
  echo "${gs_folders% }"
)

# suite_in_scope WORD... is true when a suite whose command is WORD...
# runs under SUITE_FOLDERS: unset or `*`, every suite; else a suite runs
# when a word names one of those folders (`<folder>/...`), or when no word
# names a tool folder at all (a root suite under tests/: always run).
suite_in_scope() {
  case "${SUITE_FOLDERS-*}" in '*') return 0 ;; esac
  sis_named=""
  for sis_word in "$@"; do
    case "$sis_word" in */*) ;; *) continue ;; esac
    sis_top=${sis_word%%/*}
    case "$sis_top" in tests|''|*[!A-Za-z0-9._-]*) continue ;; esac
    sis_named=1
    case " $SUITE_FOLDERS " in *" $sis_top "*) return 0 ;; esac
  done
  [ -z "$sis_named" ]
}
