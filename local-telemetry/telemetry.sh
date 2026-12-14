#!/bin/sh
# Local telemetry (sd:12652): an OTel Collector that feeds Phoenix and raw
# OTLP JSON files (traces, metrics and logs). Agents, experiments, the sd
# lane, the host and the plan-window meter export here.
# OTLP on 127.0.0.1:4337 (grpc) / :4338 (http), Phoenix UI on :6016.
# Optional values, such as a second OTLP destination, come from
# $SYSTEM_TOOLS_CONFIG/telemetry/.env — see .env.example.
# Usage: telemetry.sh start|stop|status|update|archive|push|endpoint|mode|tail|test
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"
. "$DIR/../lib/bounded.sh"
# The folder was local-genai-traces until sd:12652: a machine whose config
# is still in <config>/genai-traces/ keeps it there until it moves it.
CONF_TOOL=telemetry
if [ ! -d "$(st_config_dir telemetry)" ] && [ -d "$(st_config_dir genai-traces)" ]; then
  CONF_TOOL=genai-traces
fi
st_source_env "$CONF_TOOL"

# 4317/4318 belong to local-opentelemetry-collector. This service takes the
# next free set so both can run at once.
GENAI_TRACES_GRPC_PORT="${GENAI_TRACES_GRPC_PORT:-4337}"
GENAI_TRACES_HTTP_PORT="${GENAI_TRACES_HTTP_PORT:-4338}"
GENAI_TRACES_UI_PORT="${GENAI_TRACES_UI_PORT:-6016}"
GENAI_TRACES_HEALTH_PORT="${GENAI_TRACES_HEALTH_PORT:-13137}"
# The hub's tailscale serve front for OTLP/HTTP, which satellites export to
# (sd:6945); machine-setup's sd stage adds the route on the hub.
GENAI_TRACES_TAILNET_PORT="${GENAI_TRACES_TAILNET_PORT:-4339}"
# Phoenix deletes traces older than this many days (0 keeps them forever).
# It reads the value only when it creates its default policy, on a new store.
GENAI_TRACES_RETENTION_DAYS="${GENAI_TRACES_RETENTION_DAYS:-14}"
# The containers' memory caps (docker-compose.yml, sd:13548).
GENAI_TRACES_COLLECTOR_MEM="${GENAI_TRACES_COLLECTOR_MEM:-512m}"
GENAI_TRACES_PHOENIX_MEM="${GENAI_TRACES_PHOENIX_MEM:-2g}"
export GENAI_TRACES_GRPC_PORT GENAI_TRACES_HTTP_PORT GENAI_TRACES_UI_PORT GENAI_TRACES_HEALTH_PORT
export GENAI_TRACES_RETENTION_DAYS GENAI_TRACES_COLLECTOR_MEM GENAI_TRACES_PHOENIX_MEM

# What runs on this machine (sd:12651): local, the collector and Phoenix;
# off, nothing; external, the collector alone, sending every signal to
# GENAI_TRACES_OTLP_ENDPOINT. Unset or empty is local.
MODE="${GENAI_TRACES_MODE:-local}"
# Exported for docker-compose.yml: the collector carries it as a label,
# and applied_mode reads the label back.
GENAI_TRACES_MODE="$MODE"
export GENAI_TRACES_MODE

COLLECTOR=local-genai-collector
PHOENIX=local-genai-phoenix

# `start` leaves this marker and `stop` removes it. The containers restart
# with Docker (`restart: unless-stopped`), so a missing container while the
# marker exists is a failure, not a service nobody started.
# Data and records live under HOME, out of the checkout (sd:13544); the
# compose files mount these two, so they are exported.
TELEMETRY_DATA="$HOME/.local/share/system/telemetry"
TELEMETRY_STATE="$HOME/.local/state/system/telemetry"
# One lock for push and the move of state/ (adopt): push holds it shared
# from choosing its state folder to its end, the move holds it alone.
PUSH_GATE="${TELEMETRY_STATE%/*}/.telemetry.push-or-move.lock"
export TELEMETRY_DATA TELEMETRY_STATE
STARTED="$TELEMETRY_STATE/started"

# The folders this service kept its storage/ and state/ in before: this
# one until sd:13544, and the one it ran from before the sd:12652 rename.
# The containers keep writing there until adopt moves both under HOME, so
# every reader of the raw files and the start record reads all three.
OLD="$(cd "$DIR/.." && pwd)/local-genai-traces"

# started_record: the start record that exists, here or in the old folder;
# nothing when neither does.
started_record() {
  for rec in "$STARTED" "$DIR/state/started" "$OLD/state/started"; do
    [ -f "$rec" ] && { echo "$rec"; return 0; }
  done
  return 0
}

# applied_mode: the mode the collector container was created under, read
# off the container, not a record: start, update and a hand-run compose
# all leave the label of what they ran. Nothing when there is no
# collector or Docker does not answer; a collector from before the label
# is local. status and machine-setup compare it with GENAI_TRACES_MODE: a
# changed config is not a running one until start.
MODE_LABEL=local.genai-traces.mode
applied_mode() {
  am=$(docker inspect -f "{{index .Config.Labels \"$MODE_LABEL\"}}" "$COLLECTOR" 2>/dev/null) || return 0
  echo "${am:-local}"
}

