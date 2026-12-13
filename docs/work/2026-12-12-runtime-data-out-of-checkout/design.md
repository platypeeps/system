---
title: Move local-kev, local-telemetry and local-cron-jobs data under HOME
created: 2026-12-12
item: sd:13544
---

# Design — runtime-data-out-of-checkout

Write this page only for a change that moves state in steps.
The item's row holds status, progress and decisions; this page holds the shape.

## Problem

Three tools keep live data inside the system checkout: Kev's 2.2 GB clone and
logs, the telemetry collector's 1.5 GB of raw files, Phoenix's store and the
push cursor, and every cron job's logs, locks and run records (82 MB).
A checkout is code; its data cannot move, be backed up or be cleaned apart from it.

## Approach

Data goes to `~/.local/share/system/<tool>`; logs and records to
`~/.local/state/system/<tool>`. The paths sit under HOME, never
`XDG_*_HOME`: cron-jobs' `STATE_DIR` already learned that a shell's own value
splits one user's state in two.

`lib/runtime_move.py` does each move: under a flock, one rename of the whole
folder when the target is missing (open files, flocks and FIFOs keep their
inodes), or one rename per entry when it exists; an entry in both is refused
and stays. `--link` leaves a symlink at the old path, for runs and plists that
started before.

- cron-jobs: every run moves `logs/` first, with `--link --aside`: a file
  in both places is parked beside the target, so no run stops.
  With a report waiting in the checkout's `logs/` and a file in both, the
  run checks first (`--check`) and stops with nothing moved: the record
  names a byte offset in its own log.
- kev: with `KEV_DIR` unset, every run moves the checkout and `logs/`, with
  `--link`; the venv's editable install names the old path.
- telemetry: `start` and `update` stop the containers, then move without a
  link; the compose files mount the new paths. Until then the readers read
  both places, and `push` keeps the cursor where it is.

Rejected: copy then delete. It doubles 2 GB on disk and leaves a window where
two copies take writes.

A checkout can move back: a satellite follows a hub pin that went back, or
a merge is reverted. Git then replaces the ignored `logs` link with the
tracked folder, and older code fills it again. The next forward move parks
such logs (`--aside`). Telemetry checks first (`--check`) and refuses before
it stops the containers. A run that finds the helper gone uses the folders
in the checkout, as that checkout's code does.

## Non-goals

- The frozen Docker wrappers keep their `storage/` and `volumes/` folders.
- The pack dashboard reads `local-cron-jobs/logs`, which the link serves; a
  pack item moves it to the new path.

