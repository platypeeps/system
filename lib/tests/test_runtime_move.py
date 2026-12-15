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

    def test_a_move_cut_before_its_link_gets_the_link_on_rerun(self):
        # sd:13917 (4): killed between the rename and the symlink, OLD was
        # gone, and a rerun saw nothing to move: the editable install that
        # names OLD stayed broken.
        (self.old / "a").write_text("1")
        self.new.parent.mkdir(parents=True)
        os.rename(self.old, self.new)
        done = run("--link", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.old.is_symlink())
        self.assertEqual((self.old / "a").read_text(), "1")
        # Without --link a missing OLD stays missing.
        self.old.unlink()
        self.assertEqual(run(self.old, self.new).returncode, 0)
        self.assertFalse(os.path.lexists(self.old))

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

    def test_without_link_a_missing_new_takes_each_entry_and_the_folder_stays(self):
        # Lane review of sd:13544: a tracked folder (logs/, state/) that
        # became a link, or vanished with its .gitkeep, stopped an older
        # pin from checking out. Only --link renames the folder whole.
        (self.old / "job.log").write_text("line\n")
        (self.old / ".gitkeep").write_text("")
        with open(self.old / "job.log", "a") as held:
            done = run("--aside", self.old, self.new)
            held.write("after\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.old.is_dir() and not self.old.is_symlink())
        self.assertEqual(sorted(p.name for p in self.old.iterdir()), [".gitkeep"])
        self.assertEqual((self.new / "job.log").read_text(), "line\nafter\n")
        self.assertFalse((self.new / ".gitkeep").exists())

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
        done = run("--aside", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.new / "failures.log").read_text(), "new")
        self.assertEqual((self.new / "fresh.log").read_text(), "x")
        self.assertTrue(self.old.is_dir() and not self.old.is_symlink())
        [parked] = list(self.new.parent.glob("logs.from-checkout-*"))
        self.assertEqual((parked / "failures.log").read_text(), "old")
        self.assertIn(str(parked), done.stderr)
        # A second conflict gets its own folder; nothing is written over.
        (self.old / "failures.log").write_text("older")
        self.assertEqual(run("--aside", self.old, self.new).returncode, 0)
        kept = sorted(p.read_text() for p in self.new.parent.glob("logs.from-checkout-*/failures.log"))
        self.assertEqual(kept, ["old", "older"])

    def test_newer_keeps_the_newer_record_and_parks_the_older(self):
        # A rollback's push made a fresh cursor and lock in the checkout
        # (sd:13544 lane round 3): neither may stop start.
        self.new.mkdir(parents=True)
        for name, old_time, new_time in (("cursor", 2_000_000_000, 1_000_000_000),
                                         ("started", 1_000_000_000, 2_000_000_000)):
            (self.old / name).write_text("old")
            (self.new / name).write_text("new")
            os.utime(self.old / name, (old_time, old_time))
            os.utime(self.new / name, (new_time, new_time))
        done = run("--newer", self.old, self.new)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.new / "cursor").read_text(), "old")
        self.assertEqual((self.new / "started").read_text(), "new")
        parked = sorted(p.read_text() for p in self.new.parent.glob("logs.from-checkout-*/*"))
        self.assertEqual(parked, ["new", "old"])
        self.assertEqual(list(self.old.iterdir()), [])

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


REPO = HELPER.parent.parent
# The four tracked keep files of b8a71a9a, the pin before sd:13544, and
# its ignore lines for them. Literal: an older pin is fixed history.
OLD_KEEPS = ("local-cron-jobs/logs/.gitkeep", "local-kev/logs/.gitkeep",
             "local-telemetry/state/.gitkeep", "local-telemetry/storage/.gitkeep")
OLD_IGNORE = ("*.log\n**/logs/*\n!**/logs/.gitkeep\nlocal-kev/kev/\n"
              "**/storage/*\n!**/storage/.gitkeep\n**/state/*\n!**/state/.gitkeep\n")
# What the moves run: each tool's own script, as this tree has it.
SCRIPTS = ("local-cron-jobs/cron-jobs.sh", "local-cron-jobs/logs_move.py",
           "local-kev/kev.sh", "lib/config.sh", "lib/bounded.sh", "lib/runtime_move.py")


