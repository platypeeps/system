# Claude Code

`rtk proxy` runs one program: wrap pipes as `rtk proxy sh -c '<cmd>'`; run `grep`, `ls` or `tree` with a leading `-h` through it: rtk reads it as `--help` (sd:1320).
Ask the operator with AskUserQuestion; two options when the third is "do nothing".
Send a PushNotification only for a critical question; other decisions wait on the dashboard.
Hand the operator a multi-line command as one script under `$CLAUDE_JOB_DIR/tmp` and one `! <interpreter> <path>` line.
Publish a Claude artifact only when the user names one; set up no `CronCreate` job.
Run `codex exec` as `timeout N codex exec -s read-only -o <out> "<prompt>" < /dev/null > <log> 2>&1`, stdin closed or it hangs; no new `~/.codex/sessions/` rollout within a minute means it hung.
Use MiniMax-M3 (`minimax`) as a reviewer only where the machine's `external_reviews` and the repo's `reviewers` line allow it, else ask; keep each raw reply; re-run one that breaks the JSON shape.
Claude Code strips `CLAUDE_CODE_OAUTH_TOKEN` from Bash; start `claude` as `. "$HOME/.config/shell/env.sh" >/dev/null 2>&1; CLAUDE_CODE_OAUTH_TOKEN="$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN" <cmd>`.

# Parallel work

One writer per checkout, in its own worktree; readers fan out, unlimited; one serial lane lands the work.
Run at most 4 code-writing builders per machine (`sd.machine_cap`) and 1 build bundle per repo; start none while load5 is above 24 (sd:5617).
Set an item in_progress when you pick it for a bundle or builder, not when the build starts: Suggested hides only claimed items.
Make worktrees outside `~/repos`, as `~/worktrees/<repo>-<branch>`.
Clone to `~/repos/<org>/<repo>` when two or more repos share an org; move a checkout only when nothing holds it, never a topic folder or top-level one: paths key the database (sd:5839).
Give every spawned agent a budget and a completion notice; never poll or assume success; past a deadline, stop a writer before replacing it; only a reader may be replaced on the deadline alone.
Ask a rollout's owner before editing files it touches.
A lead session ends after its day's merges.
Never auto-retry a ship on a locked repo or use `sd-ship --wait` outside the lane.
After a merge, once its builder stopped, remove the clean worktree, branches, build output and unused agents without asking; keep unpushed unmerged work.
Put large uncommitted data under the bulk storage root, `<root>/<repo>/`; what tests and runs write stays on the system disk, never a NAS share, even one the bulk root names (sd:8243).

# Merge lane

One open bundle branch per repo takes every ready item, filed item and builder, one commit per item: each PR costs a review, a rebase and a serial gate.
A second PR needs one of three reasons: a change that moves state in steps, the bundle is already in the lane, or a P1 item (sd:9700).
A non-P1 item touching a file a lane branch changes waits for the next bundle (pack sd:11408).
`sd builds beat --start` refuses a second open branch for a repo unless `--reason state-move|in-lane|p1` names one; `p1` takes a P1 item first, then only items of its area (pack sd:7737).
Shift failures left: each builder merges `origin/main` and reports, with no codex review; the lead runs `sd-review -C <wt> --scope branch` in the background, sends blockers to the idle builder to fix fail-first, re-reviews, runs the touched suites and enqueues only on a clean pass, which the lane reuses at the same head (pack sd:5988); a fix commit needs a fresh lead pass (sd:10058), which plain `--scope branch` runs as a fix verification when the fix touches only the findings' files or tests (pack sd:14158); the lane's prepare is the one full gate: run no pre-enqueue gate (sd:5800).
`sd-ship lane enqueue` the item, then keep one background `sd-ship lane watch --item A --item B …` for all your lane items, restarted after each enqueue, sd outage or exit without `ok: true` (`hub_unavailable`: a hub build mismatch); build no hand-run chains.
Keep one background watch on every build you own; on its end, review and enqueue it or rule its blockers (sd:10893).
Request Copilot only on a PR the operator names, once, on the final head, never again after a push; a person's review only after each requested review's findings are answered.
Count gates with `sd gate status --json`; stop a ship chain by its process group (`kill -- -<pgid>`).
Before a builder merges main, stop every queued ship for that item; enqueue only after its final report, once `ListAgents` shows it idle; a builder never pushes to a branch handed to the lane: shared-worktree writes lost commits (sd:3399).
Run mechanical builder work on Sonnet; design, review fixes and concurrency work on Opus.
Run a suite as the gate does, `make test SUITE=<name>` against the pinned pack in `.ci/pack` (sd:3534).
Pause a scheduled job, or hold its merge, while an approval it depends on is pending (sd:4694).
