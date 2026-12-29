---
title: machine-setup promote as a Python module with a step journal
created: 2026-12-16
item: sd:13793
---

# Design — promote-python

## Problem

`local-machine-setup/verbs/promote.sh` is about 1,500 lines of POSIX sh.
It moves hub state in steps: `hub.json` aside, a restore, the tailnet
name, the hub role's jobs and agents, then the hand-back (`--undo`) that
deletes the records again. Each step's resume rule lives in `if` blocks
over a `key=value` marker file, and the safety checks before `rm -rf`
(`rt_target`, `undo_snapshot`) are shell text run in child shells. The
repository rule (sd:13526) puts logic that touches state, locks, retries
or JSON in Python with fast unit tests. Today each resume path needs a
full shell fixture of 2,700 lines across three test files.

## Approach

One module, `local-machine-setup/promote.py`, stdlib only, and a thin
`cmd_promote` in `verbs/promote.sh` that execs it with the globals it
needs passed as arguments or environment (`SD_HUB_CONFIG`, `SD_DB`,
`SD_PACK_ROOT`, the marker paths, `APPLY`, `LABEL_PREFIX`).

- **Journal.** The marker stays a `key=value` file at the same path, so a
  run the shell verb left resumes under Python and back. Each write is
  whole and renamed (`os.replace`), as `marker_set` does now.
- **Steps as functions.** `promote` holds steps 1, 3 to 9 and `hold`;
  `undo` holds steps 1 to 6; `drill` keeps its own flow. Each step reads
  the marker, does one move, writes the next step. A dispatcher loops
  until the last step or a refusal. A refusal is one exception type that
  prints `promote: refused: <why>` and exits 1, as `promote_refuse` does.
- **Lanes held.** Step 2 stays outside: the shell entrypoint execs
  `local-repo-sync/refresh_drain.py`, which runs the verb again with
  `REPO_SYNC_LANES_HELD=1`. The module refuses to apply without it.
- **External calls.** Every call (`sd db restore`, `sd db fence`,
  `tailscale`, `launchctl`, `cron-jobs.sh`, `cp -R`) goes through one
  bounded runner: its own process group, killed whole at the bound, the
  bound the shell gives it today. A timeout is a failure, never an
  answer of "not there" (sd:4816).
- **Deletes.** `rt_target` and `undo_snapshot` become Python functions:
  `os.path.realpath`, `os.lstat` for links, `st_dev` for mounts, run in
  a bounded child process because a stalled SMB share hangs `stat`.
- **Unchanged.** `machine-setup.sh promote --help` text, every output
  line the tests and the dashboard read, the marker keys, the exit codes.

Rejected: rewrite step by step inside the shell verb (keeps the fixture
cost); a database-held journal (promote runs while no hub answers).

## Non-goals

- No new step, check or output line; no change to the drill's report.
- No change to `refresh_drain.py`, the pack's `sd db` verbs or the
  satellite and cron stages that step 8 runs.
- The shell tests stay until the Python tests cover each row below;
  then the slow shell cases that only test resume paths go.

## Failure table

