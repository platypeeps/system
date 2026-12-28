# shellcheck shell=sh
# Shared config location for every tool in this repository. Source it; it
# defines functions and three variables and runs nothing else.
#
#   . "$DIR/../lib/config.sh"
#   CONF_DIR="$(st_config_dir repo-sync)"
#
# Private, per-machine values (.env files, *.conf lists, job definitions)
# live under one directory outside the checkout, one subfolder per tool:
#
#   ${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}/<tool>/
#
# <tool> is the folder name minus `local-` (`repo-sync`, `notify`); a
# `mezmo-*` folder keeps its full name. The repository
# keeps only the committed `.example` files.

SYSTEM_TOOLS_CONFIG="${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}"

# ST_HELP: set when the script that sources this file was asked for help.
# st_secret then gives an empty value and asks no store: help needs none, and
# a store that hangs hung it, so the health sweep reported the tool (sd:16043).
case "${1:-}" in -h | --help | help) ST_HELP=1 ;; *) ST_HELP= ;; esac

# ST_SECRET_DENIES: the secret files no unattended claude run may read, for
# its --disallowedTools (sd:15877). --restricted drops the operator's own
# Read deny rules, so each run names them. Never empty and never taken from
# the environment; each caller's tests pin the list.
# shellcheck disable=SC2034 # read by the scripts that source this file
ST_SECRET_DENIES="Read(//**/.env) Read(//**/.env.*) Read(//**/*.env) Read(//**/.envrc) Read(//**/secrets/**) Read(//**/*.key) Read(//**/*-key.pem) Read(//**/*.p12) Read(//**/*.pfx) Read(//**/id_rsa) Read(//**/id_ecdsa) Read(//**/id_ed25519) Read(//**/.netrc) Read(//**/.pypirc) Read(~/.ssh/**) Read(~/.config/gh/hosts.yml) Read(~/.aws/credentials)"

# st_shared <NAME>: the value of a name every tool shares, kept once in
# <config>/shared.env (SYSTEM_TOOLS_LABEL_PREFIX, OBSIDIAN_VAULT; sd:3990). A
# variable that is set wins, an empty one too; else the file, read in a
# subshell so none of its other names reach the caller; else nothing. A tool's
# own .env, loaded by st_source_env, sets the variable and so still overrides
# the file. A file that does not source is named on stderr and gives nothing.
st_shared() {
    eval "_st_set=\${$1+x}"
    if [ -n "$_st_set" ]; then
        unset _st_set
        eval "printf '%s\n' \"\$$1\""
        return 0
    fi
    unset _st_set
    [ -f "$SYSTEM_TOOLS_CONFIG/shared.env" ] || return 0
    _st_out=$(
        . "$SYSTEM_TOOLS_CONFIG/shared.env" >/dev/null 2>&1 </dev/null || exit 1
        eval "printf '%s\n' \"\${$1-}\""
    ) || {
        printf 'st_shared: %s does not source; its values are ignored\n' "$SYSTEM_TOOLS_CONFIG/shared.env" >&2
        unset _st_out
        return 0
    }
    printf '%s\n' "$_st_out"
    unset _st_out
}

# st_label_prefix: the launchd label prefix of every job and agent here
# (convention 7): SYSTEM_TOOLS_LABEL_PREFIX, else local.system-tools.
st_label_prefix() {
    _st_prefix=$(st_shared SYSTEM_TOOLS_LABEL_PREFIX)
    printf '%s\n' "${_st_prefix:-local.system-tools}"
    unset _st_prefix
}

