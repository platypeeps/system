# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the candidates verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Is this local-* folder a startable docker service? Decided from the file,
# not from a list kept here: an entrypoint with a `start)` arm that mentions
# docker. A list would go stale the first time a folder is added.
#
# Comments are stripped before the docker test, and that is not a nicety:
# one wrapper ran `brew services start nginx` and kept a `docker run -p
# 8083:80` line commented underneath. Reading comments called it a docker
# service on a port it does not publish, and invented a conflict with
# google_workspace_mcp that does not exist.
uncommented() { sed 's/#.*//' "$1"; }

is_docker_service() {
  cand_entry="$ROOT/$1/${1#local-}.sh"
  [ -x "$cand_entry" ] || return 1
  uncommented "$cand_entry" | grep -qE '^[[:space:]]*start\)' || return 1
  uncommented "$cand_entry" | grep -q docker
}

# The default of every overridable port variable: `PORT="${QDRANT_PORT:-6337}"`
# and compose's `"${GRAPHITI_UI_PORT:-3004}:3000"` both hide the literal inside
# the ${...:-N} default, so a `-p` scan alone now reports nothing for the
# services that gained an override.
port_defaults() { # reads stdin
  grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*PORT[A-Za-z0-9_]*:-[0-9]+\}' 2>/dev/null |
    sed -E 's/^\$\{([A-Za-z0-9_]+):-([0-9]+)\}$/\1 \2/' |
    while read -r cand_var cand_def; do
      # An exported override wins here exactly as it would when the script
      # runs, so BUSY reports the port the container would really try to bind
      # rather than the committed default. The variable name comes out of a
      # [A-Za-z0-9_]+ capture, so the eval has nothing to inject.
      eval "cand_val=\${$cand_var:-}"
      if [ -n "$cand_val" ]; then echo "$cand_val"; else echo "$cand_def"; fi
    done || :
}

# Host ports a service folder publishes: overridable defaults plus whatever is
# still written literally on a `docker run -p` flag or in a compose ports list.
# Read out of the files on every run for the same reason the folder list is —
# the port table in README.md is documentation, not a source.
service_ports() {
  cand_svc="$1"
  cand_entry="$ROOT/$cand_svc/${cand_svc#local-}.sh"
  {
    if [ -f "$cand_entry" ]; then
      uncommented "$cand_entry" | port_defaults
      # "-p 6379:6379" and "-p 127.0.0.1:4317:4317" both put the HOST port
      # second-to-last, which is what $(NF-1) picks out.
      uncommented "$cand_entry" | grep -oE -- '-p[[:space:]]+[0-9.:]+' 2>/dev/null |
        sed -E 's/^-p[[:space:]]+//' | awk -F: 'NF>=2 {print $(NF-1)}' || :
    fi
    for cand_yml in "$ROOT/$cand_svc"/docker-compose.y*ml "$ROOT/$cand_svc"/compose.y*ml; do
      [ -f "$cand_yml" ] || continue
      port_defaults < "$cand_yml"
      grep -oE '^[[:space:]]*-[[:space:]]*"?[0-9]+:[0-9]+' "$cand_yml" 2>/dev/null |
        grep -oE '[0-9]+:' | tr -d ':' || :
    done
  } | grep -E '^[0-9]+$' | sort -un | tr '\n' ' '
}

