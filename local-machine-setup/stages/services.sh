# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the services stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Container names for a local-* service folder, space-separated. Most run one
# container named for the folder suffix; these do not. stage_services and
# cmd_candidates must agree on the answer, so there is one copy of the mapping
# rather than two that drift apart.
container_for() {
  case "$1" in
    local-milvus)                  echo zilliz ;;
    local-opentelemetry-collector) echo local-opentelemetry-collector ;;
    local-graphiti-mcp)            echo local-graphiti-mcp-graphiti-falkordb-1 ;;
    # Its GENAI_TRACES_MODE picks them (sd:12651): off runs none. A mode
    # it refuses keeps both, so the stage's start shows the refusal.
    local-telemetry|local-genai-traces)
      case "$(sh "$ROOT/local-telemetry/telemetry.sh" mode 2>/dev/null </dev/null)" in
        off) ;;
        external) echo local-genai-collector ;;
        *) echo local-genai-collector local-genai-phoenix ;;
      esac ;;
    *)                             echo "${1#local-}" ;;
  esac
}

# Whether service $1 runs: every one of its containers is in $2, the running
# names one per line. One stopped container of several is a stopped service
# (sd:2852). A service that runs nothing here is not running.
service_running() {
  [ -n "$(container_for "$1")" ] || return 1
  for sr_name in $(container_for "$1"); do
    printf '%s\n' "$2" | grep -qx "$sr_name" || return 1
  done
}

# service_drift SVC RUNNING: for a service whose config can change what
# runs, `<verb> <why>` when its containers run other than the config says
# (the verb fixes it), else nothing. genai-traces (sd:12651): a mode set
# and not yet applied, or containers left running in mode off; RUNNING is
# the running names, one per line. A tool that does not answer is no
# drift: its own start or status reports that.
service_drift() {
  case "$1" in local-telemetry|local-genai-traces) ;; *) return 0 ;; esac
  sdr_tool="$ROOT/local-telemetry/telemetry.sh"
  sdr_want=$(sh "$sdr_tool" mode 2>/dev/null </dev/null) || return 0
  sdr_have=$(sh "$sdr_tool" mode --applied 2>/dev/null </dev/null) || return 0
  if [ "$sdr_want" = off ]; then
    if [ -n "$sdr_have" ] ||
        printf '%s\n' "$2" | grep -qxE 'local-genai-(collector|phoenix)'; then
      echo "stop runs while GENAI_TRACES_MODE is off"
    fi
  elif [ -n "$sdr_have" ] && [ "$sdr_have" != "$sdr_want" ]; then
    echo "start runs mode $sdr_have, GENAI_TRACES_MODE is $sdr_want"
  fi
}

# A .service line is a docker service folder, or `<folder> install` for a
# tool that installs rather than runs a container (local-trellis, sd:9000):
# the stage reads that folder's `status` and --apply runs its `install`.
docker_services() {
  manifest service | awk 'NF == 1'
}

install_services() {
  manifest service | awk 'NF == 2 && $2 == "install" { print $1 }'
}

# One install tool: its status lines as they are, since each carries the
# word the drift count reads; exit 3 or 1 then runs `install`. Any other
# exit is a failed probe, which proves nothing, so nothing installs.
service_tool() {
  stt_entry="$ROOT/$1/${1#local-}.sh"
  if [ ! -x "$stt_entry" ]; then
    echo "  SKIP    $1 (no entrypoint at $1/${1#local-}.sh)"
    return 0
  fi
  stt_rc=0
  stt_out=$(bound_step 120 "$stt_entry" status 2>&1) || stt_rc=$?
  case "$stt_rc" in
    0) echo "  ok      $1 installed"; return 0 ;;
    1|3)
      [ -z "$stt_out" ] || printf '%s\n' "$stt_out" | sed 's/^/  /'
      printf '%s\n' "$stt_out" | grep -qE 'DIFFERS|MISSING|FAILED' ||
        echo "  DIFFERS $1 status exited $stt_rc"
      run "$stt_entry" install ;;
    *)
      [ -z "$stt_out" ] || printf '%s\n' "$stt_out" | sed 's/^/    /'
      echo "  FAILED  $1 status exited $stt_rc" ;;
  esac
}

stage_services() {
  echo "== services"
  manifest service | awk 'NF > 1 && !(NF == 2 && $2 == "install")' | while read -r odd; do
    echo "  SKIP    $odd (only 'install' may follow the folder)"
  done
  for tool in $(install_services); do
    service_tool "$tool"
  done
  svcs=$(docker_services)
  if [ -z "$svcs" ]; then
    [ -n "$(manifest service)" ] || echo "  no services in this profile"
    return 0
  fi
  command -v docker >/dev/null 2>&1 || { echo "  docker MISSING"; return 0; }
  # A daemon that is down lists nothing, as before; it must not end the
  # run under set -e, or no later stage runs.
  svc_running=$(docker ps --format '{{.Names}}' 2>/dev/null) || svc_running=""
  echo "$svcs" | while read -r svc; do
    name=$(echo "$svc" | sed 's/^local-//')
    entry="$ROOT/$svc/$name.sh"
    svc_drift=""
    [ ! -x "$entry" ] || svc_drift=$(service_drift "$svc" "$svc_running")
    if [ ! -x "$entry" ]; then
      echo "  SKIP    $svc (no entrypoint at $svc/$name.sh)"
    elif [ -n "$svc_drift" ]; then
      echo "  DIFFERS $svc ${svc_drift#* }"
      run "$entry" "${svc_drift%% *}"
    elif [ -z "$(container_for "$svc")" ]; then
      echo "  ok      $svc off on this machine"
    elif service_running "$svc" "$svc_running"; then
      echo "  ok      $svc running"
    else
      echo "  MISSING $svc — not running"
      run "$entry" start
    fi
  done
}

# ----------------------------------------------------------------- verbs ----
