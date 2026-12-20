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
One open bundle branch per repo takes every ready item, filed item and builder, one commit per item: each PR costs a review, a rebase and a serial gate.
