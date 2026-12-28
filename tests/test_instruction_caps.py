"""Instruction caps (sd:3005): the repo AGENTS.md stays at or under 150 lines, the shared agent block at or under 200.

Byte caps (sd:13539): shared.md stays at or under 16 KB, as Antigravity
cut a longer block without a word; shared.md with claude-only.md, the
claude block, at or under 24 KB, as Claude Code cuts none. The rendered
~/.claude/CLAUDE.md adds markers, the local overlay and the machine
section to that block, so the block leaves `MACHINE_ROOM` for them
(sd:14713); the other targets leave `OTHER_ROOM` under 16 KB. Each
prompt file stays under its `FILE_LIMITS` entry, set so both fit
(sd:14783).

Shell size cap (sd:13526): a shell script stays at or under 150 lines;
the scripts already longer are grandfathered by name in `LONG_SHELL`.

AGENTS.md holds the rules and CLAUDE.md is the one line `@AGENTS.md`
(sd:11325): codex and opencode read AGENTS.md, Claude Code follows the import.

Stdlib only, so it runs in the `tests/ci-native.sh` preflight before the venv.
`python3 tests/test_instruction_caps.py` from the repository root is the whole invocation.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAPS = {"AGENTS.md": 150, "local-agent-prompt/prompt/shared.md": 200}
# Global rules the shared agent block already states; a repo copy drifts (sd:11322).
GLOBAL_COPIES = ("the one required check", "Actions CI is off")
PROMPT = ROOT / "local-agent-prompt/prompt"
BYTE_CAP = 16384
CLAUDE_BYTE_CAP = 24576
# What the hub's rendered ~/.claude/CLAUDE.md held beyond shared.md and
# claude-only.md: markers, overlay and machine section, 26208 - 14222 -
# 5356 bytes measured 2026-12-18 (sd:14783); the work satellite's was 6062
# (sd:14713). OTHER_ROOM: the same for the work satellite's opencode
# file, the largest of the other targets, 16712 - 13116 bytes (sd:14951).
MACHINE_ROOM = 6630
OTHER_ROOM = 3596
# sd:15078: the hub's ~/.claude/CLAUDE.md stays under 18000 bytes; its
# markers, overlay and machine section took 5378 bytes on 2026-12-20.
FILE_LIMITS = {"shared.md": 10340, "claude-only.md": 2280}
SHELL_CAP = 150
SHEBANG = re.compile(rb"#!(/bin/(ba)?sh|/usr/bin/env (ba)?sh)\b")
# Grandfathered scripts over SHELL_CAP (sd:13526): extract touched logic into
# a sibling Python module; drop a name once its script fits the cap.
# machine-setup's sourced parts are its old body, split by stage and verb
# (sd:13792 ruling #126894), not new shell.
LONG_SHELL = frozenset("""
lib/config.sh
local-adversarial-gate/adversarial-gate.sh
local-agent-prompt/agent-prompt.sh
local-ai-apps/ai-apps.sh
local-bin-links/bin-links.sh
local-brew-doctor/brew-doctor.sh
local-claude/claude.sh
local-config-check/config-check.sh
local-cron-jobs/cron-jobs.sh
local-cswap/cswap.sh
local-fluentbit/fluentbit.sh
local-fseventsd/fseventsd.sh
local-ha-mcp/ha-mcp.sh
local-health-check/health-check.sh
local-herdr/tests/doubles/herdr
local-jev/jev.sh
local-kev/kev.sh
local-leak-guard/leak-guard.sh
local-llama-cpp/llama-cpp.sh
local-machine-setup/machine-setup.sh
local-machine-setup/helpers/common.sh
local-machine-setup/stages/agents.sh
local-machine-setup/stages/brew.sh
local-machine-setup/stages/bulkmove.sh
local-machine-setup/stages/cron.sh
local-machine-setup/stages/macos.sh
local-machine-setup/stages/release.sh
local-machine-setup/stages/repos.sh
local-machine-setup/stages/sd.sh
local-machine-setup/stages/system.sh
local-machine-setup/stages/tmpdisk.sh
local-machine-setup/stages/tooling.sh
local-machine-setup/verbs/candidates.sh
local-machine-setup/verbs/capture.sh
local-machine-setup/verbs/doctor.sh
local-machine-setup/verbs/promote.sh
local-machine-setup/verbs/status.sh
local-machine-setup/verbs/upgrade.sh
local-maintenance/maintenance.sh
local-milvus/standalone_embed.sh
local-mirror-sync/mirror-sync.sh
local-mirror-sync/nas-full-copy.sh
local-mock-mcp/mock-mcp.sh
local-notify/notify.sh
local-opentelemetry-collector/opentelemetry-collector.sh
local-opentelemetry-demo/opentelemetry-demo.sh
local-repo-sync/repo-sync.sh
local-scan-for-secrets/scan-for-secrets.sh
local-secrets/secrets.sh
local-statusline/statusline.sh
local-telemetry/telemetry.sh
local-trellis/trellis.sh
local-weekly-digest/weekly-digest.sh
local-workspace-mcp/workspace-mcp.sh
tests/check.sh
tests/ci-native.sh
""".split())


def shell_scripts(root):
    """Tracked and untracked, not ignored, shell scripts under root."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                          "--exclude-standard"], capture_output=True, check=True).stdout
    for name in sorted(set(out.decode("utf-8", "surrogateescape").split("\0")) - {""}):
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as fh:
            head = fh.read(64)
        if name.endswith(".sh") or SHEBANG.match(head):
            yield name, path


