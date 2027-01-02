#!/usr/bin/env python3
"""scan-for-secrets.sh finds its own folder however it is invoked (sd:1915).

`critical`, `mask` and `prune` change to `$HOME` before they scan. A relative
`$0` resolved after that change points nowhere, and the script then failed to
source `lib/config.sh`. Cron runs it by an absolute path, so only a hand-typed
relative invocation, or a relative symlink, showed the fault.

Every case runs `prune` without `--apply` against an empty temporary `$HOME`,
so nothing is deleted and the operator's config is never read.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

FOLDER = Path(__file__).resolve().parent.parent
REPO = FOLDER.parent
SCRIPT = FOLDER / "scan-for-secrets.sh"


def setUpModule() -> None:
    """Every run inherits an empty scratch root, so none reaches a live
    session's scratchpad; a test that plants one names its own (sd:16827)."""
    scratch = tempfile.TemporaryDirectory(prefix="s4s-scratch.")
    unittest.addModuleCleanup(scratch.cleanup)
    unittest.enterModuleContext(mock.patch.dict(os.environ, S4S_SCRATCH_ROOTS=scratch.name))


class ScratchRoots(unittest.TestCase):
    """sd:16827: `mask --apply` with no S4S_SCRATCH_ROOTS rewrites every live
    session's scratchpad, as those are not under $HOME (sd:16789)."""

    def test_an_invocation_that_names_no_roots_stays_in_a_disposable_one(self) -> None:
        # First, as a mask run without it would reach this machine's sessions.
        default = Path(os.environ.get("S4S_SCRATCH_ROOTS", "/"))
        self.assertTrue(default.name.startswith("s4s-scratch."), default)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "home").mkdir()
            outside = root / "outside/claude-501/project/session/scratchpad/notes.md"
            outside.parent.mkdir(parents=True)
            before = "token ghp_" + "Zq7" * 12 + "\n"
            outside.write_text(before, encoding="utf-8")
            # $TMPDIR is a root of the script's own default.
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"),
                       TMPDIR=str(root / "outside"))
            for roots, kept in (({}, True), ({"S4S_SCRATCH_ROOTS": str(root / "outside")}, False)):
                with self.subTest(roots=roots):
                    done = subprocess.run(["sh", str(SCRIPT), "mask", "--apply"], cwd=root, env={**env, **roots},
                                          capture_output=True, text=True, timeout=120)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertEqual(outside.read_text() == before, kept, done.stdout)