# Every TCP listener this user can see, from one lsof, reduced to lines a
# caller can look any number of ports up in:
#   LISTEN <port> <command> (pid N)   the first holder lsof lists for the port
#   HIDDEN <port>                     netstat lists a listener lsof did not name
#   ABSENT CLEAR|UNKNOWN              what a port with no other line means
# Preserve uncertainty: an unavailable lsof is not evidence that a port is free,
# so ABSENT is CLEAR only when lsof ran cleanly — exit 0 with rows it could
# read, or exit 1 with no output — and netstat's table was read, and UNKNOWN
# on anything else.
#
# Only stdout is parsed. Merging stderr in (2>&1) put this machine's
# "lsof: WARNING: can't stat() apfs file system …" line, from a Carbon Copy
# Cloner snapshot mount, where the header belongs, and turned every answer
# into UNKNOWN (sd:756). -w silences lsof's warnings, which are about naming
# files on a mount, not about the socket table; whatever still reaches stderr
# under -w is an error. An error keeps the listeners lsof did show, and clears
# no port.
#
# lsof run as this user does not show another user's sockets, and says
# nothing about leaving them out: launchd's 22 and 445 and tailscaled's 443
# and 8443 are root's, and lsof exits 1 for them as for a free port. netstat
# lists every socket without owners, in about 6 ms, so a LISTEN port there
# that lsof did not name is HIDDEN — occupied, holder unknown — never CLEAR.
# A netstat that is missing, fails, or prints a table other than macOS's
# (Linux's net-tools reads -p as "show PIDs" and prints a different header)
# clears no port.
#
# One scan, not one lsof per port. A query for one port costs what the full
# scan costs, 0.36-0.48 s on this machine, and a 27-port table spent 10-34 s
# running them (sd:756). A port looked up in the full list names the holder a
# per-port query names, because lsof lists rows in PID order either way. The
# one difference is a row this cannot read: it clears no port in the table,
# where a per-port query would have lost only the port on that row.
tcp_listeners() {
  # netstat's table comes first, closed by a "netstat-exit <code>" line.
  # lsof's stdout then goes straight to awk on fd 3; the substitution holds
  # stderr alone.
  { if cand_net=$(netstat -an -p tcp 2>/dev/null); then
      cand_net_code=0
    else
      cand_net_code=$?
    fi
    printf '%s\nnetstat-exit %s\n' "$cand_net" "$cand_net_code"
    if cand_scan_err=$(lsof -w -nP -iTCP -sTCP:LISTEN 2>&1 >&3 3>&-); then
      cand_scan_code=0
    else
      cand_scan_code=$?
    fi
    printf '%s %s\n' "$cand_scan_code" "${cand_scan_err:+stderr}"
  } 3>&1 | awk '
    # A macOS netstat row ends in its state and names the local address as
    # <address>.<port>: "*.445", "::1.8021", "192.0.2.10.8443".
    function netstat_row(   port) {
      if ($1 == "Proto" && $NF == "(state)") { net_header = 1; return }
      if ($NF != "LISTEN") return
      port = $4; sub(/.*\./, "", port)
      if (!net_header || port !~ /^[0-9]+$/) { net_odd = 1; return }
      listening[port] = 1
    }
    # lsof: the last line is "<exit code> [stderr]"; hold each line back one
    # read so it never parses as a row.
    function row(line,   f, n, port) {
      n = split(line, f, " ")
      if (lines++ == 0) { header = (f[1] == "COMMAND" && f[2] == "PID"); return }
      port = f[n - 1]; sub(/.*:/, "", port)
      if (f[2] !~ /^[0-9]+$/ || f[n] != "(LISTEN)" || port !~ /^[0-9]+$/) { odd = 1; return }
      if (!(port in held)) { held[port] = f[1] " (pid " f[2] ")"; order[++held_n] = port }
    }
    !in_lsof && $1 == "netstat-exit" { net_ok = ($2 == 0 && net_header && !net_odd); in_lsof = 1; next }
    !in_lsof { netstat_row(); next }
    kept { row(last) }
    { last = $0; kept = 1 }
    END {
      split(last, t, " ")
      listed = (t[1] == 0 && header)
      if (listed) for (i = 1; i <= held_n; i++) print "LISTEN " order[i] " " held[order[i]]
      for (port in listening) if (!listed || !(port in held)) print "HIDDEN " port
      clean = net_ok && t[2] == "" && ((listed && !odd && held_n > 0) || (t[1] == 1 && lines == 0))
      print "ABSENT " (clean ? "CLEAR" : "UNKNOWN")
    }'
}

