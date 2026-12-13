# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the sd stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

sd_in_profile() { manifest agent | grep -qxF "$LABEL_PREFIX.sd-dashboard"; }
sd_hub_only() { # label
  for sho in $SD_HUB_ONLY_AGENTS; do [ "$1" = "$LABEL_PREFIX.$sho" ] && return 0; done
  return 1
}
# This machine names an sd hub: its profile's `.satellite` or hub.json does.
# The one test the agents, cron and satellite stages share (sd:3547): the
# agents stage once keyed on hub.json alone, the cron stage on nothing, so a
# satellite installed a hub-only job the satellite stage then reported.
is_satellite() {
  [ -n "$(manifest satellite)" ] || [ -e "$SD_HUB_CONFIG" ]
}
# The hub role as a state, not a profile (hub failover, sd:4012). A machine
# holds it while hub.json is gone, the database is here and `sd-db fence`
# reads holder; `off`, an unset sd.hub_name, is not enough, since promote
# takes the name before it installs the role. Any profile can hold it: a
# repaired hub takes the role back with its hub profile (round 2). Asked once
# per run: call it in the main shell before any pipeline, where a subshell
# would ask again.
hub_holder() {
  if [ -z "${HUB_HOLDER:-}" ]; then
    HUB_HOLDER=no
    if [ ! -e "$SD_HUB_CONFIG" ] && [ -f "$SD_DB" ]; then
      # A fence that cannot be read is no answer: HUB_FENCE=unread lets
      # the cron sweep keep the role's jobs (review).
      if hr_fence=$(bound_step 120 "$SD_PACK_ROOT/bin/sd-db" fence 2>/dev/null); then
        case "$hr_fence" in *"fence: holder:"*) HUB_HOLDER=yes ;; esac
      else
        HUB_FENCE=unread
      fi
    fi
  fi
  [ "$HUB_HOLDER" = yes ]
}
# A holder whose profile runs no sd agent gets the role's labels on top of
# its own profile; a hub profile lists them itself and asks nothing.
hub_role() { ! sd_in_profile && hub_holder; }
# A hub profile with no satellite in it, as the live hub: no stage needs the
# fence's answer there, so none asks it.
plain_hub() { sd_in_profile && ! is_satellite; }
# Ask the fence once, in the main shell, before any pipeline.
hub_ask() { plain_hub || hub_holder || :; }
# The role jobs a machine runs on top of its profile's: the role's while it
# holds it, the seeded ones less its `!` lines on a plain hub (sd:10411).
# The one list for the cron stage, doctor, candidates and capture
# (sd:10427). Call hub_ask first.
role_cron_jobs() {
  if hub_role; then
    hub_role_labels cron
  elif plain_hub; then
    printf '%s\n' $SD_HUB_ROLE_SEEDED | drop_negated "$(profile_drops "$PROFILE" cron)"
  fi
}
# Whether the pack holds SD_DISPATCH_PACK_MIN, the commit that scopes
# build dispatch to its lane host (pack sd:7933): lib/dispatch_pack.sh,
# which cron-jobs.sh reads before each tick too. With an argument, a
# failure prints the SKIP line ending in it.
dispatch_pack_held() { # [consequence]
  command -v st_dispatch_pack_held >/dev/null 2>&1 || . "$ROOT/lib/dispatch_pack.sh"
  st_dispatch_pack_held "$SD_PACK_ROOT" && return 0
  [ -z "${1:-}" ] || echo "  SKIP    build-dispatch — $(dispatch_pack_why); $1"
  return 1
}
dispatch_pack_why() {
  echo "the pack at $SD_PACK_ROOT does not hold $SD_DISPATCH_PACK_MIN (pack sd:7933), or git could not read it"
}
# Whether this machine may run build-dispatch: the hub always, any other
# machine only on a pack that holds SD_DISPATCH_PACK_MIN. The one guard for
# the cron stage and the hand-back. A copy installed on such a pack is
# removed, since a later move of the pack would not reinstall it.
dispatch_pack_ok() {
  if plain_hub || hub_holder; then return 0; fi
  dispatch_pack_held "not installed; move the pack, then rerun" && return 0
  # An unread fence is no answer: a standby that holds the role runs the
  # dispatcher on any pack, so this run leaves it alone (sd:10774).
  [ "${HUB_FENCE:-}" != unread ] || return 1
  dp_plist="$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron.build-dispatch.plist"
  if [ -f "$dp_plist" ] && cron_plist_ours "$dp_plist" build-dispatch 2>/dev/null; then
    echo "  EXTRA   build-dispatch — installed on that pack, where its tick dispatches nothing; uninstalled"
    cron_jobs uninstall build-dispatch
  fi
  return 1
}
hub_role_labels() { # agent|cron
  for hr in $SD_HUB_ONLY_AGENTS cron.build-dispatch; do
    case " $SD_HUB_ROLE_EXCEPT " in *" $hr "*) continue ;; esac
    case "$1:$hr" in
      cron:cron.*) echo "${hr#cron.}" ;;
      agent:cron.*) ;;
      agent:*) echo "$LABEL_PREFIX.$hr" ;;
    esac
  done
}
role_accounts() { # login|drill|signout
  case "$1" in
    login) echo "  accounts    : log in to each here by hand; no login or secret is copied from the hub"; ra_field=2 ;;
    drill) echo "  accounts    : a promotion needs each login, made here by hand then; the drill makes none"; ra_field=2 ;;
    *) echo "  accounts    : sign out of each here by hand; the hand-back does not"; ra_field=3 ;;
  esac
  printf '%s\n' "$ROLE_ACCOUNTS" | awk -F'|' -v f="$ra_field" '{ print "    " $1 ": " $f }'
  [ "$ra_field" = 3 ] || echo "    Slack: log in to the Slack plugin MCP (needed for satellites without one)"
}
# The agents this machine runs: its profile's, plus the hub role's while it
# holds it.
role_agents() {
  { manifest agent; if hub_role; then hub_role_labels agent; fi; } | awk 'NF && !seen[$0]++'
}
# The plist a label installs from: the config folder's, else, for a label
# the hub role adds, the tracked example. A hub profile's own label keeps the
# config folder's alone, so a missing one stays the sd stage's MISSING.
# Prints nothing when there is neither.
agent_source() { # label
  as_src="$AGENT_DIR/$1.plist"
  if [ ! -f "$as_src" ] && sd_hub_only "$1" && hub_role; then
    as_src="$DIR/examples/launchagents/local.system-tools.${1#"$LABEL_PREFIX".}.plist"
  fi
  [ ! -f "$as_src" ] || printf '%s\n' "$as_src"
}

