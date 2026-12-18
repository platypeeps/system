"""The tooling stage merges the settings baseline into Claude Code and opencode.

It adds missing entries only, keeps the operator's own, backs the file up
first, does nothing on a dry run, and a second run changes nothing. The
stage runs from a copy of this folder against a synthetic home.
"""

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
import unittest.mock

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"
EXAMPLE = FOLDER.parent / "local-statusline" / "claude-hud.config.example.json"
OPERATOR = {"permissions": {"deny": ["Bash(aws iam:*)", "Read(~/.ssh/**)"]},
            "attribution": {"commit": "mine"},
            "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "own"}]}]}}


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class SyntheticHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        self.repo = base / "repo"
        self.folder = self.repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, self.repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        write_exec(self.repo / "local-statusline/statusline.sh", "#!/bin/sh\nexit 0\n")
        shutil.copy(EXAMPLE, self.repo / "local-statusline" / EXAMPLE.name)
        self.home = base / "home"
        self.claude = self.home / ".claude"
        (self.claude / "plugins/cache/claude-hud/claude-hud/0.10.0").mkdir(parents=True)
        self.settings = self.claude / "settings.json"
        self.settings.write_text(json.dumps(OPERATOR) + "\n")
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.stubs = base / "stubs"
        write_exec(self.stubs / "claude", "#!/bin/sh\nexit 0\n")
        fixture_config.seal(self, self.stubs)
        self.cwd = tmp.name
        # A copy: --apply keeps its backups under the config folder (sd:6731).
        self.config_root = fixture_config.copy_config(base)
        self.backup_dir = self.config_root / "machine-setup/backups"

    def run_tooling(self, *flags, stage="tooling"):
        env = {"HOME": str(self.home), "MACHINE_SETUP_STATE": str(self.state),
               "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
               **fixture_config.env(self.config_root), "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX}
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", stage, *flags],
                                env=env, capture_output=True, text=True, cwd=self.cwd,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout



class ClaudeSettingsBaseline(SyntheticHome):
    def backups(self):
        return sorted(p for p in self.backup_dir.glob("*/settings.json.*")
                      if "CLAUDE_MEM" not in p.read_text())

    def test_a_dry_run_names_each_missing_entry_and_writes_nothing(self):
        out = self.run_tooling()

        self.assertIn("MISSING settings.json permissions.deny Read(//**/.env)", out)
        self.assertIn("MISSING settings.json attribution.pr", out)
        self.assertIn("MISSING settings.json includeCoAuthoredBy", out)
        self.assertIn("MISSING settings.json hooks.SessionStart sd today 2>/dev/null | head -40", out)
        self.assertNotIn("permissions.deny Read(~/.ssh/**)", out)
        self.assertEqual(json.loads(self.settings.read_text()), OPERATOR)
        self.assertEqual(self.backups(), [])

    def test_apply_adds_the_baseline_and_keeps_the_operators_entries(self):
        self.run_tooling("--apply")

        merged = json.loads(self.settings.read_text())
        deny = merged["permissions"]["deny"]
        self.assertEqual(deny[:2], OPERATOR["permissions"]["deny"])
        self.assertIn("Read(~/.aws/credentials)", deny)
        self.assertEqual(deny.count("Read(~/.ssh/**)"), 1)
        self.assertEqual(merged["attribution"], {"commit": "mine", "pr": ""})
        self.assertIs(merged["includeCoAuthoredBy"], False)
        groups = merged["hooks"]["SessionStart"]
        self.assertEqual(groups[0], OPERATOR["hooks"]["SessionStart"][0])
        self.assertEqual(groups[1], {"hooks": [{"type": "command", "command": "sd today 2>/dev/null | head -40"}]})
        [backup] = self.backups()
        self.assertEqual(json.loads(backup.read_text()), OPERATOR)

    def test_a_fresh_baseline_blocks_github_issues_and_claude_mem_work_state(self):
        """No GitHub issues, and the tracker holds work state (rv-local-sync)."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        deny = json.loads(self.settings.read_text())["permissions"]["deny"]
        for rule in ("Bash(gh issue create:*)", "Bash(gh issue transfer:*)",
                     "Bash(gh api *repos/*/issues --method POST*)", "Bash(gh api *repos/*/issues -X POST*)",
                     "mcp__github__sub_issue_write",
                     "mcp__plugin_claude-mem_mcp-search__work_state_write",
                     "mcp__plugin_claude-mem_mcp-search__work_state_read"):
            self.assertIn(rule, deny)

    def test_a_fresh_baseline_leaves_issue_updates_to_the_pack_guard(self):
        """sd:4810: a user deny beats any project allow, so the pack's sd-issue-guard gates issue_write per repo."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        self.assertNotIn("mcp__github__issue_write", json.loads(self.settings.read_text())["permissions"]["deny"])

    def test_a_fresh_baseline_runs_the_checkout_guard_before_writes(self):
        """sd:6001: agents do not write in the system and pack checkouts."""
        guard = self.folder / "checkout_guard.py"
        command = f"test ! -f {guard} || python3 {guard}"
        self.settings.write_text("{}\n")

        self.assertIn(f"MISSING settings.json hooks.PreToolUse {command}", self.run_tooling())
        self.run_tooling("--apply")

        groups = json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
        self.assertEqual(groups[0], {"matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit",
                                     "hooks": [{"type": "command", "command": command}]})
        self.assertIn("ok      settings.json baseline", self.run_tooling("--apply"))

    def test_a_fresh_baseline_runs_the_aaif_guard(self):
        """sd:13952: the read-only guard runs from this folder on every machine."""
        guard = self.folder / "aaif_guard.py"
        command = f"test ! -f {guard} || python3 {guard}"
        self.settings.write_text("{}\n")

        self.assertIn(f"MISSING settings.json hooks.PreToolUse {command}", self.run_tooling())
        self.run_tooling("--apply")

        [aaif] = [group for group in json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
                  if group["hooks"][0]["command"] == command]
        self.assertIn("mcp__github__.*", aaif["matcher"].split("|"))
        self.assertIn("Bash", aaif["matcher"].split("|"))

    def test_a_fresh_baseline_runs_the_readonly_guard(self):
        """sd:14690: agent commands against read-only targets stay reads."""
        guard = self.folder / "readonly_guard.py"
        command = f"test ! -f {guard} || python3 {guard}"
        self.settings.write_text("{}\n")

        self.assertIn(f"MISSING settings.json hooks.PreToolUse {command}", self.run_tooling())
        self.run_tooling("--apply")

        [group] = [group for group in json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
                   if group["hooks"][0]["command"] == command]
        self.assertEqual(group["matcher"], "Bash")
        self.assertIn("ok      settings.json baseline", self.run_tooling("--apply"))

    def test_the_old_home_aaif_guard_entry_is_stale_and_removed(self):
        """sd:13952: the guard left ~/.claude/hooks; its old entry would run a second copy."""
        old = {"type": "command", "command": "~/.claude/hooks/aaif-readonly-guard.py"}
        own = {"type": "command", "command": "own-guard"}
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [old]},
            {"matcher": "Read", "hooks": [own, dict(old)]}]}}) + "\n")

        self.assertIn("STALE   settings.json hooks.PreToolUse ~/.claude/hooks/aaif-readonly-guard.py",
                      self.run_tooling())
        self.run_tooling("--apply")

        groups = json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
        self.assertNotIn("aaif-readonly-guard", json.dumps(groups))
        self.assertEqual(groups[0], {"matcher": "Read", "hooks": [own]})
        self.assertIn("ok      settings.json baseline", self.run_tooling("--apply"))

    def test_the_guard_command_allows_when_its_file_is_gone(self):
        """A moved or deleted checkout must not block every tool call: exit 2 would."""
        missing = self.folder / "gone/checkout_guard.py"
        result = subprocess.run(["sh", "-c", f"test ! -f {missing} || python3 {missing}"],
                                input="{}", capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0)

    def test_the_bare_rtk_hook_is_guarded_off_in_builder_sessions(self):
        """sd:9714: rtk rewrites a Bash line after auto mode reviewed it,
        and the denial ends a headless build; builders run without it."""
        bare = {"matcher": "Bash", "hooks": [{"type": "command", "command": "rtk hook claude"}]}
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [bare]}}) + "\n")

        self.assertIn("STALE   settings.json hooks.PreToolUse rtk hook claude (unguarded)",
                      self.run_tooling())
        self.run_tooling("--apply")

        [rtk] = json.loads(self.settings.read_text())["hooks"]["PreToolUse"][:1]
        self.assertEqual(rtk["hooks"], [{"type": "command",
                                         "command": '[ -n "$SD_BUILD_RUN" ] || rtk hook claude'}])
        self.assertIn("ok      settings.json baseline", self.run_tooling("--apply"))

    def test_an_rtk_hook_by_path_or_spacing_is_guarded_too(self):
        """sd:9749: the guard matched only the exact 'rtk hook claude';
        an rtk by its path or with other spacing ran in builders."""
        for bare in ("/opt/homebrew/bin/rtk hook claude", " rtk  hook claude "):
            with self.subTest(bare=bare):
                self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": bare}]}]}}) + "\n")

                self.assertIn(f"STALE   settings.json hooks.PreToolUse {bare.strip()} (unguarded)",
                              self.run_tooling())
                self.run_tooling("--apply")

                [rtk] = json.loads(self.settings.read_text())["hooks"]["PreToolUse"][:1]
                self.assertEqual(rtk["hooks"][0]["command"],
                                 '[ -n "$SD_BUILD_RUN" ] || ' + bare.strip())
                self.assertIn("ok      settings.json baseline", self.run_tooling("--apply"))

    def test_a_compound_hook_ending_in_rtk_is_left_alone(self):
        """Review on sd:9749: shell operators read as path characters,
        so a compound hook was rewritten and then reported compliant."""
        for command in ("true&&/opt/homebrew/bin/rtk hook claude",
                        "x;/usr/local/bin/rtk hook claude", "a|/bin/rtk hook claude",
                        "$(echo x)/rtk hook claude"):
            with self.subTest(command=command):
                self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}) + "\n")

                self.assertNotIn("(unguarded)", self.run_tooling())
                self.run_tooling("--apply")

                [rtk] = json.loads(self.settings.read_text())["hooks"]["PreToolUse"][:1]
                self.assertEqual(rtk["hooks"][0]["command"], command)

    def test_the_guarded_rtk_hook_is_left_alone_and_reads_ok(self):
        guarded = '[ -n "$SD_BUILD_RUN" ] || rtk hook claude'
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": guarded}]}]}}) + "\n")
        write_exec(self.stubs / "rtk", "#!/bin/sh\necho rtk-ran \"$@\"\n")
        (self.home / ".gemini/hooks").mkdir(parents=True)
        (self.home / ".gemini/hooks/rtk-hook-gemini.sh").write_text("")

        out = self.run_tooling("--apply")

        self.assertIn("ok      rtk hook present in ~/.claude/settings.json", out)
        self.assertNotIn("rtk-ran", out)
        self.assertNotIn("rtk hook claude", out)
        self.assertEqual(json.loads(self.settings.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]["command"],
                         guarded)

    def test_the_guarded_rtk_hook_skips_rtk_only_in_a_build_run(self):
        guarded = '[ -n "$SD_BUILD_RUN" ] || echo rewritten'
        for env, out in (({"SD_BUILD_RUN": "e3cb"}, ""), ({}, "rewritten\n")):
            result = subprocess.run(["sh", "-c", guarded], env={"PATH": "/usr/bin:/bin", **env},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual((result.returncode, result.stdout), (0, out))

    def test_a_fresh_baseline_turns_off_the_background_updater(self):
        """sd:3033: Claude Code updates in the weekly upgrade only."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.settings.read_text())["env"].get("DISABLE_AUTOUPDATER"), "1")

    def test_a_fresh_baseline_keeps_sessions_going_across_an_account_switch(self):
        """sd:14315: cswap switches the account under open sessions, and Claude
        Code then stops each one to ask which account to use."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.settings.read_text())["env"].get("CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"), "1")

    def test_a_fresh_baseline_gives_sessions_their_own_uv_cache(self):
        """sd:9848: a session's uvx MCP proxy holds uv's cache lock for the
        session's life, so the nightly prune of the main cache skipped
        every night. Sessions get their own cache; the login prune cleans it."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.settings.read_text())["env"].get("UV_CACHE_DIR"),
                         str(self.home / ".cache" / "uv-claude"))

    def test_a_fresh_baseline_lets_sessions_push_the_config_repo(self):
        """sd:14038: auto mode refused the push to the config repo, so the
        operator pushed by hand. The rule names exactly that push, with its
        rtk form, and the path comes from HOME."""
        self.settings.write_text("{}\n")
        self.run_tooling("--apply")

        allow = json.loads(self.settings.read_text())["permissions"]["allow"]
        push = f"git -C {self.home}/.config/system push origin HEAD:main"
        self.assertEqual(allow, [f"Bash({push})", f"Bash(rtk {push})"])

    def test_an_operators_allow_list_keeps_its_entries(self):
        self.settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}) + "\n")
        out = self.run_tooling("--apply")

        self.assertIn("MISSING settings.json permissions.allow Bash(git -C ", out)
        allow = json.loads(self.settings.read_text())["permissions"]["allow"]
        self.assertEqual(allow[0], "Bash(ls)")
        self.assertEqual(len(allow), 3)

    def test_an_operators_updater_setting_is_left_alone(self):
        self.settings.write_text(json.dumps({"env": {"DISABLE_AUTOUPDATER": "0", "OTHER": "x"}}) + "\n")
        out = self.run_tooling("--apply")

        self.assertNotIn("env.DISABLE_AUTOUPDATER", out)
        env = json.loads(self.settings.read_text())["env"]
        self.assertEqual((env["DISABLE_AUTOUPDATER"], env["OTHER"]), ("0", "x"))

    def test_a_second_apply_changes_nothing(self):
        self.run_tooling("--apply")
        after_first = self.settings.read_bytes()

        out = self.run_tooling("--apply")

        self.assertIn("ok      settings.json baseline", out)
        self.assertNotIn("MISSING settings.json", out)
        self.assertEqual(self.settings.read_bytes(), after_first)
        self.assertEqual(len(self.backups()), 1)

    def test_invalid_json_is_reported_and_left_alone(self):
        self.settings.write_text("{not json\n")

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS settings.json is not valid JSON", out)
        self.assertEqual(self.settings.read_text(), "{not json\n")


class ClaudeMemWorkState(SyntheticHome):
    """sd:5995: sd is the one work-state store, so claude-mem's own is off."""

    def setUp(self):
        super().setUp()
        self.mem = self.home / ".claude-mem/settings.json"
        self.mem.parent.mkdir()
        self.mine = {"CLAUDE_MEM_WORKER_PORT": "37701", "CLAUDE_MEM_WORK_STATE_ENABLED": "true"}
        self.mem.write_text(json.dumps(self.mine, indent=2) + "\n")
        # sd:11296: claude-mem is opt-in; this profile names it.
        self.optional = self.config_root / "machine-setup/profiles/personal.optional"
        self.optional.write_text("# opt-in tools\nclaude-mem\n")

    def test_a_profile_that_does_not_name_it_still_turns_work_state_off(self):
        # Opt-in governs installing claude-mem; switching an installed
        # one's work state off installs nothing (sd:5995, sd:11296).
        self.optional.unlink()

        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.mem.read_text()),
                         {**self.mine, "CLAUDE_MEM_WORK_STATE_ENABLED": "false"})

    def test_a_dry_run_names_the_switch_and_writes_nothing(self):
        out = self.run_tooling()

        self.assertIn('DIFFERS {} CLAUDE_MEM_WORK_STATE_ENABLED is "true", want "false"'.format(self.mem), out)
        self.assertEqual(json.loads(self.mem.read_text()), self.mine)

    def test_apply_turns_work_state_off_and_keeps_the_other_keys(self):
        self.run_tooling("--apply")

        self.assertEqual(json.loads(self.mem.read_text()),
                         {**self.mine, "CLAUDE_MEM_WORK_STATE_ENABLED": "false"})
        self.assertEqual(len([p for p in self.backup_dir.glob("*/settings.json.*")
                              if "CLAUDE_MEM" in p.read_text()]), 1)
        self.assertIn('ok      {} CLAUDE_MEM_WORK_STATE_ENABLED = "false"'.format(self.mem), self.run_tooling())

    def test_an_unset_switch_is_missing(self):
        """claude-mem's default is on, so a file without the key is drift."""
        self.mem.write_text("{}\n")

        self.assertIn('MISSING {} CLAUDE_MEM_WORK_STATE_ENABLED = "false"'.format(self.mem), self.run_tooling())

    def test_no_claude_mem_settings_is_skipped_and_nothing_is_created(self):
        self.mem.unlink()

        out = self.run_tooling("--apply")

        self.assertIn(f"SKIP    no {self.mem} (claude-mem not set up)", out)
        self.assertFalse(self.mem.exists())


