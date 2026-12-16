# shellcheck shell=sh
# GitHub over https for a run whose ssh agent holds no key, as after a
# reboot. Source it; it defines functions and runs nothing else.

# st_github_https: point the GitHub ssh remotes at https through git's
# environment config, so a public repo fetches with no key and a private one
# uses git's credential helper, or `gh` when it is on PATH (sd:7676). No
# remote URL changes. Exported, so every later git call in this shell uses
# it; set once. Call it in a subshell to end it with one command.
# REPO_SYNC_GITHUB_HTTPS stands in for https://github.com/ in tests.
st_github_https() {
  [ "${REPO_SYNC_HTTPS:-}" != 1 ] || return 0
  h_base=${REPO_SYNC_GITHUB_HTTPS:-https://github.com/}
  h_n=${GIT_CONFIG_COUNT:-0}
  set -- "url.$h_base.insteadOf=git@github.com:" "url.$h_base.insteadOf=ssh://git@github.com/"
  if command -v gh > /dev/null 2>&1; then
    set -- "$@" "credential.https://github.com.helper=!gh auth git-credential"
  fi
  for h_kv in "$@"; do
    export "GIT_CONFIG_KEY_$h_n=${h_kv%%=*}" "GIT_CONFIG_VALUE_$h_n=${h_kv#*=}"
    h_n=$((h_n + 1))
  done
  export GIT_CONFIG_COUNT="$h_n" GIT_TERMINAL_PROMPT=0 REPO_SYNC_HTTPS=1
}
