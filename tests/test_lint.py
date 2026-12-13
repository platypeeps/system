"""Lint (sd:6742): shellcheck warnings on tracked shell, ruff on tracked Python.

ruff checks E9 and F on every module, and B (flake8-bugbear) on production
modules: a test file keeps E9 and F only, to spare it churn (sd:13513).

Both read `git ls-files`, so an untracked clone (local-kev's `kev/`) and the
gitignored `.ci/pack` are never linted. A finding fails with its file, line
and code; fix it, or put a `# shellcheck disable=SCnnnn # <reason>` or
`# noqa: Fnnn` (or `Bnnn`) beside it when the tool is wrong.

A scoped gate run (sd:11314) lints only the folders in SUITE_FOLDERS, which
tests/check.sh sets from tests/gate-scope.sh; unset or `*`, every file.

shellcheck and ruff come from Homebrew; tests/check.sh puts them on the
preflight's PATH. Stdlib and git only otherwise, so it runs in the
`tests/ci-native.sh` preflight before the venv.
"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: Vendored Milvus code: `milvus.sh install` refreshes it, nobody edits it,
#: so a disable comment in it would be lost on the next refresh.
SHELL_SKIP = {"local-milvus/standalone_embed.sh"}


def tracked(pattern):
    done = subprocess.run(["git", "ls-files", "-z", pattern], cwd=ROOT,
                          capture_output=True, text=True, check=True)
    return sorted(p for p in done.stdout.split("\0") if p)


def scope():
    """The folders a scoped run lints, or None for every file."""
    folders = os.environ.get("SUITE_FOLDERS", "*")
    return None if folders == "*" else set(folders.split())


def in_scope(files):
    folders = scope()
    return files if folders is None else [f for f in files if f.split("/", 1)[0] in folders]


def is_test(path):
    """A module under a `tests/` folder, or named `test_*.py`."""
    parts = path.split("/")
    return "tests" in parts[:-1] or parts[-1].startswith("test_")


def lint(tool, args, files):
    path = shutil.which(tool)
    if path is None:
        raise AssertionError(f"{tool} is not on PATH; install it: brew install {tool}")
    done = subprocess.run([path, *args, *files], cwd=ROOT, capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


class Lint(unittest.TestCase):
    def test_tracked_shell_has_no_shellcheck_warning(self):
        files = [f for f in tracked("*.sh") if f not in SHELL_SKIP]
        self.assertGreater(len(files), 50, "the enumeration found too few scripts")
        files = in_scope(files)
        if not files:
            return
        rc, out = lint("shellcheck", ["-S", "warning", "-f", "gcc"], files)
        self.assertEqual((rc, out), (0, ""), out)

    def test_tracked_python_has_no_ruff_error_or_pyflakes_finding(self):
        files = tracked("*.py")
        self.assertGreater(len(files), 50, "the enumeration found too few modules")
        files = in_scope(files)
        if not files:
            return
        rc, out = lint("ruff", ["check", "--no-cache", "--quiet", "--select", "E9,F",
                                "--output-format", "concise"], files)
        self.assertEqual((rc, out), (0, ""), out)

    def test_production_python_has_no_bugbear_finding(self):
        files = [f for f in tracked("*.py") if not is_test(f)]
        self.assertGreater(len(files), 20, "the enumeration found too few modules")
        files = in_scope(files)
        if not files:
            return
        # B905 wants zip(strict=), which macOS's /usr/bin/python3 (3.9)
        # lacks, and several tools run under it.
        rc, out = lint("ruff", ["check", "--no-cache", "--quiet", "--select", "B",
                                "--ignore", "B905", "--output-format", "concise"],
                       files)
        self.assertEqual((rc, out), (0, ""), out)

    def test_a_test_file_is_told_from_production(self):
        for path, want in (("tests/check_x.py", True), ("lib/tests/a.py", True),
                           ("local-a/test_b.py", True), ("local-a/b.py", False),
                           ("local-a/contest_b.py", False), ("lib/testsuite.py", False)):
            self.assertEqual(want, is_test(path), path)

    def test_a_scoped_run_lints_only_its_folders(self):
        files = ["local-a/a.sh", "local-b/b.sh", "tests/t.sh"]
        saved = os.environ.get("SUITE_FOLDERS")
        self.addCleanup(lambda: os.environ.pop("SUITE_FOLDERS") if saved is None
                        else os.environ.__setitem__("SUITE_FOLDERS", saved))
        for folders, want in (("local-a", ["local-a/a.sh"]), ("", []), ("*", files)):
            os.environ["SUITE_FOLDERS"] = folders
            self.assertEqual(want, in_scope(files), folders)

    def test_the_skipped_script_still_exists(self):
        for name in SHELL_SKIP:
            self.assertIn(name, tracked(name), f"{name} is gone; drop it from SHELL_SKIP")


if __name__ == "__main__":
    unittest.main()
