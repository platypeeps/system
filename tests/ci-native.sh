#!/bin/bash
# The native suites: a preflight, then the run_suite lines of one leg.
#
# tests/check.sh, which the root Makefile's `check` target runs and the local
# merge gate runs through sd-check, calls it for every leg on this machine.
# The caller starts it under `env -i` with an isolated HOME and TMPDIR and
# with CI_WORK_ROOT, CI_SYSTEM_ROOT, SD_ACCEPTANCE_PACK and SD_PR_BODY set.
# Bash, not POSIX sh: `pipefail` is what fails a suite whose output goes
# through tee.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: ci-native.sh preflight
       ci-native.sh venv
       ci-native.sh quick
       ci-native.sh leg repo-sync|machine-setup|tools|shared

  preflight  sd-docs-lint, the citation, Jev contract,
             product-name, ports, entrypoint-mode and lint gates, the unwired-suite guard, and the venv at
             $CI_WORK_ROOT/venv with the pack's lib/ (sd_db) installed
  venv       only that venv, without the repository-wide checks: what
             `check.sh suite` (`make test SUITE=<name>`) runs (sd:10177)
  quick      the preflight's fast guards and its lint, the lint scoped
             to SUITE_FOLDERS: what `check.sh suite` runs before the
             suite (sd:13507); the slow full-tree probes stay in preflight
  leg NAME   every run_suite line of one leg, under the preflight's venv

Run it through tests/check.sh (or `make check`) on a workstation; it expects
the isolated environment that script builds.
USAGE
}

case "${1:-}" in
  -h|--help|help) usage; exit 0 ;;
  preflight|venv|quick) [ "$#" -eq 1 ] || { usage >&2; exit 1; } ;;
  leg) [ "$#" -eq 2 ] || { usage >&2; exit 1; }; SUITE_LEG="$2" ;;
  *) usage >&2; exit 1 ;;
esac

cd "$CI_SYSTEM_ROOT"
python3 -c 'import sys; assert sys.version_info[:2] >= (3, 13), sys.version'
test -f "$SD_ACCEPTANCE_PACK/bin/sd-ship"
test -f "$SD_ACCEPTANCE_PACK/bin/sd-docs-lint"

# sd:13507: half the lane's gate failures came from these, which
# `make test SUITE=` skipped. Stdlib and git (and the lint's Homebrew
# tools) only, a few seconds in all; the preflight runs each again.
if [ "$1" = quick ]; then
  for guard in tests/test_jev_contract.py tests/test_instruction_caps.py tests/test_ports.py \
      tests/test_product_name.py tests/test_operator_specifics.py tests/test_lint.py; do
    python3 "$guard"
  done
  exit 0
fi

if [ "$1" = leg ]; then
  # The preflight built it; a leg never builds its own.
  export PYTHON="${CI_VENV:-$CI_WORK_ROOT/venv}/bin/python"
  test -x "$PYTHON"
else
# The preflight runs to the `fi` above run_suite; `venv` skips to the
# venv build below (sd:10177).
if [ "$1" = preflight ]; then

# The docs/work gate, which nothing ran before #238. After #230 main
# carried 165 rule 6 failures for five days with every check green;
# a human running this by hand is what found them. It takes no
# flags on purpose: since R10-D6 the working directory selects the
# repository, and --work-dir defaults to docs/work and is
# repo-relative. Passing an absolute path here would leave rule 7
# matching nothing and reporting a pass (sd-ai-command-pack#809).
# It runs before the suites because it takes under a second and the
# suites take minutes. It cannot go through run_suite, which
# requires a unittest summary; `set -e` is the gate.
#
# --pr-body is the one flag it does take, and only on a pull
# request. It is rule 5: exactly one `Work:` line, naming either a
# docs/work item or a database row as `sd:<positive integer>`. A
# body with no Work: line is a note and not a failure, so this can
# be true of every PR before it is true of every author.
#
# The lint refuses a repository without docs/work, and this one keeps
# planning documents only when a change needs them. So it runs when
# the folder exists and is skipped, with a note, when it does not.
if [ ! -d docs/work ]; then
  echo "sd-docs-lint: no docs/work in this repository; not run"