# The collector overlay that adds the second OTLP destination. start writes
# it from TRACES_FORWARD_OTLP_ENDPOINT and _HEADERS; it holds the header
# values, so it is the owner's alone and nothing prints it.
FORWARD="$TELEMETRY_STATE/forward.yaml"

compose() {
  docker compose -f "$DIR/docker-compose.yml" "$@"
}

# compose_forward: compose with the override that mounts the overlay.
compose_forward() {
  docker compose -f "$DIR/docker-compose.yml" -f "$DIR/docker-compose.forward.yml" "$@"
}

# Same patterns fluentbit.sh refuses: a copied example forwards nothing.
is_placeholder() {
  case "$1" in
    *change-me*|*changeme*|*CHANGE_ME*|your-*|xxx*|XXX*|*placeholder*) return 0 ;;
  esac
  return 1
}

# plain_value <value>: 0 when the value fits a double-quoted YAML string the
# collector leaves alone: printable, no quote, backslash or `$` (the
# collector expands ${...}). The caller names the variable, never the value.
plain_value() {
  case "$1" in
    ''|*[![:print:]]*|*'"'*|*'\'*|*'$'*) return 1 ;;
  esac
  is_placeholder "$1" && return 1
  return 0
}

refuse() {
  echo "local-telemetry: $1; fix it in $(st_config_file "$CONF_TOOL" .env) or the environment" >&2
  exit 1
}

# render_forward <endpoint name> <endpoint> <headers name> <headers> <how>:
# check the values and write the overlay through a private temporary file,
# so a stopped run leaves the old overlay or the new one. Errors name the
# variable, never its value. <how>: traces adds the destination to traces
# alone, as TRACES_FORWARD_* always did; all adds it to every signal;
# external makes it every signal's only exporter.
render_forward() {
  ep_name=$1 ep=$2 hd_name=$3
  plain_value "$ep" ||
    refuse "$ep_name is a placeholder or holds a quote, backslash, \$ or control character"
  # https://host[:port][/path] only: the collector does not start with an
  # endpoint its exporter cannot parse, and then Phoenix gets nothing too.
  url_shape="$ep_name must be https://host[:port][/path], a host name or IPv4 address"
  case "$ep" in
    https://*) ;;
    *) refuse "$url_shape" ;;
  esac
  url_rest="${ep#https://}"
  hostport="${url_rest%%/*}"
  host="${hostport%%:*}"
  case "$host" in
    ''|*[!A-Za-z0-9.-]*|[.-]*) refuse "$url_shape" ;;
  esac
  case "$hostport" in
    *:*)
      port="${hostport#*:}"
      case "$port" in
        ''|*[!0-9]*|0*) refuse "$url_shape" ;;
      esac
      [ "${#port}" -le 5 ] && [ "$port" -le 65535 ] || refuse "$url_shape"
      ;;
  esac
  case "${url_rest#"$hostport"}" in
    *[!A-Za-z0-9._~/%-]*) refuse "$url_shape" ;;
  esac
  headers=""
  rest=$4
  # name=value pairs separated by commas, as OTEL_EXPORTER_OTLP_HEADERS.
  while [ -n "$rest" ]; do
    pair="${rest%%,*}"
    case "$rest" in *,*) rest="${rest#*,}" ;; *) rest="" ;; esac
    name="${pair%%=*}"
    value="${pair#*=}"
    case "$pair" in
      *=*) ;;
      *) refuse "$hd_name needs name=value pairs separated by commas" ;;
    esac
    case "$name" in
      ''|*[!A-Za-z0-9-]*) refuse "a header name in $hd_name is not letters, digits and dashes" ;;
    esac
    plain_value "$value" ||
      refuse "a header value in $hd_name is empty, a placeholder, or holds a quote, backslash, \$ or control character"
    headers="$headers
      \"$name\": \"$value\""
  done
  [ -n "$headers" ] && headers="headers:$headers" || headers="headers: {}"
  traces="otlp/phoenix, file/raw, otlphttp/forward"
  case "$5" in
    external) traces="otlphttp/forward" metrics="otlphttp/forward" logs="otlphttp/forward" ;;
    all) metrics="file/metrics, otlphttp/forward" logs="file/logs, otlphttp/forward" ;;
    *) metrics="file/metrics" logs="file/logs" ;;
  esac
  # check_up asks for the checks alone: nothing is written.
  [ -z "${CHECK_ONLY:-}" ] || return 0
  mkdir -p "$TELEMETRY_STATE"
  # Docker makes a directory of a bind source that is missing.
  [ -d "$FORWARD" ] && rmdir "$FORWARD"
  rm -f "$FORWARD.tmp"
  (
    umask 077
    cat > "$FORWARD.tmp" <<EOF
# Written by telemetry.sh start from $ep_name; do not edit.
# The OTLP destination for traces, metrics and logs ($5 mode).
exporters:
  otlphttp/forward:
    endpoint: "$ep"
    $headers
    # Its own queue and retries: a slow or failing destination fills and
    # drops from this queue alone, and the other exporters go on.
    sending_queue:
      enabled: true
    retry_on_failure:
      enabled: true
service:
  pipelines:
    traces:
      exporters: [$traces]
    metrics:
      exporters: [$metrics]
    logs:
      exporters: [$logs]
EOF
  )
  mv -f "$FORWARD.tmp" "$FORWARD"
}