# One read of `tailscale serve status` for the dashboard's port. The route
# is the line `https://<node>.<tailnet domain>:8443 (tailnet only)` followed
# by `|-- / proxy http://127.0.0.1:8767`: the root handler, and a proxy
# target equal to the dashboard's, not one that merely contains it (a
# :87670 target contains :8767). Prints `route <origin>` for that pair;
# otherwise `held <origin> <handler>` when the port serves something else;
# otherwise nothing. Reads stdin, so the stage and doctor parse one status
# read the same way. Another route passes its HTTPS port and target.
sd_serve_scan() { # [https port, target]
  awk -v want=":${1:-$SD_DASHBOARD_HTTPS_PORT}" -v target="${2:-http://127.0.0.1:$SD_DASHBOARD_PORT}" '
    function ours(o) { return length(o) > length(want) && substr(o, length(o) - length(want) + 1) == want }
    /^[a-z][a-z0-9+.-]*:\/\// { origin = $1; mine = ours(origin); next }
    !mine { next }
    origin ~ /^https:\/\// && $1 == "|--" && $2 == "/" && $3 == "proxy" && $4 == target { route = origin; exit }
    $1 == "|--" && held == "" { held = origin " " $2 " " $3 " " $4 }
    END { if (route != "") print "route " route; else if (held != "") print "held " held }
  '
}
sd_route_origin() { sd_serve_scan "$@" | sed -n 's/^route //p'; }
sd_route_holder() { sd_serve_scan "$@" | sed -n 's/^held //p'; }
# The `database` an sd service config names, or nothing when the file or the
# key is absent. plutil reads JSON; every profile with an sd agent is a Mac.
sd_config_database() { # config
  [ -f "$1" ] || return 0
  plutil -extract database raw -o - "$1" 2>/dev/null || :
}

# One line per config of this profile's sd agents that names a database
# other than $SD_DB: the dashboard's, at the path its tracked plist passes
# with --config. The service would then open a file
# this stage never built and doctor never checked.
sd_database_elsewhere() {
  # shellcheck disable=SC2043 # a list of one, kept a list
  for sde_name in dashboard; do
    manifest agent | grep -qxF "$LABEL_PREFIX.sd-$sde_name" || continue
    sde_conf="$HOME/.config/sd/$sde_name.json"
    sde_db=$(sd_config_database "$sde_conf")
    [ -z "$sde_db" ] || [ "$sde_db" = "$SD_DB" ] || printf '%s names %s\n' "$sde_conf" "$sde_db"
  done
}

