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
| push: 2xx with rejected points | none | points dropped | exit 1, cursor kept | test_a_partial_rejection_keeps_the_cursor |
| push: answer of another shape | none | delivery unproven | exit 1, cursor kept | test_an_answer_of_another_shape_keeps_the_cursor |
| push: answer over the size limit, or a rejection behind whitespace | none | first part judged alone | exit 1, cursor kept | test_a_rejection_behind_a_megabyte_of_whitespace_keeps_the_cursor, test_an_answer_over_the_size_limit_keeps_the_cursor |
| push: empty answer | none | read as a delivery | exit 1, cursor kept | test_an_empty_answer_keeps_the_cursor |
| push: a key given twice | none | last value hides a rejection | exit 1, cursor kept | test_a_repeated_key_keeps_the_cursor |
| push: proto field names | none | rejection not seen | both spellings read | test_a_rejection_in_the_proto_field_names_keeps_the_cursor |
| push: count in another form | none | count not understood | exit 1, cursor kept | test_a_count_in_another_number_form_keeps_the_cursor |
| push: 2xx other than 200 | none | not OTLP's success | exit 1, cursor kept | test_a_status_other_than_200_keeps_the_cursor |
| push: redirect | none | POST followed as a GET | not followed; exit 1 | test_a_redirect_is_not_followed_to_a_delivery |
| push: answer cut short | none | no whole answer | exit 1, no traceback | test_an_answer_cut_short_keeps_the_cursor |
| before adopt: archive | old rotated files | missed, old disk fills | archive and backlog read both folders | test_archive_moves_rotated_files_the_old_folder_holds, test_the_backlog_counts_the_old_folder |
| before adopt: tail | none | follows an empty new file | tail the old live file | test_tail_follows_the_old_live_file_until_it_moves |
| before adopt: stop | old start record | update restarts a stopped service | stop clears both records | test_stop_clears_the_old_record_so_update_starts_nothing |
| before adopt: status | none | gone service read as never started | status reads both records | test_status_reads_the_old_record |
```

The database is read only through the pack's `sd_db` (`connect(write=False)`,
`reads.review_costs`): this repository opens no store of its own
(`tests/test_one_store.py`).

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
