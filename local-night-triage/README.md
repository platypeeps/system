# local-night-triage

The night triage job (sd:8143). Each morning at 08:40, after the day's
scheduled jobs, one unattended Sonnet run answers one question: are there
system, workflow or operational issues on this machine? It repairs what it
may, files code bugs, and this machine's alerts get settled.

The design is `docs/work/archive/2026-11/2026-11-08-night-triage/design.md`.

## Usage

```sh
./night-triage.sh run      # the four steps below, once
./night-triage.sh test -v  # this folder's suite, with a fake sd and claude
```

Install it on every machine: copy `local-cron-jobs/examples/night-triage.job`
into `<config>/cron-jobs/jobs/`, list `night-triage` in the machine's
`.cron` profile, then run `cron-jobs.sh install night-triage`.

## Steps

1. **Release.** For each claim an earlier run left in
   `~/.local/state/system/night-triage/claims`
   whose latest note from this job is still its claim, a note releases
   it. An `sd` failure keeps the claim in the file and stops the run with
   exit 1.
2. **Claim.** `sd reports list`; each `planning` alert whose report names
   this machine (lower-cased `hostname -s`) is claimed with a note,
   `night-triage on <host> claims it`, written with `--if-revision`. A
   report takes no `sd task status`: the pack refuses every move of the
   `report` kind. The row goes into that file before the note, so a
   crash between the two still leaves a row to release. An alert whose
   latest note from anyone but the ingest and this job is a claim
   (`claimed ...` or `<who> claims it`, in any case, but not one that
   says nobody holds it) is skipped, before any unpark, and so is one
   already `in_progress` or parked (sd:9243). A claim older than 24 hours is a crashed
   session's and holds nothing; one whose age cannot be read still holds
   (sd:9272). A park this job made wakes: `sd task edit N --unpark` and
   a note, once the day after its wait date comes, or once the job's run
   count (`repeats`, which a folded repeat bumps) passes the one the wait
   recorded. A park is this job's only when the pack's latest park or
   unpark note is a park whose reason is the job's own,
   `night-triage on <host>: waits until <date> on <job>: parked (runs: N).`
   A park with no reason or another one is a hand park and stays
   (sd:9272, sd:9348); a park note the job cannot read stays too, with
   a warning on stderr.
3. **Triage.** `claude -p` on Sonnet reads the alerts, the Operations, this
   machine section of `sd today`, and local status. A failed `sd today`
   fails the run. Operator ruling "Repair
   and file": it may rerun a failed job, restart a service, and file a code
   bug with `sd task add` in the owning
   repository (`--belongs-to` the system or pack checkout on a satellite).
   A delete, restart or rerun a hub session can do but this run cannot
   goes to a `--kind followup --ref hub:<host>-<slug>` item, answered
   `filed`; `operator` is left for what needs the person (sd:8969).
   So does a rerun of a long nightly job (`prompt.md` names them), and the
   run never sleeps: one that waited on two such jobs hit its bound and
   settled nothing (sd:16054).
   It holds no merge, push, sudo, scheduled-job, permission, mail, Slack or
   credential tool, and no alert writer. It replies with one answer per alert.
   Its file tools read the system checkout and `~/.local/state/system`
   only (`--restricted`, `--add-dir`), and a deny list keeps them off
   secret files (`.env`, key files, `secrets/`). It holds no `tail`: a log
   outside those folders is a hub session's to read, so such a repair ends
   as `filed`. It removes no file: a live lock and a queued report sit in
   the cron logs folder, so a stale file there goes to a hub session the
   same way, with the rule in the item: a job's log goes only when no
   `.unreported` or `.reporting.*` record names it. It holds no `ps` or `pgrep`: each prints a whole command line
   (sd:15853, sd:15876). `cron-jobs.sh status <job>` tests the job's lock
   and says whether its run lives. It holds no `launchctl print`, and
   `launchctl list` with no label only (sd:15896): `print` shows a
   service's arguments and environment. `status` prints a job's launchd
   state, last exit code and run count.
4. **Settle.** Each alert gets one note, which releases the claim. The
   note carries `--if-revision` of the state judged, and the acknowledge
   `--if-revision` of the state the note left: a writer in between
   refuses the write, and the job judges again from the new state. A
   person who wrote on the alert during the run gets it left to them.
   - `fixed` with evidence for every followup open at settle time (read
     again, so one a rerun added counts), each one the ingest's own:
     acknowledged with `sd reports acknowledge N --resolve-followups`
     (`--resolve-actions` once pack sd:11276 renames the note kind
     `followup` to `action`; the job reads both kinds);
   - `fixed`, but a person wrote an open followup: stays open for that
     person, since only they accept a fix or check of their followup;
   - `filed`: stays open and cites the item;
   - `operator`: stays open on Today, with the exact action and why no tool
     can do it;
   - `waiting`, naming a scheduled run and a real date within 8 days: the
     note gives the date and the job's run count, then
     `sd task edit N --park --reason <the same wait>` parks the alert
     (sd:9243; `--reason` needs pack sd:9520); another date
     gets a "not settled" note;
   - anything else: stays open with a "not settled" note.

The raw reply stays beside `claims` as `<date>.reply`. A run moves what an
older checkout left in `state/` there. `SD_PACK_ROOT` names the pack,
and `CLAUDE_BIN` names the claude binary.

## Failures

A read (`sd reports list`, `sd task show`) that finds the hub
unreachable waits 30, 60, then 90 seconds and asks again before it fails
the run: a tailnet blip passes in a minute or two (sd:15466). Each step
spends those waits once, however many reads it makes. A write is never
asked again, as a session that ended mid-request may have landed it.

A failed step exits non-zero, and cron's failure channel reports it. A
failure before step 4 releases every claim with a release note and no
verdict; the alert's status and followups stay as they were. The failure table
is in the design.