class OptionalJevLink(SyntheticHome):
    """sd:11296: the bin stage hands bin-links the profile's opt-in list."""

    def setUp(self):
        super().setUp()
        self.log = pathlib.Path(self.cwd) / "bin-links.log"
        write_exec(self.repo / "local-bin-links/bin-links.sh",
                   f'#!/bin/sh\nprintf "%s|%s\\n" "$1" "${{BIN_LINKS_OPTIONAL-unset}}" >> "{self.log}"\n')

    def test_an_empty_profile_opts_into_nothing(self):
        self.run_tooling("--apply", stage="bin")

        self.assertEqual(self.log.read_text().splitlines(), ["install|"])

    def test_the_profile_list_reaches_bin_links(self):
        (self.config_root / "machine-setup/profiles/personal.optional").write_text("jev\nclaude-mem\n")

        self.run_tooling(stage="bin")

        self.assertEqual(self.log.read_text().splitlines(), ["status|claude-mem jev"])


class JevOffUnlessOptedIn(SyntheticHome):
    """sd:11294: notify.sh runs the checkout's jev.sh with no link on PATH,
    so a profile that does not opt in switches Jev off at its own switch."""

    def setUp(self):
        super().setUp()
        write_exec(self.repo / "local-bin-links/bin-links.sh", "#!/bin/sh\nexit 0\n")
        self.switch = self.home / ".config/jev/enabled"
        self.log = pathlib.Path(self.cwd) / "jev.log"
        # jev.py's switch: `enabled` exits 3 once the file reads off.
        write_exec(self.repo / "local-jev/jev.sh",
                   f'#!/bin/sh\necho "$*" >> "{self.log}"\n'
                   f'f="{self.switch}"\n'
                   'case "$1" in\n'
                   '  enabled) [ "$(cat "$f" 2>/dev/null)" != off ] || exit 3 ;;\n'
                   '  off) mkdir -p "$(dirname "$f")"; echo off > "$f" ;;\n'
                   'esac\nexit 0\n')

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_a_profile_without_jev_switches_a_live_jev_off(self):
        out = self.run_tooling(stage="bin")
        self.assertIn("  DIFFERS jev answers on this machine, and personal.optional does not name it", out)
        self.assertFalse(self.switch.exists())

        self.run_tooling("--apply", stage="bin")
        self.assertEqual(self.switch.read_text(), "off\n")
        # Idempotent: the switch now reads off, so nothing more is written.
        out = self.run_tooling("--apply", stage="bin")
        self.assertNotIn("DIFFERS", out)
        self.assertEqual(self.calls(), ["off"])

    def test_a_shell_without_the_key_still_writes_the_off_switch(self):
        # `jev enabled` exits 3 with no TYPESAFE_API_KEY in this shell, but
        # notify.sh later runs with env.sh's key: the switch file decides.
        write_exec(self.repo / "local-jev/jev.sh",
                   f'#!/bin/sh\necho "$*" >> "{self.log}"\n'
                   f'f="{self.switch}"\n'
                   'case "$1" in\n'
                   '  enabled) exit 3 ;;\n'
                   '  off) mkdir -p "$(dirname "$f")"; echo off > "$f" ;;\n'
                   'esac\nexit 0\n')

        self.run_tooling("--apply", stage="bin")

        self.assertEqual(self.switch.read_text(), "off\n")

    def test_a_profile_that_opts_in_keeps_its_switch(self):
        (self.config_root / "machine-setup/profiles/personal.optional").write_text("jev\n")

        out = self.run_tooling("--apply", stage="bin")

        self.assertNotIn("DIFFERS", out)
        self.assertFalse(self.switch.exists())
        self.assertEqual(self.calls(), [])


