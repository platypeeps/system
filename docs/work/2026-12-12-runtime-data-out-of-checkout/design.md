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

`lib/runtime_move.py` does each move: under a flock, one rename per entry
(open files, flocks and FIFOs keep their inodes); an entry in both is
refused and stays. The old folder stays a real folder with its tracked
`.gitkeep`: a link there stopped an older pin's checkout. Only `--link`,
for the untracked Kev clone, renames a folder whole and leaves a symlink.

A move runs only under a HOME that holds the checkout. A test runner's
temporary HOME, which it deletes after, owns none of the checkout's data:
cron-jobs and kev then use the folders in the checkout, and move nothing.

- cron-jobs: every run whose checkout `logs/` holds files moves them
  first, with `--aside`: a file in both places is parked beside the
  target, so no run stops.
  With a report waiting in the checkout's `logs/` and a file in both, the
  run checks first (`--check`) and stops with nothing moved: the record
  names a byte offset in its own log.
- kev: with `KEV_DIR` unset, every run moves the checkout with `--link`
  (the venv's editable install names the old path) and the files of
  `logs/` with `--aside`.
- telemetry: `start` and `update` stop the containers, then move without a
  link; the compose files mount the new paths. Until then the readers read
  both places, and `push` keeps the cursor where it is: in this folder's
  `state/` or the one of `../local-genai-traces`, whichever holds files.

Rejected: copy then delete. It doubles 2 GB on disk and leaves a window where
two copies take writes.

A checkout can move back: a satellite follows a hub pin that went back, or
a merge is reverted. Every tracked folder is still a folder, so Git checks
the older pin out, and older code fills `logs/` again. The next forward
move parks such logs (`--aside`). Telemetry checks first (`--check`) and refuses before
it stops the containers. A run that finds the helper gone uses the folders
in the checkout, as that checkout's code does.

## Non-goals

- The frozen Docker wrappers keep their `storage/` and `volumes/` folders.
- The pack dashboard reads `local-cron-jobs/logs`, which no link serves;
  pack sd:13789 moves it to the new path. Until it lands the toolbox shows
  no last run and no failures.

## Failure table

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| cron-jobs run, target missing | `logs/` files renamed one each | killed mid-move | next run moves the rest under the same locks; `logs/` keeps its `.gitkeep` | `test_the_checkout_logs_move_to_the_state_folder_once` |
| any cron-jobs or kev verb under a test runner's HOME | none | the move put the checkout's logs, reports and the Kev clone in a HOME the runner deletes | a HOME that does not hold the checkout moves nothing; the run uses the checkout's folders | `test_a_home_that_does_not_hold_the_checkout_moves_nothing` (cron-jobs, kev) |
| repo-sync moves the checkout back to an older pin | checkout HEAD | a link at a tracked `logs/` aborted `git switch --no-overwrite-ignore` | tracked folders stay folders with `.gitkeep`; only the ignored Kev clone is a link | `test_the_older_pin_checks_out_over_the_moved_layout` |
| cron-jobs run under a plist from before the move | launchd's new `<job>.log` in `logs/` | the plist names the checkout's log | the run parks it and tees to LOG_DIR; install and uninstall map that path to LOG_DIR's lock; the nightly reinstall ends it | `test_install_refuses_while_a_run_holds_the_lock` |
| two runs at once | either | both try to move | flock: the second waits, then finds nothing left to move | `test_a_second_caller_waits_for_the_lock` |
| job running on the old path | open log, flock | files renamed under it | same inodes; the move waits while a run holds its lock there | `test_an_open_file_keeps_writing_after_the_move`, `test_a_run_that_holds_its_lock_defers_the_move` |
| kev run | checkout and `logs/` renamed | killed between the two | next run moves the other; the link keeps the venv | `test_a_checkout_beside_the_wrapper_moves_once_and_leaves_a_link` |
| kev run | target already a checkout | `pyproject.toml` in both | exit 1 naming it; nothing moved | `test_a_move_that_is_refused_fails_naming_it` |
| telemetry start | containers down, entries renamed | Docker does not stop | nothing moves, start exits 1 | `test_nothing_moves_when_the_containers_do_not_stop` |
| telemetry start | entries renamed | SQLite drops `-shm` mid-move | entry skipped | `test_an_entry_gone_since_the_listing_is_skipped` |
| telemetry start | entries renamed | entry in both | refused; nothing starts | `test_an_entry_in_both_places_is_refused_and_kept` |
| telemetry push before start | none | a cursor under HOME | push uses the checkout's cursor until start moves it | `test_push_keeps_the_checkout_cursor_until_start_moves_it` |
| telemetry push before start | push.lock, cursor | a lock under HOME while state/ holds one | push writes in the checkout's state/ while it holds anything; start moves all | `test_a_push_before_start_leaves_nothing_in_both_places` |
| telemetry push before start, state only in ../local-genai-traces | push.lock, cursor | push chose HOME, a second push.lock; start refused | push chooses the legacy state/ that holds files, as adopt reads them; adopt holds that push.lock too | `test_a_push_before_start_uses_the_state_of_the_folder_before_the_rename` |
| maintenance probe once cron-jobs moved its logs | the job's flock | logs/ holds only `.gitkeep` | the probe locks under HOME, where the runs lock | `test_once_cron_jobs_moved_its_logs_the_probe_locks_under_home` |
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
| maintenance with a conf naming a log folder that is a link | none | find reads the link, not the folder: no rotation, a false age finding | check_logs and check_age pass -H | `test_a_log_folder_reached_through_its_symlink_rotates`, `test_an_age_check_on_a_linked_folder_reads_the_folder` |
| night triage clears a stale file in the logs | none | a waiting report record looks stale | the prompt forbids clearing `.unreported` and `.reporting.<run>` records | `test_the_prompt_never_clears_a_waiting_report` |
| repo-sync follow or refresh moves its own checkout back | checkout HEAD | pin_lock.py or satellite_refresh.py gone mid-run | each run copies both into its temp folder before any move | `test_a_move_that_removes_the_lock_helper_still_locks`, `test_a_move_that_removes_the_helper_still_writes_the_finish` |
| cron-jobs run, a report waits, nothing in both | record and log renamed | none | both move; replay reads its own log | `test_a_pending_report_moves_with_its_log_when_nothing_is_in_both` |
| cron-jobs run, checkout moved back under it | none | the move helper is gone | the run logs in the checkout's logs/, as that checkout's code does | `test_a_checkout_without_the_move_helper_logs_where_its_own_code_does` |
| kev run after the checkout moved back and forward | logs/ filled again | log files in both | parked in kev.from-checkout-<time>; kev starts | `test_logs_in_both_places_are_set_aside` |
| kev run, checkout moved back under it | none | the move helper is gone | kev runs the checkout and logs/ beside the wrapper | `test_a_checkout_without_the_move_helper_runs_the_checkout_beside_it` |
| telemetry start after the checkout moved back and forward | none | a store in both | refused before the containers stop; they keep running | `test_an_entry_in_both_is_refused_before_the_containers_stop` |

Readers and writers outside the moving tool that hold the old path or
old state (lane round 3 class): an installed config, a rollback to the
base, another tool's reader. Enumerated with a grep of the old paths
(`local-cron-jobs/logs`, `local-kev/logs`, `local-telemetry/state`,
`local-genai-traces/state`) and of each tool the change touched.

| Holder | Old path or state | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| installed maintenance.conf, `logs` rule | `~/repos/system/local-cron-jobs/logs` or `local-kev/logs` | the folder holds only `.gitkeep`: live logs grow uncapped | maintenance applies the rule to the HOME folder too (moved_home) | `test_a_rule_for_a_moved_checkout_log_folder_rotates_its_home_folder` |
| installed maintenance.conf, `age` rule | the same folders, or a file in them | nothing writes there: a false "not touched" | touched when either place is | `test_an_age_rule_for_a_moved_checkout_log_folder_reads_its_home_folder` |
| installed cron plists | StandardOutPath in the checkout's `logs/` | launchd makes a log there each run | parked by the run; install maps the lock; the nightly cron stage reinstalls | `test_a_log_in_both_places_is_set_aside_and_the_run_goes_on`, `test_install_refuses_while_a_run_holds_the_lock` |
| installed kev plist | StandardErrorPath in `local-kev/logs` | launchd makes `kev.err.log` there at each start | kev.sh parks it (`--aside`); `kev.sh agent-install` re-renders the plist | `test_logs_in_both_places_are_set_aside` |
| rollback to the base, cron-jobs runs | logs and records in `logs/` | files in both on roll forward | parked; a waiting report or held lock defers the move | `test_a_log_in_both_places_is_set_aside_and_the_run_goes_on`, `test_a_pending_report_defers_the_move_and_the_run_goes_on` |
| rollback to the base, kev runs | `kev/` and `logs/` | the base's kev.sh needs `kev/` beside it | the link serves `kev/`; logs in both are parked | `test_the_older_pin_checks_out_over_the_moved_layout`, `test_logs_in_both_places_are_set_aside` |
| rollback to the base, scheduled push | `state/push.lock` and a fresh cursor in the checkout | start and update refused both as in both places | adopt moves state records with `--newer`: the newer stays, the older is parked | `test_a_rollback_and_its_push_never_stop_start`, `test_of_two_cursors_the_newer_one_under_home_stays` |
| rollback to the base, start or update | `state/started` and a new store in `storage/` | records and data in both | records: the newer stays; data: refused before the containers stop, for the operator | `test_a_rollback_and_its_push_never_stop_start`, `test_an_entry_in_both_is_refused_before_the_containers_stop` |
| rollback to the base, repo-sync | the tracked folders | a link aborted the switch | tracked folders stay folders | `test_the_older_pin_checks_out_over_the_moved_layout` |
| containers started before the move | bind mounts of the checkout's `storage/` | they write there until start or update | status, archive and tail read all three places | `test_status_reads_the_record_and_backlog_left_in_the_checkout` |
| weekly digest, nightly review, doctor gate stamp | read `~/.local/state/system/cron-jobs/logs` | records still in the checkout are not read | each runs as a cron job, whose run moves the logs first; the doctor stamp only adds a note | `test_the_checkout_logs_move_to_the_state_folder_once` |
| night triage | may clear files only under HOME | a stale file left in the checkout stays | none needed: it clears less, never a waiting report | `test_the_prompt_never_clears_a_waiting_report` |
| kev `.env` with its own `KEV_DIR` | an operator's checkout path | none | nothing moves | `test_a_kev_dir_from_the_config_moves_nothing` |
| pack dashboard toolbox | reads `local-cron-jobs/logs` | no last run, no failures | pack sd:13789 (P2, ready) | none here: another repository |
| a checkout path with a space | kev.sh split its move pairs on spaces | the move named wrong paths and nothing ran | pairs by name | `test_the_checkout_and_logs_move` (ACheckoutPathWithASpace) |
| telemetry start, checkout moved back under it | none | the move helper is gone | refused before the containers stop | `test_a_missing_move_helper_is_refused_before_the_containers_stop` |
| cron-jobs run from another checkout first | files under HOME | the hub's move finds one in both | the checkout's copy is parked; nothing lost | `test_a_log_in_both_places_is_set_aside_and_the_run_goes_on` |

## Acceptance criteria

- [ ] `make test SUITE=<name>` passes for lib-runtime-move, cron-jobs, kev and telemetry.
- [ ] On the hub after the merge: `local-cron-jobs/logs` and `local-kev/logs` hold only `.gitkeep`; `local-kev/kev` is a link; `telemetry.sh start` leaves only `.gitkeep` in `local-telemetry/storage` and `state`.

## Risks

- A plist from before the move names the checkout's `logs/` until it is reinstalled (machine-setup's nightly cron stage, or `cron-jobs.sh install`): each run parks launchd's new log there.
- The move is a rename: a checkout on another disk than HOME refuses and needs a hand move.
