"""Tests for codebase-memory-mcp.sh run, with a stub binary.

The script runs from a copy in a temporary folder. HOME holds a stub `~/.local/bin/codebase-memory-mcp` that reads
nothing and exits, so `run` returns at once. mkfifo exists on Linux too.
"""

import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "codebase-memory-mcp.sh"


class TheStdinFifo(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.folder = self.tmp / "checkout"
        self.folder.mkdir()
        shutil.copy(SCRIPT, self.folder / SCRIPT.name)
        binary = self.tmp / "home" / ".local" / "bin" / "codebase-memory-mcp"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\necho started\n")
        binary.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.tmp / "home"), XDG_STATE_HOME=str(self.tmp / "state"))

    def run_script(self):
        return subprocess.run(["sh", str(self.folder / SCRIPT.name), "run"], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def test_the_fifo_lives_under_the_state_home_not_the_checkout(self):
        """A FIFO in ~/repos blocked `grep -r` for hours."""
        self.assertEqual(self.run_script().returncode, 0)
        fifo = self.tmp / "state" / "system" / "codebase-memory-mcp" / "stdin.fifo"
        self.assertTrue(stat.S_ISFIFO(fifo.stat().st_mode), fifo)
        self.assertFalse((self.folder / ".stdin.fifo").exists())

    def test_the_old_fifo_in_the_checkout_is_removed(self):
        os.mkfifo(self.folder / ".stdin.fifo")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertFalse((self.folder / ".stdin.fifo").exists())

    def test_the_log_lives_beside_the_fifo_not_in_the_checkout(self):
        """sd:16222: and the log an older run left in the checkout goes."""
        (self.folder / "codebase-memory-mcp.log").write_text("an older run\n")
        for _ in range(2):  # each start replaces the log
            self.assertEqual(self.run_script().returncode, 0)
            log = self.tmp / "state" / "system" / "codebase-memory-mcp" / "codebase-memory-mcp.log"
            self.assertEqual(log.read_text(), "started\n")
        self.assertEqual([p.name for p in self.folder.iterdir()], [SCRIPT.name])

    def test_a_log_cut_while_the_server_runs_starts_at_its_top(self):
        """local-maintenance cuts the live log in place; without append the
        next write lands at the old offset, after a hole (sd:16504)."""
        log = self.tmp / "state" / "system" / "codebase-memory-mcp" / "codebase-memory-mcp.log"
        (self.tmp / "home/.local/bin/codebase-memory-mcp").write_text(
            f'#!/bin/sh\necho before\n: > "{log}"\necho after\n')
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(log.read_bytes(), b"after\n")


if __name__ == "__main__":
    unittest.main()