OPENCODE = """{
  // providers: see https://example.test/opencode
  "$schema": "https://opencode.ai/config.json",
  "agent": {"build": {"permission": {"edit": "ask"}}},
}
"""


class OpeningBrace(unittest.TestCase):
    """CodeQL alerts 38 and 39: the old pattern backtracked exponentially on a run of `//`."""

    def test_a_long_run_of_comment_starts_without_a_brace_fails_fast(self):
        import time
        import claude_settings

        # CPU time, not the wall clock: a loaded gate's stalls are not the
        # pattern's (sd:6738).
        started = time.process_time()
        self.assertIsNone(claude_settings.OPENING_BRACE.match("//" * 5000 + "x"))
        self.assertLess(time.process_time() - started, 1.0)

    def test_time_spent_descheduled_is_not_charged_to_the_pattern(self):
        # sd:6738: a loaded gate stalls the process between instructions.
        # The stall is a sleep here; the bound is on what the pattern costs.
        import time
        from unittest import mock
        import claude_settings

        real = claude_settings.OPENING_BRACE

        class Stalled:
            def match(self, text):
                time.sleep(1.1)
                return real.match(text)

        with mock.patch.object(claude_settings, "OPENING_BRACE", Stalled()):
            self.test_a_long_run_of_comment_starts_without_a_brace_fails_fast()

    def test_comments_and_space_before_the_brace_are_kept(self):
        import claude_settings

        text = ' \n// a {\n/* b { */\n\t{"x": 1}'
        self.assertEqual(claude_settings.OPENING_BRACE.match(text).group(1), ' \n// a {\n/* b { */\n\t')


