# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the doctor verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Read-only environment sanity check: everything setup cannot install but a
# working machine depends on. Safe anywhere, ignores --apply, needs no
# recorded profile (agent/cron checks are skipped without one).
# Doctor runs outside the setup/update path, so nothing has resolved PROFILE
# for it. Checks that apply to one machine only (the sd pieces) need it,
# and an unset PROFILE would silently skip them everywhere —
# including on the machine that does want them. Same precedence as the rest
# of the script, without load_profile's die: a fresh machine gets a report.
doctor_profile() {
  if [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    PROFILE="$MACHINE_SETUP_PROFILE"
  elif [ -f "$STATE_FILE" ]; then
    PROFILE=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  else
    PROFILE=""
  fi
}

doctor_fail() { echo "  FAIL    $*"; fails=$((fails + 1)); }

# A program a LaunchAgent or a cron job runs that is gone exits 127 at each
# start, and a loaded check reads it as fine: a pack delete left sd-serve
# so for 80 minutes (sd:14872). Each installed plist is read, an agent's
# template too; a job's command is cron-jobs.sh's to read (`list <job>`).
doctor_programs() { # label
  dp_tmp=$(mktemp -d) || { echo "  WARN    $1 — programs unchecked: no temporary folder"; return 0; }
  case "$1" in
    "$LABEL_PREFIX.cron."*)
      dp_job=${1#"$LABEL_PREFIX.cron."}
      dp_out=$("$ROOT/local-cron-jobs/cron-jobs.sh" list "$dp_job" </dev/null 2>/dev/null) ||
        dp_out="programs unchecked: cron-jobs.sh list $dp_job failed (update cron names why)"
      doctor_program_lines "$1" "job $dp_job" "$dp_out"
      ;;
    *)
      dp_src=$(agent_source "$1")
      [ -z "$dp_src" ] || agent_render "$1" "$dp_src" "$dp_tmp/template.plist"
      ;;
  esac
  for dp_plist in "$HOME/Library/LaunchAgents/$1.plist" "$dp_tmp/template.plist"; do
    [ -f "$dp_plist" ] || continue
    dp_where="installed plist"
    [ "$dp_plist" = "$HOME/Library/LaunchAgents/$1.plist" ] || dp_where="template $dp_src"
    dp_rc=0
    dp_out=$(python3 "$ROOT/lib/program_paths.py" plist "$dp_plist" 2>/dev/null) || dp_rc=$?
    case "$dp_rc" in
      0) ;;
      1) doctor_program_lines "$1" "$dp_where" "$(printf '%s\n' "$dp_out" | sed 's/^/missing program: /')" ;;
      *) doctor_program_lines "$1" "$dp_where" "programs unchecked: it does not read as a plist" ;;
    esac
  done
  rm -rf "$dp_tmp"
}
doctor_program_lines() { # label, where, `missing program:` and `programs unchecked:` lines
  while IFS= read -r dp_line; do
    case "$dp_line" in
      "missing program: "*) doctor_fail "$1 runs ${dp_line#missing program: } ($2), which is missing: each start exits 127" ;;
      "programs unchecked: "*) echo "  WARN    $1 ($2) — $dp_line" ;;
    esac
  done <<EOF
$3
EOF
}

# One read of the database. Not `sqlite3 -readonly`: the library keeps the
# file in WAL mode (the pack's lib/sd_db/database.py), and a read-only open of
# a WAL database whose -wal and -shm sidecars are absent — every database
# nothing currently holds open — fails with "unable to open database file
# (14)", which doctor would then report as a corrupted database. An ordinary
# open creates the sidecars and removes them on close; `query_only` is what
# keeps the statement a read.
sd_sqlite() { sqlite3 "$SD_DB" "PRAGMA query_only = 1; $1"; }

