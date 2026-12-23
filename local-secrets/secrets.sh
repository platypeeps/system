#!/bin/sh
# The secret registry and its checks (sd:11312). Tools read a secret through
# st_secret in lib/config.sh; this folder holds the operator's view of them.
# Usage: secrets.sh get <name>|doctor|status|cache|import [--write <tool>...]|test|help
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
              MISSING (does not resolve), UNRESOLVED (a keychain: item this
              machine lacks and no file below names; a warning, as the
              registry is shared and the Keychain is not),
              OVERDUE (rotate-by passed),
              TOKEN (op rejects the Keychain item
              system-tools/op-service-account; checked with no registry too),
              BAD (a rotate-by that is no date, or a line of more than
              five fields: a ref with a space),
              UNREGISTERED (a `@secret:<name>` in a config file with no
              line), UNUSED (a line no config file names; a warning),
              LEGACY (a shell-* name from before the
              <system>-<target>-<purpose> names that nothing on this
              machine reads; a warning, not a delete advice).
              CACHE (the shell cache is missing, unreadable, filled
              over two days ago, or lacks a `used-by shell` name
              ~/.config/shell/env.sh reads).
              Exits 1 on any but UNRESOLVED, UNUSED and LEGACY.
  status      doctor's verdict in one line; when broken, its first
              problem by kind and registry line, never a name, a ref or
              a path. Exits 0 when healthy, 3 when there is no registry
              and no rejected token, 1 when broken;
              local-health-check reads these codes.
  cache       Read every `used-by shell` name in one `op inject` call and
              write the lines env.sh loads, encrypted, to
              ~/.local/state/system/secrets/shell-cache.enc; the key is
              the Keychain item system-tools/shell-cache. A failed or short
              read writes nothing and exits 1.
  import      Dry run: each plaintext secret in <config>'s .env files and
              ~/.config/shell/env.sh*, by file, line and name, the secret
              name it would get, a value held in two places, and a name
              holding two values (COLLISION). Never a value; writes nothing.
  import --write <tool>...
              Move the values of each named <config>/<tool>/.env into
              1Password (vault SECRETS_OP_VAULT, default system-tools; on
              stdin), list each in the registry, and rewrite each line as
              VAR=@secret:<name>. Refuses a tool whose .env a reader takes
              as text (KEPT), and stops on a COLLISION, before any write;
              equal values share one secret. Other files stay as they are.
  import --write shell
              The same for ~/.config/shell/env.sh, then `cache`, then a
              new env.sh whose lines read the cache, put in place only when
              it exports what the old one does in clean sh and zsh shells.
              A line it rewrote before that reads a shell-* name or the
              old missing mark moves again, its value read from the store.
  test        Run this folder's tests.
  help        This text.