class OpencodeReadDeny(SyntheticHome):
    def setUp(self):
        super().setUp()
        write_exec(self.stubs / "opencode", "#!/bin/sh\nexit 0\n")
        self.config = self.home / ".config/opencode/opencode.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(OPENCODE)

    def backups(self):
        return sorted(self.backup_dir.glob("*/opencode.json.*"))

    def test_a_dry_run_names_each_missing_deny_and_writes_nothing(self):
        out = self.run_tooling()

        self.assertIn("MISSING opencode.json permission.read *.env", out)
        self.assertIn("MISSING opencode.json permission.read *.ssh/*", out)
        self.assertEqual(self.config.read_text(), OPENCODE)
        self.assertEqual(self.backups(), [])

    def test_apply_adds_the_denies_and_keeps_comments_and_entries(self):
        self.run_tooling("--apply")

        text = self.config.read_text()
        self.assertIn("// providers: see https://example.test/opencode", text)
        self.assertTrue(text.endswith(OPENCODE[1:]))
        self.assertIn('"*secrets/*": "deny"', text)
        self.assertIn('"*.config/gh/hosts.yml": "deny"', text)
        [backup] = self.backups()
        self.assertEqual(backup.read_text(), OPENCODE)

        out = self.run_tooling("--apply")

        self.assertIn("ok      opencode.json read denies", out)
        self.assertEqual(self.config.read_text(), text)
        self.assertEqual(len(self.backups()), 1)

    def test_an_own_permission_block_is_reported_and_left_alone(self):
        own = '{"permission": {"read": {"*.env": "ask"}}}\n'
        self.config.write_text(own)

        out = self.run_tooling("--apply")

        self.assertIn("DIFFERS opencode.json has its own permission block", out)
        self.assertEqual(self.config.read_text(), own)


