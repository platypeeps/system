# local-cron-jobs

Headless Claude Code jobs on a schedule, run by macOS launchd — no Claude
Desktop, no open terminal, no cloud routine required. Each job is a headless
`claude -p "<prompt>"` invocation using the CLI's stored credentials.

`logs/` below is `~/.local/state/system/cron-jobs/logs`, out of the checkout
(sd:13544). A checkout whose `logs/` still holds files moves them there on
its next run, one rename each. `logs/` stays a real folder with its
tracked `.gitkeep`, never a link, so an older pin checks out over it. A
run under a HOME that does not hold the checkout, such as a test runner's,
moves nothing and logs in `logs/`. A file in both places, which a
checkout that moved back and forward again leaves, is parked in
`logs.from-checkout-<UTC time>` beside it and named on stderr; no run stops.
Two cases wait instead, with nothing moved: a run still holds its lock in
the checkout's `logs/`, or a report still waits there (`.<job>.unreported`,
`.<job>.reporting.<run>`) and a file is in both. The record names a byte
offset in its own log, so it may not part from it. Runs then write in the
checkout's `logs/`, where that run and replay read, and say so on stderr;
the first run with neither moves it. `logs_move.py` decides and moves in
one step, holding every job lock there. Nothing needs removing by hand.

## Usage

```sh
./cron-jobs.sh list                    # jobs, schedules, installed state, FROM folder
./cron-jobs.sh list <job>              # the file it loads; exit 1 unless install could install it
                                       #   and `missing program: <path>` per program it runs that is gone
./cron-jobs.sh dirs                    # the job folders, in lookup order
./cron-jobs.sh install <job>|--all     # generate plist + load into launchd
./cron-jobs.sh verify <job>|--all      # installed plist still matches the generator
./cron-jobs.sh uninstall <job>|--all   # unload + remove plist
./cron-jobs.sh run <job>               # run once now, foreground (also writes the job log)
./cron-jobs.sh status [job]            # launchd state, last exit, log tail, recent failures
                                       #   `runs` counts what launchd spawned; a hand-run `run`/`exec` is not counted
./cron-jobs.sh logs <job> [lines]      # tail a job's log
./cron-jobs.sh test                    # unittest suite in tests/ (CI runs it too)
```