# One port looked up in tcp_listeners output: "LISTEN <command> (pid N)",
# "CLEAR" or "UNKNOWN" — the vocabulary candidates prints and its read-only
# dashboard consumer distinguishes. Pass a scan already taken to look up many
# ports for the price of one lsof; without one, this takes its own. A HIDDEN
# port, and a missing or unreadable scan, are UNKNOWN.
port_observation() { # port [tcp_listeners output]
  if [ $# -lt 2 ]; then set -- "$1" "$(tcp_listeners)"; fi
  printf '%s\n' "$2" | awk -v p="$1" '
    $1 == "LISTEN" && $2 == p { sub(/^LISTEN [0-9]+ /, ""); print "LISTEN " $0; seen = 1; exit }
    $1 == "HIDDEN" && $2 == p { print "UNKNOWN"; seen = 1; exit }
    $1 == "ABSENT" { absent = $2 }
    END { if (!seen) print (absent == "CLEAR" ? "CLEAR" : "UNKNOWN") }'
}

# The two discovery lists candidates needs. Kept as functions so "what is a
# service" has one answer.
discover_services() {
  for cand_dir in "$ROOT"/local-*/; do
    [ -d "$cand_dir" ] || continue
    cand_svc=$(basename "$cand_dir")
    is_docker_service "$cand_svc" || continue
    echo "$cand_svc"
  done
}

discover_cron_jobs() {
  cand_sh="$ROOT/local-cron-jobs/cron-jobs.sh"
  [ -x "$cand_sh" ] || return 0
  "$cand_sh" list 2>/dev/null | awk 'NR>1 && NF {print $1}' || :
}

# Whether one of service $1's containers publishes host port $2, read from
# the docker ps rows $3: name first, Ports last. Docker writes a mapping as
# "<address>:<host>-><container>/tcp" and folds neighbours that map to
# themselves into "<address>:<low>-<high>-><low>-<high>/tcp"; a port with no
# "->" is exposed, not published.
service_publishes() { # svc port rows
  printf '%s\n' "$3" | awk -F'\t' -v names="$(container_for "$1")" -v p="$2" '
    BEGIN { n = split(names, name, " "); for (i = 1; i <= n; i++) mine[name[i]] = 1 }
    $1 in mine {
      n = split($NF, map, ", ")
      for (i = 1; i <= n; i++) {
        if (map[i] !~ /->/) continue
        low = map[i]; sub(/->.*/, "", low); sub(/.*:/, "", low)
        high = low; sub(/-.*/, "", low); sub(/.*-/, "", high)
        if (p + 0 >= low + 0 && p + 0 <= high + 0) found = 1
      }
    }
    END { exit !found }'
}

candidates_service() {
  cand_listed=$(docker_services)
  # One docker ps answers the service states, the ports each container
  # publishes and the CONTAINER lines the dashboard's Health > Containers
  # reads (sd:5840). Ports stays the last column: the CONTAINER lines are
  # printed without it. Its stderr is dropped: the reason printed is a fixed
  # sentence, so nothing docker says reaches a page.
  cand_ps=""
  if ! command -v docker >/dev/null 2>&1; then
    cand_docker_observed=0
    cand_docker_why="docker is not installed"
  elif cand_ps=$(docker ps --no-trunc --format '{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}\t{{.Mounts}}\t{{.Ports}}' 2>/dev/null); then
    cand_docker_observed=1
  else
    cand_ps=""
    cand_docker_observed=0
    cand_docker_why="docker ps failed; the daemon is not running or not reachable"
  fi
  cand_running=$(printf '%s\n' "$cand_ps" | cut -f1)
  cand_pairs=""
  cand_have=0
  cand_in=0

  for cand_svc in $(discover_services); do
    cand_have=$((cand_have + 1))
    for cand_one in $(service_ports "$cand_svc"); do
      cand_pairs="$cand_pairs$cand_one $cand_svc
"
    done
  done

  # Ports claimed by more than one candidate. Only these can collide, and only
  # for services listed together in one profile.
  cand_clash=$(printf '%s' "$cand_pairs" | sort -u |
    awk '{n[$1]++; who[$1]=who[$1] " " substr($2,7)} END {for (p in n) if (n[p]>1) print p ":" who[p]}' |
    sort -n)

  echo "== service"
  for cand_svc in $(discover_services); do
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_svc"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    if [ "$cand_docker_observed" -eq 0 ]; then
      cand_state="unknown"
    elif [ -n "$(service_drift "$cand_svc" "$cand_running")" ]; then
      cand_state="differs"
    elif service_running "$cand_svc" "$cand_running"; then
      cand_state="running"
    else
      cand_state="stopped"
    fi
    printf '  %s %-32s %-40s %s\n' "$cand_mark" "$cand_svc" "$(service_ports "$cand_svc")" "$cand_state"
  done
  echo "  ---     $cand_have startable, $cand_in in this profile   (+ listed, . available)"
  if [ -n "$cand_clash" ]; then
    printf '%s\n' "$cand_clash" | while IFS= read -r cand_c; do
      echo "  CLASH   port ${cand_c%%:*} wanted by${cand_c#*:} — list at most one"
    done
  fi
  # One lsof for the whole table, looked up once per distinct port.
  cand_listeners=$(tcp_listeners)
  printf '%s' "$cand_pairs" | awk '{print $1}' | sort -un | while IFS= read -r cand_port; do
    cand_seen=$(port_observation "$cand_port" "$cand_listeners")
    case "$cand_seen" in
      'LISTEN '*)
        cand_who=${cand_seen#LISTEN }
        echo "  LISTEN  port $cand_port held by $cand_who"
        ;;
      CLEAR)
        echo "  CLEAR   port $cand_port no TCP listener observed"
        continue
        ;;
      *)
        echo "  UNKNOWN port $cand_port listener inspection unavailable"
        continue
        ;;
    esac
    # A running service holds a port its own container publishes, so that
    # holder is no obstacle to it (sd:15786). Every other service cannot bind
    # the port: one that does not run, and one that runs without publishing
    # it, as after a port override. An unread docker ps publishes none.
    cand_wants=""
    for cand_want in $(printf '%s' "$cand_pairs" | awk -v p="$cand_port" '$1==p {print $2}' | sort -u); do
      if service_running "$cand_want" "$cand_running" &&
          service_publishes "$cand_want" "$cand_port" "$cand_ps"; then
        continue
      fi
      cand_wants="$cand_wants ${cand_want#local-}"
    done
    [ -n "$cand_wants" ] || continue
    echo "  BUSY    port $cand_port held by $cand_who —$cand_wants cannot bind it"
  done
  if [ "$cand_docker_observed" -eq 1 ]; then
    echo "  DOCKER  read: $(printf '%s' "$cand_ps" | grep -c .) running"
    printf '%s\n' "$cand_ps" | grep . | sed 's/	[^	]*$//; s/^/  CONTAINER	/' || :
  else
    echo "  DOCKER  unknown: $cand_docker_why"
  fi
  echo "  add by hand: $PROFILE_DIR/${PROFILE:-<profile>}.service  (.service is never auto-captured)"
  echo
}

