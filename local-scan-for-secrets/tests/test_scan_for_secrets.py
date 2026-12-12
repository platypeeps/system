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
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

FOLDER = Path(__file__).resolve().parent.parent
REPO = FOLDER.parent
SCRIPT = FOLDER / "scan-for-secrets.sh"


def isolate_jev(env: dict) -> None:
    """Keep a `jev` on the inherited PATH out of the operator's ledger,
    collector and trace corpus: `enabled --record` writes a row even with the
    stage off."""
    env["JEV_METER"] = "0"
    env.pop("JEV_METER_DB", None)
    env.pop("JEV_TRACES_URL", None)
    env["JEV_CORPUS"] = "0"
    env.pop("JEV_CORPUS_DIR", None)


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
        isolate_jev(self.env)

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
            # The stage is off, so a `jev` on the inherited PATH asks no Kev.
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path,
                       JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path,
                       JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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
            env = dict(os.environ, HOME=str(root / "home"), SYSTEM_TOOLS_CONFIG=str(root / "config"), PATH=path,
                       JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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
                       S4S_CONF=str(conf), S4S_SCRATCH_ROOTS=str(home / "scratch"), JEV_SECRET_SCAN="0")
            isolate_jev(env)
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
                env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path,
                           S4S_SCRATCH_ROOTS=str(home / "scratch"), JEV_SECRET_SCAN="0")
                env.pop("S4S_CONF", None)
                isolate_jev(env)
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
                       S4S_SCRATCH_ROOTS=str(home / "scratch"), JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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
                (home / "scratch").mkdir()
                # A target before the config dirs: with none, the list was empty and grep searched all of $HOME.
                (home / "repos").mkdir()
                (home / ".codex" / "log").mkdir(parents=True)
                (home / ".codex" / "log" / "codex-tui.log").write_text(f'key = "{self.FAKE}"\n')
                env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path,
                           S4S_SCRATCH_ROOTS=str(home / "scratch"), JEV_SECRET_SCAN="0")
                env.pop("S4S_CONF", None)
                isolate_jev(env)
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
            (home / "scratch").mkdir()
            for name in self.TRANSCRIPTS + self.KEPT:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text(f'{{"key": "{self.FAKE}", "pasted": "{self.VALUE}"}}\n')
            env = dict(os.environ, HOME=str(home), SYSTEM_TOOLS_CONFIG=str(home / "config"), PATH=path,
                       S4S_SCRATCH_ROOTS=str(home / "scratch"), JEV_SECRET_SCAN="0")
            env.pop("S4S_CONF", None)
            isolate_jev(env)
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