def line_count(path):
    with path.open("rb") as fh:
        return sum(1 for _ in fh)


class InstructionCaps(unittest.TestCase):
    def test_each_instruction_file_is_within_its_cap(self):
        for name, cap in CAPS.items():
            count = len((ROOT / name).read_text(encoding="utf-8").splitlines())
            with self.subTest(file=name):
                self.assertLessEqual(count, cap, f"{name} has {count} lines; the cap is {cap}")

    def test_each_prompt_block_body_is_within_the_byte_cap(self):
        shared = (PROMPT / "shared.md").read_bytes()
        claude = shared + b"\n" + (PROMPT / "claude-only.md").read_bytes()
        for name, body, cap in (("shared.md", shared, BYTE_CAP),
                                ("shared.md + claude-only.md", claude, CLAUDE_BYTE_CAP)):
            with self.subTest(block=name):
                self.assertLessEqual(len(body), cap, f"{name} is {len(body)} bytes; the cap is {cap}")

    def test_the_rendered_files_leave_room_for_the_machine_section(self):
        shared = (PROMPT / "shared.md").read_bytes()
        body = shared + b"\n" + (PROMPT / "claude-only.md").read_bytes()
        for name, size, room, cap in (("claude", len(body), MACHINE_ROOM, CLAUDE_BYTE_CAP),
                                      ("gemini", len(shared), OTHER_ROOM, BYTE_CAP)):
            with self.subTest(target=name):
                self.assertLessEqual(size + room, cap,
                                     f"{name}: the prompt files are {size} bytes; with the"
                                     f" {room}-byte machine section the file is"
                                     f" {size + room}, over {cap}")

    def test_each_prompt_file_is_within_its_limit(self):
        for name, limit in FILE_LIMITS.items():
            size = len((PROMPT / name).read_bytes())
            with self.subTest(file=name):
                self.assertLessEqual(size, limit, f"{name} is {size} bytes; the limit is {limit}")

    def test_agents_md_copies_no_global_rule(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for phrase in GLOBAL_COPIES:
            with self.subTest(phrase=phrase):
                self.assertFalse(phrase in text, f"AGENTS.md copies a global rule: {phrase!r}")

    def test_claude_md_only_imports_agents_md(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual("@AGENTS.md\n", text, "CLAUDE.md must be the one line @AGENTS.md")


class GuardThreatModel(unittest.TestCase):
    """sd:16058: one rule file says what the shell guards must stop."""

    RULE = ROOT / ".claude/rules/shell-guards.md"

    def test_the_rule_file_loads_for_both_guards_and_states_the_scope(self):
        self.assertTrue(self.RULE.is_file(), f"no {self.RULE.relative_to(ROOT)}")
        _, head, body = self.RULE.read_text(encoding="utf-8").split("---\n", 2)
        for guard in ("readonly_guard", "checkout_guard"):
            with self.subTest(guard=guard):
                self.assertIn(f'  - "local-machine-setup/{guard}.py"\n', head)
                self.assertTrue((ROOT / f"local-machine-setup/{guard}.py").is_file())
        for phrase in ("honest mistake", "disguised", "advisory", "data loss", "leaked secret"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, body)

    def test_agents_md_lists_the_rule_file(self):
        rows = [line for line in (ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("|") and line.endswith("| `.claude/rules/shell-guards.md` |")]
        self.assertEqual(len(rows), 1, "the AGENTS.md area table must list .claude/rules/shell-guards.md once")


class ShellSizeCap(unittest.TestCase):
    def test_no_new_shell_script_exceeds_the_cap(self):
        long = {name: n for name, path in shell_scripts(ROOT)
                if (n := line_count(path)) > SHELL_CAP}
        for name in sorted(set(long) - LONG_SHELL):
            with self.subTest(file=name):
                self.fail(f"{name} has {long[name]} lines; a new shell script stays at or "
                          f"under {SHELL_CAP}: write its logic in Python (AGENTS.md convention 2)")

    def test_grandfather_list_only_shrinks(self):
        long = {name for name, path in shell_scripts(ROOT) if line_count(path) > SHELL_CAP}
        for name in sorted(LONG_SHELL - long):
            with self.subTest(file=name):
                self.fail(f"{name} is gone or fits the cap; drop it from LONG_SHELL")


if __name__ == "__main__":
    unittest.main()
