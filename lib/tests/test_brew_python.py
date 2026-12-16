"""lib/brew_python.sh: brew cleanup keeps a python keg processes run from (sd:14143).

`lsof` is a stub on PATH that prints $LSOF_OUT, in the shape macOS gives:
a `p`, a `g` and one `n` line per mapped file of each process.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1]
MAC_UTILS = LIB.parent / "local-mac-utils" / "mac-utils.sh"


def stub(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def process(pid, *files, group=None):
    return "".join([f"p{pid}\ng{group or pid}\n", *(f"ftxt\nn{name}\n" for name in files)])


class KeepRunningPythonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        stub(self.bin / "lsof", 'printf "%s" "$LSOF_OUT"\nexit "${LSOF_RC:-0}"\n')
        self.prefix = self.tmp / "brew"
        (self.prefix / "opt").mkdir(parents=True)
        self.link("3.15", "3.15.3")

    def link(self, series, version):
        (self.prefix / f"opt/python@{series}").symlink_to(f"../Cellar/python@{series}/{version}")

    def keg(self, version, series="3.15"):
        return f"{self.prefix}/Cellar/python@{series}/{version}/Frameworks/Python.framework/Python"

    def sh(self, code, lsof, **extra):
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "LSOF_OUT": lsof, **extra}
        return subprocess.run(["sh", "-ec", f'. "{LIB}/bounded.sh"; . "{LIB}/brew_python.sh"; {code}'],
                              capture_output=True, text=True, env=env, timeout=60)

    def keep(self, lsof, **extra):
        return self.sh('st_keep_running_python && echo "list=$HOMEBREW_NO_CLEANUP_FORMULAE"', lsof, **extra)

    def test_a_keg_the_opt_link_left_is_old_and_names_its_process_group(self):
        lsof = (process(41, "/bin/bash") + process(42, self.keg("3.15.2"), self.keg("3.15.2") + ".so", group=41)
                + process(43, self.keg("3.15.3")))
        result = self.sh("st_old_python_users", lsof)
        self.assertEqual((result.returncode, result.stdout), (0, "41 python@3.15 3.15.2\n"), result.stderr)

    def test_the_list_gains_each_formula_once_and_keeps_the_operators_own(self):
        self.link("3.14", "3.14.11")
        lsof = (process(42, self.keg("3.15.2")) + process(43, self.keg("3.15.1"))
                + process(44, self.keg("3.14.10", "3.14")))
        result = self.keep(lsof, HOMEBREW_NO_CLEANUP_FORMULAE="example,python@3.14")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("list=example,python@3.14,python@3.15\n", result.stdout)

    def test_no_user_of_an_old_keg_keeps_nothing(self):
        for name, lsof in {
            "the current keg": process(42, self.keg("3.15.3")),
            "another formula": process(42, f"{self.prefix}/Cellar/python-example@3/1.0/bin/x"),
            "no brew file": process(42, "/usr/lib/dyld"),
        }.items():
            with self.subTest(name):
                result = self.keep(lsof)
                self.assertEqual((result.returncode, result.stdout), (0, "list=\n"), result.stderr)

    def test_an_lsof_with_no_answer_is_unknown_not_none(self):
        for name, extra in {"it fails": {"LSOF_RC": "1"}, "it prints nothing": {}}.items():
            with self.subTest(name):
                result = self.keep(process(42, "/bin/sh") if extra else "", **extra)
                self.assertEqual(result.returncode, 1)
                self.assertIn("SKIP    brew cleanup: lsof did not say", result.stdout)

    def test_the_hand_upgrade_removes_no_keg(self):
        """mac-utils' brew-update removed the old kegs at once; the nightly
        cleanup takes them once nothing runs from them."""
        log = self.tmp / "brew.log"
        stub(self.bin / "brew", f'echo "$* [$HOMEBREW_NO_INSTALL_CLEANUP]" >> "{log}"\n')
        subprocess.run(["sh", str(MAC_UTILS), "brew-update"], check=True, timeout=60,
                       env={"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": os.fspath(self.tmp)})
        self.assertEqual(log.read_text().splitlines(), ["update []", "upgrade [1]"])


if __name__ == "__main__":
    unittest.main()