class RelativeInvocation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = dict(os.environ)
        self.env["HOME"] = str(self.home)
        self.env["SYSTEM_TOOLS_CONFIG"] = str(self.tmp / "config")
        self.env.pop("S4S_CONF", None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_prune(self, script: str, cwd: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["sh", script, "prune"],
            cwd=cwd,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def assert_clean_run(self, result: subprocess.CompletedProcess) -> None:
        self.assertNotIn("config.sh", result.stderr)
        self.assertNotIn("No such file or directory", result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no prune dirs present", result.stdout)

    def test_relative_path_from_repository_root(self) -> None:
        result = self.run_prune("local-scan-for-secrets/scan-for-secrets.sh", REPO)
        self.assert_clean_run(result)

    def test_relative_path_to_a_relative_symlink(self) -> None:
        # local-bin-links links the script into a bin folder; the link target
        # here is relative too, so both hops must resolve before the cd.
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        link = bin_dir / "scan-for-secrets.sh"
        link.symlink_to(os.path.relpath(SCRIPT, bin_dir))
        result = self.run_prune("bin/scan-for-secrets.sh", self.tmp)
        self.assert_clean_run(result)


class CleanupPaths(unittest.TestCase):
    """sd:16696: the plan split find's output on newlines, so one file named
    `old<newline>name` was two entries: the counts were wrong, and the
    deletion took another file of the name on the second line."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.env = {**os.environ, "HOME": str(self.home), "SYSTEM_TOOLS_CONFIG": str(self.home / "config")}
        self.env.pop("S4S_CONF", None)

    def cleanup(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=60)

    def file(self, name: str, days: int = 0) -> Path:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic\n")
        os.utime(path, (time.time() - days * 86400,) * 2)
        return path

    def test_retention_counts_and_deletes_each_whole_name(self) -> None:
        # The second line of the newline name is a path of its own, which a
        # split plan deleted though it is in no session folder.
        old = [self.file(f".codex/sessions/{name}", 40) for name in
               ("plain.jsonl", "with space.jsonl", "a\nkeep.txt", "sub/deep\n\nname.jsonl")]
        kept = [self.file("keep.txt", 40), self.file(".codex/sessions/new.jsonl", 1)]
        dry = self.cleanup("prune")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertRegex(dry.stdout, r"would prune 4 file\(s\), \d+K \(dry run")
        self.assertTrue(all(path.exists() for path in old + kept))
        applied = self.cleanup("prune", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertRegex(applied.stdout, r"  pruned 4 file\(s\), \d+K\n")
        self.assertEqual([path for path in old if path.exists()], [])
        self.assertTrue(all(path.exists() for path in kept))
        self.assertFalse((self.home / ".codex/sessions/sub").exists(), "an emptied folder stays")

    def test_each_folder_keeps_its_own_retention(self) -> None:
        self.file(".codex/sessions/ten.jsonl", 10)
        self.file(".codex/shell_snapshots/ten.sh", 10)
        self.assertIn("would prune 1 file(s)", self.cleanup("prune").stdout)

    def test_derived_build_dirs_are_counted_and_removed_whole(self) -> None:
        built = [self.file(f"repos/{name}/.next/out.js").parent for name in ("plain", "with space", "a\nrepos/mine")]
        # What a split plan named in place of the third: `repos/mine/.next`
        # is a build directory too, but this one is the link's target's.
        mine = self.file("elsewhere/source.txt")
        (self.home / "repos/mine").mkdir()
        (self.home / "repos/mine/.next").symlink_to(mine.parent)
        vendored = self.file("repos/plain/node_modules/pkg/.next/out.js")
        dry = self.cleanup("mask")
        self.assertEqual(dry.returncode, 2, dry.stderr)
        self.assertRegex(dry.stdout, r"  would remove 3 build dir\(s\), \d+K \(dry run; add --apply\)\n")
        applied = self.cleanup("mask", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("  removed 3 build dir(s)\n", applied.stdout)
        self.assertEqual([path for path in built if path.exists()], [])
        self.assertTrue((self.home / "repos/mine/.next").is_symlink())
        self.assertTrue(mine.exists() and vendored.exists())

    def test_no_build_dir_message_shows_the_path_above_it(self) -> None:
        # sd:16828: a project's folder names are private, and shared output
        # quoted them, from this script's lines and from rm's own errors.
        label = "private-label"
        self.file(f"repos/{label}/gone/.build/out.o")
        held = self.file(f"repos/{label}/held\nrm: {label}/.next/sub/{label}.js").parent
        held.chmod(0o555)
        self.addCleanup(held.chmod, 0o755)
        dry = self.cleanup("mask")
        self.assertEqual(dry.returncode, 2, dry.stderr)
        self.assertRegex(dry.stdout, r"  would remove 2 build dir\(s\), \d+K \(dry run")
        applied = self.cleanup("mask", "--apply")
        self.assertEqual(applied.returncode, 1, applied.stdout)
        self.assertIn("  removed 1 build dir(s)\n", applied.stdout)
        self.assertRegex(applied.stderr, r"  could not delete a \.next dir in repos: Permission denied")
        held.chmod(0)
        unread = self.cleanup("mask")
        self.assertRegex(unread.stdout, r"  would remove 1 build dir\(s\), at least \d+K \(dry run")
        for result in (dry, applied, unread):
            self.assertNotIn(label, result.stdout + result.stderr)

    def test_a_deletion_that_fails_is_reported_and_not_counted(self) -> None:
        self.file(".codex/sessions/gone.jsonl", 40)
        held = self.file(".codex/sessions/held/stays.jsonl", 40)
        held.parent.chmod(0o555)
        self.addCleanup(held.parent.chmod, 0o755)
        applied = self.cleanup("prune", "--apply")
        self.assertEqual(applied.returncode, 1, applied.stdout)
        self.assertIn("  pruned 1 file(s)", applied.stdout)
        self.assertEqual(applied.stderr, "  could not delete a file in .codex/sessions: Permission denied\n")

    def test_no_prune_error_shows_a_credential_a_path_holds(self) -> None:
        # The nightly report quotes these errors. The second value has no known
        # prefix and no export, so nothing could mask it by its text.
        for key in ("ghp_" + "Zq7" * 12, "synthetic-store-value"):
            with self.subTest(key=key):
                self.shut(f".codex/sessions/{key}")
                self.shut(f".codex/sessions/a\nfind: {key}")
                held = self.file(f".gemini/tmp/{key}/{key}.jsonl", 40)
                held.parent.chmod(0o555)
                self.addCleanup(held.parent.chmod, 0o755)
                for args in (("prune",), ("prune", "--apply")):
                    result = self.cleanup(*args)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertNotIn(key, result.stdout + result.stderr)
                    self.assertIn("could not read all of .codex/sessions: Permission denied\n", result.stderr)
                self.assertIn("could not delete a file in .gemini/tmp: Permission denied\n", result.stderr)

    def test_a_find_error_with_no_known_reason_shows_none_of_its_text(self) -> None:
        self.file(".codex/sessions/new.jsonl")
        stub = self.file("bin/find")
        stub.write_text("#!/bin/sh\necho 'find: File system loop detected; synthetic-store-value' >&2\nexit 1\n")
        stub.chmod(0o755)
        self.env["PATH"] = f"{stub.parent}:{self.env['PATH']}"
        result = self.cleanup("prune")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "  could not read all of .codex/sessions: find exited 1\n")

    def shut(self, name: str) -> Path:
        """A folder find cannot read, opened again for the cleanup."""
        folder = self.home / name
        folder.mkdir(parents=True)
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o755)
        return folder

    def test_a_folder_it_cannot_read_is_not_nothing_to_prune(self) -> None:
        # sd:16718: find's errors went to /dev/null, so this read as clean.
        self.shut(".codex/sessions/shut")
        for args in (("prune",), ("prune", "--apply")):
            with self.subTest(args=args):
                result = self.cleanup(*args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("nothing past retention\n", result.stdout)
                self.assertRegex(result.stderr, r"could not read all of \.codex/sessions: Permission denied")

    def test_a_session_folder_under_an_unreadable_one_is_not_absent(self) -> None:
        self.file(".codex/sessions/old.jsonl", 40)
        (self.home / ".codex").chmod(0)
        self.addCleanup((self.home / ".codex").chmod, 0o755)
        result = self.cleanup("prune")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("no prune dirs present", result.stdout)

    def test_what_could_be_read_is_still_pruned(self) -> None:
        old = self.file(".codex/sessions/old.jsonl", 40)
        self.shut(".codex/sessions/shut")
        applied = self.cleanup("prune", "--apply")
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertIn("  pruned 1 file(s)", applied.stdout)
        self.assertFalse(old.exists())
        self.assertEqual(applied.stderr.count("could not read all"), 1, applied.stderr)

    def test_a_file_gone_during_the_scan_is_no_error(self) -> None:
        # A live tool deletes its own files; the stub find reports one gone.
        self.file(".codex/sessions/old.jsonl", 40)
        stub = self.file("bin/find")
        stub.write_text("#!/bin/sh\n/usr/bin/find \"$@\"\n"
                        "printf 'find: .codex/sessions/a\\nb: No such file or directory\\n' >&2\nexit 1\n")
        stub.chmod(0o755)
        self.env["PATH"] = f"{stub.parent}:{self.env['PATH']}"
        result = self.cleanup("prune", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        stub.write_text("#!/bin/sh\nkill -9 $$\n")
        self.assertEqual(self.cleanup("prune").returncode, 1)

    def test_an_unreadable_folder_fails_mask_after_it_masked(self) -> None:
        token = "ghp_" + "Zq7" * 12
        session = self.file(".codex/sessions/new.jsonl")
        session.write_text(token + "\n")
        self.shut("repos/shut")
        dry = self.cleanup("mask")
        self.assertEqual(dry.returncode, 1, dry.stdout + dry.stderr)
        self.assertIn("would mask", dry.stdout)
        self.assertNotIn("none found", dry.stdout)
        applied = self.cleanup("mask", "--apply")
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertNotIn(token, session.read_text())
        # Nothing left to mask: the run still fails for the folder.
        self.assertEqual(self.cleanup("mask", "--apply").returncode, 1)

    def test_nothing_to_clean_exits_zero(self) -> None:
        self.file(".codex/sessions/new.jsonl", 1)
        clean = self.cleanup("mask")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertIn("nothing past retention", clean.stdout)
        self.assertIn("none found", clean.stdout)


class UrlCredentials(unittest.TestCase):
    """A URL's userinfo cannot hold `[` or `]` (RFC 3986, 3.2.1), so the
    bracketed grammar line `scheme://[user[:password]@]host` is not a
    credential (sd:2591); a real `user:password@` still is."""

    def scan(self, text: str, path: str, *mode: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "home").mkdir()
            (root / "tree").mkdir()
            (root / "tree" / "remote.py").write_text(text, encoding="utf-8")
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path)
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), *mode], cwd=root / "tree", env=env,
                                  capture_output=True, text=True, timeout=120)

    #: The scan uses ripgrep when PATH has it and `grep -E` otherwise; the
    #: gate's PATH has no ripgrep. Both are checked where both exist.
    SEARCHERS = {"inherited PATH": os.environ.get("PATH", "/usr/bin:/bin"), "grep -E": "/usr/bin:/bin"}

    def test_a_bracketed_grammar_line_is_not_a_finding(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan("#: `scheme://[user[:password]@]host[:port]/path`, the URL form of a remote.\n", path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("embedded credentials", result.stdout)

    def test_a_url_with_a_password_is_still_a_finding(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                # Joined here, so this file is not a finding of the repository scan.
                result = self.scan("REMOTE = 'https://alice:" + "correct-horse-battery@example.test/repo.git'\n", path)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("URL with embedded credentials", result.stdout)


    def test_scan_names_the_cwd_scan_and_a_bare_call_still_scans(self) -> None:
        # The s4s alias calls the script bare. `scan` lets callers name the
        # cwd scan now, so a later change that makes a bare call print
        # usage breaks no caller that moved to `scan` (sd:11478).
        path = self.SEARCHERS["grep -E"]
        text = "REMOTE = 'https://alice:" + "correct-horse-battery@example.test/r.git'\n"
        for mode in (("scan",), ()):
            with self.subTest(mode=mode):
                result = self.scan(text, path, *mode)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("URL with embedded credentials", result.stdout)


class IdentifierExports(unittest.TestCase):
    """A `*_KEY_ACCOUNT` export holds an account email, not a key (sd:6321).

    The name contains `KEY`, so the env pass searched for the email and the
    weekly scan failed with "YOURS: $..._KEY_ACCOUNT found in: ...".
    """

    #: Joined here, so this file is not a finding of the repository scan.
    SECRET = "sk-" + "Zq7" * 12

    def scan(self, path: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "home" / ".config" / "shell").mkdir(parents=True)
            (root / "tree").mkdir()
            (root / "home" / ".config" / "shell" / "env.sh").write_text(
                'export EXAMPLE_KEY_ACCOUNT="alice@example.test"\n'
                'export EXAMPLE_API_KEY="%s"\n' % self.SECRET, encoding="utf-8")
            (root / "tree" / "notes.json").write_text(
                '{"email": "alice@example.test", "pasted": "%s"}\n' % self.SECRET, encoding="utf-8")
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path)
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), "scan"], cwd=root / "tree", env=env,
                                  capture_output=True, text=True, timeout=120)

    SEARCHERS = UrlCredentials.SEARCHERS

    def test_an_account_email_export_is_not_a_key(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path)
                self.assertNotIn("EXAMPLE_KEY_ACCOUNT", result.stdout + result.stderr)

    def test_an_api_key_export_is_still_yours(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path)
                self.assertIn("YOURS: $EXAMPLE_API_KEY found in", result.stdout)


class Base64DataUri(unittest.TestCase):
    """sd:9066: an AWS ASIA pattern matched JPEG bytes inside a base64
    `data:` URI in a dashboard HTML. A match inside such a payload is image
    data, not a key; the same value outside the payload is still a finding."""

    scan = UrlCredentials.scan
    # Joined here, so this file is not a finding of the repository scan.
    KEY = "ASIA" + "QWERTYUIOPASDFGH"

    def test_a_match_inside_a_data_uri_payload_is_not_a_finding(self) -> None:
        uri = f"data:image/jpeg;base64,/9j/4AAQSkZJRg+{self.KEY}abc/def=="
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f'<img src="{uri}" alt="x">\n', path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("AWS temporary", result.stdout)

    def test_the_same_value_outside_the_payload_is_a_finding(self) -> None:
        uri = f"data:image/jpeg;base64,/9j/4AAQ{self.KEY}xyz"
        texts = {
            "plain": f"AWS_ACCESS_KEY_ID={self.KEY}\n",
            "beside a data uri": f'<img src="{uri}"> key {self.KEY}\n',
            "not base64": f'<a href="data:text/plain,{self.KEY}">\n',
        }
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for name, text in texts.items():
                with self.subTest(searcher=searcher, text=name):
                    result = self.scan(text, path)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("AWS temporary", result.stdout)


class HuggingFaceToken(unittest.TestCase):
    """sd:4698: a Hugging Face token is hf_ and 34 letters or digits; a longer
    hf_ identifier in a Codex log is not one."""

    scan = UrlCredentials.scan
    # Joined here, so this file is not a finding of the repository scan.
    TOKEN = "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz01234567"

    def test_a_longer_hf_identifier_is_not_a_finding(self) -> None:
        identifier = "hf_" + "a1B2c3D4" * 8 + "x"
        self.assertEqual(len(identifier), 68)
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f'{{"id": "{identifier}"}}\n', path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("Hugging Face token", result.stdout)

    def test_a_token_is_a_finding(self) -> None:
        """Also after a JSON `\\n` escape, as a session log holds it: the
        boundary is on the right only, since `n` before the token is a word
        character."""
        self.assertEqual(len(self.TOKEN), 37)
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for text in (f"HF_TOKEN={self.TOKEN}\n", f'{{"text": "a = 1\\n{self.TOKEN}\\n"}}\n'):
                with self.subTest(searcher=searcher, text=text[:8]):
                    result = self.scan(text, path)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("Hugging Face token", result.stdout)

    def test_a_token_before_non_ascii_text_is_a_finding(self) -> None:
        """The boundary is ASCII: ripgrep, and grep -E in a UTF-8 locale, count
        a CJK letter as a word character, so the token hid before one (codex
        review)."""
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher), mock.patch.dict(os.environ, {"LC_ALL": "en_US.UTF-8"}):
                result = self.scan(f"# {self.TOKEN}是访问令牌\n", path)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Hugging Face token", result.stdout)

    def test_a_token_before_an_underscore_or_at_the_end_is_a_finding(self) -> None:
        """Only a letter or digit after it makes a longer word: `\\b` counted
        `_` as one, and Markdown emphasis hid the token (lane review)."""
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for text in (f"*_{self.TOKEN}_*\n", f"__{self.TOKEN}__\n", f"HF_TOKEN={self.TOKEN}"):
                with self.subTest(searcher=searcher, text=text[:4]):
                    result = self.scan(text, path)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("Hugging Face token", result.stdout)

    def test_a_token_before_a_letter_is_not_a_finding(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f"id = {self.TOKEN}x\n", path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mask_rewrites_the_token_and_not_the_character_after_it(self) -> None:
        body = re.search(r"^PATTERNS='(.*?)'$", SCRIPT.read_text(), re.S | re.M).group(1)
        mod = load_mask_files()
        pats = mod.parse_patterns(body)
        for after in (b'"', b"_", b""):
            with self.subTest(after=after):
                data = b'k = "x' + self.TOKEN.encode() + after
                new, _, pcount, _ = mod.masked(data, [], pats)
                self.assertEqual(pcount, 1)
                self.assertEqual(new, b'k = "x' + mod.fit(mod.MARK, 37) + after)
        new, _, pcount, _ = mod.masked(self.TOKEN.encode() + b"x", [], pats)
        self.assertEqual(pcount, 0)


class OpenAIKey(unittest.TestCase):
    """sd:4707: every real OpenAI key holds the marker T3BlbkFJ (base64 of
    "OpenAI"), at any length; an sk-proj- or sk- string without it, as agent
    logs copy from test suites, is no finding. Forms: gitleaks openai-api-key."""

    scan = UrlCredentials.scan
    # Joined here, so this file is not a finding of the repository scan.
    PREFIX, MARK = "sk-" + "proj-", "T3Blbk" + "FJ"
    OLD = PREFIX + "Ab3_xY9-cD" * 2 + MARK + "eF5-gH7_iJ" * 2
    KEY = PREFIX + "Ab3_xY9-cD" * 7 + "Ab3_" + MARK + "eF5-gH7_iJ" * 7 + "eF5A"
    LEGACY = "sk-" + "Ab3xY9cD12" * 2 + MARK + "eF5gH7iJ34" * 2
    UNMARKED = (PREFIX + "abcDEF12" * 4, PREFIX + "a_b-" * 28, "sk-" + "Ab3xY9cD12" * 5)

    def test_a_string_without_the_marker_is_not_a_finding(self) -> None:
        self.assertEqual([len(s) for s in self.UNMARKED], [40, 120, 53])
        texts = [t for s in self.UNMARKED for t in (f"{s}\n", f'"{s}"\n', f"{s}_\n")]
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for text in texts:
                with self.subTest(searcher=searcher, text=text[:1] + str(len(text))):
                    result = self.scan(text, path)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_key_with_the_marker_is_a_finding(self) -> None:
        """The old 48-character project key, the current 156-character one,
        and the legacy sk- key; plain, quoted before `_`, and at the end of a
        file without a newline."""
        self.assertEqual([len(self.OLD), len(self.KEY), len(self.LEGACY)], [56, 164, 51])
        cases = [(k, label) for k, label in ((self.OLD, "OpenAI project API key"),
                                             (self.KEY, "OpenAI project API key"),
                                             (self.LEGACY, "OpenAI API key (legacy)"))]
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for key, label in cases:
                for text in (f"{key}\n", f'"{key}_"\n', f"OPENAI_API_KEY={key}"):
                    with self.subTest(searcher=searcher, length=len(key), text=text[:1]):
                        result = self.scan(text, path)
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn(label, result.stdout)

    def test_mask_rewrites_a_key_and_not_an_unmarked_string(self) -> None:
        body = re.search(r"^PATTERNS='(.*?)'$", SCRIPT.read_text(), re.S | re.M).group(1)
        mod = load_mask_files()
        pats = mod.parse_patterns(body)
        for unmarked in self.UNMARKED:
            with self.subTest(length=len(unmarked)):
                _, _, pcount, _ = mod.masked(f'k = "{unmarked}"'.encode(), [], pats)
                self.assertEqual(pcount, 0)
        for key in (self.OLD, self.KEY, self.LEGACY):
            with self.subTest(length=len(key)):
                new, _, pcount, _ = mod.masked(f'k = "{key}"'.encode(), [], pats)
                self.assertEqual(pcount, 1)
                self.assertEqual(new, b'k = "' + mod.fit(mod.MARK, len(key)) + b'"')

    # sd:4709: the service account and admin keys, in gitleaks' 74 and 58 forms.
    SVCACCT = "sk-" + "svcacct-" + "Ab3_xY9-cD" * 7 + "Ab3_" + MARK + "eF5-gH7_iJ" * 7 + "eF5A"
    ADMIN = "sk-" + "admin-" + "Ab3_xY9-cD" * 5 + "Ab3_xY9-" + MARK + "eF5-gH7_iJ" * 5 + "eF5-gH7A"
    OTHER_KINDS = ((SVCACCT, "OpenAI service account key"), (ADMIN, "OpenAI admin key"))

    def test_a_service_account_or_admin_key_is_a_finding(self) -> None:
        self.assertEqual([len(self.SVCACCT), len(self.ADMIN)], [167, 133])
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for key, label in self.OTHER_KINDS:
                for text in (f"{key}\n", f'"{key}_"\n', f"OPENAI_ADMIN_KEY={key}"):
                    with self.subTest(searcher=searcher, label=label, text=text[:1]):
                        result = self.scan(text, path)
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn(label, result.stdout)

    def test_an_unmarked_service_account_or_admin_string_is_not_a_finding(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for key, _ in self.OTHER_KINDS:
                unmarked = key.replace(self.MARK, "xxxxxxxx")
                with self.subTest(searcher=searcher, prefix=key[:6]):
                    result = self.scan(f'"{unmarked}"\n', path)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mask_rewrites_a_service_account_or_admin_key(self) -> None:
        body = re.search(r"^PATTERNS='(.*?)'$", SCRIPT.read_text(), re.S | re.M).group(1)
        mod = load_mask_files()
        pats = mod.parse_patterns(body)
        for key, _ in self.OTHER_KINDS:
            with self.subTest(prefix=key[:6]):
                new, _, pcount, _ = mod.masked(f'k = "{key}"'.encode(), [], pats)
                self.assertEqual(pcount, 1)
                self.assertEqual(new, b'k = "' + mod.fit(mod.MARK, len(key)) + b'"')
                _, _, pcount, _ = mod.masked(key.replace(self.MARK, "xxxxxxxx").encode(), [], pats)
                self.assertEqual(pcount, 0)


class FixtureFingerprints(unittest.TestCase):
    """sd:4692: a pattern finding whose matched value's sha256 is listed in
    <config>/scan-for-secrets/fixture-fingerprints is a known fake key and is
    dropped; any other finding stands, and no list changes nothing."""

    # Joined here, so this file is not a finding of the repository scan.
    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"
    OTHER = "hf_" + "UnlistedValueTheScanMustReport4200"

    def scan(self, text: str, path: str, fingerprints: str | None) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "home").mkdir()
            (root / "tree").mkdir()
            (root / "tree" / "session.jsonl").write_text(text, encoding="utf-8")
            if fingerprints is not None:
                (root / "config" / "scan-for-secrets").mkdir(parents=True)
                (root / "config" / "scan-for-secrets" / "fixture-fingerprints").write_text(fingerprints)
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path)
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), "scan"], cwd=root / "tree", env=env,
                                  capture_output=True, text=True, timeout=120)

    @staticmethod
    def fingerprint(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def test_a_listed_fixture_key_is_skipped(self) -> None:
        """A vendor token, and a URL's user and password (its `\\s` is
        rewritten for `grep -E`)."""
        url = "https://fixture-user:" + "notARealSecret9@"
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for value, text in ((self.FAKE, self.FAKE), (url, url + "example.test/repo")):
                with self.subTest(searcher=searcher, value=value[:8]):
                    result = self.scan(f'{{"key": "{text}"}}\n', path, self.fingerprint(value) + "\n")
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("skipped 1 finding whose value is a listed fixture key", result.stdout)
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_an_unlisted_key_in_the_same_file_still_fails(self) -> None:
        """Blank and comment lines in the list skip nothing."""
        listed = f"# fixture keys\n\n{self.fingerprint(self.FAKE)}\n"
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f"{self.FAKE}\n{self.OTHER}\n", path, listed)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("session.jsonl:2:", result.stdout)
                self.assertNotIn("session.jsonl:1:", result.stdout)
                self.assertNotIn(self.OTHER, result.stdout + result.stderr)

    def test_no_list_changes_nothing(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f"{self.FAKE}\n", path, None)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("session.jsonl:1:", result.stdout)
                self.assertNotIn("listed fixture key", result.stdout)

    # The class (lane review): a pattern whose match is not the whole secret.
    # Listing a fake one's match would hide every real secret that shares it.

    def test_a_listed_private_key_header_still_reports_a_key_with_another_body(self) -> None:
        header = "-----BEGIN RSA " + "PRIVATE KEY-----"
        key = f"{header}\nMIIEowIBAAKCAQEAuniqueRealBodyLine0123456789\n-----END RSA " + "PRIVATE KEY-----\n"
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(key, path, self.fingerprint(header) + "\n")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("private key material", result.stdout)
                self.assertNotIn("listed fixture key", result.stdout)

    def test_a_listed_authorization_match_still_reports_a_longer_value(self) -> None:
        """The value stops at the first `=` or base64url character, so the
        match can be a cut-short part of the real value."""
        fake = "Authorization: Bearer " + "QmFzZTY0Rml4dHVyZVZhbHVlMDEy" + "="
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f"{fake}-theRestOfARealToken_xyz\n", path, self.fingerprint(fake) + "\n")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("session.jsonl:1:", result.stdout)
                self.assertNotIn("listed fixture key", result.stdout)

    def test_a_listed_value_inside_a_longer_secret_is_still_reported(self) -> None:
        """Codex: a full-value pattern's match stops where its class stops, so
        it can be a slice of a longer secret. The skip needs a delimiter on
        both sides of every occurrence in the line; a JSON `\\n` escape and a
        quote are delimiters."""
        listed = self.fingerprint(self.FAKE) + "\n"
        cases = [(f"postgres://u:{self.FAKE}-different-password@db.example.test/app\n", 2),
                 (f"secret=xyz{self.FAKE}\n", 2),
                 (f"postgres://u:{self.FAKE},different-password@db.example.test/app\n", 2),
                 (f'{{"secret": "prefix\\\\n{self.FAKE}"}}\n', 2),
                 (f'{{"text": "a = 1\\n{self.FAKE}\\n"}}\n', 0),
                 (f"password={self.FAKE}\\\n", 2),
                 (f"https://u:{self.FAKE},`tail@db.example.test\n", 2),
                 (f'url=postgres://user:"{self.FAKE}"suffix@db.example.test/app\n', 2),
                 (f'secret=prefix"{self.FAKE}"\n', 2),
                 (f"key = '{self.FAKE}'\n", 0)]
        for searcher, path in UrlCredentials.SEARCHERS.items():
            for text, code in cases:
                with self.subTest(searcher=searcher, text=text[:14]):
                    result = self.scan(text, path, listed)
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertNotIn(self.FAKE, result.stdout + result.stderr)

    def test_a_listed_url_credential_with_a_later_at_sign_is_still_reported(self) -> None:
        """The URL entry ends at the first `@`; a raw `@` after it in the same
        run can extend the password."""
        url = "https://alice:" + "fixtureSecret9@"
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(f"{url}remaining@example.test/repo\n", path, self.fingerprint(url) + "\n")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("listed fixture key", result.stdout)

    def test_every_pattern_is_full_value_or_always_kept(self) -> None:
        """The enumeration: each PATTERNS entry is in FULL_VALUE_PATTERNS, the
        only ones a fingerprint may skip, or is one of the two kept ones. A new
        pattern fails here until it is placed."""
        text = SCRIPT.read_text()

        def block(name: str) -> list[str]:
            body = re.search(rf"^{name}='(.*?)'$", text, re.S | re.M).group(1)
            return body.splitlines()

        patterns, full = block("PATTERNS"), block("FULL_VALUE_PATTERNS")
        self.assertLessEqual(set(full), set(patterns))
        kept = [p for p in patterns if p not in full]
        self.assertEqual(2, len(kept), kept)
        self.assertTrue(kept[0].startswith("-----BEGIN"), kept)
        self.assertTrue(kept[1].startswith("[Aa]uthorization"), kept)


class CriticalSkipsTestFiles(unittest.TestCase):
    """sd:5493: the weekly critical scan skips test files and fixture folders, so a new fake key in a test does
    not fail the Monday run; the same key in source still does."""

    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"

    def test_a_key_in_a_test_file_is_skipped_and_in_source_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            repo = home / "repos" / "owner" / "project"
            # `test/` is JavaScript's folder name; its fixtures failed the weekly run (sd:13133).
            files = ["tests/a.py", "tools/test_b.py", "pkg/c_test.go", "fixtures/d.json",
                     "poc/cli/test/helpers/f.js", "src/e.py"]
            for name in files:
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(f'key = "{self.FAKE}"\n')
            # A tests folder two levels down: an unquoted loop let the shell expand repos/**/tests to it, and the
            # glob then no longer reached the deeper one above.
            (home / "repos" / "owner" / "tests").mkdir()
            (home / "repos" / "owner" / "tests" / "x.py").write_text(f'key = "{self.FAKE}"\n')
            (home / ".zshrc").write_text(f'export KEY="{self.FAKE}"\n')
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"))
            env.pop("S4S_CONF", None)
            result = subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                    capture_output=True, text=True, timeout=300)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 2, out)
        self.assertIn("repos/owner/project/src/e.py", out)
        self.assertIn(".zshrc", out)  # the dotfiles are still globbed after the excludes
        for name in files[:-1]:
            self.assertNotIn(f"repos/owner/project/{name}", out)


class CriticalExcludeNamesADotfile(unittest.TestCase):
    """sd:7227: ripgrep ignores `-g '!glob'` for a file named as an argument, and critical mode names each
    top-level dotfile. An excluded dotfile was still reported by the pattern scan and the env-export scan."""

    #: Joined here, so this file is not a finding of the repository scan.
    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"

    def scan(self, path: str, exclude: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            (home / ".config" / "shell").mkdir(parents=True)
            (home / ".config" / "shell" / "env.sh").write_text(
                f'export EXAMPLE_API_KEY="{self.FAKE}"\n', encoding="utf-8")
            (home / ".excluded.json").write_text(f'{{"key": "{self.FAKE}"}}\n', encoding="utf-8")
            (home / ".kept.json").write_text(f'{{"key": "{self.FAKE}"}}\n', encoding="utf-8")
            conf = home / "scan.conf"
            conf.write_text(f'S4S_EXTRA_CRITICAL_EXCLUDE_PATHS="{exclude}"\n', encoding="utf-8")
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path,
                       S4S_CONF=str(conf))
            return subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                  capture_output=True, text=True, timeout=300)

    def test_an_excluded_dotfile_is_not_reported_by_either_scan(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path, ".excluded.json")
                out = result.stdout + result.stderr
                self.assertNotIn(".excluded.json", out)
                self.assertIn(".kept.json:1:", out)  # the pattern scan
                self.assertIn("YOURS: $EXAMPLE_API_KEY found in: .kept.json", out)  # the env scan
                self.assertEqual(result.returncode, 2, out)

    def test_an_exclude_that_names_every_hit_leaves_a_clean_exit(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path, ".excluded.json\n.kept.json")
                out = result.stdout + result.stderr
                self.assertNotIn(".json", out)
                self.assertEqual(result.returncode, 0, out)


class CriticalExcludeKeepsAGlobsOwnReach(unittest.TestCase):
    """sd:7227 review: `*` in a critical exclude stops at `/`, as in ripgrep. `repos/**/test_*.py` skips test
    files, not production code in a folder named `test_support`; the grep fallback filtered with a shell case
    pattern whose `*` crossed `/`, and so hid both."""

    FAKE = CriticalExcludeNamesADotfile.FAKE
    KEPT = ["repos/x/test_support/production.py", "repos/x/test_pkg/sub/mod.py"]
    # service_test.d is a folder the `*_test.*` entry names, so what is below it goes too, in ripgrep as here.
    SKIPPED = ["repos/x/test_a.py", "repos/x/b_test.go", "repos/x/service_test.d/production.yaml"]

    def test_a_folder_named_like_a_test_file_is_still_scanned(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary).resolve()
                (home / ".config" / "shell").mkdir(parents=True)
                (home / ".config" / "shell" / "env.sh").write_text(
                    f'export EXAMPLE_API_KEY="{self.FAKE}"\n', encoding="utf-8")
                for name in self.KEPT + self.SKIPPED:
                    (home / name).parent.mkdir(parents=True, exist_ok=True)
                    (home / name).write_text(f'key = "{self.FAKE}"\n', encoding="utf-8")
                env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path)
                env.pop("S4S_CONF", None)
                result = subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=300)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                for name in self.KEPT:
                    self.assertIn(f"{name}:1:", out)  # the pattern scan
                    self.assertIn(f"found in: {name}", out)  # the env scan
                for name in self.SKIPPED:
                    self.assertNotIn(name, out)


class CriticalSkipsPluralTestFiles(unittest.TestCase):
    """sd:8551: Rust and Go name a test module after the thing it tests, as
    `<thing>_tests.rs`, which the `*_test.*` entry does not match.

    Every durable finding of the 2026-11-09 weekly run was a placeholder in
    such a file, so the job exited 2 every Monday on fakes -- an alert that is
    always a false alarm trains the operator to ignore the one that matters.
    The same placeholder in a source file still pages: that one belongs on the
    per-user S4S_EXTRA_CRITICAL_EXCLUDE_PATHS, not in this list.
    """

    FAKE = CriticalExcludeNamesADotfile.FAKE
    SEARCHERS = UrlCredentials.SEARCHERS

    def scan(self, path: str, *files: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            for name in files:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text(f'const KEY: &str = "{self.FAKE}";\n', encoding="utf-8")
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path,
                       S4S_SCRATCH_ROOTS=str(home / "scratch"))
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                  capture_output=True, text=True, timeout=300)

    def test_a_fixture_key_in_a_plural_test_file_leaves_a_clean_exit(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path, "repos/owner/project/src/ingest_tests.rs")
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, out)
                self.assertNotIn("ingest_tests.rs", out)

    def test_the_same_key_outside_a_test_file_still_pages(self) -> None:
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path, "repos/owner/project/src/ingest.rs")
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                self.assertIn("repos/owner/project/src/ingest.rs", out)

    def test_a_name_that_holds_tests_without_the_dot_is_still_scanned(self) -> None:
        """The entry ends at `_tests.`, so it names a test module and not every
        file whose name holds the word."""
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                kept = "repos/owner/project/src/integration_tests_helper.rs"
                result = self.scan(path, kept)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                self.assertIn(kept, out)

    def test_a_scratchpad_hit_is_still_reported_and_still_exits_0(self) -> None:
        """Ruling #53498's scope note: the transient classing is untouched, so
        a scratchpad finding is reported and does not page."""
        for searcher, path in self.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                scratch = "scratch/claude-501/project/session/scratchpad/notes.md"
                result = self.scan(path, scratch)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, out)
                self.assertIn("notes.md", out)


class CriticalTargetsAfterAMissingDir(unittest.TestCase):
    """sd:6490: a missing last config dir left the target list's loop at status 1, and set -e then ended the
    list there, so the grep fallback never scanned the AI session logs."""

    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"

    def test_the_session_logs_are_scanned_without_the_config_dirs(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary).resolve()
                # A target before the config dirs: with none, the list was empty and grep searched all of $HOME.
                (home / "repos").mkdir()
                (home / ".codex" / "log").mkdir(parents=True)
                (home / ".codex" / "log" / "codex-tui.log").write_text(f'key = "{self.FAKE}"\n')
                env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path)
                env.pop("S4S_CONF", None)
                result = subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=300)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                self.assertIn(".codex/log/codex-tui.log:1:", out)


class CriticalSkipsTranscripts(unittest.TestCase):
    """sd:6473: the weekly critical scan skips Claude and Codex transcripts, which quote keys from tool output
    and which the operator keeps, so they held the weekly alert open; a key elsewhere, in ~/.codex too, is still
    reported by both passes."""

    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"
    #: No credential format matches it, so only the env pass can find it.
    VALUE = "plain" + "Q9x" * 10
    TRANSCRIPTS = [".claude/projects/-proj/abc.jsonl", ".codex/sessions/2026/10/27/rollout-a.jsonl",
                   ".codex/archived_sessions/rollout-b.jsonl",
                   "Library/Application Support/Claude/claude-code-sessions/s/t.json",
                   "Library/Application Support/Claude/local-agent-mode-sessions/s/t.jsonl"]
    KEPT = [".codex/log/codex-tui.log", "repos/owner/project/src/e.py"]

    def scan(self, path: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            (home / ".config" / "shell").mkdir(parents=True)
            (home / ".config" / "shell" / "env.sh").write_text(f'export EXAMPLE_API_KEY="{self.VALUE}"\n')
            for name in self.TRANSCRIPTS + self.KEPT:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text(f'{{"key": "{self.FAKE}", "pasted": "{self.VALUE}"}}\n')
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path)
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                  capture_output=True, text=True, timeout=300)

    def test_a_key_in_a_transcript_is_skipped_and_elsewhere_is_reported(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(path)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                for name in self.KEPT:
                    self.assertIn(f"{name}:", out)  # the pattern pass: path:line
                    self.assertIn(f"YOURS: $EXAMPLE_API_KEY found in: {name}\n", out)
                for name in self.TRANSCRIPTS:
                    self.assertNotIn(name, out)


class CriticalAntigravityStepsAreTransient(unittest.TestCase):
    """sd:14469: Antigravity writes each step's command output under
    .gemini/antigravity-cli/brain/<id>/.system_generated/steps/; a credential
    there is reported as transient and exits 0, like the codex shell
    snapshots, while the same match in a repository file still exits 2."""

    FAKE = "hf_" + "FixtureKeyForTheScanSuite012345678"
    STEP = ".gemini/antigravity-cli/brain/b1/.system_generated/steps/1/output.txt"
    #: Same names elsewhere stay durable: not anchored at HOME, or a sibling.
    DURABLE = ["repos/owner/project/.gemini/antigravity-cli/brain/b1/.system_generated/steps/1/o.txt",
               ".gemini/antigravity-cli/brain/b1/notes.txt"]

    def scan(self, names: list[str], path: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            for name in names:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text(f"token = {self.FAKE}\n")
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path)
            env.pop("S4S_CONF", None)
            return subprocess.run(["sh", str(SCRIPT), "critical"], cwd=home, env=env,
                                  capture_output=True, text=True, timeout=300)

    def test_a_step_output_is_transient(self) -> None:
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan([self.STEP], path)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, out)
                transient = out.split("== transient", 1)
                self.assertEqual(len(transient), 2, out)
                self.assertIn(self.STEP, transient[1])

    def test_the_same_match_elsewhere_exits_2(self) -> None:
        for name in self.DURABLE:
            with self.subTest(name=name):
                result = self.scan([self.STEP, name], "/usr/bin:/bin")
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, out)
                self.assertIn(name, out.split("== transient", 1)[0])


def load_mask_files():
    spec = importlib.util.spec_from_file_location("mask_files", FOLDER / "mask_files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GithubSecretState(unittest.TestCase):
    """`refresh --apply` records each push in the state folder, not beside the script (sd:3990).

    gh is a stub that reads the value and succeeds, so nothing reaches GitHub.
    """

    NAME = "SOCKET_SECURITY_API_KEY"
    SLUG = "example/test-repo"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        self.home = self.tmp / "home"
        (self.home / ".config/shell").mkdir(parents=True)
        (self.home / ".bash_profile").write_text(f'export {self.NAME}="abcdefghijklmnop0123456789"\n')
        repo = self.home / "repos/test-repo"
        (repo / ".github/workflows").mkdir(parents=True)
        (repo / ".github/workflows/ci.yml").write_text(f"env: ${{{{ secrets.{self.NAME} }}}}\n")
        (repo / ".env").write_text(f"{self.NAME}=staleoldvalue000000\n")  # a target, so the pass reaches GitHub
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", f"https://github.com/{self.SLUG}.git"], check=True)
        stubs = self.tmp / "stubs"
        stubs.mkdir()
        gh = stubs / "gh"
        gh.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
        gh.chmod(0o755)
        self.state_home = self.tmp / "state-home"
        self.env = dict(os.environ, HOME=str(self.home), SYSTEM_TOOLS_CONFIG=str(self.tmp / "config"),
                        XDG_STATE_HOME=str(self.state_home), PATH=f"{stubs}:{os.environ['PATH']}")
        self.env.pop("S4S_CONF", None)
        self.state = self.state_home / "system/scan-for-secrets/gh-secrets-state"
        # The checkout's own path: a run must never touch it, and a test must never delete it.
        self.legacy = FOLDER / ".gh-secrets-state"
        self.legacy_before = self.legacy.read_bytes() if self.legacy.exists() else None

    def refresh(self, *flags: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(SCRIPT), "refresh", *flags], cwd=self.home, env=self.env,
                              capture_output=True, text=True, timeout=120)

    def test_a_push_is_recorded_in_the_state_folder(self) -> None:
        pushed = self.refresh("--apply")
        self.assertIn(f"{self.NAME}: pushed to {self.SLUG}", pushed.stdout, pushed.stdout + pushed.stderr)
        self.assertTrue(self.state.is_file(), "no state file in the XDG state folder")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.state.read_text().startswith(f"{self.NAME} {self.SLUG} "))
        after = self.legacy.read_bytes() if self.legacy.exists() else None
        self.assertEqual(after, self.legacy_before, "a run changed the file beside the script")
        self.assertFalse(list((self.tmp / "config").rglob("*gh-secrets-state*")), "state written to the config folder")

    def test_the_next_run_reads_that_record(self) -> None:
        self.refresh("--apply")
        again = self.refresh()
        self.assertIn(f"{self.NAME}: current on {self.SLUG}", again.stdout, again.stdout + again.stderr)

    def test_the_old_in_checkout_state_file_is_ignored(self) -> None:
        """sd:4926: ca030e43 moved the state out of the checkout without moving
        old copies, and one sat untracked in a public checkout. Ignored, it can
        never be committed."""
        ignored = subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q",
                                  "local-scan-for-secrets/.gh-secrets-state"])
        self.assertEqual(ignored.returncode, 0, "local-scan-for-secrets/.gh-secrets-state is not gitignored")


class MaskRewrite(unittest.TestCase):
    """`mask --apply` masks in place, same length, same inode (sd:3042).

    One test per row of the failure table in
    `git show 8aef46ba:docs/work/2026-10-08-mask-rewrite/design.md`. Every file here is a
    synthetic fixture in a temporary folder.
    """

    #: Joined here, so this file is not a finding of the repository scan.
    TOKEN = "ghp_" + "Zq7" * 12
    PATTERN = "ghp_[0-9A-Za-z]{36}"
    MASKED = "<masked:pattern>" + "*" * 24

    def setUp(self):
        self.mod = load_mask_files()
        self.pats = self.mod.parse_patterns(self.PATTERN)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def log(self, name: str) -> Path:
        path = self.root / name
        path.write_bytes(('{"line": 1, "text": "token %s"}\n' % self.TOKEN).encode())
        path.chmod(0o600)
        return path

    def run_main(self, paths, apply):
        env = dict(os.environ, S4S_PATTERNS=self.PATTERN, S4S_PAIRS="", S4S_APPLY="1" if apply else "0")
        return subprocess.run([sys.executable, str(FOLDER / "mask_files.py")],
                              input="".join("%s\0" % p for p in paths),
                              env=env, capture_output=True, text=True, timeout=60)

    def main_in_process(self, path: Path, pairs: str = "") -> tuple[int, str]:
        env = {"S4S_PATTERNS": self.PATTERN, "S4S_PAIRS": pairs, "S4S_APPLY": "1"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"%s\0" % os.fsencode(path)))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = self.mod.main()
        return code, err.getvalue()

    # Row 1: a sound mask keeps the length, the inode and the mode.
    def test_a_mask_keeps_the_length_the_inode_and_the_mode(self):
        path = self.log("session.jsonl")
        before = os.stat(path)
        result = self.mod.mask_file(str(path), [], self.pats, True)
        after = os.stat(path)
        self.assertEqual((result.count, result.pcount, result.left), (0, 1, []))
        self.assertEqual(path.read_text(), '{"line": 1, "text": "token %s"}\n' % self.MASKED)
        self.assertEqual((after.st_size, after.st_ino, after.st_mode), (before.st_size, before.st_ino, before.st_mode))

    def test_a_value_shorter_than_its_label_masks_to_stars(self):
        path = self.root / "history"
        path.write_bytes(b"export K=s3cr3t; echo s3cr3t\n")
        code, err = self.main_in_process(path, "K=s3cr3t")
        self.assertEqual(code, 0, err)
        self.assertEqual(path.read_bytes(), b"export K=******; echo ******\n")

    def test_a_value_longer_than_its_label_keeps_the_label(self):
        path = self.root / "history"
        value = "v" * 20
        path.write_bytes(("x %s y\n" % value).encode())
        code, err = self.main_in_process(path, "K=" + value)
        self.assertEqual(code, 0, err)
        self.assertEqual(path.read_bytes(), b"x <masked:$K>" + b"*" * 9 + b" y\n")

    # Row 2: a writer appends while mask runs (the review's reproduction).
    def test_a_session_that_opens_the_file_mid_mask_keeps_every_record(self):
        path = self.log("session.jsonl")
        records = [b'{"line": %d}\n' % n for n in (2, 3, 4)]
        real_fsync, session = os.fsync, []

        def session_appends(fd):
            # The session opens the log after mask read it, writes, and keeps
            # its descriptor for later writes.
            if not session:
                session.append(os.open(path, os.O_WRONLY | os.O_APPEND))
                os.write(session[0], records[0])
            return real_fsync(fd)

        with mock.patch.object(self.mod.os, "fsync", session_appends):
            code, err = self.main_in_process(path)
        self.addCleanup(os.close, session[0])
        for record in records[1:]:
            os.write(session[0], record)
        self.assertEqual(code, 0, err)
        self.assertEqual(path.read_bytes(),
                         ('{"line": 1, "text": "token %s"}\n' % self.MASKED).encode() + b"".join(records))

    def test_a_live_appender_process_keeps_every_record(self):
        # Each record holds a token, so every pass while the child runs writes.
        # The child appends until the stop file appears, so a slow pass under
        # load cannot outlast it; the parent stops it after three passes.
        path = self.log("session.jsonl")
        stop = self.root / "stop"
        record = '{"line": %d, "text": "token %s"}'
        child = subprocess.Popen([sys.executable, "-c",
                                  "import os, sys\n"
                                  "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)\n"
                                  "n = 2\n"
                                  "while not os.path.exists(sys.argv[4]) and n < 100000:\n"
                                  "    os.write(fd, (sys.argv[2] % (n, sys.argv[3]) + '\\n').encode())\n"
                                  "    n += 1\n",
                                  str(path), record, self.TOKEN, str(stop)])
        self.addCleanup(child.wait)
        passes = 0
        try:
            while child.poll() is None:
                passes += self.mod.mask_file(str(path), [], self.pats, True).pcount > 0
                if passes >= 3:
                    stop.touch()
        finally:
            stop.touch()
            child.wait()
        self.mod.mask_file(str(path), [], self.pats, True)
        self.assertEqual(child.returncode, 0)
        self.assertGreater(passes, 1)
        lines = path.read_text().splitlines()
        self.assertGreater(len(lines), 1)
        self.assertEqual(lines, [record % (n, self.MASKED) for n in range(1, len(lines) + 1)])

    # Write rows: one pwrite per match span; on any failure, list every span
    # not yet fully written, because a second run cannot find a half-masked value.
    def three_tokens(self) -> tuple[Path, list[str]]:
        path = self.root / "three.jsonl"
        lines = ['{"line": %d, "text": "token %s"}' % (n, self.TOKEN) for n in (1, 2, 3)]
        path.write_bytes(("\n".join(lines) + "\n").encode())
        data = path.read_bytes()
        offsets, at = [], 0
        for _ in lines:
            at = data.index(self.TOKEN.encode(), at)
            offsets.append("    offset %d length %d" % (at, len(self.TOKEN)))
            at += 1
        return path, offsets

    def fail_on_second(self, name, action):
        real, calls = getattr(os, name), []

        def wrapped(*args):
            calls.append(args)
            if len(calls) == 2:
                return action(real, *args)
            return real(*args)

        return mock.patch.object(self.mod.os, name, wrapped), calls

    def test_a_token_across_a_4k_boundary_is_written_by_one_pwrite(self):
        path = self.root / "big.jsonl"
        head = b'{"t": "' + b"x" * (4096 - 10 - 7)
        path.write_bytes(head + self.TOKEN.encode() + b'"}\n')
        patch, calls = self.fail_on_second("pwrite", lambda real, *a: real(*a))
        with patch:
            self.mod.mask_file(str(path), [], self.pats, True)
        self.assertEqual([(len(bytes(data)), offset) for _fd, data, offset in calls], [(len(self.TOKEN), len(head))])
        self.assertEqual(path.read_bytes(), head + self.MASKED.encode() + b'"}\n')

    def test_overlapping_matches_are_one_span_and_one_pwrite(self):
        path = self.root / "history"
        path.write_bytes(b"secret=abcdef12 x\n")
        pats = self.mod.parse_patterns("secret=[^ ]+")
        patch, calls = self.fail_on_second("pwrite", lambda real, *a: real(*a))
        with patch:
            self.mod.mask_file(str(path), [("K", b"abcdef12")], pats, True)
        self.assertEqual([(len(bytes(data)), offset) for _fd, data, offset in calls], [(15, 0)])
        self.assertEqual(path.read_bytes(), b"*" * 15 + b" x\n")

    def test_a_failed_pwrite_lists_every_span_not_yet_written(self):
        path, offsets = self.three_tokens()

        def eio(_real, *_a):
            raise OSError(errno.EIO, "Input/output error")

        patch, _calls = self.fail_on_second("pwrite", eio)
        with patch:
            code, err = self.main_in_process(path)
        self.assertEqual(code, 1, err)
        self.assertIn("2 match span(s) not fully masked", err)
        self.assertEqual([line for line in err.splitlines() if line.startswith("    offset")], offsets[1:])
        self.assertEqual(path.read_bytes().count(self.MASKED.encode()), 1)

    def test_a_short_pwrite_lists_the_half_written_span(self):
        path, offsets = self.three_tokens()

        def half(real, fd, data, offset):
            return real(fd, bytes(data)[: len(data) // 2], offset)

        patch, _calls = self.fail_on_second("pwrite", half)
        with patch:
            code, err = self.main_in_process(path)
        self.assertEqual(code, 1, err)
        self.assertIn("short write, 20 of 40 bytes", err)
        self.assertEqual([line for line in err.splitlines() if line.startswith("    offset")], offsets[1:])

    def test_a_span_changed_or_unreadable_before_its_write_stops_the_file(self):
        def rewrite(real, fd, n, offset):
            os.pwrite(fd, b"y" * n, offset)
            return real(fd, n, offset)

        def eio(_real, *_a):
            raise OSError(errno.EIO, "Input/output error")

        for label, action, reason in (("rewritten", rewrite, "changed while it was masked"),
                                      ("unreadable", eio, "Input/output error")):
            with self.subTest(label):
                path, offsets = self.three_tokens()
                patch, _calls = self.fail_on_second("pread", action)
                with patch:
                    code, err = self.main_in_process(path)
                self.assertEqual(code, 1, err)
                self.assertIn(reason, err)
                self.assertEqual([line for line in err.splitlines() if line.startswith("    offset")], offsets[1:])

    def test_a_failed_fsync_lists_every_span(self):
        path, offsets = self.three_tokens()
        size = path.stat().st_size

        def eio(_fd):
            raise OSError(errno.EIO, "Input/output error")

        with mock.patch.object(self.mod.os, "fsync", eio):
            code, err = self.main_in_process(path)
        self.assertEqual(code, 1, err)
        self.assertIn("nothing is known to be on disk", err)
        self.assertEqual([line for line in err.splitlines() if line.startswith("    offset")], offsets)
        self.assertEqual(path.stat().st_size, size)

    # Row 5: the file will not open to write.
    def test_an_unwritable_file_fails_only_when_it_holds_a_match(self):
        held = self.log("held.jsonl")
        clean = self.root / "clean.jsonl"
        clean.write_bytes(b'{"line": 1}\n')
        for path in (held, clean):
            path.chmod(0o444)
        result = self.run_main([held], apply=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED %s: not writable" % held, result.stderr)
        self.assertIn(self.TOKEN.encode(), held.read_bytes())
        self.assertEqual(self.run_main([clean], apply=True).returncode, 0)

    def test_the_count_line_names_each_failed_file_and_its_reason(self):
        """REGRESSION (sd:13932): `mask --apply` printed "25 failed" on stdout
        and named the files only on stderr, so a run that kept stdout alone
        could not tell which. Each failed file follows the count line on
        stdout, with its reason, one line each."""
        held = self.log("held.jsonl")
        held.chmod(0o444)
        left = self.root / "left.jsonl"
        left.write_bytes(b'{"n": 123456789012345}\n')
        env = dict(os.environ, S4S_PATTERNS="", S4S_APPLY="1",
                   S4S_PAIRS="secret:x=123456789012\nsecret:t=" + self.TOKEN)
        result = subprocess.run([sys.executable, str(FOLDER / "mask_files.py")],
                                input="%s\0%s\0" % (held, left), env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        out = result.stdout.splitlines()
        count = [line for line in out if line.startswith("== masked")]
        self.assertEqual(len(count), 1, result.stdout)
        self.assertTrue(count[0].endswith("; 2 failed"), count[0])
        after = out[out.index(count[0]) + 1:]
        self.assertEqual(after, [
            "  failed %s: not writable; 1 match(es) found, none masked" % held,
            "  failed %s: 1 match(es) a mask would break the JSON at; edit or rotate" % left])

    def test_no_output_line_carries_a_pattern_match_from_a_file_name(self):
        """REGRESSION (review of sd:13932): the failed-file line on stdout
        printed its path redacted of your-key values alone, so a PAT in a
        file name, outside S4S_PAIRS, reached retained stdout. Every line
        that names a path masks the patterns too, stdout and stderr."""
        held = self.log("rollout-%s.jsonl" % self.TOKEN)
        held.chmod(0o444)
        done = self.log("done-%s.jsonl" % self.TOKEN)
        for apply in (False, True):
            result = self.run_main([held, done], apply=apply)
            self.assertNotIn(self.TOKEN, result.stdout)
            self.assertNotIn(self.TOKEN, result.stderr)
            self.assertIn("done-%s.jsonl: 0 your-key" % self.MASKED, result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("  failed %s/rollout-%s.jsonl: not writable" % (self.root, self.MASKED),
                      result.stdout)

    def test_a_failed_file_named_with_a_newline_keeps_its_reason_on_one_line(self):
        # The reason was cut at the first newline, which the name held (sd:16786).
        held = self.log("held\n  failed other.jsonl: forged")
        held.chmod(0o444)
        result = self.run_main([held], apply=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], [
            "  failed %s: not writable; 1 match(es) found, none masked" % ascii(str(held))])
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)

    # Row 6: links and dry runs.
    def test_a_hard_link_sees_the_mask(self):
        path = self.log("old.jsonl")
        twin = self.root / "twin.jsonl"
        os.link(path, twin)
        code, err = self.main_in_process(path)
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.TOKEN.encode(), twin.read_bytes())

    def test_a_symlink_masks_its_target_and_stays_a_link(self):
        target = self.log("target.jsonl")
        link = self.root / "link.jsonl"
        link.symlink_to(target)
        result = self.run_main([link], apply=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(link.is_symlink())
        self.assertNotIn(self.TOKEN.encode(), target.read_bytes())

    def test_a_dry_run_writes_nothing(self):
        path = self.log("old.jsonl")
        path.chmod(0o444)
        result = self.run_main([path], apply=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("would mask 0 your-key value(s) + 1 pattern match(es) in 1 file(s) (dry run", result.stdout)
        self.assertIn(self.TOKEN.encode(), path.read_bytes())


class ManualMask(unittest.TestCase):
    """`mask`, which the operator runs by hand, on homes with less in them
    (sd:1254). A fixture $HOME only: no live file is read or rewritten."""

    #: Joined here, so this file is not a finding of the repository scan.
    TOKEN = "ghp_" + "Zq7" * 12

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), SYSTEM_TOOLS_CONFIG=str(self.root / "config"))
        self.env.pop("S4S_CONF", None)

    def tearDown(self):
        self._tmp.cleanup()

    def plant(self, relative: str) -> None:
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"text": "token %s"}\n' % self.TOKEN, encoding="utf-8")

    def test_mask_without_exports_still_masks_known_patterns(self):
        # No env.sh and no .bash_profile: the weekly job's mask pass must not
        # fail, and a pattern hit is still masked (review, sd:1254).
        self.plant(".codex/sessions/rollout.jsonl")
        dry = subprocess.run(["sh", str(SCRIPT), "mask", "--no-prune"], cwd=self.root, env=self.env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(dry.returncode, 2, dry.stdout + dry.stderr)
        self.assertIn("would mask 0 your-key value(s) + 1 pattern match(es) in 1 file(s)", dry.stdout)
        applied = subprocess.run(["sh", str(SCRIPT), "mask", "--apply", "--no-prune"], cwd=self.root,
                                 env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertNotIn(self.TOKEN, (self.home / ".codex/sessions/rollout.jsonl").read_text())

    def test_a_file_whose_name_holds_a_newline_is_masked(self):
        # sd:16786: the list was split on newlines, so the file was two
        # missing ones, never masked, and the run exited 0. The name's second
        # line is a path outside the targets, which must stay as it is.
        names = [".codex/sessions/a\nkeep.txt", ".codex/sessions/b\rc\u2028d.jsonl", ".codex/sessions/plain.jsonl"]
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                env = dict(self.env, PATH=path)
                for name in (*names, "keep.txt"):
                    self.plant(name)
                dry = subprocess.run(["sh", str(SCRIPT), "mask", "--no-prune"], cwd=self.root, env=env,
                                     capture_output=True, text=True, timeout=120)
                self.assertEqual(dry.returncode, 2, dry.stdout + dry.stderr)
                self.assertIn("3 pattern match(es) in 3 file(s)", dry.stdout)
                self.assertIn("  '.codex/sessions/a\\nkeep.txt': 0 your-key", dry.stdout)
                applied = subprocess.run(["sh", str(SCRIPT), "mask", "--apply", "--no-prune"], cwd=self.root,
                                         env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertNotIn("skip", applied.stderr)
                for name in names:
                    self.assertNotIn(self.TOKEN, (self.home / name).read_text())
                self.assertIn(self.TOKEN, (self.home / "keep.txt").read_text())

    def test_nothing_to_mask_says_so_and_exits_zero(self):
        (self.home / ".zsh_history").write_text("ls\n")
        result = subprocess.run(["sh", str(SCRIPT), "mask", "--apply", "--no-prune"], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to mask", result.stdout)

    #: A searcher that prints $HITS (`@` is a NUL) and exits $RC; with ONCE set
    #: it fails on its first call alone. Any other grep call is the real one.
    SEARCH_STUB = """#!/bin/sh
case "${0##*/} $1" in "grep -rIl"*|"rg "*) ;; *) exec /usr/bin/grep "$@" ;; esac
cat >/dev/null
printf '%s' "$HITS" | tr @ '\\000'
echo "synthetic search error: .codex/sessions/shut" >&2
[ -z "$ONCE" ] || { [ ! -e "$ONCE" ] || exit 1; : > "$ONCE"; }
exit "$RC"
"""

    def stub_mask(self, searcher, rc, hits="", *flags, **extra):
        stubs = self.root / searcher
        stubs.mkdir(exist_ok=True)
        (stubs / searcher).write_text(self.SEARCH_STUB)
        (stubs / searcher).chmod(0o755)
        python = Path(shutil.which("python3")).parent
        # python3 by a link of its own: its folder may hold a real rg.
        if not (stubs / "python3").exists():
            (stubs / "python3").symlink_to(python / "python3")
        env = dict(self.env, PATH=f"{stubs}:/usr/bin:/bin", RC=str(rc), HITS=hits, **extra)
        return subprocess.run(["sh", str(SCRIPT), "mask", "--no-prune", *flags], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=120)

    def test_a_failed_search_is_no_clean_result(self):
        # sd:16826: every search error read as no match, so mask said there
        # was nothing to mask when a target could not be read.
        hit, name = ".codex/sessions/rollout.jsonl", ".codex/sessions/rollout.jsonl@"
        cases = [  # exit code, output, dry-run exit, apply exit
            (0, name, 2, 0), (1, "", 0, 0), (2, "", 1, 1), (2, name, 1, 1), (137, name, 1, 1)]
        for searcher in ("rg", "grep"):
            for rc, hits, dry, applied in cases:
                for flags, want in (((), dry), (("--apply",), applied)):
                    with self.subTest(searcher=searcher, rc=rc, hits=hits, flags=flags):
                        self.plant(hit)
                        result = self.stub_mask(searcher, rc, hits, *flags)
                        self.assertEqual(result.returncode, want, result.stdout + result.stderr)
                        summary = [l for l in result.stdout.splitlines() if "INCOMPLETE" in l]
                        self.assertEqual(len(summary), int(rc > 1), result.stdout)
                        self.assertNotIn(".codex", "".join(summary))
                        self.assertNotIn("synthetic search error", result.stdout + result.stderr)
                        self.assertEqual("nothing to mask" in result.stdout, rc == 1, result.stdout)
                        masked = bool(hits and flags)
                        self.assertEqual(self.TOKEN not in (self.home / hit).read_text(), masked)

    def test_a_name_a_failed_search_cut_short_is_no_file_to_mask(self):
        # The cut name is another file's: mask must not rewrite that one.
        for name in ("whole.jsonl", "cut", "cut.jsonl"):
            self.plant(".codex/sessions/" + name)
        for searcher in ("rg", "grep"):
            with self.subTest(searcher=searcher):
                self.plant(".codex/sessions/whole.jsonl")
                result = self.stub_mask(searcher, 137, ".codex/sessions/whole.jsonl@.codex/sessions/cut", "--apply")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn(self.TOKEN, (self.home / ".codex/sessions/whole.jsonl").read_text())
                self.assertIn(self.TOKEN, (self.home / ".codex/sessions/cut").read_text())

    def test_one_failed_search_of_two_fails_the_run(self):
        # The value search fails, the pattern search after it finds nothing.
        (self.home / ".bash_profile").write_text("export EXAMPLE_TOKEN=synthetic-value-0001\n")
        self.plant(".codex/sessions/rollout.jsonl")
        for searcher in ("rg", "grep"):
            with self.subTest(searcher=searcher):
                result = self.stub_mask(searcher, 2, ONCE=str(self.root / f"once-{searcher}"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("INCOMPLETE: 1 file search(es) failed", result.stdout)

    def test_mask_with_no_targets_touches_nothing(self):
        # A home with no history, no AI store and no scratchpad: mask must not
        # fall back to searching the current directory, $HOME (review, sd:1254).
        self.plant("repos/project/app.py")
        for flags in (["--no-prune"], ["--apply", "--no-prune"]):
            with self.subTest(flags=flags):
                result = subprocess.run(["sh", str(SCRIPT), "mask", *flags], cwd=self.root, env=self.env,
                                        capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(self.TOKEN, (self.home / "repos/project/app.py").read_text())
                self.assertNotIn("repos/project/app.py", result.stdout)

    def test_mask_leaves_the_gemini_jetski_token_store_alone(self):
        # Antigravity keeps its live login in this file; masking it logs the
        # tool out (sd:3208). A session log beside it is still masked.
        self.plant(".gemini/jetski-standalone-oauth-token")
        self.plant(".gemini/tmp/session.jsonl")
        applied = subprocess.run(["sh", str(SCRIPT), "mask", "--apply", "--no-prune"], cwd=self.root,
                                 env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn(self.TOKEN, (self.home / ".gemini/jetski-standalone-oauth-token").read_text())
        self.assertNotIn(self.TOKEN, (self.home / ".gemini/tmp/session.jsonl").read_text())

class RefreshTargetsDropCodexbar(unittest.TestCase):
    """sd:12611: codexbar is gone, so refresh names no codexbar config."""

    def test_no_target_names_codexbar(self):
        text = SCRIPT.read_text(encoding="utf-8")
        match = re.search(r"^REFRESH_JSON_TARGETS='([^']*)'", text, re.M)
        self.assertIsNotNone(match)
        targets = match.group(1).splitlines()
        self.assertIn("~/.claude.json", targets)
        self.assertEqual([t for t in targets if "codexbar" in t.lower()], [])


class HelpRunsNoCommand(unittest.TestCase):
    """sd:12700: `--help` printed an unquoted heredoc whose backticked
    `scan` ran as a command substitution; a `scan` on PATH ran."""

    def test_help_calls_no_stub(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            stubs = root / "bin"
            stubs.mkdir()
            marker = root / "called"
            stub = stubs / "scan"
            stub.write_text(f"#!/bin/sh\necho called > '{marker}'\n", encoding="utf-8")
            stub.chmod(0o755)
            env = dict(os.environ, HOME=str(root), SYSTEM_TOOLS_CONFIG=str(root / "config"),
                       PATH=f"{stubs}:/usr/bin:/bin")
            result = subprocess.run(["sh", str(SCRIPT), "--help"], env=env,
                                    capture_output=True, text=True, timeout=60)
            ran = marker.exists()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(ran, "help ran the `scan` stub")
        self.assertIn("a bare call, or `scan`", result.stdout)
        self.assertIn("usage: scan-for-secrets.sh ", result.stdout)


def load_store_pairs():
    sys.path.insert(0, str(FOLDER))
    spec = importlib.util.spec_from_file_location("store_pairs", FOLDER / "store_pairs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StoreValues(unittest.TestCase):
    """sd:13543: a secret held only in local-secrets, in no format the
    pattern pass knows and absent from env.sh, is still found by Pass 2 and
    masked, and its value reaches no argument list. A fake `security` plays
    the Keychain store; rg and grep shims record every argument they get."""

    #: No known prefix; joined here, so this file is not a finding.
    SECRET = "zz" + "Qx7mP2" * 4

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        (self.home / ".config" / "shell").mkdir(parents=True)
        (self.root / "tree").mkdir()
        registry = self.root / "config" / "secrets" / "secrets.list"
        registry.parent.mkdir(parents=True)
        registry.write_text("example-store-token keychain:system-tools/example-store-token"
                            " local-notify personal -\n", encoding="utf-8")
        self.stub = self.root / "stub"
        self.stub.mkdir()
        self.argv_log = self.root / "argv.log"
        self.write_stub("security", "case \"$*\" in *system-tools/example-store-token*) "
                                    "printf '%s\\n' \"$FAKE_STORE_VALUE\"; exit 0 ;; esac\nexit 44\n")
        self.value = self.SECRET

    def tearDown(self):
        self._tmp.cleanup()

    def write_stub(self, name, body):
        path = self.stub / name
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def env(self, searcher_path):
        # Each searcher records its argv, then runs the real one.
        for tool in ("rg", "grep"):
            real = shutil.which(tool, path=searcher_path)
            if real:
                self.write_stub(tool, f'printf \'%s\\n\' "$@" >> "{self.argv_log}"\nexec "{real}" "$@"\n')
            else:
                (self.stub / tool).unlink(missing_ok=True)
        env = dict(os.environ, HOME=str(self.home), SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
                   PATH=f"{self.stub}:{searcher_path}", FAKE_STORE_VALUE=self.value)
        env.pop("S4S_CONF", None)
        env.pop("S4S_PAIRS", None)
        env.pop("OP_SERVICE_ACCOUNT_TOKEN", None)
        return env

    def run_script(self, *args, path=None, cwd=None):
        return subprocess.run(["sh", str(SCRIPT), *args], cwd=cwd or self.root / "tree",
                              env=self.env(path or "/usr/bin:/bin"), capture_output=True, text=True,
                              timeout=120, stdin=subprocess.DEVNULL, check=False)

    def test_scan_finds_a_store_only_value_and_never_passes_it_as_an_argument(self):
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                self.argv_log.unlink(missing_ok=True)
                result = self.run_script("scan", path=path)
                self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
                self.assertNotIn(self.SECRET, result.stdout + result.stderr)
                self.assertTrue(self.argv_log.exists())
                self.assertNotIn(self.SECRET, self.argv_log.read_text())

    def test_a_credential_pattern_in_a_reported_file_name_prints_masked(self):
        # sd:14049: Pass 2's report redacted its paths of your-key values
        # alone, so a PAT in the file name printed raw.
        token = "gh" + "p_" + "A1b2C3d4" * 5
        (self.root / "tree" / ("notes-%s.txt" % token)).write_text(
            "pasted %s here\n" % self.SECRET, encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.run_script("scan", path=path)
                self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
                self.assertNotIn(token, result.stdout + result.stderr)
                self.assertIn("notes-<masked:pattern>", result.stdout)

    def test_scan_finds_a_quoted_value_in_its_json_escaped_form(self):
        # Lead ruling on sd:13543: a value holding a quote or a backslash
        # stays in Pass 2, and a JSON file holds it escaped.
        self.value = 'Qx7mP2"abc\\123zz'
        (self.root / "tree" / "notes.json").write_text(json.dumps({"pasted": self.value}) + "\n", encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.run_script("scan", path=path)
                self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)

    def test_scan_finds_a_value_in_its_html_escaped_form(self):
        # A Go writer holds < > & and U+2028 escaped and é raw; Gson = and
        # ' too (review of 3603). The mask's file list reads the same.
        self.value = "Qx7mP2é<abc>&='\u2028zz"
        for written in ("Qx7mP2é\\u003cabc\\u003e\\u0026='\\u2028zz",
                        "Qx7mP2é\\u003Cabc\\u003E\\u0026\\u003d\\u0027\\u2028zz"):
            (self.root / "tree" / "notes.json").write_text('{"pasted": "%s"}\n' % written, encoding="utf-8")
            for searcher, path in UrlCredentials.SEARCHERS.items():
                with self.subTest(searcher=searcher, written=written):
                    result = self.run_script("scan", path=path)
                    self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
                    session = self.home / ".codex" / "sessions" / "rollout.jsonl"
                    session.parent.mkdir(parents=True, exist_ok=True)
                    session.write_text('{"text": "%s"}\n' % written, encoding="utf-8")
                    result = self.run_script("mask", "--apply", "--no-prune", path=path, cwd=self.home)
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    self.assertNotIn("zz", json.loads(session.read_text())["text"])

    def test_a_long_value_is_found_and_masked_by_every_searcher(self):
        # Review of build 3603: a 9,000-character value made one regex
        # grep could not hold ("out of memory", error discarded), and the
        # mask list sends every value's pattern at once, so one long value
        # hid them all. The search pattern covers a bounded prefix.
        self.value = "Zq7Qx7mP2" * 1000
        registry = self.root / "config" / "secrets" / "secrets.list"
        registry.write_text(registry.read_text() + "example-short-token keychain:system-tools/example-short-token"
                            " local-notify personal -\n", encoding="utf-8")
        self.write_stub("security", "case \"$*\" in *system-tools/example-store-token*) "
                                    "printf '%s\\n' \"$FAKE_STORE_VALUE\"; exit 0 ;; "
                                    "*system-tools/example-short-token*) echo " + self.SECRET
                                    + "; exit 0 ;; esac\nexit 44\n")
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.value, encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.run_script("scan", path=path)
                self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
                sessions = self.home / ".codex" / "sessions"
                sessions.mkdir(parents=True, exist_ok=True)
                (sessions / "long.jsonl").write_text('{"text": "value %s"}\n' % self.value, encoding="utf-8")
                (sessions / "short.jsonl").write_text('{"text": "value %s"}\n' % self.SECRET, encoding="utf-8")
                result = self.run_script("mask", "--apply", "--no-prune", path=path, cwd=self.home)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertNotIn("Zq7Qx7mP2", (sessions / "long.jsonl").read_text())
                self.assertNotIn(self.SECRET, (sessions / "short.jsonl").read_text())

    def test_critical_finds_a_store_only_value(self):
        notes = self.home / "repos" / "example" / "notes.txt"
        notes.parent.mkdir(parents=True)
        notes.write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        result = self.run_script("critical", cwd=self.home)
        self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_mask_redacts_a_store_only_value_in_place(self):
        session = self.home / ".codex" / "sessions" / "rollout.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text('{"text": "value %s"}\n' % self.SECRET, encoding="utf-8")
        result = self.run_script("mask", "--apply", "--no-prune", path=os.environ.get("PATH", "/usr/bin:/bin"),
                                 cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = session.read_text()
        self.assertNotIn(self.SECRET, text)
        # The mask names the registry line, never the name column.
        self.assertIn("<masked:$secret:line-1>", text)
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)
        self.assertNotIn(self.SECRET, self.argv_log.read_text() if self.argv_log.exists() else "")

    # Review of build 3603, class "a store value printed through a file
    # path": rg and grep print the path of each hit, and mask_files.py
    # names each file it masks, skips or fails. A path can hold the value.

    def test_a_value_in_a_file_name_reaches_no_scan_output(self):
        token = "ghp_" + "Zq7" * 12      # Pass 1 prints this file's path too
        named = self.root / "tree" / ("pasted-%s.txt" % self.SECRET)
        named.write_text("pasted %s here\n%s\n" % (self.SECRET, token), encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.run_script("scan", path=path)
                self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
                self.assertIn("GitHub classic PAT", result.stdout, result.stderr)
                self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_a_value_in_a_file_name_reaches_no_mask_output(self):
        folder = self.home / ".codex" / "sessions"
        folder.mkdir(parents=True)
        session = folder / ("rollout-%s.jsonl" % self.SECRET)
        session.write_text('{"text": "value %s"}\n' % self.SECRET, encoding="utf-8")
        for args in (("mask", "--no-prune"), ("mask", "--apply", "--no-prune")):
            with self.subTest(args=args):
                result = self.run_script(*args, path=os.environ.get("PATH", "/usr/bin:/bin"), cwd=self.home)
                self.assertIn("your-key value", result.stdout, result.stderr)
                self.assertNotIn(self.SECRET, result.stdout + result.stderr)
        self.assertNotIn(self.SECRET, session.read_text())

    def test_a_value_in_a_failed_file_name_reaches_no_mask_output(self):
        # The skip, FAILED and LEFT lines name the path, an OSError too.
        mod = load_mask_files()
        with tempfile.TemporaryDirectory() as tmp:
            left = Path(tmp) / ("left-%s.jsonl" % self.SECRET)
            left.write_bytes(b'{"n": 123456789012345}\n')
            missing = Path(tmp) / ("gone-%s.txt" % self.SECRET)
            done = subprocess.run([sys.executable, str(mod.__file__)], input="%s\0%s\0" % (left, missing),
                                  capture_output=True, text=True, timeout=30, check=False,
                                  env=dict(os.environ, S4S_APPLY="1", S4S_PATTERNS="",
                                           S4S_PAIRS="secret:x=123456789012\nsecret:line-1=" + self.SECRET))
            self.assertIn("LEFT", done.stderr)
            self.assertIn("skip", done.stderr)
            self.assertNotIn(self.SECRET, done.stdout + done.stderr)

    def test_mask_redacts_an_escaped_value_and_the_record_still_parses(self):
        self.value = 'Qx7mP2"abc\\123zz'
        session = self.home / ".codex" / "sessions" / "rollout.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps({"text": "value " + self.value}) + "\n", encoding="utf-8")
        result = self.run_script("mask", "--apply", "--no-prune", path=os.environ.get("PATH", "/usr/bin:/bin"),
                                 cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(session.read_text())
        self.assertNotIn(self.value, record["text"])
        self.assertIn("*" * 12, record["text"])

    def test_shell_tracing_prints_no_value(self):
        # Review of build 3603: `sh -x`, or an exported SHELLOPTS=xtrace,
        # traced every assignment and printf that held a store value.
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        session = self.home / ".codex" / "sessions" / "rollout.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text('{"text": "value %s"}\n' % self.SECRET, encoding="utf-8")
        notes = self.home / "repos" / "example" / "notes.txt"
        notes.parent.mkdir(parents=True)
        notes.write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        found = "YOURS: $secret:line-1"
        for how in ("sh -x", "SHELLOPTS"):
            # The inherited PATH has rg, whose `xargs sh -c` child holds the value too.
            inherited = os.environ.get("PATH", "/usr/bin:/bin")
            for mode, cwd, seen, path in ((["scan"], None, found, inherited), (["scan"], None, found, "/usr/bin:/bin"),
                                          (["critical"], self.home, found, inherited),
                                          (["mask", "--no-prune"], self.home, "1 your-key value(s)", inherited)):
                with self.subTest(how=how, mode=mode, path=path):
                    env = self.env(path)
                    argv = ["sh", "-x", str(SCRIPT), *mode] if how == "sh -x" else ["sh", str(SCRIPT), *mode]
                    if how == "SHELLOPTS":
                        env["SHELLOPTS"] = "xtrace"
                    result = subprocess.run(argv, cwd=cwd or self.root / "tree", env=env, capture_output=True,
                                            text=True, timeout=120, stdin=subprocess.DEVNULL, check=False)
                    self.assertIn(seen, result.stdout + result.stderr)
                    self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    #: A store value with a slash, a quote and a non-ASCII letter, and the
    #: ways a JSON writer can hold it (review of build 3603): ensure_ascii,
    #: an escaped slash, upper-case hex.
    ESCAPED = 'Qx7mP2/abc"123\u00e9zz'

    def escaped_records(self):
        text = "value " + self.ESCAPED
        plain = json.dumps({"text": text}, ensure_ascii=True)
        return {"ascii": plain, "slash": plain.replace("/", "\\/"), "upper": plain.replace("\\u00e9", "\\u00E9")}

    def test_scan_finds_a_value_in_every_json_escape_form(self):
        self.value = self.ESCAPED
        for form, record in self.escaped_records().items():
            for searcher, path in UrlCredentials.SEARCHERS.items():
                with self.subTest(form=form, searcher=searcher):
                    (self.root / "tree" / "notes.json").write_text(record + "\n", encoding="utf-8")
                    result = self.run_script("scan", path=path)
                    self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)

    def test_mask_masks_a_value_in_every_json_escape_form(self):
        self.value = self.ESCAPED
        session = self.home / ".codex" / "sessions" / "rollout.jsonl"
        session.parent.mkdir(parents=True)
        for form, record in self.escaped_records().items():
            with self.subTest(form=form):
                session.write_text(record + "\n", encoding="utf-8")
                result = self.run_script("mask", "--apply", "--no-prune", path=os.environ.get("PATH", "/usr/bin:/bin"),
                                         cwd=self.home)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                masked = json.loads(session.read_text())["text"]
                self.assertNotIn(self.ESCAPED, masked)
                self.assertIn("<masked:$secret:line-1>", masked)

    def test_one_unreadable_item_costs_that_item_only(self):
        # Review of sd:13543: one missing item failed the batch read, and
        # every readable store value went unsearched and unmasked.
        registry = self.root / "config" / "secrets" / "secrets.list"
        registry.write_text("example-missing-token keychain:system-tools/example-missing-token"
                            " local-notify personal -\n" + registry.read_text(), encoding="utf-8")
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        result = self.run_script("scan")
        self.assertIn("YOURS: $secret:line-2 found in", result.stdout, result.stderr)
        self.assertIn("local-secrets value not read: registry line 1:", result.stderr)
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_a_credential_in_the_name_column_reaches_no_output(self):
        # Lane review of sd:13543: a credential pasted into the registry's
        # name column reached the scan's stderr, its report and the mask.
        pasted = "ghp" + "Qx7mP2" * 6
        registry = self.root / "config" / "secrets" / "secrets.list"
        registry.write_text(f"{pasted} keychain:system-tools/example-store-token\n"
                            f"{pasted}x keychain:system-tools/example-missing\n", encoding="utf-8")
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        result = self.run_script("scan")
        self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
        self.assertIn("local-secrets value not read: registry line 2:", result.stderr)
        self.assertNotIn(pasted, result.stdout + result.stderr)

    def test_a_helper_that_exits_non_zero_keeps_the_values_it_printed(self):
        # Review of sd:13543: `$(helper) || VAR=""` dropped every value the
        # helper had printed when it then exited non-zero.
        real = shutil.which("python3")
        self.write_stub("python3", f'case "$1" in */store_pairs.py) "{real}" "$@"; exit 1 ;; esac\n'
                                   f'exec "{real}" "$@"\n')
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        result = self.run_script("scan")
        self.assertIn("YOURS: $secret:line-1 found in", result.stdout, result.stderr)
        self.assertIn("store_pairs.py exited 1", result.stderr)

    def test_an_unreadable_store_is_named_and_the_scan_goes_on(self):
        self.write_stub("security", "exit 44\n")
        (self.root / "tree" / "notes.txt").write_text("nothing\n", encoding="utf-8")
        result = self.run_script("scan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("local-secrets value not read: registry line 1:", result.stderr)
        # sd:13819: with no store value searched, the run is not clean.
        self.assertNotIn("no secrets found", result.stdout)
        self.assertIn("local-secrets values were not searched", result.stdout)


class StorePairs(unittest.TestCase):
    """store_pairs.py's own rules (sd:13543)."""

    def test_a_rejected_reference_never_reaches_the_diagnostic(self):
        # Lane review of sd:13543: a credential pasted into the registry's
        # reference column reached the weekly scan's log through the
        # per-name diagnostic. It names the item, never the reference.
        store_pairs = load_store_pairs()
        secret = "ghp_" + "x" * 36

        def read_all(names, env, why):
            if len(names) > 1:
                return None
            print(f"CACHE example: ref {names[0][1]} is no op:// or keychain:<service>; nothing written", file=why)
            return None

        err = io.StringIO()
        with mock.patch.object(store_pairs.sc, "read_all", side_effect=read_all), \
                mock.patch.object(store_pairs.sc, "ref_for", side_effect=lambda name, ref, env: ref):
            store_pairs.read_each([("example", secret, 1), ("other", "op://v/i/f", 2)], {}, err)
        self.assertIn("local-secrets value not read: registry line 1:", err.getvalue())
        self.assertNotIn(secret, err.getvalue())

    #: A credential pasted into the registry's name column; it matches
    #: NAME, so only the output can keep it out of the log. Joined here,
    #: so this file is not a finding.
    PASTED = "ghp" + "Qx7mP2" * 6

    def test_a_credential_in_the_name_column_never_reaches_the_diagnostic(self):
        # Lane review of sd:13543: the per-item diagnostic (and the op-down
        # one after it) printed the name column, where a pasted credential
        # lands in the weekly scan's log. Both name the registry line.
        store_pairs = load_store_pairs()

        def read_all(names, env, why):
            if len(names) > 1:
                return None
            print(f"CACHE {names[0][0]}: op inject timed out; nothing written", file=why)
            return None

        err = io.StringIO()
        names = [(self.PASTED, "op://v/i/f", 1), ("other-token", "op://v/j/f", 2)]
        with mock.patch.object(store_pairs.sc, "read_all", side_effect=read_all), \
                mock.patch.object(store_pairs.sc, "ref_for", side_effect=lambda name, ref, env: ref):
            store_pairs.read_each(names, {}, err)
        self.assertNotIn(self.PASTED, err.getvalue())
        self.assertIn("local-secrets value not read: registry line 1:", err.getvalue())
        self.assertIn("local-secrets value not read: registry line 2: op did not answer", err.getvalue())

    def test_a_short_name_leaves_the_reason_readable(self):
        # The name is replaced as a whole word only: a one-letter name must
        # not garble the words that hold its letter.
        store_pairs = load_store_pairs()

        def read_all(names, env, why):
            if len(names) > 1:
                return None
            print(f"CACHE {names[0][0]}: op inject timed out; op returned 0 of 1 names (lacks {names[0][0]})",
                  file=why)
            return None

        err = io.StringIO()
        with mock.patch.object(store_pairs.sc, "read_all", side_effect=read_all), \
                mock.patch.object(store_pairs.sc, "ref_for", side_effect=lambda name, ref, env: ref):
            store_pairs.read_each([("e", "op://v/i/f", 1), ("n", "op://v/j/f", 2)], {}, err)
        self.assertIn("local-secrets value not read: registry line 1: CACHE <name>: op inject timed out;"
                      " op returned 0 of 1 names (lacks <name>)", err.getvalue())

    def test_a_credential_in_the_name_column_never_becomes_a_label(self):
        # The label goes to Pass 2's report and into every mask written in
        # a file: it names the registry line, never the name column.
        store_pairs = load_store_pairs()
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp) / "secrets" / "secrets.list"
            registry.parent.mkdir()
            registry.write_text(f"# comment\n{self.PASTED} op://v/i/f\n", encoding="utf-8")
            env = {"SYSTEM_TOOLS_CONFIG": tmp}
            with mock.patch.object(store_pairs.sc, "read_all",
                                   return_value={self.PASTED: b"Qx7mP2abc123zz"}):
                out, read = store_pairs.pairs(env, io.StringIO())
        self.assertEqual((["secret:line-2=Qx7mP2abc123zz"], True), (out, read))

    def test_which_values_become_pairs(self):
        # A quote or a backslash stays: Pass 2 must still find it (lead
        # ruling on sd:13543). Short, multi-line, undecodable and env.sh's
        # own values do not.
        store_pairs = load_store_pairs()
        values = {"slash": b"Qx7mP2abc123\\", "quote": b'Qx7mP2abc12"3', "plain": b"Qx7mP2abc123zz",
                  "short": b"Qx7mP2", "lines": b"Qx7mP2abc123\nzz", "nul": b"Qx7mP2abc123\0zz",
                  "binary": b"\xff" * 20, "known": b"Qx7mP2known1234", "empty": b""}
        with mock.patch.object(store_pairs, "registry_names", return_value=[(n, "op://v/i/f", i) for i, n in enumerate(values, 1)]), \
                mock.patch.object(store_pairs, "read_each", return_value=values):
            out, _ = store_pairs.pairs({"S4S_PAIRS": "EXAMPLE_KEY=Qx7mP2known1234"}, io.StringIO())
        self.assertEqual(["secret:line-1=Qx7mP2abc123\\", 'secret:line-2=Qx7mP2abc12"3',
                          "secret:line-3=Qx7mP2abc123zz"], out)


    def run_main(self, registry_text, read_all):
        store_pairs = load_store_pairs()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp) / "secrets" / "secrets.list"
            registry.parent.mkdir()
            registry.write_text(registry_text, encoding="utf-8")
            with mock.patch.dict(os.environ, {"SYSTEM_TOOLS_CONFIG": tmp}), \
                    mock.patch.object(store_pairs.sc, "read_all", side_effect=read_all), \
                    mock.patch.object(store_pairs.sc, "ref_for", side_effect=lambda name, ref, env: ref), \
                    mock.patch.object(store_pairs.sys, "stderr", err), \
                    mock.patch.object(store_pairs.sys, "stdout", io.StringIO()):
                code = store_pairs.main()
        return code, err.getvalue()

    def test_registered_items_none_of_which_read_fail_the_helper(self):
        # sd:13819: op down read nothing, the helper exited 0, and the
        # weekly scan said clean with no store value searched.
        def read_all(names, env, why):
            print("op inject timed out", file=why)
            return None

        code, err = self.run_main("one op://v/i/f\ntwo op://v/j/f\n", read_all)
        self.assertNotEqual(0, code)
        self.assertIn("registry line 1:", err)
        self.assertIn("registry line 2:", err)
        self.assertIn("none of 2 registered items read", err)

    def test_one_item_that_reads_keeps_the_helper_passing(self):
        def read_all(names, env, why):
            if len(names) > 1 or names[0][0] != "one":
                print("op inject failed", file=why)
                return None
            return {"one": b"Qx7mP2abc123zz"}

        code, err = self.run_main("one op://v/i/f\ntwo op://v/j/f\n", read_all)
        self.assertEqual(0, code, err)
        self.assertIn("registry line 2:", err)

    def test_an_empty_registry_passes(self):
        code, err = self.run_main("# nothing registered\n", lambda *a: {})
        self.assertEqual((0, ""), (code, err))


