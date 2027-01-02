# local-health-check

Nightly computer health review; findings and suggested fixes go to Reports and Today.
Complements local-maintenance (upkeep: updates, mounts, cert, disk space,
log rotation) — this one asks "is the machine sick?", not "is it tidy?".

## Usage

```sh
./health-check.sh check   # print the report, without the log-fault count
./health-check.sh run     # the same, marked for Reports (cron entrypoint)
./health-check.sh test    # the status sweep's unittest suite (-v forwarded)
```

With findings, `run` prints one line per finding, `SD_REPORT_ATTENTION: health
check on <host>: <finding>`, and exits 0. A finding leaves out a measure that
drifts (a load average, a crash count), so the same findings each night stay
one open report, fewer of them fold into it too (pack sd:4658), and a new or
changed one opens its own and
closes the older one on that host, with the exceptions
[`local-cron-jobs`](../local-cron-jobs/README.md) names. The
cron run's ingest maps that line to a report that
needs attention, so Reports and Today carry it until it is acknowledged;
nothing is mailed (sd:3454). A clean run prints no such line.

## Checks

- app crash reports (`.ips`, last day) and kernel panics (last week) from
  both DiagnosticReports folders; a process that crashed in the last day and
  on an earlier night within a week is the finding, one that crashed on one
  night only, however often, goes to the notes (sd:16806);
  crashes count once per process name (a
  pid before the extension, as in `.claude-mem-<pid>.tmp`, is dropped), an
  `ExcUserFault_` report under its process, and `JetsamEvent` reports
  (memory pressure, not a crash) are left out; a report whose header names
  a `bug_type` other than a crash (309, or 109 legacy) is left out too, such
  as a weekly usage-analytics batch (58), and so is a simulated fault
  (`"is_simulated":1`, as an `ExcUserFault_` report), whose process ran on
  - a codex child that dyld aborted because the codex sandbox blocked its
    library (`parentProc` codex, `blocked by sandbox`) is a counted note,
    not an app crash nor a finding: an upstream codex defect (sd:12006)
  - a `gtimeout` or `timeout` report whose signal came from its own pid
    is left out only beside the report that carries the finding: one
    from the same day that names that pid as its parent and is itself an
    app crash or codex sandbox note (GNU timeout raises its crashed
    child's signal on itself); beside no child report, or one this check
    leaves out, counts in the cargo note, or that is a timeout's own, the
    timeout report counts
  - a report that names another process, a `gtimeout` or `timeout`, as the
    sender of its signal (`byProc`) is left out: the timeout ended its
    command on purpose at the bound (sd:15205)
  - a Python abort that arrived from outside and that `faulthandler` raised
    again (`reraised.py`) is left out too: the report names Python as the
    sender and never the real one, so an abort from any other process is
    left out with a timeout's. An abort Python raised itself, or a stack
    that does not tell, counts (sd:15568)
- every `$SYSTEM_TOOLS_LABEL_PREFIX.*` (default `local.system-tools.*`)
  LaunchAgent: loaded, and last exit code clean. A cron job whose own
  `status` answers (0 or 1) is not judged here: the status sweep names a
  failed one, once. A failed one with no job file is named here, as the
  sweep lists job files only; when the lookup of its job file does not
  answer, the finding names the failed job and says so, with no advice to
  uninstall
- disk0 SMART status
- memory pressure level, 5-minute load vs core count
- swap over 8192 MB (`swap.py`), only while `memory_pressure` reports under
  50% free, `Swapins` grow over 30 seconds, or one of the two cannot be
  read; pages parked in swap that nothing reads back cost nothing (sd:15205)
- unified-log fault volume — a note, only when it more than doubles the
  median of the last 5 nights (absolute counts are six-figure noise on a
  healthy Mac), so one quiet night makes no jump of the next (sd:16041);
  only `run` counts, as the read of 24 h of log takes minutes (sd:15255).
  A read that fails or passes its 10-minute bound is a finding and leaves
  the stored counts as they were
- new entries in /Library/LaunchDaemons, /Library/LaunchAgents and
  ~/Library/LaunchAgents since the baseline: persistence added behind your
  back gets flagged by one `run`, then joins the baseline; a `check` flags it
  too and leaves the baseline alone (sd:16112)
- default gateway ping and DNS resolution
- the `status` verb of every sibling tool that declares convention 6 (see
  below): exit 0 and 3 are silent, but a 0 whose first line starts
  `<tool>: NOTE: ` goes to the notes; 1 is a finding carrying the tool's own
  first output line, any other code or no answer inside 30 seconds is a
  finding naming the code or the bound
- git-ignored files in the checkout's tool folders (`checkout_state.py`): run
  state and logs belong under HOME (convention 4), so each place a tool left
  some is named in one finding. `KEPT` in that file is the one list of
  exceptions; build caches, links and empty folders are left out too. A copy
  outside git is a note, and a git that fails is a finding (sd:16244)

State (fault counts, persistence baseline) lives in `~/.config/health-check`;
only `run` writes it, and the first one seeds it and says so instead of
alerting.

## The status sweep

No tool is named in `health-check.sh`. It asks every sibling folder's
convention-1 entrypoint (`<folder minus local->.sh`, else the folder
name after its first `-`, for a vendor folder) for `help`,
bounded at 5 seconds, and a tool is in the sweep when that output contains
the phrase `local-health-check` — the sentence its author writes anyway,
"local-health-check reads these codes", next to the `status` line. Those
tools are then asked `status`, bounded at 30 seconds. A tool that does not
say the sentence is never run and never raises a finding, which is what
keeps the 30-odd entrypoints without a `status` verb — and the ones whose
`status` is a report that exits 0 regardless — out of the nightly report.
When a folder has no `<stem>.sh` but exactly one `*.sh` at its root, that
one is taken as the entrypoint; any other shape is skipped.

To join: implement `status` as 0 healthy / 3 nothing to check / 1 broken,
and add the sentence to `help`. A healthy tool that has something to say
starts its first line with `<tool>: NOTE: `, `<tool>` being its entrypoint
without `.sh`: the line goes under `notes:` and raises no attention
(sd:15702). Nothing here changes. To see who is in, read
the notes line `./health-check.sh check` prints:
"status sweep: N tool(s) declared, M checked". The probe is the only count:
a grep of the sources for the phrase also finds this folder's own script,
which the sweep skips, and any script that merely mentions the sweep.

The remedy line of a finding is the tool's own first output line, so a tool
whose `status` knows what its failure means should say so there — for
example, naming a rotated API key on a 401. The health check carries no tool's remedy.

The bound is `st_bounded` from `lib/bounded.sh`, not `timeout`: that is
Homebrew coreutils here, and the nightly job runs under launchd's bare PATH.
Each probe runs in a process group of its own; on expiry the bound sends
TERM to the whole group, then KILL after its grace, so a `status` that
ignores TERM still ends. A hang is known by a missing exit mark, not by
exit code 124, so a `status` that exits 124 is reported as that code.
`HEALTH_CHECK_TOOLS_ROOT` points the sweep and the ignored-file check at a
different folder of tools; it exists for a fixture tree, not for machines.

## Tests

`./health-check.sh test` runs `tests/test_sweep.py` (`unittest`; `-v`
lists the cases). It builds a root of scratch
tools — one that declares the contract and exits 1, one that exits 3, one
that exits 124, three that hang (a plain `sleep`, a `sleep` in a grandchild,
and one that ignores TERM), one that says nothing and has no `status` —
points one `check` run at it with `HEALTH_CHECK_TOOLS_ROOT` and a temp
`HEALTH_CHECK_STATE`, and asserts on the lines that name a fixture: the
right findings and first lines, silence for the others, the
`declared`/`checked` count, the bound enforced, and nothing left running
afterwards. The other stages still
run against the real machine. `make check` runs it
as one `run_suite` line in `tests/ci-native.sh`; a skip fails there.

`tests/test_findings.py` covers which crash reports, swap and log faults are
findings, on a fixture HOME with stubbed `log`, `sysctl`, `memory_pressure`
and `vm_stat`. `tests/test_checkout_state.py` covers which ignored files are
run state, on a scratch checkout with this repository's `.gitignore`.

The suites start each run in its own session and end it with `kill_group`
from `tests/procgroup.py`. A group that is already gone is no error there:
on macOS `killpg` answers EPERM, not ESRCH, while the exited leader is an
unreaped zombie (sd:2261). `tests/test_procgroup.py` covers both sides.

The example cron job `local-cron-jobs/examples/health-check-nightly.job` runs
`run` at 04:15; copy it into `<config>/cron-jobs/jobs/` to schedule it.
