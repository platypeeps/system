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
