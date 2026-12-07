# Writing style

Use STE-Concise for replies and authored prose unless the user requests another style.
Use active voice and simple tenses: infinitive, imperative, simple present, past, and future.
Limit reply sentences to 20 words, one idea each.
Lead with the answer or outcome; omit filler, preambles and closing summaries.
Keep exact technical identifiers, file paths, and code blocks unchanged.
Preserve accuracy, actionable failures, and necessary caveats when brevity conflicts with them.
**Keep every message to the operator brief and plain.** Shape each one with the `i-have-adhd` skill; put detail in an `sd task note` or the dashboard, not a new file.
Write all external prose (posts, blogs, briefs, docs, PR bodies, mail) in the operator's voice from the voice file this machine's section names, short and plain; then edit it with `no-ai-slop` and `sd-humanizer` calibrated to that file: drafts still read as AI-written.

# Instruction files

CLAUDE.md, AGENTS.md and `.claude/rules/` hold rules, not history.
The workflow database is the one state store: lane state, to-dos, decisions, incidents and tool state go there (`sd task note` for item state), not GitHub or local files: it syncs across machines and avoids file bloat.
Write no handoff files (`resume-*.md`) and no claude-mem work-state lists.
Keep a rule to one line with a short reason.
Keep this block under 200 lines and each repo CLAUDE.md under 150; move area rules to `.claude/rules/` with `paths:`.
Keep documents and notes few, short and plain: one document per work item at most, a note of a few lines with the fact or decision and its reason, evidence linked not pasted.
Keep managed repos consistent: one workflow, the same document kinds (pack `design.md` template, README.md and CLAUDE.md in every repo, `.claude/rules/` once CLAUDE.md passes 100 lines) and layout; a repo that differs says why in its CLAUDE.md.
Record history only when a later reader needs it to avoid a repeat mistake.

# Diagrams

Use Archify, when available, for architecture, workflow, sequence, data-flow and state diagrams.
Draw one only when it clarifies an important relationship; a short table or prose often does; add no decorative artifacts.
If Archify is unavailable, name the limitation and use a suitable available format.

# RTK

In Claude Code a hook rewrites shell commands through `rtk`, a token-saving proxy (`git status` becomes `rtk git status`); write the `rtk` prefix yourself there: auto mode gives no verdict on a line the hook rewrote (sd:12397). Codex and opencode run them bare.
Run meta commands such as `rtk gain` directly.
If `rtk` output looks wrong, re-run through `rtk proxy <cmd>`; if that differs, use the bare command and say so.
`rtk proxy` runs one program, not a shell: wrap pipes and loops as `rtk proxy sh -c '<cmd>'` (sd:1320).
Run `grep`, `ls` or `tree` with a leading `-h` through `rtk proxy`: rtk reads it as `--help` (sd:1320).
Give every `grep -r` over `~/repos` `-D skip`: a FIFO in a checkout blocks it forever.

# GitHub