# same <gz> <file>: 0 when <gz> is a sound gzip of exactly <file>. Bounded:
# the archive sits on a share that can stop answering.
same() {
  st_step 900 sh -c 'gzip -t -- "$1" && gzip -dc -- "$1" | cmp -s - "$2"' sh "$1" "$2"
}

# archive_one <file> <dest.gz>: gzip <file> to a dot-named partial file
# beside <dest.gz>, check it, rename it into place, then remove <file>. A
# stopped run leaves the source, and at most the partial file, which the next
# run writes over; a <dest.gz> that exists is never written or removed.
archive_one() {
  part="$(dirname "$2")/.$(basename "$2").partial"
  # Bounded, as every step on the share: one that stops answering would
  # otherwise hang the run. 1 is "no such file"; anything else is unknown.
  there=0
  st_bounded 30 test -e "$2" || there=$?
  case "$there" in
    0|1) ;;
    *)
      echo "local-telemetry: FAIL — could not check $2 (exit $there); kept $1"
      return 1
      ;;
  esac
  if [ "$there" -eq 0 ]; then
    # A run stopped after the rename: finish it when the copy matches.
    if same "$2" "$1"; then
      rm -f "$1" || return 1
      return 0
    fi
    echo "local-telemetry: FAIL — $2 exists and differs; kept $1"
    return 1
  fi
  st_step 900 sh -c 'gzip -c -- "$1" > "$2"' sh "$1" "$part" || {
    echo "local-telemetry: FAIL — could not write $part"
    return 1
  }
  same "$part" "$1" || {
    echo "local-telemetry: FAIL — $part does not match $1; kept $1"
    return 1
  }
  st_step 300 mv "$part" "$2" || return 1
  rm -f "$1" || return 1
}

# archive: move each rotated raw file (<signal>-<UTC time>-<reason>.jsonl
# for traces, metrics and logs, never a live <signal>.jsonl) into GENAI_TRACES_ARCHIVE_DIR as <name>.gz.
# Names are the collector's, so they sort by time. Exits 3 when there is
# nothing to do (unset, or the folder missing: an unmounted share), 1 when
# a file failed or the backlog is a fault (below).
#
# archive is the only deleter of rotated files: collector.yaml keeps every
# one (max_backups 0), so a file not yet archived is never lost, it waits
# on the system disk. ARCHIVE_ALARM files waiting (about 2 GB) is a fault
# archive and status report, whatever stops the archive.
ARCHIVE_ALARM=20

# backlog_fault: print why the backlog is a fault and return 0, else 1.
backlog_fault() {
  count=0
  for src in "$TELEMETRY_DATA"/raw/traces-*.jsonl "$TELEMETRY_DATA"/raw/metrics-*.jsonl \
      "$TELEMETRY_DATA"/raw/logs-*.jsonl \
      "$DIR"/storage/raw/traces-*.jsonl "$DIR"/storage/raw/metrics-*.jsonl \
      "$DIR"/storage/raw/logs-*.jsonl "$OLD"/storage/raw/traces-*.jsonl \
      "$OLD"/storage/raw/metrics-*.jsonl "$OLD"/storage/raw/logs-*.jsonl; do
    [ -f "$src" ] && count=$((count + 1))
  done
  if [ "$count" -ge "$ARCHIVE_ALARM" ]; then
    echo "$count rotated files (about $((count * 100)) MB) wait on the system disk; the collector keeps each until archive moves it"
    return 0
  fi
  return 1
}

archive() {
  if [ -z "${GENAI_TRACES_ARCHIVE_DIR:-}" ]; then
    if why=$(backlog_fault); then
      echo "local-telemetry: FAIL — GENAI_TRACES_ARCHIVE_DIR is not set and $why"
      exit 1
    fi
    echo "local-telemetry: SKIP — GENAI_TRACES_ARCHIVE_DIR is not set; set it in $(st_config_file "$CONF_TOOL" .env)"
    exit 3
  fi
  dest="${GENAI_TRACES_ARCHIVE_DIR%/}"
  # Never created here: under an unmounted share it would land on the
  # system disk. A probe that does not answer is a fault, not a skip.
  probe=0
  st_bounded 30 test -d "$dest" || probe=$?
  case "$probe" in
    0) ;;
    1)
      if why=$(backlog_fault); then
        echo "local-telemetry: FAIL — archive folder $dest is missing and $why"
        exit 1
      fi
      echo "local-telemetry: SKIP — archive folder $dest is missing (share not mounted?)"
      exit 3
      ;;
    *)
      echo "local-telemetry: FAIL — could not check archive folder $dest (exit $probe)"
      exit 1
      ;;
  esac
  moved=0
  failed=0
  for src in "$TELEMETRY_DATA"/raw/traces-*.jsonl "$TELEMETRY_DATA"/raw/metrics-*.jsonl \
      "$TELEMETRY_DATA"/raw/logs-*.jsonl \
      "$DIR"/storage/raw/traces-*.jsonl "$DIR"/storage/raw/metrics-*.jsonl \
      "$DIR"/storage/raw/logs-*.jsonl "$OLD"/storage/raw/traces-*.jsonl \
      "$OLD"/storage/raw/metrics-*.jsonl "$OLD"/storage/raw/logs-*.jsonl; do
    [ -f "$src" ] || continue
    if archive_one "$src" "$dest/$(basename "$src").gz"; then
      moved=$((moved + 1))
    else
      failed=$((failed + 1))
    fi
  done
  if [ "$failed" -gt 0 ]; then
    echo "local-telemetry: FAIL — archived $moved, $failed failed and stay where they were"
    exit 1
  fi
  echo "local-telemetry: OK — archived $moved rotated file(s) to $dest"
}

