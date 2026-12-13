"""lib/runtime_move.py: a checkout's runtime folder moves to ~/.local once (sd:13544)."""

import fcntl
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "runtime_move.py"


def run(*args):
    return subprocess.run([sys.executable, "-I", str(HELPER), *map(str, args)],
                          capture_output=True, text=True, timeout=60)


sys.path.insert(0, str(HELPER.parent))
import runtime_move  # noqa: E402


class Move(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / "checkout" / "logs"
        self.old.mkdir(parents=True)
        self.new = self.root / "home" / ".local" / "state" / "system" / "tool" / "logs"

    def test_a_missing_new_takes_the_folder_in_one_rename(self):
        (self.old / "job.log").write_text("line\n")
        (self.old / ".gitkeep").write_text("")
        inode = self.old.stat().st_ino
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.new.stat().st_ino, inode)
        self.assertTrue(self.old.is_symlink())
        self.assertEqual(os.readlink(self.old), str(self.new))
        self.assertEqual((self.old / "job.log").read_text(), "line\n")

    def test_an_open_file_keeps_writing_after_the_move(self):
        with open(self.old / "job.log", "a") as held:
            self.assertEqual(run("--link", self.old, self.new).returncode, 0)
            held.write("after\n")
        self.assertEqual((self.new / "job.log").read_text(), "after\n")

    def test_a_second_run_does_nothing(self):
        (self.old / "a").write_text("1")
        self.assertEqual(run("--link", self.old, self.new).returncode, 0)
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.new / "a").read_text(), "1")

    def test_a_missing_old_does_nothing(self):
        self.old.rmdir()
        self.assertEqual(run("--link", self.old, self.new).returncode, 0)
        self.assertFalse(self.new.exists())

    def test_an_existing_new_takes_each_entry_and_keeps_its_own(self):
        self.new.mkdir(parents=True)
        (self.new / "mine").write_text("new")
        (self.old / "theirs").write_text("old")
        (self.old / ".gitkeep").write_text("")
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in self.new.iterdir()), ["mine", "theirs"])
        self.assertTrue(self.old.is_symlink())

    def test_an_entry_in_both_is_refused_and_written_over_nowhere(self):
        self.new.mkdir(parents=True)
        (self.new / "failures.log").write_text("new")
        (self.old / "failures.log").write_text("old")
        (self.old / "other").write_text("x")
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 1)
        self.assertIn("failures.log is in both; nothing written over", done.stderr)
        # Never tells the operator to remove one: either may hold data
        # nothing else has (round 5 class pass).
        self.assertNotIn("remove", done.stderr)
        self.assertEqual((self.new / "failures.log").read_text(), "new")
        self.assertEqual((self.old / "failures.log").read_text(), "old")
        self.assertFalse(self.old.is_symlink())
        # The rest moved; a rerun after the operator settles it finishes.
        self.assertEqual((self.new / "other").read_text(), "x")
        (self.old / "failures.log").unlink()
        self.assertEqual(run("--link", self.old, self.new).returncode, 0)
        self.assertTrue(self.old.is_symlink())

    def test_without_link_the_emptied_old_folder_stays(self):
        self.new.mkdir(parents=True)
        (self.old / "a").write_text("1")
        self.assertEqual(run(self.old, self.new).returncode, 0)
        self.assertTrue(self.old.is_dir())
        self.assertFalse(self.old.is_symlink())
        self.assertEqual(list(self.old.iterdir()), [])

    def test_a_symlink_or_file_at_new_is_refused(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.new.parent.mkdir(parents=True)
        self.new.symlink_to(elsewhere)
        (self.old / "a").write_text("1")
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 1)
        self.assertIn("no plain folder", done.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_names_with_spaces_newlines_and_non_ascii_move(self):
        for name in ("a b", "line\nbreak", "ümlaut-日本", "<markup>&"):
            (self.old / name).write_text(name)
        self.new.mkdir(parents=True)
        self.assertEqual(run("--link", self.old, self.new).returncode, 0)
        for name in ("a b", "line\nbreak", "ümlaut-日本", "<markup>&"):
            self.assertEqual((self.new / name).read_text(), name)

    def test_an_entry_gone_since_the_listing_is_skipped(self):
        # SQLite deletes phoenix.db-shm as Phoenix stops (sd:12808).
        self.new.mkdir(parents=True)
        (self.old / "phoenix.db").write_text("db")
        real = os.listdir
        def listing(path):
            names = real(path)
            return names + ["phoenix.db-shm"] if Path(path) == self.old else names
        runtime_move.os.listdir = listing
        try:
            self.assertTrue(runtime_move.move_pair(str(self.old), str(self.new), True))
        finally:
            runtime_move.os.listdir = real
        self.assertEqual((self.new / "phoenix.db").read_text(), "db")
        self.assertTrue(self.old.is_symlink())

    def test_check_names_what_is_in_both_and_moves_nothing(self):
        self.new.mkdir(parents=True)
        (self.new / "phoenix.db").write_text("new")
        (self.old / "phoenix.db").write_text("old")
        (self.old / "other").write_text("x")
        done = run("--check", self.old, self.new)
        self.assertEqual(done.returncode, 1)
        self.assertIn("phoenix.db is in both", done.stderr)
        self.assertNotIn("remove", done.stderr)
        self.assertEqual((self.old / "other").read_text(), "x")
        (self.new / "phoenix.db").unlink()
        self.assertEqual(run("--check", self.old, self.new).returncode, 0)
        self.assertEqual((self.old / "phoenix.db").read_text(), "old")

    def test_aside_parks_what_is_in_both_and_finishes_the_move(self):
        # A checkout that moved back let older code fill logs/ again; the
        # next forward move must not stop every run (sd:13544 review).
        self.new.mkdir(parents=True)
        (self.new / "failures.log").write_text("new")
        (self.old / "failures.log").write_text("old")
        (self.old / "fresh.log").write_text("x")
        done = run("--link", "--aside", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.new / "failures.log").read_text(), "new")
        self.assertEqual((self.new / "fresh.log").read_text(), "x")
        self.assertTrue(self.old.is_symlink())
        [parked] = list(self.new.parent.glob("logs.from-checkout-*"))
        self.assertEqual((parked / "failures.log").read_text(), "old")
        self.assertIn(str(parked), done.stderr)
        # A second conflict gets its own folder; nothing is written over.
        self.old.unlink()
        self.old.mkdir()
        (self.old / "failures.log").write_text("older")
        self.assertEqual(run("--link", "--aside", self.old, self.new).returncode, 0)
        kept = sorted(p.read_text() for p in self.new.parent.glob("logs.from-checkout-*/failures.log"))
        self.assertEqual(kept, ["old", "older"])

    def test_bad_arguments_exit_2(self):
        for args in ((), ("--link",), (self.old,), ("relative", self.new),
                     (self.old, self.old / "inside"), (self.old, self.old),
                     (str(self.old) + "\nx", self.new)):
            with self.subTest(args):
                self.assertEqual(run(*args).returncode, 2)
        self.assertTrue(self.old.is_dir())

    def test_a_second_caller_waits_for_the_lock(self):
        (self.old / "a").write_text("1")
        self.new.parent.mkdir(parents=True)
        lock = open(self.new.parent / f".{self.new.name}.move.lock", "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = {}
        thread = threading.Thread(target=lambda: result.update(done=run("--link", self.old, self.new)))
        thread.start()
        time.sleep(0.5)
        self.assertTrue(self.old.is_dir() and not self.old.is_symlink())
        lock.close()
        thread.join(30)
        self.assertEqual(result["done"].returncode, 0)
        self.assertTrue(self.old.is_symlink())


if __name__ == "__main__":
    unittest.main()
