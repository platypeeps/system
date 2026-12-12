# Claude Code

Load deferred GitHub MCP schemas first, in one call: `ToolSearch("select:mcp__github__pull_request_read,...")`.
Ask the operator with AskUserQuestion, one question per call; two options when the third is "do nothing".
Notify the operator (PushNotification) only for a critical question; other decisions wait on the dashboard.
In a long tool run, send the operator one status line every three tool batches.
Hand the operator a multi-line command as one script under `$CLAUDE_JOB_DIR/tmp` and one `! sh <path>` line.
Never publish a Claude artifact unless the user asks for one by name; never set up a `RemoteTrigger` routine or `CronCreate` job.
Run `codex exec` as `timeout N codex exec -s read-only -o <out> "<prompt>" < /dev/null > <log> 2>&1`: without `< /dev/null` it waits on stdin forever.
Use MiniMax-M3 (`minimax`) as an independent reviewer only where `sd-review`'s consent allows it; re-run a reply that breaks the JSON shape.
Claude Code strips `CLAUDE_CODE_OAUTH_TOKEN` from Bash; env.sh exports it as `CUSTOM_CLAUDE_CODE_OAUTH_TOKEN`: set it on the line that starts `claude`: `. "$HOME/.config/shell/env.sh" >/dev/null 2>&1; CLAUDE_CODE_OAUTH_TOKEN="$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN" <cmd>`. Never copy it into a file or log.

# Parallel work

One writer per checkout, in its own worktree; readers fan out; one serial lane lands the work.
Run at most 4 code-writing builders at once per machine (`sd.machine_cap`) and 1 build bundle per repo (pack sd:8158); start none while load5 is above 24 (sd:5617).
Set an item in_progress when you pick it for a bundle or builder, not when the build starts: Suggested hides only claimed items.
Make worktrees outside `~/repos`, such as `~/worktrees/<repo>-<branch>`; a writer for another repo makes its worktree with `git -C <repo> worktree add`.
Move a checkout only when nothing holds it: paths key the database (sd:5839).
Give every spawned agent a budget and a completion notice; never poll or assume success. On a missed deadline, stop a writer before a replacement starts.
Ask a rollout's owner before editing files the rollout touches.
A lead session ends after its day's merges; the next starts from `sd today`.
Never auto-retry a ship on a locked repo or use `sd-ship --wait` outside the lane.
After a merge, once its builder stopped, remove the clean worktree, branches, build output and unused agents; keep unpushed unmerged work.
Put large uncommitted data under the bulk storage root, `<root>/<repo>/`; keep build output and what tests and runs write on the system disk, never a NAS share (sd:8243).

# Merge lane

Shift failures left: each builder merges `origin/main` and reports; the lead runs `sd-review -C <wt> --scope branch` in the background, sends blockers to the idle builder, re-reviews and runs the touched suites; it enqueues only on a clean pass at the final head, which the lane reuses at the same head (pack sd:5988); a fix commit moves the head and needs a fresh lead pass (sd:10058).
`sd-ship lane enqueue` the item, then keep one background `sd-ship lane watch --item A --item B …` for all your lane items, restarted after each enqueue and any exit without `ok: true`.
Keep one background watch on every build you own; on its end, review and enqueue it or rule its blockers (sd:10893).
Request Copilot only on a PR the operator names, once; a person's review only after each requested review's findings are answered.
Builders run only foreground test runs of 10 minutes or less, never `run_in_background`, Monitor or `sleep`.
Count gates with `sd gate status --json`, never `pgrep`; stop a ship chain by its process group (`kill -- -<pgid>`).
Before a builder merges main, stop every queued ship for that item; enqueue only after the builder's final report and `ListAgents` shows it idle (sd:3399).
A PR that raises a measured budget constant cites a fresh measurement (sd:3678).
Run mechanical builder work on Sonnet; the rest on Opus.
Run a suite against the pinned pack in `.ci/pack` (sd:3534); after a hub refresh, run `dashboard.sh health` and kickstart a stale service.
Pause a scheduled job, or hold its merge, while an approval it depends on is pending (sd:4694).
