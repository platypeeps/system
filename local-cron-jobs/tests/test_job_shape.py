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
    run = subprocess.run(
        ["/bin/bash", "-c", '. "$1" >/dev/null; printf "%s" "$JOB_COMMAND"', "sh", str(job)],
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


if __name__ == "__main__":
    unittest.main()