# up: create or update what the mode runs. local: both containers, with a
# second destination when one is set and exactly as before when not:
# TRACES_FORWARD_OTLP_ENDPOINT takes traces alone, as it always did, and
# GENAI_TRACES_OTLP_ENDPOINT, a name a config sets on purpose, every
# signal; both at once is refused. external: the collector alone, then Phoenix goes;
# a rerun after a stop between the two finishes it. The collector is
# recreated every time: compose sees no change inside the bind-mounted
# collector.yaml or the overlay, and would keep the old config running.
# check_up: every refusal up makes, with nothing written or stopped. start
# and update run it before adopt, so a bad config leaves the running
# collector and its files where they were.
check_up() {
  if [ "$MODE" = off ]; then
    refuse "GENAI_TRACES_MODE is off: nothing runs on this machine (set local or external to run it; stop removes containers left running)"
  fi
  if [ "$MODE" = external ]; then
    [ -n "${GENAI_TRACES_OTLP_ENDPOINT:-}" ] ||
      refuse "GENAI_TRACES_MODE is external and GENAI_TRACES_OTLP_ENDPOINT is not set"
    (CHECK_ONLY=1 render_forward GENAI_TRACES_OTLP_ENDPOINT "$GENAI_TRACES_OTLP_ENDPOINT" \
      GENAI_TRACES_OTLP_HEADERS "${GENAI_TRACES_OTLP_HEADERS:-}" external)
  elif [ -n "${TRACES_FORWARD_OTLP_ENDPOINT:-}" ] && [ -n "${GENAI_TRACES_OTLP_ENDPOINT:-}" ]; then
    refuse "set TRACES_FORWARD_OTLP_ENDPOINT (traces) or GENAI_TRACES_OTLP_ENDPOINT (every signal), not both"
  elif [ -n "${GENAI_TRACES_OTLP_ENDPOINT:-}" ]; then
    (CHECK_ONLY=1 render_forward GENAI_TRACES_OTLP_ENDPOINT "$GENAI_TRACES_OTLP_ENDPOINT" \
      GENAI_TRACES_OTLP_HEADERS "${GENAI_TRACES_OTLP_HEADERS:-}" all)
  elif [ -n "${TRACES_FORWARD_OTLP_ENDPOINT:-}" ]; then
    (CHECK_ONLY=1 render_forward TRACES_FORWARD_OTLP_ENDPOINT "$TRACES_FORWARD_OTLP_ENDPOINT" \
      TRACES_FORWARD_OTLP_HEADERS "${TRACES_FORWARD_OTLP_HEADERS:-}" traces)
  fi
}

up() {
  check_up
  if [ "$MODE" = external ]; then
    render_forward GENAI_TRACES_OTLP_ENDPOINT "$GENAI_TRACES_OTLP_ENDPOINT" \
      GENAI_TRACES_OTLP_HEADERS "${GENAI_TRACES_OTLP_HEADERS:-}" external
    compose_forward up -d --force-recreate --no-deps collector
    compose_forward rm -s -f phoenix
  elif [ -n "${TRACES_FORWARD_OTLP_ENDPOINT:-}" ] && [ -n "${GENAI_TRACES_OTLP_ENDPOINT:-}" ]; then
    refuse "set TRACES_FORWARD_OTLP_ENDPOINT (traces) or GENAI_TRACES_OTLP_ENDPOINT (every signal), not both"
  elif [ -n "${GENAI_TRACES_OTLP_ENDPOINT:-}" ]; then
    render_forward GENAI_TRACES_OTLP_ENDPOINT "$GENAI_TRACES_OTLP_ENDPOINT" \
      GENAI_TRACES_OTLP_HEADERS "${GENAI_TRACES_OTLP_HEADERS:-}" all
    compose_forward up -d
    compose_forward up -d --force-recreate --no-deps collector
  elif [ -n "${TRACES_FORWARD_OTLP_ENDPOINT:-}" ]; then
    render_forward TRACES_FORWARD_OTLP_ENDPOINT "$TRACES_FORWARD_OTLP_ENDPOINT" \
      TRACES_FORWARD_OTLP_HEADERS "${TRACES_FORWARD_OTLP_HEADERS:-}" traces
    compose_forward up -d
    compose_forward up -d --force-recreate --no-deps collector
  else
    compose up -d
    compose up -d --force-recreate --no-deps collector
    # Removed only once the collector runs without it: a container still
    # mounting a missing file would get a directory from Docker on restart.
    rm -f "$FORWARD"
  fi
}