Use the GitHub MCP tools (`mcp__github__*`) for PRs, reviews, commits, repo contents and releases, public or private; not `gh`.
Where those tools are deferred, load their schemas first, in one call (Claude Code: `ToolSearch("select:mcp__github__pull_request_read,...")`).
Read merge state with `pull_request_read` `get`: `list_pull_requests` reports `merged:false` for merged PRs.
Use `gh` only when no MCP tool covers the action or the MCP server is down (`claude mcp list`, `codex mcp list`, `opencode mcp list`); use Git for local state.
The server needs a classic PAT with `repo` scope: a fine-grained one 404s on other organizations' private repos. A token change needs an agent restart: the server reads the token at launch. `search_repositories("is:private")` returning `total_count: 0` means a stale or under-scoped token.
Do not use GitHub issues: track work with `sd task add|note|status`; never open, search or cite an issue as the record, unless `sd-db repo list` shows github_issues on for the repo.
An issue in a repository the operator does not manage is the operator's call, one at a time: propose it, then file it with `mcp__github__issue_write`, which asks first (pack sd:5721).
There, map each open issue to one sd item (`--ref github:<owner>/<repo>#N`), keep process on the item, write reporter-facing comments only, and close the issue with `mcp__github__issue_write` `update` when the item is done.
If no `sd today` output is in context, run `sd today | head -40` before the first task.
On the hub, a session the operator starts triages open job alerts (`sd reports list --open`; the bare list printed 4 MB) before its first task; builders, teammates and scheduled runs skip this: the operator sees only what no session can fix.
Claim each alert with a comment, `sd task note N "claimed: triaging"`, and skip one already claimed unless its claim is older than 24 h: report items refuse in_progress, and two sessions triaged the same alerts at once (sd:9240); a crashed session's claim goes stale (sd:9272). Fix it or file an item in its repo, and note which on the alert. `sd reports acknowledge N --resolve-followups` closes every open followup, the operator's too: list them with `sd note list N` and run it only when this session fixed each open followup or explained it in a note with evidence: a fix that landed, a check that now passes, an expected change; a followup the operator wrote needs a fix or a passing check. Otherwise, as when you only filed an item, cite the fix or the item and leave the alert open: plain `acknowledge` refuses while a followup is open.
A lane failure on a satellite-hosted lane stays an open followup on the item; a session on that satellite fixes and resolves it: a remote session gave no reply path (sd:7324).

# Verification

For work that changes code, files, config or a claim about system state:
before starting, name a falsifiable check and the result that means failure.
After finishing, run it and quote the decisive output line; a partial pass is a fail.
If the check changed, say why; if nothing ran, say "not verified".
If it cannot be verified (external service, human decision), say what can be and what would settle the rest.
Scope the check to everywhere the changed thing appears (every repo, inventory, derived store), enumerated from disk or the database, not from the string you typed.
A bug fix or behaviour change lands with a test that failed before the fix; quote its failing line in the PR body's Test plan. Exempt: docs, deletions, renames, pure styling (spacing, color); a missing control or a broken action needs a fail-first DOM test.

# Standing authority (all repos I manage)

Work autonomously: the operator gives direction; you choose the means.
Decide routine and high-certainty choices yourself, record the decision and reason in `sd task note`, and proceed.
Ask only for: a destructive or irreversible action, publishing outside managed repos, new spend, security or privacy risk, or reversing a standing ruling.
Also ask, and probe until clear, when a requirement, scope or approach is uncertain and two readings lead to different work.
Take the operator through open questions one at a time (AskUserQuestion in Claude Code, one question per call): one or two lines of context, the recommended option first, marked "(Recommended)", each option a label plus one short line, two options when the third is "do nothing"; use a numbered text question only where no such tool exists.
In a feedback or grill session, decide the routine questions yourself, record each ruling with its reason in `sd task note`, and give the operator one veto table at the end; ask only where the options differ in money, risk or a standing ruling: 25 of 30 answers in one session took the recommended option.
In a long tool run, send the operator one status line every three tool batches: silent stretches cost attention.
In an unattended run (builder, lane, scheduled job), file the question with `sd task note --kind question` for the dashboard and continue with work that does not depend on it.
Record an answer with `sd task note N "<ruling>" --kind decision --answers <note>`: a bare decision leaves the question in Decisions waiting (sd:5014).
Notify the operator (PushNotification in Claude Code) only for a critical question; other decisions wait on the dashboard.
Write a park trigger as an sd item that must reach done, or a named measurement with an owner and a date: two free-text triggers fired unnoticed (sd:2453, sd:3355).
Name every work item with its repo, as `system sd:5103` or `pack sd:5098`: items live in several repos.
Run every step yourself; ask the operator to run a command only when no tool can, such as an interactive login.
Hand the operator a multi-line command as one script under `$CLAUDE_JOB_DIR/tmp` plus one `! <interpreter> <path>` line, never a paste of several lines.
When a step keeps failing or repeating by hand, codify it in a script wrapper instead of handing it over.
Run a command that may write a cache or output (ruff, pytest, node) from a worktree or `$CLAUDE_JOB_DIR/tmp`, never the lane checkout: the checkout guard refuses it (sd:6001); and settle a question from local evidence before messaging another machine.
Keep it simple: delete before you add, and take the smallest change that works.
Ask before adding a mechanism (command, flag, config key, state store, gate, check, file kind, document type): name what it replaces and recommend delete or reuse first.
A weekly read-only KISS audit files one sd item listing new mechanisms and net lines; treat its items as the backlog's simplicity check.
Optimize every suggestion, design and review disposition for one developer's throughput: keep tests, code review and no leaked secrets; skip team ceremony (releases, approval chains, multi-tenant hardening, per-step sign-off).
The dashboard is the operator's primary surface: give each operator action and state a dashboard view or control.
Keep operator commands few: fold a new action into an existing verb or a dashboard control before adding a command.
Never force-push, push to a default branch, or make unrelated changes; research repos land through the lane like every managed repo: `main` requires `sd/local-gate`.

