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
# Some suites read every tool folder by a pattern, not by its name, so
# the word search above never finds them (sd:11314 class pass); a path
# their pattern matches runs them:
#   any tool folder: lib (lib/tests greps every script; cron_scripts)
#   <folder>/*.example: local-config-check (test_list_over_the_real_tree)
#   <folder>/*.plist.template, or any change in a folder that tracks
#     one: local-machine-setup (test_launchagent_launchers reads the
#     script a template launches from @DIR@, its own folder)
#   a change that adds or drops a JEV_ word: local-machine-setup
#     (test_shell_env_example: each switch still read by a tool)
# A new suite that scans the tree by pattern adds its line here.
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
  # Two sets, never one: gs_folders is what runs, gs_done the changed
  # folders already expanded. A folder in scope for another reason (a
  # caller, a scanner, the JEV_ rule) that also changed is still expanded.
  gs_folders=" "
  gs_done=" "
  for gs_path in $gs_changed $gs_untracked; do
    case "$gs_path" in
      docs/*|.claude/*|.vale/*|LICENSE|.vale.ini) continue ;;
      */*) ;;
      *.md) continue ;;
      *) echo '*'; exit 0 ;;
    esac
    gs_top=${gs_path%%/*}
    case "$gs_top" in lib|tests|.*|*[!A-Za-z0-9._-]*) echo '*'; exit 0 ;; esac
    gs_wide=lib
    case "$gs_path" in
      */*/*) ;;
      *.example) gs_wide="$gs_wide local-config-check" ;;
      *.plist.template) gs_wide="$gs_wide local-machine-setup" ;;
    esac
    for gs_user in $(printf '%s\n' "$gs_wide" | tr ' ' '\n'); do
      case "$gs_folders" in *" $gs_user "*) ;; *) gs_folders="$gs_folders$gs_user " ;; esac
    done
    case "$gs_done" in *" $gs_top "*) continue ;; esac
    gs_done="$gs_done$gs_top "
    gs_rc=0
    gs_diff=$(git -C "$gs_root" diff "$gs_base" -- "$gs_top") || gs_rc=$?
    [ "$gs_rc" -eq 0 ] || { echo '*'; exit 0; }
    # local-machine-setup reads a JEV_ word, and the script a template
    # in this folder launches: either one runs it.
    gs_rc=0
    gs_setup=$(git -C "$gs_root" ls-files -- "$gs_top/*.plist.template") || gs_rc=$?
    [ "$gs_rc" -eq 0 ] || { echo '*'; exit 0; }
    case "$gs_diff" in *JEV_*) gs_setup=1 ;; esac
    if [ -n "$gs_setup" ]; then
      case "$gs_folders" in *" local-machine-setup "*) ;; *) gs_folders="${gs_folders}local-machine-setup " ;; esac
    fi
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