class Recorder(BaseHTTPRequestHandler):
    """A stub endpoint that answers a System One request and keeps each body."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self.server.seen.append(body)
        answers = {qid: {"type": "noul", "noul": 0.1} for qid in body.get("questions", {})}
        data = json.dumps({"model": "stub", "answers": answers}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TheLocalJudgment(unittest.TestCase):
    """Each hit is asked of the local Kev alone, and the scan does not change
    (sd:2761). `jev` is the real `local-jev/jev.sh` on a PATH of this case's
    own; Kev, Jev and the Haiku arm are stubs on loopback, all switched on, so
    a hit that reached anything but Kev would show in a stub's count."""

    #: Joined here, so this file is not a finding of the repository scan.
    TOKEN = "ghp_" + "Zq7" * 12

    @classmethod
    def setUpClass(cls):
        cls.kev, cls.remote = serve(), serve()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.kev, cls.remote):
            server.shutdown()
            server.server_close()

    def setUp(self):
        self.kev.seen.clear()
        self.remote.seen.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        for name in ("home", "tree", "bin", "config", "corpus"):
            (self.root / name).mkdir()
        # Two hits in one file: ripgrep orders files differently run to run.
        (self.root / "tree" / "one.txt").write_text(f"token = {self.TOKEN}\nother = {self.TOKEN}\n",
                                                    encoding="utf-8")
        (self.root / "bin" / "jev").symlink_to(REPO / "local-jev" / "jev.sh")
        remote = "http://127.0.0.1:%d" % self.remote.server_address[1]
        self.env = dict(
            os.environ, HOME=str(self.root / "home"), SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
            PATH=f"{self.root / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            JEV_COMPARE_KEV_URL="http://127.0.0.1:%d/v1/systemone" % self.kev.server_address[1],
            # Pinned on: an operator's own JEV_ENABLED=0 would switch every call here off.
            JEV_ENABLED="1",
            JEV_FLAG_FILE=str(self.root / "config" / "enabled"), JEV_SHADOW="0", JEV_METER="0",
            TYPESAFE_API_KEY="test-key", JEV_URL=remote + "/v1/systemone",
            # Listed, with both arms on: a local-only stage still reaches no arm.
            JEV_COMPARE_STAGES="JEV_SECRET_SCAN", JEV_COMPARE_HAIKU_VIA="anthropic",
            JEV_COMPARE_ANTHROPIC_KEY="test-key", JEV_COMPARE_ANTHROPIC_URL=remote + "/v1/messages",
            JEV_CORPUS="1", JEV_CORPUS_DIR=str(self.root / "corpus"))
        self.env.pop("S4S_CONF", None)
        self.env.pop("JEV_SECRET_SCAN", None)
        # An inherited endpoint would send this suite's spans to the operator's collector.
        self.env.pop("JEV_TRACES_URL", None)

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self, **extra):
        return subprocess.run(["sh", str(SCRIPT), "scan"], cwd=self.root / "tree", env=dict(self.env, **extra),
                              capture_output=True, text=True, timeout=120)

    def seen(self, result):
        return (result.returncode, result.stdout, result.stderr)

    def test_a_bare_call_scans_like_scan(self):
        """REGRESSION (sd:11294 lead review): the operator's `s4s` alias runs
        the script with no mode; a bare call (or flags alone) must still scan."""
        for extra in ([], ["-a"]):
            bare = subprocess.run(["sh", str(SCRIPT), *extra], cwd=self.root / "tree",
                                  env=dict(self.env, JEV_SECRET_SCAN="0"),
                                  capture_output=True, text=True, timeout=120)
            named = subprocess.run(["sh", str(SCRIPT), "scan", *extra], cwd=self.root / "tree",
                                   env=dict(self.env, JEV_SECRET_SCAN="0"),
                                   capture_output=True, text=True, timeout=120)
            self.assertEqual(self.seen(named), self.seen(bare), extra)

    def test_the_scan_is_the_same_with_the_stage_on_off_and_kev_down(self):
        # Without this case's `jev`. The inherited PATH may hold an installed
        # one, so the stage is switched off as well.
        without = self.seen(self.scan(PATH=self.env["PATH"].split(":", 1)[1],
                                      JEV_SECRET_SCAN="0"))
        self.assertEqual(without[0], 2, without)
        self.assertEqual(self.kev.seen, [])
        cases = {"on": {}, "off": {"JEV_SECRET_SCAN": "0"},
                 "kev down": {"JEV_COMPARE_KEV_URL": "http://127.0.0.1:9/v1/systemone"}}
        for name, extra in cases.items():
            with self.subTest(stage=name):
                self.assertEqual(self.seen(self.scan(**extra)), without)

    def test_each_hit_reaches_kev_and_nothing_else(self):
        self.scan()
        self.assertEqual(len(self.kev.seen), 2)
        self.assertTrue(all(self.TOKEN in body["state"] for body in self.kev.seen))
        self.assertEqual(self.remote.seen, [])

    def test_the_corpus_keeps_each_hit_as_a_hash_and_never_as_text(self):
        self.scan()
        files = list((self.root / "corpus").glob("*.jsonl"))
        lines = [json.loads(line) for path in files for line in path.read_text().splitlines()]
        # Each hit is a Kev call and its shadow: the scanner's own `yes`.
        self.assertEqual(sorted((r["stage"], r["arm"]) for r in lines),
                         [("JEV_SECRET_SCAN", "baseline")] * 2 + [("JEV_SECRET_SCAN", "kev")] * 2)
        self.assertTrue(all(r["request"]["state_sha256"] for r in lines if r["arm"] == "kev"))
        self.assertNotIn(self.TOKEN, "".join(path.read_text() for path in files))

    def test_each_hit_is_named_by_its_location_and_the_run_is_one_id(self):
        """`--subject` hashes `path:line`, never the token; one `JEV_RUN` per run (sd:2953)."""
        stub = self.root / "stub"
        stub.mkdir()
        (stub / "jev").write_text(
            '#!/bin/sh\nprintf \'%s run=%s\\n\' "$*" "${JEV_RUN:-}" >> "$JEV_STUB_LOG"\n'
            'cat >/dev/null\n')
        (stub / "jev").chmod(0o755)
        log = self.root / "calls"
        result = self.scan(PATH=f"{stub}:{self.env['PATH']}", JEV_STUB_LOG=str(log), JEV_RUN="")
        calls = log.read_text().splitlines()
        self.assertEqual([line.split()[0] for line in calls], ["enabled", "noul", "noul"])
        subjects = sorted(re.search(r"--subject (\S+)", line).group(1) for line in calls[1:])
        # The report names each hit's location; ripgrep prints `one.txt`, `grep -E` `./one.txt`.
        locations = re.findall(r"^\s+(\S*one\.txt:\d+):", result.stdout, re.M)
        self.assertEqual(len(locations), 2, result.stdout)
        expected = sorted("secret-scan:" + hashlib.sha256(f"{where}\n".encode()).hexdigest()[:16]
                          for where in locations)
        self.assertEqual(subjects, expected)
        self.assertNotIn(self.TOKEN[4:], " ".join(subjects))
        runs = {line.rsplit("run=", 1)[1] for line in calls}
        self.assertEqual(len(runs), 1, runs)
        self.assertRegex(runs.pop(), r"^secret-scan-\d{8}T\d{6}-[0-9a-f]{4}$")

    def test_a_colon_in_the_path_keeps_each_line_apart(self):
        """`a:b.txt:1` and `a:b.txt:2` are two subjects: the path keeps its colon."""
        (self.root / "tree" / "one.txt").unlink()
        (self.root / "tree" / "a:b.txt").write_text(f"token = {self.TOKEN}\nother = {self.TOKEN}\n",
                                                    encoding="utf-8")
        stub = self.root / "stub"
        stub.mkdir()
        (stub / "jev").write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$JEV_STUB_LOG"\ncat >/dev/null\n')
        (stub / "jev").chmod(0o755)
        log = self.root / "calls"
        result = self.scan(PATH=f"{stub}:{self.env['PATH']}", JEV_STUB_LOG=str(log))
        subjects = sorted(re.search(r"--subject (\S+)", line).group(1)
                          for line in log.read_text().splitlines()[1:])
        # ripgrep names the file `a:b.txt`, `grep -E` `./a:b.txt`.
        where = "./a:b.txt" if "./a:b.txt" in result.stdout else "a:b.txt"
        self.assertEqual(subjects, sorted("secret-scan:" + hashlib.sha256(f"{where}:{n}\n".encode()).hexdigest()[:16]
                                          for n in (1, 2)))

    def test_a_colon_digits_colon_in_the_path_keeps_each_line_apart(self):
        """`a:12:b.txt` holds two hits, so two subjects: the path is its own field (sd:2977)."""
        (self.root / "tree" / "one.txt").unlink()
        (self.root / "tree" / "a:12:b.txt").write_text(f"token = {self.TOKEN}\nother = {self.TOKEN}\n",
                                                       encoding="utf-8")
        stub = self.root / "stub"
        stub.mkdir()
        (stub / "jev").write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$JEV_STUB_LOG"\ncat >> "$JEV_STUB_LOG.in"\n')
        (stub / "jev").chmod(0o755)
        log = self.root / "calls"
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                log.unlink(missing_ok=True)
                Path(f"{log}.in").unlink(missing_ok=True)
                result = self.scan(PATH=f"{stub}:{path}", JEV_STUB_LOG=str(log))
                subjects = sorted(re.search(r"--subject (\S+)", line).group(1)
                                  for line in log.read_text().splitlines()[1:])
                where = "./a:12:b.txt" if "./a:12:b.txt" in result.stdout else "a:12:b.txt"
                self.assertEqual(subjects, sorted("secret-scan:" + hashlib.sha256(f"{where}:{n}\n".encode())
                                                  .hexdigest()[:16] for n in (1, 2)))
                # Kev still reads the hit as `path:line:match`.
                self.assertEqual(sorted(Path(f"{log}.in").read_text().splitlines()),
                                 [f"{where}:{n}:{self.TOKEN}" for n in (1, 2)])

    def test_the_report_prints_a_colon_path_with_its_line_and_kind(self):
        """`a:b.txt` reports as `a:b.txt:1: ghp_…`, the provider named (sd:2977)."""
        (self.root / "tree" / "one.txt").unlink()
        (self.root / "tree" / "a:b.txt").write_text(f"token = {self.TOKEN}\n", encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                result = self.scan(PATH=path, JEV_SECRET_SCAN="0")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"(?m)^  (\./)?a:b\.txt:1: ghp_Zq7Z… \[GitHub classic PAT\]$")

    def test_the_stage_switched_off_asks_nobody(self):
        self.scan(JEV_SECRET_SCAN="0")
        self.assertEqual((self.kev.seen, self.remote.seen), ([], []))

    def test_the_hits_asked_per_run_are_capped(self):
        self.scan(S4S_JEV_MAX_HITS="1")
        self.assertEqual(len(self.kev.seen), 1)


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
        isolate_jev(self.env)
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
                              input="\n".join(str(p) for p in paths) + "\n",
                              env=env, capture_output=True, text=True, timeout=60)

    def main_in_process(self, path: Path, pairs: str = "") -> tuple[int, str]:
        env = {"S4S_PATTERNS": self.PATTERN, "S4S_PAIRS": pairs, "S4S_APPLY": "1"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.StringIO("%s\n" % path)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = self.mod.main()
        return code, err.getvalue()

    # Row 1: a sound mask keeps the length, the inode and the mode.
    def test_a_mask_keeps_the_length_the_inode_and_the_mode(self):
        path = self.log("session.jsonl")
        before = os.stat(path)
        result = self.mod.mask_file(str(path), [], self.pats, True)
        after = os.stat(path)
        self.assertEqual(result, (0, 1))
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
        head = b"x" * (4096 - 10)
        path.write_bytes(head + self.TOKEN.encode() + b"\n")
        patch, calls = self.fail_on_second("pwrite", lambda real, *a: real(*a))
        with patch:
            self.mod.mask_file(str(path), [], self.pats, True)
        self.assertEqual([(len(bytes(data)), offset) for _fd, data, offset in calls], [(len(self.TOKEN), len(head))])
        self.assertEqual(path.read_bytes(), head + self.MASKED.encode() + b"\n")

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
    (sd:1254). A fixture $HOME and fixture scratch roots only: no live file
    is read or rewritten."""

    #: Joined here, so this file is not a finding of the repository scan.
    TOKEN = "ghp_" + "Zq7" * 12

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        (self.root / "scratch").mkdir()
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
                        S4S_SCRATCH_ROOTS=str(self.root / "scratch"), JEV_SECRET_SCAN="0")
        self.env.pop("S4S_CONF", None)
        isolate_jev(self.env)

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
        (self.root / "scratch").mkdir()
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
                   PATH=f"{self.stub}:{searcher_path}", S4S_SCRATCH_ROOTS=str(self.root / "scratch"),
                   JEV_SECRET_SCAN="0", FAKE_STORE_VALUE=self.SECRET)
        env.pop("S4S_CONF", None)
        env.pop("S4S_PAIRS", None)
        isolate_jev(env)
        return env

    def test_scan_finds_a_store_only_value_and_never_passes_it_as_an_argument(self):
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        for searcher, path in UrlCredentials.SEARCHERS.items():
            with self.subTest(searcher=searcher):
                self.argv_log.unlink(missing_ok=True)
                result = subprocess.run(["sh", str(SCRIPT), "scan"], cwd=self.root / "tree", env=self.env(path),
                                        capture_output=True, text=True, timeout=120)
                self.assertIn("YOURS: $secret:example-store-token found in", result.stdout, result.stderr)
                self.assertNotIn(self.SECRET, result.stdout + result.stderr)
                self.assertTrue(self.argv_log.exists())
                self.assertNotIn(self.SECRET, self.argv_log.read_text())

    def test_mask_redacts_a_store_only_value_in_place(self):
        session = self.home / ".codex" / "sessions" / "rollout.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text('{"text": "value %s"}\n' % self.SECRET, encoding="utf-8")
        result = subprocess.run(["sh", str(SCRIPT), "mask", "--apply", "--no-prune"], cwd=self.root,
                                env=self.env(os.environ.get("PATH", "/usr/bin:/bin")),
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = session.read_text()
        self.assertNotIn(self.SECRET, text)
        self.assertIn("*" * len(self.SECRET), text)
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_one_unreadable_item_costs_that_item_only(self):
        # Review of sd:13543: one missing item failed the batch read, and
        # every readable store value went unsearched and unmasked.
        registry = self.root / "config" / "secrets" / "secrets.list"
        registry.write_text("example-missing-token keychain:system-tools/example-missing-token"
                            " local-notify personal -\n" + registry.read_text(), encoding="utf-8")
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        result = subprocess.run(["sh", str(SCRIPT), "scan"], cwd=self.root / "tree", env=self.env("/usr/bin:/bin"),
                                capture_output=True, text=True, timeout=120)
        self.assertIn("YOURS: $secret:example-store-token found in", result.stdout, result.stderr)
        self.assertIn("local-secrets value not read: example-missing-token:", result.stderr)
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_a_helper_that_exits_non_zero_keeps_the_values_it_printed(self):
        # Review of sd:13543: `$(helper) || VAR=""` dropped every value the
        # helper had printed when it then exited non-zero.
        real = shutil.which("python3", path="/usr/bin:/bin")
        self.write_stub("python3", f'case "$1" in */store_pairs.py) "{real}" "$@"; exit 1 ;; esac\n'
                                   f'exec "{real}" "$@"\n')
        (self.root / "tree" / "notes.txt").write_text("pasted %s here\n" % self.SECRET, encoding="utf-8")
        env = self.env("/usr/bin:/bin")
        (self.stub / "python3").chmod(0o755)
        result = subprocess.run(["sh", str(SCRIPT), "scan"], cwd=self.root / "tree", env=env,
                                capture_output=True, text=True, timeout=120)
        self.assertIn("YOURS: $secret:example-store-token found in", result.stdout, result.stderr)
        self.assertIn("store_pairs.py exited 1", result.stderr)

    def test_an_unreadable_store_is_named_and_the_scan_goes_on(self):
        self.write_stub("security", "exit 44\n")
        (self.root / "tree" / "notes.txt").write_text("nothing\n", encoding="utf-8")
        result = subprocess.run(["sh", str(SCRIPT), "scan"], cwd=self.root / "tree",
                                env=self.env("/usr/bin:/bin"), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("local-secrets value not read: example-store-token:", result.stderr)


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
            isolate_jev(env)
            result = subprocess.run(["sh", str(SCRIPT), "--help"], env=env,
                                    capture_output=True, text=True, timeout=60)
            ran = marker.exists()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(ran, "help ran the `scan` stub")
        self.assertIn("a bare call, or `scan`", result.stdout)
        self.assertIn("usage: scan-for-secrets.sh ", result.stdout)


if __name__ == "__main__":
    unittest.main()
