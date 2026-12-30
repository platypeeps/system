"""Rotation waits for a cron job's run and its lost report (sd:8808).

Rotation truncates the log a run report reads from an offset. Done while a
run writes, or while `.<job>.unreported` still points into the log, the
report's slice was gone and the failure died unreported.
"""

import fcntl
import os
import pathlib
import threading

from tests.test_report import PARK_LOCK, Harness, _stub


class LogRotationTest(Harness):
    def setUp(self):
        super().setUp()
        self.logs = self.tmp / "logs"
        self.logs.mkdir()
        self.log = self.logs / "demo.log"
        self.body = b"x" * (2 * 1024 * 1024)
        self.log.write_bytes(self.body)

    def rotate(self):
        return self.maintenance(f"logs|{self.logs}|1\n")

    def test_an_oversized_log_rotates(self):
        (self.logs / ".demo.flock").write_bytes(b"")
        run = self.rotate()
        self.assertIn(f"- rotated {self.log}", run.stdout)
        self.assertEqual(b"", self.log.read_bytes())

    def test_a_log_folder_reached_through_its_symlink_rotates(self):
        # sd:13544 leaves the old cron-jobs logs/ as a link to its HOME
        # folder; a conf that names the old path must still rotate.
        link = self.tmp / "old-logs"
        link.symlink_to(self.logs)
        run = self.maintenance(f"logs|{link}|1\n")
        self.assertIn(f"- rotated {link}/demo.log", run.stdout)
        self.assertEqual(b"", self.log.read_bytes())

    def test_an_age_check_on_a_linked_folder_reads_the_folder(self):
        # The link's own mtime is the move's; the folder's is the writer's.
        link = self.tmp / "old-logs"
        link.symlink_to(self.logs)
        os.utime(link, (0, 0), follow_symlinks=False)
        run = self.maintenance(f"age|{link}|1|cron logs\n")
        self.assertNotIn("age: cron logs", run.stdout)

    def test_a_rule_for_a_moved_checkout_log_folder_rotates_its_home_folder(self):
        # Lane round 3 of sd:13544: a maintenance.conf copied from the
        # example before the move names the checkout's logs/. The move
        # leaves it holding only .gitkeep, the rule found nothing, and the
        # live logs under HOME grew without a cap.
        home = pathlib.Path(self.env["HOME"])
        for old, new, name in (
                ("repo/local-cron-jobs/logs", ".local/state/system/cron-jobs/logs", "demo.log"),
                ("repo/local-kev/logs", ".local/state/system/kev", "kev.err.log"),
                ("repo/network-testing/logs", ".local/state/system/network-testing", "iperf3.log")):
            with self.subTest(old):
                checkout = self.tmp / old
                checkout.mkdir(parents=True)
                (checkout / ".gitkeep").write_text("")
                live = home / new / name
                live.parent.mkdir(parents=True, exist_ok=True)
                live.write_bytes(self.body)
                run = self.maintenance(f"logs|{checkout}|1\n")
                self.assertIn(f"- rotated {live}", run.stdout)
                self.assertEqual(b"", live.read_bytes())

    def test_a_file_rule_for_a_moved_checkout_log_is_not_missing(self):
        # sd:14001: a per-file rule under the checkout's logs/ read the
        # moved file as missing, a false finding every night.
        home = pathlib.Path(self.env["HOME"])
        for old, new, name in (
                ("repo/local-cron-jobs/logs", ".local/state/system/cron-jobs/logs", "demo.log"),
                ("repo/local-kev/logs", ".local/state/system/kev", "kev.err.log"),
                ("repo/network-testing/logs", ".local/state/system/network-testing", "iperf3.log"),
                ("repo/local-codebase-memory-mcp", ".local/state/system/codebase-memory-mcp",
                 "codebase-memory-mcp.log")):
            with self.subTest(old):
                checkout = self.tmp / old
                checkout.mkdir(parents=True)
                live = home / new / name
                live.parent.mkdir(parents=True, exist_ok=True)
                live.write_bytes(self.body)
                run = self.maintenance(f"logs|{checkout}/{name}|1\n")
                self.assertNotIn("missing", run.stdout)
                self.assertIn(f"- rotated {live}", run.stdout)
        run = self.maintenance(f"logs|{self.tmp}/repo/local-kev/logs/gone.log|1\n")
        self.assertIn("gone.log missing", run.stdout)

    def test_an_age_rule_for_a_moved_checkout_log_folder_reads_its_home_folder(self):
        home = pathlib.Path(self.env["HOME"])
        checkout = self.tmp / "repo" / "local-cron-jobs" / "logs"
        checkout.mkdir(parents=True)
        os.utime(checkout, (0, 0))
        live = home / ".local/state/system/cron-jobs/logs"
        live.mkdir(parents=True)
        (live / "demo.log").write_text("ran\n")
        run = self.maintenance(f"age|{checkout}|1|cron logs\n")
        self.assertNotIn("age: cron logs", run.stdout)
        run = self.maintenance(f"age|{checkout}/demo.log|1|demo log\n")
        self.assertNotIn("age: demo log", run.stdout)

    def test_a_lock_parked_before_it_is_taken_defers_the_rotation(self):
        # Round 7, class check-then-act: the rotation opened the job's
        # lock, then locked it, and never asked whether the path still
        # named it. With the lock parked in between, it truncated the log
        # under a lock no run looks at.
        lock = self.logs / ".demo.flock"
        lock.write_bytes(b"")
        _stub(self.bin / "perl", PARK_LOCK)
        run = self.maintenance(f"logs|{self.logs}|1\n", PARK=str(lock))
        self.assertTrue((self.logs / ".demo.flock.parked").exists())
        self.assertEqual(self.body, self.log.read_bytes())
        self.assertIn(f"- rotation of {self.log} deferred: its job", run.stdout)

    def test_a_pending_report_defers_the_rotation(self):
        # `.reporting.<run>` is the record of a run killed while it filed its
        # report (build 1232 round 5); the next run moves it to
        # `.unreported`. Both point into the log.
        for name in (".demo.unreported", ".demo.reporting.20260101T000000Z-1"):
            with self.subTest(name):
                record = self.logs / name
                record.write_text("0 run-1 a b 7\n")
                run = self.rotate()
                record.unlink()
                self.assertEqual(self.body, self.log.read_bytes())
                self.assertIn(f"- rotation of {self.log} deferred: its job", run.stdout)
                self.assertEqual(self.attention(run), [])

    def test_a_dotted_job_s_files_do_not_defer_the_rotation(self):
        # Build 1232 round 8: `.demo.reporting.*` matched the lock of a job
        # named `demo.reporting.worker`, and its presence deferred `demo`.
        (self.logs / ".demo.reporting.worker.flock").write_bytes(b"")
        run = self.rotate()
        self.assertIn(f"- rotated {self.log}", run.stdout)
        self.assertEqual(b"", self.log.read_bytes())

    def test_a_running_job_defers_the_rotation(self):
        lock = self.logs / ".demo.flock"
        with lock.open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = self.maintenance(f"logs|{self.logs}|1\n", MAINTENANCE_LOCK_WAIT="1")
        self.assertEqual(self.body, self.log.read_bytes())
        self.assertIn(f"- rotation of {self.log} deferred: its job", run.stdout)

    def test_a_lock_freed_within_the_wait_rotates(self):
        # sd:11861: a per-minute job held its lock at the one probe, every
        # night, so its log never rotated. The probe retries for a while.
        lock = self.logs / ".demo.flock"
        held = lock.open("ab")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        timer = threading.Timer(1.0, held.close)
        timer.start()
        self.addCleanup(timer.cancel)
        self.addCleanup(held.close)
        run = self.maintenance(f"logs|{self.logs}|1\n", MAINTENANCE_LOCK_WAIT="10")
        self.assertIn(f"- rotated {self.log}", run.stdout)
        self.assertEqual(b"", self.log.read_bytes())

    def test_a_rule_for_the_retired_cswap_log_folder_is_quiet(self):
        # sd:16326: an older maintenance.conf still names the folder, which
        # nothing writes to any more; any other missing folder is a finding.
        run = self.maintenance(f"logs|{self.tmp}/repo/local-cswap/logs|1\n")
        self.assertNotIn("missing", run.stdout)
        run = self.maintenance(f"logs|{self.tmp}/repo/local-other/logs|1\n")
        self.assertIn("local-other/logs missing", run.stdout)


if __name__ == "__main__":
    import unittest
    unittest.main()
