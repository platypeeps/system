"""The tooling stage installs and updates the herdr agent integrations.

cswap and local-herdr read agent state through herdr's hooks. A herdr
upgrade that bumps a hook version, or a new machine, left them stale or
missing (sd:11173). The stage reads `herdr integration status`: claude and
codex are installed when their CLI is on PATH; any installed integration
that is not current is reinstalled; one the machine does not use is never
installed.

The script runs from a copy of this folder under a temporary root; herdr,
claude and codex are stubs on PATH, so nothing reaches the operator's home.
The status lines are herdr 0.9.5's own wording.
"""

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

STATUS = """\
pi: not installed (/home/operator/.pi/agent/extensions/herdr-agent-state.ts)
claude: outdated (v9 < v11) (/home/operator/.claude/hooks/herdr-agent-state.sh)
codex: not installed (/home/operator/.codex/herdr-agent-state.sh)
copilot: not installed (/home/operator/.copilot/hooks/herdr-agent-state.sh)
kimi: current (v8) (/home/operator/.kimi-code/hooks/herdr-agent-state.sh)
opencode: outdated (v12 < v13) (/home/operator/.config/opencode/plugins/herdr-agent-state.js)
letta (experimental): not installed (/home/operator/.letta/hooks/herdr-agent-session.sh)
"""

HERDR_STUB = r"""#!/bin/sh
echo "$*" >> "$HERDR_LOG"
if [ "$1 $2" = "integration status" ]; then
  [ -z "$HERDR_STATUS_RC" ] || exit "$HERDR_STATUS_RC"
  cat "$HERDR_STATUS"
fi
exit 0
"""

LOG_STUB = r"""#!/bin/sh
exit 0
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class ToolingHerdrTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.config_root = fixture_config.copy_config(base)
        self.repo = base / "repo"
        self.folder = self.repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, self.repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.home = base / "home"
        # The claude-hud plugin and config in place: that block stays quiet.
        (self.home / ".claude/plugins/cache/claude-hud/claude-hud/0.10.0").mkdir(parents=True)
        (self.home / ".claude/plugins/claude-hud").mkdir(parents=True)
        (self.home / ".claude/plugins/claude-hud/config.json").write_text('{"display": {"showEffortLevel": true}}\n')
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.status = base / "status.txt"
        self.status.write_text(STATUS)
        self.herdr_log = base / "herdr.log"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "herdr", HERDR_STUB)
        write_exec(self.stubs / "claude", LOG_STUB)
        write_exec(self.stubs / "codex", LOG_STUB)
        fixture_config.seal(self, self.stubs)

    def run_tooling(self, *flags, **env_extra):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "HERDR_LOG": str(self.herdr_log),
            "HERDR_STATUS": str(self.status),
            **env_extra,
        }
        return subprocess.run([str(self.folder / "machine-setup.sh"), "update", "tooling", *flags],
                              env=env, capture_output=True, text=True, cwd=self.tmp.name,
                              stdin=subprocess.DEVNULL, timeout=120)

    def installs(self):
        lines = self.herdr_log.read_text().splitlines() if self.herdr_log.exists() else []
        return [line for line in lines if line.startswith("integration install")]

    def test_apply_installs_what_is_used_and_not_current(self):
        result = self.run_tooling("--apply")
        out = result.stdout

        self.assertEqual(sorted(self.installs()), ["integration install claude",
                                                   "integration install codex",
                                                   "integration install opencode"], out)
        self.assertIn("ok      herdr integration kimi (v8)", out)
        self.assertIn("MISSING herdr integration codex", out)
        self.assertRegex(out, r"DIFFERS herdr integration claude \(v9 < v11\);.*sessions started after")
        self.assertIn("DIFFERS herdr integration opencode (v12 < v13)", out)
        for unused in ("pi", "copilot", "letta"):
            self.assertNotIn(f"herdr integration {unused}", out)

    def test_a_dry_run_names_the_drift_and_installs_nothing(self):
        out = self.run_tooling().stdout

        self.assertEqual(self.installs(), [])
        self.assertIn("MISSING herdr integration codex", out)
        self.assertIn("[dry-run] herdr integration install claude", out)

    def test_an_agent_cli_not_on_path_gets_no_install(self):
        (self.stubs / "codex").unlink()
        self.run_tooling("--apply")

        self.assertNotIn("integration install codex", self.installs())
        self.assertIn("integration install claude", self.installs())

    def test_a_failed_status_read_is_missing_not_a_crash(self):
        result = self.run_tooling("--apply", HERDR_STATUS_RC="2")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("MISSING herdr integration status", result.stdout)
        self.assertEqual(self.installs(), [])

    def test_a_malformed_name_is_never_installed(self):
        self.status.write_text("-rf x: outdated (v1 < v2) (/x)\nclaude: current (v11) (/x)\n")
        result = self.run_tooling("--apply")

        self.assertEqual(self.installs(), [], result.stdout)
        self.assertIn("ok      herdr integration claude (v11)", result.stdout)


if __name__ == "__main__":
    unittest.main()
