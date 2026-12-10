"""The tooling stage silences rtk's false "No hook installed" warning.

rtk warns unless the Claude hook is its own bare `rtk hook claude`; the
baseline guards it off in builders (sd:9714), so rtk reads it as missing.
The operator ruled (sd:13212): set `[hooks] suppress_hook_warning = true`
in rtk's config on every machine, and never run `rtk init -g` for it,
which would add a second, unguarded hook.

rtk is a stub on PATH: `rtk config` prints the config path the way rtk
1.3.0 does, and every call is logged.
"""

import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"
SETTINGS = FOLDER / "claude_settings.py"

RTK = r"""#!/bin/sh
echo "rtk $*" >> "$RTK_LOG"
[ "$1" = config ] && printf 'Config: %s\n\n[tracking]\nenabled = true\n' "$RTK_TOML"
exit 0
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class ToolingRtkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        repo = base / "repo"
        self.folder = repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.config_root = fixture_config.copy_config(base)
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "settings.json").write_text(
            '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",'
            ' "command": "[ -n \\"$SD_BUILD_RUN\\" ] || rtk hook claude"}]}]}}\n')
        gemini = self.home / ".gemini/hooks"
        gemini.mkdir(parents=True)
        (gemini / "rtk-hook-gemini.sh").write_text("")
        # A space in the path, as in macOS's Application Support.
        self.toml = self.home / "Library/Application Support/rtk/config.toml"
        self.log = base / "rtk.log"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "rtk", RTK)
        write_exec(self.stubs / "brew", "#!/bin/sh\nexit 0\n")
        write_exec(self.stubs / "sudo", "#!/bin/sh\nexit 1\n")
        fixture_config.seal(self, self.stubs)

    def tooling(self, *flags):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:{pathlib.Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "RTK_LOG": str(self.log),
            "RTK_TOML": str(self.toml),
        }
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "tooling", *flags],
                                env=env, capture_output=True, text=True, cwd=self.tmp.name,
                                stdin=subprocess.DEVNULL, timeout=120)
        return result.stdout + result.stderr

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_apply_writes_the_setting_and_runs_no_rtk_init(self):
        out = self.tooling("--apply")
        self.assertIn("  MISSING rtk [hooks] suppress_hook_warning", out)
        self.assertEqual(self.toml.read_text(), "[hooks]\nsuppress_hook_warning = true\n")
        self.assertEqual([c for c in self.calls() if c.startswith("rtk init")], [])
        again = self.tooling("--apply")
        self.assertIn("  ok      rtk [hooks] suppress_hook_warning", again)

    def test_a_false_setting_is_turned_on_and_the_rest_kept(self):
        self.toml.parent.mkdir(parents=True)
        self.toml.write_text("[tracking]\nenabled = true\n\n[hooks]\nexclude_commands = []\n"
                             "suppress_hook_warning = false\nwrap_fish_scripts = false\n")
        out = self.tooling("--apply")
        self.assertIn("  STALE   rtk [hooks] suppress_hook_warning", out)
        self.assertEqual(self.toml.read_text(),
                         "[tracking]\nenabled = true\n\n[hooks]\nexclude_commands = []\n"
                         "suppress_hook_warning = true\nwrap_fish_scripts = false\n")

    def test_a_dry_run_writes_nothing(self):
        out = self.tooling()
        self.assertIn("  MISSING rtk [hooks] suppress_hook_warning", out)
        self.assertFalse(self.toml.exists())


class RtkMergeTest(unittest.TestCase):
    """The merge edits only [hooks].suppress_hook_warning, or refuses."""

    def setUp(self):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import claude_settings
        self.cs = claude_settings

    def test_gaps(self):
        self.assertEqual(self.cs.rtk_gap(""), "MISSING")
        self.assertEqual(self.cs.rtk_gap("[hooks]\nsuppress_hook_warning = false\n"), "STALE")
        self.assertEqual(self.cs.rtk_gap("[hooks]\nsuppress_hook_warning = true\n"), "")
        self.assertTrue(self.cs.rtk_gap("[hooks\n").startswith("DIFFERS"))
        self.assertTrue(self.cs.rtk_gap("hooks = 1\n").startswith("DIFFERS"))

    def test_merge_keeps_every_other_line(self):
        for text, want in (
                ("", "[hooks]\nsuppress_hook_warning = true\n"),
                ("[display]\nemoji = true", "[display]\nemoji = true\n\n[hooks]\nsuppress_hook_warning = true\n"),
                ("# ünïcode\n[hooks]", "# ünïcode\n[hooks]\nsuppress_hook_warning = true\n"),
                ("[hooks] # rtk\nexclude_commands = []\n[x]\n",
                 "[hooks] # rtk\nsuppress_hook_warning = true\nexclude_commands = []\n[x]\n"),
                ("[hooks]\n  suppress_hook_warning   =   false # off\n",
                 "[hooks]\nsuppress_hook_warning = true\n")):
            with self.subTest(text=text):
                self.assertEqual(self.cs.rtk_merge(text), want)
                self.assertEqual(self.cs.rtk_gap(want), "")

    def test_a_merge_that_would_change_more_refuses(self):
        # A root dotted key: a [hooks] table beside it would not parse.
        for text in ('hooks.suppress_hook_warning = false\n',
                     'x = """\n[hooks]\n"""\n'):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                self.cs.rtk_merge(text)


if __name__ == "__main__":
    unittest.main()
