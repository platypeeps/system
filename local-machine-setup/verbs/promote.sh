# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the promote verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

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
job_destination() { # job, variable, [the value the job starts with]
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
    [ -z "$3" ] || '"$2"'=$3
    . "$1" >/dev/null 2>&1 </dev/null
    case "${'"$2"'}" in *"
"*) exit 3 ;; esac; printf "reached:%s" "${'"$2"'}"' sh "$jd_file" "$jd_lib" "${3:-}") || jd_rc=$?
  case $jd_rc:$jd_value in
    0:reached:*) printf '%s\n' "${jd_value#reached:}" ;;
    3:*) echo "$jd_file: $2 holds a newline; name a folder without one" >&2; return 1 ;;
    *) echo "$jd_file: does not source to its end; $2 is not known" >&2; return 1 ;;
  esac
}
hourly_destination() { job_destination sd-db-backup-hourly SD_DB_BACKUP_HOURLY_DESTINATION "$@"; }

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

no_standby() {
  [ ! -f "$PROMOTE_MARKER" ] && [ ! -f "$UNDO_MARKER" ] && [ ! -e "$DRILL_HOME" ] || return 1
  ! hub_holder || return 1
  ns_dirs=$(cron_job_folders) || return 1
  ns_jobs=$(printf '%s\n' "$ns_dirs" | sed '$d' | job_names_in) || return 1
  for ns_job in $STANDBY_JOBS; do
    ! printf '%s\n' "$ns_jobs" | grep -qxF "$ns_job" || return 1
  done
  ns_dest=$(hourly_destination) || return 1
  [ -n "$ns_dest" ] || return 0
  # Every machine holds the shared job file, and its built-in default root
  # is no choice of this one (sd:16208). A standby names its root: in the
  # environment, the cron-jobs .env, or the file as a fixed value. A file
  # that takes the value this probe sets only has a default.
  # shellcheck disable=SC2016 # the child expands its own arguments
  ns_own=$(sh -ec '. "$1"; st_source_env cron-jobs >/dev/null 2>&1 </dev/null
    printf "%s" "${SD_DB_BACKUP_HOURLY_DESTINATION:-}"' sh "$ROOT/lib/config.sh") && [ -z "$ns_own" ] || return 1
  ns_dest=$(hourly_destination /no-standby-probe) || return 1
  case "$ns_dest" in /no-standby-probe*) ;; *) return 1 ;; esac
}