elif [ -n "${SD_PR_BODY:-}" ]; then
  "$SD_ACCEPTANCE_PACK/bin/sd-docs-lint" --pr-body "$SD_PR_BODY"
else
  "$SD_ACCEPTANCE_PACK/bin/sd-docs-lint"
fi

# Who calls Jev, and whether each one degrades. Two layers: the
# folder inventory is read from the filesystem, so a twelfth caller
# cannot be added silently; the rules then ban a fallback that reads
# as a judgment -- the shape that put `--fallback unsure` next to
# what `--unsure-below` itself prints. Stdlib and git only, so it
# runs here before the venv, and the guard below demands this line.
python3 tests/test_jev_contract.py

# The gate venv, built once per key and reused (sd:9926). Stdlib only,
# so it runs here before the venv, and the guard below demands this line.
python3 tests/test_gate_venv.py

# The system's protection gap ids against the pack's, which owns them
# (sd:1372): sd_db's GAP_IDS compared with ACKNOWLEDGEABLE_GAPS read
# from the pinned pack copy in
# SD_ACCEPTANCE_PACK. Stdlib only, so it runs here before the venv.
python3 tests/test_gap_vocabulary.py

# No tracked line names the vendor product the mezmo-* helpers served
# (sd:2535; they moved to their own repo, sd:11400): one that does fails
# here naming its path and line, unless its ALLOWED entry gives a
# reason. Stdlib and git only, so it runs here before the venv, and
# the guard below demands this line.
python3 tests/test_product_name.py

# No two tool folders bind one port, and README § Ports lists what the
# code binds (sd:3965): read from the tracked scripts and compose files,
# failing naming both claimants or the table row. Stdlib and git only, so
# it runs here before the venv, and the guard below demands this line.
python3 tests/test_ports.py

# The repo AGENTS.md stays at or under 150 lines, the shared agent
# block at or under 200 (sd:3005), a new shell script at or under 150
# (sd:13526). Stdlib and git only, so it runs here before
# the venv, and the guard below demands this line.
python3 tests/test_instruction_caps.py

# The public repo names none of one operator's disks, hobbies, zone,
# profiles or handles (sd:11268, sd:11272). Stdlib and git only, so it runs here before the venv, and
# the guard below demands this line.
python3 tests/test_operator_specifics.py

# Every folder's convention-1 entrypoint is tracked 100755 (sd:2648),
# read from `git ls-files -s`, so `./<name>.sh` runs. Stdlib and git
# only, so it runs here before the venv, and the guard below demands
# this line.
python3 tests/test_entrypoint_mode.py

# Nothing here opens the sd database or names a second test harness: the
# library and its harness live in the pack. Git and stdlib only, so they run
# here before the venv, and the guard below demands these lines.
python3 tests/test_one_store.py
python3 tests/test_one_double.py

# Each folder a docs/conventions Instances table lists has a README that
# names the convention (sd:8023). Stdlib only, so it runs here.
python3 tests/test_conventions.py

# Every docker `update` lists images by `-aq --filter reference=` and not by
# a column of the image listing (sd:3549). Git and stdlib only, so it runs here
# before the venv, and the guard below demands this line.
python3 tests/test_docker_update.py

# The Milvus launcher publishes its ports on loopback only (sd:3551). Stdlib
# only, so it runs here before the venv, and the guard below demands this line.
python3 tests/test_milvus_bind.py

# Entrypoints that took `help` for an argument now answer it (sd:3554). Stdlib
# only, so it runs here before the venv, and the guard below demands this line.
python3 tests/test_help_forms.py

# Small convention gaps: the graphiti password placeholder and LLAMA_DIR
# (sd:3555). Stdlib and git only, so it runs here before the venv, and the
# guard below demands it.
python3 tests/test_conventions_small.py

# An exported value beats the config .env in the docker wrappers that lost their
# own snapshots to st_source_env (sd:3553). Stdlib only, so it runs here before
# the venv, and the guard below demands this line.
python3 tests/test_env_precedence.py

