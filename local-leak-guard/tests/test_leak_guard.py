"""leak-guard.sh against throwaway git repositories.

Every test runs the real entrypoint as a subprocess with HOME, the git global
config and SYSTEM_TOOLS_CONFIG in a temporary directory. The patterns are
synthetic; the operator's pattern file is never read.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "leak-guard.sh"
LIB = HERE.parent.parent / "lib"

SECRET = "zebra-canary-4711"
PATTERNS = "# synthetic test patterns\n\nzebra-canary-[0-9]+\n"


def utf8_locale() -> str:
    """A UTF-8 locale this machine has; macOS names one, Linux images another."""
    have = subprocess.run(["locale", "-a"], capture_output=True, text=True,
                          errors="replace", check=False).stdout.split()
    for name in ("en_US.UTF-8", "C.UTF-8", "C.utf8", "en_US.utf8"):
        if name in have:
            return name
    return "en_US.UTF-8"


def strip_commit_hook(text: str) -> str:
    """The guard as it was before the commit-hook verb (sd:12843)."""
    for line in ('  commit-hook) cmd_commit_hook "$@" ;;\n',
                 "  leak-guard.sh commit-hook MSGFILE    (git commit-msg)\n"):
        assert line in text, line
        text = text.replace(line, "")
    return text


class LeakGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.config = self.tmp / "config"
        self.config.mkdir()
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = Test\n\temail = test@example.test\n"
            "[init]\n\tdefaultBranch = main\n"
        )
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "TMPDIR": str(self.tmp),
            "SYSTEM_TOOLS_CONFIG": str(self.config),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
        }
        # A copy outside git: run from this checkout, install would name the
        # main checkout's script when this one is a linked worktree (sd:3390).
        self.script = self.copy_guard(self.tmp / "copy")
        self.remote = self.tmp / "remote.git"
        self.git(self.tmp, "init", "-q", "--bare", str(self.remote))
        self.repo = self.tmp / "repo"
        self.git(self.tmp, "clone", "-q", str(self.remote), str(self.repo))
        self.commit("README", "hello\n", "initial")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # helpers

    def git(self, cwd: pathlib.Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, env=self.env, check=True,
            capture_output=True, text=True,
        ).stdout

    @staticmethod
    def copy_guard(root: pathlib.Path) -> pathlib.Path:
        shutil.copytree(HERE.parent, root / "local-leak-guard",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, root / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        return root / "local-leak-guard" / "leak-guard.sh"

    def commit(self, name: str, text: str, message: str) -> str:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git(self.repo, "add", "-A")
        # --no-verify: these commits test the push; try_commit tests the commit.
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", message)
        return self.git(self.repo, "rev-parse", "HEAD").strip()

    def run_guard(self, *args: str, cwd: pathlib.Path | None = None,
                  stdin: str = "", script: pathlib.Path | None = None,
                  ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(script or self.script), *args], cwd=cwd or self.repo, env=self.env,
            input=stdin, capture_output=True, text=True, timeout=60,
            errors="replace",
        )

    def test_a_skipped_line_with_invalid_utf8_is_still_removed(self) -> None:
        # Merge of sd:12871 and sd:12876: the skipped-line grep read only
        # in the locale, where a line with invalid bytes never matches, so
        # a forged cut block kept the value in the message git records.
        self.write_patterns()
        self.run_guard("install")
        self.env["LC_ALL"] = utf8_locale()
        (self.tmp / "top").write_text("add\n")
        (self.tmp / "bottom").write_bytes(
            (self.CUT + "# Do not modify or remove the line above.\n"
             "# Everything below it will be ignored.\nkept tail\n").encode()
            + b"\xff " + SECRET.encode() + b"\n")
        editor = self.editor(
            f"cat '{self.tmp}/top' \"$1\" '{self.tmp}/bottom' > \"$1.new\""
            " && mv \"$1.new\" \"$1\"\n")
        result = subprocess.run(["git", "commit", "-q", "--allow-empty"], cwd=self.repo,
                                env={**self.env, "GIT_EDITOR": editor},
                                capture_output=True, timeout=60)
        message = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=self.repo,
                                 env=self.env, capture_output=True, check=True).stdout
        self.assertIn(b"kept tail", message, result.stderr)
        self.assertNotIn(SECRET.encode(), message)
        self.assertIn(b"removed 1 message line", result.stderr)

    def test_a_skipped_line_only_the_byte_reading_matches_is_kept(self) -> None:
        # Review 5: the byte reading removed valid UTF-8 text git keeps.
        self.write_patterns(PATTERNS + self.BYTE_ONLY)
        self.run_guard("install")
        self.env["LC_ALL"] = utf8_locale()
        cut = self.CUT + ("# Do not modify or remove the line above.\n"
                          "# Everything below it will be ignored.\n")
        result = self.forged_commit("add\n", cut + f"kept {self.BYTE_TEXT}\n",
                                    "--allow-empty")
        self.assertIn(f"kept {self.BYTE_TEXT}",
                      self.git(self.repo, "log", "-1", "--format=%B"), result.stderr)
        self.assertNotIn("removed", result.stderr)

    def push(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "push", "origin", "HEAD:main"], cwd=self.repo,
            env=self.env, capture_output=True, text=True, timeout=60,
        )

    def write_patterns(self, text: str = PATTERNS) -> None:
        (self.config / "privacy-patterns").write_text(text)

    def assertRefused(self, result, sha: str) -> None:
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(sha, result.stderr)
        # The report names where, never what.
        self.assertNotIn(SECRET, result.stderr)
        self.assertNotIn(SECRET, result.stdout)

    # interface

    def test_help_exits_zero(self) -> None:
        for arg in ("help", "-h", "--help"):
            result = self.run_guard(arg)
            self.assertEqual(result.returncode, 0)
            self.assertIn("leak-guard.sh check", result.stdout)

    def test_no_argument_prints_usage_to_stderr_and_exits_one(self) -> None:
        result = self.run_guard()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Usage:", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_unknown_verb_exits_one(self) -> None:
        self.assertEqual(self.run_guard("nope").returncode, 1)

    # pattern file

    def test_missing_pattern_file_warns_and_passes(self) -> None:
        self.commit("a.txt", f"{SECRET}\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0)
        self.assertIn("no pattern file", result.stderr)

    def test_comment_and_blank_lines_match_nothing(self) -> None:
        self.write_patterns("# only a comment\n\n   \n")
        self.commit("a.txt", "anything at all\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("holds no pattern", result.stderr)

    def test_invalid_pattern_fails_check_closed(self) -> None:
        """sd:8803: grep exit 2 was read as clean, so check passed."""
        self.write_patterns("zebra-canary-[0-9+\n")
        self.commit("a.txt", "anything\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("could not apply", result.stderr)
        # grep's own message quotes the pattern; it must not reach stderr.
        self.assertNotIn("zebra-canary", result.stderr)

    def test_invalid_pattern_refuses_a_push(self) -> None:
        self.write_patterns("zebra-canary-[0-9+\n")
        self.run_guard("install")
        sha = self.commit("a.txt", "clean\n", "add")
        pushed = self.push()
        self.assertNotEqual(pushed.returncode, 0, pushed.stderr)
        self.assertNotEqual(self.git(self.remote, "rev-parse", "main").strip(), sha)

    def test_leak_guard_patterns_names_another_file(self) -> None:
        other = self.tmp / "other-patterns"
        other.write_text("quokka\n")
        self.env["LEAK_GUARD_PATTERNS"] = str(other)
        sha = self.commit("a.txt", "a quokka\n", "add")
        self.assertRefused(self.run_guard("check"), sha)

    # check

    def test_clean_commit_passes(self) -> None:
        self.write_patterns()
        self.commit("a.txt", "nothing private\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_added_line_is_refused(self) -> None:
        self.write_patterns()
        sha = self.commit("docs/a.txt", f"host is {SECRET}\n", "add")
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertIn("added line docs/a.txt", result.stderr)

    def test_commit_message_is_refused(self) -> None:
        self.write_patterns()
        sha = self.commit("a.txt", "fine\n", f"deploy to {SECRET}")
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertIn("message", result.stderr)

    def test_file_path_is_refused_and_withheld(self) -> None:
        self.write_patterns()
        sha = self.commit(f"{SECRET}.conf", "fine\n", "add")
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertIn("path withheld", result.stderr)

    def test_removed_line_passes(self) -> None:
        self.commit("a.txt", f"{SECRET}\n", "add")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.write_patterns()
        self.commit("a.txt", "clean\n", "scrub")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_line_added_then_removed_is_still_refused(self) -> None:
        self.write_patterns()
        sha = self.commit("a.txt", f"{SECRET}\n", "add")
        self.commit("a.txt", "clean\n", "scrub")
        self.assertRefused(self.run_guard("check"), sha)

    def test_line_cut_mid_utf8_char_is_still_checked(self) -> None:
        # git cuts a hunk header mid character; awk in a UTF-8 locale
        # exited 2 on it ("towc: multibyte conversion failure", sd:8069).
        self.write_patterns()
        (self.repo / "a.txt").write_bytes(
            b"Done \xe2\x86\nhost is " + SECRET.encode() + b"\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "add")
        sha = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.env["LC_ALL"] = "en_US.UTF-8"
        result = self.run_guard("check")
        self.assertNotIn("multibyte", result.stderr)
        self.assertRefused(result, sha)

    # A tracked .gitattributes or a textconv driver turns added text into
    # "Binary files differ" or converted text (sd:12876).
    HIDERS = {
        "-diff": "a.txt -diff\n",
        "binary": "a.txt binary\n",
        "textconv": "a.txt diff=conv\n",
    }

    def hide_from_diff(self, cwd: pathlib.Path, how: str) -> None:
        (cwd / ".gitattributes").write_text(self.HIDERS[how])
        # A driver that prints nothing: the added line vanishes from diffs.
        self.git(cwd, "config", "diff.conv.textconv", "true")

    def test_attributes_do_not_hide_an_added_line_from_check(self) -> None:
        for how in self.HIDERS:
            with self.subTest(how=how):
                self.tearDown()
                self.setUp()
                self.write_patterns()
                self.hide_from_diff(self.repo, how)
                sha = self.commit("a.txt", f"host is {SECRET}\n", "add")
                result = self.run_guard("check")
                self.assertRefused(result, sha)
                self.assertIn("added line a.txt", result.stderr)

    # A textconv driver can decode what the raw blob hides; the raw read
    # must add to the decoded one, not replace it (sd:12876 review 5).
    def rot13_driver(self) -> None:
        conv = self.tmp / "rot13.sh"
        conv.write_text("tr 'A-Za-z' 'N-ZA-Mn-za-m' < \"$1\"\n")
        (self.repo / ".gitattributes").write_text("*.r13 diff=rot\n")
        self.git(self.repo, "config", "diff.rot.textconv", f"sh '{conv}'")
        self.commit(".gitattributes", "*.r13 diff=rot\n", "attributes")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")

    ROT13 = SECRET.translate(str.maketrans(
        "abcdefghijklmnopqrstuvwxyz", "nopqrstuvwxyzabcdefghijklm"))

    def test_check_reads_what_a_textconv_driver_decodes(self) -> None:
        self.write_patterns()
        self.rot13_driver()
        sha = self.commit("a.r13", f"host is {self.ROT13}\n", "add")
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertIn("added line a.r13", result.stderr)

    def test_commit_hook_reads_what_a_textconv_driver_decodes(self) -> None:
        self.write_patterns()
        self.rot13_driver()
        self.run_guard("install")
        result = self.try_commit(self.repo, "a.r13", f"host is {self.ROT13}\n", "add")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("added line a.r13", result.stderr)

    def test_a_merge_resolution_is_read_through_its_textconv_driver(self) -> None:
        self.write_patterns()
        self.rot13_driver()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("c.r13", "side\n", "side")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("c.r13", "main\n", "main")
        self.run_guard("install")
        subprocess.run(["git", "merge", "-q", "side"], cwd=self.repo, env=self.env,
                       capture_output=True, text=True, timeout=60)
        result = self.try_commit(self.repo, "c.r13", f"main\n{self.ROT13}\n", "merge side")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("added line c.r13", result.stderr)

    def test_a_failing_textconv_driver_fails_closed(self) -> None:
        # A diff git cannot produce is no proof of a clean commit.
        self.write_patterns()
        self.rot13_driver()
        self.git(self.repo, "config", "diff.rot.textconv", "false")
        self.commit("a.r13", f"host is {self.ROT13}\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("git show", result.stderr)

    # The byte reading is for lines the locale cannot read. On valid UTF-8
    # it reads `..` as two bytes of one letter and matches what the
    # operator's pattern does not (sd:12876 review 5).
    BYTE_ONLY = "zebra..canary-[0-9]+\n"
    BYTE_TEXT = "zebra\u00e9canary-42"

    def test_valid_utf8_that_only_the_byte_reading_matches_passes(self) -> None:
        self.write_patterns(PATTERNS + self.BYTE_ONLY)
        self.env["LC_ALL"] = utf8_locale()
        self.commit("a.txt", f"host {self.BYTE_TEXT}\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.run_guard("install")
        result = self.try_commit(self.repo, "b.txt", f"host {self.BYTE_TEXT}\n", "add b")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_path_only_the_byte_reading_matches_is_named(self) -> None:
        self.write_patterns(PATTERNS + self.BYTE_ONLY)
        self.env["LC_ALL"] = utf8_locale()
        name = f"{self.BYTE_TEXT}.txt"
        sha = self.commit(name, f"host {SECRET}\n", "add")
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertIn(f"added line {name}", result.stderr)

    # Bytes a forced-text diff carries must not stop the reader: awk ends a
    # record at NUL, grep in a UTF-8 locale skips invalid bytes, and git
    # quotes a non-ASCII path in octal (sd:12876 review round 1).
    def commit_bytes(self, name: str, data: bytes) -> str:
        (self.repo / name).write_bytes(data)
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", "add")
        return self.git(self.repo, "rev-parse", "HEAD").strip()

    def test_a_nul_byte_before_a_value_on_its_line_does_not_hide_it(self) -> None:
        self.write_patterns()
        sha = self.commit_bytes("a.bin", b"\x00 host is " + SECRET.encode() + b"\n")
        self.assertRefused(self.run_guard("check"), sha)

    def test_a_nul_byte_a_pattern_dot_matches_is_still_matched(self) -> None:
        # Last review round: deleting the NUL left nothing for `.` to match.
        self.write_patterns("zebra.canary-[0-9]+\n")
        sha = self.commit_bytes("a.bin", b"zebra\x00canary-42\n")
        self.assertEqual(self.run_guard("check").returncode, 1)
        self.run_guard("install")
        (self.repo / "b.bin").write_bytes(b"zebra\x00canary-42\n")
        self.git(self.repo, "add", "-A")
        result = subprocess.run(["git", "commit", "-q", "-m", "add b"], cwd=self.repo,
                                env=self.env, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.head(self.repo), sha)

    def test_a_pattern_that_excludes_the_stand_in_still_matches_a_nul(self) -> None:
        # Ruling round: `[^\x01]` matched neither the deleted NUL nor \001.
        self.write_patterns("^a[^\x01]b$\n")
        sha = self.commit_bytes("a.bin", b"a\x00b\n")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"{sha} added line a.bin", result.stderr)
        self.run_guard("install")
        (self.repo / "b.bin").write_bytes(b"a\x00b\n")
        self.git(self.repo, "add", "-A")
        result = subprocess.run(["git", "commit", "-q", "-m", "add b"], cwd=self.repo,
                                env=self.env, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.head(self.repo), sha)

    def test_a_nul_byte_inside_a_value_does_not_hide_it(self) -> None:
        self.write_patterns()
        half = len(SECRET) // 2
        sha = self.commit_bytes(
            "a.bin", SECRET[:half].encode() + b"\x00" + SECRET[half:].encode() + b"\n")
        self.assertRefused(self.run_guard("check"), sha)

    def test_a_nul_byte_does_not_hide_a_unicode_class_match(self) -> None:
        self.write_patterns(self.UNICODE_CLASS)
        self.commit_bytes("a.bin", b"x\x00 z\xc3\xa9bra-42\n")
        self.env["LC_ALL"] = utf8_locale()
        self.assertEqual(self.run_guard("check").returncode, 1)

    def test_invalid_utf8_does_not_hide_a_value_in_a_utf8_locale(self) -> None:
        self.write_patterns()
        sha = self.commit_bytes("a.bin", b"\xff\xfe host is " + SECRET.encode() + b"\n")
        self.env["LC_ALL"] = utf8_locale()
        self.assertRefused(self.run_guard("check"), sha)

    def test_a_non_ascii_path_is_matched_as_committed_and_withheld(self) -> None:
        self.write_patterns("z\u00e9bra-[0-9]+\n")
        sha = self.commit("z\u00e9bra-42.txt", "fine\n", "add")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(sha, result.stderr)
        self.assertIn("path withheld", result.stderr)

    # Patterns are read as the operator wrote them, in their locale, and
    # the bytes are read too: neither reading may hide a hit or print a
    # path the other would withhold (sd:12876 review round 2).
    UNICODE_CLASS = "z[[:alpha:]]bra-[0-9]+\n"

    def test_a_unicode_class_pattern_still_matches_in_a_utf8_locale(self) -> None:
        self.write_patterns(self.UNICODE_CLASS)
        sha = self.commit("a.txt", "host z\u00e9bra-42\n", "add")
        self.env["LC_ALL"] = utf8_locale()
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"{sha} added line a.txt", result.stderr)

    def test_a_path_only_a_unicode_class_matches_is_withheld(self) -> None:
        # The file's bytes hit in the C reading, its name in the locale's.
        self.write_patterns(PATTERNS + self.UNICODE_CLASS)
        sha = self.commit_bytes("z\u00e9bra-42.bin",
                                b"\xff\xfe host " + SECRET.encode() + b"\n")
        self.env["LC_ALL"] = utf8_locale()
        result = self.run_guard("check")
        self.assertRefused(result, sha)
        self.assertNotIn("bra-42", result.stderr)
        self.assertIn("added line (path withheld", result.stderr)

    def test_an_anchored_pattern_withholds_a_path_with_a_space(self) -> None:
        # git ends the +++ header of a path with a space in a tab; kept, it
        # hid the path from `^...$` and the report printed it (round 3).
        self.write_patterns("^zebra canary$\n")
        sha = self.commit_bytes("zebra canary", b"\x00\nzebra canary\n")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"{sha} path (path withheld", result.stderr)
        self.assertIn(f"{sha} added line (path withheld", result.stderr)
        self.assertNotIn("zebra canary", result.stderr)

    def test_a_nul_byte_does_not_hide_an_added_line(self) -> None:
        self.write_patterns()
        (self.repo / "a.bin").write_bytes(
            b"\x00\x01head\nhost is " + SECRET.encode() + b"\n")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", "add")
        sha = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.assertRefused(self.run_guard("check"), sha)

    def test_pushed_commits_are_not_checked_again(self) -> None:
        self.commit("a.txt", f"{SECRET}\n", "add")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.write_patterns()
        self.commit("b.txt", "clean\n", "more")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_range_limits_the_check(self) -> None:
        self.write_patterns()
        self.commit("a.txt", f"{SECRET}\n", "add")
        before = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.commit("b.txt", "clean\n", "more")
        result = self.run_guard("check", "--range", f"{before}..HEAD")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_guard("check", "--range", f"{before}~1..HEAD")
        self.assertRefused(result, before)

    def test_range_needs_a_value(self) -> None:
        self.assertEqual(self.run_guard("check", "--range").returncode, 2)

    def test_check_outside_a_repository_exits_two(self) -> None:
        result = self.run_guard("check", cwd=self.home)
        self.assertEqual(result.returncode, 2)

    # hook

    def test_hook_skips_a_deleted_ref(self) -> None:
        self.write_patterns()
        zero = "0" * 40
        line = f"(delete) {zero} refs/heads/gone {zero}\n"
        result = self.run_guard("hook", "origin", "url", stdin=line)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_checks_only_new_commits_of_an_existing_ref(self) -> None:
        self.write_patterns()
        base = self.git(self.repo, "rev-parse", "HEAD").strip()
        sha = self.commit("a.txt", f"{SECRET}\n", "add")
        line = f"refs/heads/main {sha} refs/heads/main {base}\n"
        self.assertRefused(self.run_guard("hook", "origin", "url", stdin=line), sha)
        clean = self.commit("b.txt", "clean\n", "more")
        line = f"refs/heads/main {clean} refs/heads/main {sha}\n"
        result = self.run_guard("hook", "origin", "url", stdin=line)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_skips_commits_another_ref_of_the_remote_holds(self) -> None:
        # A branch that merges main pushes main's commits to the branch ref
        # for the first time. They are already on the remote, so already
        # published; refusing them blocks every catch-up merge.
        base = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.git(self.repo, "checkout", "-q", "-b", "topic")
        topic = self.commit("t.txt", "topic\n", "topic")
        self.git(self.repo, "push", "-q", "origin", "topic")
        self.git(self.repo, "checkout", "-q", base)
        self.commit("a.txt", "fine\n", f"deploy to {SECRET}")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.git(self.repo, "fetch", "-q", "origin")
        self.git(self.repo, "checkout", "-q", "topic")
        self.git(self.repo, "merge", "-q", "--no-edit", "origin/main")
        merge = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.write_patterns()
        line = f"refs/heads/topic {merge} refs/heads/topic {topic}\n"
        result = self.run_guard("hook", "origin", str(self.remote), stdin=line)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Unreadable destination: nothing is skipped beyond the ref's tip.
        result = self.run_guard("hook", "origin", str(self.tmp / "gone.git"),
                                stdin=line)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_hook_does_not_trust_a_remote_tracking_ref(self) -> None:
        # A tracking ref can be stale or come from another fetch URL; only
        # what the push destination itself holds counts as published.
        base = self.git(self.repo, "rev-parse", "HEAD").strip()
        sha = self.commit("a.txt", "fine\n", f"deploy to {SECRET}")
        self.git(self.repo, "update-ref", "refs/remotes/origin/stale", sha)
        self.write_patterns()
        line = f"refs/heads/main {sha} refs/heads/main {base}\n"
        result = self.run_guard("hook", "origin", str(self.remote), stdin=line)
        self.assertRefused(result, sha)
        line = f"refs/heads/new {sha} refs/heads/new {'0' * 40}\n"
        result = self.run_guard("hook", "origin", str(self.remote), stdin=line)
        self.assertRefused(result, sha)

    # install and a real push

    def test_install_refuses_a_push_that_leaks(self) -> None:
        self.write_patterns()
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = self.repo / ".git" / "hooks" / "pre-push"
        self.assertTrue(os.access(hook, os.X_OK))
        sha = self.commit("a.txt", f"{SECRET}\n", "add")
        pushed = self.push()
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn(sha, pushed.stderr)
        self.assertNotIn(SECRET, pushed.stderr)
        remote_head = self.git(self.remote, "rev-parse", "main").strip()
        self.assertNotEqual(remote_head, sha)

    def test_install_lets_a_clean_push_through(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        sha = self.commit("a.txt", "clean\n", "add")
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main").strip(), sha)

    def test_install_checks_a_new_branch_against_the_remote(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        self.git(self.repo, "switch", "-q", "-c", "topic")
        sha = self.commit("a.txt", f"{SECRET}\n", "add")
        pushed = subprocess.run(
            ["git", "push", "origin", "topic"], cwd=self.repo, env=self.env,
            capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(pushed.returncode, 0)
        self.assertIn(sha, pushed.stderr)

    def test_install_honours_core_hooks_path(self) -> None:
        hooks = self.tmp / "githooks"
        self.git(self.repo, "config", "core.hooksPath", str(hooks))
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((hooks / "pre-push").exists())
        self.assertFalse((self.repo / ".git" / "hooks" / "pre-push").exists())

    def test_install_takes_a_repository_argument(self) -> None:
        result = self.run_guard("install", str(self.repo), cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.repo / ".git" / "hooks" / "pre-push").exists())

    def test_install_refuses_to_replace_a_foreign_hook(self) -> None:
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(hook.read_text(), "#!/bin/sh\nexit 0\n")

    def test_install_keeps_an_edited_hook_file_and_heals_a_stale_one(self) -> None:
        # sd:12929: install overwrote any file holding the marker, so
        # lines someone added to the guard's hook were lost.
        hooks = self.repo / ".git" / "hooks"
        edited = ("#!/bin/sh\n# installed by local-leak-guard\nrun-my-linter\n"
                  "exec sh '/gone/local-leak-guard/leak-guard.sh' hook \"$@\"\n")
        for name in ("pre-push", "commit-msg"):
            with self.subTest(hook=name):
                path = hooks / name
                path.write_text(edited)
                result = self.run_guard("install", str(self.repo), name)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(path.read_text(), edited)
                self.assertIn("was edited", result.stderr)
                path.unlink()
        # An older shape, naming a removed checkout's guard, heals.
        stale = hooks / "pre-push"
        stale.write_text("#!/bin/sh\n# installed by local-leak-guard\n"
                         "exec sh '/gone/local-leak-guard/leak-guard.sh' hook \"$@\"\n")
        result = self.run_guard("install", str(self.repo), "pre-push")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("/gone/", stale.read_text())

    def test_install_is_idempotent_and_remove_deletes_it(self) -> None:
        self.assertEqual(self.run_guard("install").returncode, 0)
        self.assertEqual(self.run_guard("install").returncode, 0)
        hook = self.repo / ".git" / "hooks" / "pre-push"
        self.assertTrue(hook.exists())
        self.assertEqual(self.run_guard("remove").returncode, 0)
        self.assertFalse(hook.exists())
        self.assertEqual(self.run_guard("remove").returncode, 0)

    # commit time (sd:12843): a leak stops at `git commit`, in every worktree

    def try_commit(self, cwd: pathlib.Path, name: str, text: str, message: str):
        (cwd / name).write_text(text)
        self.git(cwd, "add", "-A")
        return subprocess.run(["git", "commit", "-q", "-m", message], cwd=cwd,
                              env=self.env, capture_output=True, text=True, timeout=60)

    def head(self, cwd: pathlib.Path) -> str:
        return self.git(cwd, "rev-parse", "HEAD").strip()

    def test_install_refuses_a_commit_that_leaks_in_a_linked_worktree(self) -> None:
        self.write_patterns()
        self.assertEqual(self.run_guard("install").returncode, 0)
        linked = self.tmp / "wt"
        self.git(self.repo, "worktree", "add", "-q", "-b", "topic", str(linked))
        before = self.head(linked)
        result = self.try_commit(linked, "a.txt", f"host {SECRET}\n", "add")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("commit refused", result.stderr)
        self.assertIn("added line a.txt", result.stderr)
        self.assertNotIn(SECRET, result.stderr)
        self.assertEqual(self.head(linked), before)

    def test_install_refuses_a_commit_message_that_leaks(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        before = self.head(self.repo)
        result = self.try_commit(self.repo, "a.txt", "clean\n", f"fix {SECRET}")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("message", result.stderr)
        self.assertNotIn(SECRET, result.stderr)
        self.assertEqual(self.head(self.repo), before)

    def test_install_lets_a_clean_commit_through(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        before = self.head(self.repo)
        result = self.try_commit(self.repo, "a.txt", "clean\n", "add")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.head(self.repo), before)

    def test_commit_hook_refuses_a_path_and_withholds_it(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        result = self.try_commit(self.repo, f"{SECRET}.txt", "clean\n", "add")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("path withheld", result.stderr)
        self.assertNotIn(SECRET, result.stderr)

    def test_attributes_do_not_hide_an_added_line_from_commit_hook(self) -> None:
        for how in self.HIDERS:
            with self.subTest(how=how):
                self.tearDown()
                self.setUp()
                self.write_patterns()
                self.run_guard("install")
                self.hide_from_diff(self.repo, how)
                before = self.head(self.repo)
                result = self.try_commit(self.repo, "a.txt", f"host {SECRET}\n", "add")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("added line a.txt", result.stderr)
                self.assertNotIn(SECRET, result.stderr)
                self.assertEqual(self.head(self.repo), before)

    def test_commit_hook_sees_a_value_after_a_nul_byte(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        (self.repo / "a.bin").write_bytes(b"\x00 host " + SECRET.encode() + b"\n")
        self.git(self.repo, "add", "-A")
        before = self.head(self.repo)
        result = subprocess.run(["git", "commit", "-q", "-m", "add"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("added line a.bin", result.stderr)
        self.assertEqual(self.head(self.repo), before)

    def test_commit_hook_skips_the_diff_of_a_merge(self) -> None:
        # A merge stages the other branch's lines, already published or
        # checked at their own commit; only the merge message is new.
        self.write_patterns()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("old.txt", f"{SECRET}\n", "older history")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("b.txt", "main moved\n", "main")
        self.run_guard("install")
        merged = subprocess.run(["git", "merge", "-q", "--no-edit", "side"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(merged.returncode, 0, merged.stderr)

    def test_commit_hook_checks_a_merge_conflict_resolution(self) -> None:
        # Review round 1: a line in neither parent, typed while resolving
        # a conflict, is new in the merge commit.
        self.write_patterns()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("c.txt", "side\n", "side")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("c.txt", "main\n", "main")
        self.run_guard("install")
        subprocess.run(["git", "merge", "-q", "side"], cwd=self.repo, env=self.env,
                       capture_output=True, text=True, timeout=60)
        before = self.head(self.repo)
        result = self.try_commit(self.repo, "c.txt", f"main\n{SECRET}\n", "merge side")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("added line c.txt", result.stderr)
        self.assertNotIn(SECRET, result.stderr)
        self.assertEqual(self.head(self.repo), before)

    def test_commit_hook_passes_a_resolution_that_keeps_one_side(self) -> None:
        self.write_patterns()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("c.txt", f"side {SECRET}\n", "side")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("c.txt", "main\n", "main")
        self.run_guard("install")
        subprocess.run(["git", "merge", "-q", "side"], cwd=self.repo, env=self.env,
                       capture_output=True, text=True, timeout=60)
        result = self.try_commit(self.repo, "c.txt", f"side {SECRET}\n", "merge side")
        self.assertEqual(result.returncode, 0, result.stderr)

    # sd:12871: git's own comment lines, no-text paths, relative hooksPath

    def message_file(self, text: str) -> str:
        path = self.tmp / "COMMIT_EDITMSG"
        path.write_text(text)
        return str(path)

    # Review rounds 1 and 2 (sd:12871): the hook reads the message as git
    # will record it. git tells a hook whether an editor runs
    # (GIT_EDITOR=: when none does), which decides the default cleanup.

    CUT = "# ------------------------ >8 ------------------------\n"

    def editor(self, body: str) -> str:
        """A GIT_EDITOR value running `body` with the message file as $1."""
        path = self.tmp / "editor.sh"
        path.write_text(body)
        return f"sh '{path}'"

    def hook_env(self, edited: bool) -> dict[str, str]:
        env = {k: v for k, v in self.env.items() if k != "GIT_EDITOR"}
        if not edited:
            env["GIT_EDITOR"] = ":"
        return env

    def run_hook(self, text: str, edited: bool) -> int:
        return subprocess.run(
            ["sh", str(self.script), "commit-hook", self.message_file(text)],
            cwd=self.repo, env=self.hook_env(edited), capture_output=True, text=True,
            timeout=60).returncode

    def recorded(self, text: str, edited: bool, *flags: str) -> tuple[str, str]:
        """What git records for `text` with no hook in the way, and the
        message file a commit-msg hook is given: an edited one keeps
        git's template below the typed text."""
        source = self.tmp / "source-message"
        source.write_text(text)
        seen = self.tmp / "seen-message"
        args = ["git", "commit", "-q", "--no-verify", "--allow-empty", *flags]
        env = dict(self.env)
        if edited:
            env["GIT_EDITOR"] = self.editor(
                f"cat '{source}' \"$1\" > '{seen}' && cp '{seen}' \"$1\"\n")
        else:
            args += ["-F", str(source)]
            seen = source
        subprocess.run(args, cwd=self.repo, env=env, check=True, capture_output=True,
                       timeout=60)
        return self.git(self.repo, "log", "-1", "--format=%B"), seen.read_text()

    TEXTS = {
        "comment": f"add\n\n# Heading {SECRET}\n",
        "typed below a cut line": f"add\n\n{CUT}{SECRET}\n",
        "comment below a cut line": f"add\n\n{CUT}# {SECRET}\n",
        "patch pasted below a cut line":
            f"add\n\n{CUT}diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+{SECRET}\n",
        "clean": f"add\n\n# note\n{CUT}more\n",
    }
    MODES = (None, "default", "strip", "whitespace", "verbatim", "scissors")

    def refused_though_dropped(self, mode: str | None, edited: bool, kind: str) -> bool:
        """The cells where the hook refuses a line git drops, on purpose:
        the message file does not say so, and reading it is the safe side.
        Each needs a matching value typed into the message."""
        if kind == "clean":
            return False
        if not edited:
            # No template says git strips; -F text is the author's own.
            return mode == "strip" and "comment" in kind
        # Nothing tells a typed cut line from git's own under scissors.
        return mode == "scissors" and kind != "comment"

    def check_cells(self, flag: bool) -> None:
        for mode in self.MODES:
            if flag and mode is None:
                continue
            if mode and not flag:
                self.git(self.repo, "config", "commit.cleanup", mode)
            flags = (f"--cleanup={mode}",) if flag else ()
            for edited in (True, False):
                for kind, text in self.TEXTS.items():
                    with self.subTest(mode=mode, flag=flag, edited=edited, text=kind):
                        message, seen = self.recorded(text, edited, *flags)
                        kept = SECRET in message
                        refused = self.run_hook(seen, edited) == 1
                        if kept:
                            # Never pass a line git keeps.
                            self.assertTrue(refused)
                        else:
                            self.assertEqual(
                                refused, self.refused_though_dropped(mode, edited, kind))

    def test_commit_hook_refuses_what_git_records_by_config(self) -> None:
        # Never pass a line git keeps (round 1); refuse a line git drops
        # only in the cells refused_though_dropped names (round 2).
        self.write_patterns()
        self.check_cells(flag=False)

    def test_commit_hook_refuses_what_git_records_by_cleanup_flag(self) -> None:
        # Round 3: no hook sees `--cleanup=<mode>`; git's template in the
        # message file says whether comment lines go.
        self.write_patterns()
        self.check_cells(flag=True)

    def test_a_cleanup_flag_beats_the_config_either_way(self) -> None:
        self.write_patterns()
        for config, flag in (("strip", "whitespace"), ("whitespace", "strip"),
                             ("scissors", "strip"), ("strip", "verbatim")):
            self.git(self.repo, "config", "commit.cleanup", config)
            for kind, text in self.TEXTS.items():
                with self.subTest(config=config, flag=flag, text=kind):
                    message, seen = self.recorded(text, True, f"--cleanup={flag}")
                    if SECRET in message:
                        self.assertEqual(self.run_hook(seen, True), 1)

    def test_commit_hook_honours_the_comment_char(self) -> None:
        self.write_patterns()
        for char in (";", "auto"):
            self.git(self.repo, "config", "core.commentChar", char)
            dropped = f"add\n\n; {SECRET}\n" if char == ";" else f"add\n\n# {SECRET}\n"
            with self.subTest(char=char):
                message, seen = self.recorded(dropped, True)
                self.assertNotIn(SECRET, message)
                self.assertEqual(self.run_hook(seen, True), 0)
        self.git(self.repo, "config", "core.commentChar", ";")
        for edited in (True, False):
            with self.subTest(edited=edited):
                message, seen = self.recorded(f"add\n\n# {SECRET}\n", edited)
                self.assertIn(SECRET, message)
                self.assertEqual(self.run_hook(seen, edited), 1)

    def test_an_edited_merge_message_drops_its_comment_lines(self) -> None:
        self.write_patterns()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("s.txt", "side\n", "side")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("m.txt", "main\n", "main")
        self.run_guard("install")
        (self.repo / f"{SECRET}.txt").write_text("untracked\n")
        editor = self.editor(
            f"printf '# note {SECRET}\\n' >> \"$1\"\n")
        merged = subprocess.run(["git", "merge", "-q", "--edit", "side"], cwd=self.repo,
                                env={**self.env, "GIT_EDITOR": editor},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(merged.returncode, 0, merged.stderr)
        self.assertNotIn(SECRET, self.git(self.repo, "log", "-1", "--format=%B"))

    def edited_commit(self, cwd: pathlib.Path, *args: str, line: str = "edited"):
        # The editor keeps git's template and adds one line on top.
        editor = self.editor(
            f"{{ printf '%s\\n' '{line}'; cat \"$1\"; }} > \"$1.new\" && mv \"$1.new\" \"$1\"\n")
        return subprocess.run(["git", "commit", "-q", *args], cwd=cwd,
                              env={**self.env, "GIT_EDITOR": editor},
                              capture_output=True, text=True, timeout=60)

    def test_an_edited_commit_passes_with_an_untracked_file_that_matches(self) -> None:
        # Round 2: git's status comments name the untracked file, and git
        # strips them from the edited message.
        self.write_patterns()
        self.run_guard("install")
        (self.repo / f"{SECRET}.txt").write_text("untracked\n")
        (self.repo / "a.txt").write_text("clean\n")
        self.git(self.repo, "add", "a.txt")
        before = self.head(self.repo)
        result = self.edited_commit(self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.head(self.repo), before)
        self.assertNotIn(SECRET, self.git(self.repo, "log", "-1", "--format=%B"))

    def test_an_edited_verbose_commit_that_removes_a_value_passes(self) -> None:
        # Round 2: `commit -v` appends the diff, removed line and all,
        # below the cut line; git records none of it.
        self.write_patterns()
        self.commit("a.txt", f"keep\n{SECRET}\nmore\n{SECRET}\n", "older")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.run_guard("install")
        for cleanup, left in ((None, f"keep\nmore\n{SECRET}\n"), ("whitespace", "keep\n")):
            with self.subTest(cleanup=cleanup):
                if cleanup:
                    self.git(self.repo, "config", "commit.cleanup", cleanup)
                (self.repo / "a.txt").write_text(left)
                self.git(self.repo, "add", "-A")
                before = self.head(self.repo)
                result = self.edited_commit(self.repo, "-v")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotEqual(self.head(self.repo), before)
                self.assertNotIn(SECRET, self.git(self.repo, "log", "-1", "--format=%B"))

    def test_an_edited_verbose_commit_passes_with_an_untracked_match(self) -> None:
        # Round 7: under `commit -v` git still strips its status comments,
        # which name the untracked file; the cut block sits right below
        # them with the diff after it, unlike scissors, where git's
        # comments follow the block.
        self.write_patterns()
        self.run_guard("install")
        (self.repo / f"{SECRET}.txt").write_text("untracked\n")
        for cleanup in (None, "strip"):
            with self.subTest(cleanup=cleanup):
                (self.repo / "a.txt").write_text(f"clean {cleanup}\n")
                self.git(self.repo, "add", "a.txt")
                before = self.head(self.repo)
                flags = ("-v",) + ((f"--cleanup={cleanup}",) if cleanup else ())
                result = self.edited_commit(self.repo, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotEqual(self.head(self.repo), before)
                self.assertNotIn(SECRET, self.git(self.repo, "log", "-1", "--format=%B"))

    def test_a_verbose_scissors_or_kept_commit_with_a_match_is_refused(self) -> None:
        # The other side: where git keeps its status comments, -v or not,
        # the untracked file's name is recorded, so the hook refuses.
        self.write_patterns()
        (self.repo / f"{SECRET}.txt").write_text("untracked\n")
        (self.repo / "a.txt").write_text("clean\n")
        self.git(self.repo, "add", "a.txt")
        for mode in ("whitespace", "verbatim"):
            for flags in ((), ("-v",)):
                with self.subTest(mode=mode, flags=flags):
                    (self.repo / "a.txt").write_text(f"clean {mode} {flags}\n")
                    self.git(self.repo, "add", "a.txt")
                    message, seen = self.recorded("add\n", True, f"--cleanup={mode}", *flags)
                    self.assertIn(SECRET, message)
                    self.assertEqual(self.run_hook(seen, True), 1)

    def test_an_edited_commit_whose_typed_line_matches_is_refused(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        (self.repo / "a.txt").write_text("clean\n")
        self.git(self.repo, "add", "-A")
        before = self.head(self.repo)
        result = self.edited_commit(self.repo, "-v", line=f"fix {SECRET}")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.head(self.repo), before)

    def test_commit_hook_skips_only_below_gits_own_cut_line(self) -> None:
        # Round 5 ruling: skip only comment lines and text below git's
        # exact cut line; never a line because it looks like diff text.
        self.write_patterns()
        cut = self.CUT[2:]
        cases = (
            # git cuts only at its own cut line; a typed one with another
            # prefix cuts nothing, with or without -v.
            ("arbitrary-prefix cut line", f"add\n\nnote {cut}-{SECRET}\n", ()),
            ("arbitrary-prefix cut line", f"add\n\nnote {cut}-{SECRET}\n", ("-v",)),
            # Without -v git cuts nowhere: it keeps a removed-looking line.
            ("diff-looking line", f"add\n\n{self.CUT}-{SECRET}\n", ()),
            ("diff line above a cut line", f"add\n\n-{SECRET}\n", ("-v",)),
        )
        for kind, text, flags in cases:
            with self.subTest(text=kind, flags=flags):
                message, seen = self.recorded(text, True, *flags)
                self.assertIn(SECRET, message)
                # A staged change that removes the value: the hook once
                # skipped a message line equal to a line of that diff.
                self.commit("d.txt", f"{SECRET}\n", "older")
                (self.repo / "d.txt").write_text("clean\n")
                self.git(self.repo, "add", "-A")
                self.assertEqual(self.run_hook(seen, True), 1)

    def test_a_cut_block_with_another_prefix_cuts_nothing(self) -> None:
        # Lead ruling past round 4: under scissors cleanup git's template
        # says comment lines "will be kept", the hook learnt no comment
        # string, and took a typed cut block with any prefix as git's.
        self.write_patterns()
        cut = self.CUT[1:]
        for prefix in ("X", "//", "note"):
            block = (f"{prefix}{cut}{prefix} Do not modify or remove the line"
                     f" above.\n{prefix} Everything below it will be ignored.\n")
            for tail in (f"{SECRET}\n", f"-{SECRET}\n+{SECRET}\n"):
                for flags in ((), ("-v",)):
                    with self.subTest(prefix=prefix, tail=tail, flags=flags):
                        message, seen = self.recorded(
                            f"add\n\n{block}{tail}", True, "--cleanup=scissors", *flags)
                        self.assertIn(SECRET, message)
                        self.assertEqual(self.run_hook(seen, True), 1)

    def test_forged_git_markers_never_record_an_unscanned_line(self) -> None:
        # Review at 2d7964f3: text typed in the editor can forge git's
        # cleanup line or cut block anywhere, above or below git's
        # template. The hook writes back only what it scanned, and git's
        # cleanup can only drop more, so no unscanned line is recorded.
        self.write_patterns()
        self.run_guard("install")
        cut = self.CUT + ("# Do not modify or remove the line above.\n"
                          "# Everything below it will be ignored.\n")
        drop = ("# Please enter the commit message for your changes. Lines starting\n"
                "# with '#' will be ignored, and an empty message aborts the commit.\n")
        keep = ("# Please enter the commit message for your changes. Lines starting\n"
                "# with '#' will be kept; you may remove them yourself if you want to.\n")
        forgeries = {
            "drop line below": (f"add\n\n# {SECRET}\n", drop),
            "keep then drop below": (f"add\n\n# {SECRET}\n", keep + drop),
            "cut block below": ("add\n", cut + f"{SECRET}\n"),
            "cut block above": (f"add\n\n{cut}{SECRET}\n", ""),
            "drop and cut below": (f"add\n\n# {SECRET}\n", drop + cut + f"-{SECRET}\n"),
        }
        n = 0
        for mode in (None, "strip", "whitespace", "verbatim", "scissors"):
            for verbose in ((), ("-v",)):
                for kind, (top, bottom) in forgeries.items():
                    with self.subTest(mode=mode, verbose=verbose, forgery=kind):
                        n += 1
                        (self.repo / "a.txt").write_text(f"clean {n}\n")
                        self.git(self.repo, "add", "a.txt")
                        (self.tmp / "top").write_text(top)
                        (self.tmp / "bottom").write_text(bottom)
                        editor = self.editor(
                            f"cat '{self.tmp}/top' \"$1\" '{self.tmp}/bottom' > \"$1.new\""
                            " && mv \"$1.new\" \"$1\"\n")
                        flags = ((f"--cleanup={mode}",) if mode else ()) + verbose
                        before = self.head(self.repo)
                        result = subprocess.run(
                            ["git", "commit", "-q", *flags], cwd=self.repo,
                            env={**self.env, "GIT_EDITOR": editor},
                            capture_output=True, text=True, timeout=60)
                        if self.head(self.repo) != before:
                            self.assertNotIn(
                                SECRET, self.git(self.repo, "log", "-1", "--format=%B"))
                        else:
                            self.assertEqual(result.returncode, 1, result.stderr)

    def forged_commit(self, top: str, bottom: str, *flags: str):
        (self.tmp / "top").write_text(top)
        (self.tmp / "bottom").write_text(bottom)
        editor = self.editor(
            f"cat '{self.tmp}/top' \"$1\" '{self.tmp}/bottom' > \"$1.new\""
            " && mv \"$1.new\" \"$1\"\n")
        return subprocess.run(["git", "commit", "-q", *flags], cwd=self.repo,
                              env={**self.env, "GIT_EDITOR": editor},
                              capture_output=True, text=True, timeout=60)

    def test_the_hook_drops_no_text_git_keeps_but_a_matching_line(self) -> None:
        # Last-round class pass: the write-back dropped every line the
        # hook skipped, so a forged marker cost text git keeps. It now
        # removes only a skipped line that matches a pattern, and says so.
        self.write_patterns()
        self.run_guard("install")
        drop = ("# Please enter the commit message for your changes. Lines starting\n"
                "# with '#' will be ignored, and an empty message aborts the commit.\n")
        cut = self.CUT + ("# Do not modify or remove the line above.\n"
                          "# Everything below it will be ignored.\n")
        cases = (
            ("drop line", f"add\n\n# kept heading\n# {SECRET}\n", drop,
             ("--cleanup=whitespace",), "# kept heading"),
            ("cut block", "add\n", cut + f"kept tail\n{SECRET}\n", (), "kept tail"),
        )
        for n, (kind, top, bottom, flags, kept) in enumerate(cases):
            with self.subTest(forgery=kind):
                (self.repo / "a.txt").write_text(f"clean {n}\n")
                self.git(self.repo, "add", "a.txt")
                before = self.head(self.repo)
                result = self.forged_commit(top, bottom, *flags)
                self.assertNotEqual(self.head(self.repo), before, result.stderr)
                message = self.git(self.repo, "log", "-1", "--format=%B")
                self.assertIn(kept, message)
                self.assertNotIn(SECRET, message)
                self.assertIn("removed 1 message line", result.stderr)
                self.assertNotIn(SECRET, result.stderr)
        # No skipped line matches: the file is not touched at all.
        (self.repo / "a.txt").write_text("clean again\n")
        self.git(self.repo, "add", "a.txt")
        result = self.forged_commit("add\n\n# kept heading\n", drop, "--cleanup=whitespace")
        self.assertNotIn("removed", result.stderr)
        self.assertIn("# kept heading", self.git(self.repo, "log", "-1", "--format=%B"))

    def test_a_pattern_that_matches_gits_cut_line_keeps_the_cut(self) -> None:
        # Ruling round, blocker 1: the write-back removed git's own cut
        # line when a pattern matched it, so `commit -v` recorded the
        # diff below it as message text.
        self.write_patterns(">8\n")
        self.run_guard("install")
        (self.repo / "a.txt").write_text("clean line\n")
        self.git(self.repo, "add", "a.txt")
        result = self.edited_commit(self.repo, "-v")
        self.assertEqual(result.returncode, 0, result.stderr)
        message = self.git(self.repo, "log", "-1", "--format=%B")
        self.assertNotIn("clean line", message)
        self.assertNotIn("diff --git", message)

    def test_a_failed_write_back_keeps_the_typed_message(self) -> None:
        # The write-back replaces the file by a rename, so a failure
        # leaves the typed message whole and the commit aborted.
        self.write_patterns()
        text = ("add\n# Please enter the commit message for your changes. Lines starting\n"
                "# with '#' will be ignored, and an empty message aborts the commit.\n"
                f"# note {SECRET}\n")
        path = pathlib.Path(self.message_file(text))
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "mv").write_text("#!/bin/sh\nexit 1\n")
        (bin_dir / "mv").chmod(0o755)
        env = {**self.hook_env(True), "PATH": f"{bin_dir}:{self.env['PATH']}"}
        result = subprocess.run(["sh", str(self.script), "commit-hook", str(path)],
                                cwd=self.repo, env=env, capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(path.read_text(), text)
        self.assertFalse(path.with_name(path.name + ".leak-guard").exists())

    def test_commit_hook_reads_git_template_not_one_in_the_text(self) -> None:
        # Review round 6: the hook took the first "will be ignored" line,
        # and an amended or -F message above git's template can carry one.
        # git's template comes last, so its own line wins.
        self.write_patterns()
        old = ("add\n\n# Please enter the commit message for your changes."
               " Lines starting\n# with '#' will be ignored, and an empty"
               f" message aborts the commit.\n# {SECRET}\n")
        for mode in ("whitespace", "verbatim", "scissors"):
            with self.subTest(mode=mode):
                message, seen = self.recorded(old, True, f"--cleanup={mode}")
                self.assertIn(SECRET, message)
                self.assertEqual(self.run_hook(seen, True), 1)
        cut = self.CUT + ("# Do not modify or remove the line above.\n"
                          "# Everything below it will be ignored.\n")
        with self.subTest(text="typed cut block, strip, no -v"):
            message, seen = self.recorded(f"add\n\n{cut}{SECRET}\n", True)
            self.assertIn(SECRET, message)
            self.assertEqual(self.run_hook(seen, True), 1)

    def test_a_kept_markdown_heading_is_refused_at_commit(self) -> None:
        # Round 1: `git commit -m` keeps the heading, so git gives the
        # hook GIT_EDITOR=: and the hook reads the line.
        self.write_patterns()
        heading = f"# Heading {SECRET}"
        self.commit("b.txt", "x\n", f"add\n\n{heading}")
        self.assertIn(heading, self.git(self.repo, "log", "-1", "--format=%B"))
        self.run_guard("install")
        result = self.try_commit(self.repo, "a.txt", "clean\n", f"add\n\n{heading}")
        self.assertEqual(result.returncode, 1, result.stderr)

    # Review round 1 (sd:12871): diff config must not change what is read.
    PREFIX_CONFIGS = (
        (("diff.noprefix", "true"),),
        (("diff.mnemonicPrefix", "true"),),
        (("diff.srcPrefix", "x/"), ("diff.dstPrefix", "yy/")),
    )

    def set_config(self, pairs) -> None:
        for key, value in pairs:
            self.git(self.repo, "config", key, value)

    def unset_config(self, pairs) -> None:
        for key, _ in pairs:
            self.git(self.repo, "config", "--unset", key)

    def test_diff_prefix_config_cannot_hide_a_path_at_commit(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        (self.repo / f"{SECRET}.bin").write_bytes(b"\0")
        self.git(self.repo, "add", "-A")
        for pairs in self.PREFIX_CONFIGS:
            with self.subTest(config=pairs):
                self.set_config(pairs)
                result = self.run_guard("commit-hook", self.message_file("add\n"))
                self.unset_config(pairs)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("path withheld", result.stderr)

    def test_diff_prefix_config_cannot_hide_a_path_at_push(self) -> None:
        self.write_patterns()
        (self.repo / f"{SECRET}.bin").write_bytes(b"\0")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", "add")
        sha = self.head(self.repo)
        for pairs in self.PREFIX_CONFIGS:
            with self.subTest(config=pairs):
                self.set_config(pairs)
                result = self.run_guard("check")
                self.unset_config(pairs)
                self.assertRefused(result, sha)

    def test_diff_relative_cannot_hide_a_file_outside_the_cwd(self) -> None:
        self.write_patterns()
        sub = self.repo / "sub"
        sub.mkdir()
        sha = self.commit("a.txt", f"{SECRET}\n", "add")
        self.git(self.repo, "config", "diff.relative", "true")
        self.assertRefused(self.run_guard("check", cwd=sub), sha)
        (self.repo / "b.txt").write_text(f"{SECRET}\n")
        self.git(self.repo, "add", "-A")
        result = self.run_guard("commit-hook", self.message_file("add\n"), cwd=sub)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_diff_prefix_config_cannot_hide_a_path_in_a_merge(self) -> None:
        self.write_patterns()
        self.git(self.repo, "switch", "-q", "-c", "side")
        self.commit("c.txt", "side\n", "side")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("c.txt", "main\n", "main")
        self.git(self.repo, "config", "diff.noprefix", "true")
        subprocess.run(["git", "merge", "-q", "side"], cwd=self.repo, env=self.env,
                       capture_output=True, text=True, timeout=60)
        (self.repo / f"{SECRET}.bin").write_bytes(b"\0")
        (self.repo / "c.txt").write_text("main\n")
        self.git(self.repo, "add", "-A")
        result = self.run_guard("commit-hook", self.message_file("merge side\n"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("path withheld", result.stderr)

    def test_commit_hook_refuses_the_path_of_a_binary_or_empty_file(self) -> None:
        self.write_patterns()
        self.run_guard("install")
        for name, data in ((f"{SECRET}.bin", b"\0\1\2"), (f"{SECRET}.txt", b""),
                           (f"a b {SECRET}.bin", b"\0"), (f"caf\u00e9 {SECRET}.bin", b"\0")):
            with self.subTest(name=name):
                (self.repo / name).write_bytes(data)
                self.git(self.repo, "add", "-A")
                result = subprocess.run(["git", "commit", "-q", "-m", "add"], cwd=self.repo,
                                        env=self.env, capture_output=True, text=True,
                                        timeout=60)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("path withheld", result.stderr)
                self.assertNotIn(SECRET, result.stderr)
                self.git(self.repo, "reset", "-q")
                (self.repo / name).unlink()

    def test_a_mode_only_change_of_a_non_ascii_path_is_withheld(self) -> None:
        # Merge of sd:12871 and sd:12876: a mode-only change has its path
        # only in the diff --git header, which git quotes as octal escapes
        # unless core.quotepath=off reaches that read too.
        self.write_patterns("z\u00e9bra-[0-9]+\n")
        name = "z\u00e9bra-42.sh"
        self.commit(name, "fine\n", "add")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        (self.repo / name).chmod(0o755)
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", "mode")
        result = self.run_guard("check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"{self.head(self.repo)} path (path withheld", result.stderr)

    def test_push_refuses_the_path_of_a_binary_file(self) -> None:
        self.write_patterns()
        (self.repo / f"{SECRET}.bin").write_bytes(b"\0\1\2")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "--no-verify", "-m", "add")
        sha = self.head(self.repo)
        self.assertRefused(self.run_guard("check"), sha)

    def test_deleting_a_file_whose_path_matches_passes(self) -> None:
        # Removing the leak must not be refused.
        self.write_patterns()
        self.commit(f"{SECRET}.txt", "x\n", "older")
        self.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.run_guard("install")
        self.git(self.repo, "rm", "-q", f"{SECRET}.txt")
        result = subprocess.run(["git", "commit", "-q", "-m", "drop"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_guard("check").returncode, 0)

    def test_the_guard_stays_on_after_the_clone_moves(self) -> None:
        # Lead review at d8001ce2: install pinned an absolute
        # core.hooksPath, so once the clone moved git ran no hook at all.
        self.write_patterns()
        for hooks_path in (None, "githooks"):
            with self.subTest(hooks_path=hooks_path):
                old = self.tmp / f"old-{hooks_path}"
                self.git(self.tmp, "clone", "-q", str(self.remote), str(old))
                if hooks_path:
                    self.git(old, "config", "core.hooksPath", hooks_path)
                self.assertEqual(self.run_guard("install", str(old)).returncode, 0)
                moved = self.tmp / f"moved-{hooks_path}"
                old.rename(moved)
                linked = self.tmp / f"wt-{hooks_path}"
                self.git(moved, "worktree", "add", "-q", "-b", f"t-{hooks_path}",
                         str(linked))
                for cwd in (moved, linked):
                    before = self.head(cwd)
                    result = self.try_commit(cwd, "a.txt", f"{SECRET}\n", "add")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(self.head(cwd), before)
                    self.git(cwd, "commit", "-q", "--no-verify", "-m", "add")
                    pushed = subprocess.run(
                        ["git", "push", "origin", f"HEAD:refs/heads/p-{cwd.name}"],
                        cwd=cwd, env=self.env, capture_output=True, text=True,
                        timeout=60)
                    self.assertEqual(pushed.returncode, 1, pushed.stderr)
                    self.assertIn("push refused", pushed.stderr)

    def test_a_relative_hooks_path_gets_config_hooks_in_every_worktree(self) -> None:
        # git resolves a relative core.hooksPath against each worktree's
        # root, so a linked worktree ran none of the main checkout's hook
        # files. Config hooks run everywhere; the path and another tool's
        # hooks there stay as they are.
        self.write_patterns()
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        foreign = self.repo / "githooks" / "pre-push"
        foreign.parent.mkdir()
        foreign.write_text("#!/bin/sh\nexit 0\n")
        foreign.chmod(0o755)
        linked = self.tmp / "wt"
        self.git(self.repo, "worktree", "add", "-q", "-b", "topic", str(linked))
        result = self.run_guard("install", cwd=linked)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.repo, "config", "core.hooksPath").strip(), "githooks")
        self.assertEqual(foreign.read_text(), "#!/bin/sh\nexit 0\n")
        self.assertFalse((self.repo / "githooks" / "commit-msg").exists())
        refused = self.try_commit(linked, "a.txt", f"{SECRET}\n", "add")
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.git(linked, "commit", "-q", "--no-verify", "-m", "add")
        pushed = subprocess.run(["git", "push", "origin", "topic"], cwd=linked,
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(pushed.returncode, 1, pushed.stderr)
        self.assertIn("push refused", pushed.stderr)
        self.assertEqual(self.run_guard("install", cwd=linked).returncode, 0)
        # The foreign hook stays, and remove says so with exit 2.
        self.assertEqual(self.run_guard("remove").returncode, 2)
        listed = subprocess.run(["git", "config", "--get-regexp", "^hook[.]"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(listed.stdout, "")
        self.assertEqual(foreign.read_text(), "#!/bin/sh\nexit 0\n")

    def hook_sections(self) -> str:
        return subprocess.run(["git", "config", "--get-regexp", "^hook[.]"],
                              cwd=self.repo, env=self.env, capture_output=True,
                              text=True).stdout

    def test_install_retires_the_other_mechanism(self) -> None:
        # Review at 2d7964f3: moving between hook files and config hooks
        # left the old ones live: a guard file in a relative folder, in
        # the main checkout or a linked worktree, or a config hook once
        # the path is no longer relative. Another tool's file stays.
        linked = self.tmp / "wt"
        self.git(self.repo, "worktree", "add", "-q", "-b", "topic", str(linked))
        marker = ("#!/bin/sh\n# installed by local-leak-guard\n"
                  "exec sh '/gone/local-leak-guard/leak-guard.sh' hook \"$@\"\n")
        old = []
        for top in (self.repo, linked):
            for name in ("pre-push", "commit-msg"):
                path = top / "githooks" / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(marker)
                path.chmod(0o755)
                old.append(path)
        foreign = self.repo / "githooks" / "post-commit"
        foreign.write_text("#!/bin/sh\nexit 0\n")
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p for p in old if p.exists()], [])
        self.assertTrue(foreign.exists())
        self.git(self.repo, "config", "--unset", "core.hooksPath")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.repo / ".git" / "hooks" / "pre-push").exists())
        self.assertEqual(self.hook_sections(), "")

    def test_install_keeps_an_edited_hook_or_config_hook(self) -> None:
        # Last-round class pass: the marker alone does not prove the
        # guard wrote the whole file, nor the key name the whole section.
        # An edited one stays as it is, and install and remove exit 2.
        edited = ("#!/bin/sh\n# installed by local-leak-guard\nrun-my-linter\n"
                  "exec sh '/gone/local-leak-guard/leak-guard.sh' hook \"$@\"\n")
        path = self.repo / "githooks" / "pre-push"
        path.parent.mkdir()
        path.write_text(edited)
        path.chmod(0o755)
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(path.read_text(), edited)
        self.assertIn("was edited", result.stderr)
        # An edited config hook: under a relative path, then without one.
        key = "hook.leak-guard-commit-msg"
        for step in ("relative", "plain", "remove"):
            with self.subTest(step=step):
                self.git(self.repo, "config", f"{key}.command", "my-own-check")
                self.git(self.repo, "config", f"{key}.event", "commit-msg")
                if step == "plain":
                    self.git(self.repo, "config", "--unset", "core.hooksPath")
                result = self.run_guard("remove" if step == "remove" else "install")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("was edited", result.stderr)
                self.assertEqual(
                    self.git(self.repo, "config", f"{key}.command").strip(), "my-own-check")

    def test_only_a_hook_naming_the_guard_is_the_guards(self) -> None:
        # Ruling round, blockers 2 and 3: a three-line hook that keeps the
        # marker but runs another script is not the guard's, and remove
        # went by the marker alone.
        wrapper = ("#!/bin/sh\n# installed by local-leak-guard\n"
                   "exec sh '/local/pre-push-wrapper.sh' hook \"$@\"\n")
        edited = "#!/bin/sh\n# installed by local-leak-guard\nrun-my-linter\n"
        for kind, text in (("wrapper", wrapper), ("edited", edited)):
            with self.subTest(verb="remove", hook=kind):
                path = self.repo / ".git" / "hooks" / "pre-push"
                path.write_text(text)
                result = self.run_guard("remove")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(path.read_text(), text)
                path.unlink()
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        path = self.repo / "githooks" / "pre-push"
        path.parent.mkdir()
        path.write_text(wrapper)
        with self.subTest(verb="install", hook="wrapper"):
            result = self.run_guard("install")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(path.read_text(), wrapper)
        key = "hook.leak-guard-commit-msg"
        self.git(self.repo, "config", f"{key}.command", "sh '/local/wrapper.sh' commit-hook")
        with self.subTest(verb="remove", hook="config wrapper"):
            result = self.run_guard("remove")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("wrapper.sh", self.git(self.repo, "config", f"{key}.command"))

    def test_a_git_without_config_hooks_fails_the_install(self) -> None:
        # With a relative core.hooksPath the guard needs config hooks; a
        # git that runs none must not report the guard installed.
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        real = shutil.which("git", path=self.env["PATH"])
        fake = bin_dir / "git"
        fake.write_text(
            "#!/bin/sh\nfor a; do [ \"$a\" = hook ] && exit 129; done\n"
            f"exec '{real}' \"$@\"\n")
        fake.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("runs no config hooks", result.stderr)
        listed = subprocess.run(["git", "config", "--get-regexp", "^hook[.]"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(listed.stdout, "")

    def test_commit_hook_with_no_pattern_file_passes(self) -> None:
        self.run_guard("install")
        result = self.try_commit(self.repo, "a.txt", f"{SECRET}\n", "add")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_commit_hook_needs_the_message_file(self) -> None:
        self.write_patterns()
        result = self.run_guard("commit-hook")
        self.assertEqual(result.returncode, 2)

    # sd:12935: another tool's commit-msg hook (the pack links its own)
    # stays where its installer looks; the guard runs beside it.

    STUB = "#!/bin/sh\n! grep -q BAD \"$1\"\n"
    # The pack's `make hooks` check: the path holds its link or nothing.
    MAKE_HOOKS = ('link="$1/commit-msg"; target="$2"; '
                  'if [ -e "$link" ] && [ "$(readlink "$link")" != "$target" ]; then exit 1; fi; '
                  'ln -sfn "$target" "$link"')

    def foreign_hook(self, link: bool = True) -> pathlib.Path:
        """A commit-msg hook another tool wrote; it refuses a message 'BAD'."""
        stub = self.tmp / "other-tool" / "commit-msg"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(self.STUB)
        stub.chmod(0o755)
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        if link:
            hook.symlink_to(stub)
        else:
            shutil.copy(stub, hook)
        return hook

    def config_hooks(self) -> str:
        return subprocess.run(["git", "config", "--get-regexp", "^hook[.]"], cwd=self.repo,
                              env=self.env, capture_output=True, text=True).stdout

    def make_hooks(self) -> int:
        return subprocess.run(
            ["sh", "-c", self.MAKE_HOOKS, "sh", str(self.repo / ".git" / "hooks"),
             str(self.tmp / "other-tool" / "commit-msg")],
            env=self.env, capture_output=True, timeout=60).returncode

    def test_a_foreign_commit_msg_hook_stays_and_the_guard_runs_beside_it(self) -> None:
        self.write_patterns()
        for link in (True, False):
            with self.subTest(link=link):
                hook = self.foreign_hook(link)
                result = self.run_guard("install")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(hook.is_symlink(), link)
                self.assertEqual(hook.read_text(), self.STUB)
                self.assertIn(" hook ", (hook.parent / "pre-push").read_text())
                before = self.head(self.repo)
                leak = self.try_commit(self.repo, "a.txt", f"host {SECRET}\n", "add")
                self.assertEqual(leak.returncode, 1, leak.stderr)
                self.assertIn("commit refused", leak.stderr)
                bad = self.try_commit(self.repo, "a.txt", "clean\n", "BAD")
                self.assertNotEqual(bad.returncode, 0, bad.stderr)
                self.assertEqual(self.head(self.repo), before)
                ok = self.try_commit(self.repo, "a.txt", f"clean {link}\n", "add")
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertEqual(self.run_guard("install").returncode, 0)
                self.assertEqual(hook.read_text(), self.STUB)
                self.run_guard("remove")
                self.assertEqual(hook.read_text(), self.STUB)
                self.assertEqual(self.config_hooks(), "")
                hook.unlink()

    def test_the_packs_make_hooks_still_runs_after_install(self) -> None:
        # Review round 1: `make hooks` refuses a commit-msg path that is
        # not its link, so the guard must not take that path over.
        self.write_patterns()
        self.foreign_hook()
        self.assertEqual(self.run_guard("install").returncode, 0)
        self.assertEqual(self.make_hooks(), 0)
        # A relink after install leaves the guard on.
        leak = self.try_commit(self.repo, "a.txt", f"host {SECRET}\n", "add")
        self.assertEqual(leak.returncode, 1, leak.stderr)

    def test_a_dangling_commit_msg_link_stays_for_its_installer(self) -> None:
        # The pack's `make hooks` replaces a dangling link of its own; the
        # guard neither moves it nor writes through it.
        hook = self.foreign_hook()
        shutil.rmtree(self.tmp / "other-tool")
        self.assertEqual(self.run_guard("install").returncode, 0)
        self.assertTrue(hook.is_symlink())
        self.assertFalse(hook.exists())
        self.assertFalse((self.tmp / "other-tool").exists())
        self.assertIn("commit-hook", self.config_hooks())

    def test_a_git_without_config_hooks_keeps_the_foreign_hook(self) -> None:
        # The failure names its cause, not the relative-path case.
        hook = self.foreign_hook()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        real = shutil.which("git", path=self.env["PATH"])
        fake = bin_dir / "git"
        fake.write_text(
            "#!/bin/sh\nfor a; do [ \"$a\" = hook ] && exit 129; done\n"
            f"exec '{real}' \"$@\"\n")
        fake.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("runs no config hooks", result.stderr)
        self.assertNotIn("relative", result.stderr)
        self.assertEqual(hook.read_text(), self.STUB)
        self.assertEqual(self.config_hooks(), "")
        self.assertIn(" hook ", (hook.parent / "pre-push").read_text())

    # Review round 2: a hook path that is a link is another tool's, even
    # one to a file the guard wrote in another clone. The guard never
    # writes, makes executable or deletes through or at a link.

    SHARED = ("#!/bin/sh\n# installed by local-leak-guard\n"
              "exec sh '/elsewhere/local-leak-guard/leak-guard.sh' {} \"$@\"\n")

    def shared_hook(self, hooks: pathlib.Path, name: str) -> tuple[pathlib.Path, pathlib.Path, str]:
        """A link at hooks/<name> to a guard-written file other clones share."""
        text = self.SHARED.format("hook" if name == "pre-push" else "commit-hook")
        shared = self.tmp / "shared" / name
        shared.parent.mkdir(exist_ok=True)
        shared.write_text(text)
        shared.chmod(0o644)
        hooks.mkdir(exist_ok=True)
        link = hooks / name
        link.symlink_to(shared)
        return link, shared, text

    def test_install_never_writes_through_a_linked_hook(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        for name in ("pre-push", "commit-msg"):
            with self.subTest(name=name):
                link, shared, text = self.shared_hook(hooks, name)
                result = self.run_guard("install", str(self.repo), name)
                # commit-msg runs beside it as a config hook; pre-push is
                # the operator's to merge.
                self.assertEqual(result.returncode, 2 if name == "pre-push" else 0, result.stderr)
                self.assertTrue(link.is_symlink())
                self.assertEqual(shared.read_text(), text)
                self.assertFalse(os.access(shared, os.X_OK))

    def test_install_never_creates_the_target_of_a_dangling_link(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        for name in ("pre-push", "commit-msg"):
            with self.subTest(name=name):
                link, shared, _ = self.shared_hook(hooks, name)
                shared.unlink()
                result = self.run_guard("install", str(self.repo), name)
                self.assertEqual(result.returncode, 2 if name == "pre-push" else 0, result.stderr)
                self.assertTrue(link.is_symlink())
                self.assertFalse(shared.exists())

    def test_remove_keeps_a_linked_hook(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        kept = [self.shared_hook(hooks, name) for name in ("pre-push", "commit-msg")]
        result = self.run_guard("remove")
        self.assertEqual(result.returncode, 2, result.stderr)
        for link, shared, text in kept:
            self.assertTrue(link.is_symlink())
            self.assertEqual(shared.read_text(), text)
        # A dangling one is not the guard's either.
        kept[0][1].unlink()
        self.assertEqual(self.run_guard("remove").returncode, 2)
        self.assertTrue(kept[0][0].is_symlink())

    def test_a_relative_hooks_path_keeps_a_linked_hook(self) -> None:
        kept = [self.shared_hook(self.repo / "githooks", name)
                for name in ("pre-push", "commit-msg")]
        self.git(self.repo, "config", "core.hooksPath", "githooks")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        for link, shared, text in kept:
            self.assertTrue(link.is_symlink())
            self.assertEqual(shared.read_text(), text)

    def test_the_guards_own_commit_msg_file_is_still_replaced_in_place(self) -> None:
        self.assertEqual(self.run_guard("install").returncode, 0)
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        self.assertIn(" commit-hook ", hook.read_text())
        self.assertEqual(self.config_hooks(), "")

    def test_a_foreign_pre_push_hook_does_not_block_commit_msg(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        (hooks / "pre-push").write_text("#!/bin/sh\nexit 0\n")
        result = self.run_guard("install")
        self.assertEqual(result.returncode, 2)
        self.assertEqual((hooks / "pre-push").read_text(), "#!/bin/sh\nexit 0\n")
        self.assertIn(" commit-hook ", (hooks / "commit-msg").read_text())

    def test_install_names_the_hooks_to_write(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        self.assertEqual(self.run_guard("install", str(self.repo), "pre-push").returncode, 0)
        self.assertTrue((hooks / "pre-push").exists())
        self.assertFalse((hooks / "commit-msg").exists())
        self.assertEqual(self.run_guard("install", str(self.repo), "post-commit").returncode, 2)

    def test_install_skips_commit_msg_when_the_main_guard_lacks_the_verb(self) -> None:
        # Review round 1: a hook naming a verb the main checkout's older
        # guard lacks exits 1 and blocks every commit in the clone.
        self.write_patterns()
        main, linked = self.linked_worktree()
        old = main / "local-leak-guard" / "leak-guard.sh"
        old.write_text(strip_commit_hook(old.read_text()))
        result = self.run_guard("install", str(self.repo),
                                script=linked / "local-leak-guard" / "leak-guard.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no commit-hook verb", result.stderr)
        hooks = self.repo / ".git" / "hooks"
        self.assertFalse((hooks / "commit-msg").exists())
        self.assertTrue((hooks / "pre-push").exists())
        self.assertEqual(self.try_commit(self.repo, "a.txt", "clean\n", "add").returncode, 0)

    def test_remove_deletes_the_commit_msg_hook(self) -> None:
        self.run_guard("install")
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertEqual(self.run_guard("remove").returncode, 0)
        self.assertFalse(hook.exists())

    def linked_worktree(self) -> tuple[pathlib.Path, pathlib.Path]:
        """A main checkout holding the guard, and a linked worktree of it."""
        main = self.tmp / "main"
        self.copy_guard(main)
        self.git(self.tmp, "init", "-q", str(main))
        self.git(main, "add", "-A")
        self.git(main, "commit", "-q", "-m", "guard")
        linked = self.tmp / "linked"
        self.git(main, "worktree", "add", "-q", "--detach", str(linked))
        return main, linked

    def test_install_from_a_linked_worktree_names_the_main_checkout(self) -> None:
        # sd:3390: a hook that names a linked worktree fails every push once
        # the worktree is removed.
        main, linked = self.linked_worktree()
        result = self.run_guard("install", str(self.repo),
                                script=linked / "local-leak-guard" / "leak-guard.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.repo / ".git" / "hooks" / "pre-push").read_text()
        self.assertIn(f"exec sh '{main.resolve()}/local-leak-guard/leak-guard.sh' hook", text)
        self.assertNotIn(str(linked.name), text)

    def test_install_from_the_main_checkout_names_it(self) -> None:
        main, _ = self.linked_worktree()
        script = main / "local-leak-guard" / "leak-guard.sh"
        self.assertEqual(self.run_guard("install", script=script).returncode, 0)
        text = (self.repo / ".git" / "hooks" / "pre-push").read_text()
        self.assertIn(f"exec sh '{main.resolve()}/local-leak-guard/leak-guard.sh' hook", text)

    def test_install_refuses_when_the_main_checkout_lacks_the_guard(self) -> None:
        main, linked = self.linked_worktree()
        (main / "local-leak-guard" / "leak-guard.sh").unlink()
        result = self.run_guard("install", script=linked / "local-leak-guard" / "leak-guard.sh")
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"{main.resolve()}/local-leak-guard/leak-guard.sh", result.stderr)
        self.assertFalse((self.repo / ".git" / "hooks" / "pre-push").exists())

    def test_remove_leaves_a_foreign_hook(self) -> None:
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n")
        self.assertEqual(self.run_guard("remove").returncode, 2)
        self.assertTrue(hook.exists())

    def test_hook_runs_through_a_symlink(self) -> None:
        link_dir = self.tmp / "bin"
        link_dir.mkdir()
        (link_dir / "leak-guard").symlink_to(SCRIPT)
        result = subprocess.run(
            ["sh", str(link_dir / "leak-guard"), "help"], env=self.env,
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()


class ScanTest(unittest.TestCase):
    """`scan` (sd:5103): text on stdin, the number of each line a pattern matches on stdout, never the line."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.config = self.tmp / "config"
        self.config.mkdir()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "TMPDIR": str(self.tmp),
                    "SYSTEM_TOOLS_CONFIG": str(self.config)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def scan(self, text: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(SCRIPT), "scan", *args], input=text, env=self.env,
                              capture_output=True, text=True, timeout=30, check=False)

    def test_a_hit_prints_line_numbers_only_and_exits_1(self) -> None:
        (self.config / "privacy-patterns").write_text(PATTERNS)
        done = self.scan(f"{SECRET} at the start\nclean\nat the end {SECRET}\n\x00binary {SECRET}")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(done.stdout.split(), ["1", "3", "4"])
        self.assertNotIn(SECRET, done.stdout + done.stderr)

    def test_invalid_utf8_does_not_hide_a_hit_in_a_utf8_locale(self) -> None:
        (self.config / "privacy-patterns").write_text(PATTERNS)
        env = dict(self.env, LC_ALL=utf8_locale())
        result = subprocess.run(["sh", str(SCRIPT), "scan"], env=env, timeout=30,
                                input=b"ok\n\xff\xfe " + SECRET.encode() + b"\n",
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, b"2\n")

    def test_the_byte_reading_applies_only_to_lines_the_locale_cannot_read(self) -> None:
        # Review 5: valid UTF-8 is read in the locale alone; a line with an
        # invalid byte or a NUL is read as bytes too.
        (self.config / "privacy-patterns").write_text("zebra..canary-[0-9]+\n")
        env = dict(self.env, LC_ALL=utf8_locale())
        result = subprocess.run(["sh", str(SCRIPT), "scan"], env=env, timeout=30,
                                input="zebra\u00e9canary-42\n".encode()
                                + b"\xff zebraXYcanary-42\n\x00 zebraXYcanary-42\n",
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, b"2\n3\n")

    def test_a_nul_byte_hides_no_match_from_scan(self) -> None:
        # Last review round: the NUL was replaced by an invalid byte, so
        # the locale reading skipped the line and a split value no longer
        # joined. The line is read with the NUL deleted, and with it kept
        # as one character a `.` can match.
        cases = (
            ("z[[:alpha:]]bra-[0-9]+\n", b"x\x00 z\xc3\xa9bra-42\n"),
            ("zebra-canary-[0-9]+\n", b"zebra-ca\x00nary-4711\n"),
            ("zebra.canary-[0-9]+\n", b"zebra\x00canary-42\n"),
            ("z[[:alpha:]]bra.canary-[0-9]+\n", b"z\xc3\xa9bra\x00canary-42\n"),
            # Ruling round: no one stand-in for the NUL is safe from a
            # pattern that excludes it, so a second one is read too.
            ("^a[^\x01]b$\n", b"a\x00b\n"),
            ("^a[[:cntrl:]]b$\n", b"a\x00b\n"),
        )
        env = dict(self.env, LC_ALL=utf8_locale())
        for patterns, text in cases:
            with self.subTest(patterns=patterns):
                (self.config / "privacy-patterns").write_text(patterns)
                result = subprocess.run(["sh", str(SCRIPT), "scan"], env=env, timeout=30,
                                        input=b"clean\n" + text, capture_output=True,
                                        check=False)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, b"2\n")

    def test_a_unicode_class_pattern_still_matches_in_a_utf8_locale(self) -> None:
        (self.config / "privacy-patterns").write_text("z[[:alpha:]]bra-[0-9]+\n")
        env = dict(self.env, LC_ALL=utf8_locale())
        result = subprocess.run(["sh", str(SCRIPT), "scan"], env=env, timeout=30,
                                input="ok\nz\u00e9bra-42\n".encode(),
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, b"2\n")

    def test_clean_text_exits_0_and_prints_nothing(self) -> None:
        (self.config / "privacy-patterns").write_text(PATTERNS)
        done = self.scan("nothing private here\n")
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_no_pattern_file_or_an_empty_one_exits_3_not_0(self) -> None:
        """Failures: no patterns is unknown, not clean, so a caller can refuse."""
        self.assertEqual(self.scan(f"{SECRET}\n").returncode, 3)
        (self.config / "privacy-patterns").write_text("# only a comment\n\n")
        self.assertEqual(self.scan(f"{SECRET}\n").returncode, 3)

    def test_a_pattern_grep_cannot_compile_exits_2_without_echoing_it(self) -> None:
        (self.config / "privacy-patterns").write_text("zebra-[unclosed\n")
        done = self.scan("zebra-x\n")
        self.assertEqual(done.returncode, 2)
        self.assertNotIn("unclosed", done.stdout + done.stderr)

    def test_an_argument_is_a_usage_error(self) -> None:
        self.assertEqual(self.scan("x\n", "extra").returncode, 2)
