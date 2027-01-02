#!/bin/sh
# shellcheck disable=SC2034 # the sourced parts read these globals (sd:13792)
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
HARDEN_DIRS=".codex .claude .gemini .aws .config/gh .config/gcloud .ssh .gito .copilot"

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
# sd-serve's python, once python_firewall proved the firewall allows it in
# this run; empty, never inherited, until then (sd:13879 ruling #137010).
PY_FW_APP=
# Set when a managed profile refused that allow (sd:16171).
PY_FW_MANAGED=
# Additive capture. Writes a manifest entry that appeared; refuses to write
# one away unless another list declares it. The asymmetry is the point -- see
# write_manifest.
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
DOTFILES=".zshrc .zshenv .zprofile .bash_aliases .gitconfig .gitignore_global .ssh/config .config/gh/config.yml .gito/.env .aws/config .vale.ini .config/ponytail/config.json"
# Dotfiles installed 0600 rather than with cp's default mode. Not because
# they hold secrets — capture refuses those — but because they sit where a
# secret would go, and a world-readable ~/.gito/.env is how the last one
# started.
DOTFILES_PRIVATE=".gito/.env .ssh/config .zshenv .aws/config"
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

# A file, not a variable: most stage loops run in a pipeline subshell, where an
# assignment dies with the loop. Empty outside do_stages and decommission.
FAILED_LOG=""

# Set once do_stages has synced the config clone, so repos does not again.
CONFIG_SYNCED=""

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

# One dated copy before any overwrite. Cheap, and the only thing standing
# between --force and a file nobody can get back. Copies go to one folder per
# machine, never beside the file: ten .bak- and .pre- copies sat among the
# live profiles (sd:6731). The copy's mtime is when it was made: prune
# reads it, and cp -p kept the file's own, so a copy of a file unedited
# for a month went at the next update.
BACKUP_DIR="$CONFIG_DIR/backups/$(hostname -s | tr '[:upper:]' '[:lower:]')"

# Commands that could not run because sudo was refused, one per line, reported
# together at the end of the run. Never a hard failure: on a machine where the
# user is not an admin every one of these is expected to defer.
DEFERRED=""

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

# The probes a restart check takes, a second apart: 10 s.
TM_WAIT="1 2 3 4 5 6 7 8 9 10"

# The old one-line export the block replaces, and any line that sets the
# variable: the check and the write match lines by these.
CTB_OLD_ERE='^[[:space:]]*export[[:space:]]+CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="\$\(security find-generic-password -s claude-code-oauth-token -w( 2>/dev/null)?\)"[[:space:]]*$'
CTB_ANY_ERE='^[[:space:]]*(export[[:space:]]+)?CUSTOM_CLAUDE_CODE_OAUTH_TOKEN='

# The two flag lines of the block before sd:13063.
CTB_OLD_OPEN='case $- in *x*) __st_x=1; set +x;; esac'
CTB_OLD_CLOSE='[ -n "${__st_x-}" ] && set -x; unset __st_x'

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
# shadow-sync-nightly is shadow-sync-hourly's old name (sd:13815): still
# hub only, so a satellite sweeps an old plist, but no role job.
SD_HUB_ONLY_AGENTS="sd-dashboard sd-serve cron.sd-db-backup cron.sd-db-backup-hourly cron.offsite-verify cron.mirror-sync-nightly cron.mirror-sync-nas cron.sd-preview-copy cron.shadow-sync-hourly cron.shadow-sync-nightly cron.runner-backup-nightly cron.night-build cron.needs-sweep-nightly cron.skill-intake-weekly"
# Hub jobs whose bundled example runs as it is: a plain hub installs them
# with no profile line, seeded from local-cron-jobs/examples. A role job
# here also reads ready on a standby with no job file, since step 8's cron
# stage seeds it; the other role jobs need the machine's own file
# (sd:9764 review). mirror-sync-nas left sd-db-backup, which every hub
# profile names, for its own job, which none does (sd:10899).
# sd-preview-copy exits 0 on a hub with no preview installed (sd:16406).
SD_HUB_ROLE_SEEDED="needs-sweep-nightly mirror-sync-nas sd-preview-copy skill-intake-weekly runner-backup-nightly"

