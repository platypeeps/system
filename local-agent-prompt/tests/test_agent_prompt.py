"""Exercise prompt distribution in a copied component and isolated home."""

import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


FOLDER = Path(__file__).resolve().parent.parent
BEGIN = b"<!-- shared-prompt:start -->"
END = b"<!-- shared-prompt:end -->"


class PromptDistribution(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.component = self.root / "component"
        shutil.copytree(FOLDER, self.component, ignore=shutil.ignore_patterns("tests"))
        shutil.copytree(FOLDER.parent / "lib", self.root / "lib", ignore=shutil.ignore_patterns("tests"))
        self.config = self.root / "config"
        self.overlay = self.config / "agent-prompt/local.md"
        self.script = self.component / "agent-prompt.sh"
        self.source = self.component / "prompt/shared.md"
        self.fixture_home = self.root / "home"
        self.state = self.root / "state"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.fixture_home),
            "COPILOT_HOME": str(self.fixture_home / ".copilot"),
            "AGENT_PROMPT_STATE": str(self.state),
            "SYSTEM_TOOLS_CONFIG": str(self.config),
        }
        target_lines = self.run_script("targets").stdout.splitlines()
        self.targets = {
            label: Path(path) for label, path in (line.split(None, 1) for line in target_lines)
        }
        for target in self.targets.values():
            target.parent.mkdir(parents=True, exist_ok=True)

    def run_script(self, *args, expected=0):
        result = subprocess.run(
            ["/bin/sh", str(self.script), *args],
            env=self.env,
            capture_output=True,
            text=True,
            # A hang guard, not a speed check: a refresh takes under 1s alone and
            # passed 30s in a loaded gate (sd:3005, 2026-10-08).
            timeout=180,
        )
        if expected is not None:
            self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
        return result

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for directory in (self.fixture_home, self.state)
            if directory.exists()
            for path in directory.rglob("*")
            if path.is_file()
        }

    def move_source(self):
        self.source.write_bytes(self.source.read_bytes() + b"\n# Fixture source change\n")

    def test_current_source_reaches_every_discovered_target(self):
        self.assertIn("claude", self.targets)
        self.assertIn("codex", self.targets)
        self.run_script("refresh", "--apply")
        for label, target in self.targets.items():
            with self.subTest(target=label):
                content = target.read_bytes()
                self.assertIn(self.source.read_bytes(), content)
                self.assertEqual(1, content.count(BEGIN))
                self.assertEqual(1, content.count(END))
                self.assertTrue((self.state / (label + ".sha")).is_file())
        self.assertNotIn("STALE", self.run_script("status").stdout)

    def test_local_overlay_follows_the_shared_rules(self):
        # sd:11267: shared.md stays neutral; an operator's own rules live in
        # <config>/agent-prompt/local.md and reach every target after it.
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nUse the example.test voice.")
        self.run_script("refresh", "--apply")
        content = self.targets["claude"].read_bytes()
        mark = b"<!-- local overlay: edit agent-prompt/local.md in the config folder -->"
        claude_part = b"\n" + (self.component / "prompt/claude-only.md").read_bytes()
        self.assertIn(self.source.read_bytes() + claude_part + b"\n" + mark + b"\n# Operator\n\nUse the example.test voice.\n" + END, content)
        self.assertNotIn(b"STALE", self.run_script("status").stdout.encode())
        # An overlay edit is a source move, not an in-place edit.
        self.overlay.write_bytes(b"# Operator\n\nchanged\n")
        self.assertIn("STALE", self.run_script("status").stdout)
        self.run_script("refresh", "--apply")
        self.assertIn(b"\n# Operator\n\nchanged\n" + END, self.targets["claude"].read_bytes())

    def test_capture_keeps_the_overlay_out_of_shared_md(self):
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
        self.run_script("capture", "--apply")
        source = self.source.read_bytes()
        self.assertIn(b"# Writing rules", source)
        self.assertNotIn(b"private rule", source)
        self.assertIn("ok", self.run_script("status").stdout)

    def test_capture_takes_a_shared_edit_beside_a_crlf_overlay(self):
        # sd:11488: a local.md with CRLF line ends, unchanged since the
        # refresh, must not make capture refuse a shared edit.
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\r\n\r\nprivate rule\r\n")
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
        self.run_script("capture", "--apply")
        source = self.source.read_bytes()
        self.assertIn(b"# Writing rules", source)
        self.assertNotIn(b"private rule", source)

    def test_capture_refuses_an_edit_inside_the_overlay(self):
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(b"private rule", b"edited rule"))
        before = self.source.read_bytes()
        result = self.run_script("capture", "--apply", expected=1)
        self.assertIn("local.md", result.stderr)
        self.assertEqual(before, self.source.read_bytes())

    def test_capture_after_the_overlay_is_removed_keeps_it_out(self):
        """The installed block still holds the old overlay text; capture
        must not copy it into the tracked shared.md (review blocker).
        Unedited, the block is stale and refused; edited, it is cut at
        the marker."""
        for gone in (lambda: self.overlay.unlink(), lambda: self.overlay.write_bytes(b"\n")):
            with self.subTest(gone=gone):
                self.setUp()
                self.overlay.parent.mkdir(parents=True)
                self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
                self.run_script("refresh", "--apply")
                gone()
                before = self.source.read_bytes()
                refused = self.run_script("capture", "--apply", expected=1)
                self.assertNotIn("private rule", refused.stdout)
                self.assertEqual(before, self.source.read_bytes())
                claude = self.targets["claude"]
                claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
                for args in (("capture",), ("capture", "--apply")):
                    result = self.run_script(*args)
                    self.assertNotIn("private rule", result.stdout)
                    self.assertNotIn(b"private rule", self.source.read_bytes())
                self.assertIn(b"# Writing rules", self.source.read_bytes())

    def test_capture_after_the_overlay_changed_keeps_it_out(self):
        """local.md edited since the last refresh: capture refuses or drops
        the old text; it never writes it to shared.md."""
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
        self.run_script("refresh", "--apply")
        self.overlay.write_bytes(b"# Operator\n\nnew rule\n")
        result = self.run_script("capture", "--apply", expected=None)
        self.assertNotIn("private rule", result.stdout)
        self.assertNotIn(b"private rule", self.source.read_bytes())

    MARK = b"<!-- local overlay: edit agent-prompt/local.md in the config folder -->"

    def install_overlay(self):
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
        self.run_script("refresh", "--apply")
        return self.targets["claude"]

    def assert_capture_keeps_private_text_out(self):
        before = self.source.read_bytes()
        for args in (("capture",), ("capture", "--apply")):
            with self.subTest(args=args):
                result = self.run_script(*args, expected=None)
                self.assertNotIn("private rule", result.stdout)
                self.assertNotIn(b"private rule", self.source.read_bytes())
        return before

    def test_capture_refuses_a_block_whose_overlay_marker_is_gone(self):
        """Review round 2: the marker sits in the editable target. With it
        deleted or edited, capture read the overlay as shared text. The
        state folder records that the block carried an overlay."""
        for name, edit in (("deleted", lambda b: b.replace(self.MARK + b"\n", b"")),
                           ("edited", lambda b: b.replace(self.MARK, b"<!-- my notes -->"))):
            for keep_local in (True, False):
                with self.subTest(marker=name, local=keep_local):
                    self.setUp()
                    claude = self.install_overlay()
                    claude.write_bytes(edit(claude.read_bytes()))
                    if not keep_local:
                        self.overlay.unlink()
                    before = self.assert_capture_keeps_private_text_out()
                    self.assertEqual(before, self.source.read_bytes())
                    self.assertIn("overlay", self.run_script("capture", expected=1).stderr)

    def test_capture_refuses_an_overlay_line_moved_up_after_local_md_left(self):
        """Review round 4: local.md removed, then an edit copied an overlay
        line above the marker. The line check read only local.md, so the
        line reached shared.md. The record keeps the overlay's line hashes."""
        claude = self.install_overlay()
        self.overlay.unlink()
        claude.write_bytes(claude.read_bytes().replace(
            b"# Writing style", b"private rule\n\n# Writing style", 1))
        before = self.assert_capture_keeps_private_text_out()
        self.assertEqual(before, self.source.read_bytes())

    def test_capture_refuses_an_overlay_edit_after_local_md_left(self):
        """REGRESSION (sd:11267 lead review): local.md removed, then an edit
        above and below the marker. capture saved the edit above, dropped
        the one below and recorded the whole block as captured, so the
        next refresh overwrote the lost edit."""
        claude = self.install_overlay()
        self.overlay.unlink()
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1)
                           .replace(b"private rule", b"private rule\nsuffix edit", 1))
        before = self.source.read_bytes()
        result = self.run_script("capture", "--apply", expected=1)
        self.assertIn("overlay part was edited", result.stderr)
        self.assertEqual(before, self.source.read_bytes())
        self.assertIn(b"suffix edit", claude.read_bytes())

    def test_capture_refuses_a_reordered_overlay_after_local_md_left(self):
        """REGRESSION (sd:11267 lead review, round 4): the overlay check
        compared sets of stripped line hashes, so a reorder or reindent
        below the marker passed and the next refresh erased it."""
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\n- Outer\n  - Nested\n")
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        self.overlay.unlink()
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1)
                           .replace(b"- Outer\n  - Nested\n", b"- Nested\n- Outer\n", 1))
        before = self.source.read_bytes()
        result = self.run_script("capture", "--apply", expected=1)
        self.assertIn("overlay part was edited", result.stderr)
        self.assertEqual(before, self.source.read_bytes())

    def test_capture_keeps_the_overlay_out_of_a_crlf_target(self):
        """Review round 2: an editor that saved the target with CRLF hid
        the marker from the byte match."""
        claude = self.install_overlay()
        claude.write_bytes(claude.read_bytes().replace(b"\n", b"\r\n"))
        self.assert_capture_keeps_private_text_out()

    def test_capture_refuses_overlay_text_with_no_marker_and_no_record(self):
        """Review round 2: state folder gone and marker gone, local.md still
        there: its text inside the block is refused."""
        claude = self.install_overlay()
        claude.write_bytes(claude.read_bytes().replace(self.MARK + b"\n", b""))
        for record in self.state.iterdir():
            record.unlink()
        before = self.assert_capture_keeps_private_text_out()
        self.assertEqual(before, self.source.read_bytes())

    def test_capture_refuses_a_block_the_source_moved_past(self):
        """Review round 2: a block refresh wrote and nobody edited holds an
        older shared.md, here one with a line since moved out. Nothing in
        it is new, so capture refuses; it wrote the old line back."""
        old = self.source.read_bytes()
        self.source.write_bytes(old + b"\nUse the example.test voice 1234.\n")
        self.run_script("refresh", "--apply")
        self.source.write_bytes(old)
        for args in (("capture",), ("capture", "--apply")):
            with self.subTest(args=args):
                result = self.run_script(*args, expected=1)
                self.assertIn("refresh", result.stderr)
                self.assertNotIn("example.test voice", result.stdout)
                self.assertEqual(old, self.source.read_bytes())

    def test_capture_refuses_a_line_local_md_holds(self):
        """Review round 2: the same old block, edited before a refresh. Its
        moved line now lives in local.md; capture adds no line that file
        holds."""
        old = self.source.read_bytes()
        line = b"Use the example.test voice 1234.\n"
        self.source.write_bytes(old + b"\n" + line)
        self.run_script("refresh", "--apply")
        self.source.write_bytes(old)
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\n" + line)
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
        for args in (("capture",), ("capture", "--apply")):
            with self.subTest(args=args):
                result = self.run_script(*args, expected=1)
                self.assertIn("local.md", result.stderr)
                self.assertNotIn("example.test voice", result.stdout)
                self.assertEqual(old, self.source.read_bytes())

    def test_capture_refuses_a_block_written_from_another_shared_md(self):
        """Review round 4: a block written from an older shared.md, then
        edited, still holds lines since moved out, and no local.md names
        them; so does a block from before the record existed. capture
        takes a block only when shared.md is the one it was written from."""
        old = self.source.read_bytes()
        line = b"Use the example.test voice 1234.\n"
        for name, after in (("source moved", lambda: self.source.write_bytes(old)),
                            ("no record", lambda: [p.unlink() for p in self.state.iterdir()])):
            with self.subTest(case=name):
                self.setUp()
                self.source.write_bytes(old + b"\n" + line)
                self.run_script("refresh", "--apply")
                after()
                claude = self.targets["claude"]
                claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
                before = self.source.read_bytes()
                for args in (("capture",), ("capture", "--apply")):
                    result = self.run_script(*args, expected=1)
                    self.assertIn("refresh", result.stderr)
                    if name == "source moved":
                        self.assertNotIn("example.test voice", result.stdout)
                    self.assertEqual(before, self.source.read_bytes())

    def test_a_forced_refresh_keeps_a_legacy_edit_capture_refused(self):
        """Lane review of sd:11267: an older version recorded only
        <label>.sha. A block edited under it has no .src, so capture
        refuses and names refresh --force, which replaced the edit with
        nothing kept. The forced refresh now saves the block it replaces
        in the state folder and names the file."""
        self.run_script("refresh", "--apply")
        for record in self.state.glob("*"):
            if record.suffix != ".sha":
                record.unlink()
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# My own rule 42", 1))
        refused = self.run_script("capture", "--apply", expected=1)
        self.assertIn("refresh --apply --force", refused.stderr)
        self.assertIn("saves the edited block", refused.stderr)
        result = self.run_script("refresh", "--apply", "--force")
        self.assertNotIn(b"My own rule 42", claude.read_bytes())
        kept = list(self.state.glob("claude.replaced-*.md"))
        self.assertEqual(len(kept), 1, sorted(p.name for p in self.state.iterdir()))
        self.assertIn(b"# My own rule 42", kept[0].read_bytes())
        self.assertIn(str(kept[0]), result.stdout)

    def test_a_block_without_an_overlay_still_captures(self):
        """PIN: the overlay record does not block an ordinary capture, nor
        one after the overlay is dropped and the block refreshed."""
        claude = self.install_overlay()
        self.overlay.unlink()
        self.run_script("refresh", "--apply")
        claude.write_bytes(claude.read_bytes().replace(b"# Writing style", b"# Writing rules", 1))
        self.run_script("capture", "--apply")
        self.assertIn(b"# Writing rules", self.source.read_bytes())

    def test_refresh_preserves_outside_marker_bytes(self):
        self.run_script("refresh", "--apply")
        before_after = {}
        for label, target in self.targets.items():
            prefix = ("# Personal " + label + "\r\n\r\n").encode()
            suffix = b"\r\n\r\nPersonal tail\r\n\t\r\n"
            target.write_bytes(prefix + target.read_bytes().rstrip(b"\n") + suffix)
            before_after[label] = (prefix, suffix)
        self.move_source()
        self.run_script("refresh", "--apply")
        for label, target in self.targets.items():
            content = target.read_bytes()
            with self.subTest(target=label):
                self.assertEqual(before_after[label][0], content.split(BEGIN, 1)[0])
                self.assertEqual(before_after[label][1], content.split(END, 1)[1])

    def test_append_preserves_existing_bytes(self):
        prefixes = (b"Personal\r\n\r\n\r\n", b"\n\n", b"Personal without newline")
        for label, prefix in zip(self.targets, prefixes):
            self.targets[label].write_bytes(prefix)
        self.run_script("refresh", "--apply")
        for label, prefix in zip(self.targets, prefixes):
            with self.subTest(target=label):
                self.assertTrue(self.targets[label].read_bytes().startswith(prefix))

    def test_initial_dry_run_creates_no_files(self):
        before = self.snapshot()
        self.assertIn("DRY RUN", self.run_script("refresh").stdout)
        self.assertEqual(before, self.snapshot())

    def test_stale_dry_run_preserves_files_and_hashes(self):
        self.run_script("refresh", "--apply")
        self.move_source()
        before = self.snapshot()
        self.assertIn("would write", self.run_script("refresh").stdout)
        self.assertEqual(before, self.snapshot())

    def test_conflicting_managed_block_refuses_without_changes(self):
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        target.write_bytes(target.read_bytes().replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        before = self.snapshot()
        # Exit 2: refused for edits alone, which wait for a person; the
        # prompts stage of machine-setup tells that from a failure (sd:6730).
        result = self.run_script("refresh", "--apply", expected=2)
        self.assertIn("DIFFERS", result.stdout)
        self.assertEqual(before, self.snapshot())

    def test_an_edit_holds_back_its_own_target_only(self):
        # sd:7845: a block edited in place held back every target, so after
        # shared.md moved the others read STALE, which the nightly's status
        # counts as drift the update failed to fix: exit 1, not attention.
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        edited, record = claude.read_bytes(), (self.state / "claude.sha").read_bytes()
        self.move_source()
        result = self.run_script("refresh", "--apply", expected=2)
        self.assertIn("DIFFERS claude", result.stdout)
        self.assertEqual(edited, claude.read_bytes())
        self.assertEqual(record, (self.state / "claude.sha").read_bytes())
        for label, target in self.targets.items():
            if label != "claude":
                with self.subTest(target=label):
                    self.assertIn(self.source.read_bytes(), target.read_bytes())
        status = self.run_script("status").stdout
        self.assertNotIn("STALE", status)
        self.assertIn("DIFFERS claude", status)

    def test_an_edit_beside_a_broken_target_is_a_failure(self):
        # A state error prints to stderr only; it must not pass as an edit.
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        target.write_bytes(target.read_bytes().replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        broken = self.targets["codex"]
        broken.write_bytes(broken.read_bytes() + BEGIN + b"\n")
        before = self.snapshot()
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertIn("DIFFERS claude", result.stdout)
        self.assertIn("invalid managed block markers", result.stderr)
        self.assertEqual(before, self.snapshot())

    def test_unknown_managed_block_refuses_without_changes(self):
        target = self.targets["claude"]
        target.write_bytes(BEGIN + b"\nUnrecorded personal block\n" + END + b"\n")
        before = self.snapshot()
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertIn("UNKNOWN", result.stdout)
        self.assertEqual(before, self.snapshot())

    def test_later_conflicts_report_all_and_keep_every_edited_target(self):
        self.run_script("refresh", "--apply")
        self.move_source()
        for label in ("codex", "copilot"):
            target = self.targets[label]
            target.write_bytes(target.read_bytes().replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        before = self.snapshot()
        kept = {k: v for k, v in before.items() if "codex" in k or "copilot" in k}
        for args in (("refresh",), ("refresh", "--apply")):
            with self.subTest(args=args):
                result = self.run_script(*args, expected=2)
                self.assertIn("DIFFERS codex", result.stdout)
                self.assertIn("DIFFERS copilot", result.stdout)
                after = self.snapshot()
                self.assertEqual(kept, {k: after[k] for k in kept})
                if args == ("refresh",):
                    self.assertEqual(before, after)
                else:
                    self.assertIn(self.source.read_bytes(), self.targets["claude"].read_bytes())

    def test_later_unknown_block_refuses_before_any_write(self):
        self.run_script("refresh", "--apply")
        self.move_source()
        target = self.targets["opencode"]
        target.write_bytes(BEGIN + b"\nUnrecorded personal block\n" + END + b"\n")
        (self.state / "opencode.sha").unlink()
        before = self.snapshot()
        self.assertIn("UNKNOWN opencode", self.run_script("refresh", "--apply", expected=1).stdout)
        self.assertEqual(before, self.snapshot())

    def test_refresh_allows_non_utf8_unmanaged_bytes(self):
        self.run_script("refresh", "--apply")
        target = self.targets["codex"]
        prefix, suffix = b"Personal prefix: \xff\r\n", b"\r\nPersonal suffix: \xfe\r\n"
        target.write_bytes(prefix + target.read_bytes().rstrip(b"\n") + suffix)
        self.move_source()
        self.assertEqual("", self.run_script("refresh", "--apply").stderr)
        content = target.read_bytes()
        self.assertEqual(prefix, content.split(BEGIN, 1)[0])
        self.assertEqual(suffix, content.split(END, 1)[1])
        self.assertEqual("", self.run_script("status").stderr)
        self.assertEqual("", self.run_script("diff").stderr)

    def test_non_utf8_append_records_real_hash_and_preserves_later_edit(self):
        target = self.targets["claude"]
        prefix = b"Personal legacy bytes: \xff\x00\r\n"
        target.write_bytes(prefix)
        self.assertEqual("", self.run_script("refresh", "--apply").stderr)
        content = target.read_bytes()
        self.assertTrue(content.startswith(prefix))
        managed = content[content.index(BEGIN):content.index(END) + len(END)]
        self.assertEqual(hashlib.sha256(managed).hexdigest(), (self.state / "claude.sha").read_text().strip())
        target.write_bytes(content.replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        before = self.snapshot()
        self.assertIn("DIFFERS claude", self.run_script("refresh", "--apply", expected=2).stdout)
        self.assertEqual(before, self.snapshot())

    def test_managed_crlf_is_an_edit_not_current_or_stale(self):
        self.run_script("refresh", "--apply")
        target = self.targets["codex"]
        target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))
        self.assertIn("DIFFERS codex", self.run_script("status").stdout)
        self.move_source()
        edited, record = target.read_bytes(), (self.state / "codex.sha").read_bytes()
        self.assertIn("DIFFERS codex", self.run_script("refresh", "--apply", expected=2).stdout)
        self.assertEqual(edited, target.read_bytes())
        self.assertEqual(record, (self.state / "codex.sha").read_bytes())

    def test_force_replaces_managed_edit_and_preserves_non_utf8_outside(self):
        self.run_script("refresh", "--apply")
        target = self.targets["codex"]
        prefix, suffix = b"Personal \xff\r\n", b"\r\nPersonal \xfe\r\n"
        edited = target.read_bytes().rstrip(b"\n").replace(BEGIN, BEGIN + b"\nPersonal edit", 1)
        target.write_bytes(prefix + edited + suffix)
        self.assertEqual("", self.run_script("refresh", "--apply", "--force").stderr)
        content = target.read_bytes()
        self.assertNotIn(b"Personal edit", content)
        self.assertEqual(prefix, content.split(BEGIN, 1)[0])
        self.assertEqual(suffix, content.split(END, 1)[1])

    def test_malformed_block_does_not_write_targets_or_hashes(self):
        self.run_script("refresh", "--apply")
        self.move_source()
        target = self.targets["codex"]
        target.write_bytes(target.read_bytes().replace(END, b"Missing end marker"))
        before = self.snapshot()
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertIn("managed block", result.stderr)
        self.assertEqual(before, self.snapshot())

    def test_target_read_failure_refuses_before_writing_or_recording_hashes(self):
        self.run_script("refresh", "--apply")
        self.move_source()
        target = self.targets["codex"]
        target.unlink()
        target.mkdir()
        before = self.snapshot()
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertIn(str(target), result.stderr)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(target.is_dir())

    def test_a_write_that_fails_beside_an_edit_fails_and_records_nothing(self):
        # sd:7845 writes beside an edit, where set -e is off: a failed write
        # must still exit 1 and leave the target's record as it was.
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes().replace(BEGIN, BEGIN + b"\nPersonal edit", 1))
        self.move_source()
        target = self.targets["codex"]
        old, record = target.read_bytes(), (self.state / "codex.sha").read_bytes()
        target.chmod(0o444)
        self.addCleanup(target.chmod, 0o644)
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertNotIn("wrote   codex", result.stdout)
        self.assertEqual(old, target.read_bytes())
        self.assertEqual(record, (self.state / "codex.sha").read_bytes())

    def test_a_partial_write_keeps_the_target_and_its_record(self):
        # sd:8807: a write cut short (ENOSPC, here a file-size limit) must
        # not truncate the target; Python ignores SIGXFSZ, so it sees EFBIG.
        self.run_script("refresh", "--apply")
        target = self.targets["codex"]
        target.write_bytes(b"Personal\n" * 200_000 + target.read_bytes())
        self.run_script("refresh", "--apply")
        self.move_source()
        old, record = target.read_bytes(), (self.state / "codex.sha").read_bytes()
        result = subprocess.run(
            ["/bin/sh", "-c", 'ulimit -f 1024 && exec /bin/sh "$0" refresh --apply',
             str(self.script)],
            env=self.env, capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertEqual(old, target.read_bytes())
        self.assertEqual(record, (self.state / "codex.sha").read_bytes())
        self.assertEqual([target.name], [p.name for p in target.parent.iterdir()])

    def test_refresh_keeps_target_mode_and_symlink(self):
        self.run_script("refresh", "--apply")
        target = self.targets["codex"]
        real = self.root / "real.md"
        real.write_bytes(target.read_bytes())
        real.chmod(0o640)
        target.unlink()
        target.symlink_to(real)
        self.move_source()
        self.run_script("refresh", "--apply")
        self.assertTrue(target.is_symlink())
        self.assertIn(self.source.read_bytes(), real.read_bytes())
        self.assertEqual(0o640, real.stat().st_mode & 0o777)

    def test_capture_preserves_non_utf8_outside_and_records_managed_bytes(self):
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        content = b"Personal \xff\r\n" + target.read_bytes()
        content = content.replace(END, b"# Captured personal policy\n" + END)
        target.write_bytes(content)
        before = self.snapshot()
        original_source = self.source.read_bytes()
        self.run_script("capture", "claude")
        self.assertEqual(original_source, self.source.read_bytes())
        self.assertEqual(before, self.snapshot())
        self.assertEqual("", self.run_script("capture", "claude", "--apply").stderr)
        self.assertEqual(content, target.read_bytes())
        self.assertIn(b"# Captured personal policy\n", self.source.read_bytes())
        self.assertNotIn("DIFFERS claude", self.run_script("status").stdout)

    def test_malformed_capture_does_not_empty_source_or_hash_record(self):
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        target.write_bytes(target.read_bytes().replace(END, b"Missing end marker"))
        before = self.snapshot()
        original_source = self.source.read_bytes()
        self.run_script("capture", "claude", "--apply", expected=1)
        self.assertEqual(original_source, self.source.read_bytes())
        self.assertEqual(before, self.snapshot())

    def claude_part(self):
        return b"\n" + (self.component / "prompt/claude-only.md").read_bytes()

    def test_claude_only_rules_reach_the_claude_target_alone(self):
        # sd:13539: rules only Claude Code can follow stay out of other tools' blocks.
        self.run_script("refresh", "--apply")
        self.assertIn(self.source.read_bytes() + self.claude_part() + END, self.targets["claude"].read_bytes())
        for label in ("codex", "gemini", "copilot", "opencode"):
            with self.subTest(target=label):
                self.assertIn(self.source.read_bytes() + END, self.targets[label].read_bytes())
        self.assertNotIn("STALE", self.run_script("status").stdout)

    def test_every_rendered_block_fits_the_cap(self):
        # sd:13539: a tool cut a longer block without a word.
        self.run_script("refresh", "--apply")
        for label, target in self.targets.items():
            content = target.read_bytes()
            block = content[content.find(BEGIN):content.find(END) + len(END)]
            with self.subTest(target=label):
                self.assertLessEqual(len(block), 24576 if label == "claude" else 16384)

    def test_capture_keeps_the_claude_part_out_of_shared_md(self):
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        first = self.source.read_bytes().splitlines(keepends=True)[0]
        target.write_bytes(target.read_bytes().replace(first, b"# Edited heading\n", 1))
        self.run_script("capture", "claude", "--apply")
        self.assertTrue(self.source.read_bytes().startswith(b"# Edited heading\n"))
        self.assertNotIn(self.claude_part().strip(), self.source.read_bytes())

    def test_a_second_capture_without_refresh_succeeds(self):
        # sd:13682: a /memory line after the Claude part moves into
        # shared.md; the block still holds it below the Claude part.
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        target.write_bytes(target.read_bytes().replace(END, b"- Appended rule\n" + END, 1))
        self.run_script("capture", "claude", "--apply")
        self.assertTrue(self.source.read_bytes().endswith(b"- Appended rule\n"))
        first = self.source.read_bytes().splitlines(keepends=True)[0]
        target.write_bytes(target.read_bytes().replace(first, b"# Second edit\n", 1))
        self.run_script("capture", "claude", "--apply")
        self.assertTrue(self.source.read_bytes().startswith(b"# Second edit\n"))
        self.assertEqual(1, self.source.read_bytes().count(b"- Appended rule\n"))
        self.assertNotIn(self.claude_part().strip(), self.source.read_bytes())

    def test_capture_takes_a_shared_edit_from_a_crlf_target(self):
        # sd:13682: the Claude part must match with CRLF line ends too.
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        first = self.source.read_bytes().splitlines(keepends=True)[0]
        edited = target.read_bytes().replace(first, b"# Edited heading\n", 1)
        target.write_bytes(edited.replace(b"\n", b"\r\n"))
        self.run_script("capture", "claude", "--apply")
        self.assertTrue(self.source.read_bytes().startswith(b"# Edited heading\n"))
        self.assertNotIn(self.claude_part().strip(), self.source.read_bytes())
        self.assertNotIn(b"\r", self.source.read_bytes())

    def test_two_crlf_captures_in_a_row_succeed(self):
        # sd:13876: the first capture's record_hash dropped the .src record
        # of a CRLF block, so the second capture refused for want of it.
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        for heading in (b"# First edit\n", b"# Second edit\n"):
            first = self.source.read_bytes().splitlines(keepends=True)[0]
            lf = target.read_bytes().replace(b"\r\n", b"\n")
            target.write_bytes(lf.replace(first, heading, 1).replace(b"\n", b"\r\n"))
            self.run_script("capture", "claude", "--apply")
            self.assertTrue(self.source.read_bytes().startswith(heading))
            self.assertTrue((self.state / "claude.src").is_file())

    def test_capture_refuses_an_edit_in_the_claude_part(self):
        self.run_script("refresh", "--apply")
        target = self.targets["claude"]
        target.write_bytes(target.read_bytes().replace(b"# Claude Code\n", b"# Claude Code edited\n", 1))
        before = self.snapshot()
        original_source = self.source.read_bytes()
        out = self.run_script("capture", "claude", "--apply", expected=1)
        self.assertIn("Claude part differs", out.stderr)
        self.assertEqual(original_source, self.source.read_bytes())
        self.assertEqual(before, self.snapshot())

    def test_status_flags_a_block_over_the_cap(self):
        # The repo files fit (tests/test_instruction_caps.py); local.md can push a block over.
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_text("# Operator\n\n" + "Use the example.test voice.\n" * 700)
        self.run_script("refresh", "--apply")
        out = self.run_script("status").stdout
        self.assertRegex(out, r"DIFFERS gemini .* is \d+ bytes, over the 16384-byte cap")

    def test_status_counts_the_machine_section_outside_the_block(self):
        # sd:14783: the block fit, but the file with its hand-written
        # machine section passed the cap the tool reads.
        # Codex reads 32 KiB, so its larger section stays under its cap.
        # Gemini's passes OTHER_ROOM in tests/test_instruction_caps.py.
        section = {"claude": 9000, "gemini": 4500, "codex": 9000}
        for label, size in section.items():
            self.targets[label].write_text("# Machine\n\n" + "x" * size + "\n")
        # Before the first refresh the file has no block: status counts
        # the file refresh will write, the same bytes as after it.
        before = self.run_script("status").stdout
        self.run_script("refresh", "--apply")
        out = self.run_script("status").stdout
        for label, cap in (("claude", 24576), ("gemini", 16384)):
            whole = len(self.targets[label].read_bytes())
            line = f"DIFFERS {label} {self.targets[label]} is {whole} bytes, over the {cap}-byte cap"
            with self.subTest(target=label):
                self.assertGreater(whole, cap)
                self.assertIn(line, before)
                self.assertIn(line, out)
        self.assertGreater(len(self.targets["codex"].read_bytes()), 16384)
        for label in ("codex", "copilot", "opencode"):
            self.assertNotIn(f"DIFFERS {label}", out)

    def test_status_flags_each_claude_rule_file_the_block_replaces(self):
        """sd:3031: shared.md holds the user rules, so a ~/.claude/rules file is drift."""
        self.run_script("refresh", "--apply")
        self.assertNotIn("rules/", self.run_script("status").stdout)
        rules = self.targets["claude"].parent / "rules"
        rules.mkdir()
        (rules / "merge-lane.md").write_text("# Merge lane (integrator sessions)\n")
        (rules / "notes.txt").write_text("not a rule file\n")

        out = self.run_script("status").stdout

        self.assertIn(f"DIFFERS {rules / 'merge-lane.md'} — shared.md holds the user rules", out)
        self.assertNotIn("notes.txt", out)
        self.assertEqual("# Merge lane (integrator sessions)\n", (rules / "merge-lane.md").read_text())

    def fake_host(self, name="Example-Host"):
        """Put a `hostname` on PATH that prints name; return its section file."""
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "hostname"
        fake.write_text(f"#!/bin/sh\necho {name}\n")
        fake.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
        return self.config / "agent-prompt" / f"{name.lower()}.md"

    def write_host_file(self, text=b"# This machine\n\nUse the example.test voice.\n"):
        host = self.fake_host()
        host.parent.mkdir(parents=True, exist_ok=True)
        host.write_bytes(text)
        return host

    def test_the_host_file_lands_below_the_claude_block_alone(self):
        # sd:14787: a reinstall leaves no section; refresh writes it back.
        self.write_host_file()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"].read_bytes()
        self.assertTrue(claude.endswith(END + b"\n\n# This machine\n\nUse the example.test voice.\n"), claude[-200:])
        for label in ("codex", "gemini", "copilot", "opencode"):
            with self.subTest(target=label):
                self.assertNotIn(b"# This machine", self.targets[label].read_bytes())
        out = self.run_script("status").stdout
        self.assertIn("ok      claude machine section", out)
        self.assertNotIn("DIFFERS", out)
        before = self.snapshot()
        self.run_script("refresh", "--apply")
        self.assertEqual(before, self.snapshot())

    def test_capture_copies_the_hand_written_section_to_the_host_file(self):
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes() + b"\n# This machine\n\nold rule\n")
        host = self.fake_host()
        self.assertIn("DIFFERS claude: the text below the block is in no file", self.run_script("status").stdout)
        self.run_script("capture", "claude")
        self.assertFalse(host.exists())
        self.run_script("capture", "claude", "--apply")
        self.assertEqual(b"# This machine\n\nold rule\n", host.read_bytes())
        self.assertNotIn("DIFFERS", self.run_script("status").stdout)
        claude.unlink()
        self.run_script("refresh", "--apply")
        self.assertTrue(claude.read_bytes().endswith(END + b"\n\n# This machine\n\nold rule\n"))

    def test_a_moved_host_file_is_stale_and_refresh_writes_it(self):
        host = self.write_host_file()
        self.run_script("refresh", "--apply")
        host.write_bytes(b"# This machine\n\nnew rule\n")
        self.assertIn("STALE   claude machine section", self.run_script("status").stdout)
        self.run_script("refresh", "--apply")
        self.assertTrue(self.targets["claude"].read_bytes().endswith(END + b"\n\n# This machine\n\nnew rule\n"))

    def test_an_edit_below_the_block_is_kept_until_captured(self):
        host = self.write_host_file()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        edited = claude.read_bytes() + b"added in place\n"
        claude.write_bytes(edited)
        self.assertIn("DIFFERS claude machine section", self.run_script("status").stdout)
        out = self.run_script("refresh", "--apply", expected=2).stdout
        self.assertIn("kept    claude machine section", out)
        self.assertEqual(edited, claude.read_bytes())
        self.run_script("capture", "claude", "--apply")
        self.assertTrue(host.read_bytes().endswith(b"added in place\n"))
        self.run_script("refresh", "--apply")
        self.assertEqual(edited, claude.read_bytes())

    def test_capture_refuses_when_the_host_file_moved_too(self):
        # Review blocker: capture overwrote an independent host file edit.
        host = self.write_host_file()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes() + b"added in place\n")
        moved = host.read_bytes() + b"host file moved too\n"
        host.write_bytes(moved)
        result = self.run_script("capture", "claude", "--apply", expected=1)
        self.assertIn("both", result.stderr)
        self.assertEqual(moved, host.read_bytes())

    def test_capture_refuses_a_hand_made_host_file_it_never_recorded(self):
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes() + b"\n# This machine\n\nold rule\n")
        host = self.write_host_file(b"# This machine\n\nhand-made\n")
        self.run_script("capture", "claude", "--apply", expected=1)
        self.assertEqual(b"# This machine\n\nhand-made\n", host.read_bytes())

    def test_capture_checks_the_markers_before_writing_the_host_file(self):
        # Review blocker: a second start marker passed, and capture wrote.
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(BEGIN + b"\n" + claude.read_bytes() + b"\n# This machine\n\nold rule\n")
        host = self.fake_host()
        self.run_script("capture", "claude", "--apply", expected=1)
        self.assertFalse(host.exists())

    def test_a_matching_section_gets_its_baseline_and_then_reads_stale(self):
        # Review blocker: a section already equal to the host file got no
        # record, so a later host file edit read as an edit in place.
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes() + b"\n# This machine\n\nold rule\n")
        host = self.write_host_file(b"# This machine\n\nold rule\n")
        self.run_script("refresh", "--apply")
        host.write_bytes(b"# This machine\n\nnew rule\n")
        self.assertIn("STALE   claude machine section", self.run_script("status").stdout)
        self.run_script("refresh", "--apply")
        self.assertTrue(claude.read_bytes().endswith(END + b"\n\n# This machine\n\nnew rule\n"))

    def test_a_recreated_target_with_no_block_gets_its_section_back(self):
        # Review round 3: a reinstall left CLAUDE.md with one include line
        # and the state folder kept its record, so the empty section read
        # as an edit, and the capture status named erased the host file.
        host = self.write_host_file()
        rules = host.read_bytes()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(b"@RTK.md\n")
        self.assertNotIn("DIFFERS claude machine section", self.run_script("status").stdout)
        self.run_script("refresh", "--apply")
        self.assertTrue(claude.read_bytes().startswith(b"@RTK.md\n"))
        self.assertTrue(claude.read_bytes().endswith(END + b"\n\n" + rules))
        self.run_script("capture", "claude", "--apply")
        self.assertEqual(rules, host.read_bytes())

    def test_a_deleted_section_is_not_restored_without_force(self):
        # Review blocker: deleting the whole section read as stale.
        self.write_host_file()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        cut = claude.read_bytes()
        cut = cut[:cut.find(END) + len(END)] + b"\n"
        claude.write_bytes(cut)
        self.assertIn("DIFFERS claude machine section", self.run_script("status").stdout)
        self.run_script("refresh", "--apply", expected=2)
        self.assertEqual(cut, claude.read_bytes())

    def test_force_saves_the_replaced_section(self):
        host = self.write_host_file()
        self.run_script("refresh", "--apply")
        claude = self.targets["claude"]
        claude.write_bytes(claude.read_bytes() + b"added in place\n")
        self.run_script("refresh", "--apply", "--force")
        self.assertTrue(claude.read_bytes().endswith(END + b"\n\n" + host.read_bytes()))
        saved = list(self.state.glob("claude.machine.replaced-*.md"))
        self.assertEqual(1, len(saved))
        self.assertTrue(saved[0].read_bytes().endswith(b"added in place\n"))

    def test_a_host_file_holding_a_marker_writes_nothing(self):
        self.write_host_file(b"# This machine\n" + END + b"\n")
        result = self.run_script("refresh", "--apply", expected=1)
        self.assertIn("marker", result.stderr)
        self.assertFalse(self.targets["claude"].exists())

    def test_status_counts_the_host_file_against_the_claude_cap(self):
        self.write_host_file(b"# This machine\n\n" + b"x" * 20000 + b"\n")
        line = "DIFFERS claude " + str(self.targets["claude"])
        self.assertIn(line, self.run_script("status").stdout)
        self.run_script("refresh", "--apply")
        self.assertIn(line + f" is {len(self.targets['claude'].read_bytes())} bytes", self.run_script("status").stdout)

    def test_a_host_named_local_is_not_the_overlay(self):
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"# Operator\n\nprivate rule\n")
        self.fake_host("local")
        self.run_script("refresh", "--apply")
        self.assertEqual(1, self.targets["claude"].read_bytes().count(b"private rule"))


