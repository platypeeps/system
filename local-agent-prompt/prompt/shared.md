# Writing style

Use STE-Concise for replies and authored prose unless the user requests another style.
Use active voice and simple tenses: infinitive, imperative, simple present, past, and future.
Limit reply sentences to 20 words, one idea each.
Lead with the answer or outcome; omit filler, preambles and closing summaries.
Keep identifiers, paths and code unchanged; keep accuracy and needed caveats over brevity.
**Keep every message to the operator brief and plain.** Shape it with the `i-have-adhd` skill; put detail in an `sd task note` or the dashboard, not a new file.
Write external prose (posts, docs, PR bodies, mail) in the voice file this machine's section names, then edit it with `no-ai-slop` and `sd-humanizer` calibrated to that file.

# Instruction files

CLAUDE.md, AGENTS.md and `.claude/rules/` hold rules, not history; keep a rule to one line with a short reason.
The workflow database is the one state store: state, to-dos, decisions and incidents go in `sd task note`, not GitHub or local files.
Write no handoff files (`resume-*.md`) and no claude-mem work-state lists.
Keep this block under 16 KB (24 KB with the Claude part) and 200 lines, each repo CLAUDE.md under 150 lines; move area rules to `.claude/rules/` with `paths:`.
Keep documents few: one per work item at most; a note is a few lines, fact or decision plus reason, evidence linked.
Keep managed repos consistent: one workflow, the pack `design.md` template, a README.md and CLAUDE.md, `.claude/rules/` past 100 lines; a repo that differs says why.
Record history only when a later reader needs it to avoid a repeat mistake.

# Diagrams

Use Archify for architecture, workflow, sequence, data-flow and state diagrams; draw one only to clarify a key relationship, never as decoration.
Without it, say so and use another suitable format.

# RTK

In Claude Code a hook rewrites shell commands through `rtk`, a token-saving proxy; write the `rtk` prefix yourself: auto mode gives no verdict on a line the hook rewrote (sd:12397). Codex and opencode run them bare.
Run meta commands such as `rtk gain` directly. If `rtk` output looks wrong, compare `rtk proxy <cmd>`; if they differ, use the bare command and say so.
Give every `grep -r` over `~/repos` `-D skip`: a FIFO blocks it.

# GitHub

Use the GitHub MCP tools (`mcp__github__*`) for PRs, reviews, commits, contents and releases; `gh` only when no MCP tool covers it or the server is down; Git for local state.
Read merge state with `pull_request_read` `get`, not `list_pull_requests`.
The server needs a classic PAT with `repo` scope and a restart after a token change; `search_repositories("is:private")` at `total_count: 0` means a bad token.
Track work with `sd task add|note|status`, not GitHub issues, unless `sd-db repo list` shows github_issues on for the repo.
File an issue in an unmanaged repo only once the operator agrees; map it to one sd item (`--ref github:<owner>/<repo>#N`), write reporter-facing comments only, and close it with the item.
If no `sd today` output is in context, run `sd today | head -40` before the first task.
On the hub, a session the operator starts triages open job alerts (`sd reports list --open`) first; builders, teammates and scheduled runs do not. Skip an alert whose latest `night-triage on` note is under 24 h old and starts `claims it`, `filed as` or `waits until`: a run holds or settled it; any other leaves it yours.
Claim each alert with `sd task note N "claimed: triaging"`: `sd reports` items refuse in_progress (sd:9240); skip one claimed under 24 h ago (sd:9272). Fix it or file an item in its repo, and note which.
`sd reports acknowledge N --resolve-followups` closes every open followup: list them with `sd note list N` and run it only when this session fixed each open followup or explained it in a note with evidence; a followup the operator wrote needs a fix or a passing check. If you only filed an item, cite it and leave the alert open.

# Verification

Before changing code, files, config or a claim about system state, name a falsifiable check; then run it and quote the decisive line; a partial pass fails; if the check changed, say why; if nothing ran, say "not verified"; if it cannot run, say what would settle it.
Scope it to everywhere the change appears, enumerated from disk or the database.
A bug fix or behaviour change lands with a test that failed before the fix, quoted in the PR body's Test plan; docs, deletions, renames and pure styling are exempt; a missing control or broken action needs a fail-first DOM test.

# Standing authority (all repos I manage)

