"""The shape of the example jobs' commands, read as cron-jobs reads them.

Shell logic lives in tracked scripts under the tool that owns it, where
it can be tested and run by hand; a job names the call (sd:13528).
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
EXAMPLES = FOLDER / "examples"
REPO = FOLDER.parent


def job_command(job: Path) -> str:
    """JOB_COMMAND after sourcing the job with ROOT set, as cron-jobs does."""
    return job_value(job, "JOB_COMMAND")


def job_value(job: Path, name: str) -> str:
    """One variable after sourcing the job with ROOT set, as cron-jobs does."""
    run = subprocess.run(
        ["/bin/bash", "-c", '. "$1" >/dev/null; printf "%s" "${!2}"', "sh", str(job), name],
        capture_output=True, text=True, timeout=30,
        env={"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""),
             "ROOT": str(FOLDER)},
    )
    if run.returncode != 0:
        raise AssertionError(f"{job.name}: {run.stderr}")
    return run.stdout


BACKUP_JOBS = {
    "sd-db-backup": "local-mirror-sync/sd-backup-publish.sh",
    "sd-db-backup-hourly": "local-mirror-sync/sd-backup-publish.sh",
    "system-config-backup": "local-mirror-sync/system-config-backup.sh",
}


# Example jobs whose JOB_COMMAND still spans lines, each with its reason.
# Remove an entry once its command moves into a tracked script; the last
# two moved into sd_steps.py in sd:13704.
ALLOWED_MULTILINE: set[str] = set()


def spanning_values(job: Path) -> list[str]:
    """Names of the variables the job sets to a value of several lines.

    Every variable, not JOB_COMMAND alone: a command can splice in a
    helper variable on one path only (sd-db-backup's NAS step), and the
    job unsets its helpers, so `unset` is a no-op while it loads.
    """
    run = subprocess.run(
        ["/bin/bash", "-c",
         'unset() { :; }; before=$(compgen -v); . "$1" >/dev/null\n'
         'for v in $(compgen -v); do case "$v" in BASH_*|FUNCNAME|PIPESTATUS|_|before) continue ;; esac\n'
         '  printf "%s\\n" "$before" | grep -qxF "$v" && continue\n'
         '  case "${!v}" in *"\n"*) printf "%s\\n" "$v" ;; esac; done', "sh", str(job)],
        capture_output=True, text=True, timeout=30,
        env={"HOME": os.environ.get("HOME", "/tmp"), "PATH": os.environ.get("PATH", ""),
             "ROOT": str(FOLDER)},
    )
    if run.returncode != 0:
        raise AssertionError(f"{job.name}: {run.stderr}")
    return run.stdout.split()


class NoInlineMultiLineShell(unittest.TestCase):
    """.claude/rules/cron-examples.md: a job's shell is one line (sd:13527)."""

    def test_no_example_sets_a_value_of_several_lines(self) -> None:
        spanning = {job.stem: spanning_values(job) for job in sorted(EXAMPLES.glob("*.job"))}
        self.assertEqual({name: names for name, names in spanning.items()
                          if names and name not in ALLOWED_MULTILINE}, {})

    def test_every_allowed_entry_still_needs_its_exception(self) -> None:
        for name in sorted(ALLOWED_MULTILINE):
            with self.subTest(job=name):
                self.assertTrue(spanning_values(EXAMPLES / f"{name}.job"))


class BackupJobsCallTrackedScripts(unittest.TestCase):
    def test_each_backup_job_calls_its_script_and_holds_no_inline_shell(self) -> None:
        for name, script in BACKUP_JOBS.items():
            with self.subTest(job=name):
                command = job_command(EXAMPLES / f"{name}.job")
                self.assertIn(f"$ROOT/../{script}", (EXAMPLES / f"{name}.job").read_text())
                self.assertNotIn("\n", command)
                self.assertNotIn("sh -c", command)
                self.assertIsNone(re.search(r"\b\w+_PUBLISH\b", command), command)

    def test_each_backup_script_answers_help_and_refuses_no_args(self) -> None:
        for script in sorted(set(BACKUP_JOBS.values())):
            with self.subTest(script=script):
                path = REPO / script
                self.assertTrue(os.access(path, os.X_OK), path)
                ok = subprocess.run(["/bin/sh", str(path), "help"], capture_output=True, text=True, timeout=30)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertIn("usage:", ok.stdout)
                bare = subprocess.run(["/bin/sh", str(path)], capture_output=True, text=True, timeout=30)
                self.assertEqual(bare.returncode, 1)
                self.assertIn("usage:", bare.stderr)


RUNNERS = {
    "runner-maintenance-nightly": ["repo-sync-nightly", "machine-setup-update-nightly",
                                   "maintenance-nightly", "health-check-nightly"],
    "runner-backup-nightly": ["sd-db-backup", "sd-preview-copy", "mirror-sync-nas", "offsite-verify"],
}


class OrderedRunners(unittest.TestCase):
    """sd:13527: a runner runs its step jobs in order, each through `run`.

    sd:13704: a step is manual, so its runner alone starts it. The runner
    runs only the steps the cron stage wants here, by profile, role and
    `!` line, from the stage's record, and reports the others as skipped."""

    def run_runner(self, name: str, fail: str = "", wanted: str | None = None,
                   defined: list[str] | None = None, dirs_rc: int = 0,
                   profile: str | None = None, own: dict[str, str] | None = None,
                   host: dict[str, str] | None = None, agents: list[str] = (),
                   env: dict[str, str] | None = None,
                   args: list[str] | None = None,
                   loaded: list[str] | None = None,
                   launchctl: str | None = None,
                   profile_name: str = "laptop") -> tuple[int, list[str], str]:
        """Run the runner's command. `wanted` is the cron stage's record of
        this machine's jobs, as text; None leaves no record. `defined` names
        the steps with a job file here (default: every step); `dirs_rc` is
        what `cron-jobs.sh dirs` exits. No plist is installed in any case:
        a run needs none. `profile` is this machine's <profile>.cron
        text, its profile recorded as machine-setup records it; None
        records no profile. Each step's job file is manual, as its
        example is, unless `own` maps it to the lines of a config copy
        edited by hand; `host` writes a step's file to the host folder,
        which cron-jobs.sh reads first. `agents` names the steps whose
        own plist is installed, under the default label prefix unless
        `env` sets SYSTEM_TOOLS_LABEL_PREFIX; `env` adds to the run's
        environment. `args` runs `sd_steps.py ARGS...` in place of the
        runner's command. `loaded` names the steps whose label a stub
        `launchctl print` finds loaded (default: `agents`); `launchctl`
        replaces that stub's body."""
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "local-cron-jobs"
            folder.mkdir()
            shutil.copy(FOLDER / "sd_steps.py", folder / "sd_steps.py")
            (root / "lib").mkdir()
            shutil.copy(REPO / "lib/system_tools_config.py", root / "lib/system_tools_config.py")
            launch = root / "home/Library/LaunchAgents"
            launch.mkdir(parents=True)
            prefix = (env or {}).get("SYSTEM_TOOLS_LABEL_PREFIX") or "local.system-tools"
            for step in agents:
                (launch / f"{prefix}.cron.{step}.plist").write_text("<plist/>\n")
            stubs = root / "stubs"
            stubs.mkdir()
            names = " ".join(agents if loaded is None else loaded)
            (stubs / "launchctl").write_text(
                '#!/bin/sh\n[ "$1" = print ] || exit 1\n'
                f'for j in {names}; do [ "${{2##*.cron.}}" != "$j" ] || exit 0; done\n'
                'exit 113\n' if launchctl is None else f'#!/bin/sh\n{launchctl}\n')
            (stubs / "launchctl").chmod(0o755)
            log = root / "calls"
            (folder / "cron-jobs.sh").write_text(
                'if [ "$1" = dirs ]; then echo "$JOBS/host name"; echo "$JOBS"; exit "$DIRS_RC"; fi\n'
                'echo "$*" >> "$CALLS"\n'
                '[ "$2" != "${CHANGE_AFTER:-}" ] || printf \'%s\' "$CHANGE_TEXT" > "$CHANGE_FILE"\n'
                '[ -z "${SAYS:-}" ] || { echo "$SAYS"; echo "$SAYS" >&2; echo "a line of $2"; }\n'
                # The outcome line of a run that reached its trap, as the
                # real wrapper writes it: the runner reads it as "this
                # step filed its own report".
                '[ "$2" != "$FAIL" ] || { echo "[$2] 2026-01-01T00:00:00+0000 FAILED rc=7"; exit 7; }\n'
                'echo "[$2] 2026-01-01T00:00:00+0000 done"\n')
            jobs = root / "config jobs"
            (jobs / "host name").mkdir(parents=True)
            for step in RUNNERS[name] if defined is None else defined:
                (jobs / f"{step}.job").write_text(
                    (own or {}).get(step, 'JOB_SCHEDULE="manual"\nJOB_COMMAND="true"\n'))
            for step, text in (host or {}).items():
                (jobs / "host name" / f"{step}.job").write_text(text)
            state = root / "home/.local/state/cron-jobs"
            state.mkdir(parents=True)
            if wanted is not None:
                (state / "wanted").write_text(wanted)
            if profile is not None:
                (root / "home/.config/machine-setup").mkdir(parents=True)
                (root / "home/.config/machine-setup/profile").write_text(f"{profile_name}\n")
                profiles = root / "home/.config/system/machine-setup/profiles"
                profiles.mkdir(parents=True)
                (profiles / f"{profile_name}.cron").write_text(profile)
            command = job_command(EXAMPLES / f"{name}.job").replace(str(FOLDER), str(folder))
            if args is not None:
                command = " ".join(["python3", f"'{folder}/sd_steps.py'", *args])
            run = subprocess.run(["/bin/bash", "-c", command], capture_output=True, text=True,
                                 timeout=30, env={"PATH": f"{stubs}:{os.environ.get('PATH', '')}",
                                                  "HOME": str(root / "home"),
                                                  "CALLS": str(log), "FAIL": fail,
                                                  "JOBS": str(jobs), "DIRS_RC": str(dirs_rc),
                                                  **{k: v.replace("__JOBS__", str(jobs))
                                                     for k, v in (env or {}).items()}})
            calls = log.read_text().splitlines() if log.exists() else []
            return run.returncode, calls, run.stdout + run.stderr

    def test_each_runner_is_scheduled_and_its_steps_are_manual(self) -> None:
        """sd:13704: scheduled beside its runner, a step would run twice a
        night, and sd-db-backup would take two snapshots."""
        for name, steps in RUNNERS.items():
            with self.subTest(runner=name):
                schedule = job_value(EXAMPLES / f"{name}.job", "JOB_SCHEDULE")
                self.assertRegex(schedule, r"^\d+ \d+ \* \* \*$")
                for step in steps:
                    self.assertEqual(job_value(EXAMPLES / f"{step}.job", "JOB_SCHEDULE"), "manual", step)

    def test_each_runner_runs_its_steps_in_order(self) -> None:
        for name, steps in RUNNERS.items():
            with self.subTest(runner=name):
                for step in steps:
                    self.assertTrue((EXAMPLES / f"{step}.job").exists(), step)
                rc, calls, out = self.run_runner(name)
                self.assertEqual(rc, 0, out)
                self.assertEqual(calls, [f"run {step}" for step in steps])

    def test_a_failed_step_runs_the_rest_and_fails_the_runner(self) -> None:
        for name, steps in RUNNERS.items():
            with self.subTest(runner=name):
                rc, calls, out = self.run_runner(name, fail=steps[0])
                self.assertEqual(calls, [f"run {step}" for step in steps])
                self.assertEqual(rc, 1, out)

    def test_a_step_finding_is_filed_once_by_the_step(self) -> None:
        """A step files its own report from its own log. Its
        SD_REPORT_ATTENTION lines also reached the runner's log, so the
        runner filed each finding a second time: 16 of 16 runner alerts
        in a week. The runner keeps a step's other lines, and names a
        failed step in one line that grades the runner's own data safe:
        the step's report carries the step's grade."""
        name = "runner-maintenance-nightly"
        steps = RUNNERS[name]
        rc, calls, out = self.run_runner(
            name, fail=steps[1], env={"SAYS": "SD_REPORT_ATTENTION: a finding of the step"})
        self.assertEqual(calls, [f"run {step}" for step in steps])
        self.assertEqual(rc, 1, out)
        self.assertEqual([line for line in out.splitlines() if "SD_REPORT_" in line],
                         [f"SD_REPORT_ATTENTION: data safe, one step failed: {steps[1]}"])
        for step in steps:
            self.assertIn(f"a line of {step}", out)

    def test_a_step_this_machine_does_not_run_is_skipped(self) -> None:
        """Review of sd:13704: a promoted standby wants no mirror-sync-nas
        (SD_HUB_ROLE_EXCEPT), a hub may drop it with `!mirror-sync-nas`, and
        the laptop profile runs two of the four maintenance steps. The cron
        stage's record of this machine's jobs says so, not a plist."""
        for name, wanted in (("runner-backup-nightly", ["sd-db-backup", "offsite-verify"]),
                             ("runner-maintenance-nightly", ["repo-sync-nightly",
                                                             "health-check-nightly"])):
            with self.subTest(runner=name):
                rc, calls, out = self.run_runner(name, wanted="".join(f"{j}\n" for j in [name, *wanted]))
                self.assertEqual(rc, 0, out)
                self.assertEqual(calls, [f"run {step}" for step in wanted])
                for step in set(RUNNERS[name]) - set(wanted):
                    self.assertIn(f"skipped: {step} is not one of this machine's jobs", out)

    def test_a_step_the_profile_drops_is_skipped_on_every_run(self) -> None:
        """Review round 4 of sd:13704: the record changes only when the
        cron stage applies, so a `!` line added since, or one on a machine
        whose stage never applied, was ignored and the step ran. The
        runner reads the profile's `!` lines itself on each run."""
        steps = RUNNERS["runner-backup-nightly"]
        drops = "# hub\nrunner-backup-nightly\n ! mirror-sync-nas # not here\n"
        for wanted in (None, "".join(f"{j}\n" for j in steps)):
            with self.subTest(wanted=wanted):
                rc, calls, out = self.run_runner("runner-backup-nightly", wanted=wanted,
                                                 profile=drops)
                self.assertEqual(calls, ["run sd-db-backup", "run sd-preview-copy", "run offsite-verify"], out)
                self.assertEqual(rc, 0, out)
                self.assertIn("skipped: mirror-sync-nas is dropped by `!mirror-sync-nas`", out)

    def test_a_profile_name_with_capitals_or_underscores_still_drops(self) -> None:
        """sd:14017: profile_drops read only job-shaped profile names, so
        a `!` line in `Work_Mac.cron` was ignored and the step ran. A
        name with a slash or a leading dot still reads no file."""
        drops = "!mirror-sync-nas\n"
        for name, dropped in (("Work_Mac", True), ("work.mac", True),
                              (".hidden", False), ("../escape", False)):
            with self.subTest(name=name):
                rc, calls, out = self.run_runner("runner-backup-nightly", profile=drops,
                                                 profile_name=name)
                if dropped:
                    self.assertEqual(calls, ["run sd-db-backup", "run sd-preview-copy", "run offsite-verify"], out)
                else:
                    self.assertIn("run mirror-sync-nas", calls, out)

    def test_a_profile_with_no_drops_skips_nothing(self) -> None:
        """An unread or drop-free profile takes nothing from the record."""
        steps = RUNNERS["runner-backup-nightly"]
        for profile in ("", "runner-backup-nightly\n!mirror-sync-nas-old\n", "\xff\xfe!"):
            with self.subTest(profile=profile):
                rc, calls, out = self.run_runner("runner-backup-nightly", profile=profile,
                                                 wanted="".join(f"{j}\n" for j in steps))
                self.assertEqual(calls, [f"run {step}" for step in steps], out)

    def test_a_wanted_step_runs_with_no_plist_installed(self) -> None:
        """Review round 2 of sd:13704: a lost plist read as "this machine
        does not run the step", and the nightly backup was skipped with
        exit 0. A run needs no plist; the record alone decides."""
        for name, steps in RUNNERS.items():
            with self.subTest(runner=name):
                rc, calls, out = self.run_runner(name, wanted="".join(f"{j}\n" for j in steps))
                self.assertEqual(calls, [f"run {step}" for step in steps], out)
                self.assertNotIn("skipped", out)

    def test_a_step_that_keeps_its_own_calendar_holds_the_whole_chain(self) -> None:
        """Lane review of sd:13704: a config copy of sd-db-backup edited by
        hand keeps its own calendar (5 5 * * *), and the runner, also at
        05:05, ran mirror-sync-nas and offsite-verify beside the snapshot:
        offsite-verify passed on a 36 h old copy. A runner runs its chain
        only when no step it would run keeps an installed calendar of its
        own; else it runs nothing and names the file in one attention
        line, and the steps' own calendars run as before. The class holds
        for every step of every runner."""
        custom = 'JOB_SCHEDULE="5 5 * * *"\nJOB_COMMAND="true --keep 14"\n'
        for name, steps in RUNNERS.items():
            for step in steps:
                for wanted in (None, "".join(f"{j}\n" for j in [name, *steps])):
                    with self.subTest(runner=name, step=step, wanted=wanted):
                        rc, calls, out = self.run_runner(name, wanted=wanted, own={step: custom},
                                                         agents=[step])
                        self.assertEqual(calls, [], out)
                        self.assertEqual(rc, 0, out)
                        lines = [line for line in out.splitlines()
                                 if line.startswith("SD_REPORT_ATTENTION: ")]
                        self.assertEqual(len(lines), 1, out)
                        self.assertIn(f"{step} keeps its own calendar (5 5 * * *) in ", lines[0])
                        self.assertIn(f"/config jobs/{step}.job", lines[0])

    def test_every_step_with_its_own_calendar_is_named_in_the_one_line(self) -> None:
        custom = 'JOB_SCHEDULE="20 5 * * *"\nJOB_COMMAND="true"\n'
        steps = RUNNERS["runner-backup-nightly"]
        rc, calls, out = self.run_runner("runner-backup-nightly",
                                         own={s: custom for s in steps}, agents=steps)
        self.assertEqual(calls, [], out)
        lines = [line for line in out.splitlines() if line.startswith("SD_REPORT_ATTENTION: ")]
        self.assertEqual(len(lines), 1, out)
        for step in steps:
            self.assertIn(f"{step} keeps its own calendar", lines[0])

    def test_a_step_that_gains_a_calendar_mid_chain_is_not_run_twice(self) -> None:
        """machine-setup-update is a step and may change a later step's
        file; the runner reads each step again before it runs it."""
        steps = RUNNERS["runner-maintenance-nightly"]
        # The stub writes the file once machine-setup-update-nightly ran;
        # __JOBS__ reads as the fixture's shared job folder.
        rc, calls, out = self.run_runner(
            "runner-maintenance-nightly", agents=["health-check-nightly"],
            env={"CHANGE_AFTER": "machine-setup-update-nightly",
                 "CHANGE_TEXT": 'JOB_SCHEDULE="15 4 * * *"\nJOB_COMMAND="true"\n',
                 "CHANGE_FILE": "__JOBS__/health-check-nightly.job"})
        self.assertEqual(calls, [f"run {s}" for s in steps if s != "health-check-nightly"], out)
        self.assertIn("SD_REPORT_ATTENTION: skipped: health-check-nightly keeps its own "
                      "calendar (15 4 * * *)", out)

    def test_calendars_names_each_step_file_that_keeps_one(self) -> None:
        """machine-setup's cron stage asks this to report the mixed state
        (DIFFERS) by the runner's own reading, not a second parser."""
        custom = 'JOB_SCHEDULE="5 5 * * *"\nJOB_COMMAND="true"\n'
        rc, calls, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": custom},
                                         args=["calendars", "sd-db-backup", "mirror-sync-nas",
                                               "offsite-verify", "no-such-step"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, [])
        lines = out.splitlines()
        self.assertEqual(len(lines), 2, out)
        self.assertRegex(lines[0], r"^sd-db-backup keeps its own calendar \(5 5 \* \* \*\) "
                                   r"in .*/config jobs/sd-db-backup\.job$")
        self.assertEqual(lines[1], "no-such-step has no job file")

    def test_calendars_never_reads_an_unread_step_as_manual(self) -> None:
        """Lead review of sd:13704: a file that does not load, or job
        folders that cannot be listed, printed nothing and exited 0, the
        answer of a manual step; machine-setup then rewrote the step or
        missed its runner's UNKNOWN. Each prints `is unknown`, exit 3."""
        for text in ("exit 3\n", 'JOB_COMMAND="true"\n', 'JOB_SCHEDULE="manual"\n(\n'):
            with self.subTest(text=text):
                rc, _, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": text},
                                             args=["calendars", "sd-db-backup", "offsite-verify"])
                self.assertEqual(rc, 3, out)
                self.assertRegex(out, r"(?m)^sd-db-backup is unknown: .*sd-db-backup\.job")
        rc, _, out = self.run_runner("runner-backup-nightly", dirs_rc=1,
                                     args=["calendars", "offsite-verify"])
        self.assertEqual(rc, 3, out)
        self.assertIn("offsite-verify is unknown: cannot list the job folders", out)

    def test_a_calendar_step_this_machine_does_not_run_holds_nothing(self) -> None:
        """A step the record or a `!` line leaves out is not run here, so
        its calendar is no part of the chain."""
        custom = 'JOB_SCHEDULE="20 5 * * *"\nJOB_COMMAND="true"\n'
        for wanted, profile in (("runner-backup-nightly\nsd-db-backup\nsd-preview-copy\noffsite-verify\n", None),
                                (None, "!mirror-sync-nas\n")):
            with self.subTest(wanted=wanted, profile=profile):
                rc, calls, out = self.run_runner("runner-backup-nightly", wanted=wanted,
                                                 profile=profile,
                                                 own={"mirror-sync-nas": custom},
                                                 agents=["mirror-sync-nas"])
                self.assertEqual(calls, ["run sd-db-backup", "run sd-preview-copy", "run offsite-verify"], out)
                self.assertNotIn("SD_REPORT_ATTENTION", out)

    def test_a_calendar_step_with_no_installed_agent_runs_here(self) -> None:
        """Lead review round 2 of sd:13704: a calendar copy whose own plist
        was lost (machine-setup's cron stage documents that failed
        install) was skipped too, the runner exited 0 with no call, and
        the nightly backup never ran. Only an installed plist, at the
        path cron-jobs.sh install writes, runs the step on its own."""
        custom = 'JOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true --keep 14"\n'
        for name, steps in RUNNERS.items():
            for step in steps:
                for wanted in (None, "".join(f"{j}\n" for j in [name, *steps])):
                    with self.subTest(runner=name, step=step, wanted=wanted):
                        others = [s for s in steps if s != step]
                        rc, calls, out = self.run_runner(name, wanted=wanted, own={step: custom},
                                                         agents=others)
                        self.assertEqual(calls, [f"run {s}" for s in steps], out)
                        self.assertEqual(rc, 0, out)
                        self.assertIn(f"runs here: {step} has a calendar but no installed agent",
                                      out)

    def test_a_calendar_step_whose_agent_launchd_has_not_loaded_runs_here(self) -> None:
        """sd:13920: a plist on disk that launchd never loaded (a failed
        bootstrap, a bootout) runs no calendar; read as installed, the
        step ran nowhere that night. launchd decides, not the file."""
        custom = 'JOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n'
        steps = RUNNERS["runner-backup-nightly"]
        rc, calls, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": custom},
                                         agents=["sd-db-backup"], loaded=[])
        self.assertEqual(calls, [f"run {s}" for s in steps], out)
        self.assertIn("runs here: sd-db-backup has a calendar but launchd has not "
                      "loaded its agent", out)

    def test_a_launchctl_that_cannot_answer_keeps_the_calendar(self) -> None:
        """sd:14085 lead review: a probe failure is no answer. Read as
        "not loaded", it ran sd-db-backup beside its own 02:10 calendar,
        and `--keep 14` let the second snapshot push out an older backup.
        Only launchctl's not-found exit (113) is "not loaded"."""
        custom = 'JOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n'
        for why, body in (("another exit", "exit 1"), ("a signal", "kill -9 $$"),
                          ("an I/O error", "exit 5")):
            with self.subTest(why):
                rc, calls, out = self.run_runner(
                    "runner-backup-nightly", own={"sd-db-backup": custom},
                    agents=["sd-db-backup"], launchctl=body)
                self.assertEqual(calls, [], out)
                self.assertEqual(rc, 0, out)
                self.assertIn("SD_REPORT_ATTENTION: this runner ran none of its steps: "
                              "sd-db-backup may keep its own calendar (10 2 * * *)", out)
                self.assertIn("launchctl could not say whether "
                              "local.system-tools.cron.sd-db-backup is loaded", out)

    def test_only_launchctls_not_found_exit_reads_as_unloaded(self) -> None:
        """loaded_agent's three answers: 0 loaded, 113 not loaded, and
        anything else, a timeout or a launchctl that will not start
        included, unknown."""
        import sys
        sys.path.insert(0, str(FOLDER))
        try:
            import sd_steps
        finally:
            sys.path.remove(str(FOLDER))

        def answering(code):
            return lambda *a, **k: subprocess.CompletedProcess(a, code)

        def raising(exc):
            def run(*a, **k):
                raise exc
            return run
        for run, want in ((answering(0), True), (answering(113), False),
                          (answering(1), None), (answering(-9), None),
                          (raising(subprocess.TimeoutExpired("launchctl", 30)), None),
                          (raising(OSError(2, "No such file")), None)):
            with self.subTest(want=want, run=run):
                self.assertIs(sd_steps.loaded_agent("x", run), want)

    def test_the_agent_is_looked_up_under_the_label_prefix(self) -> None:
        """cron-jobs.sh names a plist <prefix>.cron.<job>: a plist under
        another prefix is not this step's agent."""
        steps = RUNNERS["runner-backup-nightly"]
        custom = 'JOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n'
        rc, calls, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": custom},
                                         agents=["sd-db-backup"],
                                         env={"SYSTEM_TOOLS_LABEL_PREFIX": "test.example"})
        self.assertEqual(calls, [], out)
        rc, calls, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": custom},
                                         agents=["other-job"],
                                         env={"SYSTEM_TOOLS_LABEL_PREFIX": "test.example"})
        self.assertEqual(calls, [f"run {s}" for s in steps], out)

    def test_the_file_cron_jobs_reads_first_decides_the_calendar(self) -> None:
        """A host folder copy overrides the shared one, as in job_file."""
        steps = RUNNERS["runner-backup-nightly"]
        custom = 'JOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n'
        manual = 'JOB_SCHEDULE="manual"\nJOB_COMMAND="true"\n'
        rc, calls, out = self.run_runner("runner-backup-nightly", own={"sd-db-backup": custom},
                                         host={"sd-db-backup": manual})
        self.assertEqual(calls, [f"run {s}" for s in steps], out)
        rc, calls, out = self.run_runner("runner-backup-nightly", host={"sd-db-backup": custom},
                                         agents=["sd-db-backup"])
        self.assertEqual(calls, [], out)
        self.assertIn("/config jobs/host name/sd-db-backup.job", out)

    def test_an_unreadable_calendar_runs_the_step(self) -> None:
        """A job file that fails to load says nothing of its calendar:
        the step runs, and cron-jobs.sh names the fault."""
        steps = RUNNERS["runner-backup-nightly"]
        for text in ("exit 3\n", "JOB_COMMAND=true\n", "\xff\xfe(\n"):
            with self.subTest(text=text):
                rc, calls, out = self.run_runner("runner-backup-nightly",
                                                 own={"sd-db-backup": text})
                self.assertEqual(calls, [f"run {s}" for s in steps], out)
                self.assertIn("cannot read the calendar of sd-db-backup", out)

    def test_no_usable_record_runs_every_step_with_a_job_file(self) -> None:
        """No record is no licence to skip a step this machine defines."""
        for wanted in (None, "", "\n\n", "# only a comment\n", "../x\nNOT A JOB\n", "\xff\xfe"):
            with self.subTest(wanted=wanted):
                rc, calls, out = self.run_runner("runner-backup-nightly", wanted=wanted)
                self.assertEqual(calls, [f"run {step}" for step in RUNNERS["runner-backup-nightly"]], out)
                self.assertIn("no record of this machine's jobs", out)
                self.assertNotIn("skipped", out)

    def test_no_record_skips_a_step_with_no_job_file(self) -> None:
        """Review round 3 of sd:13704: a laptop set up by hand, or one whose
        cron stage has not applied yet, has no record and two of the four
        step files. The runner called all four and exited 1 every night;
        the step that would write the record is one it lacks."""
        mine = ["repo-sync-nightly", "health-check-nightly"]
        rc, calls, out = self.run_runner("runner-maintenance-nightly", defined=mine)
        self.assertEqual(calls, [f"run {step}" for step in mine], out)
        self.assertEqual(rc, 0, out)
        for step in ("machine-setup-update-nightly", "maintenance-nightly"):
            self.assertIn(f"skipped: {step} has no job file here", out)

    def test_no_record_and_unreadable_folders_run_every_step(self) -> None:
        """Folders that cannot be listed say nothing: every step is tried."""
        rc, calls, out = self.run_runner("runner-backup-nightly", defined=[], dirs_rc=1)
        self.assertEqual(calls, [f"run {step}" for step in RUNNERS["runner-backup-nightly"]], out)

    def test_a_recorded_step_with_no_job_file_is_still_run(self) -> None:
        """The record says the machine wants it: the run fails by name in
        cron-jobs.sh, never a quiet skip."""
        steps = RUNNERS["runner-backup-nightly"]
        rc, calls, out = self.run_runner("runner-backup-nightly", defined=[], fail="sd-db-backup",
                                         wanted="".join(f"{j}\n" for j in steps))
        self.assertEqual(calls, [f"run {step}" for step in steps], out)
        self.assertEqual(rc, 1, out)


PROFILES = REPO / "local-machine-setup/examples/profiles"


def profile_jobs(name: str) -> set[str]:
    jobs = set()
    for line in (PROFILES / name).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("!"):
            jobs.add(line)
    return jobs


class ProfilesRunTheirSteps(unittest.TestCase):
    def test_a_profile_naming_a_step_names_its_runner(self) -> None:
        """Review of sd:13704: laptop.cron named repo-sync-nightly and
        health-check-nightly, manual now, and no runner: neither ran."""
        fleet = profile_jobs("common.cron")
        for profile in sorted(PROFILES.glob("*.cron")):
            jobs = profile_jobs(profile.name) | fleet
            for runner, steps in RUNNERS.items():
                for step in sorted(jobs & set(steps)):
                    with self.subTest(profile=profile.name, step=step):
                        self.assertIn(runner, jobs)


if __name__ == "__main__":
    unittest.main()