class JsonAwareMask(unittest.TestCase):
    """Lead ruling on sd:13543: a literal value masked through its raw bytes
    broke JSONL records: one starting with `n` matched the tail of an escaped
    `\\n`, and a quote or a backslash value is held escaped. In a .json or
    .jsonl file a value is matched in its encoded forms, and only a span
    that starts and ends on an escape boundary and crosses no string end is
    masked; the mask keeps its length, so the in-place write stays."""

    def setUp(self):
        self.mod = load_mask_files()

    def mask(self, data: bytes, value: bytes, json_aware=True) -> tuple[bytes, int]:
        new, count, _, _ = self.mod.masked(data, [("secret:x", value)], [], json_aware)
        self.assertEqual(len(new), len(data))
        return new, count

    def test_many_copies_mask_in_linear_time(self):
        # sd:13819: each miss was checked against every match and every
        # leftover, so 30000 copies of each took about 20 s; now well
        # under a second. The bound leaves room for a loaded machine.
        val = b"nQx7mP2abc123zz"
        n = 30000
        data = b'{"k": "' + b"\\nQx7mP2abc123zz nQx7mP2abc123zz " * n + b'"}\n'
        left: list = []
        began = time.monotonic()
        _, count, _, _ = self.mod.masked(data, [("k", val)], [], json_aware=True, left=left)
        took = time.monotonic() - began
        self.assertEqual((n, n), (count, len(left)))
        self.assertLess(took, 8, f"{n} copies took {took:.1f} s")

    def test_a_value_after_an_escaped_backslash_n_is_left(self):
        value = b"nQx7mP2abc123"
        data = json.dumps({"t": "a\\" + "nQx7mP2abc123"}).encode()   # the escape, then the letters
        # The decoded text holds a backslash then "nQx7...": a real copy of the value.
        new, count = self.mask(data, value)
        self.assertEqual(1, count)
        json.loads(new)
        data = b'{"t": "a\\nQx7mP2abc123"}'                         # a newline, then "Qx7...": no copy
        new, count = self.mask(data, value)
        self.assertEqual((data, 0), (new, count))

    def test_a_quote_and_a_backslash_value_is_masked_escaped(self):
        for value in (b'Qx7mP2"abc123', b"Qx7mP2abc123\\", b"\\Qx7mP2abc123", "Qx7mP2abc123é".encode()):
            for ascii_only in (False, True):
                with self.subTest(value=value, ascii_only=ascii_only):
                    data = (json.dumps({"t": "x " + value.decode() + " y"}, ensure_ascii=ascii_only) + "\n").encode()
                    new, count = self.mask(data, value)
                    self.assertEqual(1, count, data)
                    self.assertNotIn(value.decode(), json.loads(new)["t"])

    def pattern(self, value: str):
        return re.compile(self.mod.value_pattern(value.encode()))

    def test_the_pattern_matches_every_escape_of_a_value(self):
        pat = self.pattern("a/é\\u00e9zzzz")
        for form in (b"a/\\u00e9\\\\u00e9zzzz", b"a\\/\\u00e9\\\\u00e9zzzz", b"a/\\u00E9\\\\u00e9zzzz",
                     "a/é\\\\u00e9zzzz".encode(), b"\\u0061\\u002F\\u00e9\\u005cu00e9zzz\\u007A"):
            self.assertTrue(pat.fullmatch(form), form)
        # An escaped backslash followed by `u00e9` is literal text: its hex stays as written.
        self.assertFalse(pat.fullmatch(b"a/\\u00e9\\\\u00E9zzzz"))

    def test_patterns_mode_prints_one_pattern_a_value_from_stdin(self):
        done = subprocess.run([sys.executable, str(FOLDER / "mask_files.py"), "--patterns"],
                              input='Qx7mP2/abc"\n\nzz.[x]\n', capture_output=True, text=True, timeout=30,
                              check=False)
        self.assertEqual(0, done.returncode, done.stderr)
        first, second = done.stdout.splitlines()
        for form in ('Qx7mP2/abc"', 'Qx7mP2/abc\\"', 'Qx7mP2\\/abc\\u0022', '\\u0051x7mP2/abc"'):
            self.assertTrue(re.fullmatch(first, form), form)
        self.assertTrue(re.fullmatch(second, "zz.[x]"))
        self.assertFalse(re.fullmatch(second, "zzq[x]"))

    def test_any_escape_any_writer_chooses_is_masked(self):
        # Review of build 3603, class "the search lists the writers it
        # knows": Go holds < > & and U+2028 escaped and é raw, Gson = and
        # ' too, and each round named one more. Any mix of escapes that
        # decodes to the value is the value. Property test over them.
        rng = random.Random(2028)
        alphabet = list("Qx7mP2aé<>&='/\"\\\u2028\u2029\t😀 {}[]().*+?|^$-")
        short = {'"': '\\"', "\\": "\\\\", "/": "\\/", "\t": "\\t"}

        def units(ch):
            o = ord(ch)
            return [o] if o < 0x10000 else [0xD800 + ((o - 0x10000) >> 10), 0xDC00 + ((o - 0x10000) & 0x3FF)]

        def written(ch):
            pick = rng.randrange(4)
            if pick == 0 and ch in short:
                return short[ch]
            if pick == 1 or ch in '"\\\t':
                return "".join(("\\u%04x", "\\u%04X")[rng.randrange(2)] % u for u in units(ch))
            return ch

        for _ in range(300):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(12, 20)))
            data = ('{"t": "x ' + "".join(written(ch) for ch in value) + ' y", "n": 1}\n').encode()
            self.assertEqual("x " + value + " y", json.loads(data)["t"])
            new, count, _, left = self.masked_json(data, [("secret:x", value.encode())])
            self.assertEqual((1, []), (count, left), data)
            record = json.loads(new)
            self.assertEqual(("x ", " y", 1), (record["t"][:2], record["t"][-2:], record["n"]))
            self.assertNotIn(value, record["t"])

    def test_a_plain_file_is_masked_raw(self):
        new, count = self.mask(b'export X="Qx7mP2"abc123"\n', b'Qx7mP2"abc123', json_aware=False)
        self.assertEqual(1, count)
        self.assertNotIn(b'Qx7mP2"abc123', new)

    def test_a_masked_record_always_parses_and_holds_no_value(self):
        # Property test over extreme values: random values over the bytes
        # that escape (quote, backslash, n, u, control characters, non-ASCII),
        # in records with escapes around them.
        rng = random.Random(13543)
        alphabet = ['"', "\\", "n", "u", "0", "a", "\n", "\t", "\x01", "é", "😀", "/", " "]
        for _ in range(400):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(12, 24)))
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 6)))
            text += value + "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 6)))
            for ascii_only in (False, True):
                data = (json.dumps({"t": text, "n": 1}, ensure_ascii=ascii_only) + "\n").encode()
                new, _ = self.mask(data, value.encode())
                record = json.loads(new)
                self.assertNotIn(value, record["t"], (value, text))
                self.assertEqual(1, record["n"])

    # Review of build 3603, class "a mask that breaks a JSON record or
    # erases text the match does not own": each instance below.

    def masked_json(self, data, pairs=(), pats=()):
        left: list = []
        new, count, pcount, _ = self.mod.masked(data, list(pairs), list(pats), True, left)
        self.assertEqual(len(new), len(data))
        return new, count, pcount, left

    def test_a_value_outside_any_string_is_left_and_reported(self):
        data = b'{"n": 123456789012345, "t": "x"}\n'
        new, count, _, left = self.masked_json(data, [("secret:x", b"123456789012")])
        self.assertEqual((data, 0), (new, count))
        self.assertEqual([(6, 18)], left)

    def test_a_value_starting_inside_a_unicode_escape_is_left(self):
        # The hex of é is no token boundary, though no backslash sits right before it.
        data = b'{"t": "a\\u00e9Qx7mP2abc123zz"}\n'
        new, count, _, left = self.masked_json(data, [("secret:x", b"00e9Qx7mP2abc123")])
        self.assertEqual((data, 0), (new, count))
        self.assertEqual(1, len(left))

    def test_a_pattern_match_stays_inside_its_string(self):
        # A PEM header in one record and its END in the next: the match ran
        # across both records and erased the second's text.
        begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
        data = (json.dumps({"t": "key " + begin + " body"}) + "\n"
                + json.dumps({"t": "unrelated text " + end}) + "\n").encode()
        pats = self.mod.parse_patterns("-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")
        new, _, pcount, left = self.masked_json(data, pats=pats)
        # Nothing is cut, the header neither: a later run still finds it.
        self.assertEqual((data, 0, 1), (new, pcount, len(left)))

    def test_a_pattern_match_across_strings_masks_its_part_of_each(self):
        # Never the bytes between the strings, and nothing past the match.
        data = b'{"a": "zzQx7mP2", "b": "abc yy", "c": "kept yy"}' + b"\n"
        new, _, pcount, left = self.masked_json(data, pats=[re.compile(rb"zz[\s\S]{0,40}?yy")])
        self.assertEqual((1, []), (pcount, left))
        self.assertEqual("kept yy", json.loads(new)["c"])
        self.assertNotIn(b"zz", new)
        self.assertNotIn(b"abc yy", new)

    def test_a_json_file_with_another_suffix_is_read_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("rollout.jsonl.1", "state", "a.json.bak"):
                path = Path(tmp) / name
                path.write_bytes(b'{"t": "a\\nQx7mP2abc123"}\n')
                result = self.mod.mask_file(str(path), [("secret:x", b"nQx7mP2abc123")], [], True)
                self.assertEqual(0, result.count, name)
                json.loads(path.read_bytes())

    def test_a_pattern_match_outside_any_string_is_left_and_reported(self):
        # In a record that parses, a match no string holds any part of.
        data = b'{"n": 123456789012345}\n'
        new, _, pcount, left = self.masked_json(data, pats=[re.compile(rb"[0-9]{15}")])
        self.assertEqual((data, 0), (new, pcount))
        self.assertEqual([(6, 21)], left)

    def test_a_left_match_is_named_and_fails_the_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.jsonl"
            path.write_bytes(b'{"n": 123456789012345}\n')
            done = subprocess.run([sys.executable, str(FOLDER / "mask_files.py")], input=str(path) + "\0",
                                  capture_output=True, text=True, timeout=30, check=False,
                                  env=dict(os.environ, S4S_APPLY="1", S4S_PAIRS="secret:x=123456789012",
                                           S4S_PATTERNS=""))
            self.assertEqual(1, done.returncode, done.stdout + done.stderr)
            self.assertIn("LEFT", done.stderr)
            self.assertIn("offset 6 length 12", done.stderr)
            self.assertNotIn("123456789012", done.stdout + done.stderr)

    def test_any_mask_keeps_every_record_and_its_other_text(self):
        # Property test over extreme values: random values and pattern
        # matches over escaping bytes, inside and outside strings, across
        # records. Every record parses after, and a string no match touched
        # keeps its text.
        rng = random.Random(3603)
        alphabet = ['"', "\\", "n", "u", "0", "9", "a", "\n", "\t", "é", "😀", "/", " ", "{", ":"]
        pats = [re.compile(rb"zz[\s\S]{0,60}?yy")]
        for _ in range(300):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(12, 20)))
            texts = ["".join(rng.choice(alphabet + ["zz", "yy", value]) for _ in range(rng.randint(0, 8)))
                     for _ in range(3)]
            lines = [json.dumps({"t": t, "n": 123456789012}, ensure_ascii=rng.random() < 0.5) for t in texts]
            data = ("\n".join(lines) + "\n").encode()
            new, _, _, _ = self.masked_json(data, [("secret:x", value.encode()), ("secret:d", b"123456789012")],
                                            pats)
            for before, after in zip(texts, new.decode().splitlines()):
                record = json.loads(after)
                self.assertEqual(123456789012, record["n"])
                self.assertNotIn(value, record["t"])
                if record["t"] != before:
                    self.assertTrue(value in before or ("zz" in before and "yy" in before), (before, record))

    # Last review round of build 3603, class "the JSON mode guesses": what
    # a file is from its name or first byte, what a match is by cutting at
    # the first string end. Each record and each string now decides.

    TOKEN = "ghp_" + "Zq7" * 12
    PEM_BEGIN, PEM_END = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"

    def real_patterns(self):
        text = SCRIPT.read_text(encoding="utf-8")
        return self.mod.parse_patterns(re.search(r"^PATTERNS='(.*?)'$", text, re.MULTILINE | re.DOTALL).group(1))

    def test_a_pasted_pem_header_does_not_hide_a_later_complete_key(self):
        key = self.PEM_BEGIN + "\nMIIabc123\n" + self.PEM_END
        data = "".join(json.dumps({"t": t}) + "\n" for t in
                       ("see " + self.PEM_BEGIN + " in the docs", "unrelated text", "my key " + key)).encode()
        new, _, pcount, left = self.masked_json(data, pats=self.real_patterns())
        first, second, third = (json.loads(line)["t"] for line in new.decode().splitlines())
        self.assertNotIn(self.PEM_BEGIN, first)
        self.assertEqual("unrelated text", second)
        self.assertNotIn("MIIabc123", third)
        self.assertNotIn(self.PEM_BEGIN, third)
        self.assertEqual((2, []), (pcount, left))

    def test_a_pem_split_over_strings_of_one_record_is_masked_whole(self):
        # Lead ruling #127622: the header in one string, body and footer in
        # later ones. Main masked header..END across the record; the header
        # alone left the key body in the session record.
        parts = [self.PEM_BEGIN, "MIIbody123", "MIIbody456", self.PEM_END]
        data = (json.dumps({"content": [{"text": t} for t in parts], "t": "kept"}) + "\n").encode()
        new, result = self.masked_file("session.jsonl", data)
        record = json.loads(new)
        self.assertEqual((1, []), (result.pcount, result.left))
        self.assertEqual("kept", record["t"])
        for text in parts:
            self.assertNotIn(text.encode(), new)

    def test_a_pem_split_over_records_is_left_whole_on_every_run(self):
        # Review of build 3603: header, body and END in separate records
        # (or plain lines before a record). Masking the header alone left
        # the body and erased the one signature a later run finds it by, so
        # the retry reported clean. Nothing is cut: LEFT, on every run.
        body = "MIIbody123"
        for text in ("".join(json.dumps({"t": t}) + "\n" for t in (self.PEM_BEGIN, body, self.PEM_END)),
                     self.PEM_BEGIN + "\n" + body + "\n" + json.dumps({"t": self.PEM_END}) + "\n"):
            with self.subTest(data=text[:40]):
                data = text.encode()
                for _ in range(2):
                    data, _, pcount, left = self.masked_json(data, pats=self.real_patterns())
                    self.assertEqual((text.encode(), 0), (data, pcount))
                    self.assertEqual([(text.index(self.PEM_BEGIN), text.index(self.PEM_END) + len(self.PEM_END))], left)
                new, result = self.masked_file("session.jsonl", data)
                self.assertEqual((data, 1), (new, len(result.left)))

    def test_html_escaped_json_forms_are_found_and_masked(self):
        # Go's encoding/json holds <, > and & as \u003c, \u003e and \u0026
        # and U+2028 escaped, with é raw; Gson holds = and ' escaped too.
        value = "Qx7mP2é<abc>&='\u2028zz"
        for escaped in ("Qx7mP2é\\u003cabc\\u003e\\u0026='\\u2028zz", "Qx7mP2\\u00E9\\u003Cabc\\u003E\\u0026\\u003d\\u0027\\u2028zz"):
            with self.subTest(escaped=escaped):
                data = ('{"t": "x ' + escaped + ' y"}\n').encode()
                self.assertEqual("x " + value + " y", json.loads(data)["t"])
                new, count, _, left = self.masked_json(data, [("secret:x", value.encode())])
                self.assertEqual((1, []), (count, left))
                self.assertNotIn(value, json.loads(new)["t"])
                self.assertEqual("x ", json.loads(new)["t"][:2])

    def test_an_authorization_key_and_its_token_are_both_masked(self):
        token = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" + "="
        data = (json.dumps({"headers": {"Authorization": "Bearer " + token}, "t": "kept"}) + "\n").encode()
        new, _, pcount, left = self.masked_json(data, pats=self.real_patterns())
        record = json.loads(new)
        self.assertEqual((1, []), (pcount, left))
        self.assertEqual("kept", record["t"])
        self.assertNotIn(token, new.decode())
        self.assertNotIn(token[:24], new.decode())

    def masked_file(self, name, data, pairs=()):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            result = self.mod.mask_file(str(path), list(pairs), self.real_patterns(), True)
            return path.read_bytes(), result

    def test_a_history_that_opens_with_a_bracket_or_brace_is_masked_raw(self):
        value = b'Qx7mP2"abc123zz'
        for opening in (b"[ -f notes ] && cat notes\n", b"{ echo a; echo b; }\n"):
            for name in (".zsh_history", "notes.json", "old.jsonl.1"):
                with self.subTest(opening=opening, name=name):
                    data = opening + b"export GH=" + self.TOKEN.encode() + b"\ncurl -u x:" + value + b" example.test\n"
                    new, result = self.masked_file(name, data, [("secret:x", value)])
                    self.assertNotIn(self.TOKEN.encode(), new)
                    self.assertNotIn(value, new)
                    self.assertEqual((1, 1, []), (result.count, result.pcount, result.left))

    def test_a_mixed_file_masks_each_line_by_its_own_kind(self):
        value = b"nQx7mP2abc123"
        plain = b"echo a\\" + value + b"\n"                       # plain text: masked raw
        broken = b'{"t": "a"b ' + value + b'"}\n'                 # no JSON: masked raw
        record = b'{"t": "a\\' + value + b'", "k": "' + value + b'"}\n'   # an escape tail, then a real copy
        new, count, _, left = self.masked_json(plain + record + broken + record, [("secret:x", value)])
        lines = new.split(b"\n")
        self.assertNotIn(value, lines[0])
        self.assertNotIn(value, lines[2])
        for line in (lines[1], lines[3]):
            parsed = json.loads(line)
            self.assertEqual("a\nQx7mP2abc123", parsed["t"])
            self.assertNotIn(value.decode(), parsed["k"])
        self.assertEqual(4, count)
        self.assertEqual(2, len(left))

    def test_a_record_still_being_written_is_left_not_broken(self):
        value = b"Qx7mP2abc123zz"
        done = b'{"t": "' + value + b'"}\n'
        open_ = b'{"t": "a\\n' + value
        new, count, _, left = self.masked_json(done + open_, [("secret:x", value)])
        self.assertEqual(1, count)
        self.assertEqual(open_, new[len(done):])
        self.assertEqual(1, len(left))

    def test_any_mixed_file_keeps_its_records_and_masks_its_plain_lines(self):
        # Property test: plain lines and records in any order, values over
        # the bytes that escape. Every record parses, and no plain line
        # keeps the value.
        rng = random.Random(36030)
        alphabet = ['"', "\\", "n", "u", "0", "a", "\t", "é", "/", " ", "{", "[", ":"]
        for _ in range(300):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(12, 20)))
            kinds, lines = [], []
            for _ in range(rng.randint(1, 5)):
                text = "".join(rng.choice(alphabet + [value]) for _ in range(rng.randint(0, 6)))
                if rng.random() < 0.5:
                    kinds.append("json")
                    lines.append(json.dumps({"t": text}, ensure_ascii=rng.random() < 0.5))
                else:
                    kinds.append("plain")
                    lines.append(rng.choice(["[ ", "{ ", "x "]) + text)
            data = ("\n".join(lines) + "\n").encode()
            if self.mod.json_spans(data) == [(0, len(data))]:
                continue    # the plain lines happened to make one JSON document
            new, _, _, _ = self.masked_json(data, [("secret:x", value.encode())])
            for kind, before, after in zip(kinds, lines, new.decode().splitlines()):
                parsed = None
                try:
                    parsed = json.loads(before)
                except ValueError:
                    pass
                if parsed is not None:
                    self.assertNotIn(value, json.dumps(json.loads(after), ensure_ascii=False), (before, after))
                else:
                    self.assertNotIn(value, after, (before, after))

    # Rulings round of build 3603.

    def test_a_document_with_a_byte_order_mark_or_a_bare_number_is_json(self):
        # A first byte that is no brace sent these to plain text, and the
        # number was starred: the document no longer parsed.
        value = b"1797081123456"
        for data in (b"\xef\xbb\xbf" + b'{"timestamp":1797081123456}', b"1797081123456\n",
                     b"\xef\xbb\xbf" + b'{"timestamp":1797081123456}\n{"t": "x"}\n',
                     b'{"t": "x"}\n1797081123456\n'):
            with self.subTest(data=data):
                new, count, _, left = self.masked_json(data, [("secret:x", value)])
                self.assertEqual((data, 0), (new, count))
                self.assertEqual(1, len(left))

    def test_a_raw_form_json_cannot_hold_is_not_searched_in_a_record(self):
        # The value is a backslash, then "nQx7...". The record holds a
        # newline escape and other text: no copy of the value.
        value = b"\\nQx7mP2abc123"
        data = b'{"t": "hello\\nQx7mP2abc123"}\n'
        new, count, _, left = self.masked_json(data, [("secret:x", value)])
        self.assertEqual((data, 0, []), (new, count, left))
        # Its real copy, the backslash escaped, is still masked.
        data = (json.dumps({"t": "hello " + value.decode()}) + "\n").encode()
        new, count, _, _ = self.masked_json(data, [("secret:x", value)])
        self.assertEqual(1, count)
        self.assertNotIn(value.decode(), json.loads(new)["t"])

    def test_a_json_payload_in_a_plain_line_is_masked_in_its_escaped_form(self):
        # Ruled on purpose (build 3603): a history line holds the value as
        # a JSON writer wrote it, and leaving it leaves a decodable copy.
        value = b"Qx7mP2/abc123zz"
        data = b"curl -d '{\"password\":\"Qx7mP2\\/abc123zz\"}' example.test\n"
        new, count, _, left = self.masked_json(data, [("secret:x", value)])
        self.assertEqual((1, []), (count, left))
        self.assertNotIn(b"Qx7mP2", new)
        self.assertTrue(new.startswith(b"curl -d '{\"password\":\"") and new.endswith(b"\"}' example.test\n"))

    def test_mask_file_reads_a_jsonl_suffix_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, aware in (("a.jsonl", True), ("a.json", True), ("a.txt", False)):
                path = Path(tmp) / name
                # Plain text is masked raw; JSON is known by its name or its opening brace.
                path.write_bytes(b'{"t": "a\\nQx7mP2abc123"}\n' if aware else b'echo a\\nQx7mP2abc123\n')
                result = self.mod.mask_file(str(path), [("secret:x", b"nQx7mP2abc123")], [], True)
                self.assertEqual(0 if aware else 1, result.count, name)


if __name__ == "__main__":
    unittest.main()
