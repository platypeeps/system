# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the cron stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

local_blocks() {
  if ! rows=$("$SD_PACK_ROOT/bin/sd" db repo list 2>/dev/null </dev/null); then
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
# Does this copy carry the mark and still hold exactly the schedule it
# names? The stage's own restored copy, which runner_norun's steps keep.
cron_copy_restored() { # job file
  ccs_mark=$(grep -F -- "$RESTORED_MARK" "$1" 2>/dev/null | head -n 1) || ccs_mark=""
  ccs_sched=${ccs_mark#"$RESTORED_MARK"}
  [ -n "$ccs_mark" ] && [ "$ccs_sched" != "$ccs_mark" ] &&
    [ -z "$(grep '^JOB_SCHEDULE=' "$1" | grep -vxF -- "$ccs_sched")" ]
}
# A restored copy as it was before the restore.
cron_copy_unrestored() { # job file
  grep -vF -- "$RESTORED_MARK" "$1" | sed 's/^JOB_SCHEDULE=.*/JOB_SCHEDULE="manual"/'
}
# The paths git holds a job's example under: its own, and each old name
# the job had (SD_HUB_ROLE_OLD). Asked under the new name alone, the
# versions before a rename are unknown, so an untouched old copy, renamed
# by hand as the rename steps say, read as a local edit and kept its old
# schedule and command (sd:13815 lane review). One path per line.
cron_example_paths() { # job
  echo "local-cron-jobs/examples/$1.job"
  cron_old_names "$1" | sed 's|.*|local-cron-jobs/examples/&.job|'
}
# The old names a job had (SD_HUB_ROLE_OLD, old:new), one per line.
cron_old_names() { # job
  for con in $SD_HUB_ROLE_OLD; do
    [ "${con#*:}" != "$1" ] || echo "${con%%:*}"
  done
}
# The example a job's copy comes from: its own, else, for an old name
# (SD_HUB_ROLE_OLD) a profile still asks for, its new name's. No example
# holds the old name, so its copy was neither seeded nor refreshed
# (sd:14606, sd:14592). Prints nothing when neither exists.
cron_example_of() { # job
  if [ -f "$ROOT/local-cron-jobs/examples/$1.job" ]; then echo "$1"; return 0; fi
  for ceo in $SD_HUB_ROLE_OLD; do
    [ "${ceo%%:*}" = "$1" ] && [ -f "$ROOT/local-cron-jobs/examples/${ceo#*:}.job" ] || continue
    echo "${ceo#*:}"
    return 0
  done
}
# The new name of an old one (SD_HUB_ROLE_OLD), when it runs here:
# launchd holds its label, and a job file defines it ($defined_jobs is
# the stage's list). Exits 1 with no output when it does not. launchd
# decides, not the plist file: a plist whose bootstrap failed runs
# nothing, so the old name stopped for it left no sync; a label whose
# plist an uninstall removed still runs, so an old name seeded beside
# it ran a second sync (sd:14587 lane). A plist that is here must be
# ours: another installer's label is not this job.
cron_new_installed() { # old name
  for cni in $SD_HUB_ROLE_OLD; do
    [ "${cni%%:*}" = "$1" ] || continue
    cni_plist="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.${cni#*:}.plist"
    launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron.${cni#*:}" >/dev/null 2>&1 &&
      { [ ! -f "$cni_plist" ] || cron_plist_ours "$cni_plist" "${cni#*:}" 2>/dev/null; } &&
      printf '%s\n' "$defined_jobs" | grep -qxF -- "${cni#*:}" || continue
    echo "${cni#*:}"
    return 0
  done
  return 1
}
# Is this name the old one of a job in the wanted list?
cron_old_of_wanted() { # name, wanted jobs
  for cow in $SD_HUB_ROLE_OLD; do
    [ "${cow%%:*}" != "$1" ] || ! printf '%s\n' "$2" | grep -qxF -- "${cow#*:}" || return 0
  done
  return 1
}
# A wanted job's old name stops before the stage installs the job. Left
# to the sweep, a plist under the old name stayed as a DIFFERS line
# while its job file was there: a promoted standby's next update
# installed the new name beside it, and both ran the sync at :20
# (sd:13815 review). Exits 1 when one did not stop, as cron-jobs.sh
# refuses while a run holds the job's lock: the caller then leaves the
# new name as it is, so one of the two runs, and the next update retries.
cron_old_stop() { # job
  for cos in $(cron_old_names "$1"); do
    cos_plist="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.$cos.plist"
    { [ -f "$cos_plist" ] && cron_plist_ours "$cos_plist" "$cos" 2>/dev/null; } || continue
    # A list stage_cron could not read (sweep=0) seeds no job file, so the
    # new name may not install: the old one stays the only sync (sd:14604).
    if [ "${sweep:-1}" != 1 ]; then
      echo "  EXTRA   $cos — the old name of $1; left installed, as a job list could not be read; $1 is not installed this run"
      return 1
    fi
    echo "  EXTRA   $cos — the old name of $1; uninstalled first, so the two never run together"
    try_run "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall "$cos" && continue
    echo "  FAILED  $cos — cron-jobs.sh uninstall $cos did not finish; $1 is not installed this run, and the next update retries both"
    return 1
  done
}
cron_copy_from_example() { # job file, job
  if cron_copy_restored "$1"; then
    cce_blob=$(cron_copy_unrestored "$1" |
      git -C "$ROOT" hash-object --no-filters --stdin 2>/dev/null) || return 2
  else
    cce_blob=$(git -C "$ROOT" hash-object --no-filters -- "$1" </dev/null 2>/dev/null) || return 2
  fi
  cce_paths=$(cron_example_paths "$2")
  # Split on purpose: one path a word, and a job name holds no space.
  cce_hist=$(git -C "$ROOT" log --no-abbrev --raw --format= \
    -- $cce_paths </dev/null 2>/dev/null) || return 2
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
  cco_paths=$(cron_example_paths "$2")
  cco_log=$(git -C "$ROOT" log -p --no-color --no-ext-diff --format= \
    -- $cco_paths </dev/null 2>/dev/null) || return 2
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
    run_ok backup_file "$1" && cron_copy_put "$2" "$1"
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

# Write a job's example into its config copy. A step no runner runs here
# takes its base calendar in the same write: written manual, installed,
# then restored and installed again, a second bootstrap that failed left
# launchd the manual plist, and the step ran nowhere (sd:14220).
cron_copy_put() { # job, copy
  if grep -qx 'JOB_SCHEDULE="manual"' "$ROOT/local-cron-jobs/examples/$1.job" &&
      [ -n "$(rsb_base "$1")" ] && ccp_why=$(runner_step_why "$1" "$jobs"); then
    runner_step_base "$1" "$ccp_why" "$2"
  else
    run_ok install -m 644 "$ROOT/local-cron-jobs/examples/$1.job" "$2"
  fi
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

# cron-jobs.sh install or uninstall for one job. A failure is reported and the
# stage goes on: cron-jobs.sh refuses both while a run holds the job's lock
# (sd:3317), and lane-run fires every five minutes, so ending the nightly run
# under set -e would skip every later stage. A refused job keeps its plist as
# it was, so the next update finds the same drift and retries.
cron_jobs() { # install|uninstall, job
  try_run "$ROOT/local-cron-jobs/cron-jobs.sh" "$1" "$2" ||
    echo "  FAILED  $2 — cron-jobs.sh $1 $2 did not finish; the next update retries it"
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
  # An old name asked for beside its new one, by a profile line or a host
  # copy from before the rename, is not wanted: installed again on each
  # run, it ran beside the new one (sd:13815 review).
  jobs=$(printf '%s\n' "$jobs" | while IFS= read -r oj; do
    cron_old_of_wanted "$oj" "$jobs" || printf '%s\n' "$oj"
  done)
  # An old name asked for alone, where its new name is installed, counts
  # for the new name: the schedule that runs stays, and nothing is seeded
  # or installed beside it. Seeded beside it, the old name ran a second
  # sync; with the new name stopped first, an unread fence or a failed
  # seed left the machine no sync at all (sd:14606 review). The stage
  # uninstalls nothing for this; DIFFERS waits for the line to change.
  for oj in $jobs; do
    oj_new=$(cron_new_installed "$oj") || continue
    echo "  DIFFERS $oj — $PROFILE.cron or a host copy asks for it, but its new name $oj_new is installed here and runs in its place; change the line to $oj_new (sd:13815)"
    jobs=$(printf '%s\n' "$jobs" | awk -v o="$oj" -v n="$oj_new" '{ print ($0 == o) ? n : $0 }')
  done
  # Runners first: a step's copy goes manual only once its runner loaded
  # (sd:13920), so the loop has to know before it reaches the step.
  jobs=$( { runner_cron_jobs "$jobs"; printf '%s\n' "$jobs"; } | awk 'NF && !seen[$0]++')
  # Before any job: the steps no runner runs, which runners wait, and
  # whose steps keep their copies.
  runner_norun "$jobs"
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
  cw_tmp="" unloaded_steps=""
  if [ "$APPLY" -eq 1 ] && [ "$sweep" = 1 ]; then
    if mkdir -p "$(dirname "$cw_file")" && : > "$cw_file.tmp"; then
      cw_tmp="$cw_file.tmp"
    else
      echo "  FAILED  $cw_file — could not be written; a runner job keeps the last record"
    fi
  fi
  printf '%s' "${jobs:+$jobs
}" | while read -r j; do
    # Its old name stops first, on any machine (cron_old_stop). While
    # that one still runs, this job is recorded below and not installed.
    old_stopped=1
    cron_old_stop "$j" || old_stopped=0
    # The agents stage's guard: skipped, and left to the satellite stage's
    # EXTRA when one is here, so the sweep below keeps it too.
    if sd_hub_only "$LABEL_PREFIX.cron.$j" && is_satellite && ! hub_holder; then
      echo "  SKIP    $j — hub only, and this machine is a satellite ($PROFILE.satellite or $SD_HUB_CONFIG)"
      continue
    fi
    if [ "$j" = build-dispatch ] && ! dispatch_pack_ok; then continue; fi
    [ -z "$cw_tmp" ] || printf '%s\n' "$j" >> "$cw_tmp"
    [ "$old_stopped" = 1 ] || continue
    # A waiting runner (runner_hold) is not installed; one installed before
    # is removed, or it would hold its steps' chain while they keep their
    # own calendars. One whose steps could not be read is left as it is.
    if printf '%s\n' $held_runners | grep -qxF -- "$j"; then
      jp="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.$j.plist"
      if [ -f "$jp" ] && cron_plist_ours "$jp" "$j" 2>/dev/null; then
        echo "  EXTRA   $j — installed, but it waits for a step's own calendar (DIFFERS above)"
        cron_jobs uninstall "$j"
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
    # An old name here has no new name launchd runs (cron_new_installed
    # above), so its copy is the only one of the two that runs.
    cj_ex=$(cron_example_of "$j")
    if [ -n "$seed_dir" ] && [ -n "$cj_ex" ] &&
        ! printf '%s\n' "$defined_jobs" | grep -qxF "$j"; then
      echo "  MISSING $seed_dir/$j.job — no cron-jobs folder holds it; from local-cron-jobs/examples/$cj_ex.job"
      # Recorded nowhere and skipped on a failure: the file has to be in
      # place before cron-jobs.sh can render a plist from it.
      run_ok mkdir -p "$seed_dir" &&
        cron_copy_put "$cj_ex" "$seed_dir/$j.job" ||
        continue
    elif [ -n "$seed_dir" ] && [ -n "$cj_ex" ]; then
      if ! cf=$(cron_job_file "$j"); then
        echo "  DIFFERS $j — cron-jobs.sh cannot say which file defines it; not compared with local-cron-jobs/examples/$cj_ex.job"
      else
        case "$cf" in
          "$seed_dir"/*)
            if printf '%s\n' $held_steps $unloaded_steps | grep -qxF -- "$j"; then
              cron_copy_refresh "$cf" "$cj_ex" keep
            # A restored calendar stays while no runner runs the step:
            # refreshed, it went manual and was restored again, on every
            # run (sd:14017 review). Only while the rest is the example's:
            # a fix to the example is taken, and runner_unscheduled puts
            # the calendar back below (sd:14220).
            elif printf '%s\n' $norun_steps | grep -qxF -- "$j" && cron_copy_restored "$cf" &&
                cron_copy_unrestored "$cf" | cmp -s - "$ROOT/local-cron-jobs/examples/$cj_ex.job"; then
              :
            else
              cron_copy_refresh "$cf" "$cj_ex"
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
      cron_jobs install "$j"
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
      cron_jobs install "$j"
    # A plist can be present and current yet not registered with launchd — a
    # failed bootstrap, a bootout, files restored onto a machine that never
    # loaded them. No content check can see that; ask launchd. install
    # bootstraps, so re-running it is the repair as well as the install.
    elif ! launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron.$j" >/dev/null 2>&1; then
      echo "  UNLOADED $j — plist current but launchd is not running it"
      cron_jobs install "$j"
    # Its FAILED line is above. A deferred install can load and record the
    # plist, then fail at `launchctl enable`: verify and launchd then read
    # fine, and only an install clears the record (sd:9826 review).
    elif [ -f "$jf" ]; then
      cron_jobs install "$j"
    else
      echo "  ok      $j"
    fi
    # A runner launchd does not hold after all that (a failed bootstrap)
    # runs no step tonight: its steps keep their own calendars, and the
    # next update migrates them once it loads (sd:13920).
    case "$j" in runner-*) ;; *) continue ;; esac
    [ "$APPLY" -eq 1 ] && [ -f "$ROOT/local-cron-jobs/examples/$j.job" ] || continue
    if ! launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron.$j" >/dev/null 2>&1; then
      echo "  FAILED  $j — launchd has not loaded it; its steps keep their own calendars until it does"
      unloaded_steps="$unloaded_steps $(runner_steps "$ROOT/local-cron-jobs/examples/$j.job" | tr '\n' ' ')"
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
        0) # The old name of a wanted job: cron_old_stop said so above.
           ! cron_old_of_wanted "$xj" "$jobs" || continue
           if printf '%s\n' "$defined_jobs" | grep -qxF "$xj" &&
              ! { sd_hub_only "$LABEL_PREFIX.cron.$xj" && is_satellite && ! hub_holder; }; then
             # A runner its `!` line drops is never uninstalled here: a step
             # whose calendar did not come back would run nowhere (sd:13877).
             if [ -f "$ROOT/local-cron-jobs/examples/$xj.job" ] &&
                 case "$xj" in runner-*) true ;; *) false ;; esac &&
                 [ -z "$(printf '%s\n' "$xj" | drop_negated "$(profile_drops "$PROFILE" cron)" exact)" ]; then
               echo "  DIFFERS $xj — dropped by its ! line in $PROFILE.cron; left installed: it runs nothing while a step has its own calendar. Uninstall it with local-cron-jobs/cron-jobs.sh uninstall $xj only after an applied update with no line above that says FAILED, UNKNOWN or 'runs nowhere' for its steps; to keep it, remove the ! line"
               continue
             fi
             echo "  DIFFERS $xj — has a job file, but neither this profile nor this host's folder names it; left installed: add it to $PROFILE.cron, or run local-cron-jobs/cron-jobs.sh uninstall $xj"
           else
             echo "  EXTRA   $xj — installed but no longer in this profile"
             cron_jobs uninstall "$xj"
           fi ;;
        1) echo "  FOREIGN $xj — not installed by local-cron-jobs; left in place" ;;
        *) echo "  UNKNOWN $xj — cannot tell who installed it; left in place" ;;
      esac
    fi
  done
}
