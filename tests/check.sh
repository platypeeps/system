#!/bin/sh
# Every native suite on this machine, plus the macOS-only suites on a Mac.
# The root Makefile's `check` target runs this, and so does the local merge
# gate: `sd-ship merge` runs `sd-check`, which finds `make check`, in a
# clean detached worktree of the pull request's head.
#
# The environment is built here, not borrowed from the caller. The command
# pack is fetched into `.ci/pack` (gitignored) at the SHA in `.sd-pack-rev`,
# the one pin. `.ci/bin/python3` is the machine's python 3.14 or later,
# 3.15 first. Each suite then runs under `env -i` with an isolated HOME and
# TMPDIR outside the tree and a PATH of that bin plus the system
# directories.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
PIN_FILE="$ROOT/.sd-pack-rev"
PACK_URL="${CI_PACK_URL:-https://github.com/platypeeps/sd-workflow.git}"
PACK_CLONE="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}"
# Longest first, so that when the jobs run fewer at a time (below) the long
# ones start at once. repo-sync is a leg of its own (sd:3750): dealt into a
# tools shard it held that shard to 13 minutes. Its two suites run as two
# shards (sd:3962): whole, the leg took 450 s, the longest job of the gate.
# machine-setup is a leg too, one shard per suite (sd:16319): promote and the
# doctor gate in one tools shard set the gate's time at 41 minutes.
LEGS="repo-sync machine-setup tools shared"
# sd:9926: 8 shards, as 8 lanes run at once; 4 left a lane idle.
TOOLS_SHARDS=8
REPO_SYNC_SHARDS=2
MACHINE_SETUP_SHARDS=8

usage() {
  cat <<'USAGE'
Usage: check.sh run
       check.sh preflight
       check.sh suite <name>
       check.sh pack
       check.sh legs

  run    the preflight, then the legs and (on macOS) each suite of
         tests/macos-only-suites.txt in parallel; the first failure stops
         the rest, and the run exits 1
  preflight  the preflight alone, as `run` starts; `make precheck` runs
         this, so sd-check and a build run's review run it (sd:13840);
         a pass on a clean tree records HEAD in .ci/, and `run` at that
         HEAD skips its preflight (sd:13843)
  suite  the one suite named by a run_suite line in tests/ci-native.sh
         or a line of tests/macos-only-suites.txt, in the same environment
         and venv, after the preflight's fast guards and its lint scoped
         to the suite's folders, without its slow repository-wide checks;
         `make test SUITE=<name>` runs this
  pack   fetch the pack at the pin into .ci/pack and run nothing; a
         hand run with a *_TEST_SCRIPT override takes it (lib/hand-run.sh)
  legs   print the leg names

Environment:
  SD_PACK_ROOT       the machine's clone of the command pack; the pinned
                     commit is fetched from it when it holds that commit
                     (default: ~/repos/platypeeps/sd-workflow)
  CI_PACK_URL        where to fetch the pinned command pack from otherwise
                     (default: https://github.com/platypeeps/sd-workflow.git)
  CHECK_LANES        how many jobs run at once (default: 32 over
                     SD_GATE_POOL_SIZE, the gate cap a slot holder
                     exports, at most 8)
  CHECK_FULL         1 runs every suite; otherwise `run` runs the suites
                     the change since CHECK_BASE needs (tests/gate-scope.sh)
  CHECK_BASE         the base of that change (default origin/main)
  XDG_STATE_HOME     where doctor gate's record of the nightly full run
                     is; with no pass in 26 h, every suite runs
                     (default: ~/.local/state)
  XDG_CACHE_HOME     where the gate venv is cached, under system-check/,
                     one per pack lib/ and python (default: ~/.cache)

`make check` runs `check.sh run`. Each needs python 3.14 or later (3.15
first), git, sqlite3, lsof, ps, rsync, shellcheck and ruff on PATH, and network access when no local
clone holds the pin.
USAGE
}

case "${1:-}" in
  -h|--help|help) usage; exit 0 ;;
  legs) echo "$LEGS"; exit 0 ;;
  run|preflight) [ "$#" -eq 1 ] || { usage >&2; exit 1; } ;;
  suite) [ "$#" -eq 2 ] && [ -n "$2" ] || { usage >&2; exit 1; } ;;
  pack) [ "$#" -eq 1 ] || { usage >&2; exit 1; } ;;
  *) usage >&2; exit 1 ;;