Steps are as `promote --help` numbers them. "Test" names the unit test
the module lands with, written to fail first; the shell case that covers
the row today is in brackets.

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| 1 preflight | none | hub answers, no hub.json, a database here, a NOT-READY line | refuse, nothing moved | `test_preflight_refusals` [`test_step_1_refuses_*`] |
| 2 drain | lane locks held by the drain | a ship lock held | refuse, nothing moved | `test_apply_without_held_lanes_refuses` [`test_a_held_ship_lock_stops_the_drain_and_nothing_moves`] |
| 3 marker | marker written, step=4 | killed mid-write | `.new` file only, or a marker with no step: removed, start again | `test_marker_with_no_step_starts_again` [`test_killed_inside_step_3_*`] |
| 4 hub.json aside | `moved` recorded, then the rename | killed between record and rename | rerun renames if hub.json is still there | `test_killed_after_the_record_moves_once` [`test_killed_after_the_marker_*`] |
| 5 restore | `sd.db` written; snapshot, taken, released, unread recorded | restore fails with no db | hub.json back, marker gone | `test_failed_restore_puts_hub_json_back` [`test_killed_after_the_move_a_rerun_restores`] |
| 5 restore | as above | fails after writing the db, or killed | marker stays at 5; rerun restores again | `test_failed_restore_after_the_write_stays_at_5` |
| 6 seed | `<dest>/<snapshot>.seeding` copied, renamed | copy stalls or is killed | `.seeding` deleted under rm proof, copied again | `test_cut_seed_is_copied_again` [`test_a_seed_cut_short_is_copied_again`, `test_a_stalled_seed_copy_*`] |
| 6 hold names | empty folders for today's NAS names | a NAS root does not list | refuse at 6; rerun | `test_stalled_hold_stops_at_6` [`test_a_stalled_hold_at_the_seed_stops_at_step_6`] |
| 7 tailnet name | `tailscale set --hostname` | a peer holds the name; fence not holder after | refuse with the console step; rerun | `test_peer_name_stops_at_7`, `test_unset_hub_name_refuses_before_the_name` |
| 8 hub role | stages run: cron, agents, sd | a stage fails part way; launchd did not load a job | refuse at 8; rerun installs the rest | `test_stage_failure_stays_at_8` [`test_a_stage_that_fails_part_way_*`] |
| 9 prove | none, or step back to 8 | label not loaded; no session; dashboard or route down | marker back to 8, or refuse at 9; rerun | `test_lost_label_sends_back_to_8`, `test_dashboard_down_sends_back_to_8` |
| hold | empty name folders | a NAS root unlisted | marker `step=hold`; rerun once it lists | `test_hold_until_nas_lists` |
| undo 1 stop role | role jobs and agents stopped; hand-back snapshot on the NAS | a job will not stop; snapshot fails | role started again, nothing deleted | `test_undo_snapshot_failure_restarts_the_role` [`test_a_snapshot_that_fails_*`] |
| undo 1 hub.json back | hub.json renamed back | killed before or after the rename | before: new snapshot; after: keep the recorded one | `test_undo_killed_around_hub_json` [`test_killed_*_hub_json_went_back_*`] |
| undo 2 name | tailnet name given up | `tailscale set` fails | refuse; rerun | `test_undo_name_failure_stays_at_2` |
| undo 3 checks | none | new hub does not serve the snapshot | refuse, nothing deleted | `test_undo_checks_gate_the_delete` |
| undo 4 delete | records and proven snapshots deleted | killed mid-delete; a path off HOME, on the NAS, with a newline, a link | rerun deletes the rest; a path it cannot place stops the run | `test_undo_delete_proofs` [`test_killed_mid_delete_*`, `test_a_root_with_a_newline_*`] |
| undo 5 satellite | satellite stage run, own build-dispatch back | stage fails or its dry run shows drift | refuse at 5; rerun | `test_undo_satellite_proof_stays_at_5` |
| undo 6 prove | marker removed | an item still there | refuse; marker kept | `test_undo_left_item_refuses` |
| drill | `DRILL_HOME` made and removed | killed before cleanup; restore stalls | next drill removes a home with the drill mark; one without stays | `test_drill_leftover_home` [`test_killed_before_cleanup_*`] |

## Slices

1. This design, alone (ruling #138197).
2. After the operator approves it: `promote.py` with the unit tests
   above, each failing first, and `cmd_promote` as a thin exec. The
   shell tests run unchanged against it.
3. Drop the shell cases the unit tests now cover, keeping one end-to-end
   run of promote, undo and drill.

## Acceptance criteria

- [ ] `sd-docs-lint` passes on this page.
- [ ] Slice 2: `machine-setup.sh promote --help` output is byte for byte
  the same; `make test SUITE=machine-setup-2`, `-6`, `-7` and `-8` pass;
  each table row names a unit test that failed before its code.

## Risks

- A marker written by the shell verb and read by Python must parse the
  same: values may hold spaces; the parser splits on the first `=` only.
- Output wording is an interface (tests, the dashboard, the operator's
  notes); a byte-for-byte comparison per step guards it.
- A run killed mid-upgrade (shell verb, then Python) resumes from the
  shared marker; slice 2 tests that with a marker the shell wrote.
