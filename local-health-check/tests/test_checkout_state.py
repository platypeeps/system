"""Git-ignored files in a checkout's tool folders that are, and are not, run
state (sd:16244): `checkout_state.py` on a scratch checkout that holds this
repository's own .gitignore.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "checkout_state.py"
IGNORES = SCRIPT.parent.parent / ".gitignore"
ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def scratch_checkout(root):
    """A repository at `root` with this repository's ignore rules."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, env=ENV)
    shutil.copy(IGNORES, root / ".gitignore")


def put(root, *paths):
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x\n")


class CheckoutState(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="health-check-checkout."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "check out"
        scratch_checkout(self.root)

    def run_it(self, **env):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.root)], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(ENV, **env))

    def found(self, **env):
        proc = self.run_it(**env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.splitlines()

    def test_run_state_and_logs_are_named_once_each(self):
        """A file a day in one folder stays one line, so the finding holds."""
        put(self.root, "local-a/state/2026-01-01.reply", "local-a/state/2026-01-02.reply",
            "local-a/a.log", "network-testing/logs/run.log", "local-a/README.md")
        self.assertEqual(self.found(), ["local-a/a.log", "local-a/state/", "network-testing/logs/"])

    def test_declared_folders_and_caches_are_left_out(self):
        put(self.root, "local-clickhouse/storage/data/x", "local-postgres/storage/18/x",
            "local-milvus/volumes/milvus/x", "local-graphiti-mcp/falkordb_data/dump.rdb",
            "local-graphiti-mcp/mcp_logs/x.log", "docs/dashboard/x.html",
            "local-clickhouse/logs/x.log", "local-milvus/.sudo-shim/sudo",
            "local-milvus/embedEtcd.yaml", "local-milvus/user.yaml",
            "local-a/__pycache__/x.pyc", "local-a/tests/__pycache__/x.pyc",
            "local-a/node_modules/x.js", "local-a/.venv/x", "local-a/.DS_Store",
            "local-a/.claude/settings.local.json", ".ci/x", "x.log")
        self.assertEqual(self.found(), [])

    def test_a_declared_name_in_another_place_is_reported(self):
        """The list names whole paths: a like name elsewhere is no exception."""
        put(self.root, "local-a/storage/x", "local-clickhouse/storage.log",
            "local-clickhouse/state/storage/x", "local-a/my__pycache__.log")
        self.assertEqual(self.found(), ["local-a/my__pycache__.log", "local-a/storage/",
                                        "local-clickhouse/state/", "local-clickhouse/storage.log"])

    def test_an_empty_folder_and_a_link_hold_nothing_here(self):
        """A moved clone leaves a link; telemetry's move left empty folders."""
        (self.root / "local-a/storage/raw").mkdir(parents=True)
        (self.tmp / "moved").mkdir()
        put(self.tmp, "moved/x.log")
        (self.root / "local-kev").mkdir()
        (self.root / "local-kev/kev").symlink_to(self.tmp / "moved")
        self.assertEqual(self.found(), [])

    def test_a_folder_that_cannot_be_read_counts(self):
        put(self.root, "local-a/state/run/x")
        (self.root / "local-a/state/run").chmod(0)
        self.addCleanup((self.root / "local-a/state/run").chmod, 0o755)
        self.assertEqual(self.found(), ["local-a/state/"])

    def test_the_operators_git_settings_hide_nothing(self):
        put(self.root, "local-a/a.log")
        subprocess.run(["git", "-C", str(self.root), "config", "status.showUntrackedFiles", "no"],
                       check=True, env=ENV)
        other = self.tmp / "other"
        scratch_checkout(other)
        self.assertEqual(self.found(GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)),
                         ["local-a/a.log"])

    def test_a_name_with_a_newline_stays_one_line(self):
        put(self.root, "local-a/two\nlines é.log")
        self.assertEqual(self.found(), ["local-a/two?lines é.log"])

    def test_a_checkout_git_cannot_read_is_an_error(self):
        (self.root / ".git/HEAD").write_text("broken\n")
        self.assertNotEqual(self.run_it().returncode, 0)


if __name__ == "__main__":
    unittest.main()