# Why a dashboard /health body says `"ok": false`. A failed database open
# carries an `error`; the ordinary unhealthy answer carries none and states
# its diagnostics as fields (the pack's dashboard/sd_dashboard/server.py,
# _health), so each field that can make it unhealthy is named. A body with
# neither says so rather than ending the line on a colon.
sd_health_reason() { # body file
  hr=$(sed -n 's/.*"error": *"\([^"]*\)".*/\1/p' "$1" | head -1)
  if [ -n "$hr" ]; then
    printf '%s\n' "$hr"
    return 0
  fi
  hr_schema=$(sed -n 's/.*"schema": *\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  hr_expected=$(sed -n 's/.*"expected_schema": *\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  if [ -n "$hr_schema" ] && [ -n "$hr_expected" ] && [ "$hr_schema" != "$hr_expected" ]; then
    hr="database at schema $hr_schema, the server built for $hr_expected"
  fi
  if grep -q '"code_changed": *true' "$1"; then
    hr="${hr:+$hr; }code changed since the server started, restart $LABEL_PREFIX.sd-dashboard"
  fi
  if grep -q '"direct_listener_ok": *false' "$1"; then
    hr="${hr:+$hr; }its direct listener is not healthy"
  fi
  printf '%s\n' "${hr:-no reason in the health body; read ~/Library/Logs/$LABEL_PREFIX.sd-dashboard.err}"
}

# An EnvironmentVariables value out of an installed plist, or nothing.
plist_env_value() { # plist, key
  [ -f "$1" ] || return 0
  plutil -extract "EnvironmentVariables.$2" raw -o - "$1" 2>/dev/null || :
}

# PATH and the Claude hooks run the pack's serving clone (pack sd:1118);
# launchd, cron and doctor run the pack checkout (sd:16245). A refresh moves
# the checkout, then its `make setup` the clone, and a running lane holds the
# clone back until a later setup: no WARN within an hour of the checkout's
# last move. The reflog is read last, so a move during the check counts.
doctor_serving() {
  case "${XDG_DATA_HOME:-}" in /*) ds_tree=$XDG_DATA_HOME ;; *) ds_tree=$HOME/.local/share ;; esac
  ds_tree=$ds_tree/sd-ai-command-pack/serving
  [ -e "$ds_tree/.git" ] || return 0
  ds_serving=$(git -C "$ds_tree" rev-parse --verify -q HEAD 2>/dev/null) || ds_serving=
  ds_pack=
  [ ! -e "$SD_PACK_ROOT/.git" ] || ds_pack=$(git -C "$SD_PACK_ROOT" rev-parse --verify -q HEAD 2>/dev/null) || ds_pack=
  if [ -z "$ds_serving" ] || [ -z "$ds_pack" ]; then
    echo "  WARN    serving clone not compared: cannot read the commit of $ds_tree or $SD_PACK_ROOT"
    return 0
  fi
  if [ "$ds_serving" = "$ds_pack" ]; then
    echo "  ok      serving clone and pack checkout are both at $(printf %.9s "$ds_pack")"
    return 0
  fi
  ds_moved=$(git -C "$SD_PACK_ROOT" reflog -1 --date=unix --format=%gd 2>/dev/null | sed -n 's/.*@{\([0-9][0-9]*\)}$/\1/p')
  ds_age=$(($(date +%s) - ${ds_moved:-0}))
  ds_line="serving clone $ds_tree is at $(printf %.9s "$ds_serving"), the pack checkout at $(printf %.9s "$ds_pack")"
  if [ "$ds_age" -ge 0 ] && [ "$ds_age" -lt 3600 ]; then
    echo "  --      $ds_line, which moved $((ds_age / 60)) min ago; its make setup moves the clone"
  else
    echo "  WARN    $ds_line — run: make -C $SD_PACK_ROOT setup"
  fi
}

# The checks requirement 9 of
# one-database design (sd:234) asks doctor for, less the
# runner's, and the version report beside them: the database opens and
# passes integrity_check; the dashboard answers over its HTTPS name; the
# serve route exists. Every failure is a FAIL, which is what
# doctor's exit code counts, and the line carries the word the stages use for
# the same gap (MISSING, DIFFERS) so one grep finds both.
# Not configured here — no sd agent in the profile, no tailscale — is a SKIP
# and not a finding, convention 6. A check doctor could not run on a machine
# that is configured is not that: a missing sqlite3 and a dashboard origin
# under Funnel are each a FAIL.
#
# Each check reads the state where it lives rather than asking a tool that
# might itself be broken: sqlite3 on the database file, tailscale for the
# route and curl for the answer.
doctor_sd() {
  doctor_serving
  # A promoted satellite holds the role with no sd agent in its profile (sd:4648).
  if [ -z "${PROFILE:-}" ] || { ! sd_in_profile && ! hub_holder; }; then
    echo "  SKIP    sd pieces not checked (no sd agent in this profile, and no hub role held)"
    return 0
  fi
  # Not a SKIP: every profile with an sd agent is a Mac, macOS ships
  # /usr/bin/sqlite3 and no profile installs another, so a doctor that
  # cannot find it runs on a broken PATH and has checked nothing (sd:1413).
  if ! command -v sqlite3 >/dev/null 2>&1; then
    doctor_fail "sqlite3 MISSING from PATH — database not checked; macOS ships /usr/bin/sqlite3, so put /usr/bin on PATH and re-run: $(basename "$SELF") doctor sd"
  elif [ ! -f "$SD_DB" ]; then
    doctor_fail "database MISSING at $SD_DB — run: $(basename "$SELF") update sd --apply"
  else
    integrity=$(sd_sqlite 'PRAGMA integrity_check;' 2>&1 | head -3 | tr '\n' ' ' | sed 's/ $//')
    if [ "$integrity" = ok ]; then
      echo "  ok      database $SD_DB passes integrity_check"
    else
      doctor_fail "database $SD_DB integrity_check: $integrity — restore a dated backup: sd db restore <backup root>/<date> (SD_DB_BACKUP_ROOT, or the pack's default)"
    fi
  fi
  # A here-document and not a pipe, so doctor_fail counts in this shell.
  while IFS= read -r elsewhere; do
    [ -n "$elsewhere" ] || continue
    doctor_fail "database DIFFERS: $elsewhere, not $SD_DB — the checks here read $SD_DB; remove the key or point it there"
  done <<EOF
$(sd_database_elsewhere)
EOF

  if role_agents | grep -qxF "$LABEL_PREFIX.sd-dashboard"; then
    if ! command -v tailscale >/dev/null 2>&1 || ! tailscale status >/dev/null 2>&1; then
      echo "  SKIP    dashboard route and HTTPS answer not checked (tailscale not installed, not running or not logged in)"
    else
      serve=$(tailscale serve status 2>/dev/null || :)
      origin=$(printf '%s\n' "$serve" | sd_route_origin)
      held=$(printf '%s\n' "$serve" | sd_route_holder)
      if [ -z "$origin" ] && [ -n "$held" ]; then
        doctor_fail "dashboard route DIFFERS — https:$SD_DASHBOARD_HTTPS_PORT already serves $held, not 127.0.0.1:$SD_DASHBOARD_PORT; update sd --apply will not replace it, so free the port first"
        echo "  --      dashboard HTTPS answer not checked (no route to answer on)"
      elif [ -z "$origin" ]; then
        doctor_fail "dashboard route MISSING — no tailscale serve https:$SD_DASHBOARD_HTTPS_PORT -> 127.0.0.1:$SD_DASHBOARD_PORT; run: $(basename "$SELF") update sd --apply"
        echo "  --      dashboard HTTPS answer not checked (no route to answer on)"
      else
        echo "  ok      dashboard route $origin -> 127.0.0.1:$SD_DASHBOARD_PORT"
        # The front door is tailnet-only by design; Funnel on that authority
        # is the dashboard on the public internet behind a login header, the
        # state the runtime's own preflight refuses to install (sd:1413). The
        # remedy removes the mount with the flags the runtime disables it
        # with, then restores the tailnet-only route; `tailscale funnel reset`
        # would also drop every other serve and Funnel mount.
        if printf '%s\n' "$serve" | grep -F "$origin" | grep -q 'Funnel on'; then
          doctor_fail "dashboard origin $origin is PUBLIC under Funnel — the front door is tailnet-only; run: tailscale serve --bg --https=$SD_DASHBOARD_HTTPS_PORT --set-path=/ off, then: $(basename "$SELF") update sd --apply (not tailscale funnel reset, which drops every other mount too); see $SD_PACK_ROOT/dashboard/RUNTIME.md"
        fi
        body=$(mktemp)
        code=$(curl -sS -m 10 -o "$body" -w '%{http_code}' "$origin/health" 2>"$body.err") || code=000
        if [ "$code" = 000 ]; then
          doctor_fail "dashboard does not answer over $origin — $(head -1 "$body.err")"
        elif grep -q '"service": *"sd-dashboard"' "$body"; then
          if grep -q '"ok": *true' "$body"; then
            echo "  ok      dashboard answers over $origin/health"
          else
            doctor_fail "dashboard answers over $origin but reports unhealthy: $(sd_health_reason "$body")"
          fi
        elif grep -q 'Untrusted dashboard host' "$body"; then
          echo "  WARN    dashboard answers over $origin with HTTP $code (Untrusted dashboard host) — the installed service runs a local-only configuration; see the private front door in $SD_PACK_ROOT/dashboard/RUNTIME.md"
        else
          doctor_fail "dashboard answers over $origin with HTTP $code and not its health body"
        fi
        rm -f "$body" "$body.err"
      fi
    fi
  fi

  doctor_sd_versions
}

# The pack's lib/sd_db, which every caller runs (sd:3279), beside the schema
# version in the database, and the interpreters that run it: the pack's,
# which `dashboard.sh serve` defaults to, and whatever SD_DASHBOARD_PYTHON
# names, in the environment or in the installed plist. Each must import
# sd_db from that lib/ under `-I`, so neither a PYTHONPATH nor a copy
# installed in the interpreter stands in for it.
doctor_sd_versions() {
  lib="$SD_PACK_ROOT/lib"
  lib_schema=$(sed -n 's/^SCHEMA_VERSION *= *\([0-9][0-9]*\).*/\1/p' "$lib/sd_db/schema.py" 2>/dev/null | head -1)
  db_schema=""
  if [ -f "$SD_DB" ] && command -v sqlite3 >/dev/null 2>&1; then
    db_schema=$(sd_sqlite 'PRAGMA user_version;' 2>/dev/null || :)
  fi
  if [ -z "$lib_schema" ]; then
    doctor_fail "no sd_db at $lib — move the pack to a commit that holds lib/sd_db: local-repo-sync/repo-sync.sh refresh on the hub, follow on a satellite"
    return 0
  fi
  echo "  --      sd_db in the pack's lib/ $lib: built for schema $lib_schema; database at schema ${db_schema:-none}"
  if [ -n "$db_schema" ] && [ "$db_schema" != "$lib_schema" ]; then
    doctor_fail "database schema $db_schema DIFFERS from the pack's lib/ $lib_schema — after a backup, with sd-dashboard and sd-serve stopped: $SD_PACK_ROOT/bin/sd db migrate"
  fi
  # The pack's own interpreter may be absent; one the operator named must exist.
  seen=" "
  plist_py=$(plist_env_value "$HOME/Library/LaunchAgents/$LABEL_PREFIX.sd-dashboard.plist" SD_DASHBOARD_PYTHON)
  for py in "$SD_PACK_ROOT/.venv/bin/python" "${SD_DASHBOARD_PYTHON:-}" "$plist_py"; do
    [ -n "$py" ] || continue
    case "$seen" in *" $py "*) continue ;; esac
    seen="$seen$py "
    if [ ! -x "$py" ]; then
      case " ${SD_DASHBOARD_PYTHON:-} $plist_py " in
        *" $py "*) doctor_fail "no interpreter at $py, which SD_DASHBOARD_PYTHON names" ;;
        *) echo "  --      no interpreter at $py (not checked)" ;;
      esac
      continue
    fi
    if ! file=$("$py" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import sd_db; print(sd_db.__file__)' "$lib" 2>&1); then
      doctor_fail "$py cannot import sd_db from $lib ($(printf '%s\n' "$file" | tail -1))"
      continue
    fi
    case "$file" in
      "$lib"/*) echo "  ok      $py imports sd_db from $lib" ;;
      *) doctor_fail "$py resolves sd_db from $file, not the pack's lib/ $lib" ;;
    esac
  done
}

# `doctor sd`: the checks above alone, for the test suite and for a quick
# read after touching one of the pieces. Same exit code rule as doctor.
cmd_doctor_sd() {
  fails=0
  echo "== doctor sd"
  doctor_profile
  doctor_sd
  echo
  if [ "$fails" -gt 0 ]; then
    echo "  $fails hard failure(s)"
    exit 1
  fi
  echo "  no hard failures"
}

# The stamp to read: the job was doctor-gate-weekly before sd:13704, and
# a config copy not yet renamed writes that name's stamp beside it.
doctor_gate_stamp() {
  dgs_old="$(dirname "$DOCTOR_GATE_STAMP")/.doctor-gate-weekly.stamp"
  if [ ! -f "$DOCTOR_GATE_STAMP" ] && [ -f "$dgs_old" ]; then
    echo "$dgs_old"
  else
    echo "$DOCTOR_GATE_STAMP"
  fi
}

cmd_doctor_gate() {
  echo "== doctor gate"
  tmp=$(mktemp -d)
  # A signal exits before the record is written: no verdict. The exit also
  # drops the snapshots' worktree entries, which rm leaves behind.
  trap_tmp
  trap 'rm -rf "$tmp"; git -C "$ROOT" worktree prune; git -C "$SD_PACK_ROOT" worktree prune' EXIT
  dg_verdict=pass
  dg_fields=""
  dg_none=""
  for dg_name in system pack; do
    if [ "$dg_name" = system ]; then dg_dir=$ROOT; else dg_dir=$SD_PACK_ROOT; fi
    # The head is read once the slot is held, and the check runs in a
    # detached snapshot of it (sd:6395): repo-sync's refresh moves the
    # checkout during a run of 45 minutes, and a move voided the verdict.
    dg_rc=0
    dg_snap="$tmp/$dg_name.snap"
    # shellcheck disable=SC2016 # the inner script expands its own arguments
    "$SD_PACK_ROOT/bin/sd" gate run --max-wait "$DOCTOR_GATE_WAIT" --label "doctor gate: $dg_name make check" -- \
      sh -c 'h=$(git -C "$1" rev-parse HEAD) && echo "$h" > "$2" && git -C "$1" worktree add -q --detach "$3" "$h" && exec make -C "$3" check CHECK_FULL=1' \
      sh "$dg_dir" "$tmp/$dg_name" "$dg_snap" || dg_rc=$?
    [ ! -d "$dg_snap" ] || git -C "$dg_dir" worktree remove --force "$dg_snap" || :
    dg_head=$(cat "$tmp/$dg_name" 2>/dev/null) || dg_head=""
    # A stage with no verdict ends the run; a failure before it still stands.
    if [ "$dg_rc" -eq 75 ]; then
      dg_none="no gate slot came free in $DOCTOR_GATE_WAIT s (exit 75)"
    elif [ "$dg_rc" -ge 125 ] || [ -z "$dg_head" ]; then
      dg_none="make check in $dg_dir did not finish (exit $dg_rc)"
    fi
    if [ -n "$dg_none" ]; then
      if [ "$dg_verdict" = fail ]; then
        echo "  $dg_name: $dg_none; no $dg_name verdict; the system failure is recorded"
        break
      fi
      echo "  $dg_name: $dg_none; no verdict recorded"
      [ "$dg_rc" -eq 75 ] && exit 75
      exit 1
    fi
    if [ "$dg_rc" -eq 0 ]; then
      echo "  $dg_name: make check passed in $dg_dir at $dg_head"
    else
      echo "  $dg_name: make check FAILED in $dg_dir at $dg_head (exit $dg_rc)"
      dg_verdict=fail
    fi
    dg_fields="${dg_fields}$dg_name=$dg_head
${dg_name}_exit=$dg_rc
"
    # A failure is recorded at once, so a later stage killed with no
    # verdict cannot leave an older pass in its place.
    [ "$dg_verdict" = pass ] || [ "$dg_name" = pack ] || doctor_gate_record
  done
  doctor_gate_record
  [ "$dg_verdict" = pass ] || exit 1
}

# Written whole and renamed: a kill leaves the old record or the new one.
doctor_gate_record() {
  mkdir -p "$(dirname "$DOCTOR_GATE_RECORD")"
  if printf 'verdict=%s\nended=%s\n%s' "$dg_verdict" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$dg_fields" \
       > "$DOCTOR_GATE_RECORD.new" && mv "$DOCTOR_GATE_RECORD.new" "$DOCTOR_GATE_RECORD"; then
    echo "  record: $dg_verdict, in $DOCTOR_GATE_RECORD"
  else
    echo "  record: NOT written to $DOCTOR_GATE_RECORD; the verdict was $dg_verdict"
    exit 1
  fi
}

# The hub-ready gate line, from the record and the job's stamp: `ok` only
# for a pass that ended under 8 days ago. A stamp whose run started after the
# record's end adds a note, and changes nothing else.
gate_ready_line() {
  python3 - "$DOCTOR_GATE_RECORD" "$(doctor_gate_stamp)" "$(basename "$SELF")" <<'PYEOF'
import datetime, re, sys
record, stamp, script = sys.argv[1:4]
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
HEAD = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")

def fields(path):
    with open(path, encoding="utf-8") as f:
        return dict(line.split("=", 1) for line in f.read().splitlines() if "=" in line)

def when(text):
    if not STAMP.fullmatch(text or ""):
        raise ValueError(f"no UTC time: {text!r}")
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)

now = datetime.datetime.now(datetime.timezone.utc)
rerun = f"run {script} doctor gate"
ended = None
try:
    r = fields(record)
    ended = when(r.get("ended"))
    if r.get("verdict") not in ("pass", "fail"):
        raise ValueError(f"verdict {r.get('verdict')!r}")
    # A pass names both stages; a failure names each stage that reached a
    # verdict, one of them failed, and a later one may have none.
    ran = [name for name in ("system", "pack") if name in r or name + "_exit" in r]
    for name in ran:
        if not HEAD.fullmatch(r.get(name, "")) or not re.fullmatch(r"[0-9]+", r.get(name + "_exit", "")):
            raise ValueError(f"no {name} head and exit")
    if r["verdict"] == "pass" and (len(ran) < 2 or any(r[n + "_exit"] != "0" for n in ran)):
        raise ValueError("a pass that names a stage with no pass")
    if r["verdict"] == "fail" and (not ran or ran[0] != "system" or all(r[n + "_exit"] == "0" for n in ran)):
        raise ValueError("a failure that names no failed stage")
    named = f"system {r['system'][:12]}, pack {r.get('pack', '')[:12]}"
    age = now - ended
    if r["verdict"] == "fail":
        stages = "; ".join(f"{n} {r[n][:12]} exit {r[n + '_exit']}" if n in ran else f"{n} no verdict"
                           for n in ("system", "pack"))
        line = f"  NOT-READY weekly gate FAILED, ended {r['ended']} ({stages}): fix it, then {rerun}"
    elif age < datetime.timedelta(minutes=-5):
        line = f"  NOT-READY weekly gate record {record} ends {r['ended']}, in the future: {rerun}"
    elif age >= datetime.timedelta(days=8):
        line = f"  NOT-READY weekly gate last passed {r['ended']}, 8 days ago or more ({named}): {rerun}"
    else:
        line = f"  ok      weekly gate passed, ended {r['ended']} ({named})"
except FileNotFoundError:
    line = f"  NOT-READY no weekly gate verdict in {record}: {rerun}"
except (OSError, ValueError, UnicodeDecodeError) as error:
    ended = None
    line = f"  NOT-READY weekly gate record {record} cannot be read ({error}): {rerun}"
# A try after the record that wrote none: the note says why, from its stamp.
try:
    s = fields(stamp)
    started = when(s.get("started"))
    if ended is None or started > ended:
        line += "; last try timed out" if s.get("exit") == "75" and s.get("ended") else "; last try did not finish"
except (OSError, ValueError, UnicodeDecodeError):
    pass
print(line)
PYEOF
}

# Sessions that export OTel need genai-traces up, or every export fails
# unseen (sd:6944). A WARN, not a FAIL: the sessions run the same without it.
doctor_telemetry() {
  grep -q '"CLAUDE_CODE_ENABLE_TELEMETRY": *"1"' "$HOME/.claude/settings.json" 2>/dev/null || return 0
  # A satellite exports to the hub (sd:6945): any HTTP answer from its
  # endpoint is the collector's receiver; 000 is none.
  if [ -e "$SD_HUB_CONFIG" ]; then
    dt_ep=$(sed -n 's/.*"OTEL_EXPORTER_OTLP_ENDPOINT": *"\([^"]*\)".*/\1/p' "$HOME/.claude/settings.json" | head -1)
    dt_code=$(curl -sS -m 5 -o /dev/null -w '%{http_code}' "$dt_ep/v1/logs" 2>/dev/null) || dt_code=000
    if [ -n "$dt_ep" ] && [ "$dt_code" != 000 ]; then
      echo "  ok      agent telemetry: the hub's collector answers over $dt_ep"
    else
      echo "  WARN    agent telemetry is on but ${dt_ep:-no endpoint} does not answer — sessions drop their telemetry until it does; on the hub run: $(basename "$SELF") update sd --apply, and local-telemetry/telemetry.sh start"
    fi
    return 0
  fi
  if sh "$ROOT/local-telemetry/telemetry.sh" status >/dev/null 2>&1 </dev/null; then
    echo "  ok      agent telemetry: local-telemetry answers"
  else
    echo "  WARN    agent telemetry is on but local-telemetry status is not 0 — run: local-telemetry/telemetry.sh start"
  fi
}