def all_rules():
    """Every rule a block can carry: shared.md, then the Claude part."""
    return (FOLDER / "prompt/shared.md").read_text() + "\n" + (FOLDER / "prompt/claude-only.md").read_text()


class SharedPolicy(unittest.TestCase):
    def test_shared_rules_name_no_operator(self):
        # sd:11267: the public prompt assumes no one operator; personal
        # values and dated rulings go in <config>/agent-prompt/local.md.
        source = all_rules()
        for word in ("HeyGen", "dhable", "sre-memory", "LOG-", "vault Backups",
                     "MDT", "NAS prune", "(operator 20", "operator 2026"):
            self.assertNotIn(word, source)
        self.assertNotRegex(source, r"[0-9a-f]{32}")

    def test_defaults_are_self_contained(self):
        source = all_rules()
        self.assertIn("STE-Concise", source)
        self.assertIn("20 words", source)
        self.assertIn("active voice", source)
        self.assertIn("Archify", source)
        self.assertNotIn("output-styles/", source)
        self.assertNotIn("**any private repo**", source)

    def test_the_merge_lane_rule_says_the_lane_reuses_a_clean_pass(self):
        # sd:10129: lane prepare reuses a clean `sd-review --scope branch` pass at the same
        # head (pack sd:5988), so a rule saying the lane reviews again sent leads to enqueue
        # after a fix commit with no fresh pass, and each paid an extra lane review round.
        source = all_rules()
        rule = next(line for line in source.splitlines() if line.startswith("Shift failures left"))
        self.assertNotIn("records no pass the lane reuses", rule)
        self.assertNotIn("the lane reviews again", rule)
        self.assertIn("same head", rule)
        self.assertIn("fix commit", rule)
        # sd:14192: that fresh pass reads only the fix when the pack can verify it alone.
        self.assertIn("runs as a fix verification when the fix touches only the findings' files or tests (pack sd:14158)", rule)

    def test_the_rtk_rule_has_claude_code_write_the_prefix(self):
        # sd:12397: auto mode gave no verdict on a line the rtk hook rewrote; a line
        # that already starts with `rtk` is not rewritten, so the classifier judges it.
        source = all_rules()
        rule = next(line for line in source.splitlines() if line.startswith("In Claude Code a hook rewrites"))
        self.assertIn("write the `rtk` prefix yourself", rule)
        self.assertIn("(sd:12397)", rule)

    def test_the_second_pr_rule_names_the_p1_exception(self):
        # sd:10421: the pack lets a P1 item open its own branch beside the bundle
        # (sd:9700, `--reason p1`), but the prompt still named only two reasons.
        source = all_rules()
        rule = next(line for line in source.splitlines() if line.startswith("A second PR needs"))
        self.assertIn("three reasons", rule)
        self.assertIn("a P1 item", rule)
        refusal = next(line for line in source.splitlines() if "refuses a second open branch" in line)
        self.assertIn("`p1`", refusal)
        self.assertIn("state-move|in-lane|p1", refusal)

    def test_the_beat_rule_names_the_current_verb(self):
        # sd:11401: pack sd:11274 renamed `sd assignments` to `sd builds`
        # (done 2026-12-02); the old name cost bytes under the cap (sd:14713).
        source = all_rules()
        rule = next(line for line in source.splitlines() if "refuses a second open branch" in line)
        self.assertIn("`sd builds beat --start`", rule)
        self.assertNotIn("sd assignments", rule)

    def test_the_round_three_rule_ships_and_files_the_rest(self):
        # sd:14521: at round 3 the item ships; a fix covers the reported
        # instance, every other finding becomes a follow-up item, none dropped.
        source = all_rules()
        rule = next(line for line in source.splitlines() if line.startswith("At round 3"))
        self.assertIn("builder and lane rounds counted together", rule)
        self.assertIn("data-loss, secret-leak or normal path once, proven by its failing test", rule)
        # Review of sd:14521: a data-loss or secret-leak blocker found at
        # round 3 is fixed too, never filed and shipped.
        self.assertIn("and every new data-loss or secret-leak blocker", rule)
        self.assertIn("file every other finding as an advisory item; then ship", rule)
        self.assertNotIn("every new finding as an advisory item", rule)
        self.assertIn("Drop nothing", rule)
        follow = next(line for line in source.splitlines() if line.startswith("Note each follow-up"))
        self.assertIn("on the PR and track it as an sd item", follow)
        self.assertIn("name only its key on the PR", follow)
        # The lead's per-blocker ruling and the class-fix rounds are gone.
        for gone in ("after round 3", "stop single-finding fixes", "names the class in the brief",
                     "Send the next round with the table"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, source)
        self.assertIn("a class finding becomes one follow-up item", source)

    def test_a_blocker_needs_a_reachable_trigger_or_a_trust_boundary(self):
        # sd:10322: pack sd:10288 made a repro on input no caller or data carries
        # advisory, except across a trust boundary or on a data-loss or leak path.
        source = all_rules()
        rule = next(line for line in source.splitlines() if line.startswith("A review finding blocks only"))
        self.assertIn("interruption (a crash between two writes) reachable by a real caller or recorded data", rule)
        self.assertIn("crossing a trust boundary", rule)
        self.assertIn("data-loss or secret-leak path (pack sd:10288)", rule)

    def test_the_token_rule_reads_the_name_env_sh_exports(self):
        # sd:5786: env.sh exports the token under another name, so a rule that only sourced it left
        # CLAUDE_CODE_OAUTH_TOKEN unset, and a headless judge run failed 'not logged in'.
        source = all_rules()
        example = (FOLDER.parent / "local-machine-setup/shell-env.example").read_text()
        rule = next(line for line in source.splitlines() if "CLAUDE_CODE_OAUTH_TOKEN" in line and "env.sh" in line)
        mapped = re.search(r'CLAUDE_CODE_OAUTH_TOKEN="\$\{?([A-Z_]+)\}?" <cmd>', rule)
        self.assertIsNotNone(mapped, rule)
        self.assertIn(mapped.group(1), re.findall(r"^([A-Z_]+)=", example, re.M))

    def test_hub_sessions_triage_job_alerts_at_start(self):
        # sd:5993: a session on the hub reads the open job alerts at start and fixes or files
        # each.
        source = all_rules()
        rules = [line for line in source.splitlines() if "sd reports" in line]
        start = next((line for line in rules if "sd reports list" in line), "")
        self.assertIn("On the hub", start)
        # sd:10206: the bare list printed 4,000,461 bytes on 2026-11-23; --open printed 2,021.
        self.assertIn("`sd reports list --open`", start)
        self.assertIn("builders", start)
        # sd:9240: report items refuse in_progress, so a session claims an alert with a
        # comment note; two hub sessions triaged the same alerts at once (2026-11-17).
        claim = next((line for line in rules if line.startswith("Claim each alert")), "")
        self.assertIn("`sd task note N", claim)
        self.assertIn("refuse in_progress", claim)
        self.assertNotIn("sd task status N in_progress", claim)
        # Lane review: --resolve-followups closes every open followup, so it means the fix is done.
        # An alert with only an item filed stays open, citing the item: plain `acknowledge`
        # refuses while the ingest's followup is open.
        fixed = next((line for line in rules if "--resolve-followups" in line), "")
        self.assertIn("fixed", fixed)
        self.assertIn("only filed", fixed)
        self.assertIn("leave the alert open", fixed)
        self.assertNotIn("then run `sd reports acknowledge N --resolve-followups`", source)
        # Second lane review: it also closes followups the operator wrote, so the session lists
        # them first and resolves only when it fixed each open one, or explained it in a note
        # with evidence (operator 2026-11-07).
        self.assertIn("`sd note list N`", fixed)
        self.assertIn("only when this session fixed each open followup or explained it in a note "
                      "with evidence", fixed)
        self.assertNotIn("only when every open followup is one this session fixed", fixed)
        # Review of d432a8f8: "an expected change" must not close a followup the operator wrote.
        self.assertIn("a followup the operator wrote needs a fix or a passing check", fixed)
        self.assertNotIn("Once fixed, run `sd reports acknowledge N --resolve-followups`", source)

    def test_hub_sessions_leave_alerts_night_triage_holds(self):
        # sd:13539 (operator 2026-12-11, grill Q20): night-triage owns routine triage.
        # Review rounds 1-3: the rule restated the job's notes by hand and
        # missed a kind each time. Every note the job writes is read from
        # its source and sorted here, so a new kind fails until the rule
        # places it.
        settled = {"filed as", "waits until"}  # the job is done with it
        held = {"claims it"}  # a run holds it: the claim rule's 24 h applies
        # Lead ruling on sd:13539: `needs the operator` waits on the person whose session this is
        # (an interactive login), so the hub session takes it.
        yours = {"unparked", "claim released", "not settled", "not parked", "not acknowledged",
                 "fixed it", "needs the operator"}  # no verdict stands, or the operator must act
        job = (FOLDER.parent / "local-night-triage/night_triage.py").read_text()
        kinds = set()
        for text in re.findall(r'f"\{(?:WHO\} on \{host|mine\(host\))\}:? ?([^"]+)"', job):
            kinds.add("claim released" if "claim released" in text else re.match(r"[a-z ]+", text).group().strip())
        self.assertEqual(settled | held | yours, kinds)
        start = next(line for line in all_rules().splitlines() if "sd reports list" in line)
        self.assertIn("latest `night-triage on` note", start)
        self.assertIn("under 24 h old", start)
        for kind in settled | held:
            with self.subTest(named=kind):
                self.assertIn(f"`{kind}`", start)
        for kind in yours:
            with self.subTest(left_out=kind):
                self.assertNotIn(kind, start)
        self.assertIn("any other leaves it yours", start)
        self.assertIn("teammates", start)

    def test_the_condensed_prompt_keeps_every_rule(self):
        # sd:13539 review round 1: condensing shared.md dropped rules; each
        # phrase is one rule the 26 KB prompt held, kept in either file.
        source = all_rules()
        for phrase in (
            "calibrated to that file", "fact or decision plus reason", "`.claude/rules/` past 100 lines",
            "never as decoration", "`total_count: 0`", "reporter-facing comments only",
            "if the check changed, say why", "fail-first DOM test", "probe until clear",
            "ask only where options differ in money, risk or a ruling", "recommend delete or reuse first",
            "(releases, approval chains, sign-offs)", "fold a new action into an existing verb",
            "`sd-db repo runner-merge <path> manual|auto`", "takes every ready item, filed item and builder",
            "then only items of its area", "an unchanged caller or consumer it breaks",
            "not a review round", "outside the threat model", "in the Status or PR thread",
            "`~/repos/system/docs/local-ci-rollout.md`", "`-C` first and once", "in its `design.md` or PR body",
            "subnormal", "cite a deferred advisory", "`AURA_REPO`", "`GENAI_TRACES_HOME`",
            "`aura-local:instrumented`", "open an upstream PR unasked", "imported from the built pptx",
            "`.gitignore` line", "`~/.agents/skills/hallmark`", "a plugin key",
            "a hub session does not enqueue a satellite-hosted lane", "its result in the job's report",
            "`! <interpreter> <path>`", "means it hung", "`external_reviews`", "keep each raw reply",
            "unlimited", "`~/repos/<org>/<repo>`", "only a reader may be replaced", "without asking",
            "even one the bulk root names", "with no codex review", "to fix fail-first", "no pre-enqueue gate",
            "build no hand-run chains", "`hub_unavailable`", "never again after a push",
            "a builder never pushes to a branch handed to the lane", "concurrency work on Opus",
            "`make test SUITE=<name>`",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, source)

    def test_a_worktree_removed_by_hand_keeps_its_ignored_files(self):
        # sd:14633: `git worktree remove` deletes ignored files with the
        # tree; an .env or a local database there is not rebuildable.
        shared = (FOLDER / "prompt/shared.md").read_text()
        line = next((line for line in shared.splitlines() if "removing a merged worktree by hand" in line), "")
        for word in ("`git status --ignored`", "not build output"):
            with self.subTest(word=word):
                self.assertIn(word, line)

    def test_the_recommended_option_names_the_design_it_leads_to(self):
        # sd:14634: a bare "(Recommended)" label leaves the operator to
        # guess what the choice builds; the option says it.
        shared = (FOLDER / "prompt/shared.md").read_text()
        line = next(line for line in shared.splitlines() if line.startswith("Ask one question at a time"))
        self.assertIn('"(Recommended)" and naming the design it leads to', line)

    def test_a_routine_ruling_states_what_it_costs_if_wrong(self):
        # sd:14635: the operator vetoes a routine ruling only when they
        # see what a wrong one would cost.
        shared = (FOLDER / "prompt/shared.md").read_text()
        line = next(line for line in shared.splitlines() if "Record each routine decision" in line)
        self.assertIn("what it costs if wrong", line)

    def test_no_command_prints_a_process_environment(self):
        # sd:14554: a session's pgrep -fl printed a process environment,
        # five credentials, into its transcript. Every tool reads it.
        shared = (FOLDER / "prompt/shared.md").read_text()
        line = next((line for line in shared.splitlines() if "`pgrep -fl`" in line), "")
        for word in ("Never", "`pgrep -a`", "`ps e`", "`ps -E`", "`pgrep -x NAME`", "`pgrep -q`"):
            with self.subTest(word=word):
                self.assertIn(word, line)

    def test_other_machines_are_reached_through_the_database(self):
        # sd:7324: a remote session gave no reply path and refused persistence edits; every
        # cross-machine hop is a database row a job or session on the receiver reads.
        source = all_rules()
        self.assertNotIn("SendMessage", source.partition("# Other machines")[2].partition("\n# ")[0])
        self.assertNotIn("work-<repo>", source)
        lines = source.splitlines()
        lane = next((line for line in lines if "lane failure" in line.lower()), "")
        self.assertIn("followup", lane)
        self.assertNotIn("SendMessage", lane)
        general = next((line for line in lines if line.startswith("Reach another machine")), "")
        self.assertIn("database", general)
        self.assertIn("never SSH", general)
        hub = next((line for line in lines if "--ref hub:" in line), "")
        for word in ("mail", "Notion", "Drive", "in_progress", "sd task show"):
            self.assertIn(word, hub)
        # sd:12227: the work satellite holds its own Slack plugin login, so
        # Slack goes to the hub only where a satellite has none.
        self.assertIn("Slack only where", hub)
        self.assertNotIn("mail, Slack", hub)
        self.assertTrue(any("--belongs-to" in line and "system or pack" in line for line in lines), lines)
        self.assertTrue(any("refresh.request" in line for line in lines), lines)

    def test_a_live_satellite_session_may_answer_a_read_only_diagnosis_as_a_note(self):
        # sd:7430: one remote-session use stays: a read-only diagnosis whose answer is a note.
        source = all_rules()
        lines = source.partition("# Other machines")[2].partition("\n# ")[0].splitlines()
        line = next((line for line in lines if "read-only diagnosis" in line), "")
        for words in ("live", "note on the item", "never the record"):
            self.assertIn(words, line)

    def test_builder_cap_is_one_bundle_per_repo(self):
        # sd:8159: the dispatcher starts one build bundle per repo (pack sd:8158).
        source = all_rules()
        line = next((l for l in source.splitlines() if "code-writing builders" in l), "")
        self.assertIn("1 build bundle per repo", line)
        self.assertNotIn("3 per repo", line)

    def test_builder_cap_is_four_per_machine(self):
        # sd:10911: the machine cap is 4 since 2026-11-26 (operator; was 8, sd:9939).
        source = all_rules()
        line = next((l for l in source.splitlines() if "code-writing builders" in l), "")
        self.assertIn("at most 4 code-writing builders", line)
        self.assertIn("`sd.machine_cap`", line)

    def test_tests_and_runs_write_to_the_system_disk(self):
        # sd:8243: operator ruling 2026-11-09; a NAS share is no place for test or run output.
        source = all_rules()
        line = next((l for l in source.splitlines() if "what tests and runs write" in l), "")
        self.assertIn("on the system disk", line)
        self.assertIn("never a NAS share", line)

    def test_claim_an_item_when_picked(self):
        # sd:8357: the Suggested list hides only claimed items; claim at pick time.
        source = all_rules()
        section = source.partition("# Parallel work")[2].partition("\n# ")[0]
        line = next((l for l in section.splitlines() if l.startswith("Set an item in_progress")), "")
        self.assertIn("when you pick it", line)
        self.assertIn("not when the build starts", line)


if __name__ == "__main__":
    unittest.main()