esac

# The pack pin: one full commit sha in `.sd-pack-rev`; bump it deliberately.
# sd:1439: schema 14 stores repository paths as `~/` keys, and a pack older
# than pack #1166 writes the absolute path, so a nightly planner's registration
# failed its foreign key. Pack #1166 merged as 6d6214f6.
pin="$(cat "$PIN_FILE" 2>/dev/null || true)"
case "$pin" in
  *[!0-9a-f]*|"") echo "check.sh: no 40-hex pack sha in $PIN_FILE" >&2; exit 1 ;;
esac
[ "${#pin}" -eq 40 ] || { echo "check.sh: no 40-hex pack sha in $PIN_FILE" >&2; exit 1; }

env_dir="$ROOT/.ci"
pack="$env_dir/pack"
fetch_pack() {
  [ "$(git -C "$pack" rev-parse -q --verify HEAD 2>/dev/null)" != "$pin" ] || return 0
  # sd:2720: a gate runs in a fresh worktree, so this fetch ran in every
  # gate. The machine's own clone answers it when it holds the pin.
  source="$PACK_URL"
  if git -C "$PACK_CLONE" cat-file -e "$pin^{commit}" 2>/dev/null; then
    source="$PACK_CLONE"
  fi
  echo "check.sh: fetching the pack from $source"
  rm -rf "$pack"
  git init -q "$pack"
  git -C "$pack" fetch -q --depth 1 "$source" "$pin"
  git -C "$pack" -c advice.detachedHead=false checkout -q FETCH_HEAD
}
# `pack` needs git alone: a hand run's own python runs the suite.
if [ "$1" = pack ]; then
  command -v git > /dev/null || { echo "check.sh: git is not on PATH; the pack fetch needs it" >&2; exit 1; }
  fetch_pack
  echo "check.sh: pack $pin in $pack"
  exit 0
fi

# Any python 3.14 or later runs the suites, 3.15 first (sd:13553): the
# pinned pack's lib/ needs 3.14. A name on PATH counts only when its own
# version probe says so.
python=
for name in python3.15 python3.14 python3; do
  found="$(command -v "$name" || true)"
  if [ -n "$found" ] && "$found" -I -c 'import sys; sys.exit(sys.version_info[:2] < (3, 14))' 2> /dev/null; then
    python="$found"
    break
  fi
done
[ -n "$python" ] || { echo "check.sh: no python 3.14 or later on PATH (python3.15, python3.14 or python3); the suites need one" >&2; exit 1; }
for tool in git sqlite3 lsof ps rsync; do
  command -v "$tool" > /dev/null || { echo "check.sh: $tool is not on PATH; the suites call it" >&2; exit 1; }
done
# The preflight's lint (sd:6742).
for tool in shellcheck ruff; do
  command -v "$tool" > /dev/null || { echo "check.sh: $tool is not on PATH; the lint needs it: brew install $tool" >&2; exit 1; }
done

# A lane job leads a process group of its own, so what it leaves running
# ends with it. A sandbox may deny setpgid (system sd:7913): the run then
# refuses before any job, by name, as a job's leftovers would outlive it.
# A probe that fails is no answer: it is named with its status (sd:7954).
if [ "$1" = run ]; then
  probe=0
  denied="$("$python" -I -c 'import os
try:
    os.setpgid(0, 0)
except OSError as exc:
    print(exc.strerror or exc)')" || probe=$?
  [ "$probe" -eq 0 ] || {
    echo "check.sh: the process group probe ($python -I -c) exited $probe; nothing was run" >&2
    exit 1
  }
  [ -z "$denied" ] || {
    echo "check.sh: process group denied ($denied); the gate needs its own process groups, nothing was run" >&2
    exit 1
  }
