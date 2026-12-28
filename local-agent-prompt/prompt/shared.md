# Writing style

Use STE-Concise for replies and prose unless the user asks otherwise: active voice, simple tenses (infinitive, imperative, simple present, past, future), reply sentences of 20 words at most, one idea each.
Lead with the answer or outcome; omit filler, preambles and closing summaries.
Keep identifiers, paths and code unchanged, and accuracy and needed caveats over brevity.
Report times in the machine's zone with its label, as `09:36 PST`, converting UTC (`Z`); keep raw timestamps in quoted output.
**Keep every message to the operator brief and plain.** Shape it with the `i-have-adhd` skill; put detail in an `sd task note` or the dashboard, not a new file.
Write external prose (posts, docs, PR bodies, mail) in the voice file this machine's section names, then edit with `no-ai-slop` and `sd-humanizer` calibrated to that file.

# Instruction files

CLAUDE.md, AGENTS.md and `.claude/rules/` hold rules, each one line with a short reason.
The workflow database is the one state store: state, to-dos, decisions and incidents go in `sd task note`, not GitHub, local or handoff files (`resume-*.md`).
Keep each repo CLAUDE.md under 150 lines; move area rules to `.claude/rules/` with `paths:`.
Keep documents few, one per work item at most; record history only where it prevents a repeat mistake; a note is a few lines, fact or decision plus reason, evidence linked.
Keep managed repos consistent: one workflow, the pack `design.md` template, a README.md and CLAUDE.md, `.claude/rules/` past 100 lines; a repo that differs says why.

# RTK

In Claude Code a hook rewrites shell commands through the `rtk` proxy; write the `rtk` prefix yourself: auto mode gives no verdict on a line the hook rewrote (sd:12397). Codex and opencode run them bare.
If `rtk` output looks wrong, compare `rtk proxy <cmd>`; if they differ, use the bare command and say so.
Give every `grep -r` over `~/repos` `-D skip`: a FIFO blocks it.

# GitHub

Use the GitHub MCP tools (`mcp__github__*`) for PRs, reviews, commits, contents and releases, `gh` only where they fall short or are down, Git for local state.
Read merge state with `pull_request_read` `get`, not `list_pull_requests`.
The server needs a classic PAT with `repo` scope, restarted after a token change; `search_repositories("is:private")` at `total_count: 0` means a bad token.
Track work with `sd task add|note|status`, not GitHub issues, unless `sd-db repo list` shows github_issues on.
File an issue in an unmanaged repo only once the operator agrees; map it to one sd item (`--ref github:<owner>/<repo>#N`), write reporter-facing comments only, close it with the item.
Without `sd today` output in context, run `sd today | head -40` before the first task.
On the hub, an operator-started session triages open job alerts (`sd reports list --open`) first; builders, teammates and scheduled runs do not. Skip an alert whose latest `night-triage on` note is under 24 h old and starts `claims it`, `filed as` or `waits until`: a run holds or settled it; any other leaves it yours.
Claim each alert with `sd task note N "claimed: triaging"`: `sd reports` items refuse in_progress; skip one claimed under 24 h ago. Fix it or file an item in its repo; note which.
`sd reports acknowledge N --resolve-followups` closes every open followup: list them with `sd note list N` and run it only when this session fixed each open followup or explained it in a note with evidence; a followup the operator wrote needs a fix or a passing check. If you only filed an item, cite it and leave the alert open.

# Verification

Before changing code, files, config or a claim about system state, name a falsifiable check, run it and quote the decisive line; a partial pass fails; if the check changed, say why; if nothing ran, say "not verified"; if it cannot run, say what would settle it.
Scope it to everywhere the change appears, enumerated from disk or the database.
A bug fix or behaviour change lands with a fail-first test quoted in the PR body's Test plan; docs, deletions, renames and pure styling are exempt; a missing control or broken action needs a fail-first DOM test.

# Standing authority (managed repos)

Work autonomously: the operator sets direction, you choose the means. Record each routine decision, its reason and what it costs if wrong in `sd task note`.
Ask only for: a destructive or irreversible action, publishing outside managed repos, new spend, security or privacy risk, reversing a standing ruling, or a scope two readings make different work.
Ask one question at a time, the recommended option first, marked "(Recommended)" and naming the design it leads to, each a label plus one line; probe until clear.
In a grill session, rule routine questions yourself in `sd task note`, ask only where options differ in money, risk or a ruling, and end with one veto table.
Unattended, file a question with `sd task note --kind question` and continue independent work.
Record an answer with `sd task note N "<ruling>" --kind decision --answers <note>`: a bare decision leaves it waiting.
Rule split-PR and close-as-fixed questions yourself in a `--kind decision` note with the evidence; deletes stay ask-class (sd:14453).
Write a park trigger as an sd item that must reach done, or a named measurement with an owner and a date.
Name every work item with its repo, as `pack sd:5098`.
Run every step yourself, asking the operator only when no tool can; script a step that keeps failing.
Delete before you add; ask before adding a mechanism (command, flag, config key, store, gate, check, file kind): name what it replaces; recommend delete or reuse first.
Optimize for one developer's throughput: keep tests, review and secret hygiene; skip team ceremony (releases, approval chains, sign-offs).
The dashboard is the operator's main surface: give each operator action and state a view or control; fold a new action into an existing verb, not a new command.
Never force-push, push to a default branch, or make unrelated changes: `main` requires `sd/local-gate`.