# The hub-role labels: the hub-only list but the iCloud mirror and the NAS
# bulk copy, which copy the hub's own folders, which a satellite lacks; a
# standby's sd-db-backup copies its own snapshot folder (sd:10899). Plus
# build-dispatch: a
# standby whose profile lacks it still builds the hub's lanes, and the
# hand-back stops it before the snapshot, as its claims write the
# database (sd:7932). `agent` prints labels, `cron` job names.
# And shadow-sync-nightly, the hourly job's old name (sd:13815).
# Nor sd-preview-copy: a preview belongs to the hub it is installed on,
# and a standby needs none to take over (sd:16406).
SD_HUB_ROLE_EXCEPT="cron.mirror-sync-nightly cron.mirror-sync-nas cron.sd-preview-copy cron.shadow-sync-nightly"
# Role cron jobs under an old name, as old:new (sd:13815). Promote
# refuses a job file under the old name and stops its plist at step 8;
# the hand-back stops it with the role's before the snapshot. The cron
# stage reads an example's history under the old name too, and on any
# update stops an old name's plist before it installs the new name.
SD_HUB_ROLE_OLD="shadow-sync-nightly:shadow-sync-hourly"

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

# The interpreter the satellite stage runs the pack's lib/sd_db under: the
# pack's.
SD_DB_PYTHON="${SD_DB_PYTHON:-$SD_PACK_ROOT/.venv/bin/python}"
# Runs a module of the pack's lib/sd_db under `-I`: argv is the lib/ folder,
# then the module's arguments. -I keeps PYTHONPATH and the working directory
# out, and lib/ goes first, so no copy installed in the interpreter answers
# (sd:3279): every sd_db caller runs that lib/.
SD_DB_RUN_LIB='import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)'

# The line runner_step_base adds to a copy whose base calendar it put
# back, naming the JOB_SCHEDULE it wrote. While the copy still holds
# exactly that schedule, it is read as it was before: the line dropped
# and JOB_SCHEDULE manual again, so an untouched one stays untouched and
# holds no runner once its sibling's hold ends (sd:14017). A schedule
# the operator changed since is an edit, read as the file is.
RESTORED_MARK="# restored by machine-setup while its runner waits: "

# Satellites' agent telemetry reaches the hub's genai-traces through this
# HTTPS port (sd:6945); `telemetry.sh endpoint tailnet` names the same.
GENAI_TRACES_TAILNET_PORT="${GENAI_TRACES_TAILNET_PORT:-4339}"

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
# this run, read again just before. Only while no gate or build runs
# (lib/reclaim.py, sd:14456), it takes the ready mark away, waits
# TMPDISK_GRACE seconds for a consumer that read the mark, and looks
# again; a disk still busy gets its mark back for the next run.
TMPDISK_NAME=sd-tmp
TMPDISK_VOLUMES="${MACHINE_SETUP_TMPDISK_VOLUMES:-/Volumes}"
TMPDISK_MB="${MACHINE_SETUP_TMPDISK_MB:-}"
TMPDISK_MARKERS=".fseventsd/no_log .metadata_never_index"
TMPDISK_GRACE="${MACHINE_SETUP_TMPDISK_GRACE:-5}"
case $TMPDISK_GRACE in ''|*[!0-9]*) TMPDISK_GRACE=5 ;; esac
# A symlink whose target is the holder's pid: `ln -s` makes it with its
# pid in one step, so no contender ever reads a lock with no pid.
TMPDISK_LOCK="$STATE_DIR/tmpdisk.lock"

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

# App Store updates install at maintenance-nightly's time, not the App
# Store's own (sd:6958). macOS's own install settings stay as they are, by
# the operator's ruling. Root-owned: --apply writes it through the repair
# drop-in's sudo -n, else sudo_run asks once or defers with the command.
APPSTORE_PREFS=/Library/Preferences/com.apple.commerce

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
DOCTOR_GATE_WAIT=3600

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

