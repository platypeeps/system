"""capture copies files into the config checkout only past a credential scan.

Lane review of sd:11269: the dotfiles stage installs every command a
profile's `.local/bin/` folder carries, and capture copied each live copy
back, so a wrapper given an inline basic-auth URL reached the config
checkout with the scan reporting nothing. Capture keeps to the DOTFILES
allowlist, and the scan refuses a URL that carries a password, in a
dotfile and in an agent plist alike. Every value is synthetic.
"""

import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent

TRACKED_COMMAND = '#!/bin/sh\ncurl -T "$1" https://files.example.test/drop/\n'
LEAKY_COMMAND = '#!/bin/sh\ncurl -T "$1" https://fixture-user:fixture-pass@files.example.test/drop/\n'
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>Label</key><string>{label}</string>
<key>ProgramArguments</key><array>
<string>/usr/bin/curl</string><string>{url}</string>
</array></dict></plist>
"""


def write_stub(stubs, name, body):
    path = stubs / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class CaptureCredentialTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.folder = base / "repo/local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(FOLDER.parent / "lib", self.folder.parent / "lib",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        fixture_config.copy_cron_jobs(self.folder.parent)
        self.config_root = fixture_config.copy_capture_config(base)
        self.dotfiles = self.config_root / "machine-setup/dotfiles"
        self.agents = self.config_root / "machine-setup/launchagents"
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.stubs = base / "stubs"
        self.stubs.mkdir()
        write_stub(self.stubs, "brew", "exit 0\n")
        write_stub(self.stubs, "git", "exit 1\n")
        write_stub(self.stubs, "defaults", "exit 1\n")
        write_stub(self.stubs, "sudo", "exit 1\n")
        write_stub(self.stubs, "launchctl", "exit 0\n")
        fixture_config.seal(self, self.stubs)

    def capture(self):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "SYSTEM_TOOLS_LABEL_PREFIX": "test.example",
            **fixture_config.env(self.config_root),
        }
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "capture", "--apply"], env=env,
                                capture_output=True, text=True, cwd=self.tmp.name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def live(self, name, text):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def config_text(self):
        """Every file under the config root, path and text, to spot a leak."""
        return "".join(f"{p}\n{p.read_text(errors='replace')}" for p in sorted(self.config_root.rglob("*"))
                       if p.is_file())

    def test_a_managed_command_is_not_captured_back(self):
        tracked = self.dotfiles / "common/.local/bin/upload"
        tracked.parent.mkdir(parents=True)
        tracked.write_text(TRACKED_COMMAND)
        self.live(".local/bin/upload", LEAKY_COMMAND)
        out = self.capture()
        self.assertNotIn("fixture-pass", self.config_text())
        self.assertEqual(tracked.read_text(), TRACKED_COMMAND)
        self.assertIn("skip    .local/bin/upload", out)

    def test_a_dotfile_with_an_inline_url_password_is_refused(self):
        self.live(".gitconfig", '[url "https://fixture-user:fixture-pass@git.example.test/"]\n'
                                '\tinsteadOf = https://git.example.test/\n')
        out = self.capture()
        self.assertIn("REFUSED .gitconfig", out)
        self.assertNotIn("fixture-pass", self.config_text())

    def test_a_url_user_without_a_password_is_captured(self):
        text = '[url "ssh://git@git.example.test/"]\n\tinsteadOf = https://git.example.test/\n'
        self.live(".gitconfig", text)
        out = self.capture()
        self.assertIn("capture .gitconfig", out)
        self.assertEqual((self.dotfiles / "personal/.gitconfig").read_text(), text)

    def test_an_agent_with_an_inline_url_password_is_refused(self):
        label = "test.example.upload"
        self.live(f"Library/LaunchAgents/{label}.plist",
                  PLIST.format(label=label, url="https://fixture-user:fixture-pass@files.example.test/"))
        out = self.capture()
        self.assertIn(f"REFUSED {label}", out)
        self.assertNotIn("fixture-pass", self.config_text())


if __name__ == "__main__":
    unittest.main()
