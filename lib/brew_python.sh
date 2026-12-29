# shellcheck shell=sh
# Keeps the Homebrew python kegs that processes still run from (sd:14143).
# Source it after lib/bounded.sh; it defines functions and runs nothing else.
#
#   . "$DIR/../lib/brew_python.sh"
#   if st_keep_running_python; then brew cleanup; else ...skip the cleanup; fi
#
# `brew upgrade` of python@X.Y removes the keg of the version before. A
# process that runs from it lives on, and its next lazy import of a stdlib
# module fails. machine-setup's sweep, local-maintenance and local-brew-doctor
# clean up behind this one guard, so none removes what another kept.

# st_old_python_users: one `<pgid> <formula> <version>` line for each process
# group that runs from a python keg its formula's opt link no longer names;
# a keg already deleted counts too. Fails when lsof gives no answer: unknown
# is not "none". Read from each process's mapped files, so a python started
# through a link or a virtual environment is seen.
# ponytail: this user's processes only, as lsof reads no other without root.
st_old_python_users() {
    op_out=$(st_step 60 lsof -nP -d txt -Fpgn) || return 1
    [ -n "$op_out" ] || return 1
    printf '%s\n' "$op_out" | awk '
      /^p/ { g = "" }
      /^g/ { g = substr($0, 2) }
      /^n\/.*\/Cellar\/python@[0-9.]+\/[^\/]+\// {
        i = index($0, "/Cellar/python@"); split(substr($0, i + 8), k, "/")
        print g "\t" k[1] "\t" k[2] "\t" substr($0, 2, i - 2) }' | sort -u |
      while IFS="$(printf '\t')" read -r op_g op_f op_v op_prefix; do
        op_now=$(readlink "$op_prefix/opt/$op_f") || op_now=
        [ "${op_now##*/}" = "$op_v" ] || printf '%s %s %s\n' "$op_g" "$op_f" "$op_v"
      done
}

# st_keep_running_python: adds each python formula with such a process to
# HOMEBREW_NO_CLEANUP_FORMULAE, which every later brew cleanup of this run
# honours, and names it. Fails when it cannot tell; the caller then runs no
# cleanup. A later run with no user left removes the old keg.
# It also turns off the autoremove inside `brew cleanup`: a python that only a
# uv tool runs on is an unused dependency to brew, and cswap lost its (sd:16326).
st_keep_running_python() {
    export HOMEBREW_NO_AUTOREMOVE=1
    if ! kp_users=$(st_old_python_users); then
        echo "  SKIP    brew cleanup: lsof did not say which python kegs run"
        return 1
    fi
    for kp_f in $(printf '%s\n' "$kp_users" | awk 'NF { print $2 }' | sort -u); do
        echo "  KEEP    $kp_f: processes still run from its old keg"
        case ",${HOMEBREW_NO_CLEANUP_FORMULAE:-}," in
            *",$kp_f,"*) ;;
            *) HOMEBREW_NO_CLEANUP_FORMULAE="${HOMEBREW_NO_CLEANUP_FORMULAE:+$HOMEBREW_NO_CLEANUP_FORMULAE,}$kp_f"
               export HOMEBREW_NO_CLEANUP_FORMULAE ;;
        esac
    done
}
