---
title: One reclaim step for the gate RAM disk and the Xcode hold
created: 2026-12-16
item: sd:14456
---

# Design — tmpdisk-reclaim

## Problem

Five helpers decide when the gate RAM disk may be made again, or when an
Xcode or Command Line Tools install may run:

- `lib/gate_busy.py` reads `sd gate status --json`;
- `lib/toolchain_busy.sh` adds a `pgrep` for compilers (the Xcode hold);
- `local-machine-setup/tmpdisk_holders.py` names who holds a busy disk;
- `MACHINE_SETUP_TMPDISK_DRAIN` waits up to 45 min for gates to leave;
- `local-cron-jobs/examples/tmpdisk-hourly.job` retries each hour with a
  600 s drain, so one free slot a day reclaims the disk.

The drain and the hourly job guess at "is a gate running" from folders on
the disk; the Xcode hold already asks the gate status directly. Two ways
to answer one question.

## Approach

One Python module, `lib/reclaim.py`, with one test file
(`lib/tests/test_reclaim.py`):

- `reclaim.py idle [--mas-id ID]`: exit 0 when no gate holds or waits for
  a slot and no compiler runs; else exit 1 with the reason on stdout. An
  unreadable gate status or process list is busy. With `--mas-id`, an id
  that is not Xcode's is idle at once. Callers read any nonzero exit as
  busy, so a crash holds the install or the reclaim.
- `reclaim.py holders MOUNT`: the old `tmpdisk_holders.py`, lsof on stdin.

Callers:

- tmpdisk stage: before it takes the ready mark, it asks `idle`; busy is
  `SKIP` (no drift, no report). Idle, it takes the mark, waits the 5 s
  grace and looks once. When a process holds a file under each entry
  (lsof), they are consumers that are not gates, such as test runs:
  `SKIP`. A holder of the root or the markers counts for no entry. An
  entry no process holds, or a detach that exits 16, is a failed reclaim: `DIFFERS` and
  the attention line, as before. No drain loop.
- maintenance and `machine-setup upgrade`: the Xcode and Command Line
  Tools hold calls `idle`; the reasons keep their wording.

The drain knob, `TMPDISK_SHORT_DRAIN`, the hourly job and the satellite
refresh's `MACHINE_SETUP_TMPDISK_DRAIN=0` go. The nightly update and the
satellite refresh are the two runs that reclaim.

Rejected: keep the drain and the hourly job and only move code into one
module (ruling #138196 chose the behaviour change).

## Non-goals

- The RAM disk stays (rulings #43493, #84988).
- The disk create, remount, lock and `sd.tmp_disk` key logic is unchanged.

## Failure table

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| busy check | none | gate or build runs | `SKIP`, mark kept; next run tries | `test_a_running_gate_skips_before_the_mark`, `test_a_running_build_skips` |
| busy check | none | `sd` or `pgrep` hangs or fails | counted busy, `SKIP`; killed at 60/30 s with its group | `test_reclaim.Idle.test_a_hung_status_is_busy`, `test_unreadable_*` |
| take mark | `.tmpdisk-ready` removed | TERM, INT or HUP in the grace | trap gives the mark back, frees the lock | `test_a_stop_in_the_grace_gives_the_mark_back` |
| look | none | each entry held by a process under it | mark back, `SKIP` naming holders | `test_an_entry_a_process_holds_is_a_skip` |
| look | none | entry no process holds | mark back, `DIFFERS` + attention | `test_a_hidden_entry_keeps_the_disk` |
| look | none | only the root or a marker is held (fseventsd, mds, a cwd) | `DIFFERS`: that holder proves no entry in use | `test_a_marker_or_root_holder_does_not_hide_an_abandoned_entry`, `Unheld.test_only_the_entry_s_own_holder_counts` |
| look | none | one entry held, another not | `DIFFERS` naming the unheld one | `test_a_held_entry_does_not_hide_an_abandoned_one` |
| last look | root closed | late entry, unrelated holder | mark back, `DIFFERS` | `test_an_unrelated_holder_does_not_hide_a_late_entry` |
| look | none | lsof fails or times out | nothing held: `DIFFERS` | `Unheld.test_only_the_entry_s_own_holder_counts` (empty input) |
| close root | root loses write bits | stop here | next run's remount opens and marks it | `test_stopped_after_the_root_closed_the_next_run_opens_and_marks_it` |
| detach | disk gone | exit 16 | mark back, `DIFFERS` + holders line | `test_a_busy_detach_keeps_the_disk_and_its_key` |
| detach | disk gone | stop before create | next run makes the disk | `test_stopped_after_the_detach_the_next_run_makes_the_disk` |
| Xcode hold | none | gate starts between two installs | each install asks again | `test_a_gate_that_starts_between_the_installs_defers_the_second` |

## Acceptance criteria

- [ ] `make test SUITE=lib`, `maintenance`, `machine-setup-4` and
  `repo-sync-1` pass.
- [ ] `lib/gate_busy.py`, `lib/toolchain_busy.sh`,
  `local-machine-setup/tmpdisk_holders.py` and
  `local-cron-jobs/examples/tmpdisk-hourly.job` are gone; no tracked
  file but this design names `TMPDISK_DRAIN`.

## Risks

- A machine whose config holds an installed copy of `tmpdisk-hourly.job`
  keeps it; the cron stage reports it `DIFFERS` as a job no profile
  names. The operator deletes `<config>/cron-jobs/jobs/tmpdisk-hourly.job`
  once. Its command still works: the stage ignores the old variable.
- A gate that runs at every nightly slot keeps the disk unreclaimed with
  no report, only `SKIP`. Accepted by the ruling; the helper's size line
  stays visible each night.
- A broken `sd gate status` holds the reclaim and the Xcode install
  forever, each a `SKIP` or a deferred line naming why.