# old_entries: print each data or record entry left in a legacy folder
# (this one, or ../local-genai-traces), one per line; nothing when none is.
old_entries() {
  for root in "$DIR" "$OLD"; do
    for sub in storage/raw storage/phoenix state; do
      [ -L "$root/$sub" ] && continue
      for e in "$root/$sub"/* "$root/$sub"/.[!.]* "$root/$sub"/..?*; do
        [ -e "$e" ] || [ -L "$e" ] || continue
        [ "${e##*/}" = .gitkeep ] && continue
        printf '%s\n' "$e"
      done
    done
  done
}

# hold_push_lock FD PATH: take the push lock open on FD, 60 s at most,
# or exit 1 with nothing stopped or moved.
hold_push_lock() {
  perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", $ARGV[0]) or exit 2; $SIG{ALRM} = sub { exit 1 }; alarm 60; flock($fh, LOCK_EX) or exit 1; exit 0' "$1" || {
    echo "local-telemetry: a push still holds $2 after 60 s; run start again; nothing stopped or moved" >&2
    exit 1
  }
}

# adopt: move what old_entries names under HOME, once. The containers stop
# first (the compose project and container names did not change), so
# Phoenix's store is not moved while it writes. lib/runtime_move.py renames
# each entry on the same disk, so a stopped run leaves each entry in one
# place and the next start or update moves the rest; an entry in both
# places is refused, never merged or written over, and nothing starts.
adopt() {
  [ -n "$(old_entries)" ] || return 0
  # Data pairs refuse an entry in both. State holds records alone (the
  # start record, push.lock, the push cursor): a checkout rolled back to
  # older code makes them again, a push its lock and a fresh cursor. Of
  # one in both the newer stays and the older is parked (--newer), so a
  # rollback never stops start (sd:13544 review).
  set --
  for root in "$OLD" "$DIR"; do
    set -- "$@" "$root/storage/raw" "$TELEMETRY_DATA/raw" \
      "$root/storage/phoenix" "$TELEMETRY_DATA/phoenix"
  done
  # Every refusal comes before the containers stop: a checkout that moved
  # back let older code start a store here again, or took the helper with
  # it, and a refusal after `down` left nothing running.
  if [ ! -f "$DIR/../lib/runtime_move.py" ]; then
    echo "local-telemetry: $DIR/../lib/runtime_move.py is missing, so storage/ and state/ cannot move; nothing stopped" >&2
    exit 1
  fi
  # A push holds push.lock in this state/ and writes its cursor there as
  # it ends: moved from under it, the cursor lands in both places or the
  # events go again. Take the lock first (60 s at most) and hold it on
  # fd 9 through the move; a push meanwhile skips.
  # PUSH_GATE first: a push chooses its state folder under it (shared),
  # so none chooses the checkout's and writes there after the move.
  mkdir -p "${PUSH_GATE%/*}"
  exec 7>>"$PUSH_GATE"
  perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", 7) or exit 2; $SIG{ALRM} = sub { exit 1 }; alarm 60; flock($fh, LOCK_EX) or exit 1; exit 0' || {
    echo "local-telemetry: a push still runs after 60 s ($PUSH_GATE); run start again; nothing stopped or moved" >&2
    exit 1
  }
  # push.lock too, in each legacy state/ a push may have chosen (fd 9
  # here, fd 8 in ../local-genai-traces): a push of older code takes only
  # that one.
  if [ -f "$DIR/state/push.lock" ] && [ ! -L "$DIR/state" ]; then
    exec 9>>"$DIR/state/push.lock"
    hold_push_lock 9 "$DIR/state/push.lock"
  fi
  if [ -f "$OLD/state/push.lock" ] && [ ! -L "$OLD/state" ]; then
    exec 8>>"$OLD/state/push.lock"
    hold_push_lock 8 "$OLD/state/push.lock"
  fi
  if ! python3 -I "$DIR/../lib/runtime_move.py" --check "$@"; then
    echo "local-telemetry: settle what is in both, then run start; nothing stopped or moved" >&2
    exit 1
  fi
  if ! compose down; then
    echo "local-telemetry: could not stop the containers to move storage/ and state/ under $HOME/.local; nothing moved (is Docker up?)" >&2
    exit 1
  fi
  if ! python3 -I "$DIR/../lib/runtime_move.py" "$@" ||
      ! python3 -I "$DIR/../lib/runtime_move.py" --newer \
        "$OLD/state" "$TELEMETRY_STATE" "$DIR/state" "$TELEMETRY_STATE"; then
    echo "local-telemetry: settle what is in both, then run start" >&2
    exit 1
  fi
  exec 9>&- 8>&- 7>&-
  echo "local-telemetry: moved storage/ and state/ to $TELEMETRY_DATA and $TELEMETRY_STATE"
}

running() {
  [ -n "$(docker ps -q -f "name=^$1\$" 2>/dev/null)" ]
}

# probe NAME URL: 0 on a complete 2xx answer, else 1 with the reason on stdout.
probe() {
  rc=0
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 "$2" 2>/dev/null) || rc=$?
  case "$rc:$code" in
    0:2??) return 0 ;;
    *:|*:000) echo "$1 at $2 is not answering" ;;
    0:*) echo "$1 at $2 answered HTTP $code" ;;
    *) echo "$1 at $2 answered HTTP $code but did not complete (curl exit $rc)" ;;
  esac
  return 1
}