# st_profiles: the machine profile names, one per line, sorted, each once:
# MACHINE_SETUP_PROFILES when it names them (space-separated), else every
# <name>.<kind> file in <config>/machine-setup/profiles (or
# MACHINE_SETUP_PROFILE_DIR) but common. A name with other than letters,
# digits, `_` or `-` is no profile. No folder lists none (sd:11270).
# An unset MACHINE_SETUP_PROFILES is read from <config>/machine-setup/
# machine-setup.env, where README documents it: repo-sync and ai-apps
# never source that file. It is read in a subshell, so none of its other
# names reach the caller; a file that does not source is named on stderr.
st_profiles() {
    _st_list=${MACHINE_SETUP_PROFILES-}
    _st_msenv="$SYSTEM_TOOLS_CONFIG/machine-setup/machine-setup.env"
    if [ -z "${MACHINE_SETUP_PROFILES+x}" ] && [ -f "$_st_msenv" ]; then
        _st_list=$(
            # shellcheck source=/dev/null
            . "$_st_msenv" >/dev/null 2>&1 </dev/null || exit 1
            printf '%s\n' "${MACHINE_SETUP_PROFILES-}"
        ) || {
            printf 'st_profiles: %s does not source; its profiles are ignored\n' "$_st_msenv" >&2
            _st_list=
        }
    fi
    unset _st_msenv
    if [ -n "$_st_list" ]; then
        # shellcheck disable=SC2086 # a space-separated list, split on purpose
        printf '%s\n' $_st_list
        unset _st_list
        return 0
    fi
    unset _st_list
    for _st_p in "${MACHINE_SETUP_PROFILE_DIR:-$SYSTEM_TOOLS_CONFIG/machine-setup/profiles}"/*.*; do
        [ -f "$_st_p" ] || continue
        _st_p=${_st_p##*/}
        printf '%s\n' "${_st_p%%.*}"
    done | grep -E '^[A-Za-z0-9_-]+$' | grep -vx common | sort -u || :
}

# st_shell_env: what a headless claude needs from ~/.config/shell/env.sh,
# loaded in the shell that execs it. The file is sourced quietly when it
# exists. It exports the setup token as CUSTOM_CLAUDE_CODE_OAUTH_TOKEN, so a
# day-to-day claude keeps its own login (sd:5786); this exports it as
# CLAUDE_CODE_OAUTH_TOKEN when that is unset or empty (sd:5791). The token
# goes in no argv, file or log. Returns 0. The pack's dashboard keeps the
# same mapping in sd_dashboard/claude_env.py, since its package may run outside
# this checkout.
# A dot syntax error ends a POSIX shell whatever set -e says, so a half-written
# env.sh ended cron runs with no FAILED line (sd:9652). env.sh is copied once
# to a private file beside it; `sh -n` checks the copy and the dot reads the
# same copy, so a save in between cannot hand it a broken file. A dot keeps
# `return`, BASH_SOURCE's folder and $0 as they were. Errexit and nounset
# are off for the dot and the caller's come back after: macOS sh ends a
# `set -e` shell on a failing line in a dot even under `||`. A file
# that fails the check, or that cannot be copied (an unreadable file, no
# room for a copy), is skipped and named on one stderr line. A read-only
# folder puts the copy in TMPDIR, so only there BASH_SOURCE names another
# folder. Xtrace stays off for the read and the mapping, so no value reaches
# a trace (sd:9910). Once env.sh loaded it stays off, with a stderr note: a
# later command that expands the token would trace it (sd:13891). With no
# file loaded a caller's own xtrace comes back. The threat model is one
# operator: a file env.sh sources is not checked.
# ponytail: a kill between copy and rm leaves the 0600 copy behind.
st_shell_env() {
    case $- in *x*) _st_x=1 ;; *) _st_x= ;; esac
    _st_eu=
    case $- in *e*) _st_eu=e ;; esac
    case $- in *u*) _st_eu=${_st_eu}u ;; esac
    set +xeu
    _st_shenv="$HOME/.config/shell/env.sh"
    if [ -f "$_st_shenv" ]; then
        if ! _st_env_copy=$(mktemp "$_st_shenv.XXXXXX" 2>/dev/null) &&
            ! _st_env_copy=$(mktemp "${TMPDIR:-/tmp}/st-env.sh.XXXXXX" 2>/dev/null); then
            _st_env_copy=
            printf 'st_shell_env: %s cannot be copied; skipped\n' "$_st_shenv" >&2
        elif ! cat "$_st_shenv" >"$_st_env_copy" 2>/dev/null; then
            printf 'st_shell_env: %s cannot be copied; skipped\n' "$_st_shenv" >&2
        elif sh -n "$_st_env_copy" >/dev/null 2>&1 </dev/null; then
            # shellcheck source=/dev/null
            . "$_st_env_copy" >/dev/null 2>&1
            set +xeu
            [ -z "$_st_x" ] || { _st_x=; echo "config.sh: xtrace off: $_st_shenv loaded values" >&2; }
        else
            printf 'st_shell_env: %s has a syntax error; skipped\n' "$_st_shenv" >&2
        fi
        [ -z "$_st_env_copy" ] || rm -f "$_st_env_copy"
    fi
    [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || [ -z "${CUSTOM_CLAUDE_CODE_OAUTH_TOKEN:-}" ] ||
        export CLAUDE_CODE_OAUTH_TOKEN="$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"
    unset _st_shenv _st_env_copy
    [ -z "$_st_eu" ] || set "-$_st_eu"
    unset _st_eu
    [ -z "$_st_x" ] || { unset _st_x; set -x; return 0; }
    unset _st_x
    return 0
}