candidates_cron() {
  echo "== cron"
  cand_sh="$ROOT/local-cron-jobs/cron-jobs.sh"
  if [ ! -x "$cand_sh" ]; then
    echo "  --      no local-cron-jobs/cron-jobs.sh — skipped"
    echo
    return 0
  fi
  hub_ask
  cand_listed=$( { manifest cron; repo_cron_jobs; role_cron_jobs; } | sort -u)
  cand_listed=$( { printf '%s\n' "$cand_listed"; runner_cron_jobs "$cand_listed"; } | sort -u)
  cand_all=$(discover_cron_jobs)
  cand_have=0
  cand_in=0
  for cand_job in $cand_all; do
    cand_have=$((cand_have + 1))
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_job"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    printf '  %s %s\n' "$cand_mark" "$cand_job"
  done
  echo "  ---     $cand_have defined, $cand_in in this profile   (+ listed, . available)"
  echo "  add by hand: $PROFILE_DIR/${PROFILE:-<profile>}.cron   installed state: cron-jobs.sh list"
  echo
}

candidates_agent() {
  echo "== agent"
  cand_listed=$(manifest agent)
  cand_have=0
  cand_in=0
  for cand_pl in $(owned_agent_plists); do
    cand_label=$(basename "$cand_pl" .plist)
    cand_have=$((cand_have + 1))
    if printf '%s\n' "$cand_listed" | grep -qx "$cand_label"; then
      cand_mark="+"; cand_in=$((cand_in + 1))
    else
      cand_mark="."
    fi
    printf '  %s %s\n' "$cand_mark" "$cand_label"
  done
  echo "  ---     $cand_have on this machine, $cand_in in this profile   (+ listed, . available)"
  echo "  fill with: machine-setup.sh capture --apply  (refuses a plist holding a credential)"
  echo
}

