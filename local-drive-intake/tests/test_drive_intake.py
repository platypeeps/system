"""Tests for local-drive-intake.

The one that matters is `test_fetch_never_modifies_the_source`. Everything
else here checks behaviour; that one checks the promise the module makes to
the hard rule it was built under, which is that reading a Drive is allowed and
writing one is not. It is empirical on purpose: asserting "the code contains no open()
for write" would pass forever while someone added os.utime.
"""

import fcntl
import hashlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import drive_intake as di  # noqa: E402

def snapshot(root: Path) -> dict:
    """Every file under root as path -> (size, mtime_ns, sha256).

    mtime in nanoseconds and a real content hash, so a walk that merely
    touched a file would fail this even though its size never changed.
    """
    out = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        info = path.stat()
        out[str(path.relative_to(root))] = (
            info.st_size,
            info.st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
    return out


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "drive"
        self.state = self.base / "state"
        self.source.mkdir()
        self.state.mkdir()
        self.config = self.base / "drive-intake.conf"
        self.config.write_text(
            f"root|test|{self.source}\n"
            "route|noise|*.jpg\n"
            "route|data-export|*.csv\n"
            "route|correspondence|*minutes*\n"
            "route|document|*.pdf\n",
            encoding="utf-8",
        )
        self.addCleanup(self.tmp.cleanup)

    def make(self, rel: str, text: str = "x") -> Path:
        path = self.source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_verb(self, verb: str, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        code = di.main(
            [verb, *args],
            environ={
                "DRIVE_INTAKE_CONFIG": str(self.config),
                "DRIVE_INTAKE_STATE": str(self.state),
            },
            out=out,
        )
        return code, out.getvalue()


class TestReadOnly(Harness):
    def test_fetch_never_modifies_the_source(self):
        """A fetch leaves every byte, size and mtime of the tree as it found it."""
        self.make("Operations/report.pdf", "a document")
        self.make("Operations/Telemetry Data/2026-04.csv", "ts,value\n1,2\n")
        self.make("Photos/well.jpg", "not really a jpeg")
        self.make("Meetings/2026-09 minutes.pdf", "minutes")

        before = snapshot(self.source)
        self.assertEqual(len(before), 4)

        self.run_verb("fetch")   # baseline
        self.make("Operations/new.pdf", "arrived later")
        self.run_verb("fetch")   # reporting run
        self.run_verb("report")
        self.run_verb("status")

        after = snapshot(self.source)
        for name, value in before.items():
            self.assertIn(name, after, f"{name} disappeared during a fetch")
            self.assertEqual(value, after[name], f"{name} was modified during a fetch")

    def test_nothing_is_written_inside_the_root(self):
        """The state and report land outside the walked tree, never in it."""
        self.make("a.pdf")
        self.run_verb("fetch")
        self.make("b.pdf")
        self.run_verb("fetch")
        names = {p.name for p in self.source.rglob("*")}
        self.assertNotIn("intake-state.csv", names)
        self.assertNotIn("arrivals.csv", names)
        self.assertTrue((self.state / "intake-state.csv").exists())


class TestBaseline(Harness):
    def test_first_run_is_a_baseline_and_reports_nothing(self):
        for n in range(5):
            self.make(f"doc{n}.pdf")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("baseline established: 5 files", text)
        self.assertFalse((self.state / "arrivals.csv").exists(),
                         "baseline wrote arrival rows, expected none")

    def test_second_run_with_no_change_exits_3(self):
        self.make("a.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("no change", text)

    def test_new_file_is_found_and_routed(self):
        self.make("a.pdf")
        self.run_verb("fetch")
        self.make("Operations/2026-09.csv", "a,b\n")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("1 data-export", text)

    def test_modified_file_is_found(self):
        path = self.make("a.pdf", "one")
        self.run_verb("fetch")
        os.utime(path, (0, 0))
        path.write_text("one but longer", encoding="utf-8")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_FOUND)
        body = (self.state / "arrivals.csv").read_text(encoding="utf-8")
        self.assertIn("modified", body)

    def test_deletion_is_not_reported(self):
        self.make("a.pdf")
        self.make("b.pdf")
        self.run_verb("fetch")
        (self.source / "b.pdf").unlink()
        code, _ = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_NONE)


class TestRouting(unittest.TestCase):
    def setUp(self):
        _, self.rules, _ = di.parse_config(
            "root|r|/tmp\n"
            "route|noise|*/reference (generated)/*\n"
            "route|noise|*.jpg\n"
            "route|data-export|*/operations/telemetry data/*\n"
            "route|data-export|*.csv\n"
            "route|correspondence|*/meetings/*\n"
            "route|correspondence|*minutes*\n"
            "route|document|*.pdf\n"
        )

    def test_first_match_wins(self):
        # Lives under Meetings and ends in .pdf. The narrow folder rule comes
        # first in the file, so correspondence wins over document.
        self.assertEqual(di.classify("Example Board/Meetings/2026-09.pdf", self.rules), "correspondence")

    def test_publish_surface_is_noise(self):
        self.assertEqual(
            di.classify("Example Board/Reference (generated)/contacts.gsheet", self.rules),
            "noise",
        )

    def test_case_is_ignored(self):
        self.assertEqual(di.classify("OPERATIONS/TELEMETRY DATA/x.txt", self.rules), "data-export")

    def test_unmatched_is_noise(self):
        self.assertEqual(di.classify("weird/thing.xyz", self.rules), "noise")


class TestConfig(unittest.TestCase):
    def test_tilde_expands(self):
        roots, _, problems = di.parse_config("root|home|~/somewhere\n")
        self.assertEqual(problems, [])
        self.assertTrue(str(roots[0].path).startswith(str(Path.home())))

    def test_path_with_spaces_and_at_sign_survives(self):
        roots, _, _ = di.parse_config("root|board|~/My Drive (board@example.org)\n")
        self.assertTrue(str(roots[0].path).endswith("My Drive (board@example.org)"))

    def test_unknown_route_is_a_problem_not_a_crash(self):
        _, rules, problems = di.parse_config("root|r|/tmp\nroute|invoices|*.pdf\nroute|document|*.doc\n")
        self.assertEqual(len(rules), 1)
        self.assertTrue(any("unknown route" in p for p in problems))

    def test_no_roots_is_a_problem(self):
        _, _, problems = di.parse_config("route|document|*.pdf\n")
        self.assertTrue(any("no root rows" in p for p in problems))


class TestConfigLocation(unittest.TestCase):
    """The conf names the mounts, and a mount name carries an address."""

    def status(self, environ):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as state:
            code = di.main(["status"], environ=dict(environ, DRIVE_INTAKE_STATE=state), out=out)
        return code, out.getvalue()

    def test_default_is_the_config_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, output = self.status({"SYSTEM_TOOLS_CONFIG": tmp})
        # sd:3552. A conf never copied in is nothing to check, not broken.
        self.assertEqual(code, di.EXIT_NONE)
        expected = Path(tmp) / "drive-intake" / "drive-intake.conf"
        self.assertIn(f"config : {expected}", output)
        self.assertIn("drive-intake.conf.example", output)

    def test_the_variable_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "elsewhere.conf"
            conf.write_text(f"root|x|{tmp}\n", encoding="utf-8")
            code, output = self.status({"SYSTEM_TOOLS_CONFIG": tmp,
                                        "DRIVE_INTAKE_CONFIG": str(conf)})
        self.assertIn(f"config : {conf}", output)
        self.assertNotIn("does not exist", output)

    def test_the_example_parses(self):
        example = Path(di.__file__).resolve().parent / "drive-intake.conf.example"
        roots, rules, problems = di.parse_config(example.read_text(encoding="utf-8"))
        self.assertEqual(problems, [])
        self.assertEqual([r.label for r in roots], ["board", "committee"])
        self.assertEqual(di.classify("board/minutes/2026-09.pdf", rules), "correspondence")


class TestErrors(Harness):
    def test_missing_mount_is_an_error_not_an_empty_walk(self):
        """A signed-out Drive must not look like a quiet day."""
        self.config.write_text(f"root|gone|{self.base / 'not-there'}\n", encoding="utf-8")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_ERROR)
        self.assertIn("is not a directory", text)

    def test_status_reports_a_missing_mount(self):
        self.config.write_text(f"root|gone|{self.base / 'not-there'}\n", encoding="utf-8")
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_ERROR)
        self.assertIn("MISSING", text)

    # A value pasted into the conf by mistake: it must not reach the
    # first line, which local-health-check copies into its report.
    PASTED = "PASTED-SECRET-x7Qm2"

    def first_line(self, conf_text=None):
        if conf_text is not None:
            self.config.write_text(conf_text, encoding="utf-8")
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_ERROR, text)
        return text.splitlines()[0], text

    def test_a_failed_status_leads_with_the_failed_check(self):
        """sd:13819. local-health-check alerts with status's first line;
        it named the config path, not the missing mount."""
        first, text = self.first_line(f"root|gone|{self.base / 'not-there'}\n")
        self.assertEqual("failed : root", first)
        self.assertIn("root   : MISSING gone", text)

    def test_the_first_line_quotes_nothing_from_the_conf(self):
        """Review of sd:13819: every line that can lead a failed status,
        each with a pasted value, leads with the check's name alone."""
        cases = {
            "root label": (f"root|{self.PASTED}|{self.base / 'not-there'}\n", "failed : root"),
            "route": (f"root|board|{self.base}\nroute|{self.PASTED}|*\n", "failed : config"),
            "row type": (f"root|board|{self.base}\n{self.PASTED}|*|x\n", "failed : config"),
        }
        for case, (conf, want) in cases.items():
            with self.subTest(case=case):
                first, text = self.first_line(conf)
                self.assertIn(self.PASTED, text)
                self.assertEqual(want, first)

    def test_an_unreadable_conf_leads_with_the_check_alone(self):
        self.config.unlink(missing_ok=True)
        self.config.mkdir()
        first, _ = self.first_line()
        self.assertEqual("failed : config", first)

    def test_status_before_any_finished_fetch_is_broken(self):
        # Review of sd:13940: a state folder means a fetch started here; with
        # no state file none finished, which the sweep must see.
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_ERROR, text)
        self.assertIn("none finished", text)

    def test_a_fetch_that_found_no_mount_still_fails_status(self):
        # Review of sd:13940: fetch refused a missing mount before it made
        # the state folder, so status read the machine as one that never
        # ran drive-intake and exited 3; the sweep never saw the outage.
        self.config.write_text(f"root|gone|{self.base / 'not-there'}\n", encoding="utf-8")
        self.state.rmdir()
        self.assertEqual(self.run_verb("fetch")[0], di.EXIT_ERROR)
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_ERROR, text)
        self.assertIn("MISSING", text)

    def test_status_fresh_after_fetch(self):
        self.make("a.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("1 files", text)

    def test_status_on_a_machine_that_never_ran_it_is_nothing_to_check(self):
        # sd:13940: the tracked config folder ships the conf to every machine; one with no
        # state folder never ran drive-intake, so a missing root there is not broken.
        self.config.write_text(f"root|gone|{self.base / 'not-there'}\n", encoding="utf-8")
        self.state.rmdir()
        code, text = self.run_verb("status")
        self.assertEqual(code, di.EXIT_NONE, text)
        self.assertIn("never ran drive-intake", text)

    def test_report_without_a_fetch_is_an_error(self):
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_ERROR)
        self.assertIn("run fetch first", text)

    def test_truncated_state_does_not_crash(self):
        self.make("a.pdf")
        self.run_verb("fetch")
        (self.state / "intake-state.csv").write_text("root,rel_path,size\nbad,row\n", encoding="utf-8")
        code, _ = self.run_verb("fetch")
        self.assertIn(code, (di.EXIT_FOUND, di.EXIT_NONE))