# The AAIF guard reads its Drive IDs from the config overlay alone, and with
# none it allows a write to every protected Drive file (sd:16242). One write
# to a protected ID goes through the guard here and must be denied for that
# ID. Silent where settings.json wires no guard. No line prints an ID:
# doctor output gets pasted around.
doctor_aaif_guard() {
  grep -qF aaif_guard.py "$HOME/.claude/settings.json" 2>/dev/null || return 0
  da_overlay="$CONFIG_DIR/aaif-protected.json"
  if da_out=$(SYSTEM_TOOLS_CONFIG="$SYSTEM_TOOLS_CONFIG" python3 - "$DIR/aaif_guard.py" "$da_overlay" 2>&1 <<'PYEOF'
import json, subprocess, sys
guard, overlay = sys.argv[1:]
try:
    with open(overlay, encoding="utf-8") as f:
        ids = json.load(f)["drive_ids"]
    if not isinstance(ids, list) or not isinstance(ids[0], str) or not ids[0]:
        raise ValueError
except (OSError, ValueError, LookupError, TypeError):
    sys.exit("no Drive ID to read")
call = {"tool_name": "mcp__workspace-mcp__update_drive_file", "tool_input": {"file_id": ids[0]}}
run = subprocess.run([sys.executable, guard], input=json.dumps(call), capture_output=True, text=True, timeout=30)
try:
    answer = json.loads(run.stdout)["hookSpecificOutput"]
    denied = answer["permissionDecision"] == "deny" and ids[0] in answer["permissionDecisionReason"]
except (ValueError, LookupError, TypeError):
    denied = False
if run.returncode or not denied:
    sys.exit("a write to a listed Drive ID was not denied")
PYEOF
  ); then
    echo "  ok      AAIF guard denies a write to a protected Drive ID"
  else
    doctor_fail "AAIF guard self-test: $(printf '%s\n' "$da_out" | tail -1); \"drive_ids\" in $da_overlay names the protected files"
  fi
}

