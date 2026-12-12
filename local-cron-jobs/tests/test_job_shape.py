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
    "runner-backup-nightly": ["sd-db-backup", "mirror-sync-nas", "offsite-verify"],
}


class OrderedRunners(unittest.TestCase):
    """sd:13527: a runner runs its step jobs in order, each through `run`."""

    def run_runner(self, name: str, fail: str = "") -> tuple[int, list[str]]:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            stub = Path(tmp) / "cron-jobs.sh"
            stub.write_text('echo "$*" >> "$CALLS"\n[ "$2" != "$FAIL" ] || exit 7\n')
            command = job_command(EXAMPLES / f"{name}.job").replace(str(FOLDER), tmp)
            run = subprocess.run(["/bin/bash", "-c", command], capture_output=True, text=True,
                                 timeout=30, env={"PATH": os.environ.get("PATH", ""),
                                                  "CALLS": str(log), "FAIL": fail})
            return run.returncode, log.read_text().splitlines()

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
                rc, calls = self.run_runner(name)
                self.assertEqual(rc, 0)
                self.assertEqual(calls, [f"run {step}" for step in steps])

    def test_a_failed_step_runs_the_rest_and_fails_the_runner(self) -> None:
        for name, steps in RUNNERS.items():
            with self.subTest(runner=name):
                rc, calls = self.run_runner(name, fail=steps[0])
                self.assertEqual(calls, [f"run {step}" for step in steps])
                self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
