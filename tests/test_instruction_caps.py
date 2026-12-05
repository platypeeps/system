"""Instruction caps (sd:3005): the repo AGENTS.md stays at or under 150 lines, the shared agent block at or under 200.

AGENTS.md holds the rules and CLAUDE.md is the one line `@AGENTS.md`
(sd:11325): codex and opencode read AGENTS.md, Claude Code follows the import.

Stdlib only, so it runs in the `tests/ci-native.sh` preflight before the venv.
`python3 tests/test_instruction_caps.py` from the repository root is the whole invocation.
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAPS = {"AGENTS.md": 150, "local-agent-prompt/prompt/shared.md": 200}
# Global rules the shared agent block already states; a repo copy drifts (sd:11322).
GLOBAL_COPIES = ("the one required check", "Actions CI is off")


class InstructionCaps(unittest.TestCase):
    def test_each_instruction_file_is_within_its_cap(self):
        for name, cap in CAPS.items():
            count = len((ROOT / name).read_text(encoding="utf-8").splitlines())
            with self.subTest(file=name):
                self.assertLessEqual(count, cap, f"{name} has {count} lines; the cap is {cap}")

    def test_agents_md_copies_no_global_rule(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for phrase in GLOBAL_COPIES:
            with self.subTest(phrase=phrase):
                self.assertFalse(phrase in text, f"AGENTS.md copies a global rule: {phrase!r}")

    def test_claude_md_only_imports_agents_md(self):
        text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual("@AGENTS.md\n", text, "CLAUDE.md must be the one line @AGENTS.md")


if __name__ == "__main__":
    unittest.main()