# exported: 0 when the collector logged no failed export in the last 15
# minutes, else 1 with the reason on stdout. In external mode its only
# exporter is the destination, so a failure there is a failed export.
exported() {
  logs=$(docker logs --since 15m "$COLLECTOR" 2>&1) || {
    echo "could not read the $COLLECTOR log (is Docker up?)"
    return 1
  }
  failed=$(printf '%s\n' "$logs" | grep -c 'Exporting failed') || :
  [ "${failed:-0}" -eq 0 ] && return 0
  echo "$failed failed export(s) to GENAI_TRACES_OTLP_ENDPOINT in 15 minutes; see: docker logs $COLLECTOR"
  return 1
}

# An unknown mode: every verb that acts on it refuses, before it acts.
case "$MODE" in
  local|off|external) ;;
  *)
    case "$1" in
      start|update|status|push|endpoint|mode)
        echo "local-telemetry: GENAI_TRACES_MODE must be local, off or external; fix it in $(st_config_file "$CONF_TOOL" .env) or the environment" >&2
        exit 1
        ;;
    esac
    ;;
esac

case "$1" in
  start)
    check_up
    mkdir -p "$TELEMETRY_DATA/raw" "$TELEMETRY_DATA/phoenix" "$TELEMETRY_STATE"
    adopt
    up
    date '+%Y-%m-%dT%H:%M:%S%z' > "$STARTED"
    ;;
  stop)
    # Keep the record when the containers may still be there: with
    # restart unless-stopped they come back with Docker, and a cleared
    # marker would let status call them "never started".
    if ! compose down; then
      echo "local-telemetry: stop failed; the containers may still run (is Docker up?)" >&2
      exit 1
    fi
    rm -f "$STARTED" "$DIR/state/started" "$OLD/state/started"
    ;;
  status)
    # Exit 3 means nothing to check: never started here. 1 means started and
    # now gone or failing. local-health-check reads these codes.
    # First, whatever runs: the collector deletes no rotated file, and one
    # archive does not move (not set, the job not installed, or failing)
    # stays on the system disk after a stop too.
    if why=$(backlog_fault); then
      echo "local-telemetry: FAIL — archive behind: $why"
      exit 1
    fi
    if [ "$MODE" = off ]; then
      left=""
      running "$COLLECTOR" && left="$left $COLLECTOR"
      running "$PHOENIX" && left="$left $PHOENIX"
      if [ -n "$left" ]; then
        echo "local-telemetry: FAIL — GENAI_TRACES_MODE is off and still running:$left; run stop"
        exit 1
      fi
      echo "local-telemetry: SKIP — GENAI_TRACES_MODE is off on this machine"
      exit 3
    fi
    # A config changed since the collector was created: what runs is
    # the old mode's, whatever the record says.
    have=$(applied_mode)
    if [ -n "$have" ] && [ "$have" != "$MODE" ]; then
      echo "local-telemetry: FAIL — runs mode $have, GENAI_TRACES_MODE is $MODE; run start to apply it"
      exit 1
    fi
    want=" $COLLECTOR"
    [ "$MODE" = local ] && want="$want $PHOENIX"
    missing=""
    running "$COLLECTOR" || missing="$missing $COLLECTOR"
    if [ "$MODE" = local ]; then
      running "$PHOENIX" || missing="$missing $PHOENIX"
    fi
    if [ -n "$missing" ]; then
      rec=$(started_record)
      if [ -n "$rec" ]; then
        echo "local-telemetry: FAIL — started $(cat "$rec") and not running:$missing"
        echo "  check Docker is up, then run start again, or stop to clear this"
        exit 1
      fi
      if [ "$missing" = "$want" ]; then
        echo "local-telemetry: SKIP — not started on this machine"
        exit 3
      fi
      echo "local-telemetry: FAIL — partly running; not running:$missing"
      exit 1
    fi
    if ! why=$(probe collector "http://127.0.0.1:$GENAI_TRACES_HEALTH_PORT/"); then
      echo "local-telemetry: FAIL — $why"
      exit 1
    fi
    if [ "$MODE" = external ]; then
      if ! why=$(exported); then
        echo "local-telemetry: FAIL — $why"
        exit 1
      fi
      echo "local-telemetry: OK — OTLP on $GENAI_TRACES_GRPC_PORT/$GENAI_TRACES_HTTP_PORT, sent to GENAI_TRACES_OTLP_ENDPOINT"
      exit 0
    fi
    if ! why=$(probe phoenix "http://127.0.0.1:$GENAI_TRACES_UI_PORT/healthz"); then
      echo "local-telemetry: FAIL — $why"
      exit 1
    fi
    echo "local-telemetry: OK — OTLP on $GENAI_TRACES_GRPC_PORT/$GENAI_TRACES_HTTP_PORT, Phoenix on $GENAI_TRACES_UI_PORT"
    ;;
  update)
    # Pull, not `docker rmi`: local-opentelemetry-collector runs the same
    # collector image, so deleting it by ID fails or breaks that service.
    # A started service is recreated on the new images; the record stays.
    if [ "$MODE" = off ]; then
      echo "local-telemetry: SKIP — GENAI_TRACES_MODE is off; nothing to update"
      exit 0
    fi
    if ! compose pull; then
      echo "local-telemetry: update failed; pull did not complete (is Docker up?)" >&2
      exit 1
    fi
    if [ -n "$(started_record)" ]; then
      check_up
    fi
    mkdir -p "$TELEMETRY_DATA/raw" "$TELEMETRY_DATA/phoenix" "$TELEMETRY_STATE"
    adopt
    if [ -f "$STARTED" ]; then
      up
    fi
    ;;
  archive)
    archive
    ;;
  push)
    # Host, sd lane and plan-window readings as OTLP metrics (push.py).
    if [ "$MODE" = off ]; then
      echo "local-telemetry: SKIP — GENAI_TRACES_MODE is off; nothing to send to"
      exit 3
    fi
    # push writes its cursor and lock in a legacy state/ while that holds
    # anything, this folder's or ../local-genai-traces' as adopt reads
    # them: a fresh cursor under HOME would send every event again, and a
    # lock there would be a file in both, which adopt refuses at every
    # start (sd:13544 review). start or update moves it all. With both
    # holding files, this folder's wins: pushes before sd:13544 wrote it.
    # The choice and the run share PUSH_GATE with the move (adopt), which
    # holds it alone: a start between the two would leave this push a
    # fresh cursor in the checkout, and every event would go again.
    mkdir -p "${PUSH_GATE%/*}"
    exec 7>>"$PUSH_GATE"
    perl -e 'use Fcntl ":flock"; open(my $fh, ">&=", 7) or exit 2; flock($fh, LOCK_SH|LOCK_NB) or exit 1; exit 0' || {
      echo "local-telemetry: SKIP — start moves state/ now; the next push sends"
      exit 0
    }
    # A legacy state/ loses to a HOME cursor it lacks or holds older: a
    # rolled-back push that failed left push.lock alone there, and every
    # acknowledged event would go again (sd:13917).
    pstate="$TELEMETRY_STATE"
    home_cursor="$TELEMETRY_STATE/push-cursor.json"
    for d in "$OLD/state" "$DIR/state"; do
      [ -d "$d" ] && [ ! -L "$d" ] || continue
      if [ -f "$home_cursor" ] && { [ ! -f "$d/push-cursor.json" ] ||
          [ "$d/push-cursor.json" -ot "$home_cursor" ]; }; then
        continue
      fi
      for e in "$d"/* "$d"/.[!.]* "$d"/..?*; do
        { [ -e "$e" ] || [ -L "$e" ]; } && [ "${e##*/}" != .gitkeep ] && pstate="$d"
      done
    done
    exec "${PYTHON:-python3}" -I "$DIR/push.py" \
      --endpoint "http://127.0.0.1:$GENAI_TRACES_HTTP_PORT" --state "$pstate"
    ;;
  endpoint)
    # The standard OTel SDK pair an experiment exports to send traces here:
    # an endpoint and the protocol it speaks. grpc by default; `http` for
    # OTLP/HTTP, `docker` for a container reaching the host.
    case "${2:-grpc}" in
      grpc) url="http://127.0.0.1:$GENAI_TRACES_GRPC_PORT"; proto=grpc ;;
      http) url="http://127.0.0.1:$GENAI_TRACES_HTTP_PORT"; proto=http/protobuf ;;
      docker) url="http://host.docker.internal:$GENAI_TRACES_GRPC_PORT"; proto=grpc ;;
      tailnet)
        # A satellite's: the hub its hub.json names, never a tracked file.
        # A bare name takes the tailnet's MagicDNS suffix, since the HTTPS
        # certificate names the full one.
        hub=$(python3 -c 'import json, subprocess, sys
hub = json.load(open(sys.argv[1]))["hub"].strip().rstrip(".")
if "." not in hub:
    out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=10, check=True)
    hub += "." + json.loads(out.stdout)["MagicDNSSuffix"].strip(".")