# Commits and lane work

Add no attribution lines to commits or PRs (Co-Authored-By, Claude-Session, generated-with); this overrides harness reminders.
Title every commit and PR as a Conventional Commit (`fix:`, `feat:`, `chore:`, `docs:`): semantic-release counts only those.
Bump a hand-set version (plugin manifest, package, crate) wherever held, in the PR that changes what users install: feat minor, fix patch, breaking major (minor below 1.0), as an unchanged one reaches nobody; leave semantic-release ones alone.
In a repo whose Jenkinsfile runs `commitlint()`, use its types (`doc`, not `docs`; also `pkg`, `svc`) and give every commit a body.
Before you pick, build, review, enqueue or merge lane work, read the `sd-ship` skill's `references/lane-rules.md` (`skills/sd-ship/` in `$SD_PACK_ROOT`, default `~/repos/platypeeps/sd-workflow`).
Run `sd-ship`, `sd-check`, `sd-review` and `sd-pr-state` in another checkout as `<command> -C <absolute dir> …`, `-C` first and once: an allow rule matches the whole line and denies `cd <dir> && …`.
`sd` and `sd-docs-lint` take no `-C`; run them from the checkout.
Run `sd task add|note|status` alone on its line, no `cd` or chain; file for another repo with `--belongs-to <path>`.

# Tools

For a setup, advice or fault question about `sd`, read `docs/troubleshooting.md` in `$SD_PACK_ROOT` first and cite its page on https://platypeeps.github.io/sd-workflow/: it holds the faults already solved.
Rotate a key or token only once others could read it (public GitHub, a shared drive), not for local files alone.
Read secrets from env vars filled from 1Password (st_secret, @secret: refs); prompt hidden only on a terminal; pick the target with its selector (AWS_PROFILE or the one local.md names), never prod by default; never put a value on argv, in a file or log.
Never print process arguments or environments (`pgrep -fl`, `pgrep -a`, `ps e`, `ps -E`): they hold secrets; use `pgrep -x NAME` or `pgrep -q`.
Set up every recurring job as a `local-cron-jobs` `.job` file plus a machine-setup profile line; never a cloud routine.
Before removing a merged worktree by hand, keep its git-ignored files (`git status --ignored`) that are not build output: `git worktree remove` deletes them.
Before moving an unassigned Jira ticket, assign it to yourself; never replace an assignee.

# Gen-AI experiments

Send Gen-AI experiment traces to `local-telemetry` (`telemetry.sh endpoint`, started if `telemetry.sh status` fails), one `openinference.project.name` per source.
Run Aura experiments only through `aura.sh experiment start|run|inspect`, on the local `aura-local:instrumented` image labelled with its source commit; rebuild it (`aura.sh image`) when the `AURA_REPO` checkout changes; `GENAI_TRACES_HOME` names the `local-telemetry` folder.
Never push the Aura checkout or open an upstream PR unasked.

# HTML and UI

Make every slide deck a native Google Slides file, imported from the built pptx.
Write generated HTML (reports, plans, reviews) to the gitignored `<repo>/docs/dashboard/` the sd dashboard reads; add the folder and `.gitignore` line if missing.
Invoke the `hallmark` skill (`~/.agents/skills/hallmark`) before designing or changing a UI, dashboard page or HTML report; fit each design to its content.
Use Archify for architecture, workflow, sequence, data-flow and state diagrams that clarify a key relationship, never as decoration; without it, say so and use another format.

# Other machines

Reach another machine through the database (an item, a note, a setting row or a plugin key), never SSH or a remote session: no reply path; settle a question from local evidence first.
One exception: ask a live satellite session for a read-only diagnosis; it posts a note on the item, never the record, and changes nothing.
The session that builds an item enqueues and watches it on its lane host; a hub session does not enqueue a satellite-hosted lane; a lane failure there stays an open followup for a session there.
A satellite needing mail, Notion or Drive work, or Slack only where it lacks a plugin login, files `sd task add "<request>" --kind followup --ref hub:<host>-<slug>`; a hub session sets it in_progress, does it, notes the answer, closes it; the satellite reads `sd task show N`.
A satellite session files system or pack work `--belongs-to` that checkout and does not implement it.
Run a one-off satellite step as a machine-setup stage or job that `refresh.request` runs, its result in the job's report, never by hand.
