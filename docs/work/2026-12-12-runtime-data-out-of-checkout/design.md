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

- cron-jobs: every run moves `logs/` first, with `--link`. A refused move
  fails the run naming the file.
- kev: with `KEV_DIR` unset, every run moves the checkout and `logs/`, with
  `--link`; the venv's editable install names the old path.
- telemetry: `start` and `update` stop the containers, then move without a
  link; the compose files mount the new paths. Until then the readers read
  both places, and `push` keeps the cursor where it is.

Rejected: copy then delete. It doubles 2 GB on disk and leaves a window where
two copies take writes.

## Non-goals

- The frozen Docker wrappers keep their `storage/` and `volumes/` folders.
- The pack dashboard reads `local-cron-jobs/logs`, which the link serves; a
  pack item moves it to the new path.

## Failure table

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| cron-jobs run, target missing | `logs/` renamed whole | killed before the link | next run: old path gone, target exists, nothing to move; old-path writers fail until the link exists | `test_the_checkout_logs_move_to_the_state_folder_once` |
| cron-jobs run, target exists | entries renamed one by one | a file in both | refused, stays in both places, every run exits 1 naming it | `test_a_log_in_both_places_fails_the_run_naming_it` |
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
| cron-jobs run from another checkout first | files under HOME | the hub's move finds one in both | refused naming it, nothing lost; move or remove one | `test_a_log_in_both_places_fails_the_run_naming_it` |

## Acceptance criteria

- [ ] `make test SUITE=<name>` passes for lib-runtime-move, cron-jobs, kev and telemetry.
- [ ] On the hub after the merge: `local-cron-jobs/logs`, `local-kev/kev` and `local-kev/logs` are links; `telemetry.sh start` leaves `local-telemetry/storage` empty.

## Risks

- A hand-run `cron-jobs.sh` with another HOME moves that checkout's `logs/` to that HOME.
- The move is a rename: a checkout on another disk than HOME refuses and needs a hand move.
