---
title: local-telemetry, one local OTLP collector for agent, lane, host and plan-window signals
created: 2026-12-06
item: sd:12652
---

# Design — local-telemetry

## Problem

`local-genai-traces` takes Claude Code's three signals and codex's logs.
The lane's history (build time, review rounds, cost, waits), the host's
load and the plan windows live in other places, so a loop such as
sd:12629 shows only by reading rows by hand.

## Approach

Rename the folder to `local-telemetry` and add the missing sources:

- `telemetry.sh push` (`push.py`) sends host readings, and on the hub the
  workflow database's build, ship and meter events plus the gate's
  holders and waiters, as one OTLP/HTTP metrics request; a cron job runs
  it every five minutes.
- codex gets `trace_exporter` and `metrics_exporter` beside `exporter`.

Keep the `GENAI_TRACES_*` names, ports, container names and compose
project: the running service and its clients need no edit. Keep
`local-genai-traces/genai-traces.sh` as an alias for callers outside the
repository.

Rejected: the collector's `hostmetrics` receiver. In Docker Desktop it
reads the Linux VM, not the Mac's load that the builder cap reads.
Rejected: a new metrics store. Raw files and the database are the record.

## Non-goals

Prometheus or Grafana; renaming the `GENAI_TRACES_*` variables; moving
each machine's config folder or profile line (the alias and the config
fallback keep both working).

## Failure table

```
| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| adopt: compose down | old containers stop | Docker down | nothing moved; start exits 1 | test_nothing_moves_when_the_containers_do_not_stop |
| adopt: mv per entry | one entry old -> new | stop midway | next start or update moves the rest | test_start_moves_the_old_data_with_the_containers_stopped (rerun) |
| adopt: mv per entry | none | entry in both folders | refused, both kept, nothing started | test_an_entry_in_both_places_is_refused_and_kept |
| update after rename | state/started moves | marker still in old folder | adopt runs first, then up | test_update_moves_the_record_and_recreates_a_started_service |
| push: send | collector takes points | refused or down | cursor kept; next run resends | test_a_refused_request_keeps_the_cursor |
| push: write cursor | cursor file | stop after send | same points resent, same identity | atomic replace; test_a_second_run_sends_no_event_twice |
| push: a source fails | none | sd gate or review rounds fail | exit 1, cursor kept | test_a_failed_source_fails_the_run_and_keeps_the_cursor |
| push: two runs at once | cursor | both send | flock: the second skips | lock in push.py |
| push: on a satellite | none | double count | sd sources skipped | test_a_satellite_sends_host_readings_alone |
```

## Acceptance criteria

- [ ] `make test SUITE=telemetry` passes.
- [ ] `make test SUITE=machine-setup-1` and `-2` pass (codex exporters,
  services stage).
- [ ] After merge on the hub: `local-telemetry/telemetry.sh start` moves
  the old data; `push` prints `OK`; `storage/raw/metrics.jsonl` holds
  `sd.build.duration` and `system.cpu.load_average.5m`.

## Risks

Lane wait is measured from the item's last done build to `shipped_at`:
it includes review time after the build, not the lane queue alone.
Gate wait is a snapshot count, not a duration. A first push sends the
whole build history once.
