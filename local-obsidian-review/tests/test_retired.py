"""The Review Queue brief is retired (sd:13529); its entrypoint stays.

The hub's installed obsidian-review-daily job still runs
`obsidian-review.sh run` until its job file goes (sd:13834). A missing
script failed that run each morning (review of build 3623), so `run`
exits 0 and names the cleanup in one fixed attention line, which the
report folds into one open report.
"""

import pathlib
import subprocess
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "obsidian-review.sh"


def run(*args):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, timeout=30)


class Retired(unittest.TestCase):
    def test_run_exits_0_and_asks_for_the_job_file_to_go(self):
        done = run("run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout,
                         "SD_REPORT_ATTENTION: obsidian-review is retired (sd:13529); "
                         "delete the obsidian-review-daily job file\n")

    def test_two_runs_give_the_same_reason(self):
        self.assertEqual(run("run").stdout, run("run").stdout)

    def test_help_exits_0(self):
        for flag in ("help", "-h", "--help"):
            done = run(flag)
            self.assertEqual(done.returncode, 0, flag)
            self.assertIn("retired", done.stdout)

    def test_no_argument_prints_usage_and_exits_1(self):
        done = run()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Usage", done.stderr)

    def test_an_unknown_verb_exits_1(self):
        self.assertEqual(run("list").returncode, 1)


if __name__ == "__main__":
    unittest.main()
