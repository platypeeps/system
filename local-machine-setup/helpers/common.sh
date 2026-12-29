# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: shared common helpers. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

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

# A ~/.zshenv with its env.sh loader guarded (sd:15150), or any other file
# as it is; prints the path to read. The stage installs and compares this
# form and capture compares it, so a shared copy from before the guard
# neither lands bare, reads as a local edit nor is forked for a profile.
dotfile_guarded() { # dotfile, path, scratch
  if [ "$1" = .zshenv ]; then
    builder_guarded "$2" > "$3" || return 1
    echo "$3"
  else
    echo "$2"
  fi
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

# Does a repository hold this file? 0 yes, 1 no, 2 git cannot tell. Asks each
# .git at or above the file by its path: left to look for one, git skips a
# damaged repository and answers from its parent. HEAD counts as well as the
# index, and git reads a missing index as an empty one, so that is no answer.
git_holds() { # file
  gh_name=$(basename "$1") gh_dir=$(cd "$(dirname "$1")" 2>/dev/null && pwd -P) || return 2
  gh_top=$gh_dir
  while :; do
    if [ -e "$gh_top/.git" ] || [ -L "$gh_top/.git" ]; then
      set -- git -C "$gh_dir" --git-dir="$gh_top/.git" --work-tree="$gh_top" --literal-pathspecs
      gh_rc=0
      "$@" ls-files --error-unmatch --with-tree=HEAD -- "$gh_name" >/dev/null 2>&1 </dev/null || gh_rc=$?
      [ "$gh_rc" -ne 0 ] || return 0
      [ "$gh_rc" -eq 1 ] && [ -f "$("$@" rev-parse --path-format=absolute --git-path index 2>/dev/null)" ] || return 2
    fi
    [ "$gh_top" != / ] || return 1
    gh_top=$(dirname "$gh_top")
  done
}

# Moves a stamped .bak- or .pre- copy left anywhere under the config root into
# this machine's backups folder, its clock restarted so it gets its 30 days
# there, then removes copies older than that. Runs with every update --apply
# (sd:6731, sd:16221). The copy's name there holds its folder, so a rollback
# finds its tool. A file git tracks is no stray copy: the root can be a clone.
# Nor is a live file such as hooks.pre-commit.yaml or .pre-commit-config.yaml:
# a copy has its file's name before the mark (`?*`) and ends in its stamp, all
# digits and hyphens after .bak-, a YYYY-MM-DD date after .pre-<why>-. A copy
# with no stamp (.env.pre-rename) stays: its name cannot tell it from a live
# file. Files only: a folder with such a name can be a checkout with
# uncommitted work, so it is not moved, entered or removed, nor is a link.
# Each file in a dotfiles .local/bin is a command (dotfile_list): not entered.
# -H: the root can be a link. Both loops read one path a line, so a name
# with a newline stays where it is: its second line would name another file, to
# move or to remove.
prune_backups() {
  [ "$APPLY" -eq 1 ] && [ -d "$CONFIG_DIR" ] || return 0
  pb_nl='
'
  case "$SYSTEM_TOOLS_CONFIG" in *"$pb_nl"*) return 0 ;; esac
  pb_root=${SYSTEM_TOOLS_CONFIG%/}
  find -H "$pb_root" -mindepth 1 \( -name .git -o -name "*$pb_nl*" -o -path "$pb_root/machine-setup/backups" \
      -o -path "$pb_root/machine-setup/dotfiles/*/.local/bin" \) -prune -o \
      \( -name '?*.bak-[0-9]*' ! -name '*.bak-*[!0-9-]*' -o -name '?*.pre-*-20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]' \) -prune -type f -print 2>/dev/null |
    while IFS= read -r pb; do
      pb_rel=${pb#"$pb_root"/} pb_rc=0
      git_holds "$pb" || pb_rc=$?
      [ "$pb_rc" -ne 0 ] || continue
      if [ "$pb_rc" -ne 1 ]; then
        echo "  kept    $pb_rel: git cannot tell whether it is tracked"
        continue
      fi
      mkdir -p "$BACKUP_DIR" && pb_to=$(backup_dest "$(state_key "$pb_rel")") &&
        touch -h "$pb" && mv "$pb" "$pb_to" &&
        echo "  moved   $pb_rel to machine-setup/backups/$(basename "$BACKUP_DIR")/$(basename "$pb_to")" ||
        note_failure "move $pb to $BACKUP_DIR" "$?"
    done
  [ -d "$BACKUP_DIR" ] || return 0
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type f ! -name "*$pb_nl*" -mtime +30 -print 2>/dev/null |
    while IFS= read -r pb; do
      rm -f "$pb" && echo "  pruned  backups/$(basename "$BACKUP_DIR")/$(basename "$pb") (older than 30 days)" ||
        note_failure "rm -f $pb" "$?"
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
  np_rows=$(bound_step 60 "$SD_PACK_ROOT/bin/sd" db repo list --managed 2>/dev/null </dev/null) || return 1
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
# sets, as launchd finds it. Prints nothing and fails, 2 when the plist
# names no PATH, 1 when python3 fails or prints nothing: the caller's PATH
# is no stand-in for launchd's (sd:13879 ruling #137010).
serve_python3() { # code
  _pp=$(plutil -extract EnvironmentVariables.PATH raw -o - \
    "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-serve.plist" 2>/dev/null) && [ -n "$_pp" ] \
    || return 2
  _out=$(PATH=$_pp python3 -c "$1" 2>/dev/null) && [ -n "$_out" ] || return 1
  printf '%s\n' "$_out"
}

# Where sd-serve's python3 is installed (sys.base_prefix); fails when the
# probe does.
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
# Fails when sd-serve's python3 does not answer: unknown, not allowed
# (sd:13879 ruling #136487).
unallowed_python() {
  [ -f "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-serve.plist" ] || return 0
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  [ -x "$_fw" ] || return 0
  _app=$(serve_python_app) || return 1
  firewall_allows "$_app" || echo "$_app"
}

# What sd-serve's python3 runs as, to the application firewall: a
# framework build, as brew's, as its Python.app; any other, as the uv one
# (sd:6492), as its executable's real path. Fails as the probe does.
serve_python_app() {
  _app=$(python_prefix) || return
  case $_app in
    */Python.framework/*) echo "$_app/Resources/Python.app" ;;
    *) serve_python3 'import os, sys; print(os.path.realpath(sys.executable))' ;;
  esac
}

# One firewall write per FLAG for APP, through the repair drop-in's sudo -n;
# stops at the first that fails. Returns 3, silent, when a managed profile
# holds the firewall, which no script may change: a person's to repair, so
# the caller prints how, and no failed step (sd:16171). Read from the text,
# as that refusal can exit 0.
firewall_write() { # app, flag...
  fw_app=$1; shift
  for fw_flag; do
    fw_rc=0
    fw_out=$(try_run sudo -n "$_fw" "$fw_flag" "$fw_app" 2>&1) || fw_rc=$?
    case $fw_out in *"Firewall settings cannot be modified from command line on managed Mac computers."*) return 3 ;; esac
    [ -z "$fw_out" ] || printf '%s\n' "$fw_out"
    [ "$fw_rc" -eq 0 ] || { note_failure "sudo -n $_fw $fw_flag $fw_app" "$fw_rc"; return 1; }
  done
}

# mosh-server, when the profile installs mosh, as the firewall must admit
# it (sd:6538). Each upgrade is a new unsigned Cellar file, and the firewall
# matches a rule only on a signature, so even an allowed listing drops it.
# Repairs under --apply: an ad-hoc signature (the file is the user's), then
# the rule again through the repair drop-in's sudo -n (sd:6312). Fails when
# a repair does, or the firewall still does not allow the file after it, so
# the upgrade sweep counts it (sd:14144). A managed firewall refuses the
# rule but takes it from a click on macOS's own prompt, which the first
# connection opens: those steps are printed until it is listed (sd:16196).
mosh_firewall() {
  # The upgrade sweep calls this before it loads the profile.
  [ -n "${PROFILE:-}" ] || { (load_profile) >/dev/null 2>&1 && load_profile; } || return 0
  manifest brew | grep -qx mosh || return 0
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  [ -x "$_fw" ] || return 0
  # A brew that does not answer is no clean firewall: the sweep fails,
  # and status counts the non-zero exit as UNKNOWN (sd:14458).
  _bp=$(bound_step 60 brew --prefix 2>/dev/null) || _bp=
  [ -n "$_bp" ] || { echo "  FAILED  mosh-server check: brew --prefix gave no answer"; return 1; }
  [ -x "$_bp/opt/mosh/bin/mosh-server" ] || return 0
  _ms="$(cd -P "$_bp/opt/mosh/bin" && pwd)/mosh-server"
  if ! codesign -dv "$_ms" >/dev/null 2>&1; then
    echo "  DIFFERS firewall drops $_ms: unsigned"
    run_ok chmod u+w "$_ms" && run_ok codesign -s - -f "$_ms" || return 1
  elif firewall_allows "$_ms"; then
    echo "  ok      firewall allows $_ms"
    return 0
  elif [ "$?" -eq 2 ]; then
    echo "  FAILED  the firewall did not list its apps; $_ms not checked"
    return 1
  else
    echo "  DIFFERS firewall drops $_ms: not allowed"
  fi
  firewall_write "$_ms" --remove --add --unblockapp || {
    [ "$?" -eq 3 ] || return 1
    echo "  MANAGED a managed profile holds the firewall; to allow $_ms:"
    echo "  MANAGED 1. from another machine, connect once: mosh --server=$_bp/bin/mosh-server $(id -un)@$(hostname -s)"
    echo "  MANAGED 2. on this Mac's screen, or a screen share, click Allow when macOS asks about mosh-server; until then the client says 'Nothing received from server on UDP port'"
    return 0
  }
  # Read the rule back, as python_firewall does: a firewall that took each
  # write and allows nothing leaves mosh blocked (sd:13879, #138723).
  [ "$APPLY" -eq 1 ] || return 0
  firewall_allows "$_ms" || { echo "  FAILED  the firewall still does not allow $_ms"; return 1; }
}

# sd-serve's python when the firewall does not allow it, reported; a brew
# Python.app is added and allowed under --apply through the repair drop-in's
# sudo -n (sd:7059). A uv python's fix stays the operator's (sd:6492).
# Deny by default (sd:13879 ruling #137010): sets PY_FW_APP to sd-serve's
# python only once this run read its plist, resolved that python, and read
# the firewall list it in as allowed; python_services restarts sd-serve
# only onto it. Any failed or empty lookup leaves it empty, says why, and
# fails, so the upgrade sweep counts it; no plist is no sd-serve, and no
# failure. Nor is a managed firewall, which sets PY_FW_MANAGED (sd:16171).
python_firewall() {
  PY_FW_APP=
  PY_FW_MANAGED=
  _pl="$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-serve.plist"
  [ -f "$_pl" ] || { echo "  ok      no plist $_pl; sd-serve's python not checked"; return 0; }
  _bp=$(serve_python_app) || {
    if [ "$?" -eq 2 ]; then echo "  FAILED  sd-serve's python unknown: its plist names no PATH"
    else echo "  FAILED  sd-serve's python3 did not answer; firewall not checked"; fi
    return 1
  }
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  firewall_allows "$_bp" && { PY_FW_APP=$_bp; return 0; }
  [ "$?" -ne 2 ] || { echo "  FAILED  the firewall did not list its apps; $_bp not checked"; return 1; }
  echo "  DIFFERS firewall does not allow $_bp; allow it: System Settings > Network > Firewall > Options"
  case $_bp in */Python.framework/*/Resources/Python.app) ;; *) return 0 ;; esac
  firewall_write "$_bp" --add --unblockapp || {
    [ "$?" -eq 3 ] || return 1
    echo "  MANAGED a managed profile holds the firewall; ask IT to allow incoming connections for $_bp"
    PY_FW_MANAGED=1
    return 0
  }
  [ "$APPLY" -eq 1 ] || return 0
  firewall_allows "$_bp" || { echo "  FAILED  the firewall still does not allow $_bp"; return 1; }
  PY_FW_APP=$_bp
}

# lib/brew_python.sh, sourced on first use like lib/bounded.sh, which it calls.
brew_python_lib() {
  command -v st_step >/dev/null 2>&1 || . "$ROOT/lib/bounded.sh"
  # shellcheck source=/dev/null
  command -v st_old_python_users >/dev/null 2>&1 || . "$ROOT/lib/brew_python.sh"
}

# The launchd services that run the pack's python for weeks, restarted when
# one still runs from a python keg an upgrade replaced: its next lazy stdlib
# import fails once that keg is gone (sd:14143). A lane or a build is not
# restarted: st_keep_running_python keeps its keg. launchd starts each job as
# a process group leader, so the job's pid names the group of its python.
# sd-serve restarts only once python_firewall proved its python allowed in
# this run (PY_FW_APP): on a python the firewall drops it refuses every
# satellite, so it stays on the old keg, reported (sd:13879, #137010). The dashboard restarts alone.
# Fails when lsof or a restart does, or sd-serve stays, so the upgrade
# sweep counts it; not when a managed firewall is why it stays (sd:16171).
python_services() {
  brew_python_lib
  if ! py_old=$(st_old_python_users); then
    echo "  FAILED  lsof did not say which python kegs run; no service checked"
    return 1
  fi
  [ -n "$py_old" ] || return 0
  py_rc=0
  for py_name in sd-dashboard sd-serve; do
    py_job="gui/$(id -u)/$LABEL_PREFIX.$py_name"
    py_out=$(bound_step 30 launchctl print "$py_job" 2>/dev/null) || {
      [ "$?" -ne 113 ] || continue  # not loaded here
      echo "  FAILED  launchd gave no answer for $py_job"
      py_rc=1
      continue
    }
    py_pid=$(printf '%s\n' "$py_out" | sed -n 's/^	pid = //p')  # none: it does not run
    [ -n "$py_pid" ] || continue
    py_keg=$(printf '%s\n' "$py_old" | awk -v g="$py_pid" '$1 == g { print $2 " " $3; exit }')
    [ -n "$py_keg" ] || continue
    echo "  DIFFERS $LABEL_PREFIX.$py_name runs from the replaced $py_keg"
    if [ "$py_name" = sd-serve ] && [ -n "$PY_FW_MANAGED" ]; then
      echo "  SKIP    $LABEL_PREFIX.sd-serve not restarted: the firewall does not allow its new python"
      continue
    elif [ "$py_name" = sd-serve ] && [ -z "$PY_FW_APP" ]; then
      echo "  FAILED  $LABEL_PREFIX.sd-serve not restarted: no proof this run that the firewall allows its new python"
      py_rc=1
      continue
    fi
    run_ok bound_step 120 launchctl kickstart -k "$py_job" || py_rc=1
  done
  return "$py_rc"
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
    brew install --dry-run --formula "$1" 2>/dev/null) || return 2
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
  # --formula: a cask can carry a formula's name (omlx, sd:16170).
  # shellcheck disable=SC2086 # one word per formula name
  run_step 300 brew tab --formula --installed-on-request $mp_names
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
