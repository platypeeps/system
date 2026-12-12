#!/bin/sh
# Ask Jev one typed question from the shell, and print the answer.
# Usage: jev.sh ask|noul|choice|score|status|record|test
#
# Exit codes: 0 answered, 3 not configured on this machine, 1 a real error.
# local-health-check reads these codes.
set -e

# `local-bin-links` links this onto PATH as `jev`, so $0 is then the symlink in
# ~/bin/common and ../lib beside the real script is not beside $0.
# Walk $0 to where the file actually lives before resolving anything.
SELF="$0"
while [ -L "$SELF" ]; do
  target=$(readlink "$SELF")
  case "$target" in
    /*) SELF="$target" ;;
    *)  SELF="$(dirname "$SELF")/$target" ;;
  esac
done
DIR="$(cd "$(dirname "$SELF")" && pwd)"
. "$DIR/../lib/config.sh"

# <config>/jev/.env provides defaults only — values already in the environment win,
# an empty one too, so `JEV_MODEL=jev-1.13.0 jev noul ...` pins a model for one
# call and a suite's `JEV_METER=0` beats a `JEV_METER=1` in the file (sd:2799).
# st_source_env keeps that rule for every name the file sets (sd:3553).
# The key normally comes from ~/.config/shell/env.sh and not from .env at all.
# The .env lives outside the checkout, in <config>/jev/ (<config> is
# $SYSTEM_TOOLS_CONFIG, default ~/.config/system).
st_source_env jev

# The local Kev is the one live arm, and shadow mode is off (sd:13552):
# every call goes to Kev on loopback, never Jev or a comparison arm, and a
# shadow file a satellite still holds no longer counts. A value exported or
# set in <config>/jev/.env wins: JEV_LOCAL_ONLY=0 asks Jev again, and
# JEV_SHADOW=on brings shadow mode back.
[ -n "${JEV_LOCAL_ONLY+set}" ] || JEV_LOCAL_ONLY=1
[ -n "${JEV_SHADOW+set}" ] || JEV_SHADOW=off
export JEV_LOCAL_ONLY JEV_SHADOW

# The Kev arm asks the server local-kev runs, so it also reads that service's
# <config>/kev/.env: a checkpoint, port or key changed for `kev.sh serve` is
# the one the arm asks and records. Those values are defaults below everything
# above -- an exported value or <config>/jev/.env wins, and JEV_COMPARE_KEV_URL
# or JEV_COMPARE_KEV_MODEL beats them both. KEV_PORT only builds the URL.
# A `@secret:<name>` value resolves as kev.sh's st_source_env resolves it;
# one that does not resolve reads as unset and is named on stderr, so the
# ref itself never reaches the server as a key (sd:11498).
# Xtrace stays off from here to the exports: each line below may hold the
# key, and `sh -x jev.sh` would print it (sd:11498 review).
case $- in *x*) jev_trace=1 ;; *) jev_trace= ;; esac
set +x
KEV_ENV_FILE="$(st_config_dir kev)/.env"
kev_value() {
  [ -f "$KEV_ENV_FILE" ] || return 0
  # shellcheck disable=SC1090 # the config file, named at run time
  kev_v=$( unset "$1"; . "$KEV_ENV_FILE" >/dev/null 2>&1; eval "printf '%s' \"\${$1:-}\"" ) || kev_v=
  case "$kev_v" in
    @secret:*) [ -n "${2:-}" ] || kev_v=$(st_secret "${kev_v#@secret:}" "$1") || kev_v= ;;
  esac
  printf '%s' "$kev_v"
  unset kev_v
}
# Set-ness decides the fallback, not the value: an exported empty KEV_API_KEY
# switches auth off. The service key follows the server, not whether a URL
# is set: it goes to the URL kev.sh serves (127.0.0.1 and the service's
# port, 8009 unless KEV_PORT names one), spelled out in JEV_COMPARE_KEV_URL
# or not. Any other URL may be another server: it gets no key from kev's
# .env, and no ref is read for it.
[ -n "${KEV_MODEL+set}" ] || KEV_MODEL="$(kev_value KEV_MODEL)"
kev_port="${KEV_PORT:-$(kev_value KEV_PORT)}"
kev_own=1
if [ -n "${JEV_COMPARE_KEV_URL:-}" ]; then
  kev_own=
  kev_serves="${kev_port:-8009}"
  # Digits only: a port with a pattern character would match any URL.
  case "$kev_serves" in
    ''|*[!0-9]*) ;;
    *) case "$JEV_COMPARE_KEV_URL" in
         "http://127.0.0.1:$kev_serves"|"http://127.0.0.1:$kev_serves"/*) kev_own=1 ;;
       esac ;;
  esac
fi
# The key goes on as written, an `@secret:` ref unread: jev.py reads it
# only when a Kev request is about to go, so a Keychain or 1Password read
# never stalls a call that sends Kev nothing (`kev_key`).
if [ -z "${KEV_API_KEY+set}" ] && [ -n "$kev_own" ]; then
  KEV_API_KEY="$(kev_value KEV_API_KEY raw)"
fi
case "${KEV_API_KEY:-}" in change-me|changeme) KEV_API_KEY="" ;; esac
if [ -z "${JEV_COMPARE_KEV_URL:-}" ] && [ -n "$kev_port" ]; then
  JEV_COMPARE_KEV_URL="http://127.0.0.1:$kev_port/v1/systemone"
fi
unset kev_port kev_own kev_serves
for var in KEV_MODEL KEV_API_KEY JEV_COMPARE_KEV_URL; do
  eval "value=\${$var:-}"
  # shellcheck disable=SC2163 # exports the variable var names
  [ -z "$value" ] || export "$var"
done
unset value
[ -z "$jev_trace" ] || set -x
unset jev_trace

# The meter loads `sd_db` from the command pack's lib/ (jev_meter.py, sd:3279),
# so the interpreter no longer decides which copy runs. Pick it the way
# sd-db does: PYTHON, then SD_DB_PYTHON, then the command pack's venv, then
# python3.
if [ -z "${PYTHON:-}" ]; then
  for candidate in "${SD_DB_PYTHON:-}" \
                   "$HOME/repos/platypeeps/sd-workflow/.venv/bin/python"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
      PYTHON="$candidate"
      break
    fi
  done
fi

case "$1" in
  test)
    shift
    [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" jev "$@"
    export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  ask|noul|choice|score|status|enabled|on|off|shadow|record)
    # A caller that names itself nowhere is named after the program that ran
    # this one (`jev.py` `parent_args`). Looked up only then: one `ps` per call.
    # Each argument on its own: a question's text may mention `--caller`.
    named=
    for arg in "$@"; do
      case "$arg" in --caller|--caller=*) named=1; break ;; esac
    done
    if [ -z "${JEV_CALLER:-}" ] && [ -z "$named" ]; then
      JEV_PARENT_ARGS="$(ps -o args= -p "$PPID" 2>/dev/null)"; export JEV_PARENT_ARGS
    fi
    exec "${PYTHON:-python3}" "$DIR/jev.py" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: jev.sh ask|noul|choice|score|status|enabled|on|off|shadow|record|test

Jev is TypeSafe's System One model. It answers a narrow question about some
state with a type and a probability, in about the time a shell pipeline takes
to run. It does not write prose and does not explain itself. Code decides what
to do with the number.

  noul  INSTRUCTIONS      probability that the condition holds, 0 to 1
                          --gate P   print yes/no against P, for `if` in sh
  choice INSTRUCTIONS     pick one of a named set; prints the chosen name
                          --criteria name[=description],...  or @file.json
                          --unsure-below P  print `unsure` under that confidence
  score INSTRUCTIONS      position on ordered levels; prints the number
                          --levels "low,middle,high"  or @file.json
  ask                     several questions in one request, which is how they
                          run in parallel and stay cheap
                          --questions FILE|-   JSON object, the API's own shape
  status                  switch, key, endpoint and a one-question probe
                          exit 0 ok, 3 off or unkeyed here, 1 up and broken
                          local-health-check reads these codes
  enabled [STAGE]         can Jev answer on this machine? exit 0 yes, 3 no.
                          Costs nothing and calls nothing. --why says which.
                          STAGE names a caller's own variable, e.g.
                          JEV_ADVERSARIAL_GATE: exit 3 if that variable switched
                          the stage off. Unset means on, so one call answers
                          both halves and the vocabulary lives in one place.
  on | off                set the switch, fleet-wide for this machine
  shadow on|off           every call is still made and recorded, and the
                          caller gets its --fallback, or exit 3 without one,
                          so its old mechanism runs. The file counts only
                          with JEV_SHADOW unset, and this wrapper sets it
                          off (sd:13552)
  record                  write one event for a decision this tool did not
                          make: what your own mechanism answered, how long it
                          took, and why Jev was not used. Sends nothing, needs
                          no key, prints nothing, always exits 0.
  test                    run the unittest suite in tests/

Jev is experimental, so nothing may depend on it. Every caller keeps its old
path and uses one of two shapes:

  if jev enabled; then verdict=$(jev noul ... ); else verdict=$(old_way); fi

  verdict=$(jev noul 'Is this a real defect?' --state f --gate 0.8 --fallback yes)

`--fallback` prints what you gave it and exits 0 when Jev is switched off,
unkeyed, or failing, and says why on stderr. It is never silent: a lane that
quietly stops running is the bug this shape exists to avoid.

Every call is measured, and the measurement can never cost you anything: it is
written after your answer is printed, into `sd.db` when there is one, and a
machine with no database records nothing and behaves exactly as before. Name
yourself with --caller and --stage (or JEV_CALLER and JEV_STAGE) so the row
can be found again; JEV_METER=0 switches recording off.

Your own mechanism is the control arm and is measured too. `jev enabled STAGE
--record` writes the decline when the answer is no, and `jev record` writes
what your path then did. `--shadow ANSWER` asks anyway, records both answers
and prints yours, so a stage produces a paired sample without changing what it
does. It costs a real call, so it is off unless you pass it. `--baseline
ANSWER` is the live form: the judgment is printed and used as before, your
answer is recorded beside it as one pair, and `changed` compares the two.
--baseline-ms N times your own path. Not with --shadow.

--local-only sends the call to the local Kev alone (JEV_COMPARE_KEV_URL,
default http://127.0.0.1:8009/v1/systemone), never to Jev or a comparison arm.
A Kev URL that is not a loopback address is refused before anything is sent;
Kev down is a decline, like Jev down. `enabled STAGE --local-only` answers for
that path. The stages in LOCAL_ONLY_STAGES (jev.py) are local-only always.

Each caller also has a variable of its own -- JEV_HEALTH_CHECK,
JEV_ADVERSARIAL_GATE and the like -- and it only switches that one stage off:
`enabled STAGE` reads it, and unset means on. They were opt-ins at first, and
a per-caller switch that defaults to off makes every integration added after
it silently never run. The words it accepts are the switch file's own: 0, off,
false, no, disabled. Anything else, including a word this does not know,
leaves the stage on.

The switch lives in a file, not only in a variable, because cron and launchd
read no shell profile. Absent means enabled; `jev off` writes it. A machine
with no key behaves exactly like a machine with the switch off -- and so does
one whose key is still the `.env.example` placeholder, and one whose
JEV_TIMEOUT or JEV_RETRIES does not parse. Unconfigured is not broken: all of
them exit 3, send nothing, and honour a fallback. `jev on` and `jev off`
consult none of it, so the remedy stays reachable on a machine that is
misconfigured.

Only one option may read stdin per call. `--state` defaults to `-`, so
`ask --questions -` needs a file for one of the two.

shared options:
  --state FILE|-          what the question is about; stdin by default
  --state-format text|json    json parses the file; text sends it as a string
  --id NAME               question id, which code sees and the model does not
  --subject NAME          what was judged, for the ledger only; never sent.
                          Recorded as the row's question id in place of --id
  --json                  print the whole answer, distribution included
  --model NAME            default jev-latest

examples:
  git log -1 --format=%s | jev choice 'Which change type is this?' \
      --criteria 'feat=new capability,fix=corrects behaviour,chore=housekeeping'
  jev noul 'Does this need a human tonight?' --state finding.txt --gate 0.8

Why a command and not an MCP server: a command costs a session nothing, and
cron and git hooks can call it too. Claude Code and Codex both reach it
through Bash. Claude Code's own skill for authoring the questions is
`typesafe-ai`; this is the thing the questions run on.

Why a command and not a `claude -p` prompt job: a judgment made this way does
not depend on an agent session. Thirteen agent-driven cron jobs died on
2026-09-19 when that session expired, and a `JOB_COMMAND` calling this one
would have survived it.

environment:
  TYPESAFE_API_KEY   required; normally exported from ~/.config/shell/env.sh
  JEV_URL            endpoint (default https://api.typesafe.ai/v1/systemone)
  JEV_MODEL          model (default jev-latest)
  JEV_TIMEOUT        seconds per attempt (default 30)
  JEV_RETRIES        retries for 429/529/5xx, doubling backoff (default 3)
  JEV_ENABLED        1/0 for one call or one session; beats the switch file
  JEV_FLAG_FILE      switch file (default ~/.config/jev/enabled)
  JEV_SHADOW         1/0 for one call or one session; beats the shadow file,
                     which sits beside the switch file. Default off
  JEV_LOCAL_ONLY     1 (the default here) sends every call to the local Kev
                     alone, as --local-only does; 0 asks Jev (sd:13552)
  JEV_TRACES_URL     OTLP/HTTP traces endpoint; one metadata-only span per call
                     (off when unset; local-telemetry takes
                     http://127.0.0.1:4338/v1/traces)
  JEV_TRACES_TIMEOUT seconds for that post (default 0.5)
  JEV_CORPUS         0/off: store no trace corpus (unset means on)
  JEV_CORPUS_DIR     where it goes (default ~/.local/share/sd/jev-corpus);
                     one JSON line per call per arm, with the request and
                     the response, so a run can be redone from stored data
  JEV_CORPUS_DAYS    UTC days of corpus files kept before today's (default 30)
  JEV_COMPARE_STAGES stages that run the arms, separated by commas: the Kev
                     arm, and the Haiku arm when a transport is named
                     (unset means none)
  JEV_COMPARE_HAIKU_VIA  anthropic, openrouter, claude-cli or baseten: run
                     the second comparison arm (unset means off)
  JEV_COMPARE_*      keys, endpoints, prices and timeout of the arms;
                     see .env.example and the README
Defaults for these may also sit in <config>/jev/.env (<config> is
$SYSTEM_TOOLS_CONFIG, default ~/.config/system; copy local-jev/.env.example);
an exported value wins over the file.
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") ask|noul|choice|score|status|enabled|on|off|shadow|record|test" >&2
    exit 1
    ;;
esac