# Read-only, ignores --apply, and works on a machine with no recorded profile
# (where only `common` can be compared against).
cmd_candidates() {
  cand_kind="$1"
  case "$cand_kind" in
    ""|service|cron|agent) ;;
    *) die "candidates: unknown kind '$cand_kind' (service, cron, agent)" ;;
  esac

  if [ -n "${MACHINE_SETUP_PROFILE:-}" ]; then
    PROFILE="$MACHINE_SETUP_PROFILE"
  elif [ -f "$STATE_FILE" ]; then
    PROFILE=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  else
    PROFILE=""
  fi

  echo "candidates : what this machine could run, and what the profile already lists"
  if [ -n "$PROFILE" ]; then
    echo "profile    : $PROFILE (layered over common)"
  else
    echo "profile    : none recorded — comparing against common only"
  fi
  echo "read-only  : nothing here writes, with or without --apply"
  echo

  case "$cand_kind" in ""|service) candidates_service ;; esac
  case "$cand_kind" in ""|cron)    candidates_cron ;; esac
  case "$cand_kind" in ""|agent)   candidates_agent ;; esac
}

# Standalone application names: what is in /Applications that neither the
# App Store nor Homebrew put there, written one per line to $1 for capture.
# Classification is authoritative, not name-guessing: App Store apps carry a
# _MASReceipt, cask apps appear in the installed casks' artifact lists (one
# `brew info --json=v2` call), pkg-based casks are matched by token, and
# com.apple.* bundles are system apps.
standalone_scan() { # out
  out="$1"
  # Each step that could leave a partial list returns 1: capture runs this
  # where set -e is off, and writes <profile>.app from the list.
  tmp=$(mktemp -d) || return 1
  trap_tmp

  if command -v brew >/dev/null 2>&1; then
    bound_step 300 brew info --json=v2 --installed --cask 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin)
apps=set()
def walk(a):
    if isinstance(a,str) and a.endswith(".app"): apps.add(a.split("/")[-1][:-4])
    elif isinstance(a,list):
        for x in a: walk(x)
    elif isinstance(a,dict):
        for v in a.values(): walk(v)
for c in d.get("casks",[]):
    walk(c.get("artifacts",[]))
print("\n".join(sorted(apps)))' > "$tmp/cask-apps" || : > "$tmp/cask-apps"
    bound_step 300 brew list --cask 2>/dev/null | tr -d '-' | tr '[:upper:]' '[:lower:]' > "$tmp/cask-tokens" || :
  else
    : > "$tmp/cask-apps"; : > "$tmp/cask-tokens"
  fi

  for app in "$APPLICATIONS_DIR"/*.app; do
    [ -e "$app" ] || continue
    name=$(basename "$app" .app)
    [ -e "$app/Contents/_MASReceipt/receipt" ] && continue
    grep -qxF "$name" "$tmp/cask-apps" && continue
    bid=$(defaults read "$app/Contents/Info" CFBundleIdentifier 2>/dev/null || :)
    case "$bid" in
      com.apple.*) continue ;;
      com.google.drivefs.shortcuts.*) continue ;;  # created by Google Drive, not installable
    esac
    norm=$(echo "$name" | tr -d ' -.' | tr '[:upper:]' '[:lower:]')
    grep -qxF "$norm" "$tmp/cask-tokens" && continue
    echo "$name"
  done | sort > "$tmp/standalone" || return 1

  cp "$tmp/standalone" "$out" || return 1
}

# Names of the supported profiles; marks the one recorded on this machine.
cmd_profiles() {
  require_config
  rec=""
  [ -f "$STATE_FILE" ] && rec=$(head -1 "$STATE_FILE" | tr -d '\n\r')
  for pr in $(known_profiles); do
    if [ "$pr" = "$rec" ]; then
      echo "$pr (recorded on this machine)"
    else
      echo "$pr"
    fi
  done
  echo "(plus common, which layers under every profile)"
}