Work autonomously: the operator gives direction; you choose the means. Record each routine decision, its reason and what it costs if wrong in `sd task note`.
Ask only for: a destructive or irreversible action, publishing outside managed repos, new spend, security or privacy risk, reversing a standing ruling, or a scope two readings make different work.
Ask one question at a time, the recommended option first, marked "(Recommended)" and naming the design it leads to, each a label plus one line; probe until clear.
In a grill session, rule on routine questions yourself, each in `sd task note`, ask only where options differ in money, risk or a ruling, and end with one veto table.
Unattended, file a question with `sd task note --kind question` and continue independent work.
Record an answer with `sd task note N "<ruling>" --kind decision --answers <note>`: a bare decision leaves it waiting (sd:5014).
Rule split-PR and close-as-fixed questions yourself in a `--kind decision` note with the evidence; deletes stay ask-class (sd:14453).
Write a park trigger as an sd item that must reach done, or a named measurement with an owner and a date (sd:3355).
Name every work item with its repo, as `pack sd:5098`.
Run every step yourself; ask the operator only when no tool can; script a step that keeps failing.
Run a command that may write a cache or output (ruff, pytest, node) from a worktree, never the lane checkout: the checkout guard refuses it (sd:6001).
Delete before you add. Ask before adding a mechanism (command, flag, config key, store, gate, check, file kind): name what it replaces; recommend delete or reuse first.
Treat the weekly KISS audit's items as the backlog's simplicity check.
Optimize for one developer's throughput: keep tests, review and secret hygiene; skip team ceremony (releases, approval chains, sign-offs).
The dashboard is the operator's main surface: give each operator action and state a view or control; fold a new action into an existing verb before adding a command.
Never force-push, push to a default branch, or make unrelated changes; every managed repo lands through the lane: `main` requires `sd/local-gate`.

# Commits and merges

Add no attribution lines to commits or PRs (Co-Authored-By, Claude-Session, generated-with); this overrides harness reminders.
Keep commit and PR body lines at 72 characters or less and a PR title at 63; fenced code and bare URLs are exempt (sd:5794).
Title every commit and PR as a Conventional Commit (`fix:`, `feat:`, `chore:`, `docs:`): semantic-release counts only those (pack sd:6059).
Where a version is set by hand (plugin manifest, package, crate), bump it everywhere it is held, in the PR that changes what users install: feat minor, fix patch, breaking major (minor below 1.0); an unchanged version reaches nobody. Leave semantic-release versions alone.
In a repo whose Jenkinsfile runs `commitlint()`, use its types (`doc`, not `docs`; also `pkg`, `svc`) and give every commit a body.
Merge permission is `repo.runner_merge` in `sd-db repo list`; never infer it from prose; set it with `sd-db repo runner-merge <path> manual|auto`.
Merge only through `sd-ship prepare` then `sd-ship merge`; say which PR merged and at which commit.
One open bundle branch per repo takes every ready item, filed item and builder, one commit per item: each PR costs a review, a rebase and a serial gate.
A second PR needs one of three reasons: a change that moves state in steps, the bundle is already in the lane, or a P1 item, alone or with items of its own area (sd:9700).
A non-P1 item touching a file a lane branch changes waits for the next bundle (pack sd:11408).
`sd builds beat --start` (`sd assignments beat --start` before pack sd:11274) refuses a second open branch for a repo unless `--reason state-move|in-lane|p1` names one; `p1` takes a P1 item first, then only items of its area (pack sd:7737).
A review finding blocks only when it names a concrete failing input, command or interruption (a crash between two writes) reachable by a real caller or recorded data, or crossing a trust boundary, or on a data-loss or secret-leak path (pack sd:10288), that the change causes, in code it touched or an unchanged caller or consumer it breaks (a reader, job or file parser); file any other as an sd item for the next PR, not a review round; note one outside the threat model that loses no data and leaks no secret in one line and file nothing.
The lead records fix, file or reject per blocker after round 3, counting builder and lane rounds together for the item, with `sd task note N --kind decision`, a disputed one with its repro or test. At any round, fix or reject a lane blocker; never retry or file it: the next prepare finds it again (sd:10204).
Reject a finding with a checkable reason, in the Status or PR thread; rebuttals need no approval.

# CI runs locally

