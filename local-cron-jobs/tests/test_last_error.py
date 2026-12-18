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
    def finding(self, text, job="demo", code=1):
        return last_error.last_error(job, text, code)

    def test_the_last_error_line_wins_over_later_output(self):
        text = ("[demo] 2026-12-17T05:15:00-0700 starting (cwd: /)\n"
                "fetching\nerror: feed returned 503\nwrote 0 items\n"
                "[demo] 2026-12-17T05:15:09-0700 FAILED rc=1\n")
        self.assertEqual(self.finding(text), MARK + "error: feed returned 503")

    def test_with_no_error_word_the_last_line_is_named(self):
        self.assertEqual(self.finding("one\ntwo\n"), MARK + "two")

    # sd:14730: a sync that held its cursor printed summary lines after
    # the cause, none with an error word, and the alert quoted the last.
    HELD = ("[demo] 2026-12-18T11:35:05-0700 starting (cwd: /)\n"
            "sync[a]: wrote 229 row(s)\n"
            "sync[a]: coverage is incomplete; retry a smaller window\n"
            "sync[a]: cursor held: author: search result timestamp is invalid\n"
            "sync[a]: observation incomplete: item:1: tag is required\n"
            "sync[a]: alerts: 1 filed, 1 cleared, 22 state(s) open\n"
            "sync[b]: alerts: 1 filed, 1 cleared, 22 state(s) open\n"
            "[demo] 2026-12-18T11:43:50-0700 FAILED rc=1\n")

    def test_an_invalid_line_wins_over_later_summary_lines(self):
        self.assertEqual(self.finding(self.HELD), MARK + "sync[a]: cursor held: author:"
                         " search result timestamp is invalid")

    def test_a_held_or_incomplete_line_wins_the_first_over_the_last(self):
        text = "wrote 3\ncoverage is incomplete\ncursor held\nalerts: 1 filed\n"
        self.assertEqual(self.finding(text), MARK + "coverage is incomplete")
        self.assertEqual(self.finding("cursor held: x\nalerts: 0 filed\n"),
                         MARK + "cursor held: x")

    def test_an_error_word_wins_over_a_held_or_incomplete_line(self):
        text = "coverage is incomplete\nerror: feed returned 503\ndone\n"
        self.assertEqual(self.finding(text), MARK + "error: feed returned 503")

    def test_soft_words_match_whole_words_only(self):
        for text in ("withheld 2\nupheld\nlast\n", "invalidated\nincompleteness\nlast\n"):
            with self.subTest(text=text):
                self.assertEqual(self.finding(text), MARK + "last")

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
        self.assertEqual(self.finding(self.TIMEOUT.format(pid=4242), code=124),
                         MARK + "timed out after 7200s (JOB_TIMEOUT)")

    def test_two_timeouts_with_other_processes_give_one_finding(self):
        self.assertEqual(self.finding(self.TIMEOUT.format(pid=4242), code=124),
                         self.finding(self.TIMEOUT.format(pid=5151), code=124))

    def test_runner_lines_without_a_time_are_not_the_jobs_output(self):
        for line in ("[demo] dropped a malformed retry record: 5 20261217T051500Z-77 x y 1",
                     "[.demo.unreported] dropped a torn retry record: 7 20261217T0515",
                     "[.demo.reporting.20261217T051500Z-77] dropped a torn retry record: 7",
                     "[demo] JOB_DIR is not a usable directory: /nowhere"):
            with self.subTest(line=line):
                self.assertEqual(self.finding(line + "\n"), "")

    # Review round 3, class: runner text was known by a match anchored at
    # the start of the raw line, and the process tree only by its place
    # after a matched timeout line. A byte before the prefix, or a missed
    # timeout line, let it through.
    LIMIT = ("[demo] 2026-12-17T07:15:00-0700 timed out after 7200s (JOB_TIMEOUT);"
             " sending TERM to process group 4242\n")
    TREE = ("  PID PPID PGID ELAPSED COMMAND\n"
            "  4242 1 4242 02:00:00 sh -c fetch --token=error-s3cr3t\n"
            "  4243 4242 4242 1-02:00:00 fetch --token=failed-s3cr3t\n")

    def test_a_timeout_line_after_any_bytes_still_names_its_limit(self):
        for before in ("error: no newline", "\x1b[31m", "\x1b[0m\r", "\x00", "\u200b",
                       "\ufeff", "progress 9%\r", "\x1b]0;title\x07"):
            with self.subTest(before=before):
                line = self.finding(before + self.LIMIT + self.TREE, code=124)
                self.assertEqual(line, MARK + "timed out after 7200s (JOB_TIMEOUT)")

    def test_a_process_tree_is_never_quoted_without_its_timeout_line(self):
        # A window cut, or a run a signal ended (another exit code).
        for code in (1, 124, 143):
            with self.subTest(code=code):
                self.assertEqual(self.finding(self.TREE, code=code), "")
                self.assertEqual(self.finding("fetching\n" + self.TREE, code=code),
                                 MARK + "fetching")

    def test_a_row_after_any_bytes_is_not_the_jobs_output(self):
        # A process outside the group can write between the runner's rows.
        row = "  4243 4242 4242 1-02:00:00 fetch --token=failed-s3cr3t\n"
        self.assertEqual(self.finding("partial" + row), MARK + "partial")
        self.assertEqual(self.finding("partial  PID PPID PGID ELAPSED COMMAND\n"), MARK + "partial")
        for before in ("\x1b[31m", "\x00", "\u200b"):
            with self.subTest(before=before):
                self.assertEqual(self.finding(before + row), "")

    def test_no_runner_text_is_quoted_whatever_stands_around_it(self):
        """Property: runner lines, in any order, after any prefix and with
        any separator but a newline inside them, give a finding that
        holds none of their pids, run ids or arguments."""
        import random
        rng = random.Random(14613)
        runner = (self.LIMIT, self.TREE,
                  "[demo] 2026-12-17T07:15:02-0700 process group 4242 still running 30s after TERM;"
                  " sending KILL\n",
                  "[demo] dropped a malformed retry record: 4242 20261217T051500Z-4242 x y 1\n",
                  "[.demo.reporting.20261217T051500Z-4242] dropped a torn retry record: 4242\n",
                  "[demo] report was not recorded; source remains (offset 4242, run s3cr3t)\n",
                  "SD_REPORT_ATTENTION: interrupted by a signal to the runner s3cr3t\n",
                  "[demo] 2026-12-17T07:15:03-0700 FAILED rc=124\n")
        noise = ["", "x", "job says", "\x1b[31m", "\x1b[0m", "\r", "\x00", "\x0b", "\x0c", "\x1c",
                 "\x85", "\u2028", "\u2029", "\u200b", "\ufeff", "\u202e", "\t", " ", "  ", "é",
                 "y" * 300, "\ud7ff", "\x7f", "[", "]", "[demo]", "[.demo.", "SD_REPORT_"]
        for _ in range(3000):
            text = ""
            for line in rng.sample(runner, rng.randint(1, len(runner))):
                rows = line.splitlines(keepends=True)
                text += "".join(rng.choice(noise) + rng.choice(noise) + row for row in rows)
            for code in (1, 124):
                finding = self.finding(text, code=code)
                self.assertNotRegex(finding, "s3cr3t|4242|4243", repr(text))
                self.assertNotIn("\n", finding)
                self.assertLessEqual(len(finding), len(MARK) + last_error.MAX_LINE)

    def test_a_row_is_one_line_whatever_its_command_holds(self):
        # str.splitlines cut a row at each of these, and the tail read
        # as a line of the job's own.
        for cut in ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\r"):
            with self.subTest(cut=cut):
                row = f"  4242 1 4242 00:01 fetch{cut}--password=failed-s3cr3t\n"
                self.assertEqual(self.finding(row), "")

    def test_runner_lines_after_any_bytes_are_not_the_jobs_output(self):
        for line in ("[demo] dropped a malformed retry record: 5 20261217T051500Z-77 x y 1",
                     "[demo] report was not recorded in the workflow database; (offset 7, run 9)",
                     "[.demo.unreported] dropped a torn retry record: 7 20261217T0515",
                     "[demo] 2026-12-17T07:15:01-0700 agent: /opt/failed/claude",
                     "SD_REPORT_ATTENTION: data safe, one step failed: x"):
            for before in ("\x1b[31m", "\r", "\x00", "\u200b"):
                with self.subTest(line=line, before=before):
                    self.assertEqual(self.finding(before + line + "\n"), "")
            with self.subTest(line=line, before="glued"):
                self.assertEqual(self.finding("partial" + line + "\n"), MARK + "partial")

    def test_a_timeout_line_counts_only_for_the_runners_timeout_code(self):
        text = "error: the real cause\n[demo] quoted timed out after 5s (JOB_TIMEOUT)\n"
        self.assertEqual(self.finding(text, code=1), MARK + "error: the real cause")
        self.assertEqual(self.finding("error: own exit\n", code=124), MARK + "error: own exit")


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
        self.assertEqual(self.run_main("demo", self.log, str(len(old)), "1"),
                         (0, MARK + "this run's line\n"))

    def test_a_window_that_starts_inside_a_line_drops_that_line(self):
        # Cut inside a runner line's prefix, its rest read as job output.
        self.addCleanup(setattr, last_error, "TAIL_BYTES", last_error.TAIL_BYTES)
        text = ("[demo] 2026-12-17T07:15:00-0700 agent: /opt/failed/claude\n"
                "  4242 1 4242 02:00:00 fetch --token=error-s3cr3t\nlast line\n")
        pathlib.Path(self.log).write_text(text)
        for window in range(len("last line\n"), len(text)):
            with self.subTest(window=window):
                last_error.TAIL_BYTES = window
                self.assertEqual(self.run_main("demo", self.log, "0", "1"),
                                 (0, MARK + "last line\n"))
        last_error.TAIL_BYTES = len(text)
        self.assertEqual(self.run_main("demo", self.log, "0", "1"), (0, MARK + "last line\n"))

    def test_a_window_inside_the_run_keeps_a_whole_first_line(self):
        self.addCleanup(setattr, last_error, "TAIL_BYTES", last_error.TAIL_BYTES)
        pathlib.Path(self.log).write_text("old\nerror: whole\n")
        last_error.TAIL_BYTES = len("error: whole\n")
        self.assertEqual(self.run_main("demo", self.log, "0", "1"), (0, MARK + "error: whole\n"))

    def test_bad_arguments_and_a_missing_log_exit_zero_silently(self):
        for args in ((), ("demo", self.log, "0"), ("demo", self.log, "0", "1"),
                     ("demo", self.log, "x", "1"), ("demo", self.log, "0", "x"),
                     ("demo", self.log, "999", "1")):
            with self.subTest(args=args):
                if args and args[2] == "999":
                    pathlib.Path(self.log).write_text("short\n")
                self.assertEqual(self.run_main(*args), (0, ""))


if __name__ == "__main__":
    unittest.main()
