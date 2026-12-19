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
if [ "$(basename "$0")" = aws ]; then
  echo "aws AWS_PROFILE=${AWS_PROFILE:-} $*" >> "$CALL_LOG"
else
  echo "$(basename "$0") $*" >> "$CALL_LOG"
fi
echo "$(pwd -P)" >> "$CWD_LOG"
case "$(basename "$0") $*" in
  *"$FAIL_ON"*) [ -n "$FAIL_ON" ] && { echo "a first line"; echo "$FAIL_MSG" >&2; echo >&2; exit 1; } ;;
esac
exit 0
"""

HUD = "claude plugin install -s user claude-hud@claude-hud"
NPX = "npx -y skills@1.11.0 add"


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class RosterCase(unittest.TestCase):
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
        write_exec(self.stubs / "aws", STUB)
        fixture_config.seal(self, self.stubs)
        # claude-hud is on every roster; held here so it stays out of the calls.
        self.hold_plugin("claude-hud", "claude-hud")

    def run_tooling(self, *flags, fail_on="", fail_msg="", rc=0):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "CALL_LOG": str(self.log),
            "CWD_LOG": str(self.log.with_name("cwd.log")),
            "FAIL_ON": fail_on,
            "FAIL_MSG": fail_msg,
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

    def hold_aws_skills(self, *skills):
        for skill in skills:
            folder = self.home / ".agents/skills" / skill
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "SKILL.md").write_text("---\nname: x\n---\n")
            (folder / ".aws-skill-metadata").write_text('{"version": "v1"}')

    def record_plugins(self, *names, local=()):
        """Claude Code's own install record, which an uninstall edits;
        `local` holds (name, projectPath) pairs at local scope."""
        plugins = {n: [{"scope": "user", "version": "1.0.0"}] for n in names}
        for name, path in local:
            plugins.setdefault(name, []).append(
                {"scope": "local", "projectPath": str(path), "version": "1.0.0"})
        (self.claude_dir / "plugins/installed_plugins.json").write_text(json.dumps(
            {"version": 2, "plugins": plugins}))

    def cwds(self):
        path = self.log.with_name("cwd.log")
        return path.read_text().splitlines() if path.exists() else []

    def hold_skills(self, **sources):
        lock = self.home / ".agents/.skill-lock.json"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"version": 3, "skills": {k: {"source": v} for k, v in sources.items()}}))
        for skill in sources:
            folder = self.home / ".agents/skills" / skill
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "SKILL.md").write_text("---\nname: x\n---\n")

class ToolingRosterTest(RosterCase):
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
        self.assertIn("is malformed; want '<plugin>@<marketplace> <source> [local:<checkout>]'", out)
        self.assertIn("caf\\xe9@m", out)
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user good@example-market",
        ])

    def test_a_local_line_installs_at_local_scope_in_its_checkout(self):
        """sd:14804: `local:<checkout>` installs the plugin at local scope,
        run in that checkout; a user-scope install does not count for it."""
        checkout = self.home / "repos/example-repo"
        checkout.mkdir(parents=True)
        self.roster("common.plugin", "alpha@example-market example-owner/example-market"
                    f" local:{checkout}\n")
        self.record_plugins("claude-hud@claude-hud", "alpha@example-market")
        self.hold_plugin("alpha", "other-market")

        dry = self.run_tooling()
        self.assertIn(f"MISSING plugin alpha@example-market local:{checkout}", dry)
        self.assertIn(f"[dry-run] env -C {checkout} claude plugin install -s local alpha@example-market", dry)
        self.assertEqual(self.calls(), [])

        self.run_tooling("--apply")
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s local alpha@example-market",
        ])
        self.assertEqual(self.cwds()[-1], str(checkout.resolve()))

    def test_a_tilde_checkout_is_under_home_and_a_recorded_one_is_ok(self):
        checkout = self.home / "repos/example-repo"
        checkout.mkdir(parents=True)
        self.roster("common.plugin", "alpha@example-market example-owner/example-market"
                    " local:~/repos/example-repo\n"
                    "alpha@example-market example-owner/example-market\n")
        self.hold_plugin("alpha", "example-market")
        self.record_plugins("claude-hud@claude-hud", local=[("alpha@example-market", checkout.resolve())])

        out = self.run_tooling("--apply")

        self.assertIn("ok      plugin alpha@example-market local:~/repos/example-repo", out)
        self.assertIn("MISSING plugin alpha@example-market\n", out)
        self.assertEqual(self.calls(), ["claude plugin install -s user alpha@example-market"])

    def test_a_local_line_without_its_checkout_is_skipped(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market"
                    " local:~/repos/absent\n")

        out = self.run_tooling("--apply")

        self.assertIn("SKIP    plugin alpha@example-market local:~/repos/absent:"
                      " no such checkout; not installed", out)
        self.assertEqual(self.calls(), [])

    def test_a_local_word_that_is_not_a_clean_absolute_path_is_malformed(self):
        bad = ["local:relative/repo", "local:/a/../b", "local://x", "local:~other/x",
               "local:/a/./b", "local:/a/", "local:", "local:/caf\u00e9", "local:/" + "x" * 1001,
               "remote:/a"]
        for word in bad:
            with self.subTest(word=word[:40]):
                entries, report = agent_roster.parse("plugin", [f"a@m example-owner/m {word}"])
                self.assertEqual(entries, {})
                self.assertEqual(len(report), 1)
                self.assertIn("is malformed", report[0])
        for word in ("local:/", "local:~", "local:~/", "local:/a/b-c_d.e", "local:~/repos/x"):
            with self.subTest(word=word):
                entries, report = agent_roster.parse("plugin", [f"a@m example-owner/m {word}"])
                self.assertEqual((list(entries), report), ([("a@m", word)], []))
        entries, report = agent_roster.parse("skill", ["s example-owner/s local:/a"])
        self.assertEqual(entries, {})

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


class RosterRemoveAndAwsTest(RosterCase):
    """sd:14742: a `!name` line in <profile>.plugin or <profile>.skill
    removes a held entry on --apply; `aws:<profile>` is a skill source."""

    AWS_ADD = "aws AWS_PROFILE=example-profile agent-toolkit add-skill --skill-name"
    REMOVES = "a '!' line drops it; --apply removes it"

    def test_a_drop_line_removes_a_held_plugin_on_apply(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n"
                    "beta@example-market example-owner/example-market\n")
        self.roster("personal.plugin", "!alpha@example-market\n")
        self.hold_plugin("alpha", "example-market")
        self.hold_plugin("beta", "example-market")

        dry = self.run_tooling()
        self.assertEqual(dry.count("alpha@example-market"), 2, dry)
        self.assertIn(f"EXTRA   plugin alpha@example-market: {self.REMOVES}", dry)
        self.assertEqual(self.calls(), [])

        self.run_tooling("--apply")
        self.assertEqual(self.calls(), ["claude plugin uninstall -s user alpha@example-market"])

    def test_a_drop_line_removes_cli_and_aws_skills_but_never_an_own_skill(self):
        self.roster("common.skill", "kept-skill example-owner/kept\n")
        self.roster("personal.skill", "!one-skill\n!aws-one\n!own-skill\n!absent-skill\n")
        self.hold_skills(**{"kept-skill": "example-owner/kept", "one-skill": "example-owner/one"})
        self.hold_aws_skills("aws-one")
        own = self.home / ".agents/skills/own-skill"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("own\n")

        out = self.run_tooling("--apply")

        self.assertIn(f"EXTRA   skill one-skill: {self.REMOVES}", out)
        self.assertIn(f"EXTRA   skill aws-one: {self.REMOVES}", out)
        self.assertNotIn("own-skill", out)
        self.assertNotIn("absent-skill", out)
        self.assertEqual(self.calls(), [
            "npx -y skills@1.11.0 remove -g -y one-skill",
            "aws AWS_PROFILE= agent-toolkit remove-skill --skill-name aws-one --no-cli-pager",
        ])
        self.assertTrue((own / "SKILL.md").is_file())

    def test_claude_hud_and_an_opted_in_claude_mem_are_never_removed(self):
        self.roster("personal.plugin", "!claude-hud@claude-hud\n!claude-mem@example-mem\n")
        self.roster("personal.optional", "claude-mem\n")
        self.hold_plugin("claude-mem", "example-mem")

        out = self.run_tooling("--apply")

        self.assertNotIn("EXTRA", out)
        self.assertEqual(self.calls(), [])

    def test_a_failed_uninstall_leaves_extra_and_the_next_run_retries(self):
        self.roster("personal.plugin", "!stray@other-market\n")
        self.hold_plugin("stray", "other-market")

        out = self.run_tooling("--apply", fail_on="plugin uninstall", rc=1)

        self.assertIn("FAILED  claude plugin uninstall -s user stray@other-market", out)
        self.assertIn(f"EXTRA   plugin stray@other-market: {self.REMOVES}", self.run_tooling())

    def test_a_plugin_is_held_when_claude_records_it_not_by_its_cache_alone(self):
        """An uninstall edits installed_plugins.json and may leave the cache;
        the cache alone would read it held and uninstall it every night."""
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.roster("personal.plugin", "!stray@other-market\n")
        self.hold_plugin("alpha", "example-market")
        self.hold_plugin("stray", "other-market")
        self.record_plugins("claude-hud@claude-hud")

        out = self.run_tooling("--apply")

        self.assertIn("MISSING plugin alpha@example-market", out)
        self.assertNotIn("stray", out)
        self.assertEqual(self.calls(), ["claude plugin install -s user alpha@example-market"])

    def test_a_rejected_plugin_override_never_removes_the_held_plugin(self):
        """A `!` line with an override the roster rejects (a second source
        for one marketplace, a malformed line) still names the plugin: it is
        DIFFERS, not EXTRA, and stays installed."""
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n"
                    "beta@example-market example-owner/example-market\n"
                    "gamma@other-market example-owner/other-market\n")
        self.roster("personal.plugin", "!alpha@example-market\nalpha@example-market example-owner/moved\n"
                    "!gamma@other-market\ngamma@other-market\n")
        for plugin, market in (("alpha", "example-market"), ("beta", "example-market"),
                               ("gamma", "other-market")):
            self.hold_plugin(plugin, market)

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS plugin alpha@example-market: roster lines name two sources", out)
        self.assertIn("DIFFERS plugin roster line 'gamma@other-market' is malformed", out)
        self.assertNotIn("EXTRA", out)
        self.assertEqual(self.calls(), [])

    def test_a_rejected_skill_override_never_removes_the_held_skill(self):
        self.roster("common.skill", "one-skill example-owner/one\ntwo-skill example-owner/two\n"
                    "three-skill example-owner/three\n")
        self.roster("personal.skill", "!one-skill\none-skill aws:default\n!two-skill\ntwo-skill\n"
                    "!three-skill\nthree-skill example-owner/a\nthree-skill example-owner/b\n")
        self.hold_skills(**{"one-skill": "example-owner/one", "two-skill": "example-owner/two",
                            "three-skill": "example-owner/three"})

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS skill one-skill: profile default is refused", out)
        self.assertIn("DIFFERS skill roster line 'two-skill' is malformed", out)
        self.assertIn("DIFFERS skill three-skill: roster lines name two sources", out)
        self.assertNotIn("EXTRA", out)
        self.assertEqual(self.calls(), [])

    def test_an_opted_in_claude_mem_skill_is_never_removed(self):
        self.roster("personal.skill", "!claude-mem\n")
        self.roster("personal.optional", "claude-mem\n")
        self.hold_skills(**{"claude-mem": "example-owner/mem-skill"})

        out = self.run_tooling("--apply")

        self.assertNotIn("EXTRA", out)
        self.assertEqual(self.calls(), [])

    def test_a_recorded_plugin_without_its_cache_is_missing(self):
        """A stale record must not hide a plugin whose files are gone."""
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.roster("personal.plugin", "!stray@other-market\n")
        self.record_plugins("claude-hud@claude-hud", "alpha@example-market", "stray@other-market")
        # claude-hud's cache is gone; alpha and stray never had one.
        shutil.rmtree(self.claude_dir / "plugins/cache/claude-hud")

        out = self.run_tooling("--apply")

        self.assertIn("MISSING plugin claude-hud@claude-hud", out)
        self.assertIn("MISSING plugin alpha@example-market", out)
        self.assertNotIn("stray", out)
        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user alpha@example-market",
            HUD,
        ])

    def test_an_unreadable_install_record_is_differs_and_runs_nothing(self):
        self.roster("common.plugin", "alpha@example-market example-owner/example-market\n")
        self.roster("personal.plugin", "!stray@other-market\n")
        self.hold_plugin("stray", "other-market")
        record = self.claude_dir / "plugins/installed_plugins.json"
        for text in ("not json", "[1]", '{"plugins": {"stray@other-market": "x"}}'):
            record.write_text(text)
            out = self.run_tooling("--apply")
            self.assertIn("DIFFERS plugin record ~/.claude/plugins/installed_plugins.json", out)
            self.assertEqual(self.calls(), [])

    def test_an_aws_skill_is_missing_until_its_metadata_and_apply_adds_it(self):
        self.roster("common.skill", "aws-one aws:example-profile\n")

        dry = self.run_tooling()
        self.assertIn("MISSING skill aws-one from aws:example-profile", dry)
        self.assertEqual(self.calls(), [])

        self.run_tooling("--apply")
        self.assertEqual(self.calls(), [f"{self.AWS_ADD} aws-one --no-cli-pager"])

        self.log.unlink()
        self.hold_aws_skills("aws-one")
        out = self.run_tooling("--apply")
        self.assertIn("ok      skill aws-one", out)
        self.assertEqual(self.calls(), [])

    def test_an_aws_add_refused_for_sign_in_keeps_missing_with_the_cli_line(self):
        self.roster("common.skill", "aws-one aws:example-profile\n")

        out = self.run_tooling("--apply", fail_on="add-skill",
                               fail_msg="Unable to locate credentials <b>\x1b[31m", rc=1)

        self.assertIn("FAILED  env AWS_PROFILE=example-profile aws agent-toolkit add-skill", out)
        self.assertIn("MISSING skill aws-one: Unable to locate credentials <b>[31m", out)
        self.assertNotIn("\x1b", out)
        self.assertIn("MISSING skill aws-one from aws:example-profile", self.run_tooling())

    def test_an_aws_line_naming_default_or_an_admin_profile_installs_nothing(self):
        self.roster("common.skill", "a-skill aws:default\nb-skill aws:admin-example\nc-skill aws:\n"
                    "d-skill aws:-x\n")

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS skill a-skill: profile default is refused; not installed", out)
        self.assertIn("DIFFERS skill b-skill: profile admin-example is refused; not installed", out)
        self.assertEqual(out.count("DIFFERS skill roster line"), 2, out)
        self.assertEqual(self.calls(), [])

    def test_an_aws_skill_no_line_names_is_extra(self):
        self.roster("common.skill", "aws-one aws:example-profile\n")
        self.hold_aws_skills("aws-one", "aws-two")

        out = self.run_tooling("--apply")

        self.assertIn("ok      skill aws-one", out)
        self.assertIn("EXTRA   skill aws-two: no roster line names it", out)
        self.assertEqual(self.calls(), [])

    def test_no_aws_on_path_skips_the_add(self):
        self.roster("common.skill", "aws-one aws:example-profile\n")
        (self.stubs / "aws").unlink()

        out = self.run_tooling("--apply")

        self.assertIn("SKIP    skill aws-one not installed: no aws on PATH", out)

    def test_a_roster_file_may_link_to_another_profiles_file(self):
        self.roster("other.plugin", "alpha@example-market example-owner/example-market\n!stray@other-market\n")
        (self.profiles / "personal.plugin").symlink_to("other.plugin")
        self.hold_plugin("stray", "other-market")

        self.run_tooling("--apply")

        self.assertEqual(self.calls(), [
            "claude plugin marketplace add example-owner/example-market",
            "claude plugin install -s user alpha@example-market",
            "claude plugin uninstall -s user stray@other-market",
        ])


class RosterLineProperty(unittest.TestCase):
    """Any roster line is an entry safe for argv and a path, or one row."""

    PIECES = ["", "a", "-", "@", "/", "..", " ", "\t", "\x00", "\u00e9", "\u202e", "<b>", "'",
              "x" * 5000, "example-owner/repo", "https://example.test/r.git", "1e308", "inf", "0",
              "aws:", "default", "admin-", "\n"]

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
                    for (name, where), source in entries.items():
                        if where:
                            self.assertTrue(agent_roster.local_ok(where))
                            self.assertNotIn("..", where.split("/"))
                        for part in name.split("@"):
                            self.assertRegex(part, r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
                        self.assertFalse(source.startswith("-"))
                        self.assertTrue(source.isascii() and source.isprintable() and " " not in source)
                        if source.startswith("aws:"):
                            self.assertRegex(source[4:], r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
                            self.assertNotRegex(source[4:], r"\A(default|admin-.*)\Z")

    def test_an_extra_line_is_one_safe_row_and_removes_only_a_clean_dropped_name(self):
        rng = random.Random(14742)
        for _ in range(3000):
            name = "".join(rng.choice(self.PIECES) for _ in range(rng.randint(1, 4)))
            for kind in ("plugin", "skill"):
                for drops in (set(), {name}, {name.split()[0] if name.split() else ""}):
                    line, remove = agent_roster.extra_line(kind, name, drops)
                    with self.subTest(kind=kind, name=name[:60]):
                        self.assertTrue(line.startswith(f"  EXTRA   {kind} "))
                        self.assertTrue(line.isascii() and line.isprintable())
                        self.assertLess(len(line), 300)
                        self.assertEqual(remove, name in drops and all(
                            agent_roster.NAME.match(p) for p in name.split("@")))


if __name__ == "__main__":
    unittest.main()
