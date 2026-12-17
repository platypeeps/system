"""last_error names a failed run's last error line as a finding (sd:14613)."""
import importlib.util
import os
import pathlib
import tempfile
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("last_error", FOLDER / "last_error.py")
last_error = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(last_error)

MARK = "SD_REPORT_ATTENTION: last error line: "


class LastErrorLine(unittest.TestCase):
    def finding(self, text, job="demo"):
        return last_error.last_error(job, text)

    def test_the_last_error_line_wins_over_later_output(self):
        text = ("[demo] 2026-12-17T05:15:00-0700 starting (cwd: /)\n"
                "fetching\nerror: feed returned 503\nwrote 0 items\n"
                "[demo] 2026-12-17T05:15:09-0700 FAILED rc=1\n")
        self.assertEqual(self.finding(text), MARK + "error: feed returned 503")

    def test_with_no_error_word_the_last_line_is_named(self):
        self.assertEqual(self.finding("one\ntwo\n"), MARK + "two")

    def test_runner_and_mark_lines_are_not_the_jobs_output(self):
        text = ("[demo] 2026-12-17T05:15:00-0700 starting (cwd: /)\n"
                "SD_REPORT_ATTENTION: interrupted by a signal\n"
                "[demo] 2026-12-17T05:15:09-0700 FAILED rc=1\n")
        self.assertEqual(self.finding(text), "")

    def test_output_with_no_newline_drops_the_glued_runner_line(self):
        text = "error[demo] 2026-12-17T05:15:09-0700 FAILED rc=7\n"
        self.assertEqual(self.finding(text), MARK + "error")

    def test_empty_output_names_nothing(self):
        for text in ("", "\n\n", "   \n"):
            with self.subTest(text=text):
                self.assertEqual(self.finding(text), "")

    def test_a_safe_grade_in_the_output_cannot_become_a_mark(self):
        line = self.finding("data safe, one step failed: x\n")
        self.assertTrue(line.startswith(MARK), line)

    def test_a_long_line_is_cut(self):
        line = self.finding("error " + "x" * 5000 + "\n")
        self.assertEqual(len(line), len(MARK) + last_error.MAX_LINE)
        self.assertTrue(line.endswith("..."))

    def test_control_characters_and_escapes_are_removed(self):
        line = self.finding("\x1b[31merror:\x1b[0m bad\x00 été\r\n")
        self.assertEqual(line, MARK + "error:  bad  été")
        self.assertNotIn("\n", line)

    def test_a_job_name_with_regex_characters_is_matched_literally(self):
        text = "boom\n[a.b] 2026-12-17T05:15:09-0700 FAILED rc=1\n"
        self.assertEqual(self.finding(text, job="a.b"), MARK + "boom")
        self.assertEqual(self.finding("[axb] 2026-12-17T05:15:09-0700 x\n", job="a.b"),
                         MARK + "[axb] 2026-12-17T05:15:09-0700 x")

    # Review of sd:14613, class: runner text, not the job's output,
    # reached the finding. Volatile text kept a repeat failure from
    # folding, and a process tree quoted full command lines.
    TIMEOUT = ("[demo] 2026-12-17T05:15:00-0700 starting (cwd: /)\n"
               "error: still fetching\n"
               "[demo] 2026-12-17T07:15:00-0700 timed out after 7200s (JOB_TIMEOUT);"
               " sending TERM to process group {pid}\n"
               "  PID PPID PGID ELAPSED COMMAND\n"
               "  {pid} 1 {pid} 02:00:00 fetch --token=s3cr3t-{pid}\n"
               "[demo] 2026-12-17T07:15:01-0700 FAILED rc=124\n")

    def test_a_timeout_names_its_limit_not_the_process_tree(self):
        self.assertEqual(self.finding(self.TIMEOUT.format(pid=4242)),
                         MARK + "timed out after 7200s (JOB_TIMEOUT)")

    def test_two_timeouts_with_other_processes_give_one_finding(self):
        self.assertEqual(self.finding(self.TIMEOUT.format(pid=4242)),
                         self.finding(self.TIMEOUT.format(pid=5151)))

    def test_runner_lines_without_a_time_are_not_the_jobs_output(self):
        for line in ("[demo] dropped a malformed retry record: 5 20261217T051500Z-77 x y 1",
                     "[.demo.unreported] dropped a torn retry record: 7 20261217T0515",
                     "[.demo.reporting.20261217T051500Z-77] dropped a torn retry record: 7",
                     "[demo] JOB_DIR is not a usable directory: /nowhere"):
            with self.subTest(line=line):
                self.assertEqual(self.finding(line + "\n"), "")


class Main(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = os.path.join(self.dir.name, "demo.log")

    def run_main(self, *args):
        from contextlib import redirect_stdout
        from io import StringIO
        out = StringIO()
        with redirect_stdout(out):
            code = last_error.main(["last_error.py", *args])
        return code, out.getvalue()

    def test_only_the_runs_own_output_is_read(self):
        old = "error: an earlier run\n"
        with open(self.log, "w") as f:
            f.write(old + "this run's line\n")
        self.assertEqual(self.run_main("demo", self.log, str(len(old))),
                         (0, MARK + "this run's line\n"))

    def test_bad_arguments_and_a_missing_log_exit_zero_silently(self):
        for args in ((), ("demo", self.log, "0"), ("demo", self.log, "x"),
                     ("demo", self.log, "999")):
            with self.subTest(args=args):
                if args and args[2] == "999":
                    pathlib.Path(self.log).write_text("short\n")
                self.assertEqual(self.run_main(*args), (0, ""))


if __name__ == "__main__":
    unittest.main()