cmd_doctor() {
  fails=0
  echo "== doctor"
  doctor_profile

  if [ -f "$STATE_FILE" ]; then
    echo "  ok      profile recorded: $(head -1 "$STATE_FILE")"
  else
    echo "  --      no profile recorded (fresh machine — run setup first)"
  fi

  if xcode-select -p >/dev/null 2>&1; then
    echo "  ok      Xcode command line tools"
  else
    echo "  FAIL    Xcode CLT missing — run: xcode-select --install"
    fails=$((fails + 1))
  fi

  if command -v brew >/dev/null 2>&1; then
    # brew doctor exits 1 on a warning. Three are no finding: Homebrew's
    # Intel one (sd:4943), a name a tap shares with core, and the rust the
    # brew stage unlinks beside rustup (sd:16074). Each other one gets a line.
    # Any other exit, a timeout among them, is no answer.
    bd_rc=0 bd_left=
    bd_out=$(bound_step 600 brew doctor 2>&1) || bd_rc=$?
    if [ "$bd_rc" -eq 1 ] && printf '%s\n' "$bd_out" | grep -q '^Warning:'; then
      . "$ROOT/lib/brew_unlinked.sh"
      bd_rc=0
      bd_out=$(printf '%s\n' "$bd_out" | st_drop_platform_warning) || bd_rc=$?
      bd_out=$(printf '%s\n' "$bd_out" | st_drop_same_name_warnings) || bd_rc=$?
      if printf '%s\n' "$bd_out" | st_unlinked_kegs - | grep -qx rust &&
         bound_step 60 brew list --formula rustup >/dev/null 2>&1; then
        bd_out=$(printf '%s\n' "$bd_out" | st_drop_unlinked_keg rust) || bd_rc=$?
      fi
      bd_left=$(printf '%s\n' "$bd_out" | st_warning_lines) || bd_rc=$?
    fi
    if [ "$bd_rc" -ne 0 ]; then
      echo "  WARN    brew doctor failed (exit $bd_rc) — run: brew doctor"
    elif [ -n "$bd_left" ]; then
      printf '%s\n' "$bd_left" | sed 's/^/  WARN    brew doctor: /; s/$/ — run: brew doctor/'
    else
      echo "  ok      brew doctor clean"
    fi
  else
    echo "  FAIL    brew missing — https://brew.sh"
    fails=$((fails + 1))
  fi

  # The daemon only matters if this profile actually runs docker services.
  # Warning unconditionally made the check permanently true and unactionable on
  # a machine with no services and no Docker installed — uninstalling Docker
  # made it fire harder, which is the opposite of what a health check should do.
  #
  # Note every profile currently lists zero services, so the first branch is
  # dormant. It is written against the manifest rather than deleted so that
  # adding a service to a profile restores the check by itself.
  if [ -n "$(docker_services)" ]; then
    if docker info >/dev/null 2>&1; then
      echo "  ok      docker daemon running"
    else
      echo "  WARN    docker not running (this profile's services need it)"
    fi
  elif command -v docker >/dev/null 2>&1; then
    # Installed but unused here: still worth a line, since a stopped daemon on
    # a machine where docker is driven by hand is a real thing to notice.
    if docker info >/dev/null 2>&1; then
      echo "  ok      docker daemon running (no services in this profile)"
    else
      echo "  --      docker installed but not running (no services in this profile)"
    fi
  else
    echo "  --      docker not checked (not installed, no services in this profile)"
  fi
  doctor_telemetry
  doctor_aaif_guard

  if command -v fnm >/dev/null 2>&1; then
    echo "  ok      fnm ($(fnm current 2>/dev/null || echo no default node))"
  else
    echo "  WARN    fnm missing (the tooling stage installs node versions with it)"
  fi
  # Claude Code is the claude-code@latest cask on every profile (sd:4738).
  if command -v claude >/dev/null 2>&1; then
    echo "  ok      claude ($(command -v claude))"
  else
    echo "  WARN    claude missing — run: brew install --cask claude-code@latest"
  fi

  # Key material no stage installs: copied by hand, never through git.
  # The ssh identity may be spelled per machine, so MACHINE_SETUP_SSH_KEYS
  # lists the names (relative to ~) and any one of them counts.
  if [ -z "${MACHINE_SETUP_SSH_KEYS:-}" ]; then
    echo "  --      ssh identity key not checked (MACHINE_SETUP_SSH_KEYS not set)"
  else
    ssh_key=""
    for cand in $MACHINE_SETUP_SSH_KEYS; do
      if [ -e "$HOME/$cand" ]; then
        ssh_key="$HOME/$cand"
        break
      fi
    done
    if [ -n "$ssh_key" ]; then
      echo "  ok      $ssh_key (used by local-mac-utils)"
    else
      echo "  WARN    no ssh identity key (used by local-mac-utils; copy one of ~/$(echo "$MACHINE_SETUP_SSH_KEYS" | sed 's| | or ~/|g') by hand — never in git)"
    fi
  fi

  # See HARDEN_DIRS: agent and cloud CLIs drop credentials into these in the
  # clear, and every one of them is created 755.
  loose=""
  for d in $HARDEN_DIRS; do
    hp="$HOME/$d"
    [ -d "$hp" ] || continue
    mode=$(stat -f '%Lp' "$hp")
    [ "$mode" = "700" ] || loose="$loose ~/$d($mode)"
  done
  if [ -z "$loose" ]; then
    echo "  ok      credential dirs are 700 (no other local account can read them)"
  else
    echo "  WARN    world-readable credential dirs:$loose — run: machine-setup.sh update system --apply"
  fi

  aliases=$(missing_home_aliases)
  if [ -z "$aliases" ]; then
    echo "  ok      repo config symlinks resolve"
  else
    for alias_path in $aliases; do
      echo "  WARN    $alias_path missing — config symlinks that name it dangle; run: sudo ln -s $(basename "$HOME") $alias_path"
    done
  fi

  # The environment layer: exports every shell AND every LaunchAgent needs.
  # It lived in ~/.bash_profile, which only login shells read — launchd starts
  # jobs from launchd, so cron ran with none of it and any MCP server
  # authenticating by ${VAR} resolved empty. Split into ~/.config/shell/env.sh,
  # sourced by the profile and by local-cron-jobs/cron-jobs.sh.
  shell_env="$HOME/.config/shell/env.sh"
  if [ ! -f "$shell_env" ]; then
    echo "  WARN    ~/.config/shell/env.sh missing — cron jobs run without any"
    echo "          credential; see local-machine-setup/shell-env.example"
    ex=""
  else
    mode=$(stat -f '%Lp' "$shell_env")
    if [ "$mode" = "600" ]; then
      echo "  ok      ~/.config/shell/env.sh present (600)"
    else
      echo "  WARN    ~/.config/shell/env.sh is $mode, want 600 — run: chmod 600 $shell_env"
    fi
    # Names the example lists that this machine never sets. Names only: the
    # values are live credentials and doctor output gets pasted around.
    # The operator's own list in the config folder wins over the generic
    # one shipped here.
    ex="$CONFIG_DIR/shell-env.example"
    [ -f "$ex" ] || ex="$DIR/shell-env.example"
    if [ -f "$ex" ]; then
      unset_names=$(
        sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' "$ex" | sort -u \
        | while read -r n; do
            grep -qE "^[[:space:]]*export[[:space:]]+$n=" "$shell_env" || printf '%s ' "$n"
          done
      )
      if [ -z "$unset_names" ]; then
        echo "  ok      every variable in shell-env.example is set here"
      else
        echo "  --      not set on this machine: $unset_names"
      fi
      # And the other direction. The example is the only tracked record of
      # what a machine needs, so a variable added to env.sh by hand and never
      # written down here is invisible until a rebuild comes up short — one
      # API key was added on one machine and missing from the example for a
      # day. PATH is exported by env.sh on purpose and is not a
      # credential, so it is never expected in the manifest.
      #
      # Only names with a VALUE are matched. An `export FOO=` with nothing
      # after the `=` is the documented way to say "this machine has no
      # business holding FOO" — it carries no credential, so there is nothing
      # for the manifest to record and nothing to report. Reporting them
      # anyway is how doctor spent a day telling this machine to write down an
      # empty token that no code has ever read.
      unrecorded=$(
        grep -oE '^[[:space:]]*export[[:space:]]+[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]' "$shell_env" \
          | sed -E 's/.*export[[:space:]]+//; s/=.$//' | grep -v '^PATH$' | sort -u \
          | while read -r n; do
              grep -qE "^$n=" "$ex" || printf '%s ' "$n"
            done
      )
      if [ -z "$unrecorded" ]; then
        echo "  ok      every variable set here is recorded in shell-env.example"
      else
        echo "  WARN    set here but not in shell-env.example: $unrecorded"
        echo "          add the name (value change-me) so a rebuild gets it"
      fi
    fi
  fi

  # Neither file is ever captured, so a path baked in by hand on one machine
  # cannot be fixed by the repo — a stale bin folder under another account's
  # home sat on PATH here for months. Both are checked: the exports that carried those paths
  # moved to env.sh, so checking only the profile would now find nothing.
  # Report line numbers only: between them they hold ~40 live API keys and
  # doctor output gets pasted around.
  for envfile in "$HOME/.bash_profile" "$shell_env"; do
    [ -f "$envfile" ] || continue
    # -o keeps the match down to the account component, so a flagged line is
    # reported by number and never echoed. $USER and ${USER} are the fix being
    # asked for, Shared is not an account.
    foreign=$(grep -no "$USERS_ROOT"'/[^/"'"'"' ]*' "$envfile" \
      | grep -Ev ":$USERS_ROOT/($(id -un)|\\\$USER|\\\$\{USER\}|Shared)\$" \
      | cut -d: -f1 | sort -un | tr '\n' ' ')
    if [ -z "$foreign" ]; then
      echo "  ok      ~/${envfile#$HOME/} has no other account's home baked in"
    else
      echo "  WARN    ~/${envfile#$HOME/} line(s) $foreign reference a $USERS_ROOT path that is not $HOME — use \$HOME (edit by hand; never captured)"
    fi
  done

  # The same bug in a file that IS captured is worse: it ships to the other
  # machines. A tracked ~/.ssh/config once carried another account's home
  # twice, and tracked .gitconfig copies named a home that was not theirs. A
  # tracked dotfile should name no account at all — ~ and $HOME resolve per
  # machine, and a foreign home only resolves where the system stage
  # symlinks it.
  tracked_bad=""
  for tf in $(find "$DOTFILE_DIR" -type f 2>/dev/null | sort); do
    hits=$(grep -c "$USERS_ROOT"'/[^/"'"'"' ]*' "$tf" 2>/dev/null || true)
    [ "${hits:-0}" -gt 0 ] || continue
    case "$(grep -o "$USERS_ROOT"'/[^/"'"'"' ]*' "$tf" | sort -u)" in
      "$USERS_ROOT/Shared") continue ;;
    esac
    tracked_bad="$tracked_bad ${tf#"$DOTFILE_DIR"/}"
  done
  if [ -z "$tracked_bad" ]; then
    echo "  ok      tracked dotfiles name no account's home"
  else
    echo "  WARN    tracked dotfile(s) bake in a home:$tracked_bad — use ~ (these deploy to every machine on that profile)"
  fi

  # The MCP server set is a decision like any other, and the live configs are
  # untrackable (tokens inline). local-claude keeps a sanitized snapshot in the config folder; this
  # is the drift check for it. Output is server names only — claude.sh status
  # never prints a value.
  claude_sh="$ROOT/local-claude/claude.sh"
  if [ -x "$claude_sh" ]; then
    if mcp_out=$("$claude_sh" status 2>&1); then
      echo "  ok      MCP server set matches the local-claude snapshots"
    else
      echo "$mcp_out" | grep -E '^  (added|removed|changed|WARN|FAIL)' \
        | sed 's/^  /  WARN    MCP /'
      echo "          record it: local-claude/claude.sh capture --apply"
    fi
  fi

  # A failed or flagged job reaches Reports and Today without a channel
  # (sd:3454); notify.sh still serves one-off callers, so a machine without
  # one is a warning, not a failure. A topic left at change-me is no channel.
  notify_env=$(live_env local-notify)
  chans=""
  topic=$(sed -n 's/^[[:space:]]*NTFY_TOPIC=//p' "$notify_env" 2>/dev/null | tr -d '"')
  [ -z "$topic" ] && topic="${NTFY_TOPIC:-}"
  case "$topic" in ""|change-me*|xxx*) ;; *) chans="$chans ntfy" ;; esac
  # EMAIL_FROM only. EMAIL_TO used to be required here too, until the recipient
  # became a constant in notify.sh's send_email — a .env that omits it is now
  # the correct state, and demanding it would report the email channel as
  # unconfigured on a machine where it works. EMAIL_FROM stays because it names
  # the Google account authorized in google_workspace_mcp, which is genuinely
  # per-machine and cannot be baked into the script.
  if [ -f "$notify_env" ] &&
     grep -q '^[[:space:]]*EMAIL_FROM=..*' "$notify_env" 2>/dev/null; then
    chans="$chans email"
  fi
  if [ -n "$chans" ]; then
    echo "  ok      notification channels configured:$chans"
  else
    echo "  WARN    no notification channel configured — notify.sh can reach no one"
    echo "          set NTFY_TOPIC in $notify_env (see local-notify/README.md)"
  fi

  # One-off system state that no stage manages.
  if [ -e /var/db/useLS ]; then
    echo "  ok      /var/db/useLS (ssh agent uses launch services)"
  else
    echo "  WARN    /var/db/useLS missing — run: sudo touch /var/db/useLS"
  fi

  if [ -e "$TIMEOUT_SUDOERS" ]; then
    echo "  ok      sudo timestamp_timeout drop-in present"
  else
    echo "  WARN    $TIMEOUT_SUDOERS missing — run: machine-setup.sh update system --apply"
  fi
  doctor_unattended_sudo
  if command -v defaults >/dev/null 2>&1 && ! appstore_autoupdate_off; then
    echo "  WARN    App Store auto-update on — run: machine-setup.sh update macos --apply"
  fi

  fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if [ -x "$fw" ]; then
    if "$fw" --getglobalstate 2>/dev/null | grep -q "enabled"; then
      echo "  ok      application firewall enabled"
    else
      echo "  WARN    application firewall OFF — System Settings > Network > Firewall"
    fi
    if "$fw" --getstealthmode 2>/dev/null | grep -q "on"; then
      echo "  ok      firewall stealth mode on"
    else
      echo "  WARN    firewall stealth mode off"
    fi
  fi

  # Two bugs lived in one line here.
  #
  # The pattern was */homebrew/*bash, which only ever matches the Apple Silicon
  # prefix — brew's bash on an Intel machine is /usr/local/bin/bash, so that
  # machine was told to chsh to a shell it already could not satisfy, and the
  # warning would have survived the switch. Both prefixes are matched now.
  #
  # brew bash is what this repo converges on — the `shell` stage installs it,
  # adds it to /etc/shells and chsh's to it. So that is the ok case, and a
  # machine not yet on it should run: update shell --apply.
  #
  # zsh is nevertheless not a finding by itself. The reason for the old advice
  # was that the environment — PATH extras, ~40 exported keys — lived in
  # ~/.bash_profile, which only a bash login shell reads; that set moved to
  # ~/.config/shell/env.sh and ~/.zshenv loads it, so a zsh login shell reaches
  # the same environment. A machine mid-conversion, or one deliberately left on
  # zsh, is working — warning about it would report a machine that is fine.
  #
  # What is worth a warning is a login shell that cannot reach the credential
  # layer at all, which is the case the old check could not express: it passed
  # any */homebrew/*bash and warned about everything else, so a zsh with no
  # env.sh in ~/.zshenv — every credential invisible — read the same as a
  # correctly configured one.
  shell=$(dscl . -read "$DS_USERS/$(id -un)" UserShell 2>/dev/null | awk '{print $2}')
  case "$shell" in
    /opt/homebrew/bin/bash|/usr/local/bin/bash)
      echo "  ok      login shell is brew bash ($shell)" ;;
    */zsh)
      if grep -q 'config/shell/env.sh' "$HOME/.zshenv" 2>/dev/null; then
        echo "  ok      login shell is zsh, and ~/.zshenv loads the credential layer"
      else
        echo "  WARN    login shell is $shell but ~/.zshenv does not load ~/.config/shell/env.sh — every credential in it is invisible to anything started from a terminal"
      fi ;;
    *) echo "  WARN    login shell is $shell — expected brew bash, or a zsh whose ~/.zshenv loads ~/.config/shell/env.sh" ;;
  esac

  if command -v fnm >/dev/null 2>&1; then
    for v in $(node_versions); do
      if fnm ls 2>/dev/null | grep -q "v$v\."; then
        echo "  ok      fnm node $v installed"
      else
        echo "  WARN    fnm node $v missing — run: fnm install $v"
      fi
    done
    dn_have=$(fnm ls 2>/dev/null || :)
    node_pins 2>/dev/null | while read -r pv pr; do
      [ -n "$pv" ] || continue
      if node_pin_have "$dn_have" "$pv"; then
        echo "  ok      fnm node $pv installed, pinned by $pr/.node-version"
      else
        echo "  WARN    fnm node $pv missing, pinned by $pr/.node-version — run: fnm install $pv"
      fi
    done
  fi

  if command -v rtk >/dev/null 2>&1; then
    if grep -q rtk "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      rtk hook wired into ~/.claude/settings.json"
    else
      echo "  WARN    rtk installed but hook not wired — run: rtk init -g"
    fi
  fi

  if defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null | grep -q 1; then
    pf=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || :)
    if [ -f "$pf/com.googlecode.iterm2.plist" ]; then
      echo "  ok      iTerm2 loads prefs from custom folder ($pf)"
    else
      echo "  WARN    iTerm2 points at $pf but no com.googlecode.iterm2.plist is there"
    fi
  else
    # Whether prefs follow a synced folder is a per-machine decision recorded in
    # <profile>.iterm2, so reading it needs the profile — which doctor only
    # loads further down. Resolve it here, under the same guard, so a fresh
    # machine with no profile still just warns.
    if [ -f "$STATE_FILE" ] || [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
      load_profile
    fi
    if [ -n "${PROFILE:-}" ] && [ -z "$(manifest iterm2 | head -1)" ]; then
      # No folder in the profile is a decision, not a gap — the iterm2 stage
      # says the same thing and returns 0. Warning here contradicted it.
      echo "  ok      iTerm2 prefs stay local (no folder in the $PROFILE profile)"
    else
      echo "  WARN    iTerm2 not loading prefs from a custom folder — run: machine-setup.sh update iterm2 --apply"
    fi
  fi

  # Launchd state of everything the profile says should be running.
  if [ -f "$STATE_FILE" ] || [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    load_profile
    uid=$(id -u)
    labels=$(manifest agent)
    # The cron stage's list: the profile's jobs and this host's. Doctor
    # read the profile alone (sd:3548).
    if ! dr_host=$(host_cron_jobs); then
      echo "  WARN    cannot list this host's cron jobs (cron-jobs/jobs/<host>/); only the profile's are checked"
      dr_host=
    fi
    hub_ask
    jobs=$( { manifest cron; repo_cron_jobs; printf '%s\n' "$dr_host"; role_cron_jobs; } | awk 'NF && !seen[$0]++')
    jobs=$( { printf '%s\n' "$jobs"; runner_cron_jobs "$jobs"; } | awk 'NF && !seen[$0]++')
    # The cron stage installs no held runner (runner_hold): not loaded is
    # the wanted state there, not a warning (sd:14017). Its DIFFERS lines
    # are the cron stage's to print.
    seed_dir=$(cron_jobs_dir 2>/dev/null) || seed_dir=""
    runner_hold "$jobs" >/dev/null
    jobs=$(printf '%s\n' "$jobs" | awk -v p="$LABEL_PREFIX.cron." 'NF { print p $0 }')
    for label in $labels $jobs; do
      # The cron and agents stages' guard: a satellite never loads these, so
      # not loaded is the wanted state, not a warning (sd:4797).
      if sd_hub_only "$label" && is_satellite && ! hub_holder; then
        echo "  SKIP    $label — hub only, and this machine is a satellite"
      elif printf '%s\n' $held_runners | grep -qxF -- "${label#"$LABEL_PREFIX.cron."}"; then
        echo "  SKIP    $label — held: a step keeps its own calendar (update cron names it)"
      # The cron stage leaves it off, and the runner skips its tick.
      elif [ "$label" = "$LABEL_PREFIX.cron.build-dispatch" ] && ! plain_hub && ! hub_holder &&
          ! dispatch_pack_held; then
        echo "  SKIP    $label — $(dispatch_pack_why)"
      elif launchctl print "gui/$uid/$label" >/dev/null 2>&1; then
        echo "  ok      loaded: $label"
        doctor_programs "$label"
      else
        echo "  WARN    not loaded: $label"
        doctor_programs "$label"
      fi
    done
  fi

  # The database, the dashboard's front door and the
  # installed library versions. Loaded-or-not for the agents is above;
  # this is whether what they run against is sound.
  doctor_sd

  echo
  echo "  folders without a filled .env (.env.example present, .env absent):"
  miss=0
  for d in "$ROOT"/*/; do
    [ -f "$d/.env.example" ] || continue
    if [ ! -f "$(live_env "$(basename "$d")")" ]; then
      echo "    --      $(basename "$d")/.env  (copy .env.example to $SYSTEM_TOOLS_CONFIG/$(basename "$d" | sed 's/^local-//')/.env if exported env or defaults are not enough)"
      miss=$((miss + 1))
    fi
  done
  [ "$miss" -eq 0 ] && echo "    none — every .env.example has its .env"

  # Presence is not configuration. A .env copied from the example and never
  # filled in reads as done to the check above, then fails at runtime with a
  # 401 or a DNS error far from the cause — which is exactly how one tool's
  # .env once sat holding all-zero UUIDs.
  #
  # MACHINE_SETUP_PLACEHOLDER_EXPECTED exempts a folder, deliberately, when
  # its .env names things that exist only on another account: on this machine
  # there is nothing real to put there and never will be, so the warning could
  # not be actioned and could not clear. Exempt a folder only when the same
  # two things are true: the placeholders are correct for this machine, and
  # the tool rejects placeholder values at startup, naming the variable, so
  # something fails loudly if they are ever actually used.
  echo
  echo "  .env files still holding placeholder values:"
  ph=0
  for d in "$ROOT"/*/; do
    denv=$(live_env "$(basename "$d")")
    [ -f "$denv" ] || continue
    case " $PLACEHOLDER_EXPECTED " in *" $(basename "$d") "*) continue ;; esac
    n=$(env_placeholders "$denv")
    if [ "$n" -gt 0 ]; then
      tot=$(grep -cE '^[[:space:]]*[A-Za-z_][A-Za-z0-9_]*=' "$denv" 2>/dev/null || true)
      echo "    WARN    $(basename "$d")/.env — $n of ${tot:-?} value(s) still placeholder"
      ph=$((ph + 1))
    fi
  done
  [ "$ph" -eq 0 ] && echo "    none — every .env that exists has real values"

  echo
  if [ "$fails" -gt 0 ]; then
    echo "  $fails hard failure(s)"
    exit 1
  fi
  echo "  no hard failures"
}