# A credential-gated status exits 3 with no <config>/<tool>/ folder, whatever
# a shared env.sh exports (sd:11883). Stdlib only, so it runs here before the
# venv, and the guard below demands this line.
python3 tests/test_status_gate.py

# tests/check.sh itself against stub suites (sd:2719, sd:2720): how many
# jobs it runs at once and where it fetches the pinned pack from. Stdlib
# and git only, so it runs here before the venv, and the guard below
# demands this line.
python3 tests/test_check_script.py

# Lint: shellcheck warnings on tracked *.sh, ruff E9,F on tracked *.py
# (sd:6742). Both are Homebrew tools that tests/check.sh puts on PATH;
# the rest is stdlib and git, so it runs here before the venv.
python3 tests/test_lint.py

# The run_suite lines at the bottom are a hand-maintained list, and
# a folder that grows a suite without a line here is never run --
# it stays green, which is the failure mode this repository already
# knows (sd:404). So enumerate the filesystem instead of trusting
# the list: every folder holding tests/test_*.py must be named by a
# run_suite line, and this fails naming each one that is not. It
# keys on the tests directory and not on a subcommand, because no
# verb is common to all of them: local-repo-sync answers `test` because
# `check` was already taken.
# Like the lint, it belongs in the preflight and not behind
# run_suite, which asserts a unittest summary this prints none of.
#
# A macOS-only suite cannot run here, so tests/macos-only-suites.txt
# names it instead, in the same `<folder>/` form, and
# tests/run-macos-only.sh runs it on a Mac. That list is the one
# other place a folder counts as wired. A tests/macos/ folder of
# test_*.py is never discovered by its folder's suite, so it must be
# named there too.
script=tests/ci-native.sh
macos_only=tests/macos-only-suites.txt
# A folder or file name is a literal inside the patterns below, so
# escape what an extended regular expression would read: `c+d/`
# would otherwise miss its own line, and `a.b/` match `axb/`.
ere_literal() { printf '%s' "$1" | sed 's/[][\\.*^$+?(){}|]/\\&/g'; }
seen=" "
unwired=""
for test_file in */tests/test_*.py; do
  [ -e "$test_file" ] || continue
  folder="${test_file%%/*}"
  case "$seen" in *" $folder "*) continue ;; esac
  seen="$seen$folder "
  if ! grep -Eq "^[[:space:]]*run_suite .*[[:space:]]$(ere_literal "$folder")/" "$script" &&
     ! grep -Eq "^[^#[:space:]]+ .*[[:space:]]$(ere_literal "$folder")/" "$macos_only"; then
    unwired="$unwired $folder"
  fi
done
for test_file in */tests/macos/test_*.py; do
  [ -e "$test_file" ] || continue
  folder="${test_file%%/*}"
  case "$seen" in *" $folder/macos "*) continue ;; esac
  seen="$seen$folder/macos "
  if ! grep -Eq "^[^#[:space:]]+ .*[[:space:]]$(ere_literal "$folder")/" "$macos_only"; then
    unwired="$unwired $folder/tests/macos"
  fi
done
# A stale line would count a folder as wired that runs nothing, so
# every path a macOS-only command names must exist.
while read -r suite command; do
  case "$suite" in ''|'#'*) continue ;; esac
  for word in $command; do
    case "$word" in
      */*) [ -e "$word" ] || { echo "$macos_only: $suite names $word, which does not exist" >&2; exit 1; } ;;
    esac
  done
done < "$macos_only"
# A suite at the repository root has no folder and no run_suite
# line: it runs here in the preflight as a bare `python3 <file>`
# line, so demand that line for each one, or the file above could
# be deleted from this step and its own wiring test would go with
# it.
for test_file in tests/test_*.py; do
  [ -e "$test_file" ] || continue
  if ! grep -Eq "^[[:space:]]*(python3|run_suite [^[:space:]]+ \"\\\$PYTHON\") $(ere_literal "$test_file")([[:space:]]|$)" "$script"; then
    unwired="$unwired $test_file"
  fi
done
if [ -n "$unwired" ]; then
  for entry in $unwired; do
    case "$entry" in
      tests/*) echo "$entry: a root suite but no python3 line in $script runs it" >&2 ;;
      */tests/macos) echo "$entry: holds test_*.py but no line in $macos_only names its folder" >&2 ;;
      *) echo "$entry: holds tests/test_*.py but no run_suite line in $script or line in $macos_only names it" >&2 ;;
    esac
  done
  exit 1
