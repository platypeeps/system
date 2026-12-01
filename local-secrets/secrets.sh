#!/bin/sh
# The secret registry and its checks (sd:11312). Tools read a secret through
# st_secret in lib/config.sh; this folder holds the operator's view of them.
# Usage: secrets.sh get <name>|doctor|status|import|test|help
#
# No verb prints a value but `get`, and `get` prints it to stdout alone.
set -e

# Walk symlinks so a linked copy still finds ../lib.
se_self="$0"
while [ -L "$se_self" ]; do
    se_link=$(readlink "$se_self")
    case "$se_link" in
        /*) se_self="$se_link" ;;
        *) se_self="$(dirname "$se_self")/$se_link" ;;
    esac
done
DIR="$(cd "$(dirname "$se_self")" && pwd)"
. "$DIR/../lib/config.sh"

REGISTRY="$(st_config_file secrets secrets.list)"

usage() {
    cat <<'USAGE'
secrets.sh — the secret registry: one reader, one list, checks.

Usage: secrets.sh <command>

  get <name>  Print the secret <name> to stdout, through st_secret
              (lib/config.sh): the registry's ref, else SECRETS_BACKEND.
  doctor      Check <config>/secrets/secrets.list, one
              `name ref used-by scope rotate-by` line each: DUPLICATE name,
              MISSING (does not resolve), OVERDUE (rotate-by passed),
              UNREGISTERED (a `@secret:<name>` in a config file with no
              line), UNUSED (a line no config file names; a warning).
              Exits 1 on any but UNUSED.
  status      doctor's verdict in one line. Exits 0 when healthy, 3 when
              there is no registry, 1 when broken;
              local-health-check reads these codes.
  import      Dry run: each plaintext secret in <config>'s .env files and
              ~/.config/shell/env.sh*, by file, line and name, the secret
              name it would get, and one value held in two places. Never a
              value; writes nothing. The write step waits for the operator.
  test        Run this folder's tests.
  help        This text.

The files doctor and import read: <config>/*.env, <config>/<tool>/.env and
<config>/<tool>/*.env, and ~/.config/shell/env.sh. <config> is
${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}.
USAGE
}

# Every config file that may hold a value or a reference, one per line.
config_files() {
    find "$SYSTEM_TOOLS_CONFIG" -maxdepth 2 -type f \( -name .env -o -name '*.env' \) 2>/dev/null | sort
    for f in "$HOME/.config/shell/env.sh" "$HOME"/.config/shell/env.sh.bak-*; do
        [ ! -f "$f" ] || printf '%s\n' "$f"
    done
}

# The registry's lines, `<line> <name> <ref> <used-by> <scope> <rotate-by>`.
registry_lines() {
    awk '!/^[[:space:]]*(#|$)/ { print NR, $1, ($2 == "" ? "-" : $2), ($3 == "" ? "-" : $3),
        ($4 == "" ? "-" : $4), ($5 == "" ? "-" : $5) }' "$REGISTRY"
}

# Each name a config file references as @secret:<name>, once.
referenced() {
    config_files | while IFS= read -r f; do
        grep -ho '@secret:[A-Za-z0-9._-]*' "$f" 2>/dev/null || :
    done | sed 's/^@secret://' | sort -u
}

doctor() {
    [ -f "$REGISTRY" ] || { echo "no registry at $REGISTRY: nothing to check"; return 3; }
    bad=0
    refs=$(referenced)
    today=$(date +%Y-%m-%d)
    dups=$(registry_lines | awk '{ at[$2] = at[$2] " " $1; n[$2]++ }
        END { for (k in n) if (n[k] > 1) print k at[k] }' | sort)
    if [ -n "$dups" ]; then
        bad=1
        printf '%s\n' "$dups" | while read -r name lines; do
            echo "DUPLICATE $name (lines $lines)"
        done
    fi
    seen=
    for line in $(registry_lines | awk '{ print $2 "|" $6 }'); do
        name=${line%%|*}
        rotate=${line#*|}
        case " $seen " in *" $name "*) continue ;; esac
        seen="$seen $name"
        problem=
        # stdin stays the caller's: from a terminal the signed-in 1Password
        # app answers; an unattended run has none and takes the token path.
        if ! st_secret "$name" >/dev/null 2>&1; then
            echo "MISSING $name: $(st_secret "$name" 2>&1 >/dev/null | head -n 1)"
            problem=1
        fi
        case "$rotate" in
            -) ;;
            [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9])
                if [ "$(printf '%s\n%s\n' "$rotate" "$today" | sort | head -n 1)" = "$rotate" ] &&
                    [ "$rotate" != "$today" ]; then
                    echo "OVERDUE $name (rotate by $rotate)"
                    problem=1
                fi ;;
            *) echo "BAD     $name: rotate-by $rotate is no YYYY-MM-DD"; problem=1 ;;
        esac
        if ! printf '%s\n' "$refs" | grep -Fxq -- "$name"; then
            echo "UNUSED  $name: no config file names @secret:$name"
        fi
        if [ -n "$problem" ]; then bad=1; else echo "ok      $name"; fi
    done
    for name in $refs; do
        case " $seen " in *" $name "*) ;; *) echo "UNREGISTERED $name: add a line to $REGISTRY"; bad=1 ;; esac
    done
    return "$bad"
}

# The dry run. awk holds each value in memory to find one held twice and
# prints only places and names.
import_dry_run() {
    files=$(config_files)
    [ -n "$files" ] || { echo "import (dry run): no config file to read; nothing written"; return 0; }
    printf '%s\n' "$files" | while IFS= read -r f; do printf '%s\0' "$f"; done |
        xargs -0 awk -v config="$SYSTEM_TOOLS_CONFIG" -v shell="$HOME/.config/shell/" '
        function tool(path,   rest) {
            if (index(path, shell) == 1) return "shell"
            rest = substr(path, length(config) + 2)
            if (rest ~ /\//) { sub(/\/.*/, "", rest); return rest }
            sub(/\.env$/, "", rest); return rest
        }
        {
            line = $0
            sub(/^[[:space:]]*export[[:space:]]+/, "", line)
            if (line !~ /^[A-Za-z_][A-Za-z0-9_]*=/) next
            name = substr(line, 1, index(line, "=") - 1)
            if (name !~ /(TOKEN|SECRET|PASSWORD|PASSWD|_KEY|_PAT|CREDENTIALS?)$/) next
            value = substr(line, index(line, "=") + 1)
            sub(/[[:space:]]+#.*$/, "", value)
            if (value ~ /^".*"$/ || value ~ /^\047.*\047$/) value = substr(value, 2, length(value) - 2)
            if (value == "" || value == "change-me" || value ~ /^@secret:/ || value ~ /^[$`]/) next
            secret = tolower(tool(FILENAME) "-" name)
            gsub(/_/, "-", secret)
            place = FILENAME ":" FNR
            note = (value in first) ? "  (same value as " first[value] ")" : ""
            if (!(value in first)) first[value] = place
            print place, name, "->", secret note
            n++
        }
        END { printf "import (dry run): %d plaintext value(s); nothing written\n", n }'
}

case "${1:-}" in
    get)
        [ "$#" -eq 2 ] || { usage >&2; exit 1; }
        st_secret "$2"
        ;;
    doctor) doctor ;;
    status)
        rc=0
        doctor >/dev/null 2>&1 || rc=$?
        case "$rc" in
            0) echo "secrets: healthy" ;;
            3) echo "secrets: no registry at $REGISTRY" ;;
            *) echo "secrets: broken; run secrets.sh doctor"; rc=1 ;;
        esac
        exit "$rc"
        ;;
    import) import_dry_run ;;
    test)
        shift
        exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
        ;;
    -h|--help|help) usage ;;
    *) usage >&2; exit 1 ;;
esac