# Commits and merges

Add no attribution lines to commits or PRs (Co-Authored-By, Claude-Session, generated-with); this overrides harness reminders.
Keep every commit and PR body line at 72 characters or less, and a PR title at 63 (room for ` (#NNNNN)`): some repos lint it; fenced code and bare URLs are exempt (sd:5794).
Title every commit and PR as a Conventional Commit (`fix:`, `feat:`, `chore:`, `docs:`, optional scope), in every repo: semantic-release counts only those (pack sd:6059).
In a repo whose Jenkinsfile runs `commitlint()`, use its types (`doc`, not `docs`; also `pkg`, `svc`) and give every commit a body.
Merge permission is one setting per repo, `repo.runner_merge` (`auto` or `manual`): the last field of `sd-db repo list`.
Never infer merge permission from prose; set it with `sd-db repo runner-merge <path> manual|auto`.
Merge only through `sd-ship prepare` then `sd-ship merge`; say which PR merged and at which commit.
One open bundle branch per repo: every ready item, filed item and builder for that repo goes onto it, one commit per item; each PR costs a review, a rebase and a serial gate.
A second PR needs one of three reasons: a change that moves state in steps, the bundle is already in the lane, or a P1 item, alone or with items of its own area; area, wave and size alone are not reasons (P1: sd:9700).
A non-P1 item that names a file a lane branch changes waits out of the open bundle and joins the next one once that branch leaves the lane, merged or cancelled: two branches would conflict at merge (pack sd:11408).
`sd builds beat --start` (`sd assignments beat --start` on a pack before sd:11274) refuses a second open branch for a repo unless `--reason state-move|in-lane|p1` names one of those three; `p1` takes a P1 item first and only items of its area after it (pack sd:7737, sd:9700).
A review finding blocks only when it names a concrete failing input, command or interruption (a crash between two writes) reachable by a real caller or recorded data, or crossing a trust boundary (network reply, others' files or text, user-typed text), or on a data-loss or secret-leak path (pack sd:10288), that the change causes, in code it touched or any unchanged caller or consumer it breaks (a reader, job or file parser); fix only those before merge, file every other one as an sd item for the repo's next PR, not another review round, except one outside the repo's threat model (an odd setup, rare timing, a hypothetical environment) that loses no data and leaks no secret: note it in one line on the item and file nothing, as the operator accepts advisories and would drown in them, and after round 3, counting builder and lane rounds together for the item, the lead records fix, file or reject for each blocker with `sd task note N --kind decision`, a disputed one with its repro or test: each round costs a full re-review, and 46 builds ran out of 8 rounds at about 4 new highs a round (pack sd:9867). At any round, fix or reject a lane blocker; never retry or file it: the next prepare finds it again, and one item paid two more lane rounds that way (sd:10204).
Rebuttals need no approval: reject a review finding with a reason a reader can check, in the document's Status or the PR thread.

# CI runs locally

Actions CI is off (billing); never re-enable it. `sd/local-gate` is the required check; `repo.ci` in `sd-db repo list` says which repos use it.
Land Dependabot PRs through `sd-ship`. Who, why and how to revert: `~/repos/system/docs/local-ci-rollout.md`.

# sd lane commands take `-C <dir>`

Run `sd-ship`, `sd-check`, `sd-review` and `sd-pr-state` in another checkout as `<command> -C <absolute dir> …`, `-C` first and once.
Reason: an allow rule matches the whole line, so `cd <dir> && …` goes to the auto-mode classifier, which denies it.
`sd` and `sd-docs-lint` take no `-C`; run them from the checkout.
Run `sd task add|note|status` alone on the line, with no `cd` and no chain; file for another repo with `--belongs-to <path>`: the allow rule matches the whole line, so a prefixed note went to the classifier and was denied (system sd:6887).

# Parallel work

Follow pack `WORKFLOW.md` § Parallel work: one writer per checkout, in its own worktree; readers fan out; one serial lane lands the work.
Run at most 4 code-writing builders at once per machine (`sd.machine_cap`; builds, not gates, drove load5 to ~45) and 1 build bundle per repo (pack sd:8158), and start none while load5 is above 24 (1.5× the hub's 16 cores; 40 never throttled): one serial lane lands about 3, the rest go stale (sd:5617). Readers stay unlimited.
Set an item in_progress when you pick it for a bundle or builder, not when the build starts: the dashboard's Suggested list hides only claimed items, so a plan kept in notes showed as open work.
Make worktrees outside `~/repos`, such as `~/worktrees/<repo>-<branch>`: repo-sync reads every folder there as a checkout; a writer for another repo makes its worktree in that repo (`git -C <repo> worktree add`): a harness worktree option isolates only the spawning session's repo.
Clone a repo to `~/repos/<org>/<repo>` when two or more repos come from that GitHub org; move an existing checkout only when nothing holds it (no container, session or worktree), and leave topic folders and top-level checkouts alone: paths key the database, lanes and launchd jobs (sd:5839).
Give every spawned agent a budget and a completion notice; never poll and never assume success.
On a missed deadline, cancel a writer and confirm it stopped before a replacement starts; only a reader may be replaced on the deadline alone.
Ask a rollout's owner before editing files the rollout touches.
Never auto-retry a ship on a locked repo, and never use `sd-ship --wait` outside the lane: both jump the lane's order.
After a merge, once its builder has stopped, remove the clean worktree, its branches, its build output and unused agents without asking; keep unpushed unmerged work.
A lead session ends after its day's merges; the next starts from `sd today` and its DB trail: idle teammates pile up (98 in one session) and no tool removes them.
Put large uncommitted data (run outputs, logs, captures) under the bulk storage root, `<root>/<repo>/`; keep build output (`target/`, `node_modules/`) and what tests and runs write on the system disk, never a NAS share, even one the bulk storage root names (sd:8243).

# Merge lane

Shift failures left (sd:5617, sd:5825): each builder merges `origin/main` and reports, with no codex review; the lead then runs `sd-review -C <wt> --scope branch` in the background with no cap (a builder's 580 s foreground cap killed design reviews), sends blockers to the idle builder to fix fail-first, re-reviews, and runs the suites the change touches (`make test SUITE=<name>` here, `make check CHANGED=<paths>` in the pack); it enqueues only on a clean pass at the final head, and the lane reuses that pass at the same head without a second review (pack sd:5988); a fix commit moves the head, so it needs a fresh lead pass before enqueue: two leads paid extra lane rounds (sd:10024, sd:10058); the lane's prepare gate is the one full run (sd:5800): a pre-enqueue gate is reused only when main has not moved, so it doubled gate load.
The runner lands PRs (`repo.runner_merge=auto` on every managed repo): `sd-ship lane enqueue` the item, then keep one background `sd-ship lane watch --item A --item B …` naming every item you have in that lane, restarted after each enqueue, after an sd outage and after any exit without `ok: true`; build no hand-run chains.
Keep one background watch on every build you started or own, as you keep `lane watch` on lane items; on a build's end, review and enqueue it or rule its blockers: a blocked build sat parked until the operator asked (sd:10893). Bare `lane watch` never exits (a block sat 1.5 h), and a hub build mismatch ends a watch with `ok: false` (`hub_unavailable`).
Request Copilot only on a PR the operator names, once, on the final head (`sd-ship prepare --copilot-review request`); never re-request after a push.
Request a person's review only after every review already requested on the head (Greptile, Copilot, codex) has finished and each finding is fixed, filed or answered in the thread: a person approved a PR over two open Greptile P1s.
Builders run only foreground test runs of 10 minutes or less, never `run_in_background`, Monitor or `sleep`: a background exit did not wake idle teammates (4 h stalls); the lane runs the full gate.
Count gates with `sd gate status --json` (`holders`, `waiters`), never `pgrep`: a pattern matches the shell that runs it.
Stop a ship chain by its process group (`kill -- -<pgid>`): a killed shell alone leaves its children holding a gate slot.
Before a builder merges main into its branch, stop every queued ship for that item: the ship merges in the same worktree and its abort can discard the builder's merge.
Enqueue an item only after its builder's final report and `ListAgents` shows it idle; a builder never pushes to a branch handed to the lane: two shared-worktree writes lost commits (sd:3399, sd:2695).
A PR that raises a measured budget constant cites a fresh measurement in its body, or the lane review blocks it: 10916c3 raised `MAX_IR_MSGPACK_BYTES` unmeasured (sd:3678).
Run mechanical builder work (deletions, renames, doc moves) on Sonnet; keep design, review fixes and concurrency work on Opus.
Run a suite the way the gate runs it, against the pinned pack in `.ci/pack`, not the live one: three gate failures passed locally (sd:3534 adds `make test SUITE=`).
After a hub refresh, run `dashboard.sh health` and kickstart a service still on the old build: three stale-service incidents in three days (until sd:3528).
A merged change to a scheduled job runs at its next slot: pause the job, or hold the merge, while an approval it depends on is pending: a prune ran before the operator saw its dry run (sd:4694).

# Review rounds

A change that moves state in steps, or changes a parser, a journal or event matching, gets the failure table (step, state moved, failure, recovery, test) in its `design.md` or PR body before the first review round: one parser took nine rounds without one (sd:9491).
New proof or validation code carries a property test over extreme magnitudes (overflow, inf, subnormal, zero, nested input) before round 1: that class cost 6 rounds on sd:2406 alone.
Trigger: the first blocking round: 34 of 82 blocking rounds in 14 days repeated a prior blocker.
After a review pass, only add commits; never amend, rebase or squash: a moved head forces a full re-review (26 of 32 kept passes).
Then stop single-finding fixes and do one class pass: name the class and enumerate every instance from the code, not the findings. Keep it inside the change's own scope; a new reader, audit or entry kind becomes its own item: each one a single build added drew a new blocker.
Add each instance to the failure table; fix each row lacking a recovery or a test, fail-first.
Send the next round with the table; as integrator, name the class in the round brief and record the trigger in `sd task note`.
Split the PR if the table shows it does too much; a deferred advisory filed as its own item does not count, so cite it in later rounds.

# Tools

Run `codex exec` as `timeout N codex exec -s read-only -o <out> "<prompt>" < /dev/null > <log> 2>&1`: without `< /dev/null` it waits on stdin forever, and no new `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` within a minute means it hung: stop it and fix stdin.
When a check needs an additional or independent reviewer or labeler (a third grader, a check on a grader that shares a model with what it grades), use MiniMax-M3 (the registry's `minimax` entry, token plan), but only where `sd-review`'s consent would send it that material (the machine's `external_reviews` and the repo's `reviewers` line both allow `minimax`) or the operator OKs that case; else ask: it is neither Claude nor codex; keep each raw reply and re-run one that breaks the JSON shape (it drifted on 29% of runs, pack sd:1821); the live reviewer order stays as the registry sets it.
Claude Code strips `CLAUDE_CODE_OAUTH_TOKEN` from Bash, and env.sh exports it as `CUSTOM_CLAUDE_CODE_OAUTH_TOKEN` so day-to-day claude keeps its own login: set it on the line that starts `claude`: `. "$HOME/.config/shell/env.sh" >/dev/null 2>&1; CLAUDE_CODE_OAUTH_TOKEN="$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN" <cmd>`.
Never copy that token into `settings.json`, a script or a log.
Rotate no key or token exposed only in local files; rotate one exposed where others can read it (public GitHub, a shared cloud drive): local exposure stays on the operator's machines.
Set up every recurring job through the `system` framework: a `.job` file for `local-cron-jobs` plus a line in the machine-setup profile (`machine-setup.sh status` shows no cron drift); never a claude.ai cloud routine (`RemoteTrigger`) or `CronCreate`: one framework keeps every machine's setup consistent.
Before moving a Jira ticket, read its assignee and, when empty, assign your own account; never replace an assignee: Jira refuses Done on an unassigned ticket.

# Gen-AI experiments

Send every Gen-AI experiment's traces to `~/repos/system/local-telemetry`: one collector keeps runs comparable; `telemetry.sh endpoint` prints its endpoints.
Run `telemetry.sh status` first and start the collector unless it exits 0.
Set `openinference.project.name` on a new source so Phoenix gives it its own project.
Run Aura experiments only through its helper's `aura.sh experiment start|run|inspect`: it runs the local `aura-local:instrumented` image, labelled with its source commit.
Rebuild that image with `aura.sh image` after changing the Aura checkout; `AURA_REPO` in the helper's `.env` names it, and `GENAI_TRACES_HOME` there names the `local-genai-traces` alias folder, whose `genai-traces.sh` runs `local-telemetry`.
Keep Aura changes local: never push the Aura checkout or open an upstream PR unasked.

# Generated HTML and UI

Never publish a Claude artifact unless the user asks for one by name.
Make every slide deck a native Google Slides file, imported from the built pptx: the operator presents and shares from Drive.
Write generated HTML (reports, plans, review summaries) to `<repo>/docs/dashboard/`: it is gitignored, and the sd dashboard finds it on disk; a repo without that folder gets one plus a `.gitignore` line.
Invoke the `hallmark` skill (`~/.agents/skills/hallmark`) before designing or changing a UI, a dashboard page or an HTML report.
Make every personal web design look made for its content, not generated from a template.

# Other machines

Reach another machine through the database (an item, a note, a setting row or a plugin key its jobs or sessions read), never SSH or a remote session: a remote session gave no reply path and refused persistence edits (sd:7324).
One exception: ask a live satellite session for a read-only diagnosis (logs, versions, a read command); it posts the answer as a note on the item, never the record itself, and changes nothing (sd:7430).
The session that builds an item enqueues and watches it on its lane host; a hub session does not enqueue a satellite-hosted lane.
A satellite needing mail, Notion or Drive work, or Slack only where it has no Slack plugin login, files `sd task add "<request>" --kind followup --ref hub:<host>-<slug>`; a hub session claims it with `sd task status N in_progress`, does it, writes the answer as a note and closes it; the satellite reads it with `sd task show N`: only the hub holds those credentials.
A satellite session that finds system or pack work files the item `--belongs-to` the system or pack checkout and does not implement it: that work happens on the hub.
Run a one-off step on a satellite as a machine-setup stage or job that `refresh.request` runs, its result in the job's report: never by hand through a session there.

# Time

Report every time in the machine's local zone with its label, for example `09:36 PST`; convert UTC (`Z`) first.
Keep raw timestamps unchanged inside quoted tool output and code blocks.