fi
fi

# The pack owns sd_db (sd:2997): install the pinned pack's lib/, the one copy
# its sd-ship imports too, and name the commit tested against. check.sh
# names CI_VENV by key, so a gate before this one may have built it.
echo "sd_db: pack lib/ at $(git -C "$SD_ACCEPTANCE_PACK" rev-parse HEAD)"
sh tests/gate-venv.sh "${CI_VENV:-$CI_WORK_ROOT/venv}" "$SD_ACCEPTANCE_PACK"
export PYTHON="${CI_VENV:-$CI_WORK_ROOT/venv}/bin/python"
# Ship acceptance needs an installed copy, not source on PYTHONPATH.
"$PYTHON" -I -c 'import pathlib, sd_db, sys; assert pathlib.Path(sd_db.__file__).is_relative_to(pathlib.Path(sys.prefix))'
# And it is that lib/, file for file: a pin older than the pack's step 1 has none.
"$PYTHON" -I - "$SD_ACCEPTANCE_PACK/lib/sd_db" <<'PY_SAME_LIBRARY'
import filecmp, pathlib, sd_db, sys
installed, pack = pathlib.Path(sd_db.__file__).parent, pathlib.Path(sys.argv[1])
names = sorted(str(p.relative_to(pack)) for p in pack.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
match, mismatch, errors = filecmp.cmpfiles(pack, installed, names, shallow=False)
if mismatch or errors or not match:
    raise SystemExit(f"installed sd_db differs from {pack}: {mismatch + errors or 'no files'}")
PY_SAME_LIBRARY
exit 0
fi

# SUITE_SHARD=i/n runs only every n-th suite of the leg, starting at the
# i-th, so tests/check.sh can split a leg across processes.
# Unset, every suite runs.
shard_index="${SUITE_SHARD:-}"; shard_index="${shard_index%/*}"
shard_count="${SUITE_SHARD:-}"; shard_count="${shard_count#*/}"
case "${SUITE_SHARD:-}" in
  '') shard_index=1; shard_count=1 ;;
  [1-9]/[1-9]) [ "$shard_index" -le "$shard_count" ] || { echo "SUITE_SHARD=$SUITE_SHARD: i must not exceed n" >&2; exit 1; } ;;
  *) echo "SUITE_SHARD=$SUITE_SHARD: want i/n, single digits" >&2; exit 1 ;;
esac
suite_ordinal=0
mine() {
  suite_ordinal=$((suite_ordinal + 1))
  [ $(( (suite_ordinal - 1) % shard_count + 1 )) -eq "$shard_index" ]
}

# SUITE_ONLY=<name> runs only the suite of that name: tests/check.sh's
# `suite`, which `make test SUITE=<name>` runs (sd:3534). Unset, every one.
# A suite split into parts <name>-1, <name>-2 runs whole under its own name,
# so `make test SUITE=repo-sync` still runs all of repo-sync (sd:3962).
wanted() {
  [ -n "${SUITE_ONLY:-}" ] || return 0
  case "$1" in "$SUITE_ONLY"|"$SUITE_ONLY"-[1-9]) return 0 ;; esac
  return 1
}

# SUITE_FOLDERS, from tests/check.sh, names the folders whose suites the
# change needs (sd:11314); suite_in_scope reads it.
# shellcheck source=tests/gate-scope.sh
. tests/gate-scope.sh

run_suite() {
  mine || return 0
  wanted "$1" || return 0
  suite="$1"
  shift
  suite_in_scope "$@" || return 0
  started=$SECONDS
  status=0
  "$@" 2>&1 | tee "$CI_WORK_ROOT/$suite.log" || status=$?
  if [ "$status" -ne 0 ]; then
    :
  elif grep -Eq 'skipped=[1-9][0-9]*' "$CI_WORK_ROOT/$suite.log"; then
    echo "$suite: skipped tests are not permitted in native CI" >&2
    status=1
  elif ! grep -Eq '^Ran [1-9][0-9]* tests? in ' "$CI_WORK_ROOT/$suite.log"; then
    echo "$suite: no unittest execution summary" >&2
    status=1
  fi
  [ "$status" -ne 0 ] || return 0
  # sd:13509: the pack's sd-check and `sd reports health` name a failed
  # suite by this line; check.sh prints the job's log whole.
  echo "shard $suite: $((SECONDS - started))s exit=$status"
  return "$status"
}

