"""pin_lock.py: a pinned checkout's tracked files go read-only (sd:13541).

Every case is NEW: written before pin_lock.py existed and seen to fail
with its import.
"""

import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

FOLDER = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
import pin_lock  # noqa: E402


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=operator",
                    "-c", "user.email=operator@example.test", *args],
                   check=True, capture_output=True)


def writable(path):
    return bool(os.lstat(path).st_mode & 0o222)


class LockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.root = self.base / "checkout"
        self.root.mkdir()
        git(self.root, "init", "-q")
        (self.root / "tool").mkdir()
        (self.root / "tool" / "run.sh").write_text("echo\n")
        (self.root / "tool" / "run.sh").chmod(0o755)
        (self.root / "README.md").write_text("readme\n")
        (self.root / ".gitignore").write_text("logs/\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "one")

    def test_tracked_files_lose_every_write_bit_and_keep_exec(self):
        changed, failures = pin_lock.lock(str(self.root))
        self.assertEqual((changed, failures), (3, []))
        for name in ("README.md", ".gitignore", "tool/run.sh"):
            self.assertFalse(writable(self.root / name), name)
        self.assertTrue(os.lstat(self.root / "tool/run.sh").st_mode & stat.S_IXUSR)

    def test_folders_and_ignored_files_stay_writable(self):
        (self.root / "logs").mkdir()
        (self.root / "logs" / "run.log").write_text("x\n")
        pin_lock.lock(str(self.root))
        self.assertTrue(writable(self.root / "tool"))
        self.assertTrue(writable(self.root / "logs" / "run.log"))
        (self.root / "tool" / "generated.txt").write_text("ok\n")

    def test_a_second_run_changes_nothing(self):
        pin_lock.lock(str(self.root))
        self.assertEqual(pin_lock.lock(str(self.root)), (0, []))

    def test_a_tracked_symlink_is_never_followed_out(self):
        outside = self.base / "outside.txt"
        outside.write_text("theirs\n")
        os.symlink(outside, self.root / "link")
        git(self.root, "add", "link")
        git(self.root, "commit", "-qm", "link")
        pin_lock.lock(str(self.root))
        self.assertTrue(writable(outside))

    def test_a_file_under_a_symlinked_folder_is_skipped(self):
        """A tracked folder replaced by a link out of the checkout."""
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "run.sh").write_text("theirs\n")
        (self.root / "tool" / "run.sh").unlink()
        (self.root / "tool").rmdir()
        os.symlink(elsewhere, self.root / "tool")
        pin_lock.lock(str(self.root))
        self.assertTrue(writable(elsewhere / "run.sh"))

    def test_a_deleted_tracked_file_is_no_failure(self):
        (self.root / "README.md").unlink()
        self.assertEqual(pin_lock.lock(str(self.root))[1], [])

    def test_git_moves_a_locked_checkout_and_the_rerun_locks_the_new_files(self):
        (self.root / "README.md").write_text("two\n")
        git(self.root, "commit", "-qam", "two")
        git(self.root, "switch", "-q", "--detach", "HEAD~1")
        pin_lock.lock(str(self.root))
        git(self.root, "switch", "-q", "--detach", "-")
        self.assertEqual((self.root / "README.md").read_text(), "two\n")
        pin_lock.lock(str(self.root))
        self.assertFalse(writable(self.root / "README.md"))

    def test_a_folder_that_is_no_checkout_exits_1(self):
        done = subprocess.run([sys.executable, str(FOLDER / "pin_lock.py"), str(self.base)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("git ls-files failed", done.stderr)

    def test_a_file_it_cannot_change_is_named_and_exits_1(self):
        original = os.chmod

        def refuse(path, mode, *args, **kwargs):
            if str(path).endswith("run.sh"):
                raise PermissionError(13, "Permission denied")
            return original(path, mode, *args, **kwargs)
        with unittest.mock.patch.object(pin_lock.os, "chmod", refuse):
            changed, failures = pin_lock.lock(str(self.root))
        self.assertEqual((changed, failures), (2, ["tool/run.sh: Permission denied"]))


if __name__ == "__main__":
    unittest.main()
