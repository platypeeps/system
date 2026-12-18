"""The tooling stage installs the plugins and skills the roster names.

sd:14732: the roster files common.plugin and common.skill, with
<profile>.plugin and <profile>.skill, list what each machine carries,
read like every manifest (`!name` drops a common line). A gap is
MISSING and `update tooling --apply` installs it; a plugin or skill held
beyond the roster is EXTRA, a report only. No roster file of a kind: no
lines, no EXTRA. A malformed line is one DIFFERS line, nothing installed.

`claude` and `npx` are stubs on PATH that log their arguments; HOME is a
temporary folder, so nothing reaches the operator's ~/.claude.
"""

import json
import pathlib
import random
import shutil
import stat
import subprocess
import tempfile
import sys
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
sys.path.insert(0, str(FOLDER))
import agent_roster  # noqa: E402
LIB = FOLDER.parent / "lib"
EXAMPLE = FOLDER.parent / "local-statusline" / "claude-hud.config.example.json"

STUB = r"""#!/bin/sh
echo "$(basename "$0") $*" >> "$CALL_LOG"
case "$(basename "$0") $*" in *"$FAIL_ON"*) [ -n "$FAIL_ON" ] && exit 1 ;; esac
exit 0
"""

HUD = "claude plugin install -s user claude-hud@claude-hud"
NPX = "npx -y skills@1.11.0 add"


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class ToolingRosterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.config_root = fixture_config.copy_config(base)
        self.profiles = self.config_root / "machine-setup/profiles"
        self.repo = base / "repo"
        self.folder = self.repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, self.repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        write_exec(self.repo / "local-statusline/statusline.sh", "#!/bin/sh\nexit 0\n")
        shutil.copy(EXAMPLE, self.repo / "local-statusline" / EXAMPLE.name)
        self.home = base / "home"
        self.claude_dir = self.home / ".claude"
        self.claude_dir.mkdir(parents=True)
        (self.claude_dir / "settings.json").write_text("{}\n")
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.log = base / "calls.log"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "claude", STUB)
        write_exec(self.stubs / "npx", STUB)
        fixture_config.seal(self, self.stubs)
        # claude-hud is on every roster; held here so it stays out of the calls.
        self.hold_plugin("claude-hud", "claude-hud")

    def run_tooling(self, *flags, fail_on="", rc=0):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "CALL_LOG": str(self.log),
            "FAIL_ON": fail_on,
        }
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "tooling", *flags],
                                env=env, capture_output=True, text=True, cwd=self.tmp.name,
                                stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        return result.stdout

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def roster(self, name, text):
        (self.profiles / name).write_text(text)

    def hold_plugin(self, plugin, market):
        (self.claude_dir / f"plugins/cache/{market}/{plugin}/1.0.0").mkdir(parents=True, exist_ok=True)
        (self.claude_dir / f"plugins/marketplaces/{market}").mkdir(parents=True, exist_ok=True)

    def hold_skills(self, **sources):
        lock = self.home / ".agents/.skill-lock.json"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"version": 3, "skills": {k: {"source": v} for k, v in sources.items()}}))
        for skill in sources:
            folder = self.home / ".agents/skills" / skill
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "SKILL.md").write_text("---\nname: x\n---\n")

    def test_a_missing_plugin_is_named_and_apply_installs_it(self):
        self.roster("common.plugin", "# the roster\nalpha@example-market example-owner/example-market\n"
                    "beta@example-market example-owner/example-market\n")

        dry = self.run_tooling()
        self.assertIn("MISSING plugin alpha@example-market", dry)
        self.assertIn("MISSING plugin beta@example-market", dry)
        self.assertEqual(self.calls(), [])

        self.run_tooling("--apply")
        # One marketplace add serves both plugins.
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user alpha@example-market",
            "claude plugin install -s user beta@example-market",
        ])

    def test_a_held_plugin_is_ok_and_runs_nothing(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.hold_plugin("alpha", "example-market")

        out = self.run_tooling("--apply")

        self.assertIn("ok      plugin alpha@example-market", out)
        self.assertIn("ok      plugin claude-hud@claude-hud", out)
        self.assertNotIn("MISSING plugin", out)
        self.assertEqual(self.calls(), [])

    def test_a_known_marketplace_is_not_added_again(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        (self.claude_dir / "plugins/marketplaces/example-market").mkdir(parents=True)

        self.run_tooling("--apply")

        self.assertEqual(self.calls(), ["claude plugin install -s user alpha@example-market"])

    def test_a_plugin_beyond_the_roster_is_extra_and_stays(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.hold_plugin("alpha", "example-market")
        self.hold_plugin("stray", "other-market")
        self.hold_plugin("claude-mem", "example-mem")

        out = self.run_tooling("--apply")

        self.assertIn("EXTRA   plugin stray@other-market: no roster line names it", out)
        self.assertIn("EXTRA   plugin claude-mem@example-mem", out)
        self.assertNotIn("EXTRA   plugin claude-hud", out)
        self.assertNotIn("EXTRA   plugin alpha", out)
        self.assertEqual(self.calls(), [])
        self.assertTrue((self.claude_dir / "plugins/cache/other-market/stray/1.0.0").is_dir())

    def test_claude_mem_is_named_where_the_profile_opts_in(self):
        self.roster("common.plugin", "")
        self.roster("personal.optional", "claude-mem\n")
        self.hold_plugin("claude-mem", "example-mem")

        out = self.run_tooling()

        self.assertNotIn("EXTRA", out)

    def test_a_drop_line_takes_a_common_line_off_this_profile(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n"
                    "beta@example-market example-owner/example-market\n")
        self.roster("personal.plugin", "!alpha@example-market\n")
        self.roster("common.skill", "one-skill example-owner/skills-one\ntwo-skill example-owner/skills-two\n")
        self.roster("personal.skill", "!one-skill\n")

        out = self.run_tooling("--apply")

        self.assertNotIn("alpha@example-market", out)
        self.assertNotIn("one-skill", out)
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user beta@example-market",
            f"{NPX} example-owner/skills-two -g -y -s two-skill",
        ])

    def test_no_roster_file_means_no_lines_and_no_change(self):
        self.hold_plugin("stray", "other-market")
        self.hold_skills(held="example-owner/held")

        out = self.run_tooling("--apply")

        self.assertNotIn("EXTRA", out)
        self.assertNotIn("skill", out)
        self.assertEqual(self.calls(), [])

    def test_claude_hud_stays_on_every_machine_without_a_roster(self):
        shutil.rmtree(self.claude_dir / "plugins")

        out = self.run_tooling("--apply")

        self.assertIn("MISSING plugin claude-hud@claude-hud", out)
        self.assertEqual(self.calls(), ["claude plugin marketplace add jarrodwatts/claude-hud", HUD])

    def test_a_malformed_line_is_one_differs_line_and_installs_nothing(self):
        bad = ["alpha example-owner/example-market", "-x@m example-owner/m", "x@m -evil",
               "../up@m example-owner/m", "x@m example-owner/m surplus", "a@b@c example-owner/m",
               "café@m example-owner/m"]
        self.roster("common.plugin", "\n".join(bad) + "\ngood@example-market example-owner/example-market\n")
        self.roster("common.skill", "../up example-owner/s\nlone-skill\n")

        out = self.run_tooling("--apply", rc=0)

        self.assertEqual(out.count("DIFFERS plugin roster line"), len(bad), out)
        self.assertEqual(out.count("DIFFERS skill roster line"), 2, out)
        self.assertIn("is malformed; want '<plugin>@<marketplace> <source>'", out)
        self.assertIn("caf\\xe9@m", out)
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user good@example-market",
        ])

    def test_two_sources_for_one_marketplace_install_nothing_from_it(self):
        self.roster("common.plugin", "alpha@example-market example-owner/one\n"
                    "beta@example-market example-owner/two\n")

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS plugin alpha@example-market: roster lines name two sources", out)
        self.assertIn("DIFFERS plugin beta@example-market: roster lines name two sources", out)
        self.assertEqual(self.calls(), [])

    def test_a_missing_skill_is_named_and_apply_installs_it(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\n")

        dry = self.run_tooling()
        self.assertIn("MISSING skill one-skill from example-owner/skills-one", dry)
        self.assertEqual(self.calls(), [])

        self.run_tooling("--apply")
        self.assertEqual(self.calls(), [f"{NPX} example-owner/skills-one -g -y -s one-skill"])

    def test_a_held_skill_is_ok_and_one_beyond_the_roster_is_extra(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\n")
        self.hold_skills(**{"one-skill": "example-owner/skills-one", "stray-skill": "example-owner/stray"})

        out = self.run_tooling("--apply")

        self.assertIn("ok      skill one-skill", out)
        self.assertIn("EXTRA   skill stray-skill: no roster line names it", out)
        self.assertEqual(self.calls(), [])
        self.assertTrue((self.home / ".agents/skills/stray-skill/SKILL.md").is_file())

    def test_a_skill_from_another_source_or_without_its_file_is_missing(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\ntwo-skill example-owner/skills-two\n")
        self.hold_skills(**{"one-skill": "example-owner/elsewhere", "two-skill": "example-owner/skills-two"})
        (self.home / ".agents/skills/two-skill/SKILL.md").unlink()

        out = self.run_tooling()

        self.assertIn("MISSING skill one-skill from example-owner/skills-one; the lock names example-owner/elsewhere",
                      out)
        self.assertIn("MISSING skill two-skill from example-owner/skills-two", out)

    def test_an_unreadable_skill_lock_is_differs_and_installs_nothing(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\n")
        lock = self.home / ".agents/.skill-lock.json"
        lock.parent.mkdir(parents=True)
        for text in ("not json", "[1]", '{"skills": {"one-skill": "x"}}'):
            lock.write_text(text)
            out = self.run_tooling("--apply")
            self.assertIn("DIFFERS skill lock", out)
            self.assertEqual(self.calls(), [])
            self.assertEqual(lock.read_text(), text)

    def test_a_failed_marketplace_add_skips_its_install_and_the_stage_goes_on(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.roster("common.skill", "one-skill example-owner/skills-one\n")

        out = self.run_tooling("--apply", fail_on="marketplace add", rc=1)

        self.assertIn("FAILED  claude plugin marketplace add example-owner/example-market", out)
        self.assertNotIn("claude plugin install -s user alpha@example-market", self.calls())
        self.assertIn(f"{NPX} example-owner/skills-one -g -y -s one-skill", self.calls())
        self.assertIn("MISSING plugin alpha@example-market", self.run_tooling())

    def test_a_failed_skill_install_is_failed_and_missing_stays(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\n")

        out = self.run_tooling("--apply", fail_on="skills@", rc=1)

        self.assertIn("FAILED  env DISABLE_TELEMETRY=1 npx -y skills@1.11.0 add", out)
        self.assertIn("MISSING skill one-skill", self.run_tooling())

    def test_a_failed_marketplace_add_holds_every_plugin_of_that_marketplace(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n"
                    "beta@example-market example-owner/example-market\n"
                    "gamma@known-market example-owner/known-market\n")
        (self.claude_dir / "plugins/marketplaces/known-market").mkdir(parents=True)

        out = self.run_tooling("--apply", fail_on="marketplace add", rc=1)

        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user gamma@known-market",
        ])
        self.assertIn("SKIP    plugin beta@example-market not installed: marketplace example-market"
                      " was not added", out)
        self.assertEqual(out.count("FAILED  "), 1, out)

    def test_opt_in_tools_install_only_where_the_profile_opts_in(self):
        """sd:11296: claude-mem and jev install only where .optional names
        them; a roster line does not get round that."""
        self.roster("common.plugin", "claude-mem@example-mem example-owner/example-mem\n"
                    "jev@example-jev example-owner/example-jev\n")
        self.roster("common.skill", "jev example-owner/jev-skill\nclaude-mem example-owner/mem-skill\n")

        out = self.run_tooling("--apply")

        self.assertEqual(self.calls(), [])
        for line in ("SKIP    plugin claude-mem@example-mem: opt-in; .optional does not name claude-mem",
                     "SKIP    plugin jev@example-jev: opt-in; .optional does not name jev",
                     "SKIP    skill jev: opt-in; .optional does not name jev",
                     "SKIP    skill claude-mem: opt-in; .optional does not name claude-mem"):
            self.assertIn(line, out)
        self.assertNotIn("MISSING plugin claude-mem", out)

        self.roster("personal.optional", "claude-mem\n")
        self.log.unlink(missing_ok=True)
        self.run_tooling("--apply")
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-mem",
            "claude plugin install -s user claude-mem@example-mem",
            f"{NPX} example-owner/mem-skill -g -y -s claude-mem",
        ])

    def test_no_npx_skips_the_skill_install(self):
        self.roster("common.skill", "one-skill example-owner/skills-one\n")
        (self.stubs / "npx").unlink()

        out = self.run_tooling("--apply")

        self.assertIn("MISSING skill one-skill", out)
        self.assertIn("SKIP    skill one-skill not installed: no npx on PATH", out)


class RosterLineProperty(unittest.TestCase):
    """Any roster line is an entry safe for argv and a path, or one row."""

    PIECES = ["", "a", "-", "@", "/", "..", " ", "\t", "\x00", "\u00e9", "\u202e", "<b>", "'",
              "x" * 5000, "example-owner/repo", "https://example.test/r.git", "1e308", "inf", "0"]

    def test_the_example_rosters_hold_no_live_line(self):
        """README's bootstrap copies examples/ into the config folder, so a
        live sample line would install a placeholder on every new machine.
        Each sample line is a comment that parses once uncommented."""
        for kind in ("plugin", "skill"):
            text = (FOLDER / f"examples/profiles/common.{kind}").read_text()
            live = [ln for ln in (x.split("#")[0].strip() for x in text.splitlines()) if ln]
            self.assertEqual(live, [], kind)
            samples = [x[2:] for x in text.splitlines() if x.startswith("# example-")]
            entries, report = agent_roster.parse(kind, samples)
            self.assertEqual((len(entries), report), (1, []), kind)

    def test_every_line_is_a_clean_entry_or_one_differs_row(self):
        rng = random.Random(14732)
        for kind in ("plugin", "skill"):
            for _ in range(3000):
                line = "".join(rng.choice(self.PIECES) for _ in range(rng.randint(1, 6))).strip()
                if not line:
                    continue
                entries, report = agent_roster.parse(kind, [line])
                with self.subTest(kind=kind, line=line[:60]):
                    self.assertEqual(len(entries) + len(report), 1)
                    for row in report:
                        self.assertTrue(row.startswith("  DIFFERS "))
                        self.assertNotIn("\t", row)
                        self.assertLess(len(row), 200)
                        self.assertTrue(row.isascii())
                    for name, source in entries.items():
                        for part in name.split("@"):
                            self.assertRegex(part, r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
                        self.assertFalse(source.startswith("-"))
                        self.assertTrue(source.isascii() and source.isprintable() and " " not in source)


if __name__ == "__main__":
    unittest.main()
