---
title: A busy lane defers the post-merge refresh; a hub tick runs it as one paired refresh
created: 2026-12-12
item: sd:13508
---

# Design — deferred-post-merge-refresh

## Problem

`make post-merge` runs `REPO_SYNC_LANES_ONLY=1 REPO_SYNC_DRAIN_WAIT=420 repo-sync.sh refresh <system>` (Makefile:32).
The refresh drains every lane (`refresh_drain.py`), so a busy sd-workflow lane holds it past 420 s.
It then refuses with nothing moved, and system stays behind origin/main until a hand or nightly refresh.
Each refusal leaves an unresolved Post-merge action note (sd:13475 #124286, sd:13477 #124426).

Two builds tried to fix this by replaying each deferred path's own `make post-merge` later (build/sd-3538, build/sd-3602).
They ran 12 review rounds without converging.
Each round found another order or hold case between the two per-path replays, all of one class (ruling #125948):
the replay decided on local state that could be stale, such as an unfetched origin ref, a claim, or a held pack.

## Approach

Keep full-lane safety (operator ruling #124597, grill Q2): the drain still holds every lane.
Change only what happens when it cannot.

1. **Post-merge defers.** When the drain refuses because a lane stays busy, post-merge writes one marker, `<state>/repo-sync/refresh-deferred`.
   It then prints a `deferred` line and exits 0.
   The marker names no path and no sha: it says only "a merge landed; refresh the hub pair".
   Any other refusal fails as today.
2. **A hub tick runs the paired refresh.** `repo-sync.sh follow` on the hub, run by `repo-sync-follow.job` every 5 minutes, does nothing without the marker.
   With it, the tick runs the existing `refresh <system> <pack>` through the drain, with `REPO_SYNC_LANES_ONLY=1 REPO_SYNC_DRAIN_WAIT=60`.
   Once the marker is over 2 h old, the tick waits up to 45 minutes instead (sd:16263): on a busy hub the 60 s tries never met a gap.
   That refresh already fetches and plans both checkouts before it stops a service (repo-sync.sh:1820).
   It moves both or neither (:1830), records the intent marker before a schema move, and settles or rolls back (:1876).
   So the replay inherits every pair rule instead of re-deriving them per path.
3. **The marker goes only on success.** The tick deletes the marker only when that refresh exits 0.
   A hand `refresh` that moves both hub checkouts and exits 0 deletes it too.
   There is no claim file. `refresh.lock`, which the drain already takes, is the only exclusion.
4. **After a refresh that passed, the tick finishes post-merge.** It runs `agent-prompt.sh refresh --apply`, then `dashboard.sh health --wait 30`, as post-merge's last two lines do.
   A failed prompt refresh reports once with `SD_REPORT_ATTENTION: data safe` and does not re-queue the refresh (confirmed in note #126809).
5. **Fetches fail fast in a tick.** The tick's git runs with `GIT_TERMINAL_PROMPT=0` and `GIT_SSH_COMMAND='ssh -o BatchMode=yes'`.
   An empty SSH agent after a reboot then fails at once, not at the 300 s bound.
   It retries once over https, as `follow_fetch` does on a satellite, since system and the pack are public.

Rejected: per-path replay of `make post-merge` (build/sd-3538 and build/sd-3602).
It must order system before the pack and hold the pack on system's state, and that state can be stale.
Twelve rounds of fixes covered one instance at a time.
Rejected: scoping the drain to the merged repository's lane. Ruling #124597 keeps full-lane safety.

## Non-goals

- No change to `refresh` itself, to the drain, or to how a satellite follows hub-pin.
- No retry of a refused prompt target. It stays refused until someone captures it (note #126809).
- Installed agent instructions lagging after merges that never refresh (blocker 2105) predate this change (ruling #126965).
  This design covers them only because the tick runs the prompt refresh post-merge would have run.

## Failure table

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| post-merge drain | nothing | lanes busy past 420 s | write the marker, exit 0; the tick refreshes | `test_post_merge_busy_lane_writes_marker_and_exits_0` |
| post-merge marker write | `refresh-deferred` (tmp + mv) | the write fails | exit 1 with the refusal, as today | `test_post_merge_marker_write_fails_exits_1` |
| post-merge drain | nothing | any other refusal (dirty checkout, intent left) | exit 1 as today; no marker | `test_post_merge_other_refusal_writes_no_marker` |
| tick, no marker | nothing | – | exit 0, "nothing deferred" | `test_hub_follow_without_marker_does_nothing` |
| tick drain | nothing | lanes busy past 60 s | marker stays; exit 0 with a `deferred` line; an attention line once the marker is over 6 h old | `test_hub_follow_busy_keeps_marker`, `test_hub_follow_old_marker_reports_once` |
| tick fetch | nothing (plan only) | SSH agent empty after a reboot | BatchMode fails fast, then https; if both fail, the marker stays and the next tick retries | `test_hub_follow_empty_agent_fails_fast_and_keeps_marker` |
| tick refresh, plan | nothing | one hub checkout refused (dirty, fetch failed) | refresh holds both (:1830); the marker stays | `test_hub_follow_one_refused_moves_neither` |
| tick refresh, move and settle | checkouts, intent marker, services stopped | killed or failed mid-move | refresh's own intent recovery on the next run; the marker stays until a refresh exits 0 | `test_hub_follow_killed_mid_move_retries` |
| tick refresh, restart | services | `start_consumers` fails; the pair is at origin | refresh exits 1, so the marker stays; the next tick's refresh restarts what `refresh-stopped` lists (blocker 2184) | `test_hub_follow_failed_restart_keeps_marker_and_restarts` |
| tick, after the refresh | marker deleted | the delete fails | the next tick refreshes again, a no-op move; reported if it repeats | `test_hub_follow_marker_delete_fails_reports` |
| tick, prompt refresh | `~/.claude` and agent files | refused or failed | one data-safe attention line; no re-queue | `test_hub_follow_prompt_failure_reports_once` |
| hand refresh of both hub checkouts | marker deleted on exit 0 | – | the tick sees no marker | `test_hand_refresh_clears_marker` |

## Slices

1. **system PR: the code and its tests.** Post-merge deferral, hub `follow` running the paired refresh, the marker rules, and the fetch settings.
   This leaves every machine as it is until the hub runs the follow job: a satellite's `follow` is unchanged.
   Reuse from build/sd-3538 only the marker path and the tests that still fit. Its per-path replay code does not carry over.
2. **Hub config (lead, outside the repo).** Copy `local-cron-jobs/examples/repo-sync-follow.job` to `<config>/cron-jobs/jobs/<hub host>/` and install it.
   Until this lands, a deferral waits for the nightly refresh, which is no worse than today.

## Acceptance criteria

- [ ] `make test SUITE=repo-sync` passes, and each test named in the failure table exists and failed before its fix.
- [ ] A fail-first test proves post-merge exits 0 with the marker while an unrelated lane holds its runner lock (the item's original check).
- [ ] On the hub, with the follow job installed, a merge made while the pack lane is busy moves system within 5 minutes of the lane going idle. The job report shows the `deferred` line, then `refresh : done`.

## Risks

- A marker that never clears (a refresh that keeps failing) retries every 5 minutes.
  This is accepted, because each retry is a full paired refresh that moves nothing when nothing changed.
  The 6 h attention line names the problem.
- The tick refreshes origin's current default branch, not the sha that merged.
  If a later merge lands first, the tick moves to that later commit, which is what post-merge would do by then.
- The https fallback depends on system and the pack staying public.
  If one turns private, the fallback fails and the marker stays, which is safe.