# st_config_dir <tool>: the tool's config directory. It may not exist.
st_config_dir() {
    printf '%s/%s\n' "$SYSTEM_TOOLS_CONFIG" "$1"
}

# st_not_here <tool>: true when this machine keeps a config root and the
# tool has no folder in it: the machine's own word that it does not run
# the tool, whatever a shared env.sh exports (sd:11883). A machine with no
# config root at all configures by exports alone (convention 3), so its
# answer is false and the caller checks the variables.
st_not_here() {
    [ -d "$SYSTEM_TOOLS_CONFIG" ] && [ ! -d "$SYSTEM_TOOLS_CONFIG/$1" ]
}

# st_state_dir <tool>: where the tool keeps what its runs write and nobody
# edits (a last-run marker, a lock, a push hash): the XDG state folder, never
# the config folder, which holds values only (sd:3990). It may not exist.
st_state_dir() {
    printf '%s/system/%s\n' "${XDG_STATE_HOME:-$HOME/.local/state}" "$1"
}

# st_run_state <tool> <folder>: where the tool's runs write, for a tool
# that kept <folder> in its own checkout folder: ~/.local/state/system/<tool>
# (convention 4), never XDG_STATE_HOME, which a shell sets and launchd does
# not. <folder> itself without lib/runtime_move.py (an older checkout) or
# outside HOME: this HOME does not own it, as for a test runner's copy.
# It moves nothing; the caller runs runtime_move.py when the two differ.
st_run_state() {
    case "$2" in
        "${HOME%/}"/?*)
            if [ -n "${HOME%/}" ] && [ -f "${2%/*}/../lib/runtime_move.py" ]; then
                printf '%s/.local/state/system/%s\n' "${HOME%/}" "$1"
                return 0
            fi ;;
    esac
    printf '%s\n' "$2"
}

# st_config_file <tool> <file>: where the tool reads <file>, the copy of its
# committed <file>.example. Most files sit in the tool's config directory;
# privacy-patterns sits at the root, where every clone's pre-push guard finds
# it, and shared.env sits there for every tool that reads it. The reader and
# local-config-check both resolve paths here.
st_config_file() {
    case "$2" in
        privacy-patterns|shared.env) printf '%s/%s\n' "$SYSTEM_TOOLS_CONFIG" "$2" ;;
        *) printf '%s/%s/%s\n' "$SYSTEM_TOOLS_CONFIG" "$1" "$2" ;;
    esac
}

# st_source_env <tool> [file]: source <config>/<tool>/<file> (default .env,
# machine-setup reads machine-setup.env) when it exists, with
# `set -a` so its assignments are exported. Returns 0 either way; a missing
# file is fine when the values are exported. A value in the environment wins
# over the file, an empty one too, so `VAR=x tool start` overrides it for one
# run (sd:3553): each exported name the file assigns is saved before sourcing
# and put back. Every `NAME=` and `NAME:=` in the file counts, so a second
# assignment on a line and a `${X:=v}` default are caught; a match inside a
# value only saves an exported value, which wins anyway. Only the environment
# counts: a default the script assigned to an unexported variable before this
# call loses to the file. Xtrace goes off before the file is read and stays
# off once it loaded, with a stderr note: a loaded value is a plain
# variable, which any later command that expands it would trace, and a
# file's own `set +x` must hold (sd:13781). With no file it comes back.
st_source_env() {
    case $- in *x*) _st_sx=1 ;; *) _st_sx= ;; esac
    set +x
    _st_env="$SYSTEM_TOOLS_CONFIG/$1/${2:-.env}"
    if [ -f "$_st_env" ]; then
        _st_n=0
        for _st_name in $(grep -o -E '[A-Za-z_][A-Za-z0-9_]*:?=' "$_st_env" | sed 's/:*=$//'); do
            if printenv "$_st_name" >/dev/null 2>&1; then
                _st_val=$(printenv "$_st_name")
                _st_n=$((_st_n + 1))
                eval "_st_name_$_st_n=\$_st_name; _st_val_$_st_n=\$_st_val"
            fi
        done
        set -a
        # shellcheck disable=SC1090
        . "$_st_env"
        set +a
        while [ "$_st_n" -gt 0 ]; do
            eval "_st_name=\$_st_name_$_st_n"
            eval "$_st_name=\$_st_val_$_st_n; export $_st_name"
            unset "_st_name_$_st_n" "_st_val_$_st_n"
            _st_n=$((_st_n - 1))
        done
        unset _st_n _st_name _st_val
        [ -z "$_st_sx" ] || { _st_sx=; echo "config.sh: xtrace off: $_st_env loaded values" >&2; }
        _st_resolve_refs "$_st_env" || { unset _st_env _st_sx; return 1; }
    fi
    unset _st_env
    [ -z "$_st_sx" ] || { unset _st_sx; set -x; return 0; }
    unset _st_sx
}