fi

mkdir -p "$env_dir/bin"
# sd:16290: `ln -sf` unlinks, then links; a run started beside this one may
# link in between. Its link counts when it names the same python.
ln -sf "$python" "$env_dir/bin/python3" || [ "$(readlink "$env_dir/bin/python3")" = "$python" ]
# A suite must never reach the machine's launchd. Every suite that drives
# launchctl puts its own stub first on PATH; this one sits behind those and
# in front of /bin, so a call that misses its stub fails and is recorded
# instead of registering a job in the real gui domain. That happened once,
# when a stub directory's path held a `:` and PATH split it.
cat > "$env_dir/bin/launchctl" <<'GUARD'
#!/bin/sh
# HOME names the job; the parent chain names the suite that called.
{
  echo "launchctl $* (HOME=$HOME, cwd $PWD)"
  pid=$PPID
  while [ "${pid:-1}" -gt 1 ]; do
    echo "  from: $(ps -o command= -p "$pid" | cut -c1-200)"
    pid=$(ps -o ppid= -p "$pid" | tr -d ' ')
  done
} >> "${CI_WORK_ROOT:?}/launchctl-leaks"
echo "check.sh: a suite called the real launchctl: launchctl $*" >&2
exit 1
GUARD
chmod +x "$env_dir/bin/launchctl"

fetch_pack
echo "check.sh: pack $pin, $("$python" --version)"

# sd:9926: one venv per pack lib/ tree and python, kept across gates;
# tests/gate-venv.sh builds it on a miss. A gate's worktree is new each
# time, so the cache sits outside it. One unused for 14 days goes.
# lock1 names the publication protocol: 0bf86d00 and older publish
# without the cache lock, so they must not share a path with this one.
venv_cache="${XDG_CACHE_HOME:-$HOME/.cache}/system-check"
lib_tree="$(git -C "$pack" rev-parse -q --verify HEAD:lib 2>/dev/null || echo "$pin")"
venv_key="$("$python" -I -c 'import hashlib, os, sys
print(hashlib.sha256(" ".join(["lock1", sys.argv[1], os.path.realpath(sys.executable), sys.version]).encode()).hexdigest()[:16])' "$lib_tree")"
venv="$venv_cache/venv-$venv_key"
mkdir -p "$venv_cache"
find "$venv_cache" -mindepth 1 -maxdepth 1 -name 'venv-*' ! -name "venv-$venv_key" -mtime +14 -exec rm -rf {} + 2>/dev/null || :

# HOME and TMPDIR sit outside the tree: a fixture
# repository made under the checkout would find the checkout's own .git.
# /tmp and not $TMPDIR: macOS caps a socket path at 104 bytes, and a fixture
# socket under /var/folders/.../T/ plus the temp directories nested in it
# goes past that, so local-mirror-sync's socket tests failed there.
work="$(mktemp -d /tmp/system-check.XXXXXX)"

# sd:11314: `run` runs the suites the change needs, the full run when it
# cannot tell; `suite` and CHECK_FULL=1 (the nightly doctor gate) run all.
# shellcheck source=tests/gate-scope.sh
. "$DIR/gate-scope.sh"
SUITE_FOLDERS='*'
# The scope leans on the nightly full run (`doctor gate`, which writes
# this record): with no pass ended in the last 26 hours, a machine whose
# job copy is still weekly, failed or never ran gates in full.
nightly_record="${XDG_STATE_HOME:-$HOME/.local/state}/machine-setup/doctor-gate-last"
if [ "$1" = run ] && [ "${CHECK_FULL:-}" != 1 ]; then
  if "$python" -I -c 'import datetime, sys
try:
    with open(sys.argv[1], encoding="utf-8") as record:
        fields = dict(line.rstrip("\n").partition("=")[::2] for line in record)
    ended = datetime.datetime.fromisoformat(fields["ended"])
    age = (datetime.datetime.now(datetime.timezone.utc) - ended).total_seconds()