# Whether the application firewall lists EXE as allowed incoming
# connections. A firewall that is off counts for nothing: the system stage
# turns it on (sd:6492 review). A probe that fails is no.
firewall_allows() { # exe
  _fw=/usr/libexec/ApplicationFirewall/socketfilterfw
  if command -v socketfilterfw >/dev/null 2>&1; then _fw=$(command -v socketfilterfw); fi
  _ls=$("$_fw" --listapps 2>/dev/null) || return 1
  printf '%s\n' "$_ls" | awk -v want="$1" '
    hit { ok = /Allow incoming/; done = 1; exit }
    { l = $0; sub(/^[0-9]+ : /, "", l); sub(/[ \t]+$/, "", l); hit = (l == want) }
    END { exit !(done && ok) }'
}

# sd-serve's python (SERVE_PYTHON_DIR), installed once by uv into uv-bin,
# where sd-serve never looks. Its python3 goes into bin, first on
# sd-serve's PATH, only once the firewall allows the binary: a binary it
# has not allowed admits no satellite (sd:6492 review). The link names the
# real binary, so a later uv install moves nothing sd-serve runs. Never
# upgraded here; until then sd-serve's PATH falls through to brew's python3.
serve_python() {
  if [ -x "$SERVE_PYTHON_DIR/bin/python3" ]; then
    echo "  ok      sd-serve python $SERVE_PYTHON_DIR/bin/python3"
    return 0
  fi
  if [ ! -x "$SERVE_PYTHON_DIR/uv-bin/python3" ]; then
    echo "  MISSING sd-serve python $SERVE_PYTHON_VERSION at $SERVE_PYTHON_DIR — sd-serve runs brew's python3 until it is there"
    if ! command -v "$UV" >/dev/null 2>&1; then
      echo "  --      no uv to install it (the brew stage installs uv); then: $(basename "$SELF") update sd --apply"
      return 0
    fi
    run_ok bound_step 900 env UV_PYTHON_INSTALL_DIR="$SERVE_PYTHON_DIR" UV_PYTHON_BIN_DIR="$SERVE_PYTHON_DIR/uv-bin" \
      "$UV" python install "$SERVE_PYTHON_VERSION" --default || return 0
    [ -x "$SERVE_PYTHON_DIR/uv-bin/python3" ] || return 0
  fi
  sp_exe=$("$SERVE_PYTHON_DIR/uv-bin/python3" -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>/dev/null) || sp_exe=
  if [ -z "$sp_exe" ]; then
    note_failure "$SERVE_PYTHON_DIR/uv-bin/python3 (gave no executable path)" 1
  elif firewall_allows "$sp_exe"; then
    echo "  MISSING sd-serve python on its PATH, $SERVE_PYTHON_DIR/bin/python3 — the firewall allows $sp_exe"
    run_ok mkdir -p "$SERVE_PYTHON_DIR/bin" && run ln -s "$sp_exe" "$SERVE_PYTHON_DIR/bin/python3"
  else
    echo "  DIFFERS sd-serve python $sp_exe is not allowed in the firewall — sd-serve stays on brew's python3; allow it in System Settings > Network > Firewall > Options, then: $(basename "$SELF") update sd --apply"
  fi
}