# _st_resolve_refs <file>: each name <file> assigns whose value is now
# `@secret:<name>` gets the secret's value (sd:11312). One that does not
# resolve is unset and named with both remedies; returns 1 if any failed.
# ST_SECRET_FAILED lists the names that failed, so a caller can tell which
# path a failure blocks. Xtrace stays off once a value loaded, so no value
# reaches a trace.
_st_resolve_refs() {
    case $- in *x*) _st_rx=1 ;; *) _st_rx= ;; esac
    set +x
    _st_rc=0
    _st_loaded=
    ST_SECRET_FAILED=
    for _st_name in $(grep -o -E '[A-Za-z_][A-Za-z0-9_]*:?=' "$1" | sed 's/:*=$//' | sort -u); do
        _st_val=$(printenv "$_st_name") || continue
        case "$_st_val" in @secret:*) ;; *) continue ;; esac
        if _st_val=$(st_secret "${_st_val#@secret:}" "$_st_name"); then
            eval "$_st_name=\$_st_val; export $_st_name"
            _st_loaded=1
        else
            unset "$_st_name"
            ST_SECRET_FAILED="${ST_SECRET_FAILED:+$ST_SECRET_FAILED }$_st_name"
            _st_rc=1
        fi
    done
    unset _st_name _st_val
    # A loaded value is now a plain variable: every later command that uses
    # it would print it under sh -x. So xtrace stays off once one loaded.
    if [ -n "$_st_rx" ]; then
        if [ -n "$_st_loaded" ]; then
            echo "config.sh: xtrace off: $1 loaded secret values" >&2
        else
            set -x
        fi
    fi
    unset _st_rx _st_loaded
    [ "$_st_rc" = 0 ] || { unset _st_rc; return 1; }
    unset _st_rc
}

# st_secret <name> [var]: print the secret <name>, the one reader for every
# tool (sd:11312). <config>/secrets/secrets.list maps a name to its item,
# one `name ref used-by scope rotate-by` line each; a ref of `-`, or a name
# with no line, takes the default: SECRETS_BACKEND (shared.env; onepassword
# or keychain) at `op://<SECRETS_OP_VAULT, default system-tools>/<name>/credential`
# or Keychain service `system-tools/<name>`. A ref is `op://...` (1Password,
# through `op read`) or `keychain:<service>`. With no terminal and no
# OP_SERVICE_ACCOUNT_TOKEN, 1Password reads take the service account token
# from Keychain item `system-tools/op-service-account`: an unattended job
# cannot answer the app's unlock prompt. Exit 2 for a name that is no name,
# 1 for no value, with [var] (the variable it was for) and both remedies on
# stderr. The value goes to stdout only: xtrace is off for the read, so a
# caller's `set -x` shows neither a value nor the service account token,
# and comes back after. A help call gets an empty value (ST_HELP above).
st_secret() {
    [ -z "$ST_HELP" ] || return 0
    case $- in *x*) _st_sx=1 ;; *) _st_sx= ;; esac
    set +x
    _st_src=0
    _st_secret_read "$@" || _st_src=$?
    if [ -n "$_st_sx" ]; then
        unset _st_sx
        set -x
    else
        unset _st_sx
    fi
    [ "$_st_src" = 0 ] || { set -- "$_st_src"; unset _st_src; return "$1"; }
    unset _st_src
}

