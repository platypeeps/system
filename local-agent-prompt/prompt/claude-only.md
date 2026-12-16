# Claude Code

`rtk proxy` runs one program, not a shell: wrap pipes as `rtk proxy sh -c '<cmd>'`; run `grep`, `ls` or `tree` with a leading `-h` through it: rtk reads that as `--help` (sd:1320).
Load deferred GitHub MCP schemas first, in one call: `ToolSearch("select:mcp__github__pull_request_read,...")`.
Ask the operator with AskUserQuestion, one question per call; two options when the third is "do nothing".
Notify the operator (PushNotification) only for a critical question; other decisions wait on the dashboard.
In a long tool run, send the operator one status line every three tool batches.
Hand the operator a multi-line command as one script under `$CLAUDE_JOB_DIR/tmp` and one `! <interpreter> <path>` line.
Never publish a Claude artifact unless the user asks for one by name; never set up a `RemoteTrigger` routine or `CronCreate` job.
Run `codex exec` as `timeout N codex exec -s read-only -o <out> "<prompt>" < /dev/null > <log> 2>&1`: without `< /dev/null` it waits on stdin forever; no new `~/.codex/sessions/` rollout within a minute means it hung.
Use MiniMax-M3 (`minimax`) as an independent reviewer only where the machine's `external_reviews` and the repo's `reviewers` line allow it or the operator OKs it, else ask; keep each raw reply; re-run one that breaks the JSON shape.
Claude Code strips `CLAUDE_CODE_OAUTH_TOKEN` from Bash; env.sh exports it as `CUSTOM_CLAUDE_CODE_OAUTH_TOKEN`: set it on the line that starts `claude`: `. "$HOME/.config/shell/env.sh" >/dev/null 2>&1; CLAUDE_CODE_OAUTH_TOKEN="$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN" <cmd>`. Never copy it into a file or log.

# Parallel work

One writer per checkout, in its own worktree; readers fan out, unlimited; one serial lane lands the work.
Run at most 4 code-writing builders at once per machine (`sd.machine_cap`) and 1 build bundle per repo (pack sd:8158); start none while load5 is above 24 (sd:5617).
Set an item in_progress when you pick it for a bundle or builder, not when the build starts: Suggested hides only claimed items.
Make worktrees outside `~/repos`, such as `~/worktrees/<repo>-<branch>`; a writer for another repo makes its worktree with `git -C <repo> worktree add`.
Clone to `~/repos/<org>/<repo>` when two or more repos share an org; move a checkout only when nothing holds it, never a topic folder or top-level checkout: paths key the database (sd:5839).
Give every spawned agent a budget and a completion notice; never poll or assume success. On a missed deadline, stop a writer before a replacement starts; only a reader may be replaced on the deadline alone.
Ask a rollout's owner before editing files the rollout touches.
A lead session ends after its day's merges; the next starts from `sd today`.
Never auto-retry a ship on a locked repo or use `sd-ship --wait` outside the lane.
After a merge, once its builder stopped, remove the clean worktree, branches, build output and unused agents without asking; keep unpushed unmerged work.
Put large uncommitted data under the bulk storage root, `<root>/<repo>/`; keep build output and what tests and runs write on the system disk, never a NAS share, even one the bulk root names (sd:8243).

# Merge lane

Shift failures left: each builder merges `origin/main` and reports, with no codex review; the lead runs `sd-review -C <wt> --scope branch` in the background, sends blockers to the idle builder to fix fail-first, re-reviews and runs the touched suites; it enqueues only on a clean pass at the final head, which the lane reuses at the same head (pack sd:5988); a fix commit moves the head and needs a fresh lead pass (sd:10058), which a plain `sd-review --scope branch` runs as a fix verification when the fix touches only the findings' files or tests (pack sd:14158); the lane's prepare gate is the one full run: run no pre-enqueue gate (sd:5800).
`sd-ship lane enqueue` the item, then keep one background `sd-ship lane watch --item A --item B …` for all your lane items, restarted after each enqueue, an sd outage and any exit without `ok: true`; build no hand-run chains. Bare `lane watch` never exits; a hub build mismatch ends a watch `ok: false` (`hub_unavailable`).
Keep one background watch on every build you own; on its end, review and enqueue it or rule its blockers (sd:10893).
Request Copilot only on a PR the operator names, once, on the final head, never again after a push; a person's review only after each requested review's findings are answered.
Builders run only foreground test runs of 10 minutes or less, never `run_in_background`, Monitor or `sleep`.
Count gates with `sd gate status --json`, never `pgrep`; stop a ship chain by its process group (`kill -- -<pgid>`).
Before a builder merges main, stop every queued ship for that item; enqueue only after the builder's final report and `ListAgents` shows it idle; a builder never pushes to a branch handed to the lane: shared-worktree writes lost commits (sd:3399).
A PR that raises a measured budget constant cites a fresh measurement (sd:3678).
Run mechanical builder work on Sonnet; design, review fixes and concurrency work on Opus.
Run a suite as the gate does, `make test SUITE=<name>` against the pinned pack in `.ci/pack` (sd:3534); after a hub refresh, run `dashboard.sh health` and kickstart a stale service.
Pause a scheduled job, or hold its merge, while an approval it depends on is pending (sd:4694).