except (OSError, UnicodeDecodeError, KeyError, ValueError, TypeError):
    sys.exit(1)
sys.exit(0 if fields.get("verdict") == "pass" and -300 <= age <= 26 * 3600 else 1)' "$nightly_record"; then
    SUITE_FOLDERS="$(gate_scope "$ROOT")"
  else
    echo "check.sh: no passing full run in 26 h in $nightly_record; every suite runs"
  fi
fi
case "$SUITE_FOLDERS" in
  '*') echo "check.sh: scope: every suite" ;;
  '') echo "check.sh: scope: no tool folder changed; the preflight and root suites" ;;
  *) echo "check.sh: scope: $SUITE_FOLDERS" ;;
esac

# sd:3749: the first failed job stops the run. A lane runs each job through
# own_group, whose leader takes a process group of its own, writes its id to
# $work/<job>.pid, and then, when $work/stop exists, marks the job stopped and
# exits 143 instead of starting it. signal_jobs marks each job named by a pid
# file stopped and signals its group. The stopping lane creates stop before it
# reads the files, so either it sees the leader's id or the leader sees stop.
# When a job ends, its lane kills the group, so nothing the job left running
# outlives it, then removes the pid file.
LEADER='import os, sys
os.setpgid(0, 0)
with open(sys.argv[1] + ".pid", "w") as pid_file:
    pid_file.write(str(os.getpid()))
if os.path.isdir(sys.argv[2]):
    open(sys.argv[1] + ".stopped", "w").close()
    sys.exit(143)
