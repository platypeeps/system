# local-telemetry

One always-on local OTLP collector for this machine's telemetry: agent
sessions, Gen-AI experiments, the sd lane, the host and the plan-window
meter. An OpenTelemetry Collector receives OTLP and sends every span to
two places:

- **Phoenix** (UI on `127.0.0.1:6016`), which files spans by
  `openinference.project.name`;
- **a raw OTLP JSON file**, `storage/raw/traces.jsonl`, for analysis
  outside Phoenix. It rotates at 100 MB and keeps every old file until
  `archive` moves it to the permanent record (below).

Metrics and log events, such as Claude Code's native OTel export, go to
`storage/raw/metrics.jsonl` and `storage/raw/logs.jsonl` with the same
rotation and archive rules. Phoenix takes traces only.

`storage/` below is `~/.local/share/system/telemetry` and `state/` is
`~/.local/state/system/telemetry`, out of the checkout (sd:13544); the
compose files mount them.

```
experiment --OTLP grpc :4337 / http :4338--> collector --> Phoenix :6016 (traces)
                                                    \--> storage/raw/{traces,metrics,logs}.jsonl
                                                    \--> second OTLP destination (optional)
```

## Sources

| Source | Signals | How it gets here |
| --- | --- | --- |
| Claude Code | metrics, logs, traces | machine-setup's OTel env block, at `endpoint` |
| codex | logs, traces, metrics | machine-setup's `[otel]` table in `config.toml`: `exporter`, `trace_exporter`, `metrics_exporter` |
| Gen-AI experiments, `local-jev` | traces | `endpoint`; see [What exports here](#what-exports-here) |
| host (`service.name` `host`) | load 1/5/15, memory, disk free | `push`, every machine |
| sd lane (`sd-workflow`) | build duration, review rounds, cost and its unpriced count, lane wait, gate holders and waiters | `push`, on the hub, from the workflow database |
| plan windows (`agent-meter`) | `agent.plan.used_percent` per provider and window | `push`, on the hub, from the `meter` rows `local-agent-meter` writes |

Every metric lands in `storage/raw/metrics.jsonl`; Phoenix shows traces
alone. Metric names and labels are in `push.py`'s docstring and code.

`./telemetry.sh push` reads the host, and on the hub the workflow
database (read-only, no new store), and sends one OTLP/HTTP request.
Run it every ten minutes (sd:13542) with
`local-cron-jobs/examples/telemetry-push.job`, copied to
`<config>/cron-jobs/jobs/`. Build and ship events go once each:
`state/push-cursor.json` moves only after the collector took the request
and no source failed, so a failed run sends the same points again (same
time, same labels). It lists the events of the last five minutes before
the newest, so one that commits late still goes; one that commits later
than that is lost. A satellite sends host readings alone: the hub's
push covers the database.

An item ships once: at its `shipped_at`, which a publication has, or else
when its code landed, as the pack's `today.delivered` reads the delivery
notes (sd:16691). A close by hand ships nothing. Each run looks back 30
days and sends the deliveries the cursor does not list, so the first run
with this rule, or one after an outage, replays at most 30 days. A later
delivery of another commit is sent again, at its own time.

`sd.item.cost.unpriced` counts an item's runs and lane passes with no
price. Above 0, `sd.item.cost` is a floor; with nothing priced there is
no `sd.item.cost` point, as the cost is unknown, not zero.

Host readings come from the Mac, not the collector's `hostmetrics`
receiver: inside Docker Desktop that receiver reads the Linux VM, not
the load the builder cap and the gate's start limit read.

No Prometheus or Grafana: add one only when a named reader needs metrics
over time.

## Rolling back push.py

Since sd:16705 the cursor's `build` and `shipped` are lists of events.
Older code knows one `[time, id]` and refuses a list, so every push fails
with `is not [time, id]` and sends nothing. Newer code reads both shapes:
going forward again needs no step. To go back:

1. Check out the older commit.
2. Keep each list's newest event alone. This waits for a push that still
   runs, and leaves `delivered` and `meter` as they are:

   ```sh
   (cd ~/.local/state/system/telemetry && python3 -I - <<'EOF'
   import fcntl, json, os
   lock = open("push.lock", "w")
   fcntl.flock(lock, fcntl.LOCK_EX)
   cursor = json.load(open("push-cursor.json"))
   for key in ("build", "shipped"):
       mark = cursor.get(key)
       if mark == []:
           del cursor[key]
       elif mark and isinstance(mark[0], list):
           cursor[key] = max(mark, key=lambda event: (int(event[0]), event[1]))
   with open("push-cursor.json.tmp", "w") as out:
       json.dump(cursor, out)
   os.replace("push-cursor.json.tmp", "push-cursor.json")
   EOF
   )
   ```

3. In this folder, run `./telemetry.sh push`. `local-telemetry: OK — sent N point(s)`
   confirms it; the next cron run then works too.

This replays nothing, and the first push sends the builds, shipments and
plan windows of the gap; its host readings are lost. Older code skips an
event that commits behind the newest one. Do not delete the cursor
instead: that replays every build, shipment and plan-window reading the
database holds, and 30 days of deliveries.

## Renamed from local-genai-traces

This folder was `local-genai-traces` until sd:12652. What stays the same:
the `GENAI_TRACES_*` variables, the ports, the container names
(`local-genai-collector`, `local-genai-phoenix`) and the compose project,
so a running service and its clients need no edit.

- Config: `<config>/telemetry/` wins; a machine without it still reads
  `<config>/genai-traces/`. Rename the folder to move.
- Data: the first `start` or `update` stops the containers and moves the
  `storage/` and `state/` the old folder, or this one (sd:13544), kept
  under HOME, one entry at a time. Until then `push` keeps the cursor
  there, and `status`, `archive` and `tail` read both places.
  A stopped move finishes on the next run; an entry in both places is
  refused and kept, never written over.

## Modes

`GENAI_TRACES_MODE` in `<config>/telemetry/.env` picks what runs on
this machine (copy `.env.example`), then run `./telemetry.sh start`.
machine-setup's `envs` stage installs it from the profile's
`envs/<profile>/local-telemetry.env`, so a satellite's template can send
it to the hub in `external` mode; with no template it installs nothing,
as `.env.example` sets no value. A template holds no secret: give it
the mode and endpoint, and keep any `*_HEADERS` value in the live
`<config>/telemetry/.env` alone, which the stage never overwrites. A
machine that already reads `<config>/genai-traces/.env` copies that
file to `<config>/telemetry/.env` before its template installs: the new
file wins over the old one.

| Mode | Runs | `endpoint` | `status` checks |
| --- | --- | --- | --- |
| `local` (default) | collector and Phoenix | the local collector | both containers, both health checks |
| `off` | nothing; `start` refuses | prints nothing | nothing: exits 3, or 1 while containers still run |
| `external` | collector alone | the local collector | the collector and its export (no failed export in 15 minutes) |

In `external`, the collector sends traces, metrics and logs to
`GENAI_TRACES_OTLP_ENDPOINT` with `GENAI_TRACES_OTLP_HEADERS`, checked as
in [A second destination](#a-second-destination); no Phoenix and no raw
files. Clients read `endpoint`, so a mode change needs no client edit.
A mode change runs once `start` applies it (`stop` for `off`); until
then `status` exits 1 and names the mode still running.
`machine-setup.sh update services` starts what the mode runs, and stops
or restarts a machine whose containers still run another mode.
In `off`, it also takes the OTel export out of Claude Code's
`settings.json` and codex's `config.toml`.

## Usage

```sh
./telemetry.sh start      # once; the containers then come back with Docker
./telemetry.sh status
./telemetry.sh endpoint   # the variables an experiment exports (grpc|http|docker|tailnet)
./telemetry.sh tail       # follow the raw file
./telemetry.sh archive    # move rotated raw files to the permanent archive
./telemetry.sh push       # send host, sd lane and plan-window metrics
```

`status` exits 0 when both containers run, the collector health check
answers and Phoenix `/healthz` answers with HTTP 2xx. It exits 3 when the
service was never started here, and 1 when it was started and is now gone,
partly running or failing. `local-health-check` reads these codes.

## The permanent record

Phoenix keeps 14 days. The raw traces are kept for good in `GENAI_TRACES_ARCHIVE_DIR`, set in
`<config>/telemetry/.env`; a NAS share suits it. Create the folder once:
`archive` never creates it.

`./telemetry.sh archive` moves each rotated file,
`storage/raw/<signal>-<UTC time>-<reason>.jsonl` for traces, metrics and
logs, to `<archive>/<signal>-<UTC time>-<reason>.jsonl.gz`, so names sort
by time. It never moves a live `<signal>.jsonl`. It checks each gzip against its source
before removing the source, deletes nothing in the archive, and refuses to
write over a file with the same name. A rerun moves nothing twice; a run
stopped midway finishes on the next. Exit 3 means nothing to do: the
variable is unset, or the folder is missing (an unmounted share). Exit 1
means a file could not be archived; it stays in `storage/raw`.

`archive` owns deletion. `collector.yaml` sets `max_backups: 0`, so the
collector keeps every rotated file, and `archive` removes one only after
its checked copy is in place. A missed run, a burst or an offline share
loses nothing; the files wait on the system disk instead. Twenty waiting
(about 2 GB) is a fault: `archive` exits 1 when it cannot move them
(unset, or the folder missing), and `status` exits 1 so the nightly
health check sees a job that is not running. A machine with no archive
set grows too; `status` warns it the same way.

Run it hourly with the cron job `local-cron-jobs/examples/genai-traces-archive.job` (its old name),
copied to `<config>/cron-jobs/jobs/`. The job treats exit 3 as success, so
an unmounted share does not page every hour.

To load archived traces back into Phoenix, unpack them and replay them with
a one-off collector on this service's network. Spans already in Phoenix
are sent again:

```sh
mkdir -p restore
gunzip -c "<archive>/traces-<UTC time>-<reason>.jsonl.gz" > restore/traces.jsonl
docker run --rm --network local-genai-traces_default \
  -v "$PWD/restore:/in:ro" otel/opentelemetry-collector-contrib:0.163.2 \
  --config='yaml:receivers::otlpjsonfile::include: [/in/*.jsonl]' \
  --config='yaml:receivers::otlpjsonfile::start_at: beginning' \
  --config='yaml:exporters::otlp::endpoint: phoenix:4317' \
  --config='yaml:exporters::otlp::tls::insecure: true' \
  --config='yaml:service::pipelines::traces::receivers: [otlpjsonfile]' \
  --config='yaml:service::pipelines::traces::exporters: [otlp]'
```

The replay collector keeps watching the folder. Stop it with Ctrl-C once
the spans show in Phoenix.

## A second destination

In `local` mode, off by default: nothing leaves the machine. To also send
traces to another OTLP/HTTP endpoint, set two values in `<config>/telemetry/.env`
(copy `.env.example`), then run `./telemetry.sh start`:

- `TRACES_FORWARD_OTLP_ENDPOINT`: the `https://` base URL; the collector
  adds `/v1/traces`.
- `TRACES_FORWARD_OTLP_HEADERS`: `name=value` pairs, comma-separated, such
  as the destination's key.

`start` writes `state/forward.yaml`, a collector overlay readable by the
owner only, and adds `docker-compose.forward.yml`, which mounts it. The
header values stay in that file: not in the container's environment, its
command or the output. The new exporter has its own queue and retries, so
a slow or failing destination drops only its own copy; Phoenix and the raw
file go on. Clear the endpoint and run `start` to turn it off.

To send metrics and logs as well, set `GENAI_TRACES_OTLP_ENDPOINT` and
`GENAI_TRACES_OTLP_HEADERS` instead, the same shape; the collector adds
`/v1/traces`, `/v1/metrics` and `/v1/logs`. `TRACES_FORWARD_*` stays
traces-only, so a config written for it sends no more than it did.
`start` refuses both endpoints at once.

## What exports here

- The Aura helper, kept in its own repository (set `GENAI_TRACES_HOME`
  in its `.env` to this folder): `aura.sh server`, `server-repo` and
  `experiment` set `OTEL_EXPORTER_OTLP_ENDPOINT` to this service unless
  one is already exported.
- `local-jev`: with `JEV_TRACES_URL=http://127.0.0.1:4338/v1/traces` in
  `<config>/jev/.env`, each call sends one metadata-only span.
- Anything else: export the lines `endpoint` prints: the standard
  `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_PROTOCOL` pair.
  `endpoint http` gives the OTLP/HTTP port, `endpoint docker` the address a
  container uses. Set
  `openinference.project.name` as a resource attribute to get a Phoenix
  project of its own; without it, spans land in `default`.

## Gotchas

- **Always on means Docker is on.** The containers use
  `restart: unless-stopped` instead of `--rm`, so Docker brings them back
  after a restart. Docker Desktop must start at login for that to happen.
  `status` reports 1 while the marker says started and the containers are missing.
- **Ports.** 4317/4318 belong to `local-opentelemetry-collector`. This service
  takes 4337/4338, 6016 and 13137 (collector health), so both can run at once.
- **Satellites reach the hub's collector over the tailnet.** On the hub,
  `machine-setup.sh update sd --apply` adds a private `tailscale serve`
  route, HTTPS 4339 to OTLP/HTTP 4338; the collector stays on loopback.
  `endpoint tailnet` prints `https://<hub>:4339`, the hub named by the
  satellite's `~/.config/sd/hub.json`, and machine-setup points the
  satellite's agents there. A hub that is down drops the export.
- **Containers reach it through the host.** A container exports to
  `http://host.docker.internal:4337`; `127.0.0.1` inside a container is the
  container itself.
- **Content may be recorded.** `aura.sh experiment` sets
  `OTEL_RECORD_CONTENT=true`, so its prompts and answers sit in Phoenix and
  the raw file. `aura.sh server` does not, unless that variable is exported.
  Both stores live under `storage/`, outside the checkout. Do not point
  production traffic here.
- **Pinned images.** `docker-compose.yml` names release tags, never
  `latest` (sd:13548); bump a tag there to upgrade. `update` pulls the
  pinned images and recreates a started service on them.
  It deletes no image: `local-opentelemetry-collector` runs the same
  collector image. Phoenix data in `storage/phoenix` survives.
- **Retention.** Phoenix deletes traces older than
  `GENAI_TRACES_RETENTION_DAYS` (default 14; 0 keeps them forever), checked
  weekly. Phoenix reads the value only when it creates its default policy,
  on a new `storage/phoenix`; on an existing store, change the policy in
  the Phoenix UI under data retention. The raw file rotates on its own.
- **Limits.** The collector runs capped at `GENAI_TRACES_COLLECTOR_MEM`
  (512m) and refuses data at 80% of it; Phoenix at
  `GENAI_TRACES_PHOENIX_MEM` (2g). Both run as user 10001, not root:
  Docker Desktop maps the bind mounts' files to that user.