stage_sd() {
  echo "== sd"
  hub_ask
  if ! sd_in_profile && ! hub_role; then
    echo "  SKIP    no sd agent in this profile ($LABEL_PREFIX.sd-dashboard)"
    return 0
  fi
  # An old hub demoted by the README keeps its hub profile until it takes the
  # role back; a database built here would stop that promote at step 1.
  if sd_in_profile && [ -e "$SD_HUB_CONFIG" ] && [ ! -f "$SD_DB" ]; then
    echo "  DIFFERS $SD_HUB_CONFIG — this hub profile is demoted (hub.json, no database): take the role back with $(basename "$SELF") promote --apply, or rejoin with a satellite profile (REFERENCE.md, 'Hub failover')"
    return 0
  fi
  if [ -f "$SD_DB" ]; then
    echo "  ok      database $SD_DB"
  else
    # Named so --fail-on-drift sees it: an agent loaded against no database
    # restarts on its throttle interval forever and still reads `ok loaded`.
    echo "  MISSING database $SD_DB — no database yet"
    run "$SD_PACK_ROOT/bin/sd-db" init
  fi
  sd_database_elsewhere | while IFS= read -r elsewhere; do
    echo "  DIFFERS database: $elsewhere, not $SD_DB — this stage builds and doctor checks only $SD_DB; remove the key or point it there"
  done
  # The hub's server for satellites (step 8 of the second-machine plan). The
  # agents stage installs and loads it like any agent; this stage says when
  # the profile or the config folder lacks it, a gap the agents stage
  # reports with no drift word. A removed installed plist is the agents
  # stage's MISSING, counted once.
  if hub_role; then
    echo "  ok      $LABEL_PREFIX.sd-serve from the hub role (promoted)"
  elif ! manifest agent | grep -qxF "$LABEL_PREFIX.sd-serve"; then
    echo "  MISSING $LABEL_PREFIX.sd-serve in $PROFILE.agent — the hub serves no satellite; add the label, then: $(basename "$SELF") update agents --apply"
  elif [ ! -f "$AGENT_DIR/$LABEL_PREFIX.sd-serve.plist" ]; then
    echo "  MISSING $AGENT_DIR/$LABEL_PREFIX.sd-serve.plist — copy it from $DIR/examples/launchagents/"
  else
    echo "  ok      $LABEL_PREFIX.sd-serve in $PROFILE.agent"
  fi
  if hub_role || manifest agent | grep -qxF "$LABEL_PREFIX.sd-serve"; then
    serve_python
  fi
  # Removed by hand, never here: on the hub it refuses every sd verb beside
  # the database (HubConflict), and the operator decides which role is wrong.
  # It is also the README demotion's first step (sd:5986), so the line names
  # the second; removing it there would let the stale database write again.
  if [ -e "$SD_HUB_CONFIG" ]; then
    echo "  EXTRA   $SD_HUB_CONFIG — this machine is the sd hub, and that file makes it a satellite too; remove it, or, to demote this hub, move $SD_DB to sd.db.demoted-<date> next (REFERENCE.md, 'Hub failover')"
  fi
  if role_agents | grep -qxF "$LABEL_PREFIX.sd-dashboard"; then
    if ! command -v tailscale >/dev/null 2>&1; then
      echo "  SKIP    tailscale not installed (brew stage provides it) — no private route to the dashboard"
    elif ! tailscale status >/dev/null 2>&1; then
      echo "  SKIP    tailscale not running or not logged in — run \`sudo brew services start tailscale\`, then \`sudo tailscale up --ssh --accept-routes --advertise-exit-node\` (REFERENCE.md, 'Tailscale'), then: $(basename "$SELF") update sd --apply"
    else
      serve=$(tailscale serve status 2>/dev/null || :)
      origin=$(printf '%s\n' "$serve" | sd_route_origin)
      held=$(printf '%s\n' "$serve" | sd_route_holder)
      if [ -n "$origin" ]; then
        echo "  ok      tailscale serve $origin -> 127.0.0.1:$SD_DASHBOARD_PORT"
      elif [ -n "$held" ]; then
        # Not replaced: the port is somebody else's front door, and the
        # runtime refuses a :8443 that holds anything but its own route.
        echo "  DIFFERS tailscale serve https:$SD_DASHBOARD_HTTPS_PORT already serves $held — not replacing it; free the port, then: $(basename "$SELF") update sd --apply"
      else
        echo "  MISSING tailscale serve https:$SD_DASHBOARD_HTTPS_PORT -> 127.0.0.1:$SD_DASHBOARD_PORT — the dashboard has no private front door"
        # The flags the pack's dashboard/sd_dashboard/runtime.py adds and
        # disables the mount with, so either side can take it down again.
        run tailscale serve --bg "--https=$SD_DASHBOARD_HTTPS_PORT" --set-path=/ "http://127.0.0.1:$SD_DASHBOARD_PORT"
      fi
      # The satellites' OTLP/HTTP front door to genai-traces (sd:6945): the
      # collector stays on loopback. It follows the hub role as the
      # dashboard's route does.
      tr_target=$(sh "$ROOT/local-telemetry/telemetry.sh" endpoint http 2>/dev/null </dev/null |
        sed -n 's/^OTEL_EXPORTER_OTLP_ENDPOINT=//p') || tr_target=
      if [ -z "$tr_target" ]; then
        echo "  SKIP    telemetry route: telemetry.sh endpoint http did not answer"
      else
        tr_origin=$(printf '%s\n' "$serve" | sd_route_origin "$GENAI_TRACES_TAILNET_PORT" "$tr_target")
        tr_held=$(printf '%s\n' "$serve" | sd_route_holder "$GENAI_TRACES_TAILNET_PORT" "$tr_target")
        if [ -n "$tr_origin" ]; then
          echo "  ok      tailscale serve $tr_origin -> ${tr_target#http://}"
        elif [ -n "$tr_held" ]; then
          echo "  DIFFERS tailscale serve https:$GENAI_TRACES_TAILNET_PORT already serves $tr_held — not replacing it; free the port, or set GENAI_TRACES_TAILNET_PORT here and on every satellite, then: $(basename "$SELF") update sd --apply"
        else
          echo "  MISSING tailscale serve https:$GENAI_TRACES_TAILNET_PORT -> ${tr_target#http://} — satellites' agent telemetry has no way in"
          run tailscale serve --bg "--https=$GENAI_TRACES_TAILNET_PORT" --set-path=/ "$tr_target"
        fi
      fi
    fi
  fi
}
