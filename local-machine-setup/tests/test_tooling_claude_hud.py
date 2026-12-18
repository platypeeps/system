"""The tooling stage sets up the Claude Code HUD on every profile.

The HUD is three pieces: the claude-hud plugin, a statusLine in
~/.claude/settings.json that runs local-statusline, and the plugin's display
config. A machine missing any is drift, and `update tooling --apply` installs
what is missing. The config is seeded from the committed example only when
absent, and an existing one is never touched (sd:2929), except that a speed
readout switched on is switched off (sd:6069) and the effort level is
switched on (sd:13970).

The script runs from a copy of this folder under a temporary root. `claude`
is a stub on PATH that logs its arguments, and local-statusline/statusline.sh
is a stub that logs its verb, so nothing reaches the operator's ~/.claude.
"""

import json
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"
EXAMPLE = FOLDER.parent / "local-statusline" / "claude-hud.config.example.json"

CLAUDE_STUB = r"""#!/bin/sh
echo "$*" >> "$CLAUDE_LOG"
exit 0
"""

STATUSLINE_STUB = r"""#!/bin/sh
echo "$*" >> "$STATUSLINE_LOG"
exit 0
"""

MARKETPLACE_ADD = "plugin marketplace add jarrodwatts/claude-hud"
PLUGIN_INSTALL = "plugin install -s user claude-hud@claude-hud"


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class ToolingClaudeHudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        # A copy: --apply keeps its backups under the config folder (sd:6731).
        self.config_root = fixture_config.copy_config(base)
        self.repo = base / "repo"
        self.folder = self.repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, self.repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        write_exec(self.repo / "local-statusline/statusline.sh", STATUSLINE_STUB)
        shutil.copy(EXAMPLE, self.repo / "local-statusline" / EXAMPLE.name)
        self.home = base / "home"
        self.claude_dir = self.home / ".claude"
        self.claude_dir.mkdir(parents=True)
        self.settings = self.claude_dir / "settings.json"
        self.settings.write_text("{}\n")
        self.hud_config = self.claude_dir / "plugins/claude-hud/config.json"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.claude_log = base / "claude.log"
        self.statusline_log = base / "statusline.log"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "claude", CLAUDE_STUB)
        fixture_config.seal(self, self.stubs)

    def run_tooling(self, *flags):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "CLAUDE_LOG": str(self.claude_log),
            "STATUSLINE_LOG": str(self.statusline_log),
        }
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "tooling", *flags],
                                env=env, capture_output=True, text=True, cwd=self.tmp.name,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def calls(self, log):
        return log.read_text().splitlines() if log.exists() else []

    def install_plugin(self):
        (self.claude_dir / "plugins/cache/claude-hud/claude-hud/0.10.0").mkdir(parents=True)
        (self.claude_dir / "plugins/marketplaces/claude-hud").mkdir(parents=True)

    def wire_statusline(self):
        command = f"sh {self.repo}/local-statusline/statusline.sh render"
        self.settings.write_text('{"statusLine": {"type": "command", "command": "%s"}}\n' % command)

    def test_a_dry_run_names_both_missing_pieces_and_changes_nothing(self):
        out = self.run_tooling()

        self.assertIn("MISSING plugin claude-hud@claude-hud", out)
        self.assertIn("MISSING statusLine -> local-statusline", out)
        self.assertIn("MISSING claude-hud config", out)
        self.assertEqual(self.calls(self.claude_log), [])
        self.assertEqual(self.calls(self.statusline_log), [])
        self.assertFalse(self.hud_config.exists())

    def test_apply_installs_the_plugin_and_points_the_status_line(self):
        self.run_tooling("--apply")

        self.assertEqual(self.calls(self.claude_log), [MARKETPLACE_ADD, PLUGIN_INSTALL])
        self.assertEqual(self.calls(self.statusline_log), ["install"])

    def test_apply_seeds_the_config_from_the_example_when_absent(self):
        out = self.run_tooling("--apply")

        self.assertIn("MISSING claude-hud config", out)
        self.assertEqual(self.hud_config.read_bytes(), EXAMPLE.read_bytes())
        display = json.loads(self.hud_config.read_text())["display"]
        self.assertEqual(display["contextValue"], "both")
        self.assertEqual(display["mergeGroups"], [["context", "usage", "promptCache"]])

    def test_an_existing_config_is_kept_byte_identical(self):
        self.hud_config.parent.mkdir(parents=True)
        mine = b'{"language": "en",\n  "display": {"showDuration": false, "showEffortLevel": true}}'
        self.hud_config.write_bytes(mine)

        out = self.run_tooling("--apply")

        self.assertIn("ok      claude-hud config", out)
        self.assertEqual(self.hud_config.read_bytes(), mine)

    def test_the_speed_readout_is_switched_off_and_nothing_else_moves(self):
        self.hud_config.parent.mkdir(parents=True)
        self.hud_config.write_text('{"language": "en", "display": {"showSpeed": true, "showDuration": false,'
                                   ' "showEffortLevel": true}}\n')

        dry = self.run_tooling()
        self.assertIn("DIFFERS claude-hud showSpeed on", dry)
        self.assertTrue(json.loads(self.hud_config.read_text())["display"]["showSpeed"])

        self.run_tooling("--apply")
        config = json.loads(self.hud_config.read_text())
        self.assertEqual(config, {"language": "en", "display": {"showSpeed": False, "showDuration": False,
                                                                "showEffortLevel": True}})
        self.assertNotIn("showSpeed", self.run_tooling())

    def test_the_effort_level_is_switched_on_and_nothing_else_moves(self):
        """REGRESSION (sd:13970): the model's effort level showed on one
        machine only; the plugin's default is off. An existing config that
        lacks it or turns it off is DIFFERS, and --apply turns it on."""
        for display in ({"showDuration": False},
                        {"showEffortLevel": False, "showDuration": False}):
            self.hud_config.parent.mkdir(parents=True, exist_ok=True)
            self.hud_config.write_text(json.dumps({"language": "en", "display": display}) + "\n")

            dry = self.run_tooling()
            self.assertIn("DIFFERS claude-hud showEffortLevel off", dry)
            self.assertNotEqual(json.loads(self.hud_config.read_text())["display"].get("showEffortLevel"), True)

            self.run_tooling("--apply")
            config = json.loads(self.hud_config.read_text())
            self.assertEqual(config, {"language": "en",
                                      "display": {"showEffortLevel": True, "showDuration": False}})
            self.assertNotIn("showEffortLevel", self.run_tooling())

    def test_a_config_without_a_display_block_gets_one(self):
        self.hud_config.parent.mkdir(parents=True)
        self.hud_config.write_text('{"language": "en"}\n')

        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.hud_config.read_text()),
                         {"language": "en", "display": {"showEffortLevel": True}})

    def test_a_config_that_is_not_an_object_is_named_and_left_alone(self):
        self.hud_config.parent.mkdir(parents=True)
        for text in ("[1, 2]\n", '{"display": null}\n', "not json\n"):
            self.hud_config.write_text(text)
            out = self.run_tooling("--apply")
            self.assertIn("DIFFERS claude-hud config is not a JSON object", out)
            self.assertEqual(self.hud_config.read_text(), text)

    def test_the_example_shows_the_effort_level(self):
        self.assertIs(json.loads(EXAMPLE.read_text())["display"]["showEffortLevel"], True)

    def test_a_machine_with_every_piece_reports_ok_and_runs_nothing(self):
        self.install_plugin()
        self.wire_statusline()
        self.hud_config.parent.mkdir(parents=True)
        self.hud_config.write_text('{"display": {"showEffortLevel": true}}\n')

        out = self.run_tooling("--apply")

        self.assertIn("ok      plugin claude-hud@claude-hud", out)
        self.assertIn("ok      statusLine -> local-statusline", out)
        self.assertNotIn("MISSING claude-hud", out)
        self.assertNotIn("MISSING statusLine", out)
        self.assertEqual(self.calls(self.claude_log), [])
        self.assertEqual(self.calls(self.statusline_log), [])

    def test_a_known_marketplace_is_not_added_again(self):
        (self.claude_dir / "plugins/marketplaces/claude-hud").mkdir(parents=True)

        self.run_tooling("--apply")

        self.assertEqual(self.calls(self.claude_log), [PLUGIN_INSTALL])

    def test_a_status_line_pointing_elsewhere_is_missing(self):
        self.install_plugin()
        self.settings.write_text('{"statusLine": {"type": "command", "command": "other"}}\n')

        out = self.run_tooling()

        self.assertIn("ok      plugin claude-hud@claude-hud", out)
        self.assertIn("MISSING statusLine -> local-statusline", out)

    def test_a_machine_without_claude_is_missing_and_names_the_cask(self):
        """sd:4738: a missing claude is drift that --fail-on-drift sees, not a
        SKIP that hides it; the line names the cask to install. The HUD
        pieces wait for the binary."""
        (self.stubs / "claude").unlink()

        out = self.run_tooling("--apply")

        self.assertIn("MISSING claude (brew install --cask claude-code@latest)", out)
        self.assertNotIn("SKIP    claude", out)
        self.assertEqual(out.count("MISSING"), 1, out)
        self.assertEqual(self.calls(self.statusline_log), [])

    def test_no_settings_file_skips_the_status_line(self):
        self.install_plugin()
        self.settings.unlink()

        out = self.run_tooling("--apply")

        self.assertIn("SKIP    statusLine", out)
        self.assertEqual(self.calls(self.statusline_log), [])


if __name__ == "__main__":
    unittest.main()