os.execvp(sys.argv[3], sys.argv[3:])'
own_group() { "$python" -I -c "$LEADER" "$work/$job" "$work/stop" "$@"; }
signal_group() {
  group="$(cat "$2" 2>/dev/null)" || return 0
  case "$group" in ''|*[!0-9]*) return 0 ;; esac
  kill -"$1" "-$group" 2>/dev/null || :
}
signal_jobs() {
  for pid_file in "$work"/*.pid; do
    [ -f "$pid_file" ] || continue
    : > "${pid_file%.pid}.stopped"
    signal_group "$1" "$pid_file"
  done
}
# TERM, then KILL for a job still running after about 5 seconds.
stop_jobs() {
  signal_jobs TERM
  wait_for=5
  while [ "$wait_for" -gt 0 ] && running_jobs; do
    sleep 1
    wait_for=$((wait_for - 1))
  done
  signal_jobs KILL
}
running_jobs() {
  for pid_file in "$work"/*.pid; do
    [ ! -f "$pid_file" ] || return 0
  done
  return 1
}
# A job's group no longer hears a signal sent to this script's group, so a
# signal ends the script, and its exit ends every job still running. It waits
# for the lanes, which then see stop and claim nothing, before it removes
# $work: a lane left running could claim a job once stop was gone.
trap 'mkdir "$work/stop" 2>/dev/null || :; signal_jobs TERM; signal_jobs KILL; wait; rm -rf "$work"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
tool_path="$env_dir/bin"
for tool in git sqlite3 lsof ps rsync make shellcheck ruff; do
  tool_path="$tool_path:$(dirname "$(command -v "$tool")")"
done
tool_path="$tool_path:/usr/bin:/bin:/usr/sbin:/sbin"

# Each job gets its own HOME and TMPDIR under $work/<job>: parallel suites must not share a home's state.
# A lane sets `lead=own_group`, so each job leads a process group of its own (sd:3749).
isolated() {
  mkdir -p "$work/$job/home" "$work/$job/tmp.noindex"
  ${lead:-} env -i PATH="$tool_path" HOME="$work/$job/home" TMPDIR="$work/$job/tmp.noindex" \
    CI_WORK_ROOT="$work" CI_SYSTEM_ROOT="$ROOT" CI_VENV="$venv" \
    SD_ACCEPTANCE_PACK="$pack" SD_PACK_ROOT="$pack" \
    SD_PR_BODY="" \
    GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_OPTIONAL_LOCKS=0 \
    SUITE_FOLDERS="$SUITE_FOLDERS" TZ=UTC \
    LANG=en_US.UTF-8 PYTHONDONTWRITEBYTECODE=1 NO_PROXY='*' no_proxy='*' \
    "$@" < /dev/null
}

# `suite` (sd:3534): one suite the way the gate runs it, against the pinned
# pack, where a hand run against SD_PACK_ROOT tested the live pack instead.
# A leg with SUITE_ONLY runs only the run_suite line of that name, so each
# leg is asked until one ran it; the suite's log is the proof.
# sd:10177: it skips the preflight's repository-wide checks, 150 of 187 s
# for one suite, and builds only the venv; `make check` runs them. The
# macOS runner builds its venv itself.
if [ "$1" = suite ]; then
  job=suite
  # sd:13507: the preflight's fast guards and its lint first, the lint
  # scoped to the folders the suite's line runs from, so a lint or
  # contract break fails here and not in the lane. Its name is matched
  # whole, or with a part number (repo-sync-1), never as a pattern.
  folders="$(
    { sed -n 's/^[[:space:]]*run_suite[[:space:]]//p' "$DIR/ci-native.sh"; sh "$DIR/run-macos-only.sh" list; } \
    | awk -v n="$2" '$1 == n || (index($1, n "-") == 1 && substr($1, length(n) + 2) ~ /^[1-9]$/) {
        for (i = 2; i <= NF; i++) if ($i ~ /\//) { split($i, p, "/"); print p[1]; break } }' \
    | sort -u | tr '\n' ' ')"
  folders="${folders% }"
  if [ -n "$folders" ]; then
    echo "== quick preflight: $folders"
    scope_saved="$SUITE_FOLDERS"
    SUITE_FOLDERS="$folders"
    isolated /bin/bash --noprofile --norc "$DIR/ci-native.sh" quick
    SUITE_FOLDERS="$scope_saved"
  fi
  if sh "$DIR/run-macos-only.sh" list | awk '{ print $1 }' | grep -qxF "$2"; then
    isolated sh "$DIR/run-macos-only.sh" "$2"
  else
    echo "== venv"
    isolated /bin/bash --noprofile --norc "$DIR/ci-native.sh" venv
    ran=""
    for leg in $LEGS; do
      isolated SUITE_ONLY="$2" /bin/bash --noprofile --norc "$DIR/ci-native.sh" leg "$leg"
      # A suite in parts (repo-sync-1, repo-sync-2) leaves a log per part.
      for log in "$work/$2.log" "$work/$2"-[1-9].log; do
        [ ! -f "$log" ] || ran=1
      done
      [ -z "$ran" ] || break
    done
    if [ -z "$ran" ]; then
      echo "check.sh: no suite named $2; the run_suite lines in tests/ci-native.sh and the lines of tests/macos-only-suites.txt name them" >&2
      exit 1
    fi
  fi
  if [ -s "$work/launchctl-leaks" ]; then
    echo "== launchctl calls that missed their stub"
    cat "$work/launchctl-leaks"
    exit 1
  fi
  echo "check.sh: suite $2 passed"
  exit 0
fi

# sd:13843: the lane runs `make precheck`, then `make check` in the same
# worktree; each ran the preflight, about 3 minutes. A precheck that
# passed on a clean tree records HEAD; `run` on a clean tree at that HEAD
# builds the venv alone. A changed tree, another head or CHECK_FULL=1
# runs the preflight.
record="$env_dir/precheck-passed"
clean_head() {
  changes="$(git -C "$ROOT" status --porcelain 2>/dev/null)" || return 0
  [ -z "$changes" ] || return 0
  git -C "$ROOT" rev-parse -q --verify HEAD 2>/dev/null || :
}
head="$(clean_head)"
job=preflight
started=$(date +%s)
status=0
if [ "$1" = run ] && [ "${CHECK_FULL:-}" != 1 ] && [ -n "$head" ] && [ "$(cat "$record" 2>/dev/null)" = "$head" ]; then
  echo "check.sh: make precheck passed at $head; the preflight is skipped"
  echo "== venv"
  isolated /bin/bash --noprofile --norc "$DIR/ci-native.sh" venv || status=$?
else
  [ "$1" != preflight ] || rm -f "$record"
  echo "== preflight"
  isolated /bin/bash --noprofile --norc "$DIR/ci-native.sh" preflight || status=$?
fi
if [ "$status" -ne 0 ]; then
  echo "shard preflight: $(($(date +%s) - started))s exit=$status"
  exit "$status"
fi
if [ "$1" = preflight ]; then
  if [ -s "$work/launchctl-leaks" ]; then
    echo "== launchctl calls that missed their stub"
    cat "$work/launchctl-leaks"
    exit 1
  fi
  # Recorded only when HEAD and the clean tree held through the run.
  if [ -n "$head" ] && [ "$(clean_head)" = "$head" ]; then
    echo "$head" > "$record.tmp" && mv "$record.tmp" "$record"
  fi
  echo "check.sh: preflight passed in $(($(date +%s) - started))s"
  exit 0
fi

# Every leg and, on a Mac, every macOS-only suite run at once, unless a gate
# cap below lowers that. Run one after another they took 24 minutes here,
# and sd-check stops a check at 15. Each job
# writes its own log, printed whole once it ends, so the output does not
# interleave.
# The tools leg holds dozens of suites, one after another. It runs as
# TOOLS_SHARDS processes, each taking every n-th suite; the repo-sync and
# machine-setup legs run as REPO_SYNC_SHARDS and MACHINE_SETUP_SHARDS the
# same way.
# The macOS-only suites go first, so that when the jobs run fewer at a time
# (below) they start at once.
jobs=""
if [ "$(uname -s)" = Darwin ]; then
  # shellcheck disable=SC2086 # a list line is literal words, split on purpose
  while read -r suite command; do
    [ -n "$suite" ] || continue
    suite_in_scope $command || continue
    jobs="$jobs macos-$suite"
  done <<EOF
$(sh "$DIR/run-macos-only.sh" list)
EOF
fi
for leg in $LEGS; do
  case "$leg" in
    tools) shards=$TOOLS_SHARDS ;;
    repo-sync) shards=$REPO_SYNC_SHARDS ;;
    machine-setup) shards=$MACHINE_SETUP_SHARDS ;;
    *) jobs="$jobs leg-$leg"; continue ;;
  esac
  shard=1
  while [ "$shard" -le "$shards" ]; do
    jobs="$jobs $leg-$shard"
    shard=$((shard + 1))
  done
done

# sd:9926: CPUs / gate cap (sd:2719) gave the hub 2 lanes and made the
# gate 38 minutes; each job keeps about one CPU busy, and 8 suit one gate.
# sd:11626: 8 lanes under 8 gate slots ran 64 jobs. The gates under the
# cap the slot holder exports (SD_GATE_POOL_SIZE) share 32 jobs, at most
# 8 lanes each: a cap up to 4 keeps 8. An unset or bad cap counts as 1.
# ponytail: 32 is the hub's 4 slots x 8; read the cores if a satellite gates.
# CHECK_LANES overrides it, for the tests.
# Each lane takes the next job no lane has claimed; mkdir is the claim.
set -- $jobs
pool="${SD_GATE_POOL_SIZE:-1}"
case "$pool" in ''|*[!0-9]*|0*) pool=1 ;; esac
# More than 2 digits is above 32 already; it also keeps $(( )) in range.
[ "${#pool}" -le 2 ] || pool=32
lanes=$((32 / pool))
[ "$lanes" -le 8 ] || lanes=8
[ "$lanes" -ge 1 ] || lanes=1
case "${CHECK_LANES:-}" in ''|*[!0-9]*|0*) ;; *) lanes=$CHECK_LANES ;; esac
[ "$lanes" -le "$#" ] || lanes=$#
echo "check.sh: $# jobs, $lanes at a time"
lead=own_group
lane=0
while [ "$lane" -lt "$lanes" ]; do
  for job in $jobs; do
    [ ! -d "$work/stop" ] || break
    mkdir "$work/$job.claim" 2>/dev/null || continue
    started=$(date +%s)
    status=0
    case "$job" in
      leg-*) isolated /bin/bash --noprofile --norc "$DIR/ci-native.sh" leg "${job#leg-}" ;;
      tools-*) isolated SUITE_SHARD="${job#tools-}/$TOOLS_SHARDS" \
                 /bin/bash --noprofile --norc "$DIR/ci-native.sh" leg tools ;;
      repo-sync-*) isolated SUITE_SHARD="${job#repo-sync-}/$REPO_SYNC_SHARDS" \
                     /bin/bash --noprofile --norc "$DIR/ci-native.sh" leg repo-sync ;;
      machine-setup-*) isolated SUITE_SHARD="${job#machine-setup-}/$MACHINE_SETUP_SHARDS" \
                         /bin/bash --noprofile --norc "$DIR/ci-native.sh" leg machine-setup ;;
      macos-*) isolated sh "$DIR/run-macos-only.sh" "${job#macos-}" ;;
    esac > "$work/$job.log" 2>&1 || status=$?
    signal_group KILL "$work/$job.pid"
    rm -f "$work/$job.pid"
    # The first failure stops the rest. A job the stop marked and that ended
    # nonzero was stopped; one that ended 0 as the stop reached it passed.
    if [ "$status" -ne 0 ]; then
      if mkdir "$work/stop" 2>/dev/null; then
        stop_jobs
      elif [ -f "$work/$job.stopped" ]; then
        status=stopped
      fi
    fi
    echo "$status $(($(date +%s) - started))" > "$work/$job.status"
  done &
  lane=$((lane + 1))
done
wait
failed="" stopped=""
for job in $jobs; do
  # A job with no status file never finished: count it failed, or stopped
  # when a failure stopped the run before a lane claimed it.
  status=1 seconds=0
  [ ! -d "$work/stop" ] || status=stopped
  [ ! -f "$work/$job.status" ] || read -r status seconds < "$work/$job.status"
  label=""
  [ "$status" != stopped ] || { label=", stopped"; stopped="$stopped $job"; }
  echo "== $job (${seconds}s$label)"
  [ ! -f "$work/$job.log" ] || cat "$work/$job.log"
  case "$status" in
    0|stopped) ;;
    *) echo "check.sh: $job exited $status" >&2; failed="$failed $job" ;;
  esac
done

if [ -s "$work/launchctl-leaks" ]; then
  echo "== launchctl calls that missed their stub"
  cat "$work/launchctl-leaks"
  failed="$failed launchctl-guard"
fi

if [ -n "$failed$stopped" ]; then
  # sd-check keeps only the end of the output, so the end names the failure.
  # sd:13509: the pack's sd-check and `sd reports health` name a failure
  # by `shard <name>: <n>s exit=<code>`. A suite's run_suite line names it
  # in the log above; a job with none is named here, a macOS job by its
  # suite.
  for job in $failed; do
    echo "== tail of $job"
    [ ! -f "$work/$job.log" ] || grep -E '^(FAIL|ERROR):|^[A-Za-z]*Error|: (skipped tests|no unittest)|FAILED' "$work/$job.log" | tail -n 20
    [ "$job" != launchctl-guard ] || continue
    ! grep -Eq '^shard [^ ]+: [0-9]+s exit=[1-9][0-9]*$' "$work/$job.log" 2>/dev/null || continue
    status=1 seconds=0
    [ ! -f "$work/$job.status" ] || read -r status seconds < "$work/$job.status"
    echo "shard ${job#macos-}: ${seconds}s exit=$status"
  done
  # Each job's whole log is printed above, and sd-check keeps a failing
  # check's whole output, so the EXIT trap removes $work here too.
  [ -z "$stopped" ] || echo "check.sh: stopped:$stopped" >&2
  [ -z "$failed" ] || echo "check.sh: failed:$failed" >&2
  exit 1
fi
echo "check.sh: every suite passed"