_st_secret_read() {
    case "$1" in
        '' | *[!A-Za-z0-9._-]* | .* )
            printf 'st_secret: %s is no secret name (letters, digits, . _ -)\n' "$1" >&2
            return 2 ;;
    esac
    _st_reg="$SYSTEM_TOOLS_CONFIG/secrets/secrets.list"
    _st_ref=
    [ ! -f "$_st_reg" ] || _st_ref=$(awk -v n="$1" '$1 == n { print $2; exit }' "$_st_reg")
    if [ -z "$_st_ref" ] || [ "$_st_ref" = - ]; then
        _st_backend=$(st_shared SECRETS_BACKEND)
        case "${_st_backend:-onepassword}" in
            keychain) _st_ref="keychain:system-tools/$1" ;;
            onepassword)
                _st_vault=$(st_shared SECRETS_OP_VAULT)
                _st_ref="op://${_st_vault:-system-tools}/$1/credential" ;;
            *) printf 'st_secret: SECRETS_BACKEND is %s, not onepassword or keychain\n' "$_st_backend" >&2
               unset _st_reg _st_ref _st_backend
               return 1 ;;
        esac
        unset _st_backend _st_vault
    fi
    _st_out=
    _st_why=
    case "$_st_ref" in
        op://*)
            if [ -n "${OP_SERVICE_ACCOUNT_TOKEN:-}" ] || [ -t 0 ]; then
                _st_out=$(op read --no-newline "$_st_ref" </dev/null 2>/dev/null) || _st_out=
            elif _st_sa=$(security find-generic-password -s system-tools/op-service-account -w 2>/dev/null) &&
                [ -n "$_st_sa" ]; then
                _st_out=$(OP_SERVICE_ACCOUNT_TOKEN=$_st_sa op read --no-newline "$_st_ref" </dev/null 2>/dev/null) ||
                    _st_out=
            else
                _st_why=" (no terminal, no OP_SERVICE_ACCOUNT_TOKEN, and no Keychain item system-tools/op-service-account)"
            fi
            unset _st_sa ;;
        keychain:?*)
            _st_out=$(security find-generic-password -s "${_st_ref#keychain:}" -w 2>/dev/null) || _st_out= ;;
        *) _st_why=" (a ref is op://... or keychain:<service>)" ;;
    esac
    if [ -z "$_st_out" ]; then
        printf '%s: secret %s did not resolve from %s%s.\n' "${2:-st_secret}" "$1" "$_st_ref" "$_st_why" >&2
        [ -z "${2:-}" ] || printf '  Export %s, or ' "$2" >&2
        [ -n "${2:-}" ] || printf '  ' >&2
        printf 'store it at %s and list %s in %s.\n' "$_st_ref" "$1" "$_st_reg" >&2
        unset _st_reg _st_ref _st_out _st_why
        return 1
    fi
    printf '%s' "$_st_out"
    unset _st_reg _st_ref _st_out _st_why
}

# st_missing <what> <tool> <file> [folder]: print the standard remedy for a
# missing value or file to stderr. <what> is a variable name or a file name;
# <file> is the config file that holds it (`.env`, `repos.personal.conf`);
# [folder] is the repository folder with the `.example` (default local-<tool>).
st_missing() {
    _st_folder="${4:-local-$2}"
    printf '%s: %s is not set.\n' "${0##*/}" "$1" >&2
    printf '  Export it, or copy %s/%s.example to %s/%s/%s and fill it in.\n' \
        "$_st_folder" "$3" "$SYSTEM_TOOLS_CONFIG" "$2" "$3" >&2
    unset _st_folder
}

# st_main_checkout <root>: the main checkout of the git repository whose top
# level is <root>, so a hook or job names a path that outlives a linked
# worktree (sd:3390). git gives the path with symlinks resolved. A <root>
# without .git is a copy outside git and prints unchanged. Returns 1 when git
# cannot name the main checkout.
st_main_checkout() {
    if [ ! -e "$1/.git" ]; then
        printf '%s\n' "$1"
        return 0
    fi
    _st_common=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null </dev/null) ||
        { unset _st_common; return 1; }
    case "$_st_common" in
        */.git) printf '%s\n' "${_st_common%/.git}" ;;
        *) unset _st_common; return 1 ;;
    esac
    unset _st_common
}