# The run_suite lines stay literal, one per folder, inside a case on
# the leg: the unwired-suite guard above greps for them, and a suite
# named in a variable or a loop would be one it cannot see. A leg
# that names nothing is a typo in the matrix, and fails as one.
case "$SUITE_LEG" in
  shared)
    # One leg, not four: the manifest is the same in every leg. The cron
    # job that runs `plugin lock --check` gates the `print` plugin, not
    # this repository's own manifest, so nothing else reads this lock.
    [ -n "${SUITE_ONLY:-}" ] || python3 "$SD_ACCEPTANCE_PACK/bin/sd" plugin lock --check .
    # A root suite that needs the venv's sd_db runs here, not in the
    # preflight; the guard above accepts a run_suite line naming it.
    run_suite findings-contract "$PYTHON" tests/test_findings_contract.py -v
    ;;
  repo-sync)
    # The longest suite, alone in its leg: in a tools shard it set the
    # gate's floor (sd:3750). Whole, it took 450 s and set the floor still,
    # so it runs as two halves of its test modules, one per shard (sd:3962).
    # The second pattern is the complement of the first, so a new module
    # runs in one of them.
    run_suite repo-sync-1 sh local-repo-sync/repo-sync.sh test -v -p 'test_[fh]*.py'
    run_suite repo-sync-2 sh local-repo-sync/repo-sync.sh test -v -p 'test_[!fh]*.py'
    ;;
  machine-setup)
    # machine-setup alone took 887 s against sd-check's 900 s (sd:6504),
    # so it runs in parts, each the test modules of some stages
    # (sd:13794): `make test SUITE=machine-setup-1` runs what a change to
    # the brew stage needs. A new module joins its stage's line, and
    # tests/test_check_script.py fails one that matches no part or two.
    # A leg of its own, one shard a suite: promote with the doctor gate, in
    # one tools shard, set the gate's time at 41 minutes (sd:16319). They
    # share no state: a cron install locks under its fixture's HOME.
    # 1: the brew, release and App Store upgrades.
    run_suite machine-setup-1 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_brew_*' \
      -k 'tests.test_claude_quarantine.*' -k 'tests.test_doctor_brew.*' -k 'tests.test_release_kind.*' \
      -k 'tests.test_self_update.*' -k 'tests.test_unattended_sudo.*' -k 'tests.test_unity_modules.*' \
      -k 'tests.test_tool_updates.*' -k 'tests.test_upgrade_steps.*'
    # 2: the doctor gate and the promote drill. 6 to 8 hold the rest of promote.
    run_suite machine-setup-2 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_doctor_gate.*' \
      -k 'tests.test_promote_drill.*'
    # 3: the cron, agents, services, sd and satellite stages.
    run_suite machine-setup-3 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_agent_telemetry.*' \
      -k 'tests.test_agents_force.*' -k 'tests.test_appstore_cron.*' -k 'tests.test_backbone.*' \
      -k 'tests.test_fleet_component.*' -k 'tests.test_herdr_agent.*' -k 'tests.test_hub_and_satellite.*' \
      -k 'tests.test_launchagent_launchers.*' -k 'tests.test_port_listeners.*' -k 'tests.test_services_stage.*' \
      -k 'tests.test_wake_schedule.*'
    # 4: the dotfiles, envs, repos, tooling, system, tmpdisk and bulkmove stages.
    run_suite machine-setup-4 sh local-machine-setup/machine-setup.sh test -v \
      -k 'tests.test_aws_config_dotfile.*' -k 'tests.test_bulkmove.*' -k 'tests.test_claude_settings.*' \
      -k 'tests.test_config_clone.*' -k 'tests.test_leak_guard_hooks.*' -k 'tests.test_local_block.*' \
      -k 'tests.test_nsmb_conf.*' -k 'tests.test_ponytail_dotfile.*' -k 'tests.test_repos_stage.*' \
      -k 'tests.test_sdm_login.*' -k 'tests.test_shell_env_*' -k 'tests.test_spotlight_exclusions.*' \
      -k 'tests.test_sys_plugin.*' -k 'tests.test_tmpdisk.*' -k 'tests.test_tooling_*' \
      -k 'tests.test_vale_dotfile.*' -k 'tests.test_work_identity.*'
    # 5: the capture and status verbs, every stage's run rules, and the guards.
    run_suite machine-setup-5 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_aaif_guard.*' \
      -k 'tests.test_capture_*' -k 'tests.test_checkout_guard.*' -k 'tests.test_config_dir.*' \
      -k 'tests.test_git_isolation.*' -k 'tests.test_profile_*' -k 'tests.test_readonly_guard.*' \
      -k 'tests.test_remediation_failure.*' \
      -k 'tests.test_run_hygiene.*' -k 'tests.test_small_defects.*' -k 'tests.test_status_drift.*'
    # 6: promote --undo.
    run_suite machine-setup-6 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_promote_undo.*'
    # 7 and 8: promote, in two halves by test name; 8 is the complement of 7,
    # so a new test runs in one of them.
    run_suite machine-setup-7 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_promote.*.test_a_*'
    run_suite machine-setup-8 sh local-machine-setup/machine-setup.sh test -v -k 'tests.test_promote.*.test_[!a]*' \
      -k 'tests.test_promote.*.test_a[!_]*'
    ;;
  tools)
    run_suite bin-links sh local-bin-links/bin-links.sh test -v
    run_suite agent-prompt sh local-agent-prompt/agent-prompt.sh test -v
    run_suite health-check sh local-health-check/health-check.sh test -v
    run_suite cron-jobs sh local-cron-jobs/cron-jobs.sh test -v
    run_suite agent-meter "$PYTHON" -m unittest discover -s local-agent-meter/tests -t local-agent-meter -v
    run_suite dependabot sh local-dependabot/dependabot.sh test -v
    run_suite herdr sh local-herdr/herdr.sh test -v
    run_suite adversarial-gate sh local-adversarial-gate/adversarial-gate.sh test -v
    run_suite aws-setup sh local-aws-setup/aws-setup.sh test -v
    run_suite shared-upload sh local-shared-upload/shared-upload.sh test -v
    run_suite ai-apps sh local-ai-apps/ai-apps.sh test -v
    run_suite jev sh local-jev/jev.sh test -v
    run_suite kev sh local-kev/kev.sh test -v
    run_suite trellis sh local-trellis/trellis.sh test -v
    run_suite leak-guard sh local-leak-guard/leak-guard.sh test -v
    run_suite claude sh local-claude/claude.sh test -v
    run_suite drive-intake sh local-drive-intake/drive-intake.sh test -v
    run_suite mail-intake sh local-mail-intake/mail-intake.sh test -v
    run_suite maintenance sh local-maintenance/maintenance.sh test -v
    run_suite opentelemetry-collector sh local-opentelemetry-collector/opentelemetry-collector.sh test -v
    run_suite telemetry sh local-telemetry/telemetry.sh test -v
    # local-mirror-sync has no test verb of its own: mirror-sync.sh
    # takes sync|plan|list and adding a fourth would change what a
    # pair list means. The suite is named directly, like notify
    # above, and the unwired-suite guard only asks that a run_suite
    # line name the folder -- which this does.
    run_suite mirror-sync "$PYTHON" -m unittest discover -s local-mirror-sync/tests -v
    # brew-doctor.sh takes only `run`, which the nightly job calls; the
    # suite is named directly. It stubs brew, so Linux runs it.
    run_suite brew-doctor "$PYTHON" local-brew-doctor/tests/test_brew_doctor.py -v
    # scan-for-secrets.sh reads its first word as a scan mode, so a
    # `test` verb would be one more mode; the suite is named directly.
    run_suite scan-for-secrets "$PYTHON" local-scan-for-secrets/tests/test_scan_for_secrets.py -v
    # notify.sh takes a message, not a subcommand: adding a
    # `test` verb would change what `notify.sh test` does today,
    # which is send a notification whose body reads "test". So this
    # one line names the suite directly instead of an entrypoint.
    # The guard above only asks that a run_suite line name the
    # folder, which this does.
    run_suite notify "$PYTHON" local-notify/tests/test_notify.py -v
    run_suite notify-email "$PYTHON" local-notify/tests/test_email_retry.py -v
    # statusline.sh takes render|install and is what Claude Code
    # calls on every refresh; the suite is named directly rather than
    # adding a verb to it. It stubs bun and sysctl, so Linux runs it.
    run_suite statusline "$PYTHON" local-statusline/tests/test_statusline.py -v
    # cswap.sh has no test verb; the suite is named directly, like
    # statusline above. It fakes cswap, sd, sd-db and launchctl, so
    # Linux runs it.
    run_suite cswap "$PYTHON" local-cswap/tests/test_cswap.py -v
    # clickhouse.sh and falkordb.sh take no test verb; the suites are
    # named directly. They stub docker, so Linux runs them.
    run_suite clickhouse "$PYTHON" local-clickhouse/tests/test_ports.py -v
    run_suite falkordb "$PYTHON" local-falkordb/tests/test_ports.py -v
    # codebase-memory-mcp.sh takes only `run`, which launchd calls; the
    # suite is named directly. It stubs the binary, so Linux runs it.
    run_suite codebase-memory-mcp "$PYTHON" local-codebase-memory-mcp/tests/test_codebase_memory_mcp.py -v
    # ha-mcp.sh serves on a bare call, so a `test` verb would be one
    # more word an MCP client could hit; the suite is named directly. It
    # stubs npx, node and curl and runs the relay under its own python,
    # so Linux runs it.
    run_suite ha-mcp "$PYTHON" local-ha-mcp/tests/test_ha_mcp.py -v
    run_suite obsidian-review "$PYTHON" local-obsidian-review/tests/test_retired.py -v
    run_suite weekly-digest sh local-weekly-digest/weekly-digest.sh test -v
    run_suite workspace-mcp sh local-workspace-mcp/workspace-mcp.sh test -v
    run_suite network-testing sh network-testing/network-testing.sh test -v
    run_suite lib "$PYTHON" lib/tests/test_config.py -v
    run_suite lib-bounded "$PYTHON" lib/tests/test_bounded.py -v
    run_suite lib-reclaim "$PYTHON" lib/tests/test_reclaim.py -v
    run_suite lib-runtime-move "$PYTHON" lib/tests/test_runtime_move.py -v
    run_suite lib-brew-python "$PYTHON" lib/tests/test_brew_python.py -v
    run_suite lib-program-paths "$PYTHON" lib/tests/test_program_paths.py -v
    run_suite mock-mcp sh local-mock-mcp/mock-mcp.sh test -v
    run_suite fluentbit sh local-fluentbit/fluentbit.sh test -v
    run_suite opentelemetry-demo sh local-opentelemetry-demo/opentelemetry-demo.sh test -v
    run_suite worldmonitor sh local-worldmonitor/worldmonitor.sh test -v
    run_suite ai-songs-backup sh local-ai-songs-backup/ai-songs-backup.sh test -v
    run_suite sensitive-backup sh local-sensitive-backup/sensitive-backup.sh test -v
    run_suite config-check sh local-config-check/config-check.sh test -v
    run_suite secrets sh local-secrets/secrets.sh test -v
    run_suite volume-probe sh local-volume-probe/volume-probe.sh test -v
    run_suite fseventsd sh local-fseventsd/fseventsd.sh test -v
    run_suite nightly-review sh local-nightly-review/nightly-review.sh test -v
    run_suite night-triage sh local-night-triage/night-triage.sh test -v
    run_suite home-prep sh local-home-prep/home-prep.sh test -v
    ;;
  *)
    echo "ci-native.sh: no suites are wired for leg '$SUITE_LEG'" >&2
    exit 1
    ;;
esac