The files doctor and import read: <config>/*.env, <config>/<tool>/.env and
<config>/<tool>/*.env, and ~/.config/shell/env.sh. <config> is
${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}.
USAGE
}

# Every config file that may hold a value or a reference, one per line.
config_files() {
    # -L: st_source_env reads a linked .env too.
    find -L "$SYSTEM_TOOLS_CONFIG" -maxdepth 2 -type f \( -name .env -o -name '*.env' \) 2>/dev/null | sort
    for f in "$HOME/.config/shell/env.sh" "$HOME"/.config/shell/env.sh.bak-*; do
        [ ! -f "$f" ] || printf '%s\n' "$f"
    done
}

# The registry's lines, `<line> <name> <ref> <used-by> <scope> <rotate-by>`.
registry_lines() {
    awk '!/^[[:space:]]*(#|$)/ { print NR, $1, ($2 == "" ? "-" : $2), ($3 == "" ? "-" : $3),
        ($4 == "" ? "-" : $4), ($5 == "" ? "-" : $5) }' "$REGISTRY"
}

# True when a config file holds <name> as a whole word, a reference or not.
# A file that does not read counts: nobody can tell that it does not.
named_here() {
    config_files | while IFS= read -r f; do
        LC_ALL=C grep -aho '[A-Za-z0-9._-][A-Za-z0-9._-]*' "$f" 2>/dev/null ||
            [ -r "$f" ] || printf '%s\n' "$1"
    done | grep -Fxq -- "$1"
}

# Each name a config file references as @secret:<name>, once.
referenced() {
    config_files | while IFS= read -r f; do
        grep -ho '@secret:[A-Za-z0-9._-]*' "$f" 2>/dev/null || :
    done | sed 's/^@secret://' | sort -u
}

doctor() {
    bad=0
    # An unattended read takes this Keychain token; one op rejects fails
    # every such read, registry or not. A token cut short on entry read
    # "unexpected end of JSON input" here and nowhere else (sd:11824).
    # The token lives only in this subshell, tracing off: `sh -x` printed
    # it from an assignment and an assignment prefix (sd:11824 review).
    if ! why=$( { set +x; } 2>/dev/null
        sa=$(security find-generic-password -s system-tools/op-service-account -w 2>/dev/null) &&
            [ -n "$sa" ] || exit 0
        err=$(OP_SERVICE_ACCOUNT_TOKEN=$sa op whoami </dev/null 2>&1 >/dev/null) && exit 0
        printf '(%s characters): %s\n' "${#sa}" "$(printf '%s\n' "$err" | head -n 1)"
        exit 1); then
        echo "TOKEN   Keychain item system-tools/op-service-account: op rejects it $why"
        bad=1
    fi
    [ -f "$REGISTRY" ] || {
        echo "no registry at $REGISTRY: nothing to check"
        [ "$bad" = 0 ] && return 3
        return 1
    }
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
    # Fields split on blanks, so every reader cut a ref with a space at it
    # and read another item (sd:11502).
    for name in $(awk '!/^[[:space:]]*(#|$)/ && NF > 5 && $6 !~ /^#/ { print $1 }' "$REGISTRY"); do
        echo "BAD     $name: more than five fields; a ref with a space is cut, so name the 1Password item by its ID"
        bad=1
    done
    # Read every secret first, 8 at a time: one `op read` each, one after
    # another, took the hub past the health sweep's 30 s bound (sd:11836).
    # A good read leaves <dir>/<registry line>.ok, a failed one its message
    # in <dir>/<registry line>; no .ok file is a missing secret, whatever
    # stopped the read. Files are named by line number, never by the name.
    # stdin stays the caller's: from a terminal the signed-in 1Password app
    # answers; an unattended run has none and takes the token path.
    # No folder, no verdict.
    reads=$(mktemp -d "${TMPDIR:-/tmp}/secrets-doctor.XXXXXX") && [ -d "$reads" ] ||
        { echo "FAILED  no temp folder for the reads under ${TMPDIR:-/tmp}"; return 1; }
    running=0
    for line in $(registry_lines | awk '{ print $1 "|" $2 }'); do
        # An async list reads /dev/null unless told: fd 3 is the caller's stdin.
        (st_secret "${line#*|}" >/dev/null 2>"$reads/${line%%|*}" && : >"$reads/${line%%|*}.ok") <&3 &
        running=$((running + 1))
        [ "$running" -lt 8 ] || { wait; running=0; }
    done 3<&0
    wait
    # The cache names env.sh and the files it sources read (sd:14449);
    # a sourced file that does not read is a problem, not a skip.
    here=$("${PYTHON:-python3}" "$DIR/secrets_cache.py" here 2>"$reads/here.err") || {
        cat "$reads/here.err" || : # absent when $reads takes no file; go on under set -e
        bad=1
    }
    seen=
    for line in $(registry_lines | awk '{ print $2 "|" $6 "|" $4 "|" $1 }'); do
        at=${line##*|}
        line=${line%|*}
        name=${line%%|*}
        users=${line##*|}
        rotate=${line#*|}
        rotate=${rotate%|*}
        case " $seen " in *" $name "*) continue ;; esac
        seen="$seen $name"
        problem=
        unresolved=
        cached=__st_s_$(printf '%s' "$name" | tr '.-' '__')
        if [ ! -e "$reads/$at.ok" ]; then
            why=
            [ ! -s "$reads/$at" ] || why=$(head -n 1 "$reads/$at")
            # The Keychain is per machine and the registry is shared: an item
            # nothing here reads may live on another machine alone (sd:15495).
            # A shell name stays MISSING: `cache` reads each one and writes
            # nothing when one fails.
            case ",$users,:$why" in
                *,shell,*:*) ;;
                *",:st_secret: secret $name did not resolve from keychain:"[!\ ]*)
                    named_here "$name" || printf '%s\n' "$here" | grep -Fxq -- "$cached" || unresolved=1 ;;
            esac
            if [ -n "$unresolved" ]; then
                echo "UNRESOLVED $name: $why No config file here reads it; a reader outside them fails."
            else
                echo "MISSING $name: ${why:-the read left no result in $reads}"
                problem=1
            fi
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
        case ",$users," in
            *,shell,*) ;; # env.sh reads it from the cache, not as @secret:
            *) printf '%s\n' "$refs" | grep -Fxq -- "$name" ||
                echo "UNUSED  $name: no config file names @secret:$name" ;;
        esac
        # sd:13896 B3: a shell-* name still reads; it goes once every
        # machine's `import --write shell` moved env.sh to the new name.
        # A name env.sh or a config file still reads is no legacy one:
        # `export TOKEN=` keeps shell-token. No delete advice: this machine
        # cannot see what another reads (review of sd:13900).
        case "$name" in
            shell-*)
                printf '%s\n' "$refs" | grep -Fxq -- "$name" ||
                    printf '%s\n' "$here" | grep -Fxq -- "$cached" ||
                    echo "LEGACY  $name: not read on this machine" ;;
        esac
        if [ -n "$problem" ]; then bad=1; elif [ -z "$unresolved" ]; then echo "ok      $name"; fi
    done
    for name in $refs; do
        case " $seen " in *" $name "*) ;; *) echo "UNREGISTERED $name: add a line to $REGISTRY"; bad=1 ;; esac
    done
    rm -rf "$reads"
    "${PYTHON:-python3}" "$DIR/secrets_cache.py" check || bad=1
    return "$bad"
}

# doctor's first problem on stdin, as status names it (sd:15497): its kind
# and its registry line, each word written here. The health report keeps
# the line, so nothing doctor read is echoed: a value pasted into a
# registry field, a name too, or what op says would stay there. It also
# keys the report, and a line number moves less than an age or a clock.
first_problem() {
    grep -Ev '^(ok|UNRESOLVED|UNUSED|LEGACY) ' | head -n 1 | {
        read -r kind word rest || :
        case "$kind" in MISSING | BAD) word=${word%:} ;; esac # OVERDUE and DUPLICATE print none
        case "$kind $rest" in
            "MISSING "*"env.sh sources it and it does not read") echo "MISSING a file env.sh sources" ;;
            MISSING\ * | BAD\ * | OVERDUE\ * | DUPLICATE\ *)
                at=$(n=$word LC_ALL=C awk '!/^[[:space:]]*(#|$)/ && $1 == ENVIRON["n"] { print NR; exit }' \
                    "$REGISTRY" 2>/dev/null) || at=
                echo "$kind${at:+ at registry line $at}" ;;
            CACHE\ *) case "$word" in
                    missing: | unreadable: | stale:) echo "CACHE ${word%:}" ;;
                    lacks) echo "CACHE lacks a name" ;;
                    *) echo CACHE ;;
                esac ;;
            TOKEN\ * | UNREGISTERED\ * | FAILED\ *) echo "$kind" ;;
        esac
    }
}

case "${1:-}" in
    get)
        [ "$#" -eq 2 ] || { usage >&2; exit 1; }
        st_secret "$2"
        ;;
    doctor) doctor ;;
    status)
        rc=0
        found=$(doctor 2>/dev/null) || rc=$?
        case "$rc:$found" in
            0:*"UNRESOLVED "*) echo "secrets: healthy; UNRESOLVED Keychain items, see secrets.sh doctor" ;;
            0:*) echo "secrets: healthy" ;;
            3:*) echo "secrets: no registry at $REGISTRY" ;;
            *) found=$(printf '%s\n' "$found" | first_problem)
                printf 'secrets: broken (secrets.sh doctor lists all): %s\n' \
                    "${found:-doctor exited $rc and named no problem}"
                rc=1 ;;
        esac
        exit "$rc"
        ;;
    cache)
        [ "$#" -eq 1 ] || { usage >&2; exit 1; }
        exec "${PYTHON:-python3}" "$DIR/secrets_cache.py" fill
        ;;
    import) shift; exec "${PYTHON:-python3}" "$DIR/secrets_import.py" "$@" ;;
    test)
        shift
        exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
        ;;
    -h|--help|help) usage ;;
    *) usage >&2; exit 1 ;;
esac