class CodexHubProfile(unittest.TestCase):
    """codex-hub-merge (sd:10754): the profile, the default, nothing else of the file's."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = pathlib.Path(self.tmp.name) / "config.toml"
        self.hub_json = pathlib.Path(self.tmp.name) / "hub.json"
        self.hub_json.write_text('{"hub": "hub.example.test", "port": 8769, "address": "192.0.2.10"}')

    def merge(self, text):
        self.config.write_text(text)
        return subprocess.run([sys.executable, str(FOLDER / "claude_settings.py"), "codex-hub-merge",
                               str(self.config), str(self.hub_json)], capture_output=True, text=True)

    def test_an_other_default_and_a_non_ascii_value_are_kept_as_the_source_wants(self):
        result = self.merge('default_permissions = "workspace"\nmodel = "gpt-5 ünïcode"\n\n'
                            '[permissions.workspace.network]\nenabled = true\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["default_permissions"], "sd-hub")
        self.assertEqual(config["model"], "gpt-5 ünïcode")
        self.assertEqual(config["permissions"]["workspace"], {"network": {"enabled": True}})
        self.assertEqual(sorted(config["permissions"]), ["sd-hub", "workspace"])

    def test_an_owned_key_set_outside_its_own_table_is_replaced(self):
        # Review: `[features] network_proxy = true`, Codex's flag form, made the
        # merge refuse. Every form that sets a key the profile owns goes.
        want = {"enabled": True, "enable_socks5": True, "domains": {"192.0.2.10": "allow"}}
        for text in ("[features]\nnetwork_proxy = true\nother = true\n",
                     "features.network_proxy = true\n",
                     "features.network_proxy.enabled = false\n",
                     '[features]\n"network_proxy" = true\n',
                     "[permissions]\nsd-hub = { network = { enabled = false } }\n",
                     "permissions.sd-hub.network.enabled = false\n",
                     '[permissions."sd-hub".network]\nenabled = false\n',
                     "sandbox_workspace_write.network_access = true\n",
                     '[sandbox_workspace_write]\n"network_access" = true\nwritable_roots = []\n',
                     '\'default_permissions\' = "workspace"\n'):
            with self.subTest(text=text):
                result = self.merge(text)
                self.assertEqual(result.returncode, 0, result.stderr)
                config = tomllib.loads(self.config.read_text())
                self.assertEqual(config["default_permissions"], "sd-hub")
                self.assertEqual(config["permissions"]["sd-hub"]["network"], want)
                self.assertEqual(config["features"]["network_proxy"], {"enabled": True})
                self.assertNotIn("network_access", config.get("sandbox_workspace_write", {}))
                self.assertEqual(config["features"].get("other"), True if "other" in text else None)

    def test_a_shape_the_line_scan_cannot_rewrite_is_refused_and_left_alone(self):
        for text in ('x = """\n[permissions.sd-hub]\n"""\n',
                     "permissions = 1\n"):
            with self.subTest(text=text):
                result = self.merge(text)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("by hand", result.stderr)
                self.assertEqual(self.config.read_text(), text)


class HudMergeKeepsData(unittest.TestCase):
    """Review of sd:13970: hud-merge loses no bytes it did not write."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = pathlib.Path(self.tmp.name) / "config.json"
        self.config.write_text('{"display": {"showDuration": true}}\n')

    def test_a_file_beside_the_config_named_like_its_temporary_survives(self):
        """write() used `<path>.tmp` as its temporary: an operator's draft
        there was overwritten and renamed over the config."""
        draft = self.config.with_name("config.json.tmp")
        draft.write_text("operator draft\n")
        subprocess.run([sys.executable, str(FOLDER / "claude_settings.py"), "hud-merge",
                        str(self.config)], check=True, capture_output=True, text=True)
        self.assertEqual(draft.read_text(), "operator draft\n")
        self.assertIs(json.loads(self.config.read_text())["display"]["showEffortLevel"], True)
        self.assertEqual(sorted(p.name for p in self.config.parent.iterdir()),
                         ["config.json", "config.json.tmp"])

    def test_an_edit_made_after_the_read_is_kept_and_the_merge_refuses(self):
        """An edit saved between hud-merge's read and its replace was lost."""
        import claude_settings

        edited = '{"display": {"showDuration": false}}\n'
        real = claude_settings.hud_gaps

        def gaps_then_edit(display):
            self.config.write_text(edited)
            return real(display)

        with unittest.mock.patch.object(claude_settings, "hud_gaps", gaps_then_edit), \
                self.assertRaises(SystemExit) as stop:
            claude_settings.main(["hud-merge", str(self.config)])
        self.assertIn("changed while", str(stop.exception.code))
        self.assertEqual(self.config.read_text(), edited)
        self.assertEqual([p.name for p in self.config.parent.iterdir()], ["config.json"])