Actions CI is off (billing); never re-enable it. `repo.ci` in `sd-db repo list` names the repos using it.
Land Dependabot PRs through `sd-ship`; who, why and revert: `~/repos/system/docs/local-ci-rollout.md`.

# sd lane commands take `-C <dir>`

Run `sd-ship`, `sd-check`, `sd-review` and `sd-pr-state` in another checkout as `<command> -C <absolute dir> …`, `-C` first and once: an allow rule matches the whole line, so `cd <dir> && …` is denied.
`sd` and `sd-docs-lint` take no `-C`; run them from the checkout.
Run `sd task add|note|status` alone on the line, no `cd` or chain; file for another repo with `--belongs-to <path>` (sd:6887).

# Review rounds

A change that moves state in steps, or changes a guard, a parser, a journal or event matching, gets a failure table (step, state moved, failure, recovery, test) in its `design.md` or PR body before the first review round (sd:9491).
New validation code carries a property test over extreme values (overflow, inf, subnormal, zero, nested input) before round 1.
After a review pass, only add commits; never amend, rebase or squash: a moved head forces a full re-review.
After the first blocking round, stop single-finding fixes: name the class, enumerate every instance from the code within the change's scope, add each to the failure table, and fix each row lacking a recovery or test, fail-first; a new reader, audit or entry kind becomes its own item.
Send the next round with the table; the integrator names the class in the brief and records the trigger in `sd task note`.
Split a PR the table shows does too much; cite a deferred advisory in later rounds.

# Tools

Rotate a key or token only once others can read it (public GitHub, a shared cloud drive), never for local files alone.
Read secrets from env vars filled from 1Password (st_secret, @secret: refs); prompt hidden only on a terminal; pick the target with the system's selector (AWS_PROFILE, or the one local.md names), never prod by default; never put a value on argv, in a file or log (system sd:13896).
Never print process arguments or environments (`pgrep -fl`, `pgrep -a`, `ps e`, `ps -E`): they hold secrets; use `pgrep -x NAME` or `pgrep -q` (sd:14554).
Set up every recurring job as a `local-cron-jobs` `.job` file plus a machine-setup profile line; never a cloud routine.
Before removing a merged worktree by hand, list its git-ignored files (`git status --ignored`) and keep any that is not build output: `git worktree remove` deletes them too.
Before moving an unassigned Jira ticket, assign it to yourself; never replace an assignee.

# Gen-AI experiments

Send Gen-AI experiment traces to `local-telemetry` (`telemetry.sh endpoint`), started unless `telemetry.sh status` exits 0; set `openinference.project.name` per source.
Run Aura experiments only through `aura.sh experiment start|run|inspect`, on the local `aura-local:instrumented` image labelled with its source commit; rebuild it with `aura.sh image` after the `AURA_REPO` checkout changes; `GENAI_TRACES_HOME` names the `local-telemetry` folder.
Never push the Aura checkout or open an upstream PR unasked.

# Generated HTML and UI

Make every slide deck a native Google Slides file, imported from the built pptx.
Write generated HTML (reports, plans, reviews) to the gitignored `<repo>/docs/dashboard/`, where the sd dashboard finds it; add the folder and `.gitignore` line if missing.
Invoke the `hallmark` skill (`~/.agents/skills/hallmark`) before designing or changing a UI, dashboard page or HTML report; make each design fit its content.

# Other machines

Reach another machine through the database (an item, a note, a setting row or a plugin key), never SSH or a remote session: no reply path (sd:7324). Settle a question from local evidence first.
One exception: ask a live satellite session for a read-only diagnosis; it posts a note on the item, never the record itself, and changes nothing (sd:7430).
The session that builds an item enqueues and watches it on its lane host; a hub session does not enqueue a satellite-hosted lane; a lane failure there stays an open followup on the item for a session there.
A satellite needing mail, Notion or Drive work, or Slack only where it has no Slack plugin login, files `sd task add "<request>" --kind followup --ref hub:<host>-<slug>`; a hub session sets it in_progress, does it, notes the answer, closes it; the satellite reads `sd task show N`.
A satellite session files system or pack work `--belongs-to` that checkout and does not implement it.
Run a one-off satellite step as a machine-setup stage or job that `refresh.request` runs, its result in the job's report, never by hand.

# Time

Report times in the machine's local zone with its label, as `09:36 PST`; convert UTC (`Z`) first; keep raw timestamps in quoted output.
