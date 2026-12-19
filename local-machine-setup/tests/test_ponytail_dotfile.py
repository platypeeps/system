"""~/.config/ponytail/config.json is a tracked dotfile (sd:14786).

The ponytail plugin reads its default level from that file. A copy
written by hand on one machine left the others, and every rebuild, at
the plugin's default; tracked in dotfiles/common/, every machine gets it.
"""

import os
import pathlib
import subprocess
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "machine-setup.sh"
NAME = ".config/ponytail/config.json"
TRACKED = '{"defaultMode": "ultra"}\n'


class PonytailDotfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.config = fixture_config.copy_config(base)
        self.tracked = self.config / "machine-setup/dotfiles/common" / NAME
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.installed = self.home / NAME

    def run_stage(self, *flags):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config),
        }
        result = subprocess.run([str(SCRIPT), "update", "dotfiles", *flags], env=env,
                                capture_output=True, text=True, cwd=self.tmp.name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_apply_installs_the_tracked_config_in_a_bare_home(self):
        self.tracked.parent.mkdir(parents=True)
        self.tracked.write_text(TRACKED)

        self.assertIn(f"MISSING {NAME}", self.run_stage())
        self.run_stage("--apply")
        self.assertEqual(self.installed.read_text(), TRACKED)
        self.assertIn(f"ok      {NAME}", self.run_stage())


if __name__ == "__main__":
    unittest.main()