## Failure table

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| cron-jobs run, target missing | `logs/` renamed whole | killed before the link | next run: old path gone, target exists, nothing to move; old-path writers fail until the link exists | `test_the_checkout_logs_move_to_the_state_folder_once` |
| two runs at once | either | both try to move | flock: the second waits, then finds the link | `test_a_second_caller_waits_for_the_lock` |
| job running on the old path | open log, flock | folder renamed under it | same inodes; later path opens go through the link | `test_an_open_file_keeps_writing_after_the_move` |
| kev run | checkout and `logs/` renamed | killed between the two | next run moves the other; the link keeps the venv | `test_a_checkout_beside_the_wrapper_moves_once_and_leaves_a_link` |
| kev run | target already a checkout | `pyproject.toml` in both | exit 1 naming it; nothing moved | `test_a_move_that_is_refused_fails_naming_it` |
| telemetry start | containers down, entries renamed | Docker does not stop | nothing moves, start exits 1 | `test_nothing_moves_when_the_containers_do_not_stop` |
| telemetry start | entries renamed | SQLite drops `-shm` mid-move | entry skipped | `test_an_entry_gone_since_the_listing_is_skipped` |
| telemetry start | entries renamed | entry in both | refused; nothing starts | `test_an_entry_in_both_places_is_refused_and_kept` |
| telemetry push before start | none | a cursor under HOME | push uses the checkout's cursor until start moves it | `test_push_keeps_the_checkout_cursor_until_start_moves_it` |
| telemetry push before start | push.lock, cursor | a lock under HOME while state/ holds one | push writes in the checkout's state/ while it holds anything; start moves all | `test_a_push_before_start_leaves_nothing_in_both_places` |
| maintenance probe before the cron-jobs move | the job's flock | a lock made under HOME | the probe locks the checkout's logs/ until the move | `test_before_cron_jobs_moved_its_logs_the_probe_locks_there` |
| maintenance probe, fresh clone | the job's flock | no logs/ anywhere | the probe makes the HOME folder | `test_with_no_logs_folder_anywhere_the_probe_makes_its_own` |
| cron-jobs run after the checkout moved back and forward | logs/ filled again by older code | files in both | the checkout's copy is parked in logs.from-checkout-<time>; the run goes on; a lock an older run still holds is parked with it | `test_a_log_in_both_places_is_set_aside_and_the_run_goes_on` |
| cron-jobs run, a report waits in the checkout's logs/ | none | a file in both | the move waits (`--check` before any rename); the run writes in the checkout's logs/, where replay reads the record; no file is removed | `test_a_pending_report_defers_the_move_and_the_run_goes_on` |
| cron-jobs run once no report waits there | logs/ renamed or parked | a file in both | the move runs and parks the checkout's copy | `test_the_deferred_move_runs_once_no_report_waits` |
| cron-jobs run while another run holds its lock in the checkout's logs/ | none | its log or lock in both would be parked apart from its record, or a second run would take HOME's lock | the move waits; this run writes in the checkout's logs/ | `test_a_run_that_holds_its_lock_defers_the_move` |
| telemetry start while a push runs | state/ entries | the push writes its cursor after the move: in both places, or lost | adopt takes push.lock (60 s at most) and holds it through the move | `test_start_waits_for_a_running_push_before_it_moves_state` |
| cron-jobs move, a run takes its lock after the probe | logs/ renamed or parked | the probe let go before the move: the run's lock or log is parked under it | logs_move.py holds every job lock in logs/ from the decision through the move; a run starting meanwhile skips | `test_the_move_holds_every_job_lock_while_it_moves` |
| cron-jobs move, a run files its report after the report check | logs/ renamed or parked | the record is not seen, and its log is parked from it | the report check runs with every lock held, so no run can file one | `test_a_record_filed_as_its_run_ends_is_seen_under_the_locks` |
| cron-jobs move, launchd opened a job's log and its runner has made no lock yet | logs/ renamed or parked | the runner takes a new lock and writes while its log and lock are parked | logs_move.py makes and holds the lock of every job with a log there; that runner skips | `test_the_move_holds_the_lock_of_a_job_that_has_only_a_log` |
| cron-jobs run the move made wait takes its lock in the checkout's logs/ | none | a mover that listed the locks just before parks the new lock | take_lock holds the mover's lock for the take; the next mover finds the lock held | `test_a_deferred_run_takes_its_lock_under_the_movers_gate` |
| cron-jobs run or install opens its lock, the move parks it, the run locks it | none | the run holds a lock no later run looks at | take_lock compares the locked file with the path, opens again and retakes | `test_a_lock_parked_before_the_run_locks_it_is_taken_again` |
| maintenance probe opens the nightly lock, the move parks it | none | the probe cleans under a lock the nightly run does not look at | the probe compares, opens again and retakes | `test_a_lock_parked_before_the_probe_takes_it_is_taken_again` |
| maintenance rotation opens a job's lock, the move parks it | none | the log is truncated under a lock no run looks at | the rotation compares and defers to the next run | `test_a_lock_parked_before_it_is_taken_defers_the_rotation` |
| telemetry push chooses the checkout's state/, start moves it, push runs | state/ entries | a fresh cursor in the checkout: every event goes again | push chooses and runs under a shared lock the move holds alone; push skips while it moves, start waits 60 s at most | `test_a_push_during_the_move_skips_and_writes_no_cursor`, `test_start_waits_for_a_push_that_chose_the_checkout_state` |
| maintenance with a conf naming the old logs/, now a link | none | find reads the link, not the folder: no rotation, a false age finding | check_logs and check_age pass -H | `test_a_log_folder_reached_through_its_symlink_rotates`, `test_an_age_check_on_a_linked_folder_reads_the_folder` |
| night triage clears a stale file in the logs | none | a waiting report record looks stale | the prompt forbids clearing `.unreported` and `.reporting.<run>` records | `test_the_prompt_never_clears_a_waiting_report` |
| repo-sync follow or refresh moves its own checkout back | checkout HEAD | pin_lock.py or satellite_refresh.py gone mid-run | each run copies both into its temp folder before any move | `test_a_move_that_removes_the_lock_helper_still_locks`, `test_a_move_that_removes_the_helper_still_writes_the_finish` |
| cron-jobs run, a report waits, nothing in both | record and log renamed | none | both move; replay reads its own log | `test_a_pending_report_moves_with_its_log_when_nothing_is_in_both` |
| cron-jobs run, checkout moved back under it | none | the move helper is gone | the run logs in the checkout's logs/, as that checkout's code does | `test_a_checkout_without_the_move_helper_logs_where_its_own_code_does` |
| kev run after the checkout moved back and forward | logs/ filled again | log files in both | parked in kev.from-checkout-<time>; kev starts | `test_logs_in_both_places_are_set_aside` |
| kev run, checkout moved back under it | none | the move helper is gone | kev runs the checkout and logs/ beside the wrapper | `test_a_checkout_without_the_move_helper_runs_the_checkout_beside_it` |
| telemetry start after the checkout moved back and forward | none | a store in both | refused before the containers stop; they keep running | `test_an_entry_in_both_is_refused_before_the_containers_stop` |
| telemetry start, checkout moved back under it | none | the move helper is gone | refused before the containers stop | `test_a_missing_move_helper_is_refused_before_the_containers_stop` |
| cron-jobs run from another checkout first | files under HOME | the hub's move finds one in both | the checkout's copy is parked; nothing lost | `test_a_log_in_both_places_is_set_aside_and_the_run_goes_on` |

## Acceptance criteria

- [ ] `make test SUITE=<name>` passes for lib-runtime-move, cron-jobs, kev and telemetry.
- [ ] On the hub after the merge: `local-cron-jobs/logs`, `local-kev/kev` and `local-kev/logs` are links; `telemetry.sh start` leaves `local-telemetry/storage` empty.

## Risks

- A hand-run `cron-jobs.sh` with another HOME moves that checkout's `logs/` to that HOME.
- The move is a rename: a checkout on another disk than HOME refuses and needs a hand move.