print(hub)' "$HOME/.config/sd/hub.json" 2>/dev/null) || hub=
        if [ -z "$hub" ]; then
          echo "local-telemetry: no hub name: $HOME/.config/sd/hub.json is missing or unreadable, or tailscale gave no MagicDNS suffix for its bare name" >&2
          exit 1
        fi
        url="https://$hub:$GENAI_TRACES_TAILNET_PORT"; proto=http/protobuf ;;
      *)
        echo "usage: $(basename "$0") endpoint [grpc|http|docker|tailnet]" >&2
        exit 1
        ;;
    esac
    # Off prints nothing, so a client that reads this sends nothing.
    if [ "$MODE" = off ]; then
      echo "local-telemetry: GENAI_TRACES_MODE is off; no endpoint" >&2
      exit 0
    fi
    echo "OTEL_EXPORTER_OTLP_ENDPOINT=$url"
    echo "OTEL_EXPORTER_OTLP_PROTOCOL=$proto"
    [ "$MODE" = external ] || echo "PHOENIX_UI=http://127.0.0.1:$GENAI_TRACES_UI_PORT"
    ;;
  mode)
    case "${2:-}" in
      '') echo "$MODE" ;;
      --applied) applied_mode ;;
      *) echo "usage: $(basename "$0") mode [--applied]" >&2; exit 1 ;;
    esac
    ;;
  tail)
    live="$TELEMETRY_DATA/raw/traces.jsonl"
    for f in "$DIR/storage/raw/traces.jsonl" "$OLD/storage/raw/traces.jsonl"; do
      [ ! -e "$live" ] && [ -e "$f" ] && live="$f"
    done
    exec tail -n "${2:-5}" -F "$live"
    ;;
  test)
    shift
    # The suite reads the pinned pack (sd:11317): a hand run goes to make test.
    [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" telemetry "$@"
    export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: telemetry.sh start|stop|status|update|archive|push|endpoint|mode|tail|test

  start        run what GENAI_TRACES_MODE names (docker compose, restart
               unless-stopped, so they come back with Docker) and record
               that they were started (~/.local/state/system/telemetry/
               started). local: the
               collector and Phoenix; the collector also sends traces to
               TRACES_FORWARD_OTLP_ENDPOINT, or traces, metrics and logs
               to GENAI_TRACES_OTLP_ENDPOINT, when one is set. external: the collector
               alone, sending everything to GENAI_TRACES_OTLP_ENDPOINT.
               off: refuses; nothing runs. start and update first move
               the storage/ and state/ that this folder or
               ../local-genai-traces kept to ~/.local/share/system/
               telemetry and ~/.local/state/system/telemetry, the
               containers stopped, once
  stop         stop and remove both containers, and clear that record
  status       report whether the mode's containers are up, the collector
               health check answers, and Phoenix /healthz answers with HTTP
               2xx (local) or the collector logged no failed export in 15
               minutes (external).
               Exits 0 healthy, 3 when there is nothing to check (never
               started, or mode off), 1 when started and since gone or
               failing, containers run in mode off, or
               when 20 rotated files wait unarchived on the system disk —
               local-health-check reads these codes.
  update       pull the latest images, and recreate the containers on them
               when the service was started; Phoenix data survives
               (start and update always recreate the collector, so it
               reads the current collector.yaml)
  archive      move each rotated raw file (raw/traces-*.jsonl,
               metrics-*.jsonl, logs-*.jsonl; never a live one) into GENAI_TRACES_ARCHIVE_DIR,
               gzipped and checked; the only deleter of rotated files, it
               deletes nothing there. Exits 0 done, 3 nothing to do (unset,
               or the folder missing: share not mounted), 1 when a file
               could not be archived, or when 20 wait with the folder
               unset or missing
  push         send this machine's load, memory and disk free, and on the
               hub the sd lane's build durations, review rounds, cost,
               lane and gate waits and the agent-meter plan windows, as
               OTLP metrics to the collector (push.py; a cron job runs it).
               Exits 0 sent, 3 in mode off, 1 when the collector did not
               take them or a source failed
  endpoint [grpc|http|docker|tailnet]
               print OTEL_EXPORTER_OTLP_ENDPOINT and _PROTOCOL for an
               experiment (grpc by default), and the Phoenix URL;
               tailnet is a satellite's: the hub its ~/.config/sd/hub.json
               names, over the hub's tailscale serve route; prints
               nothing in mode off, and no Phoenix URL in mode external
  mode [--applied]
               print the mode: local, off or external; --applied, the one
               the collector container runs (nothing without one)
  tail [n]     follow the raw OTLP JSON file (raw/traces.jsonl)
  test         run this folder's tests

environment: GENAI_TRACES_GRPC_PORT (4337), GENAI_TRACES_HTTP_PORT (4338),
             GENAI_TRACES_UI_PORT (6016), GENAI_TRACES_HEALTH_PORT (13137),
             GENAI_TRACES_TAILNET_PORT (4339; the hub's tailscale serve
             HTTPS port to the OTLP HTTP one),
             GENAI_TRACES_RETENTION_DAYS (14; Phoenix reads it on a new store),
             GENAI_TRACES_COLLECTOR_MEM (512m), GENAI_TRACES_PHOENIX_MEM (2g)

config:      <config>/telemetry/.env (else <config>/genai-traces/.env, its
             name before sd:12652), or the environment; see .env.example
  GENAI_TRACES_MODE             local (default), off or external
  GENAI_TRACES_OTLP_ENDPOINT    https:// base URL of an OTLP/HTTP destination
                                for traces, metrics and logs: external's
                                only one, or local's second
  GENAI_TRACES_OTLP_HEADERS     name=value pairs for it, as below
  TRACES_FORWARD_OTLP_ENDPOINT  local: https:// base URL of a second
                                OTLP/HTTP destination for traces alone;
                                the collector adds /v1/traces.
                                Unset sends nothing anywhere but Phoenix.
  GENAI_TRACES_ARCHIVE_DIR      the permanent home of the raw traces, for
                                archive; it must exist, archive never makes it
  TRACES_FORWARD_OTLP_HEADERS   name=value pairs, comma-separated, sent with
                                each export (e.g. the destination's key)
                                start, or update, applies a change
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") start|stop|status|update|archive|push|endpoint|mode|tail|test" >&2
    exit 1
    ;;
esac