`--all` means every job this machine runs: the shared `<config>/cron-jobs/jobs/`,
this host's `<config>/cron-jobs/jobs/<host>/`, and any `CRON_JOBS_EXTRA_DIRS`.
Other hosts' folders are never read, so one config directory can serve several
machines (see [Per-machine jobs](#per-machine-jobs)).

`--all` reads no profile. Where `local-machine-setup` has recorded one
(`~/.config/machine-setup/profile`, or `MACHINE_SETUP_PROFILE`), `install --all`
and `verify --all` refuse and exit 1: the profile names this machine's jobs, and
`machine-setup.sh update cron` installs exactly those (sd:3186). `uninstall
--all` still runs.

`verify` renders the plist the generator would write now into a scratch
directory and compares it byte-for-byte with the installed one; it never
touches launchd. A job whose plist has gone stale — the generator changed, the
installed file did not — reports `STALE` and exits 1. A setup script can run
this per job and reinstall on a mismatch, so a plist can no longer report
healthy purely because the file exists.

## Configuration

The repository ships no job definitions. Everything per-machine lives in one
directory outside the checkout:

```
<config> = ${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}

<config>/cron-jobs/jobs/*.job         shared jobs: every machine runs them
<config>/cron-jobs/jobs/<host>/*.job  this machine's own jobs
<config>/cron-jobs/.env           the variables below (copy .env.example)
<config>/cron-jobs/notify.conf    NTFY_TOPIC for a phone push when a report is lost (copy notify.conf.example)
```

The script reads `.env` on every call, including the runs launchd starts with
only `PATH` and `HOME`, so put values there rather than only in a login shell.
An exported value wins over `.env`. All variables are optional.
Every value in `.env` is exported to the jobs, so a job that calls another tool
sees the same `SYSTEM_TOOLS_LABEL_PREFIX` as the script, also when the prefix
comes from `<config>/shared.env`.

| Variable | Meaning |
| --- | --- |
| `SYSTEM_TOOLS_CONFIG` | The `<config>` root above. Export it (not in `.env`) to move every tool's config at once. |
| `CRON_JOBS_EXTRA_DIRS` | Colon-separated extra job directories, searched before `<config>/cron-jobs/jobs/`. A job there overrides a same-named job in the config directory. Keep a schedule in another repository this way. |
| `CRON_JOBS_HOST` | The host folder's name, default `hostname -s`, lower-cased. Set it in `.env` when the machine's name changes with the network. |
| `SYSTEM_TOOLS_LABEL_PREFIX` | launchd label prefix, default `local.system-tools`; set it once in `<config>/shared.env`. Labels are `<prefix>.cron.<job>`. |

## Per-machine jobs

A job in `<config>/cron-jobs/jobs/` runs on every machine that reads this
config directory. A job in `<config>/cron-jobs/jobs/<host>/` runs only on the
machine whose lower-cased `hostname -s` (or `CRON_JOBS_HOST`) is `<host>`.

- A host job overrides a same-named shared job on that host only.
- Other hosts' folders are ignored: not listed, installed, or run.
- No host folder is fine: the machine runs the shared jobs.
- `list` prints a `FROM` column: `jobs`, `jobs/<host>`, or an extra directory.

The lookup order is: each `CRON_JOBS_EXTRA_DIRS` entry, then `jobs/<host>/`,
then `jobs/`. The first folder with `<job>.job` defines the job. The dashboard
Toolbox and `sd-db` read job files in the same order
(`cron_job_dirs` in `lib/system_tools_config.py` and in `sd_db/config.py`).

Move a job to one machine by moving its file, then reinstall there:

```sh
host="$(hostname -s | tr '[:upper:]' '[:lower:]')"
mkdir -p ~/.config/system/cron-jobs/jobs/"$host"
mv ~/.config/system/cron-jobs/jobs/<job>.job ~/.config/system/cron-jobs/jobs/"$host"/
./cron-jobs.sh list    # FROM now reads jobs/<host> for that job
```

The plist does not change, so `verify` stays `ok`. On the other machines,
`uninstall <job>` before the file leaves the shared folder.

## Retiring a job

Delete its job file and drop it from every profile and host jobs folder.
The `local-machine-setup` cron stage then uninstalls it on every machine
where `local-cron-jobs` installed it (sd:7335).

## Routines

A routine is a scheduled prompt kept as a `sys.routine` row in the sd
database (pack sd:11253). The `sys` plugin declares the kind in the root
`sd-plugin.json`. The prompt is the row's whole body, stored verbatim: it
declares no sections, because a prompt carries `## ` headings of its own.
`sd store add` cannot make a routine: it writes a body only through
sections and refuses section text with a `## ` line; it gains a
whole-body input in pack sd:11253. Until then the pack makes and edits
one through `sd_db.records` (its import and the Jobs panel), and
`sd store get sys.routine <name>` prints the prompt. `set --section`,
`set-section` and `get --section` refuse a routine by name.
Its status is `active` or `paused`; both map to row status `done`, so a
routine never shows as open work.
A job whose routine is `paused` skips each run (`exec` and `run`): it
logs `skipped: paused` and exits 0, and the watchdog counts that line as
a tick (sd:12279). Its routine is the one name its job file reads with
`sd store get sys.routine <name>` or names as `the '<name>' routine`, as
Health > Jobs finds it. No routine, no row or a failed read runs the job
as before.
A skip under the lock (paused, breaker open, the build-dispatch pack
guard) still files the reports earlier runs could not (sd:12320).

## Examples

`examples/` holds sample jobs that run tools in this repository. They are
documentation: nothing installs them. They stay templates with
`change-me` values; the installed truth is the config folder, which may be
a clone of a private repository of its own (`local-machine-setup` README,
"The config folder as a clone"). A job copied from an example is kept in
step with it by hand. Copy the ones you want:

```sh
mkdir -p ~/.config/system/cron-jobs/jobs
cp examples/health-check-nightly.job ~/.config/system/cron-jobs/jobs/
cp examples/runner-maintenance-nightly.job ~/.config/system/cron-jobs/jobs/
./cron-jobs.sh install runner-maintenance-nightly
```

health-check-nightly is manual: its runner runs it (below).

A runner job runs other jobs in order, each through `cron-jobs.sh run`:
`runner-maintenance-nightly` and `runner-backup-nightly` (sd:13527).
Each step files its own report from its own log; its `SD_REPORT_ATTENTION`
lines stay out of the runner's log, so no finding is filed twice, and so
do its wrapper's `[<step>] <time> ...` lines. A runner's report holds no
`last error line`: its log holds its steps' output, with clock times and
other jobs' findings, and a quoted line opened a new report each run. A
failed step fails the runner with one `data safe, one step failed:
<step>` line: the step's report carries the step's grade. A step that
ends before it starts its log (its lock is held, or will not open) files
no report, so its lines stay in the runner's log, the only cause
anywhere; a failed one gives `one step ended before it filed a report:
<step>; its lines are in the runner's log` and no `data safe` line, so
the runner's failure reads as at risk and pushes.
Since sd:13704 the runners are scheduled (02:45 and 05:05, their first
step's old slots) and their steps are manual, so no step runs twice a
night. A runner runs the steps machine-setup's cron stage wants on its
machine, from the stage's record `~/.local/state/cron-jobs/wanted`,
and names each one it skips. The stage wants a runner when it wants
any of its steps, so a profile that lists a step but not its runner
still runs it; a `!runner-…` line drops the runner. The stage leaves a
dropped runner that has a job file installed, and its `DIFFERS <runner>`
line says what to check before you uninstall it. A lost plist skips
nothing. With no record, as on a
machine set up by hand, every step with a job file runs and one with
none is skipped and named. While a step it would run keeps a calendar
of its own, as a config copy edited by hand may, the runner runs none
of its steps and prints one `SD_REPORT_ATTENTION` line naming each
such file; the steps' own calendars run as before. Run beside such a
step, a later one ran before the step it needs: offsite-verify passed
on a day-old snapshot. machine-setup's cron stage then lets the runner
wait: it reports `DIFFERS <runner>` naming each such file, installs no
runner (and removes one installed before), and migrates none of its
steps' untouched copies to the manual example, so every step keeps its
own calendar, as before the runners. Set `JOB_SCHEDULE="manual"` in
each named file, and the next update migrates the steps together and
installs the runner. The stage ends on one check: each wanted step is
scheduled itself or run by a wanted runner with a calendar. A step that
is neither (its runner waits, a `!runner-…` line drops it, or its copy
is manual) gets back the calendar it had before the runners, the
example's `# BASE_SCHEDULE=` line, with a `DIFFERS <step>` line why.

`sd-preview-copy`, the backup runner's second step, loads the newest
`sd-db-backup` snapshot into `~/.local/share/sd/preview.db`, the copy a
preview dashboard serves (sd:16406; the pack's `docs/sd-db-reference.md`,
The preview's copy). With no preview installed it copies nothing.

`morning-run` is one unattended Claude run for the hub (sd:15853; the
command pack's design record of 2026-12-25 for the session automations,
section 5, pack sd:15859).
Like `kiss-audit-weekly`, it feeds the pack's own texts to `claude -p` as
the prompt: `skills/sd-next/references/triage.md`, for each repository
whose lane the hub hosts, then `health.md`, with the
`decide-ask-record.md` both follow. Its tool list sets what it may do:
`sd` reads, `sd task status|note|edit|add`, `sd builds build|cancel`,
`git log`, `git show` and `health-check.sh check`. Four more reads came
after its first run was refused them (sd:15955), each in the one form
that writes nothing: `sd config get`, `sd db fence` and `sd db status`
with no argument, and `sd-ship lane list` in the checkout it stands in.
It holds no file tool:
it reads a tracked file with `git show`, so no untracked `.env` in a
checkout reaches it. It holds no push, review, delete, mail or Slack
tool, no lane verb but that read, and loads no MCP server or settings
file. Deny patterns stand
behind the list: an answer to a waiting question (`sd task note` with
`--answers`), a hidden Today row, a file `git` writes (`--output`) and
the secret files a file tool must never read. The pattern on `--answers`
is a second line: the firm guard is the pack's `SD_NOTE_KINDS`, which the
job exports from `MR_NOTE_KINDS` (`comment,question,decision`). A pack
that reads an answering note as the kind `answer` refuses it under that
list; with an older pack the pattern is the guard. A step
that needs a tool it lacks gets a note on its item and a row under "needs
a session"; a question for the operator is filed and waits on the
dashboard. The reply is the run's report; it asks for attention only when
a row waits, through two fixed lines, so the same wait folds into the
open report. Each line points to its table in `morning-run.log`, which
names the items and questions. The command judges the reply itself, as `JOB_RESULT_OK`
reads `JOB_PROMPT` jobs only: a `claude` that exits non-zero fails the
run, and so does a reply whose last `RESULT:` line is not the pack's
`RESULT: filed <n>, built <n>, asked <n>`, numbers and all. Install it on the hub alone: copy it into the hub's
`<config>/cron-jobs/jobs/<host>/`, then run
`cron-jobs.sh install morning-run`. It runs at 09:40, after
night-triage's 55-minute bound, with a 75-minute limit.

A copy does not follow later fixes to its example. A PR that changes an
example names, in its body, the commit that ports the change to the
installed copy, or says why none needs it (sd:9112).

Job files are sourced by `cron-jobs.sh` wherever they live, so `$ROOT` (this
folder) is available to them: `"$ROOT/../local-<tool>/<tool>.sh"` reaches a
sibling tool from any checkout.

## Adding a job

Drop `<config>/cron-jobs/jobs/<name>.job` (or `jobs/<host>/<name>.job` for this machine only, or a file in a `CRON_JOBS_EXTRA_DIRS` directory; shell vars) and `./cron-jobs.sh install <name>`:

```sh
JOB_SCHEDULE="0 7 * * 1"     # 5-field cron, LOCAL time; supports * N a,b,c */N; or "manual"
JOB_DIR=""                   # optional working directory (default $HOME)
JOB_PROMPT="/some-skill or any prompt"
JOB_MODEL=""                 # optional
JOB_CLAUDE_ARGS=""           # optional extra claude CLI flags
JOB_ALLOWED_TOOLS=""         # permission rules; the job gets only these tools
JOB_DISALLOWED_TOOLS=""      # optional deny rules
JOB_MCP_SERVERS=""           # optional MCP servers an allowlisted job loads
JOB_RESULT_OK=""             # optional ERE the reply's last `RESULT: ` line must match
JOB_TIMEOUT=""               # optional run limit: N seconds, or Ns, Nm, Nh; 0 = none
```

End the header comment of a job that runs an AI model with two lines, which the
dashboard's Jobs page shows: `# Done when: <one checkable outcome>` and
`# Review by: YYYY-MM-DD`, the day you decide whether the job still earns its
runs. The runner reads neither (sd:16399).

`JOB_CLAUDE_ARGS` reads as shell words: quote a path that holds spaces
(`--add-dir "/path/My Vault"`). A value holding a backquote or any of
`;` `&` `|` `<` `>` `$` `(` `)` `#` does not load (sd:14587).

Each run appends `sd.job=<name>` to `OTEL_RESOURCE_ATTRIBUTES`, so its OTel
export names the job (sd:6944). A command job gets it in its environment. A
prompt job's claude gets it through `--settings`, since settings.json's env
beats the environment; only where settings.json sets the attributes.

A run that hangs would hold the job's lock, and every later slot would log
`skipped: previous run still active` and exit 0. `JOB_TIMEOUT` bounds each run.
A job that sets none gets `CRON_JOBS_JOB_TIMEOUT` from `.env`, else two hours.
The job runs in a process group of its own. At the limit, the log gets
`timed out after <N>s (JOB_TIMEOUT); sending TERM to process group <pgid>`,
then one indented line per process of the group (pid, parent, group, elapsed
time, command), so the log names what hung.
Anything still running 10 seconds later gets KILL, with a second log line.
The run then fails with exit 124, and the failure reporting below applies.
Killing the group releases the lock, so the next slot runs as scheduled.
Three timeouts in a row open the job's breaker (sd:6831): failures.log gets
one `breaker open` line, and later slots log `skipped: breaker open` and exit 0.
Every 30 minutes one slot runs as a probe; its timeout adds no failures.log
line, and any other outcome closes the breaker. `logs/.<job>.timeouts` holds
the count; delete it to close the breaker by hand.
Set `JOB_TIMEOUT` below the job's interval: `20m` for a job that runs hourly.
`JOB_TIMEOUT=0` runs the job without a limit, as before.
A limit that is not `N`, `Ns`, `Nm` or `Nh` fails the run and names the variable.
The runner passes INT, TERM and HUP on to the job's group, so `bootout` and ^C
still stop the job. A hand-run from a terminal gives the job `/dev/null` as
stdin, as launchd does.

A prompt job that sets `JOB_ALLOWED_TOOLS` runs under
`--permission-mode dontAsk`, `--restricted` and `--strict-mcp-config`: no
inherited settings grant, no MCP server, and only the tools its rules name,
for example `JOB_ALLOWED_TOOLS="Read Grep Bash(gh pr view:*)"`.
`JOB_MCP_SERVERS="alpha"` loads exactly the servers it names, from
`~/.claude.json`'s `mcpServers`, each needing an `mcp__alpha` or
`mcp__alpha__<tool>` rule; any other name, or a name in a job with no
`JOB_ALLOWED_TOOLS`, refuses the run with one line naming the job and the
server (sd:14045).
`JOB_DISALLOWED_TOOLS` adds deny rules; end it with `$ST_SECRET_DENIES`
(`lib/config.sh`), as `--restricted` drops the operator's own Read deny rules
(sd:15877). `--restricted` loads no skills, so a
`Skill` rule is refused at load: have the prompt read the skill's file
instead (sd:14085). So is a rule list that cannot be read (an unclosed
parenthesis or quote). `watchdog` names such an installed job as `INVALID`
in its report and goes on with the others. A prompt job that sets neither still
runs with `--dangerously-skip-permissions` and logs
`permissions: unrestricted`, and `watchdog` flags it each day (sd:13576).
`JOB_UNRESTRICTED=1` is a legacy job's explicit opt-in to that skip; it
silences the flag. `examples/dependabot-daily.job` shows an allowlist.

`claude -p` exits 0 whatever the prompt concluded. A prompt that ends its reply
with a `RESULT: ...` line can set `JOB_RESULT_OK` to an extended regex. The run
then fails (exit 1) when the reply has no `RESULT: ` line, or when its last one
does not match. The runner tells the agent, through `--append-system-prompt`,
that its last message must end with that line (sd:15610); the prompt still
defines its wording. Leave that flag out of such a job's `JOB_CLAUDE_ARGS`.
The reply is printed after the agent exits, so the log of such a job fills at
the end rather than live. Example:
`JOB_RESULT_OK="^RESULT: (ok|skipped, window closed)$"`.

Jobs that don't need Claude set `JOB_COMMAND` instead of `JOB_PROMPT` — a
plain shell command run via `bash -c` (exactly one of the two, never both).
Example: `examples/secret-scan-weekly.job` runs
`local-scan-for-secrets/scan-for-secrets.sh critical` every Monday 07:00;
the scanner's exit 2 on findings counts as a failure on purpose, so leaks
open a failure report (see Failure reporting below).

`install` translates the cron expression into launchd `StartCalendarInterval`
entries and loads `<prefix>.cron.<name>` into `gui/$UID` (prefix from
`SYSTEM_TOOLS_LABEL_PREFIX`, default `local.system-tools`). Re-run `install`
after editing a job to apply changes.

`JOB_SCHEDULE="manual"` installs a job with no calendar: the plist has no
`StartCalendarInterval` and `RunAtLoad` is false, so only `launchctl kickstart`
starts it, which is what the dashboard's Run now sends. `list`, `status` and
Management's Schedules say `manual`, and `watchdog` skips it: it has no cadence
to fall behind (sd:4965).

A reinstall waits up to about 10 seconds after `bootout` for launchd to release
the label: a job that is running holds it a little longer, and a `bootstrap`
in that window fails with `5: Input/output error`. A refused `bootstrap` is
retried once. If it fails again, `install` prints `failed: <job> (<launchctl
message>)` instead of `installed:` and exits 1. `install --all` goes on to the
next job and names every failed job at the end (sd:2574).

`install` and `uninstall` take the job's lock before they touch launchd, because
`bootout` stops a running job. While a run holds the lock, they print
`<job>: a run is in progress; retry after it ends`, change nothing and exit 1.
They refuse the same way when they cannot test the lock. The lock sits beside
the log launchd names for the loaded label, so a label that another checkout
installed is judged by that checkout's runs. A job whose files still wait in
a checkout's `logs/` is judged by the lock there, where its run writes: the
label's working directory, or this checkout with no label loaded (sd:14065).
They keep the lock until the label
is back, so a slot that fires mid-install logs `skipped`. `--all` goes on to the
next job. The `machine-setup` cron stage prints `FAILED` for that job and goes
on; its next update retries (sd:3317).

A run cannot reinstall its own job: `machine-setup-update-nightly` met its own
stale plist each night and failed (sd:9826). A run exports `CRON_JOBS_RUN`,
and `install` of that job from inside it loads a one-shot helper,
`<prefix>.cron-reinstall.<job>`, prints `deferred:` and exits 0. The helper's
plist sits in `~/.local/state/cron-jobs/`; it waits up to `CRON_JOBS_REINSTALL_WAIT` seconds
(14400) for the run's lock, installs, then removes itself. The cron stage
reads a job whose helper is running as `PENDING`, not drift. A helper that
fails writes `<label>.reinstall.failed` there, which the cron stage prints as
`FAILED` until any later `install` of the job succeeds: the helper's, one
by hand, or a hand-run update. `uninstall` cancels a pending
reinstall under the job's lock.

Every plist names `PATH`, `HOME` and `SYSTEM_TOOLS_CONFIG`, the root `install`
ran under: launchd gives a job only the environment its plist names, so `exec`
finds the job file under a non-default root too (sd:2519). A plist installed
before that names no root, and `verify` reports it `STALE` until `install`
rewrites it.

Every plist runs `~/.local/libexec/system-tools/job-launch /bin/bash
<dir>/local-cron-jobs/cron-jobs.sh exec <name>`. Under launchd, Apple's
`/bin/bash` passes its Full Disk Access only to Apple tools: Homebrew python
under it is charged to itself and loses its grant on each upgrade.
`job-launch` (`job-launch.c`) is not an Apple binary, so its one grant covers
every program a job runs (sd:6456). `install` builds it when it is missing
and never rebuilds it, because a rebuild drops the grant. Grant it Full Disk
Access once per machine. After a change to `job-launch.c`, delete the binary,
run `install`, and grant it again.

The `local-machine-setup` cron stage reads that command to tell its own agents
from another installer's agent under the same label prefix. It uninstalls only
its own. Change the command in `write_plist` together with `cron_plist_ours` in
`local-machine-setup/machine-setup.sh`; a test there renders a plist with this
script and fails when the two disagree.

## Failure reporting

Every run's report goes to the workflow database (`sd reports ingest`). A run
that exits non-zero, or prints a line `SD_REPORT_ATTENTION: <reason>`, opens a
Reports row that needs attention, and Today lists it until it is acknowledged.
A job with findings prints that line and exits 0; nothing is mailed or pushed
(sd:3454). The wrapper also appends to `logs/failures.log`, once per streak:
the first non-zero exit, then one `recovered` line at the next success
(sd:13133). `logs/.<job>.failing` marks the open streak.
A failed run also gets `SD_REPORT_ATTENTION: last error line: <line>`:
its last output line that reads as an error, else its first line that
says `held` or `incomplete`, else its last line, so the alert names the
cause (`last_error.py`, sd:14613, sd:14730). A run that ended
with the timeout code 124 names its limit alone. No runner text is
quoted, wherever it stands in a line: a `[<job>] ` line, a mark, or a
row of the timeout's process tree, which holds full command lines. A
changed line opens a new report rather than folding into the open one.

Before a job starts, the runner reads its `JOB_DIR` until it answers, up to
300 s (`folder_ready.py`, sd:16059): macOS can hold that read and end it with
`Interrupted system call`. The job runs once, after the folder answered. A
folder that never answers fails the run with `cannot read JOB_DIR <folder>`,
its data safe. With a macOS access dialog open, which nothing under launchd can
answer, that line starts with the cure: `answer the access dialogs on <host>'s
screen (UserNotificationCenter open)` (sd:16926). A read the job makes elsewhere
is the job's own.

One failure pushes to the phone: one that puts data at risk (sd:5997). A
failed run that proved its data safe prints
`SD_REPORT_ATTENTION: data safe, one step failed: <step>`, and any other
failure is at risk (ruling on sd:6030). A run that fails before its
workload starts (a job file refused at load, a `JOB_DIR` it cannot enter,
no agent to start) touched no data, and the wrapper prints that line for it,
after a `starting (refused: <step>)` line when the run had not printed its
own: the report grades only lines after the run's start line (sd:14085). Only the run's own lines count. A
signal that ends the runner while the job runs, such as launchd's TERM at
shutdown, is named as the cause in the log, the report and the push
(`interrupted by a signal to the runner`), and the grade stays the job's.
The wrapper sends the job TERM and waits `CRON_JOBS_TIMEOUT_GRACE`
seconds for it (default 30, so a lane run's unwind ends first; a job
file may set its own). Each plist's `ExitTimeOut` is that grace plus
30 s, so launchd's KILL waits for the outcome; a job still running then
is named in the log (sd:7105). A grace raised after install is cut to
fit the installed `ExitTimeOut` until a reinstall (10 s under a plist
from before that key), for that shutdown wait only: a `JOB_TIMEOUT`
keeps the job's own grace. The run's retry record
(`.<job>.reporting.<run>`) is on disk before its report starts. The
wrapper pushes through `local-notify` with `-c ntfy -p high` and no `-b`,
so it reaches the phone where `NTFY_TOPIC` is set in local-notify's `.env`,
and only an ntfy delivery counts as sent. The
push names the job, the host and the exit code, and no log line. It goes
out once; `logs/.<job>.pushed` holds the next until a run passes or grades
itself safe. A push that fails is named on stderr and tried by the next
failing run. The hourly sd-db backup example grades a failed NAS step safe:
its verified snapshot is already on the local disk.

The ingest folds a run into the open report with the same job and reason, and
gives that report the newest body; the reason is every distinct
`SD_REPORT_ATTENTION` line of a run. So a
finding job prints one line per finding, each naming its host and the finding,
not the date: the same findings each night stay one open report that counts the
nights, and a new or changed finding opens its own (sd:4182). A run whose lines
are a subset of the open report's folds into it too, and the report keeps the
smaller set in `repeats.basis` (pack sd:4658). The host stays in
each line because every host files under the one job name. The host's newest
run, when it exits 0 with findings and a whole log, closes every other open
findings report of its job and host as `superseded by sd:N` (pack sd:4641). A
late run or a replay closes nothing. These stay open: a failure report, one
with a followup a person wrote, one another host's run folded into, and one
filed before the host was stored. The host's newest clean run, with no
findings, closes its open failure and findings reports under the same rules,
as `recovered: clean run <job>:<run id>` (pack sd:7729). An acknowledged
report takes the same findings while they repeat each night on that host, and
stays done; after a clean night, a failure or other findings, they open a new
report (pack sd:4629). A failed run's reason is `job exited N on <host>`, and
it never folds into an acknowledged report.

A report that does not reach the database (no `sd`, the hub down, a database
error) is not lost: the wrapper posts a macOS notification, pushes to
[ntfy.sh](https://ntfy.sh) when `NTFY_TOPIC` is set in `notify.conf`, and the
job's next run files it first, so the findings a producer will not print
again are kept (sd:3537). Several lost reports of one job file one by one,
oldest first, each under its own run id from its own offset. The hub grades
a failed run by the lines after that run's own start, and it answers a run
id it already holds with the old result, so one report for the whole queue
hid an older run's finding (sd:15853). A replayed slice stops where the next
pending run, or the run that replays it, starts (`--end`, sd:16040), so a
run that waited files only its own lines. The first report that fails stops the replay
and keeps itself and every later line for the next run: a call past its
bound, a hub that is down, any other answer. One answer drops a record:
the hub's refusal of a run it already filed with other text (`this report
identity already has different evidence`). No later call can pass, and such
a record held the log's rotation and every later lost report for good.
That one line goes, named in the log, and the rest of the queue files on.

`status` lists only failures that are still outstanding. A logged failure is
dropped once the job's own log records a later `[<job>] <ts> done` line, so a
job that failed at 02:16 and succeeded at 02:16 the next night stops being
reported. When every logged failure has been followed by a success, `status`
says so instead of reprinting a list nobody can act on. The comparison is a
string compare of the `%Y-%m-%dT%H:%M:%S%z` stamps — correct while the offset
is stable, off by a day across a DST change.

`status` also answers with an exit code, and `local-health-check` reads it: 0
healthy, 3 when no job it was asked about is installed on this machine, 1 when
the evidence says a job's last run failed and nothing has recorded a success
since. `health-check.sh` drops launchd's counter for a `<prefix>.cron.*` label
only when `status` exits 0 for that job; it still reports a plist that is not
loaded, which only launchd knows.

**launchd's failure stands, and only a recorded success retires it.** That is
the inversion the ninth round of the #486 review asked for, and it is the one
thing to understand about everything below. Every earlier round asked when
launchd's non-zero exit could be *suppressed*, and hardened the evidence that
fed the suppression; each hardening closed the hole in front of it and opened
the next one, because absence of recovery evidence was still being read as
recovery. A failure is now retired only by positive, self-contained evidence
that a later run succeeded. No record, a record in an earlier format, a record
from another lifetime, a fresh lifetime, a label launchd does not hold: each
of those is silence. Silence suppresses no failure and invents none.

**The run stamps its times.** `logs/.<job>.stamp` holds `started=` from the
moment the run takes its lock, and `ended=` and `exit=` once it records an
outcome, all in UTC (sd:2210). A start with no end is a run in progress or one
no trap saw end. launchd keeps no run time and a log's write time is not one,
so the dashboard's Management page reads this file as the job's last run.
`status` does not read it.

**The run writes its own outcome down.** `logs/.<job>.runs` is written by a
completed run and by nothing else. `exit=<code>` is that run's own exit code
and is always written. `runs=<n>`/`lifetime=<coalition id>`/`boot=<kern.boottime
sec>` name the run and are written when launchd can supply them, all three or
none. An idle label on some machines prints no coalition, so a hand run there
writes a bare `exit=` that cannot retire launchd's failure; the next passing
scheduled run does (sd:4920). Matching an absent coalition instead would let a
reload inside one boot reset the counter and pair an old success with a new
failure. The run writes the record to a temp file and renames it into place, so a
reader sees the old record or the new one, never part of either. The run
removes `logs/.<job>.attempt` only after the rename succeeds: a run that could
not record its outcome keeps the marker, which withdraws the earlier success.
Every completed run has an outcome; only some have a launchd identity —
launchd holds no coalition for a label it has bootstrapped and not yet spawned,
which is every label after a reboot, so a run by hand in that window has no
identity to write. Aborting the write there left the previous lifetime's
record answering for the newer run, in both directions: a manual failure after
a recorded success read `exec_exit=7 status_exit=0`, and a manual success after
a recorded failure read `exec_exit=0 status_exit=1`, so a hand-run recovery
could not clear a finding until the next scheduled run. Until it was there, the record carried the run's identity and `status`
re-derived the outcome by matching an anchored pattern against the log — two
independent readings of one run, which disagree the moment the job's own
output has no trailing newline: `printf error; exit 7` writes
`error[demo] … FAILED rc=7`, the anchor does not match it, the identity fields
advance as usual, and an earlier `done` passes every freshness check. Wherever
launchd holds the label, which is every installed job, nothing parses log text
to decide pass or fail any more. The log's `done`/`FAILED` line still decides
in one case: the label is not loaded, and no run has recorded an outcome, so
nothing else holds a verdict (step 5 of `job_is_broken`'s ladder).

**The other three fields say which run the record is**, and that is all they
decide: whether the record may supersede launchd's verdict. They are checked
against launchd, and all three must match, or the record supersedes nothing —
it is still the latest known outcome, and it still outranks the log.

The two halves of that rule are asymmetric, and the asymmetry is the point. A
recorded FAILURE reports on its own: the record holds the last completed run
there was, a later completed run would have replaced the file, and reporting is
the safe direction anyway. A recorded SUCCESS may retire launchd's failure only
with the identity, because "later than launchd's last spawn" is what those
three fields prove and nothing else does. Without them a success waits behind
launchd's verdict and answers only where launchd has none.
`runs` is launchd's own spawn counter, incremented at spawn — measured, not
assumed: a probe agent kickstarted three times read `runs = 1, 2, 3` from
inside its own three runs. The test is equality: a counter ahead of the record
is a run that recorded nothing, and a counter behind it is a record from a
lifetime the tokens failed to separate. The coalition id is the label's
resource coalition, constant across the runs of one lifetime (three kickstarts
read `runs = 1, 3, 5` under the same id) and changed by every bootstrap,
including a `bootout` plus `bootstrap` inside one boot that boot time cannot
see. The boot token is `kern.boottime`, which separates the boots across which
that id repeats — it is a boot-local counter, so a post-reboot label can be
handed the id a pre-reboot record already names. Each covers the other's blind
spot.

A hand run is what makes this work in sd:1201's own case. `run` and `exec`
from a shell never reach launchd, so they leave `runs` untouched and record
launchd's current count with their own exit code. The re-run that fixed a job
is therefore a completed success at launchd's newest run number, and it is the
one thing that retires launchd's failure.

**Only a completed run writes the record.** A start is not a completion: while
the number was also written at spawn, a run killed by SIGKILL afterwards left
the count level beside the previous `done` and read as healthy. Nothing keeps
a job from reporting itself through its own slot either, because a job launchd
reports as `state = running` is named rather than judged — launchd counted that
run at spawn and it has recorded no outcome yet. That covers a `status` read
from inside a running job, which is what `local-health-check` is.

**A run that started and recorded nothing withdraws a recorded success.**
launchd's identity cannot see a hand run at all, so two successive hand runs
carry the identical triple and the first one's `exit=0` kept proving it was
the newest run after a second hand run died on SIGKILL. `logs/.<job>.attempt`
is written before the command runs and removed when an outcome is recorded,
which every path that finishes does, including the trap that catches a
failure. What survives it is a run no trap could see, and its marker takes the
recorded success out of the ladder. That is not a failure of its own: it
leaves launchd's evidence to decide, so it reports only where launchd already
held a failure. The marker carries the boot it was written in, so one left by
a power cut is debris after the next reboot — by which point the record's own
identity has stopped matching anyway.

**No record means no opinion, not a failure.** An installation that predates
this carries a green log and nothing beside it, and a record in any earlier
format — the bare number this began as, the `runs=`/`boot=` pair, the
`runs=`/`lifetime=` pair, or the three-field record without `exit=` — carries
no outcome and reads the same way. A record with `exit=` and no identity is
none of those: it is the current format with fields absent, it carries an
outcome, and it is read as one. None of that is evidence of a failure,
so none of it produces one: launchd's own last exit decides, and a clean exit
there leaves the job unreported. Only when launchd holds no verdict either,
because the label is not loaded, does the log's last `done`/`FAILED` line
decide. `install` writes no record for the same
reason. It bootstraps the label, so launchd sits at `runs = 0` and
`last exit code = (never exited)` and holds no verdict; a record written there
would have to claim an exit code for a run that has not happened.

The bound on that is one run per job. A job whose launchd exit is non-zero and
whose recovery was a hand run — sd:1201's own jobs — is reported again until
its next completed run writes a record, because the `done` in its log is text
that F3 proved can lie. Two of this machine's jobs were in that state when the
change landed.

**A job launchd has not run yet is pending, not broken.** An installed job
with no record, no log and no launchd verdict is unknown, and this file
reports unknown — a 0 with nothing behind it retires launchd's counter in
`health-check.sh`. The one exception is launchd saying, itself, that it has
not run the job: a label it holds and has not spawned prints `runs = 0` and
`last exit code = (never exited)`, and then there is no outcome *because*
there has been no run. Reported as a failure, every newly installed job was a
nightly finding until its first slot — weeks for a monthly job.

Both readings are required, and that keeps the exception away from the case it
must not touch. A label launchd does not hold prints neither field, so an
installed plist that is not loaded stays reported; `health-check.sh` also
reports that one separately, and only launchd knows it. A recorded failure is
untouched either way: pending is about the absence of an outcome, never about
overriding one.

**Zero runs in a lifetime is no evidence, not a missing one.** launchd prints
`runs = 0` for a label it has bootstrapped and not yet spawned, with no
coalition block, because no process has been placed in one, and
`last exit code = (never exited)` — all three measured on this machine, before
and after a `bootout`/`bootstrap` of a label that had already exited 7. That
is the state of every label for a while after every reboot. There is no run
here for the record to be about and no verdict from launchd either, so the
last recorded outcome stands. Reading that zero as an unaccounted run made a
normal reboot a finding against every green job until its next slot — days for
a weekly job, weeks for a monthly one — with no failed invocation anywhere.

A hand-run counts. `run` and the LaunchAgent are the same code path, and both
write the job's log: launchd through the plist's `StandardOutPath`, `run`
through a tee (skipped when stdout already is that file, so launchd runs are
not doubled). Before that, only the failure half of a hand-run was recorded —
`logs/failures.log` was appended on any run, while the `done` line that clears
it landed only under launchd. So running a job by hand could raise a failure
that nothing but the next scheduled firing could clear, and left the job
looking stale to `watchdog`, which reads the last `done` or `FAILED` line.

That tee adds time to a hand-run, and most of it is the one sleep after tee has
already exited. Closing the last writer is what hands tee its EOF and on macOS
that wakeup is sometimes lost, so the run's teardown reopens the FIFO to deliver
it, up to fifty times, sleeping 0.1 s between tries (sd:773). In the ordinary
case it takes one try, so the added time is roughly the real wall time of one
`sleep 0.1`, and that overshoots by an amount that varies with timer behaviour
and load. Measured at sd:808 on one Darwin 25.6.0 arm64 machine at load 5.5-8.6,
30 runs of a three-line job per variant, three repeats: every run with the loop
did exactly one iteration, and the loop added 0.165 s a run (0.043 s without it,
0.208 s with it). The same count held with a 0.01 s sleep, so tee is gone well
inside the first 0.1 s. A 0.01 s sleep cut the added time to 0.040 s, about 75%
less; 0.02 s for the first five tries cut it to 0.077 s, about 53% less. A probe
of the same shape on the same machine at the verification of system #357, load
3.9-5.1, measured +0.237 s with cuts of 70% and 36%, because `sleep 0.1` took a
median 0.23 s there. These are two sessions' figures, not fixed costs. The 0.1 s
sleep and the bound of 50 are kept by owner decision (sd:808, 2026-09-14). The
measured cuts saved 0.085-0.165 s a hand-run in those two sessions (sd:808:
0.125 s with a 0.01 s sleep, 0.088 s with the 0.02 s form; the #357
verification: 0.165 s and 0.085 s), on hand-runs only. The alternative, 0.02 s
for the first five tries with the bound raised to 54, keeps the five-second
window by arithmetic only and was not timed against a stuck tee. A scheduled job
pays none of this — launchd already has the job's stdout on the log, so no tee
is started and the teardown returns at its first line.

The loop bounds the spinning, not the hang. Fifty reopens over five seconds
that fail to release tee end at the same `wait` as before and the run blocks for
ever, which is the failure sd:773 is about. The reopen makes that much less
likely and not impossible: measured at sd:773 on one machine, 4 hangs in 3000
runs without it and 0 in 3000 with it. Killing tee once the bound is spent would
trade the residual hang for a truncated log, and the end of the log is the half
worth reading, so it is not done.

A prompt job's `claude -p` also writes its own trace, per run, to
`logs/<job>.debug.<run>.log`, where `<run>` is the run id the report carries
(`YYYYMMDDTHHMMSSZ-<pid>`), through `--debug-file` on the agent call. A
passing run keeps its trace as a failed one does, so a stalled run can be
compared with a passing one (sd:5293). After every prompt-job run the runner
keeps the newest five per job and removes the rest, so the log directory
stays bounded. The job log never quotes the trace. Read it after an exit the
runner cannot explain, such as `error: An unknown error occurred (Unexpected)`
(sd:972): that text is the runtime's, printed before any session exists, and
the debug file is the only record of what the binary was doing. The log's
second line, `[<job>] <ts> agent: <path> -> <target>`, names the binary
`claude_binary()` resolved and what it links to, so a version flip between
two runs is readable from the log. A `JOB_COMMAND` job gets neither.

## External dependency: google-workspace-mcp

Prompt jobs that read or send Gmail can go through a host
**google-workspace-mcp** server (`mcp__workspace-mcp__*` tools, HTTP on
`localhost:8083`). It is not part of this repo; a LaunchAgent keeps it alive
(`RunAtLoad` + `KeepAlive`). If it's down, such jobs should skip the mail step
and say so; check `launchctl print gui/$UID/<its label>`.

`KeepAlive` restarts only a process that exits. A server that hangs while its
process lives (2026-09-25) is caught by `workspace-mcp-watch` instead: every
10 minutes it runs `local-workspace-mcp/workspace-mcp.sh watch`, which probes
with an MCP initialize and restarts the agent once when that goes unanswered.

## Gotchas

- Jobs run with `--dangerously-skip-permissions` — headless runs can't answer
  permission prompts. Only add jobs whose prompts you trust end to end.
- The agent binary is resolved when a prompt job runs, in this order: an
  exported `CLAUDE_BIN`, `claude` on `PATH`, `/opt/homebrew/bin/claude` (the
  `claude-code@latest` cask), then `~/.local/bin/claude` (the native installer,
  kept for a machine without the cask yet). None of the four means the job
  fails with one sentence
  naming `CLAUDE_BIN` — not a "no such file" from exec, which is what a bare
  name fallback gave any caller that reached this script without a login
  shell's `PATH`. `list`, `verify` and `help` never resolve it.
- A prompt job's `claude -p` runs with `SD_HANDOFF_RESTORE=0` in its
  environment, set on that one call and not exported for the run. The pack's
  SessionStart hook (`bin/sd-handoff-restore`) otherwise restores a pending
  handoff packet into any session that starts in the repository, and an
  unattended 3 a.m. job is not the session the packet was written for — it
  would consume it. The pack's `sd-handoff` SKILL.md has said this script
  exports the variable since the hook shipped; until 2026-09-11 nothing here
  did. `JOB_COMMAND` jobs are untouched. `./cron-jobs.sh test` is the check:
  a fake `CLAUDE_BIN` records the environment it was started with.
- Auth: uses the `claude` CLI's stored account. **The cswap-sync job switches
  accounts** (see `local-cswap`) — a job that fires right after a switch runs
  on whatever account is active. Skills pinned to one account's connectors (Notion, Drive)
  may fail on the wrong account; that surfaces as a failure report.
- claude.ai-hosted connectors that need interactive re-auth will fail
  headlessly — re-auth in an interactive session, the cron run picks it up.
- launchd runs missed `StartCalendarInterval` jobs once when the Mac wakes,
  but not if it was powered off — a skipped week stays skipped.
- Overlap protection: a job still running when its next slot fires is skipped
  (a kernel `flock` on `logs/.<job>.flock`, taken through perl). The job's
  processes inherit it, so it stays held while any of them runs, even with the
  runner killed. The kernel releases it when the last one exits, so a SIGKILL
  leaves no stale lock behind. A run that ends releases it itself, so a daemon
  the job started (1Password's `op`) does not hold it after the run.
- `status` names a run that started, recorded no outcome and whose process is
  gone as `abandoned` in its verdict line. That is not a failure: the exit code
  stays 0, and the next completed run clears it.
- LaunchAgents run only while you are logged in (not logged out / FileVault
  pre-login).