# The hub-ready block (design, "Satellite readiness"): read-only, one line per
# check, `ok`, `--` when it cannot be read now, or NOT-READY. Not a drift word:
# a satellite that is no standby is not drifted, so the nightly drift count
# leaves it out, and promote's preflight refuses on any NOT-READY line.
# `status` passes `stamp`: see backup_age_line.
hub_ready() { # [stamp]
  hr_age_from=${1:-}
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
  if hr_repos=$(bound_step 60 "$SD_PACK_ROOT/bin/sd" db repo list --managed 2>/dev/null); then
    hr_host=$(hostname -s | tr '[:upper:]' '[:lower:]')
    # sd db repo list: path, remote, managed, ci, [further fields,] lane host, merge; two spaces apart.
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
  hr_shared="$(st_config_dir cron-jobs)/jobs"
  if hr_ss=$(cron_job_file shadow-sync-hourly); then
    if [ "$hr_ss" = "$hr_shared/shadow-sync-hourly.job" ]; then
      echo "  ok      shadow-sync-hourly runs the shared job file"
    elif [ -n "$hr_ss" ] && [ -f "$hr_shared/shadow-sync-hourly.job" ]; then
      echo "  NOT-READY $hr_ss overrides the shared hourly job; remove the host copy"
    elif [ -n "$hr_ss" ] && [ -f "$hr_shared/shadow-sync-nightly.job" ]; then
      # The old-name line below gives the shared file, by a rename: a copy
      # of the example here would be overwritten by it (sd:13815).
      echo "  NOT-READY $hr_ss overrides the shared hourly job; remove the host copy"
    elif [ -n "$hr_ss" ]; then
      # Removing the copy alone leaves no job file: name the shared one too.
      echo "  NOT-READY $hr_ss overrides the shared hourly job; remove the host copy, and copy local-cron-jobs/examples/shadow-sync-hourly.job to $hr_shared/"
    fi
  else
    echo "  NOT-READY the shadow-sync-hourly job file could not be looked up"
  fi
  # sd:13815: a role job file under an old name. The cron stage installs
  # a host or extra copy, and a profile line a shared one, beside the new
  # name, so both would run. Each remedy reads what the shared folder
  # holds first: a rename never lands on a file already there, and a
  # removal never leaves the role with no job file.
  for hr_pair in $SD_HUB_ROLE_OLD; do
    hr_old=${hr_pair%%:*} hr_new=${hr_pair#*:}
    hr_so="$hr_shared/$hr_old.job" hr_sn="$hr_shared/$hr_new.job"
    if ! hr_of=$(cron_job_file "$hr_old"); then
      echo "  NOT-READY the $hr_old job file could not be looked up"
      continue
    fi
    # A copy of its own wins the lookup, so the shared one is asked apart.
    if [ -n "$hr_of" ] && [ "$hr_of" != "$hr_so" ]; then
      if [ -f "$hr_sn" ]; then
        echo "  NOT-READY $hr_of is the job's old name; remove it: the shared $hr_new runs in its place (sd:13815)"
      elif [ -f "$hr_so" ] || [ ! -f "$ROOT/local-cron-jobs/examples/$hr_new.job" ]; then
        echo "  NOT-READY $hr_of is the job's old name; remove it (sd:13815)"
      else
        echo "  NOT-READY $hr_of is the job's old name; remove it, and copy local-cron-jobs/examples/$hr_new.job to $hr_shared/ (sd:13815)"
      fi
    fi
    # Both name the profile line too: with the file alone moved, the hub's
    # profile still asks the cron stage for the old name, which then has
    # no job file and no example, and the hub runs no sync (lane review).
    hr_line="change the hub profile's .cron line $hr_old to $hr_new"
    if [ -f "$hr_so" ] && [ -f "$hr_sn" ]; then
      echo "  NOT-READY $hr_so is the job's old name; remove it, and $hr_line: $hr_sn already holds the job (sd:13815)"
    elif [ -f "$hr_so" ]; then
      echo "  NOT-READY $hr_so is the job's old name; rename it $hr_new.job, and $hr_line (sd:13815)"
    fi
  done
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

# Prints `<seconds> <time> <folder>` for the newest snapshot under the roots in
# $1, one per line, or `none`: one listing a root, then one manifest read, so
# a network share answers in time. A folder with no snapshot's manifest, or no
# database beside it, is a stopped copy or a name promote holds: the next one
# down is read. The backup
# writes the manifest last, so its time dates the snapshot, but a compression
# or a later copy writes it again: the folder's UTC day caps that time, and a
# compressed snapshot gets the day's start. An age may read too old, never
# more than its day too young. It proves no snapshot whole; promote does that.
backup_stamp() { # roots
  bound_step 30 python3 -I -c 'import datetime, json, os, re, sys
utc = datetime.timezone.utc
def dated(name):
    try:
        return re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[.]([0-9]{1,9}))?", name) and (
            datetime.datetime.fromisoformat(name[:10]).replace(tzinfo=utc), int(name[11:] or 0), name)
    except ValueError:
        return None
found = []
for root in filter(None, sys.argv[2].splitlines()):
    for day, _, name in sorted(filter(None, map(dated, os.listdir(root))), reverse=True):
        folder = os.path.join(root, name)
        try:
            with open(os.path.join(folder, "backup-manifest.json"), "rb") as f:
                value = json.load(f)
                written = datetime.datetime.fromtimestamp(os.fstat(f.fileno()).st_mtime, utc)
        except (FileNotFoundError, NotADirectoryError, ValueError):
            continue
        if not isinstance(value, dict) or value.get("format") != "sd-db-backup":
            continue
        if not any(os.path.isfile(os.path.join(folder, db)) for db in ("sd.db", "sd.db.zst")):
            continue
        found.append((day if "compressed" in value else min(written, day + datetime.timedelta(days=1)), folder))
        break
if found:
    taken, folder = max(found)
    print(int((datetime.datetime.now(utc) - taken).total_seconds()), taken.isoformat(), folder)
else:
    print("none")' backup-stamp "$1"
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
#
# On a satellite's SMB mount that walk passes its bound every night, so
# `status` reads backup_stamp instead (sd:16205). Promote keeps the walk: it
# is about to restore, and only the walk finds a snapshot restore refuses.
backup_age_line() {
  hr_dates="newest checkpoint"
  hr_none="no snapshot under the roots that answered passes restore's checks"
  if [ "$hr_age_from" = stamp ]; then
    hr_dates="newest snapshot"
    hr_none="no dated folder under the roots that answered holds a snapshot's manifest and database"
    hr_miss="the newest snapshots' manifests were not read"
    hr_age=$(backup_stamp "$hr_listed" 2>/dev/null) || hr_age=
  else
    hr_miss="the snapshots were not checked under $SD_DB_PYTHON in time"
    # The first word after the folder is for the test's interpreter stub.
    # shellcheck disable=SC2016 # Python, not shell
    hr_age=$(tmp=$(mktemp -d "${TMPDIR:-/tmp}/hub-ready-XXXXXX") && trap_tmp &&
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
    print(int(age.total_seconds()), found.taken_at.isoformat(), found.snapshot)' "$SD_PACK_ROOT/lib" backup-age "$hr_listed" "$tmp" 2>/dev/null) || hr_age=
  fi
  if [ -z "$hr_age" ]; then echo "  --      backup age not read: $hr_miss"; return 0; fi
  hr_secs=${hr_age%% *}
  hr_why="its backups have not reached the roots in 24 h"
  case "$hr_secs" in
    none) hr_what="backup age unknown: $hr_none" ;;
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
      hr_at="$hr_dates ${hr_rest%% *} in ${hr_rest#* }"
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
    out=$(bound_step 1800 "$SD_PACK_ROOT/bin/sd" db restore --newest "$@" 2>&1) || rc=$?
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
    fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd" db fence 2>&1) || fence="exit $?: $fence"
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
      fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd" db fence 2>&1) || fence="exit $?: $fence"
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
    # A role job under its old name, installed before its rename, would
    # run beside the new one the stages just installed (sd:13815).
    for ho in $(hub_role_old); do
      "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall "$ho" </dev/null >/dev/null ||
        promote_refuse "the $ho job, the old name of a role job, did not stop (a run holds it, or launchd kept it); rerun once it stops"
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
  # An old name launchd still runs sends the marker back to step 8, which
  # stops it (sd:13815).
  for ho in $(hub_role_old); do
    lr=0
    launchctl print "gui/$(id -u)/$LABEL_PREFIX.cron.$ho" >/dev/null 2>&1 || lr=$?
    case "$lr" in
      113) ;;
      0) marker_set step 8
         promote_refuse "launchd still runs $LABEL_PREFIX.cron.$ho, the old name of a role job; rerun once it stops" ;;
      *) promote_refuse "could not ask launchd whether $LABEL_PREFIX.cron.$ho stopped (launchctl print exited $lr); rerun" ;;
    esac
  done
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
    # A role job's old name too: one installed before its rename (sd:13815).
    for uj in $(hub_role_labels cron) $(hub_role_old); do
      "$ROOT/local-cron-jobs/cron-jobs.sh" uninstall "$uj" </dev/null ||
        undo_restart "the $uj job did not stop (a run holds it, or launchd kept it); rerun once it stops"
    done
    # A satellite's own build-dispatch stops here too, and its next cron
    # stage starts it again (sd:7932). Every role agent is hub-only, so a
    # satellite runs none of them, even one its profile lists: each stops
    # before the snapshot.
    for ua in $(hub_role_labels agent); do
      [ -f "$HOME/Library/LaunchAgents/$ua.plist" ] || launchctl print "gui/$(id -u)/$ua" >/dev/null 2>&1 || continue
      if agent_bootout "$ua"; then rm -f "$HOME/Library/LaunchAgents/$ua.plist"; else undo_restart "$ua did not stop"; fi
    done
    # launchd, not the plist, says each label stopped (round 4): before
    # sd:14591 an uninstall whose bootout failed still removed the plist
    # and exited 0. Only print's 113 is "not loaded"; any other answer is
    # none.
    for ul in $( { hub_role_labels cron; hub_role_old; } | sed "s/^/$LABEL_PREFIX.cron./") $(hub_role_labels agent); do
      lr=0
      launchctl print "gui/$(id -u)/$ul" >/dev/null 2>&1 || lr=$?
      case "$lr" in
        113) ;;
        0) undo_restart "launchd still runs $ul; rerun once it stops" ;;
        *) undo_restart "could not ask launchd whether $ul stopped (launchctl print exited $lr)" ;;
      esac
    done
    nas=$(marker_get nas)
    out=$(bound_step 900 "$SD_PACK_ROOT/bin/sd" db backup --destination "$nas" --no-row-prune 2>&1) ||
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
    "$SD_PACK_ROOT/bin/sd" db restore --newest "$@" 2>&1) || promote_refuse "drill: restore --newest failed (exit $?): $out"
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
    "$SD_PACK_ROOT/bin/sd" db serve --loopback --port "$port" --database "$db" </dev/null >"$DRILL_HOME/serve.log" 2>&1 &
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