# A satellite that is no standby (sd:9638): no marker, no drill, not the
# holder, no role job file in a folder of its own, and an hourly job that
# names no local root. Its own folders are every one cron-jobs.sh reads but
# the shared jobs/, which the config clone gives every machine, the hub's
# role jobs with it. The hourly root is what README step 2 has a standby
# set wherever its job files sit, so one set up in the shared folder still
# reads as a standby. Read from disk, so no setting says it. Status skips
# hub-ready there; promote and the drill still run it, so they refuse such a
# machine as before. A folder or job file that cannot be read counts as a
# standby, which checks everything. Both shadow-sync names count until
# every config folder holds the new one (sd:13815).
STANDBY_JOBS="sd-db-backup sd-db-backup-hourly offsite-verify shadow-sync-hourly shadow-sync-nightly"

# The stages, verbs and helpers live in sourced files, read in this
# order (sd:13792): functions only, but promote's, which runs its
# root-path helper once as it loads.
MS_PARTS="helpers/common stages/brew stages/release stages/shell stages/appstore stages/bin stages/dotfiles stages/envs stages/prompts stages/repos stages/cron stages/agents stages/services stages/tooling stages/sd stages/satellite stages/system stages/obsidian stages/iterm2 stages/tmpdisk stages/bulkmove helpers/run stages/macos verbs/setup verbs/capture verbs/candidates verbs/doctor helpers/steps verbs/upgrade verbs/decommission verbs/status verbs/promote"
for ms_part in $MS_PARTS; do
  # shellcheck source=/dev/null
  . "$DIR/$ms_part.sh"
done
unset ms_part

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
                   --apply moves copies that end in a stamp (.bak-<digits>,
                   .pre-<why>-YYYY-MM-DD) found anywhere else under <config>/
                   there and removes copies over 30 days old
  capture          write this machine's current state back into its profile,
                   so a change made on one machine reaches the others
                   --additive writes roster entries that appeared and refuses
                   to write one away, exiting 3 if a removal was held; a
                   cron job this host's job folder or a common roster now
                   declares, in a committed file, is no removal. Skips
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
                   material, launchd agents and the programs they and
                   each cron job run, and which .env files still
                   need filling in on this machine; on a profile with an sd
                   agent, also the database (integrity_check), the
                   dashboard's tailscale route and its answer
                   over the HTTPS name, and the pack's lib/sd_db, the one
                   each sd interpreter imports, beside the database's
                   schema version; no
                   sqlite3 on PATH, the dashboard's origin under Funnel,
                   :8443 held by another route, a service config naming
                   another database, an env.sh that fails when sourced, or
                   an AAIF guard that allows a write to a protected Drive
                   ID or is given none, is a FAIL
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
                   ai-apps inventory capture, the workspace server's
                   update, the updates of the MCP servers, kev and
                   llama.cpp, and the Claude Code and python paths that moved
                   and drop their macOS grants; when nothing is outdated
                   it only runs the capture and those updates;
                   each leftover or failed step prints one
                   SD_REPORT_ATTENTION line for Reports and Today, and a
                   deferred step's leftovers each name the command to run
                   in a terminal; exits 1
                   when that quiet-week capture or an update failed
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
                          to, with the bytes' git blob hash and the names
                          other files declare (profile-autocapture.sh)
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
  SD_BUILD_RUN            not read here: the shell and dotfiles stages write a
                          test of it, so a builder's shell skips env.sh
  SD_ACCEPTANCE_PACK      test: the pinned pack the suite runs against;
                          unset hands the run to make test
  MACHINE_SETUP_TMPDISK_MB  tmpdisk: the RAM disk's size in MiB; unset turns
                          the stage off (sd:7092)
  MACHINE_SETUP_TMPDISK_VOLUMES  tests only: the folder that stands in for /Volumes
  MACHINE_SETUP_TMPDISK_GRACE  tests only: seconds the stage waits after it
                          unmarks the RAM disk to make it again (default 5)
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
  SD_DB_BACKUP_HOURLY_DESTINATION  status: the hourly backup's root; one set
                          here or in the cron-jobs .env makes a satellite a
                          standby (sd:16208)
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
