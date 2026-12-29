# local-dependabot

The contract for `dependabot-daily`, the scheduled job that resolves Dependabot
pull requests across the repo fleet every morning, unattended.

The daily sweep is prompt-driven — `cron-jobs.sh` runs
`claude -p` on the job's own allowlist and points it at the sd routine
row, `sd store get sys.routine dependabot-daily --field body`, which is the
whole product. That is deliberate: the
work needs judgement a shell script cannot supply. Classifying a grouped bump
by its widest member means reading Dependabot's prose; deciding whether a
repository's CI actually ran means understanding what a skipped job is; and
three of four holds on the first manual sweep came from repo-specific
tripwires an agent had to read and understand, which a naive
`if major then skip` script would have merged straight through.

The one script here is the other verb's mechanical half: `dependabot.sh
holds` is the held-bump watcher's pass — discovery through the same two
gates, the three probes, the lift sequence and supersession, exactly as the
second half of the routine states them — and `dependabot.sh test` is the
suite that pins it against a GitHub double and a registry double, because the
acceptance criteria assert edit order and idempotence, which a prompt cannot
be asserted for. Writing a hold in the first place stays the agent's
judgement.

The grant is the routine's own git and gh verbs, with exact git rules for each
checkout (sd:15877); the job file says how. `sd-ship` and the text of a comment
stay unbound, so the instructions are narrow too. The routine is written as
a contract rather than a description for exactly that reason — nobody is
watching this run.

## Usage

```sh
../local-cron-jobs/cron-jobs.sh install dependabot-daily   # load into launchd
../local-cron-jobs/cron-jobs.sh run dependabot-daily       # run once, now
tail -f ~/.local/state/system/cron-jobs/logs/dependabot-daily.log       # watch it work
./dependabot.sh holds --dry-run --repo platypeeps/example-site  # the watcher, reading only
./dependabot.sh allowed                                    # repositories outside platypeeps it may take
./dependabot.sh test -v                                    # its suite
../local-cron-jobs/cron-jobs.sh install dependabot-holds-weekly  # the watcher, weekly
../local-cron-jobs/cron-jobs.sh run dependabot-holds-weekly      # one pass over the fleet, now
```

Edit the contract in the sd store (`sys.routine`, title `dependabot-daily`);
an edit to its deny list needs the same edit to `DENIED` in `holds.py`.
Schedule and prompt live in `<config>/cron-jobs/jobs/dependabot-daily.job`
(examples in `local-cron-jobs/examples/`).
Runs 06:20 daily — before the working day, clear of `maintenance-nightly`
(03:45) and `repo-sync-nightly` (02:45), which fast-forwards the checkouts the
job enumerates from.

The watcher is the second job, `dependabot-holds-weekly`, Monday 05:45 —
before that morning's daily sweep, so a rebase it asks for is swept the same
day. It is a `JOB_COMMAND` job and not a prompt: it runs `dependabot.sh
holds` over the fleet, whose output is already the log the contract
specifies, one line per record in the words a person searches for (`HELD`,
`LIFTED`, `LIFTED-EARLIER`, `CARRIED`, `UNKNOWN`, `MALFORMED`, `IGNORED`)
and a `TOTAL`. Nothing sits between the script and the log to paraphrase it.
It exits 0 on a week that lifts nothing, for the same reason the daily sweep
does; the failure banner is for a run that could not happen at all. The first
records it watched were three hand-written holds on a website repository,
evaluated `HELD` the same day.

## What it will and will not do

Merges patch and minor bumps whose checks are proven to have actually run and
which GitHub reports `CLEAN`. Never merges a major, a Docker image digest, or
anything in a repository with no CI configured — "no checks reported" is not
"checks passed".

A repository whose CI is the local gate (`local` in `sd db repo list`) has no
check on a Dependabot head until `sd-ship` runs the gate. There the sweep lands
each admitted PR through the itemless `sd-ship` review, prepare and merge,
whose gate and exact-head merge prove the same two things. A blocking review
becomes a hold comment on the PR that carries the findings.

Two gates decide which repositories it touches at all, and they are different
questions. Write access says a merge would *succeed*; the owner gate says one
is *wanted*. Both must pass. The owner gate is a written deny list, the
`platypeeps` owner, and an allowed list: repositories named as never-touch are
checked first, so a deny survives anything that would otherwise re-admit them.
The allowed list is the operator's consent for repositories outside
`platypeeps`; it lives in the workflow database as each repository row's
Dependabot setting, set on the dashboard's Management page or with `sd db repo
dependabot PATH yes`, and `./dependabot.sh allowed` prints it. Two checkouts
of one repository are two rows, and a no on either withdraws it. When it cannot
be read (no command pack, no hub), the gate takes no repository outside
`platypeeps` and names the reason. See the routine for the lists, and for why
they are written out when everything else here is enumerated at runtime.

A run has two hours. After 75 minutes it starts no new pull request, prepare
or merge, and after 105 minutes it stops waiting and reports (sd:16376). The
pull requests it left read `SKIP deadline`, the `RESULT:` line names their
repositories, and the run's report shows on Today. The next run takes them up.

It exits 0 whether or not anything merged. Finding pull requests it could not
merge is the job working correctly; failing on that would fire the failure
banner every morning until the signal meant nothing.