class AnOlderPinChecksOut(unittest.TestCase):
    """Lane review of sd:13544: repo-sync moves a satellite back to an
    older hub pin with `git switch --detach --no-overwrite-ignore`
    (local-repo-sync/repo-sync.sh pin_move). A tracked logs/ that the move
    had made a link aborted it: "untracked working tree files would be
    overwritten by checkout". This tree's layout, with its data moved by
    the tools themselves, must take the older pin cleanly."""

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t",
                               "-c", "user.email=t@example.test", *args],
                              capture_output=True, text=True, timeout=60)

    def test_the_older_pin_checks_out_over_the_moved_layout(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.repo = home / "repo"
        self.repo.mkdir()
        self.assertEqual(self.git("init", "-q").returncode, 0)
        (self.repo / ".gitignore").write_text(OLD_IGNORE)
        for keep in OLD_KEEPS:
            (self.repo / keep).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / keep).write_text("")
        self.git("add", "-A")
        self.assertEqual(self.git("commit", "-q", "-m", "old pin").returncode, 0)
        old_pin = self.git("rev-parse", "HEAD").stdout.strip()
        # This tree's layout: its ignore file, its tracked keep files and
        # the scripts that move the data.
        (self.repo / ".gitignore").write_text((REPO / ".gitignore").read_text())
        for keep in OLD_KEEPS:
            if not (REPO / keep).exists():
                self.git("rm", "-q", keep)
        for script in SCRIPTS:
            (self.repo / script).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / script).write_bytes((REPO / script).read_bytes())
        self.git("add", "-A")
        self.assertEqual(self.git("commit", "-q", "-m", "this pin").returncode, 0)
        # Runtime data an older pin's code left in the checkout.
        cron, kev, tele = (self.repo / "local-cron-jobs", self.repo / "local-kev",
                           self.repo / "local-telemetry")
        cron.joinpath("logs").mkdir(exist_ok=True)
        (cron / "logs" / "job.log").write_text("ran\n")
        (cron / "logs" / ".job.flock").write_text("")
        (kev / "kev" / ".git").mkdir(parents=True)
        (kev / "kev" / "pyproject.toml").write_text("")
        kev.joinpath("logs").mkdir(exist_ok=True)
        (kev / "logs" / "kev.err.log").write_text("served\n")
        for sub in ("state", "storage/raw", "storage/phoenix"):
            (tele / sub).mkdir(parents=True, exist_ok=True)
        (tele / "state" / "push.cursor").write_text("7")
        (tele / "storage" / "raw" / "traces.jsonl").write_text("{}\n")
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home),
               "SYSTEM_TOOLS_CONFIG": str(home / "config")}
        # cron-jobs.sh help moves no log (sd:14001); `dirs` reads only
        # the job folders, with no launchd, and still moves them.
        for script, verb in (("local-cron-jobs/cron-jobs.sh", "dirs"), ("local-kev/kev.sh", "help")):
            done = subprocess.run(["sh", str(self.repo / script), verb], env=env,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
        # telemetry.sh adopt's pairs; its compose down needs Docker.
        data = home / ".local" / "share" / "system" / "telemetry"
        state = home / ".local" / "state" / "system" / "telemetry"
        done = run(tele / "storage" / "raw", data / "raw", tele / "storage" / "phoenix",
                   data / "phoenix", tele / "state", state)
        self.assertEqual(done.returncode, 0, done.stderr)
        local = home / ".local"
        self.assertEqual((local / "state/system/cron-jobs/logs/job.log").read_text(), "ran\n")
        self.assertEqual((local / "state/system/kev/kev.err.log").read_text(), "served\n")
        self.assertTrue((local / "share/system/kev/pyproject.toml").exists())
        self.assertEqual((state / "push.cursor").read_text(), "7")
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no").stdout, "")
        back = self.git("switch", "-q", "--detach", "--no-overwrite-ignore", old_pin)
        self.assertEqual(back.returncode, 0, back.stderr)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no").stdout, "")
        for keep in OLD_KEEPS:
            self.assertTrue((self.repo / keep).is_file(), keep)
        # The older pin's kev.sh runs kev/ beside it: the link serves it.
        self.assertTrue((kev / "kev" / "pyproject.toml").exists())


if __name__ == "__main__":
    unittest.main()