class SettingsWriteIsCompareAndSwap(unittest.TestCase):
    """Review of sd:13949: a save that lands between the merge's last
    comparison and its replace was discarded. Each boundary where the file
    system moves PATH gets a save injected just before it; the save must
    survive, whole, at PATH or in a file the refusal names."""

    EDITED = '{"display": {"showDuration": false}}\n'

    def setUp(self):
        import claude_settings

        self.mod = claude_settings
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Resolved: hud-merge writes the real path, and /var is a link.
        self.config = pathlib.Path(self.tmp.name).resolve() / "config.json"
        self.config.write_text('{"display": {"showDuration": true}}\n')

    def merge_with_save_at(self, call):
        """Run hud-merge with the operator's save made just before the
        first os.CALL that touches the config path."""
        real = getattr(os, call)
        fired = []

        def save_first(src, dst, *args, **kwargs):
            if not fired and str(self.config) in (os.fspath(src), os.fspath(dst)):
                fired.append(call)
                self.config.write_text(self.EDITED)
            return real(src, dst, *args, **kwargs)

        with unittest.mock.patch.object(os, call, save_first):
            try:
                self.mod.main(["hud-merge", str(self.config)])
                code = None
            except SystemExit as stop:
                code = stop.code
        return fired, code

    def test_a_save_just_before_the_swap_is_kept(self):
        for call in ("replace", "rename", "link"):
            with self.subTest(call=call):
                self.config.write_text('{"display": {"showDuration": true}}\n')
                for p in self.config.parent.iterdir():
                    if p != self.config:
                        p.unlink()
                fired, code = self.merge_with_save_at(call)
                if not fired:
                    continue
                self.assertIn("changed while", str(code))
                self.assertEqual(self.config.read_text(), self.EDITED)

    def test_some_boundary_fires(self):
        """The merge moves the config with one of the calls above, so the
        test above checks a real boundary."""
        fired = []
        for call in ("replace", "rename", "link"):
            self.config.write_text('{"display": {"showDuration": true}}\n')
            fired += self.merge_with_save_at(call)[0]
        self.assertTrue(fired)

    def test_a_write_into_the_displaced_file_after_the_link_is_kept(self):
        """A writer that opened the config before the rename writes into
        the file set aside; the merge names that file, never deletes it."""
        real_rename, real_link = os.rename, os.link
        aside = []

        def rename(src, dst):
            if os.fspath(src) == str(self.config):
                aside.append(os.fspath(dst))
            return real_rename(src, dst)

        def link(src, dst):
            real_link(src, dst)
            if aside and os.fspath(dst) == str(self.config):
                pathlib.Path(aside[0]).write_text(self.EDITED)

        with unittest.mock.patch.object(os, "rename", rename), \
                unittest.mock.patch.object(os, "link", link), \
                self.assertRaises(SystemExit) as stop:
            self.mod.main(["hud-merge", str(self.config)])
        self.assertIn(aside[0], str(stop.exception.code))
        self.assertEqual(pathlib.Path(aside[0]).read_text(), self.EDITED)

    def test_an_unchanged_file_is_merged_and_nothing_is_left_beside_it(self):
        self.mod.main(["hud-merge", str(self.config)])
        display = json.loads(self.config.read_text())["display"]
        self.assertEqual((display["showDuration"], display["showEffortLevel"]), (True, True))
        self.assertEqual([p.name for p in self.config.parent.iterdir()], ["config.json"])

    def test_a_new_file_gets_the_umask_mode_not_0600(self):
        target = pathlib.Path(self.tmp.name) / "rtk.toml"
        self.mod.main(["rtk-merge", str(target)])
        mask = os.umask(0)
        os.umask(mask)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o666 & ~mask)


if __name__ == "__main__":
    unittest.main()
