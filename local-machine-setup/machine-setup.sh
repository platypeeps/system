#!/bin/sh
# Provision and maintain machines from a named profile.
# Usage: machine-setup.sh <verb> [args] [--apply]; `help` lists the verbs (VERBS).
set -e

# Byte order for every sort and comm below. glibc's en_US.UTF-8 collation
# skips punctuation, so `~/x` and `/x` sort apart from macOS's order, and a
# capture then rewrites a committed manifest it did not change.
LC_COLLATE=C
export LC_COLLATE

SELF="$0"
while [ -L "$SELF" ]; do
  link=$(readlink "$SELF")
  case "$link" in
    /*) SELF="$link" ;;
    *)  SELF="$(dirname "$SELF")/$link" ;;
  esac
done
DIR="$(cd "$(dirname "$SELF")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"

# The profiles, dotfiles, .env templates and LaunchAgent plists are this
# machine's owner's data, not the tool's, so they live outside the checkout:
# one folder per tool under $SYSTEM_TOOLS_CONFIG (see lib/config.sh), each
# directory overridable on its own. examples/ shows every shape; copy it there
# to start. The folder may be a git checkout of its own, and capture treats it
# as one when it is.
SYSTEM_TOOLS_CONFIG="${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}"
CONFIG_DIR="$SYSTEM_TOOLS_CONFIG/machine-setup"
PROFILE_DIR="${MACHINE_SETUP_PROFILE_DIR:-$CONFIG_DIR/profiles}"
DOTFILE_DIR="${MACHINE_SETUP_DOTFILE_DIR:-$CONFIG_DIR/dotfiles}"
ENV_DIR="${MACHINE_SETUP_ENV_DIR:-$CONFIG_DIR/envs}"
AGENT_DIR="${MACHINE_SETUP_AGENT_DIR:-$CONFIG_DIR/launchagents}"

# shellcheck source=../lib/config.sh
. "$ROOT/lib/config.sh"

# Per-owner values the script needs and the repository cannot hold: the
# vault path, the ssh key names, extra LaunchAgent globs. Every one has a
# default that checks nothing, so a missing file is fine. An exported value
# wins over the file, an empty one too (sd:3964).
# See machine-setup.env.example for the names.
st_source_env machine-setup machine-setup.env

# launchd labels this repository's tools install: <prefix>.<name>, and
# <prefix>.cron.<job> for local-cron-jobs.
LABEL_PREFIX="$(st_label_prefix)"

# fd 4 is this run's stderr, the job log under cron: bound_step names each step
# there, also when its caller sends the call's own stderr elsewhere.
exec 4>&2
# A run started from a terminal has someone to answer a sudo prompt and to
# stop a hang, and a bounded step runs in a process group of its own, where
# that prompt would stop on SIGTTIN. So bound_step bounds an unattended run,
# such as cron's, whose stdin is not a terminal.
if [ -t 0 ]; then ATTENDED=1; else ATTENDED=0; fi

# The Directory Service node that holds local user records (dscl paths, not
# file paths: the record is there whatever the home directory is).
DS_USERS=/Users

STATE_DIR="${MACHINE_SETUP_STATE:-$HOME/.config/machine-setup}"
STATE_FILE="$STATE_DIR/profile"

# The .release kind's tools: their bins go here, and the tag each entry has
# installed goes in RELEASE_STATE/<name>.tag (sd:4853), with the repo and
# asset it came from (sd:4916). The base URL's
# override exists for the tests, which stub curl on PATH.
RELEASE_BIN="${MACHINE_SETUP_RELEASE_BIN:-$HOME/.local/bin}"
RELEASE_STATE="$STATE_DIR/release"
RELEASE_BASE="${MACHINE_SETUP_RELEASE_BASE:-https://github.com}"

# The .unity kind's modules install into the unity cask's editor under
# UNITY_ROOT, from Unity's download site (sd:10302). The overrides exist
# for the tests, which stub curl, pkgutil and sudo on PATH.
UNITY_ROOT="${MACHINE_SETUP_UNITY_ROOT:-/Applications/Unity}"
UNITY_BASE="${MACHINE_SETUP_UNITY_BASE:-https://download.unity3d.com/download_unity}"
# Unity Technologies' Apple team: a module pkg's Developer ID Installer
# certificate must name it; the company in the name varies (SF, ApS).
UNITY_TEAM=9QW8UQUTAA

# `release` runs right after `brew`: later stages may run what it installs,
# such as the fnm the tooling stage asks for node.
# `sd` runs before `agents`: the dashboard opens the
# database at startup, so an agent bootstrapped first restarts against a
# file that does not exist yet. `satellite` sits beside it: a machine runs
# one of the two, and neither loads an agent the other needs.
STAGES="brew release shell appstore bin dotfiles envs prompts repos tmpdisk cron sd satellite bulkmove agents services macos tooling system obsidian iterm2"
# The verbs dispatch accepts, in help's order. Help and the no-arg usage print
# this list; three hand copies of it disagreed (sd:3548).
VERBS="setup update capture status doctor test upgrade upgrade-report decommission profiles candidates promote"

# Directories that hold credentials in the clear and are created world-readable
# by the tools that own them. Codex snapshots the whole shell environment —
# every exported API key — into ~/.codex/shell_snapshots; the agent CLIs keep
# transcripts of whatever scrolled past; gh/aws/gcloud keep long-lived tokens in
# plain files. A weekly secret-scan run on this machine found ~20 live keys
# sitting in 644 files under ~/.codex.
#
# The fix belongs on the directory, not the files: the tools recreate those
# files constantly, so `chmod 600` on the contents is undone by the next
# session, while 700 on the parent keeps the whole subtree unreachable to other
# local accounts no matter what mode the tool picks. Paths are relative to
# $HOME and skipped when absent, so the list can cover both machines.
HARDEN_DIRS=".codex .claude .gemini .aws .config/gh .config/gcloud .ssh .prism .gito .copilot"

# Spotlight's privacy list (System Settings > Spotlight > Search Privacy) is
# the `Exclusions` array in the data volume's VolumeConfiguration.plist. Apple
# ships no CLI for it. The file is root-owned, and root alone still cannot
# open it: the calling terminal also needs Full Disk Access. The override
# exists for the tests; nothing else should set it.
SPOTLIGHT_PLIST="${MACHINE_SETUP_SPOTLIGHT_PLIST:-/System/Volumes/Data/.Spotlight-V100/VolumeConfiguration.plist}"
# The sudoers drop-in that lets a run with no ticket read that file (sd:3232).
# The override exists for the tests, like the one above.
SPOTLIGHT_SUDOERS="${MACHINE_SETUP_SPOTLIGHT_SUDOERS:-/etc/sudoers.d/machine-setup-spotlight-read}"
# The sudo grace-period drop-in; the override exists for the tests too.
TIMEOUT_SUDOERS="${MACHINE_SETUP_TIMEOUT_SUDOERS:-/etc/sudoers.d/timestamp-timeout}"
# The SMB client's defaults; the override exists for the tests too.
NSMB_CONF="${MACHINE_SETUP_NSMB_CONF:-/etc/nsmb.conf}"
# Unattended sudo, on every machine (sd:6312): the operator installs the
# repair drop-in from machine-setup-repairs.sudoers.example and makes the
# login-Keychain item SUDO_KEYCHAIN, which sudo-askpass.sh reads; this script
# writes neither. The overrides exist for the tests too.
REPAIRS_SUDOERS="${MACHINE_SETUP_REPAIRS_SUDOERS:-/etc/sudoers.d/machine-setup-repairs}"
SUDO_KEYCHAIN=machine-setup-sudo
SECURITY="${MACHINE_SETUP_SECURITY:-security}"
# sd-serve's own python (sd:6492): uv installs it once at this fixed path,
# outside Homebrew, and the sd-serve plist's PATH starts with its bin. A brew
# upgrade then moves no binary the firewall allows, and brew python moves
# freely. The uv override exists for the tests, so none downloads a python.
SERVE_PYTHON_VERSION=3.15
SERVE_PYTHON_DIR="$HOME/.local/share/sd-serve/python"
UV="${MACHINE_SETUP_UV:-uv}"
# The PlistBuddy override exists for the tests too: CI runs on Linux, which
# has no PlistBuddy, and the tests put a stand-in there.
PLISTBUDDY="${MACHINE_SETUP_PLISTBUDDY:-/usr/libexec/PlistBuddy}"
# The applications folder the apps scan and the iterm2 stage look in. The
# override exists for the tests, so a capture there never lists this Mac's apps.
APPLICATIONS_DIR="${MACHINE_SETUP_APPLICATIONS_DIR:-/Applications}"
LAUNCHDAEMONS_DIR="${MACHINE_SETUP_LAUNCHDAEMONS_DIR:-/Library/LaunchDaemons}"

# Every mutation is opt-in. Without --apply the script only prints its plan,
# so `setup` on an unfamiliar machine is safe to run first and read.
APPLY=0
FAIL_ON_DRIFT=0
# Additive capture. Writes a manifest entry that appeared; refuses to write
# one away. The asymmetry is the point -- see write_manifest.
ADDITIVE=0
ADDITIVE_HELD=0
# capture only: write even though the checkout is behind its upstream.
STALE_OK=0
# dotfiles/agents: overwrite a file this machine edited, not only a stale one.
# envs never reads it: a live .env holds credentials the template omits.
FORCE=0

# Dotfiles safe to copy into the repo. ~/.bash_profile is deliberately absent:
# it holds ~40 live API keys, and capturing it would commit them.
# A command under .local/bin/ is a per-profile extra, not an entry here:
# dotfile_list adds each one the profile's or common's folder carries
# (sd:11269); examples/dotfiles/work/.local/bin/sdm-login is one.
DOTFILES=".zshrc .zshenv .zprofile .bash_aliases .gitconfig .gitignore_global .ssh/config .config/gh/config.yml .prism/.env .gito/.env .aws/config .vale.ini"
# Dotfiles installed 0600 rather than with cp's default mode. Not because
# they hold secrets — capture refuses those — but because they sit where a
# secret would go, and a world-readable ~/.gito/.env is how the last one
# started.
DOTFILES_PRIVATE=".prism/.env .gito/.env .ssh/config .zshenv .aws/config"
DOTFILES_DENY=".bash_profile"

# Per-folder .env files this repo's tools read. Unlike DOTFILES these are not
# $HOME-relative: each tool reads $SYSTEM_TOOLS_CONFIG/<tool>/.env (see
# live_env), the template lives in envs/<profile>/<folder>.env, and the stage
# installs it. Only non-secret defaults go in — a template holding a
# credential would be committed, which is the leak the .env rule exists to
# stop. Secrets stay in ~/.config/shell/env.sh or a gitignored conf.
# A folder here whose committed .env.example holds no placeholder needs no
# per-machine template at all: env_src falls back to that example, so the
# refresh every machine already answers installs it (sd:8607).
ENVS="local-notify local-statusline local-fseventsd local-telemetry"

# Folders whose .env is expected to hold placeholder values — see the
# placeholder check in doctor for the rule about what belongs here. Set in
# machine-setup.env; none by default.
PLACEHOLDER_EXPECTED="${MACHINE_SETUP_PLACEHOLDER_EXPECTED:-}"

# Dotfiles are profile-scoped: dotfiles/<profile>/ wins, dotfiles/common/ is
# the fallback for the files that are genuinely the same on every machine.
# The directory used to be flat, which made capture a cross-machine hazard —
# capturing this machine's 158-line .zshrc would have overwritten the other
# machine's 31-line one in the repo, with nothing in the output saying so.
# DOTFILES, then each command common's or this profile's folder carries
# under .local/bin/, once each. A name with other than letters, digits,
# `.`, `_` or `-`, or a leading dot, is skipped: the list is split on
# whitespace.
dotfile_list() {
  printf '%s\n' $DOTFILES
  for dl_dir in "$DOTFILE_DIR/common" "$DOTFILE_DIR/$PROFILE"; do
    for dl_path in "$dl_dir"/.local/bin/*; do
      [ -f "$dl_path" ] || continue
      dl_name=${dl_path##*/}
      case "$dl_name" in .*|*[!A-Za-z0-9._-]*) continue ;; esac
      printf '.local/bin/%s\n' "$dl_name"
    done
  done | awk '!seen[$0]++'
}

dotfile_src() {
  if [ -f "$DOTFILE_DIR/$PROFILE/$1" ]; then
    echo "$DOTFILE_DIR/$PROFILE/$1"
  elif [ -f "$DOTFILE_DIR/common/$1" ]; then
    echo "$DOTFILE_DIR/common/$1"
  fi
}

# Lines a tool writes into a tracked dotfile to record this machine's own state.
# `aws login --profile X` adds `login_session = <arn>` under the profile it
# signed in: the account and user the browser picked, renewed on every login.
# The stage compares and captures the file without them and keeps them when it
# overwrites, so a login is not drift and --force does not sign every profile
# out. Prints an ERE, or nothing for a dotfile no tool writes into.
dotfile_session_re() { # dotfile
  case "$1" in
    .aws/config) echo '^[[:space:]]*login_session[[:space:]]*=' ;;
  esac
}

# The file as the stage judges it: its session lines dropped into $3, or the
# file itself when there are none to drop. Prints the path to read.
dotfile_view() { # dotfile, path, scratch
  dv_re=$(dotfile_session_re "$1")
  if [ -z "$dv_re" ] || [ ! -f "$2" ]; then
    echo "$2"
    return 0
  fi
  grep -Ev "$dv_re" "$2" > "$3" || true
  echo "$3"
}

# Write the tracked file over the machine's, carrying each session line into
# the section it sat under. A session under a profile the tracked file no
# longer names is dropped with the profile.
keep_sessions_cp() { # dotfile, src, dst
  ks_re=$(dotfile_session_re "$1")
  # Called through run, where set -e is off: a failed awk must not move a
  # half-written merge over the dotfile.
  awk -v re="$ks_re" '
    function header(line) { sub(/^[[:space:]]+/, "", line); sub(/[[:space:]]+$/, "", line); return line }
    # FILENAME and not NR == FNR: an empty destination has no records, so
    # every line of the source satisfies NR == FNR and is dropped (sd:1361).
    FILENAME == ARGV[1] {
      if ($0 ~ /^[[:space:]]*\[/) { section = header($0); next }
      if ($0 ~ re) keep[section] = keep[section] $0 "\n"
      next
    }
    { print }
    /^[[:space:]]*\[/ { h = header($0); if (h in keep) printf "%s", keep[h] }
  ' "$3" "$2" > "$3.merge.$$" || { rm -f "$3.merge.$$"; return 1; }
  mv "$3.merge.$$" "$3"
}

# The mode copy_dotfile sets, or nothing when the file keeps cp's.
dotfile_mode() { # dotfile
  case " $DOTFILES_PRIVATE " in *" $1 "*) echo 600; return ;; esac
  # A command runs whatever mode its copy in the config folder kept: a copy
  # moved through a share mounted noowners loses the bit.
  case "$1" in .local/bin/*) echo 755 ;; esac
}

# Returns the first failed step, so the caller records nothing after it.
copy_dotfile() { # dotfile, src, dst
  if [ -n "$(dotfile_session_re "$1")" ] && [ -f "$3" ]; then
    run_ok keep_sessions_cp "$1" "$2" "$3" || return
  else
    run_ok cp "$2" "$3" || return
  fi
  cd_mode=$(dotfile_mode "$1")
  [ -z "$cd_mode" ] || run_ok chmod "$cd_mode" "$3"
}

# Values a committed example, or a live .env, leaves for a person to fill in.
# One pattern, read by env_src's repo fallback below and by doctor's own
# placeholder check: "what counts as unfilled" has one answer.
#
# An assignment only, never a comment (sd:8609 review): env_template_diff
# reads a commented key as absent too, and a documented optional line such as
# `#FSEVENTSD_STATE=change-me` is no value the tool acts on. Counted as one,
# it turned the fleet install off and reported it as "no template".
PLACEHOLDER_RE='=[[:space:]]*"?(change-me|changeme|CHANGE_ME|your-|xxx+|placeholder|0{8}-0{4}-0{4}-0{4}-0{12}|0{8,})'
ENV_KEY_RE='^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*'
# The keys whose value is still a placeholder, one per line, none when there
# are none. Always exits 0: a caller reads it in `$( )`, where `grep`
# returning 1 on no match would end the run.
env_placeholder_keys() { # file
  grep -oE "$ENV_KEY_RE$PLACEHOLDER_RE" "$1" 2>/dev/null |
    sed -e 's/[[:space:]]*=.*//' -e 's/^[[:space:]]*//' || :
}
# How many of them there are, 0 included.
env_placeholders() { # file
  ep_n=$(env_placeholder_keys "$1" | grep -c '^' || :)
  printf '%s\n' "${ep_n:-0}"
}

# A tool .env template: this machine's profile first, then the templates every
# machine shares, then the repo's own committed <folder>/.env.example.
#
# That last fallback is what lets a new component reach the whole fleet
# (sd:8607): local-fseventsd needed four files in one machine's config folder,
# and none of them could be written for another machine from there. A folder
# in ENVS whose example is already the right content now needs no template at
# all, and the refresh every machine answers installs it.
#
# An example holding a placeholder is NOT installed. A placeholder in a live
# .env is a value the tool acts on, not a safe default: local-notify's
# NTFY_TOPIC=change-me would post this machine's notifications to the public
# ntfy.sh topic `change-me`, and local-statusline's labels name example.test
# accounts. Both keep the "no template for <profile>" line this stage printed
# before, which asks for the per-machine template they need; only an example
# whose values are real defaults, as local-fseventsd's are, installs.
# An example of comments alone holds no default either: installed, it only
# hides the values the tool reads elsewhere (local-telemetry's falls back to
# <config>/genai-traces/.env, an opt-out included; sd:12809).
env_src() {
  if [ -f "$ENV_DIR/$PROFILE/$1.env" ]; then
    echo "$ENV_DIR/$PROFILE/$1.env"
  elif [ -f "$ENV_DIR/common/$1.env" ]; then
    echo "$ENV_DIR/common/$1.env"
  elif [ -f "$ROOT/$1/.env.example" ] &&
      grep -qE "$ENV_KEY_RE=" "$ROOT/$1/.env.example" &&
      [ "$(env_placeholders "$ROOT/$1/.env.example")" -eq 0 ]; then
    echo "$ROOT/$1/.env.example"
  fi
}

die() { echo "machine-setup.sh: $*" >&2; exit 1; }

# Call after `tmp=$(mktemp -d)`. EXIT removes the folder; a signal exits, and
# so runs EXIT. A TERM or INT trap that only removed it returned into the run,
# which then wrote into the folder it had just removed: capture --apply wrote
# manifests from empty bodies (sd:2660, sd:3545).
trap_tmp() {
  trap 'rm -rf "$tmp"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

say() {
  if [ "$APPLY" -eq 1 ]; then printf '  %s\n' "$*"; else printf '  [dry-run] %s\n' "$*"; fi
}

# stdin comes from /dev/null on purpose. Every stage loop is fed by a pipe —
# `manifest brew | while read -r f` — and a command that reads stdin inside the
# loop eats the rest of the manifest. `brew install python@3.13` did exactly
# that on the work machine: ripgrep, rtk, shellcheck, smartmontools, uv and
# wget were swallowed, never installed, and never reported, because the loop
# had no lines left to read.
#
# A failed command is reported and the run goes on (sd:3543). do_stages calls
# each stage bare under `set -e`, so a bare `run` that returned its failure
# ended the stage loop, the stage and the run: one dead formula skipped every
# later formula, cask and stage. The failure goes to FAILED_LOG, and the run
# ends with the list and exit 1.
#
# `run` is for a step nothing later depends on. A step that later steps need
# (a copy before its record, a folder before the file in it) uses run_ok,
# which reports the same way and also returns the failure, so the caller
# skips the rest of that item: `if run_ok cp ...; then record ...; fi`.
# try_run is the bare form, for a caller that reports the failure itself.
run() {
  run_ok "$@" || :
}

run_ok() {
  try_run "$@" || { ro_rc=$?; [ "$1" != bound_step ] || shift 2; note_failure "$*" "$ro_rc"; return "$ro_rc"; }
}

try_run() {
  if [ "$APPLY" -eq 1 ]; then
    "$@" </dev/null
  else
    [ "$1" != bound_step ] || shift 2
    printf '  [dry-run] %s\n' "$*"
  fi
}

# A file, not a variable: most stage loops run in a pipeline subshell, where an
# assignment dies with the loop. Empty outside do_stages and decommission.
FAILED_LOG=""

note_failure() { # what, exit code
  echo "  FAILED  $1 (exit $2)"
  [ -z "$FAILED_LOG" ] || printf '%s\n' "$1" >> "$FAILED_LOG"
}

# Printed last, like the deferred list. Returns 1 when anything failed, so
# the run exits 1 under set -e and a nightly caller's report needs attention.
report_failures() {
  [ -n "$FAILED_LOG" ] || return 0
  rf_log="$FAILED_LOG"
  FAILED_LOG=""
  if [ ! -s "$rf_log" ]; then
    rm -f "$rf_log"
    return 0
  fi
  echo "failed — $(grep -c '^' "$rf_log") remediation(s) did not finish; fix them, then re-run:"
  sed 's/^/    /' "$rf_log"
  echo
  rm -f "$rf_log"
  return 1
}

# Which side moved? `cmp` answers "these differ", never "who changed", and every
# stage that copies a file into place used to guess the same way — the machine
# moved — and print "review, then 'capture'". Half the time that is backwards:
# #160 rewrote a comment in .zshrc and #161 added an alias to .bash_aliases, and
# capturing either would have written this machine's older text back over them.
#
# So record what was installed. The hash of the bytes this script last wrote
# turns a two-way compare into a three-way answer:
#
#   stale    machine still matches the record, so the REPO moved — safe to
#            refresh, and `update --apply` does
#   edited   machine no longer matches the record — a local edit, left alone
#            unless --force
#   unknown  nothing recorded yet; says so instead of guessing, and seeds
#            itself the next time the two agree
#
# Same model local-agent-prompt has used since #137, in the state directory
# machine-setup already keeps the profile in.
INSTALLED_DIR="$STATE_DIR/installed"

state_key() { printf '%s' "$1" | tr '/ ' '__'; }

# Only under --apply: a dry run must not leave state behind that changes what
# the next run decides. A record that cannot be written is reported like a
# failed step and the run goes on: under set -e it ended the run.
record_hash() { # key, file
  [ "$APPLY" -eq 1 ] || return 0
  [ -f "$2" ] || return 0
  { mkdir -p "$INSTALLED_DIR" &&
    shasum -a 256 < "$2" | awk '{print $1}' > "$INSTALLED_DIR/$(state_key "$1").sha"; } ||
    note_failure "record_hash $1" "$?"
}

has_record() { # key
  [ -f "$INSTALLED_DIR/$(state_key "$1").sha" ]
}

# "Is this file still the bytes we recorded?" Which file to ask about differs by
# stage, and so does what the answer means — see each caller.
matches_record() { # key, file
  has_record "$1" || return 1
  [ -f "$2" ] || return 1
  [ "$(shasum -a 256 < "$2" | awk '{print $1}')" = "$(cat "$INSTALLED_DIR/$(state_key "$1").sha")" ]
}

# One dated copy before any overwrite. Cheap, and the only thing standing
# between --force and a file nobody can get back. Copies go to one folder per
# machine, never beside the file: ten .bak- and .pre- copies sat among the
# live profiles (sd:6731). The copy's mtime is when it was made: prune
# reads it, and cp -p kept the file's own, so a copy of a file unedited
# for a month went at the next update.
BACKUP_DIR="$CONFIG_DIR/backups/$(hostname -s | tr '[:upper:]' '[:lower:]')"
backup_file() { # path
  [ -e "$1" ] || return 0
  mkdir -p "$BACKUP_DIR" || return
  bf_to=$(backup_dest "$(basename "$1").$(date +%Y%m%d%H%M%S)")
  cp -p "$1" "$bf_to" && touch "$bf_to"
}

# A path in BACKUP_DIR that holds nothing yet: <name>, else <name>-2, -3.
# Two copies of one name, made in one second or moved from two folders,
# would otherwise overwrite each other.
backup_dest() { # name
  bd_to="$BACKUP_DIR/$1" bd_n=1
  while [ -e "$bd_to" ] || [ -L "$bd_to" ]; do bd_n=$((bd_n + 1)); bd_to="$BACKUP_DIR/$1-$bd_n"; done
  printf '%s\n' "$bd_to"
}

# Moves a .bak- or .pre- copy left beside a config file into this machine's
# backups folder, its clock restarted so it gets its 30 days there, then
# removes copies older than that. Runs with every update --apply (sd:6731).
prune_backups() {
  [ "$APPLY" -eq 1 ] && [ -d "$CONFIG_DIR" ] || return 0
  find "$CONFIG_DIR" -path "$CONFIG_DIR/backups" -prune -o -mindepth 1 -maxdepth 2 \
      \( -name '*.bak-*' -o -name '*.pre-*' \) -print 2>/dev/null |
    while IFS= read -r pb; do
      mkdir -p "$BACKUP_DIR" && pb_to=$(backup_dest "$(basename "$pb")") &&
        touch "$pb" && mv "$pb" "$pb_to" &&
        echo "  moved   ${pb#"$CONFIG_DIR"/} to backups/$(basename "$BACKUP_DIR")/$(basename "$pb_to")" ||
        note_failure "move $pb to $BACKUP_DIR" "$?"
    done
  [ -d "$BACKUP_DIR" ] || return 0
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -mtime +30 -print 2>/dev/null |
    while IFS= read -r pb; do
      rm -rf "$pb" && echo "  pruned  backups/$(basename "$BACKUP_DIR")/$(basename "$pb") (older than 30 days)" ||
        note_failure "rm -rf $pb" "$?"
    done
}

# capture rewrites files in the config folder, which need not be a git
# checkout: without one, an overwrite had no way back (sd:3546). A file git
# tracks with no uncommitted change is left to git; any other gets the dated
# copy, and one that cannot be made stops the write. A failed git probe
# counts as not held, and so does a symlink: git holds its target path, and
# capture writes through it into the target.
capture_backup() { # path
  [ -e "$1" ] || return 0
  cb_dir=$(dirname "$1"); cb_name=$(basename "$1")
  if [ ! -L "$1" ] && command -v git >/dev/null 2>&1 \
      && git -C "$cb_dir" ls-files --error-unmatch -- "$cb_name" >/dev/null 2>&1 \
      && git -C "$cb_dir" diff --quiet HEAD -- "$cb_name" >/dev/null 2>&1; then
    return 0
  fi
  backup_file "$1" || die "capture: cannot keep a copy of $1; not written"
}

# Commands that could not run because sudo was refused, one per line, reported
# together at the end of the run. Never a hard failure: on a machine where the
# user is not an admin every one of these is expected to defer.
DEFERRED=""

# A refused sudo must not abort the run. do_stages calls each stage bare under
# `set -e`, and stage_system is 11th of 13 — a declined password used to take
# the obsidian and iterm2 stages down with it, silently, which is the same
# failure shape as the manifest-eating stdin bug above.
#
# $1 is what to show the user; the rest is the argv actually run, so the
# command printed in the summary is the command that was attempted. The
# `sudo -n true` probe means the password is asked for once per run rather
# than once per action — worth doing here because the timestamp_timeout
# drop-in that would otherwise cover it is itself one of the things being
# installed.
sudo_run() {
  shown="$1"; shift
  if [ "$APPLY" -ne 1 ]; then
    printf '  [dry-run] %s\n' "$shown"
    return 0
  fi
  if sudo -n true 2>/dev/null || sudo -v; then
    # sudo granted, so a failure is the command's, not a deferral (sd:3548).
    sr_rc=0
    sudo "$@" </dev/null || sr_rc=$?
    [ "$sr_rc" -eq 0 ] || note_failure "$shown" "$sr_rc"
    return 0
  fi
  DEFERRED="$DEFERRED    $shown
"
  # printf, not echo: /bin/sh here is bash with xpg_echo, whose echo reads
  # the backslashes in a command — a shown `printf '%s\n'` came out as two
  # lines, and the operator cannot paste that (sd:8609 review). The summary
  # at the end already prints DEFERRED through printf.
  printf '  DEFER   needs sudo: %s\n' "$shown"
}

# A config folder in a checkout may track its live configs as symlinks — git
# stores the target path, never the content, which is the only safe way to
# point at files holding tokens. Those targets are absolute and were written
# on the machine that captured them: <users>/<other-name>/.claude.json. They
# resolve on another machine only when <users>/<other-name> is a symlink to
# the real account. Without that alias the pointers dangle silently, so read
# the aliases the checkout actually depends on out of the symlinks rather
# than hardcoding one name.
#
# Prints the home paths (siblings of $HOME) the checkout's symlinks need and
# this machine does not have. They all want the same target — this account —
# since the whole point of the alias is to make another machine's path land
# here.
USERS_ROOT="$(dirname "$HOME")"
missing_home_aliases() {
  find "$ROOT" -type l -not -path "*/.git/*" -exec readlink {} + 2>/dev/null \
    | awk -v r="$USERS_ROOT/" 'index($0, r) == 1 { n = split(substr($0, length(r) + 1), p, "/"); if (n > 1) print r p[1] }' \
    | sort -u \
    | while read -r alias_path; do
        [ "$alias_path" = "$HOME" ] && continue
        [ -e "$alias_path" ] && continue
        echo "$alias_path"
      done
}

# Entries of one profile file, comments, blanks and `!name` lines stripped:
# a `!` line drops an entry and is none (sd:4916). `|| :` matters: under
# set -e a comment-only file makes grep exit 1, which aborted the
# assigned-list builder mid-loop and mislabeled everything as unassigned.
profile_entries() {
  f="$PROFILE_DIR/$1.$2"
  if [ -f "$f" ]; then
    sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$f" | grep -v -e '^$' -e '^!' || :
  fi
}

# The names the `!name` lines of one profile file drop (sd:4853).
profile_drops() {
  f="$PROFILE_DIR/$1.$2"
  if [ -f "$f" ]; then
    sed -n -e 's/#.*//' -e 's/[[:space:]]*$//' -e 's/^[[:space:]]*![[:space:]]*//p' "$f"
  fi
}

# Strips comments and blank lines from a manifest. A `!name` line in the
# profile's file drops the entry common lists as name (sd:4853), so a machine
# can do without one, or list its own spelling of it; no `!` line reaches the
# output.
manifest() {
  kind="$1"
  mf_neg=$(profile_drops "$PROFILE" "$kind")
  { profile_entries common "$kind" | drop_negated "$mf_neg"
    profile_entries "$PROFILE" "$kind"
  } | sort -u
}

# Copies stdin less each entry a name in $1 (one per line) drops. An entry's
# name is its first word up to a comma, a .release line's first bin; `!name`
# drops that name and its tap-qualified `<tap>/name` too, or with `exact`
# that name alone. Through ENVIRON: a newline in an awk -v value is an error
# in macOS awk.
drop_negated() { # names, [exact]
  DN_NEG="$1" awk -v exact="${2:-}" '
    function key(s) { sub(/^[[:space:]]+/, "", s); sub(/[[:space:]].*/, "", s); sub(/,.*/, "", s); return s }
    function bare(s) { sub(/.*\//, "", s); return s }
    BEGIN { n = split(ENVIRON["DN_NEG"], a, "\n"); for (i = 1; i <= n; i++) if (a[i] != "") drop[key(a[i])] = 1 }
    { k = key($0); if (!(k in drop) && (exact != "" || !(bare(k) in drop))) print }'
}

# Exit 0 when the profile's `.optional` list names $1 exactly: the opt-in
# tools (jev, claude-mem) no machine gets unasked (sd:11296).
optional_on() {
  manifest optional | grep -qxF -- "$1"
}

# The node majors fnm keeps: common.node and <profile>.node, one per line,
# without a line's `link` field, each once: common's `26` and a profile's
# `26 link` are two manifest lines. With neither file, the three every
# machine had before they moved (sd:3966).
node_versions() {
  nv=$(manifest node | awk '!seen[$1]++ { print $1 }')
  printf '%s\n' "${nv:-18
20
24}"
}

# The node versions managed checkouts pin in .node-version, as `<version>
# <repo>` lines, each version once (sd:10878): node_versions keeps majors,
# so any 26.x passed for a 26.13.1 pin, and every shell in that checkout
# said the pin was not installed. Only a first line of digits and dots,
# up to three parts and a leading v, counts: an alias such as lts/* is
# fnm's to resolve, and a pin is passed to fnm install. Fails when the
# repository list does not answer.
node_pins() {
  np_rows=$(bound_step 60 "$SD_PACK_ROOT/bin/sd-db" repo list --managed 2>/dev/null </dev/null) || return 1
  # `sd-db: <path>  <remote>  ...`: two spaces between fields.
  printf '%s\n' "$np_rows" | sed -n 's/^sd-db: //p' | while IFS= read -r np_row; do
    np_repo=${np_row%%  *}
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $np_repo in "~/"*) np_dir="$HOME/${np_repo#\~/}" ;; *) np_dir=$np_repo ;; esac
    [ -f "$np_dir/.node-version" ] || continue
    np_v=$(sed -n '1{s/[[:space:]]//g;s/^v//;p;}' "$np_dir/.node-version" 2>/dev/null) || continue
    case $np_v in ''|*[!0-9.]*|.*|*.|*..*|*.*.*.*) continue ;; esac
    printf '%s %s\n' "$np_v" "$np_repo"
  done | awk '!seen[$1]++'
}

# Whether fnm ls output $1 holds node pin $2: that version exactly, or for
# a pin of fewer parts, a version under it.
node_pin_have() { # fnm ls output, pin
  printf '%s\n' "$1" | grep -oE 'v[0-9]+(\.[0-9]+)*' |
    awk -v p="v$2" '$0 == p || index($0, p ".") == 1 { f = 1 } END { exit !f }'
}

# The bin folder of the node that installs the .npm CLIs: Homebrew's, of the
# first node formula the brew manifest lists. Every Homebrew node keeps its
# globals under $(brew --prefix), whose bin is on PATH in every shell; an fnm
# node keeps them per version, so the npm first on PATH depends on the shell
# (sd:4739).
brew_node_bin() {
  bn=$(manifest brew | grep -xE 'node(@[0-9]+)?' | head -1)
  [ -n "$bn" ] && command -v brew >/dev/null 2>&1 || return 1
  bn="$(bound_step 60 brew --prefix)/opt/$bn/bin"
  [ -x "$bn/npm" ] && [ -x "$bn/node" ] && echo "$bn"
}

# The bundle id that answers mailto: links: the first line of <profile>.mailto,
# else of common.mailto, else Chrome, the handler before it moved (sd:3966).
# A profile `!id` line drops common's id, as in every other kind (sd:4942).
mailto_handler() {
  mh=$(profile_entries "$PROFILE" mailto | head -1)
  [ -n "$mh" ] || mh=$(profile_entries common mailto \
    | drop_negated "$(profile_drops "$PROFILE" mailto)" | head -1)
  echo "${mh:-com.google.Chrome}"
}

# Every verb that reads a profile needs the profile directory. A missing one is
# a machine that has not been given its configuration yet, which is worth one
# clear line rather than a run that finds every manifest empty.
require_config() {
  [ -d "$PROFILE_DIR" ] && return 0
  echo "machine-setup.sh: no profile directory at $PROFILE_DIR" >&2
  echo "  Create it, or start from the examples:" >&2
  echo "    mkdir -p $CONFIG_DIR && cp -R $DIR/examples/. $CONFIG_DIR/" >&2
  echo "  MACHINE_SETUP_PROFILE_DIR (or SYSTEM_TOOLS_CONFIG) points elsewhere." >&2
  exit "${1:-1}"
}

# The profile names: every <name>.<kind> in the profile directory but common,
# or MACHINE_SETUP_PROFILES when it lists them. Read from the directory so a
# new machine's profile needs a file, not an edit here. lib/config.sh holds
# the rule, so repo-sync and ai-apps read the same names (sd:11270); its
# default folder is PROFILE_DIR's.
known_profiles() {
  st_profiles
}

load_profile() {
  require_config
  if [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    PROFILE="$MACHINE_SETUP_PROFILE"
  elif [ -f "$STATE_FILE" ]; then
    PROFILE=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  else
    die "no profile recorded. Run: $(basename "$0") setup <$(known_profiles | tr '\n' '|' | sed 's/|$//')>"
  fi
  valid_profile "$PROFILE"
}

valid_profile() {
  require_config
  case "$1" in
    ''|common|*[!A-Za-z0-9_-]*) ;;
    *) known_profiles | grep -qxF "$1" && return 0 ;;
  esac
  die "unknown profile '$1' (want: $(known_profiles | tr '\n' ' ' | sed 's/ $//' | sed 's/ /, /g'))"
}

# ---------------------------------------------------------------- stages ----

# No python is pinned (operator ruling, sd:7059). Each upgrade of the
# python@X.Y sd-serve runs is a new Python.app, which the application
# firewall blocked, so sd-serve admitted no satellite (sd:6463); the brew
# stage and the upgrade sweep allow it again instead (python_firewall).
# sd-serve's own uv python (SERVE_PYTHON_DIR, sd:6492) is no formula.

# Runs python3 -c CODE as sd-serve does: on the PATH its installed plist
# sets, as launchd finds it, else on the caller's (sd:6463 review). Prints
# nothing when it fails.
serve_python3() { # code
  _pp=$(plutil -extract EnvironmentVariables.PATH raw -o - \
    "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-serve.plist" 2>/dev/null) || _pp=$PATH
  PATH=$_pp python3 -c "$1" 2>/dev/null || :
}

# Where sd-serve's python3 is installed (sys.base_prefix); empty when it fails.
python_prefix() {
  serve_python3 'import sys; print(sys.base_prefix)'
}

# Each formula an older brew stage pinned (python@*, opencode, codex) that
# is still pinned, one per line. A bare
# `brew upgrade` fails on a dependent that needs a newer pinned python.
# Fails when brew cannot list its pins: unknown, not "none pinned" (sd:3536).
stale_pins() {
  _sp=$(bound_step 300 brew list --pinned 2>/dev/null) || return 1
  printf '%s\n' "$_sp" | sed 's|.*/||' | grep -E '^(python@.*|opencode|codex)$' \
    || :
}

# What sd-serve's python3 runs as, to the application firewall, when the
# firewall does not allow it: blocked, or not listed, as a new Python.app
# after an upgrade is (sd:7059 review). A framework build, as brew's, runs
# as its Python.app; any other, as the uv one (sd:6492), as its executable,
# listed by its real path. Nothing where sd-serve is not installed.
unallowed_python() {
  [ -f "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-serve.plist" ] || return 0
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  [ -x "$_fw" ] || return 0
  _app=$(python_prefix)
  case $_app in
    "") return 0 ;;
    */Python.framework/*) _app="$_app/Resources/Python.app" ;;
    *) _app=$(serve_python3 'import os, sys; print(os.path.realpath(sys.executable))')
       [ -n "$_app" ] || return 0 ;;
  esac
  firewall_allows "$_app" || echo "$_app"
}

# mosh-server, when the profile installs mosh, as the firewall must admit
# it (sd:6538). Each upgrade is a new unsigned Cellar file, and the firewall
# matches a rule only on a signature, so even an allowed listing drops it.
# Repairs under --apply: an ad-hoc signature (the file is the user's), then
# the rule again through the repair drop-in's sudo -n (sd:6312).
mosh_firewall() {
  manifest brew | grep -qx mosh || return 0
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  [ -x "$_fw" ] || return 0
  _bp=$(bound_step 60 brew --prefix 2>/dev/null) || return 0
  [ -x "$_bp/opt/mosh/bin/mosh-server" ] || return 0
  _ms="$(cd -P "$_bp/opt/mosh/bin" && pwd)/mosh-server"
  if ! codesign -dv "$_ms" >/dev/null 2>&1; then
    echo "  DIFFERS firewall drops $_ms: unsigned"
    run_ok chmod u+w "$_ms" && run_ok codesign -s - -f "$_ms" || return 0
  elif firewall_allows "$_ms"; then
    echo "  ok      firewall allows $_ms"
    return 0
  else
    echo "  DIFFERS firewall drops $_ms: not allowed"
  fi
  run_ok sudo -n "$_fw" --remove "$_ms" && run_ok sudo -n "$_fw" --add "$_ms" \
    && run_ok sudo -n "$_fw" --unblockapp "$_ms" || :
}

# sd-serve's python when the firewall does not allow it, reported; a brew
# Python.app is added and allowed under --apply through the repair drop-in's
# sudo -n (sd:7059). A uv python's fix stays the operator's (sd:6492).
# Fails when the allow does, so the upgrade sweep counts it.
python_firewall() {
  _bp=$(unallowed_python)
  [ -n "$_bp" ] || return 0
  echo "  DIFFERS firewall does not allow $_bp; allow it: System Settings > Network > Firewall > Options"
  case $_bp in */Python.framework/*/Resources/Python.app) ;; *) return 0 ;; esac
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  run_ok sudo -n "$_fw" --add "$_bp" && run_ok sudo -n "$_fw" --unblockapp "$_bp"
}

# formula_installed NAME: brew's name for the installed formula that NAME
# names, printed, and 0; 1 when none is; 2 when brew info gave no answer, or
# one that is not a formula record: a failed probe is no "no" (sd:3536).
# brew resolves an alias or an old name, as `python` names python@3.15,
# which `brew list` prints (sd:7093).
formula_installed() {
  fx_json=$(bound_step 300 brew info --json=v2 --formula "$1" 2>/dev/null) || return 2
  printf '%s' "$fx_json" | python3 -c '
import json, sys
try:
    f = json.load(sys.stdin)["formulae"][0]
    kegs, name = f["installed"], f["full_name"]
except (ValueError, KeyError, IndexError, TypeError):
    sys.exit(2)
if not isinstance(kegs, list) or not isinstance(name, str) or not name:
    sys.exit(2)
if not kegs:
    sys.exit(1)
print(name)'
}

# pours_from_bottle NAME: 0 when NAME and each formula its install would add
# or upgrade pour from a bottle here, 1 when one needs a source build, 2 when
# brew gave no answer (sd:7103). The dry run lists them, with the build
# dependencies of one that builds; brew info marks each `(bottled)` by this
# machine's bottle tag, or an older one it can pour. A formula that ships no
# bottle, as many in a tap, counts as a build. `(bottled)` already needs the
# bottle's cellar and prefix to fit this one, as the install's pour does
# (software_spec.rb bottled?, compatible_locations?), so no cellar check
# here (sd:7142).
pours_from_bottle() {
  # The nightly install's switches (stage_brew): no refresh, and no
  # dependents check, which rebuilds a dependent with broken linkage from
  # source, bottle or not; the weekly upgrade keeps it.
  pb_plan=$(bound_step 300 env HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1 \
    brew install --dry-run "$1" 2>/dev/null) || return 2
  # A dependent brew would rebuild from source all the same.
  ! printf '%s\n' "$pb_plan" | grep -q '^==> Reinstalling .* with broken linkage from source:' || return 1
  pb_names=$(printf '%s\n' "$pb_plan" | awk '/^==> Would (install|upgrade) / { on = 1; next }
      /^==>/ { on = 0 } on && NF { print $1 }' | sort -u)
  [ -n "$pb_names" ] || return 2
  # shellcheck disable=SC2086 # one word per formula name
  pb_info=$(bound_step 300 env HOMEBREW_NO_ANALYTICS=1 brew info --formula $pb_names 2>/dev/null) || return 2
  pb_heads=$(printf '%s\n' "$pb_info" | grep -E '^==> [^ ]+( [^ ]+)?: ' || :)
  # One heading per formula, or the answer is not about these.
  [ "$(printf '%s\n' "$pb_heads" | grep -c .)" = "$(printf '%s\n' "$pb_names" | grep -c .)" ] || return 2
  if printf '%s\n' "$pb_heads" | grep -qv '(bottled)'; then return 1; fi
  # brew builds one from source when an installed keg of it was built with
  # options, which the install keeps, though brew info marks it `(bottled)`
  # (formula_installer.rb install_bottle_for?).
  # shellcheck disable=SC2086 # one word per formula name
  pb_json=$(bound_step 300 env HOMEBREW_NO_ANALYTICS=1 brew info --json=v2 --formula $pb_names 2>/dev/null) || return 2
  printf '%s' "$pb_json" | python3 -c '
import json, sys
try:
    fs = json.load(sys.stdin)["formulae"]
    kegs = [k for f in fs for k in f["installed"]]
    opts = [k["used_options"] for k in kegs]
except (ValueError, KeyError, TypeError):
    sys.exit(2)
if len(fs) != int(sys.argv[1]) or not all(isinstance(o, list) for o in opts):
    sys.exit(2)
sys.exit(1 if any(opts) else 0)' "$(printf '%s\n' "$pb_names" | grep -c .)"
}

# formula_state LIST NAME [any]: the profile formula NAME as `state name
# [installed]`, given LIST, what `brew list --formula` printed. ok: installed
# under its bare name, as a tap-qualified one lists, or the one brew resolves
# it to; bottle: missing, and it pours from bottles; source: missing, and it
# needs a source build, which only the weekly upgrade runs (sd:7103);
# missing, with `any`, which asks no bottle; unknown: brew could not tell.
formula_state() {
  if printf '%s\n' "$1" | sed 's|.*/||' | grep -qx "${2##*/}"; then
    echo "ok $2 ${2##*/}"
    return 0
  fi
  fs_rc=0
  fs_name=$(formula_installed "$2") || fs_rc=$?
  case $fs_rc in
    0) echo "ok $2 ${fs_name##*/}"; return 0 ;;
    1) ;;
    *) echo "unknown $2"; return 0 ;;
  esac
  if [ "${3:-}" = any ]; then
    echo "missing $2"
    return 0
  fi
  fs_rc=0
  pours_from_bottle "$2" || fs_rc=$?
  case $fs_rc in
    0) echo "bottle $2" ;;
    1) echo "source $2" ;;
    *) echo "unknown $2" ;;
  esac
}

# formula_plan LIST [any]: formula_state for each profile formula.
formula_plan() {
  manifest brew | while read -r fp_f; do
    formula_state "$1" "$fp_f" "${2:-}"
  done
}

# The profile's formulae that are not installed, one per line, for the
# upgrade sweep: the brew stage leaves one that needs a source build to it
# (sd:7103). None with no usable profile. Fails when brew cannot tell for
# one; the rest still print.
formula_wants() {
  (load_profile) >/dev/null 2>&1 || return 0
  load_profile
  fw_plan=$(formula_plan_now) || return 1
  printf '%s\n' "$fw_plan" | awk '$1 == "missing" { print $2 }'
  ! printf '%s\n' "$fw_plan" | grep -q '^unknown '
}

# formula_plan, with `any`, of what brew lists now. Fails when brew does
# not list.
formula_plan_now() {
  fp_list=$(bound_step 300 brew list --formula 2>/dev/null) || return 1
  formula_plan "$fp_list" any
}

# `brew cleanup` also autoremoves each formula whose tab says it came in as
# a dependency, a profile formula among them (sd:8247). Mark each installed
# profile formula installed on request first; none with no usable profile.
# Fails when one is unknown or the mark fails: the caller then skips the
# cleanup.
mark_profile_formulae() {
  (load_profile) >/dev/null 2>&1 || return 0
  load_profile
  mp_plan=$(formula_plan_now) || return 1
  ! printf '%s\n' "$mp_plan" | grep -q '^unknown ' || return 1
  mp_names=$(printf '%s\n' "$mp_plan" | awk '$1 == "ok" { print $3 }')
  [ -n "$mp_names" ] || return 0
  # shellcheck disable=SC2086 # one word per formula name
  run_step 300 brew tab --installed-on-request $mp_names
}

# With the dependents check off, an install upgrades a dependency and
# leaves each dependent linked to the old library: simdjson 5.3.0 removed
# libsimdjson.37, and node aborted in dyld at load (sd:10895). Fails, naming
# each formula with a library it cannot load, or when brew gives no answer.
# No reinstall here: one with no bottle would build in the nightly run.
linkage_check() {
  lc_rc=0
  lc_out=$(bound_step 600 brew linkage --test 2>&1) || lc_rc=$?
  # Per keg, a `==> Checking NAME linkage` heading, then `Label:` blocks of
  # `  item` lines. Only two labels mean a file dyld cannot find
  # (linkage_checker.rb broken_library_linkage?): `Broken dependencies`, a
  # dependency's library gone (simdjson's), and `Missing libraries`, one no
  # keg owns. --test exits 1 on its other labels too, such as undeclared
  # dependencies, which load.
  lc_found=$(printf '%s\n' "$lc_out" | awk '
      /^==> Checking .* linkage$/ { name = $3; on = 0; next }
      /^[^ ].*:$/ { on = ($0 == "Missing libraries:" || $0 == "Broken dependencies:")
                    if (on && !(name in seen)) { seen[name]; print "N " (name == "" ? "?" : name) }
                    next }
      /^[^ ]/ { on = 0 }
      on && /^  / { sub(/^ +/, ""); print "L " $0 }')
  lc_names=$(printf '%s\n' "$lc_found" | sed -n 's/^N //p' | tr '\n' ' ' | sed 's/ $//')
  if [ -n "$lc_names" ]; then
    printf '%s\n' "$lc_found" | sed -n 's/^L /  missing /p'
    note_failure "brew stage: $lc_names cannot load a library a dependency upgrade moved; run: brew reinstall $lc_names" 1
  # Exit 1 with a keg heading and no error is an answer: findings that load.
  elif [ "$lc_rc" -ne 0 ] && { [ "$lc_rc" -ne 1 ] || printf '%s\n' "$lc_out" | grep -q '^Error:' \
      || ! printf '%s\n' "$lc_out" | grep -q '^==> Checking .* linkage$'; }; then
    note_failure "brew stage: brew linkage --test gave no answer after an install; dependents unchecked" "$lc_rc"
  else
    echo "  ok      every formula loads its libraries"
  fi
}

stage_brew() {
  echo "== brew"
  command -v brew >/dev/null 2>&1 || {
    echo "  brew MISSING — install first: https://brew.sh"
    return 0
  }

  # A list brew could not give is unknown, not empty: read as empty, it would
  # install every formula again, each up to its bound (sd:3536).
  if ! taps=$(bound_step 300 brew tap 2>/dev/null) \
      || ! formulae=$(bound_step 300 brew list --formula 2>/dev/null) \
      || ! installed_casks=$(bound_step 300 brew list --cask 2>/dev/null); then
    note_failure "brew stage: brew could not list what is installed; nothing changed" 1
    return 0
  fi
  brew_keeps_tailscale


  manifest tap | while read -r t; do
    if printf '%s\n' "$taps" | grep -qx "$t"; then
      echo "  ok      tap $t"
    else
      echo "  MISSING tap $t"
      run bound_step 600 brew tap "$t"
    fi
  done

  # Each formula's bottle check and its install read one Homebrew state
  # (sd:7103 review): the check runs just before the install, after the
  # one before it, and both with auto-update off, so the install pulls no
  # newer version the check never saw, which might have no bottle. The
  # weekly upgrade's `brew update` refreshes that state. With the
  # dependents check off, the install rebuilds no dependent with broken
  # linkage from source; the weekly upgrade keeps that check. A subshell,
  # as the exports must not reach the stages after this one.
  (
    HOMEBREW_NO_AUTO_UPDATE=1
    HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1
    export HOMEBREW_NO_AUTO_UPDATE HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK
    manifest brew | {
      sb_tried=""
      while read -r f; do
        # shellcheck disable=SC2046 # `state name [installed]`, one word each
        set -- $(formula_state "$formulae" "$f")
        case $1 in
          ok) if [ "$3" = "${f##*/}" ]; then echo "  ok      $f"; else echo "  ok      $f ($3)"; fi ;;
          bottle) echo "  MISSING $f"
                  [ "$APPLY" -ne 1 ] || sb_tried=1
                  run bound_step 1800 brew install "$f" ;;
          source) echo "  DIFFERS $f needs a source build; the weekly upgrade installs it" ;;
          *) echo "  MISSING $f"
             note_failure "brew stage: brew could not tell whether $f is installed or pours from a bottle; not installed" 1 ;;
        esac
      done
      # A failed install may have upgraded a dependency all the same.
      [ -z "$sb_tried" ] || linkage_check
    }
  )

  installed_casks=$(printf '%s\n' "$installed_casks" | sort)
  manifest cask | while read -r c; do
    if echo "$installed_casks" | grep -qx "$c"; then
      echo "  ok      cask $c"
    else
      # --adopt: a cask whose app is already sitting in /Applications from a
      # manual download aborts with "It seems there is already an App at
      # ...", and the drift never clears no matter how often setup runs.
      # Adopt takes the existing artifact under brew's management instead of
      # overwriting it; on a machine that does not have the app it changes
      # nothing. maccy and zoom were both hand-installed here and blocked the
      # brew stage until this.
      echo "  MISSING cask $c"
      run bound_step 1800 brew install --cask --adopt "$c"
    fi
  done
  # Every run, not only after an install: the nightly update clears a cask
  # moved by hand, or before this check existed.
  claude_quarantine || note_failure "brew stage: claude keeps com.apple.quarantine; launchd jobs would wait on a Gatekeeper prompt" 1
  codex_quarantine || note_failure "brew stage: codex keeps com.apple.quarantine; launchd jobs would wait on a Gatekeeper prompt" 1
  unity_modules "$installed_casks"

  if ! pins=$(stale_pins); then
    note_failure "brew stage: brew could not list its pins; none unpinned" 1
    return 0
  fi
  for f in $pins; do
    echo "  DIFFERS $f pinned"
    run bound_step 300 brew unpin "$f"
  done
  # Rust comes from rustup alone (sd:7230). The rust formula's cargo in
  # $BREW_PREFIX/bin shadows the keg-only rustup proxies in a login PATH,
  # so cargo ignored rust-toolchain.toml and a gate ran the wrong clippy
  # (sd:9058). A formula that needs rust (omlx) refuses the uninstall, so
  # rust is unlinked instead: its keg stays, its cargo leaves the PATH.
  # Brew refuses for a dependent an installed keg records and for one a
  # formula declares, build-only too (omlx); `brew uses --installed`
  # lists the first, with --include-build only the second: both are read
  # (sd:10274). A brew upgrade of rust relinks it; the next run unlinks.
  if printf '%s\n' "$formulae" | grep -qx rustup &&
     printf '%s\n' "$formulae" | grep -qx rust; then
    if ! rust_users=$(bound_step 120 brew uses --installed rust) ||
       ! rust_build=$(bound_step 120 brew uses --installed --include-build rust); then
      note_failure "brew stage: brew could not list the formulae that need rust; rust kept" 1
    elif rust_users=$(printf '%s\n' "$rust_users" "$rust_build" | sed '/^$/d')
         [ -z "$rust_users" ]; then
      echo "  EXTRA   formula rust shadows rustup's cargo and rustc"
      run bound_step 600 brew uninstall rust
    else
      rust_users=$(printf '%s\n' "$rust_users" | sort -u | tr '\n' ' ' | sed 's/ *$//')
      rust_prefix=$(bound_step 60 brew --prefix 2>/dev/null) || rust_prefix=
      if [ -n "$rust_prefix" ] && [ ! -e "$rust_prefix/var/homebrew/linked/rust" ] &&
         [ ! -L "$rust_prefix/var/homebrew/linked/rust" ]; then
        echo "  ok      formula rust unlinked; $rust_users needs it"
      else
        echo "  DIFFERS formula rust shadows rustup's cargo and rustc; $rust_users needs it, unlink"
        run bound_step 300 brew unlink rust
      fi
    fi
  fi
  python_firewall || :
  mosh_firewall
  tailscale_cli_link
  tailscale_daemon_match || :
}

# The .unity kind: editor modules Homebrew has no cask for, such as Mac
# IL2CPP (sd:10302). A line is `<receipt> <installer>`: the module is ok
# when the receipt com.unity3d.<receipt>-<version> is there and every
# file it lists; else --apply installs UnitySetup-<installer>-Support-for-
# Editor-<version>.pkg for the unity cask's version and changeset. The
# weekly upgrade moves the cask; the next run installs the modules of the
# new version. Pass the installed casks, one per line.
unity_modules() { # installed casks
  um_mods=$(manifest unity)
  [ -n "$um_mods" ] || return 0
  if ! printf '%s\n' "$1" | grep -qx unity; then
    echo "  MISSING unity modules: the unity cask is not installed; the next run installs them"
    return 0
  fi
  if ! um_v=$(bound_step 120 brew list --cask --versions unity 2>/dev/null); then
    note_failure "brew stage: brew could not read the unity cask's version; no Unity module installed" 1
    return 0
  fi
  um_ver=$(printf '%s\n' "$um_v" | sed -n 's/^unity \([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*[abfp][0-9][0-9]*\),\([0-9a-f]\{12\}\)$/\1/p')
  um_cs=$(printf '%s\n' "$um_v" | sed -n 's/^unity [^,]*,\([0-9a-f]\{12\}\)$/\1/p')
  if [ -z "$um_ver" ] || [ -z "$um_cs" ] || [ "$(printf '%s\n' "$um_v" | grep -c '^')" -ne 1 ]; then
    note_failure "brew stage: cannot read the unity cask's version '$um_v' (want unity <version>,<changeset>); no Unity module installed" 1
    return 0
  fi
  if [ ! -d "$UNITY_ROOT/Unity-$um_ver/Unity.app" ]; then
    note_failure "brew stage: no Unity $um_ver editor at $UNITY_ROOT/Unity-$um_ver; no Unity module installed" 1
    return 0
  fi
  # A here-document, not a pipe: DEFERRED must outlive the loop.
  while read -r um_id um_stem um_rest; do
    if [ -n "$um_rest" ] || ! printf '%s\n' "$um_id" | grep -Eqx '[A-Za-z0-9]+' ||
       ! printf '%s\n' "$um_stem" | grep -Eqx '[A-Za-z0-9]+(-[A-Za-z0-9]+)*'; then
      note_failure "unity: cannot read the line '$um_id $um_stem${um_rest:+ $um_rest}' (want <receipt> <installer>, as MacStandaloneSupportIL2CPP Mac-IL2CPP)" 1
      continue
    fi
    um_pkg="com.unity3d.$um_id-$um_ver"
    if unity_module_present "$um_pkg"; then
      echo "  ok      unity $um_id $um_ver"
      continue
    fi
    echo "  MISSING unity $um_id $um_ver"
    um_url="$UNITY_BASE/$um_cs/MacEditorTargetInstaller/UnitySetup-$um_stem-Support-for-Editor-$um_ver.pkg"
    um_shown="unity_module_install $um_pkg $um_url"
    if [ "$APPLY" -ne 1 ]; then
      printf '  [dry-run] %s\n' "$um_shown"
    elif um_ask=; sudo -n true 2>/dev/null || { askpass_ready && um_ask=1; } || sudo -v; then
      # The nightly run has no terminal: sudo reads the password through
      # sudo-askpass.sh, as the weekly upgrade's casks do (sd:6312).
      um_rc=0
      unity_module_install "$um_pkg" "$um_url" "$um_ask" || um_rc=$?
      [ "$um_rc" -eq 0 ] || note_failure "$um_shown" "$um_rc"
    else
      # The download is gone by the time the operator reads this, so the
      # command to paste is the stage that fetches and installs it.
      DEFERRED="$DEFERRED    sh $DIR/machine-setup.sh update brew --apply
"
      printf '  DEFER   needs sudo: install %s\n' "$um_pkg"
    fi
  done <<EOF
$um_mods
EOF
}

# 0 when the receipt is there and every file it lists is on disk: a
# reinstall of the editor at one version deletes the files, not the
# receipt, and an install cut short or a cleanup can keep the first file
# and lose a later one, which a check of the first alone called ok for
# good (sd:10302 review). A file list pkgutil cannot give is not ok.
unity_module_present() { # package id
  up_info=$(pkgutil --pkg-info "$1" 2>/dev/null) || return 1
  up_loc=$(printf '%s\n' "$up_info" | sed -n 's/^location: //p')
  up_files=$(pkgutil --only-files --files "$1" 2>/dev/null) || return 1
  [ -n "$up_files" ] || return 1
  while IFS= read -r up_file; do
    [ -e "/${up_loc%/}/$up_file" ] || return 1
  done <<EOF
$up_files
EOF
}

# Downloads the pkg, checks it carries Unity's Developer ID Installer
# signature, installs it, and fails unless the receipt is there after.
unity_module_install() { # package id, url, [1: sudo through askpass]
  ui_tmp=$(mktemp -d) || return 1
  ui_rc=0
  unity_module_fetch "$1" "$2" "${3:-}" || ui_rc=$?
  rm -rf "$ui_tmp"
  return "$ui_rc"
}

unity_module_fetch() { # package id, url, askpass (into $ui_tmp)
  if ! bound_step 3600 curl -fsSL --max-time 3600 -o "$ui_tmp/m.pkg" "$2"; then
    echo "  unity: cannot download $2"
    return 1
  fi
  if ! ui_sig=$(pkgutil --check-signature "$ui_tmp/m.pkg" 2>&1) ||
     ! printf '%s\n' "$ui_sig" | grep -Eq "^[[:space:]]*1\. Developer ID Installer: [^()]+ \($UNITY_TEAM\)$"; then
    echo "  unity: $2 is not signed by Unity's Developer ID Installer ($UNITY_TEAM); not installed"
    return 1
  fi
  if [ -n "$3" ]; then
    bound_step 1800 env SUDO_ASKPASS="$DIR/sudo-askpass.sh" sudo -A installer -pkg "$ui_tmp/m.pkg" -target / || return 1
  else
    bound_step 1800 sudo installer -pkg "$ui_tmp/m.pkg" -target / || return 1
  fi
  if ! unity_module_present "$1"; then
    echo "  unity: the installer finished, but $1 is not installed"
    return 1
  fi
  echo "  installed unity $1"
}

# A brew upgrade replaces tailscale's binary under a running tailscaled,
# which keeps the old one; the mismatch dropped a satellite's control link
# twice (sd:9245). launchd restarts it through the repair drop-in's
# sudo -n, which allows `launchctl kickstart -k` of each brew label: a
# root brew left root-owned files in the keg (sd:13549). The app cask's
# daemon is no brew service. Fails when the restart does, so the sweep
# counts it.
# The full versions are compared, build id too: an upgrade that keeps the
# short version still swaps the binary (sd:9245 review). Only brew's own
# system service is restarted: its plist must run the keg's tailscaled,
# so another daemon on the socket is never restarted for (lane review).
tailscale_daemon_match() {
  # The upgrade sweep calls this before it loads the profile; without it
  # the manifest reads common alone (sd:9245 lane review).
  [ -n "${PROFILE:-}" ] || { (load_profile) >/dev/null 2>&1 && load_profile; } || return 0
  manifest brew | sed 's|.*/||' | grep -qx tailscale || return 0
  tm_brew=$(bound_step 60 brew --prefix 2>/dev/null) || tm_brew=
  # A skipped check says so: silence read as a daemon that matched
  # (sd:9348).
  [ -n "$tm_brew" ] || { echo "  SKIP    tailscaled check: brew --prefix gave no answer"; return 0; }
  [ -x "$tm_brew/opt/tailscale/bin/tailscaled" ] || return 0
  # Each plist that names the keg's tailscaled is asked of launchd, and
  # the one that runs is the service: the plist on disk is not (sd:9282
  # lead review), and a stale second plist must not hide the live one.
  # A print that fails or times out is no answer, said aloud.
  tm_keg="$tm_brew/opt/tailscale/bin/tailscaled"
  tm_label='' tm_other='' tm_skip=''
  for f in "$LAUNCHDAEMONS_DIR/sh.brew.tailscale.plist" "$LAUNCHDAEMONS_DIR/homebrew.mxcl.tailscale.plist"; do
    if grep -qF "<string>$tm_keg</string>" "$f" 2>/dev/null; then
      tm_l=${f##*/}
      tm_l=${tm_l%.plist}
      if ! tm_svc=$(bound_step 30 launchctl print "system/$tm_l" 2>/dev/null); then
        tm_skip="${tm_skip:+$tm_skip; }launchd holds no system/$tm_l"
      elif printf '%s\n' "$tm_svc" | grep -qx "	state = running" &&
        printf '%s\n' "$tm_svc" | grep -qxF "	program = $tm_keg"; then
        tm_label=$tm_l
        break
      else
        tm_skip="${tm_skip:+$tm_skip; }system/$tm_l is not running $tm_keg"
      fi
    elif [ -e "$f" ]; then
      tm_other=$f
    fi
  done
  if [ -z "$tm_label" ]; then
    # A plist that names a Cellar path or another binary is no service
    # this restarts; no plist at all is a machine with no brew service.
    if [ -n "$tm_skip" ]; then
      echo "  SKIP    tailscaled check: $tm_skip"
    elif [ -n "$tm_other" ]; then
      echo "  SKIP    tailscaled check: $tm_other runs no $tm_keg"
    fi
    return 0
  fi
  # The socket is the one the running service was started with (sd:9282
  # lane review): its arguments name it as -socket or --socket, with = or
  # as the next argument, as Go's flag package takes it; with none named,
  # tailscaled's default. A flag with no value is a socket this cannot
  # read, so nothing is probed or restarted.
  tm_sock=$(printf '%s\n' "$tm_svc" | awk '
    /^\targuments = [{]$/ { inside = 1; next }
    inside && /^\t[}]$/ { exit }
    inside { sub(/^\t\t/, ""); arg[++n] = $0 }
    END {
      s = "/var/run/tailscaled.socket"
      for (i = 1; i <= n; i++) {
        if (arg[i] ~ /^--?socket=/) { s = arg[i]; sub(/^--?socket=/, "", s) }
        else if (arg[i] ~ /^--?socket$/) s = (i < n) ? arg[++i] : ""
      }
      print s
    }')
  if [ -z "$tm_sock" ]; then
    echo "  SKIP    tailscaled check: system/$tm_label names a socket this cannot read"
    return 0
  fi
  tailscale_daemon_versions
  if [ -z "$tm_cli" ] || [ -z "$tm_dmn" ]; then
    # FAILED, a drift word: a probe that failed checked nothing (sd:9282),
    # and a failure: the run must not stay green (sd:9282 round 1).
    note_failure "tailscaled version unknown: tailscale version --daemon gave no answer" 1
    return 1
  fi
  if [ "$tm_cli" = "$tm_dmn" ]; then
    echo "  ok      tailscaled $tm_dmn matches its binary"
    return 0
  fi
  echo "  DIFFERS tailscaled runs $tm_dmn, its binary is $tm_cli"
  # A drop-in installed before the kickstart lines allows only the root
  # brew restart: until it is reinstalled, that line restarts the daemon,
  # and says so (sd:13549 review). The listing, read once here, picks
  # one restart; sudo -n -l <command> would pass any (ALL) ALL command.
  tm_kick="/bin/launchctl kickstart -k system/$tm_label"
  tm_old="$tm_brew/bin/brew services restart tailscale"
  ds_list=$(bound_step 30 sudo -n -l 2>/dev/null) || ds_list=
  if ! ds_allows "$tm_kick" && ds_allows "$tm_old"; then
    run_ok bound_step 120 sudo -n "$tm_brew/bin/brew" services restart tailscale || return 1
    echo "  WARN    tailscaled restarted through the drop-in's old brew line; reinstall it from machine-setup-repairs.sudoers.example"
  else
    run_ok bound_step 120 sudo -n /bin/launchctl kickstart -k "system/$tm_label" || return 1
  fi
  [ "$APPLY" -eq 1 ] || return 0
  # A restart that did not take must say so, not repeat silently each
  # night (lane review). The binary's version is the one from before:
  # a CLI that does not answer clears tm_cli (sd:9282 round 1).
  # Both waits below take TM_WAIT probes a second apart: a restart that
  # takes longer than the backend wait failed where that wait warned
  # (sd:9348).
  tm_want=$tm_cli
  for _ in $TM_WAIT; do
    tailscale_daemon_versions
    # An empty answer is a daemon still down, never a match.
    if [ -n "$tm_dmn" ] && [ "$tm_want" = "$tm_dmn" ]; then
      echo "  ok      tailscaled restarted on $tm_dmn"
      # It answers its version before its backend runs, and the sd
      # stage's `tailscale status` then SKIPs the serve routes (sd:9282).
      # `status` exits 0 while BackendState is still Starting, so only
      # Running is up (sd:9348). A backend still down after the wait
      # (logged out, say) is that stage's SKIP, not a failed restart; a
      # WARN says so here.
      for _ in $TM_WAIT; do
        bound_step 30 "$tm_brew/opt/tailscale/bin/tailscale" \
          --socket="$tm_sock" status --json 2>/dev/null |
          grep -q '"BackendState": *"Running"' && return 0
        sleep 1
      done
      echo "  WARN    tailscaled backend not running 10 s after the restart; the sd stage skips its serve checks"
      return 0
    fi
    sleep 1
  done
  note_failure "tailscaled still runs ${tm_dmn:-an unknown version} after the restart, not $tm_want" 1
  return 1
}

# The probes a restart check takes, a second apart: 10 s.
TM_WAIT="1 2 3 4 5 6 7 8 9 10"

# Sets tm_cli and tm_dmn from the formula's own CLI: another tailscale
# earlier on PATH can match the stale daemon (sd:9245 lane review). The
# socket is the brew service's, tm_sock: by default the CLI may ask the
# app's.
tailscale_daemon_versions() {
  tm_out=$(bound_step 30 "$tm_brew/opt/tailscale/bin/tailscale" \
    --socket="$tm_sock" \
    version --daemon 2>/dev/null) || tm_out=
  tm_cli=$(printf '%s\n' "$tm_out" | sed -n 's/^ *long version: //p')
  tm_dmn=$(printf '%s\n' "$tm_out" | sed -n 's/^Daemon: //p')
}

# True when the profile runs Tailscale as the tailscale-app cask, not the
# brew formula (sd:6475).
tailscale_runs_app() {
  ! manifest brew | sed 's|.*/||' | grep -qx tailscale &&
    manifest cask | grep -qx tailscale-app
}

# The tailscale-app cask ships no CLI, and sd-db, repo-sync.sh and this
# script call `tailscale` from PATH (sd:6554). A wrapper goes in
# ~/.local/bin, first on JOB_PATH and the login PATH: through a symlink the
# app dies, its bundle identifier unknown (sd:6583). The wrapper is the
# user's own file, so no sudo; mv reported a link root-owned because it
# stats the app binary behind it. The formula's own CLI replaces it.
tailscale_cli_link() {
  tl_link="$HOME/.local/bin/tailscale"
  tl_app="$APPLICATIONS_DIR/Tailscale.app/Contents/MacOS/Tailscale"
  tl_exec="exec \"$tl_app\" \"\$@\""
  tl_ours=0 tl_stale=0
  if [ -L "$tl_link" ]; then
    [ "$(readlink "$tl_link")" != "$tl_app" ] || tl_stale=1
  elif [ -f "$tl_link" ] &&
       [ "$(cat "$tl_link")" = "$(printf '#!/bin/sh\n%s' "$tl_exec")" ]; then
    # Only the whole wrapper this writes is ours: one with the operator's
    # own lines around the exec line stays theirs, never deleted.
    tl_ours=1
  fi
  if tailscale_runs_app; then
    if [ "$tl_ours" -eq 1 ]; then
      echo "  ok      tailscale CLI wrapper $tl_link"
    elif [ "$tl_stale" -eq 0 ] && { [ -e "$tl_link" ] || [ -L "$tl_link" ]; }; then
      echo "  DIFFERS $tl_link is not a wrapper for $tl_app; move it aside"
    else
      if [ "$tl_stale" -eq 1 ]; then
        echo "  STALE   tailscale CLI link $tl_link; the app dies through a symlink, so a wrapper replaces it"
      else
        echo "  MISSING tailscale CLI wrapper $tl_link: $tl_exec"
      fi
      # rm first: a write through the old symlink would land in the app.
      run sh -c 'mkdir -p "${1%/*}" && rm -f "$1" &&
        printf "#!/bin/sh\n%s\n" "$2" > "$1" && chmod 755 "$1"' sh "$tl_link" "$tl_exec"
    fi
  elif [ "$tl_ours" -eq 1 ] || [ "$tl_stale" -eq 1 ]; then
    echo "  EXTRA   tailscale CLI wrapper $tl_link; the profile runs no tailscale-app cask"
    run rm "$tl_link"
  fi
}

# Tools from an upstream GitHub release archive, for a machine where brew
# builds them from source (sd:4853). A .release line is
# `<bins> <owner/repo> <asset> [<tag>]`: <bins> a comma list of the
# executables to take from the archive, the first naming the entry; <asset>
# the archive's name, where {version} is the tag less a leading v and {tag}
# the tag, or a bare executable's name when <bins> names one bin (herdr
# publishes one, sd:6439); <tag> pins the entry, and the upgrade sweep moves only unpinned
# ones. An entry is ok when each bin is in RELEASE_BIN and its record names
# its tag, owner/repo and asset. A record an older version wrote holds the
# tag alone, so that entry reinstalls once (sd:4916).
stage_release() {
  echo "== release"
  rel=$(manifest release)
  if [ -z "$rel" ]; then
    echo "  no release tools in this profile"
    return 0
  fi
  printf '%s\n' "$rel" | release_conflicts | while read -r rs_bin rs_n rs_lines; do
    note_failure "release: $rs_n lines take $rs_bin ($rs_lines); keep one, with a !<name> line in the profile's .release for common's; none installs until then" 1
  done
  rs_bad=$(printf '%s\n' "$rel" | release_conflicts names)
  printf '%s\n' "$rel" | while IFS= read -r line; do
    if ! release_parse "$line"; then
      note_failure "release: cannot read the line '$line' (want <bins> <owner/repo> <asset .tar.gz|.tgz|.zip, or a bare executable for one bin> [<tag>])" 1
      continue
    fi
    ! printf '%s\n' "$rs_bad" | grep -qxF "$rl_name" || continue
    read -r rs_have rs_src <<EOF
$(release_record "$rl_name")
EOF
    rs_gone=$(release_missing_bins "$rl_bins")
    if [ -n "$rs_gone" ]; then
      echo "  MISSING release $rl_name (no $rs_gone in $RELEASE_BIN)"
    elif [ -z "$rs_have" ]; then
      echo "  MISSING release $rl_name (no tag recorded)"
    elif [ -n "$rl_tag" ] && [ "$rs_have" != "$rl_tag" ]; then
      echo "  DIFFERS release $rl_name $rs_have, pinned $rl_tag"
    elif [ "$rs_src" != "$rl_repo $rl_asset" ]; then
      echo "  DIFFERS release $rl_name $rs_have from ${rs_src:-no recorded source}, now $rl_repo $rl_asset"
    else
      echo "  ok      release $rl_name $rs_have"
      continue
    fi
    run release_install "$rl_name" "$rl_bins" "$rl_repo" "$rl_asset" "$rl_tag"
  done
}

# Each bin that two or more .release lines on stdin take, as
# `<bin> <count> '<line>' and '<line>'...`; with `names`, the entry name of
# each such line, once. Such lines write one bin, and lines of one name read
# one record, so each run would install one over the other. Neither may be
# taken for the profile's choice: the stage and the sweep act on none of
# them, and the bins and record already there stay (sd:4942).
release_conflicts() { # [names]
  awk -v q="'" -v names="${1:-}" '
    { first[NR] = $1; sub(/,.*/, "", first[NR]); nb = split($1, b, ",")
      for (j = 1; j <= nb; j++) {
        if (own[NR, b[j]]++) continue
        if (!(b[j] in c)) o[++k] = b[j]
        c[b[j]]++; l[b[j]] = (c[b[j]] > 1 ? l[b[j]] " and " : "") q $0 q; bins[NR] = bins[NR] " " b[j]
      } }
    END {
      if (names == "") { for (i = 1; i <= k; i++) if (c[o[i]] > 1) print o[i], c[o[i]], l[o[i]]; exit }
      for (r = 1; r <= NR; r++) { nb = split(bins[r], b, " ")
        for (j = 1; j <= nb; j++) if (c[b[j]] > 1) { if (!seen[first[r]]++) print first[r]; break } }
    }'
}

# Splits one .release line into rl_bins, rl_repo, rl_asset, rl_tag and
# rl_name, or fails on a line of another shape. Each part lands in a path, a
# URL or a sed replacement, so each keeps to characters those take as written.
release_parse() { # line
  rl_tag=""; rl_extra=""
  read -r rl_bins rl_repo rl_asset rl_tag rl_extra <<EOF
$1
EOF
  rl_name=${rl_bins%%,*}
  [ -n "$rl_asset" ] && [ -z "$rl_extra" ] || return 1
  case ",$rl_bins," in *,,*|*,.,*|*,..,*|*[!A-Za-z0-9._,-]*) return 1 ;; esac
  case "$rl_repo" in */*/*|/*|*/|.*|*/.*|*[!A-Za-z0-9._/-]*) return 1 ;; ?*/?*) ;; *) return 1 ;; esac
  case "$rl_asset" in
    *[!A-Za-z0-9._{}+-]*) return 1 ;;
    *.tar.gz|*.tgz|*.zip) ;;
    *) case "$rl_bins" in *,*) return 1 ;; esac ;;  # a bare executable is one bin
  esac
  [ -z "$rl_tag" ] || release_tag_ok "$rl_tag"
}

release_tag_ok() { # tag
  case "$1" in ''|.|..|*[!A-Za-z0-9._+-]*) return 1 ;; esac
}

# The record of an entry, `<tag> <owner/repo> <asset>`, or nothing.
release_record() { # name
  cat "$RELEASE_STATE/$1.tag" 2>/dev/null || :
}

# The bins of a comma list that are not an executable file in RELEASE_BIN.
release_missing_bins() { # bins
  for rb_b in $(printf '%s\n' "$1" | tr ',' ' '); do
    [ -f "$RELEASE_BIN/$rb_b" ] && [ -x "$RELEASE_BIN/$rb_b" ] || printf '%s\n' "$rb_b"
  done | tr '\n' ' ' | sed 's/ $//'
}

# The tag GitHub's latest-release redirect names. An answer that names no
# release tag is unknown, not a tag, and fails. A failed read is tried
# three times, 15 s apart: the network times out for a while after wake
# (sd:8764).
release_latest() { # owner/repo
  for rlt_try in 1 2 3; do
    rlt_url=$(curl -fsS --max-time 30 -o /dev/null -w '%{redirect_url}' "$RELEASE_BASE/$1/releases/latest" </dev/null) && break
    [ "$rlt_try" -lt 3 ] || return 1
    sleep 15
  done
  case "$rlt_url" in */releases/tag/?*) ;; *) return 1 ;; esac
  rlt_tag=${rlt_url##*/releases/tag/}
  release_tag_ok "$rlt_tag" || return 1
  printf '%s\n' "$rlt_tag"
}

# Installs an entry's bins at TAG, else at the latest tag, then records the
# tag, owner/repo and asset. Run through run_ok or a condition, where set -e is off, so each step
# checks its own result. No bin moves into RELEASE_BIN before every bin is
# found and copied beside its place; the old record goes before the first
# move and the new one comes last, so a run that stops between them leaves
# the entry MISSING for the next run.
release_install() { # name, bins, owner/repo, asset, [tag]
  ri_tag=$5
  if [ -z "$ri_tag" ] && ! ri_tag=$(release_latest "$3"); then
    echo "  release $1: no latest release tag at $RELEASE_BASE/$3/releases/latest"
    return 1
  fi
  ri_tmp=$(mktemp -d) || return 1
  ri_rc=0
  release_fetch "$1" "$2" "$3" "$4" "$ri_tag" || ri_rc=$?
  rm -rf "$ri_tmp"
  return "$ri_rc"
}

release_fetch() { # name, bins, owner/repo, asset, tag (into $ri_tmp)
  rf_asset=$(printf '%s\n' "$4" | sed -e "s/{version}/${5#v}/g" -e "s/{tag}/$5/g")
  rf_url="$RELEASE_BASE/$3/releases/download/$5/$rf_asset"
  if ! curl -fsSL --max-time 600 -o "$ri_tmp/$rf_asset" "$rf_url" </dev/null; then
    echo "  release $1: cannot download $rf_url"
    return 1
  fi
  # A checksum file that is not there is a release that publishes none; one
  # that could not be read is unknown, and installs nothing.
  if ! rf_code=$(curl -sSL --max-time 60 -o "$ri_tmp/sum" -w '%{http_code}' "$rf_url.sha256" </dev/null); then
    echo "  release $1: cannot read $rf_url.sha256; not installed"
    return 1
  fi
  case "$rf_code" in
    200)
      rf_want=$(awk 'NR == 1 { print tolower($1) }' "$ri_tmp/sum")
      rf_have=$(shasum -a 256 "$ri_tmp/$rf_asset" | awk '{ print $1 }')
      if [ "${#rf_want}" -ne 64 ] || [ "$rf_want" != "$rf_have" ]; then
        echo "  release $1: checksum mismatch for $rf_asset (got $rf_have, published ${rf_want:-nothing}); not installed"
        return 1
      fi ;;
    404) echo "  release $1: no checksum published for $rf_asset; not verified" ;;
    *)
      echo "  release $1: $rf_url.sha256 answered $rf_code; not installed"
      return 1 ;;
  esac
  mkdir "$ri_tmp/x" || return 1
  case "$rf_asset" in
    *.zip)
      if command -v unzip >/dev/null 2>&1; then
        unzip -q "$ri_tmp/$rf_asset" -d "$ri_tmp/x" </dev/null
      else
        ditto -x -k "$ri_tmp/$rf_asset" "$ri_tmp/x"
      fi ;;
    *.tar.gz|*.tgz) tar -xzf "$ri_tmp/$rf_asset" -C "$ri_tmp/x" ;;
    *) cp "$ri_tmp/$rf_asset" "$ri_tmp/x/$2" && chmod 755 "$ri_tmp/x/$2" ;;
  esac || { echo "  release $1: cannot unpack $rf_asset"; return 1; }
  rf_bins=$(printf '%s\n' "$2" | tr ',' ' ')
  for rf_b in $rf_bins; do
    find "$ri_tmp/x" -type f -name "$rf_b" -perm -100 > "$ri_tmp/path.$rf_b" || return 1
    rf_n=$(grep -c '^' "$ri_tmp/path.$rf_b" || :)
    if [ "$rf_n" -ne 1 ]; then
      echo "  release $1: $rf_asset holds $rf_n executable file(s) named $rf_b; want 1"
      return 1
    fi
    if [ -d "$RELEASE_BIN/$rf_b" ]; then
      echo "  release $1: $RELEASE_BIN/$rf_b is a folder; not replaced"
      return 1
    fi
  done
  mkdir -p "$RELEASE_BIN" || return 1
  # A copy an interrupted run left beside its place goes first.
  for rf_b in $rf_bins; do
    rm -f "$RELEASE_BIN/.$rf_b.release."*
    if ! cp "$(cat "$ri_tmp/path.$rf_b")" "$RELEASE_BIN/.$rf_b.release.$$" \
        || ! chmod 755 "$RELEASE_BIN/.$rf_b.release.$$"; then
      for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
      echo "  release $1: cannot copy $rf_b into $RELEASE_BIN"
      return 1
    fi
  done
  # The record goes before the first bin moves: a run that stops between two
  # moves, or before the record, leaves the entry MISSING, never ok over a
  # mix of two tags' bins, pinned or not (sd:4853, lane round 1).
  if ! rm -f "$RELEASE_STATE/$1.tag"; then
    for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
    echo "  release $1: cannot remove its tag record; nothing moved"
    return 1
  fi
  for rf_b in $rf_bins; do
    if ! mv -f "$RELEASE_BIN/.$rf_b.release.$$" "$RELEASE_BIN/$rf_b"; then
      for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
      echo "  release $1: cannot move $rf_b into place; no tag recorded"
      return 1
    fi
  done
  { mkdir -p "$RELEASE_STATE" && printf '%s %s %s\n' "$5" "$3" "$4" > "$RELEASE_STATE/$1.tag.new" \
      && mv -f "$RELEASE_STATE/$1.tag.new" "$RELEASE_STATE/$1.tag"; } || return 1
  echo "  installed release $1 $5"
}

# The profile the upgrade sweep reads the .release entries of: resolved as
# doctor does, without load_profile's exit, so a machine with no usable
# profile still gets its brew and App Store sweep.
release_profile() {
  [ -d "$PROFILE_DIR" ] || return 1
  doctor_profile
  [ -n "$PROFILE" ] && known_profiles | grep -qxF "$PROFILE"
}

# Each unpinned entry whose latest tag is not the one recorded, as
# `<name> <recorded> <latest> <line>`, and each whose latest tag could not be
# read, or whose line could not be, as `<name> unknown`; then fails when
# there was one of those. A here-document, not a pipe, so $rlo_rc survives.
release_outdated() {
  release_profile || return 0
  rlo_rc=0
  rlo_rel=$(manifest release)
  [ -n "$rlo_rel" ] || return 0
  rlo_bad=$(printf '%s\n' "$rlo_rel" | release_conflicts names)
  for rlo_name in $rlo_bad; do
    printf '%s unknown\n' "$rlo_name"; rlo_rc=1
  done
  while IFS= read -r rlo_line; do
    if ! release_parse "$rlo_line"; then
      printf '%s unknown\n' "${rlo_line%%[[:space:]]*}"; rlo_rc=1; continue
    fi
    ! printf '%s\n' "$rlo_bad" | grep -qxF "$rl_name" || continue
    [ -z "$rl_tag" ] || continue
    if ! rlo_new=$(release_latest "$rl_repo"); then
      printf '%s unknown\n' "$rl_name"; rlo_rc=1; continue
    fi
    rlo_have=$(release_record "$rl_name")
    rlo_have=${rlo_have%% *}
    [ "$rlo_new" = "$rlo_have" ] || printf '%s %s %s %s\n' "$rl_name" "${rlo_have:-none}" "$rlo_new" "$rlo_line"
  done <<EOF
$rlo_rel
EOF
  return "$rlo_rc"
}

# The names of the unpinned .release entries, space-separated; nothing read
# from the network.
release_unpinned() {
  release_profile || return 0
  manifest release | while IFS= read -r ru_line; do
    if release_parse "$ru_line"; then
      [ -n "$rl_tag" ] || printf '%s\n' "$rl_name"
    fi
  done | tr '\n' ' ' | sed 's/ $//'
}

# The upgrade sweep's .release half: each unpinned entry moves to its latest
# tag. Adds `release <name>` to $failed for a tag it could not read or install.
# A dry run reads no tag, as the brew half reads nothing: it names the
# entries it would check.
release_sweep() {
  if [ "$APPLY" -ne 1 ]; then
    rsw=$(release_unpinned)
    [ -z "$rsw" ] || echo "  [dry-run] release: check the latest tag of $rsw"
    return 0
  fi
  rsw=$(release_outdated) || :
  [ -n "$rsw" ] || return 0
  while read -r rsw_name rsw_old rsw_new rsw_line; do
    if [ "$rsw_old" = unknown ]; then
      echo "  FAILED  release $rsw_name: no latest release tag, a line of another shape, or a bin another line takes too"
      failed="$failed, release $rsw_name"
    elif release_parse "$rsw_line" \
        && release_install "$rl_name" "$rl_bins" "$rl_repo" "$rl_asset" "$rsw_new" </dev/null; then
      echo "  upgraded release $rsw_name $rsw_old -> $rsw_new"
    else
      failed="$failed, release $rsw_name"
    fi
  done <<EOF
$rsw
EOF
}

# Converge the login shell from macOS's default zsh to Homebrew bash. The
# repo's interactive tooling is bash-first (local-cswap, cron-jobs' `local`),
# and /bin/bash is the frozen 3.2 from 2007, so the shell worth converging to
# is brew's. Runs as part of setup and stands alone afterwards:
# `machine-setup.sh update shell --apply`.
#
# Ordered directly after stage_brew on purpose — it needs brew — but does not
# assume brew succeeded: a fresh macOS has no Homebrew at all, so this stage
# ensures it (PATH first, then the official installer) rather than telling the
# user to come back later. Paths come from `brew --prefix` — /opt/homebrew on
# Apple Silicon, /usr/local on Intel; hardcoding one already burned doctor's
# login-shell check once (see cmd_doctor).
#
# Switching the login shell does NOT orphan the credential layer: brew bash
# reads ~/.bash_profile, which sources ~/.config/shell/env.sh, same as
# ~/.zshenv does for zsh. The stage verifies that loader line instead of
# assuming it, since ~/.bash_profile is machine-local (never captured).
stage_shell() {
  echo "== shell"

  # brew may be installed but not on PATH yet (fresh machine, this stage before
  # any shell rc exists) — the prefix per architecture is fixed, so look there
  # before concluding it is absent.
  if ! command -v brew >/dev/null 2>&1; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      if [ -x "$b" ]; then
        eval "$(bound_step 60 "$b" shellenv)"
        break
      fi
    done
  fi
  if ! command -v brew >/dev/null 2>&1; then
    # NONINTERACTIVE skips the installer's confirmation prompt; it still
    # needs sudo internally, so on a no-admin machine this fails and the
    # stage reports MISSING rather than half-converting.
    # shellcheck disable=SC2016 # the inner bash expands it
    run bound_step 1800 /bin/bash -c 'NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL --max-time 300 https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      [ -x "$b" ] && eval "$(bound_step 60 "$b" shellenv)" && break
    done
  fi
  if ! command -v brew >/dev/null 2>&1; then
    echo "  brew MISSING — install failed or dry run; https://brew.sh, then re-run: $(basename "$SELF") update shell --apply"
    return 0
  fi
  echo "  ok      brew present ($(command -v brew))"

  BREW_BASH="$(bound_step 60 brew --prefix)/bin/bash"
  if [ -x "$BREW_BASH" ]; then
    echo "  ok      brew bash installed ($BREW_BASH)"
  else
    echo "  MISSING brew bash ($BREW_BASH)"
    run bound_step 1800 brew install bash
    if [ "$APPLY" -eq 1 ] && [ ! -x "$BREW_BASH" ]; then
      echo "  FAIL    brew install bash did not produce $BREW_BASH"
      return 0
    fi
  fi

  # chsh refuses a shell not listed in /etc/shells, and that file is
  # root-owned — the one genuinely privileged step here, so it rides the
  # DEFER machinery like every other sudo action.
  if grep -qx "$BREW_BASH" /etc/shells 2>/dev/null; then
    echo "  ok      $BREW_BASH in /etc/shells"
  else
    echo "  MISSING $BREW_BASH in /etc/shells"
    # The command, not "add it to /etc/shells": a deferred line is printed
    # for the operator to paste, and the MISSING line above is the why
    # (sd:8609).
    sudo_run "sudo sh -c 'echo $BREW_BASH >> /etc/shells'" sh -c "echo $BREW_BASH >> /etc/shells"
  fi

  # dscl, not $SHELL: $SHELL is what this process inherited, which after a
  # chsh in the same run is exactly the stale value.
  me="$(id -un)"
  current="$(dscl . -read "$DS_USERS/$me" UserShell 2>/dev/null | awk '{print $2}')"
  if [ "$current" = "$BREW_BASH" ]; then
    echo "  ok      login shell is brew bash"
  else
    echo "  DIFFERS login shell is ${current:-unset} — want $BREW_BASH"
    # sudo chsh rather than bare chsh: chsh for one's own account prompts
    # for the account password interactively, which no unattended run can
    # answer; sudo (cached or NOPASSWD) makes it non-interactive, and on a
    # no-sudo machine it defers visibly instead of hanging on a prompt.
    # The DIFFERS line above carries the from and to, so the deferred line
    # stays a command the operator can paste (sd:8609).
    sudo_run "sudo chsh -s $BREW_BASH $me" chsh -s "$BREW_BASH" "$me"
  fi

  if grep -q 'config/shell/env.sh' "$HOME/.bash_profile" 2>/dev/null; then
    echo "  ok      ~/.bash_profile loads ~/.config/shell/env.sh"
  else
    # ~/.bash_profile is machine-local (never captured), so converge it here
    # rather than just warning: without the loader a bash login shell sees
    # none of the credential layer.
    echo "  MISSING ~/.bash_profile loader for ~/.config/shell/env.sh"
    run sh -c "printf '%s\n' '[ -f \"\$HOME/.config/shell/env.sh\" ] && . \"\$HOME/.config/shell/env.sh\"' >> \"\$HOME/.bash_profile\""
  fi
}

stage_appstore() {
  echo "== appstore"
  # NOT named `want`/`have`: sh functions share globals, and `want` is the
  # stage filter do_stages is iterating on. Clobbering it made every later
  # stage execute even when a single stage was requested.
  apps=$(manifest mas)
  if [ -z "$apps" ]; then
    echo "  no App Store apps in this profile"
    return 0
  fi
  command -v mas >/dev/null 2>&1 || { echo "  mas MISSING (brew install mas)"; return 0; }

  # `mas list` prints "<id>  <name>  (<version>)"; compare on the id alone,
  # since names carry spaces and versions drift.
  # A listing mas could not give is unknown, not empty: read as empty, it
  # would try every install again, each up to its bound (sd:3536).
  if ! mas_listing=$(bound_step 300 mas list 2>/dev/null); then
    echo "  FAILED  mas list did not answer; App Store apps not checked"
    return 0
  fi
  installed_apps=$(printf '%s\n' "$mas_listing" | awk '{print $1}' | sort)
  # A beta or TestFlight build lists under id 0, so the id alone reads it as
  # missing. Its name still matches: "<id>  <name>  (<version>)", name trimmed.
  installed_names=$(printf '%s\n' "$mas_listing" \
    | sed -e 's/^[[:space:]]*[0-9][0-9]*[[:space:]]*//' -e 's/[[:space:]]*([^()]*)[[:space:]]*$//')
  echo "$apps" | while read -r line; do
    id=$(echo "$line" | awk '{print $1}')
    name=$(echo "$line" | cut -d' ' -f2-)
    case "$id" in
      ''|*[!0-9]*) echo "  SKIP    malformed entry: $line"; continue ;;
    esac
    if echo "$installed_apps" | grep -qx "$id"; then
      echo "  ok      $id $name"
    elif [ -n "$name" ] && printf '%s\n' "$installed_names" | grep -qxF "$name"; then
      echo "  ok      $id $name (installed under another id, such as a beta)"
    else
      # Said out loud, not left implicit in the `run` line. A dry run printed
      # only "[dry-run] mas install <id>", which `status` does not count, so a
      # missing App Store app added nothing to the drift number.
      echo "  MISSING $id $name"
      # `mas install` can need sudo, which a nightly run under launchd does
      # not have. A failure here used to end the loop and, under set -e, the
      # whole run: every later stage was skipped. Report it and go on.
      if ! try_run bound_step 1800 mas install "$id"; then
        echo "  FAILED  mas install $id $name — install it by hand"
      fi
    fi
  done
}

stage_bin() {
  echo "== bin"
  if [ -x "$ROOT/local-bin-links/bin-links.sh" ]; then
    # The profile's opt-in rows (jev), one line of words (sd:11296).
    bin_optional=$(manifest optional | tr '\n' ' ' | sed 's/ $//')
    if [ "$APPLY" -eq 1 ]; then
      # The pipe hides the tool's exit status; the braces keep it (sd:3543).
      { BIN_LINKS_OPTIONAL="$bin_optional" "$ROOT/local-bin-links/bin-links.sh" install \
          || note_failure "bin-links.sh install" "$?"; } | sed 's/^/  /'
    else
      # Not tagged [dry-run]: `status` is already read-only and reports what
      # IS, so tagging it as a would-be action misread as "would link these"
      # and hid the MISSING/DIFFERS states from the drift count.
      BIN_LINKS_OPTIONAL="$bin_optional" "$ROOT/local-bin-links/bin-links.sh" status | sed 's/^/  /'
    fi
  else
    echo "  local-bin-links missing from the repo"
  fi
  jev_profile_off
}

# Jev's kill switch file, as jev.py's flag_file finds it through jev.sh,
# which first loads Jev's tool config: a JEV_FLAG_FILE set there counts.
jev_flag_file() {
  (
    st_source_env jev >/dev/null 2>&1 || :
    echo "${JEV_FLAG_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/jev/enabled}"
  )
}

# Exit 0 when Jev's kill switch file reads off. Read the file, not `jev
# enabled`: that exits 3 when this shell lacks the key, which a later
# caller's env.sh supplies. The words are jev.py's FLAG_OFF.
jev_switched_off() {
  js_word=$(tr -d '[:space:]' 2>/dev/null < "$(jev_flag_file)" | tr '[:upper:]' '[:lower:]') || js_word=
  case $js_word in 0|off|false|no|disabled) return 0 ;; esac
  return 1
}

# Jev calls leave the machine, so it stays off unless the profile opts in.
# A removed link is not enough: notify.sh runs this checkout's jev.sh.
# So switch it off at Jev's own switch, which every caller reads
# (sd:11294). The bin stage and the satellite stage both call this:
# `update satellite` runs no bin stage. An opted-in machine keeps its
# switch: it is the operator's, as is a session's own JEV_ENABLED=1.
jev_profile_off() {
  optional_on jev && return 0
  [ -x "$ROOT/local-jev/jev.sh" ] || return 0
  jev_switched_off && return 0
  echo "  DIFFERS jev answers on this machine, and $PROFILE.optional does not name it"
  run "$ROOT/local-jev/jev.sh" off
}

stage_dotfiles() {
  echo "== dotfiles"
  # Scratch for dotfile_view; the record is a hash of what the stage judges,
  # so a session line written after install does not read as a local edit.
  view=$(mktemp)
  for f in $(dotfile_list); do
    src=$(dotfile_src "$f")
    dst="$HOME/$f"
    if [ -z "$src" ]; then
      echo "  --      $f not captured for $PROFILE yet"
    elif [ ! -e "$dst" ]; then
      # Said out loud, same lesson as the appstore stage: dry-run lines alone
      # are invisible to status's drift count.
      echo "  MISSING $f"
      # Entries may be nested (.ssh/config, .config/gh/config.yml), so the
      # parent directory may not exist on a fresh machine.
      if run_ok mkdir -p "$(dirname "$dst")" && copy_dotfile "$f" "$src" "$dst"; then
        record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
      fi
    elif cmp -s "$src" "$(dotfile_view "$f" "$dst" "$view")"; then
      record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
      # The content alone read ok after a chmod that failed past its copy
      # (sd:5940). find -perm is POSIX; a failed probe reads as wrong.
      # -H reads a symlink's target, the file cmp and chmod act on (sd:5960).
      mode=$(dotfile_mode "$f")
      if [ -n "$mode" ] && [ -z "$(find -H "$dst" -prune -perm "$mode" 2>/dev/null)" ]; then
        echo "  DIFFERS $f — mode is not $mode"
        run chmod "$mode" "$dst"
      else
        echo "  ok      $f"
      fi
    else
      # The machine file still being what we installed means nobody here
      # touched it, so the repo is what moved.
      if matches_record "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"; then
          echo "  STALE   $f — untouched here, repo moved ahead"
          if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
            record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
          fi
      elif has_record "dotfiles/$f"; then
          if [ "$FORCE" -eq 1 ]; then
            echo "  DIFFERS $f — edited here; --force overwrites (backup kept)"
            if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
              record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
            fi
          else
            echo "  DIFFERS $f — edited here; keep it with 'capture --apply', discard it with --force"
          fi
      elif [ "$FORCE" -eq 1 ]; then
          echo "  DIFFERS $f — nothing recorded; --force overwrites (backup kept)"
          if run_ok backup_file "$dst" && copy_dotfile "$f" "$src" "$dst"; then
            record_hash "dotfiles/$f" "$(dotfile_view "$f" "$dst" "$view")"
          fi
      else
          echo "  DIFFERS $f — machine and repo disagree, nothing recorded says which moved; review, then 'capture --apply' or --force"
      fi
    fi
  done
  rm -f "$view"
  for f in $DOTFILES_DENY; do
    echo "  skip    $f (holds live credentials — never tracked)"
  done
}

# Does the live .env still honour every assignment its template defines?
#
# This used to be `cmp -s`, byte equality, and it could never hold. The
# template deliberately omits NTFY_TOPIC — that value doubles as the ntfy.sh
# secret and this template is committed — while the live .env must carry it.
# So the check was red whether the machine was right or wrong, including for
# the entire period EMAIL_FROM pointed at the wrong Google account. A check
# that reads the same in both states cannot detect anything; that drift is
# precisely what it existed to catch.
#
# Keys the template does not mention are ignored: carrying a secret the
# template refuses to hold is the normal, intended state. Values ARE compared,
# because a template default silently replaced on the machine is the case worth
# a human look. Prints the offending key names, never their values.
env_template_diff() {
  _src=$1; _dst=$2; _bad=""
  while IFS= read -r _line || [ -n "$_line" ]; do
    case "$_line" in *=*) ;; *) continue ;; esac
    _k=${_line%%=*}
    _k=$(printf '%s' "$_k" | tr -d '[:space:]')
    case "$_k" in ''|\#*) continue ;; esac
    _want=${_line#*=}
    _have=$(sed -n "s/^[[:space:]]*$_k=//p" "$_dst" 2>/dev/null | head -1)
    if [ "$_have" != "$_want" ]; then _bad="$_bad $_k"; fi
  done < "$_src"
  [ -z "$_bad" ] && return 0
  printf '%s' "${_bad# }"
  return 1
}

# The live .env a repository folder's tool reads: the tool's config folder
# ($SYSTEM_TOOLS_CONFIG/<folder minus local->/.env), or the folder's own .env
# where an older checkout still keeps one and the config file does not exist.
live_env() {
  le="$SYSTEM_TOOLS_CONFIG/${1#local-}/.env"
  if [ ! -f "$le" ] && [ -f "$ROOT/$1/.env" ]; then
    le="$ROOT/$1/.env"
  fi
  echo "$le"
}

# Appends each key's template line to the live file, after one backup. Run
# under `if`, where set -e is off, so each step returns its own failure.
env_append() { # src, dst, key...
  ea_src=$1
  ea_dst=$2
  shift 2
  backup_file "$ea_dst" || return
  # One sed, no pipe: a pipe into head reported head's status, so a failed
  # read of the template counted as an append.
  for k in "$@"; do
    sed -n "/^[[:space:]]*$k=/{s/^[[:space:]]*//p;q;}" "$ea_src" >> "$ea_dst" || return
  done
}

# Tool .env files, seeded from the templates in envs/. Always 0600: they sit
# exactly where a secret would go, and the .env is what every tool here reads
# first.
stage_envs() {
  echo "== envs"
  for f in $ENVS; do
    src=$(env_src "$f")
    dst=$(live_env "$f")
    if [ -z "$src" ]; then
      # Which values refused the example, not just "no template" (sd:8609
      # review): a template is right there, and the operator cannot see why
      # it was passed over. doctor's envs listing names the folder too.
      se_keys=""
      [ ! -f "$ROOT/$f/.env.example" ] ||
        se_keys=$(env_placeholder_keys "$ROOT/$f/.env.example" | tr '\n' ' ')
      if [ -n "$se_keys" ]; then
        echo "  --      $f/.env no template for $PROFILE, and $f/.env.example is not one: placeholder value(s) for ${se_keys% }"
      else
        echo "  --      $f/.env no template for $PROFILE"
      fi
    elif [ ! -d "$ROOT/$f" ]; then
      echo "  --      $f/ not in this repo"
    elif [ ! -e "$dst" ]; then
      echo "  MISSING $dst"
      # install -m 600: the file holds credentials, so it is never readable
      # by others, not even between a copy and a chmod. Recorded only once
      # it is in place; a failed step leaves it MISSING for the next run.
      if run_ok mkdir -p "$(dirname "$dst")" && run_ok install -m 600 "$src" "$dst"; then
        record_hash "envs/$f" "$src"
      fi
    elif bad=$(env_template_diff "$src" "$dst"); then
      echo "  ok      $f/.env"
      record_hash "envs/$f" "$src"
    else
      # This one cannot be a copy. A live .env holds credentials the committed
      # template deliberately omits, so overwriting it destroys them — the
      # recorded hash is of the TEMPLATE, and "repo moved" means the template
      # changed since this machine last agreed with it. The only safe repair is
      # to add keys the live file lacks; a key it already has keeps its value,
      # whatever the template now says.
      if ! has_record "envs/$f"; then
        echo "  DIFFERS $f/.env — differs from template at:$(printf ' %s' "$bad") (nothing recorded says which moved)"
      elif matches_record "envs/$f" "$src"; then
        # Template unchanged since this machine agreed with it, so the live
        # file is what differs — a filled-in value, or an edit. Left alone.
        echo "  DIFFERS $f/.env — differs from template at:$(printf ' %s' "$bad")"
      else
        missing=""
        for k in $bad; do
          grep -q "^[[:space:]]*$k=" "$dst" || missing="$missing $k"
        done
        if [ -n "$missing" ]; then
          echo "  STALE   $f/.env — template added:$missing"
          if [ "$APPLY" -eq 1 ]; then
            # Recorded only when every key went in: the record is what tells
            # the next run the repo moved, so a failed append retries.
            # shellcheck disable=SC2086 # a space-separated key list
            if env_append "$src" "$dst" $missing; then
              echo "          appended from the template; fill in any placeholder"
              record_hash "envs/$f" "$src"
            else
              note_failure "append$missing to $dst" "$?"
            fi
          else
            printf '  [dry-run] append%s to %s\n' "$missing" "$dst"
          fi
        else
          echo "  STALE   $f/.env — template changed values this machine overrides:$(printf ' %s' "$bad")"
          echo "          left alone; a live value outranks a template default"
          record_hash "envs/$f" "$src"
        fi
      fi
    fi
  done
}

# The shared agent system prompt, distributed into every coding agent's global
# instructions file. Delegates: local-agent-prompt owns the marker handling and
# knows which file each tool actually reads.
stage_prompts() {
  echo "== prompts"
  if [ -x "$ROOT/local-agent-prompt/agent-prompt.sh" ]; then
    if [ "$APPLY" -eq 1 ]; then
      # The pipe hides the tool's exit status; the braces keep it (sd:3543).
      # Exit 2: blocks edited in place were left alone and every other
      # target written (sd:7845). Each waits for a person, as an in-place
      # dotfile does, and status asks for attention for its DIFFERS line
      # (sd:6730). Any other exit is a failure; output cannot tell, as a
      # target's read error goes to stderr only.
      ap_rc=0
      ap_out=$("$ROOT/local-agent-prompt/agent-prompt.sh" refresh --apply) || ap_rc=$?
      [ "$ap_rc" -eq 0 ] || [ "$ap_rc" -eq 2 ] ||
        ap_out="$ap_out
$(note_failure "agent-prompt.sh refresh --apply" "$ap_rc")"
      printf '%s\n' "$ap_out" | sed 's/^/  /'
    else
      "$ROOT/local-agent-prompt/agent-prompt.sh" status | sed 's/^/  /'
    fi
  else
    echo "  local-agent-prompt missing from the repo"
  fi
}

stage_repos() {
  echo "== repos"
  if [ -x "$ROOT/local-repo-sync/repo-sync.sh" ]; then
    if [ "$APPLY" -eq 1 ]; then
      # repo-sync-nightly pulls the fleet; a second pull here paged twice
      # and logged every diffstat (sd:8278). Sync only what check reports:
      # a missing checkout or a changed origin.
      rs_out=$("$ROOT/local-repo-sync/repo-sync.sh" check) || {
        printf '%s\n' "$rs_out" | sed 's/^/  /'
        # The pipe hides the tool's exit status; the braces keep it (sd:3543).
        { "$ROOT/local-repo-sync/repo-sync.sh" sync || note_failure "repo-sync.sh sync" "$?"; } | sed 's/^/  /'
        rs_out=
      }
      [ -z "$rs_out" ] || printf '%s\n' "$rs_out" | sed 's/^/  /'
    else
      # `check`, not `list`: list prints the configured fleet without looking
      # at disk, so it could not tell a missing checkout from a present one
      # and the stage sat outside the drift count. check is read-only and
      # touches no network — a repo that is merely behind still reports ok.
      "$ROOT/local-repo-sync/repo-sync.sh" check | sed 's/^/  /' || :
    fi
  else
    echo "  local-repo-sync missing from the repo"
  fi
  config_clone
  local_blocks
  work_identity
  leak_guards
  sys_plugin
}

# Commits in the work checkouts carry the work name and address (sd:13353).
# <config>/machine-setup/work.gitconfig holds that [user] block; each folder
# in MACHINE_SETUP_WORK_GITDIRS gets a global includeIf "gitdir:<folder>"
# naming it, and an include of that file for a folder no longer listed is
# removed. A checkout's own user.name or user.email shadows the include,
# so --apply drops one that differs, only once the include is in place.
# git matches by git directory, so the stage asks git for each checkout
# below the folder and each linked worktree, and writes only config below it. The global file is the tracked
# .gitconfig dotfile: 'capture --apply' keeps the new lines. Folders are
# space-separated, ~/-relative or absolute, and hold no space or newline.
work_identity() {
  wi_file="$SYSTEM_TOOLS_CONFIG/machine-setup/work.gitconfig"
  # shellcheck disable=SC2088 # a literal ~ for git to expand
  case $wi_file in
    "$HOME"/*) wi_path="~/${wi_file#"$HOME"/}" ;;
    *) wi_path=$wi_file ;;
  esac
  wi_list=
  for wi_dir in ${MACHINE_SETUP_WORK_GITDIRS:-}; do wi_list="$wi_list ${wi_dir%/}/"; done
  # Our includes for folders no longer listed: clearing the opt-in must
  # stop the identity, not only the checks (sd:13353 review).
  wi_inc=$(git config --global --get-regexp '^includeif\.gitdir:.*\.path$' </dev/null) || wi_inc=
  while IFS= read -r wi_row; do
    [ -n "$wi_row" ] || continue
    wi_k=${wi_row%% *}
    wi_v=${wi_row#* }
    [ "$wi_v" = "$wi_path" ] || [ "$wi_v" = "$wi_file" ] || continue
    wi_d=${wi_k#includeif.gitdir:}
    wi_d=${wi_d%.path}
    case " $wi_list " in *" $wi_d "*) continue ;; esac
    echo "  EXTRA   git includeIf gitdir:$wi_d -> $wi_v; the folder is not in MACHINE_SETUP_WORK_GITDIRS"
    run git config --global --fixed-value --unset-all "$wi_k" "$wi_v"
  done <<EOF
$wi_inc
EOF
  if [ -z "$wi_list" ]; then
    echo "  --      work git identity: MACHINE_SETUP_WORK_GITDIRS not set"
    return 0
  fi
  if [ ! -f "$wi_file" ]; then
    echo "  MISSING $wi_file: copy local-machine-setup/work.gitconfig.example there"
    return 0
  fi
  wi_email=$(git config -f "$wi_file" --get user.email </dev/null) || wi_email=
  wi_name=$(git config -f "$wi_file" --get user.name </dev/null) || wi_name=
  if [ -z "$wi_email" ] || [ -z "$wi_name" ]; then
    echo "  DIFFERS $wi_file sets no user.name or no user.email"
    return 0
  fi
  for wi_dir in $wi_list; do
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $wi_dir in
      "~/"*) wi_abs="$HOME/${wi_dir#\~/}" ;;
      /*) wi_abs=$wi_dir ;;
      *) echo "  DIFFERS work git folder $wi_dir is not ~/-relative or absolute"; continue ;;
    esac
    wi_key="includeIf.gitdir:$wi_dir.path"
    wi_have=$(git config --global --get-all "$wi_key" </dev/null) || wi_have=
    if printf '%s\n' "$wi_have" | grep -qxF -e "$wi_path" -e "$wi_file"; then
      wi_on=1
    else
      wi_on=0
      echo "  MISSING git includeIf gitdir:$wi_dir -> $wi_path"
      run_ok git config --global --add "$wi_key" "$wi_path" && [ "$APPLY" -eq 1 ] && wi_on=1
    fi
    wi_n=0
    wi_bad=0
    if ! wi_real=$(cd "$wi_abs" 2>/dev/null && pwd -P) || [ -z "$wi_real" ]; then
      echo "  --      work git folder $wi_dir is not on this machine"
      continue
    fi
    # git decides by the git directory, not by where the files sit, so
    # the stage asks git for each one (sd:13353 review). Candidates: every
    # .git below the folder, inside another checkout too, and each of
    # their linked worktrees, wherever those sit. A package a virtualenv
    # or node_modules vendors is no checkout of the operator's (sd:13475).
    wi_tops=$(find "$wi_abs" \( -name venv -o -name .venv -o -name node_modules \
      -o -name site-packages \) -prune -o -name .git -print -prune 2>/dev/null </dev/null) || :
    # Once each, by physical path: git names a worktree by that path. The
    # spelling below the folder comes first, so it is the one printed.
    wi_repos=$(printf '%s\n' "$wi_tops" | while IFS= read -r wi_repo; do
      [ -n "$wi_repo" ] || continue
      wi_repo=${wi_repo%/.git}
      printf '%s\n' "${wi_repo%/}"
      git -C "$wi_repo" worktree list --porcelain 2>/dev/null </dev/null | sed -n 's/^worktree //p'
    done | while IFS= read -r wi_repo; do
      wi_phys=$(cd "$wi_repo" 2>/dev/null && pwd -P) || continue
      printf '%s\t%s\n' "$wi_phys" "$wi_repo"
    done | awk -F '\t' '!seen[$1]++ {print $2}')
    while IFS= read -r wi_repo; do
      [ -n "$wi_repo" ] && [ -d "$wi_repo" ] || continue
      # The include applies when the git directory is below the folder;
      # --local writes the common directory's config, which a linked
      # worktree shares with its repository.
      wi_gd=$(git -C "$wi_repo" rev-parse --absolute-git-dir 2>/dev/null </dev/null) &&
        wi_gd=$(cd "$wi_gd" 2>/dev/null && pwd -P) &&
        wi_cd=$(cd "$wi_repo" && cd "$(git rev-parse --git-common-dir </dev/null)" 2>/dev/null && pwd -P) || {
        echo "  DIFFERS $wi_repo: git cannot read it as a checkout"
        wi_bad=1
        continue
      }
      case $wi_gd/ in
        "$wi_real"/*) ;;
        *) # Said only for a checkout that sits below the folder.
           case $(cd "$wi_repo" && pwd -P)/ in
             "$wi_real"/*) echo "  --      $wi_repo belongs to a repository outside $wi_dir; git applies no work identity there" ;;
           esac
           continue ;;
      esac
      wi_n=$((wi_n + 1))
      for wi_k in user.email user.name; do
        [ "$wi_k" = user.email ] && wi_want=$wi_email || wi_want=$wi_name
        # The value git would use and the scope it comes from. A worktree
        # value hides a local one, so --apply looks again after each unset.
        for wi_try in 1 2 3; do
          : "$wi_try"
          wi_row=$(git -C "$wi_repo" config --show-scope --get-all "$wi_k" </dev/null | tail -n 1) || wi_row=
          wi_scope=${wi_row%%	*}
          wi_got=${wi_row#*	}
          case $wi_scope in local|worktree) ;; *) break ;; esac
          [ "$wi_got" != "$wi_want" ] || break
          echo "  DIFFERS $wi_repo sets its own $wi_k, which shadows the work identity"
          wi_bad=1
          # The checkout's own identity goes only once the include stands:
          # without it the commit would fall back to the global identity.
          if [ "$APPLY" -eq 1 ] && [ "$wi_on" -eq 0 ]; then
            echo "  SKIP    $wi_repo keeps its $wi_k: the include was not written"
            break
          fi
          case $wi_cd/ in
            "$wi_real"/*) ;;
            *) echo "  SKIP    $wi_repo keeps its $wi_k: its config is outside $wi_dir"
               break ;;
          esac
          run_ok git -C "$wi_repo" config "--$wi_scope" --unset-all "$wi_k" && [ "$APPLY" -eq 1 ] || break
        done
        # Past the checkout's own values: with the include in place, what
        # is left must be the work identity (a later [user] block is not).
        case $wi_scope in local|worktree) continue ;; esac
        if [ "$wi_on" -eq 1 ] && [ "$wi_got" != "$wi_want" ]; then
          echo "  DIFFERS $wi_repo commits with $wi_k '$wi_got', not the work identity"
          wi_bad=1
        fi
      done
    done <<EOF
$wi_repos
EOF
    [ "$wi_bad" -eq 1 ] || echo "  ok      work git identity for $wi_n checkouts in $wi_dir"
  done
}

# This checkout as an sd plugin (sd:7352): local-cswap's sync reads
# sys.cswap_account through `sd config get`, which refuses a prefix no plugin
# registered. Registration lives in each machine's own config, hub and
# satellite alike, so this stage, which every profile runs, adds it. The main
# checkout, as leak_guards names it: a worktree's path dies with the worktree.
# sd stores the resolved path, so a row naming it resolved is ours too. A row
# for the prefix from another root is reported, never replaced: sd has no
# remove verb, and the operator picks the checkout. A failed list is SKIP,
# never MISSING.
sys_plugin() {
  . "$ROOT/lib/config.sh"
  if ! sp_main=$(st_main_checkout "$ROOT"); then
    echo "  SKIP    sys sd plugin: git cannot name the main checkout of $ROOT"
    return 0
  fi
  sp_prefix=$(sed -n 's/^ *"prefix": *"\([a-z0-9-]*\)".*/\1/p' "$sp_main/sd-plugin.json" 2>/dev/null | head -1)
  if [ -z "$sp_prefix" ]; then
    echo "  SKIP    sys sd plugin: $sp_main has no sd-plugin.json with a prefix"
    return 0
  fi
  sp_sd="$SD_PACK_ROOT/bin/sd"
  if [ ! -x "$sp_sd" ]; then
    echo "  SKIP    $sp_prefix sd plugin: no $sp_sd; the next run adds it once the pack is here"
    return 0
  fi
  sp_rc=0
  sp_rows=$(bound_step 60 "$sp_sd" plugin list 2>/dev/null) || sp_rc=$?
  if [ "$sp_rc" -ne 0 ]; then
    echo "  SKIP    $sp_prefix sd plugin: sd plugin list failed (exit $sp_rc); the next run asks again"
    return 0
  fi
  sp_real=$(cd "$sp_main" && pwd -P)
  sp_found=
  sp_other=
  # `<prefix>  <root>[  <detail>]`; `?` is an unreadable root's prefix.
  while IFS= read -r sp_row; do
    case $sp_row in *"  "*) ;; *) continue ;; esac
    sp_have=${sp_row%%  *}
    sp_root=${sp_row#*  }
    sp_root=${sp_root%%  *}
    if [ "$sp_root" = "$sp_main" ] || [ "$sp_root" = "$sp_real" ]; then
      sp_found=$sp_have
    elif [ "$sp_have" = "$sp_prefix" ]; then
      # Resolved for this prefix's rows alone: another root may sit on a
      # share that does not answer.
      if [ "$(cd "$sp_root" 2>/dev/null && pwd -P)" = "$sp_real" ]; then
        sp_found=$sp_have
      else
        sp_other=$sp_root
      fi
    fi
  done <<EOF
$sp_rows
EOF
  if [ "$sp_found" = "$sp_prefix" ]; then
    echo "  ok      $sp_prefix sd plugin from $sp_main"
  elif [ -n "$sp_found" ]; then
    echo "  DIFFERS $sp_prefix sd plugin: sd plugin list reads $sp_main as '$sp_found'; run \`sd plugin list\` to see why"
  elif [ -n "$sp_other" ]; then
    echo "  DIFFERS $sp_prefix sd plugin is registered from $sp_other, not $sp_main; remove that root from \`plugins\` in the pack's config.json, then rerun"
  else
    echo "  MISSING $sp_prefix sd plugin: $sp_main is not registered"
    run bound_step 60 "$sp_sd" plugin add "$sp_main"
  fi
}

# Whether GitHub serves a repository's refs to anyone: `public`, `private`,
# `offline` or `unknown <code>`. One unauthenticated request for the refs a
# clone reads first: -q skips ~/.curlrc and nothing sends a credential, so a
# private repository answers 401 (404 when gone). Any other answer is unknown,
# never private: a 403 is GitHub limiting the rate, not a verdict. `offline`
# is no connection at all, so the caller stops asking.
repo_visibility() { # owner/repo
  code=$(curl -q -s -L -o /dev/null -w '%{http_code}' --connect-timeout 3 --max-time 5 \
    "https://github.com/$1.git/info/refs?service=git-upload-pack" </dev/null) || :
  case $code in
    200) echo public ;;
    401|404) echo private ;;
    ''|000) echo offline ;;
    *) echo "unknown $code" ;;
  esac
}

# owner/repo for a remote on GitHub; nothing, and exit 1, for any other.
github_slug() { # remote url
  case $1 in
    git@github.com:*) s=${1#git@github.com:} ;;
    ssh://git@github.com/*) s=${1#ssh://git@github.com/} ;;
    https://github.com/*) s=${1#https://github.com/} ;;
    *) return 1 ;;
  esac
  s=${s%/}
  s=${s%.git}
  case $s in
    */*/*|/*|*/) return 1 ;;
    ?*/?*) printf '%s\n' "$s" ;;
    *) return 1 ;;
  esac
}

# lg_shape <file>: whether <file> has the shape leak-guard.sh install
# writes, for any guard path and verb: guard_wrote there, which decides
# what install replaces (sd:12929). An older shape heals as STALE.
lg_shape() {
  LC_ALL=C awk '
    NR == 1 && $0 != "#!/bin/sh" { bad = 1 }
    NR == 2 && $0 != "# installed by local-leak-guard" { bad = 1 }
    NR == 3 && $0 !~ /^exec sh \047[^\047]*\/local-leak-guard\/leak-guard\.sh\047 (hook|commit-hook) "\$@"$/ { bad = 1 }
    END { exit (bad || NR != 3) }' "$1" </dev/null
}

# local-leak-guard's pre-push and commit-msg hooks in each public managed
# repo checked out here (sd:3384, sd:12843); a private one stays without them. Only the exact hook
# `leak-guard.sh install` writes, executable, is ok: text
# that names the guard does not prove it runs (review round 1). A hook with
# leak-guard's MARKER that differs is STALE and rewritten whatever the
# visibility. A hook another tool wrote is never replaced: in a public repo
# it is DIFFERS for the operator to review. Only a repo without the guard asks
# GitHub, so status touches the network for those alone; a failed list or
# probe is SKIP, never "private".
leak_guards() {
  if [ ! -f "$ROOT/local-leak-guard/leak-guard.sh" ]; then
    echo "  SKIP    leak guard hooks: local-leak-guard missing from the repo"
    return 0
  fi
  # The main checkout's guard, as cmd_install resolves it: a linked worktree's
  # path fails every push once the worktree is removed (sd:3390).
  . "$ROOT/lib/config.sh"
  if ! main=$(st_main_checkout "$ROOT"); then
    echo "  SKIP    leak guard hooks: git cannot name the main checkout of $ROOT"
    return 0
  fi
  guard="$main/local-leak-guard/leak-guard.sh"
  if [ ! -f "$guard" ]; then
    echo "  SKIP    leak guard hooks: $guard is missing from the main checkout"
    return 0
  fi
  if ! rows=$("$SD_PACK_ROOT/bin/sd-db" repo list --managed 2>/dev/null </dev/null); then
    echo "  SKIP    leak guard hooks: sd-db repo list --managed failed"
    return 0
  fi
  offline=0
  # commit-msg runs the guard's commit-hook verb; a main checkout older than
  # that verb would refuse every commit, so expect pre-push alone (round 1).
  pairs=pre-push:hook
  if sh "$guard" help 2>/dev/null </dev/null | grep -qF 'leak-guard.sh commit-hook MSGFILE'; then
    pairs="$pairs commit-msg:commit-hook"
  fi
  # `sd-db: <path>  <remote>  ...`: two spaces between fields, and a path may
  # hold one.
  printf '%s\n' "$rows" | sed -n 's/^sd-db: //p' |
  while IFS= read -r row; do
    repo=${row%%  *}
    url=${row#*  }
    url=${url%%  *}
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $repo in
      "~/"*) dir="$HOME/${repo#\~/}" ;;
      *) dir=$repo ;;
    esac
    [ -e "$dir/.git" ] || continue
    if ! hooks=$(git -C "$dir" rev-parse --git-path hooks 2>/dev/null </dev/null); then
      echo "  SKIP    $repo leak guard: git cannot name its hooks folder"
      continue
    fi
    case $hooks in /*) ;; *) hooks="$dir/$hooks" ;; esac
    # git reads a relative core.hooksPath from each worktree's root, so
    # hook files there miss linked worktrees; install registers git's
    # config hooks instead (sd:12871).
    relative=0
    hp=$(git -C "$dir" config --get core.hooksPath 2>/dev/null </dev/null) || hp=""
    case $hp in
      "" | /* | "~"*) ;;
      *) relative=1 ;;
    esac
    # Each hook as cmd_install in leak-guard.sh writes it (hook_text),
    # MARKER and all; test_leak_guard_hooks installs through it, so a change
    # there fails here. pre-push checks a push, commit-msg a commit, in
    # every worktree of the repo (sd:12843).
    exact=0
    mine=0
    foreign=""
    edited=""
    todo=""
    want=0
    for pair in $pairs; do
      want=$((want + 1))
      name=${pair%%:*}
      hook="$hooks/$name"
      if [ "$relative" -eq 1 ]; then
        # config_hook in leak-guard.sh: git's config hook leak-guard-<name>.
        cmd=$(git -C "$dir" config --get "hook.leak-guard-$name.command" 2>/dev/null </dev/null) || cmd=""
        event=$(git -C "$dir" config --get "hook.leak-guard-$name.event" 2>/dev/null </dev/null) || event=""
        # A guard file in any worktree's folder still runs beside it;
        # install retires it (retire_hook_files).
        old=$(git -C "$dir" worktree list --porcelain 2>/dev/null </dev/null | sed -n 's/^worktree //p' |
          while IFS= read -r wt; do
            # A link is another tool's, whatever it points at (round 2).
            [ ! -L "$wt/$hp/$name" ] || continue
            grep -lF "# installed by local-leak-guard" "$wt/$hp/$name" 2>/dev/null </dev/null || :
          done)
        if [ "$event" = "$name" ] && [ "$cmd" = "sh '$guard' ${pair#*:}" ]; then
          if [ -z "$old" ]; then
            exact=$((exact + 1))
          else
            mine=1
            todo="$todo DOUBLE:$name"
          fi
        elif [ -n "$cmd$event" ] || { [ -f "$hook" ] && [ ! -L "$hook" ] && grep -qF "# installed by local-leak-guard" "$hook"; }; then
          mine=1
          todo="$todo RELATIVE:$name"
        else
          todo="$todo MISSING:$name"
        fi
        continue
      fi
      # Another tool's commit-msg hook stays where its installer looks
      # (the pack's `make hooks` refuses any other file there); the guard
      # runs beside it as git's config hook (sd:12935).
      if [ "$name" = commit-msg ] && { [ -L "$hook" ] ||
        { [ -e "$hook" ] && ! grep -qF "# installed by local-leak-guard" "$hook"; }; }; then
        cmd=$(git -C "$dir" config --get "hook.leak-guard-$name.command" 2>/dev/null </dev/null) || cmd=""
        event=$(git -C "$dir" config --get "hook.leak-guard-$name.event" 2>/dev/null </dev/null) || event=""
        if [ "$event" = "$name" ] && [ "$cmd" = "sh '$guard' ${pair#*:}" ]; then
          exact=$((exact + 1))
        elif [ -n "$cmd$event" ]; then
          mine=1
          todo="$todo BESIDE:$name"
        else
          todo="$todo MISSING:$name"
        fi
        continue
      fi
      # A link at the hook path is another tool's, even one to a file
      # the guard wrote for another clone: install writes a file, and
      # writing through a link changes what other clones run (round 2).
      if [ -f "$hook" ] && [ ! -L "$hook" ] && [ -x "$hook" ] &&
        printf '#!/bin/sh\n# installed by local-leak-guard\nexec sh '\''%s'\'' %s "$@"\n' "$guard" "${pair#*:}" |
          cmp -s - "$hook"; then
        # A config hook left from a relative path runs beside the file;
        # install removes it.
        if git -C "$dir" config --get-regexp "^hook[.]leak-guard-${name}[.]" >/dev/null 2>&1 </dev/null; then
          mine=1
          todo="$todo DOUBLE:$name"
        else
          exact=$((exact + 1))
        fi
      elif [ -f "$hook" ] && [ ! -L "$hook" ] && lg_shape "$hook"; then
        mine=1
        todo="$todo STALE:$name"
      elif [ -f "$hook" ] && [ ! -L "$hook" ] && grep -qF "# installed by local-leak-guard" "$hook"; then
        # The guard's file with lines someone changed: install keeps it
        # (sd:12929), so it is the operator's to review.
        mine=1
        edited="$edited $pair"
      elif [ -e "$hook" ] || [ -L "$hook" ]; then
        foreign="$foreign $pair"
      else
        todo="$todo MISSING:$name"
      fi
    done
    if [ "$exact" -eq "$want" ]; then
      echo "  ok      $repo leak guard"
      continue
    fi
    # A repo holding any of the guard's hooks is guarded already: finish it
    # whatever the visibility, as a STALE hook always was.
    if [ "$exact" -eq 0 ] && [ "$mine" -eq 0 ]; then
      if ! slug=$(github_slug "$url"); then
        echo "  SKIP    $repo leak guard: its remote is not on GitHub, so its visibility is unknown"
        continue
      fi
      if [ "$offline" -eq 1 ]; then
        echo "  SKIP    $repo leak guard: GitHub did not answer; the next run asks again"
        continue
      fi
      visibility=$(repo_visibility "$slug")
      case $visibility in
        private) continue ;;
        offline)
          offline=1
          echo "  SKIP    $repo leak guard: GitHub did not answer; the next run asks again"
          continue
          ;;
        unknown*)
          echo "  SKIP    $repo leak guard: GitHub answered ${visibility#unknown }; the next run asks again"
          continue
          ;;
      esac
    fi
    # Another tool's hook is the operator's to review; the other hook still
    # installs, so one never leaves the other unguarded (round 1).
    for pair in $foreign; do
      echo "  DIFFERS $repo has a ${pair%%:*} hook local-leak-guard did not write; review it, then merge it with \`sh '$guard' ${pair#*:} \"\$@\"\` or remove it"
    done
    for pair in $edited; do
      echo "  DIFFERS $repo has a ${pair%%:*} hook local-leak-guard wrote and someone edited; review it, then restore it with \`sh '$guard' ${pair#*:} \"\$@\"\` or remove it"
    done
    [ -n "$todo" ] || continue
    names=""
    for item in $todo; do
      names="$names ${item#*:}"
      case $item in
        STALE:*) echo "  STALE   $repo leak guard ${item#STALE:} hook: not the executable hook leak-guard.sh install writes" ;;
        DOUBLE:*) echo "  STALE   $repo leak guard ${item#DOUBLE:} hook: the guard runs both as a hook file and as git's config hook" ;;
        RELATIVE:*) echo "  STALE   $repo leak guard ${item#RELATIVE:} hook: core.hooksPath is relative, and git's config hook for it is not the guard's" ;;
        BESIDE:*) echo "  STALE   $repo leak guard ${item#BESIDE:} hook: git's config hook beside another tool's hook is not the guard's" ;;
        *) echo "  MISSING $repo leak guard ${item#MISSING:} hook" ;;
      esac
    done
    # This checkout's installer, the one this stage's checks match: the
    # main checkout's may predate `install REPO HOOK...` and stop at
    # another tool's hook (round 2). It names the main guard in the hook.
    # shellcheck disable=SC2086 # hook names, no spaces
    try_run sh "$ROOT/local-leak-guard/leak-guard.sh" install "$dir" $names ||
      echo "  FAILED  $repo leak guard: leak-guard.sh install did not finish"
  done
}

# The shared CLAUDE.local.md keys, SHARED_LOCAL_KEYS in claude_settings.py, in
# each auto repo checked out here (sd:3030). The source wins for those keys;
# the repo's other keys, its comments and the lines outside the block stay.
# A file git does not ignore is reported and never written: the block is
# per machine, and a tracked copy would publish it.
# The config root is a clone of the operator's private config repository
# (sd:9091); MACHINE_SETUP_CONFIG_REMOTE names it. --apply joins a root that
# is no clone yet: every file on disk stays as it is, a file only the remote
# holds is written, and what differs then shows as uncommitted. A fresh
# machine clones it by hand first: the profiles this script reads live there.
# Uncommitted or unpushed config is DIFFERS, an attention line in status, so
# an edit lands in git. repo-sync never lists the clone: it is no ~/repos path.
# --apply also pulls a clean root on main that is only behind origin/main.
# cc_copy ROOT PATH: PATH holds origin/main's bytes and exec bit, so
# staging it gives the index origin/main's entry and the fast-forward
# writes nothing there. The pull stages such a file, which leaves it in
# place: no rewrite, so its mode, owner, xattrs and ACLs stay (sd:10014,
# sd:11815). Any failed probe means no copy.
cc_copy() {
  cc_f=$1/$2
  [ -f "$cc_f" ] && [ ! -L "$cc_f" ] || return 1
  cc_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$1" ls-tree --format='%(objectmode) %(objectname)' origin/main -- "$2" 2>/dev/null) || return 1
  # git records the owner's exec bit alone.
  cc_x=$(ls -ld "$cc_f" 2>/dev/null | cut -c4) || return 1
  case $cc_entry in
    "100644 "*) [ "$cc_x" = - ] || return 1 ;;
    "100755 "*) [ "$cc_x" = x ] || return 1 ;;
    *) return 1 ;;
  esac
  cc_blob=$(git -C "$1" hash-object --no-filters -- "$2" 2>/dev/null) || return 1
  [ "$cc_blob" = "${cc_entry#* }" ]
}

# cc_scan: read the root's git status into cc_n (dirty entries),
# cc_untracked (untracked paths) and, while cc_tip_ok is set,
# cc_copy_paths and cc_copies: entries cc_copy approves. Only the index
# side decides what the pull may write there: an untracked (??) or
# unstaged (" M") copy goes in cc_stage_paths, to stage and unstage; a
# staged one whose worktree matches its index ("A ", "M ") needs no
# staging, so its index stays as the operator left it. Any other entry
# (an index edit the worktree does not hold, a rename, a conflict, a
# name git quotes) is no copy, so the pull never writes an index-only
# edit (review round 5).
cc_scan() {
  cc_dirty=$(git -c core.quotepath=off -C "$cc_root" status --porcelain -uall 2>/dev/null) || return 1
  cc_n=$(printf '%s' "$cc_dirty" | grep -c . || :)
  cc_untracked=$(printf '%s\n' "$cc_dirty" | sed -n 's/^?? //p')
  cc_copy_paths=
  cc_stage_paths=
  cc_copies=0
  [ -n "$cc_tip_ok" ] || return 0
  while IFS= read -r cc_l; do
    case $cc_l in ???\"*) continue ;; '?? '* | ' M '* | 'A  '* | 'M  '*) ;; *) continue ;; esac
    cc_p=${cc_l#???}
    cc_copy "$cc_root" "$cc_p" || continue
    cc_copy_paths="$cc_copy_paths$cc_p
"
    case $cc_l in '?? '* | ' M '*) cc_stage_paths="$cc_stage_paths$cc_p
" ;; esac
    cc_copies=$((cc_copies + 1))
  done <<CC_EOF
$cc_dirty
CC_EOF
}

# cc_stage_copies: stage each of cc_stage_paths; cc_unstage_copies takes
# them back out. After a fast-forward the index already matches HEAD
# there, so the reset changes nothing; after a failed one the files are
# as before. An interrupted run leaves a staged copy ("A "), which the
# next scan takes as a copy that needs no staging.
cc_stage_copies() {
  printf '%s' "$cc_stage_paths" | while IFS= read -r csc_p; do
    GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" add -- "$csc_p" </dev/null >/dev/null 2>&1 || exit 1
  done
}
cc_unstage_copies() {
  printf '%s' "$cc_stage_paths" | while IFS= read -r cuc_p; do
    GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" reset -q -- "$cuc_p" </dev/null >/dev/null 2>&1 || :
  done
}

# cc_is_seed REL: an untracked cron-jobs/jobs/<job>.job that is byte for
# byte its repository example, as the cron stage seeds it, and that
# origin/main does not hold. Such a file is no config of the operator's
# to commit, and no pull writes its path (sd:11815). Any failed probe
# means no seed, so the file counts as uncommitted.
cc_is_seed() {
  cc_example_bytes "$1" || return 1
  cis_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" ls-tree origin/main -- "$1" 2>/dev/null) || return 1
  [ -z "$cis_entry" ]
}

# cc_example_bytes REL: REL is a regular cron-jobs/jobs/<job>.job that
# holds its example's bytes, as the cron stage seeds it, now or as an
# older version had them (cron_copy_from_example).
cc_example_bytes() {
  case $1 in cron-jobs/jobs/*/* | \"*) return 1 ;; cron-jobs/jobs/?*.job) ;; *) return 1 ;; esac
  [ -f "$cc_root/$1" ] && [ ! -L "$cc_root/$1" ] || return 1
  cmp -s "$ROOT/local-cron-jobs/examples/${1#cron-jobs/jobs/}" "$cc_root/$1" \
    || cron_copy_from_example "$cc_root/$1" "$(basename "$1" .job)"
}

# cc_is_held REL: an untracked seed (cc_example_bytes) whose path
# origin/main holds with other bytes and the same exec bit: another
# machine published the job file. Untracked, it stopped every pull
# (sd:12078). It is no config of the operator's, so --apply gives it
# origin/main's bytes (cc_fill_held), keeping its mode, xattrs and
# ACLs; it is then a copy the pull stages past.
cc_is_held() {
  cc_example_bytes "$1" || return 1
  cih_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" ls-tree --format='%(objectmode) %(objectname)' origin/main -- "$1" 2>/dev/null) || return 1
  cih_x=$(ls -ld "$cc_root/$1" 2>/dev/null | cut -c4) || return 1
  case $cih_entry in
    "100644 "*) [ "$cih_x" = - ] || return 1 ;;
    "100755 "*) [ "$cih_x" = x ] || return 1 ;;
    *) return 1 ;;
  esac
  cih_blob=$(git -C "$cc_root" hash-object --no-filters -- "$1" 2>/dev/null) || return 1
  [ "$cih_blob" != "${cih_entry#* }" ]
}

# cc_held_list: cc_untracked's held seeds now, one per line. None while
# cc_tip_ok is unset, as for copies: a cached origin/main that is not
# the remote's tip may promise bytes the remote dropped (review round 3).
cc_held_list() {
  [ -n "$cc_tip_ok" ] || return 0
  while IFS= read -r chl_p; do
    [ -z "$chl_p" ] || ! cc_is_held "$chl_p" || printf '%s\n' "$chl_p"
  done <<CHL_EOF
$cc_untracked
CHL_EOF
}

# cc_fill_held: give each of cc_held_paths origin/main's bytes. The new
# file is a cp -p clone in the git folder (mode, owner, xattrs and ACLs
# kept), a place that holds no file of the operator's: beside the job
# file, a scratch name could be theirs (review round 3). It is filled,
# synced to disk and put in place by rename(2) alone: mv copies across
# filesystems, and an unsynced rename can surface empty after a power
# loss (review round 2). Cron reads the old file or the new one, never
# a partial one. A failed step, a git folder on another filesystem too,
# leaves the job file as it was; an interrupted run leaves at most the
# scratch file, which the next fill overwrites.
cc_fill_held() {
  cfh_new=$(git -C "$cc_root" rev-parse --absolute-git-dir 2>/dev/null)/cc-held.new || return 1
  printf '%s\n' "$cc_held_paths" | while IFS= read -r cfh_p; do
    [ -n "$cfh_p" ] || continue
    rm -f "$cfh_new"
    cp -p "$cc_root/$cfh_p" "$cfh_new" \
      && python3 -c 'import os, subprocess, sys
root, rel, new = sys.argv[1:]
dst = os.path.join(root, rel)
data = subprocess.run(["git", "-C", root, "cat-file", "blob", "origin/main:" + rel],
                      check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE).stdout
with open(new, "r+b") as f:
    f.write(data)
    f.truncate()
    f.flush()
    os.fsync(f.fileno())
os.replace(new, dst)
d = os.open(os.path.dirname(dst), os.O_RDONLY)
try:
    os.fsync(d)
finally:
    os.close(d)' "$cc_root" "$cfh_p" "$cfh_new" </dev/null 2>/dev/null \
      || { rm -f "$cfh_new"; exit 1; }
  done
}

# cc_seed_count: how many of cc_untracked's files are seeds now.
cc_seed_count() {
  csc_n=0
  while IFS= read -r csc_p; do
    [ -z "$csc_p" ] || ! cc_is_seed "$csc_p" || csc_n=$((csc_n + 1))
  done <<CSC_EOF
$cc_untracked
CSC_EOF
  printf '%s\n' "$csc_n"
}

config_clone() {
  cc_root=$SYSTEM_TOOLS_CONFIG
  cc_remote=${MACHINE_SETUP_CONFIG_REMOTE:-}
  if [ ! -e "$cc_root/.git" ]; then
    [ -n "$cc_remote" ] || return 0
    if [ "$APPLY" -ne 1 ]; then
      echo "  MISSING config root $cc_root is no clone of $cc_remote; update repos --apply joins it"
      return 0
    fi
    # After the mixed reset, ls-files -d lists the files the root lacks.
    if run_ok git -C "$cc_root" init -q -b main \
       && run_ok git -C "$cc_root" remote add origin "$cc_remote" \
       && run_ok bound_step 120 git -C "$cc_root" fetch -q origin \
       && run_ok git -C "$cc_root" reset -q origin/main \
       && run_ok git -C "$cc_root" branch -q -u origin/main \
       && run_ok sh -c 'git -C "$1" ls-files -d -z | xargs -0 git -C "$1" checkout-index -q --' sh "$cc_root"; then
      echo "  JOINED  config root $cc_root to $cc_remote"
    else
      # A half join would read as a clone with everything uncommitted.
      rm -rf "$cc_root/.git"
      return 0
    fi
  fi
  # -uall lists each untracked file, so a copy inside a new folder counts.
  cc_tip_ok=
  if ! cc_scan; then
    echo "  FAILED  git status in config root $cc_root"
    return 0
  fi
  # A file with origin/main's bytes and exec bit (cc_copy) is no change
  # to commit: STALE, not DIFFERS, and --apply pulls past it by staging
  # it, so it stays in place (sd:10014, sd:11815). A copy is named only
  # while the cached origin/main is the remote's tip; --apply fetches
  # first.
  if [ "$cc_n" -gt 0 ]; then
    [ "$APPLY" -ne 1 ] || run_ok bound_step 120 git -C "$cc_root" fetch -q origin || :
    cc_tip=$(bound_step 120 git -C "$cc_root" ls-remote origin refs/heads/main 2>/dev/null) || cc_tip=
    cc_tip=$(printf '%s' "$cc_tip" | cut -f1)
    [ -n "$cc_tip" ] && [ "$cc_tip" = "$(git -C "$cc_root" rev-parse -q --verify origin/main 2>/dev/null)" ] && cc_tip_ok=1
    cc_scan || :
  fi
  cc_ahead=$(git -C "$cc_root" rev-list --count '@{u}..HEAD' 2>/dev/null) || cc_ahead=0
  # A seeded job file is not uncommitted config (sd:11815): it is not
  # DIFFERS and blocks no pull. Nothing publishes, moves or removes it:
  # a pushed seed met untracked copies on other machines, and a removal
  # loses a mode, an xattr or an ACL (review rounds 2 and 3). A seed
  # whose path origin/main now holds changed is held (cc_is_held): --apply
  # writes origin/main's bytes into it so the pull goes on (sd:12078).
  cc_seeds=$(cc_seed_count)
  cc_held_paths=$(cc_held_list)
  cc_held=$(printf '%s\n' "$cc_held_paths" | grep -c . || :)
  # --apply fast-forwards a root on main that is only behind (sd:9125)
  # and holds nothing but copies and seeds; anything else stays as it
  # is. Pushing stays by hand: the scan comes first. After the pull's own
  # fetch the copies and seeds are counted again: a change ends the pull.
  if [ "$APPLY" -eq 1 ] && [ "$((cc_n - cc_copies - cc_seeds - cc_held))$cc_ahead" = 00 ]; then
    cc_branch=$(git -C "$cc_root" symbolic-ref -q --short HEAD) || cc_branch=
    cc_was=$cc_copies
    if [ "$cc_branch" != main ]; then
      echo "  SKIP    config root $cc_root is on ${cc_branch:-a detached HEAD}, not main; no pull"
    elif run_ok bound_step 120 git -C "$cc_root" fetch -q origin \
         && [ "$(git -C "$cc_root" rev-list --count HEAD..origin/main)" -gt 0 ] \
         && cc_tip_ok=1 && cc_scan && [ "$cc_copies" -eq "$cc_was" ] \
         && [ "$(cc_seed_count)" -eq "$cc_seeds" ] \
         && [ "$(cc_held_list)" = "$cc_held_paths" ] \
         && [ "$((cc_n - cc_copies - cc_seeds - cc_held))" -eq 0 ] \
         && cc_fill_held && cc_scan \
         && [ "$cc_copies" -eq "$((cc_was + cc_held))" ]; then
      if cc_stage_copies && run_ok git -C "$cc_root" merge -q --ff-only origin/main; then
        echo "  PULLED  config root $cc_root to $(git -C "$cc_root" rev-parse --short HEAD)"
      fi
      cc_unstage_copies
    fi
    if ! cc_scan; then
      echo "  FAILED  git status in config root $cc_root"
      return 0
    fi
    cc_seeds=$(cc_seed_count)
    cc_held_paths=$(cc_held_list)
    cc_held=$(printf '%s\n' "$cc_held_paths" | grep -c . || :)
  fi
  printf '%s' "$cc_copy_paths" | while IFS= read -r cc_p; do
    echo "  STALE   config root $cc_root/$cc_p is identical to origin/main's; --apply pulls past it once nothing else is uncommitted"
  done
  printf '%s\n' "$cc_held_paths" | while IFS= read -r cc_p; do
    [ -n "$cc_p" ] || continue
    echo "  STALE   config root $cc_root/$cc_p is a seeded job file origin/main holds changed; --apply takes origin/main's once nothing else is uncommitted"
  done
  cc_open=$((cc_n - cc_copies - cc_seeds - cc_held))
  [ "$cc_open" -le 0 ] || echo "  DIFFERS config root $cc_root has $cc_open uncommitted change(s); commit them there"
  [ "$cc_ahead" -eq 0 ] || echo "  DIFFERS config root $cc_root has $cc_ahead unpushed commit(s); push them"
  if [ "$((cc_n - cc_seeds))$cc_ahead" = 00 ]; then
    if [ "$cc_seeds" -eq 0 ]; then
      echo "  ok      config root $cc_root committed"
    else
      echo "  ok      config root $cc_root committed ($cc_seeds seeded job file(s) untracked)"
    fi
  fi
}

local_blocks() {
  if ! rows=$("$SD_PACK_ROOT/bin/sd-db" repo list 2>/dev/null </dev/null); then
    echo "  SKIP    CLAUDE.local.md shared keys: sd-db repo list failed"
    return 0
  fi
  # `sd-db: <path>  <url>  ...  <runner merge>`: two spaces between fields,
  # and a path may hold one.
  printf '%s\n' "$rows" | sed -n 's/^sd-db: //p' | awk -F '  ' '$NF == "auto" {print $1}' |
  while IFS= read -r repo; do
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $repo in
      "~/"*) dir="$HOME/${repo#\~/}" ;;
      *) dir=$repo ;;
    esac
    [ -e "$dir/.git" ] || continue
    file="$repo/CLAUDE.local.md"
    if ! gaps=$(python3 "$DIR/claude_settings.py" local-missing "$dir/CLAUDE.local.md" 2>&1 </dev/null); then
      echo "  DIFFERS $file: ${gaps#claude_settings.py: }"
      continue
    fi
    if [ -z "$gaps" ]; then
      echo "  ok      $file shared keys"
      continue
    fi
    printf '%s\n' "$gaps" | while read -r word key; do
      printf '  %-7s %s %s\n' "$word" "$file" "$key"
    done
    if ! git -C "$dir" check-ignore -q CLAUDE.local.md </dev/null; then
      echo "  DIFFERS $file is not ignored by git; not written"
      continue
    fi
    run python3 "$DIR/claude_settings.py" local-merge "$dir/CLAUDE.local.md"
  done
}

# The folders cron-jobs.sh reads job files from, in its lookup order, one
# per line: the extra dirs, this host's folder, then the shared one. Asked
# of the script, not modelled: a Python copy of the lookup read the
# cron-jobs .env as text, so a CRON_JOBS_EXTRA_DIRS the shell builds from
# another variable named folders the copy missed (sd:10797). Fails when
# the script cannot answer, so no caller guesses a folder.
cron_job_folders() { "$ROOT/local-cron-jobs/cron-jobs.sh" dirs </dev/null; }

# The job names the folders on stdin define, sorted, once each. A folder
# that does not exist lists nothing; one that cannot be read exits
# non-zero, because a caller that sweeps must not read a failure as "no
# jobs". os.listdir, not os.path.lexists first: lexists reads a
# PermissionError on an ancestor folder as "absent", which failed open.
job_names_in() {
  python3 -c 'import os, sys
names = set()
for d in sys.stdin.read().split("\n"):
    if not d:
        continue
    try:
        listed = os.listdir(d)
    except FileNotFoundError:
        continue
    names.update(n[:-4] for n in listed if n.endswith(".job"))
for name in sorted(names):
    print(name)'
}

# Jobs only this machine sees: those in its own folder, cron-jobs/jobs/<host>/.
# No profile names them, since a profile is shared between machines; where
# they live says they belong here. CRON_JOBS_EXTRA_DIRS is not included: those
# folders only define jobs, and the profile picks which of them run (sd:2221).
# The host folder is the one before the shared folder, inside it; with no
# host name cron-jobs.sh lists none. Fails as cron_job_folders and
# job_names_in do.
host_cron_jobs() {
  hcj_dirs=$(cron_job_folders) || return 1
  hcj_shared=$(printf '%s\n' "$hcj_dirs" | tail -n 1)
  hcj_host=$(printf '%s\n' "$hcj_dirs" | tail -n 2 | head -n 1)
  [ "$hcj_host" != "$hcj_shared" ] && [ "$(dirname "$hcj_host")" = "$hcj_shared" ] || return 0
  printf '%s\n' "$hcj_host" | job_names_in
}

# Every job a job file defines, in any folder cron-jobs.sh reads: the extra
# dirs, this host's folder and the shared one. capture adopts only these
# (sd:3106): a deleted job leaves its plist installed, and a profile
# naming it reads STALE in the cron stage every night, since verify cannot
# render a job with no file. Exits non-zero when a folder cannot be read.
defined_cron_jobs() {
  dcj_dirs=$(cron_job_folders) || return 1
  printf '%s\n' "$dcj_dirs" | job_names_in
}

# Where a job file this stage seeds belongs: <config>/cron-jobs/jobs, the
# last folder cron-jobs.sh reads. The shared folder and not this host's:
# a job that comes from the repository is no machine's own. Exits non-zero
# when cron-jobs.sh cannot answer, so no caller guesses a path.
cron_jobs_dir() {
  cjd_dirs=$(cron_job_folders) || return 1
  printf '%s\n' "$cjd_dirs" | tail -n 1
}

# The file that defines a job: the first regular <job>.job in cron-jobs.sh's
# folders, as its job_file picks it. Prints nothing when no folder holds
# one; fails when the folders cannot be asked.
cron_job_file() { # job
  cjf_dirs=$(cron_job_folders) || return 1
  printf '%s\n' "$cjf_dirs" | while IFS= read -r cjf_d; do
    if [ -f "$cjf_d/$1.job" ]; then printf '%s\n' "$cjf_d/$1.job"; break; fi
  done
}

# Is this job file an untouched copy of an older version of its example?
# The cron stage once seeded a copy and never looked at it again, so a fix
# to the example's JOB_COMMAND reached no machine that held one (sd:11520).
# git answers with no record of our own, for copies made before this
# check too: the copy's blob is one the example's history holds. Exits 0
# for such a copy, 1 for one git does not know (a local edit), and 2 when
# git cannot answer: no git, no repository, or an example with no history.
# The line runner_step_base adds to a copy whose base calendar it put
# back, naming the JOB_SCHEDULE it wrote. While the copy still holds
# exactly that schedule, it is read as it was before: the line dropped
# and JOB_SCHEDULE manual again, so an untouched one stays untouched and
# holds no runner once its sibling's hold ends (sd:14017). A schedule
# the operator changed since is an edit, read as the file is.
RESTORED_MARK="# restored by machine-setup while its runner waits: "
# Does this copy carry the mark and still hold exactly the schedule it
# names? Sets ccs_mark to the mark's line.
cron_copy_restored() { # job file
  ccs_mark=$(grep -F -- "$RESTORED_MARK" "$1" 2>/dev/null | head -n 1) || ccs_mark=""
  ccs_sched=${ccs_mark#"$RESTORED_MARK"}
  [ -n "$ccs_mark" ] && [ "$ccs_sched" != "$ccs_mark" ] &&
    [ -z "$(grep '^JOB_SCHEDULE=' "$1" | grep -vxF -- "$ccs_sched")" ]
}
cron_copy_from_example() { # job file, job
  if cron_copy_restored "$1"; then
    cce_mark=$ccs_mark
    cce_blob=$(grep -vxF -- "$cce_mark" "$1" |
      sed 's/^JOB_SCHEDULE=.*/JOB_SCHEDULE="manual"/' |
      git -C "$ROOT" hash-object --no-filters --stdin 2>/dev/null) || return 2
  else
    cce_blob=$(git -C "$ROOT" hash-object --no-filters -- "$1" </dev/null 2>/dev/null) || return 2
  fi
  cce_hist=$(git -C "$ROOT" log --no-abbrev --raw --format= \
    -- "local-cron-jobs/examples/$2.job" </dev/null 2>/dev/null) || return 2
  [ -n "$cce_hist" ] || return 2
  printf '%s\n' "$cce_hist" | awk '{print $4}' | grep -qxF "$cce_blob"
}

# A job file's lines but comments and JOB_SCHEDULE assignments: what a
# local edit of the schedule alone leaves as the example has it. The whole
# file, not the JOB_COMMAND= line alone, so a fix to a later line of a
# multiline command counts too (sd:11978).
job_body_lines() { # [job file]; stdin without one
  sed -e '/^[[:space:]]*#/d' -e '/^[[:space:]]*JOB_SCHEDULE=/d' ${1:+"$1"} 2>/dev/null
}

# Does an edited copy still carry a line its example dropped? Exits 0 when
# any of its lines (job_body_lines) the example no longer has is one an
# older version held; 1 when none is; 2 when git cannot answer. Most
# copies on a machine adapt the command by hand (a path written out, an
# env prefix): only a line the history holds says the copy missed a fix.
# A line of its own (a local JOB_TIMEOUT) is skipped, not an answer, so it
# hides no old line beside it (sd:11978 review).
cron_copy_old_command() { # job file, job
  cco_log=$(git -C "$ROOT" log -p --no-color --no-ext-diff --format= \
    -- "local-cron-jobs/examples/$2.job" </dev/null 2>/dev/null) || return 2
  cco_hist=$(printf '%s\n' "$cco_log" | sed -n -e '/^+++/d' -e 's/^+//p' |
    job_body_lines)
  [ -n "$cco_hist" ] || return 2
  cco_cur=$(job_body_lines "$ROOT/local-cron-jobs/examples/$2.job")
  cco_old=1
  while IFS= read -r cco_l; do
    [ -n "$cco_l" ] || continue
    ! printf '%s\n' "$cco_cur" | grep -qxF -- "$cco_l" || continue
    printf '%s\n' "$cco_hist" | grep -qxF -- "$cco_l" || continue
    cco_old=0
    break
  done <<EOF
$(job_body_lines "$1")
EOF
  return "$cco_old"
}

# A config-folder copy of an example job, checked against the example. An
# untouched older copy is replaced (backup kept). An edited one stays; it
# is DIFFERS with the one-line fix only when it still holds a line the
# example dropped, so a hand-adapted command or a changed schedule reads
# ok. Unknown, when git cannot answer, is no license to write: DIFFERS
# when its lines but comments and schedule are not the example's.
cron_copy_refresh() { # job file, job, [keep: no untouched copy is replaced]
  ccr_ex="$ROOT/local-cron-jobs/examples/$2.job"
  ! cmp -s "$ccr_ex" "$1" || return 0
  ccr_rc=0
  cron_copy_from_example "$1" "$2" || ccr_rc=$?
  if [ "$ccr_rc" = 0 ]; then
    # A step of a waiting runner keeps its calendar (runner_hold).
    [ -z "${3:-}" ] || return 0
    echo "  STALE   $1 — an untouched copy of an older local-cron-jobs/examples/$2.job; the example replaces it (backup kept)"
    run_ok backup_file "$1" && run install -m 644 "$ccr_ex" "$1"
    return 0
  fi
  if [ "$ccr_rc" = 1 ]; then
    ccr_old=0
    cron_copy_old_command "$1" "$2" || ccr_old=$?
    case "$ccr_old" in
      0) ccr_why="edited here, so it stays; it still holds a line the example dropped" ;;
      2) ccr_rc=2 ;;
      *) return 0 ;;
    esac
  fi
  if [ "$ccr_rc" = 2 ]; then
    [ "$(job_body_lines "$1")" != "$(job_body_lines "$ccr_ex")" ] || return 0
    ccr_why="git cannot tell an older copy from a local edit, and its body is not the example's"
  fi
  echo "  DIFFERS $1 — $ccr_why; to take local-cron-jobs/examples/$2.job: install -m 644 $ccr_ex $1"
}

# Did local-cron-jobs write this plist? The <prefix>.cron.<name> label does not
# say: another repository's installer used the same label shape, and the sweep
# below uninstalled its agent as an orphan (sd:2321). write_plist in
# local-cron-jobs runs every job as `/bin/bash <dir>/local-cron-jobs/cron-jobs.sh
# exec <job>` under the label <prefix>.cron.<job>, and that pair is the mark.
# Every plist local-cron-jobs has rendered carries it, so an agent installed
# before this check is recognised without being rewritten. A new marker key
# would have made every installed plist STALE and reloaded every job at once.
# Since sd:6456 the command starts with the job-launch binary; a plist from
# before it still counts as ours, so the stage finds it STALE and rewrites it.
# Exits 0 for ours, 1 for another installer's, and anything else when it
# cannot tell (an unreadable plist, no python3); callers treat that as not ours.
cron_plist_ours() { # plist path, job name
  python3 - "$1" "$LABEL_PREFIX.cron.$2" "$2" <<'PY'
import plistlib, sys
path, label, job = sys.argv[1:]
try:
    with open(path, "rb") as f:
        plist = plistlib.load(f)
except Exception as e:
    print(f"cannot read {path}: {e}", file=sys.stderr)
    sys.exit(2)
args = plist.get("ProgramArguments") if isinstance(plist, dict) else None
if (isinstance(args, list) and len(args) == 5 and isinstance(args[0], str)
        and args[0].endswith("/job-launch")):
    args = args[1:]
ours = (isinstance(plist, dict) and plist.get("Label") == label
        and isinstance(args, list) and len(args) == 4
        and args[0] == "/bin/bash"
        and isinstance(args[1], str) and args[1].endswith("/local-cron-jobs/cron-jobs.sh")
        and args[2] == "exec" and args[3] == job)
sys.exit(0 if ours else 1)
PY
}

# cron-jobs.sh install or uninstall for one job. A failure is reported and
# returned: cron-jobs.sh refuses both while a run holds the job's lock
# (sd:3317), and launchd can refuse a bootstrap. A refused job keeps its
# plist as it was, so the next update finds the same drift and retries.
# A caller that only reports appends `|| :`: lane-run fires every five
# minutes, so ending the nightly run under set -e would skip every later
# stage. One that acts on the result reads it: runner_step_base, whose
# failed install keeps a dropped runner (sd:14001 lane review).
cron_jobs() { # install|uninstall, job
  try_run "$ROOT/local-cron-jobs/cron-jobs.sh" "$1" "$2" || {
    cj_rc=$?
    echo "  FAILED  $2 — cron-jobs.sh $1 $2 did not finish; the next update retries it"
    return "$cj_rc"
  }
}

# The jobs the repository itself says every machine runs: the entries of
# examples/profiles/common.cron. Every other file under examples/ is a sample
# to copy, and this one still reads as one; it is also read live, because
# "every machine runs this job" is a statement about the fleet and belongs in
# the repository rather than in a line added by hand to each machine's own
# common.cron, which no session can reach (sd:8607). Each reader of the
# wanted list reads it beside the machine's roster, and capture subtracts it
# so the names stay out of <profile>.cron.
# A `!name` line in this machine's <profile>.cron drops one, exactly as it
# drops an entry of the config folder's common.cron (sd:4853), so a machine
# can still refuse a job the repository names.
# Exits non-zero when the file is there and cannot be read, as
# host_cron_jobs and defined_cron_jobs do: a caller that sweeps must not read
# a failed read as "the repository names no fleet job" (sd:8616). sed runs on
# its own for that reason — in a pipeline the status is grep's, so an
# unreadable file came back as no names and exit 0, and the sweep then read
# the fleet job's plist as an orphan and uninstalled it.
repo_cron_jobs() {
  rcj_repo="$DIR/examples/profiles/common.cron"
  [ -f "$rcj_repo" ] || return 0
  rcj_read=$(sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$rcj_repo") ||
    return 1
  rcj_names=$(printf '%s\n' "$rcj_read" | grep -v -e '^$' -e '^!' || :)
  [ -n "$rcj_names" ] || return 0
  printf '%s\n' "$rcj_names" | drop_negated "$(profile_drops "$PROFILE" cron)"
}

stage_cron() {
  echo "== cron"
  # Without its host jobs, the sweep below read each one as an orphan and
  # uninstalled it every night (sd:2221). When they cannot be listed, the
  # wanted list is incomplete, so the sweep is skipped rather than guessed.
  sweep=1
  if ! host_jobs=$(host_cron_jobs); then
    echo "  MISSING host job list — could not read this host's cron-jobs folder; no job is uninstalled this run"
    host_jobs=
    sweep=0
  fi
  # A job with a job file is kept by the sweep below (sd:7335), so a list
  # that cannot be read leaves the sweep unable to tell which to keep. It
  # also leaves the seeding below unable to tell a job this machine has no
  # file for from one it does: a failed listing is no answer, and seeding
  # over a machine's own job file would take its schedule with it.
  seed_dir=""
  if ! defined_jobs=$(defined_cron_jobs); then
    echo "  MISSING job file list — could not read a cron-jobs folder; no job is uninstalled this run"
    sweep=0
  else
    # Both ask `cron-jobs.sh dirs`, so one that cannot answer stops
    # defined_cron_jobs first (sd:8616); should the second ask fail, no
    # job is seeded this run rather than one seeded to a guessed path.
    seed_dir=$(cron_jobs_dir) || seed_dir=""
  fi
  # Read apart from the list below: a failed read must not reach the sweep as
  # "no fleet job" (sd:8616), and a command substitution drops the status.
  if ! repo_jobs=$(repo_cron_jobs); then
    echo "  MISSING repo fleet job list — could not read examples/profiles/common.cron; no job is uninstalled this run"
    repo_jobs=
    sweep=0
  fi
  hub_ask
  # Without the fence's answer the sweep cannot tell a role job from a
  # dropped one; the next run sweeps once it reads (review).
  if [ "${HUB_FENCE:-}" = unread ]; then
    echo "  MISSING hub fence — sd-db fence could not be read; no job is uninstalled this run"
    sweep=0
  fi
  # A hub profile wants the role jobs that run from their example as well:
  # no profile line named them, so the hub ran no needs sweep (sd:10411).
  # A `!name` line drops one, as it drops a fleet job.
  jobs=$( { manifest cron; printf '%s\n' "$repo_jobs"; printf '%s\n' "$host_jobs"; role_cron_jobs; } | awk 'NF && !seen[$0]++')
  jobs=$( { printf '%s\n' "$jobs"; runner_cron_jobs "$jobs"; } | awk 'NF && !seen[$0]++')
  # Before any job: a dropped runner whose chain cannot be restored whole
  # stays one of this run's jobs (runner_chain); then which runners
  # wait, and whose steps keep their copies.
  runner_chain "$jobs"
  # shellcheck disable=SC2086 # job names, split on purpose
  jobs=$( { printf '%s\n' "$jobs"; printf '%s\n' $kept_runners; } | awk 'NF && !seen[$0]++')
  runner_hold "$jobs"
  # No return here: the sweep below still reports what is installed
  # (sd:10427).
  [ -n "$jobs" ] || echo "  no jobs in this profile"
  # Absence is not the only way a job can be wrong. This used to install only
  # when the plist FILE was missing, so a plist whose content had gone stale
  # reported ok forever — all 9 jobs here read healthy while every one carried
  # a PATH that #109 had already fixed in the generator, and nothing short of
  # reading a plist by hand could have told you. `verify` renders what the
  # generator produces now and compares; a mismatch reinstalls.
  # A profile can name another installer's agent: a capture before sd:2321
  # wrote one in, and verify then read it STALE and install, finding no job
  # file, ended the run before every later stage (sd:2538). The sweep's own
  # ownership test decides; only a plist proven another installer's (exit 1) is
  # skipped, so an unreadable one under a wanted name keeps the reinstall.
  # The record of the jobs this stage wants here, for a runner job
  # (local-cron-jobs/sd_steps.py runner): it runs the steps this machine
  # runs, and no plist says which: one can be lost, and one stays for a
  # dropped job whose file is still here (sd:13704). Written whole and
  # renamed, on a run that applies and could read every list it decides
  # from: the same test as the sweep's, so an unread fence, which reads
  # as "not the holder", never drops the role's jobs from it.
  cw_file="$HOME/.local/state/cron-jobs/wanted"
  cw_tmp=""
  if [ "$APPLY" -eq 1 ] && [ "$sweep" = 1 ]; then
    if mkdir -p "$(dirname "$cw_file")" && : > "$cw_file.tmp"; then
      cw_tmp="$cw_file.tmp"
    else
      echo "  FAILED  $cw_file — could not be written; a runner job keeps the last record"
    fi
  fi
  printf '%s' "${jobs:+$jobs
}" | while read -r j; do
    # The agents stage's guard: skipped, and left to the satellite stage's
    # EXTRA when one is here, so the sweep below keeps it too.
    if sd_hub_only "$LABEL_PREFIX.cron.$j" && is_satellite && ! hub_holder; then
      echo "  SKIP    $j — hub only, and this machine is a satellite ($PROFILE.satellite or $SD_HUB_CONFIG)"
      continue
    fi
    if [ "$j" = build-dispatch ] && ! dispatch_pack_ok; then continue; fi
    [ -z "$cw_tmp" ] || printf '%s\n' "$j" >> "$cw_tmp"
    # A waiting runner (runner_hold) is not installed; one installed before
    # is removed, or it would hold its steps' chain while they keep their
    # own calendars. One whose steps could not be read is left as it is.
    if printf '%s\n' $held_runners | grep -qxF -- "$j"; then
      jp="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.$j.plist"
      if [ -f "$jp" ] && cron_plist_ours "$jp" "$j" 2>/dev/null; then
        echo "  EXTRA   $j — installed, but it waits for a step's own calendar (DIFFERS above)"
        cron_jobs uninstall "$j" || :
      fi
      continue
    fi
    ! printf '%s\n' $unread_runners | grep -qxF -- "$j" || continue
    # A wanted job with no job file anywhere cron-jobs.sh reads: install the
    # repository's own example (sd:8607). Without this, a job every machine
    # runs took a file copied by hand on each of them, and the stage reported
    # `cron-jobs.sh: ERROR: no such job` until someone did. A copy in a
    # cron-jobs folder wins, since a machine may hold a changed schedule, and
    # a name the examples do not hold is reported as before. A copy in the
    # config folder that git knows as an older example is refreshed; an
    # edited one stays (sd:11520, cron_copy_refresh). A copy in a
    # CRON_JOBS_EXTRA_DIRS folder belongs to another checkout: never written.
    if [ -n "$seed_dir" ] && [ -f "$ROOT/local-cron-jobs/examples/$j.job" ] &&
        ! printf '%s\n' "$defined_jobs" | grep -qxF "$j"; then
      echo "  MISSING $seed_dir/$j.job — no cron-jobs folder holds it; from local-cron-jobs/examples/$j.job"
      # Recorded nowhere and skipped on a failure: the file has to be in
      # place before cron-jobs.sh can render a plist from it.
      run_ok mkdir -p "$seed_dir" &&
        run_ok install -m 644 "$ROOT/local-cron-jobs/examples/$j.job" "$seed_dir/$j.job" ||
        continue
    elif [ -n "$seed_dir" ] && [ -f "$ROOT/local-cron-jobs/examples/$j.job" ]; then
      if ! cf=$(cron_job_file "$j"); then
        echo "  DIFFERS $j — cron-jobs.sh cannot say which file defines it; not compared with local-cron-jobs/examples/$j.job"
      else
        case "$cf" in
          "$seed_dir"/*)
            if printf '%s\n' $held_steps | grep -qxF -- "$j"; then
              cron_copy_refresh "$cf" "$j" keep
            # A restored calendar stays while no runner runs the step:
            # refreshed, it went manual and was restored again, on every
            # run (sd:14017 review).
            elif printf '%s\n' $norun_steps | grep -qxF -- "$j" && cron_copy_restored "$cf"; then
              :
            else
              cron_copy_refresh "$cf" "$j"
            fi ;;
        esac
      fi
    fi
    # A deferred reinstall (sd:9826) fails after the night's report; its
    # record is a FAILED line, so the next status --fail-on-drift alerts.
    jf="$HOME/.local/state/cron-jobs/$LABEL_PREFIX.cron.$j.reinstall.failed"
    [ ! -f "$jf" ] || echo "  FAILED  $j — its deferred reinstall failed: $(tail -n 1 "$jf")"
    jp="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.$j.plist"
    owner=0
    [ ! -f "$jp" ] || cron_plist_ours "$jp" "$j" 2>/dev/null || owner=$?
    if [ ! -f "$jp" ]; then
      echo "  MISSING $j — no plist installed"
      cron_jobs install "$j" || :
    elif [ "$owner" = 1 ]; then
      echo "  FOREIGN $j — in this profile, but another installer's agent holds its label; left in place"
    elif ! "$ROOT/local-cron-jobs/cron-jobs.sh" verify "$j" >/dev/null 2>&1 &&
        [ -f "$HOME/.local/state/cron-jobs/$LABEL_PREFIX.cron-reinstall.$j.plist" ] &&
        launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron-reinstall.$j" 2>/dev/null |
          grep -q 'state = running'; then
      # A run cannot reinstall its own job; cron-jobs.sh loaded a helper
      # that does once the run ends (sd:9826). No drift word: the nightly
      # update's status --fail-on-drift runs inside that same run. Only a
      # running helper counts: one that died before its cleanup stays
      # loaded, and the install below replaces it.
      echo "  PENDING $j — reinstalls once its own run ends ($LABEL_PREFIX.cron-reinstall.$j)"
    elif ! "$ROOT/local-cron-jobs/cron-jobs.sh" verify "$j" >/dev/null 2>&1; then
      echo "  STALE   $j — installed plist no longer matches the generator"
      cron_jobs install "$j" || :
    # A plist can be present and current yet not registered with launchd — a
    # failed bootstrap, a bootout, files restored onto a machine that never
    # loaded them. No content check can see that; ask launchd. install
    # bootstraps, so re-running it is the repair as well as the install.
    elif ! launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron.$j" >/dev/null 2>&1; then
      echo "  UNLOADED $j — plist current but launchd is not running it"
      cron_jobs install "$j" || :
    # Its FAILED line is above. A deferred install can load and record the
    # plist, then fail at `launchctl enable`: verify and launchd then read
    # fine, and only an install clears the record (sd:9826 review).
    elif [ -f "$jf" ]; then
      cron_jobs install "$j" || :
    else
      echo "  ok      $j"
    fi
  done
  if [ -n "$cw_tmp" ] && ! mv -f "$cw_tmp" "$cw_file"; then
    echo "  FAILED  $cw_file — could not be replaced; a runner job keeps the last record"
  fi
  runner_unscheduled "$jobs"
  # The reverse direction: a job dropped from (or renamed in) the profile
  # leaves its installed plist firing forever — nothing above ever looks at
  # it again. A plist under <prefix>.cron.* whose job the manifest no longer
  # lists is an orphan only when local-cron-jobs wrote it: another installer
  # can share the namespace (sd:2321), so cron_plist_ours decides, and an
  # agent it cannot place is left alone. FOREIGN and UNKNOWN are not drift
  # words: this stage cannot fix another installer's agent.
  # uninstall derives label and plist from the name alone, so it works even
  # when the .job file itself is gone.
  # A job whose job file is still here is kept and reported, not swept:
  # three hub jobs lost their profile lines, and the nightly update
  # uninstalled them silently; they stayed dead for 11 days (sd:7335).
  # DIFFERS waits for a person to pick a side, so the nightly report shows it
  # as an attention line. A hub-only job on a satellite is still swept, as
  # the agents stage's guard wants none there.
  [ "$sweep" = 1 ] || return 0
  for xp in "$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron."*.plist; do
    [ -e "$xp" ] || continue
    xj=$(basename "$xp" .plist)
    xj=${xj#"$LABEL_PREFIX.cron."}
    if ! printf '%s\n' "$jobs" | grep -qxF "$xj"; then
      owner=0
      cron_plist_ours "$xp" "$xj" || owner=$?
      case "$owner" in
        # A runner is wanted only through its steps: a dropped one has
        # given them their base calendars back (runner_unscheduled), so
        # left installed beside them it ran each step twice (sd:13877).
        # One whose chain could not be restored whole is in $jobs
        # (runner_chain), so it is not here; one whose restore failed
        # this run stays too (runner_unscheduled named it).
        0) if printf '%s\n' $unrestored_runners | grep -qxF -- "$xj"; then
             :
           elif ! { [ "${xj#runner-}" != "$xj" ] && [ -f "$ROOT/local-cron-jobs/examples/$xj.job" ]; } &&
              printf '%s\n' "$defined_jobs" | grep -qxF "$xj" &&
              ! { sd_hub_only "$LABEL_PREFIX.cron.$xj" && is_satellite && ! hub_holder; }; then
             echo "  DIFFERS $xj — has a job file, but neither this profile nor this host's folder names it; left installed: add it to $PROFILE.cron, or run local-cron-jobs/cron-jobs.sh uninstall $xj"
           else
             echo "  EXTRA   $xj — installed but no longer in this profile"
             cron_jobs uninstall "$xj" || :
           fi ;;
        1) echo "  FOREIGN $xj — not installed by local-cron-jobs; left in place" ;;
        *) echo "  UNKNOWN $xj — cannot tell who installed it; left in place" ;;
      esac
    fi
  done
}

# A tracked plist as this machine installs it: @HOME@, @LABEL@, @ROOT@
# (this checkout) and @PACK@ (the command pack checkout) replaced, so one file serves any account name and any
# checkout location. A plist without placeholders comes out unchanged, which is
# what a captured one is. Writes into $3 and prints nothing.
sed_value() { printf '%s' "$1" | sed 's/[|&\\]/\\&/g'; }
agent_render() { # label, tracked plist, rendered plist
  sed -e "s|@HOME@|$(sed_value "$HOME")|g" \
      -e "s|@LABEL@|$(sed_value "$1")|g" \
      -e "s|@ROOT@|$(sed_value "$ROOT")|g" \
      -e "s|@PACK@|$(sed_value "$SD_PACK_ROOT")|g" "$2" > "$3"
}

# The Label a plist names; exits non-zero when it names none or cannot be
# read. python3, not plutil: the suite runs on Linux too.
plist_label() { # plist path
  python3 - "$1" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as f:
        label = plistlib.load(f).get("Label")
except Exception:
    sys.exit(2)
if not isinstance(label, str) or not label:
    sys.exit(1)
print(label)
PY
}

# LaunchAgent plists captured into launchagents/. Same never-overwrite rule
# as dotfiles: a machine-local plist edit wins until capture. A captured plist
# embeds absolute paths, so it only transplants between machines with the same
# username and checkout location; a plist written with the agent_render
# placeholders transplants anywhere.
# Boots a job out. Succeeds when launchd holds no job under the label
# afterwards: the bootout did it, or the job was never loaded, which makes
# bootout fail. A job still loaded is reported FAILED and returns 1, so the
# caller does not bootstrap over it or remove its plist. A bootout that
# succeeds can return while launchd still holds the job, and a bootstrap
# then fails with exit 5 (sd:6454), so it waits up to 10 s for the label to
# leave.
agent_bootout() { # label
  ab_rc=0
  try_run launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || ab_rc=$?
  if [ "$ab_rc" -eq 0 ]; then
    [ "$APPLY" -eq 1 ] || return 0
    ab_n=0
    while launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1; do
      if [ "$ab_n" -ge 10 ]; then
        note_failure "launchctl bootout gui/$(id -u)/$1 (still loaded after ${ab_n}s)" "$ab_rc"
        return 1
      fi
      ab_n=$((ab_n + 1))
      sleep 1
    done
    return 0
  fi
  launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1 || return 0
  note_failure "launchctl bootout gui/$(id -u)/$1" "$ab_rc"
  return 1
}

# Replaces the plist of a loaded agent; launchd holds the plist it was handed,
# so the job goes out and back in. The new plist is staged beside the old one
# first: a failed copy (a full disk can leave a part file) leaves the job and
# its plist as they were. A job that will not go out keeps its old plist too.
# A rename cannot leave a part file, so after a failed rename the old plist is
# whole and is loaded back. Every failure records nothing, so the next run
# finds the same drift and retries.
agent_replace() { # label, src, dst
  run_ok backup_file "$3" || return 0
  if ! run_ok cp "$2" "$3.new" || ! agent_bootout "$1"; then
    rm -f "$3.new"
    return 0
  fi
  if run_ok mv "$3.new" "$3"; then
    record_hash "agents/$1" "$3"
  else
    rm -f "$3.new"
  fi
  run launchctl bootstrap "gui/$(id -u)" "$3"
}

stage_agents() {
  echo "== agents"
  hub_ask
  # brew services' homebrew.mxcl.herdr starts herdr from launchd, so macOS
  # charges every session's file access to herdr, whose grant each upgrade
  # drops. With no agent, the first herdr client starts the server from a
  # terminal, whose grant covers it (sd:6466). Reported, never stopped here:
  # stopping herdr ends every session on the machine.
  # A loaded service's print names it; an exit 0 alone is no evidence.
  if launchctl print "gui/$(id -u)/homebrew.mxcl.herdr" 2>/dev/null | grep -q 'homebrew\.mxcl\.herdr'; then
    echo "  DIFFERS homebrew.mxcl.herdr is loaded — launchd starts herdr, outside the terminal's grant; run 'brew services stop herdr' (it ends every herdr session); the next herdr client starts the server"
  fi
  agents=$(role_agents)
  if [ -z "$agents" ]; then
    echo "  no launch agents in this profile"
    return 0
  fi
  rendered=$(mktemp -d)
  echo "$agents" | while read -r label; do
    # A guard: no satellite profile lists a hub-only agent today, and one
    # that adds it later must not start a second dashboard.
    # Skipped, not removed: the satellite stage reports one already here.
    if sd_hub_only "$label" && is_satellite && ! hub_holder; then
      echo "  SKIP    $label — hub only, and this machine is a satellite ($PROFILE.satellite or $SD_HUB_CONFIG)"
      continue
    fi
    src=$(agent_source "$label")
    [ -n "$src" ] || src="$AGENT_DIR/$label.plist"
    dst="$HOME/Library/LaunchAgents/$label.plist"
    if [ -f "$src" ]; then
      agent_render "$label" "$src" "$rendered/$label.plist"
      src="$rendered/$label.plist"
      # launchd loads a plist under its own Label, not its file name. One
      # that differs read UNLOADED every run, and its bootstrap failed on the
      # label already loaded (sd:3547). Not installed until it matches.
      src_label=$(plist_label "$src") || src_label=
      if [ "$src_label" != "$label" ]; then
        echo "  DIFFERS $label — $AGENT_DIR/$label.plist names Label '${src_label:-none readable}'; launchd would load it under that name; fix the Label, then rerun"
        continue
      fi
    fi
    if [ ! -f "$src" ]; then
      echo "  --      $label not captured in the repo yet"
    elif [ ! -e "$dst" ]; then
      # Every other branch below prints a word the drift counter greps for.
      # This one used to print only its `run` lines, so a launch agent that
      # was never installed showed a remediation and still counted as zero
      # drift -- how one metering agent stayed missing for a day.
      echo "  MISSING $label — no plist here yet"
      # Staged and renamed, as in agent_replace: a part file left by a failed
      # copy would read as a local edit on the next run.
      if run_ok cp "$src" "$dst.new" && run_ok mv "$dst.new" "$dst"; then
        record_hash "agents/$label" "$dst"
        run launchctl bootstrap "gui/$(id -u)" "$dst"
      else
        rm -f "$dst.new"
      fi
    # The pack's `dashboard.sh install` writes the dashboard's plist (its
    # bash start, --config and env) and verifies the server it loads, so its
    # bytes are the pack's, not drift; the template only bootstraps a
    # machine without one (sd:6707). Whether launchd runs it is still asked.
    elif [ "$label" = "$LABEL_PREFIX.sd-dashboard" ]; then
      if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
        echo "  ok      $label — the pack's dashboard installer owns this plist"
      else
        echo "  UNLOADED $label — plist present but launchd is not running it"
        run launchctl bootstrap "gui/$(id -u)" "$dst"
      fi
    elif ! cmp -s "$src" "$dst"; then
      if matches_record "agents/$label" "$dst"; then
          echo "  STALE   $label — untouched here, repo moved ahead"
          agent_replace "$label" "$src" "$dst"
      elif has_record "agents/$label"; then
          if [ "$FORCE" -eq 1 ]; then
            echo "  DIFFERS $label — edited here; --force overwrites (backup kept)"
            agent_replace "$label" "$src" "$dst"
          else
            echo "  DIFFERS $label — edited here; keep it with 'capture --apply', discard it with --force"
          fi
      elif [ "$FORCE" -eq 1 ]; then
          echo "  DIFFERS $label — nothing recorded; --force overwrites (backup kept)"
          agent_replace "$label" "$src" "$dst"
      else
          echo "  DIFFERS $label — machine and repo disagree, nothing recorded says which moved; review, then 'capture --apply' or --force"
      fi
    # Same blind spot as the cron stage: a plist present and matching says
    # nothing about whether launchd is actually running it.
    elif ! launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
      echo "  UNLOADED $label — plist current but launchd is not running it"
      run launchctl bootstrap "gui/$(id -u)" "$dst"
    else
      echo "  ok      $label"
      record_hash "agents/$label" "$dst"
    fi
  done
  rm -rf "$rendered"
}

# Container names for a local-* service folder, space-separated. Most run one
# container named for the folder suffix; these do not. stage_services and
# cmd_candidates must agree on the answer, so there is one copy of the mapping
# rather than two that drift apart.
container_for() {
  case "$1" in
    local-milvus)                  echo zilliz ;;
    local-opentelemetry-collector) echo local-opentelemetry-collector ;;
    local-graphiti-mcp)            echo local-graphiti-mcp-graphiti-falkordb-1 ;;
    # Its GENAI_TRACES_MODE picks them (sd:12651): off runs none. A mode
    # it refuses keeps both, so the stage's start shows the refusal.
    local-telemetry)
      case "$(sh "$ROOT/local-telemetry/telemetry.sh" mode 2>/dev/null </dev/null)" in
        off) ;;
        external) echo local-genai-collector ;;
        *) echo local-genai-collector local-genai-phoenix ;;
      esac ;;
    *)                             echo "${1#local-}" ;;
  esac
}

# Whether service $1 runs: every one of its containers is in $2, the running
# names one per line. One stopped container of several is a stopped service
# (sd:2852). A service that runs nothing here is not running.
service_running() {
  [ -n "$(container_for "$1")" ] || return 1
  for sr_name in $(container_for "$1"); do
    printf '%s\n' "$2" | grep -qx "$sr_name" || return 1
  done
}

# service_drift SVC RUNNING: for a service whose config can change what
# runs, `<verb> <why>` when its containers run other than the config says
# (the verb fixes it), else nothing. genai-traces (sd:12651): a mode set
# and not yet applied, or containers left running in mode off; RUNNING is
# the running names, one per line. A tool that does not answer is no
# drift: its own start or status reports that.
service_drift() {
  case "$1" in local-telemetry) ;; *) return 0 ;; esac
  sdr_tool="$ROOT/local-telemetry/telemetry.sh"
  sdr_want=$(sh "$sdr_tool" mode 2>/dev/null </dev/null) || return 0
  sdr_have=$(sh "$sdr_tool" mode --applied 2>/dev/null </dev/null) || return 0
  if [ "$sdr_want" = off ]; then
    if [ -n "$sdr_have" ] ||
        printf '%s\n' "$2" | grep -qxE 'local-genai-(collector|phoenix)'; then
      echo "stop runs while GENAI_TRACES_MODE is off"
    fi
  elif [ -n "$sdr_have" ] && [ "$sdr_have" != "$sdr_want" ]; then
    echo "start runs mode $sdr_have, GENAI_TRACES_MODE is $sdr_want"
  fi
}

# A .service line is a docker service folder, or `<folder> install` for a
# tool that installs rather than runs a container (local-trellis, sd:9000):
# the stage reads that folder's `status` and --apply runs its `install`.
docker_services() {
  manifest service | awk 'NF == 1'
}

install_services() {
  manifest service | awk 'NF == 2 && $2 == "install" { print $1 }'
}

# One install tool: its status lines as they are, since each carries the
# word the drift count reads; exit 3 or 1 then runs `install`. Any other
# exit is a failed probe, which proves nothing, so nothing installs.
service_tool() {
  stt_entry="$ROOT/$1/${1#local-}.sh"
  if [ ! -x "$stt_entry" ]; then
    echo "  SKIP    $1 (no entrypoint at $1/${1#local-}.sh)"
    return 0
  fi
  stt_rc=0
  stt_out=$(bound_step 120 "$stt_entry" status 2>&1) || stt_rc=$?
  case "$stt_rc" in
    0) echo "  ok      $1 installed"; return 0 ;;
    1|3)
      [ -z "$stt_out" ] || printf '%s\n' "$stt_out" | sed 's/^/  /'
      printf '%s\n' "$stt_out" | grep -qE 'DIFFERS|MISSING|FAILED' ||
        echo "  DIFFERS $1 status exited $stt_rc"
      run "$stt_entry" install ;;
    *)
      [ -z "$stt_out" ] || printf '%s\n' "$stt_out" | sed 's/^/    /'
      echo "  FAILED  $1 status exited $stt_rc" ;;
  esac
}

stage_services() {
  echo "== services"
  manifest service | awk 'NF > 1 && !(NF == 2 && $2 == "install")' | while read -r odd; do
    echo "  SKIP    $odd (only 'install' may follow the folder)"
  done
  for tool in $(install_services); do
    service_tool "$tool"
  done
  svcs=$(docker_services)
  if [ -z "$svcs" ]; then
    [ -n "$(manifest service)" ] || echo "  no services in this profile"
    return 0
  fi
  command -v docker >/dev/null 2>&1 || { echo "  docker MISSING"; return 0; }
  # A daemon that is down lists nothing, as before; it must not end the
  # run under set -e, or no later stage runs.
  svc_running=$(docker ps --format '{{.Names}}' 2>/dev/null) || svc_running=""
  echo "$svcs" | while read -r svc; do
    name=$(echo "$svc" | sed 's/^local-//')
    entry="$ROOT/$svc/$name.sh"
    svc_drift=""
    [ ! -x "$entry" ] || svc_drift=$(service_drift "$svc" "$svc_running")
    if [ ! -x "$entry" ]; then
      echo "  SKIP    $svc (no entrypoint at $svc/$name.sh)"
    elif [ -n "$svc_drift" ]; then
      echo "  DIFFERS $svc ${svc_drift#* }"
      run "$entry" "${svc_drift%% *}"
    elif [ -z "$(container_for "$svc")" ]; then
      echo "  ok      $svc off on this machine"
    elif service_running "$svc" "$svc_running"; then
      echo "  ok      $svc running"
    else
      echo "  MISSING $svc — not running"
      run "$entry" start
    fi
  done
}

# ----------------------------------------------------------------- verbs ----

# A .node line may carry `link` (sd:4853): RELEASE_BIN's node, npm and npx
# then point at fnm's newest installed node of that major, where launchd and
# cron jobs find it (cron-jobs.sh puts ~/.local/bin on JOB_PATH). One line
# may; with two, no link changes. A file there that is not a link stays.
node_link() {
  nl_major=$(manifest node | awk '$2 == "link" { print $1 }')
  [ -n "$nl_major" ] || return 0
  nl_n=$(printf '%s\n' "$nl_major" | grep -c '^')
  if [ "$nl_n" -gt 1 ]; then
    note_failure "node: $nl_n .node lines carry link; one may, so no link changed" 1
    return 0
  fi
  case "$nl_major" in *[!0-9]*)
    note_failure "node: '$nl_major link' names no major; no link changed" 1
    return 0 ;;
  esac
  nl_v=$(fnm ls 2>/dev/null | awk -v m="$nl_major" '
    { for (i = 1; i <= NF; i++) if ($i ~ ("^v" m "\\.[0-9]+\\.[0-9]+$")) {
        split(substr($i, 2), p, ".")
        if (best == "" || p[2] + 0 > b2 || (p[2] + 0 == b2 && p[3] + 0 > b3)) { best = $i; b2 = p[2] + 0; b3 = p[3] + 0 }
      } }
    END { if (best != "") print best }' || :)
  if [ -z "$nl_v" ]; then
    echo "  MISSING node link $nl_major: fnm has no v$nl_major"
    return 0
  fi
  nl_node=$(fnm exec --using="$nl_v" -- sh -c 'command -v node' 2>/dev/null </dev/null || :)
  nl_dir=${nl_node%/node}
  if [ "$nl_dir" = "$nl_node" ] || [ ! -x "$nl_node" ]; then
    note_failure "node link $nl_major: fnm names no node for $nl_v; no link changed" 1
    return 0
  fi
  nl_ok=1
  for nl_b in node npm npx; do
    nl_dst="$RELEASE_BIN/$nl_b"
    if [ ! -e "$nl_dir/$nl_b" ]; then
      nl_ok=0
      note_failure "node link $nl_major: no $nl_b in $nl_dir; $nl_dst not changed" 1
    elif [ -L "$nl_dst" ] && [ "$(readlink "$nl_dst")" = "$nl_dir/$nl_b" ]; then
      :
    elif [ -d "$nl_dst" ] || { [ -e "$nl_dst" ] && [ ! -L "$nl_dst" ]; }; then
      nl_ok=0
      echo "  DIFFERS node link $nl_major: $nl_dst is not a symlink; left alone"
    else
      nl_ok=0
      if [ -L "$nl_dst" ]; then
        echo "  DIFFERS node link $nl_major: $nl_dst -> $(readlink "$nl_dst"), not $nl_v"
      else
        echo "  MISSING node link $nl_major: $nl_dst -> $nl_dir/$nl_b"
      fi
      run node_link_one "$nl_dir/$nl_b" "$nl_dst"
    fi
  done
  [ "$nl_ok" -eq 0 ] || echo "  ok      node link $nl_major -> $nl_v"
}

# ln -s beside the link, then mv over it: the link is never absent. A
# temporary link an interrupted run left goes first.
node_link_one() { # target, link
  rm -f "$2.link."*
  { mkdir -p "${2%/*}" && ln -s "$1" "$2.link.$$" && mv -f "$2.link.$$" "$2"; } || { rm -f "$2.link.$$"; return 1; }
}

# Developer tooling that doctor already checks for: fnm node versions,
# rtk hooks, and the mailto handler (via duti, in common.brew). Also the
# global npm CLIs of the .npm files, which status reports through this stage.
# Everything is idempotent — present things are skipped, not reinstalled.
# The hub's OTLP endpoint and protocol, the one value both agents' exports
# take (sd:6944): `telemetry.sh endpoint` answers it, on the hub its
# loopback one, on a satellite (hub.json) the hub's tailnet route
# (sd:6945). Sets TELEMETRY_ENDPOINT, TELEMETRY_PROTOCOL and
# TELEMETRY_OTEL (the claude_settings.py arguments); all three are empty
# on a machine that is neither. GENAI_TRACES_MODE=off (sd:12651) sets
# TELEMETRY_OFF=1 and TELEMETRY_OTEL=--otel-off: the stage then takes the
# export it added out of both agents, as `endpoint` prints nothing. A hub that is down drops the export; the
# OTel exporters send in the background, so no session waits on it.
telemetry_endpoint() {
  TELEMETRY_ENDPOINT="" TELEMETRY_PROTOCOL="" TELEMETRY_OTEL="" TELEMETRY_OFF=""
  if plain_hub || hub_holder; then
    te_kind=
  elif [ -e "$SD_HUB_CONFIG" ]; then
    te_kind=tailnet
  else
    return 0
  fi
  if [ "$(sh "$ROOT/local-telemetry/telemetry.sh" mode 2>/dev/null </dev/null)" = off ]; then
    TELEMETRY_OFF=1 TELEMETRY_OTEL=--otel-off
    return 0
  fi
  # Claude exports metrics and logs, codex logs: a collector with a traces
  # pipeline alone drops both (sd:6942 adds the other two).
  if ! awk '/^  pipelines:/ { p = 1; next } p && /^    metrics:/ { m = 1 } p && /^    logs:/ { l = 1 }
            END { exit !(m && l) }' "$ROOT/local-telemetry/collector.yaml" 2>/dev/null; then
    echo "  SKIP    agent telemetry: local-telemetry has no metrics and logs pipelines (sd:6942)"
    return 0
  fi
  # shellcheck disable=SC2086 # te_kind is empty or one word
  te_out=$(sh "$ROOT/local-telemetry/telemetry.sh" endpoint $te_kind 2>/dev/null </dev/null) || {
    echo "  SKIP    agent telemetry: telemetry.sh endpoint${te_kind:+ $te_kind} did not answer"
    return 0
  }
  TELEMETRY_ENDPOINT=$(printf '%s\n' "$te_out" | sed -n 's/^OTEL_EXPORTER_OTLP_ENDPOINT=//p')
  TELEMETRY_PROTOCOL=$(printf '%s\n' "$te_out" | sed -n 's/^OTEL_EXPORTER_OTLP_PROTOCOL=//p')
  [ -n "$TELEMETRY_ENDPOINT" ] && [ -n "$TELEMETRY_PROTOCOL" ] || {
    TELEMETRY_ENDPOINT="" TELEMETRY_PROTOCOL=""
    return 0
  }
  TELEMETRY_OTEL="--otel $TELEMETRY_ENDPOINT $TELEMETRY_PROTOCOL $(hostname -s | tr '[:upper:]' '[:lower:]')"
}

# The pack settings common.sdconfig and <profile>.sdconfig name, one
# `key value` line each (sd:9142): `sd config set` writes one this machine's
# pack config lacks or holds differently. The profile's line for a key wins
# over common's (manifest's `sort -u` would keep both); a profile's `!key`
# line drops common's and leaves this machine's value alone. An
# `unset key` line unsets the key here (sd:9218): only this machine's own
# `sd.*` keys, which the pack's sd_lib names, since a fleet or plugin key is
# one workflow database row for every machine. A key a file both sets and
# unsets, or whose unset line is malformed, FAILS and writes nothing.
# Only a read that answers "not set" counts as unset: any other failed read,
# or a line with no value, is a FAILED line and writes nothing.
sd_settings() {
  # Each key's winning line, profile over common; a key with a conflict or a
  # bad unset line anywhere becomes `<file> FAIL <reason>` instead.
  # A `!key` drops common's line for the key itself, set or unset alike:
  # drop_negated reads a line's first word, `unset` for an unset line.
  ss_lines=$( { profile_entries common sdconfig | sed 's/^/common /'
      profile_entries "$PROFILE" sdconfig | sed "s/^/$PROFILE /"
    } | SS_NEG="$(profile_drops "$PROFILE" sdconfig)" awk '
      BEGIN { m = split(ENVIRON["SS_NEG"], a, "\n"); for (i = 1; i <= m; i++) { sub(/^[[:space:]]+/, "", a[i]); sub(/[[:space:]].*/, "", a[i]); if (a[i] != "") neg[a[i]] = 1 } }
      { if ($2 == "unset") { k = (NF < 3) ? "unset" : $3; kind = "u" } else { k = $2; kind = "s" }
        if ($1 == "common" && (k in neg)) next
        if (kind == "u" && NF < 3 && !(k in bad)) { bad[k] = "unset needs a key"; badsrc[k] = $1 }
        else if (kind == "u" && NF > 3 && !(k in bad)) { bad[k] = "unset " k " takes no value"; badsrc[k] = $1 }
        id = $1 SUBSEP k
        if ((id in kinds) && kinds[id] != kind && !(k in bad)) { bad[k] = k " is both set and unset"; badsrc[k] = $1 }
        kinds[id] = kind
        if (!(k in at)) order[++n] = k; at[k] = $0 }
      END { for (i = 1; i <= n; i++) { k = order[i]; print (k in bad) ? badsrc[k] " FAIL " bad[k] : at[k] } }')
  [ -n "$ss_lines" ] || return 0
  ss_sd="$SD_PACK_ROOT/bin/sd"
  if [ ! -x "$ss_sd" ]; then
    echo "  SKIP    sd settings: no $ss_sd (the repos stage clones the pack)"
    return 0
  fi
  ss_err=$(mktemp)
  # The key list gates unset lines only; a failed load leaves set lines working.
  # Each per-machine key, then `held` when config.json holds it, an empty
  # value too, which `config get` reads as not set (sd:9226); else `-`.
  ss_mine=
  if printf '%s\n' "$ss_lines" | awk '$2 == "unset" { f = 1 } END { exit !f }'; then
    ss_krc=0
    # sd_lib sits in lib/sd_pack since pack sd:11310, in bin/ before it.
    ss_mine=$(bound_step 30 python3 -I -c 'import sys
sys.path[:0] = [sys.argv[1] + "/lib/sd_pack", sys.argv[1] + "/bin"]
import sd_lib
try:
    held = sd_lib.machine_config().get("config")
except Exception as error:
    print(error, file=sys.stderr)
    sys.exit(3)
held = held.get("sd") if isinstance(held, dict) else None
held = held if isinstance(held, dict) else {}
for k in sorted(set(sd_lib.CORE_CONFIG) - set(sd_lib.FLEET_KEYS)):
    print("sd." + k, "held" if k in held else "-")' "$SD_PACK_ROOT" 2>"$ss_err" </dev/null) || ss_krc=$?
    if [ "$ss_krc" -ne 0 ]; then
      # A timeout's own message is the command, inline script and all.
      # Exit 3 is the probe's own: config.json, not the key list, failed.
      ss_why="the pack's key list did not load: timed out"
      [ "$ss_krc" -eq 124 ] || ss_why=$(grep -v '^\[step ' "$ss_err" | tail -1)
      case $ss_krc in
        124) ;;
        3) ss_why="the machine config did not load: $ss_why" ;;
        *) ss_why="the pack's key list did not load: $ss_why" ;;
      esac
      note_failure "sd settings: $ss_why" 1
      ss_mine=
    fi
  fi
  printf '%s\n' "$ss_lines" | while read -r ss_from ss_key ss_want; do
    if [ "$ss_key" = FAIL ]; then
      note_failure "$ss_from.sdconfig: $ss_want" 1
      continue
    fi
    ss_unset=
    if [ "$ss_key" = unset ]; then
      ss_unset=1 ss_key=$ss_want ss_want=
    elif [ -z "$ss_want" ]; then
      note_failure "$ss_from.sdconfig: $ss_key has no value" 1
      continue
    fi
    # Keys another writer owns; a profile line would undo it on every run.
    # bulkmove sets the root to where it moved the data (and deleted the
    # old copy); cswap publishes its account each tick; the operator sets
    # the hub name after a failover.
    ss_owner=
    case "$ss_key" in
      sd.bulk_storage_root) ss_owner="the bulkmove stage's" ;;
      sys.cswap_account) ss_owner="local-cswap's" ;;
      sd.hub_name) ss_owner="the hub role's" ;;
      sd.tmp_disk) ss_owner="the tmpdisk stage's" ;;
    esac
    if [ -n "$ss_owner" ]; then
      note_failure "$ss_from.sdconfig: $ss_key is $ss_owner to set" 1
      continue
    fi
    if [ -n "$ss_unset" ] && [ -z "$ss_mine" ]; then
      continue  # the key list did not load: FAILED above, and nothing is unset
    fi
    if [ -n "$ss_unset" ] && ! printf '%s\n' "$ss_mine" | awk -v k="$ss_key" '$1 == k { f = 1 } END { exit !f }'; then
      note_failure "$ss_from.sdconfig: $ss_key is no per-machine sd setting (a fleet or plugin key is one row for every machine)" 1
      continue
    fi
    # stderr apart: a warning on a good read is no part of the value.
    ss_rc=0
    ss_have=$(bound_step 30 "$ss_sd" config get "$ss_key" 2>"$ss_err" </dev/null) || ss_rc=$?
    if [ "$ss_rc" -ne 0 ]; then
      if grep -qF "$ss_key is not set" "$ss_err"; then
        ss_have=
      else
        note_failure "sd config get $ss_key: $(head -1 "$ss_err")" "$ss_rc"
        continue
      fi
    fi
    if [ -n "$ss_unset" ]; then
      if [ -n "$ss_have" ]; then
        echo "  DIFFERS sd setting $ss_key is $ss_have, want unset"
        run bound_step 30 "$ss_sd" config unset "$ss_key"
      elif printf '%s\n' "$ss_mine" | awk -v k="$ss_key" '$1 == k && $2 == "held" { f = 1 } END { exit !f }'; then
        echo "  DIFFERS sd setting $ss_key holds an empty value, want unset"
        run bound_step 30 "$ss_sd" config unset "$ss_key"
      else
        echo "  ok      sd setting $ss_key unset"
      fi
    elif [ "$ss_have" = "$ss_want" ]; then
      echo "  ok      sd setting $ss_key=$ss_want"
    else
      echo "  DIFFERS sd setting $ss_key is ${ss_have:-unset}, want $ss_want"
      run bound_step 30 "$ss_sd" config set "$ss_key" "$ss_want"
    fi
  done
  rm -f "$ss_err"
}

# The env.sh block that gives headless claude the setup token of the account
# cswap made active (sd:9905): one Keychain item per account
# (service claude-code-oauth-token-<email>, account <organizationUuid>: an
# account is its email and its organization), the plain item its fallback. Quoted
# heredoc: the block expands when env.sh is sourced, never here. No line may
# fail: a `set -e` shell that sources env.sh (cron jobs) would stop there.
# The block turns xtrace off around the key and back on after: the Bash
# profile and zsh source env.sh directly, past st_shell_env.
claude_token_block_text() {
  cat <<'TOKENEOF'
# >>> machine-setup: claude token per cswap account (sd:9905)
# One `claude setup-token` key per account in the Keychain, stored by
# `cswap.sh keys` under its email and organization; headless runs follow
# the account in ~/.claude.json. No xtrace while the key is read.
# Its own flag: the secrets load block around it keeps __st_x (sd:13063).
_cc_x=; case $- in *x*) _cc_x=1; set +x;; esac
# One read of ~/.claude.json: cswap may swap it between two reads.
_cc_json="$(cat "$HOME/.claude.json" 2>/dev/null)" || _cc_json=
_cc_acct="$(printf '%s' "$_cc_json" | /usr/bin/plutil -extract oauthAccount.emailAddress raw -o - - 2>/dev/null)" || _cc_acct=
_cc_org="$(printf '%s' "$_cc_json" | /usr/bin/plutil -extract oauthAccount.organizationUuid raw -o - - 2>/dev/null)" || _cc_org=
export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="$( { [ -n "$_cc_acct" ] && [ -n "$_cc_org" ] && security find-generic-password -s "claude-code-oauth-token-$_cc_acct" -a "$_cc_org" -w 2>/dev/null; } || security find-generic-password -s claude-code-oauth-token -w 2>/dev/null)"
unset _cc_json _cc_acct _cc_org
[ -z "$_cc_x" ] || set -x; unset _cc_x
# <<< machine-setup: claude token per cswap account
TOKENEOF
}

# The old one-line export the block replaces, and any line that sets the
# variable: the check and the write match lines by these.
CTB_OLD_ERE='^[[:space:]]*export[[:space:]]+CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="\$\(security find-generic-password -s claude-code-oauth-token -w( 2>/dev/null)?\)"[[:space:]]*$'
CTB_ANY_ERE='^[[:space:]]*(export[[:space:]]+)?CUSTOM_CLAUDE_CODE_OAUTH_TOKEN='

# Replace the old export in env.sh with the block, and no other line. The
# write trusts no earlier read (sd:13077): it takes one snapshot, finds
# the export again in it by its text (the one line that sets the
# variable), writes a 600 temp file in the same folder, and renames only
# while env.sh still equals the snapshot, so a save in between wins and
# the next run migrates. A crash leaves the old file whole. Text reaches
# awk through the environment and the file on stdin, as below.
claude_token_block_write() { # env.sh
  ctw_tmp="$1.sd9905.$$"
  ctw_snap="$1.sd9905.$$.read"
  ctw_new=$(claude_token_block_text) || return 1
  if (umask 077
      cat "$1" > "$ctw_snap" || exit 1
      # awk drops a line's bytes from a NUL on: such a file is not
      # rewritten here.
      tr -d '\000' < "$ctw_snap" | cmp -s - "$ctw_snap" || exit 1
      # 1 when the last byte is a newline: the copy ends as the file does.
      ctw_nl=$(tail -c 1 "$ctw_snap" | wc -l | tr -d ' ')
      CTW_OLD=$CTB_OLD_ERE CTW_ANY=$CTB_ANY_ERE CTW_NEW=$ctw_new CTW_NL=$ctw_nl awk '
        $0 ~ ENVIRON["CTW_ANY"] { any++ }
        { line = $0 }
        $0 ~ ENVIRON["CTW_OLD"] { old++; line = ENVIRON["CTW_NEW"] }
        { printf "%s%s", (NR > 1 ? "\n" : ""), line }
        END {
          if (old != 1 || any != 1) exit 1
          if (ENVIRON["CTW_NL"] == 1) printf "\n"
        }' < "$ctw_snap" > "$ctw_tmp" || exit 1
      cmp -s "$ctw_snap" "$1") &&
      mv "$ctw_tmp" "$1"; then
    rm -f "$ctw_snap"
    return 0
  fi
  rm -f "$ctw_tmp" "$ctw_snap"
  return 1
}

# The two flag lines of the block before sd:13063.
CTB_OLD_OPEN='case $- in *x*) __st_x=1; set +x;; esac'
CTB_OLD_CLOSE='[ -n "${__st_x-}" ] && set -x; unset __st_x'

# Rewrite the old block's two flag lines in env.sh to the block's own
# flag, and no other byte: the operator may have edited the rest of the
# block (sd:13063). The write trusts no earlier read: it takes one
# snapshot of the file, finds the lines again in it by their exact text
# (one start marker, open, close, end marker, in that order, each once),
# and renames only while env.sh still equals the snapshot, so a save in
# between wins and the next run migrates. Text reaches awk through the
# environment and the file on stdin: -v would read a backslash in a
# path or a line as an escape.
claude_token_flag_write() { # env.sh
  ctf_tmp="$1.sd13063.$$"
  ctf_snap="$1.sd13063.$$.read"
  ctf_new=$(claude_token_block_text) || return 1
  if (umask 077
      cat "$1" > "$ctf_snap" || exit 1
      # awk drops a line's bytes from a NUL on: such a file is not
      # rewritten here (sd:13126).
      tr -d '\000' < "$ctf_snap" | cmp -s - "$ctf_snap" || exit 1
      # 1 when the last byte is a newline: the copy ends as the file does.
      ctf_nl=$(tail -c 1 "$ctf_snap" | wc -l | tr -d ' ')
      CTF_OPEN=$CTB_OLD_OPEN CTF_CLOSE=$CTB_OLD_CLOSE CTF_NEW=$ctf_new CTF_NL=$ctf_nl awk '
        BEGIN {
          n = split(ENVIRON["CTF_NEW"], new, "\n")
          start = new[1]; end = new[n]
          for (i = 1; i <= n; i++) {
            if (index(new[i], "_cc_x=1; set +x")) new_o = new[i]
            if (index(new[i], "|| set -x; unset _cc_x")) new_c = new[i]
          }
          if (new_o == "" || new_c == "") { bad = 1; exit 1 }
        }
        { line = $0 }
        $0 == start { if (seen != 0) bad = 1; seen = 1 }
        $0 == ENVIRON["CTF_OPEN"] { if (seen != 1) bad = 1; seen = 2; line = new_o }
        $0 == ENVIRON["CTF_CLOSE"] { if (seen != 2) bad = 1; seen = 3; line = new_c }
        $0 == end { if (seen != 3) bad = 1; seen = 4 }
        line == $0 && index($0, "__st_x=1; set +x") { bad = 1 }
        { printf "%s%s", (NR > 1 ? "\n" : ""), line }
        END {
          if (bad || seen != 4) exit 1
          if (ENVIRON["CTF_NL"] == 1) printf "\n"
        }' < "$ctf_snap" > "$ctf_tmp" || exit 1
      cmp -s "$ctf_snap" "$1") &&
      mv "$ctf_tmp" "$1"; then
    rm -f "$ctf_snap"
    return 0
  fi
  rm -f "$ctf_tmp" "$ctf_snap"
  return 1
}

# Turns the old one-line export, which read one item for every account, into
# the block, and changes no other line. The block's marker or a hand-written
# per-account read is ok. Any other CUSTOM_CLAUDE_CODE_OAUTH_TOKEN line is
# named by number only: it may hold a key, which no output shows.
claude_token_block() {
  ctb_env="$HOME/.config/shell/env.sh"
  [ -f "$ctb_env" ] || return 0
  # A hand-written block is left as it is. A read by email alone, with no
  # -a, is drift even under the marker: cswap.sh keys stores one item per
  # email and organization, and an older same-name item shadows it
  # (sd:9940). The stage prints the block to paste in its place.
  # shellcheck disable=SC2016 # the literal text of a hand-written read
  ctb_email=$(grep -nF 'claude-code-oauth-token-$' "$ctb_env" | grep -vE '[[:space:]]-a[[:space:]]' | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_email" ]; then
    echo "  DIFFERS ~/.config/shell/env.sh line ${ctb_email% } reads the claude token by email alone — an older item of that name shadows the key cswap.sh keys stored for the organization; replace the block by hand with:"
    claude_token_block_text | sed 's/^/            /'
    unset ctb_env ctb_email
    return 0
  fi
  # The block before sd:13063 shared __st_x with the secrets load block
  # it sits inside and unset it: under set -u the load block's cleanup
  # then aborted env.sh. One open and one close flag line, in order,
  # inside one start and one end marker, are rewritten, and no other
  # line: the operator may have edited the block. Else it is named.
  ctb_s=$(grep -nxF '# >>> machine-setup: claude token per cswap account (sd:9905)' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_e=$(grep -nxF '# <<< machine-setup: claude token per cswap account' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_o=$(grep -nF '__st_x=1; set +x' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_c=$(grep -nF 'set -x; unset __st_x' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_o" ]; then
    ctb_s=${ctb_s% } ctb_e=${ctb_e% } ctb_o=${ctb_o% } ctb_c=${ctb_c% }
    # The exact lines too: a hand-edited flag line is the operator's.
    ctb_xo=$(grep -nxF "$CTB_OLD_OPEN" "$ctb_env" | cut -d: -f1)
    ctb_xc=$(grep -nxF "$CTB_OLD_CLOSE" "$ctb_env" | cut -d: -f1)
    case "$ctb_s$ctb_e$ctb_o$ctb_c" in
      *' '*) ctb_ok= ;;
      *) ctb_ok=1 ;;
    esac
    if [ -n "$ctb_ok" ] && [ -n "$ctb_s" ] && [ -n "$ctb_e" ] && [ -n "$ctb_c" ] &&
        [ "$ctb_xo" = "$ctb_o" ] && [ "$ctb_xc" = "$ctb_c" ] &&
        [ "$ctb_s" -lt "$ctb_o" ] && [ "$ctb_o" -lt "$ctb_c" ] && [ "$ctb_c" -lt "$ctb_e" ]; then
      echo "  DIFFERS ~/.config/shell/env.sh lines $ctb_o and $ctb_c hold the old claude token block's flag, which aborts env.sh under set -u"
      ctb_real=$ctb_env
      while [ -L "$ctb_real" ]; do
        ctb_link=$(readlink "$ctb_real")
        case "$ctb_link" in
          /*) ctb_real=$ctb_link ;;
          *) ctb_real=$(dirname "$ctb_real")/$ctb_link ;;
        esac
      done
      run claude_token_flag_write "$ctb_real"
    else
      echo "  WARN    ~/.config/shell/env.sh line $ctb_o sets __st_x outside one machine-setup block — replace that block by hand with the one in local-machine-setup/machine-setup.sh"
    fi
    unset ctb_env ctb_s ctb_e ctb_o ctb_c ctb_xo ctb_xc ctb_ok ctb_real ctb_link
    return 0
  fi
  # shellcheck disable=SC2016 # the literal text of a hand-written block
  if grep -qF '# >>> machine-setup: claude token per cswap account' "$ctb_env" ||
      grep -qF -- '-s "claude-code-oauth-token-$_cc_acct" -a "$_cc_org"' "$ctb_env"; then
    echo "  ok      ~/.config/shell/env.sh reads the claude token per account"
    return 0
  fi
  ctb_old=$(grep -nE "$CTB_OLD_ERE" "$ctb_env" | cut -d: -f1)
  ctb_any=$(grep -nE "$CTB_ANY_ERE" "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_old" ] && [ "$ctb_any" = "$ctb_old " ]; then
    echo "  DIFFERS ~/.config/shell/env.sh line $ctb_old reads one claude token for every account"
    # A symlinked env.sh is changed in its target: a rename over the link
    # would leave a copy here and the managed file unchanged.
    # The [ -f ] above already failed for a dangling or looping link.
    ctb_real=$ctb_env
    while [ -L "$ctb_real" ]; do
      ctb_link=$(readlink "$ctb_real")
      case "$ctb_link" in
        /*) ctb_real=$ctb_link ;;
        *) ctb_real=$(dirname "$ctb_real")/$ctb_link ;;
      esac
    done
    run claude_token_block_write "$ctb_real"
  elif [ -n "$ctb_any" ]; then
    echo "  WARN    ~/.config/shell/env.sh line ${ctb_any% } sets CUSTOM_CLAUDE_CODE_OAUTH_TOKEN its own way — store the key with cswap.sh keys and replace the line with the block in local-machine-setup/machine-setup.sh (edit by hand)"
  fi
  unset ctb_env ctb_email ctb_old ctb_any ctb_real ctb_link
}

# herdr's agent hooks, which cswap and local-herdr read agent state through
# (sd:11173). `herdr integration status` prints one line per integration:
# `<name>[ (experimental)]: current (vN) (<path>)`, `not installed (<path>)`
# or `outdated (vN < vM) (<path>)` (herdr 0.9.5). claude and codex are
# installed where their CLI is; any other one is reinstalled only when it
# is installed and not current, so an upgrade refreshes every hook in use.
herdr_integrations() {
  command -v herdr >/dev/null 2>&1 || return 0
  hi_rc=0
  hi_out=$(bound_step 60 herdr integration status 2>/dev/null) || hi_rc=$?
  if [ "$hi_rc" -ne 0 ] || ! printf '%s\n' "$hi_out" | grep -q ': '; then
    echo "  MISSING herdr integration status (read failed, exit $hi_rc; nothing installed)"
    return 0
  fi
  printf '%s\n' "$hi_out" | while IFS= read -r hi_line; do
    hi_name=${hi_line%%: *}
    hi_name=${hi_name% (experimental)}
    hi_state=${hi_line#*: }
    # A name goes to `herdr integration install` only in herdr's own shape.
    printf '%s\n' "$hi_name" | grep -qxE '[a-z][a-z0-9-]*' || continue
    case "$hi_state" in
      "current ("*)
        hi_ver=${hi_state#current (}
        echo "  ok      herdr integration $hi_name (${hi_ver%%)*})"
        ;;
      "not installed"*)
        case "$hi_name" in claude|codex) ;; *) continue ;; esac
        command -v "$hi_name" >/dev/null 2>&1 || continue
        echo "  MISSING herdr integration $hi_name"
        run bound_step 60 herdr integration install "$hi_name"
        ;;
      *)
        # `outdated (v9 < v11) (<path>)` gives `v9 < v11`; a state herdr
        # adds later is printed as it reads, less its path.
        case "$hi_state" in
          "outdated ("*) hi_why=${hi_state#outdated (}; hi_why=${hi_why%%)*} ;;
          *) hi_why=${hi_state% (/*} ;;
        esac
        echo "  DIFFERS herdr integration $hi_name ($hi_why); the new hook loads only in sessions started after the update"
        run bound_step 60 herdr integration install "$hi_name"
        ;;
    esac
  done
}

stage_tooling() {
  echo "== tooling"
  sd_settings
  claude_token_block
  if command -v fnm >/dev/null 2>&1; then
    have=$(fnm ls 2>/dev/null || :)
    for v in $(node_versions); do
      case "$have" in
        *"v$v."*) echo "  ok      node $v (fnm)" ;;
        *)
          echo "  MISSING node $v (fnm)"
          run fnm install "$v"
          ;;
      esac
    done
    if pins=$(node_pins); then
      printf '%s\n' "$pins" | while read -r pv pr; do
        [ -n "$pv" ] || continue
        if node_pin_have "$have" "$pv"; then
          echo "  ok      node $pv (fnm, pinned by $pr/.node-version)"
        else
          echo "  MISSING node $pv (fnm, pinned by $pr/.node-version)"
          run fnm install "$pv"
        fi
      done
    else
      echo "  SKIP    node pins: sd-db repo list --managed failed"
    fi
    node_link
  else
    echo "  SKIP    fnm not installed (brew stage provides it)"
  fi
  # A package is present when npm ls prints its path; npm's exit code says
  # neither way: npm 10 exits 0 on a miss, npm 11 exits 1 for a present
  # package in a tree with problems. Any other code is a failed probe.
  npm_pkgs=$(manifest npm)
  if [ -z "$npm_pkgs" ]; then
    :
  elif ! nb=$(brew_node_bin); then
    echo "  MISSING npm (none from a Homebrew node formula in the brew manifest; the brew stage installs it)"
  else
    # The keg's bin first, in a subshell: npm is a `#!/usr/bin/env node`
    # script, and a node@<major> is keg-only, so `env` would find fnm's node
    # or none.
    (
      PATH="$nb:$PATH"
      for p in $npm_pkgs; do
        np_rc=0
        np_out=$(bound_step 60 npm ls -g --depth=0 --parseable "$p" 2>/dev/null) || np_rc=$?
        if [ "$np_rc" -gt 1 ]; then
          note_failure "npm ls -g $p: presence unknown, nothing installed" "$np_rc"
        elif printf '%s\n' "$np_out" | grep -q .; then
          echo "  ok      npm $p"
        else
          echo "  MISSING npm $p"
          run bound_step 600 npm install -g "$p"
        fi
      done
    )
  fi
  # Xcode ships without the Metal compiler; a formula built with custom
  # kernels (omlx) fails without it. Every profile that installs Xcode
  # (App Store id 497799835) gets the component.
  if manifest mas | grep -q '^497799835[[:space:]]'; then
    if ! bound_step 60 xcodebuild -version >/dev/null 2>&1; then
      echo "  SKIP    Metal toolchain: xcodebuild fails (Xcode not installed yet, or not selected: sudo xcode-select -s /Applications/Xcode.app)"
    elif bound_step 60 xcrun metal --version >/dev/null 2>&1; then
      echo "  ok      Metal toolchain"
    else
      echo "  MISSING Metal toolchain (xcodebuild -downloadComponent MetalToolchain, about 840 MB)"
      run bound_step 1800 xcodebuild -downloadComponent MetalToolchain
    fi
  fi
  if command -v rtk >/dev/null 2>&1; then
    if [ -f "$HOME/.claude/settings.json" ] && grep -q 'rtk' "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      rtk hook present in ~/.claude/settings.json"
    else
      echo "  MISSING rtk hook in ~/.claude/settings.json"
      run rtk init -g
    fi
    if [ -f "$HOME/.gemini/hooks/rtk-hook-gemini.sh" ]; then
      echo "  ok      rtk hook present for Gemini CLI"
    else
      echo "  MISSING rtk hook for Gemini CLI"
      run rtk init -g --gemini
    fi
    # rtk warns "No hook installed" unless the Claude hook is its bare form;
    # ours is guarded (sd:9714), so the warning is false. Turn it off in
    # rtk's config, never by `rtk init -g`: that adds an unguarded hook
    # (sd:13212). rtk names its config file on the first line of `rtk config`.
    rtk_toml=$(rtk config 2>/dev/null | sed -n '1s/^Config: //p')
    case $rtk_toml in
      /*)
        gap=$(python3 "$DIR/claude_settings.py" rtk-missing "$rtk_toml" 2>/dev/null) \
          || gap="DIFFERS rtk config not checked"
        case $gap in
          '') echo "  ok      rtk [hooks] suppress_hook_warning" ;;
          DIFFERS*) echo "  $gap" ;;
          *)
            case $gap in MISSING*) echo "  MISSING rtk [hooks] suppress_hook_warning" ;;
              *) echo "  STALE   rtk [hooks] suppress_hook_warning" ;; esac
            if run_ok backup_file "$rtk_toml"; then
              run python3 "$DIR/claude_settings.py" rtk-merge "$rtk_toml"
            fi
            ;;
        esac
        ;;
      *) echo "  SKIP    rtk config names no config file" ;;
    esac
    # No codex branch, deliberately. rtk has no hook for Codex — `rtk init -g
    # --codex` writes only prose: its own ~/.codex/RTK.md plus an `@RTK.md`
    # include in AGENTS.md. local-agent-prompt already distributes the RTK
    # section of prompt/shared.md into that same AGENTS.md, so the two
    # collided: rtk's `## Verification` is an install-check while shared.md's
    # `# Verification` is the verification discipline, and codex was handed
    # both under one heading.
    #
    # It also recurred. The old guard here was "does ~/.codex/RTK.md exist",
    # so deleting the duplicate made this stage recreate it on the next run.
    # Twice in one day. The other two branches guard on a hook file and are
    # kept: the hook is the part that does work no prompt text can.
    echo "  ok      codex RTK instructions come from prompt/shared.md (see local-agent-prompt)"
  else
    echo "  SKIP    rtk not installed"
  fi
  herdr_integrations
  # The Claude Code HUD, on every profile: the claude-hud plugin, a
  # statusLine that runs local-statusline, which wraps the plugin, and the
  # plugin's display options in ~/.claude/plugins/claude-hud/config.json.
  # Each gap prints MISSING so --fail-on-drift sees it. The config is seeded
  # from local-statusline's example only when nothing is at that path, so an
  # operator's own config is never overwritten (sd:2929), except that the
  # speed readout is switched off (sd:6069).
  if command -v claude >/dev/null 2>&1; then
    if ls -d "$HOME"/.claude/plugins/cache/*/claude-hud/*/ >/dev/null 2>&1; then
      echo "  ok      claude-hud plugin"
    else
      echo "  MISSING claude-hud plugin"
      if [ -d "$HOME/.claude/plugins/marketplaces/claude-hud" ] \
        || run_ok claude plugin marketplace add jarrodwatts/claude-hud; then
        run claude plugin install claude-hud@claude-hud
      fi
    fi
    hud_config="$HOME/.claude/plugins/claude-hud/config.json"
    if [ -e "$hud_config" ] || [ -L "$hud_config" ]; then
      echo "  ok      claude-hud config"
    else
      echo "  MISSING claude-hud config"
      if run_ok mkdir -p "${hud_config%/*}"; then
        run cp -n "$ROOT/local-statusline/claude-hud.config.example.json" "$hud_config"
      fi
    fi
    # Two options are kept in an existing config too, on every profile: the
    # speed readout (`out: N tok/s`) stays off (sd:6069) and the model's
    # effort level stays on (sd:13970; the plugin's default is off). Every
    # other option stays as the operator set it.
    if [ -f "$hud_config" ]; then
      if hud_gaps=$(python3 "$DIR/claude_settings.py" hud-missing "$hud_config" 2>/dev/null); then
        if [ -n "$hud_gaps" ]; then
          printf '%s\n' "$hud_gaps" | sed 's/^/  DIFFERS claude-hud /'
          run python3 "$DIR/claude_settings.py" hud-merge "$hud_config"
        fi
      else
        echo "  DIFFERS claude-hud config is not a JSON object with a display object; not checked"
      fi
    fi
    if [ ! -f "$HOME/.claude/settings.json" ]; then
      echo "  SKIP    statusLine not set (no ~/.claude/settings.json; start claude once)"
    elif grep -q 'local-statusline/statusline.sh render' "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      statusLine -> local-statusline"
    else
      echo "  MISSING statusLine -> local-statusline"
      run sh "$ROOT/local-statusline/statusline.sh" install
    fi
    # The settings baseline in claude_settings.py, the same on every machine:
    # deny rules (secret reads, GitHub issues, claude-mem work state), no
    # attribution lines, the `sd today` hook, the checkout_guard.py hook
    # (sd:6001), the rtk hook guarded off in builders (sd:9714),
    # UV_CACHE_DIR, the sessions' own uv cache (sd:9848),
    # and DISABLE_AUTOUPDATER (the
    # weekly `brew upgrade --cask --greedy` moves the claude-code@latest
    # cask). It adds missing entries after a
    # backup and never touches the operator's own.
    # On the hub the baseline adds the OTel export to genai-traces (sd:6944);
    # telemetry_endpoint reads the one endpoint codex gets too.
    telemetry_endpoint
    if [ -f "$HOME/.claude/settings.json" ]; then
      # shellcheck disable=SC2086 # TELEMETRY_OTEL is empty, --otel-off or --otel and three words
      if gaps=$(python3 "$DIR/claude_settings.py" missing "$HOME/.claude/settings.json" $TELEMETRY_OTEL 2>/dev/null); then
        if [ -z "$gaps" ]; then
          echo "  ok      settings.json baseline"
        else
          printf '%s\n' "$gaps" | sed -e 's/^STALE /  STALE   settings.json /' -e t -e 's/^/  MISSING settings.json /'
          if run_ok backup_file "$HOME/.claude/settings.json"; then
            # shellcheck disable=SC2086
            run python3 "$DIR/claude_settings.py" merge "$HOME/.claude/settings.json" $TELEMETRY_OTEL
          fi
        fi
      else
        echo "  DIFFERS settings.json is not valid JSON; baseline not checked"
      fi
    fi
  else
    # Claude Code is the claude-code@latest cask on every profile, so a
    # machine without it is drift, not a SKIP (sd:4738). The brew stage
    # installs what the profile lists; this names the gap for status.
    echo "  MISSING claude (brew install --cask claude-code@latest)"
  fi
  # sd is the one work-state store, so claude-mem's own stays off
  # (sd:5995); its default is on. The plugin writes this file on its first
  # run, and a machine without it has no claude-mem to switch off.
  # Opt-in (sd:11296) governs installing claude-mem; this switch installs
  # nothing, so it holds on every profile.
  claude_mem="$HOME/.claude-mem/settings.json"
  if [ -f "$claude_mem" ]; then
    self_update_json "$claude_mem" CLAUDE_MEM_WORK_STATE_ENABLED '"false"'
  else
    echo "  SKIP    no $claude_mem (claude-mem not set up)"
  fi
  # Codex on the hub exports its logs to the same endpoint, prompts left out
  # (sd:6944). The [otel] table is the source's: another one is replaced.
  codex_toml="$HOME/.codex/config.toml"
  if [ -n "$TELEMETRY_OFF" ] && command -v codex >/dev/null 2>&1 && [ -f "$codex_toml" ]; then
    gap=$(python3 "$DIR/claude_settings.py" codex-missing "$codex_toml" --off 2>/dev/null) \
      || gap="DIFFERS codex config.toml does not read; [otel] not checked"
    case $gap in
      '') echo "  ok      codex config.toml [otel] (telemetry off)" ;;
      DIFFERS*) echo "  $gap" ;;
      *)
        echo "  STALE   codex config.toml [otel] (telemetry off)"
        if run_ok backup_file "$codex_toml"; then
          run python3 "$DIR/claude_settings.py" codex-merge "$codex_toml" --off
        fi
        ;;
    esac
  elif [ -n "$TELEMETRY_ENDPOINT" ] && command -v codex >/dev/null 2>&1 && [ -f "$codex_toml" ]; then
    gap=$(python3 "$DIR/claude_settings.py" codex-missing "$codex_toml" "$TELEMETRY_ENDPOINT" "$TELEMETRY_PROTOCOL" 2>/dev/null) \
      || gap="DIFFERS codex config.toml does not read; [otel] not checked"
    case $gap in
      '') echo "  ok      codex config.toml [otel]" ;;
      DIFFERS*) echo "  $gap" ;;
      *)
        case $gap in MISSING*) echo "  MISSING codex config.toml [otel]" ;; *) echo "  STALE   codex config.toml [otel]" ;; esac
        if run_ok backup_file "$codex_toml"; then
          run python3 "$DIR/claude_settings.py" codex-merge "$codex_toml" "$TELEMETRY_ENDPOINT" "$TELEMETRY_PROTOCOL"
        fi
        ;;
    esac
  fi
  # opencode gets the same secret-read denies as a top-level permission.read
  # block, inserted as text so the operator's comments stay. A file with its
  # own top-level permission block is reported, not edited. Codex has no user
  # layer for this: its deny_read lives in the root-owned requirements.toml.
  opencode_json="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
  if command -v opencode >/dev/null 2>&1 && [ -f "$opencode_json" ]; then
    if gaps=$(python3 "$DIR/claude_settings.py" opencode-missing "$opencode_json" 2>/dev/null); then
      case $gaps in
        '') echo "  ok      opencode.json read denies" ;;
        has*) echo "  DIFFERS opencode.json $gaps" ;;
        *)
          printf '%s\n' "$gaps" | sed 's/^/  MISSING opencode.json /'
          if run_ok backup_file "$opencode_json"; then
            run python3 "$DIR/claude_settings.py" opencode-merge "$opencode_json"
          fi
          ;;
      esac
    else
      echo "  DIFFERS opencode.json does not parse; read denies not checked"
    fi
  fi
  if command -v duti >/dev/null 2>&1; then
    # duti -x only answers for file extensions; URL-scheme handlers have to
    # be read back from the LaunchServices store.
    # LaunchServices stores the bundle id lower-cased, hence -i.
    mh=$(mailto_handler)
    if defaults read com.apple.LaunchServices/com.apple.launchservices.secure LSHandlers 2>/dev/null \
       | grep -B2 'LSHandlerURLScheme = .*mailto' | grep -qiF "\"$mh\""; then
      echo "  ok      mailto handler is $mh"
    else
      echo "  DIFFERS mailto handler is not $mh"
      run duti -s "$mh" mailto:
    fi
  else
    echo "  SKIP    duti not installed (it is in common.brew)"
  fi
}

# The database and the dashboard's private route — the two pieces of
# one-database design (sd:234; `git show 8aef46ba:docs/work/2026-09-05-one-database-one-front-door/prd.md`) that the `agents` stage
# cannot build. A profile's .agent lists <prefix>.sd-dashboard, and that
# stage installs and loads it; what the agent cannot do for itself is create the database it opens or the tailscale
# serve route the dashboard's HTTPS front door sits behind. Gated on the
# profile listing the sd agent: a machine without it has no database to
# initialise and no port to route.
#
# Both comparisons print a word the drift counter greps for. Whether the
# dashboard answers and the schema versions agree is
# doctor's question (doctor_sd below); this stage asks only whether the
# pieces exist, which is the question `update --apply` can act on.
#
# One database path, and not an override: `sd-db init` creates this file
# and no other, and the library and the dashboard both default to
# it. An SD_DB_PATH used to move it here alone, so the stage and doctor
# could check a file no agent opened (sd:1177). A service config that names
# another `database` is reported instead; see sd_database_elsewhere.
SD_DB="$HOME/.local/share/sd/sd.db"
SD_DASHBOARD_PORT="${SD_DASHBOARD_PORT:-8767}"
SD_DASHBOARD_HTTPS_PORT="${SD_DASHBOARD_HTTPS_PORT:-8443}"
SD_PACK_ROOT="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}"

sd_in_profile() { manifest agent | grep -qxF "$LABEL_PREFIX.sd-dashboard"; }
# The satellite's selector (`sd_db.hub`); on the hub its presence is drift.
SD_HUB_CONFIG="$HOME/.config/sd/hub.json"
# The hub's own launchd jobs, by label suffix: the one list of what a
# satellite never runs (prd R5 of the second-machine plan). The cron jobs
# are the backups and the nightly shadow sync, whose lock sits beside the
# database; the cron stage installs them under `<prefix>.cron.`.
# The satellite stage reports each one present as EXTRA; the agents and cron
# stages skip each one on a satellite.
# The full role (sd:5986) adds the nightly builder, which writes the
# database, as needs-sweep-nightly and skill-intake-weekly do. workspace-mcp and its watch job
# left the list: the work satellite runs them too, from its own profile,
# so the role no longer moves them (sd:11919). The hub's other host jobs stay
# off the list: they pause until the hub returns (#31095). build-dispatch is off it too: each lane host
# runs its own tick for its own lanes (sd:7932); the role still moves it.
# runner-backup-nightly runs sd-db-backup and offsite-verify, manual
# since sd:13704: without it a promoted hub took no nightly backup.
SD_HUB_ONLY_AGENTS="sd-dashboard sd-serve cron.sd-db-backup cron.sd-db-backup-hourly cron.offsite-verify cron.mirror-sync-nightly cron.mirror-sync-nas cron.shadow-sync-nightly cron.runner-backup-nightly cron.night-build cron.needs-sweep-nightly cron.skill-intake-weekly"
# Hub jobs whose bundled example runs as it is: a plain hub installs them
# with no profile line, seeded from local-cron-jobs/examples. A role job
# here also reads ready on a standby with no job file, since step 8's cron
# stage seeds it; the other role jobs need the machine's own file
# (sd:9764 review). mirror-sync-nas left sd-db-backup, which every hub
# profile names, for its own job, which none does (sd:10899).
SD_HUB_ROLE_SEEDED="needs-sweep-nightly mirror-sync-nas skill-intake-weekly runner-backup-nightly"
sd_hub_only() { # label
  for sho in $SD_HUB_ONLY_AGENTS; do [ "$1" = "$LABEL_PREFIX.$sho" ] && return 0; done
  return 1
}
# This machine names an sd hub: its profile's `.satellite` or hub.json does.
# The one test the agents, cron and satellite stages share (sd:3547): the
# agents stage once keyed on hub.json alone, the cron stage on nothing, so a
# satellite installed a hub-only job the satellite stage then reported.
is_satellite() {
  [ -n "$(manifest satellite)" ] || [ -e "$SD_HUB_CONFIG" ]
}
# The hub role as a state, not a profile (hub failover, sd:4012). A machine
# holds it while hub.json is gone, the database is here and `sd-db fence`
# reads holder; `off`, an unset sd.hub_name, is not enough, since promote
# takes the name before it installs the role. Any profile can hold it: a
# repaired hub takes the role back with its hub profile (round 2). Asked once
# per run: call it in the main shell before any pipeline, where a subshell
# would ask again.
hub_holder() {
  if [ -z "${HUB_HOLDER:-}" ]; then
    HUB_HOLDER=no
    if [ ! -e "$SD_HUB_CONFIG" ] && [ -f "$SD_DB" ]; then
      # A fence that cannot be read is no answer: HUB_FENCE=unread lets
      # the cron sweep keep the role's jobs (review).
      if hr_fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd-db" fence 2>/dev/null); then
        case "$hr_fence" in *"fence: holder:"*) HUB_HOLDER=yes ;; esac
      else
        HUB_FENCE=unread
      fi
    fi
  fi
  [ "$HUB_HOLDER" = yes ]
}
# A holder whose profile runs no sd agent gets the role's labels on top of
# its own profile; a hub profile lists them itself and asks nothing.
hub_role() { ! sd_in_profile && hub_holder; }
# A hub profile with no satellite in it, as the live hub: no stage needs the
# fence's answer there, so none asks it.
plain_hub() { sd_in_profile && ! is_satellite; }
# The runner jobs that run a step in $1 (one job per line), less those a
# `!` line drops. Their steps are manual since sd:13704, so a profile that
# lists a step but not its runner, as one written before then, ran that
# step no more. The step list is the example's JOB_COMMAND.
runner_steps() { # runner example file
  sed -n 's/^JOB_COMMAND=.*sd_steps\.py\\" runner \([a-z0-9 -]*\)"$/\1/p' "$1"
}
runner_cron_jobs() { # wanted jobs
  for rnj_file in "$ROOT/local-cron-jobs/examples"/runner-*.job; do
    [ -f "$rnj_file" ] || continue
    for rnj_step in $(runner_steps "$rnj_file"); do
      if printf '%s\n' "$1" | grep -qxF -- "$rnj_step"; then
        basename "$rnj_file" .job
        break
      fi
    done
  done | drop_negated "$(profile_drops "$PROFILE" cron)" exact
}
# A wanted runner waits while a wanted step of it keeps its own calendar
# in a copy this stage does not migrate: an edited one, or one in another
# folder (sd:13704 lead review). It runs none of its steps then
# (local-cron-jobs/sd_steps.py runner), so a step migrated to the manual
# example ran nowhere. The stage then installs no runner and migrates none
# of its steps: each keeps its own calendar, as before the runners. Sets
# held_runners and held_steps; unread_runners for a runner whose steps'
# calendars could not be read, which is left as it is. The calendars are
# read by the runner's own code, not a second parser.
runner_hold() { # wanted jobs
  held_runners='' held_steps='' unread_runners=''
  for rh_file in "$ROOT/local-cron-jobs/examples"/runner-*.job; do
    rh_job=$(basename "$rh_file" .job)
    printf '%s\n' "$1" | grep -qxF -- "$rh_job" || continue
    ! { sd_hub_only "$LABEL_PREFIX.cron.$rh_job" && is_satellite && ! hub_holder; } || continue
    rh_steps=
    for rh_step in $(runner_steps "$rh_file"); do
      ! printf '%s\n' "$1" | grep -qxF -- "$rh_step" || rh_steps="$rh_steps $rh_step"
    done
    [ -n "$rh_steps" ] || continue
    # shellcheck disable=SC2086 # job names, split on purpose
    if ! rh_out=$(python3 "$ROOT/local-cron-jobs/sd_steps.py" calendars $rh_steps); then
      printf '%s\n' "$rh_out" | sed -n "s/^\([a-z0-9-]*\) is unknown: /  UNKNOWN \1 — /p"
      echo "  UNKNOWN $rh_job — cannot read its steps' calendars; it and its steps are left as they are"
      unread_runners="$unread_runners $rh_job"
      held_steps="$held_steps $rh_steps"
      continue
    fi
    rh_held=
    while IFS= read -r rh_line; do
      # A step with no file is seeded from its manual example below.
      case "$rh_line" in ''|*" has no job file") continue ;; esac
      rh_step=${rh_line%% *}
      rh_path=${rh_line##*) in }
      # An untouched copy of an older example migrates with the others.
      if [ -n "$seed_dir" ] && case "$rh_path" in "$seed_dir"/*) true ;; *) false ;; esac &&
          cron_copy_from_example "$rh_path" "$rh_step"; then
        continue
      fi
      echo "  DIFFERS $rh_job — $rh_line; the runner waits for it: not installed, and its steps keep their own calendars until that file sets JOB_SCHEDULE=\"manual\""
      rh_held=1
    done <<RHEOF
$rh_out
RHEOF
    [ -n "$rh_held" ] || continue
    held_runners="$held_runners $rh_job"
    held_steps="$held_steps $rh_steps"
  done
}
# A tab, the field separator of runner_restore_chain's records.
TAB=$(printf '\t')
# The cron stage's post-condition (sd:13704 lead ruling): each wanted
# step of a runner is scheduled itself, or named by a runner installed
# here whose own JOB_SCHEDULE is a calendar. A wanted runner not held is
# one this stage installs: a failed install is a FAILED line the next
# update retries, not a reason to rewrite a step copy for good. A step
# that is neither ran nowhere: its runner held (runner_hold), not one of
# this machine's jobs (a `!runner-…` line), or kept manual in an edited
# copy.
# Such a step gets its example's BASE_SCHEDULE, the calendar it had
# before the runners, back in its config copy, with one DIFFERS line
# naming why. A calendar that cannot be read leaves the step as it is.
# A dropped runner is still installed until the sweep. While no wanted
# step of it keeps a calendar, it can still run them all, so its steps
# are restored as one (runner_restore_chain): all of them, or none and
# the runner stays, named in unrestored_runners for the sweep. Before,
# a FAILED install read as done and the sweep removed the runner:
# sd-db-backup then ran nowhere (sd:14001 lane review). Beside a step
# that keeps a calendar the runner runs none (sd_steps.py runner), so
# each step is restored on its own and a failure is a FAILED line the
# next update retries.
runner_unscheduled() { # wanted jobs
  unrestored_runners=''
  for ru_file in "$ROOT/local-cron-jobs/examples"/runner-*.job; do
    ru_job=$(basename "$ru_file" .job)
    ru_dropped='' ru_todo='' ru_own='' ru_unread=''
    printf '%s\n' "$1" | grep -qxF -- "$ru_job" || ru_dropped=1
    for ru_step in $(runner_steps "$ru_file"); do
      printf '%s\n' "$1" | grep -qxF -- "$ru_step" || continue
      ! { sd_hub_only "$LABEL_PREFIX.cron.$ru_step" && is_satellite && ! hub_holder; } || continue
      # Silence alone is a manual step: a step or a runner with no file,
      # or one that cannot be read, is left as it is (sd:13704).
      if ! runner_calendar "$ru_step"; then
        ru_unread=$ru_step
        continue
      fi
      if [ "$rc_kind" != manual ]; then
        ru_own=$ru_step
        continue
      fi
      if printf '%s\n' $held_runners | grep -qxF -- "$ru_job"; then
        ru_why="$ru_job waits for a step's own calendar"
      elif [ -n "$ru_dropped" ]; then
        ru_why="$ru_job is not one of this machine's jobs"
        ru_todo="$ru_todo $ru_step"
        continue
      else
        runner_calendar "$ru_job" "$ru_step" || continue
        [ "$rc_kind" = manual ] || continue
        ru_why="$ru_job is manual in $(cron_job_file "$ru_job")"
      fi
      runner_step_base "$ru_step" "$ru_why" || :
    done
    [ -n "$ru_todo" ] || continue
    ru_why="$ru_job is not one of this machine's jobs"
    if [ -n "$ru_own" ]; then
      for ru_step in $ru_todo; do
        runner_step_base "$ru_step" "$ru_why" || :
      done
    elif [ -n "$ru_unread" ]; then
      runner_keep "$ru_job" "$ru_unread" "its calendar cannot be read"
    else
      # shellcheck disable=SC2086 # job names, split on purpose
      runner_restore_chain "$ru_job" "$ru_why" $ru_todo
    fi
  done
}
# A dropped runner stays installed: no step of it was changed, or each
# was put back.
runner_keep() { # runner, step, reason
  unrestored_runners="$unrestored_runners $1"
  echo "  DIFFERS $1 — \`!$1\` is not followed: $2 $3, so the runner stays and runs its steps in order; the next update retries"
}
# Restore a dropped runner's manual steps as one. A preflight first
# touches no step: each must name a BASE_SCHEDULE, sit in the config
# folder, and get its backup. Then each copy takes its calendar and is
# installed. A failed write or install puts every copy written back
# from its backup and reinstalls it, the failed one too: an install
# can fail after its calendar loaded (a refused enable or record), and
# that plist would run the step beside the runner.
runner_restore_chain() { # runner, why, steps...
  rrc_job=$1 rrc_why=$2
  shift 2
  rrc_plan=''
  for rrc_step; do
    if ! runner_step_where "$rrc_step"; then
      runner_keep "$rrc_job" "$rrc_step" "cannot take its base calendar back ($rsb_why); no step was changed"
      return 0
    fi
    bf_to=''
    if ! run_ok backup_file "$rsb_file" || { [ "$APPLY" -eq 1 ] && [ -z "$bf_to" ]; }; then
      runner_keep "$rrc_job" "$rrc_step" "could not be backed up (FAILED above); no step was changed"
      return 0
    fi
    # A dry run makes no backup; "-" keeps the field, as read folds
    # two tabs into one.
    rrc_plan="$rrc_plan$rrc_step$TAB$rsb_file$TAB${bf_to:--}$TAB$rsb_base
"
  done
  rrc_done='' rrc_failed=''
  while IFS="$TAB" read -r rrc_step rrc_file rrc_backup rrc_base; do
    [ -n "$rrc_step" ] && [ -z "$rrc_failed" ] || continue
    echo "  DIFFERS $rrc_step — $rrc_why; its base calendar ($rrc_base) is back in $rrc_file"
    runner_step_write "$rrc_step" "$rrc_base" "$rrc_file" || rrc_failed=$rrc_step
    # A copy whose write failed is as it was; one written goes back.
    [ -z "$rsw_wrote" ] || rrc_done="$rrc_done$rrc_step$TAB$rrc_file$TAB$rrc_backup
"
  done <<RRCEOF
$rrc_plan
RRCEOF
  [ -n "$rrc_failed" ] || return 0
  while IFS="$TAB" read -r rrc_step rrc_file rrc_backup; do
    [ -n "$rrc_step" ] || continue
    if ! run_ok sh -c 'cp "$1" "$2.tmp" && mv -f "$2.tmp" "$2"' sh "$rrc_backup" "$rrc_file"; then
      echo "  FAILED  $rrc_step — its base calendar stays in $rrc_file; the copy before it is $rrc_backup"
      continue
    fi
    echo "  DIFFERS $rrc_step — put back as it was in $rrc_file: its runner stays"
    cron_jobs install "$rrc_step" || :
  done <<RRCEOF
$rrc_done
RRCEOF
  runner_keep "$rrc_job" "$rrc_failed" "could not take its base calendar back (FAILED above)"
}
# A runner's chain stays whole (sd:13877 review). A runner runs none of
# its steps beside one that keeps a calendar, so calendars put back one
# step at a time left a chain split whenever one step could not take
# its own: that step ran nowhere, with the runner installed or not.
# For each runner the profile drops while it lists steps of it:
# - every wanted step can take its base calendar back (its example
#   names a BASE_SCHEDULE; its copy is in the config folder, or there
#   is none yet): the runner goes, and runner_unscheduled restores them;
# - one cannot, and no step keeps a calendar the operator set: the
#   runner stays (kept_runners, added to this run's jobs), no step is
#   restored, and it runs them all, with one DIFFERS line;
# - one cannot, beside an operator's calendar: no runner would run it,
#   so the runner goes and runner_unscheduled names the step.
# Sets norun_steps too: the wanted steps no runner runs here (a dropped
# runner's, or those of one kept manual in its own copy), whose
# restored calendars stay as they are.
runner_chain() { # wanted jobs
  kept_runners='' norun_steps=''
  for rch_file in "$ROOT/local-cron-jobs/examples"/runner-*.job; do
    [ -f "$rch_file" ] || continue
    rch_job=$(basename "$rch_file" .job)
    ! { sd_hub_only "$LABEL_PREFIX.cron.$rch_job" && is_satellite && ! hub_holder; } || continue
    rch_steps=
    for rch_step in $(runner_steps "$rch_file"); do
      ! printf '%s\n' "$1" | grep -qxF -- "$rch_step" || rch_steps="$rch_steps $rch_step"
    done
    [ -n "$rch_steps" ] || continue
    if printf '%s\n' "$1" | grep -qxF -- "$rch_job"; then
      if runner_calendar "$rch_job" >/dev/null 2>&1 && [ "$rc_kind" = manual ]; then
        norun_steps="$norun_steps $rch_steps"
      fi
      continue
    fi
    rch_stuck='' rch_own=''
    for rch_step in $rch_steps; do
      rch_base=$(sed -n 's/^# BASE_SCHEDULE="\([^"]*\)"$/\1/p' "$ROOT/local-cron-jobs/examples/$rch_step.job" 2>/dev/null | head -n 1)
      rch_f=$(cron_job_file "$rch_step") || rch_f="?"
      rch_ours=''
      if [ -n "$seed_dir" ] && [ -n "$rch_base" ]; then
        case "$rch_f" in ''|"$seed_dir"/*) rch_ours=1 ;; esac
      fi
      rch_out=$(python3 "$ROOT/local-cron-jobs/sd_steps.py" calendars "$rch_step") || rch_out="?"
      case "$rch_out" in
        ''|"$rch_step has no job file") ;;
        "$rch_step keeps its own calendar "*)
          # A restored copy or an untouched older one is the stage's own.
          if [ -z "$rch_ours" ] || [ -z "$rch_f" ] ||
              ! { cron_copy_restored "$rch_f" || cron_copy_from_example "$rch_f" "$rch_step"; }; then
            rch_own=$rch_step
            continue
          fi ;;
        *) rch_ours='' ;;
      esac
      [ -n "$rch_ours" ] || [ -n "$rch_stuck" ] || rch_stuck=$rch_step
    done
    if [ -n "$rch_stuck" ] && [ -z "$rch_own" ]; then
      echo "  DIFFERS $rch_job — \`!$rch_job\` is not followed: $rch_stuck cannot take its base calendar back, so the runner stays and runs its steps in order; set a JOB_SCHEDULE in the job file of $rch_stuck, or remove the line from $PROFILE.cron"
      kept_runners="$kept_runners $rch_job"
    else
      norun_steps="$norun_steps $rch_steps"
    fi
  done
}
# A job's calendar as `sd_steps.py calendars` reads it: sets rc_kind to
# "manual" or "calendar". A job with no file or one that cannot be read
# prints an UNKNOWN line for the step it decides ($2, else $1) and fails.
runner_calendar() { # job, [step it decides]
  rc_out=$(python3 "$ROOT/local-cron-jobs/sd_steps.py" calendars "$1") || rc_out="${rc_out:-$1 is unknown: sd_steps.py calendars failed}"
  case "$rc_out" in
    "") rc_kind=manual ;;
    "$1 keeps its own calendar "*) rc_kind=calendar ;;
    *) echo "  UNKNOWN ${2:-$1} — ${rc_out#"$1 is unknown: "}; left as it is"; return 1 ;;
  esac
}
# Where a step's base calendar goes back: sets rsb_base (its example's
# BASE_SCHEDULE) and rsb_file (its copy); fails, with rsb_why, when the
# example names none or the copy is in another folder, never written.
runner_step_where() { # step
  rsb_base=$(sed -n 's/^# BASE_SCHEDULE="\([^"]*\)"$/\1/p' "$ROOT/local-cron-jobs/examples/$1.job" 2>/dev/null | head -n 1)
  rsb_file=$(cron_job_file "$1") || rsb_file=""
  rsb_why=''
  if [ -z "$rsb_base" ]; then
    rsb_why="its example names no BASE_SCHEDULE"
  elif [ -z "$seed_dir" ] || [ -z "$rsb_file" ] || [ "${rsb_file#"$seed_dir"/}" = "$rsb_file" ]; then
    rsb_why="set JOB_SCHEDULE=\"$rsb_base\" in ${rsb_file:-its job file}"
  fi
  [ -z "$rsb_why" ]
}
# Write the base calendar into a step copy, with the mark naming it,
# and install it. The write is one rename: a failure before it leaves
# the copy as it was. Sets rsw_wrote once the copy changed.
runner_step_write() { # step, base calendar, copy
  rsw_wrote=''
  run_ok sh -c '{ grep -vF -- "$3" "$2" || :; } | sed "s/^JOB_SCHEDULE=.*/JOB_SCHEDULE=\"$1\"/" > "$2.tmp" &&
      printf "%sJOB_SCHEDULE=\"%s\"\n" "$3" "$1" >> "$2.tmp" && mv -f "$2.tmp" "$2"' \
    sh "$2" "$3" "$RESTORED_MARK" || return 1
  rsw_wrote=1
  cron_jobs install "$1"
}
# Put a step's BASE_SCHEDULE back in its config copy (backup kept) and
# reinstall it; a copy in another folder is never written: DIFFERS alone.
runner_step_base() { # step, why
  if ! runner_step_where "$1"; then
    echo "  DIFFERS $1 — $2, so it runs nowhere; $rsb_why"
    return 0
  fi
  echo "  DIFFERS $1 — $2; its base calendar ($rsb_base) is back in $rsb_file"
  run_ok backup_file "$rsb_file" || return 1
  runner_step_write "$1" "$rsb_base" "$rsb_file"
}
# Ask the fence once, in the main shell, before any pipeline.
hub_ask() { plain_hub || hub_holder || :; }
# The role jobs a machine runs on top of its profile's: the role's while it
# holds it, the seeded ones less its `!` lines on a plain hub (sd:10411).
# The one list for the cron stage, doctor, candidates and capture
# (sd:10427). Call hub_ask first.
role_cron_jobs() {
  if hub_role; then
    hub_role_labels cron
  elif plain_hub; then
    printf '%s\n' $SD_HUB_ROLE_SEEDED | drop_negated "$(profile_drops "$PROFILE" cron)"
  fi
}
# Whether the pack holds SD_DISPATCH_PACK_MIN, the commit that scopes
# build dispatch to its lane host (pack sd:7933): lib/dispatch_pack.sh,
# which cron-jobs.sh reads before each tick too. With an argument, a
# failure prints the SKIP line ending in it.
dispatch_pack_held() { # [consequence]
  command -v st_dispatch_pack_held >/dev/null 2>&1 || . "$ROOT/lib/dispatch_pack.sh"
  st_dispatch_pack_held "$SD_PACK_ROOT" && return 0
  [ -z "${1:-}" ] || echo "  SKIP    build-dispatch — $(dispatch_pack_why); $1"
  return 1
}
dispatch_pack_why() {
  echo "the pack at $SD_PACK_ROOT does not hold $SD_DISPATCH_PACK_MIN (pack sd:7933), or git could not read it"
}
# Whether this machine may run build-dispatch: the hub always, any other
# machine only on a pack that holds SD_DISPATCH_PACK_MIN. The one guard for
# the cron stage and the hand-back. A copy installed on such a pack is
# removed, since a later move of the pack would not reinstall it.
dispatch_pack_ok() {
  if plain_hub || hub_holder; then return 0; fi
  dispatch_pack_held "not installed; move the pack, then rerun" && return 0
  # An unread fence is no answer: a standby that holds the role runs the
  # dispatcher on any pack, so this run leaves it alone (sd:10774).
  [ "${HUB_FENCE:-}" != unread ] || return 1
  dp_plist="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.build-dispatch.plist"
  if [ -f "$dp_plist" ] && cron_plist_ours "$dp_plist" build-dispatch 2>/dev/null; then
    echo "  EXTRA   build-dispatch — installed on that pack, where its tick dispatches nothing; uninstalled"
    cron_jobs uninstall build-dispatch || :
  fi
  return 1
}
# The hub-role labels: the hub-only list but the iCloud mirror and the NAS
# bulk copy, which copy the hub's own folders, which a satellite lacks; a
# standby's sd-db-backup copies its own snapshot folder (sd:10899). Plus
# build-dispatch: a
# standby whose profile lacks it still builds the hub's lanes, and the
# hand-back stops it before the snapshot, as its claims write the
# database (sd:7932). `agent` prints labels, `cron` job names.
SD_HUB_ROLE_EXCEPT="cron.mirror-sync-nightly cron.mirror-sync-nas"
hub_role_labels() { # agent|cron
  for hr in $SD_HUB_ONLY_AGENTS cron.build-dispatch; do
    case " $SD_HUB_ROLE_EXCEPT " in *" $hr "*) continue ;; esac
    case "$1:$hr" in
      cron:cron.*) echo "${hr#cron.}" ;;
      agent:cron.*) ;;
      agent:*) echo "$LABEL_PREFIX.$hr" ;;
    esac
  done
}
# The logins the hub role needs (sd:5986). No machine copies a login or a
# secret, and readiness tests none (#31094): the operator logs in on the
# promoted standby and signs out at the hand-back. One per line:
# name|login|sign-out. The Google logins are listed again (sd:11928):
# the promoted hub serves mail and Drive with them. A login the machine's
# own workspace-mcp held before stays at the hand-back (sd:11919).
# Slack is none: the work satellite keeps its own Slack login, so the
# hand-back clears none; promote and the drill still name it, as a hub
# takes the Slack followups of a satellite with no login (sd:12227).
ROLE_ACCOUNTS="work Google account, in workspace-mcp|in a Claude session here, call workspace-mcp's start_google_auth with it as user_google_email, then open the link it returns|delete its <address>.json in ~/.google_workspace_mcp/credentials, unless this machine's own workspace-mcp used it before the promotion
personal Google account, in workspace-mcp|in a Claude session here, call workspace-mcp's start_google_auth with it as user_google_email, then open the link it returns|delete its <address>.json in ~/.google_workspace_mcp/credentials, unless this machine's own workspace-mcp used it before the promotion
Notion, the notion MCP server|in Claude Code, run /mcp, pick notion, then Authenticate|in Claude Code, run /mcp, pick notion, then Clear authentication"
role_accounts() { # login|drill|signout
  case "$1" in
    login) echo "  accounts    : log in to each here by hand; no login or secret is copied from the hub"; ra_field=2 ;;
    drill) echo "  accounts    : a promotion needs each login, made here by hand then; the drill makes none"; ra_field=2 ;;
    *) echo "  accounts    : sign out of each here by hand; the hand-back does not"; ra_field=3 ;;
  esac
  printf '%s\n' "$ROLE_ACCOUNTS" | awk -F'|' -v f="$ra_field" '{ print "    " $1 ": " $f }'
  [ "$ra_field" = 3 ] || echo "    Slack: log in to the Slack plugin MCP (needed for satellites without one)"
}
# The agents this machine runs: its profile's, plus the hub role's while it
# holds it.
role_agents() {
  { manifest agent; if hub_role; then hub_role_labels agent; fi; } | awk 'NF && !seen[$0]++'
}
# The plist a label installs from: the config folder's, else, for a label
# the hub role adds, the tracked example. A hub profile's own label keeps the
# config folder's alone, so a missing one stays the sd stage's MISSING.
# Prints nothing when there is neither.
agent_source() { # label
  as_src="$AGENT_DIR/$1.plist"
  if [ ! -f "$as_src" ] && sd_hub_only "$1" && hub_role; then
    as_src="$DIR/examples/launchagents/local.system-tools.${1#"$LABEL_PREFIX".}.plist"
  fi
  [ ! -f "$as_src" ] || printf '%s\n' "$as_src"
}
# The interpreter the satellite stage runs the pack's lib/sd_db under: the
# pack's.
SD_DB_PYTHON="${SD_DB_PYTHON:-$SD_PACK_ROOT/.venv/bin/python}"
# Runs a module of the pack's lib/sd_db under `-I`: argv is the lib/ folder,
# then the module's arguments. -I keeps PYTHONPATH and the working directory
# out, and lib/ goes first, so no copy installed in the interpreter answers
# (sd:3279): every sd_db caller runs that lib/.
SD_DB_RUN_LIB='import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)'


# One read of `tailscale serve status` for the dashboard's port. The route
# is the line `https://<node>.<tailnet domain>:8443 (tailnet only)` followed
# by `|-- / proxy http://127.0.0.1:8767`: the root handler, and a proxy
# target equal to the dashboard's, not one that merely contains it (a
# :87670 target contains :8767). Prints `route <origin>` for that pair;
# otherwise `held <origin> <handler>` when the port serves something else;
# otherwise nothing. Reads stdin, so the stage and doctor parse one status
# read the same way. Another route passes its HTTPS port and target.
sd_serve_scan() { # [https port, target]
  awk -v want=":${1:-$SD_DASHBOARD_HTTPS_PORT}" -v target="${2:-http://127.0.0.1:$SD_DASHBOARD_PORT}" '
    function ours(o) { return length(o) > length(want) && substr(o, length(o) - length(want) + 1) == want }
    /^[a-z][a-z0-9+.-]*:\/\// { origin = $1; mine = ours(origin); next }
    !mine { next }
    origin ~ /^https:\/\// && $1 == "|--" && $2 == "/" && $3 == "proxy" && $4 == target { route = origin; exit }
    $1 == "|--" && held == "" { held = origin " " $2 " " $3 " " $4 }
    END { if (route != "") print "route " route; else if (held != "") print "held " held }
  '
}
sd_route_origin() { sd_serve_scan "$@" | sed -n 's/^route //p'; }
sd_route_holder() { sd_serve_scan "$@" | sed -n 's/^held //p'; }
# Satellites' agent telemetry reaches the hub's genai-traces through this
# HTTPS port (sd:6945); `telemetry.sh endpoint tailnet` names the same.
GENAI_TRACES_TAILNET_PORT="${GENAI_TRACES_TAILNET_PORT:-4339}"

# The `database` an sd service config names, or nothing when the file or the
# key is absent. plutil reads JSON; every profile with an sd agent is a Mac.
sd_config_database() { # config
  [ -f "$1" ] || return 0
  plutil -extract database raw -o - "$1" 2>/dev/null || :
}

# One line per config of this profile's sd agents that names a database
# other than $SD_DB: the dashboard's, at the path its tracked plist passes
# with --config. The service would then open a file
# this stage never built and doctor never checked.
sd_database_elsewhere() {
  # shellcheck disable=SC2043 # a list of one, kept a list
  for sde_name in dashboard; do
    manifest agent | grep -qxF "$LABEL_PREFIX.sd-$sde_name" || continue
    sde_conf="$HOME/.config/sd/$sde_name.json"
    sde_db=$(sd_config_database "$sde_conf")
    [ -z "$sde_db" ] || [ "$sde_db" = "$SD_DB" ] || printf '%s names %s\n' "$sde_conf" "$sde_db"
  done
}

# Whether the application firewall lists EXE as allowed incoming
# connections. A firewall that is off counts for nothing: the system stage
# turns it on (sd:6492 review). A probe that fails is no.
firewall_allows() { # exe
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  _ls=$("$_fw" --listapps 2>/dev/null) || return 1
  printf '%s\n' "$_ls" | awk -v want="$1" '
    hit { ok = /Allow incoming/; done = 1; exit }
    { l = $0; sub(/^[0-9]+ : /, "", l); sub(/[ \t]+$/, "", l); hit = (l == want) }
    END { exit !(done && ok) }'
}

# sd-serve's python (SERVE_PYTHON_DIR), installed once by uv into uv-bin,
# where sd-serve never looks. Its python3 goes into bin, first on
# sd-serve's PATH, only once the firewall allows the binary: a binary it
# has not allowed admits no satellite (sd:6492 review). The link names the
# real binary, so a later uv install moves nothing sd-serve runs. Never
# upgraded here; until then sd-serve's PATH falls through to brew's python3.
serve_python() {
  if [ -x "$SERVE_PYTHON_DIR/bin/python3" ]; then
    echo "  ok      sd-serve python $SERVE_PYTHON_DIR/bin/python3"
    return 0
  fi
  if [ ! -x "$SERVE_PYTHON_DIR/uv-bin/python3" ]; then
    echo "  MISSING sd-serve python $SERVE_PYTHON_VERSION at $SERVE_PYTHON_DIR — sd-serve runs brew's python3 until it is there"
    if ! command -v "$UV" >/dev/null 2>&1; then
      echo "  --      no uv to install it (the brew stage installs uv); then: $(basename "$SELF") update sd --apply"
      return 0
    fi
    run_ok bound_step 900 env UV_PYTHON_INSTALL_DIR="$SERVE_PYTHON_DIR" UV_PYTHON_BIN_DIR="$SERVE_PYTHON_DIR/uv-bin" \
      "$UV" python install "$SERVE_PYTHON_VERSION" --default || return 0
    [ -x "$SERVE_PYTHON_DIR/uv-bin/python3" ] || return 0
  fi
  sp_exe=$("$SERVE_PYTHON_DIR/uv-bin/python3" -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>/dev/null) || sp_exe=
  if [ -z "$sp_exe" ]; then
    note_failure "$SERVE_PYTHON_DIR/uv-bin/python3 (gave no executable path)" 1
  elif firewall_allows "$sp_exe"; then
    echo "  MISSING sd-serve python on its PATH, $SERVE_PYTHON_DIR/bin/python3 — the firewall allows $sp_exe"
    run_ok mkdir -p "$SERVE_PYTHON_DIR/bin" && run ln -s "$sp_exe" "$SERVE_PYTHON_DIR/bin/python3"
  else
    echo "  DIFFERS sd-serve python $sp_exe is not allowed in the firewall — sd-serve stays on brew's python3; allow it in System Settings > Network > Firewall > Options, then: $(basename "$SELF") update sd --apply"
  fi
}

stage_sd() {
  echo "== sd"
  hub_ask
  if ! sd_in_profile && ! hub_role; then
    echo "  SKIP    no sd agent in this profile ($LABEL_PREFIX.sd-dashboard)"
    return 0
  fi
  # An old hub demoted by the README keeps its hub profile until it takes the
  # role back; a database built here would stop that promote at step 1.
  if sd_in_profile && [ -e "$SD_HUB_CONFIG" ] && [ ! -f "$SD_DB" ]; then
    echo "  DIFFERS $SD_HUB_CONFIG — this hub profile is demoted (hub.json, no database): take the role back with $(basename "$SELF") promote --apply, or rejoin with a satellite profile (REFERENCE.md, 'Hub failover')"
    return 0
  fi
  if [ -f "$SD_DB" ]; then
    echo "  ok      database $SD_DB"
  else
    # Named so --fail-on-drift sees it: an agent loaded against no database
    # restarts on its throttle interval forever and still reads `ok loaded`.
    echo "  MISSING database $SD_DB — no database yet"
    run "$SD_PACK_ROOT/bin/sd-db" init
  fi
  sd_database_elsewhere | while IFS= read -r elsewhere; do
    echo "  DIFFERS database: $elsewhere, not $SD_DB — this stage builds and doctor checks only $SD_DB; remove the key or point it there"
  done
  # The hub's server for satellites (step 8 of the second-machine plan). The
  # agents stage installs and loads it like any agent; this stage says when
  # the profile or the config folder lacks it, a gap the agents stage
  # reports with no drift word. A removed installed plist is the agents
  # stage's MISSING, counted once.
  if hub_role; then
    echo "  ok      $LABEL_PREFIX.sd-serve from the hub role (promoted)"
  elif ! manifest agent | grep -qxF "$LABEL_PREFIX.sd-serve"; then
    echo "  MISSING $LABEL_PREFIX.sd-serve in $PROFILE.agent — the hub serves no satellite; add the label, then: $(basename "$SELF") update agents --apply"
  elif [ ! -f "$AGENT_DIR/$LABEL_PREFIX.sd-serve.plist" ]; then
    echo "  MISSING $AGENT_DIR/$LABEL_PREFIX.sd-serve.plist — copy it from $DIR/examples/launchagents/"
  else
    echo "  ok      $LABEL_PREFIX.sd-serve in $PROFILE.agent"
  fi
  if hub_role || manifest agent | grep -qxF "$LABEL_PREFIX.sd-serve"; then
    serve_python
  fi
  # Removed by hand, never here: on the hub it refuses every sd verb beside
  # the database (HubConflict), and the operator decides which role is wrong.
  # It is also the README demotion's first step (sd:5986), so the line names
  # the second; removing it there would let the stale database write again.
  if [ -e "$SD_HUB_CONFIG" ]; then
    echo "  EXTRA   $SD_HUB_CONFIG — this machine is the sd hub, and that file makes it a satellite too; remove it, or, to demote this hub, move $SD_DB to sd.db.demoted-<date> next (REFERENCE.md, 'Hub failover')"
  fi
  if role_agents | grep -qxF "$LABEL_PREFIX.sd-dashboard"; then
    if ! command -v tailscale >/dev/null 2>&1; then
      echo "  SKIP    tailscale not installed (brew stage provides it) — no private route to the dashboard"
    elif ! tailscale status >/dev/null 2>&1; then
      echo "  SKIP    tailscale not running or not logged in — run \`sudo brew services start tailscale\`, then \`sudo tailscale up --ssh --accept-routes --advertise-exit-node\` (REFERENCE.md, 'Tailscale'), then: $(basename "$SELF") update sd --apply"
    else
      serve=$(tailscale serve status 2>/dev/null || :)
      origin=$(printf '%s\n' "$serve" | sd_route_origin)
      held=$(printf '%s\n' "$serve" | sd_route_holder)
      if [ -n "$origin" ]; then
        echo "  ok      tailscale serve $origin -> 127.0.0.1:$SD_DASHBOARD_PORT"
      elif [ -n "$held" ]; then
        # Not replaced: the port is somebody else's front door, and the
        # runtime refuses a :8443 that holds anything but its own route.
        echo "  DIFFERS tailscale serve https:$SD_DASHBOARD_HTTPS_PORT already serves $held — not replacing it; free the port, then: $(basename "$SELF") update sd --apply"
      else
        echo "  MISSING tailscale serve https:$SD_DASHBOARD_HTTPS_PORT -> 127.0.0.1:$SD_DASHBOARD_PORT — the dashboard has no private front door"
        # The flags the pack's dashboard/sd_dashboard/runtime.py adds and
        # disables the mount with, so either side can take it down again.
        run tailscale serve --bg "--https=$SD_DASHBOARD_HTTPS_PORT" --set-path=/ "http://127.0.0.1:$SD_DASHBOARD_PORT"
      fi
      # The satellites' OTLP/HTTP front door to genai-traces (sd:6945): the
      # collector stays on loopback. It follows the hub role as the
      # dashboard's route does.
      tr_target=$(sh "$ROOT/local-telemetry/telemetry.sh" endpoint http 2>/dev/null </dev/null |
        sed -n 's/^OTEL_EXPORTER_OTLP_ENDPOINT=//p') || tr_target=
      if [ -z "$tr_target" ]; then
        echo "  SKIP    telemetry route: telemetry.sh endpoint http did not answer"
      else
        tr_origin=$(printf '%s\n' "$serve" | sd_route_origin "$GENAI_TRACES_TAILNET_PORT" "$tr_target")
        tr_held=$(printf '%s\n' "$serve" | sd_route_holder "$GENAI_TRACES_TAILNET_PORT" "$tr_target")
        if [ -n "$tr_origin" ]; then
          echo "  ok      tailscale serve $tr_origin -> ${tr_target#http://}"
        elif [ -n "$tr_held" ]; then
          echo "  DIFFERS tailscale serve https:$GENAI_TRACES_TAILNET_PORT already serves $tr_held — not replacing it; free the port, or set GENAI_TRACES_TAILNET_PORT here and on every satellite, then: $(basename "$SELF") update sd --apply"
        else
          echo "  MISSING tailscale serve https:$GENAI_TRACES_TAILNET_PORT -> ${tr_target#http://} — satellites' agent telemetry has no way in"
          run tailscale serve --bg "--https=$GENAI_TRACES_TAILNET_PORT" --set-path=/ "$tr_target"
        fi
      fi
    fi
  fi
}

# A satellite of the sd hub (step 9 of the second-machine plan): the
# profile's `.satellite` names the hub as `host` or `host:port`. The checks
# run in the pack's lib/ (`sd_db.satellite`, under `-I`), because the build
# that must match the hub's is the one every caller runs, not this checkout
# and not a copy in the pack's venv (sd:3279). The stage installs no
# LaunchAgent and no sd cron job.
stage_satellite() {
  echo "== satellite"
  hubs=$(manifest satellite)
  # A satellite runs no hub service (prd R5). Detect only: the operator
  # decides which role is wrong. On a hub profile the sd stage's one EXTRA
  # for hub.json names the conflict instead (criterion 7).
  if ! plain_hub && hub_holder; then
    echo "  SKIP    this machine holds the hub role (promoted): no hub.json, the database is here, and sd-db fence reads holder"
    return 0
  fi
  if ! sd_in_profile && is_satellite; then
    for sho in $SD_HUB_ONLY_AGENTS; do
      sho_label="$LABEL_PREFIX.$sho"
      sho_plist="$HOME/Library/LaunchAgents/$sho_label.plist"
      if [ -e "$sho_plist" ]; then
        echo "  EXTRA   $sho_plist — hub only, and this machine is a satellite; remove it by hand"
      elif launchctl print "gui/$(id -u)/$sho_label" >/dev/null 2>&1; then
        echo "  EXTRA   $sho_label loaded with no plist — hub only, and this machine is a satellite; boot it out by hand"
      fi
    done
  fi
  if [ -z "$hubs" ]; then
    echo "  SKIP    no sd hub in this profile ($PROFILE.satellite)"
    return 0
  fi
  if [ "$(printf '%s\n' "$hubs" | wc -l | tr -d ' ')" -gt 1 ]; then
    echo "  DIFFERS $PROFILE.satellite names more than one hub: $(printf '%s' "$hubs" | tr '\n' ' ')"
    return 0
  fi
  if sd_in_profile; then
    echo "  DIFFERS $PROFILE.satellite names the hub $hubs, and $PROFILE.agent runs the hub's agents; the hub cannot be its own satellite — remove $PROFILE.satellite"
    return 0
  fi
  host=${hubs%%:*}
  port=
  case "$hubs" in *:*) port=${hubs##*:} ;; esac
  # `update satellite` runs no bin stage; Jev's own switch goes off here too.
  # No shadow file: jev.sh defaults to the local Kev; no file, shadow off.
  jev_profile_off
  if [ ! -x "$SD_DB_PYTHON" ]; then
    echo "  MISSING sd_db: no interpreter at $SD_DB_PYTHON — install the pack (python3 bin/sd_install.py --user), then rerun"
    return 0
  fi
  # Without it the import falls through to a copy installed in the interpreter.
  if [ ! -f "$SD_PACK_ROOT/lib/sd_db/__init__.py" ]; then
    echo "  MISSING sd_db: no $SD_PACK_ROOT/lib/sd_db/__init__.py — move the pack to the hub's pin: local-repo-sync/repo-sync.sh follow"
    return 0
  fi
  set -- --hub "$host"
  [ -z "$port" ] || set -- "$@" --port "$port"
  # The hub's tailnet IP goes in hub.json beside the name: sd dials it, and
  # the Codex sandbox lets only it through (sd:10754). No answer passes no
  # --address, and the pack keeps the one hub.json holds.
  if command -v tailscale >/dev/null 2>&1 && sa_ip=$(bound_step 30 tailscale ip -4 "$host" 2>/dev/null); then
    sa_ip=$(printf '%s\n' "$sa_ip" | sed -n 1p)
    [ -z "$sa_ip" ] || set -- "$@" --address "$sa_ip"
  fi
  if [ "$APPLY" -eq 1 ]; then set -- "$@" --apply; fi
  # On a build mismatch the remedy is `repo-sync.sh follow`, which moves the
  # pack to the hub's pin. No source checkout is named: self-install (sd:2802)
  # exported a source checkout, not the hub's build, and from lib/ it finds no
  # venv to install into, so it refuses (sd:3279).
  if out=$("$SD_DB_PYTHON" -I -c "$SD_DB_RUN_LIB" "$SD_PACK_ROOT/lib" sd_db.satellite "$@" 2>&1 </dev/null); then
    printf '%s\n' "$out"
  else
    rc=$?
    printf '%s\n' "$out" | sed 's/^/          /'
    echo "  DIFFERS sd_db satellite check failed under $SD_DB_PYTHON (exit $rc)"
  fi
  stage_satellite_codex
}

# Codex's sandbox reaches the hub and nothing else: a permissions profile
# whose SOCKS5 proxy allows only the IP hub.json's `address` names, the one
# sd dials, read after the run above wrote it (sd:10754). Codex 0.171 checks
# the host, not the port; loopback stays shut. The rest of the file stays.
stage_satellite_codex() {
  sc_toml="$HOME/.codex/config.toml"
  command -v codex >/dev/null 2>&1 && [ -f "$sc_toml" ] || return 0
  sc_gap=$(python3 "$DIR/claude_settings.py" codex-hub-missing "$sc_toml" "$SD_HUB_CONFIG" 2>/dev/null) \
    || sc_gap="DIFFERS codex config.toml does not read; sd-hub profile not checked"
  case $sc_gap in
    '') echo "  ok      codex config.toml sd-hub profile" ;;
    SKIP*) echo "  SKIP    codex sd-hub profile: ${sc_gap#SKIP }" ;;
    DIFFERS*) echo "  $sc_gap" ;;
    *)
      case $sc_gap in MISSING*) echo "  $sc_gap" ;; *) echo "  STALE   ${sc_gap#STALE }" ;; esac
      if run_ok backup_file "$sc_toml"; then
        run python3 "$DIR/claude_settings.py" codex-hub-merge "$sc_toml" "$SD_HUB_CONFIG"
      fi
      ;;
  esac
}

# Root-owned one-off system state, formerly checklist-only. Needs sudo, so
# it prompts once under --apply (the sudoers grace period keeps it to once);
# everything already in the wanted state is skipped without sudo.
stage_system() {
  echo "== system"
  if [ -e /var/db/useLS ]; then
    echo "  ok      /var/db/useLS"
  else
    echo "  MISSING /var/db/useLS"
    sudo_run "sudo touch /var/db/useLS" sudo touch /var/db/useLS
  fi
  if [ -e "$TIMEOUT_SUDOERS" ]; then
    echo "  ok      sudo timestamp_timeout drop-in"
  else
    echo "  MISSING sudo timestamp_timeout drop-in"
    # Held in a variable so the command shown in the deferred summary cannot
    # drift from the command actually run.
    # The Spotlight drop-in's shape: checked before it goes in, so a failed
    # check leaves no drop-in behind (sd:3548). sudo skips the dotted name.
    ts_tmp="$(dirname "$TIMEOUT_SUDOERS")/.$(basename "$TIMEOUT_SUDOERS").tmp"
    sudoers_cmd="echo \"Defaults timestamp_timeout=60\" > $ts_tmp && chmod 440 $ts_tmp && visudo -cf $ts_tmp && mv $ts_tmp $TIMEOUT_SUDOERS || { rm -f $ts_tmp; exit 1; }"
    sudo_run "sudo sh -c '$sudoers_cmd'" sudo sh -c "$sudoers_cmd"
  fi
  # Reading Spotlight's exclusions needs root on every run, and a nightly run
  # or an agent shell has no ticket (sd:3232). This rule allows that one read
  # without a password and nothing else; adding a path still asks. visudo
  # checks the file before it goes in, and sudo skips names with a dot, so a
  # bad or half-written rule never takes effect.
  if [ -n "$(spotlight_wanted)" ]; then
    if [ -e "$SPOTLIGHT_SUDOERS" ]; then
      echo "  ok      Spotlight read sudoers drop-in"
    else
      # The one sign of this gap: without the drop-in the Spotlight read
      # below prints DEFER, which is not a drift word.
      echo "  MISSING Spotlight read sudoers drop-in"
      sr_rule="$(id -un) ALL=(root) NOPASSWD: /usr/bin/plutil -convert xml1 -o - $SPOTLIGHT_PLIST"
      sr_tmp="$(dirname "$SPOTLIGHT_SUDOERS")/.$(basename "$SPOTLIGHT_SUDOERS").tmp"
      sr_cmd="printf '%s\\n' '$sr_rule' > $sr_tmp && chmod 440 $sr_tmp && visudo -cf $sr_tmp && mv $sr_tmp $SPOTLIGHT_SUDOERS || { rm -f $sr_tmp; exit 1; }"
      sudo_run "sudo sh -c \"$sr_cmd\"" sudo sh -c "$sr_cmd"
    fi
  fi
  # One on PATH wins, so a test can stand in for it.
  fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then fw=$(command -v socketfilterfw); fi
  if [ -x "$fw" ]; then
    if "$fw" --getglobalstate 2>/dev/null | grep -q enabled; then
      echo "  ok      application firewall on"
    else
      echo "  DIFFERS application firewall off"
      sudo_run "sudo $fw --setglobalstate on" sudo "$fw" --setglobalstate on
    fi
    if "$fw" --getstealthmode 2>/dev/null | grep -q on; then
      echo "  ok      firewall stealth mode on"
    else
      echo "  DIFFERS firewall stealth mode off"
      sudo_run "sudo $fw --setstealthmode on" sudo "$fw" --setstealthmode on
    fi
  fi
  # Owned by the user, so no sudo — a refused password does not skip this.
  for d in $HARDEN_DIRS; do
    hp="$HOME/$d"
    [ -d "$hp" ] || continue
    if [ "$(stat -f '%Lp' "$hp")" = "700" ]; then
      echo "  ok      ~/$d is 700"
    else
      echo "  DIFFERS ~/$d is not 700"
      run chmod 700 "$hp"
    fi
  done
  # /Users is root-owned, so this one does need sudo — and defers cleanly on a
  # machine where the user is not an admin.
  # Command substitution rather than a pipe into `while`: sudo_run records what
  # it could not run in DEFERRED, and a pipeline would run it in a subshell
  # where that assignment dies with the loop.
  aliases=$(missing_home_aliases)
  if [ -z "$aliases" ]; then
    echo "  ok      repo config symlinks resolve"
  else
    for alias_path in $aliases; do
      echo "  MISSING home alias $alias_path"
      sudo_run "sudo ln -s $(basename "$HOME") $alias_path" \
        sudo ln -s "$(basename "$HOME")" "$alias_path"
    done
  fi
  system_nsmb
  system_spotlight
}

# Soft SMB mounts: a dead NAS session hung shutdown twice in smbfs_unmount,
# waiting on a reconnect that never came (sd:4843). soft=yes lets a request
# to a gone server fail instead of waiting; kloglevel=1 logs the kernel side.
# Both apply to the next mount, not to one already up.
NSMB_WANT="soft=yes kloglevel=1"

# Reads the file the way the SMB client does (rc_parse in Apple's SMBClient
# lib/smb/rcfile.c), since that is what decides what a mount gets:
# - a carriage return is dropped anywhere, and leading space on a line;
# - a line that starts with # or ; is a comment, even inside a value's line;
# - a section name is the text between [ and ], case and spaces kept; the
#   rest of that line is ignored; [global] is [default], and a name that
#   comes back later adds to the same section;
# - a key is the text before the first =, with every space and tab removed,
#   compared case and all; the value is the rest, less its leading space;
#   a later value for the same key wins; a key before any section is ignored;
# - soft is read like rc_getbool, kloglevel like rc_getint (strtol base 0,
#   cast to int).
# A section header with no ] and a line over 2000 bytes are read differently
# by the client (it reads on to the next ] or drops the line), so either
# makes the state unknown and nothing is written.
#
# scan prints "missing key=value" or "differs key=value" for each wanted key
# not in force, or "unknown". merge prints the file with each of `add` put
# under the first [default] or [global] header, or a new [default] at the end;
# every line already there is kept as it was.
NSMB_AWK='
  function boolval(p,   c, lp) {
    sub(/^[[:space:]]+/, "", p); c = substr(p, 1, 1); lp = tolower(p)
    if (c == "0" || lp == "no" || lp == "false") return 0
    if (c == "1" || lp == "yes" || lp == "true") return 1
    return -1
  }
  # The int strtol(p, NULL, 0) gives after the cast: the first character
  # that is not a digit stops the read, a value past LONG_MAX is LONG_MAX and
  # one below LONG_MIN is LONG_MIN. The value is kept as two exact 32-bit
  # halves, so no double rounds it.
  function intval(p,   neg, base, digits, d, hi, lo, t, over, c) {
    sub(/^[[:space:]]+/, "", p); neg = 0
    c = substr(p, 1, 1)
    if (c == "+" || c == "-") { neg = (c == "-"); p = substr(p, 2) }
    base = 10; digits = "0123456789"
    if (p ~ /^0[xX][0-9a-fA-F]/) { base = 16; digits = "0123456789abcdef"; p = substr(p, 3) }
    else if (p ~ /^0/) { base = 8; digits = "01234567" }
    hi = 0; lo = 0; over = 0
    while (p != "" && (d = index(digits, tolower(substr(p, 1, 1)))) > 0) {
      if (!over) {
        t = lo * base + d - 1; lo = t % 4294967296; hi = hi * base + int(t / 4294967296)
        if (hi > 2147483648 || (hi == 2147483648 && lo > 0)) over = 1
      }
      p = substr(p, 2)
    }
    if (over || (!neg && hi == 2147483648)) return neg ? 0 : -1
    if (neg) lo = (4294967296 - lo) % 4294967296
    return lo >= 2147483648 ? lo - 4294967296 : lo
  }
  BEGIN { n = split(want, w, " "); for (i = 1; i <= n; i++) { split(w[i], kv, "="); k[i] = kv[1]; v[i] = kv[2] } }
  {
    l = $0; gsub(/\r/, "", l)
    if (length(l) > 2000) bad = 1
    sub(/^[[:space:]]+/, "", l); c = substr(l, 1, 1)
    if (mode == "merge") print
    if (c == "[") {
      e = index(l, "]")
      if (!e) { bad = 1; sec = ""; next }
      sec = substr(l, 2, e - 2); if (sec == "global") sec = "default"
      insec = 1
      if (mode == "merge" && sec == "default" && !done) { for (i = 1; i <= n; i++) print w[i]; done = 1 }
      next
    }
    if (l == "" || c == "#" || c == ";" || !insec || sec != "default" || !(e = index(l, "="))) next
    key = substr(l, 1, e - 1); gsub(/[ \t]/, "", key)
    val = substr(l, e + 1); sub(/^[ \t]+/, "", val)
    for (i = 1; i <= n; i++) if (key == k[i]) have[i] = val
  }
  END {
    if (mode == "merge") {
      if (!done) { if (NR) print ""; print "[default]"; for (i = 1; i <= n; i++) print w[i] }
      exit
    }
    if (bad) { print "unknown"; exit }
    for (i = 1; i <= n; i++) {
      if (!(i in have)) { print "missing " w[i]; continue }
      if (v[i] ~ /^[0-9]+$/) good = intval(have[i]) == v[i] + 0
      else good = boolval(have[i]) == boolval(v[i])
      if (!good) print "differs " k[i] "=" have[i]
    }
  }'

nsmb_scan() { # file
  [ -e "$1" ] || set -- /dev/null
  awk -v mode=scan -v want="$NSMB_WANT" "$NSMB_AWK" "$1"
}

nsmb_merge() { # file, "key=value ..."
  [ -e "$1" ] || set -- /dev/null "$2"
  awk -v mode=merge -v want="$2" "$NSMB_AWK" "$1"
}

system_nsmb() {
  # A failed read is unknown, not clean, so it counts as drift.
  if ! nc_scan=$(nsmb_scan "$NSMB_CONF" 2>&1); then
    echo "  DIFFERS nsmb.conf soft mounts: cannot read $NSMB_CONF, state unknown"
    return 0
  fi
  if [ "$nc_scan" = unknown ]; then
    echo "  DIFFERS nsmb.conf soft mounts: $NSMB_CONF has a [ with no ] or a line over 2000 bytes, state unknown; edit by hand"
    return 0
  fi
  nc_add=$(printf '%s\n' "$nc_scan" | sed -n 's/^missing //p' | tr '\n' ' ' | sed 's/ $//')
  nc_differs=$(printf '%s\n' "$nc_scan" | sed -n 's/^differs //p' | tr '\n' ' ' | sed 's/ $//')
  if [ -z "$nc_add" ] && [ -z "$nc_differs" ]; then
    echo "  ok      nsmb.conf soft mounts"
    return 0
  fi
  # The operator's own value stays: only a missing key is added.
  [ -z "$nc_differs" ] ||
    echo "  DIFFERS nsmb.conf soft mounts: [default] has $nc_differs in $NSMB_CONF; want $NSMB_WANT, edit by hand"
  [ -n "$nc_add" ] || return 0
  if [ -e "$NSMB_CONF" ]; then
    echo "  MISSING nsmb.conf soft mounts: $nc_add under [default] (applies at the next mount: eject and reconnect, or reboot)"
  else
    echo "  MISSING nsmb.conf soft mounts: no $NSMB_CONF (applies at the next mount: eject and reconnect, or reboot)"
  fi
  # Merged here as this user, then written by root beside the target and
  # moved over it, after a dated copy of the old file: a stop at any point
  # leaves the old file or the new one, and the next run finishes the job.
  #
  # The command carries the merged content itself, the way the two sudoers
  # drop-ins above carry their rule (sd:8609 review). It reads no file this
  # run left behind: the operator pastes a deferred line days later, by
  # which time the periodic cleaner has pruned anything under TMPDIR, and a
  # dry run prints the same string, which would then make the dated backup
  # and fail at a file no run ever built. The merge runs in both modes for
  # that reason, and a merge that cannot answer is a failure, not an empty
  # file.
  #
  # That content is a snapshot, so the command refuses rather than write it
  # over a file that moved since it was printed (lane review of b4eda792).
  # The operator may add a server section between reading `status` and
  # pasting the line, and an unconditional write would drop it. cksum, not
  # a digest: this catches an edit of the operator's own, and no hostile
  # local user is in scope. The backup stamp is left for the pasting shell,
  # so a second paste cannot overwrite the first paste's backup.
  if ! nc_body=$(nsmb_merge "$NSMB_CONF" "$nc_add"); then
    note_failure "build the new $NSMB_CONF" 1
    return 0
  fi
  if [ -e "$NSMB_CONF" ]; then
    nc_sum=$(cksum < "$NSMB_CONF")
  else
    nc_sum=absent
  fi
  nc_new="$(dirname "$NSMB_CONF")/.$(basename "$NSMB_CONF").tmp"
  # One single-quoted printf argument per line, each embedded `'` closed,
  # escaped and reopened, so no value already in the file can end the
  # quoting, expand, or run a command when the line is pasted.
  nc_args=$(printf '%s\n' "$nc_body" | sed "s/'/'\\\\''/g; s/^/'/; s/\$/'/" | tr '\n' ' ')
  # 2>/dev/null before the input redirect, not after: redirections are
  # applied left to right, so a missing file reports through the one already
  # in place and the `absent` fallback answers for it.
  nc_cmd="nc_now=\$(cksum 2>/dev/null < $NSMB_CONF || echo absent); [ \"\$nc_now\" = \"$nc_sum\" ] || { echo \"$NSMB_CONF changed since this line was printed; re-run machine-setup.sh update system for a current one\" >&2; exit 1; }; { [ ! -e $NSMB_CONF ] || cp -p $NSMB_CONF $NSMB_CONF.bak-\$(date +%Y%m%d%H%M%S); } && printf '%s\n' ${nc_args}> $nc_new && chmod 644 $nc_new && mv $nc_new $NSMB_CONF || { rm -f $nc_new; exit 1; }"
  # Single quotes around the whole command, not double: the content can
  # hold a $ or a backtick, and a double-quoted paste would expand it.
  nc_shown=$(printf '%s' "$nc_cmd" | sed "s/'/'\\\\''/g")
  sudo_run "sudo sh -c '$nc_shown'" sh -c "$nc_cmd"
}

# The paths <profile>.spotlight wants kept out of the index, one per line.
# A leading `~` is this account's home, so one list serves any user name.
spotlight_wanted() {
  manifest spotlight | spotlight_expand
}

# Manifest entries on stdin, as the absolute paths the live list holds.
# capture runs common.spotlight through it too, so `~/repos/` in common and
# <users>/<name>/repos in the live list are the same entry.
spotlight_expand() {
  while IFS= read -r sw; do
    # The quoted `~` is the literal the manifest holds, matched on purpose.
    # shellcheck disable=SC2088
    case "$sw" in
      "~") sw="$HOME" ;;
      # ${sw#??} drops the two characters `~/`.
      "~/"*) sw="$HOME/${sw#??}" ;;
    esac
    # The store holds no trailing slash; `~/repos/` must still match.
    case "$sw" in /) ;; */) sw="${sw%/}" ;; esac
    printf '%s\n' "$sw"
  done
}

# Reads the live list into $1, one path per line, and returns 0. On failure it
# returns 1 with SPOTLIGHT_WHY and SPOTLIGHT_FIX set to the cause and the
# remedy. SPOTLIGHT_KEY says whether the plist has an Exclusions array at all.
#
# Runs in the caller's shell, not in $(...), so those globals survive. It is
# called inside `if`, where set -e is off, so every step checks for itself.
#
# One sudo call converts the store to XML in a 0600 temp file; PlistBuddy then
# reads the copy without sudo. PlistBuddy alone cannot tell an unreadable file
# from a missing key: it reports both as "Does Not Exist".
#
# Without --apply this never prompts: `sudo -n` has a cached ticket, the
# sudoers drop-in allows the read (sd:3232), or the read defers. The nightly
# `status` run is non-interactive.
spotlight_read() { # outfile
  SPOTLIGHT_KEY=0; SPOTLIGHT_WHY=""; SPOTLIGHT_FIX=""
  : > "$1"
  if ! sudo -n true 2>/dev/null &&
     ! sudo -n -l plutil -convert xml1 -o - "$SPOTLIGHT_PLIST" >/dev/null 2>&1; then
    if [ "$APPLY" -ne 1 ] || ! sudo -v; then
      SPOTLIGHT_WHY="reading $SPOTLIGHT_PLIST needs sudo, and no sudo ticket is cached"
      SPOTLIGHT_FIX="run 'sudo -v', then re-run (or re-run with --apply)"
      return 1
    fi
  fi
  sr_xml=$(mktemp); sr_err=$(mktemp)
  # The redirects run as this user on purpose: the copy is ours to delete.
  # shellcheck disable=SC2024
  if ! sudo -n plutil -convert xml1 -o - "$SPOTLIGHT_PLIST" > "$sr_xml" 2> "$sr_err"; then
    # Some plutil builds print the error on stdout (the CI runner's does), so
    # stderr first, then stdout.
    sr_msg=$(cat "$sr_err" "$sr_xml" | grep -m 1 . || :)
    # A plutil that says nothing at all: ask whether the file is there.
    if [ -z "$sr_msg" ] && ! sudo -n test -e "$SPOTLIGHT_PLIST"; then
      sr_msg="No such file"
    fi
    rm -f "$sr_xml" "$sr_err"
    case "$sr_msg" in
      *"no such file"*|*"No such file"*)
        SPOTLIGHT_WHY="$SPOTLIGHT_PLIST does not exist"
        SPOTLIGHT_FIX="check that Spotlight indexes this volume: mdutil -s /" ;;
      # Root that cannot open a file has hit TCC, not a file mode. The
      # message says "Operation not permitted" or "don't have permission".
      *"not permitted"*|*"permission"*)
        SPOTLIGHT_WHY="sudo cannot open $SPOTLIGHT_PLIST without Full Disk Access"
        SPOTLIGHT_FIX="grant this terminal Full Disk Access (System Settings > Privacy & Security > Full Disk Access), then re-run" ;;
      *)
        SPOTLIGHT_WHY="could not read $SPOTLIGHT_PLIST: ${sr_msg:-plutil failed}"
        SPOTLIGHT_FIX="read it by hand: sudo plutil -p $SPOTLIGHT_PLIST" ;;
    esac
    return 1
  fi
  # A missing key is an empty list, not an error: a volume that never had an
  # exclusion has no array. PlistBuddy prints an array as `Array {`, one
  # indented value per line, then `}`.
  if "$PLISTBUDDY" -c 'Print :Exclusions' "$sr_xml" > "$sr_err" 2>/dev/null; then
    SPOTLIGHT_KEY=1
    sed -e '1d' -e '$d' -e 's/^[[:space:]]*//' "$sr_err" | grep -v '^$' > "$1" || :
  fi
  rm -f "$sr_xml" "$sr_err"
  return 0
}

# Compares <profile>.spotlight with the live list: `ok` per present path,
# `MISSING` per absent one, `EXTRA` per path the profile does not name. Under
# --apply it adds each missing path and restarts mds once, all through sudo_run
# so a refused sudo defers. It never removes a path: an exclusion someone added
# by hand is a decision, and capture is how it reaches the profile.
#
# mds reads the list when it starts, so an edit without the restart does
# nothing until the next boot. After the restart the list is read again; a path
# still absent then means something wrote the file back.
system_spotlight() {
  wanted=$(spotlight_wanted)
  if [ -z "$wanted" ]; then
    echo "  --      no Spotlight exclusions in this profile"
    return 0
  fi
  ss_cur=$(mktemp)
  if ! spotlight_read "$ss_cur"; then
    rm -f "$ss_cur"
    echo "  DEFER   Spotlight exclusions not read: $SPOTLIGHT_WHY; $SPOTLIGHT_FIX"
    if [ "$APPLY" -eq 1 ]; then
      DEFERRED="$DEFERRED    $SPOTLIGHT_FIX  (Spotlight exclusions)
"
    fi
    return 0
  fi
  missing=""
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    if grep -Fxq -- "$p" "$ss_cur"; then
      echo "  ok      Spotlight excludes $p"
    else
      echo "  MISSING Spotlight exclusion $p"
      missing="$missing$p
"
    fi
  done <<EOF_SPOTLIGHT
$wanted
EOF_SPOTLIGHT
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    printf '%s\n' "$wanted" | grep -Fxq -- "$p" \
      || echo "  EXTRA   Spotlight exclusion $p (not in the profile; left in place, capture records it)"
  done < "$ss_cur"
  rm -f "$ss_cur"
  [ -n "$missing" ] || return 0

  added=0
  if [ "$SPOTLIGHT_KEY" -eq 0 ]; then
    sudo_run "sudo $PLISTBUDDY -c 'Add :Exclusions array' $SPOTLIGHT_PLIST" \
      "$PLISTBUDDY" -c 'Add :Exclusions array' "$SPOTLIGHT_PLIST"
  fi
  # A heredoc, not a pipe: `added` and DEFERRED must outlive the loop.
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    # PlistBuddy parses its -c string itself: an apostrophe is "Unclosed
    # Quotes" (and it still exits 0), a double quote is dropped from the
    # value. The path stays MISSING, and the add is left to a person.
    case "$p" in
      *\'*|*\"*|*\\*)
        echo "  SKIP    cannot add $p: PlistBuddy mangles quotes and backslashes; add it in System Settings > Spotlight"
        continue ;;
    esac
    # `:Exclusions:` with no index appends to the array.
    ss_before="$DEFERRED"
    sudo_run "sudo $PLISTBUDDY -c 'Add :Exclusions: string $p' $SPOTLIGHT_PLIST" \
      "$PLISTBUDDY" -c "Add :Exclusions: string $p" "$SPOTLIGHT_PLIST"
    [ "$DEFERRED" = "$ss_before" ] && added=$((added + 1))
  done <<EOF_SPOTLIGHT
$missing
EOF_SPOTLIGHT
  [ "$added" -gt 0 ] || return 0
  sudo_run "sudo launchctl kickstart -k system/com.apple.metadata.mds" \
    launchctl kickstart -k system/com.apple.metadata.mds
  [ "$APPLY" -eq 1 ] || return 0
  ss_cur=$(mktemp)
  if spotlight_read "$ss_cur"; then
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      grep -Fxq -- "$p" "$ss_cur" \
        || echo "  MISSING Spotlight exclusion $p (still absent after the add and the mds restart)"
    done <<EOF_SPOTLIGHT
$missing
EOF_SPOTLIGHT
  fi
  rm -f "$ss_cur"
}

# Report-only: community plugins are installed from inside Obsidian
# (Settings -> Community plugins), there is no sanctioned CLI. The vault
# gitignores .obsidian/ (it holds the Local REST API TLS key), so the
# profile manifest is the only portable record of the plugin set.
# The vault sits under ~/Documents, which the shell's TCC grant does not
# cover on this machine — the listing goes through python3 (which has
# Full Disk Access) instead of ls/find. PATH python3 (Homebrew) on purpose:
# it is the binary that actually holds the grant. Pinning to /usr/bin/python3
# looked tidier (its path survives brew upgrades) but macOS ignores user FDA
# grants for Xcode's python under launchd — tested 2026-08-29 as the bundle,
# the inner binary, toggled, and after a TCC reset; every variant fails.
stage_obsidian() {
  echo "== obsidian"
  entries=$(manifest obsidian)
  if [ -z "$entries" ]; then
    echo "  no Obsidian plugins in this profile"
    return 0
  fi
  vault="$(st_shared OBSIDIAN_VAULT)"
  if [ -z "$vault" ]; then
    echo "  SKIP    OBSIDIAN_VAULT not set (shared.env or the environment)"
    return 0
  fi
  py="${MACHINE_SETUP_PYTHON:-python3}"
  # Exit 1 is no vault; a vault with no plugins yet lists none. An empty
  # list used to read as no vault (sd:3548). Bounded: the vault may sit on a
  # synced or network folder that stalls (sd:4816); a timeout is no answer,
  # not a vault that is not there.
  ob_rc=0
  installed=$(bound_step 30 "$py" -c 'import pathlib, sys
vault = pathlib.Path(sys.argv[1]) / ".obsidian"
d = vault / "plugins"
try:
    if not vault.is_dir():
        sys.exit(1)
    names = sorted(p.name for p in d.iterdir() if p.is_dir()) if d.exists() else []
except OSError:
    sys.exit(1)
print("\n".join(names))' "$vault" 2>/dev/null) || ob_rc=$?
  if [ "$ob_rc" -eq 124 ]; then
    echo "  FAILED  the vault did not answer in time: $vault; its plugins were not checked"
    return 0
  elif [ "$ob_rc" -ne 0 ]; then
    echo "  SKIP    vault not found or unreadable: $vault (set OBSIDIAN_VAULT)"
    return 0
  fi
  echo "$entries" | while read -r p; do
    if echo "$installed" | grep -qx "$p"; then
      echo "  ok      plugin $p"
    else
      echo "  MISSING plugin $p — install in Obsidian: Settings -> Community plugins"
    fi
  done
  echo "$installed" | while read -r p; do
    [ -n "$p" ] || continue
    echo "$entries" | grep -qx "$p" \
      || echo "  extra   plugin $p (installed, not in profile — add it or remove the plugin)"
  done
}

# iTerm2 keeps everything — profiles, keymaps, colors — in one nested plist,
# so per-key `defaults write` is useless here. iTerm2's own answer is a custom
# prefs folder: point it at a synced directory and the whole plist travels
# with the machine. The manifest holds that one path, profile-scoped because
# the Drive mount differs per machine.
stage_iterm2() {
  echo "== iterm2"
  dir=$(manifest iterm2 | head -1)
  if [ -z "$dir" ]; then
    echo "  ok      iTerm2 prefs stay local (no synced folder in $PROFILE.iterm2)"
    return 0
  fi
  if [ ! -d "$APPLICATIONS_DIR/iTerm.app" ]; then
    echo "  SKIP    iTerm.app not installed (cask iterm2)"
    return 0
  fi
  # Exit 3 is no folder, 4 a folder with no plist. Bounded like the vault
  # read: the folder sits on a synced mount that stalls (sd:4832); a timeout
  # or a failed read is no answer, not a folder that is not there.
  py="${MACHINE_SETUP_PYTHON:-python3}"
  it_rc=0
  bound_step 30 "$py" -c 'import os, stat, sys
def mode(path):
    try:
        return os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0
if not stat.S_ISDIR(mode(sys.argv[1])):
    sys.exit(3)
if not stat.S_ISREG(mode(os.path.join(sys.argv[1], "com.googlecode.iterm2.plist"))):
    sys.exit(4)' "$dir" 2>/dev/null || it_rc=$?
  if [ "$it_rc" -eq 3 ]; then
    echo "  MISSING prefs folder $dir — not synced down yet; re-run once it is"
    return 0
  fi
  # Repointing iTerm2 at an empty folder makes it write fresh defaults there,
  # and the synced settings are what get lost. Stop before touching prefs.
  if [ "$it_rc" -eq 4 ]; then
    echo "  MISSING $dir/com.googlecode.iterm2.plist — folder is empty, not repointing iTerm2"
    return 0
  fi
  if [ "$it_rc" -ne 0 ]; then
    it_why="could not be read"
    [ "$it_rc" -ne 124 ] || it_why="did not answer in time"
    echo "  DIFFERS prefs folder $dir $it_why, state unknown; iTerm2 not repointed"
    return 0
  fi
  echo "  ok      com.googlecode.iterm2.plist present"

  changed=0
  cur=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || echo "(unset)")
  if [ "$cur" = "$dir" ]; then
    echo "  ok      PrefsCustomFolder = $cur"
  else
    defaults_write com.googlecode.iterm2 PrefsCustomFolder string "$dir"
    changed=1
  fi
  cur=$(defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null || echo "(unset)")
  if [ "$cur" = "1" ]; then
    echo "  ok      LoadPrefsFromCustomFolder = 1"
  else
    defaults_write com.googlecode.iterm2 LoadPrefsFromCustomFolder bool true
    changed=1
  fi

  if [ "$changed" -eq 1 ]; then
    echo "  NOTE    quit iTerm2 before applying: it rewrites its plist on quit"
    echo "          and a running instance would overwrite these keys"
  fi
}

# The RAM disk the gate's and test runs' temp folders go to (sd:7092).
# fs_usage on the hub put about 13,000 of 54,801 file writes in 30 s in
# sd-tests-* and sd-local-gate-* folders under $TMPDIR, while fseventsd
# grew to 17 GB. Off until machine-setup.env sets MACHINE_SETUP_TMPDISK_MB.
# A consumer takes the disk only while .tmpdisk-ready exists and else keeps
# $TMPDIR, so a missing disk costs speed, never a run. No root: hdiutil
# and diskutil run as the user. The markers take effect at a mount, so the
# stage writes them, mounts again, and only then writes .tmpdisk-ready.
#
# The login agent and the nightly update are two triggers that can meet,
# so the stage takes its lock before it reads a disk, and reads and acts
# only under it. It detaches only the device it attached in the same run,
# after its erase failed: a device number proves no identity across runs,
# and any other RAM disk may be the operator's. An unmounted RAM disk is
# named with the command to detach it by hand and left alone; while one
# of the configured size exists, the stage makes no second disk beside it.
# The RAM disk at the mount point is the volume this stage names sd-tmp:
# writing the markers and mounting it again changes no data on it.
# APFS, not HFS+: HFS+ keeps whole-second mtimes, and pack tests that see
# a change by mtime missed writes on it (sd:7594). A disk there whose APFS
# volume hdiutil does not list is drift of unknown file system, HFS+ or an
# APFS volume the lookup missed (sd:7645): the stage takes its ready mark
# away and leaves the disk for the operator to detach.
#
# A RAM disk's helper keeps every page ever written: deleted files free
# none back, so the hub's 16 GiB disk held 15.5 GB resident with 1.4 GB
# in use, and swap grew to 6 GB (sd:10992). When the helper holds more
# than half the disk beyond what its files use, the stage makes the disk
# again, the second detach: of the device it found at the mount point in
# this run, read again just before. It takes the ready mark away first,
# waits TMPDISK_GRACE seconds for a consumer that read the mark, then up
# to TMPDISK_DRAIN seconds for the disk to hold no entry but its markers,
# and looks again; a disk still busy gets its mark back for the next run.
TMPDISK_NAME=sd-tmp
TMPDISK_VOLUMES="${MACHINE_SETUP_TMPDISK_VOLUMES:-/Volumes}"
TMPDISK_MB="${MACHINE_SETUP_TMPDISK_MB:-}"
TMPDISK_MARKERS=".fseventsd/no_log .metadata_never_index"
TMPDISK_GRACE="${MACHINE_SETUP_TMPDISK_GRACE:-5}"
case $TMPDISK_GRACE in ''|*[!0-9]*) TMPDISK_GRACE=5 ;; esac
# Up to 45 min: a lane gate ran about 40 (sd:12191); the job's limit is 2 h.
TMPDISK_DRAIN="${MACHINE_SETUP_TMPDISK_DRAIN:-2700}"
case $TMPDISK_DRAIN in ''|*[!0-9]*) TMPDISK_DRAIN=2700 ;; esac
# A symlink whose target is the holder's pid: `ln -s` makes it with its
# pid in one step, so no contender ever reads a lock with no pid.
TMPDISK_LOCK="$STATE_DIR/tmpdisk.lock"

# One line per disk image: device, sectors, mount point or `-`, its
# APFS volume or `-`, and its helper's pid or `-`. An image from a file prints `file` as its sectors,
# so it is never the RAM disk. An APFS erase makes a synthesized
# container and volume that hdiutil lists under the ram:// image; the
# volume, not the device, is what `diskutil mount` takes. The device is
# the entity whose content hint is neither: a reused low number can make
# the container's name the shorter one (sd:7636).
tmpdisk_images() {
  td_plist=$(bound_step 60 hdiutil info -plist) || return 1
  printf '%s' "$td_plist" | python3 -c '
import plistlib, sys
APFS_CONTAINER = "EF57347C-0000-11AA-AA11-00306543ECAC"
APFS_VOLUME = "41504653-0000-11AA-AA11-00306543ECAC"
for image in plistlib.loads(sys.stdin.buffer.read()).get("images", []):
    path = image.get("image-path", "")
    sectors = path[len("ram://"):] if path.startswith("ram://") else "file"
    entities = image.get("system-entities", [])
    devs = sorted((e.get("dev-entry", "") for e in entities
                   if e.get("content-hint") not in (APFS_CONTAINER, APFS_VOLUME)), key=len)
    mounts = [e["mount-point"] for e in entities if e.get("mount-point")]
    volumes = sorted((e for e in entities if e.get("content-hint") == APFS_VOLUME),
                     key=lambda e: not e.get("mount-point"))
    if devs:
        pid = image.get("hdid-pid")
        print(devs[0], sectors, mounts[0] if mounts else "-",
              volumes[0].get("dev-entry") or "-" if volumes else "-",
              pid if isinstance(pid, int) and pid > 0 else "-", sep="\t")
'
}

# One bounded step, its output dropped; a failure prints FAILED.
tmpdisk_step() { # seconds, command...
  td_secs=$1
  shift
  bound_step "$td_secs" "$@" >/dev/null || { td_rc=$?; note_failure "$*" "$td_rc"; return "$td_rc"; }
}

# Takes the lock, or says why not. Only a lock that names a pid that is
# gone is removed; one with no readable pid stays for the operator.
tmpdisk_lock() {
  mkdir -p "$STATE_DIR" || { note_failure "mkdir $STATE_DIR" 1; return 1; }
  # `ln -s` into a folder at that path would make a link inside it.
  if [ ! -d "$TMPDISK_LOCK" ] || [ -L "$TMPDISK_LOCK" ]; then
    ln -s "$$" "$TMPDISK_LOCK" 2>/dev/null && return 0
  fi
  td_holder=$(readlink "$TMPDISK_LOCK" 2>/dev/null || :)
  case $td_holder in
    ''|*[!0-9]*)
      echo "  SKIP    $TMPDISK_LOCK names no pid; remove it once no run holds it"
      return 1 ;;
  esac
  if kill -0 "$td_holder" 2>/dev/null; then
    echo "  SKIP    another run (pid $td_holder) holds $TMPDISK_LOCK"
    return 1
  fi
  # Moved aside, not removed: a contender may have cleared the dead lock
  # and taken its own since the read above. The moved link names whose
  # lock it was; a live one goes back, or stays beside it for the operator.
  mv "$TMPDISK_LOCK" "$TMPDISK_LOCK.$$" 2>/dev/null || { echo "  SKIP    another run took $TMPDISK_LOCK"; return 1; }
  td_moved=$(readlink "$TMPDISK_LOCK.$$" 2>/dev/null || :)
  if [ "$td_moved" != "$td_holder" ]; then
    mv -n "$TMPDISK_LOCK.$$" "$TMPDISK_LOCK" 2>/dev/null || :
    echo "  SKIP    another run (pid $td_moved) took $TMPDISK_LOCK"
    return 1
  fi
  rm -f "$TMPDISK_LOCK.$$"
  ln -s "$$" "$TMPDISK_LOCK" 2>/dev/null && return 0
  echo "  SKIP    another run took $TMPDISK_LOCK"
  return 1
}

# Writes the markers, mounts again so FSEvents and Spotlight read them,
# then marks the volume ready. A busy volume fails
# the unmount and stays as it was; the next run tries again.
tmpdisk_remount() { # mount, APFS volume device
  # A recycle stopped after it closed the root left it without write bits.
  { chmod ug+w "$1" && mkdir -p "$1/.fseventsd" && : > "$1/.fseventsd/no_log" && : > "$1/.metadata_never_index"; } ||
    { note_failure "write the markers in $1" 1; return 1; }
  tmpdisk_step 60 diskutil unmount "$1" || return 1
  tmpdisk_step 60 diskutil mount "$2" || return 1
  for td_marker in $TMPDISK_MARKERS; do
    [ -f "$1/$td_marker" ] || { note_failure "diskutil mount $2 did not mount it at $1" 1; return 1; }
  done
  : > "$1/.tmpdisk-ready" || { note_failure "mark $1 ready" 1; return 1; }
}

tmpdisk_create() { # mount, sectors
  td_out=$(bound_step 60 hdiutil attach -nomount "ram://$2") ||
    { td_rc=$?; note_failure "hdiutil attach -nomount ram://$2" "$td_rc"; return 1; }
  td_dev=$(printf '%s\n' "$td_out" | awk 'NR == 1 { print $1 }')
  case $td_dev in
    /dev/disk[0-9]*) ;;
    *) note_failure "hdiutil attach -nomount ram://$2 named no device" 1; return 1 ;;
  esac
  # The one detach: the device this run attached, whose erase failed.
  td_erased=1
  tmpdisk_step 120 diskutil erasevolume APFS "$TMPDISK_NAME" "$td_dev" || td_erased=0
  if [ "$td_erased" -eq 1 ] && [ ! -d "$1" ]; then
    note_failure "diskutil erasevolume did not mount $td_dev at $1" 1
    td_erased=0
  fi
  if [ "$td_erased" -eq 0 ]; then
    tmpdisk_step 60 hdiutil detach "$td_dev" || :
    return 1
  fi
  # A failed read leaves the disk unmarked; the next run finishes it.
  if ! td_images=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the volume on $td_dev is unknown" 1
    return 1
  fi
  td_vol=$(printf '%s\n' "$td_images" | awk -F '\t' -v d="$td_dev" '$1 == d { print $4 }')
  case $td_vol in
    /dev/disk*) ;;
    *) note_failure "hdiutil info -plist lists no APFS volume on $td_dev after its erase" 1; return 1 ;;
  esac
  tmpdisk_remount "$1" "$td_vol" || return 1
  echo "  created $1 — RAM disk $td_dev, $TMPDISK_MB MiB, FSEvents log and Spotlight off"
}

# MiB the helper holds beyond what the disk's files use; empty when a
# read fails, so an unknown size never makes the disk again. Its physical
# footprint counts pages swapped or compressed away, which RSS misses
# (sd:13056); RSS stands in only when footprint gives no number.
tmpdisk_freed() { # mount, helper pid
  case $2 in ''|*[!0-9]*) return 0 ;; esac
  td_rss=$(bound_step 30 footprint -f bytes --noCategories -p "$2" 2>/dev/null |
    awk '$1 == "phys_footprint:" && $3 == "B" && $2 ~ /^[0-9]+$/ { print int($2 / 1024); exit }') || td_rss=
  case $td_rss in
    ''|*[!0-9]*) td_rss=$(ps -o rss= -p "$2" 2>/dev/null | tr -d ' ') || return 0 ;;
  esac
  td_used=$(df -Pk "$1" 2>/dev/null | awk 'NR == 2 { print $3 }') || return 0
  case $td_rss in ''|*[!0-9]*) return 0 ;; esac
  case $td_used in ''|*[!0-9]*) return 0 ;; esac
  echo $(((td_rss - td_used) / 1024))
}

# True while the disk holds any entry but the stage's own markers, or
# its root cannot be read. A glob, not ls: ls hides dot names, and a
# name with a newline would split into lines that look like markers.
tmpdisk_in_use() { # mount
  [ -r "$1" ] && [ -x "$1" ] || return 0
  for td_entry in "$1"/* "$1"/.[!.]* "$1"/..?*; do
    [ -e "$td_entry" ] || [ -L "$td_entry" ] || continue
    case ${td_entry##*/} in
      .fseventsd|.metadata_never_index|.tmpdisk-ready) ;;
      *) return 0 ;;
    esac
  done
  return 1
}

# Puts back the traps tmpdisk_recycle found.
tmpdisk_untrap() {
  trap - HUP INT TERM
  eval "$td_traps"
}

# Gives the root its write bits and the ready mark back.
tmpdisk_reopen() { # mount
  chmod ug+w "$1" && : > "$1/.tmpdisk-ready" || { note_failure "mark $1 ready again" 1; return 1; }
}

# Makes the disk again to give its freed pages back (sd:10992). After the
# wait the root loses its write bits, so a consumer that read the mark
# but made no folder yet cannot make one on a disk about to go; one that
# did is seen by the last look, just before the detach.
# A busy disk drains: with the mark gone, new consumers keep $TMPDIR,
# and the stage polls up to TMPDISK_DRAIN seconds for the folders on it
# to go; gates hold it at every nightly slot (sd:12191). A stop in the
# drain gives the mark back and frees the lock: a caller's bound (a cron
# limit, Ctrl-C) sends TERM, and the disk keeps serving consumers. A KILL
# leaves no mark, and the next run's remount writes it again.
# A reclaim that could not run: drift (sd:13477). Not a failed run: the
# disk stays good and keeps its key, and a nonzero exit pages the operator
# as data at risk. The attention line opens the job's report on Today
# instead, as the later status pass sees only a disk to reclaim (lane and
# lead reviews of build 3515). A run with no drain (the satellite refresh
# sets it to 0) chose not to wait: its busy disk is a skip, and the
# nightly run drains it.
tmpdisk_unreclaimed() { # what
  if [ "$TMPDISK_DRAIN" -eq 0 ]; then
    echo "  SKIP    $1"
    return 0
  fi
  echo "  DIFFERS $1"
  echo "SD_REPORT_ATTENTION: sd-tmp reclaim on $(hostname -s): did not run: $1"
}

tmpdisk_recycle() { # mount, device, sectors
  td_traps=$(trap)
  td_stop_mnt=$1
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 129' HUP
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 130' INT
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 143' TERM
  rm -f "$1/.tmpdisk-ready" || { note_failure "remove $1/.tmpdisk-ready" 1; tmpdisk_untrap; return 1; }
  sleep "$TMPDISK_GRACE"
  td_waited=0
  while tmpdisk_in_use "$1" && [ "$td_waited" -lt "$TMPDISK_DRAIN" ]; do
    td_poll=$((TMPDISK_DRAIN - td_waited))
    [ "$td_poll" -le 10 ] || td_poll=10
    sleep "$td_poll"
    td_waited=$((td_waited + td_poll))
  done
  tmpdisk_untrap
  if tmpdisk_in_use "$1"; then
    tmpdisk_reopen "$1" || return 1
    tmpdisk_unreclaimed "$1 holds an entry the stage did not write; the next run makes it again"
    return 0
  fi
  # Unmarked and closed from here: a stop leaves a disk the next run's
  # remount opens and marks again.
  chmod a-w "$1" || { note_failure "close $1 to new folders" 1; tmpdisk_reopen "$1" || :; return 1; }
  if ! td_now=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the RAM disk's state is unknown" 1
    return 1
  fi
  td_same=$(printf '%s\n' "$td_now" | awk -F '\t' -v m="$1" -v d="$2" -v s="$3" '$1 == d && $2 == s && $3 == m')
  if [ -z "$td_same" ]; then
    note_failure "$2 is no longer the RAM disk at $1" 1
    return 1
  fi
  if tmpdisk_in_use "$1"; then
    tmpdisk_reopen "$1" || return 1
    tmpdisk_unreclaimed "a consumer took $1 during the wait; the next run makes it again"
    return 0
  fi
  # Exit 16 is EBUSY: a process holds a file on the disk though no entry
  # shows, and the disk stays mounted and good. It failed the nightly and
  # unset sd.tmp_disk (sd:12754); the next run tries again instead.
  td_rc=0
  bound_step 60 hdiutil detach "$2" >/dev/null || td_rc=$?
  if [ "$td_rc" -eq 16 ] && [ -d "$1/.fseventsd" ]; then
    tmpdisk_reopen "$1" || return 1
    # Name the holders now: the folders they hold may be gone by the
    # time someone runs lsof by hand (sd:13712). A failed read names none.
    # They go on a line of their own: the report folds nights by the
    # attention text, so a pid or count in it opened a new report each
    # night (review of build 3623).
    td_who=$(bound_step 30 lsof -F pcn +f -- "$1" 2>/dev/null | python3 "$DIR/tmpdisk_holders.py" "$1" 2>/dev/null) || td_who=
    [ -z "$td_who" ] || echo "  --      holders of $1: $td_who"
    tmpdisk_unreclaimed "$1 is busy: hdiutil detach $2 exited 16; the next run makes it again; holders: lsof +f -- $1"
    return 0
  fi
  if [ "$td_rc" -ne 0 ]; then
    note_failure "hdiutil detach $2" "$td_rc"
    [ ! -d "$1/.fseventsd" ] || tmpdisk_reopen "$1" || :
    return 1
  fi
  tmpdisk_create "$1" "$3"
}

stage_tmpdisk() {
  echo "== tmpdisk"
  if [ -z "$TMPDISK_MB" ]; then
    echo "  --      off: MACHINE_SETUP_TMPDISK_MB is unset"
    # Off, the stage owns no disk: it takes back only its own mount
    # point, or the gate keeps a disk no run checks any more.
    tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
    return 0
  fi
  case $TMPDISK_MB in
    *[!0-9]*|0*)
      echo "  DIFFERS MACHINE_SETUP_TMPDISK_MB='$TMPDISK_MB' is not a size in MiB; set a whole number such as 16384"
      tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
      return 0 ;;
  esac
  # Dry runs too: a read while another run sits between two steps sees
  # its device as no one's.
  tmpdisk_lock || return 0
  TMPDISK_ACCEPTED=
  tmpdisk_locked || :
  rm -f "$TMPDISK_LOCK"
  if [ -n "$TMPDISK_ACCEPTED" ]; then
    tmpdisk_sd_key "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
  else
    # A rejected disk takes back only its own mount point: a path the
    # operator named for another disk stays (lead review of build 2878).
    tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
  fi
}

# The pack's gate takes the disk only at the path sd.tmp_disk names, and
# only while it is mounted with .tmpdisk-ready (pack sd:11263): unset, the
# gate runs without it. The stage names its mount point there only when
# this run accepted the disk (ok, or made, mounted or recycled), and
# unsets it otherwise: a disk of another size, unknown file system or
# unreadable state may still hold an old ready mark (sd:11637). An empty
# mount point means unset. Only a read that answers "not set" counts as
# unset. Every exit of the stage but a held lock settles the key: the
# run that holds the lock does. With a second argument the key is unset
# only when it names that path; a path for another disk is left without
# a line.
tmpdisk_sd_key() { # mount point, or "" for unset; [only this value]
  tk_sd="$SD_PACK_ROOT/bin/sd"
  # No pack, no gate to tell: the repos stage clones it.
  [ -x "$tk_sd" ] || return 0
  tk_err=$(mktemp) || { note_failure "mktemp for sd config get sd.tmp_disk" 1; return 1; }
  tk_rc=0
  tk_have=$(bound_step 30 "$tk_sd" config get sd.tmp_disk 2>"$tk_err" </dev/null) || tk_rc=$?
  if [ "$tk_rc" -ne 0 ]; then
    if grep -qF "sd.tmp_disk is not set" "$tk_err"; then
      tk_have=
    else
      note_failure "sd config get sd.tmp_disk: $(head -1 "$tk_err")" "$tk_rc"
      rm -f "$tk_err"
      return 1
    fi
  fi
  rm -f "$tk_err"
  [ -z "${2:-}" ] || [ -z "$tk_have" ] || [ "$tk_have" = "$2" ] || return 0
  if [ "$tk_have" = "$1" ]; then
    echo "  ok      sd setting sd.tmp_disk=${1:-unset}"
  elif [ -z "$1" ]; then
    echo "  DIFFERS sd setting sd.tmp_disk is $tk_have, want unset: the gate keeps \$TMPDIR until the disk is right"
    run bound_step 30 "$tk_sd" config unset sd.tmp_disk
  else
    echo "  DIFFERS sd setting sd.tmp_disk is ${tk_have:-unset}, want $1"
    run bound_step 30 "$tk_sd" config set sd.tmp_disk "$1"
  fi
}

# Everything below runs under the lock.
tmpdisk_locked() {
  td_mnt="$TMPDISK_VOLUMES/$TMPDISK_NAME"
  td_sectors=$((TMPDISK_MB * 2048))
  # A failed read is unknown, not an absent disk: making one then could
  # stack a second volume beside a live one.
  if ! td_images=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the RAM disk's state is unknown" 1
    return 1
  fi
  td_at=$(printf '%s\n' "$td_images" | awk -F '\t' -v m="$td_mnt" '$3 == m')
  td_action=none
  td_unmounted=$(printf '%s\n' "$td_images" | awk -F '\t' '$2 != "file" && $3 == "-" { print $1 }')
  for td_other in $td_unmounted; do
    echo "  --      $td_other: an unmounted RAM disk; left alone; detach it by hand: hdiutil detach $td_other"
  done
  if [ -n "$td_at" ]; then
    td_dev=$(printf '%s\n' "$td_at" | cut -f1)
    td_have=$(printf '%s\n' "$td_at" | cut -f2)
    td_vol=$(printf '%s\n' "$td_at" | cut -f4)
    td_pid=$(printf '%s\n' "$td_at" | cut -f5)
    if [ "$td_have" = file ]; then
      echo "  DIFFERS $td_mnt exists and is not a RAM disk; move it away, then rerun"
      return 0
    fi
    # Before the size check: a ready disk of any size with no APFS volume
    # loses its mark. No volume entity is not proof of HFS+ (sd:7645).
    if [ "$td_vol" = - ]; then
      echo "  DIFFERS $td_mnt: hdiutil info lists no APFS volume on $td_dev, so its file system is unknown, and HFS+ mtimes hide changes from tests; detach it while no gate runs ('hdiutil detach $td_dev'), then rerun"
      [ -f "$td_mnt/.tmpdisk-ready" ] || return 0
      if [ "$APPLY" -ne 1 ]; then
        say "remove $td_mnt/.tmpdisk-ready so consumers keep \$TMPDIR"
        return 0
      fi
      rm -f "$td_mnt/.tmpdisk-ready" || { note_failure "remove $td_mnt/.tmpdisk-ready" 1; return 1; }
      echo "  removed $td_mnt/.tmpdisk-ready: consumers keep \$TMPDIR"
      return 0
    fi
    if [ "$td_have" != "$td_sectors" ]; then
      echo "  DIFFERS $td_mnt is $((td_have / 2048)) MiB, MACHINE_SETUP_TMPDISK_MB wants $TMPDISK_MB; detach it while no gate runs ('hdiutil detach $td_dev'), then rerun"
      return 0
    fi
    td_lack=""
    for td_marker in $TMPDISK_MARKERS; do
      [ -f "$td_mnt/$td_marker" ] || td_lack="$td_lack $td_marker"
    done
    td_action=remount
    if [ -n "$td_lack" ]; then
      echo "  DIFFERS $td_mnt lacks$td_lack; the stage writes them and mounts it again"
    elif [ ! -f "$td_mnt/.tmpdisk-ready" ]; then
      echo "  DIFFERS $td_mnt has not been mounted since its markers were written; the stage mounts it again"
    else
      td_action=none
      td_freed=$(tmpdisk_freed "$td_mnt" "$td_pid")
      if [ -n "$td_freed" ] && [ "$td_freed" -gt $((TMPDISK_MB / 2)) ]; then
        # Routine: a RAM disk never returns freed pages, so a day of gates
        # fills its helper every night. Only a failed reclaim is drift
        # (operator ruling, sd:13477).
        echo "  ok      $td_mnt: its helper holds $td_freed MiB its files no longer use; the stage reclaims it: makes it again while no consumer folder is on it"
        td_action=recycle
      else
        echo "  ok      $td_mnt — RAM disk $td_dev, $TMPDISK_MB MiB, FSEvents log and Spotlight off"
      fi
    fi
  elif [ -e "$td_mnt" ]; then
    echo "  DIFFERS $td_mnt exists and is not a RAM disk; move it away, then rerun"
    return 0
  else
    # A stopped or failed run may have left it unmounted: a second disk
    # beside it would strand it, and the stage cannot prove it its own.
    td_same=$(printf '%s\n' "$td_images" | awk -F '\t' -v s="$td_sectors" '$2 == s && $3 == "-" { print $1; exit }')
    if [ -n "$td_same" ]; then
      echo "  DIFFERS $td_mnt is missing, and $td_same is an unmounted RAM disk of $TMPDISK_MB MiB; no second disk is made beside it: detach it by hand, then rerun"
      return 0
    fi
    echo "  MISSING $td_mnt — no RAM disk of $TMPDISK_MB MiB"
    td_action=create
  fi
  if [ "$APPLY" -ne 1 ]; then
    case $td_action in
      create)  say "hdiutil attach -nomount ram://$td_sectors; diskutil erasevolume APFS $TMPDISK_NAME <device>; markers; mount its volume again" ;;
      remount) say "write the markers in $td_mnt; diskutil unmount and mount it again" ;;
      recycle) say "remove $td_mnt/.tmpdisk-ready; wait up to $TMPDISK_DRAIN s for no consumer folder on it; hdiutil detach $td_dev; make it again" ;;
    esac
    TMPDISK_ACCEPTED=1
    return 0
  fi
  case $td_action in
    create)  tmpdisk_create "$td_mnt" "$td_sectors" || return 1 ;;
    remount)
      tmpdisk_remount "$td_mnt" "$td_vol" || return 1
      echo "  mounted $td_mnt again with its markers" ;;
    recycle) tmpdisk_recycle "$td_mnt" "$td_dev" "$td_sectors" || return 1 ;;
  esac
  # Only a disk of the configured size, on APFS, that this run left
  # mounted or ready reaches here; every other path returned above.
  TMPDISK_ACCEPTED=1
}

# The one-shot move of a satellite's bulk storage from a local folder to
# the NAS (sd:8242; design:
# docs/work/archive/2026-11/2026-11-10-bulkmove-quiesce/). Off
# until machine-setup.env sets MACHINE_SETUP_BULK_NAS, the share's mount
# point; the data goes to its repo-storage folder. Once the folder is
# gone the stage says ok. Writers are quiesced, not identified: the
# stage holds the locks of this host's jobs that start pack runs, so no
# slot starts one, and checks the database for an open run before and
# after. Any refusal keeps the folder; rsync resumes, so a rerun is safe.
BULK_LOCAL="${MACHINE_SETUP_BULK_LOCAL:-$HOME/repo-storage}"
BULK_NAS="${MACHINE_SETUP_BULK_NAS:-}"
BULK_COPY_SECS="${MACHINE_SETUP_BULK_COPY_SECS:-21600}"
# The cron jobs that start build, draft and lane runs on a satellite.
# Four at most: their locks take fds 5-7 and 9 (8 is a cron run's own).
BULK_JOBS="build-dispatch lane-run lane-run-pack night-build"

# bound_step with the job locks' fds closed: no child holds a lock,
# so none can keep a job's slots off past the stage (review of build
# 782). The stage's shell keeps them; a flock ends with its last fd.
bulk_step() { bound_step "$@" 5>&- 6>&- 7>&- 9>&-; }

# This host's open build and draft runs, and the lane entries it runs,
# one per line; fails when the database cannot be read. maintenance.sh
# move reads the same query and the same BULK_JOBS (sd:8797).
bulk_open_runs() {
  bulk_step 120 "$SD_DB_PYTHON" -I "$ROOT/lib/open_runs.py" "$SD_PACK_ROOT"
}

# Refuses, with a FAILED line, while this host has an open run.
bulk_idle() { # when
  bi_runs=$(bulk_open_runs) || {
    note_failure "could not read this host's open runs $1; $BULK_LOCAL kept" 1; return 1; }
  [ -z "$bi_runs" ] && return 0
  note_failure "open run(s) $1: $(echo $bi_runs); $BULK_LOCAL kept, the next run tries again" 1
  return 1
}

# Takes each loaded job's own lock, the flock a cron run holds on fd 8
# (local-cron-jobs, sd:1251), on fds 5-7 and 9 of this shell, and keeps them.
# A slot that fires meanwhile finds its lock held and skips; a job is
# never booted out, which would TERM a run mid-merge (sd:3317). A lock a
# run holds refuses; the run goes on. The lock sits beside the log
# launchd names for the label, as cron-jobs.sh's hold_job_lock finds it.
# An unloaded job, or one whose log folder is gone, cannot start a run.
# The kernel drops the locks when this shell exits, however it exits:
# bulk_step closes those fds in every child, so none holds them on.
bulk_hold_locks() {
  bh_fd=5
  for bh_job in $BULK_JOBS; do
    bh_label="$LABEL_PREFIX.cron.$bh_job"
    bh_out=$(launchctl print "gui/$(id -u)/$bh_label" 2>/dev/null) || continue
    bh_log=$(printf '%s\n' "$bh_out" | sed -n 's/^[[:space:]]*stdout path = //p' | head -1)
    if [ -z "$bh_log" ]; then
      note_failure "launchd names no log for $bh_label, so its lock is unknown; $BULK_LOCAL kept" 1
      return 1
    fi
    [ -d "${bh_log%/*}" ] || continue
    bh_lock="${bh_log%/*}/.$bh_job.flock"
    bh_rc=0
    eval "exec $bh_fd>>\"\$bh_lock\"" 2>/dev/null &&
      perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", $ARGV[0]) or exit 2; flock($fh, LOCK_EX|LOCK_NB) or exit 1; exit 0' "$bh_fd" ||
      bh_rc=$?
    case $bh_rc in
      0) echo "  held    $bh_job's lock; its slots skip until the move ends" ;;
      1) note_failure "a run of $bh_job is in progress; left running, $BULK_LOCAL kept, the next run tries again" 1
         return 1 ;;
      *) note_failure "could not test $bh_job's lock $bh_lock; $BULK_LOCAL kept" 1
         return 1 ;;
    esac
    bh_fd=$((bh_fd + 1))
    if [ "$bh_fd" -eq 8 ]; then bh_fd=9; fi # fd 8 is a cron run's own lock
  done
  return 0
}

# The NAS files the copy would replace (sd:8319), reported, not refused:
# the local folder is the newer copy of every file this machine wrote.
bulk_overwrites() { # src, dst
  bo_out=$(bulk_step 600 rsync -ain "$1/" "$2/") || {
    echo "  --      could not list NAS files the copy would replace"; return 0; }
  # A new file reads >f+++; openrsync prints fewer flag columns than rsync.
  bo_hit=$(printf '%s\n' "$bo_out" | awk '$1 ~ /^>f/ && $1 !~ /^>f\+/ { sub(/^[^ ]+ /, ""); print }')
  [ -n "$bo_hit" ] || return 0
  echo "  note    the copy replaces $(printf '%s\n' "$bo_hit" | grep -c .) NAS file(s): $(printf '%s\n' "$bo_hit" | head -5 | tr '\n' ' ')"
}

# The files rsync would still copy from $1 to $2, by checksum.
bulk_left() { # src, dst, [rsync flag]
  bl_out=$(bulk_step "$BULK_COPY_SECS" rsync -anc ${3:+"$3"} --out-format='%n' "$1/" "$2/") || return 1
  printf '%s\n' "$bl_out" | grep -v '/$' | grep -c . || :
}

# Whether $1 is $BULK_LOCAL or inside it, spelled either way.
bulk_inside() {
  bi_real=$(cd "$BULK_LOCAL" && pwd -P) || bi_real="$BULK_LOCAL"
  bi_path=$(cd "$1" 2>/dev/null && pwd -P) || bi_path="$1"
  case "$1/ $bi_path/" in
    "$BULK_LOCAL"/*|"$bi_real"/*|*" $BULK_LOCAL"/*|*" $bi_real"/*) return 0 ;;
  esac
  return 1
}

# The lane root: SD_LANE_ROOT, else sd.lane_root, else the pack's default.
bulk_lane_root() {
  if [ -n "${SD_LANE_ROOT:-}" ]; then
    bl_lane="$SD_LANE_ROOT"
  elif bl_lane=$(bulk_step 120 "$SD_PACK_ROOT/bin/sd" config get sd.lane_root 2>/dev/null); then
    :
  else
    bl_err=$(bulk_step 120 "$SD_PACK_ROOT/bin/sd" config get sd.lane_root 2>&1 >/dev/null) || :
    case "$bl_err" in
      *"sd.lane_root is not set"*) bl_lane="${XDG_STATE_HOME:-$HOME/.local/state}/sd/lanes" ;;
      *) return 1 ;;
    esac
  fi
  case "$bl_lane" in "~"*) bl_lane="$HOME${bl_lane#"~"}" ;; esac
  printf '%s\n' "$bl_lane"
}

stage_bulkmove() {
  echo "== bulkmove"
  if [ -z "$BULK_NAS" ]; then
    echo "  --      off: MACHINE_SETUP_BULK_NAS is unset"
    return 0
  fi
  bm_dst="$BULK_NAS/repo-storage"
  if ! is_satellite; then
    echo "  --      not a satellite: the hub keeps its bulk storage"
    return 0
  fi
  if hub_holder; then
    echo "  SKIP    this machine holds the hub role (promoted): its bulk storage stays"
    return 0
  fi
  if [ ! -d "$BULK_LOCAL" ]; then
    echo "  ok      $BULK_LOCAL is gone; bulk storage is $bm_dst"
    return 0
  fi
  echo "  DIFFERS $BULK_LOCAL still holds bulk storage; it moves to $bm_dst"
  if [ "$APPLY" -ne 1 ]; then
    say "hold the locks of $BULK_JOBS, copy $BULK_LOCAL to $bm_dst, set sd.bulk_storage_root, remove $BULK_LOCAL"
    return 0
  fi
  # Once the root names the NAS, jobs write there and the NAS holds the
  # newer files, so the copy and the switch are skipped. The folder goes
  # only through bulk_remove's guards either way: the root may have been
  # set by hand (review of build 772, ruling #52268). A root that does
  # not read refuses; only "not set" reads as not switched.
  bm_switched=0
  if bm_root=$(bulk_step 120 "$SD_PACK_ROOT/bin/sd" config get sd.bulk_storage_root 2>/dev/null); then
    # The pack expands a leading ~, so a ~/ root can name the NAS too.
    case "$bm_root" in "~"*) bm_root="$HOME${bm_root#"~"}" ;; esac
    # Compared by real path: a trailing slash or a link names it too.
    [ "$bm_root" != "$bm_dst" ] && [ "$(bulk_real "$bm_root" || :)" != "$(bulk_real "$bm_dst" || echo -)" ] ||
      bm_switched=1
  else
    bm_err=$(bulk_step 120 "$SD_PACK_ROOT/bin/sd" config get sd.bulk_storage_root 2>&1 >/dev/null) || :
    case "$bm_err" in
      *"sd.bulk_storage_root is not set"*) ;;
      *) note_failure "could not read sd.bulk_storage_root; $BULK_LOCAL kept" 1; return 0 ;;
    esac
  fi
  [ "$bm_switched" -eq 0 ] ||
    echo "  --      sd.bulk_storage_root already names $bm_dst; no copy over it"
  bulk_ready "$bm_dst" "before the copy" || return 0
  if [ "$bm_switched" -eq 0 ]; then
    run_ok mkdir -p "$bm_dst" || return 0
    bulk_overwrites "$BULK_LOCAL" "$bm_dst"
    # The long copy runs while the jobs still run; the one under their
    # locks takes only what changed since.
    run_ok bulk_step "$BULK_COPY_SECS" rsync -a "$BULK_LOCAL/" "$bm_dst/" || return 0
  fi
  bulkmove_quiet "$bm_dst" "$bm_switched" || :
  exec 5>&- 6>&- 7>&- 9>&-
}

# A folder's real path, links and trailing slashes resolved; one that
# does not exist yet resolves through its parent. Fails when neither does.
bulk_real() { # path
  br_p=$1
  while :; do case "$br_p" in ?*/) br_p=${br_p%/} ;; *) break ;; esac; done
  if [ -d "$br_p" ]; then (cd "$br_p" && pwd -P); return; fi
  br_up=$(cd "${br_p%/*}/" && pwd -P) || return 1
  printf '%s/%s\n' "${br_up%/}" "${br_p##*/}"
}

# Refuses when the local folder and the NAS folder are one folder, or
# one holds the other, compared by real path: the copies and the dry
# run then all pass, and the removal takes the only copy (review of
# build 782).
bulk_apart() { # dst
  ba_local=$(bulk_real "$BULK_LOCAL") && ba_dst=$(bulk_real "$1") || {
    note_failure "could not resolve $BULK_LOCAL or $1; $BULK_LOCAL kept" 1; return 1; }
  case "$ba_dst/" in "$ba_local"/*) ba_hit=1 ;; *) ba_hit=0 ;; esac
  case "$ba_local/" in "$ba_dst"/*) ba_hit=1 ;; esac
  [ "$ba_hit" -eq 0 ] && return 0
  note_failure "$BULK_LOCAL ($ba_local) overlaps $1 ($ba_dst); $BULK_LOCAL kept" 1
  return 1
}

# The checks every step that writes the NAS or removes the folder needs:
# the share mounted, the lane root outside the folder, no open run.
bulk_ready() { # dst, when
  if ! mount | grep -qF " on $BULK_NAS ("; then
    note_failure "$BULK_NAS is not mounted; $BULK_LOCAL kept" 1
    return 1
  fi
  bulk_apart "$1" || return 1
  # A lane root inside the folder would go with it (review of sd:8242).
  br_lane=$(bulk_lane_root) || {
    note_failure "could not read sd.lane_root; $BULK_LOCAL kept" 1; return 1; }
  if bulk_inside "$br_lane"; then
    note_failure "the lane root $br_lane is inside $BULK_LOCAL: move it first; $BULK_LOCAL kept" 1
    return 1
  fi
  bulk_idle "$2"
}

# The steps that run under the jobs' locks; any return keeps the folder.
bulkmove_quiet() { # dst, switched
  bulk_hold_locks || return 1
  bulk_idle "under the job locks" || return 1
  if [ "$2" -eq 0 ]; then
    run_ok bulk_step "$BULK_COPY_SECS" rsync -a "$BULK_LOCAL/" "$1/" || return 1
    bq_left=$(bulk_left "$BULK_LOCAL" "$1") || {
      note_failure "rsync -c dry run of $BULK_LOCAL to $1; $BULK_LOCAL kept" 1; return 1; }
    if [ "$bq_left" != 0 ]; then
      note_failure "after the copy $bq_left file(s) of $BULK_LOCAL differ on $1; kept" 1
      return 1
    fi
    echo "  copied  $BULK_LOCAL to $1; a checksum dry run lists nothing left"
    run_ok bulk_step 120 "$SD_PACK_ROOT/bin/sd" config set sd.bulk_storage_root "$1" || return 1
    bq_got=$(bulk_step 120 "$SD_PACK_ROOT/bin/sd" config get sd.bulk_storage_root 2>/dev/null) || bq_got=""
    if [ "$bq_got" != "$1" ]; then
      note_failure "sd.bulk_storage_root reads '$bq_got', not $1; $BULK_LOCAL kept" 1
      return 1
    fi
    echo "  set     sd.bulk_storage_root to $1"
  fi
  bulk_remove "$1"
}

# The one path that removes the folder; the caller holds the job locks.
# It checks again, copies what the NAS lacks without replacing a newer
# NAS file, and removes the folder only when a checksum dry run lists
# no file the NAS still lacks.
bulk_remove() { # dst
  bulk_ready "$1" "before the removal" || return 1
  run_ok bulk_step "$BULK_COPY_SECS" rsync -a --ignore-existing "$BULK_LOCAL/" "$1/" || return 1
  br_left=$(bulk_left "$BULK_LOCAL" "$1" --ignore-existing) || {
    note_failure "rsync -c dry run of $BULK_LOCAL to $1; $BULK_LOCAL kept" 1; return 1; }
  if [ "$br_left" != 0 ]; then
    note_failure "before the removal $br_left file(s) of $BULK_LOCAL are not on $1; kept" 1
    return 1
  fi
  run_ok rm -rf "$BULK_LOCAL" || return 1
  echo "  removed $BULK_LOCAL; bulk storage is $1"
}

# ds_ names: every stage shares these globals, and a stage that set `want`
# skipped every stage after it (sd:7041).
do_stages() {
  ds_want="$1"
  if [ -n "$ds_want" ]; then
    case " $STAGES " in
      *" $ds_want "*) ;;
      *) die "unknown stage '$ds_want' (stages: $STAGES)" ;;
    esac
  fi
  FAILED_LOG=$(mktemp)
  for ds_stage in $STAGES; do
    if [ -n "$ds_want" ] && [ "$ds_want" != "$ds_stage" ]; then continue; fi
    "stage_$ds_stage"
    echo
  done
  report_deferred
  report_failures
}

# Anything sudo_run could not run. Printed once, at the end, where it is still
# on screen after a long run — a DEFER line 200 lines up is a line nobody sees.
# Exit stays 0: deferring is the expected outcome on a machine where the user
# cannot sudo, and doctor reports these same items independently, so the drift
# stays visible without an exit code that would surprise a caller. $1 is the
# verb to re-run, `update system` by default.
report_deferred() {
  [ -n "$DEFERRED" ] || return 0
  n=$(printf '%s' "$DEFERRED" | grep -c '^' || :)
  echo "deferred — $n action(s) still need sudo. Run these, then re-run:"
  printf '%s' "$DEFERRED"
  echo "    $(basename "$0") ${1:-update system} --apply"
  echo
}

# Self-update off in every installed cask with `auto_updates true`, where the
# app documents a switch (sd:3062). The weekly upgrade-report runs
# `brew upgrade --cask --greedy`, so brew is the one updater: both machines
# change together, and the macOS privacy (TCC) grants an update drops are
# re-granted in one sitting. An app that is not installed is skipped.
# BREW_SKIPPED_CASKS below is the one exception.
#
# One row per app: cask|app|mechanism|target|key|value.
# - sparkle: target is the defaults domain. Sparkle keeps the user's choice
#   there under its Info.plist key names, SUEnableAutomaticChecks (scheduled
#   checks) and SUAutomaticallyUpdate (silent installs); both go false. Each
#   app ships Sparkle.framework; a build without it is skipped.
#   ChatGPT.app's domain is com.openai.codex, read from its bundle.
# - defaults: a documented boolean in the app's domain. Claude desktop reads
#   disableAutoUpdates from com.anthropic.claudefordesktop.
# - json: one top-level key in the app's settings file, through
#   claude_settings.py. VS Code documents update.mode none and Zed
#   auto_update false. Docker Desktop keeps its "Always download updates"
#   setting as AutoDownloadUpdates in settings-store.json.
# - env: an environment variable, for a CLI; app is the command, target the
#   shell env file every login shell and job sources. antigravity-cli's agy
#   reads AGY_CLI_DISABLE_AUTO_UPDATE (named in its binary, not its docs):
#   its updater replaced the cask's link with a bare binary (fleet sd:5566).
#
# No documented per-user switch, so left on (checked 2026-10-08): 1Password
# (a Settings > Advanced toggle only); Electron apps Antigravity, Beekeeper
# Studio, Discord, Dropbox, Notion, Obsidian, OpenWhispr, Postman and Slack;
# Beyond Compare, iStat Menus, Malwarebytes, Piezo and Sync with their own
# updaters; Firefox, Google Chrome, Google Drive and Zoom, whose switches are
# system-wide managed policy; and the CLIs copilot-cli and gcloud-cli. Updater agents are never removed to stop an app.
#
# The exception (sd:7058, operator ruling 2026-11-01): Google Chrome and Slack
# keep their own updaters on, and brew no longer upgrades them. Both sit
# root-owned in /Applications, which the operator keeps, so brew's upgrade
# needs sudo for them. BREW_SKIPPED_CASKS is the one list: the --greedy sweep,
# the askpass sweep and the outdated report all drop these names.
BREW_SKIPPED_CASKS="google-chrome slack"
drop_brew_skipped() { # stdin: one cask per line, as `brew outdated --quiet` prints
  awk -v skip="$BREW_SKIPPED_CASKS" '
    BEGIN { n = split(skip, s, " "); for (i = 1; i <= n; i++) drop[s[i]] = 1 }
    { name = $1; sub(/.*\//, "", name); if (!(name in drop)) print }'
}

self_update_rows() {
  printf '%s\n' \
    "appcleaner|AppCleaner.app|sparkle|net.freemacsoft.AppCleaner" \
    "betterdisplay|BetterDisplay.app|sparkle|pro.betterdisplay.BetterDisplay" \
    "bettertouchtool|BetterTouchTool.app|sparkle|com.hegenberg.BetterTouchTool" \
    "chatgpt|ChatGPT.app|sparkle|com.openai.codex" \
    "chatgpt-classic|ChatGPT Classic.app|sparkle|com.openai.chat" \
    "cleanshot|CleanShot X.app|sparkle|pl.maketheweb.cleanshotx" \
    "daisydisk|DaisyDisk.app|sparkle|com.daisydiskapp.DaisyDiskStandAlone" \
    "handbrake-app|HandBrake.app|sparkle|fr.handbrake.HandBrake" \
    "iterm2|iTerm.app|sparkle|com.googlecode.iterm2" \
    "languagetool-desktop|LanguageTool for Desktop.app|sparkle|org.languagetool.desktop" \
    "maccy|Maccy.app|sparkle|org.p0deje.Maccy" \
    "macwhisper|MacWhisper.app|sparkle|com.goodsnooze.MacWhisper" \
    "medis|Medis.app|sparkle|li.zihua.medis2" \
    "nordvpn|NordVPN.app|sparkle|com.nordvpn.macos" \
    "vlc|VLC.app|sparkle|org.videolan.vlc" \
    "claude|Claude.app|defaults|com.anthropic.claudefordesktop|disableAutoUpdates|true" \
    "visual-studio-code|Visual Studio Code.app|json|$HOME/Library/Application Support/Code/User/settings.json|update.mode|\"none\"" \
    "zed|Zed.app|json|$HOME/.config/zed/settings.json|auto_update|false" \
    "docker-desktop|Docker.app|json|$HOME/Library/Group Containers/group.com.docker/settings-store.json|AutoDownloadUpdates|false" \
    "antigravity-cli|agy|env|$HOME/.config/shell/env.sh|AGY_CLI_DISABLE_AUTO_UPDATE|1"
}

# Can this process read an app's data? macOS refuses another app's container
# to a process without Full Disk Access, and launchd's /bin/bash has none
# (sd:3145): Maccy's prefs read as unset and Docker's settings file as
# unparseable, so the nightly drift job failed on rows no run could clear.
# A path that does not exist is not blocked; the caller handles absence.
app_data_blocked() { # path
  if [ -d "$1" ]; then
    ! ls "$1" >/dev/null 2>&1
  elif [ -e "$1" ]; then
    ! head -c 1 "$1" >/dev/null 2>&1
  else
    return 1
  fi
}

app_data_defer() { # what
  echo "  DEFER   $1 not checked: macOS blocks this process from the app's data; run from a terminal with Full Disk Access"
}

# One boolean in a defaults domain: ok, or the write that converges it.
self_update_default() { # domain key true|false
  cur=$(defaults read "$1" "$2" 2>/dev/null || echo "(unset)")
  if norm_eq bool "$cur" "$3"; then
    echo "  ok      $1 $2 = $cur"
  else
    defaults_write "$1" "$2" bool "$3"
  fi
}

# A sandboxed app keeps its domain in its container, and macOS refuses a
# write there from a terminal without Full Disk Access (Maccy, sd:3103).
# Under set -e that one refusal ended the run, so the key is reported and the
# stage goes on.
defaults_write() { # domain key type value
  try_run defaults write "$1" "$2" "-$3" "$4" \
    || echo "  DIFFERS $1 $2 not written; set it by hand to $4, or grant the terminal Full Disk Access and re-run"
}

# The screen saver never starts (sd:3261). idleTime is a per-host key, so it
# lives in the currentHost domain; every profile gets it, no manifest line.
# The drift grep in status_stage counts the `defaults -currentHost write` line.
stage_screensaver_off() {
  cur=$(defaults -currentHost read com.apple.screensaver idleTime 2>/dev/null || echo "(unset)")
  if [ "$cur" = "0" ]; then
    echo "  ok      com.apple.screensaver idleTime = 0 (currentHost)"
  else
    try_run defaults -currentHost write com.apple.screensaver idleTime -int 0 \
      || echo "  DIFFERS com.apple.screensaver idleTime not written; set it by hand to 0 (defaults -currentHost write com.apple.screensaver idleTime -int 0)"
  fi
}

# App Store updates install at maintenance-nightly's time, not the App
# Store's own (sd:6958). macOS's own install settings stay as they are, by
# the operator's ruling. Root-owned: --apply writes it through the repair
# drop-in's sudo -n, else sudo_run asks once or defers with the command.
APPSTORE_PREFS=/Library/Preferences/com.apple.commerce
appstore_autoupdate_off() {
  norm_eq bool "$(defaults read "$APPSTORE_PREFS" AutoUpdate 2>/dev/null || :)" false
}

stage_appstore_autoupdate_off() {
  if appstore_autoupdate_off; then
    echo "  ok      $APPSTORE_PREFS AutoUpdate = 0"
    return 0
  fi
  echo "  DIFFERS App Store auto-update on: $APPSTORE_PREFS AutoUpdate is not 0"
  if [ "$APPLY" -eq 1 ] &&
     sudo -n defaults write "$APPSTORE_PREFS" AutoUpdate -bool false </dev/null 2>/dev/null; then
    return 0
  fi
  sudo_run "sudo defaults write $APPSTORE_PREFS AutoUpdate -bool false" \
    defaults write "$APPSTORE_PREFS" AutoUpdate -bool false
}

# One key in a JSON settings file: ok, or MISSING/DIFFERS and the merge.
self_update_json() { # file key json-value
  if app_data_blocked "$1"; then
    app_data_defer "$1 $2"
    return 0
  fi
  if ! gap=$(python3 "$DIR/claude_settings.py" pref-missing "$1" "$2" "$3" 2>/dev/null </dev/null); then
    echo "  DIFFERS $1 does not parse; $2 not checked"
    return 0
  fi
  case "$gap" in
    '') echo "  ok      $1 $2 = $3"; return 0 ;;
    unset) echo "  MISSING $1 $2 = $3" ;;
    *) echo "  DIFFERS $1 $2 $gap, want $3" ;;
  esac
  run_ok backup_file "$1" || return 0
  run_ok mkdir -p "$(dirname "$1")" || return 0
  try_run python3 "$DIR/claude_settings.py" pref-merge "$1" "$2" "$3" \
    || echo "  DIFFERS $1 $2 not changed; set it to $3 by hand"
}

# One `export KEY=VALUE` line in a shell env file: ok, or MISSING/DIFFERS and
# the append. A later line wins in sh, so a differing value is overridden, not
# edited; the file is created owner-only, as the shell env check wants it.
self_update_env() { # file key value
  want="export $2=$3"
  if [ -f "$1" ] && grep -qxF "$want" "$1"; then
    echo "  ok      $1 $2 = $3"
    return 0
  fi
  if [ -f "$1" ] && grep -q "^export $2=" "$1"; then
    echo "  DIFFERS $1 $2, want $3"
  else
    echo "  MISSING $1 $2 = $3"
  fi
  run_ok mkdir -p "$(dirname "$1")" || return 0
  # A file without a final newline would glue the export onto its last line.
  try_run sh -c 'umask 077; nl=; [ -s "$2" ] && [ -n "$(tail -c 1 "$2")" ] && nl="\n"
    printf "$nl%s\n" "$1" >> "$2"' sh "$want" "$1" \
    || echo "  DIFFERS $1 $2 not written; add '$want' by hand"
}

stage_self_update() {
  echo "  self-update off (casks that update themselves; the weekly upgrade moves them)"
  while IFS='|' read -r cask app how target key val; do
    case "$how" in
      env) command -v "$app" >/dev/null 2>&1 ;;
      *) [ -n "$app" ] && [ -d "$APPLICATIONS_DIR/$app" ] ;;
    esac || continue
    case "$how" in
      sparkle)
        # An App Store build ships no Sparkle and no updater of its own (the
        # work machine's Maccy, sd:3103): no key to turn off, so no drift.
        if [ ! -d "$APPLICATIONS_DIR/$app/Contents/Frameworks/Sparkle.framework" ]; then
          echo "  --      $app has no Sparkle.framework; no self-update to turn off"
          continue
        fi
        if app_data_blocked "$HOME/Library/Containers/$target/Data/Library/Preferences"; then
          app_data_defer "$target self-update"
          continue
        fi
        self_update_default "$target" SUEnableAutomaticChecks false
        self_update_default "$target" SUAutomaticallyUpdate false ;;
      defaults) self_update_default "$target" "$key" "$val" ;;
      json) self_update_json "$target" "$key" "$val" ;;
      env) self_update_env "$target" "$key" "$val" ;;
      *) echo "  DIFFERS $cask: unknown self-update mechanism '$how'" ;;
    esac
  done <<EOF_SELF_UPDATE
$(self_update_rows)
EOF_SELF_UPDATE
}

# .macos lines are "<domain> <key> <type> <value...>". Only keys named in a
# manifest are ever touched or captured: whole-domain exports rot across macOS
# releases and hit TCC-blocked domains (Safari, AddressBook) silently.
stage_macos() {
  echo "== macos"
  command -v defaults >/dev/null 2>&1 || { echo "  defaults MISSING (not macOS?)"; return 0; }
  stage_self_update
  stage_screensaver_off
  stage_appstore_autoupdate_off
  entries=$(manifest macos)
  if [ -z "$entries" ]; then
    echo "  no macOS settings in this profile"
    return 0
  fi

  changed=0
  # Not a pipeline: `changed` must survive the loop, and a pipeline subshell
  # would discard it.
  while read -r dom key typ val; do
    [ -z "$dom" ] && continue
    cur=$(defaults read "$dom" "$key" 2>/dev/null || echo "(unset)")
    if norm_eq "$typ" "$cur" "$val"; then
      echo "  ok      $dom $key = $cur"
    else
      defaults_write "$dom" "$key" "$typ" "$val"
      changed=1
    fi
  done <<EOF_MACOS
$entries
EOF_MACOS

  if [ "$changed" -eq 1 ] && [ "$APPLY" -eq 1 ]; then
    echo "  NOTE    restart affected apps to pick the changes up:"
    echo "          killall Dock; killall Finder; killall SystemUIServer"
  fi
}

# defaults read prints bools as 1/0; manifests may say true/false. Normalize
# before comparing so `autohide bool true` matches a read of `1`.
norm_eq() {
  typ="$1"; a="$2"; b="$3"
  if [ "$typ" = "bool" ]; then
    case "$a" in true|TRUE|yes|YES) a=1 ;; false|FALSE|no|NO) a=0 ;; esac
    case "$b" in true|TRUE|yes|YES) b=1 ;; false|FALSE|no|NO) b=0 ;; esac
  fi
  [ "$a" = "$b" ]
}

cmd_setup() {
  valid_profile "$1"
  PROFILE="$1"
  echo "profile : $PROFILE (new machine)"
  echo "repo    : $ROOT"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  if [ "$APPLY" -eq 1 ]; then
    mkdir -p "$STATE_DIR"
    echo "$PROFILE" > "$STATE_FILE"
  fi
  do_stages "$2"
}

# Homebrew runs `sudo --reset-timestamp` at the start of every brew command
# (brew.sh), unless HOMEBREW_NO_SUDO is set. A read-only run's own `brew list`
# therefore erased the ticket the operator cached with `sudo -v`, and the
# Spotlight read, which runs later, deferred on "no sudo ticket". A run that
# changes nothing needs no brew sudo, so it keeps the ticket.
keep_sudo_ticket() {
  HOMEBREW_NO_SUDO=1
  export HOMEBREW_NO_SUDO
}

cmd_update() {
  load_profile
  [ "$APPLY" -eq 1 ] || keep_sudo_ticket
  echo "profile : $PROFILE (recorded in $STATE_FILE)"
  echo "repo    : $ROOT"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  prune_backups
  do_stages "$1"
}

# capture is the only verb that writes tracked files from machine state, so a
# stale checkout costs more here than anywhere else: the manifests it rewrites
# wholesale are exactly the ones another machine may have just changed. #141 and
# #142 were that accident twice — a session captured from a checkout older than
# the profiles it overwrote, and the hand-written notes in them went with it.
#
# The checkout is the one that holds the profile directory, when that is a git
# work tree; a profile directory under no version control has nothing to be
# behind. Fetches first, because the local upstream ref is as stale as the
# checkout that holds it. ConnectTimeout ends a fetch on a machine that cannot
# reach the remote early, and bound_step ends one that connects and stalls; when it fails, this says so and compares against the ref on
# disk rather than pretending the checkout is current.
profile_repo() {
  command -v git >/dev/null 2>&1 || return 0
  git -C "$PROFILE_DIR" rev-parse --show-toplevel 2>/dev/null || :
}

check_repo_current() {
  repo=$(profile_repo)
  [ -n "$repo" ] || return 0
  up=$(git -C "$repo" rev-parse --abbrev-ref '@{u}' 2>/dev/null || echo origin/main)
  if ! bound_step 120 env GIT_SSH_COMMAND="ssh -o ConnectTimeout=5" \
       git -C "$repo" fetch --quiet "${up%%/*}" 2>/dev/null; then
    echo "  --      could not reach ${up%%/*}; comparing against the ref on disk"
  fi
  git -C "$repo" rev-parse --verify --quiet "$up" >/dev/null 2>&1 || return 0
  behind=$(git -C "$repo" rev-list --count "HEAD..$up" 2>/dev/null || echo 0)
  [ "$behind" -gt 0 ] || return 0
  echo "  STALE   checkout is $behind commit(s) behind $up"
  git -C "$repo" log --oneline -10 "HEAD..$up" | sed 's/^/          /'
  if [ "$APPLY" -eq 1 ] && [ "$STALE_OK" -eq 0 ]; then
    echo
    echo "  refusing to write: capture rewrites the profile manifests, and those"
    echo "  commits may be what changed them."
    echo "  pull first:  git -C $repo pull --ff-only"
    echo "  or write anyway: machine-setup.sh capture --apply --stale-ok"
    exit 1
  fi
  echo "  (dry run — capture --apply would refuse until the checkout is current)"
}

# Capture regenerates a manifest from scratch, so hand-written prose in one is
# destroyed on the next run: #98 recorded in work.cron why four common cron jobs
# are absent from the work machine, and a later capture erased it. These two
# carry the leading comment block across. What survives is every comment line
# above the first entry, minus the generated header, which is reprinted. Notes
# further down, between entries, are not carried — once the entry list is
# regenerated there is nothing left to anchor them to. Durable notes that no
# machine can invalidate still belong in common.<kind>, which capture never
# writes.
carry_comments() { # existing-manifest, header-file
  [ -f "$1" ] || return 0
  awk '/^[[:space:]]*#/ || /^[[:space:]]*$/ { print; next } { exit }' "$1" \
    | grep -Fxv -f "$2" \
    | awk '/^[[:space:]]*$/ { blank = blank + 1; next }
           { while (blank-- > 0) print ""; blank = 0; print }'
}

# Reads the old manifest before truncating it, hence the temp file and the mv:
# a redirect onto the target would empty it before carry_comments could look.
# The entries a manifest declares: comments, blank lines and surrounding space
# removed, sorted. Same shape as common_manifest, but reads an arbitrary path
# rather than a kind under PROFILE_DIR.
manifest_entries() {
  [ -f "$1" ] || return 0
  sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$1" \
    | grep -v '^$' | sort
}

write_manifest() { # target, body-file, header-line...
  wm_target="$1"; wm_body="$2"; shift 2

  # A `!name` line is the operator's, not the machine's: capture keeps each
  # one first, and writes no entry it names back as wanted (sd:4853). A
  # formula still installed under a `!` line stays drift that status names;
  # the profile's own `<tap>/name` stays an entry.
  wm_neg=$(manifest_entries "$wm_target" | grep '^!' || :)
  if [ -n "$wm_neg" ]; then
    { printf '%s\n' "$wm_neg"
      drop_negated "$(printf '%s\n' "$wm_neg" | sed 's/^![[:space:]]*//')" exact < "$wm_body"
    } > "$wm_body.neg" || die "capture: cannot keep the ! lines of $wm_target; not written"
    wm_body="$wm_body.neg"
  fi

  # Additive mode refuses to write a manifest that lost an entry.
  #
  # Capture is a mirror: the roster is rebuilt from what is installed right
  # now, and write_manifest replaces the file wholesale. In the adding
  # direction that is a faithful log of a deliberate act -- you installed a
  # job, the roster records it. In the removing direction it is a silent
  # deletion from the declared configuration, and the causes are rarely
  # deliberate: a job uninstalled to debug something and not reinstalled, a
  # plist that failed to load after an OS upgrade, an agent unloaded by hand.
  # Rebuild the machine afterwards and the entry is simply not there. Absence
  # is the hardest thing to notice, and with an unattended commit there is no
  # diff anyone reads.
  #
  # So the two directions get different handling: additions write themselves,
  # removals stop and wait for a person. That is what makes an unattended
  # capture safe to commit -- not that it is careful, but that the direction
  # which can destroy something is the direction it will not go.
  if [ "$ADDITIVE" -eq 1 ] && [ -f "$wm_target" ]; then
    # Both sides through the same normaliser, not one raw and one cleaned.
    # `mas list` right-aligns its IDs, so a 9-digit row arrives with a leading
    # space that capture's `s/  */ /g` collapses to one rather than removing.
    # Comparing a stripped manifest against an unstripped body reported 12 of
    # 18 App Store entries as removals on a machine that had lost none, which
    # would have held a manifest that was perfectly fine, every night.
    wm_old="$wm_target.old.$$"; wm_new_e="$wm_target.new.e.$$"
    wm_gone="$wm_target.gone.$$"
    manifest_entries "$wm_target" > "$wm_old"
    manifest_entries "$wm_body" > "$wm_new_e"
    comm -23 "$wm_old" "$wm_new_e" > "$wm_gone"
    if [ -s "$wm_gone" ]; then
      echo "    HELD    $(basename "$wm_target") — $(grep -c . "$wm_gone") entry(s) would be removed:"
      sed 's/^/              - /' "$wm_gone"
      echo "              not written. Re-run without --additive to accept, or"
      echo "              reinstall what went missing."
      ADDITIVE_HELD=$((ADDITIVE_HELD + 1))
      rm -f "$wm_old" "$wm_new_e" "$wm_gone"
      return 0
    fi
    rm -f "$wm_old" "$wm_new_e" "$wm_gone"
  fi

  # A roster that had entries is never written empty (sd:3106): capture read
  # "manifest: 0 label(s)" on a machine whose agents were all installed, and
  # the next update would have removed every one. An empty roster is a hand edit.
  # The kept `!` lines are no entry here: a body of those alone is empty.
  if [ -z "$(manifest_entries "$wm_body" | grep -v '^!' || :)" ] \
      && [ -n "$(manifest_entries "$wm_target" | grep -v '^!' || :)" ]; then
    echo "    REFUSED $(basename "$wm_target") — capture found no entries where it lists $(manifest_entries "$wm_target" | grep -vc '^!'); not written"
    ADDITIVE_HELD=$((ADDITIVE_HELD + 1))
    return 0
  fi
  wm_hdr="$wm_target.hdr.$$"; wm_new="$wm_target.new.$$"
  for wm_line in "$@"; do printf '%s\n' "$wm_line"; done > "$wm_hdr"
  {
    cat "$wm_hdr"
    carry_comments "$wm_target" "$wm_hdr"
    # no trailing blank on a manifest that has no entries at all
    if [ -s "$wm_body" ]; then echo; cat "$wm_body"; fi
  } > "$wm_new"
  rm -f "$wm_hdr"
  # Unchanged is not rewritten, so a nightly capture keeps no copy of it.
  if [ -f "$wm_target" ] && cmp -s "$wm_new" "$wm_target"; then
    rm -f "$wm_new"
    return 0
  fi
  capture_backup "$wm_target"
  # profile-autocapture.sh commits or undoes only what capture wrote, and
  # only while the file still holds these bytes (sd:13554). A hash git
  # cannot give is recorded as unknown, which matches no file.
  if [ -n "${MACHINE_SETUP_CAPTURE_LOG:-}" ]; then
    wm_hash=$(git hash-object --no-filters -- "$wm_new" 2>/dev/null) || wm_hash=unknown
    printf '%s\t%s\n' "$wm_hash" "$wm_target" >> "$MACHINE_SETUP_CAPTURE_LOG"
  fi
  mv "$wm_new" "$wm_target"
}

# Writes the machine's current state back into the profile manifests. This is
# the reverse direction: the machine is the source of truth, the repo catches up.
cmd_capture() {
  load_profile
  echo "profile : $PROFILE"
  echo "writing : $PROFILE_DIR/$PROFILE.*"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will be written; re-run with --apply"
  echo
  check_repo_current

  tmp=$(mktemp -d)
  trap_tmp

  # A profile file holds only what common does not already provide, so capture
  # subtracts the common manifest instead of dumping the whole machine.
  # Not piped: a pipeline's status is sort's, and a list brew could not give
  # would read as nothing installed (sd:3536). No brew lists nothing.
  # --installed-on-request: a build-only dependency is a leaf too, and no
  # profile should name it (sd:5049).
  : > "$tmp/raw.tap"; : > "$tmp/raw.brew"; : > "$tmp/raw.cask"
  if command -v brew >/dev/null 2>&1 \
      && { ! bound_step 300 brew tap > "$tmp/raw.tap" 2>/dev/null \
        || ! bound_step 300 brew leaves --installed-on-request > "$tmp/raw.brew" 2>/dev/null \
        || ! bound_step 300 brew list --cask > "$tmp/raw.cask" 2>/dev/null; }; then
    echo "capture: brew could not list what is installed; nothing captured" >&2
    exit 1
  fi
  sort "$tmp/raw.tap" > "$tmp/have.tap"
  sort -u "$tmp/raw.brew" > "$tmp/have.brew"
  common_manifest tap  > "$tmp/common.tap"
  common_manifest brew | sed 's|.*/||' | sort -u > "$tmp/common.brew"
  comm -23 "$tmp/have.tap"  "$tmp/common.tap"  > "$tmp/out.tap"
  # Compare bare names, but write the spelling brew printed: `leaves`
  # tap-qualifies a third-party formula, and a bare name in the profile could
  # install a core formula of the same name instead. FILENAME, not NR == FNR:
  # an empty common manifest would make every machine line look like common.
  awk 'FILENAME == ARGV[1] { common[$0] = 1; next }
       { n = $0; sub(/.*\//, "", n); if (!(n in common)) print }' \
    "$tmp/common.brew" "$tmp/have.brew" > "$tmp/out.brew"
  sort "$tmp/raw.cask" > "$tmp/have.cask"
  common_manifest cask > "$tmp/common.cask"
  comm -23 "$tmp/have.cask" "$tmp/common.cask" > "$tmp/out.cask"
  # Only agents local-cron-jobs installed: another installer's agent under the
  # same prefix has no job file, so a profile naming it could never install it.
  for p in "$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron."*.plist; do
    [ -e "$p" ] || continue
    n=$(basename "$p" .plist)
    n=${n#"$LABEL_PREFIX.cron."}
    cron_plist_ours "$p" "$n" 2>/dev/null || continue
    printf '%s\n' "$n"
  done | sort > "$tmp/have.cron"
  # This host's own jobs stay out of the profile too: the cron stage installs
  # them from their folder, and another machine sharing the profile has no
  # such job file to install.
  if ! host_cron_jobs > "$tmp/host.cron"; then
    echo "capture: cannot list the host cron jobs in cron-jobs/jobs/<host>/; nothing captured" >&2
    exit 1
  fi
  # Not piped: a pipeline's status is sort's, which would read a failure as none.
  if ! defined_cron_jobs > "$tmp/defined.raw"; then
    echo "capture: cannot list the cron-jobs job files; nothing captured" >&2
    exit 1
  fi
  sort "$tmp/defined.raw" > "$tmp/defined.cron"
  comm -23 "$tmp/have.cron" "$tmp/defined.cron" | while read -r n; do
    echo "  SKIPPED $n — installed, but no job file defines it; not adopted (cron-jobs.sh uninstall $n removes it)"
  done
  comm -12 "$tmp/have.cron" "$tmp/defined.cron" > "$tmp/have.cron.defined"
  mv "$tmp/have.cron.defined" "$tmp/have.cron"
  # The repository's own common.cron too (sd:8607): the cron stage installs
  # what it names on every machine, so writing those names into this
  # machine's <profile>.cron would duplicate a fleet line in a per-machine
  # file, and capture rewrites that file wholesale.
  # The role jobs too, which the stage adds itself: a captured line would
  # outlive a later `!` line (sd:10427). Not one the profile names itself:
  # a standby's own build-dispatch line must outlive the role (review).
  hub_ask
  { common_manifest cron; repo_cron_jobs; cat "$tmp/host.cron"
    role_cron_jobs | drop_negated "$(profile_entries "$PROFILE" cron)" exact
  } | sort -u > "$tmp/common.cron"
  comm -23 "$tmp/have.cron" "$tmp/common.cron" > "$tmp/out.cron"

  if command -v mas >/dev/null 2>&1; then
    # Drop the trailing "(version)" column: it changes on every app update and
    # would make capture produce noise diffs.
    # Plain `sort`, not `sort -n`, because the next line subtracts
    # `common_manifest`, which sorts lexicographically -- and `comm` gives
    # silently wrong answers when its two inputs disagree on ordering. The two
    # orders diverge exactly when IDs differ in length: lexicographically
    # "1289583905" precedes "302584613", numerically it follows. Every other
    # kind here already sorts this way; mas was the only exception.
    # Id 0 is a beta or TestFlight build: `mas install 0` installs nothing, so
    # it has no place in a profile. A profile entry with the same name stays,
    # though: update counts it as installed, and a rebuild needs its store id.
    if ! bound_step 300 mas list > "$tmp/raw.mas" 2>/dev/null; then
      echo "capture: mas list did not answer; nothing captured" >&2
      exit 1
    fi
    sed -e 's/ *([^)]*)$//' -e 's/  */ /g' -e 's/^ *//' "$tmp/raw.mas" > "$tmp/all.mas"
    { grep -v '^0 ' "$tmp/all.mas" || :; } > "$tmp/have.pre"
    if [ -f "$PROFILE_DIR/$PROFILE.mas" ]; then
      sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/  */ /g' \
        "$PROFILE_DIR/$PROFILE.mas" \
        | awk 'NR == FNR { if (sub(/^0 /, "")) beta[$0] = 1; next }
               NF { n = $0; sub(/^[0-9]+ /, "", n); if (n in beta) print }' \
          "$tmp/all.mas" - >> "$tmp/have.pre"
    fi
    sort -u "$tmp/have.pre" > "$tmp/have.mas"
    common_manifest mas > "$tmp/common.mas"
    comm -23 "$tmp/have.mas" "$tmp/common.mas" > "$tmp/out.mas"
  else
    : > "$tmp/out.mas"
  fi

  for kind in tap brew cask cron mas; do
    n=$(wc -l < "$tmp/out.$kind" | tr -d ' ')
    echo "  $kind: $n entries"
    if [ "$APPLY" -eq 1 ]; then
      write_manifest "$PROFILE_DIR/$PROFILE.$kind" "$tmp/out.$kind" \
        "# $PROFILE machine $kind. Captured by machine-setup.sh capture."
    fi
  done

  # Standalone app names, for cross-machine tracking. No per-app cask
  # search: that ran one brew search per app, nightly under --additive
  # (sd:3548). A subshell, as the scan sets its own $tmp.
  app_ok=1
  ( standalone_scan "$tmp/scan.app" ) 2>/dev/null || app_ok=0
  if [ "$app_ok" -eq 1 ]; then
    sort "$tmp/scan.app" > "$tmp/out.app"
    n=$(wc -l < "$tmp/out.app" | tr -d ' ')
    echo "  app: $n entries"
  else
    echo "  app: UNKNOWN — the standalone app scan failed; $PROFILE.app not written"
  fi
  if [ "$APPLY" -eq 1 ] && [ "$app_ok" -eq 1 ]; then
    write_manifest "$PROFILE_DIR/$PROFILE.app" "$tmp/out.app" \
      "# $PROFILE machine standalone apps (no App Store receipt, not brew-managed)." \
      "# Informational: nothing installs these."
  fi

  echo
  capture_agents "$tmp"

  # Additive mode captures rosters only. The remaining stages copy file
  # *content* -- dotfiles, macOS defaults, iTerm2 preferences, agent plists --
  # where "additive" has no meaning: a changed line is neither an addition nor
  # a removal, and there is no safe direction to automate. Those stay a
  # deliberate `capture --apply`, read by a person.
  if [ "$ADDITIVE" -eq 0 ]; then
    echo
    capture_macos
    echo
    capture_spotlight "$tmp"
    echo
    capture_iterm2 "$tmp"
    echo
    capture_dotfiles "$tmp"
  fi
  echo
  echo "  services are not auto-captured: which local-* services a machine should"
  echo "  run is a decision, not an observation. Edit $PROFILE.service by hand."
  [ "$APPLY" -eq 1 ] && echo && review_hint
  if [ "$ADDITIVE_HELD" -gt 0 ]; then
    echo
    echo "held    : $ADDITIVE_HELD manifest(s) not written — entries would have been"
    echo "          removed. A removal is a person's call, so this exits non-zero:"
    echo "          it is rare, which is what makes it worth a notification."
    return 3
  fi
  return 0
}

# Where to read what capture just wrote.
review_hint() {
  rh_repo=$(profile_repo)
  if [ -n "$rh_repo" ]; then
    echo "  review with: git -C $rh_repo diff"
  else
    echo "  review what changed under $CONFIG_DIR (not under version control)"
  fi
}

# Common's entries this profile keeps: capture subtracts these, so an entry a
# `!` line drops is the machine's to record again (sd:4853).
common_manifest() {
  cm_neg=$(profile_drops "$PROFILE" "$1")
  profile_entries common "$1" | sort | drop_negated "$cm_neg"
}

# Lines in file $1 with a URL that carries a password, as in
# https://user:pass@host: basic auth in a command or a git remote. A user
# alone (ssh://git@host) is no secret, and a password that starts with `$`
# is an indirection, as the dotfile scans below read one (sd:11269).
url_password_lines() {
  grep -cIE '[A-Za-z][A-Za-z0-9+.-]*://[^/@[:space:]:"'"'"'<>]+:[^/@[:space:]$"'"'"'<>][^/@[:space:]"'"'"'<>]*@' "$1" 2>/dev/null || true
}

# A dotfile is only copied in after it passes a credential scan, so a key
# pasted into .zshrc cannot reach the repo by way of capture. Only the
# DOTFILES allowlist is captured: a command under .local/bin/ installs from
# the config folder one way and is edited there, so a credential written
# into the live copy never reaches the checkout (sd:11269).
capture_dotfiles() {
  tmp="$1"
  echo "  dotfiles:"
  for f in $DOTFILES; do
    src="$HOME/$f"
    if [ ! -f "$src" ]; then
      echo "    --      $f absent on this machine"
      continue
    fi
    # A value of ${OTHER_VAR} is an indirection, not a credential — the tool
    # config files deliberately reference ~/.bash_profile instead of holding a
    # second copy, and refusing them would mean they could never be captured.
    hits=$(grep -cIE '(API_KEY|_TOKEN|SECRET|PASSWORD|AKIA|ghp_|github_pat_|sk-[A-Za-z0-9]{16,})[A-Za-z_]*[[:space:]]*=[[:space:]]*["'"'"']?[^$"'"'"'[:space:]]' "$src" 2>/dev/null || true)
    hits=${hits:-0}
    # Keyword scan misses a bare high-entropy value under an innocuous key
    # (that is how a 32-hex token once reached the repo via .gitconfig), so
    # also refuse long hex/base64-shaped assignment values.
    ent=$(grep -cIE '=[[:space:]]*["'"'"']?([0-9a-fA-F]{32,}|[A-Za-z0-9+/]{40,}={0,2})["'"'"']?[[:space:]]*$' "$src" 2>/dev/null || true)
    ent=${ent:-0}
    # Both patterns above are shell-assignment shaped. A JSON or YAML dotfile
    # writes "github_personal_access_token": "ghp_..." with a colon, which
    # slipped past both — so also match colon-shaped secret keys and any
    # recognizable provider token prefix anywhere on the line.
    js=$(grep -cIE '"?[A-Za-z_]*(api_?key|token|secret|password|credential)[A-Za-z_]*"?[[:space:]]*:' "$src" 2>/dev/null || true)
    js=${js:-0}
    pfx=$(grep -cIE '(gh[pousr]_|github_pat_|xox[baprs]-|sk-[A-Za-z0-9]|AKIA|AIza|glpat-)[A-Za-z0-9_-]{16,}' "$src" 2>/dev/null || true)
    pfx=${pfx:-0}
    url=$(url_password_lines "$src")
    hits=$((hits + ent + js + pfx + ${url:-0}))
    if [ "$hits" -gt 0 ]; then
      echo "    REFUSED $f — $hits credential-shaped assignment(s); not captured"
      continue
    fi
    # Captured without the lines a login writes; see dotfile_session_re.
    src=$(dotfile_view "$f" "$src" "$tmp/dotfile-view")
    prof="$DOTFILE_DIR/$PROFILE/$f"
    common="$DOTFILE_DIR/common/$f"
    if [ -f "$common" ] && cmp -s "$src" "$common"; then
      # common/ already carries this exact file. Writing a profile copy too
      # would be a duplicate that goes stale the next time common changes.
      if [ -f "$prof" ]; then
        if [ "$APPLY" -eq 1 ]; then
          capture_backup "$prof"
          rm -f "$prof"
        fi
        echo "    drop    $f — now identical to common/, profile copy removed"
      else
        echo "    ok      $f unchanged (common)"
      fi
    elif [ -f "$prof" ] && cmp -s "$src" "$prof"; then
      echo "    ok      $f unchanged"
    else
      if [ "$APPLY" -eq 1 ]; then
        mkdir -p "$(dirname "$prof")"
        capture_backup "$prof"
        cp "$src" "$prof"
      fi
      echo "    capture $f"
    fi
  done
  for f in $(dotfile_list); do
    case "$f" in
      .local/bin/*) echo "    skip    $f (a command: edit its copy in the config folder)" ;;
    esac
  done
  for f in $DOTFILES_DENY; do
    echo "    skip    $f (holds live credentials — never tracked)"
  done
}

# The LaunchAgent plists this repo owns, in one place because capture_agents
# and candidates_agent must agree on the answer: <prefix>.*, plus the label
# globs MACHINE_SETUP_AGENT_GLOBS names (space-separated, e.g. `org.example.*`)
# for agents some other installer writes under its own prefix. A label that
# once carried the account name needed a glob wider than one prefix, and the
# narrower one reported 0 on a machine with two such agents running.
# A label the profile's .agent already names is owned too, while its plist
# is installed: a capture run without the glob wrote the work roster empty
# (sd:3106).
# <prefix>.cron.* is excluded throughout: local-cron-jobs owns those and they
# are reported under `cron`.
owned_agent_plists() {
  # shellcheck disable=SC2086 # the globs expand here, on purpose
  for oap in "$HOME/Library/LaunchAgents/$LABEL_PREFIX".*.plist \
             $(for oag in ${MACHINE_SETUP_AGENT_GLOBS:-}; do printf '%s ' "$HOME/Library/LaunchAgents/$oag.plist"; done) \
             $(manifest agent | while read -r oal; do printf '%s ' "$HOME/Library/LaunchAgents/$oal.plist"; done); do
    [ -e "$oap" ] || continue
    case "$(basename "$oap" .plist)" in "$LABEL_PREFIX.cron."*) continue ;; esac
    cron_jobs_plist "$oap" 2>/dev/null && continue
    echo "$oap"
  done | sort -u
}

# Does this plist run a local-cron-jobs job, whatever its label? A glob wider
# than the prefix can reach one, and it belongs under `cron`, not the agent
# roster (sd:3106). The ProgramArguments shape is cron_plist_ours' mark.
cron_jobs_plist() { # plist path
  python3 - "$1" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as f:
        args = plistlib.load(f).get("ProgramArguments")
except Exception:
    sys.exit(1)
# Since sd:6466 the job starts under job-launch, as cron_plist_ours reads it.
if (isinstance(args, list) and len(args) == 5 and isinstance(args[0], str)
        and args[0].endswith("/job-launch")):
    args = args[1:]
sys.exit(0 if isinstance(args, list) and len(args) == 4 and args[0] == "/bin/bash"
         and isinstance(args[1], str) and args[1].endswith("/local-cron-jobs/cron-jobs.sh")
         and args[2] == "exec" else 1)
PY
}

# Personal daemons captured into launchagents/. Same credential scan idea as
# dotfiles: a plist can carry secrets in EnvironmentVariables, so a
# credential-shaped value refuses the capture and keeps the label out of the
# manifest.
capture_agents() {
  tmp="$1"
  echo "  agents:"
  : > "$tmp/have.agent"
  # `launchctl disable` turns an agent off and leaves its plist installed; the
  # roster must not turn it back on (sd:3183). A failed read says nothing about
  # any label, so those agents are captured as before, with a line saying so.
  if ! disabled=$(launchctl print-disabled "gui/$(id -u)" 2>/dev/null); then
    disabled=
    echo "    UNKNOWN launchctl could not list the disabled agents; disabled ones are captured as installed"
  fi
  for pl in $(owned_agent_plists); do
    label=$(basename "$pl" .plist)
    if printf '%s\n' "$disabled" | grep -qF -e "\"$label\" => disabled" -e "\"$label\" => true"; then
      echo "    SKIPPED $label — launchctl reports it disabled; not captured"
      continue
    fi
    hits=$(grep -cIE '(API_KEY|_TOKEN|SECRET|PASSWORD|AKIA|ghp_|github_pat_|sk-[A-Za-z0-9]{16,})' "$pl" 2>/dev/null || true)
    ent=$(grep -cIE '>([0-9a-fA-F]{32,}|[A-Za-z0-9+/]{40,}={0,2})<' "$pl" 2>/dev/null || true)
    url=$(url_password_lines "$pl")
    hits=$(( ${hits:-0} + ${ent:-0} + ${url:-0} ))
    if [ "$hits" -gt 0 ]; then
      echo "    REFUSED $label — $hits credential-shaped value(s); not captured"
      continue
    fi
    echo "$label" >> "$tmp/have.agent"
    # Against the tracked plist as the agents stage installs it, so a
    # placeholder file that renders to this plist is not a change.
    if [ -f "$AGENT_DIR/$label.plist" ]; then
      agent_render "$label" "$AGENT_DIR/$label.plist" "$tmp/rendered.plist"
    else
      rm -f "$tmp/rendered.plist"
    fi
    if [ -f "$tmp/rendered.plist" ] && cmp -s "$pl" "$tmp/rendered.plist"; then
      echo "    ok      $label unchanged"
    else
      # Additive mode records the label in the roster but does not copy the
      # plist: the file is content, and a changed plist is neither an addition
      # nor a removal. Copying it unattended is how a hand-edited agent, or one
      # rewritten by an installer, becomes the declared version with nobody
      # reading the diff.
      if [ "$APPLY" -eq 1 ] && [ "$ADDITIVE" -eq 0 ]; then
        mkdir -p "$AGENT_DIR"
        capture_backup "$AGENT_DIR/$label.plist"
        cp "$pl" "$AGENT_DIR/$label.plist"
        echo "    capture $label"
      elif [ "$ADDITIVE" -eq 1 ]; then
        echo "    roster  $label (plist not copied: --additive)"
      else
        echo "    capture $label"
      fi
    fi
  done
  sort -o "$tmp/have.agent" "$tmp/have.agent"
  common_manifest agent > "$tmp/common.agent"
  comm -23 "$tmp/have.agent" "$tmp/common.agent" > "$tmp/out.agent"
  n=$(wc -l < "$tmp/out.agent" | tr -d ' ')
  echo "    manifest: $n label(s)"
  if [ "$APPLY" -eq 1 ]; then
    write_manifest "$PROFILE_DIR/$PROFILE.agent" "$tmp/out.agent" \
      "# $PROFILE machine launch agents. Captured by machine-setup.sh capture." \
      "# Plists live in launchagents/; $LABEL_PREFIX.cron.* belongs to local-cron-jobs."
  fi
}

# Rewrites the values in <profile>.macos from the machine. The key LIST is
# curated by hand (see stage_macos comment); capture only refreshes values.
capture_macos() {
  f="$PROFILE_DIR/$PROFILE.macos"
  echo "  macos:"
  if [ ! -f "$f" ]; then
    echo "    --      no $PROFILE.macos manifest; add keys by hand"
    return 0
  fi
  out=""
  n=0
  while IFS= read -r raw; do
    line=$(echo "$raw" | sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    if [ -z "$line" ]; then out="$out$raw
"; continue; fi
    dom=$(echo "$line" | awk '{print $1}')
    key=$(echo "$line" | awk '{print $2}')
    typ=$(echo "$line" | awk '{print $3}')
    # `|| :`: an unset key exits 1, and a bare assignment under set -e
    # would end the whole capture there (sd:1432).
    cur=$(defaults read "$dom" "$key" 2>/dev/null || :)
    if [ -z "$cur" ]; then
      out="$out$raw
"
      echo "    keep    $dom $key (unset on this machine)"
    else
      if [ "$typ" = "bool" ]; then
        case "$cur" in 1) cur=true ;; 0) cur=false ;; esac
      fi
      out="$out$dom $key $typ $cur
"
      n=$((n + 1))
    fi
  done < "$f"
  echo "    refreshed $n value(s)"
  if [ "$APPLY" -eq 1 ] && ! printf '%s' "$out" | cmp -s - "$f"; then
    capture_backup "$f"
    printf '%s' "$out" > "$f"
  fi
}

# Absolute paths on stdin, with $HOME written as `~`: the form
# <profile>.spotlight is kept in.
spotlight_abbrev() {
  awk -v h="$HOME" '
    $0 == h { print "~"; next }
    index($0, h "/") == 1 { print "~" substr($0, length(h) + 1); next }
    { print }
  '
}

# Writes the live Spotlight privacy list into <profile>.spotlight, the way
# capture_macos refreshes <profile>.macos. Paths under $HOME are written back
# as `~/...` so the file reads the same on an account with another name, and
# entries common.spotlight already holds are left out. Reading needs sudo and
# Full Disk Access; without them this says why and writes nothing.
capture_spotlight() { # tmpdir
  cs_tmp="$1"
  cs_f="$PROFILE_DIR/$PROFILE.spotlight"
  echo "  spotlight:"
  if ! spotlight_read "$cs_tmp/have.spotlight"; then
    echo "    --      not read: $SPOTLIGHT_WHY; $SPOTLIGHT_FIX"
    return 0
  fi
  spotlight_abbrev < "$cs_tmp/have.spotlight" | sort -u > "$cs_tmp/live.spotlight"
  # Both sides in one form, or `~/repos/` in common misses the live path.
  common_manifest spotlight | spotlight_expand | spotlight_abbrev | sort -u \
    > "$cs_tmp/common.spotlight"
  comm -23 "$cs_tmp/live.spotlight" "$cs_tmp/common.spotlight" > "$cs_tmp/out.spotlight"
  n=$(grep -c . "$cs_tmp/out.spotlight" || :)
  echo "    $n exclusion(s)"
  # No list and no file: a header-only manifest would say nothing.
  if [ "$n" -eq 0 ] && [ ! -f "$cs_f" ]; then
    return 0
  fi
  if [ "$APPLY" -eq 1 ]; then
    write_manifest "$cs_f" "$cs_tmp/out.spotlight" \
      "# $PROFILE machine Spotlight privacy exclusions. Captured by machine-setup.sh capture." \
      "# One absolute path per line; a leading ~ is this account's home. The system" \
      "# stage adds a missing path and restarts mds. It never removes one."
  fi
}

# The prefs folder is an observation, not a decision: the Drive mount path
# differs per machine, so capture refreshes it like any other local value.
capture_iterm2() { # tmpdir
  it_tmp="$1"
  echo "  iterm2:"
  dir=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || :)
  on=$(defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null || :)
  if [ -z "$dir" ] || [ "$on" != "1" ]; then
    echo "    --      iTerm2 is not loading prefs from a custom folder; nothing to capture"
    return 0
  fi
  if [ "$dir" = "$(manifest iterm2 | head -1)" ]; then
    echo "    ok      prefs folder unchanged"
    return 0
  fi
  echo "    capture prefs folder $dir"
  if [ "$APPLY" -eq 1 ]; then
    printf '%s\n' "$dir" > "$it_tmp/out.iterm2"
    write_manifest "$PROFILE_DIR/$PROFILE.iterm2" "$it_tmp/out.iterm2" \
      "# $PROFILE machine iTerm2 prefs folder. Captured by machine-setup.sh capture." \
      "# One path: the folder iTerm2 loads and saves com.googlecode.iterm2.plist from."
  fi
}

# ------------------------------------------------------------ candidates ----

# What a machine COULD be told to run, as opposed to what it already has.
# Service, cron and agent have no package manager to ask, so they are
# discovered from the filesystem, from local-cron-jobs and from launchd.
# Read-only in every kind — filing is a decision.

# Is this local-* folder a startable docker service? Decided from the file,
# not from a list kept here: an entrypoint with a `start)` arm that mentions
# docker. A list would go stale the first time a folder is added.
#
# Comments are stripped before the docker test, and that is not a nicety:
# one wrapper ran `brew services start nginx` and kept a `docker run -p
# 8083:80` line commented underneath. Reading comments called it a docker
# service on a port it does not publish, and invented a conflict with
# google_workspace_mcp that does not exist.
uncommented() { sed 's/#.*//' "$1"; }

is_docker_service() {
  cand_entry="$ROOT/$1/${1#local-}.sh"
  [ -x "$cand_entry" ] || return 1
  uncommented "$cand_entry" | grep -qE '^[[:space:]]*start\)' || return 1
  uncommented "$cand_entry" | grep -q docker
}

# The default of every overridable port variable: `PORT="${QDRANT_PORT:-6337}"`
# and compose's `"${GRAPHITI_UI_PORT:-3004}:3000"` both hide the literal inside
# the ${...:-N} default, so a `-p` scan alone now reports nothing for the
# services that gained an override.
port_defaults() { # reads stdin
  grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*PORT[A-Za-z0-9_]*:-[0-9]+\}' 2>/dev/null |
    sed -E 's/^\$\{([A-Za-z0-9_]+):-([0-9]+)\}$/\1 \2/' |
    while read -r cand_var cand_def; do
      # An exported override wins here exactly as it would when the script
      # runs, so BUSY reports the port the container would really try to bind
      # rather than the committed default. The variable name comes out of a
      # [A-Za-z0-9_]+ capture, so the eval has nothing to inject.
      eval "cand_val=\${$cand_var:-}"
      if [ -n "$cand_val" ]; then echo "$cand_val"; else echo "$cand_def"; fi
    done || :
}

# Host ports a service folder publishes: overridable defaults plus whatever is
# still written literally on a `docker run -p` flag or in a compose ports list.
# Read out of the files on every run for the same reason the folder list is —
# the port table in README.md is documentation, not a source.
service_ports() {
  cand_svc="$1"
  cand_entry="$ROOT/$cand_svc/${cand_svc#local-}.sh"
  {
    if [ -f "$cand_entry" ]; then
      uncommented "$cand_entry" | port_defaults
      # "-p 6379:6379" and "-p 127.0.0.1:4317:4317" both put the HOST port
      # second-to-last, which is what $(NF-1) picks out.
      uncommented "$cand_entry" | grep -oE -- '-p[[:space:]]+[0-9.:]+' 2>/dev/null |
        sed -E 's/^-p[[:space:]]+//' | awk -F: 'NF>=2 {print $(NF-1)}' || :
    fi
    for cand_yml in "$ROOT/$cand_svc"/docker-compose.y*ml "$ROOT/$cand_svc"/compose.y*ml; do
      [ -f "$cand_yml" ] || continue
      port_defaults < "$cand_yml"
      grep -oE '^[[:space:]]*-[[:space:]]*"?[0-9]+:[0-9]+' "$cand_yml" 2>/dev/null |
        grep -oE '[0-9]+:' | tr -d ':' || :
    done
  } | grep -E '^[0-9]+$' | sort -un | tr '\n' ' '
}

# Every TCP listener this user can see, from one lsof, reduced to lines a
# caller can look any number of ports up in:
#   LISTEN <port> <command> (pid N)   the first holder lsof lists for the port
#   HIDDEN <port>                     netstat lists a listener lsof did not name
#   ABSENT CLEAR|UNKNOWN              what a port with no other line means
# Preserve uncertainty: an unavailable lsof is not evidence that a port is free,
# so ABSENT is CLEAR only when lsof ran cleanly — exit 0 with rows it could
# read, or exit 1 with no output — and netstat's table was read, and UNKNOWN
# on anything else.
#
# Only stdout is parsed. Merging stderr in (2>&1) put this machine's
# "lsof: WARNING: can't stat() apfs file system …" line, from a Carbon Copy
# Cloner snapshot mount, where the header belongs, and turned every answer
# into UNKNOWN (sd:756). -w silences lsof's warnings, which are about naming
# files on a mount, not about the socket table; whatever still reaches stderr
# under -w is an error. An error keeps the listeners lsof did show, and clears
# no port.
#
# lsof run as this user does not show another user's sockets, and says
# nothing about leaving them out: launchd's 22 and 445 and tailscaled's 443
# and 8443 are root's, and lsof exits 1 for them as for a free port. netstat
# lists every socket without owners, in about 6 ms, so a LISTEN port there
# that lsof did not name is HIDDEN — occupied, holder unknown — never CLEAR.
# A netstat that is missing, fails, or prints a table other than macOS's
# (Linux's net-tools reads -p as "show PIDs" and prints a different header)
# clears no port.
#
# One scan, not one lsof per port. A query for one port costs what the full
# scan costs, 0.36-0.48 s on this machine, and a 27-port table spent 10-34 s
# running them (sd:756). A port looked up in the full list names the holder a
# per-port query names, because lsof lists rows in PID order either way. The
# one difference is a row this cannot read: it clears no port in the table,
# where a per-port query would have lost only the port on that row.
tcp_listeners() {
  # netstat's table comes first, closed by a "netstat-exit <code>" line.
  # lsof's stdout then goes straight to awk on fd 3; the substitution holds
  # stderr alone.
  { if cand_net=$(netstat -an -p tcp 2>/dev/null); then
      cand_net_code=0
    else
      cand_net_code=$?
    fi
    printf '%s\nnetstat-exit %s\n' "$cand_net" "$cand_net_code"
    if cand_scan_err=$(lsof -w -nP -iTCP -sTCP:LISTEN 2>&1 >&3 3>&-); then
      cand_scan_code=0
    else
      cand_scan_code=$?
    fi
    printf '%s %s\n' "$cand_scan_code" "${cand_scan_err:+stderr}"
  } 3>&1 | awk '
    # A macOS netstat row ends in its state and names the local address as
    # <address>.<port>: "*.445", "::1.8021", "192.0.2.10.8443".
    function netstat_row(   port) {
      if ($1 == "Proto" && $NF == "(state)") { net_header = 1; return }
      if ($NF != "LISTEN") return
      port = $4; sub(/.*\./, "", port)
      if (!net_header || port !~ /^[0-9]+$/) { net_odd = 1; return }
      listening[port] = 1
    }
    # lsof: the last line is "<exit code> [stderr]"; hold each line back one
    # read so it never parses as a row.
    function row(line,   f, n, port) {
      n = split(line, f, " ")
      if (lines++ == 0) { header = (f[1] == "COMMAND" && f[2] == "PID"); return }
      port = f[n - 1]; sub(/.*:/, "", port)
      if (f[2] !~ /^[0-9]+$/ || f[n] != "(LISTEN)" || port !~ /^[0-9]+$/) { odd = 1; return }
      if (!(port in held)) { held[port] = f[1] " (pid " f[2] ")"; order[++held_n] = port }
    }
    !in_lsof && $1 == "netstat-exit" { net_ok = ($2 == 0 && net_header && !net_odd); in_lsof = 1; next }
    !in_lsof { netstat_row(); next }
    kept { row(last) }
    { last = $0; kept = 1 }
    END {
      split(last, t, " ")
      listed = (t[1] == 0 && header)
      if (listed) for (i = 1; i <= held_n; i++) print "LISTEN " order[i] " " held[order[i]]
      for (port in listening) if (!listed || !(port in held)) print "HIDDEN " port
      clean = net_ok && t[2] == "" && ((listed && !odd && held_n > 0) || (t[1] == 1 && lines == 0))
      print "ABSENT " (clean ? "CLEAR" : "UNKNOWN")
    }'
}

# One port looked up in tcp_listeners output: "LISTEN <command> (pid N)",
# "CLEAR" or "UNKNOWN" — the vocabulary candidates prints and its read-only
# dashboard consumer distinguishes. Pass a scan already taken to look up many
# ports for the price of one lsof; without one, this takes its own. A HIDDEN
# port, and a missing or unreadable scan, are UNKNOWN.
port_observation() { # port [tcp_listeners output]
  if [ $# -lt 2 ]; then set -- "$1" "$(tcp_listeners)"; fi
  printf '%s\n' "$2" | awk -v p="$1" '
    $1 == "LISTEN" && $2 == p { sub(/^LISTEN [0-9]+ /, ""); print "LISTEN " $0; seen = 1; exit }
    $1 == "HIDDEN" && $2 == p { print "UNKNOWN"; seen = 1; exit }
    $1 == "ABSENT" { absent = $2 }
    END { if (!seen) print (absent == "CLEAR" ? "CLEAR" : "UNKNOWN") }'
}

# The two discovery lists candidates needs. Kept as functions so "what is a
# service" has one answer.
discover_services() {
  for cand_dir in "$ROOT"/local-*/; do
    [ -d "$cand_dir" ] || continue
    cand_svc=$(basename "$cand_dir")
    is_docker_service "$cand_svc" || continue
    echo "$cand_svc"
  done
}

discover_cron_jobs() {
  cand_sh="$ROOT/local-cron-jobs/cron-jobs.sh"
  [ -x "$cand_sh" ] || return 0
  "$cand_sh" list 2>/dev/null | awk 'NR>1 && NF {print $1}' || :
}

candidates_service() {
  cand_listed=$(docker_services)
  # One docker ps answers both the service states and the CONTAINER lines the
  # dashboard's Health > Containers reads (sd:5840). Its stderr is dropped: the
  # reason printed is a fixed sentence, so nothing docker says reaches a page.
  cand_ps=""
  if ! command -v docker >/dev/null 2>&1; then
    cand_docker_observed=0
    cand_docker_why="docker is not installed"
  elif cand_ps=$(docker ps --no-trunc --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}\t{{.Mounts}}' 2>/dev/null); then
    cand_docker_observed=1
  else
    cand_ps=""
    cand_docker_observed=0
    cand_docker_why="docker ps failed; the daemon is not running or not reachable"
  fi
  cand_running=$(printf '%s\n' "$cand_ps" | cut -f1)
  cand_pairs=""
  cand_have=0
  cand_in=0

  for cand_svc in $(discover_services); do
    cand_have=$((cand_have + 1))
    for cand_one in $(service_ports "$cand_svc"); do
      cand_pairs="$cand_pairs$cand_one $cand_svc
"
    done
  done

  # Ports claimed by more than one candidate. Only these can collide, and only
  # for services listed together in one profile.
  cand_clash=$(printf '%s' "$cand_pairs" | sort -u |
    awk '{n[$1]++; who[$1]=who[$1] " " substr($2,7)} END {for (p in n) if (n[p]>1) print p ":" who[p]}' |
    sort -n)

  echo "== service"
  for cand_svc in $(discover_services); do
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_svc"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    if [ "$cand_docker_observed" -eq 0 ]; then
      cand_state="unknown"
    elif [ -n "$(service_drift "$cand_svc" "$cand_running")" ]; then
      cand_state="differs"
    elif service_running "$cand_svc" "$cand_running"; then
      cand_state="running"
    else
      cand_state="stopped"
    fi
    printf '  %s %-32s %-40s %s\n' "$cand_mark" "$cand_svc" "$(service_ports "$cand_svc")" "$cand_state"
  done
  echo "  ---     $cand_have startable, $cand_in in this profile   (+ listed, . available)"
  if [ -n "$cand_clash" ]; then
    printf '%s\n' "$cand_clash" | while IFS= read -r cand_c; do
      echo "  CLASH   port ${cand_c%%:*} wanted by${cand_c#*:} — list at most one"
    done
  fi
  # One lsof for the whole table, looked up once per distinct port.
  cand_listeners=$(tcp_listeners)
  printf '%s' "$cand_pairs" | awk '{print $1}' | sort -un | while IFS= read -r cand_port; do
    cand_seen=$(port_observation "$cand_port" "$cand_listeners")
    case "$cand_seen" in
      'LISTEN '*)
        cand_who=${cand_seen#LISTEN }
        echo "  LISTEN  port $cand_port held by $cand_who"
        ;;
      CLEAR)
        echo "  CLEAR   port $cand_port no TCP listener observed"
        continue
        ;;
      *)
        echo "  UNKNOWN port $cand_port listener inspection unavailable"
        continue
        ;;
    esac
    cand_wants=$(printf '%s' "$cand_pairs" | awk -v p="$cand_port" '$1==p {print substr($2,7)}' | sort -u | tr '\n' ' ')
    echo "  BUSY    port $cand_port held by $cand_who — ${cand_wants% } cannot bind it"
  done
  if [ "$cand_docker_observed" -eq 1 ]; then
    echo "  DOCKER  read: $(printf '%s' "$cand_ps" | grep -c .) running"
    printf '%s\n' "$cand_ps" | grep . | sed 's/^/  CONTAINER	/' || :
  else
    echo "  DOCKER  unknown: $cand_docker_why"
  fi
  echo "  add by hand: $PROFILE_DIR/${PROFILE:-<profile>}.service  (.service is never auto-captured)"
  echo
}

candidates_cron() {
  echo "== cron"
  cand_sh="$ROOT/local-cron-jobs/cron-jobs.sh"
  if [ ! -x "$cand_sh" ]; then
    echo "  --      no local-cron-jobs/cron-jobs.sh — skipped"
    echo
    return 0
  fi
  hub_ask
  cand_listed=$( { manifest cron; repo_cron_jobs; role_cron_jobs; } | sort -u)
  cand_listed=$( { printf '%s\n' "$cand_listed"; runner_cron_jobs "$cand_listed"; } | sort -u)
  cand_all=$(discover_cron_jobs)
  cand_have=0
  cand_in=0
  for cand_job in $cand_all; do
    cand_have=$((cand_have + 1))
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_job"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    printf '  %s %s\n' "$cand_mark" "$cand_job"
  done
  echo "  ---     $cand_have defined, $cand_in in this profile   (+ listed, . available)"
  echo "  add by hand: $PROFILE_DIR/${PROFILE:-<profile>}.cron   installed state: cron-jobs.sh list"
  echo
}

candidates_agent() {
  echo "== agent"
  cand_listed=$(manifest agent)
  cand_have=0
  cand_in=0
  for cand_pl in $(owned_agent_plists); do
    cand_label=$(basename "$cand_pl" .plist)
    cand_have=$((cand_have + 1))
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_label"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    printf '  %s %s\n' "$cand_mark" "$cand_label"
  done
  echo "  ---     $cand_have on this machine, $cand_in in this profile   (+ listed, . available)"
  echo "  fill with: machine-setup.sh capture --apply  (refuses a plist holding a credential)"
  echo
}

# Read-only, ignores --apply, and works on a machine with no recorded profile
# (where only `common` can be compared against).
cmd_candidates() {
  cand_kind="$1"
  case "$cand_kind" in
    ""|service|cron|agent) ;;
    *) die "candidates: unknown kind '$cand_kind' (service, cron, agent)" ;;
  esac

  if [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    PROFILE="$MACHINE_SETUP_PROFILE"
  elif [ -f "$STATE_FILE" ]; then
    PROFILE=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  else
    PROFILE=""
  fi

  echo "candidates : what this machine could run, and what the profile already lists"
  if [ -n "$PROFILE" ]; then
    echo "profile    : $PROFILE (layered over common)"
  else
    echo "profile    : none recorded — comparing against common only"
  fi
  echo "read-only  : nothing here writes, with or without --apply"
  echo

  case "$cand_kind" in ""|service) candidates_service ;; esac
  case "$cand_kind" in ""|cron)    candidates_cron ;; esac
  case "$cand_kind" in ""|agent)   candidates_agent ;; esac
}

# Standalone application names: what is in /Applications that neither the
# App Store nor Homebrew put there, written one per line to $1 for capture.
# Classification is authoritative, not name-guessing: App Store apps carry a
# _MASReceipt, cask apps appear in the installed casks' artifact lists (one
# `brew info --json=v2` call), pkg-based casks are matched by token, and
# com.apple.* bundles are system apps.
standalone_scan() { # out
  out="$1"
  # Each step that could leave a partial list returns 1: capture runs this
  # where set -e is off, and writes <profile>.app from the list.
  tmp=$(mktemp -d) || return 1
  trap_tmp

  if command -v brew >/dev/null 2>&1; then
    bound_step 300 brew info --json=v2 --installed --cask 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin)
apps=set()
def walk(a):
    if isinstance(a,str) and a.endswith(".app"): apps.add(a.split("/")[-1][:-4])
    elif isinstance(a,list):
        for x in a: walk(x)
    elif isinstance(a,dict):
        for v in a.values(): walk(v)
for c in d.get("casks",[]):
    walk(c.get("artifacts",[]))
print("\n".join(sorted(apps)))' > "$tmp/cask-apps" || : > "$tmp/cask-apps"
    bound_step 300 brew list --cask 2>/dev/null | tr -d '-' | tr '[:upper:]' '[:lower:]' > "$tmp/cask-tokens" || :
  else
    : > "$tmp/cask-apps"; : > "$tmp/cask-tokens"
  fi

  for app in "$APPLICATIONS_DIR"/*.app; do
    [ -e "$app" ] || continue
    name=$(basename "$app" .app)
    [ -e "$app/Contents/_MASReceipt/receipt" ] && continue
    grep -qxF "$name" "$tmp/cask-apps" && continue
    bid=$(defaults read "$app/Contents/Info" CFBundleIdentifier 2>/dev/null || :)
    case "$bid" in
      com.apple.*) continue ;;
      com.google.drivefs.shortcuts.*) continue ;;  # created by Google Drive, not installable
    esac
    norm=$(echo "$name" | tr -d ' -.' | tr '[:upper:]' '[:lower:]')
    grep -qxF "$norm" "$tmp/cask-tokens" && continue
    echo "$name"
  done | sort > "$tmp/standalone" || return 1

  cp "$tmp/standalone" "$out" || return 1
}

# Names of the supported profiles; marks the one recorded on this machine.
cmd_profiles() {
  require_config
  rec=""
  [ -f "$STATE_FILE" ] && rec=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  for pr in $(known_profiles); do
    if [ "$pr" = "$rec" ]; then
      echo "$pr (recorded on this machine)"
    else
      echo "$pr"
    fi
  done
  echo "(plus common, which layers under every profile)"
}

# Read-only environment sanity check: everything setup cannot install but a
# working machine depends on. Safe anywhere, ignores --apply, needs no
# recorded profile (agent/cron checks are skipped without one).
# Doctor runs outside the setup/update path, so nothing has resolved PROFILE
# for it. Checks that apply to one machine only (the sd pieces) need it,
# and an unset PROFILE would silently skip them everywhere —
# including on the machine that does want them. Same precedence as the rest
# of the script, without load_profile's die: a fresh machine gets a report.
doctor_profile() {
  if [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    PROFILE="$MACHINE_SETUP_PROFILE"
  elif [ -f "$STATE_FILE" ]; then
    PROFILE=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  else
    PROFILE=""
  fi
}

doctor_fail() { echo "  FAIL    $*"; fails=$((fails + 1)); }

# One read of the database. Not `sqlite3 -readonly`: the library keeps the
# file in WAL mode (the pack's lib/sd_db/database.py), and a read-only open of
# a WAL database whose -wal and -shm sidecars are absent — every database
# nothing currently holds open — fails with "unable to open database file
# (14)", which doctor would then report as a corrupted database. An ordinary
# open creates the sidecars and removes them on close; `query_only` is what
# keeps the statement a read.
sd_sqlite() { sqlite3 "$SD_DB" "PRAGMA query_only = 1; $1"; }

# Why a dashboard /health body says `"ok": false`. A failed database open
# carries an `error`; the ordinary unhealthy answer carries none and states
# its diagnostics as fields (the pack's dashboard/sd_dashboard/server.py,
# _health), so each field that can make it unhealthy is named. A body with
# neither says so rather than ending the line on a colon.
sd_health_reason() { # body file
  hr=$(sed -n 's/.*"error": *"\([^"]*\)".*/\1/p' "$1" | head -1)
  if [ -n "$hr" ]; then
    printf '%s\n' "$hr"
    return 0
  fi
  hr_schema=$(sed -n 's/.*"schema": *\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  hr_expected=$(sed -n 's/.*"expected_schema": *\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  if [ -n "$hr_schema" ] && [ -n "$hr_expected" ] && [ "$hr_schema" != "$hr_expected" ]; then
    hr="database at schema $hr_schema, the server built for $hr_expected"
  fi
  if grep -q '"code_changed": *true' "$1"; then
    hr="${hr:+$hr; }code changed since the server started, restart $LABEL_PREFIX.sd-dashboard"
  fi
  if grep -q '"direct_listener_ok": *false' "$1"; then
    hr="${hr:+$hr; }its direct listener is not healthy"
  fi
  printf '%s\n' "${hr:-no reason in the health body; read ~/Library/Logs/$LABEL_PREFIX.sd-dashboard.err}"
}

# An EnvironmentVariables value out of an installed plist, or nothing.
plist_env_value() { # plist, key
  [ -f "$1" ] || return 0
  plutil -extract "EnvironmentVariables.$2" raw -o - "$1" 2>/dev/null || :
}

# The checks requirement 9 of
# one-database design (sd:234) asks doctor for, less the
# runner's, and the version report beside them: the database opens and
# passes integrity_check; the dashboard answers over its HTTPS name; the
# serve route exists. Every failure is a FAIL, which is what
# doctor's exit code counts, and the line carries the word the stages use for
# the same gap (MISSING, DIFFERS) so one grep finds both.
# Not configured here — no sd agent in the profile, no tailscale — is a SKIP
# and not a finding, convention 6. A check doctor could not run on a machine
# that is configured is not that: a missing sqlite3 and a dashboard origin
# under Funnel are each a FAIL.
#
# Each check reads the state where it lives rather than asking a tool that
# might itself be broken: sqlite3 on the database file, tailscale for the
# route and curl for the answer.
doctor_sd() {
  # A promoted satellite holds the role with no sd agent in its profile (sd:4648).
  if [ -z "${PROFILE:-}" ] || { ! sd_in_profile && ! hub_holder; }; then
    echo "  SKIP    sd pieces not checked (no sd agent in this profile, and no hub role held)"
    return 0
  fi
  # Not a SKIP: every profile with an sd agent is a Mac, macOS ships
  # /usr/bin/sqlite3 and no profile installs another, so a doctor that
  # cannot find it runs on a broken PATH and has checked nothing (sd:1413).
  if ! command -v sqlite3 >/dev/null 2>&1; then
    doctor_fail "sqlite3 MISSING from PATH — database not checked; macOS ships /usr/bin/sqlite3, so put /usr/bin on PATH and re-run: $(basename "$SELF") doctor sd"
  elif [ ! -f "$SD_DB" ]; then
    doctor_fail "database MISSING at $SD_DB — run: $(basename "$SELF") update sd --apply"
  else
    integrity=$(sd_sqlite 'PRAGMA integrity_check;' 2>&1 | head -3 | tr '\n' ' ' | sed 's/ $//')
    if [ "$integrity" = ok ]; then
      echo "  ok      database $SD_DB passes integrity_check"
    else
      doctor_fail "database $SD_DB integrity_check: $integrity — restore a dated backup: sd-db restore <backup root>/<date> (SD_DB_BACKUP_ROOT, or the pack's default)"
    fi
  fi
  # A here-document and not a pipe, so doctor_fail counts in this shell.
  while IFS= read -r elsewhere; do
    [ -n "$elsewhere" ] || continue
    doctor_fail "database DIFFERS: $elsewhere, not $SD_DB — the checks here read $SD_DB; remove the key or point it there"
  done <<EOF
$(sd_database_elsewhere)
EOF

  if role_agents | grep -qxF "$LABEL_PREFIX.sd-dashboard"; then
    if ! command -v tailscale >/dev/null 2>&1 || ! tailscale status >/dev/null 2>&1; then
      echo "  SKIP    dashboard route and HTTPS answer not checked (tailscale not installed, not running or not logged in)"
    else
      serve=$(tailscale serve status 2>/dev/null || :)
      origin=$(printf '%s\n' "$serve" | sd_route_origin)
      held=$(printf '%s\n' "$serve" | sd_route_holder)
      if [ -z "$origin" ] && [ -n "$held" ]; then
        doctor_fail "dashboard route DIFFERS — https:$SD_DASHBOARD_HTTPS_PORT already serves $held, not 127.0.0.1:$SD_DASHBOARD_PORT; update sd --apply will not replace it, so free the port first"
        echo "  --      dashboard HTTPS answer not checked (no route to answer on)"
      elif [ -z "$origin" ]; then
        doctor_fail "dashboard route MISSING — no tailscale serve https:$SD_DASHBOARD_HTTPS_PORT -> 127.0.0.1:$SD_DASHBOARD_PORT; run: $(basename "$SELF") update sd --apply"
        echo "  --      dashboard HTTPS answer not checked (no route to answer on)"
      else
        echo "  ok      dashboard route $origin -> 127.0.0.1:$SD_DASHBOARD_PORT"
        # The front door is tailnet-only by design; Funnel on that authority
        # is the dashboard on the public internet behind a login header, the
        # state the runtime's own preflight refuses to install (sd:1413). The
        # remedy removes the mount with the flags the runtime disables it
        # with, then restores the tailnet-only route; `tailscale funnel reset`
        # would also drop every other serve and Funnel mount.
        if printf '%s\n' "$serve" | grep -F "$origin" | grep -q 'Funnel on'; then
          doctor_fail "dashboard origin $origin is PUBLIC under Funnel — the front door is tailnet-only; run: tailscale serve --bg --https=$SD_DASHBOARD_HTTPS_PORT --set-path=/ off, then: $(basename "$SELF") update sd --apply (not tailscale funnel reset, which drops every other mount too); see $SD_PACK_ROOT/dashboard/RUNTIME.md"
        fi
        body=$(mktemp)
        code=$(curl -sS -m 10 -o "$body" -w '%{http_code}' "$origin/health" 2>"$body.err") || code=000
        if [ "$code" = 000 ]; then
          doctor_fail "dashboard does not answer over $origin — $(head -1 "$body.err")"
        elif grep -q '"service": *"sd-dashboard"' "$body"; then
          if grep -q '"ok": *true' "$body"; then
            echo "  ok      dashboard answers over $origin/health"
          else
            doctor_fail "dashboard answers over $origin but reports unhealthy: $(sd_health_reason "$body")"
          fi
        elif grep -q 'Untrusted dashboard host' "$body"; then
          echo "  WARN    dashboard answers over $origin with HTTP $code (Untrusted dashboard host) — the installed service runs a local-only configuration; see the private front door in $SD_PACK_ROOT/dashboard/RUNTIME.md"
        else
          doctor_fail "dashboard answers over $origin with HTTP $code and not its health body"
        fi
        rm -f "$body" "$body.err"
      fi
    fi
  fi

  doctor_sd_versions
}

# The pack's lib/sd_db, which every caller runs (sd:3279), beside the schema
# version in the database, and the interpreters that run it: the pack's,
# which `dashboard.sh serve` defaults to, and whatever SD_DASHBOARD_PYTHON
# names, in the environment or in the installed plist. Each must import
# sd_db from that lib/ under `-I`, so neither a PYTHONPATH nor a copy
# installed in the interpreter stands in for it.
doctor_sd_versions() {
  lib="$SD_PACK_ROOT/lib"
  lib_schema=$(sed -n 's/^SCHEMA_VERSION *= *\([0-9][0-9]*\).*/\1/p' "$lib/sd_db/schema.py" 2>/dev/null | head -1)
  db_schema=""
  if [ -f "$SD_DB" ] && command -v sqlite3 >/dev/null 2>&1; then
    db_schema=$(sd_sqlite 'PRAGMA user_version;' 2>/dev/null || :)
  fi
  if [ -z "$lib_schema" ]; then
    doctor_fail "no sd_db at $lib — move the pack to a commit that holds lib/sd_db: local-repo-sync/repo-sync.sh refresh on the hub, follow on a satellite"
    return 0
  fi
  echo "  --      sd_db in the pack's lib/ $lib: built for schema $lib_schema; database at schema ${db_schema:-none}"
  if [ -n "$db_schema" ] && [ "$db_schema" != "$lib_schema" ]; then
    doctor_fail "database schema $db_schema DIFFERS from the pack's lib/ $lib_schema — after a backup, with sd-dashboard and sd-serve stopped: $SD_PACK_ROOT/bin/sd-db migrate"
  fi
  # The pack's own interpreter may be absent; one the operator named must exist.
  seen=" "
  plist_py=$(plist_env_value "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-dashboard.plist" SD_DASHBOARD_PYTHON)
  for py in "$SD_PACK_ROOT/.venv/bin/python" "${SD_DASHBOARD_PYTHON:-}" "$plist_py"; do
    [ -n "$py" ] || continue
    case "$seen" in *" $py "*) continue ;; esac
    seen="$seen$py "
    if [ ! -x "$py" ]; then
      case " ${SD_DASHBOARD_PYTHON:-} $plist_py " in
        *" $py "*) doctor_fail "no interpreter at $py, which SD_DASHBOARD_PYTHON names" ;;
        *) echo "  --      no interpreter at $py (not checked)" ;;
      esac
      continue
    fi
    if ! file=$("$py" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import sd_db; print(sd_db.__file__)' "$lib" 2>&1); then
      doctor_fail "$py cannot import sd_db from $lib ($(printf '%s\n' "$file" | tail -1))"
      continue
    fi
    case "$file" in
      "$lib"/*) echo "  ok      $py imports sd_db from $lib" ;;
      *) doctor_fail "$py resolves sd_db from $file, not the pack's lib/ $lib" ;;
    esac
  done
}

# `doctor sd`: the checks above alone, for the test suite and for a quick
# read after touching one of the pieces. Same exit code rule as doctor.
cmd_doctor_sd() {
  fails=0
  echo "== doctor sd"
  doctor_profile
  doctor_sd
  echo
  if [ "$fails" -gt 0 ]; then
    echo "  $fails hard failure(s)"
    exit 1
  fi
  echo "  no hard failures"
}

# `doctor gate`: the nightly full gate run (sd:5986; design
# docs/work/archive/2026-10/2026-10-25-hub-failover-full-role, "Weekly gate run"). `make
# check` for the system checkout, then for the pack, each in the machine's gate
# queue. CHECK_FULL=1: this is the full run the scoped lane gate leaves to the
# nightly job (sd:11314). The record holds the newest decisive run only: a pass (both exit 0)
# or a real failure (an exit from 1 to 124 but 75). A slot timeout (75), a
# check that did not start (125, 127) or a signal (over 128) is no verdict
# and leaves the record as it was, so a later try never hides an earlier
# failure. hub-ready reads it.
DOCTOR_GATE_RECORD="${XDG_STATE_HOME:-$HOME/.local/state}/machine-setup/doctor-gate-last"
# The nightly job's stamp (cron-jobs.sh record_stamp); a test points it elsewhere.
DOCTOR_GATE_STAMP="${DOCTOR_GATE_STAMP:-$HOME/.local/state/system/cron-jobs/logs/.doctor-gate-nightly.stamp}"
# The stamp to read: the job was doctor-gate-weekly before sd:13704, and
# a config copy not yet renamed writes that name's stamp beside it.
doctor_gate_stamp() {
  dgs_old="$(dirname "$DOCTOR_GATE_STAMP")/.doctor-gate-weekly.stamp"
  if [ ! -f "$DOCTOR_GATE_STAMP" ] && [ -f "$dgs_old" ]; then
    echo "$dgs_old"
  else
    echo "$DOCTOR_GATE_STAMP"
  fi
}
DOCTOR_GATE_WAIT=3600

cmd_doctor_gate() {
  echo "== doctor gate"
  tmp=$(mktemp -d)
  # A signal exits before the record is written: no verdict. The exit also
  # drops the snapshots' worktree entries, which rm leaves behind.
  trap_tmp
  trap 'rm -rf "$tmp"; git -C "$ROOT" worktree prune; git -C "$SD_PACK_ROOT" worktree prune' EXIT
  dg_verdict=pass
  dg_fields=""
  dg_none=""
  for dg_name in system pack; do
    if [ "$dg_name" = system ]; then dg_dir=$ROOT; else dg_dir=$SD_PACK_ROOT; fi
    # The head is read once the slot is held, and the check runs in a
    # detached snapshot of it (sd:6395): repo-sync's refresh moves the
    # checkout during a run of 45 minutes, and a move voided the verdict.
    dg_rc=0
    dg_snap="$tmp/$dg_name.snap"
    # shellcheck disable=SC2016 # the inner script expands its own arguments
    "$SD_PACK_ROOT/bin/sd" gate run --max-wait "$DOCTOR_GATE_WAIT" --label "doctor gate: $dg_name make check" -- \
      sh -c 'h=$(git -C "$1" rev-parse HEAD) && echo "$h" > "$2" && git -C "$1" worktree add -q --detach "$3" "$h" && exec make -C "$3" check CHECK_FULL=1' \
      sh "$dg_dir" "$tmp/$dg_name" "$dg_snap" || dg_rc=$?
    [ ! -d "$dg_snap" ] || git -C "$dg_dir" worktree remove --force "$dg_snap" || :
    dg_head=$(cat "$tmp/$dg_name" 2>/dev/null) || dg_head=""
    # A stage with no verdict ends the run; a failure before it still stands.
    if [ "$dg_rc" -eq 75 ]; then
      dg_none="no gate slot came free in $DOCTOR_GATE_WAIT s (exit 75)"
    elif [ "$dg_rc" -ge 125 ] || [ -z "$dg_head" ]; then
      dg_none="make check in $dg_dir did not finish (exit $dg_rc)"
    fi
    if [ -n "$dg_none" ]; then
      if [ "$dg_verdict" = fail ]; then
        echo "  $dg_name: $dg_none; no $dg_name verdict; the system failure is recorded"
        break
      fi
      echo "  $dg_name: $dg_none; no verdict recorded"
      [ "$dg_rc" -eq 75 ] && exit 75
      exit 1
    fi
    if [ "$dg_rc" -eq 0 ]; then
      echo "  $dg_name: make check passed in $dg_dir at $dg_head"
    else
      echo "  $dg_name: make check FAILED in $dg_dir at $dg_head (exit $dg_rc)"
      dg_verdict=fail
    fi
    dg_fields="${dg_fields}$dg_name=$dg_head
${dg_name}_exit=$dg_rc
"
    # A failure is recorded at once, so a later stage killed with no
    # verdict cannot leave an older pass in its place.
    [ "$dg_verdict" = pass ] || [ "$dg_name" = pack ] || doctor_gate_record
  done
  doctor_gate_record
  [ "$dg_verdict" = pass ] || exit 1
}

# Written whole and renamed: a kill leaves the old record or the new one.
doctor_gate_record() {
  mkdir -p "$(dirname "$DOCTOR_GATE_RECORD")"
  if printf 'verdict=%s\nended=%s\n%s' "$dg_verdict" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$dg_fields" \
       > "$DOCTOR_GATE_RECORD.new" && mv "$DOCTOR_GATE_RECORD.new" "$DOCTOR_GATE_RECORD"; then
    echo "  record: $dg_verdict, in $DOCTOR_GATE_RECORD"
  else
    echo "  record: NOT written to $DOCTOR_GATE_RECORD; the verdict was $dg_verdict"
    exit 1
  fi
}

# The hub-ready gate line, from the record and the job's stamp: `ok` only
# for a pass that ended under 8 days ago. A stamp whose run started after the
# record's end adds a note, and changes nothing else.
gate_ready_line() {
  python3 - "$DOCTOR_GATE_RECORD" "$(doctor_gate_stamp)" "$(basename "$SELF")" <<'PYEOF'
import datetime, re, sys
record, stamp, script = sys.argv[1:4]
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
HEAD = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")

def fields(path):
    with open(path, encoding="utf-8") as f:
        return dict(line.split("=", 1) for line in f.read().splitlines() if "=" in line)

def when(text):
    if not STAMP.fullmatch(text or ""):
        raise ValueError(f"no UTC time: {text!r}")
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)

now = datetime.datetime.now(datetime.timezone.utc)
rerun = f"run {script} doctor gate"
ended = None
try:
    r = fields(record)
    ended = when(r.get("ended"))
    if r.get("verdict") not in ("pass", "fail"):
        raise ValueError(f"verdict {r.get('verdict')!r}")
    # A pass names both stages; a failure names each stage that reached a
    # verdict, one of them failed, and a later one may have none.
    ran = [name for name in ("system", "pack") if name in r or name + "_exit" in r]
    for name in ran:
        if not HEAD.fullmatch(r.get(name, "")) or not re.fullmatch(r"[0-9]+", r.get(name + "_exit", "")):
            raise ValueError(f"no {name} head and exit")
    if r["verdict"] == "pass" and (len(ran) < 2 or any(r[n + "_exit"] != "0" for n in ran)):
        raise ValueError("a pass that names a stage with no pass")
    if r["verdict"] == "fail" and (not ran or ran[0] != "system" or all(r[n + "_exit"] == "0" for n in ran)):
        raise ValueError("a failure that names no failed stage")
    named = f"system {r['system'][:12]}, pack {r.get('pack', '')[:12]}"
    age = now - ended
    if r["verdict"] == "fail":
        stages = "; ".join(f"{n} {r[n][:12]} exit {r[n + '_exit']}" if n in ran else f"{n} no verdict"
                           for n in ("system", "pack"))
        line = f"  NOT-READY weekly gate FAILED, ended {r['ended']} ({stages}): fix it, then {rerun}"
    elif age < datetime.timedelta(minutes=-5):
        line = f"  NOT-READY weekly gate record {record} ends {r['ended']}, in the future: {rerun}"
    elif age >= datetime.timedelta(days=8):
        line = f"  NOT-READY weekly gate last passed {r['ended']}, 8 days ago or more ({named}): {rerun}"
    else:
        line = f"  ok      weekly gate passed, ended {r['ended']} ({named})"
except FileNotFoundError:
    line = f"  NOT-READY no weekly gate verdict in {record}: {rerun}"
except (OSError, ValueError, UnicodeDecodeError) as error:
    ended = None
    line = f"  NOT-READY weekly gate record {record} cannot be read ({error}): {rerun}"
# A try after the record that wrote none: the note says why, from its stamp.
try:
    s = fields(stamp)
    started = when(s.get("started"))
    if ended is None or started > ended:
        line += "; last try timed out" if s.get("exit") == "75" and s.get("ended") else "; last try did not finish"
except (OSError, ValueError, UnicodeDecodeError):
    pass
print(line)
PYEOF
}

# Sessions that export OTel need genai-traces up, or every export fails
# unseen (sd:6944). A WARN, not a FAIL: the sessions run the same without it.
doctor_telemetry() {
  grep -q '"CLAUDE_CODE_ENABLE_TELEMETRY": *"1"' "$HOME/.claude/settings.json" 2>/dev/null || return 0
  # A satellite exports to the hub (sd:6945): any HTTP answer from its
  # endpoint is the collector's receiver; 000 is none.
  if [ -e "$SD_HUB_CONFIG" ]; then
    dt_ep=$(sed -n 's/.*"OTEL_EXPORTER_OTLP_ENDPOINT": *"\([^"]*\)".*/\1/p' "$HOME/.claude/settings.json" | head -1)
    dt_code=$(curl -sS -m 5 -o /dev/null -w '%{http_code}' "$dt_ep/v1/logs" 2>/dev/null) || dt_code=000
    if [ -n "$dt_ep" ] && [ "$dt_code" != 000 ]; then
      echo "  ok      agent telemetry: the hub's collector answers over $dt_ep"
    else
      echo "  WARN    agent telemetry is on but ${dt_ep:-no endpoint} does not answer — sessions drop their telemetry until it does; on the hub run: $(basename "$SELF") update sd --apply, and local-telemetry/telemetry.sh start"
    fi
    return 0
  fi
  if sh "$ROOT/local-telemetry/telemetry.sh" status >/dev/null 2>&1 </dev/null; then
    echo "  ok      agent telemetry: local-telemetry answers"
  else
    echo "  WARN    agent telemetry is on but local-telemetry status is not 0 — run: local-telemetry/telemetry.sh start"
  fi
}

cmd_doctor() {
  fails=0
  echo "== doctor"
  doctor_profile

  if [ -f "$STATE_FILE" ]; then
    echo "  ok      profile recorded: $(head -1 "$STATE_FILE")"
  else
    echo "  --      no profile recorded (fresh machine — run setup first)"
  fi

  if xcode-select -p >/dev/null 2>&1; then
    echo "  ok      Xcode command line tools"
  else
    echo "  FAIL    Xcode CLT missing — run: xcode-select --install"
    fails=$((fails + 1))
  fi

  if command -v brew >/dev/null 2>&1; then
    # brew doctor exits 1 on a warning; Homebrew's Intel one is no finding,
    # so a run that warns of nothing else is clean (sd:4943). Any other exit,
    # a timeout among them, is no answer.
    bd_rc=0
    bd_out=$(bound_step 600 brew doctor 2>&1) || bd_rc=$?
    if [ "$bd_rc" -eq 1 ] && printf '%s\n' "$bd_out" | grep -q '^Warning:'; then
      command -v st_drop_platform_warning >/dev/null 2>&1 || . "$ROOT/lib/brew_unlinked.sh"
      if bd_out=$(printf '%s\n' "$bd_out" | st_drop_platform_warning) \
          && ! printf '%s\n' "$bd_out" | grep -q '^Warning:'; then
        bd_rc=0
      fi
    fi
    if [ "$bd_rc" -eq 0 ]; then
      echo "  ok      brew doctor clean"
    else
      echo "  WARN    brew doctor has warnings — run: brew doctor"
    fi
  else
    echo "  FAIL    brew missing — https://brew.sh"
    fails=$((fails + 1))
  fi

  # The daemon only matters if this profile actually runs docker services.
  # Warning unconditionally made the check permanently true and unactionable on
  # a machine with no services and no Docker installed — uninstalling Docker
  # made it fire harder, which is the opposite of what a health check should do.
  #
  # Note every profile currently lists zero services, so the first branch is
  # dormant. It is written against the manifest rather than deleted so that
  # adding a service to a profile restores the check by itself.
  if [ -n "$(docker_services)" ]; then
    if docker info >/dev/null 2>&1; then
      echo "  ok      docker daemon running"
    else
      echo "  WARN    docker not running (this profile's services need it)"
    fi
  elif command -v docker >/dev/null 2>&1; then
    # Installed but unused here: still worth a line, since a stopped daemon on
    # a machine where docker is driven by hand is a real thing to notice.
    if docker info >/dev/null 2>&1; then
      echo "  ok      docker daemon running (no services in this profile)"
    else
      echo "  --      docker installed but not running (no services in this profile)"
    fi
  else
    echo "  --      docker not checked (not installed, no services in this profile)"
  fi
  doctor_telemetry

  if command -v fnm >/dev/null 2>&1; then
    echo "  ok      fnm ($(fnm current 2>/dev/null || echo no default node))"
  else
    echo "  WARN    fnm missing (the tooling stage installs node versions with it)"
  fi
  # Claude Code is the claude-code@latest cask on every profile (sd:4738).
  if command -v claude >/dev/null 2>&1; then
    echo "  ok      claude ($(command -v claude))"
  else
    echo "  WARN    claude missing — run: brew install --cask claude-code@latest"
  fi

  # Key material no stage installs: copied by hand, never through git.
  # The ssh identity may be spelled per machine, so MACHINE_SETUP_SSH_KEYS
  # lists the names (relative to ~) and any one of them counts.
  if [ -z "${MACHINE_SETUP_SSH_KEYS:-}" ]; then
    echo "  --      ssh identity key not checked (MACHINE_SETUP_SSH_KEYS not set)"
  else
    ssh_key=""
    for cand in $MACHINE_SETUP_SSH_KEYS; do
      if [ -e "$HOME/$cand" ]; then
        ssh_key="$HOME/$cand"
        break
      fi
    done
    if [ -n "$ssh_key" ]; then
      echo "  ok      $ssh_key (used by local-mac-utils)"
    else
      echo "  WARN    no ssh identity key (used by local-mac-utils; copy one of ~/$(echo "$MACHINE_SETUP_SSH_KEYS" | sed 's| | or ~/|g') by hand — never in git)"
    fi
  fi

  # See HARDEN_DIRS: agent and cloud CLIs drop credentials into these in the
  # clear, and every one of them is created 755.
  loose=""
  for d in $HARDEN_DIRS; do
    hp="$HOME/$d"
    [ -d "$hp" ] || continue
    mode=$(stat -f '%Lp' "$hp")
    [ "$mode" = "700" ] || loose="$loose ~/$d($mode)"
  done
  if [ -z "$loose" ]; then
    echo "  ok      credential dirs are 700 (no other local account can read them)"
  else
    echo "  WARN    world-readable credential dirs:$loose — run: machine-setup.sh update system --apply"
  fi

  aliases=$(missing_home_aliases)
  if [ -z "$aliases" ]; then
    echo "  ok      repo config symlinks resolve"
  else
    for alias_path in $aliases; do
      echo "  WARN    $alias_path missing — config symlinks that name it dangle; run: sudo ln -s $(basename "$HOME") $alias_path"
    done
  fi

  # The environment layer: exports every shell AND every LaunchAgent needs.
  # It lived in ~/.bash_profile, which only login shells read — launchd starts
  # jobs from launchd, so cron ran with none of it and any MCP server
  # authenticating by ${VAR} resolved empty. Split into ~/.config/shell/env.sh,
  # sourced by the profile and by local-cron-jobs/cron-jobs.sh.
  shell_env="$HOME/.config/shell/env.sh"
  if [ ! -f "$shell_env" ]; then
    echo "  WARN    ~/.config/shell/env.sh missing — cron jobs run without any"
    echo "          credential; see local-machine-setup/shell-env.example"
    ex=""
  else
    mode=$(stat -f '%Lp' "$shell_env")
    if [ "$mode" = "600" ]; then
      echo "  ok      ~/.config/shell/env.sh present (600)"
    else
      echo "  WARN    ~/.config/shell/env.sh is $mode, want 600 — run: chmod 600 $shell_env"
    fi
    # Names the example lists that this machine never sets. Names only: the
    # values are live credentials and doctor output gets pasted around.
    # The operator's own list in the config folder wins over the generic
    # one shipped here.
    ex="$CONFIG_DIR/shell-env.example"
    [ -f "$ex" ] || ex="$DIR/shell-env.example"
    if [ -f "$ex" ]; then
      unset_names=$(
        sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' "$ex" | sort -u \
        | while read -r n; do
            grep -qE "^[[:space:]]*export[[:space:]]+$n=" "$shell_env" || printf '%s ' "$n"
          done
      )
      if [ -z "$unset_names" ]; then
        echo "  ok      every variable in shell-env.example is set here"
      else
        echo "  --      not set on this machine: $unset_names"
      fi
      # And the other direction. The example is the only tracked record of
      # what a machine needs, so a variable added to env.sh by hand and never
      # written down here is invisible until a rebuild comes up short — one
      # API key was added on one machine and missing from the example for a
      # day. PATH is exported by env.sh on purpose and is not a
      # credential, so it is never expected in the manifest.
      #
      # Only names with a VALUE are matched. An `export FOO=` with nothing
      # after the `=` is the documented way to say "this machine has no
      # business holding FOO" — it carries no credential, so there is nothing
      # for the manifest to record and nothing to report. Reporting them
      # anyway is how doctor spent a day telling this machine to write down an
      # empty token that no code has ever read.
      unrecorded=$(
        grep -oE '^[[:space:]]*export[[:space:]]+[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]' "$shell_env" \
          | sed -E 's/.*export[[:space:]]+//; s/=.$//' | grep -v '^PATH$' | sort -u \
          | while read -r n; do
              grep -qE "^$n=" "$ex" || printf '%s ' "$n"
            done
      )
      if [ -z "$unrecorded" ]; then
        echo "  ok      every variable set here is recorded in shell-env.example"
      else
        echo "  WARN    set here but not in shell-env.example: $unrecorded"
        echo "          add the name (value change-me) so a rebuild gets it"
      fi
    fi
  fi

  # Neither file is ever captured, so a path baked in by hand on one machine
  # cannot be fixed by the repo — a stale bin folder under another account's
  # home sat on PATH here for months. Both are checked: the exports that carried those paths
  # moved to env.sh, so checking only the profile would now find nothing.
  # Report line numbers only: between them they hold ~40 live API keys and
  # doctor output gets pasted around.
  for envfile in "$HOME/.bash_profile" "$shell_env"; do
    [ -f "$envfile" ] || continue
    # -o keeps the match down to the account component, so a flagged line is
    # reported by number and never echoed. $USER and ${USER} are the fix being
    # asked for, Shared is not an account.
    foreign=$(grep -no "$USERS_ROOT"'/[^/"'"'"' ]*' "$envfile" \
      | grep -Ev ":$USERS_ROOT/($(id -un)|\\\$USER|\\\$\{USER\}|Shared)\$" \
      | cut -d: -f1 | sort -un | tr '\n' ' ')
    if [ -z "$foreign" ]; then
      echo "  ok      ~/${envfile#$HOME/} has no other account's home baked in"
    else
      echo "  WARN    ~/${envfile#$HOME/} line(s) $foreign reference a $USERS_ROOT path that is not $HOME — use \$HOME (edit by hand; never captured)"
    fi
  done

  # The same bug in a file that IS captured is worse: it ships to the other
  # machines. A tracked ~/.ssh/config once carried another account's home
  # twice, and tracked .gitconfig copies named a home that was not theirs. A
  # tracked dotfile should name no account at all — ~ and $HOME resolve per
  # machine, and a foreign home only resolves where the system stage
  # symlinks it.
  tracked_bad=""
  for tf in $(find "$DOTFILE_DIR" -type f 2>/dev/null | sort); do
    hits=$(grep -c "$USERS_ROOT"'/[^/"'"'"' ]*' "$tf" 2>/dev/null || true)
    [ "${hits:-0}" -gt 0 ] || continue
    case "$(grep -o "$USERS_ROOT"'/[^/"'"'"' ]*' "$tf" | sort -u)" in
      "$USERS_ROOT/Shared") continue ;;
    esac
    tracked_bad="$tracked_bad ${tf#"$DOTFILE_DIR"/}"
  done
  if [ -z "$tracked_bad" ]; then
    echo "  ok      tracked dotfiles name no account's home"
  else
    echo "  WARN    tracked dotfile(s) bake in a home:$tracked_bad — use ~ (these deploy to every machine on that profile)"
  fi

  # The MCP server set is a decision like any other, and the live configs are
  # untrackable (tokens inline). local-claude keeps a sanitized snapshot in the config folder; this
  # is the drift check for it. Output is server names only — claude.sh status
  # never prints a value.
  claude_sh="$ROOT/local-claude/claude.sh"
  if [ -x "$claude_sh" ]; then
    if mcp_out=$("$claude_sh" status 2>&1); then
      echo "  ok      MCP server set matches the local-claude snapshots"
    else
      echo "$mcp_out" | grep -E '^  (added|removed|changed|WARN|FAIL)' \
        | sed 's/^  /  WARN    MCP /'
      echo "          record it: local-claude/claude.sh capture --apply"
    fi
  fi

  # A failed or flagged job reaches Reports and Today without a channel
  # (sd:3454); notify.sh still serves one-off callers, so a machine without
  # one is a warning, not a failure. A topic left at change-me is no channel.
  notify_env=$(live_env local-notify)
  chans=""
  topic=$(sed -n 's/^[[:space:]]*NTFY_TOPIC=//p' "$notify_env" 2>/dev/null | tr -d '"')
  [ -z "$topic" ] && topic="${NTFY_TOPIC:-}"
  case "$topic" in ""|change-me*|xxx*) ;; *) chans="$chans ntfy" ;; esac
  # EMAIL_FROM only. EMAIL_TO used to be required here too, until the recipient
  # became a constant in notify.sh's send_email — a .env that omits it is now
  # the correct state, and demanding it would report the email channel as
  # unconfigured on a machine where it works. EMAIL_FROM stays because it names
  # the Google account authorized in google_workspace_mcp, which is genuinely
  # per-machine and cannot be baked into the script.
  if [ -f "$notify_env" ] &&
     grep -q '^[[:space:]]*EMAIL_FROM=..*' "$notify_env" 2>/dev/null; then
    chans="$chans email"
  fi
  if [ -n "$chans" ]; then
    echo "  ok      notification channels configured:$chans"
  else
    echo "  WARN    no notification channel configured — notify.sh can reach no one"
    echo "          set NTFY_TOPIC in $notify_env (see local-notify/README.md)"
  fi

  # One-off system state that no stage manages.
  if [ -e /var/db/useLS ]; then
    echo "  ok      /var/db/useLS (ssh agent uses launch services)"
  else
    echo "  WARN    /var/db/useLS missing — run: sudo touch /var/db/useLS"
  fi

  if [ -e "$TIMEOUT_SUDOERS" ]; then
    echo "  ok      sudo timestamp_timeout drop-in present"
  else
    echo "  WARN    $TIMEOUT_SUDOERS missing — run: machine-setup.sh update system --apply"
  fi
  doctor_unattended_sudo
  if command -v defaults >/dev/null 2>&1 && ! appstore_autoupdate_off; then
    echo "  WARN    App Store auto-update on — run: machine-setup.sh update macos --apply"
  fi

  fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if [ -x "$fw" ]; then
    if "$fw" --getglobalstate 2>/dev/null | grep -q "enabled"; then
      echo "  ok      application firewall enabled"
    else
      echo "  WARN    application firewall OFF — System Settings > Network > Firewall"
    fi
    if "$fw" --getstealthmode 2>/dev/null | grep -q "on"; then
      echo "  ok      firewall stealth mode on"
    else
      echo "  WARN    firewall stealth mode off"
    fi
  fi

  # Two bugs lived in one line here.
  #
  # The pattern was */homebrew/*bash, which only ever matches the Apple Silicon
  # prefix — brew's bash on an Intel machine is /usr/local/bin/bash, so that
  # machine was told to chsh to a shell it already could not satisfy, and the
  # warning would have survived the switch. Both prefixes are matched now.
  #
  # brew bash is what this repo converges on — the `shell` stage installs it,
  # adds it to /etc/shells and chsh's to it. So that is the ok case, and a
  # machine not yet on it should run: update shell --apply.
  #
  # zsh is nevertheless not a finding by itself. The reason for the old advice
  # was that the environment — PATH extras, ~40 exported keys — lived in
  # ~/.bash_profile, which only a bash login shell reads; that set moved to
  # ~/.config/shell/env.sh and ~/.zshenv loads it, so a zsh login shell reaches
  # the same environment. A machine mid-conversion, or one deliberately left on
  # zsh, is working — warning about it would report a machine that is fine.
  #
  # What is worth a warning is a login shell that cannot reach the credential
  # layer at all, which is the case the old check could not express: it passed
  # any */homebrew/*bash and warned about everything else, so a zsh with no
  # env.sh in ~/.zshenv — every credential invisible — read the same as a
  # correctly configured one.
  shell=$(dscl . -read "$DS_USERS/$(id -un)" UserShell 2>/dev/null | awk '{print $2}')
  case "$shell" in
    /opt/homebrew/bin/bash|/usr/local/bin/bash)
      echo "  ok      login shell is brew bash ($shell)" ;;
    */zsh)
      if grep -q 'config/shell/env.sh' "$HOME/.zshenv" 2>/dev/null; then
        echo "  ok      login shell is zsh, and ~/.zshenv loads the credential layer"
      else
        echo "  WARN    login shell is $shell but ~/.zshenv does not load ~/.config/shell/env.sh — every credential in it is invisible to anything started from a terminal"
      fi ;;
    *) echo "  WARN    login shell is $shell — expected brew bash, or a zsh whose ~/.zshenv loads ~/.config/shell/env.sh" ;;
  esac

  if command -v fnm >/dev/null 2>&1; then
    for v in $(node_versions); do
      if fnm ls 2>/dev/null | grep -q "v$v\."; then
        echo "  ok      fnm node $v installed"
      else
        echo "  WARN    fnm node $v missing — run: fnm install $v"
      fi
    done
    dn_have=$(fnm ls 2>/dev/null || :)
    node_pins 2>/dev/null | while read -r pv pr; do
      [ -n "$pv" ] || continue
      if node_pin_have "$dn_have" "$pv"; then
        echo "  ok      fnm node $pv installed, pinned by $pr/.node-version"
      else
        echo "  WARN    fnm node $pv missing, pinned by $pr/.node-version — run: fnm install $pv"
      fi
    done
  fi

  if command -v rtk >/dev/null 2>&1; then
    if grep -q rtk "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      rtk hook wired into ~/.claude/settings.json"
    else
      echo "  WARN    rtk installed but hook not wired — run: rtk init -g"
    fi
  fi

  if defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null | grep -q 1; then
    pf=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || :)
    if [ -f "$pf/com.googlecode.iterm2.plist" ]; then
      echo "  ok      iTerm2 loads prefs from custom folder ($pf)"
    else
      echo "  WARN    iTerm2 points at $pf but no com.googlecode.iterm2.plist is there"
    fi
  else
    # Whether prefs follow a synced folder is a per-machine decision recorded in
    # <profile>.iterm2, so reading it needs the profile — which doctor only
    # loads further down. Resolve it here, under the same guard, so a fresh
    # machine with no profile still just warns.
    if [ -f "$STATE_FILE" ] || [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
      load_profile
    fi
    if [ -n "${PROFILE:-}" ] && [ -z "$(manifest iterm2 | head -1)" ]; then
      # No folder in the profile is a decision, not a gap — the iterm2 stage
      # says the same thing and returns 0. Warning here contradicted it.
      echo "  ok      iTerm2 prefs stay local (no folder in the $PROFILE profile)"
    else
      echo "  WARN    iTerm2 not loading prefs from a custom folder — run: machine-setup.sh update iterm2 --apply"
    fi
  fi

  # Launchd state of everything the profile says should be running.
  if [ -f "$STATE_FILE" ] || [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    load_profile
    uid=$(id -u)
    labels=$(manifest agent)
    # The cron stage's list: the profile's jobs and this host's. Doctor
    # read the profile alone (sd:3548).
    if ! dr_host=$(host_cron_jobs); then
      echo "  WARN    cannot list this host's cron jobs (cron-jobs/jobs/<host>/); only the profile's are checked"
      dr_host=
    fi
    hub_ask
    jobs=$( { manifest cron; repo_cron_jobs; printf '%s\n' "$dr_host"; role_cron_jobs; } | awk 'NF && !seen[$0]++')
    jobs=$( { printf '%s\n' "$jobs"; runner_cron_jobs "$jobs"; } | awk 'NF && !seen[$0]++')
    # The cron stage installs no held runner (runner_hold): not loaded is
    # the wanted state there, not a warning (sd:14017). Its DIFFERS lines
    # are the cron stage's to print.
    seed_dir=$(cron_jobs_dir 2>/dev/null) || seed_dir=""
    runner_hold "$jobs" >/dev/null
    jobs=$(printf '%s\n' "$jobs" | awk -v p="$LABEL_PREFIX.cron." 'NF { print p $0 }')
    for label in $labels $jobs; do
      # The cron and agents stages' guard: a satellite never loads these, so
      # not loaded is the wanted state, not a warning (sd:4797).
      if sd_hub_only "$label" && is_satellite && ! hub_holder; then
        echo "  SKIP    $label — hub only, and this machine is a satellite"
      elif printf '%s\n' $held_runners | grep -qxF -- "${label#"$LABEL_PREFIX.cron."}"; then
        echo "  SKIP    $label — held: a step keeps its own calendar (update cron names it)"
      # The cron stage leaves it off, and the runner skips its tick.
      elif [ "$label" = "$LABEL_PREFIX.cron.build-dispatch" ] && ! plain_hub && ! hub_holder &&
          ! dispatch_pack_held; then
        echo "  SKIP    $label — $(dispatch_pack_why)"
      elif launchctl print "gui/$uid/$label" >/dev/null 2>&1; then
        echo "  ok      loaded: $label"
      else
        echo "  WARN    not loaded: $label"
      fi
    done
  fi

  # The database, the dashboard's front door and the
  # installed library versions. Loaded-or-not for the agents is above;
  # this is whether what they run against is sound.
  doctor_sd

  echo
  echo "  folders without a filled .env (.env.example present, .env absent):"
  miss=0
  for d in "$ROOT"/*/; do
    [ -f "$d/.env.example" ] || continue
    if [ ! -f "$(live_env "$(basename "$d")")" ]; then
      echo "    --      $(basename "$d")/.env  (copy .env.example to $SYSTEM_TOOLS_CONFIG/$(basename "$d" | sed 's/^local-//')/.env if exported env or defaults are not enough)"
      miss=$((miss + 1))
    fi
  done
  [ "$miss" -eq 0 ] && echo "    none — every .env.example has its .env"

  # Presence is not configuration. A .env copied from the example and never
  # filled in reads as done to the check above, then fails at runtime with a
  # 401 or a DNS error far from the cause — which is exactly how one tool's
  # .env once sat holding all-zero UUIDs.
  #
  # MACHINE_SETUP_PLACEHOLDER_EXPECTED exempts a folder, deliberately, when
  # its .env names things that exist only on another account: on this machine
  # there is nothing real to put there and never will be, so the warning could
  # not be actioned and could not clear. Exempt a folder only when the same
  # two things are true: the placeholders are correct for this machine, and
  # the tool rejects placeholder values at startup, naming the variable, so
  # something fails loudly if they are ever actually used.
  echo
  echo "  .env files still holding placeholder values:"
  ph=0
  for d in "$ROOT"/*/; do
    denv=$(live_env "$(basename "$d")")
    [ -f "$denv" ] || continue
    case " $PLACEHOLDER_EXPECTED " in *" $(basename "$d") "*) continue ;; esac
    n=$(env_placeholders "$denv")
    if [ "$n" -gt 0 ]; then
      tot=$(grep -cE '^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=' "$denv" 2>/dev/null || true)
      echo "    WARN    $(basename "$d")/.env — $n of ${tot:-?} value(s) still placeholder"
      ph=$((ph + 1))
    fi
  done
  [ "$ph" -eq 0 ] && echo "    none — every .env that exists has real values"

  echo
  if [ "$fails" -gt 0 ]; then
    echo "  $fails hard failure(s)"
    exit 1
  fi
  echo "  no hard failures"
}

# Every brew, mas, curl and remote git call runs bounded (sd:2660, sd:3536):
# it logs the step as it starts and stops it after SECONDS, or after
# MACHINE_SETUP_STEP_TIMEOUT seconds when that is set. A call that hangs then
# names itself in the log and ends, where it used to run until the job's limit
# killed the whole job. A call to change the machine goes through `run
# bound_step N ...` or run_step, which keep the dry run; a read calls
# bound_step itself. A run from a terminal is not bounded (ATTENDED above).
# lib/bounded.sh is sourced on first use, not at the top:
# suites run copies of this script with only lib/config.sh beside them.
bound_step() { # seconds, command...
  _step_seconds=${MACHINE_SETUP_STEP_TIMEOUT:-$1}
  shift
  if [ "$ATTENDED" -eq 1 ]; then "$@" </dev/null; return; fi
  command -v st_step >/dev/null 2>&1 || . "$ROOT/lib/bounded.sh"
  # shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
  (ST_STEP_FD3=1; st_step "$_step_seconds" "$@" </dev/null 3>&4)
}

# bound_step for the upgrade sweep, which prints its own dry run.
run_step() { # seconds, command...
  if [ "$APPLY" -eq 1 ]; then
    bound_step "$@"
  else
    shift
    printf '  [dry-run] %s\n' "$*"
  fi
}

# The cask claude, and each file in the codex cask's bin/, keeps no
# Gatekeeper quarantine that a launchd job would wait on, cleared only when
# its checks pass: lib/claude_quarantine.sh (sd:4787, sd:7095), which the
# cron runner runs for claude too (sd:4815). Sourced on first use like
# lib/bounded.sh. A check runs bounded and the clear keeps the dry run.
cq_check() { bound_step "$@"; }
cq_clear() { try_run xattr -d com.apple.quarantine "$1"; }
claude_quarantine() {
  # shellcheck source=/dev/null
  command -v st_claude_quarantine >/dev/null 2>&1 || . "$ROOT/lib/claude_quarantine.sh"
  st_claude_quarantine "$(command -v claude 2>/dev/null)"
}
codex_quarantine() {
  # shellcheck source=/dev/null
  command -v st_codex_quarantine >/dev/null 2>&1 || . "$ROOT/lib/claude_quarantine.sh"
  st_codex_quarantine "$(command -v codex 2>/dev/null)"
}

# An upgrade step: run_step, and a failure adds NAME to $failed. A cask with a
# pkg installer, and mas, call sudo; an unattended run has no terminal for its
# password, so the step fails with sudo's own refusal. That step is deferred
# like sudo_run's, not failed, and the report names what to run in a terminal
# (sd:5046). Any other failure, and a step stopped at its bound, stays failed.
# A failure that prints an `Error:` line sudo did not cause, such as a formula
# whose build fails, is also recorded in BUILD_FAILED as `kind line`: the
# report names that line, not sudo, for what the step left (sd:7056). A step
# can hold both.
# The bound of a sweep step that may build from source: 6 h, twice the one
# run measured, `brew install node` on an Intel Mac with no bottles: 3h00m,
# llvm 1h31m of it (sd:7103). The brew stage builds nothing from source.
SOURCE_BUILD_BOUND=21600
# One App Store app's upgrade, as maintenance.sh's per-app bound (sd:7188):
# enough for an Xcode-sized download.
MAS_APP_BOUND=600
SUDO_REFUSED='sudo: a terminal is required|sudo: a password is required|sudo: no tty present'
BUILD_FAILED=""

# build_error FILE...: the first `Error:` line that does not name sudo, with
# the line after it when it ends in a colon; empty when there is none.
build_error() {
  cat "$@" | awk '
    /^Error:/ && tolower($0) !~ /sudo/ && !n { n = 1; line = $0; want = ($0 ~ /:$/); next }
    want { sub(/^[ \t]+/, ""); if ($0 != "") { line = line " " $0; want = 0 } }
    END { print line }'
}

# build_failure KIND: the error line a step of that kind recorded, or nothing.
build_failure() {
  printf '%s' "$BUILD_FAILED" | sed -n "s/^$1 //p" | head -n 1
}

sweep_step() { # name, seconds, command...
  ss_name=$1; shift
  if [ "$ATTENDED" -eq 1 ]; then
    run_step "$@" || failed="$failed, $ss_name"
    return 0
  fi
  ss_out=$(mktemp)
  ss_rc=0
  run_step "$@" > "$ss_out.1" 2> "$ss_out.2" || ss_rc=$?
  cat "$ss_out.1"; cat "$ss_out.2" >&2
  # The command without its bound: matched on the bound, every error was a
  # formula's (sd:7071).
  shift
  ss_err=
  if [ "$ss_rc" -ne 0 ] && [ "$ss_rc" -ne 124 ]; then
    ss_err=$(build_error "$ss_out.1" "$ss_out.2")
  fi
  if [ -n "$ss_err" ]; then
    case "$*" in
      mas\ *|sudo\ -A\ */mas\ *) ss_kind=mas ;;
      brew\ upgrade\ --cask*) ss_kind=cask ;;
      *) ss_kind=formula ;;
    esac
    BUILD_FAILED="$BUILD_FAILED$ss_kind $ss_err
"
    failed="$failed, $ss_name"
  fi
  if [ "$ss_rc" -ne 0 ] && [ "$ss_rc" -ne 124 ] && cat "$ss_out.1" "$ss_out.2" | grep -Eq "$SUDO_REFUSED"; then
    DEFERRED="$DEFERRED    $*
"
    # printf, as in sudo_run: echo here would read a backslash in the
    # command as an escape (sd:8609 review).
    printf '  DEFER   needs sudo: %s\n' "$*"
  elif [ "$ss_rc" -ne 0 ] && [ -z "$ss_err" ]; then
    failed="$failed, $ss_name"
  fi
  rm -f "$ss_out" "$ss_out.1" "$ss_out.2"
}

# 0 when the login Keychain holds SUDO_KEYCHAIN, 1 when it does not, 2 when
# `security` gave no answer (its code in sk_rc): a failed probe is no "no".
# It reads the item's attributes, never its password.
sudo_keychain_item() {
  sk_rc=0
  bound_step 30 "$SECURITY" find-generic-password -a "$(id -un)" -s "$SUDO_KEYCHAIN" \
    > /dev/null 2>&1 < /dev/null || sk_rc=$?
  case $sk_rc in
    0) return 0 ;;
    44) return 1 ;;  # errSecItemNotFound
    *) return 2 ;;
  esac
}

# 0 when sudo can read its password through sudo-askpass.sh (sd:6312): an
# --apply run with no terminal, and the Keychain item holds the password.
# The item is probed once a run; ASKPASS_READY keeps the answer.
askpass_ready() {
  [ "$APPLY" -eq 1 ] && [ "$ATTENDED" -eq 0 ] || return 1
  if [ -z "$ASKPASS_READY" ]; then
    if sudo_keychain_item; then
      ASKPASS_READY=yes
    else
      ASKPASS_READY=no
      echo "  --      no askpass: Keychain item $SUDO_KEYCHAIN not read (security exit $sk_rc)"
    fi
  fi
  [ "$ASKPASS_READY" = yes ]
}

# The casks that need sudo and that brew calls outdated, upgraded with
# SUDO_ASKPASS set to sudo-askpass.sh (sd:6312): an unattended run has no
# terminal for sudo's password, and the Keychain item holds it. Only on a
# run with no terminal; without the item, the greedy sweep after it defers
# them for sudo, as before. sudo_casks names them (sd:6927).
askpass_upgrade() {
  askpass_ready || return 0
  if ! au_want=$(sudo_casks); then
    failed="$failed, brew cask info"
    return 0
  fi
  [ -n "$au_want" ] || return 0
  if ! au_out=$(bound_step 300 brew outdated --cask --greedy --quiet 2>/dev/null); then
    failed="$failed, brew cask list"
    return 0
  fi
  au_casks=$(printf '%s\n' "$au_out" | drop_brew_skipped | awk -v want="$au_want" '
      BEGIN { n = split(want, w, " "); for (i = 1; i <= n; i++) ok[w[i]] = 1 }
      { name = $1; sub(/.*\//, "", name); if (name in ok) print name }' | tr '\n' ' ' | sed 's/ $//')
  [ -n "$au_casks" ] || return 0
  SUDO_ASKPASS="$DIR/sudo-askpass.sh"
  export SUDO_ASKPASS
  # shellcheck disable=SC2086 # one word per cask name
  sweep_step "brew upgrade --cask (askpass)" 1800 brew upgrade --cask --greedy $au_casks
  unset SUDO_ASKPASS
}

# sudo_casks: the installed casks whose upgrade calls sudo, space-separated
# (sd:6927): a pkg installer, an uninstall that runs pkgutil or unloads a
# kext, any uninstall delete, which brew always runs under sudo (sdm's
# socket in its own app, sd:8101), or an artifact target or uninstall rmdir
# outside the brew prefix, $HOME and /Applications, such as docker-desktop's
# /usr/local/bin on Apple silicon and dropbox's /Library/DropboxHelperTools
# (sd:7248). A zap runs only on `brew uninstall --zap`. Plus the optional
# MACHINE_SETUP_SUDO_CASKS, for a cask the rule misses. Exit 1 when brew
# info does not answer.
sudo_casks() {
  sc_prefix=$(bound_step 60 brew --prefix 2>/dev/null) || return 1
  sc_info=$(bound_step 300 brew info --json=v2 --installed --cask 2>/dev/null) || return 1
  printf '%s' "$sc_info" | python3 -c '
import json, sys
extra = sys.argv[1].split() if sys.argv[1] != "change-me" else []
roots = [r.rstrip("/") + "/" for r in sys.argv[2:] if r]
def outside(path):
    return isinstance(path, str) and path.startswith("/") and not any(path.startswith(r) for r in roots)
def needs_sudo(artifacts):
    for a in artifacts:
        if not isinstance(a, dict):
            continue
        if "pkg" in a:
            return True
        for u in a.get("uninstall", []):
            if not isinstance(u, dict):
                continue
            if "pkgutil" in u or "kext" in u or u.get("delete"):
                return True
            paths = u.get("rmdir", [])
            if any(outside(p) for p in ([paths] if isinstance(paths, str) else paths)):
                return True
        if outside(a.get("target")):
            return True
    return False
casks = [c["token"] for c in json.load(sys.stdin).get("casks", []) if needs_sudo(c.get("artifacts", []))]
print(" ".join(casks + [c for c in extra if c not in casks]))' \
    "${MACHINE_SETUP_SUDO_CASKS:-}" "$sc_prefix" "$HOME" /Applications
}

# Whether $ds_list, sudo's listing of this user's rules, allows command $1
# with no password: a rule line that ends in "NOPASSWD: $1".
ds_allows() {
  printf '%s\n' "$ds_list" | awk -v want="NOPASSWD: $1" '{ sub(/[ \t]+$/, "") }
    substr($0, length($0) - length(want) + 1) == want { found = 1 } END { exit !found }'
}

# Doctor's lines for unattended sudo (sd:6312), on each machine: the operator
# makes the Keychain item and installs the repair drop-in there. A missing one
# is a finding naming that step, not a failure.
doctor_unattended_sudo() {
  if sudo_keychain_item; then
    echo "  ok      Keychain item $SUDO_KEYCHAIN (sudo askpass)"
  elif [ "$sk_rc" -eq 44 ]; then
    echo "  WARN    no Keychain item $SUDO_KEYCHAIN — run in a terminal: security add-generic-password -a \"\$(id -un)\" -s $SUDO_KEYCHAIN -T /usr/bin/security -w"
  else
    echo "  WARN    Keychain item $SUDO_KEYCHAIN unknown: security exited $sk_rc"
  fi
  if [ ! -e "$REPAIRS_SUDOERS" ]; then
    # The whole command, as the Keychain line above prints its own (sd:8607):
    # the two substitutions stay unexpanded, so the operator's own shell fills
    # in this machine's account and brew prefix. visudo -cf checks the file
    # before install puts it where sudo reads it.
    ds_tmp=/tmp/machine-setup-repairs
    echo "  WARN    no repair sudoers drop-in at $REPAIRS_SUDOERS — run in a terminal: sed -e \"s/change-me/\$(id -un)/\" -e \"s|HOMEBREW_PREFIX|\$(brew --prefix)|\" $DIR/machine-setup-repairs.sudoers.example > $ds_tmp && sudo visudo -cf $ds_tmp && sudo install -m 440 -o root -g wheel $ds_tmp $REPAIRS_SUDOERS"
    return 0
  fi
  # sudo lists the user's rules; `sudo -n -l <command>` passes any command
  # that (ALL) ALL allows, password or not, so the listing is read instead.
  # -n: doctor never prompts.
  ds_rc=0
  ds_list=$(bound_step 30 sudo -n -l 2>/dev/null) || ds_rc=$?
  if [ "$ds_rc" -ne 0 ]; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS unknown: sudo -n -l exited $ds_rc"
    return 0
  fi
  # local-fseventsd's TERM (sd:8579): a drop-in installed before it has no
  # such line, and the hourly repair then asks for a password (sd:8598).
  # The line names no brew path, so it needs no brew --prefix.
  ds_term="/usr/bin/pkill -TERM -x fseventsd"
  if ds_allows "$ds_term"; then
    echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS allows $ds_term"
  else
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS does not allow $ds_term without a password — add its line from $DIR/machine-setup-repairs.sudoers.example: sudo visudo -f $REPAIRS_SUDOERS"
  fi
  # The brew stage restarts tailscaled through launchd, under whichever
  # brew label runs it, so both lines name no brew path (sd:13549). The
  # old root brew restart left root-owned files in the keg; the stage
  # falls back to it only while the kickstart line is missing.
  ds_kicks="/bin/launchctl kickstart -k system/sh.brew.tailscale
/bin/launchctl kickstart -k system/homebrew.mxcl.tailscale"
  if printf '%s\n' "$ds_list" | grep -qF "services restart tailscale"; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS allows brew services restart tailscale, a root brew the restart takes only while no kickstart line is there — drop that line once both are: sudo visudo -f $REPAIRS_SUDOERS"
  fi
  if tailscale_runs_app; then
    # The app's daemon is no brew service: the lines repair nothing here
    # (sd:6475), so their absence is ok and their presence dead lines.
    ds_dead=$(printf '%s\n' "$ds_kicks" | while IFS= read -r ds_k; do
      if ds_allows "$ds_k"; then printf '%s, ' "$ds_k"; fi; done)
    if [ -n "$ds_dead" ]; then
      echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS allows ${ds_dead%, }, dead with the tailscale-app cask — drop that line: sudo visudo -f $REPAIRS_SUDOERS"
    else
      echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS (tailscale-app: no restart line)"
    fi
    return 0
  fi
  ds_missing=$(printf '%s\n' "$ds_kicks" | while IFS= read -r ds_k; do
    if ! ds_allows "$ds_k"; then printf '%s, ' "$ds_k"; fi; done)
  if [ -n "$ds_missing" ]; then
    echo "  WARN    repair sudoers drop-in $REPAIRS_SUDOERS does not allow ${ds_missing%, } without a password — add its lines from $DIR/machine-setup-repairs.sudoers.example: sudo visudo -f $REPAIRS_SUDOERS"
  else
    echo "  ok      repair sudoers drop-in $REPAIRS_SUDOERS"
  fi
}

# Rust comes from rustup alone. Brew upgrades rustup itself, so no
# self-update; nothing else moved the stable toolchain (sd:7230). No outdated
# list tracks it, so upgrade-report calls it in a quiet week too.
rustup_sweep() {
  if command -v rustup >/dev/null 2>&1; then
    sweep_step "rustup update stable" 600 rustup update stable --no-self-update
  fi
}

# `sudo brew services start|restart tailscale` leaves root-owned files in
# its keg, and brew, which refuses to run as root, cannot remove them: the
# cleanup failed every week (sd:8241). Upgrades and installs clean up too,
# and the brew stage restarts tailscaled (sd:9282). Keeps the operator's
# own list, and adds tailscale once.
# ponytail: old tailscale kegs stay; remove them by hand with sudo.
brew_keeps_tailscale() {
  case ",${HOMEBREW_NO_CLEANUP_FORMULAE:-}," in
    *,tailscale,*) ;;
    *) HOMEBREW_NO_CLEANUP_FORMULAE="${HOMEBREW_NO_CLEANUP_FORMULAE:+$HOMEBREW_NO_CLEANUP_FORMULAE,}tailscale"
       export HOMEBREW_NO_CLEANUP_FORMULAE ;;
  esac
  echo "  SKIP    brew cleanup of tailscale: sudo brew services leaves root-owned files"
}

# Maintenance sweep: refresh what is already installed. Dry run by default
# like every other mutating verb. A step that fails or times out does not stop
# the sweep; the steps after it still run, and the sweep exits 1 naming it.
# A step that needs sudo is deferred, not failed (sweep_step).
cmd_upgrade() {
  echo "upgrade : brew, App Store and .release maintenance sweep"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo
  failed=""
  ASKPASS_READY=""
  if command -v brew >/dev/null 2>&1; then
    brew_keeps_tailscale
    run_step 600 brew update || failed="$failed, brew update"
    # The brew stage's unpin (sd:6433) first: the weekly sweep can run
    # before the nightly update --apply, and a stale python pin fails
    # `brew upgrade` on a dependent that needs a newer one (sd:6448).
    if pins=$(stale_pins); then
      for f in $pins; do
        echo "  DIFFERS $f pinned"
        run_step 300 brew unpin "$f" || failed="$failed, brew unpin $f"
      done
    else
      failed="$failed, brew pin list"
    fi
    # Formulae only: bare `brew upgrade` takes casks too, with no askpass and
    # past BREW_SKIPPED_CASKS, and failed the step on them (sd:8101).
    sweep_step "brew upgrade" "$SOURCE_BUILD_BOUND" brew upgrade --formula
    tailscale_daemon_match || failed="$failed, tailscaled"
    # The profile's missing formulae: the brew stage leaves one that needs a
    # source build to this sweep (sd:7103).
    fw=$(formula_wants) || failed="$failed, brew formula list"
    # shellcheck disable=SC2086 # one word per formula name
    [ -z "$fw" ] || sweep_step "brew install" "$SOURCE_BUILD_BOUND" brew install $fw
    python_firewall || failed="$failed, python firewall"
    # --greedy takes casks with `auto_updates true` too, whose own updaters
    # stage_macos turns off where the app holds a TCC grant (sd:3062). It
    # moves Claude Code too, the claude-code@latest cask, whose own updater
    # the settings baseline turns off (sd:3033, sd:4738).
    # The cask names are listed, not left to brew, so that
    # BREW_SKIPPED_CASKS stay out of the sweep (sd:7058).
    askpass_upgrade
    if cu_out=$(bound_step 300 brew outdated --cask --greedy --quiet 2>/dev/null); then
      cu_casks=$(printf '%s\n' "$cu_out" | drop_brew_skipped | tr '\n' ' ' | sed 's/ $//')
      # shellcheck disable=SC2086 # one word per cask name
      [ -z "$cu_casks" ] || sweep_step "brew upgrade --cask --greedy" 1800 brew upgrade --cask --greedy $cu_casks
    else
      failed="$failed, brew cask list"
    fi
    claude_quarantine || failed="$failed, claude quarantine"
    codex_quarantine || failed="$failed, codex quarantine"
    if mark_profile_formulae; then
      run_step 600 brew cleanup --prune=all || failed="$failed, brew cleanup"
    else
      failed="$failed, brew tab"
      echo "  SKIP    brew cleanup: a profile formula is not marked installed on request"
    fi
  else
    echo "  brew MISSING — https://brew.sh"
  fi
  if command -v mas >/dev/null 2>&1; then
    # One bounded call per app, by id (sd:7199): in one call for all, an
    # update storedownloadd never finishes held every other app behind it
    # until the bound (sd:7188). A line with no id is skipped, as `mas
    # upgrade` with no id takes every app at once.
    # Each upgrade needs root; mas asks sudo itself, which has no terminal
    # in an unattended run. With the askpass item, each runs as root
    # through sudo -A instead (sd:7248); without it, sweep_step defers it.
    if mas_list=$(bound_step 300 mas outdated 2>/dev/null); then
      mas_ids=$(printf '%s\n' "$mas_list" | awk '$1 ~ /^[0-9]+$/ { print $1 }')
      mas_path=
      if [ -n "$mas_ids" ] && askpass_ready; then
        mas_path=$(command -v mas)
        SUDO_ASKPASS="$DIR/sudo-askpass.sh"
        export SUDO_ASKPASS
      fi
      # A running app makes the installer ask, and no one answers in an
      # unattended run (sd:7330): lib/mas_app.sh quits one the operator
      # listed in MAS_QUIT_APP_IDS first and opens it again after. A dry
      # run quits nothing.
      command -v st_bounded >/dev/null 2>&1 || . "$ROOT/lib/bounded.sh"
      command -v st_mas_quit >/dev/null 2>&1 || . "$ROOT/lib/mas_app.sh"
      mas_bad=$(st_mas_bad_ids)
      if [ -n "$mas_bad" ]; then
        printf '%s\n' "$mas_bad" | sed 's/^/  FAILED  MAS_QUIT_APP_IDS in shared.env: not an App Store id: /'
        failed="$failed, MAS_QUIT_APP_IDS"
      fi
      for mas_id in $mas_ids; do
        mas_name=$(printf '%s\n' "$mas_list" | awk -v id="$mas_id" '$1 == id { print; exit }' |
          sed -e 's/^ *[0-9]* *//' -e 's/ *([^()]*)$//')
        quit_rc=0
        [ "$APPLY" -ne 1 ] || st_mas_quit "$APPLICATIONS_DIR" "$mas_id" "$mas_name" || quit_rc=$?
        if [ "$quit_rc" -eq 1 ]; then
          echo "  FAILED  $mas_name did not quit within ${ST_MAS_QUIT_WAIT:-15} s; mas upgrade $mas_id skipped"
          failed="$failed, mas upgrade $mas_id ($mas_name did not quit)"
        elif [ "$quit_rc" -ne 0 ]; then
          # Not listed: a TERM can lose its unsaved state.
          echo "  FAILED  $mas_name is running; quit it and the next run upgrades it"
          failed="$failed, mas upgrade $mas_id ($mas_name is running)"
        elif [ -n "$mas_path" ]; then
          sweep_step "mas upgrade $mas_id (askpass)" "$MAS_APP_BOUND" sudo -A "$mas_path" upgrade "$mas_id"
        else
          sweep_step "mas upgrade $mas_id" "$MAS_APP_BOUND" mas upgrade "$mas_id"
        fi
        if ! st_mas_reopen; then
          echo "  FAILED  $mas_name not reopened after its upgrade"
          failed="$failed, reopen $mas_name"
        fi
      done
      unset SUDO_ASKPASS
    else
      failed="$failed, mas outdated"
    fi
  else
    echo "  mas MISSING (brew install mas)"
  fi
  rustup_sweep
  release_sweep
  echo
  report_deferred upgrade
  echo "  afterwards: $(basename "$0") status   # drift check"
  if [ -n "$failed" ]; then
    echo "  failed steps: ${failed#, }"
    return 1
  fi
}

# outdated_lists before|after: what brew and mas call outdated, one sorted
# file per kind under $tmp. Each query is a bounded step; one that fails or
# times out leaves its file empty and names its kind in unknown.<when>: an
# unknown list is not "nothing outdated" (sd:3536). Casks are asked with
# --greedy, as cmd_upgrade upgrades them, so a self-updating cask is in both.
outdated_lists() {
  : > "$tmp/unknown.$1"
  run_step 300 brew outdated --formula --quiet > "$tmp/raw" 2>/dev/null || echo formula >> "$tmp/unknown.$1"
  sort "$tmp/raw" > "$tmp/formula.$1"
  run_step 300 brew outdated --cask --greedy --quiet > "$tmp/raw" 2>/dev/null || echo cask >> "$tmp/unknown.$1"
  drop_brew_skipped < "$tmp/raw" | sort > "$tmp/cask.$1"
  : > "$tmp/mas.$1"
  if command -v mas >/dev/null 2>&1; then
    run_step 300 mas outdated > "$tmp/raw" 2>/dev/null || echo mas >> "$tmp/unknown.$1"
    # mas pads its columns to the longest name listed: a line changes when
    # another app leaves the list, so compare the trimmed line (sd:7199).
    sed -e 's/^ *//' -e 's/  */ /g' "$tmp/raw" | sort > "$tmp/mas.$1"
  fi
  # The .release entries whose latest tag is not the one installed (sd:4853).
  release_outdated > "$tmp/raw" || echo release >> "$tmp/unknown.$1"
  awk '$2 != "unknown" { print $1 }' "$tmp/raw" | sort > "$tmp/release.$1"
}

# sudo_kind formula|cask|mas: true when the sweep deferred that kind's upgrade
# for sudo (sweep_step); its leftovers are then commands to run in a terminal.
sudo_kind() {
  case $1 in
    formula) printf '%s' "$DEFERRED" | grep -q '^    brew upgrade --formula$' ;;
    cask) printf '%s' "$DEFERRED" | grep -q '^    brew upgrade --cask' ;;
    mas) printf '%s' "$DEFERRED" | grep -q '^    mas upgrade' ;;
    *) return 1 ;;
  esac
}

# sudo_commands formula|cask|mas: each leftover of that kind as the command
# that upgrades it. A `mas outdated` line is `<id> <name> (<versions>)`.
sudo_commands() {
  case $1 in
    formula) sed 's/^/brew upgrade /' "$tmp/formula.after" ;;
    cask) sed 's/^/brew upgrade --cask /' "$tmp/cask.after" ;;
    mas) awk '{ id = $1; $1 = ""; sub(/^ /, "")
                if (id ~ /^[0-9]+$/) print "mas upgrade " id "  # " $0; else print "mas upgrade  # " id " " $0 }' "$tmp/mas.after" ;;
  esac
}

# grant_paths before|after: the paths whose change drops a macOS grant, one
# file per kind under $tmp. The claude-code@latest cask links `claude` on PATH
# to a versioned Caskroom binary, and `brew upgrade python` moves the Cellar
# path (.claude/rules/macos-tcc.md).
grant_paths() {
  readlink "$(command -v claude 2>/dev/null)" > "$tmp/claude.$1" 2>/dev/null || :
  : > "$tmp/python.$1"
  if command -v brew >/dev/null 2>&1; then
    _cellar=$(bound_step 60 brew --cellar 2>/dev/null) || _cellar=""
    if [ -n "$_cellar" ]; then
      ls -d "$_cellar"/python@*/* 2>/dev/null | sort > "$tmp/python.$1" || :
    fi
  fi
}

# The AI-app inventory, captured after the upgrades and before the grants
# probe, in both paths: this run holds the only capture (sd:3062). Writes
# $tmp/inventory, the mail's section, and returns capture's code; the
# caller reports a failure and goes on to the probe.
inventory_capture() {
  i_rc=0
  run_step 600 sh "$ROOT/local-ai-apps/ai-apps.sh" capture > "$tmp/inventory.out" 2>&1 || i_rc=$?
  {
    if [ "$i_rc" -eq 0 ]; then
      printf '\nai-apps inventory:\n'
    else
      printf '\nai-apps inventory capture FAILED (exit %s); the inventory was not rewritten:\n' "$i_rc"
    fi
    sed 's/^/  /' "$tmp/inventory.out"
  } > "$tmp/inventory"
  return "$i_rc"
}

# After the sweep, in both paths (sd:3062): run the dashboard's vault-grant
# probe and write $tmp/grants, the mail's section. $tmp/regrant gets one line
# per binary that lost Full Disk Access, and $tmp/changed the grant droppers
# that moved. This job runs under launchd, where the probe's answer is the
# binary's own. A missing grant is a push, not a failed job.
grants_report() {
  grant_paths after
  : > "$tmp/changed"
  if [ -s "$tmp/claude.after" ] && ! cmp -s "$tmp/claude.before" "$tmp/claude.after"; then
    printf '  Claude Code: %s -> %s\n' "$(cat "$tmp/claude.before")" "$(cat "$tmp/claude.after")" >> "$tmp/changed"
  fi
  comm -13 "$tmp/python.before" "$tmp/python.after" | sed 's/^/  new python Cellar path: /' >> "$tmp/changed"
  # A satellite runs no dashboard (SD_HUB_ONLY_AGENTS) and has no vault, so
  # the probe could never pass there (sd:8248).
  if (load_profile) >/dev/null 2>&1; then load_profile; fi
  if is_satellite && ! hub_holder; then
    : > "$tmp/regrant"
    g_head='TCC grants: skipped: satellite runs no dashboard'
    : > "$tmp/grants.out"
  else
    g_rc=0
    run_step 300 sh "$SD_PACK_ROOT/dashboard/dashboard.sh" grants > "$tmp/grants.out" 2>&1 || g_rc=$?
    sed -n 's/.*Grant Full Disk Access to \(.*\) in System Settings.*/  Full Disk Access: \1/p' \
      "$tmp/grants.out" > "$tmp/regrant"
    g_head="TCC grants (dashboard.sh grants, exit $g_rc):"
  fi
  {
    printf '\n%s\n' "$g_head"
    sed 's/^/  /' "$tmp/grants.out"
    if [ -s "$tmp/changed" ]; then
      printf '\ngrant droppers that changed — check their grants:\n'
      cat "$tmp/changed"
    fi
  } > "$tmp/grants"
}

# When a grant is missing, print what to re-grant; the caller's
# SD_REPORT_ATTENTION line takes the run's report to Reports and Today (sd:3454).
grants_push() {
  [ -s "$tmp/regrant" ] || return 0
  {
    printf 'Re-grant in System Settings > Privacy & Security on %s:\n' "$(hostname -s)"
    cat "$tmp/regrant"
    if [ -s "$tmp/changed" ]; then
      printf '\nChanged this run:\n'
      cat "$tmp/changed"
    fi
  } > "$tmp/push"
  cat "$tmp/push"
}

# One SD_REPORT_ATTENTION line per finding: each line of $tmp/findings (what
# is left, and a failed step with a checksum of its output) and each grant to
# redo, not the date. It leaves out $tmp/changed, the update that dropped a
# grant: it names only the night of the update, and the grant stays to redo
# after it. The ingest's reason is the run's set of lines: the same set folds
# into the open report, a smaller one folds into it too (pack sd:4658), and a
# new finding opens its own report and closes the older one on this host, with
# the exceptions local-cron-jobs/README.md names (pack sd:4641). The host
# stays in each line, as every host files under one job name.
upgrade_attention() {
  { cat "$tmp/findings"; sed 's/^ */TCC re-grant needed: /' "$tmp/regrant"; } |
    awk -v p="SD_REPORT_ATTENTION: upgrade on $(hostname -s): " 'NF { print p $0 }'
}

# Cron flavor of upgrade: forces --apply, diffs the outdated lists before and
# after the sweep, and prints what got upgraded / what failed / what is still
# pending, with the AI-app inventory capture and the TCC grants probe's
# result. When nothing is outdated it only captures the inventory and probes
# the grants. Leftovers, a failed capture or a missing grant print an
# SD_REPORT_ATTENTION line, so the run's report reaches Reports and Today;
# nothing is mailed (sd:3454). Exits 1 when the quiet-week capture failed.
cmd_upgrade_report() {
  APPLY=1
  tmp=$(mktemp -d)
  trap_tmp
  # fd 3 is the job log. The sweep's output goes into the report, and each step
  # names itself here as it starts, so a hang names its step.
  exec 3>&2
  # shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
  ST_STEP_FD3=1

  # `brew update` first so the outdated snapshot is accurate; cmd_upgrade
  # repeats it, but the second run is a fast no-op.
  run_step 600 brew update >/dev/null 2>&1 || :
  outdated_lists before
  grant_paths before
  # A formula the brew stage left to this sweep is no quiet week (sd:7103).
  formula_wants > "$tmp/wants.before" || echo missing >> "$tmp/unknown.before"

  if [ ! -s "$tmp/formula.before" ] && [ ! -s "$tmp/cask.before" ] \
      && [ ! -s "$tmp/mas.before" ] && [ ! -s "$tmp/release.before" ] \
      && [ ! -s "$tmp/wants.before" ] && [ ! -s "$tmp/unknown.before" ]; then
    rc=0
    echo "nothing outdated — no upgrade"
    # The rustup toolchain is in no inventory, so a quiet week still moves
    # it. Nor is a daemon older than its binary: a restart that failed
    # after an earlier upgrade stays stale (sd:9282).
    failed=""
    {
      rustup_sweep
      tailscale_daemon_match || failed="$failed, tailscaled"
    } > "$tmp/out" 2>&1
    cat "$tmp/out"
    inventory_capture || rc=1
    cat "$tmp/inventory"
    grants_report
    cat "$tmp/grants"
    grants_push
    : > "$tmp/findings"
    if [ -n "$failed" ]; then
      rc=1
      echo "upgrade sweep failed [$(grep -v '^\[step ' "$tmp/out" | cksum | cut -d' ' -f1)]" > "$tmp/findings"
    fi
    upgrade_attention
    return "$rc"
  fi

  rc=0
  cmd_upgrade > "$tmp/out" 2>&1 || rc=1
  cat "$tmp/out"
  inv_rc=0
  inventory_capture || inv_rc=1

  outdated_lists after
  : > "$tmp/wants.after"
  [ ! -s "$tmp/wants.before" ] || formula_wants > "$tmp/wants.after" || echo missing >> "$tmp/unknown.after"
  grants_report

  {
    printf 'machine-setup upgrade report — %s on %s\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$(hostname -s)"
    for kind in formula cask mas release; do
      # A list that did not answer, before or after, has no upgraded diff.
      if grep -qx "$kind" "$tmp/unknown.before" "$tmp/unknown.after"; then
        printf '\noutdated (%s): unknown, the list did not answer\n' "$kind"
        continue
      fi
      comm -23 "$tmp/$kind.before" "$tmp/$kind.after" > "$tmp/$kind.done"
      if [ -s "$tmp/$kind.done" ]; then
        printf '\nupgraded (%s):\n' "$kind"
        sed 's/^/  /' "$tmp/$kind.done"
      fi
      bf=$(build_failure "$kind")
      if [ -s "$tmp/$kind.after" ] && [ -n "$bf" ]; then
        printf '\nbuild failure (%s) — %s:\n' "$kind" "$bf"
        sed 's/^/  /' "$tmp/$kind.after"
      elif [ -s "$tmp/$kind.after" ] && sudo_kind "$kind"; then
        printf '\nneeds sudo (%s) — run in a terminal:\n' "$kind"
        sudo_commands "$kind" | sed 's/^/  /'
      elif [ -s "$tmp/$kind.after" ]; then
        printf '\nstill outdated (%s) — held back or failed:\n' "$kind"
        sed 's/^/  /' "$tmp/$kind.after"
      fi
    done
    # A snapshot that did not answer leaves out what it could not tell:
    # diffed, a failed install read as installed (sd:7132).
    if grep -qx missing "$tmp/unknown.before" "$tmp/unknown.after"; then
      printf '\nmissing (formula): unknown, the list did not answer\n'
      : > "$tmp/wants.done"
      : > "$tmp/wants.after"
    else
      comm -23 "$tmp/wants.before" "$tmp/wants.after" > "$tmp/wants.done"
    fi
    if [ -s "$tmp/wants.done" ]; then
      printf '\ninstalled (formula):\n'
      sed 's/^/  /' "$tmp/wants.done"
    fi
    if [ -s "$tmp/wants.after" ]; then
      printf '\nstill missing (formula):\n'
      sed 's/^/  /' "$tmp/wants.after"
    fi
    if [ "$rc" -ne 0 ]; then
      printf '\nupgrade sweep exited nonzero; last output:\n'
      tail -30 "$tmp/out" | sed 's/^/  /'
    fi
    cat "$tmp/inventory"
    cat "$tmp/grants"
  } > "$tmp/body"

  cat "$tmp/body"
  grants_push
  # A clean upgrade is a receipt, not a problem: leftovers, a failed sweep
  # step (brew cleanup) or a failed capture need attention.
  # One finding per line: each package left under its list's name, and a
  # failed step with a checksum of its output without its step lines, which
  # carry the time of day.
  unknown=$(sort -u "$tmp/unknown.before" "$tmp/unknown.after" | tr '\n' ' ' | sed 's/ $//')
  {
    for kind in formula cask mas release; do
      bf=$(build_failure "$kind")
      if [ -n "$bf" ]; then
        awk -v k="$kind" -v e="$bf" '{ print "build failure (" k "): " $0 ": " e }' "$tmp/$kind.after"
      elif sudo_kind "$kind"; then
        sudo_commands "$kind" | sed 's/^/needs sudo, run in a terminal: /'
      else
        sed "s/^/still outdated ($kind): /" "$tmp/$kind.after"
      fi
    done
    sed 's/^/still missing (formula): /' "$tmp/wants.after"
    if [ "$rc" -ne 0 ]; then
      echo "upgrade sweep failed [$(tail -30 "$tmp/out" | grep -v '^\[step ' | cksum | cut -d' ' -f1)]"
    fi
    if [ "$inv_rc" -ne 0 ]; then
      echo "inventory capture failed [$(grep -v '^\[step ' "$tmp/inventory.out" | cksum | cut -d' ' -f1)]"
    fi
    [ -z "$unknown" ] || echo "outdated list failed ($unknown)"
  } > "$tmp/findings"
  upgrade_attention
}

# Decommission helper. Read-only by default: shows unpushed/dirty repos and
# the manual sign-off list. --apply performs only the reversible cleanup
# (uninstall cron jobs, unload+remove manifest LaunchAgents). Destructive
# steps (removing ~/.ssh, wiping .env files) stay manual on purpose.
cmd_decommission() {
  echo "decommission : $(hostname -s)"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will change; re-run with --apply"
  echo

  # --apply dismantles the machine's automation (cron jobs, launch agents).
  # That must never happen from a stray shell history replay or a script
  # calling the wrong verb, so it demands the word typed back on a TTY.
  if [ "$APPLY" -eq 1 ]; then
    echo "  WARNING: this uninstalls ALL cron jobs and the manifest launch"
    echo "  agents on $(hostname -s). Only do this to retire the machine."
    if [ ! -t 0 ]; then
      echo "  refusing: --apply needs an interactive terminal to confirm" >&2
      exit 1
    fi
    printf '  type "decommission" to continue: '
    IFS= read -r answer
    if [ "$answer" != "decommission" ]; then
      echo "  aborted — nothing was changed" >&2
      exit 1
    fi
    echo
  fi

  echo "== repos with work that would be lost (commit/push these first)"
  found=0
  for g in "$HOME"/repos/.git "$HOME"/repos/*/.git "$HOME"/repos/*/*/.git; do
    [ -e "$g" ] || continue
    d=${g%/.git}
    dirty=$(git -C "$d" status --porcelain 2>/dev/null | head -1)
    ahead=$(git -C "$d" log --branches --not --remotes --oneline 2>/dev/null | head -1)
    if [ -n "$dirty" ] || [ -n "$ahead" ]; then
      found=1
      flags=""
      [ -n "$dirty" ] && flags="dirty"
      [ -n "$ahead" ] && flags="$flags unpushed"
      echo "  !!      ${d#"$HOME"/}: $flags"
    fi
  done
  [ "$found" -eq 0 ] && echo "  ok      everything committed and pushed"
  echo

  echo "== cron jobs (local-cron-jobs)"
  FAILED_LOG=$(mktemp)
  run "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall --all
  echo

  echo "== launch agents (manifest)"
  # load_profile dies without a recorded profile, and the cron jobs are gone by
  # now: the run must reach the sign-off list. Resolve the profile as doctor
  # does, and report an unusable one as a failure (sd:3545).
  doctor_profile
  labels=""
  if [ -d "$PROFILE_DIR" ] && [ -n "$PROFILE" ] && known_profiles | grep -qxF "$PROFILE"; then
    labels=$(manifest agent)
  else
    note_failure "launch agents not removed: no usable profile (recorded: '${PROFILE:-none}'); boot out the ${LABEL_PREFIX}.* agents by hand" 1
  fi
  for label in $labels; do
    dst="$HOME/Library/LaunchAgents/$label.plist"
    if [ -f "$dst" ]; then
      # The plist goes only once launchd holds no job under the label: a
      # removed plist under a loaded job leaves nothing to boot it out from.
      if agent_bootout "$label"; then
        run rm "$dst"
      else
        echo "  KEPT    $dst — $label is still loaded; boot it out, then remove the file"
      fi
    else
      echo "  --      $label not installed"
    fi
  done
  echo

  cat <<'DECOMEOF'
== manual sign-offs and exports (nothing below is automated)
  - export app settings nothing else keeps; back up home folders
  - make sure every ~/.ssh key and certificate is in your password manager
  - sign out of every cloud, chat and store account; deregister devices
  - remove global accounts, then: rm -rf ~/.ssh   (LAST, by hand)
  - live secrets on this machine: ~/.config/shell/env.sh,
    ~/.bash_profile and the .env files under $SYSTEM_TOOLS_CONFIG — wipe
    by hand before the disk leaves you
DECOMEOF
  if [ -f "$CONFIG_DIR/decommission.txt" ]; then
    echo
    cat "$CONFIG_DIR/decommission.txt"
  fi
  report_failures
}

# Runs one stage for its report half only. APPLY is forced off for the call:
# stages mutate when it is set, and `status --apply` must stay read-only.
# Adds the stage's drift markers to $drift — called in this shell, not a
# subshell, so the counter survives.
status_stage() {
  _apply=$APPLY
  APPLY=0
  out=$("stage_$1")
  APPLY=$_apply
  printf '%s\n' "$out"
  # Six ways a stage reports divergence: a defaults write it would have
  # made, a file that disagrees, a manifest entry the machine lacks,
  # something installed that no manifest claims, a launchd item whose
  # plist is fine but which launchd is not running, and a probe that
  # failed, so the stage checked nothing (sd:8810).
  n=$(printf '%s\n' "$out" | grep -cE 'DIFFERS|MISSING|STALE|ABSENT|UNLOADED|EXTRA|FAILED|defaults (-currentHost )?write|^  extra ' || :)
  drift=$((drift + ${n:-0}))
  # In-place drift, each line once: cmd_status asks for attention for it
  # rather than failing the run (sd:5064).
  d=$(printf '%s\n' "$out" | grep 'DIFFERS' | sed 's/^ *//' || :)
  [ -z "$d" ] || differs="$differs$d
"
}

# A drift line, printed only when it has something to say. An empty list used
# to print "missing : " with nothing after it, so a perfectly clean machine
# showed four blank-looking lines that read as a broken report rather than as
# good news.
status_line() { # label list
  [ -n "$2" ] || return 0
  printf '  %-8s: %s\n' "$1" "$(printf '%s' "$2" | tr '\n' ' ')"
}

cmd_status() {
  drift=0
  differs=""
  # No profile directory: nothing to compare, convention 6's 3 and not drift's 1.
  require_config 3
  # Nor is there with no profile recorded (sd:3548).
  if [ -z "${MACHINE_SETUP_PROFILE:-}" ] && [ ! -f "$STATE_FILE" ]; then
    echo "machine-setup.sh: no profile recorded; nothing to compare. Run: $(basename "$0") setup <profile>" >&2
    exit 3
  fi
  load_profile
  keep_sudo_ticket
  echo "profile : $PROFILE"
  echo "repo    : $ROOT"
  echo "state   : $STATE_FILE"
  # Backup copies per machine, outside the drift count (sd:6731).
  for sb in "$CONFIG_DIR"/backups/*/; do
    [ -d "$sb" ] || continue
    echo "backups : $(basename "$sb") $(find "$sb" -mindepth 1 -maxdepth 1 | grep -c . || :)"
  done
  echo

  if command -v brew >/dev/null 2>&1; then
    # Temp files rather than <(...): process substitution is a bashism and this
    # script is POSIX sh per convention #2.
    tmp=$(mktemp -d)
    trap_tmp

    # Missing only: the brew stage adds a tap and never removes one.
    bound_step 300 brew tap 2>/dev/null | sort -u > "$tmp/have.tap"
    manifest tap > "$tmp/want.tap"
    echo "taps"
    mt=$(comm -13 "$tmp/have.tap" "$tmp/want.tap")
    status_line missing "$mt"
    [ -n "$mt" ] || echo "  ok      in sync"

    # `brew list --formula`, not `brew leaves`: a manifest entry can be
    # installed as another formula's dependency (ripgrep is), and leaves omits
    # those, which reported them as missing when they were present.
    # Both sides normalized to bare names: brew list usually prints bare
    # names but tap-qualifies a formula whose name is ambiguous, and
    # manifests carry tap-qualified entries.
    # `sort -u`, not `sort`: manifest dedupes before this strips the tap, so a
    # profile naming one formula both ways left the same bare name twice and
    # comm reported the duplicate as missing for a formula that was installed.
    # formula_plan resolves the rest: an alias, as `python`, is installed as
    # python@3.15, which is then wanted, not extra (sd:7093). A list brew
    # could not give is unknown, not every formula missing.
    echo "brew formulae"
    ub=""
    if fl=$(bound_step 300 brew list --formula 2>/dev/null); then
      fp=$(formula_plan "$fl")
    else
      fp=""
      ub="brew list --formula did not answer"
    fi
    { manifest brew; printf '%s\n' "$fp" | awk '$1 == "ok" { print $3 }'; } | sed 's|.*/||' | sort -u > "$tmp/want.brew"
    mb=$(printf '%s\n' "$fp" | awk '$1 == "bottle" { sub(/.*\//, "", $2); print $2 }')
    # Waits for the weekly upgrade, by ruling (sd:7103): in-place drift, an
    # attention line, not a nightly failure.
    sb=$(printf '%s\n' "$fp" | awk '$1 == "source" { print $2 }')
    ub="$ub$(printf '%s\n' "$fp" | awk '$1 == "unknown" { sub(/.*\//, "", $2); print $2 }')"
    # Extra is what someone installed by name: a build-only dependency is a
    # leaf too, and was reported as drift (sd:5049).
    bound_step 300 brew leaves --installed-on-request 2>/dev/null | sed 's|.*/||' | sort -u > "$tmp/leaves.brew"
    xb=$(comm -23 "$tmp/leaves.brew" "$tmp/want.brew")
    status_line missing "$mb"
    status_line unknown "$ub"
    status_line extra "$xb"
    for f in $sb; do
      echo "  DIFFERS $f needs a source build; the weekly upgrade installs it"
      differs="${differs}DIFFERS $f needs a source build; the weekly upgrade installs it
"
    done
    [ -n "$mb$ub$xb$sb" ] || echo "  ok      in sync"

    bound_step 300 brew list --cask 2>/dev/null | sort > "$tmp/have.cask"
    manifest cask > "$tmp/want.cask"
    echo "casks"
    mc=$(comm -13 "$tmp/have.cask" "$tmp/want.cask")
    xc=$(comm -23 "$tmp/have.cask" "$tmp/want.cask")
    status_line missing "$mc"
    status_line extra "$xc"
    [ -n "$mc$xc" ] || echo "  ok      in sync"
    sp=$(stale_pins) || sp="unknown (brew could not list its pins)"
    status_line pinned "$sp"
    bp=$(unallowed_python)
    status_line "not allowed" "$bp"
    # Its report half only: status --apply stays read-only.
    mf=$(APPLY=0; mosh_firewall | grep DIFFERS || :)
    [ -z "$mf" ] || printf '%s\n' "$mf"
    # A stale or silent tailscaled is drift too (sd:9282).
    td=$(APPLY=0; tailscale_daemon_match | grep -E 'DIFFERS|FAILED' || :)
    [ -z "$td" ] || printf '%s\n' "$td"
    for v in "$mt" "$mb" "$ub" "$sb" "$xb" "$mc" "$xc" "$sp" "$bp" "$mf" "$td"; do
      drift=$((drift + $(printf '%s' "$v" | grep -c . || :)))
    done
  else
    echo "brew    : MISSING"
  fi
  echo
  # Every reporting stage folds into the drift count. Before this, status
  # covered brew, casks and dotfiles only, so the nightly drift cron could not
  # see a macOS key, an Obsidian plugin or an iTerm2 prefs folder that had
  # diverged — and reported 0 while three macos keys were unset.
  # Every stage that compares something goes in. It used to be these six,
  # so the nightly drift job could not see a cron plist, a launch agent, an
  # App Store app, a bin link, a tooling hook or a system setting that had
  # diverged — including, for weeks, nine plists that were all stale.
  #
  # `repos` was the last one out, for want of a read-only verb — `list`
  # printed the configured fleet without touching disk and `sync` clones.
  # repo-sync grew `check` for exactly this, so every comparing stage is now
  # here and the nightly job sees all of them.
  # `sd` is the database and the dashboard's route: two of criterion 22's four
  # drift items (the one-database design, sd:234); the other
  # two were the agents stage's rows for <prefix>.sd-dashboard and the
  # runner, which is gone.
  # Every stage but brew, which has its block above; read from STAGES, as a
  # hand copy of it drifts (sd:3548).
  for st in $STAGES; do
    [ "$st" != brew ] || continue
    status_stage "$st"
    echo
  done
  # Read-only and outside the drift count: see hub_ready.
  if [ -e "$SD_HUB_CONFIG" ] || [ -f "$PROMOTE_MARKER" ] || [ -f "$UNDO_MARKER" ] || [ -e "$DRILL_HOME" ] || hub_role; then
    if no_standby; then
      echo "== hub-ready"
      echo "  skip    not a standby: no $STANDBY_JOBS job file outside the shared cron-jobs/jobs, and no hourly backup root; nothing checked"
    else
      hub_ready
    fi
    echo
  fi
  # A 02:xx cron job runs only on a repeating wake (.claude/rules/cron-wake.md).
  # pmset lists it as "wakepoweron at"; a failed read is unknown, not clean.
  if ! sched=$(pmset -g sched 2>/dev/null); then
    echo "wake    : UNKNOWN (pmset -g sched failed)"; drift=$((drift + 1))
  elif ! printf '%s\n' "$sched" | sed -n '/^Repeating/,/^[^ ]/p' | grep -qE 'wake(poweron)? at'; then
    echo "wake    : MISSING (sudo pmset repeat wakeorpoweron MTWRFSU 02:40:00)"; drift=$((drift + 1))
  fi
  echo "drift   : $drift item(s)"
  # --fail-on-drift turns drift into exit 1, which is what lets a cron job
  # (as its last step) route "this machine drifted" into a failure report
  # that Today shows. In-place drift (DIFFERS: a file edited here, a setting
  # changed by hand) waits for a person to pick a side, so it failed the
  # nightly every night until then: 8 of 10 nightly failures (sd:5064). It
  # prints one SD_REPORT_ATTENTION line per finding instead, with no date, so
  # the same lines fold into the open report; the rest of the drift is what
  # the update before it could not fix, and still exits 1.
  [ "$FAIL_ON_DRIFT" -eq 1 ] || return 0
  printf '%s' "$differs" | awk -v p="SD_REPORT_ATTENTION: drift on $(hostname -s): " 'NF { print p $0 }'
  if [ "$drift" -gt "$(printf '%s' "$differs" | grep -c . || :)" ]; then
    exit 1
  fi
}

# ------------------------------------------------------------ promote ----
# Hub failover slice 4 (sd:4012; docs/work/archive/2026-10/2026-10-10-hub-failover/design.md,
# "The verb and its steps"): a satellite takes the hub role from the newest
# verified snapshot it can reach. Each step moves state once, and the intent
# marker names the next step, so a rerun after a kill or a refusal goes on
# from there; the failure table in the design names each step's recovery.
PROMOTE_MARKER="${XDG_STATE_HOME:-$HOME/.local/state}/sd/promote-intent"
PROMOTE_FROM=""
PROMOTE_UNDO=0
UNDO_MARKER="${XDG_STATE_HOME:-$HOME/.local/state}/sd/promote-undo"
PROMOTE_DRILL=0
# The drill's throwaway home, on the system disk; it holds a restored copy of
# the records only while a drill runs.
DRILL_HOME="${XDG_STATE_HOME:-$HOME/.local/state}/sd/promote-drill"
# The file a drill writes into its home first: only a home that holds it is
# deleted whole, by the drill or by undo.
DRILL_MARK=".sd-promote-drill"

marker_get() { # key
  [ ! -f "$PROMOTE_MARKER" ] || sed -n "s/^$1=//p" "$PROMOTE_MARKER" | tail -1
}
# Written whole and renamed, as follow-intent is: a kill leaves the old marker
# or the new one, never half of one.
marker_set() { # key value
  mkdir -p "$(dirname "$PROMOTE_MARKER")"
  { [ ! -f "$PROMOTE_MARKER" ] || grep -v "^$1=" "$PROMOTE_MARKER" || :; printf '%s=%s\n' "$1" "$2"; } \
    > "$PROMOTE_MARKER.new" && mv "$PROMOTE_MARKER.new" "$PROMOTE_MARKER"
}

# The roots promote restores from: each --from, then the NAS folders the
# nightly and hourly copies write, under OFFSITE_VERIFY_ROOT
# (<config>/mirror-sync/.env, offsite-verify's own setting). One per line.
promote_roots() {
  printf '%s' "$PROMOTE_FROM"
  nas_roots
}

nas_roots() {
  nr=$(nas_mount) || return 1
  [ -z "$nr" ] || printf '%s\n' "${nr%/}/sd-backups-hourly" "${nr%/}/sd-backups"
}
# nas_mount and rm_target's helpers, kept as text: this shell defines them,
# and rm_target runs them in a child shell under a bound, since each path
# they resolve may lie on a share, and a stalled SMB share hung a cd -P or a
# test of its mount point (sd:4816). A quoted here-document, so the text is
# the functions as written; printed by a function, as bash 3.2 misreads a
# case pattern in a here-document inside $().
rt_sh() {
  cat <<'RTEOF'
nas_mount() {
  PYTHONPATH="$ROOT/lib" python3 -c 'import os, system_tools_config as stc
print(os.environ.get("OFFSITE_VERIFY_ROOT") or stc.read_env("mirror-sync").get("OFFSITE_VERIFY_ROOT") or "")'
}

# The physical path of folder $1 in rt_dir. The sentinel keeps a trailing
# newline that $() would strip, which would name another folder.
rt_resolve() { # folder
  rt_dir=$(cd -P -- "$1" 2>/dev/null && pwd -P && echo .) || return 1
  rt_dir=${rt_dir%?.}
}

# Where the absolute path $1 lies, in rt_at: its folder resolved with cd -P,
# then its last part; a folder resolves, a symlink stays the link (rm
# removes the link, not its target). rt_at is empty when $1 is not there.
# Returns 2 when it cannot tell: a folder on the way it cannot enter.
rt_locate() { # path
  rt_at=
  case "$1" in /*) ;; *) echo "$1: not an absolute path" >&2; return 2 ;; esac
  rt_low=$1; rt_up=${1%/*}
  until rt_resolve "${rt_up:-/}"; do rt_low=$rt_up; rt_up=${rt_up%/*}; done
  if [ "$rt_low" != "$1" ]; then
    # The first part below a folder it entered: there, so it cannot tell.
    [ ! -d "$rt_low" ] || { echo "$1: cannot enter $rt_low" >&2; return 2; }
    return 0
  fi
  [ -e "$1" ] || [ -L "$1" ] || return 0
  if [ -d "$1" ] && [ ! -L "$1" ]; then
    rt_resolve "$1" || { echo "$1: cannot enter it" >&2; return 2; }
    rt_at=$rt_dir
  else
    rt_at=${rt_dir%/}/${1##*/}
  fi
}

# Where a recursive delete of the absolute path $1 lands, proven before any
# rm -rf runs: cd -P resolves `..` and every symlinked ancestor, so the
# checks see the real path, not its spelling. Prints the real path, or
# nothing when $1 is gone. Returns 1, the reason on stderr, when the real
# path holds a newline, is not under the resolved root $2, or is on the NAS
# mount or holds it (rm -rf crosses mounts); returns 2 when it cannot tell.
rt_target() { # path allowed-root
  case "${1:?}" in /*) ;; *) echo "$1: not an absolute path" >&2; return 1 ;; esac
  rt_locate "$1" || return 2
  [ -n "$rt_at" ] || return 0
  rt_real=$rt_at
  case "$rt_real" in *'
'*) echo "$1: its real path holds a newline" >&2; return 1 ;; esac
  rt_resolve "${2:?}" || { echo "$2: cannot resolve it" >&2; return 2; }
  case "$rt_real" in "${rt_dir%/}"/?*) ;; *) echo "$rt_real: not under $rt_dir" >&2; return 1 ;; esac
  rt_nas=$(nas_mount) || { echo "$1: could not read OFFSITE_VERIFY_ROOT" >&2; return 2; }
  [ -n "$rt_nas" ] || { printf '%s\n' "$rt_real"; return 0; }
  # The mount where it lies (a mount point is no link to follow), and where
  # it leads; a mount that is not there holds nothing.
  rt_locate "$rt_nas" || return 2
  rt_mount=$rt_at; rt_lead=
  if [ -n "$rt_mount" ] && [ -d "$rt_nas" ]; then
    rt_resolve "$rt_nas" || { echo "$rt_nas: cannot enter it" >&2; return 2; }
    rt_lead=$rt_dir
  fi
  for rt_n in "$rt_mount" "$rt_lead"; do
    [ -n "$rt_n" ] || continue
    case "$rt_real/" in "${rt_n%/}"/*) echo "$rt_real: on the NAS ($rt_nas)" >&2; return 1 ;; esac
    case "${rt_n%/}/" in "$rt_real"/*) echo "$rt_real: holds the NAS ($rt_nas)" >&2; return 1 ;; esac
  done
  printf '%s\n' "$rt_real"
}
RTEOF
}
# Exported, so the child reads the text from its environment, and the step
# line names the call, not the functions.
RT_SH=$(rt_sh)
export RT_SH
eval "$RT_SH"

# rt_target in a child shell, bounded as a listing is: its exit and its
# output, or 2, cannot tell, when it did not answer in time. A timeout is
# never a path that is not there.
rm_target() { # path allowed-root
  rm_rc=0
  # shellcheck disable=SC2016 # the child expands its own arguments
  rm_out=$(bound_step 30 sh -c 'eval "$RT_SH"; ROOT=$1; shift; rt_target "$@"' sh "$ROOT" "$@") || rm_rc=$?
  case $rm_rc in
    0) [ -z "$rm_out" ] || printf '%s\n' "$rm_out" ;;
    1|2) ;;
    *) echo "$1: where it lies was not read in time (exit $rm_rc)" >&2; rm_rc=2 ;;
  esac
  return "$rm_rc"
}

# The local root a hub-role backup job writes, from that job's own file: the
# job is sourced as cron-jobs.sh sources it, under set -e. Prints nothing
# when no file defines the job or the file names no destination. Fails when
# the lookup fails, when the file does not source to its end, or on a
# destination with a newline: a reader would split it into other paths. An
# empty value from a file that did not source is no proof of no root, so a
# caller must see the failure. The source runs in its own process: in a
# subshell where set -e is off (an `if`, left of `||`), bash 5 goes on
# after a failed `.` or command and prints what it read so far.
job_destination() { # job, variable
  jd_file=$(cron_job_file "$1") || { echo "job $1: its job folders could not be read" >&2; return 1; }
  [ -n "$jd_file" ] || return 0
  # The job's ROOT is local-cron-jobs, as cron-jobs.sh sets it.
  # The child checks for a newline, exit 3, before `$()` strips a trailing
  # one: stripped, the name points at another folder. It prints `reached:`
  # only past that check: a job that exits 0 early prints nothing, which
  # must not read as a job that names no root.
  # The name is written into the child's script, not read from its $2
  # after the source: a `set --` in the job reset $2, and the reader
  # printed `reached:$` for a job that named its root.
  case $2 in ''|[0-9]*|*[!A-Za-z0-9_]*) echo "job_destination: bad name $2" >&2; return 1 ;; esac
  jd_rc=0
  # The cron-jobs .env is sourced first, as cron-jobs.sh exports it to
  # the run: a destination built from one of its values read empty
  # (sd:10797).
  jd_lib="$ROOT/lib/config.sh"
  # shellcheck disable=SC2016 # the child expands its own arguments
  jd_value=$(ROOT="$ROOT/local-cron-jobs" sh -ec "$2=''"'; . "$2"; st_source_env cron-jobs >/dev/null 2>&1 </dev/null
    . "$1" >/dev/null 2>&1 </dev/null
    case "${'"$2"'}" in *"
"*) exit 3 ;; esac; printf "reached:%s" "${'"$2"'}"' sh "$jd_file" "$jd_lib") || jd_rc=$?
  case $jd_rc:$jd_value in
    0:reached:*) printf '%s\n' "${jd_value#reached:}" ;;
    3:*) echo "$jd_file: $2 holds a newline; name a folder without one" >&2; return 1 ;;
    *) echo "$jd_file: does not source to its end; $2 is not known" >&2; return 1 ;;
  esac
}
hourly_destination() { job_destination sd-db-backup-hourly SD_DB_BACKUP_HOURLY_DESTINATION; }

# hub.json's hub and port, as `<host> <port>`; nothing when it cannot be read.
hub_named() {
  python3 -c 'import json, sys
try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
    print(data["hub"], data.get("port", 8769))
except Exception:
    pass' "$1"
}

# Exits 0 when host:port takes a TCP connection within the bound. The name
# lookup counts too: a name no server answers for took 30 s whatever the
# connect timeout, so the probe runs in a thread the bound outlives.
hub_answers() { # host port seconds
  python3 -c 'import os, socket, sys, threading, time
def probe():
    try:
        socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=float(sys.argv[3])).close()
        os._exit(0)
    except OSError:
        os._exit(1)
threading.Thread(target=probe, daemon=True).start()
time.sleep(float(sys.argv[3]))
os._exit(1)' "$1" "$2" "$3"
}

# The fence's name rule (sd_db hub.py `_matches`), case, blanks and trailing
# dots aside: two full names agree whole; a bare machine name matches the first
# label. Either side may be the bare one: hub.json and sd.hub_name both name the hub.
hub_name_matches() {
  hm_a=$(printf '%s' "$1" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]' | sed 's/\.*$//')
  hm_b=$(printf '%s' "$2" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]' | sed 's/\.*$//')
  case "$hm_a/$hm_b" in
    *.*/*.*) [ "$hm_a" = "$hm_b" ] ;;
    *) [ "${hm_a%%.*}" = "${hm_b%%.*}" ] ;;
  esac
}

# A satellite that is no standby (sd:9638): no marker, no drill, not the
# holder, no role job file in a folder of its own, and an hourly job that
# names no local root. Its own folders are every one cron-jobs.sh reads but
# the shared jobs/, which the config clone gives every machine, the hub's
# role jobs with it. The hourly root is what README step 2 has a standby
# set wherever its job files sit, so one set up in the shared folder still
# reads as a standby. Read from disk, so no setting says it. Status skips
# hub-ready there; promote and the drill still run it, so they refuse such a
# machine as before. A folder or job file that cannot be read counts as a
# standby, which checks everything.
STANDBY_JOBS="sd-db-backup sd-db-backup-hourly offsite-verify shadow-sync-nightly"
no_standby() {
  [ ! -f "$PROMOTE_MARKER" ] && [ ! -f "$UNDO_MARKER" ] && [ ! -e "$DRILL_HOME" ] || return 1
  ! hub_holder || return 1
  ns_dirs=$(cron_job_folders) || return 1
  ns_jobs=$(printf '%s\n' "$ns_dirs" | sed '$d' | job_names_in) || return 1
  for ns_job in $STANDBY_JOBS; do
    ! printf '%s\n' "$ns_jobs" | grep -qxF "$ns_job" || return 1
  done
  ns_dest=$(hourly_destination) || return 1
  [ -z "$ns_dest" ]
}

# The hub-ready block (design, "Satellite readiness"): read-only, one line per
# check, `ok`, `--` when it cannot be read now, or NOT-READY. Not a drift word:
# a satellite that is no standby is not drifted, so the nightly drift count
# leaves it out, and promote's preflight refuses on any NOT-READY line.
hub_ready() {
  echo "== hub-ready"
  if [ -f "$PROMOTE_MARKER" ]; then
    echo "  NOT-READY promote stopped before its end: $PROMOTE_MARKER names step $(marker_get step); rerun: $(basename "$SELF") promote --apply"
  fi
  if [ -f "$UNDO_MARKER" ]; then
    echo "  NOT-READY promote --undo stopped before its end: $UNDO_MARKER names step $(PROMOTE_MARKER=$UNDO_MARKER; marker_get step); rerun: $(basename "$SELF") promote --undo --apply"
  fi
  if [ -e "$DRILL_HOME" ]; then
    echo "  NOT-READY a drill did not finish and left the records in $DRILL_HOME; remove it (rm -rf), or the next promote --drill does if it holds $DRILL_MARK"
  fi
  if hub_holder; then
    echo "  ok      this machine holds the hub role (promoted)"
    return 0
  fi
  if [ ! -e "$SD_HUB_CONFIG" ]; then
    echo "  NOT-READY no $SD_HUB_CONFIG: this machine is not a satellite"
    return 0
  fi
  # shellcheck disable=SC2046 # two words, host and port
  set -- $(hub_named "$SD_HUB_CONFIG")
  if [ -z "${1:-}" ]; then
    echo "  NOT-READY $SD_HUB_CONFIG names no hub"
    return 0
  fi
  echo "  ok      $SD_HUB_CONFIG names $1:$2"
  hr_hub=$1
  hr_hub_port=$2
  # The hub holds the setting; a dead hub cannot say, and promote checks it
  # again in the restored database before it takes the name.
  if hr_name=$(bound_step 30 sd config get sd.hub_name 2>/dev/null); then
    if hub_name_matches "$1" "$hr_name"; then
      echo "  ok      sd.hub_name is $hr_name"
    elif [ -z "$hr_name" ]; then
      echo "  NOT-READY sd.hub_name is unset: on the hub, sd config set sd.hub_name $1"
    else
      echo "  NOT-READY sd.hub_name is $hr_name, and $SD_HUB_CONFIG names $1; satellites would not find the promoted hub"
    fi
  else
    echo "  --      sd.hub_name not read from the hub; promote reads it from the restored database"
  fi
  # The checkouts at the hub-pin tag follow last fetched, so the restored
  # database meets the build the hub ran (README of local-repo-sync, "Satellites
  # follow the hub"); then the satellite check's own proof line.
  if hr_pin=$(git -C "$ROOT" rev-parse -q --verify 'refs/tags/hub-pin^{commit}' 2>/dev/null); then
    hr_pack=$(git -C "$ROOT" tag -l --format='%(contents)' hub-pin 2>/dev/null | sed -n 's/^pack=//p' | head -1)
    hr_sys=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null) || hr_sys=unknown
    hr_have=$(git -C "$SD_PACK_ROOT" rev-parse HEAD 2>/dev/null) || hr_have=unknown
    if [ "$hr_sys" = "$hr_pin" ] && [ -n "$hr_pack" ] && [ "$hr_have" = "$hr_pack" ]; then
      echo "  ok      system and pack at hub-pin"
    else
      echo "  NOT-READY system at $hr_sys and pack at $hr_have, not hub-pin's $hr_pin and ${hr_pack:-no pack=}: local-repo-sync/repo-sync.sh follow"
    fi
  else
    echo "  NOT-READY no hub-pin tag in $ROOT: local-repo-sync/repo-sync.sh follow fetches it"
  fi
  # The weekly gate run's newest verdict (Q16): a standby that cannot pass
  # the gates it would run as hub is not ready.
  gate_ready_line
  if hr_build=$(bound_step 60 "$SD_DB_PYTHON" -I -c "$SD_DB_RUN_LIB" "$SD_PACK_ROOT/lib" sd_db.satellite --hub "$1" --port "$2" 2>&1); then
    case "$hr_build" in
      *"matches the hub's"*) echo "  ok      sd_db build matches the hub's" ;;
      *DIFFERS*) echo "  NOT-READY $(printf '%s\n' "$hr_build" | grep DIFFERS | head -1 | sed 's/^ *DIFFERS *//')" ;;
      *) echo "  --      the hub did not answer; the sd_db build was not compared" ;;
    esac
  else
    echo "  --      the satellite check did not run under $SD_DB_PYTHON; the sd_db build was not compared"
  fi
  # The lanes this machine runs as hub: every managed repository with no lane
  # host and every one it hosts, pushed with the one active gh login (design,
  # "One GitHub login for both sets").
  if hr_repos=$(bound_step 60 "$SD_PACK_ROOT/bin/sd-db" repo list --managed 2>/dev/null); then
    hr_host=$(hostname -s | tr '[:upper:]' '[:lower:]')
    # sd-db repo list: path, remote, managed, ci, [further fields,] lane host, merge; two spaces apart.
    # The remote is always field 2; the lane host and merge stay the last two.
    printf '%s\n' "$hr_repos" | awk -F '  ' -v host="$hr_host" 'NF >= 6 && ($(NF-1) == "hub" || $(NF-1) == host) {print $2}' |
      while read -r hr_remote; do github_slug "$hr_remote" || :; done | python3 -c 'import json, subprocess, sys
# A remote with several clones is one repository.
want = list(dict.fromkeys(tuple(line.split("/")) for line in sys.stdin.read().split()))
if not want:
    sys.exit(print("  ok      gh: no managed lane repository on GitHub"))
query = "query{viewer{login} " + " ".join(
    f"r{i}: repository(owner: {json.dumps(o)}, name: {json.dumps(n)}){{viewerPermission}}" for i, (o, n) in enumerate(want)) + "}"
try:
    # gh exits 1 when a repository is not found, and still prints the data.
    data = json.loads(subprocess.run(["gh", "api", "graphql", "-f", "query=" + query], capture_output=True,
                                     text=True, timeout=60, stdin=subprocess.DEVNULL).stdout)["data"]
    login = data["viewer"]["login"]
except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
    sys.exit(print("  --      gh api did not answer; push access not checked"))
lacking = [f"{o}/{n}" for i, (o, n) in enumerate(want)
           if (data.get(f"r{i}") or {}).get("viewerPermission") not in ("ADMIN", "MAINTAIN", "WRITE")]
if lacking:
    names = ", ".join(lacking)
    print(f"  NOT-READY gh login {login} cannot push to {len(lacking)} lane repositories: {names}")
else:
    print(f"  ok      gh login {login} pushes to all {len(want)} lane repositories")'
  else
    echo "  --      the repository list was not read from the hub; gh push access not checked"
  fi
  # A hub-role job mails a miss through notify's email channel (the pack's
  # sd-db backup, report_failure). A machine that keeps ntfy and drops email
  # is ready too (operator ruling, sd:4683); its first word says which.
  hr_unset=$(PYTHONPATH="$ROOT/lib" python3 -c 'import os, system_tools_config as stc
# Only whether a value is set matters here: an @secret ref counts as set
# and is not read, so a store outage cannot stop promotion (sd:11312).
env = stc.read_env_file(stc.config_dir("notify") / ".env", os.environ)
def unset(k):
    v = os.environ[k] if k in os.environ else env.get(k, "")
    return not v or "change-me" in v
print("no-ntfy" if unset("NTFY_TOPIC") else "ntfy", *(k for k in ("NOTIFY_EMAIL_TO", "EMAIL_FROM") if unset(k)))')
  hr_ntfy=${hr_unset%% *}
  hr_unset=${hr_unset#"$hr_ntfy"}
  hr_unset=${hr_unset# }
  if [ -z "${SD_NOTIFY:-}" ] && ! command -v notify >/dev/null 2>&1; then
    echo "  NOT-READY no notify on PATH: a hub-role job could not mail a miss; $(basename "$SELF") update bin --apply"
  elif [ -z "$hr_ntfy" ]; then
    echo "  --      notify's settings were not read; its channels were not checked"
  elif [ -n "$hr_unset" ] && [ "$hr_ntfy" = ntfy ]; then
    echo "  ok      notify reaches you by ntfy; email is off here"
  elif [ -n "$hr_unset" ]; then
    echo "  NOT-READY notify's email channel lacks $hr_unset, and ntfy has no NTFY_TOPIC: copy local-notify/.env.example to $(st_config_dir notify)/.env and set either"
  else
    echo "  ok      notify's email channel is set"
  fi
  hr_roots=$(promote_roots)
  if [ -z "$hr_roots" ]; then
    echo "  NOT-READY no backup root: set OFFSITE_VERIFY_ROOT in $(st_config_dir mirror-sync)/.env, or pass --from DIR"
  fi
  hr_newest=""
  hr_unread=""
  hr_stalled=""
  hr_answered=""
  hr_listed=""
  # Every probe of a backup root or a NAS pair runs bounded: a stalled SMB
  # share hung the nightly run 2 h on one ls (sd:4786). 10 s for a listing or
  # a test, as the shares answer in 1 s when they answer; a timeout (124) is
  # no answer: never ok, an empty folder or a size. It is NOT-READY where
  # promote needs the answer (the hourly root's parent, the snapshot's size,
  # a snapshot from some root) and `--` where a read failure was before: one
  # root while another has a snapshot, and a NAS pair.
  for hr_root in $(printf '%s\n' "$hr_roots" | tr ' ' '\001'); do
    hr_root=$(printf '%s' "$hr_root" | tr '\001' ' ')
    hr_rc=0
    hr_names=$(bound_step 10 ls "$hr_root" 2>/dev/null) || hr_rc=$?
    if [ "$hr_rc" -eq 0 ]; then
      hr_answered=1
      hr_listed="$hr_listed$hr_root
"
      echo "  ok      backup root readable: $hr_root"
      # dated names only, as the backup writes them
      hr_last=$(printf '%s\n' "$hr_names" | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}(\.[0-9]+)?$' | sort -t. -k1,1 -k2,2n | tail -1)
      [ -z "$hr_last" ] || [ -n "$hr_newest" ] || hr_newest="$hr_root/$hr_last"
    elif [ "$hr_rc" -eq 124 ]; then
      hr_stalled="$hr_stalled$hr_root
"
    else
      hr_unread="$hr_unread$hr_root
"
    fi
  done
  # A stalled root is an unreadable one: `--` while another root has a
  # snapshot, NOT-READY when none has, so promote and the drill refuse.
  printf '%s' "$hr_stalled" | while IFS= read -r hr_root; do
    if [ -n "$hr_newest" ]; then
      echo "  --      backup root not readable now: $hr_root; its listing timed out"
    else
      echo "  NOT-READY backup root not readable: $hr_root; its listing timed out"
    fi
  done
  # One readable root with a snapshot is a path: restore --newest reports
  # each root it cannot read and goes on (round 3). With none, there is none.
  printf '%s' "$hr_unread" | while IFS= read -r hr_root; do
    if [ -n "$hr_newest" ]; then
      echo "  --      backup root not readable now: $hr_root; restore --newest reports it and takes the newest it can read"
    else
      echo "  NOT-READY backup root not readable: $hr_root"
    fi
  done
  for hr_label in $(hub_role_labels agent); do
    # As agent_source will once the role is held.
    hr_src="$AGENT_DIR/$hr_label.plist"
    [ -f "$hr_src" ] || hr_src="$DIR/examples/launchagents/local.system-tools.${hr_label#"$LABEL_PREFIX".}.plist"
    if [ ! -f "$hr_src" ]; then
      echo "  NOT-READY no plist for $hr_label in $AGENT_DIR or $DIR/examples/launchagents"
    else
      echo "  ok      $hr_label plist: $hr_src"
    fi
  done
  if hr_jobs=$(defined_cron_jobs); then
    # A file is not a job: the cron stage installs each one after promote
    # has moved the hub, and one whose file runs `exit 0`, or whose
    # schedule install refuses, failed only there (sd:10772). `list <job>`
    # loads and renders it as install does and changes nothing; a seeded
    # job is asked from the examples folder its file is copied from.
    for hr_job in $(hub_role_labels cron); do
      if printf '%s\n' "$hr_jobs" | grep -qxF "$hr_job"; then
        hr_from=
      elif printf '%s\n' $SD_HUB_ROLE_SEEDED | grep -qxF "$hr_job" &&
          [ -f "$ROOT/local-cron-jobs/examples/$hr_job.job" ]; then
        hr_from="$ROOT/local-cron-jobs/examples"
      else
        echo "  NOT-READY no job file $hr_job.job in $(st_config_dir cron-jobs)/jobs"
        continue
      fi
      hr_lrc=0
      hr_out=$(bound_step 30 env ${hr_from:+CRON_JOBS_EXTRA_DIRS="$hr_from"} \
        "$ROOT/local-cron-jobs/cron-jobs.sh" list "$hr_job" 2>&1 </dev/null) || hr_lrc=$?
      if [ "$hr_lrc" != 0 ]; then
        hr_err=$(printf '%s\n' "$hr_out" | grep -m1 'ERROR' || :)
        echo "  NOT-READY job file $hr_job does not load: ${hr_err:-cron-jobs.sh list $hr_job exited $hr_lrc}"
      elif [ -n "$hr_from" ]; then
        echo "  ok      job file $hr_job (seeded from local-cron-jobs/examples at promote)"
      else
        echo "  ok      job file $hr_job"
      fi
    done
  else
    echo "  NOT-READY the cron-jobs folders could not be read"
  fi
  # sd:10433: a promoted hub runs the shared hourly shadow-sync job with its
  # lock retries; a standby's own copy wins cron-jobs.sh's lookup (job_file)
  # and ran daily, leaving alerts a day stale. A missing one reads above.
  if hr_ss=$(cron_job_file shadow-sync-nightly); then
    hr_shared="$(st_config_dir cron-jobs)/jobs"
    if [ "$hr_ss" = "$hr_shared/shadow-sync-nightly.job" ]; then
      echo "  ok      shadow-sync-nightly runs the shared job file"
    elif [ -n "$hr_ss" ] && [ -f "$hr_shared/shadow-sync-nightly.job" ]; then
      echo "  NOT-READY $hr_ss overrides the shared hourly job; remove the host copy"
    elif [ -n "$hr_ss" ]; then
      # Removing the copy alone leaves no job file: name the shared one too.
      echo "  NOT-READY $hr_ss overrides the shared hourly job; remove the host copy, and copy local-cron-jobs/examples/shadow-sync-nightly.job to $hr_shared/"
    fi
  else
    echo "  NOT-READY the shadow-sync-nightly job file could not be looked up"
  fi
  hr_dest=$(hourly_destination) || hr_dest=
  hr_rc=0
  [ -z "$hr_dest" ] || bound_step 10 test -d "$(dirname "$hr_dest")" 2>/dev/null || hr_rc=$?
  if [ -z "$hr_dest" ]; then
    echo "  NOT-READY the hourly job file names no SD_DB_BACKUP_HOURLY_DESTINATION; on a satellite it names a local root"
  elif [ "$hr_rc" -eq 1 ]; then
    echo "  NOT-READY the hourly backup root's parent is missing: $hr_dest"
  elif [ "$hr_rc" -eq 124 ]; then
    echo "  NOT-READY the hourly backup root's parent not readable: $hr_dest; its test timed out"
  elif [ "$hr_rc" -ne 0 ]; then
    echo "  NOT-READY the hourly backup root's parent not readable: $hr_dest; its test exited $hr_rc"
  else
    echo "  ok      hourly backup root: $hr_dest"
  fi
  # A NAS pair whose destination holds a folder its source lacks loses it on
  # a pass with --delete, such as a share's other folders when the pair names
  # the share's parent; the dated snapshot folders are the history an
  # additive pass keeps. Read only: it deletes nothing (sd:4683).
  hr_list=mirrors-nas.conf
  hr_conf="$(st_config_dir mirror-sync)/$hr_list"
  if [ -f "$hr_conf" ]; then
    sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$hr_conf" | grep -v '^$' |
      while IFS='|' read -r hr_src hr_dst _; do
        # A listing that fails or times out is no answer, not an empty folder.
        # ls -p marks each folder, so no stat of a name runs outside a bound.
        if ! hr_names=$(bound_step 10 ls -Ap "$hr_dst" 2>/dev/null); then
          echo "  --      $hr_list: $hr_dst not readable now; its folders were not compared"
          continue
        fi
        if ! bound_step 10 ls -A "$hr_src" >/dev/null 2>&1; then
          echo "  --      $hr_list: $hr_src not readable now; its folders were not compared"
          continue
        fi
        hr_cand=$(printf '%s\n' "$hr_names" | sed -n 's|/$||p' | grep -Ev '^([0-9]{4}-[0-9]{2}-[0-9]{2}(\.[0-9]+)?)?$') || :
        # The folders the source lacks, in one bounded probe. -e follows a
        # link: a dangling one is lacking, as the pass puts the link where
        # the folder was.
        # shellcheck disable=SC2016 # the inner script expands its own arguments
        if ! hr_lack=$(bound_step 10 sh -c 'printf "%s\n" "$2" | while IFS= read -r n; do
            [ -z "$n" ] || [ -e "$1/$n" ] || printf "%s\n" "$n"; done' sh "$hr_src" "$hr_cand" 2>/dev/null); then
          echo "  --      $hr_list: $hr_src not readable now; its folders were not compared"
          continue
        fi
        hr_extra=$(printf '%s' "$hr_lack" | awk 'NR > 1 {printf ", "} {printf "%s", $0}')
        if [ -n "$hr_extra" ]; then
          echo "  NOT-READY $hr_list: $hr_dst holds $hr_extra, which $hr_src lacks; a pass with --delete deletes them: pair the sd-backups folder itself"
        else
          echo "  ok      $hr_list: $hr_dst holds no folder $hr_src lacks"
        fi
      done
  fi
  if [ -z "$hr_newest" ] && [ -n "$hr_stalled" ] && [ -z "$hr_answered" ]; then
    echo "  NOT-READY no backup root answered in ${MACHINE_SETUP_STEP_TIMEOUT:-10}s; no dated snapshot read"
  elif [ -z "$hr_newest" ]; then
    echo "  NOT-READY no dated snapshot under the backup roots"
  else
    # A size du could not read is no answer: never a size of zero. du walks
    # the whole snapshot, so it gets 60 s where a listing gets 10.
    hr_size=""
    hr_rc=0
    hr_du=$(bound_step 60 du -sk "$hr_newest" 2>/dev/null) || hr_rc=$?
    [ "$hr_rc" -ne 0 ] || hr_size=$(printf '%s\n' "$hr_du" | awk '{print $1}')
    hr_free=$(df -k "$HOME" | awk 'NR == 2 {print $4}')
    case "$hr_size" in ''|*[!0-9]*) hr_size="" ;; esac
    if [ "$hr_rc" -eq 124 ]; then
      echo "  NOT-READY the size of $hr_newest was not read in time (du timed out), so the free disk is not checked"
    elif [ -z "$hr_size" ]; then
      echo "  NOT-READY could not read the size of $hr_newest (du), so the free disk is not checked"
    elif hr_need=$((hr_size * 2)) && [ "${hr_free:-0}" -gt "$hr_need" ]; then
      echo "  ok      free disk ${hr_free} KiB, over twice $hr_newest"
    else
      echo "  NOT-READY free disk ${hr_free:-unknown} KiB, under twice $hr_newest ($hr_need KiB)"
    fi
    backup_age_line
  fi
}

# The backup age line (design, "Readiness inputs"): the checkpoint of the
# snapshot restore --newest would restore from the roots that answered. The
# pack's sd_db.backup.newest_restorable runs restore_newest's own walk, less
# the restore, under the pack's interpreter, as this repository opens no
# database (tests/test_one_store.py): newest checkpoint first, a local copy
# of each, its files hashed against the manifest, the schema stop,
# _check_backup and check_restorable (pack sd:6323). On the share the checks
# took 200 s; on a local copy of the 871 MB snapshot 1 s, and the copy 6 s.
# The whole line, with about 250 checkpoints read on the NAS, took 31 s to
# 62 s on the hub (2026-10-26), so it gets 180 s. `ok` under 24 h. Older, or
# none passing, is NOT-READY while the hub answers: its backups stalled. With
# the hub down it is the best there is, so `--`. A snapshot newer than this
# pack is NOT-READY either way: restore stops at it. A read that fails or
# times out is no age, and a pack without the walk no answer: `--`, never ok.
#
# The copies go in a folder this shell makes and removes, in a subshell with
# trap_tmp: the bound or a TERM kills Python before its own cleanup runs, and
# a copy of up to 871 MB stayed behind on each stalled probe (sd:6325).
backup_age_line() {
  # The first word after the folder is for the test's interpreter stub.
  # shellcheck disable=SC2016 # Python, not shell
  if ! hr_age=$(tmp=$(mktemp -d "${TMPDIR:-/tmp}/hub-ready-XXXXXX") && trap_tmp &&
       bound_step 180 "$SD_DB_PYTHON" -I -c 'import datetime, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
try:
    import sd_db.backup
except ImportError:
    pass
backup = sys.modules.get("sd_db.backup")  # the package names a function backup too
# Only this pack answers: a copy installed in the interpreter is no pack of this lib/.
if backup is None or not Path(backup.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve()):
    print("nolib")
    sys.exit(0)
if not hasattr(backup, "newest_restorable"):
    print("old")
    sys.exit(0)
tempfile.tempdir = sys.argv[4]  # the walk copies each candidate under it
found = backup.newest_restorable(list(filter(None, sys.argv[3].splitlines())))
if found.newer is not None:
    print("newer", found.newer[1], backup.SCHEMA_VERSION, found.newer[0])
elif found.snapshot is None:
    print("none")
else:
    age = datetime.datetime.now(datetime.timezone.utc) - found.taken_at
    print(int(age.total_seconds()), found.taken_at.isoformat(), found.snapshot)' "$SD_PACK_ROOT/lib" backup-age "$hr_listed" "$tmp" 2>/dev/null) ||
     [ -z "$hr_age" ]; then
    echo "  --      backup age not read: the snapshots were not checked under $SD_DB_PYTHON in time"
    return 0
  fi
  hr_secs=${hr_age%% *}
  hr_why="its backups have not reached the roots in 24 h"
  case "$hr_secs" in
    none) hr_what="backup age unknown: no snapshot under the roots that answered passes restore's checks" ;;
    nolib) echo "  --      backup age not read: $SD_DB_PYTHON imports no sd_db.backup from $SD_PACK_ROOT/lib"; return 0 ;;
    old) echo "  --      backup age not read: $SD_PACK_ROOT/lib has no sd_db.backup.newest_restorable (pack sd:6323); update the pack"; return 0 ;;
    newer)
      hr_rest=${hr_age#newer }
      hr_theirs=${hr_rest%% *}
      hr_rest=${hr_rest#* }
      echo "  NOT-READY backup age unknown: ${hr_rest#* } is schema $hr_theirs, newer than this pack (${hr_rest%% *}); restore --newest stops there: update the pack"
      return 0 ;;
    -[0-9]*|[0-9]*)
      hr_rest=${hr_age#* }
      hr_at="newest checkpoint ${hr_rest%% *} in ${hr_rest#* }"
      if [ "$hr_secs" -lt -300 ]; then
        hr_what="backup age unknown: $hr_at lies in the future"
        hr_why="a clock is wrong"
      elif [ "$hr_secs" -lt 86400 ]; then
        [ "$hr_secs" -ge 0 ] || hr_secs=0
        echo "  ok      backup age $((hr_secs / 3600)) h: $hr_at"
        return 0
      else
        hr_what="backup age $((hr_secs / 3600)) h, 24 h or more: $hr_at"
      fi ;;
    *) echo "  --      backup age not read: $hr_age"; return 0 ;;
  esac
  if hub_answers "$hr_hub" "$hr_hub_port" "${PROMOTE_PROBE_SECONDS:-30}"; then
    echo "  NOT-READY $hr_what; the hub answers, so $hr_why"
  else
    echo "  --      $hr_what; the hub does not answer, so promote restores the newest there is and its report names the checkpoint"
  fi
}

promote_refuse() { echo "promote: refused: $*" >&2; exit 1; }

# `sd-db backup` takes the first free name of the UTC day, so each name a root
# on stdin holds for today or later is held in $1 too, as an empty folder: the
# additive NAS copy changes nothing on the NAS for it, and retention leaves it.
# Prints each NAS root ($2, one per line) it cannot list, as today's names
# there are not held, and each snapshot in $1, of any day, that differs from
# the one of its name in the NAS hourly root, where the hourly copy would
# overwrite it. `sd-db backup` writes its manifest last. The roots are $3,
# one per line, not stdin: bound_step gives the command /dev/null. Bounded, as
# it lists the NAS roots and reads manifests there; a timeout is a failure,
# never a root with nothing to hold (sd:4816).
hold_names() { # dest nas-roots roots
  bound_step 60 python3 -c 'import datetime, os, re, sys
dest, nas = sys.argv[1], sys.argv[2].splitlines()
today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
def manifest(folder):
    try:
        with open(os.path.join(folder, "backup-manifest.json"), "rb") as f:
            return f.read()
    except OSError:
        return None
for root in filter(None, sys.argv[3].splitlines()):
    try:
        names = os.listdir(root)
    except OSError:
        if root in nas:
            print(root + " cannot be listed")
        continue
    for name in names:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}([.][0-9]+)?", name):
            continue
        held = os.path.join(dest, name)
        if name[:10] >= today:
            os.makedirs(held, exist_ok=True)
        pair = root in nas and os.path.basename(root) == "sd-backups-hourly"
        if pair and os.path.isdir(held) and os.listdir(held) and (
                manifest(held) is None or manifest(held) != manifest(os.path.join(root, name))):
            print(held + " is not the snapshot of that name in " + root + "; move it aside")' "$1" "$2" "$3"
}

# Step 4, 5 and the seed are the ones that move files; each first records what
# it will move, so a rerun finds it.
cmd_promote() {
  load_profile
  echo "profile : $PROFILE"
  if [ "$PROMOTE_DRILL" = 1 ]; then
    [ "$PROMOTE_UNDO" = 0 ] || promote_refuse "--drill and --undo do not go together"
    promote_drill
    return 0
  fi
  if [ "$PROMOTE_UNDO" = 1 ]; then
    [ -z "$PROMOTE_FROM" ] || promote_refuse "--from belongs to a promotion, not to --undo"
    [ ! -f "$PROMOTE_MARKER" ] || promote_refuse "$PROMOTE_MARKER names step $(marker_get step): finish the promotion first"
    # The undo's own marker; the helpers read PROMOTE_MARKER.
    PROMOTE_MARKER=$UNDO_MARKER
  fi
  step=$(marker_get step)
  if [ "$APPLY" -ne 1 ] && [ "$PROMOTE_UNDO" = 1 ]; then
    echo "mode    : DRY RUN — nothing will change; re-run with --apply"
    if [ -n "$step" ]; then echo "marker  : $PROMOTE_MARKER, at step $step"; fi
    if hub_holder; then echo "role    : this machine holds the hub role"; else echo "role    : this machine does not hold the hub role"; fi
    echo "steps   : 1 stop the hub role and write the hand-back snapshot, 2 hub.json back and the tailnet name given up,"
    echo "          3 the new hub serves that snapshot, 4 delete the local records, 5 update satellite, 6 prove"
    return 0
  fi
  if [ "$APPLY" -ne 1 ]; then
    echo "mode    : DRY RUN — nothing will change; re-run with --apply"
    if [ -n "$step" ]; then echo "marker  : $PROMOTE_MARKER, at step $step"; fi
    echo
    hub_ready
    echo
    echo "steps   : 1 preflight, 2 drain the lanes, 3 marker, 4 hub.json aside, 5 restore --newest,"
    echo "          seed the hourly root, 7 take the hub's tailnet name, 8 install the hub role, 9 prove and report,"
    echo "          then hold while a NAS root cannot be listed (rerun --apply once it can)"
    return 0
  fi
  # Step 2: the lanes are held through refresh_drain.py, which runs this verb
  # again as its child, as follow does (sd:3100). Every apply holds them.
  if [ "${REPO_SYNC_LANES_HELD:-}" != 1 ]; then
    # The drain wants the verb first: `promote --apply`, however it was typed.
    for a in "$@"; do shift; [ "$a" = promote ] || set -- "$@" "$a"; done
    # shellcheck disable=SC2031 # ROOT moved only in hourly_destination's subshell
    exec python3 "$ROOT/local-repo-sync/refresh_drain.py" "$SELF" promote "$@"
  fi
  if [ "$PROMOTE_UNDO" = 1 ]; then
    promote_undo "$step"
    return 0
  fi
  if [ -z "$step" ] && [ -f "$PROMOTE_MARKER" ]; then
    # A marker with no step was cut short before step 3 ended: nothing moved.
    rm -f "$PROMOTE_MARKER"
  fi
  if [ -z "$step" ]; then
    # Step 1: nothing moves until every check passes.
    [ -e "$SD_HUB_CONFIG" ] || promote_refuse "no $SD_HUB_CONFIG: this machine is not a satellite. An old hub becomes one first: REFERENCE.md, 'Hub failover'"
    [ ! -e "$SD_DB" ] || promote_refuse "a database is here already, $SD_DB, beside $SD_HUB_CONFIG; move one aside by hand"
    # shellcheck disable=SC2046 # two words, host and port
    set -- $(hub_named "$SD_HUB_CONFIG")
    [ -n "${1:-}" ] || promote_refuse "$SD_HUB_CONFIG names no hub"
    if hub_answers "$1" "$2" "${PROMOTE_PROBE_SECONDS:-30}"; then
      promote_refuse "the hub $1:$2 answers; promote only a dead hub's satellite"
    fi
    ready=$(hub_ready)
    printf '%s\n' "$ready"
    if printf '%s\n' "$ready" | grep -q 'NOT-READY'; then
      promote_refuse "a hub-ready line is not ok; nothing moved"
    fi
    # Step 3: one write, so a marker always names its step.
    mkdir -p "$(dirname "$PROMOTE_MARKER")"
    printf 'hub=%s\nport=%s\nstep=4\n' "$1" "$2" > "$PROMOTE_MARKER.new"
    mv "$PROMOTE_MARKER.new" "$PROMOTE_MARKER"
    step=4
  fi
  hub=$(marker_get hub)
  if [ "$step" = 4 ]; then
    moved=$(marker_get moved)
    if [ -z "$moved" ]; then
      moved="$SD_HUB_CONFIG.promoted-$(date -u +%Y%m%dT%H%M%SZ)"
      marker_set moved "$moved"
    fi
    # A kill after the move and before the marker: the file is already aside.
    if [ -e "$SD_HUB_CONFIG" ]; then mv "$SD_HUB_CONFIG" "$moved"; fi
    echo "step 4  : $SD_HUB_CONFIG moved to $moved"
    marker_set step 5
    step=5
  fi
  if [ "$step" = 5 ]; then
    set --
    for pr in $(promote_roots | tr ' ' '\001'); do set -- "$@" "$(printf '%s' "$pr" | tr '\001' ' ')"; done
    rc=0
    # Bounded: it reads the snapshot off the NAS, and a stalled share would
    # hold the run (sd:4816). A copy gets 30 min where a listing gets 10 s;
    # a timeout is a failed restore, handled as one.
    out=$(bound_step 1800 "$SD_PACK_ROOT/bin/sd-db" restore --newest "$@" 2>&1) || rc=$?
    printf '%s\n' "$out"
    if [ "$rc" -ne 0 ]; then
      if [ ! -e "$SD_DB" ]; then
        # Nothing restored: back to the satellite this machine was.
        mv "$(marker_get moved)" "$SD_HUB_CONFIG"
        rm -f "$PROMOTE_MARKER"
        echo "promote: restore --newest failed (exit $rc); nothing restored, $SD_HUB_CONFIG is back" >&2
      else
        echo "promote: restore --newest failed (exit $rc) after it wrote $SD_DB; rerun promote --apply to restore again" >&2
      fi
      exit 1
    fi
    snapshot=$(printf '%s\n' "$out" | sed -n 's/^sd-db: restored \(.*\) (checkpoint \(.*\)) to .*/\1/p' | tail -1)
    taken=$(printf '%s\n' "$out" | sed -n 's/^sd-db: restored .* (checkpoint \(.*\)) to .*/\1/p' | tail -1)
    marker_set snapshot "$snapshot"
    marker_set taken "$taken"
    marker_set released "$(printf '%s\n' "$out" | sed -n 's/^sd-db: released .*: //p' | tail -1)"
    unread=""
    for pr in "$@"; do
      ! printf '%s\n' "$out" | grep -qF "sd-db: refused $pr: " || unread="${unread:+$unread }$pr"
    done
    marker_set unread "$unread"
    marker_set step 6
    step=6
  fi
  if [ "$step" = 6 ]; then
    # The seed (sd:4012 note 18111): the hourly job names each snapshot after
    # the newest in its local root. An empty root restarts the day's numbers,
    # and the additive NAS copy then writes into the NAS directories of the
    # same names. The restored snapshot in the local root continues them.
    snapshot=$(marker_get snapshot)
    dest=$(hourly_destination) || dest=
    # As hub-ready probes it: only exit 1 says missing; a timeout or another
    # failure is no answer.
    dest_rc=0
    [ -z "$dest" ] || bound_step 10 test -d "$(dirname "$dest")" || dest_rc=$?
    if [ -z "$dest" ] || [ "$dest_rc" -eq 1 ]; then
      promote_refuse "the hourly job file names no local root to seed; set SD_DB_BACKUP_HOURLY_DESTINATION there, then rerun"
    elif [ "$dest_rc" -ne 0 ]; then
      promote_refuse "the hourly backup root's parent did not answer (exit $dest_rc): $dest; rerun"
    fi
    seeded="$dest/$(basename "$snapshot")"
    seed_rc=0
    bound_step 10 test -d "$seeded" || seed_rc=$?
    case $seed_rc in
      0|1) ;;
      *) promote_refuse "the seed $seeded did not answer (exit $seed_rc); rerun" ;;
    esac
    if [ "$seed_rc" -eq 1 ]; then
      bound_step 10 mkdir -p "$dest" || promote_refuse "could not make $dest (exit $?); rerun"
      stale=$(rm_target "$seeded.seeding" "$dest") ||
        promote_refuse "will not delete $seeded.seeding; the hourly root must be a local folder off the NAS"
      [ -z "$stale" ] || rm -rf -- "${stale:?}"
      # The snapshot is on the NAS: a stalled share ends at the bound, and
      # the rerun deletes the part copy.
      if ! bound_step 1800 cp -R "$snapshot" "$seeded.seeding" || ! mv "$seeded.seeding" "$seeded"; then
        promote_refuse "could not copy $snapshot into $dest; rerun"
      fi
    fi
    # A NAS root it cannot list now is listed again after the report.
    nas=$(nas_roots) || promote_refuse "could not read OFFSITE_VERIFY_ROOT for the NAS roots; rerun"
    hold_names "$dest" "$nas" "$PROMOTE_FROM$nas" >/dev/null ||
      promote_refuse "could not hold the NAS snapshot names in $dest (exit $?); rerun"
    echo "seed    : $seeded"
    marker_set step 7
    step=7
  fi
  if [ "$step" = 7 ]; then
    # The words count only with exit 0: a probe that fails is no answer.
    fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd-db" fence 2>&1) || fence="exit $?: $fence"
    holder=0
    case "$fence" in
      "exit "*) ;;
      *"fence: off:"*)
        promote_refuse "sd.hub_name is unset in the restored database, so no machine can hold the role: sd config set sd.hub_name $hub, then rerun" ;;
      *"fence: holder:"*) holder=1 ;;
    esac
    if [ "$holder" != 1 ]; then
      short=${hub%%.*}
      held=$(bound_step 60 tailscale status --json 2>/dev/null | python3 -c 'import json, sys
want = sys.argv[1].lower()
try:
    status = json.load(sys.stdin)
except ValueError:
    print("?")
    sys.exit()
for peer in (status.get("Peer") or {}).values():
    names = [peer.get("HostName") or "", (peer.get("DNSName") or "").split(".")[0]]
    if want in (n.lower() for n in names):
        print(peer.get("DNSName") or peer.get("HostName"))
        break' "$short")
      if [ "$held" = "?" ]; then
        promote_refuse "tailscale status did not answer; rerun once Tailscale is up"
      elif [ -n "$held" ]; then
        echo "promote: the tailnet node $held still holds the name $short." >&2
        echo "  Stop that machine first: power it off, or unload its sd-serve and lane agents." >&2
        echo "  If you cannot reach it, remove it in the Tailscale admin console." >&2
        echo "  Then rename or remove it in the admin console, and rerun: $(basename "$SELF") promote --apply" >&2
        exit 1
      fi
      bound_step 60 tailscale set "--hostname=$short" || promote_refuse "tailscale set --hostname=$short failed; rerun"
      fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd-db" fence 2>&1) || fence="exit $?: $fence"
      case "$fence" in
        "exit "*) promote_refuse "the fence does not read holder after the rename: $fence; rerun" ;;
        *"fence: holder:"*) ;;
        *) promote_refuse "the fence does not read holder after the rename: $fence; rerun" ;;
      esac
    fi
    echo "step 7  : $fence"
    marker_set step 8
    step=8
  fi
  if [ "$step" = 8 ]; then
    # The stages read the fence themselves, so they add the role only now.
    for st in sd cron agents; do
      sh "$SELF" update "$st" --apply || promote_refuse "the $st stage did not finish; rerun"
    done
    # A stage that cannot read the fence skips the role and still exits 0;
    # so a fresh probe here, and launchd for each label below.
    HUB_HOLDER=""
    hub_holder || promote_refuse "the hub role is not installed: sd-db fence does not read holder now; rerun"
    marker_set step 9
    step=9
  fi
  # Step 9: one session on this machine's sd-serve, by the hub's name. Asked
  # on every run: a rerun here may follow a change of holder. The session must
  # read this machine's own restore row, not any database a server by that name holds.
  HUB_HOLDER=""
  hub_holder || promote_refuse "this machine does not hold the hub role now (sd-db fence); rerun once it does"
  # Each role label, by launchd and not by its plist, on every run (round 4):
  # the cron stage writes a plist before its bootstrap and logs a failed one
  # without failing, and a reboot after step 8 can drop one. A gap sends the
  # marker back to step 8, whose stages load it. Only print's 113 is "not loaded".
  # A runner the cron stage holds (runner_hold) is not installed: its steps,
  # role labels too, run on their own calendars (sd:13704).
  seed_dir=$(cron_jobs_dir 2>/dev/null) || seed_dir=""
  runner_hold "$(hub_role_labels cron)" >/dev/null
  for hr_label in $(hub_role_labels agent) $(hub_role_labels cron | sed "s/^/$LABEL_PREFIX.cron./"); do
    ! printf '%s\n' $held_runners | sed "s/^/$LABEL_PREFIX.cron./" | grep -qxF -- "$hr_label" || continue
    if [ -f "$HOME/Library/LaunchAgents/$hr_label.plist" ]; then
      lr=0
      launchctl print "gui/$(id -u)/$hr_label" >/dev/null 2>&1 || lr=$?
      case "$lr" in
        0) continue ;;
        113) marker_set step 8
             promote_refuse "the hub role is not running: launchd has not loaded $hr_label; rerun, and the stages load it again" ;;
        *) promote_refuse "could not ask launchd whether $hr_label is loaded (launchctl print exited $lr); rerun" ;;
      esac
    fi
    marker_set step 8
    # A hub profile installs what it lists; the role adds nothing to it.
    if sd_in_profile; then
      promote_refuse "the hub role is not installed: no $hr_label plist, and this hub profile does not list it; add it to $PROFILE.agent or $PROFILE.cron, then rerun"
    fi
    promote_refuse "the hub role is not installed: no $hr_label plist; rerun"
  done
  port=$(marker_get port)
  if ! "$SD_DB_PYTHON" -I -c 'import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from sd_db import database, hub, remote
row = "SELECT body FROM state WHERE kind = ? AND key = ?"
local = database.open_local(Path(sys.argv[4]), write=False, create=False)
try:
    want = local.execute(row, ("restore", sys.argv[5])).fetchone()
finally:
    local.close()
session = remote.connect(sys.argv[2], int(sys.argv[3]), None, token="", write=False,
                         timeout=hub.CONNECT_TIMEOUT, answer_timeout=hub.ANSWER_TIMEOUT)
try:
    got = session.execute(row, ("restore", sys.argv[5])).fetchone()
finally:
    session.close()
if want is None or got is None or tuple(got) != tuple(want):
    sys.exit("promote: the session on " + sys.argv[2] + " reached a database without this restore")' \
      "$SD_PACK_ROOT/lib" "$hub" "$port" "$SD_DB" "$(basename "$(marker_get snapshot)")" </dev/null; then
    promote_refuse "no session on $hub:$port reads this machine's database; check sd-serve (launchctl print gui/$(id -u)/$LABEL_PREFIX.sd-serve) and who holds $hub, then rerun"
  fi
  # The dashboard by its answer, not its label (sd:4661): its /health on the
  # loopback port, then over the private route the sd stage adds. A route or
  # an answer that is not there sends the marker back to step 8, whose stages
  # add the route and load the agent; an unread serve status is no answer.
  serve=""
  { command -v tailscale >/dev/null 2>&1 && serve=$(bound_step 60 tailscale serve status 2>/dev/null); } ||
    promote_refuse "could not read tailscale serve status for the dashboard's route; rerun once Tailscale is up"
  origin=$(printf '%s\n' "$serve" | sd_route_origin)
  if [ -z "$origin" ]; then
    held=$(printf '%s\n' "$serve" | sd_route_holder)
    marker_set step 8
    promote_refuse "the dashboard has no private route: tailscale serve https:$SD_DASHBOARD_HTTPS_PORT ${held:+serves $held, }not 127.0.0.1:$SD_DASHBOARD_PORT; free the port if it is held, then rerun, and the sd stage adds it"
  fi
  body=$(mktemp)
  for url in "http://127.0.0.1:$SD_DASHBOARD_PORT/health" "$origin/health"; do
    # Emptied first: curl writes no file it got no answer for, so the loopback's
    # body would stand in for the route's. Retried for a few seconds: step 8
    # may have just loaded the agent.
    : > "$body"
    code=$(curl -q -sS --max-time 10 --retry 5 --retry-delay 2 --retry-connrefused --retry-max-time 30 \
      -o "$body" -w '%{http_code}' "$url" 2>"$body.err") || code=000
    # The body counts only with curl's exit 0 and HTTP 200: a cut-off answer is no answer.
    if [ "$code" = 200 ] && grep -q '"service": *"sd-dashboard"' "$body" && grep -q '"ok": *true' "$body"; then
      echo "step 9  : the dashboard answers on $url"
      continue
    fi
    if [ "$code" = 000 ]; then
      why=$(head -1 "$body.err")
      why="no answer${why:+: $why}"
    elif grep -q '"service": *"sd-dashboard"' "$body"; then
      why="HTTP $code, unhealthy: $(sd_health_reason "$body")"
    elif grep -q 'Untrusted dashboard host' "$body"; then
      why="HTTP $code, Untrusted dashboard host: the service runs a local-only configuration; see the private front door in $SD_PACK_ROOT/dashboard/RUNTIME.md"
    else
      why="HTTP $code and not its health body"
    fi
    rm -f "$body" "$body.err"
    marker_set step 8
    promote_refuse "the dashboard does not answer on $url ($why); check $LABEL_PREFIX.sd-dashboard and ~/Library/Logs/$LABEL_PREFIX.sd-dashboard.err, then rerun, and step 8's stages run again"
  done
  rm -f "$body" "$body.err"
  echo
  echo "hub failover report"
  echo "  snapshot    : $(marker_get snapshot)"
  echo "  checkpoint  : $(marker_get taken); writes after this time are lost"
  echo "  not backed up, so lost: evidence/ jev-corpus/ jev-snapshots/ runner-ending/ runtime-backups/ runtimes/ ship-locks/ and the lane queues"
  echo "  leases released: $(marker_get released)"
  [ -z "$(marker_get unread)" ] ||
    echo "  not read    : $(marker_get unread); a newer snapshot there is not in this restore"
  echo "  hub.json    : $(marker_get moved)"
  echo "  lanes       : enqueue each NULL-host repository's open pull requests again (sd-ship lane enqueue)"
  echo "  dispatch stays paused: read this, then run sd restore resume"
  role_accounts login
  # The hold step: a NAS root not listed holds names of today this machine's
  # hourly job may take again, and the NAS copy would overwrite them; so does
  # a snapshot the job took here while it waited. The marker stays, and
  # offsite-verify refuses the copies while it exists.
  dest=$(hourly_destination) || dest=
  [ -n "$dest" ] || promote_refuse "the hourly job file names no local root; set SD_DB_BACKUP_HOURLY_DESTINATION there, then rerun"
  # A failed read of the NAS roots is no answer, not none to hold.
  nas=$(nas_roots) || promote_refuse "could not read OFFSITE_VERIFY_ROOT for the NAS roots; rerun"
  unheld=$(hold_names "$dest" "$nas" "$nas") ||
    promote_refuse "could not hold the NAS snapshot names in $dest (exit $?); rerun"
  if [ -n "$unheld" ]; then
    marker_set step hold
    echo "promote: paused: the hub serves; the NAS copies wait until promote --apply runs again after this:" >&2
    printf '%s\n' "$unheld" | sed 's/^/  /' >&2
    exit 1
  fi
  rm -f "$PROMOTE_MARKER"
}

# The hand-back (design, "How the records leave"): a promoted satellite gives
# the role to a repaired or new hub and deletes the records it held. Each step
# moves state once and the marker names the next, as in promote; the records
# go only after the new hub serves the hand-back snapshot.
undo_restart() { # why
  echo "promote --undo: $1; the hub role starts again, nothing was deleted" >&2
  for st in sd cron agents; do sh "$SELF" update "$st" --apply || :; done
  # The stages log a failed bootstrap and go on, so launchd says what runs.
  for ul in $(hub_role_labels cron | sed "s/^/$LABEL_PREFIX.cron./") $(hub_role_labels agent); do
    launchctl print "gui/$(id -u)/$ul" >/dev/null 2>&1 ||
      echo "promote --undo: $ul did not start again; run $(basename "$SELF") update cron --apply and update agents --apply" >&2
  done
  rm -f "$PROMOTE_MARKER"
  exit 1
}

# The local roots the hub-role backup jobs wrote, the drill's home and the
# database folder, each passed to $1 as one word: no splitting, no glob.
undo_roots() { # function
  uh=$(hourly_destination) && un=$(job_destination sd-db-backup SD_DB_BACKUP_DESTINATION) ||
    promote_refuse "could not read a hub-role job's destination; fix its job file, then rerun"
  for ur in "$uh" "$un" "$DRILL_HOME" "$(dirname "$SD_DB")"; do
    [ -z "$ur" ] || "$1" "$ur"
  done
}

# A snapshot folder name as `sd-db backup` gives one: the pack's
# DATED_NAME, the day, then an unpadded .N.
undo_dated() { # name
  case "$1" in
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) return 0 ;;
    [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].[1-9]*)
      case "${1#*.}" in *[!0-9]*) return 1 ;; esac
      return 0 ;;
  esac
  return 1
}

# A folder `sd-db backup` wrote, and nothing since: it holds
# backup-manifest.json as a regular file with the fields the pack always
# writes (format sd-db-backup, version 1, a 32-hex run_id), and its entries
# match the folder as the pack's _check_backup reads it: every file by
# sha256, every folder, no link, nothing on another device; Finder's
# metadata a copy picks up is left out. A name alone proves nothing, and a
# file added later is not the pack's. Unreadable counts as not one: kept;
# so does a proof that does not end in its bound (sd:4816).
undo_snapshot() { # folder
  bound_step 120 python3 -c 'import hashlib, json, os, re, stat, sys
folder = sys.argv[1]
path = os.path.join(folder, "backup-manifest.json")
try:
    details = os.lstat(path)
    if not stat.S_ISREG(details.st_mode) or details.st_size > 16 * 1024 * 1024:
        sys.exit(1)
    with open(path, "rb") as f:
        value = json.loads(f.read())
    if not (isinstance(value, dict) and value.get("format") == "sd-db-backup"
            and type(value.get("version")) is int and value["version"] == 1
            and isinstance(value.get("run_id"), str) and re.fullmatch(r"[0-9a-f]{32}", value["run_id"])
            and isinstance(value.get("entries"), dict)):
        sys.exit(1)
    device = os.lstat(folder).st_dev
    found = {}
    for top, folders, files in os.walk(folder):
        for name in folders + files:
            entry = os.path.join(top, name)
            if re.fullmatch(r"\.DS_Store|\._.*", name):
                continue
            details = os.lstat(entry)
            if stat.S_ISLNK(details.st_mode) or details.st_dev != device:
                sys.exit(1)
            if entry == path:
                continue
            key = os.path.relpath(entry, folder)
            if stat.S_ISREG(details.st_mode):
                with open(entry, "rb") as f:
                    found[key] = hashlib.sha256(f.read()).hexdigest()
            elif stat.S_ISDIR(details.st_mode):
                found[key] = None
            else:
                sys.exit(1)
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if found == value["entries"] else 1)' "$1"
}

# Calls $2 on each item in root $1 that undo can name as hub-role output:
# the drill's home whole when it holds DRILL_MARK; in the database folder the
# database and its -wal, -shm and -journal files; in a backup root each
# folder with a dated name that undo_snapshot proves `sd-db backup` wrote.
# Anything else is not undo's to delete.
# Returns 2 when it cannot list a backup root: no answer, not none there.
undo_named() { # root function
  if [ "$1" = "$DRILL_HOME" ]; then
    [ ! -f "$1/$DRILL_MARK" ] || "$2" "$1"
  elif [ "$1" = "$(dirname "$SD_DB")" ]; then
    for un_e in "$SD_DB" "$SD_DB-wal" "$SD_DB-shm" "$SD_DB-journal"; do
      if [ -e "$un_e" ] || [ -L "$un_e" ]; then "$2" "$un_e"; fi
    done
  else
    # The folders in a bounded child: a root that leads onto a stalled share
    # ends at the bound, and no answer is no listing, not an empty root
    # (sd:4816). A name with a newline is no dated name, so one per line.
    # shellcheck disable=SC2016 # the child expands its own arguments
    un_list=$(bound_step 30 sh -c '{ [ -r "$1" ] && [ -x "$1" ]; } || exit 3
      for e in "$1"/*; do if [ -d "$e" ] && [ ! -L "$e" ]; then printf "%s\n" "${e##*/}"; fi; done' sh "$1") ||
      { echo "$1: cannot list it (exit $?)" >&2; return 2; }
    # In this shell, not a pipeline: a refusal in $2 must end the run. Only
    # digits, dashes and dots pass the grep, so the words neither split nor glob.
    for un_n in $(printf '%s\n' "$un_list" | grep -E '^[0-9][0-9.-]*$'); do
      if undo_dated "$un_n" && undo_snapshot "$1/$un_n"; then "$2" "$1/$un_n"; fi
    done
  fi
}

# Step 4 deletes only what undo_named names, each where rm_target proves it
# lies under $HOME and off the NAS: the NAS copies stay. Then the root goes
# if it is empty; one that is not is kept with what it holds. A path it
# cannot place stops the run.
undo_delete() { # root
  ud_rc=0; ud_real=$(rm_target "$1" "$HOME") || ud_rc=$?
  case $ud_rc in
    0) [ -n "$ud_real" ] || return 0 ;;
    1) echo "kept    : $1"; return 0 ;;
    *) promote_refuse "could not tell where $1 lies; rerun" ;;
  esac
  undo_named "$1" undo_rm || promote_refuse "could not list $1; rerun"
  [ -e "$1" ] || return 0
  # A root that is a link stays: rmdir takes no link, and its target is
  # where the items were.
  if [ -L "$ud_real" ]; then echo "kept    : $1 (a link)"; return 0; fi
  # The empty folders promote's hold step left hold nothing: rmdir takes
  # only an empty one, so any other stays.
  for ud_e in "$ud_real"/*; do
    if [ -d "$ud_e" ] && [ ! -L "$ud_e" ] && undo_dated "${ud_e##*/}"; then rmdir -- "$ud_e" 2>/dev/null || :; fi
  done
  ud_held=
  for ud_e in "$ud_real"/* "$ud_real"/.[!.]* "$ud_real"/..?*; do
    if [ -e "$ud_e" ] || [ -L "$ud_e" ]; then ud_held=1; echo "  holds : $ud_e"; fi
  done
  if [ -n "$ud_held" ]; then
    echo "kept    : $1 (not empty)"
  else
    rmdir -- "${ud_real:?}" || promote_refuse "could not remove the empty $ud_real; rerun"
    echo "deleted : $ud_real"
  fi
}

undo_rm() { # item
  ur_rc=0; ur_real=$(rm_target "$1" "$HOME") || ur_rc=$?
  case $ur_rc in
    0) if [ -n "$ur_real" ]; then
         rm -rf -- "${ur_real:?}" || promote_refuse "could not delete $ur_real; rerun"
         echo "deleted : $ur_real"
       fi ;;
    1) echo "kept    : $1" ;;
    *) promote_refuse "could not tell where $1 lies; rerun" ;;
  esac
}

# Step 6 names an item step 4 should have deleted and is still there. The
# database is never left, wherever its folder lies: this machine would still
# hold the records.
undo_left() { # root
  if [ "$1" = "$(dirname "$SD_DB")" ]; then
    for ul_f in "$SD_DB" "$SD_DB-wal" "$SD_DB-shm" "$SD_DB-journal"; do
      ul_rc=0; ul_real=$(rm_target "$ul_f" "$HOME" 2>/dev/null) || ul_rc=$?
      [ "$ul_rc" = 0 ] && [ -z "$ul_real" ] || printf '%s\n' "$ul_f"
    done
    return 0
  fi
  ul_rc=0; ul_real=$(rm_target "$1" "$HOME" 2>/dev/null) || ul_rc=$?
  case $ul_rc in
    0) [ -z "$ul_real" ] || undo_named "$1" undo_left_item || printf '%s\n' "$1 (cannot list)" ;;
    1) ;;
    *) printf '%s\n' "$1 (cannot tell)" ;;
  esac
}

# The report names each root still here: what it holds is not proven
# undo's to delete, such as a snapshot a killed backup left without its
# manifest. The operator checks it by hand.
undo_kept() { # root
  if [ -e "$1" ] || [ -L "$1" ]; then echo "  kept        : $1 holds what undo cannot name as its own; check it by hand"; fi
}

undo_left_item() { # item
  uli_rc=0; uli_real=$(rm_target "$1" "$HOME" 2>/dev/null) || uli_rc=$?
  case $uli_rc in
    0) [ -z "$uli_real" ] || printf '%s\n' "$1" ;;
    1) ;;
    *) printf '%s\n' "$1 (cannot tell)" ;;
  esac
}

promote_undo() { # marker step
  step=$1
  if [ -z "$step" ]; then
    rm -f "$PROMOTE_MARKER"
    hub_holder || promote_refuse "this machine does not hold the hub role: no hub.json, $SD_DB here and sd-db fence reading holder; nothing to hand back"
    # Undo hands a standby's role back; a hub profile runs the role as its own.
    ! sd_in_profile || promote_refuse "this hub profile holds the role as the hub, not as a promoted standby; demote it instead: REFERENCE.md, 'Hub failover'"
    # shellcheck disable=SC2012 # the stamp sorts; the newest promotion is the one held
    moved=$(ls -d "$SD_HUB_CONFIG".promoted-* 2>/dev/null | sort | tail -1)
    [ -n "$moved" ] || promote_refuse "no $SD_HUB_CONFIG.promoted-* to put back"
    # shellcheck disable=SC2046 # two words, host and port
    set -- $(hub_named "$moved")
    [ -n "${1:-}" ] || promote_refuse "$moved names no hub"
    nas=$(PROMOTE_FROM=""; promote_roots | sed -n 1p)
    [ -n "$nas" ] || promote_refuse "no NAS hourly root: set OFFSITE_VERIFY_ROOT in $(st_config_dir mirror-sync)/.env"
    # Never created here: a share that is not mounted has no such folder.
    # Bounded, as hub-ready's probes are: only exit 1 says it is not there;
    # a stalled share is no answer (sd:4816).
    un_rc=0
    bound_step 10 test -d "$nas" || un_rc=$?
    case $un_rc in
      0) ;;
      1) promote_refuse "the NAS hourly root $nas is not there; mount the share, then rerun" ;;
      *) promote_refuse "the NAS hourly root $nas did not answer (exit $un_rc); rerun once the share answers" ;;
    esac
    mkdir -p "$(dirname "$PROMOTE_MARKER")"
    printf 'hub=%s\nport=%s\nmoved=%s\nnas=%s\nstep=1\n' "$1" "$2" "$moved" "$nas" > "$PROMOTE_MARKER.new"
    mv "$PROMOTE_MARKER.new" "$PROMOTE_MARKER"
    step=1
  fi
  hub=$(marker_get hub)
  port=$(marker_get port)
  moved=$(marker_get moved)
  # hub.json aside before the deletion: sd writes here may have landed after
  # the snapshot, so it no longer holds every record. Take a new one.
  if { [ "$step" = 2 ] || [ "$step" = 3 ]; } && [ -e "$moved" ]; then
    echo "step $step  : $moved is aside, so writes may follow the snapshot; a new one is taken"
    marker_set step 1
    step=1
  fi
  if [ "$step" = 1 ] && [ ! -e "$moved" ]; then
    # Killed after hub.json went back: no write followed the snapshot.
    [ -n "$(marker_get snapshot)" ] || promote_refuse "$moved is gone and no snapshot is recorded; put it back, then rerun"
  elif [ "$step" = 1 ]; then
    # Step 1: no hub-role job or agent runs after the hand-back snapshot. A
    # job that is running holds its lock, and its uninstall refuses. A label
    # launchd still runs is stopped whether or not its plist is there.
    for uj in $(hub_role_labels cron); do
      "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall "$uj" </dev/null ||
        undo_restart "the $uj job did not stop; rerun once its run ends"
    done
    # A satellite's own build-dispatch stops here too, and its next cron
    # stage starts it again (sd:7932). Every role agent is hub-only, so a
    # satellite runs none of them, even one its profile lists: each stops
    # before the snapshot.
    for ua in $(hub_role_labels agent); do
      [ -f "$HOME/Library/LaunchAgents/$ua.plist" ] || launchctl print "gui/$(id -u)/$ua" >/dev/null 2>&1 || continue
      if agent_bootout "$ua"; then rm -f "$HOME/Library/LaunchAgents/$ua.plist"; else undo_restart "$ua did not stop"; fi
    done
    # cron-jobs.sh uninstall removes the plist even when its bootout fails, so
    # launchd, not the plist, says each label stopped (round 4). Only print's
    # 113 is "not loaded"; any other answer is none.
    for ul in $(hub_role_labels cron | sed "s/^/$LABEL_PREFIX.cron./") $(hub_role_labels agent); do
      lr=0
      launchctl print "gui/$(id -u)/$ul" >/dev/null 2>&1 || lr=$?
      case "$lr" in
        113) ;;
        0) undo_restart "launchd still runs $ul; rerun once it stops" ;;
        *) undo_restart "could not ask launchd whether $ul stopped (launchctl print exited $lr)" ;;
      esac
    done
    nas=$(marker_get nas)
    out=$(bound_step 900 "$SD_PACK_ROOT/bin/sd-db" backup --destination "$nas" --no-row-prune 2>&1) ||
      undo_restart "the hand-back snapshot failed: $out"
    printf '%s\n' "$out"
    snapshot=$(printf '%s\n' "$out" | sed -n 's/^sd-db backup: \(.*\) — .*/\1/p' | tail -1)
    # The snapshot is on the NAS: a manifest test that does not answer is no manifest.
    un_rc=0
    [ -z "$snapshot" ] || bound_step 10 test -f "$snapshot/backup-manifest.json" || un_rc=$?
    case $un_rc in
      0) [ -n "$snapshot" ] || undo_restart "the backup named no snapshot with a manifest: $out" ;;
      1) undo_restart "the backup named no snapshot with a manifest: $out" ;;
      *) undo_restart "the hand-back snapshot's manifest did not answer (exit $un_rc): $snapshot" ;;
    esac
    marker_set snapshot "$snapshot"
    # hub.json beside the database makes every sd command here refuse
    # (HubConflict) until step 4 deletes it, so no write follows the snapshot.
    mv "$moved" "$SD_HUB_CONFIG"
    echo "step 1  : $SD_HUB_CONFIG is back"
  fi
  if [ "$step" = 1 ]; then
    marker_set step 2
    step=2
  fi
  snapshot=$(marker_get snapshot)
  if [ "$step" = 2 ]; then
    # Step 2: the tailnet name goes back to this machine's own.
    bound_step 60 tailscale set --hostname= || promote_refuse "tailscale set --hostname= failed; rerun"
    echo "step 2  : the tailnet name ${hub%%.*} is given up"
    marker_set step 3
    step=3
  fi
  if [ "$step" = 3 ]; then
    # Step 3: three checks, and nothing is deleted unless each passes. The
    # fence reads the local database, opened as step 9 opens it: sd's own
    # open refuses it beside hub.json. Bounded: it reads the snapshot's
    # manifest off the NAS (sd:4816); a timeout deletes nothing.
    un_rc=0
    bound_step 120 "$SD_DB_PYTHON" -I -c 'import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from sd_db import database, hub, remote
local = database.open_local(Path(sys.argv[2]), write=False, create=False)
try:
    found = hub.role(local)
finally:
    local.close()
if found.state != "elsewhere":
    sys.exit(f"the fence here reads {found.state}, not elsewhere: {found.reason}")
snapshot = Path(sys.argv[5])
run_id = json.loads((snapshot / "backup-manifest.json").read_text())["run_id"]
try:
    session = remote.connect(sys.argv[3], int(sys.argv[4]), None, token="", write=False,
                             timeout=hub.CONNECT_TIMEOUT, answer_timeout=hub.ANSWER_TIMEOUT)
    try:
        newest = session.execute("SELECT key FROM state WHERE kind = ? ORDER BY timestamp DESC LIMIT 1",
                                 ("restore",)).fetchone()
        held = session.execute("SELECT 1 FROM state WHERE kind = ? AND key = ?", ("checkpoint", run_id)).fetchone()
    finally:
        session.close()
except Exception as error:
    sys.exit(f"the new hub {sys.argv[3]}:{sys.argv[4]} does not answer a session: {type(error).__name__}: {error}")
last = newest[0] if newest else "nothing"
if last != snapshot.name:
    sys.exit(f"the new hub last restored {last}, not the hand-back snapshot {snapshot.name}")
if held is None:
    sys.exit(f"the new hub holds no checkpoint {run_id}, the hand-back point")' \
      "$SD_PACK_ROOT/lib" "$SD_DB" "$hub" "$port" "$snapshot" || un_rc=$?
    if [ "$un_rc" -eq 124 ]; then
      promote_refuse "the hand-back checks did not answer in time; nothing deleted; rerun"
    elif [ "$un_rc" -ne 0 ]; then
      echo "promote --undo: refused; nothing deleted. On the new hub, as a satellite of $hub, run" >&2
      echo "  $(basename "$SELF") promote --apply: $snapshot is the newest snapshot there" >&2
      echo "  then rerun here: $(basename "$SELF") promote --undo --apply" >&2
      exit 1
    fi
    echo "step 3  : $hub serves the hand-back snapshot $snapshot"
    marker_set step 4
    step=4
  fi
  if [ "$step" = 4 ]; then
    # Step 4: rm -rf finishes what a killed run left.
    undo_roots undo_delete
    marker_set step 5
    step=5
  fi
  if [ "$step" = 5 ]; then
    # Step 5: the stage's exit does not say its install worked. Its dry run
    # after does, as for follow: no drift word, and its proof line.
    sh "$SELF" update satellite --apply || promote_refuse "update satellite --apply failed; rerun"
    sat=$(sh "$SELF" update satellite 2>&1) || sat="$sat
  FAILED  update satellite exited $?"
    printf '%s\n' "$sat"
    if printf '%s\n' "$sat" | grep -qE '^  (DIFFERS|MISSING|EXTRA|FAILED)' ||
       ! printf '%s\n' "$sat" | grep -q "matches the hub's"; then
      promote_refuse "the satellite stage did not prove this machine a satellite of $hub; rerun"
    fi
    # Step 1 stopped this host's own build-dispatch with the role; only a
    # cron stage would start it again (sd:7932). A rerun installs it again.
    # hub.json is back, so ask the role again: the answer cached above is
    # the promoted one.
    HUB_HOLDER=""
    if undo_own_dispatch && dispatch_pack_ok; then
      "$ROOT/local-cron-jobs/cron-jobs.sh" install build-dispatch </dev/null ||
        promote_refuse "the build-dispatch job did not install; rerun"
    fi
    marker_set step 6
  fi
  # Step 6: the proof the design names.
  left=$(undo_roots undo_left)
  [ -z "$left" ] || promote_refuse "still here after the delete: $left; rerun"
  # Asked before the marker goes, so a refusal leaves the run resumable.
  own_dispatch=no
  if undo_own_dispatch; then
    own_dispatch=yes
    HUB_HOLDER=""
    dispatch_pack_ok >/dev/null || own_dispatch=old
  fi
  rm -f "$PROMOTE_MARKER"
  echo
  echo "hand-back report"
  echo "  snapshot    : $snapshot"
  echo "  hub         : $hub:$port serves it"
  echo "  deleted     : the records and the snapshots sd-db backup wrote here; the NAS copies stay"
  # A root still here holds what undo cannot name as its own: say so.
  undo_roots undo_kept
  echo "  this machine: a satellite of $hub again"
  case "$own_dispatch" in
    yes) echo "  build-dispatch: this host's own job, installed again at step 5 (sd:7932)" ;;
    old) echo "  build-dispatch: this host's own job, not installed: the pack lacks $SD_DISPATCH_PACK_MIN (pack sd:7933); move it, then run update cron --apply" ;;
  esac
  role_accounts signout
}

# Whether this machine runs build-dispatch as its own job, not the role's:
# its profile or its host folder names it (sd:7932). A host folder that
# cannot be read is no answer, so the hand-back stops there. Call it in the
# main shell, not in $(...), so the refusal ends the run.
undo_own_dispatch() {
  uo_host=$(host_cron_jobs) ||
    promote_refuse "cannot list this host's cron jobs (cron-jobs/jobs/<host>/); rerun"
  { manifest cron; repo_cron_jobs; printf '%s\n' "$uo_host"; } | grep -qxF build-dispatch
}

# The drill (design, "Drill"): promote's steps 1, 5, 6 and 9 against a
# throwaway home. hub.json, launchd and Tailscale stay as they are. The home
# goes when the run ends, pass or fail; one a killed drill left goes first.
drill_cleanup() {
  if [ -n "${DRILL_SERVE:-}" ]; then kill "$DRILL_SERVE" 2>/dev/null || :; wait "$DRILL_SERVE" 2>/dev/null || :; fi
  drill_remove || echo "drill   : left $DRILL_HOME; remove it by hand" >&2
}

# The home goes only where rm_target proves it lies under the state folder
# and off the NAS, and whole only when it holds DRILL_MARK; else only empty.
drill_remove() {
  dr_real=$(rm_target "$DRILL_HOME" "${XDG_STATE_HOME:-$HOME/.local/state}") || return 1
  [ -n "$dr_real" ] || return 0
  if [ -f "$dr_real/$DRILL_MARK" ]; then
    rm -rf -- "${dr_real:?}"
  else
    rmdir -- "${dr_real:?}" 2>/dev/null || { echo "$DRILL_HOME: no $DRILL_MARK, so not a drill's home" >&2; return 1; }
  fi
}

drill_time() { # label start
  echo "$1: $(( $(date +%s) - $2 )) s"
}

promote_drill() {
  if [ -e "$DRILL_HOME" ]; then
    drill_remove || promote_refuse "drill: will not delete $DRILL_HOME, which a drill that did not finish left; remove it by hand"
    echo "drill   : removed $DRILL_HOME, which a drill that did not finish left"
  fi
  [ -e "$SD_HUB_CONFIG" ] || promote_refuse "no $SD_HUB_CONFIG: the drill runs on a standby satellite"
  began=$(date +%s)
  ready=$(hub_ready)
  printf '%s\n' "$ready"
  ! printf '%s\n' "$ready" | grep -q 'NOT-READY' || promote_refuse "drill: a hub-ready line is not ok"
  drill_time "step 1  : preflight" "$began"
  at=$(date +%s)
  # The marker first: a home killed before it is empty, and goes by rmdir.
  mkdir -p "$DRILL_HOME"
  : > "$DRILL_HOME/$DRILL_MARK"
  mkdir -p "$DRILL_HOME/home"
  # A signal exits, and so runs EXIT, as trap_tmp does.
  trap drill_cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  set --
  for pr in $(promote_roots | tr ' ' '\001'); do set -- "$@" "$(printf '%s' "$pr" | tr '\001' ' ')"; done
  # The live state and config folders stay out: the throwaway home is the
  # only place the restore writes. Bounded as promote's step 5 (sd:4816).
  out=$(bound_step 1800 env -u XDG_STATE_HOME -u XDG_CONFIG_HOME -u XDG_DATA_HOME HOME="$DRILL_HOME/home" \
    "$SD_PACK_ROOT/bin/sd-db" restore --newest "$@" 2>&1) || promote_refuse "drill: restore --newest failed (exit $?): $out"
  printf '%s\n' "$out"
  snapshot=$(printf '%s\n' "$out" | sed -n 's/^sd-db: restored \(.*\) (checkpoint .*) to .*/\1/p' | tail -1)
  [ -n "$snapshot" ] || promote_refuse "drill: restore --newest named no snapshot"
  drill_time "step 5-6: restore and settle" "$at"
  at=$(date +%s)
  db="$DRILL_HOME/home/.local/share/sd/sd.db"
  port=$("$SD_DB_PYTHON" -I -c 'import socket
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    print(s.getsockname()[1])') || promote_refuse "drill: no free loopback port"
  env -u XDG_STATE_HOME -u XDG_CONFIG_HOME -u XDG_DATA_HOME HOME="$DRILL_HOME/home" \
    "$SD_PACK_ROOT/bin/sd-db" serve --loopback --port "$port" --database "$db" </dev/null >"$DRILL_HOME/serve.log" 2>&1 &
  DRILL_SERVE=$!
  # One session reads the restore row the drill wrote, so it reached this copy.
  "$SD_DB_PYTHON" -I -c 'import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from sd_db import hub, remote, serve
db, token = Path(sys.argv[3]), Path(sys.argv[3] + serve.TOKEN_SUFFIX)
deadline = time.monotonic() + 30
while True:
    try:
        session = remote.connect("127.0.0.1", int(sys.argv[2]), db, token=serve.read_token(token), write=False,
                                 timeout=hub.CONNECT_TIMEOUT, answer_timeout=hub.ANSWER_TIMEOUT)
        break
    except Exception as error:
        if time.monotonic() > deadline:
            sys.exit(f"drill: no session on the loopback server: {type(error).__name__}: {error}")
        time.sleep(0.2)
try:
    row = session.execute("SELECT 1 FROM state WHERE kind = ? AND key = ?", ("restore", sys.argv[4])).fetchone()
finally:
    session.close()
if row is None:
    sys.exit("drill: the session reached a database without this restore")' \
    "$SD_PACK_ROOT/lib" "$port" "$db" "$(basename "$snapshot")" </dev/null ||
    promote_refuse "drill: the session failed; the server said: $(tail -3 "$DRILL_HOME/serve.log")"
  drill_time "step 9  : one session served" "$at"
  drill_time "total   " "$began"
  echo "drill   : passed on $snapshot; $DRILL_HOME is deleted"
  role_accounts drill
}

# ------------------------------------------------------------------ main ----

VERB=""
ARG=""
ARG2=""
FROM_NEXT=0
for a in "$@"; do
  if [ "$FROM_NEXT" = 1 ]; then PROMOTE_FROM="$PROMOTE_FROM$a
"; FROM_NEXT=0; continue; fi
  case "$a" in
    --apply) APPLY=1 ;;
    --from) [ "$VERB" = promote ] || die "--from belongs to promote"; FROM_NEXT=1 ;;
    --undo) [ "$VERB" = promote ] || die "--undo belongs to promote"; PROMOTE_UNDO=1 ;;
    --drill) [ "$VERB" = promote ] || die "--drill belongs to promote"; PROMOTE_DRILL=1 ;;
    --additive) ADDITIVE=1 ;;
    --fail-on-drift) FAIL_ON_DRIFT=1 ;;
    --stale-ok) STALE_OK=1 ;;
    --force) FORCE=1 ;;
    -h|--help|help)
      echo "usage: machine-setup.sh <verb> [args] [--apply]"
      echo "verbs: $VERBS"
      echo
      cat <<'HELPEOF'
  setup <profile>  provision a new machine and record the profile
                   profile is any <name> with a <name>.<kind> file in the
                   profile directory (see `profiles`)
  update [stage]   re-run the stages for this machine's recorded profile
                   a copied file (dotfile, .env, launch agent) that differs is
                   judged against what was last installed: STALE means the repo
                   moved and --apply refreshes it, DIFFERS means this machine
                   edited it and it is left alone
                   --force overwrites a DIFFERS dotfile or launch agent too,
                   keeping a .bak- copy; a .env is never overwritten, only
                   given the keys its template added
                   every copy goes to <config>/machine-setup/backups/<host>/;
                   --apply moves .bak- and .pre- copies found elsewhere in the
                   config folder there and removes copies over 30 days old
  capture          write this machine's current state back into its profile,
                   so a change made on one machine reaches the others
                   --additive writes roster entries that appeared and refuses
                   to write one away, exiting 3 if a removal was held. Skips
                   the stages that copy file content, where additive has no
                   meaning. This is what makes an unattended capture safe to
                   write: see profile-autocapture.sh
                   --apply actually writes; without it capture is a dry run
                   entries are regenerated; the comment block above the first
                   entry is carried across, comments between entries are not
                   when the profile directory is in a git checkout, refuses
                   to write from one behind its upstream, since
                   those commits may be what changed the manifests
                   --stale-ok writes anyway
                   a file it changes that git does not hold as it is keeps a
                   dated copy in backups/<host>/
  status           drift report: what the profile wants vs what is installed
                   --fail-on-drift exits 1 when drift exists (for cron);
                   in-place drift (DIFFERS) prints an SD_REPORT_ATTENTION
                   line per finding instead and alone exits 0
                   a drift report, not a convention-6 health status: it runs
                   every stage, so the health sweep leaves it out; exit 3
                   when there is no profile directory or no recorded profile
  promote          make this satellite the sd hub once the hub is dead
                   (sd:4012): refuses while the hub answers or a hub-ready
                   line is not ok; then holds the lanes, moves hub.json
                   aside, restores the newest verified snapshot under the
                   NAS roots and each --from DIR, seeds the hourly backup
                   root, takes the hub's tailnet name and installs the hub
                   role; while a NAS root cannot be listed the marker
                   stays at its hold step and the NAS copies refuse; a
                   rerun goes on at the step the promote-intent marker
                   names; its report lists each login to make by hand
                   (sd:5986); without --apply prints the hub-ready lines
                   --undo hands the role back from a promoted satellite:
                   stops the hub role, writes the hand-back snapshot to
                   the NAS hourly root, puts hub.json back and gives up the
                   tailnet name; once the new hub serves that snapshot, it
                   deletes the local records and runs `update satellite`,
                   and lists each login to sign out of by hand;
                   a rerun goes on at the step the promote-undo marker names
                   --drill rehearses steps 1, 5, 6 and 9 on a standby
                   satellite: restores the newest snapshot into a
                   throwaway home, serves it on loopback, opens one
                   session, prints each step's seconds, and deletes the
                   home, pass or fail; hub.json, launchd and Tailscale stay
  doctor           read-only sanity check: CLT, brew, docker, fnm, key
                   material, launchd agents, and which .env files still
                   need filling in on this machine; on a profile with an sd
                   agent, also the database (integrity_check), the
                   dashboard's tailscale route and its answer
                   over the HTTPS name, and the pack's lib/sd_db, the one
                   each sd interpreter imports, beside the database's
                   schema version; no
                   sqlite3 on PATH, the dashboard's origin under Funnel,
                   :8443 held by another route, a service config naming
                   another database, or an env.sh that fails when sourced,
                   is a FAIL
  doctor sd        those sd checks alone, exit 1 on any FAIL
  doctor gate      the nightly gate run: make check in a snapshot of this
                   checkout's head, then of the pack's, each inside
                   `sd gate run --max-wait 3600`; a pass or a real failure
                   is written to ~/.local/state/machine-setup/doctor-gate-last,
                   which hub-ready reads; a slot timeout exits 75, and it or
                   a signal writes nothing; exits 0 only on a pass
  test             run the unittest suite in tests/ (extra args go to unittest)
  upgrade          maintenance sweep: brew update/upgrade (casks with
                   --greedy, so self-updating ones move too, Claude Code's
                   claude-code@latest among them), brew cleanup, mas
                   upgrade, and each unpinned .release entry to its latest
                   tag (dry run without --apply, like everything else);
                   an apply logs each step as it starts and stops it at its
                   bound (300-1800 s, or MACHINE_SETUP_STEP_TIMEOUT seconds),
                   runs the rest, and exits 1 naming the steps that failed;
                   a step sudo refused for want of a terminal is deferred
  upgrade-report   cron flavor of upgrade: always applies, prints what got
                   upgraded / what failed / what is still outdated, with the
                   ai-apps inventory capture and the result of
                   the pack dashboard's `grants` probe; when nothing
                   is outdated it only runs the capture and the probe;
                   leftovers, a failed step or a missing grant print one
                   SD_REPORT_ATTENTION line for Reports and Today, and a
                   deferred step's leftovers each name the command to run
                   in a terminal; exits 1
                   when that quiet-week capture failed
  decommission     retire this machine: list dirty/unpushed repos, uninstall
                   cron jobs and manifest launch agents (--apply, after
                   typing "decommission" at an interactive prompt), and
                   print the manual sign-off list; destructive steps stay
                   manual. Without a usable profile it cannot name the launch
                   agents: it says so, still prints the list and exits 1
  profiles         list the supported profile names
  candidates [k]   read-only: what this machine COULD run that the profile
                   does not list yet —
                   service (docker services discovered under local-*, with
                   their published ports and any port they would fight over),
                   cron (jobs local-cron-jobs defines), agent (LaunchAgent
                   plists present here). k limits it to one of those

  --apply          actually make changes. WITHOUT IT EVERYTHING IS A DRY RUN,
                   which is the default so an unfamiliar machine can be
                   inspected before it is touched.
HELPEOF
      # Printed from $STAGES rather than spelled out: this list was already
      # wrong once (it predated the envs stage), and a help text that recites
      # an inventory drifts the moment the inventory changes.
      echo
      echo "stages, in order: $STAGES"
      cat <<'HELPEOF'
  pass one as the second argument to run it alone, e.g. `update brew`
  (obsidian is report-only: community plugins are installed from inside
  Obsidian, the stage just compares the vault against <profile>.obsidian)
  (iterm2 points iTerm2 at the synced prefs folder named in <profile>.iterm2;
  quit iTerm2 first, it rewrites its plist on quit)
  (prompts writes the shared system prompt into each coding agent's global
  instructions file — see local-agent-prompt)
  (system also compares Spotlight's privacy list with <profile>.spotlight:
  ok, MISSING or EXTRA per path. Reading it needs sudo and Full Disk Access
  for the terminal; without them it prints DEFER and goes on. --apply adds
  each missing path, then restarts mds once. It never removes a path.)

Profiles layer: common.<kind> applies everywhere, <profile>.<kind> adds to it;
a "!name" line in <profile>.<kind> drops common's entry name (or <tap>/name).
Kinds are tap, brew, cask, mas, service, cron, agent, macos, app, obsidian, iterm2,
spotlight, satellite, node, npm, mailto, release — plain lists with # comments. macos lines are
"<domain> <key> <type> <value>"; only keys listed there are ever touched or captured.
iterm2 holds a single folder path.
spotlight holds absolute paths; a leading ~ is this account's home.
node lists the node majors fnm keeps (none listed anywhere: 18, 20, 24); one line
may add "link" ("26 link") to point ~/.local/bin/node, npm and npx at fnm's newest
node of that major. release lines are "<bins> <owner/repo> <asset> [<tag>]": the
release stage puts each comma-listed bin of that GitHub release archive in
~/.local/bin; {version} and {tag} in <asset> take the tag; a <tag> pins it. npm lists
global npm CLIs (pkg or pkg@version) the tooling stage installs with the npm of
the brew manifest's node formula. mailto holds one bundle id, the profile's
before common's (neither: com.google.Chrome).

configuration (outside this repo; nothing private is committed here):
  $SYSTEM_TOOLS_CONFIG/machine-setup/
    profiles/       common.<kind> and <profile>.<kind> manifests
    dotfiles/       common/ and <profile>/ trees, copied into $HOME
    envs/           common/ and <profile>/ <folder>.env templates
    launchagents/   <label>.plist templates; @HOME@, @LABEL@, @ROOT@ and @PACK@
                    are replaced with $HOME, the label, this checkout's root
                    and the command pack checkout ($SD_PACK_ROOT)
    machine-setup.env  optional, sourced first; see machine-setup.env.example
    shell-env.example  optional, doctor's list of shell variables
    decommission.txt  optional, appended to that verb
  Start one with: cp -R local-machine-setup/examples/. <that folder>/

environment:
  SYSTEM_TOOLS_CONFIG     config root (default ${XDG_CONFIG_HOME:-~/.config}/system)
  MACHINE_SETUP_PROFILE_DIR, MACHINE_SETUP_DOTFILE_DIR, MACHINE_SETUP_ENV_DIR,
  MACHINE_SETUP_AGENT_DIR  override one of the four folders above
  SYSTEM_TOOLS_LABEL_PREFIX  launchd label prefix (default local.system-tools);
                          with OBSIDIAN_VAULT, set once in shared.env
  MACHINE_SETUP_PROFILE   override the recorded profile for one run
  MACHINE_SETUP_PROFILES  the profile names, space-separated, when the
                          profile directory should not decide them
  MACHINE_SETUP_STATE     state dir (default ~/.config/machine-setup)
  MACHINE_SETUP_AGENT_GLOBS  extra LaunchAgent label globs capture owns,
                          beyond <prefix>.* (space-separated)
  MACHINE_SETUP_CAPTURE_LOG  capture: a file to append each roster it writes
                          to, with the bytes' git blob hash (profile-autocapture.sh)
  MACHINE_SETUP_SSH_KEYS  doctor: ssh identity files under ~, any one of which
                          counts (space-separated); unset means not checked
  MACHINE_SETUP_PLACEHOLDER_EXPECTED  doctor: folders whose .env may keep
                          placeholder values (space-separated)
  OBSIDIAN_VAULT          vault path for the obsidian stage; unset skips it
                          (shared.env or the environment)
  MACHINE_SETUP_PYTHON    the python3 the obsidian stage reads the vault with
  MACHINE_SETUP_STEP_TIMEOUT  upgrade: one bound, in seconds, for every step
  MACHINE_SETUP_SUDO_CASKS  upgrade: casks an unattended run also upgrades
                          with the Keychain item's password, beyond those
                          brew info shows need sudo (space-separated)
  MACHINE_SETUP_RELEASE_BIN  release: where the bins go (default ~/.local/bin)
  MACHINE_SETUP_RELEASE_BASE  tests only: the URL that stands in for https://github.com
  MACHINE_SETUP_UNITY_ROOT    tests only: the folder that stands in for /Applications/Unity
  MACHINE_SETUP_UNITY_BASE    tests only: the URL that stands in for Unity's download site
  SD_ACCEPTANCE_PACK      test: the pinned pack the suite runs against;
                          unset hands the run to make test
  MACHINE_SETUP_TMPDISK_MB  tmpdisk: the RAM disk's size in MiB; unset turns
                          the stage off (sd:7092)
  MACHINE_SETUP_TMPDISK_VOLUMES  tests only: the folder that stands in for /Volumes
  MACHINE_SETUP_TMPDISK_GRACE  tests only: seconds the stage waits after it
                          unmarks the RAM disk to make it again (default 5)
  MACHINE_SETUP_TMPDISK_DRAIN  tmpdisk: the most seconds it then waits for a
                          busy RAM disk to empty (default 2700)
  MACHINE_SETUP_BULK_NAS  bulkmove: the NAS share's mount point; a satellite
                          moves its local bulk storage to repo-storage there
                          (sd:8242); unset turns the stage off
  MACHINE_SETUP_BULK_LOCAL  bulkmove: the local folder (default ~/repo-storage)
  MACHINE_SETUP_BULK_COPY_SECS  bulkmove: each copy's bound (default 21600)
  MACHINE_SETUP_CONFIG_REMOTE  repos: the private repository the config
                          folder is a clone of; --apply joins a folder that
                          is no clone yet (sd:9091); unset turns the join off
  MACHINE_SETUP_WORK_GITDIRS  repos: folders whose checkouts commit as
                          <config>/machine-setup/work.gitconfig's identity
                          (sd:13353); unset turns it off
  SD_LANE_ROOT            bulkmove: the lane root it keeps outside the
                          local folder (default sd.lane_root)
  SD_PACK_ROOT            the command pack checkout
                          (default ~/repos/platypeeps/sd-workflow)
  SD_DB_PYTHON            satellite: the interpreter sd_db runs under
                          (default the pack's .venv/bin/python)
  SD_DASHBOARD_PYTHON     doctor: another interpreter the dashboard may run
  SD_NOTIFY               hub-ready: the notify command sd-db reports with
                          (default notify on PATH)
  SD_DISPATCH_PACK_MIN    tests only: the pack commit build-dispatch needs
                          off the hub (default f6ace045c, pack sd:7933)
  SD_DASHBOARD_PORT, SD_DASHBOARD_HTTPS_PORT  sd: the dashboard's loopback
                          port and its tailscale serve port (8767, 8443)
  GENAI_TRACES_TAILNET_PORT  sd: the hub's tailscale serve port to
                          genai-traces' OTLP HTTP port, for satellites (4339)
  MACHINE_SETUP_SPOTLIGHT_PLIST  tests only: the plist that stands in for
                          Spotlight's VolumeConfiguration.plist
  MACHINE_SETUP_PLISTBUDDY  tests only: the PlistBuddy that edits it
  MACHINE_SETUP_SPOTLIGHT_SUDOERS  tests only: the Spotlight read drop-in
  MACHINE_SETUP_REPAIRS_SUDOERS  tests only: the repair drop-in doctor checks
  MACHINE_SETUP_SECURITY  tests only: the command that reads the Keychain
  MACHINE_SETUP_UV  tests only: the uv that installs sd-serve's python
  MACHINE_SETUP_TIMEOUT_SUDOERS  tests only: the sudo grace-period drop-in
  MACHINE_SETUP_NSMB_CONF  tests only: the file that stands in for /etc/nsmb.conf
  MACHINE_SETUP_APPLICATIONS_DIR  tests only: the folder capture's app scan
                          and the App Store sweep read (default /Applications)
  MACHINE_SETUP_LAUNCHDAEMONS_DIR  tests only: the folder that holds brew's
                          tailscale service plist (default /Library/LaunchDaemons)
HELPEOF
      exit 0
      ;;
    # A mistyped option used to fall into the arm below as an argument, so
    # `status --fail-on-drft` ran and never failed on drift (sd:3545). `test`
    # hands its options to unittest.
    --*) [ "$VERB" = test ] || die "unknown option $a (see: $(basename "$0") help)" ;;
    *)
      if [ -z "$VERB" ]; then
        case " $VERBS " in *" $a "*) VERB="$a" ;; esac
      elif [ -z "$ARG" ]; then ARG="$a"; elif [ -z "$ARG2" ]; then ARG2="$a"; fi ;;
  esac
done

case "$VERB" in
  setup)
    [ -n "$ARG" ] || { require_config; die "setup needs a profile: $(known_profiles | tr '\n' ' ' | sed 's/ $//' | sed 's/ /, /g')"; }
    cmd_setup "$ARG" "$ARG2"
    ;;
  update)  cmd_update "$ARG" ;;
  capture) cmd_capture ;;
  status)  cmd_status ;;
  promote) cmd_promote "$@" ;;
  candidates) cmd_candidates "$ARG" ;;
  profiles) cmd_profiles ;;
  doctor)
    case "$ARG" in
      "") cmd_doctor ;;
      sd) cmd_doctor_sd ;;
      gate) cmd_doctor_gate ;;
      *)  die "doctor takes no argument, 'sd' for the database and dashboard checks alone, or 'gate' for the nightly gate run" ;;
    esac
    ;;
  # Python, not sh, for the same reason local-repo-sync tests
  # a shell script from Python: the CI wrapper asserts a unittest summary and
  # refuses skips. PYTHON is CI's venv; a machine runs it with its own.
  # The suite seeds its fixture database through sd_db -- nothing outside
  # the library opens the database or creates a table, and
  # tests/test_one_store.py greps the repository to keep it so --
  # so the pack's lib/, the sd_db doctor reads, goes on PYTHONPATH (sd:3279).
  test)
    shift
    [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" machine-setup "$@"
    export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  upgrade) cmd_upgrade ;;
  upgrade-report) cmd_upgrade_report ;;
  decommission) cmd_decommission ;;
  *)
    echo "usage: $(basename "$0") <verb> [args] [--apply]" >&2
    echo "verbs: $VERBS  (help describes each)" >&2
    exit 1
    ;;
esac