class TestSkips(Harness):
    def test_finder_and_drive_artefacts_are_not_walked(self):
        self.make("real.pdf")
        self.make(".DS_Store")
        self.make("._real.pdf")
        (self.source / ".tmp.drivedownload").mkdir()
        self.make(".tmp.drivedownload/staging.bin")
        self.run_verb("fetch")
        body = (self.state / "intake-state.csv").read_text(encoding="utf-8")
        self.assertIn("real.pdf", body)
        self.assertNotIn("DS_Store", body)
        self.assertNotIn("staging.bin", body)
        self.assertNotIn("._real.pdf", body)


class TestReport(Harness):
    def test_noise_is_counted_not_listed(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("a.jpg")
        self.make("b.jpg")
        self.make("real.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("noise: 2 files, not listed", text)
        self.assertNotIn("a.jpg", text)
        self.assertIn("real.pdf", text)


if __name__ == "__main__":
    unittest.main()


class TestArrivalsLog(Harness):
    """Recommendation 2: a hand-run fetch must not eat the digest's queue."""

    def test_arrivals_accumulate_across_runs(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("one.pdf")
        self.run_verb("fetch")
        self.make("two.pdf")
        self.run_verb("fetch")
        rows = di.read_arrivals(self.state / "arrivals.csv")
        names = {r["rel_path"] for r in rows}
        self.assertEqual(names, {"one.pdf", "two.pdf"},
                         "a later fetch replaced an earlier run's arrivals")

    def test_reading_the_report_does_not_consume_it(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("real.pdf")
        self.run_verb("fetch")
        first = self.run_verb("report")[1]
        second = self.run_verb("report")[1]
        self.assertIn("real.pdf", first)
        self.assertIn("real.pdf", second)

    def test_stamp_marks_delivered_and_report_then_empties(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("real.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("stamp")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("stamped 1", text)
        code, _ = self.run_verb("report")
        self.assertEqual(code, di.EXIT_NONE)
        # The row is still in the log, just delivered.
        self.assertEqual(len(di.read_arrivals(self.state / "arrivals.csv", unreported_only=False)), 1)

    def test_stamp_through_a_cutoff_leaves_later_rows_pending(self):
        """A fetch racing the digest must not have its rows marked delivered."""
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("early.pdf")
        self.run_verb("fetch")
        log = self.state / "arrivals.csv"
        cutoff = di.read_arrivals(log)[0]["detected_at"]
        # A row that arrives after the consumer read the log.
        di.append_arrivals(log, [{
            "detected_at": "2099-01-01T00:00:00+00:00", "root": "test",
            "rel_path": "late.pdf", "route": "document", "change": "new",
            "size": 1, "mtime": "2099-01-01T00:00:00+00:00",
            "from_path": "", "reported_at": "",
        }])
        di.stamp_arrivals(log, cutoff, di.now_iso())
        pending = [r["rel_path"] for r in di.read_arrivals(log)]
        self.assertEqual(pending, ["late.pdf"])

    def log_at(self, *stamps):
        di.append_arrivals(self.state / "arrivals.csv", [{
            "detected_at": at, "root": "test", "rel_path": f"{number}.pdf", "route": "document",
            "change": "new", "size": 1, "mtime": at, "from_path": "", "reported_at": "",
        } for number, at in enumerate(stamps)])

    def pending(self):
        return [r["rel_path"] for r in di.read_arrivals(self.state / "arrivals.csv")]

    def test_stamp_compares_instants_across_a_daylight_saving_change(self):
        """sd:16694: 01:05-07:00 is ten minutes after 01:55-06:00, and sorts before it as text."""
        self.log_at("2026-11-01T01:55:00-06:00", "2026-11-01T01:05:00-07:00")
        self.assertEqual(self.run_verb("stamp", "--through", "2026-11-01T01:55:00-06:00")[0], di.EXIT_FOUND)
        self.assertEqual(self.pending(), ["1.pdf"])
        # The same instant in another offset stamps it, once.
        self.assertEqual(self.run_verb("stamp", "--through", "2026-11-01T08:05:00+00:00")[0], di.EXIT_FOUND)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.run_verb("stamp", "--through", "2026-11-01T08:05:00+00:00")[0], di.EXIT_NONE)

    def test_a_cutoff_that_is_no_instant_leaves_the_log_unchanged(self):
        self.log_at("2026-11-01T01:55:00-06:00")
        log = self.state / "arrivals.csv"
        before = log.read_bytes()
        # An empty cutoff file must not read as "now"; a time with no offset names no instant.
        for cutoff in ("", "yesterday", "2099-13-01T00:00:00+00:00", "2099-01-01", "2099-01-01T00:00:00", "9" * 5000):
            with self.subTest(cutoff=cutoff[:30]):
                code, text = self.run_verb("stamp", "--through", cutoff)
                self.assertEqual(code, di.EXIT_ERROR, text)
                self.assertIn("--through", text)
                self.assertEqual(log.read_bytes(), before)

    def test_a_row_with_no_readable_time_stays_pending(self):
        self.log_at("", "garbled", "2026-11-01T01:55:00-06:00")
        self.run_verb("stamp")
        self.assertEqual(self.pending(), ["0.pdf", "1.pdf"])


class TestArrivalsBeforeState(Harness):
    def test_a_failed_append_leaves_the_arrival_for_the_next_fetch(self):
        """NEW (sd:8806). A fetch appends the arrival before it moves the
        snapshot: a failed append keeps the file new for the retry, as mail
        does since sd:4191."""
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("late.pdf")
        with unittest.mock.patch.object(di, "append_arrivals", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_verb("fetch")
        code, _ = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_FOUND)
        pending = [r["rel_path"] for r in di.read_arrivals(self.state / "arrivals.csv")]
        self.assertEqual(pending, ["late.pdf"])


class TestPartialScan(Harness):
    """sd:16692. A folder that could not be read walked as empty, so its files
    left the baseline and came back as arrivals once access returned."""

    def deny(self, rel, mode=0o000):
        path = self.source / rel
        path.chmod(mode)
        self.addCleanup(path.chmod, 0o700)
        return path

    def baseline(self):
        self.make("top.pdf")
        self.make("Board/kept.pdf")
        self.make("Board/deep/kept.pdf")
        self.make("Board-2/beside.pdf")
        self.assertEqual(self.run_verb("fetch")[0], di.EXIT_NONE)

    def arrivals(self):
        return [(r["rel_path"], r["change"]) for r in di.read_arrivals(self.state / "arrivals.csv")]

    def test_files_behind_a_denied_folder_do_not_arrive_when_it_returns(self):
        # 0o400 lists the names and refuses each stat; the others refuse the listing.
        for rel, mode in ((".", 0o000), ("Board", 0o000), ("Board", 0o400), ("Board/deep", 0o000)):
            with self.subTest(rel=rel, mode=oct(mode)):
                self.setUp()
                self.baseline()
                before = di.read_state(self.state / "intake-state.csv")
                path = self.deny(rel, mode)
                for verb in ("peek", "fetch"):
                    code, text = self.run_verb(verb)
                    self.assertEqual(code, di.EXIT_ERROR, text)
                    self.assertIn("incomplete scan", text)
                    self.assertIn(f"[test] {rel}", text)
                self.assertEqual(di.read_state(self.state / "intake-state.csv"), before)
                path.chmod(0o700)
                self.assertEqual(self.run_verb("fetch")[0], di.EXIT_NONE)
                self.assertEqual(self.arrivals(), [])

    def test_real_changes_still_arrive_on_both_sides_of_a_partial_scan(self):
        self.baseline()
        path = self.deny("Board")
        self.make("readable.pdf")
        (self.source / "Board-2/beside.pdf").unlink()
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_ERROR, text)
        self.assertIn("1 changed", text)
        self.assertEqual(self.arrivals(), [("readable.pdf", "new")])
        path.chmod(0o700)
        self.make("Board/kept.pdf", "edited while denied")
        self.make("Board/new.pdf")
        self.assertEqual(self.run_verb("fetch")[0], di.EXIT_FOUND)
        self.assertEqual(self.arrivals(), [("readable.pdf", "new"), ("Board/kept.pdf", "modified"),
                                           ("Board/new.pdf", "new")])
        # What a readable folder lost is gone; only the denied one's rows were kept.
        self.assertNotIn(("test", "Board-2/beside.pdf"), di.read_state(self.state / "intake-state.csv"))

    def test_a_file_behind_a_denied_folder_is_no_move(self):
        self.baseline()
        kept = self.source / "Board/kept.pdf"
        copy = self.make("Inbox/kept.pdf")
        os.utime(copy, ns=(kept.stat().st_atime_ns, kept.stat().st_mtime_ns))
        self.deny("Board")
        self.run_verb("fetch")
        self.assertEqual(self.arrivals(), [("Inbox/kept.pdf", "new")])

    def test_an_incomplete_first_scan_records_no_baseline(self):
        self.make("top.pdf")
        self.make("Board/kept.pdf")
        path = self.deny("Board")
        for verb in ("peek", "fetch"):
            code, text = self.run_verb(verb)
            self.assertEqual(code, di.EXIT_ERROR, text)
            self.assertIn("no baseline", text)
        self.assertFalse((self.state / "intake-state.csv").exists())
        path.chmod(0o700)
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("baseline established: 2 files", text)


class TestStateLock(Harness):
    """NEW (sd:8806). stamp rewrites the log whole, so a fetch appending
    meanwhile loses its rows. Both take one lock on the state folder."""

    def held(self, verb):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("new.pdf")
        if verb == "stamp":
            self.run_verb("fetch")
        with open(self.state / "intake.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            worker = threading.Thread(target=self.run_verb, args=(verb,))
            worker.start()
            time.sleep(0.5)
            self.assertTrue(worker.is_alive(), f"{verb} ran while the lock was held")
            fcntl.flock(lock, fcntl.LOCK_UN)
        worker.join(10)
        self.assertFalse(worker.is_alive())

    def test_stamp_waits_for_the_lock(self):
        self.held("stamp")
        self.assertEqual([], di.read_arrivals(self.state / "arrivals.csv"))

    def test_fetch_waits_for_the_lock(self):
        self.held("fetch")
        pending = [r["rel_path"] for r in di.read_arrivals(self.state / "arrivals.csv")]
        self.assertEqual(pending, ["new.pdf"])


class TestPeek(Harness):
    def test_peek_changes_nothing(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.make("real.pdf")
        before_state = (self.state / "intake-state.csv").read_text(encoding="utf-8")
        code, text = self.run_verb("peek")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("real.pdf", text)
        self.assertEqual(before_state, (self.state / "intake-state.csv").read_text(encoding="utf-8"))
        self.assertFalse((self.state / "arrivals.csv").exists())
        # And the fetch that follows still sees it.
        code, _ = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_FOUND)

    def test_peek_on_a_quiet_tree(self):
        self.make("a.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("peek")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("no change", text)


class TestMoveDetection(Harness):
    """Recommendation 3: a folder move must not read as a folder of new files."""

    def move(self, src: str, dst: str):
        """Mimic Drive: remove and re-create, preserving name, size and mtime."""
        source = self.source / src
        info = source.stat()
        data = source.read_bytes()
        target = self.source / dst
        target.parent.mkdir(parents=True, exist_ok=True)
        source.unlink()
        target.write_bytes(data)
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))

    def test_a_moved_file_is_moved_not_new(self):
        self.make("Inbox/2026-09 minutes.pdf", "board minutes")
        self.run_verb("fetch")
        self.move("Inbox/2026-09 minutes.pdf", "Meetings/2026-09 minutes.pdf")
        code, text = self.run_verb("fetch")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("1 of them moved", text)
        row = di.read_arrivals(self.state / "arrivals.csv")[0]
        self.assertEqual(row["change"], "moved")
        self.assertEqual(row["from_path"], "Inbox/2026-09 minutes.pdf")

    def test_a_folder_move_does_not_bury_a_real_arrival(self):
        for n in range(30):
            self.make(f"Inbox/doc{n}.pdf", f"content {n}")
        self.run_verb("fetch")
        for n in range(30):
            self.move(f"Inbox/doc{n}.pdf", f"Archive/doc{n}.pdf")
        self.make("Inbox/genuinely new.pdf", "this one matters")
        self.run_verb("fetch")
        rows = di.read_arrivals(self.state / "arrivals.csv")
        moved = [r for r in rows if r["change"] == "moved"]
        fresh = [r for r in rows if r["change"] == "new"]
        self.assertEqual(len(moved), 30)
        self.assertEqual([r["rel_path"] for r in fresh], ["Inbox/genuinely new.pdf"])

    def test_an_ambiguous_pair_is_refused_not_guessed(self):
        """Two identical files moving at once must not be paired arbitrarily."""
        self.make("A/same.pdf", "identical bytes")
        self.make("B/same.pdf", "identical bytes")
        for path in (self.source / "A/same.pdf", self.source / "B/same.pdf"):
            os.utime(path, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
        self.run_verb("fetch")
        self.move("A/same.pdf", "C/same.pdf")
        self.move("B/same.pdf", "D/same.pdf")
        self.run_verb("fetch")
        rows = di.read_arrivals(self.state / "arrivals.csv")
        self.assertTrue(all(r["change"] == "new" for r in rows),
                        "an ambiguous pair was guessed at instead of refused")

    def test_a_rename_is_not_a_move(self):
        self.make("report.pdf", "body")
        self.run_verb("fetch")
        self.move("report.pdf", "report-final.pdf")
        self.run_verb("fetch")
        row = di.read_arrivals(self.state / "arrivals.csv")[0]
        self.assertEqual(row["change"], "new")


class TestCollapse(Harness):
    def test_a_flood_collapses_to_folders(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        for n in range(di.COLLAPSE_AT + 5):
            self.make(f"Dump/doc{n}.pdf", f"body {n}")
        self.run_verb("fetch")
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertIn("collapsed to folders", text)
        self.assertIn("Dump/", text)
        self.assertNotIn("doc7.pdf", text)

    def test_a_small_batch_still_lists_files(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        for n in range(3):
            self.make(f"Dump/doc{n}.pdf", f"body {n}")
        self.run_verb("fetch")
        _, text = self.run_verb("report")
        self.assertIn("doc1.pdf", text)
        self.assertNotIn("collapsed", text)


class TestRepeatedArrivals(Harness):
    """One file arriving many times is one line, with its count (sd:1427).

    A Drive-hosted Doc syncs as a small stub whose mtime every sync touches.
    On 2026-09-19 eighteen correspondence arrivals were two documents.
    """

    def log_repeats(self, rel_path: str, route: str, times: int) -> None:
        di.append_arrivals(self.state / "arrivals.csv", [{
            "detected_at": f"2026-09-19T{n:02d}:00:00+00:00", "root": "test",
            "rel_path": rel_path, "route": route,
            "change": "new" if n == 0 else "modified", "size": 179,
            "mtime": "2026-09-19T00:00:00+00:00", "from_path": "", "reported_at": "",
        } for n in range(times)])

    def test_report_lists_a_repeated_file_once_with_its_count(self):
        self.log_repeats("Notices/notice.gdoc", "correspondence", 16)
        self.log_repeats("Meetings/minutes.gdoc", "correspondence", 2)
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_FOUND)
        self.assertEqual(text.count("notice.gdoc"), 1, text)
        self.assertIn("correspondence (2)", text)
        self.assertIn("Notices/notice.gdoc  (new, 16 arrivals)", text)

    def test_a_single_arrival_carries_no_count(self):
        self.log_repeats("Inbox/once.pdf", "document", 1)
        _, text = self.run_verb("report")
        self.assertIn("Inbox/once.pdf  (new)\n", text)

    def test_repeats_do_not_trip_the_folder_collapse(self):
        self.log_repeats("Notices/notice.gdoc", "correspondence", di.COLLAPSE_AT + 5)
        _, text = self.run_verb("report")
        self.assertNotIn("collapsed", text)
        self.assertIn(f"(new, {di.COLLAPSE_AT + 5} arrivals)", text)

    def test_noise_counts_files_not_arrivals(self):
        self.log_repeats("photo.jpg", "noise", 5)
        _, text = self.run_verb("report")
        self.assertIn("noise: 1 files, not listed", text)

    def test_the_log_keeps_every_row(self):
        self.log_repeats("Notices/notice.gdoc", "correspondence", 3)
        self.run_verb("report")
        self.assertEqual(len(di.read_arrivals(self.state / "arrivals.csv")), 3)


class TestAQuietDayIsNotAnError(Harness):
    """`report` and `stamp` with no arrivals log: 3 after a baseline, 1 before one.

    Both verbs returned 1 for an absent log, so a machine whose baseline walk
    found nothing new since failed every report with advice to run the fetch it
    had already run. The walk state is what separates the two cases.
    """

    def test_report_after_a_baseline_is_nothing_to_do(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        self.assertFalse((self.state / "arrivals.csv").exists())
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("nothing undelivered", text)

    def test_report_before_any_fetch_still_says_run_fetch(self):
        code, text = self.run_verb("report")
        self.assertEqual(code, di.EXIT_ERROR)
        self.assertIn("run fetch first", text)

    def test_stamp_after_a_baseline_is_nothing_to_do(self):
        self.make("seed.pdf")
        self.run_verb("fetch")
        code, text = self.run_verb("stamp")
        self.assertEqual(code, di.EXIT_NONE)
        self.assertIn("nothing to stamp", text)

    def test_stamp_before_any_fetch_still_says_run_fetch(self):
        code, text = self.run_verb("stamp")
        self.assertEqual(code, di.EXIT_ERROR)
        self.assertIn("run fetch first", text)
