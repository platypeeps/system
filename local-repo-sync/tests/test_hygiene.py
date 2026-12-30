"""Tests for `repo-sync.sh hygiene` and the WORKTREE line in `reconcile` (sd:1987).

Every fixture repository lives in a temporary directory: a bare "origin" next
to the root and a clone under it, built by `Fixture.local_clone`. Its origin
is a path, so `git remote prune` works without a network, and nothing here
reads `~/repos` or the real config.

Each case names its kind, as in `test_repo_sync.py`. The cases here are all
NEW: written before `hygiene` existed and seen to fail against the script
without it. The README's test section says how to aim the suite at old code.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_repo_sync import Fixture, attention, findings  # noqa: E402

IDENTITY = [
    "-c", "user.name=t", "-c", "user.email=t@example.invalid",
    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
    # A detached auto-maintenance is a git working in the checkout after
    # the call returns; sync's busy probe saw it under load (sd:13879).
    "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false",
]

SQLITE_STUB = """#!/bin/sh
# Test stub for sqlite3: every item the query names is done.
echo done
"""


SQLITE_BUILD_STUB = """#!/bin/sh
# Test stub for sqlite3: builds 397 and 529 lead items 7380 (blocked)
# and 5783 (done); items 397 and 529 are done, as the wrong read would see.
# The pack's table is `build` (it was `assignment` before, sd:13194).
case "$*" in
  *"select item from build where id = 397"*) echo 7380 ;;
  *"select item from build where id = 529"*) echo 5783 ;;
  *"from item where id = 7380"*) echo blocked ;;
  *) echo done ;;
esac
"""

#: A sqlite3 stub that answers from rows in the database file itself, one
#: per line: `item <id> <status> <repo>` or `build <id> <item> <status>`. An item
#: query with a `repo in (...)` list matches only a listed repo, as SQL does.
SQLITE_ROWS_STUB = """#!/bin/sh
q=$3
id=$(printf '%s\\n' "$q" | sed -n 's/.* where id = \\([0-9]*\\).*/\\1/p')
while read -r t i v r; do
  [ "$i" = "$id" ] || continue
  case "$t $q" in
    "build "*"select item from build"*) echo "$v" ;;
    "build "*"select status from build"*) echo "$r" ;;
    "item "*"repo in ("*) case "$q" in *"'$r'"*) echo "$v" ;; esac ;;
    "item "*"from item"*) echo "$v" ;;
  esac
done < "$2"
"""

class HygieneFixture(Fixture):
    """A Fixture whose repositories have history, branches and worktrees."""

    def run(self, *args, expect=0, extra_env=None):
        # Every branch a case makes is seconds old, so the age guard is off
        # unless the case names it.
        env = {"REPO_SYNC_HYGIENE_MIN_AGE": "0", **(extra_env or {})}
        return super().run(*args, expect=expect, extra_env=env)

    def wrap_git(self, when, pattern, action):
        """Replace the logging git stub with one that runs the shell
        `action` `when` ("before" or "after") the real call, for arguments
        matching the `case` pattern `pattern`."""
        call = '"$REAL_GIT" "$@"; rc=$?'
        body = f"{action}\n{call}" if when == "before" else f"{call}\n{action}"
        (self.bin / "git").write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$GIT_LOG"\n'
            f'case "$*" in {pattern})\n{body}\nexit $rc ;;\nesac\n'
            'exec "$REAL_GIT" "$@"\n')

    def git(self, cwd, *args, check=True):
        result = subprocess.run(
            ["git", *IDENTITY, *args], cwd=str(cwd), capture_output=True,
            text=True, check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def repo(self, rel="a/proj"):
        """A clone at <root>/<rel> of a bare origin, on `main`, listed in
        the conf as `<subdir> owner/<name>`."""
        target = self.local_clone(rel)
        self.git(target, "remote", "set-head", "origin", "main")
        self.commit(target, "README", "seed\n", "readme")
        self.git(target, "push", "-q", "origin", "main")
        # A bare init without init.defaultBranch leaves HEAD at master, which
        # `ls-remote --symref` cannot report; hygiene would then delete nothing.
        bare = self.git(target, "remote", "get-url", "origin")
        self.git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
        subdir, name = rel.rsplit("/", 1)
        with (self.folder / f"repos.{self.profile}.conf").open("a") as conf:
            conf.write(f"{subdir} owner/{name}\n")
        return target

    def commit(self, cwd, path, content, message):
        (pathlib.Path(cwd) / path).write_text(content)
        self.git(cwd, "add", path)
        self.git(cwd, "commit", "-q", "-m", message)
        return self.git(cwd, "rev-parse", "HEAD")

    def branch_sha(self, repo, name):
        return self.git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{name}",
                        check=False)

    def worktree_paths(self, repo):
        out = self.git(repo, "worktree", "list", "--porcelain")
        return [line[len("worktree "):] for line in out.splitlines()
                if line.startswith("worktree ")]

    def add_worktree(self, repo, name, where=None):
        path = pathlib.Path(where) if where else self.tmp / "wt" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git(repo, "worktree", "add", "-q", "-b", name, str(path))
        return path

    def merged_worktree(self, repo, name):
        """A worktree holding a branch whose content is already on main."""
        return self.add_worktree(repo, name)


def real(path):
    return str(pathlib.Path(path).resolve())


def lstart(pid):
    out = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="],
                         capture_output=True, text=True, check=True).stdout
    return " ".join(out.split())


class HygieneTest(unittest.TestCase):
    def fixture(self):
        f = HygieneFixture()
        self.addCleanup(f.destroy)
        return f

    def test_help_names_hygiene(self):
        """NEW. Every subcommand appears in `help`."""
        f = self.fixture()
        result = f.run("help")
        self.assertIn("hygiene", result.stdout)
        self.assertIn("--apply", result.stdout)

    def test_a_kept_branch_is_neither_listed_nor_deleted(self):
        """sd:9230: a branch local on purpose stops raising the nightly alert."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "checkout", "-q", "-b", "local/topic")
        f.commit(repo, "notes", "x\n", "never pushed")
        f.git(repo, "checkout", "-q", "main")
        f.git(repo, "branch", "keep/landed")
        (f.folder / "keep-branches").write_text(
            "# local on purpose\nowner/proj local/*\nowner/proj keep/landed\nowner/other main-*\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertNotIn("LOCAL    branch local/topic", result.stdout)
        self.assertIn("note: kept branch local/topic (keep-branches)", result.stdout)
        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)

    def test_a_keep_line_for_another_repo_does_not_apply(self):
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "checkout", "-q", "-b", "local/topic")
        f.commit(repo, "notes", "x\n", "never pushed")
        f.git(repo, "checkout", "-q", "main")
        (f.folder / "keep-branches").write_text("owner/other local/*\n")

        result = f.run("hygiene", expect=1)

        self.assertIn("LOCAL    branch local/topic", result.stdout)

    def kept_fixture(self, keep):
        """A landed branch keep/landed and an unpushed local/topic#1, with
        `keep` written as <conf>/keep-branches (bytes, no newline added)."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "checkout", "-q", "-b", "local/topic#1")
        f.commit(repo, "notes", "x\n", "never pushed")
        f.git(repo, "checkout", "-q", "main")
        f.git(repo, "branch", "keep/landed")
        (f.folder / "keep-branches").write_bytes(keep)
        return f, repo

    def test_a_last_keep_line_without_a_newline_still_keeps(self):
        """Review of sd:9230: `read` dropped an unterminated last line."""
        f, repo = self.kept_fixture(b"owner/proj keep/landed")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("note: kept branch keep/landed (keep-branches)", result.stdout)

    def test_a_hash_inside_a_branch_name_is_no_comment(self):
        f, repo = self.kept_fixture(b"owner/proj local/topic#1  # a private patch\nowner/proj keep/*\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertIn("note: kept branch local/topic#1 (keep-branches)", result.stdout)
        self.assertNotIn("LOCAL    branch local/topic#1", result.stdout)

    def test_an_unreadable_keep_file_keeps_every_branch_and_fails(self):
        f, repo = self.kept_fixture(b"owner/proj keep/landed\n")
        keep = f.folder / "keep-branches"
        keep.chmod(0)
        self.addCleanup(keep.chmod, 0o644)

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED read keep-branches", result.stdout)

    def test_a_keep_line_with_one_field_is_reported(self):
        f, repo = self.kept_fixture(b"keep/landed\nowner/proj local/*\n")

        result = f.run("hygiene", expect=1)

        self.assertIn("FAILED keep-branches line 1: want '<owner/name> <glob>'", result.stdout)

    # Review round 2 of sd:9230, class: the keep file fails open. Every case
    # below keeps every branch for the run and reports a failure.
    def test_a_dangling_keep_symlink_keeps_every_branch_and_fails(self):
        f, repo = self.kept_fixture(b"")
        keep = f.folder / "keep-branches"
        keep.unlink()
        keep.symlink_to(f.folder / "no-such-file")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED read keep-branches", result.stdout)

    def test_a_keep_path_that_is_a_folder_keeps_every_branch_and_fails(self):
        f, repo = self.kept_fixture(b"")
        keep = f.folder / "keep-branches"
        keep.unlink()
        keep.mkdir()

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED read keep-branches", result.stdout)

    def test_a_crlf_keep_line_still_keeps(self):
        f, repo = self.kept_fixture(b"owner/proj keep/landed\r\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("note: kept branch keep/landed (keep-branches)", result.stdout)

    def test_a_malformed_keep_line_keeps_every_branch_under_apply(self):
        f, repo = self.kept_fixture(b"keep/landed\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED keep-branches line 1", result.stdout)

    def test_a_keep_failure_is_no_clean_report_and_sits_under_a_header(self):
        f, repo = self.kept_fixture(b"keep/landed\n")

        result = f.run("hygiene", expect=1)

        self.assertNotIn("hygiene : clean", result.stdout)
        self.assertRegex(result.stdout, r"=== keep-branches\n  FAILED keep-branches line 1")

    # Review round 3 of sd:9230, class: a keep rule the parser cannot vouch
    # for still lets the run delete. Each case keeps every branch and fails.
    def test_a_keep_rule_without_an_owner_keeps_every_branch(self):
        f, repo = self.kept_fixture(b"proj keep/other\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED keep-branches line 1", result.stdout)

    def test_a_keep_rule_with_a_third_field_keeps_every_branch(self):
        f, repo = self.kept_fixture(b"owner/proj keep/other extra\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED keep-branches line 1", result.stdout)

    def test_a_keep_glob_with_a_bracket_keeps_every_branch(self):
        f, repo = self.kept_fixture(b"owner/proj keep/[landed\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED keep-branches line 1", result.stdout)

    def test_an_unsearchable_config_folder_keeps_every_branch(self):
        f, repo = self.kept_fixture(b"owner/proj keep/other\n")
        conf = f.tmp / "conf"
        conf.mkdir()
        for c in f.folder.iterdir():
            if c.is_file() and (c.suffix == ".conf" or c.name == "keep-branches"):
                shutil.copy(c, conf / c.name)
        # The list comes from the database, as on a hub; only the keep file hides.
        shutil.copy(f.folder / f"repos.{f.profile}.conf", f.db / "clones")
        conf.chmod(0o600)
        self.addCleanup(conf.chmod, 0o755)

        result = f.run("hygiene", "--apply", expect=1, extra_env={"REPO_SYNC_CONF_DIR": str(conf)})

        conf.chmod(0o755)
        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("cannot be searched", result.stdout)

    def test_many_bad_keep_lines_are_one_finding(self):
        f, repo = self.kept_fixture(b"x\n" * 9)

        result = f.run("hygiene", "--apply", expect=1)

        self.assertEqual(result.stdout.count("FAILED keep-branches"), 1, result.stdout)
        self.assertIn("line 1, 2, 3, 4, 5 and 4 more", result.stdout)

    def test_a_keep_rule_named_bad_is_a_plain_rule(self):
        f, repo = self.kept_fixture(b"BAD/x 7\nowner/proj keep/landed\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertNotIn("FAILED", result.stdout)
        self.assertIn("note: kept branch keep/landed (keep-branches)", result.stdout)

    def test_a_branch_kept_by_a_failed_load_says_so(self):
        f, repo = self.kept_fixture(b"keep/landed\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertIn("note: kept branch keep/landed (keep-branches did not load)", result.stdout)

    # sd:9253: review advisories of sd:9230.
    def test_a_rule_for_no_listed_repo_is_noted(self):
        # A typo or a BOM in the repo field kept nothing, in silence.
        f, repo = self.kept_fixture(
            b"owner/proj keep/landed\nowner/porj local/*\n\xef\xbb\xbfowner/proj local/*\n")

        result = f.run("hygiene", expect=1)

        self.assertIn("note: keep-branches line 2 names no repo any profile lists; it keeps nothing", result.stdout)
        self.assertIn("note: keep-branches line 3 names no repo any profile lists; it keeps nothing", result.stdout)
        self.assertNotIn("keep-branches line 1 names", result.stdout)
        self.assertIn("LOCAL    branch local/topic#1", result.stdout)

    def test_a_rule_is_noted_when_no_repo_is_listed(self):
        # sd:9282 round 1: with an empty list, NR == FNR read the rules as
        # the list, so no rule was noted.
        f = self.fixture()
        (f.folder / f"repos.{f.profile}.conf").write_text("")
        (f.folder / "keep-branches").write_text("owner/proj local/*\n")

        result = f.run("hygiene")

        self.assertIn("note: keep-branches line 1 names no repo any profile lists; it keeps nothing", result.stdout)

    def test_a_rule_for_another_profile_s_repo_is_no_orphan(self):
        # sd:9348: the keep file serves the fleet; a rule for a repo only
        # another machine's profile lists was noted as an orphan.
        f, repo = self.kept_fixture(b"owner/proj keep/landed\nowner/elsewhere local/*\n")
        (f.folder / "repos.work.conf").write_text("a owner/elsewhere\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertNotIn("keep-branches line 2", result.stdout)
        self.assertIn("note: kept branch keep/landed (keep-branches)", result.stdout)

    def test_a_profile_list_that_does_not_load_judges_no_rule(self):
        f, repo = self.kept_fixture(b"owner/porj local/*\n")
        result = f.run("hygiene", expect=1, extra_env={"CLONES_RC": "1"})
        self.assertNotIn("keep-branches line 1 names", result.stdout)
        self.assertIn("note: keep-branches: a profile's repo list did not load; no rule checked", result.stdout)

    def test_a_glob_in_the_repo_field_keeps_every_branch(self):
        f, repo = self.kept_fixture(b"owner/* keep/other\n")

        result = f.run("hygiene", "--apply", expect=1)

        self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
        self.assertIn("FAILED keep-branches line 1", result.stdout)

    def test_a_keep_load_failure_names_its_cause(self):
        f, repo = self.kept_fixture(b"owner/proj keep/landed\n")
        keep = f.folder / "keep-branches"
        keep.chmod(0)
        self.addCleanup(keep.chmod, 0o644)
        self.assertIn("keep-branches): not readable; every branch kept",
                      f.run("hygiene", expect=1).stdout)
        keep.chmod(0o644)
        keep.unlink()
        keep.mkdir()
        self.assertIn("keep-branches): not a file; every branch kept",
                      f.run("hygiene", expect=1).stdout)

    def test_a_keep_parse_that_fails_names_awk_or_the_write(self):
        # The parse's awk exits 1 only when a close in END failed.
        for rc, why in ((2, "awk failed (exit 2)"), (1, "writing ")):
            f, repo = self.kept_fixture(b"owner/proj keep/landed\n")
            real = shutil.which("awk")
            (f.bin / "awk").write_text(
                f'#!/bin/sh\ncase "$*" in *keep.bad*) exit {rc} ;; esac\n'
                f'exec {real} "$@"\n')
            (f.bin / "awk").chmod(0o755)

            result = f.run("hygiene", "--apply", expect=1)

            self.assertTrue(f.branch_sha(repo, "keep/landed"), result.stdout)
            self.assertIn(f"keep-branches): {why}", result.stdout)

    def test_a_clean_fleet_reports_nothing_and_exits_0(self):
        """NEW. Requirement 9: without --apply, exit 0 when clean."""
        f = self.fixture()
        f.repo()
        result = f.run("hygiene", expect=0)
        self.assertIn("clean", result.stdout)

    def test_a_missing_worktree_directory_is_reported_then_pruned(self):
        """NEW. Criterion 1: report without --apply, prune with it."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "gone-dir")
        wt_real = real(wt)
        shutil.rmtree(wt)

        report = f.run("hygiene", expect=1)
        self.assertIn(wt_real, report.stdout)
        self.assertIn("directory gone", report.stdout)
        self.assertIn(wt_real, f.worktree_paths(repo))

        applied = f.run("hygiene", "--apply", expect=0)
        self.assertIn(wt_real, applied.stdout)
        self.assertNotIn(wt_real, f.worktree_paths(repo))

    def test_a_dead_lock_is_cleared_and_live_or_pidless_locks_are_kept(self):
        """NEW. Criterion 2. A pid that exited, and a live pid whose start
        time differs from the lock's, both count as not running. A live pid
        with the matching start time keeps its lock; so does a lock that
        names no pid."""
        f = self.fixture()
        repo = f.repo()

        exited = subprocess.Popen(["true"])
        exited.wait()
        live = subprocess.Popen(["sleep", "300"])
        self.addCleanup(live.kill)
        time.sleep(0.2)
        live_start = lstart(live.pid)

        # A reused pid shows in the seconds of its start time, the one field
        # no timezone offset changes.
        seconds = int(live_start.split(":")[2][:2])
        reused_start = f"Thu Jan  1 00:00:{(seconds + 30) % 60:02d} 1970"
        reasons = {
            "dead-pid": f"claude agent agent-a1 (pid {exited.pid} start Sat Sep 26 21:09:28 2026)",
            "reused-pid": f"claude agent agent-a2 (pid {live.pid} start {reused_start})",
            "live-pid": f"claude agent agent-a3 (pid {live.pid} start {live_start})",
            "no-pid": "claude agent agent-a4",
        }
        paths = {}
        for name, reason in reasons.items():
            wt = f.add_worktree(repo, name)
            f.git(repo, "worktree", "lock", "--reason", reason, str(wt))
            paths[name] = real(wt)
            shutil.rmtree(wt)

        f.run("hygiene", "--apply", expect=0)

        left = f.worktree_paths(repo)
        self.assertNotIn(paths["dead-pid"], left)
        self.assertNotIn(paths["reused-pid"], left)
        self.assertIn(paths["live-pid"], left)
        self.assertIn(paths["no-pid"], left)

    def test_branches_merged_three_ways_are_deleted_with_their_sha(self):
        """NEW. Criterion 3 and requirement 7: fast-forward, merge commit
        and squash all count as landed, and each deletion prints the tip."""
        f = self.fixture()
        repo = f.repo()
        tips = {}

        f.git(repo, "switch", "-q", "-c", "ff-branch")
        tips["ff-branch"] = f.commit(repo, "ff.txt", "ff\n", "ff")
        f.git(repo, "switch", "-q", "main")
        f.git(repo, "merge", "-q", "--ff-only", "ff-branch")

        f.git(repo, "switch", "-q", "-c", "merge-branch")
        tips["merge-branch"] = f.commit(repo, "merge.txt", "merge\n", "merge")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "merge", "-q", "--no-ff", "-m", "merge it", "merge-branch")

        f.git(repo, "switch", "-q", "-c", "squash-branch")
        f.commit(repo, "sq1.txt", "one\n", "squash one")
        tips["squash-branch"] = f.commit(repo, "sq2.txt", "two\n", "squash two")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "later.txt", "later\n", "main moves again")
        f.git(repo, "merge", "-q", "--squash", "squash-branch")
        f.git(repo, "commit", "-q", "-m", "squashed")
        f.git(repo, "push", "-q", "origin", "main")

        result = f.run("hygiene", "--apply", expect=0)

        for name, sha in tips.items():
            with self.subTest(branch=name):
                self.assertEqual("", f.branch_sha(repo, name))
                line = [l for l in result.stdout.splitlines() if name in l]
                self.assertTrue(line, result.stdout)
                self.assertIn(sha, line[0])
        self.assertNotEqual("", f.branch_sha(repo, "main"))

    def test_a_squash_with_different_content_is_not_deleted(self):
        """NEW. The path probe compares contents, so a branch whose content
        differs from what landed stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "diverged")
        f.commit(repo, "x.txt", "branch version\n", "branch")
        f.git(repo, "push", "-q", "-u", "origin", "diverged")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "x.txt", "main version\n", "main")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertNotEqual("", f.branch_sha(repo, "diverged"))

    def test_a_unique_commit_with_a_gone_upstream_is_reported_not_deleted(self):
        """NEW. Criterion 4, and remote-tracking refs are pruned."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "unique")
        sha = f.commit(repo, "u.txt", "unique\n", "unique")
        f.git(repo, "push", "-q", "-u", "origin", "unique")
        f.git(repo, "switch", "-q", "main")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-D", "unique")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "unique"))
        self.assertEqual("", f.git(repo, "rev-parse", "-q", "--verify",
                                   "refs/remotes/origin/unique", check=False))
        gone = [l for l in result.stdout.splitlines() if "unique" in l and "gone" in l]
        self.assertTrue(gone, result.stdout)

    def test_prune_accounting_does_not_read_translated_output(self):
        """NEW. Requirement 3.3: git translates the prune lines under a
        non-C locale; the counts must not depend on them. The stub
        translates whenever LC_ALL is not C."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "push", "-q", "origin", "main:elsewhere")
        f.git(repo, "fetch", "-q", "origin")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-D", "elsewhere")
        (f.bin / "git").write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$GIT_LOG"\n'
            'case "$*" in *"remote prune"*)\n'
            '  [ "$LC_ALL" = C ] || { "$REAL_GIT" "$@" 2>&1 | sed -e "s/would prune/wird entfernt/" -e "s/pruned/entfernt/"; exit 0; } ;;\n'
            'esac\n'
            'exec "$REAL_GIT" "$@"\n')
        env = {"LC_ALL": "de_DE.UTF-8", "LANG": "de_DE.UTF-8"}

        report = f.run("hygiene", expect=1, extra_env=env)
        applied = f.run("hygiene", "--apply", expect=0, extra_env=env)

        self.assertIn("would prune remote-tracking ref origin/elsewhere", report.stdout)
        self.assertIn("pruned remote-tracking ref origin/elsewhere", applied.stdout)
        self.assertIn("1 done", applied.stdout)

    def test_a_never_pushed_branch_is_reported_not_deleted(self):
        """NEW. Requirement 5: commits on no remote ref are listed."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "local-only")
        sha = f.commit(repo, "l.txt", "local\n", "local")
        f.git(repo, "switch", "-q", "main")

        report = f.run("hygiene", expect=1)
        self.assertIn("local-only", report.stdout)
        self.assertIn("no remote", report.stdout)
        f.run("hygiene", "--apply", expect=0)
        self.assertEqual(sha, f.branch_sha(repo, "local-only"))

    def test_a_branch_for_a_done_item_is_listed(self):
        """NEW. Requirement 5: a trailing -<n> names an item; a done item is a
        landing candidate, listed and never deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "feat/thing-1234")
        sha = f.commit(repo, "t.txt", "thing\n", "thing")
        f.git(repo, "push", "-q", "-u", "origin", "feat/thing-1234")
        f.git(repo, "switch", "-q", "main")
        (f.bin / "sqlite3").write_text(SQLITE_STUB)
        (f.bin / "sqlite3").chmod(0o755)
        db = f.tmp / "sd.db"
        db.write_text("")

        result = f.run("hygiene", expect=1, extra_env={"REPO_SYNC_SD_DB": str(db)})

        self.assertIn("sd:1234", result.stdout)
        f.run("hygiene", "--apply", extra_env={"REPO_SYNC_SD_DB": str(db)})
        self.assertEqual(sha, f.branch_sha(repo, "feat/thing-1234"))

    def test_a_build_branch_is_judged_by_its_lead_assignments_item(self):
        """build/sd-<n> carries the lead assignment's id, not an item's: item
        529 was an unrelated done report while assignment 529's item was not
        the one named (sd:8095)."""
        f = self.fixture()
        repo = f.repo()
        for lead in ("397", "529"):
            f.git(repo, "switch", "-q", "-c", f"build/sd-{lead}", "main")
            f.commit(repo, f"{lead}.txt", "work\n", lead)
            f.git(repo, "push", "-q", "-u", "origin", f"build/sd-{lead}")
        f.git(repo, "switch", "-q", "main")
        (f.bin / "sqlite3").write_text(SQLITE_BUILD_STUB)
        (f.bin / "sqlite3").chmod(0o755)
        db = f.tmp / "sd.db"
        db.write_text("")

        result = f.run("hygiene", extra_env={"REPO_SYNC_SD_DB": str(db)}, expect=1)

        self.assertNotIn("build/sd-397", result.stdout)
        self.assertIn("(sd:5783 is done", result.stdout)
        self.assertNotIn("sd:529", result.stdout)

    # sd:9376: DONE lines named the wrong item.
    def done_db(self, f, items, builds=()):
        """An sd database for SQLITE_ROWS_STUB: `items` are (id, status,
        repo) rows, `builds` (id, item) or (id, item, status) rows."""
        (f.bin / "sqlite3").write_text(SQLITE_ROWS_STUB)
        (f.bin / "sqlite3").chmod(0o755)
        db = f.tmp / "sd-rows.db"
        db.write_text("".join(f"item {i} {st} {r}\n" for i, st, r in items)
                      + "".join(f"build {b[0]} {b[1]} {b[2] if len(b) > 2 else 'done'}\n"
                                for b in builds))
        return {"REPO_SYNC_SD_DB": str(db)}

    def branches(self, f, repo, *names):
        for name in names:
            f.git(repo, "switch", "-q", "-c", name, "main")
            f.commit(repo, name.replace("/", "_") + ".txt", "work\n", name)
            f.git(repo, "push", "-q", "-u", "origin", name)
        f.git(repo, "switch", "-q", "main")

    def test_a_rebase_backup_build_branch_reads_its_assignment(self):
        f = self.fixture()
        repo = f.repo()
        self.branches(f, repo, "build/sd-803-prerebase")
        here = real(repo)
        env = self.done_db(f, [(803, "done", here), (5783, "done", here)], [(803, 5783)])

        result = f.run("hygiene", extra_env=env, expect=1)

        self.assertIn("DONE     branch build/sd-803-prerebase", result.stdout)
        self.assertIn("(sd:5783 is done", result.stdout)
        self.assertNotIn("sd:803 is done", result.stdout)

    def test_a_live_build_branch_is_not_listed_local(self):
        """REGRESSION (sd:13194): every night listed live builder branches
        build/sd-<n> as LOCAL, an alert no one could act on. While its
        build row is queued, running or blocked, the branch is no LOCAL
        line; once the build is done or cancelled, it is again, unless
        `sd` says its item is open (sd:15468; this case's `sd` says
        nothing)."""
        f = self.fixture()
        repo = f.repo()
        for name in ("build/sd-41", "build/sd-42", "build/sd-43-prerebase", "build/sd-44"):
            f.git(repo, "switch", "-q", "-c", name, "main")
            f.commit(repo, name.replace("/", "_") + ".txt", "work\n", name)
        f.git(repo, "switch", "-q", "main")
        here = real(repo)
        env = self.done_db(f, [(7, "in_progress", here)],
                           [(41, 7, "running"), (42, 7, "cancelled"), (43, 7, "blocked"),
                            (44, 7, "queued")])

        result = f.run("hygiene", extra_env=env, expect=1)

        self.assertNotIn("branch build/sd-41 ", result.stdout)
        self.assertNotIn("branch build/sd-43-prerebase ", result.stdout)
        self.assertNotIn("branch build/sd-44 ", result.stdout)
        self.assertIn("LOCAL    branch build/sd-42 ", result.stdout)

    def test_a_build_branch_with_no_row_is_listed_local(self):
        # sd:13194: no database, or no row, proves no build is live.
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "build/sd-45", "main")
        f.commit(repo, "b.txt", "work\n", "work")
        f.git(repo, "switch", "-q", "main")

        result = f.run("hygiene", extra_env=self.done_db(f, []), expect=1)

        self.assertIn("LOCAL    branch build/sd-45 ", result.stdout)

    def test_a_local_branch_of_an_open_item_is_noted_not_listed(self):
        """REGRESSION (sd:15468): a satellite, with no sd.db, listed every
        unpushed branch of an open item as LOCAL each night, though a
        ruling keeps them (sd:15412). `sd` answers there too; a branch of
        an open item is a note, one of a done item stays LOCAL."""
        f = self.fixture()
        repo = f.repo()
        for name in ("build/sd-31", "build/sd-14620-pr2", "fix/sd-8", "build/sd-32"):
            f.git(repo, "switch", "-q", "-c", name, "main")
            f.commit(repo, name.replace("/", "_") + ".txt", "work\n", name)
        f.git(repo, "switch", "-q", "main")
        here = real(repo)
        stub = f.sd_pack / "bin" / "sd"
        stub.rename(stub.with_name("sd-db-stub"))
        rows = f.tmp / "sd-rows.json"
        rows.write_text(json.dumps({
            "builds": {"31": {"id": 31, "item": 13311}, "32": {"id": 32, "item": 7}},
            "items": {"13311": {"id": 13311, "status": "blocked", "repo": here},
                      "14620": {"id": 14620, "status": "in_progress", "repo": here},
                      "8": {"id": 8, "status": "ready", "repo": here},
                      "7": {"id": 7, "status": "done", "repo": here}}}))
        stub.write_text(f"""#!{sys.executable}
import json, os, sys
args = [a for a in sys.argv[1:] if a != "--json"]
if args[:1] == ["db"]:
    os.execv(sys.argv[0] + "-db-stub", [sys.argv[0] + "-db-stub", *sys.argv[1:]])
rows = json.load(open({str(rows)!r}))
table = {{"builds get": "builds", "task show": "items"}}[" ".join(args[:2])]
row = rows[table].get(args[2])
if row is None:
    print(f"sd: no build {{args[2]}}", file=sys.stderr); sys.exit(1)
print(json.dumps(row if table == "builds" else {{"item": row}}))
""")
        stub.chmod(0o755)

        result = f.run("hygiene", extra_env={"REPO_SYNC_SD_DB": str(f.tmp / "none.db")}, expect=1)

        for name, item in (("build/sd-31", "sd:13311 blocked"), ("build/sd-14620-pr2", "sd:14620 in_progress"),
                           ("fix/sd-8", "sd:8 ready")):
            self.assertNotIn(f"LOCAL    branch {name} ", result.stdout)
            self.assertIn(f"note: kept branch {name} ", result.stdout)
            self.assertIn(f"{item} is open)", result.stdout)
        self.assertIn("LOCAL    branch build/sd-32 ", result.stdout)

        night = f.run("nightly", extra_env={"REPO_SYNC_SD_DB": str(f.tmp / "none.db")})
        self.assertEqual(re.findall(r"LOCAL    branch (\S+) ", night.stdout), ["build/sd-32"])
        # The attention line names no branch (sd:15853): one fixed line.
        found = findings(night)
        self.assertEqual(len([x for x in found if "branches wait to land or go" in x]), 1, found)
        self.assertFalse([x for x in found if "build/" in x or "fix/" in x], found)

    def test_after_one_unanswered_ask_the_run_asks_no_more(self):
        # sd:15468: each ask may wait on an unreachable hub; the branches
        # it could not ask about stay LOCAL.
        f = self.fixture()
        repo = f.repo()
        for name in ("fix/sd-8", "fix/sd-9"):
            f.git(repo, "switch", "-q", "-c", name, "main")
            f.commit(repo, name.replace("/", "_") + ".txt", "work\n", name)
        f.git(repo, "switch", "-q", "main")
        stub = f.sd_pack / "bin" / "sd"
        stub.rename(stub.with_name("sd-db-stub"))
        log = f.tmp / "asks"
        stub.write_text(f"""#!/bin/sh
[ "$1" = db ] && exec "$0-db-stub" "$@"
echo "$*" >> {log}
echo "sd: the sd hub at hub.example.test:8769 is unreachable: timed out" >&2
exit 1
""")
        stub.chmod(0o755)

        result = f.run("hygiene", expect=1)

        self.assertIn("LOCAL    branch fix/sd-8 ", result.stdout)
        self.assertIn("LOCAL    branch fix/sd-9 ", result.stdout)
        self.assertEqual(len(log.read_text().splitlines()), 1)

    def test_a_date_in_a_branch_name_is_no_item(self):
        f = self.fixture()
        repo = f.repo()
        self.branches(f, repo, "fix/pack-advisories-1118", "fix/notes-2026-11-18")
        here = real(repo)
        env = self.done_db(f, [(1118, "done", here), (18, "done", here)])

        result = f.run("hygiene", extra_env=env)

        self.assertNotIn("DONE ", result.stdout)

    def test_a_profile_is_one_whole_word_of_the_list(self):
        # Lead re-review: `personal work` passed as a substring.
        f = self.fixture()
        for bad in ("personal work", "work terra", "erra"):
            result = f.run("hygiene", expect=1, extra_env={"REPO_SYNC_PROFILE": bad})
            self.assertIn(f"unknown profile '{bad}'", result.stderr, bad)

    def test_an_item_marker_inside_a_word_names_no_item(self):
        # Lead review: fix/xsd-9376suffix read as sd:9376.
        f = self.fixture()
        repo = f.repo()
        self.branches(f, repo, "fix/xsd-9376suffix", "fix/sd-9377suffix", "fix/sd_9378.x")
        here = real(repo)
        env = self.done_db(f, [(9376, "done", here), (9377, "done", here), (9378, "done", here)])

        result = f.run("hygiene", extra_env=env, expect=1)

        self.assertNotIn("sd:9376", result.stdout)
        self.assertNotIn("sd:9377", result.stdout)
        self.assertIn("DONE     branch fix/sd_9378.x", result.stdout)

    def test_an_item_of_another_repo_is_not_the_branch_s(self):
        f = self.fixture()
        repo = f.repo()
        self.branches(f, repo, "feat/thing-1234", "feat/other-1235")
        env = self.done_db(f, [(1234, "done", "~/repos/elsewhere"), (1235, "done", real(repo))])

        result = f.run("hygiene", extra_env=env, expect=1)

        self.assertNotIn("sd:1234", result.stdout)
        self.assertIn("DONE     branch feat/other-1235", result.stdout)

    def test_an_item_keyed_under_the_home_is_the_branch_s(self):
        # The pack stores a repo under the home as `~/<path>` (paths.key).
        f = self.fixture()
        repo = f.repo()
        self.branches(f, repo, "feat/other-1235")
        home = real(f.tmp)
        env = self.done_db(f, [(1235, "done", "~/" + str(pathlib.Path(real(repo)).relative_to(home)))])

        result = f.run("hygiene", extra_env={**env, "HOME": home}, expect=1)

        self.assertIn("DONE     branch feat/other-1235", result.stdout)

    def test_a_landed_branch_for_a_done_item_is_deleted(self):
        """NEW. Requirement 5: the report-only classes cover branches whose
        content is not on the default branch. A landed branch goes by 3.4,
        even when its item is done and its commits are on no remote (a
        squash landing whose remote branch was deleted)."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "feat/thing-1234")
        f.commit(repo, "t.txt", "thing\n", "thing")
        f.git(repo, "switch", "-q", "main")
        f.git(repo, "merge", "-q", "--squash", "feat/thing-1234")
        f.git(repo, "commit", "-q", "-m", "squashed")
        f.git(repo, "push", "-q", "origin", "main")
        (f.bin / "sqlite3").write_text(SQLITE_STUB)
        (f.bin / "sqlite3").chmod(0o755)
        db = f.tmp / "sd.db"
        db.write_text("")

        f.run("hygiene", "--apply", expect=0, extra_env={"REPO_SYNC_SD_DB": str(db)})

        self.assertEqual("", f.branch_sha(repo, "feat/thing-1234"))

    def test_a_stale_default_ref_deletes_no_landed_branch(self):
        """NEW. Requirement 3.4: a branch counts as landed against the local
        origin/<default>. When the remote's default no longer matches it (a
        force-push removed the content), no landed branch is deleted."""
        f = self.fixture()
        repo = f.repo()
        seed = f.git(repo, "rev-parse", "HEAD")
        f.git(repo, "switch", "-q", "-c", "rewound")
        sha = f.commit(repo, "r.txt", "rewound\n", "rewound")
        f.git(repo, "switch", "-q", "main")
        f.git(repo, "merge", "-q", "--ff-only", "rewound")
        f.git(repo, "push", "-q", "origin", "main")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "update-ref", "refs/heads/main", seed)

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "rewound"))
        self.assertIn("landed branches not deleted", result.stdout)

    def test_without_origin_default_no_landed_branch_is_deleted(self):
        """NEW. Requirement 3.4: with no origin/<default> to verify, the
        local main proves nothing is on origin, so nothing is deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "local-only")
        f.git(repo, "remote", "set-head", "origin", "-d")
        f.git(repo, "update-ref", "-d", "refs/remotes/origin/main")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertNotEqual("", f.branch_sha(repo, "local-only"))
        self.assertIn("landed branches not deleted", result.stdout)

    def test_a_checkout_behind_with_local_changes_is_listed(self):
        """NEW. Requirement 5: a checkout sync could not fast-forward."""
        f = self.fixture()
        repo = f.repo()
        other = f.tmp / "other"
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(f.tmp, "clone", "-q", "-b", "main", bare, str(other))
        f.commit(other, "README", "upstream\n", "upstream change")
        f.git(other, "push", "-q", "origin", "main")
        f.git(repo, "fetch", "-q", "origin")
        (repo / "README").write_text("local edit\n")

        result = f.run("hygiene", expect=1)

        self.assertIn("behind", result.stdout)

    def test_a_merged_branch_in_a_clean_worktree_goes_with_its_worktree(self):
        """NEW. Requirement 3.5: a worktree with nothing uncommitted,
        untracked or ignored is removed, then the branch is deleted."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "clean-merged")

        f.run("hygiene", "--apply", expect=0)

        self.assertFalse(wt.exists())
        self.assertEqual("", f.branch_sha(repo, "clean-merged"))

    def test_a_worktree_whose_content_landed_in_a_wider_squash_goes(self):
        """NEW (sd:9241). A builder branch landed inside a bundle squash
        that also carried other work: no patch matches, but merging the
        branch into main adds nothing, so its clean worktree goes."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "build/one")
        tip = f.commit(wt, "one.txt", "one\n", "item one")
        (repo / "one.txt").write_text("one\n")
        f.git(repo, "add", "one.txt")
        f.commit(repo, "two.txt", "two\n", "bundle: items one and two")
        f.git(repo, "push", "-q", "origin", "main")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertFalse(wt.exists(), result.stdout)
        self.assertEqual("", f.branch_sha(repo, "build/one"))
        self.assertIn(tip, result.stdout)
        self.assertIn("its paths hold on the default branch", result.stdout)

    def test_a_colon_named_file_that_never_landed_keeps_its_branch(self):
        """sd:9241 review: ls-tree read `:x.txt` as `x.txt`, which main
        holds unchanged, so a branch whose only file never reached main
        read as landed and its worktree went."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, "x.txt", "x\n", "x")
        f.git(repo, "push", "-q", "origin", "main")
        wt = f.add_worktree(repo, "build/colon")
        (wt / ":x.txt").write_text("colon\n")
        f.git(wt, "--literal-pathspecs", "add", ":x.txt")
        f.git(wt, "commit", "-q", "-m", "a colon file")
        tip = f.git(wt, "rev-parse", "HEAD")
        f.commit(repo, "two.txt", "two\n", "unrelated work")
        f.git(repo, "push", "-q", "origin", "main")

        result = f.run("hygiene", "--apply", expect=None)

        self.assertTrue(wt.exists(), result.stdout)
        self.assertEqual(tip, f.branch_sha(repo, "build/colon"))

    def test_a_branch_whose_merge_still_changes_main_is_kept(self):
        """NEW (sd:9241). A branch that landed and was then reverted still
        changes main when merged, so it and its worktree stay."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "build/two")
        f.commit(wt, "one.txt", "one\n", "item one")
        (repo / "one.txt").write_text("one\n")
        f.git(repo, "add", "one.txt")
        f.commit(repo, "two.txt", "two\n", "bundle")
        f.git(repo, "rm", "-q", "one.txt")
        f.git(repo, "commit", "-q", "-m", "revert item one")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "build/two"))

    def test_a_merge_driver_that_keeps_main_does_not_prove_a_branch_landed(self):
        """NEW (sd:9241 review). A merge driver that keeps main's file and
        exits 0 makes the merge give main's tree; the builder's edit is
        not on main, so the branch and its worktree stay."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "config", "merge.keepmain.driver", "true")
        f.commit(repo, ".gitattributes", "x.txt merge=keepmain\n", "attributes")
        f.commit(repo, "x.txt", "base\n", "x")
        f.git(repo, "push", "-q", "origin", "main")
        wt = f.add_worktree(repo, "build/three")
        f.commit(wt, "x.txt", "builder edit\n", "unlanded edit")
        f.commit(repo, "x.txt", "main edit\n", "main moves on")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "build/three"))

    def test_an_ignored_submodule_update_does_not_prove_a_branch_landed(self):
        """NEW (sd:9241 review). With submodule.<name>.ignore=all, git can
        drop a changed gitlink from a diff; the branch's submodule update
        is not on main, so the branch and its worktree stay."""
        f = self.fixture()
        repo = f.repo()
        old = f.git(repo, "rev-parse", "HEAD")
        f.commit(repo, ".gitmodules", '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n'
                 "\tignore = all\n", "submodule")
        f.git(repo, "update-index", "--add", "--cacheinfo", f"160000,{old},sub")
        f.git(repo, "commit", "-q", "-m", "add sub")
        f.git(repo, "config", "submodule.sub.ignore", "all")
        f.git(repo, "push", "-q", "origin", "main")
        new = f.git(repo, "rev-parse", "HEAD")
        f.git(repo, "branch", "build/four")
        f.git(repo, "update-index", "--cacheinfo", f"160000,{new},sub", "--add")
        f.git(repo, "commit", "-q", "-m", "unlanded submodule update")
        f.git(repo, "branch", "-f", "build/four", "HEAD")
        f.git(repo, "reset", "-q", "--hard", "origin/main")
        f.git(repo, "commit", "-q", "--allow-empty", "-m", "main moves on")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertNotEqual("", f.branch_sha(repo, "build/four"))

    def test_a_merged_branch_in_a_worktree_with_ignored_files_keeps_both(self):
        """NEW. Requirement 3.5: ignored files (an .env, a local database)
        are not rebuildable in general, so they keep the worktree."""
        f = self.fixture()
        repo = f.repo()
        (repo / ".gitignore").write_text(".env\n")
        f.git(repo, "add", ".gitignore")
        f.git(repo, "commit", "-q", "-m", "ignore env")
        f.git(repo, "push", "-q", "origin", "main")
        wt = f.merged_worktree(repo, "ignored-merged")
        (wt / ".env").write_text("TOKEN=change-me\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue((wt / ".env").exists())
        self.assertNotEqual("", f.branch_sha(repo, "ignored-merged"))
        self.assertIn("KEEP     branch ignored-merged", result.stdout)

    def ignore_build_output(self, f, repo, extra=""):
        (repo / ".gitignore").write_text(f"target/\nnode_modules/\n__pycache__/\n{extra}")
        f.git(repo, "add", ".gitignore")
        f.git(repo, "commit", "-q", "-m", "ignore build output")
        f.git(repo, "push", "-q", "origin", "main")

    def test_a_merged_worktree_holding_only_build_output_goes_with_it(self):
        """NEW (sd:1677). Build output rebuilds, so it does not keep a merged
        worktree; it goes with the directory."""
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo)
        wt = f.merged_worktree(repo, "built-merged")
        (wt / "target" / "debug").mkdir(parents=True)
        (wt / "target" / "debug" / "app").write_text("binary\n")
        (wt / "web" / "node_modules" / "x").mkdir(parents=True)
        (wt / "web" / "node_modules" / "x" / "index.js").write_text("\n")
        (wt / "pkg" / "__pycache__").mkdir(parents=True)
        (wt / "pkg" / "__pycache__" / "m.cpython-314.pyc").write_text("\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertFalse(wt.exists(), result.stdout)
        self.assertEqual("", f.branch_sha(repo, "built-merged"))
        self.assertIn("removed worktree", result.stdout)

    def test_build_output_does_not_excuse_an_env_file(self):
        """PIN (sd:1677). An ignored file that is not build output still keeps
        the worktree when build output sits beside it."""
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, ".env\n")
        wt = f.merged_worktree(repo, "env-and-build")
        (wt / "target").mkdir()
        (wt / "target" / "app").write_text("binary\n")
        (wt / ".env").write_text("TOKEN=change-me\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue((wt / ".env").exists())
        self.assertNotEqual("", f.branch_sha(repo, "env-and-build"))
        self.assertIn("KEEP     branch env-and-build", result.stdout)

    def declared_db(self, f, rows):
        """sqlite3 for the declaration query, `repo` being these rows of
        (path, declarations); a declaration given as a string is the row's
        raw text. The real sqlite3 runs the query on the rows in memory, so
        its own reading of a value is under test and no database is opened."""
        def text(value):
            return "null" if value is None else f"cast(x'{value.encode().hex()}' as text)"
        held = [(text(str(path)), text(raw if raw is None or isinstance(raw, str) else json.dumps(raw)))
                for path, raw in rows]
        values = "values " + ", ".join(f"({path}, {raw})" for path, raw in held) if held else "select null, null where 0"
        (f.bin / "sqlite3").write_text(
            f'#!/bin/sh\nexec {shutil.which("sqlite3")} :memory: "with repo(path, declarations) as ({values}) $3"\n')
        (f.bin / "sqlite3").chmod(0o755)
        db = f.tmp / "sd-declared.db"
        db.touch()
        return {"REPO_SYNC_SD_DB": str(db)}

    def gate_worktree(self, f, repo, name, extra=()):
        """A merged worktree holding the gate's ignored .ci/ folder, with
        the pack clone git lists whole, plus the `extra` ignored files."""
        wt = f.merged_worktree(repo, name)
        (wt / ".ci" / "bin").mkdir(parents=True)
        (wt / ".ci" / "bin" / "launchctl").write_text("#!/bin/sh\n")
        f.git(wt, "init", "-q", ".ci/pack")
        for rel in extra:
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_text("operator data\n")
        return wt

    def test_a_folder_the_repository_declares_generated_goes_with_the_worktree(self):
        """NEW (sd:15899). tests/check.sh writes .ci/ in every gate
        worktree, so no merged system worktree was removed and each
        night listed them all as KEEP. The repository's `generated`
        declaration says its runs make that folder."""
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, "/.ci/\n")
        wt = self.gate_worktree(f, repo, "gate-merged")
        env = self.declared_db(f, [(real(repo), {"generated": {"paths": [".ci/"]}})])

        result = f.run("hygiene", "--apply", expect=0, extra_env=env)

        self.assertFalse(wt.exists(), result.stdout)
        self.assertEqual("", f.branch_sha(repo, "gate-merged"))

    def test_a_generated_declaration_excuses_only_what_it_names(self):
        """PIN (sd:15899). Another repository's declaration, a folder of
        the same name lower in the tree, a regular file with the
        folder's name and an .env beside the folder each keep the
        worktree, and so does a database that does not read."""
        ours = {"generated": {"paths": [".ci/"]}}
        cases = (("another repository declares it", lambda repo: [("/srv/other", ours)], ()),
                 ("no row", lambda repo: [], ()),
                 ("the folder lower in the tree", lambda repo: [(real(repo), ours)], ("app/.ci/notes.txt",)),
                 ("an .env beside it", lambda repo: [(real(repo), ours)], (".env",)),
                 ("a file pattern", lambda repo: [(real(repo), {"generated": {"paths": [".ci"]}})], ()))
        for name, rows, extra in cases:
            with self.subTest(name):
                f = self.fixture()
                repo = f.repo()
                self.ignore_build_output(f, repo, "/.ci/\n.env\napp/.ci/\n")
                wt = self.gate_worktree(f, repo, "gate-kept", extra)
                env = self.declared_db(f, rows(repo))

                result = f.run("hygiene", "--apply", expect=0, extra_env=env)

                self.assertTrue((wt / ".ci" / "bin" / "launchctl").exists(), result.stdout)
                self.assertIn("KEEP     branch gate-kept", result.stdout)
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, "/.ci/\n")
        wt = self.gate_worktree(f, repo, "gate-kept")
        env = self.declared_db(f, [(real(repo), ours)])
        (f.bin / "sqlite3").write_text("#!/bin/sh\necho .ci/\nexit 1\n")
        result = f.run("hygiene", "--apply", expect=0, extra_env=env)
        self.assertIn("KEEP     branch gate-kept", result.stdout)

    def test_off_the_hub_the_declaration_is_asked_of_sd(self):
        """REGRESSION (sd:16511): a satellite holds no database file, so no
        declaration was read there and each landed worktree with declared
        files stayed. An .env still keeps one."""
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, "/.ci/\n.env\n")
        goes = self.gate_worktree(f, repo, "gate-merged")
        stays = self.gate_worktree(f, repo, "gate-env", (".env",))
        (f.db / "declared").write_text('{\n  "paths": [\n    ".ci/"\n  ]\n}\n')

        result = f.run("hygiene", "--apply", expect=0)

        self.assertFalse(goes.exists(), result.stdout)
        self.assertTrue((stays / ".env").exists(), result.stdout)
        self.assertIn("KEEP     branch gate-env", result.stdout)

    def test_off_the_hub_a_failed_ask_declares_nothing_and_is_the_last(self):
        """sd:16511: each ask may wait on an unreachable hub, and what a
        failed one printed is no answer."""
        f = self.fixture()
        repo = f.repo()
        f.repo("a/beta")
        self.ignore_build_output(f, repo, "/.ci/\n")
        wt = self.gate_worktree(f, repo, "gate-kept")
        (f.db / "declared").write_text('{"paths": [".ci/"]}\n')
        (f.db / "declare-fails").touch()

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists(), result.stdout)
        self.assertEqual(result.stdout.count("note: generated declarations not read: sd did not answer"), 1, result.stdout)
        calls = (f.db / "calls").read_text().splitlines()
        self.assertEqual(len([call for call in calls if call.startswith("repo declare ")]), 1, calls)

    def test_off_the_hub_a_malformed_answer_is_no_declaration(self):
        """sd:16511: the shell drops a NUL, and text after the object must
        not close the wrapper around it: neither may name an .env."""
        for raw in (b'{"paths": [".ci/", ".e\0nv"]}', b'{"paths": [".ci/", ".env"]}, "junk": 0', b"nonsense", b""):
            with self.subTest(raw):
                f = self.fixture()
                repo = f.repo()
                self.ignore_build_output(f, repo, "/.ci/\n.env\n")
                wt = self.gate_worktree(f, repo, "gate-kept", (".env",))
                (f.db / "declared").write_bytes(raw)

                result = f.run("hygiene", "--apply", expect=0)

                self.assertTrue((wt / ".env").exists(), result.stdout)
                self.assertEqual(result.stdout.count("note: generated declaration not read"), 1, result.stdout)

    def test_a_malformed_generated_declaration_is_no_declaration(self):
        """NEW (review of sd:15899). The query took any JSON value and
        split it into paths: an entry with a newline, or an object in
        place of the list, named `.env` beside `.ci/`, the worktree
        read as clean and went with its `.env`. Only a list of plain
        relative paths is a declaration; one bad entry beside a good
        one leaves none, with a note, and the worktree stays."""
        cases = (("an entry with a newline", [".ci/\n.env"]),
                 ("an object for the list", {"a": ".ci/", "b": ".env"}),
                 ("an entry with ..", [".ci/", ".env", "../outside/"]),
                 ("an absolute entry", [".ci/", ".env", "/etc/"]),
                 ("a wildcard entry", [".ci/", ".env", "*.log"]),
                 # git prints `my notes` in quotes: the entry would name another file.
                 ("an entry with a quote", [".ci/", ".env", '"my notes"']),
                 ("an entry that is no string", [".ci/", ".env", 7]),
                 ("a string for the list", ".ci/"))
        for name, paths in cases:
            with self.subTest(name):
                f = self.fixture()
                repo = f.repo()
                self.ignore_build_output(f, repo, "/.ci/\n.env\n")
                wt = self.gate_worktree(f, repo, "gate-kept", (".env",))
                env = self.declared_db(f, [(real(repo), {"generated": {"paths": paths}})])

                result = f.run("hygiene", "--apply", expect=0, extra_env=env)

                self.assertEqual((wt / ".env").read_text(), "operator data\n", result.stdout)
                self.assertIn("KEEP     branch gate-kept", result.stdout)
                self.assertEqual(result.stdout.count("note: generated declaration not read"), 1,
                                 result.stdout)
        # sd:16004: a value that is no object declares nothing readable, and says so.
        for raw in ([], ["generated"], "[]", '"text"'):
            with self.subTest(declarations=raw):
                f = self.fixture()
                repo = f.repo()
                self.ignore_build_output(f, repo, "/.ci/\n")
                wt = self.gate_worktree(f, repo, "gate-kept")
                env = self.declared_db(f, [(real(repo), raw)])
                result = f.run("hygiene", "--apply", expect=0, extra_env=env)
                self.assertTrue(wt.exists(), result.stdout)
                self.assertEqual(result.stdout.count("note: generated declaration not read"), 1,
                                 result.stdout)
        # A bad row beside a good one of the same repository: none is read.
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, "/.ci/\n")
        wt = self.gate_worktree(f, repo, "gate-kept")
        env = self.declared_db(f, [(real(repo), {"generated": {"paths": [".ci/"]}}),
                                   (real(repo), {"generated": {"paths": ["../x"]}})])
        result = f.run("hygiene", "--apply", expect=0, extra_env=env)
        self.assertTrue(wt.exists(), result.stdout)
        self.assertIn("note: generated declaration not read", result.stdout)
        # Two rows name the checkout and disagree: an old one's dist/ may be handwritten here (the lane's review).
        # A row that declares nothing disagrees too, first or last.
        mine = {"generated": {"paths": [".ci/"]}}
        for one, two, stays in ((mine, {"generated": {"paths": [".ci/", "dist/"]}}, True), (mine, mine, False),
                                ({}, mine, True), (mine, {}, True), (None, mine, True), (mine, None, True)):
            f = self.fixture()
            repo = f.repo()
            self.ignore_build_output(f, repo, "/.ci/\ndist/\n")
            wt = self.gate_worktree(f, repo, "gate-kept")
            env = self.declared_db(f, [(real(repo), one), (real(repo), two)])
            result = f.run("hygiene", "--apply", expect=0, extra_env=env)
            self.assertEqual(wt.exists(), stays, result.stdout)
            self.assertEqual("note: generated declaration not read" in result.stdout, stays, result.stdout)
        # A repeated key: SQLite reads its first value and Python its last, so neither is believed.
        # A backslash before a real newline: SQLite's json() drops both, and `.e` and `nv` read as `.env`.
        # NaN is Python's alone: a text that is no JSON declares nothing.
        for raw in ('{"generated":{"paths":[".ci/"],"paths":[".ci/",".env"]}}',
                    '{"generated":{"paths":[".ci/",".env"]},"other":NaN}',
                    '{"generated":{"paths":[".ci/",".env"]}}'.encode("utf-16-le").decode(),
                    '{"generated":{"paths":[".ci/",".e\\\nnv"]}}'):
            f = self.fixture()
            repo = f.repo()
            self.ignore_build_output(f, repo, "/.ci/\n.env\n")
            wt = self.gate_worktree(f, repo, "gate-kept", (".env",))
            env = self.declared_db(f, [(real(repo), raw)])
            result = f.run("hygiene", "--apply", expect=0, extra_env=env)
            self.assertTrue((wt / ".env").exists(), result.stdout)
            self.assertIn("note: generated declaration not read", result.stdout)

    def test_a_handwritten_dist_folder_keeps_the_worktree(self):
        """NEW (sd:8805). dist/ is not build output everywhere:
        mirror-sync keeps handwritten files there. An ignored
        dist/notes.md keeps the worktree, its branch and its bytes."""
        f = self.fixture()
        repo = f.repo()
        self.ignore_build_output(f, repo, "dist/\n")
        wt = f.merged_worktree(repo, "dist-merged")
        (wt / "dist").mkdir()
        (wt / "dist" / "notes.md").write_text("handwritten\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual("handwritten\n", (wt / "dist" / "notes.md").read_text(), result.stdout)
        self.assertNotEqual("", f.branch_sha(repo, "dist-merged"))
        self.assertIn("KEEP     branch dist-merged", result.stdout)

    def test_a_regular_file_named_like_build_output_keeps_the_worktree(self):
        """NEW (sd:1677 review round 1). Only a directory with a build
        output name is build output; an ignored regular file named target,
        dist, node_modules or .coverage may be the operator's data."""
        for rel in ("target", "pkg/dist", "web/node_modules", ".coverage"):
            with self.subTest(rel=rel):
                f = self.fixture()
                repo = f.repo()
                (repo / ".gitignore").write_text(f"{rel.rsplit('/', 1)[-1]}\n")
                f.git(repo, "add", ".gitignore")
                f.git(repo, "commit", "-q", "-m", "ignore a file")
                f.git(repo, "push", "-q", "origin", "main")
                wt = f.merged_worktree(repo, "named-file")
                (wt / rel).parent.mkdir(parents=True, exist_ok=True)
                (wt / rel).write_text("operator data\n")

                result = f.run("hygiene", "--apply", expect=0)

                self.assertTrue((wt / rel).exists(), result.stdout)
                self.assertNotEqual("", f.branch_sha(repo, "named-file"))
                self.assertIn("KEEP     branch named-file", result.stdout)

    def test_a_merged_worktree_with_a_file_held_open_is_kept(self):
        """NEW (sd:1677). A process with its cwd elsewhere that holds a file
        open inside the worktree keeps it: removal would pull the file away
        from a live process."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "open-merged")
        proc = subprocess.Popen(["sh", "-c", 'exec 3<"$0"; exec sleep 300', str(wt / "README")],
                                cwd=str(f.tmp))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        time.sleep(0.3)

        f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "open-merged"))

    def test_a_landed_branch_whose_worktree_is_already_removed_is_deleted(self):
        """PIN (sd:1677). A run stopped between `worktree remove` and the
        branch delete leaves the branch with no holder; the next run deletes
        it."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "half-done")
        f.git(repo, "worktree", "remove", str(wt))

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual("", f.branch_sha(repo, "half-done"))
        self.assertIn("deleted branch half-done ", result.stdout)

    def test_a_fresh_landed_branch_is_kept_by_default(self):
        """NEW. Requirement 3.4: a branch made a moment ago sits at the
        default tip and counts as landed; the default age guard keeps it."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "fresh")

        result = f.run("hygiene", "--apply", expect=0,
                       extra_env={"REPO_SYNC_HYGIENE_MIN_AGE": None})

        self.assertNotEqual("", f.branch_sha(repo, "fresh"))
        # A repo with only a note still prints it (design: notes print but
        # do not count).
        self.assertIn("note: kept branch fresh", result.stdout)

    def test_an_old_landed_branch_goes_under_the_default_age(self):
        """NEW. Requirement 3.4: the guard reads the newest reflog entry,
        so a branch last moved two days ago is deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "old")
        log = repo / ".git" / "logs" / "refs" / "heads" / "old"
        old = str(int(time.time()) - 2 * 86400)
        log.write_text(re.sub(r"> \d+ ", f"> {old} ", log.read_text()))

        f.run("hygiene", "--apply", expect=0,
              extra_env={"REPO_SYNC_HYGIENE_MIN_AGE": None})

        self.assertEqual("", f.branch_sha(repo, "old"))

    def test_a_branch_whose_tip_moves_before_the_delete_is_kept(self):
        """NEW. Requirement 4: the delete compares the tip it classified,
        so a commit landing between the check and the delete survives."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "racing")
        moved = f.git(repo, "commit-tree", "-p", "HEAD", "-m", "late",
                      f.git(repo, "rev-parse", "HEAD^{tree}"))
        f.wrap_git("before", '*"-D racing"*|*"update-ref -d refs/heads/racing"*',
                   f'"$REAL_GIT" -C "{repo}" update-ref refs/heads/racing {moved}')

        f.run("hygiene", "--apply", expect=None)

        self.assertEqual(moved, f.branch_sha(repo, "racing"))

    def test_a_branch_checked_out_before_the_delete_is_kept(self):
        """NEW. Requirement 4: the worktree list is read again just before
        the delete, so a worktree added after classification keeps it."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "grabbed")
        wt = f.tmp / "wt" / "grabbed"
        f.wrap_git("after", '*for-each-ref*',
                   f'"$REAL_GIT" -C "{repo}" worktree add -q "{wt}" grabbed >/dev/null 2>&1')

        f.run("hygiene", "--apply", expect=None)

        self.assertNotEqual("", f.branch_sha(repo, "grabbed"))
        self.assertTrue(wt.exists())

    def test_a_branch_checked_out_during_the_delete_is_restored(self):
        """NEW. Requirement 4: git has no lock a checkout honours, so a
        checkout can land between the last worktree read and the delete.
        The list is read once more after it, and the ref comes back."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "late")
        sha = f.branch_sha(repo, "late")
        wt = f.tmp / "wt" / "late"
        f.wrap_git("before", '*"update-ref -d refs/heads/late"*',
                   f'"$REAL_GIT" -C "{repo}" worktree add -q "{wt}" late >/dev/null 2>&1')

        result = f.run("hygiene", "--apply", expect=1)

        self.assertEqual(sha, f.branch_sha(repo, "late"))
        self.assertEqual(sha, f.git(wt, "rev-parse", "HEAD"))
        self.assertIn("restored", result.stdout)

    def test_an_unreadable_worktree_list_deletes_no_branch(self):
        """NEW. Requirement 4: a worktree list git cannot produce proves
        nothing about who holds a branch, so no landed branch is deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "landed")
        f.wrap_git("before", '*"worktree list"*', "exit 1")

        f.run("hygiene", "--apply", expect=1)

        self.assertNotEqual("", f.branch_sha(repo, "landed"))

    def test_a_worktree_list_failing_just_before_the_delete_keeps_the_branch(self):
        """NEW. Requirement 4: the re-read before the delete fails closed;
        an unreadable list counts as checked out."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "landed")
        mark = f.tmp / "classified"
        (f.bin / "git").write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$GIT_LOG"\n'
            f'case "$*" in *for-each-ref*) : > "{mark}" ;;\n'
            f'*"worktree list"*) [ -e "{mark}" ] && exit 1 ;;\nesac\n'
            'exec "$REAL_GIT" "$@"\n')

        result = f.run("hygiene", "--apply", expect=1)

        self.assertNotEqual("", f.branch_sha(repo, "landed"))
        self.assertIn("worktrees unreadable", result.stdout)

    def test_a_moved_remote_default_deletes_no_landed_branch(self):
        """NEW. Requirement 3.4: when origin makes another branch its
        default, the local origin/HEAD is stale even though origin/main is
        unchanged, so no landed branch is deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "landed")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "update-ref", "refs/heads/trunk", f.git(repo, "rev-parse", "HEAD"))
        f.git(bare, "symbolic-ref", "HEAD", "refs/heads/trunk")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertNotEqual("", f.branch_sha(repo, "landed"))
        self.assertIn("origin/HEAD here names main, on origin refs/heads/trunk", result.stdout)

    def test_a_landed_branch_sharing_a_tag_name_is_deleted(self):
        """NEW. Requirement 3.4: a tag with the branch's name makes
        `refname:short` print `heads/<name>`; the name is taken whole."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "twin")
        f.git(repo, "tag", "twin")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual("", f.branch_sha(repo, "twin"))
        self.assertIn("deleted branch twin ", result.stdout)

    def test_a_merged_branch_in_a_dirty_worktree_keeps_both(self):
        """NEW. Criterion 5."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "dirty-merged")
        (wt / "README").write_text("uncommitted\n")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "dirty-merged"))
        self.assertIn(real(wt), f.worktree_paths(repo))
        self.assertIn("dirty-merged", result.stdout)

    def test_a_merged_branch_in_a_live_worktree_keeps_both(self):
        """NEW. Requirement 3.5: a process with its cwd inside the worktree
        keeps it."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "busy-merged")
        proc = subprocess.Popen(["sleep", "300"], cwd=str(wt / "."))
        self.addCleanup(proc.kill)
        time.sleep(0.2)

        f.run("hygiene", "--apply", expect=0)

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "busy-merged"))

    def test_a_live_agent_worktree_is_kept_quietly(self):
        """NEW. A fresh agent branch sits at the default tip and so counts as
        landed. A lock whose holder runs keeps it, and keeps it out of the
        count, so a nightly does not mail about a running agent."""
        f = self.fixture()
        repo = f.repo()
        live = subprocess.Popen(["sleep", "300"])
        self.addCleanup(live.kill)
        time.sleep(0.2)
        wt = f.merged_worktree(repo, "agent-branch")
        f.git(repo, "worktree", "lock", "--reason",
              f"claude agent agent-a5 (pid {live.pid} start {lstart(live.pid)})", str(wt))

        report = f.run("hygiene", expect=0)
        self.assertIn("clean", report.stdout)
        f.run("hygiene", "--apply", expect=0)
        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "agent-branch"))

    def test_a_squash_that_differs_only_in_whitespace_is_not_deleted(self):
        """NEW (review round 1). `git cherry` ignores whitespace, so the squash
        match is confirmed verbatim; a branch whose content differs from what
        landed only in whitespace stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "ws-branch")
        sha = f.commit(repo, "w.txt", "hello world\n", "branch")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "w.txt", "hello   world\n", "landed with other spacing")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "ws-branch"))

    def test_report_mode_writes_no_object_into_the_checkout(self):
        """NEW (review round 1). Report mode writes no object: the probe
        reads trees only (sd:9241)."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "probe-me")
        f.commit(repo, "p.txt", "probe\n", "probe")
        f.git(repo, "push", "-q", "-u", "origin", "probe-me")
        f.git(repo, "switch", "-q", "main")
        before = f.git(repo, "count-objects")

        f.run("hygiene", expect=None)

        self.assertEqual(before, f.git(repo, "count-objects"))

    def test_a_failing_process_scan_keeps_the_worktree(self):
        """NEW (review round 1). When lsof fails, nothing is known about who
        uses a worktree, so it counts as in use."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "unknown-users")
        # Partial output and a failing status: the status decides.
        (f.bin / "lsof").write_text("#!/bin/sh\necho p1\necho n/nowhere\nexit 1\n")
        (f.bin / "lsof").chmod(0o755)

        f.run("hygiene", "--apply", expect=0,
              extra_env={"REPO_SYNC_PROC": str(f.tmp / "no-proc")})

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "unknown-users"))

    def test_a_live_pid_that_ps_cannot_read_keeps_its_lock(self):
        """NEW (review round 1). Only "No such process" means dead; a ps that
        prints nothing for a live pid keeps the lock."""
        f = self.fixture()
        repo = f.repo()
        live = subprocess.Popen(["sleep", "300"])
        self.addCleanup(live.kill)
        time.sleep(0.2)
        wt = f.add_worktree(repo, "ps-blind")
        f.git(repo, "worktree", "lock", "--reason",
              f"claude agent agent-a6 (pid {live.pid} start {lstart(live.pid)})", str(wt))
        shutil.rmtree(wt)
        (f.bin / "ps").write_text("#!/bin/sh\nexit 1\n")
        (f.bin / "ps").chmod(0o755)

        f.run("hygiene", "--apply", expect=0)

        self.assertIn(real(wt), f.worktree_paths(repo))

    def test_a_squash_reverted_on_main_is_not_deleted(self):
        """NEW (review round 2). The squash landed and was reverted later; the
        branch's content is no longer on main, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "reverted-squash")
        sha = f.commit(repo, "r.txt", "reverted\n", "branch")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "merge", "-q", "--squash", "reverted-squash")
        f.git(repo, "commit", "-q", "-m", "squashed")
        f.git(repo, "revert", "--no-edit", "HEAD")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "reverted-squash"))

    # Twenty numbered lines: an edit near the top and one near the bottom
    # share no diff context, so each keeps its own hunk.
    LINES = "".join(f"line {n}\n" for n in range(1, 21))

    def rebase_merged(self, f, repo, name):
        """Branch `name` with two commits, one editing line 2 of f.txt and
        one adding g.txt, pushed, then replayed onto main as a rebase merge
        does, each under a new id. main then edits line 19 of f.txt, so
        the path probe cannot prove it, and the remote branch is deleted
        (GONE). Returns the branch tip."""
        f.commit(repo, "f.txt", self.LINES, "seed f.txt")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "switch", "-q", "-c", name)
        one = f.commit(repo, "f.txt", self.LINES.replace("line 2\n", "line two\n"), "first")
        two = f.commit(repo, "g.txt", "two\n", "second")
        f.git(repo, "push", "-q", "-u", "origin", name)
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        for sha in (one, two):
            f.git(repo, "cherry-pick", sha)
        text = (repo / "f.txt").read_text().replace("line 19\n", "line nineteen\n")
        f.commit(repo, "f.txt", text, "main edits f.txt later")
        f.git(repo, "push", "-q", "origin", "main")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-D", name)
        return two

    def test_a_rebase_merged_branch_is_deleted(self):
        """NEW (sd:14702). A rebase merge replays each commit under a new
        id; once main edits the same path again only the patches prove it
        landed. Before: listed GONE, never deleted."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "rebased")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual("", f.branch_sha(repo, "rebased"), result.stdout)
        self.assertIn(f"deleted branch rebased {sha} (landed by each commit's patch on the default branch",
                      result.stdout)

    def test_a_rebase_merged_branch_is_reported_in_report_mode(self):
        """NEW (sd:14702). Report mode names it a delete, not GONE."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "rebased")

        result = f.run("hygiene", expect=1)

        self.assertEqual(sha, f.branch_sha(repo, "rebased"))
        self.assertIn(f"would delete branch rebased {sha} (landed by each commit's patch", result.stdout)
        self.assertNotIn("GONE", result.stdout)

    def test_a_branch_with_one_unlanded_commit_stays(self):
        """NEW (sd:14702). One commit replayed, one not: the branch stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "half")
        one = f.commit(repo, "f.txt", "one\n", "first")
        two = f.commit(repo, "g.txt", "two\n", "second")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "cherry-pick", one)
        f.commit(repo, "f.txt", "one\nmore\n", "main edits f.txt later")
        f.git(repo, "push", "-q", "origin", "main")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual(two, f.branch_sha(repo, "half"))
        self.assertIn(f"LOCAL    branch half {two} (2 commit(s) on no remote ref)", result.stdout)

    def test_a_rebase_merge_reverted_on_main_is_not_deleted(self):
        """NEW (sd:14702). Both patches landed, then main reverted one: its
        reverse patch is on main, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "undone")
        f.git(repo, "rm", "-q", "g.txt")
        f.git(repo, "commit", "-q", "-m", "revert second")
        f.git(repo, "push", "-q", "origin", "main")

        result = f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "undone"))
        self.assertIn("GONE     branch undone", result.stdout)

    def test_a_combined_revert_on_main_is_not_deleted(self):
        """NEW (sd:14702 review). One main commit undoes both landed
        commits; no single reverse patch matches it, but the branch's change
        no longer reverse-applies at main's tip, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "undone-both")
        text = (repo / "f.txt").read_text().replace("line two\n", "line 2\n")
        (repo / "f.txt").write_text(text)
        f.git(repo, "rm", "-q", "g.txt")
        f.git(repo, "commit", "-q", "-am", "revert both")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "undone-both"))

    def test_a_partial_revert_on_main_is_not_deleted(self):
        """NEW (sd:14702 review). main undoes one hunk of a landed commit
        in a commit that also changes other lines: the branch stays."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "undone-part")
        text = (repo / "f.txt").read_text().replace("line two\n", "line 2\n")
        f.commit(repo, "f.txt", text.replace("line 10\n", "line ten\n"), "undo and edit")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "undone-part"))

    def test_a_like_edit_in_another_section_does_not_prove_a_branch(self):
        """NEW (sd:14702 review). The branch edits the second of two equal
        sections; main made the same edit in the first. `git patch-id`
        drops line numbers, so the two matched; the key keeps them."""
        f = self.fixture()
        repo = f.repo()
        section = "a\nb\nc\nx\nd\ne\nf\n"
        f.commit(repo, "s.txt", section * 2, "two equal sections")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "switch", "-q", "-c", "second-section")
        sha = f.commit(repo, "s.txt", section + section.replace("x", "y"), "edit the second")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.commit(repo, "s.txt", section.replace("x", "y") + section, "edit the first")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "second-section"))

    def test_a_failed_patch_step_keeps_a_landed_branch(self):
        """NEW (sd:14702 review). Each step of the patch proof fails in
        turn, printing part of its output or none; a failed step proves
        nothing, so the rebase-merged branch stays. Before, a failed
        `comm` printed nothing, which read as every patch matched."""
        real = shutil.which("python3")
        steps = {
            "rev-list": ("*--merges*", "exit 1"),
            "log": ('*" log "*', '"$REAL_GIT" "$@" | head -n 12; exit 1'),
            "diff": ('*" diff -U0 "*', '"$REAL_GIT" "$@" | head -n 4; exit 1'),
            "helper": None,
        }
        for step, stub in steps.items():
            with self.subTest(step=step):
                f = self.fixture()
                repo = f.repo()
                sha = self.rebase_merged(f, repo, "rebased")
                if stub:
                    f.wrap_git("before", *stub)
                else:
                    (f.bin / "python3").write_text(
                        f'#!/bin/sh\ncase "$*" in *rebase_landed.py*) exit 1 ;; esac\nexec "{real}" "$@"\n')
                    (f.bin / "python3").chmod(0o755)

                f.run("hygiene", "--apply", expect=0)

                self.assertEqual(sha, f.branch_sha(repo, "rebased"))

    def test_a_revert_beside_a_like_edit_in_another_section_is_not_deleted(self):
        """NEW (sd:14702 review round 2). The branch's edit of the second
        of two equal sections landed; main then undid it and made the same
        edit in the first. `git apply -R` found the hunk at that offset;
        the line walk sees the landed line change, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        section = "a\nb\nc\nx\nd\ne\nf\n"
        f.commit(repo, "s.txt", section * 2, "two equal sections")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "switch", "-q", "-c", "moved-edit")
        sha = f.commit(repo, "s.txt", section + section.replace("x", "y"), "edit the second")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "cherry-pick", sha)
        f.commit(repo, "s.txt", section.replace("x", "y") + section, "undo it, edit the first")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "moved-edit"))

    def test_a_whitespace_edit_of_a_landed_line_is_not_hidden_by_config(self):
        """NEW (sd:14702 review round 2). main re-spaced the landed line;
        with `apply.ignoreWhitespace` set, `git apply -R` still matched it.
        The walk reads no apply setting, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        sha = self.rebase_merged(f, repo, "respaced")
        text = (repo / "f.txt").read_text().replace("line two\n", "line   two\n")
        f.commit(repo, "f.txt", text, "re-space the landed line")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "config", "apply.ignoreWhitespace", "change")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "respaced"))

    def test_commits_replayed_apart_do_not_prove_a_branch(self):
        """NEW (sd:14702 review round 2). Each patch is on main, but not
        as one run in the branch's order: a main commit sits between them.
        A rebase merge lands a run, so this proves nothing; the branch
        stays. Before, any main commit anywhere matched."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, "f.txt", self.LINES, "seed f.txt")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "switch", "-q", "-c", "apart")
        one = f.commit(repo, "f.txt", self.LINES.replace("line 2\n", "line two\n"), "first")
        two = f.commit(repo, "g.txt", "two\n", "second")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "cherry-pick", one)
        f.commit(repo, "between.txt", "between\n", "main moves between them")
        f.git(repo, "cherry-pick", two)
        text = (repo / "f.txt").read_text().replace("line 19\n", "line nineteen\n")
        f.commit(repo, "f.txt", text, "main edits f.txt later")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(two, f.branch_sha(repo, "apart"))

    def test_a_section_header_moved_past_landed_lines_is_not_deleted(self):
        """NEW (sd:14702 review round 3). The branch's two settings landed
        under [alpha]; main then moved the [beta] header above them. The
        lines stand unchanged, under another section. A later change within
        three lines of what the run wrote, git's own context, ends the
        proof, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, "c.ini", "[alpha]\n[beta]\nlevel=info\n", "seed c.ini")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "switch", "-q", "-c", "settings")
        sha = f.commit(repo, "c.ini", "[alpha]\ntimeout=30\nretries=3\n[beta]\nlevel=info\n", "settings")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "cherry-pick", sha)
        f.commit(repo, "c.ini", "[alpha]\n[beta]\ntimeout=30\nretries=3\nlevel=info\n", "move them to beta")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "settings"))

    def test_a_rebase_merge_differing_only_in_whitespace_is_not_deleted(self):
        """NEW (sd:14702). `git cherry` ignores whitespace; the patch ids
        are verbatim, so a replay with other spacing does not match."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "spaced")
        sha = f.commit(repo, "w.txt", "hello world\n", "branch")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "w.txt", "hello   world\n", "landed with other spacing")
        f.commit(repo, "w.txt", "hello   world\nmore\n", "main edits it later")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "spaced"))

    def test_a_branch_holding_a_merge_commit_is_not_proved_by_patches(self):
        """NEW (sd:14702). A merge commit has no patch to match; it may hold
        a conflict resolution main never got, so the branch stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "side")
        f.commit(repo, "s.txt", "side\n", "side")
        f.git(repo, "switch", "-q", "main")
        f.git(repo, "switch", "-q", "-c", "merged-in")
        one = f.commit(repo, "f.txt", "one\n", "first")
        f.git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        tip = f.git(repo, "rev-parse", "HEAD")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "cherry-pick", one)
        f.commit(repo, "s.txt", "side\n", "side again")
        f.commit(repo, "f.txt", "one\nmore\n", "main edits f.txt later")
        f.git(repo, "push", "-q", "origin", "main")
        f.git(repo, "branch", "-D", "side")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(tip, f.branch_sha(repo, "merged-in"))

    def test_a_squash_whose_mode_changed_on_main_is_not_deleted(self):
        """NEW (review round 3). The squash landed an executable file and main
        dropped the bit later; same blob, different mode, so the branch
        stays."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "mode-squash")
        (repo / "run.sh").write_text("#!/bin/sh\n")
        (repo / "run.sh").chmod(0o755)
        f.git(repo, "add", "run.sh")
        f.git(repo, "commit", "-q", "-m", "branch")
        sha = f.git(repo, "rev-parse", "HEAD")
        f.git(repo, "switch", "-q", "main")
        f.commit(repo, "other.txt", "other\n", "main moves on")
        f.git(repo, "merge", "-q", "--squash", "mode-squash")
        f.git(repo, "commit", "-q", "-m", "squashed")
        f.git(repo, "update-index", "--chmod=-x", "run.sh")
        f.git(repo, "commit", "-q", "-m", "drop the bit")
        f.git(repo, "push", "-q", "origin", "main")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(sha, f.branch_sha(repo, "mode-squash"))

    def test_a_lock_written_in_another_timezone_is_kept(self):
        """NEW (review round 2). The lock's start time was formatted in UTC;
        the sweep runs seven hours west. The live holder keeps its lock."""
        f = self.fixture()
        repo = f.repo()
        live = subprocess.Popen(["sleep", "300"])
        self.addCleanup(live.kill)
        time.sleep(0.2)
        utc_start = " ".join(subprocess.run(
            ["ps", "-p", str(live.pid), "-o", "lstart="], capture_output=True,
            text=True, check=True, env=dict(os.environ, TZ="UTC")).stdout.split())
        wt = f.add_worktree(repo, "other-tz")
        f.git(repo, "worktree", "lock", "--reason",
              f"claude agent agent-a7 (pid {live.pid} start {utc_start})", str(wt))
        shutil.rmtree(wt)

        f.run("hygiene", "--apply", expect=0, extra_env={"TZ": "Etc/GMT+7"})

        self.assertIn(real(wt), f.worktree_paths(repo))

    def test_a_failing_ps_keeps_the_lock_whatever_it_prints(self):
        """NEW (review round 2). A ps that exits non-zero proves nothing, even
        when it prints something that is not the lock's start time."""
        f = self.fixture()
        repo = f.repo()
        live = subprocess.Popen(["sleep", "300"])
        self.addCleanup(live.kill)
        time.sleep(0.2)
        wt = f.add_worktree(repo, "ps-fails")
        f.git(repo, "worktree", "lock", "--reason",
              f"claude agent agent-a8 (pid {live.pid} start {lstart(live.pid)})", str(wt))
        shutil.rmtree(wt)
        (f.bin / "ps").write_text("#!/bin/sh\necho 'Thu Jan  1 00:00:07 1970'\nexit 1\n")
        (f.bin / "ps").chmod(0o755)

        f.run("hygiene", "--apply", expect=0)

        self.assertIn(real(wt), f.worktree_paths(repo))

    def test_a_checkout_without_a_default_branch_still_prunes(self):
        """NEW (review round 1). The prunes need no default branch, so a
        checkout without one still reports its missing worktree."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "-q", "-m", "main", "trunk")
        f.git(repo, "remote", "set-head", "origin", "-d")
        wt = f.add_worktree(repo, "orphaned")
        shutil.rmtree(wt)

        report = f.run("hygiene", expect=1)

        self.assertIn(real(wt), report.stdout)

    def test_the_checked_out_branch_of_the_main_checkout_is_kept(self):
        """NEW. Requirement 4: never the checked-out branch of a worktree
        that stays, and never the default branch."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "current")

        f.run("hygiene", "--apply", expect=0)

        self.assertNotEqual("", f.branch_sha(repo, "current"))
        self.assertNotEqual("", f.branch_sha(repo, "main"))

    def test_a_stash_is_never_touched(self):
        """NEW. Criterion 6: the stash survives an --apply that deletes the
        branch it was made on."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "stashed-on")
        (repo / "README").write_text("work in progress\n")
        f.git(repo, "stash", "push", "-q", "-m", "keep me")
        f.git(repo, "switch", "-q", "main")
        before = f.git(repo, "rev-parse", "refs/stash")
        listing = f.git(repo, "stash", "list")

        f.run("hygiene", "--apply", expect=0)

        self.assertEqual(before, f.git(repo, "rev-parse", "refs/stash"))
        self.assertEqual(listing, f.git(repo, "stash", "list"))

    def test_hygiene_classifies_a_worktree_under_the_root_through_its_parent(self):
        """NEW. Criterion 7, the hygiene half: a linked worktree placed under
        the root, in a directory named after its branch, is found through
        the parent's registrations."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "feature-thing", where=f.root / "a" / "feature-thing")

        report = f.run("hygiene", expect=1)
        lines = [l for l in report.stdout.splitlines() if "feature-thing" in l]
        self.assertTrue(any("branch" in l for l in lines), report.stdout)

        f.run("hygiene", "--apply", expect=0)
        self.assertFalse(wt.exists())
        self.assertEqual("", f.branch_sha(repo, "feature-thing"))
        self.assertNotIn("feature-thing", (f.folder / "repos.terra.conf").read_text())

    def test_report_mode_lists_a_gone_upstream_before_the_prune(self):
        """NEW (sd:2071). Report mode prunes nothing, so the stale
        remote-tracking ref still exists and `%(upstream:track)` never reads
        [gone]; the dry run's list names the branch GONE all the same."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "unique")
        sha = f.commit(repo, "u.txt", "unique\n", "unique")
        f.git(repo, "push", "-q", "-u", "origin", "unique")
        f.git(repo, "switch", "-q", "main")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-D", "unique")

        # Report mode exits 1 when anything would be acted on.
        result = f.run("hygiene", expect=1)

        self.assertIn(f"GONE     branch unique {sha}", result.stdout)
        self.assertNotEqual("", f.git(repo, "rev-parse", "-q", "--verify",
                                      "refs/remotes/origin/unique", check=False))

    def test_a_min_age_the_shell_cannot_compare_is_refused(self):
        """NEW (sd:2074). A digits-only age past the shell's integer range
        made the age test false, which switched the guard off; it is
        refused, and nothing is deleted."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "fresh")

        result = f.run("hygiene", "--apply", expect=2,
                       extra_env={"REPO_SYNC_HYGIENE_MIN_AGE": "99999999999999999999"})

        self.assertIn("REPO_SYNC_HYGIENE_MIN_AGE", result.stderr)
        self.assertNotEqual("", f.branch_sha(repo, "fresh"))

    def test_a_min_age_with_leading_zeros_is_read_as_decimal(self):
        """NEW (sd:2074). Leading zeros do not count against the length
        limit, and the value is still decimal."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "branch", "fresh")

        f.run("hygiene", "--apply", expect=0,
              extra_env={"REPO_SYNC_HYGIENE_MIN_AGE": "00000000000000000000086400"})

        self.assertNotEqual("", f.branch_sha(repo, "fresh"))

    def fake_proc(self, f, pids):
        """A /proc stand-in: `self/cwd` plus one `<pid>/cwd` per entry of
        `pids`, a path (a readable link) or None (a plain file, which
        readlink cannot read)."""
        proc = f.tmp / "proc"
        (proc / "self").mkdir(parents=True)
        (proc / "self" / "cwd").symlink_to(f.tmp)
        for pid, cwd in pids.items():
            (proc / str(pid)).mkdir()
            if cwd is None:
                (proc / str(pid) / "cwd").write_text("")
            else:
                (proc / str(pid) / "cwd").symlink_to(cwd)
        return proc

    def test_an_unreadable_proc_cwd_that_persists_keeps_the_worktree(self):
        """NEW (sd:2074). A process of this user whose cwd cannot be read
        may sit in the worktree, so the scan fails closed."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "proc-blind")
        proc = self.fake_proc(f, {101: f.tmp, 102: None})

        f.run("hygiene", "--apply", expect=0, extra_env={"REPO_SYNC_PROC": str(proc)})

        self.assertTrue(wt.exists())
        self.assertNotEqual("", f.branch_sha(repo, "proc-blind"))

    def test_a_readable_proc_scan_removes_an_unused_worktree(self):
        """NEW (sd:2074). The /proc path still removes a worktree when every
        cwd reads and none is inside it."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "proc-clear")
        proc = self.fake_proc(f, {101: f.tmp})

        f.run("hygiene", "--apply", expect=0, extra_env={"REPO_SYNC_PROC": str(proc)})

        self.assertFalse(wt.exists())
        self.assertEqual("", f.branch_sha(repo, "proc-clear"))

    def test_a_pid_that_exits_during_the_proc_scan_does_not_block(self):
        """NEW (sd:2074). A process that exits between the listing and the
        read leaves no entry; that is not an unreadable cwd."""
        f = self.fixture()
        repo = f.repo()
        wt = f.merged_worktree(repo, "proc-vanish")
        proc = self.fake_proc(f, {101: f.tmp, 103: f.tmp})
        # readlink finds pid 103 gone: the stub removes it, then fails.
        (f.bin / "readlink").write_text(
            "#!/bin/sh\n"
            'case "$1" in */103/cwd) rm -rf "${1%/cwd}"; exit 1 ;; esac\n'
            'exec /usr/bin/readlink "$@"\n')
        (f.bin / "readlink").chmod(0o755)

        f.run("hygiene", "--apply", expect=0, extra_env={"REPO_SYNC_PROC": str(proc)})

        self.assertFalse(wt.exists())
        self.assertEqual("", f.branch_sha(repo, "proc-vanish"))


def age(path, days):
    """Set the mtime of `path` `days` days back."""
    then = time.time() - days * 86400
    os.utime(path, (then, then))


class LaneStorageTest(unittest.TestCase):
    """Lane logs and scratch under `<bulk root>/<repo>/lane/` (sd:1677)."""

    def setUp(self):
        self.f = HygieneFixture()
        self.addCleanup(self.f.destroy)
        self.bulk = self.f.tmp / "bulk"
        self.lane = self.bulk / "proj" / "lane"
        self.lane.mkdir(parents=True)
        self.env = {"SD_BULK_STORAGE_ROOT": str(self.bulk)}

    def file(self, rel, days):
        path = self.lane / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("log\n")
        age(path, days)
        return path

    def test_old_lane_files_and_old_empty_folders_go_new_ones_stay(self):
        """NEW. A file unmodified for 14 days goes, and so does a folder that
        is empty after it and saw no change in 14 days; newer ones stay."""
        old = self.file("prep2111.log", 20)
        new = self.file("prep3106.log", 2)
        scratch = self.file("evidence-x/a.json", 20).parent
        age(scratch, 20)
        mixed_old = self.file("bin/merge2111.log", 20)
        mixed_new = self.file("bin/ship-one.sh", 1)
        age(mixed_old.parent, 20)
        empty_old = self.lane / "stale"
        empty_old.mkdir()
        age(empty_old, 20)
        empty_new = self.lane / "fresh"
        empty_new.mkdir()

        result = self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertFalse(old.exists())
        self.assertFalse(scratch.exists())
        self.assertFalse(mixed_old.exists())
        self.assertFalse(empty_old.exists())
        self.assertTrue(new.exists())
        self.assertTrue(mixed_new.exists())
        self.assertTrue(empty_new.exists())
        self.assertIn(f"deleted 3 lane file(s) unmodified for 14 days under {real(self.lane)}",
                      result.stdout)

    def test_report_mode_deletes_no_lane_file(self):
        """NEW. Without --apply the sweep names the count and deletes nothing."""
        old = self.file("prep2111.log", 20)

        result = self.f.run("hygiene", expect=1, extra_env=self.env)

        self.assertTrue(old.exists())
        self.assertIn("would delete 1 lane file(s)", result.stdout)

    def test_no_bulk_root_or_an_unmounted_one_sweeps_nothing(self):
        """PIN. Unset, or set to a folder that is not there (an ejected
        volume), the sweep is silent and deletes nothing."""
        old = self.file("prep2111.log", 20)

        for env in ({}, {"SD_BULK_STORAGE_ROOT": str(self.f.tmp / "ejected" / "repo-storage")}):
            result = self.f.run("hygiene", "--apply", expect=0, extra_env=env)
            self.assertTrue(old.exists())
            self.assertNotIn("lane", result.stdout)

    def test_the_lane_queue_is_never_swept(self):
        """PIN. `<root>/<repo>/lane/queue/` is where `sd-ship lane` keeps its
        queue when sd.lane_root names the same root; it is not scratch."""
        entry = self.file("queue/pending/0001.json", 20)
        age(entry.parent, 20)

        self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertTrue(entry.exists())

    def test_a_lane_file_a_process_holds_open_stays(self):
        """NEW. Deleting a file a live process holds open would pull it away
        from that process."""
        held = self.file("lane-run.log", 20)
        proc = subprocess.Popen(["sh", "-c", 'exec 3<"$0"; exec sleep 300', str(held)],
                                cwd=str(self.f.tmp))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        time.sleep(0.3)

        result = self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertTrue(held.exists())
        self.assertIn("kept 1 lane file(s)", result.stdout)

    def test_a_failing_process_scan_deletes_no_lane_file(self):
        """NEW. When nothing is known about which files processes hold,
        nothing in the lane is deleted."""
        old = self.file("prep2111.log", 20)
        (self.f.bin / "lsof").write_text("#!/bin/sh\necho p1\necho n/nowhere\nexit 1\n")
        (self.f.bin / "lsof").chmod(0o755)

        result = self.f.run("hygiene", "--apply", expect=0, extra_env={
            **self.env, "REPO_SYNC_PROC": str(self.f.tmp / "no-proc")})

        self.assertTrue(old.exists())
        self.assertIn("not swept", result.stdout)

    def find_stub(self, action):
        """A `find` that runs the real one, then the shell `action` after the
        file listing."""
        real_find = shutil.which("find")
        (self.f.bin / "find").write_text(
            "#!/bin/sh\n"
            f'"{real_find}" "$@"; rc=$?\n'
            f'case "$*" in *"-type f -mtime +13 -print") {action} ;; esac\n'
            "exit $rc\n")
        (self.f.bin / "find").chmod(0o755)

    def test_a_lane_file_rewritten_after_the_listing_stays(self):
        """NEW. The age is read again right before each delete, so a file
        written between the listing and the delete stays."""
        old = self.file("prep2111.log", 20)
        self.find_stub(f'touch "{old}"')

        self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertTrue(old.exists())

    def test_a_failing_listing_deletes_nothing_in_that_lane(self):
        """NEW. A listing that fails part-way is not a complete answer: that
        lane is reported as failed and nothing in it is deleted."""
        old = self.file("prep2111.log", 20)
        self.find_stub("rc=1")

        result = self.f.run("hygiene", "--apply", expect=1, extra_env=self.env)

        self.assertTrue(old.exists())
        self.assertIn("FAILED list lane files", result.stdout)

    def test_a_run_stopped_after_its_deletes_is_finished_later(self):
        """NEW. A run stopped after deleting some files leaves the rest old,
        and their folder fresh: the next run deletes the rest, and the
        folder goes once it has sat 14 days."""
        rest = self.file("evidence-x/b.json", 20)
        folder = rest.parent
        # The stopped run deleted a.json, which touched the folder.
        (folder / "a.json").write_text("x\n")
        (folder / "a.json").unlink()

        self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertFalse(rest.exists())
        self.assertTrue(folder.exists())
        age(folder, 20)
        self.f.run("hygiene", "--apply", expect=0, extra_env=self.env)
        self.assertFalse(folder.exists())


class ReconcileWorktreeTest(unittest.TestCase):
    def test_a_worktree_under_the_root_is_listed_as_worktree(self):
        """NEW. Criterion 7, the reconcile half: WORKTREE, not MISMATCH, and
        the conf stays as it was."""
        f = HygieneFixture()
        self.addCleanup(f.destroy)
        parent = f.checkout("a/proj", "owner/proj")
        f.commit(parent, "README", "seed\n", "seed")
        f.write_conf("a owner/proj\n")
        f.git(parent, "worktree", "add", "-q", "-b", "sd-1987-thing",
              str(f.root / "a" / "sd-1987-thing"))

        result = f.run("reconcile")

        self.assertIn("WORKTREE a/sd-1987-thing (of a/proj)", result.stdout)
        self.assertNotIn("MISMATCH", result.stdout)
        self.assertEqual(f.entries(), ["a owner/proj"])


class NightlyHygieneTest(unittest.TestCase):
    def fixture(self):
        f = HygieneFixture()
        self.addCleanup(f.destroy)
        return f

    def test_nightly_runs_hygiene_apply_after_sync_and_its_report_needs_attention(self):
        """NEW. Criterion 8, first half; sd:3454 reports it, and mails nothing.
        A listed line needs attention; the prune beside it is in the report
        but not in the attention lines (sd:4914)."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "gone-dir")
        shutil.rmtree(wt)
        f.git(repo, "switch", "-q", "-c", "local-only")
        f.commit(repo, "l.txt", "local\n", "local")
        f.git(repo, "switch", "-q", "main")

        result = f.run("nightly", expect=0)

        verbs = f.git_verbs()
        pulls = [i for i, v in enumerate(verbs) if "pull --ff-only" in v]
        prunes = [i for i, v in enumerate(verbs) if v.startswith("-C") and "worktree prune" in v]
        self.assertTrue(pulls, verbs)
        self.assertTrue(prunes, verbs)
        self.assertLess(pulls[0], prunes[0])
        self.assertNotIn(real(wt), f.worktree_paths(repo))
        found = findings(result)
        self.assertEqual(found[0], "hygiene report", result.stdout)
        self.assertTrue(found[1:] and all(f.startswith("hygiene: ") for f in found[1:]), found)
        self.assertIn(real(wt), result.stdout)
        self.assertIn("LOCAL    branch local-only ", result.stdout)
        self.assertTrue([x for x in found if "branches wait to land or go" in x], found)
        self.assertFalse([x for x in found if "pruned" in x], found)
        self.assertFalse(f.notify_log.exists(), f.notify_log.read_text() if f.notify_log.exists() else "")

    def test_nightly_logs_routine_actions_and_reports_nothing(self):
        """REGRESSION (sd:4914). Every night pruned remote-tracking refs and
        worktrees, landed branches and old lane files opened a report with
        nothing for the operator to do. hygiene --apply still does them and
        the log names each one; only a listed or a failed line needs
        attention."""
        f = self.fixture()
        repo = f.repo()
        f.git(repo, "push", "-q", "origin", "main:elsewhere")
        f.git(repo, "fetch", "-q", "origin")
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-D", "elsewhere")
        wt = f.add_worktree(repo, "gone-dir")
        shutil.rmtree(wt)
        f.git(repo, "branch", "landed")

        result = f.run("nightly", expect=0)

        self.assertEqual(attention(result), [])
        self.assertIn("pruned remote-tracking ref origin/elsewhere", result.stdout)
        self.assertIn(f"pruned worktree {real(wt)} (directory gone)", result.stdout)
        self.assertIn("deleted branch landed ", result.stdout)
        self.assertIn("hygiene : 4 done, 0 listed, 0 failed", result.stdout)

    def test_nightly_reports_a_failed_action(self):
        """REGRESSION (sd:4914). An action that failed still needs attention
        when the actions beside it do not."""
        f = self.fixture()
        repo = f.repo()
        wt = f.add_worktree(repo, "gone-dir")
        shutil.rmtree(wt)
        f.wrap_git("before", "*'worktree prune'*", "exit 1")

        result = f.run("nightly", expect=0)

        found = findings(result)
        self.assertEqual(found[0], "hygiene report", result.stdout)
        self.assertTrue([x for x in found if x.startswith("hygiene: ") and "FAILED worktree prune" in x], found)

    def test_nightly_bounds_each_remote_git_call_and_names_it(self):
        """sd:3536: one stuck SSH session held the fleet sweep; each remote
        git call now runs under st_step, which names it in the job log."""
        f = self.fixture()
        f.repo()

        result = f.run("nightly", expect=0)

        self.assertRegex(result.stderr, r"\[step [\d:]+\] git -C \S+/a/proj -c maintenance\.autoDetach=false -c gc\.autoDetach=false pull --ff-only \(bound 600s\)")
        self.assertRegex(result.stderr, r"\[step [\d:]+\] git -C \S+ submodule update --init --recursive \(bound 1800s\)")

    def test_the_reason_leaves_out_hygiene_notes(self):
        """sd:4182: the reason names the findings, so the same ones on two
        nights fold into one open report. A note prints but does not count,
        and its text moves (a fresh branch's age), so the reason leaves it
        out, with the header of a section that holds only notes. A new
        listed line changes the reason."""
        f = self.fixture()
        repo = f.repo()
        env = {"REPO_SYNC_HYGIENE_MIN_AGE": None}
        f.git(repo, "checkout", "-q", "-b", "wip")
        f.commit(repo, "wip", "x\n", "unpushed")
        f.git(repo, "checkout", "-q", "main")
        first = attention(f.run("nightly", expect=0, extra_env=env))
        f.git(repo, "branch", "fresh")
        other = f.repo("a/other")
        f.git(other, "branch", "fresh-too")
        noted = f.run("nightly", expect=0, extra_env=env)
        # In the other checkout: a second branch in `repo` joins its one
        # line (sd:15853).
        f.git(other, "checkout", "-q", "-b", "wip2")
        f.commit(other, "wip2", "y\n", "unpushed too")
        f.git(other, "checkout", "-q", "main")
        listed = attention(f.run("nightly", expect=0, extra_env=env))
        self.assertIn("note: kept branch fresh ", noted.stdout)
        self.assertIn("note: kept branch fresh-too ", noted.stdout)
        self.assertRegex(first[0], r"^repo-sync on \S+: hygiene report$")
        self.assertEqual(attention(noted), first)
        self.assertNotEqual(listed, first)
        # sd:4664: one line per hygiene finding, so the first night's set is a subset of the larger one (pack sd:4658).
        self.assertLess(set(first), set(listed))

    def test_a_checkout_further_behind_keeps_its_lines(self):
        """REGRESSION (sd:4664). A checkout that cannot fast-forward is the
        same finding when its upstream moves on: the count of commits behind
        stays in the report and out of the attention lines."""
        f = self.fixture()
        repo = f.repo()
        other = f.tmp / "other"
        f.git(f.tmp, "clone", "-q", "-b", "main", f.git(repo, "remote", "get-url", "origin"), str(other))
        f.commit(repo, "local", "local\n", "local commit")
        f.repo("a/good1")
        f.repo("a/good2")

        def night(n):
            f.commit(other, f"up{n}", "upstream\n", f"upstream {n}")
            f.git(other, "push", "-q", "origin", "main")
            result = f.run("nightly", expect=0)
            self.assertIn(f"checkout is {n} commit(s) behind", result.stdout)
            return attention(result)

        first = night(1)
        self.assertTrue([line for line in first if ": hygiene: " in line and "behind" in line], first)
        self.assertEqual(night(2), first)

    def test_nightly_names_waiting_branches_in_one_line_that_does_not_move(self):
        """A LOCAL or DONE branch line holds the branch and its commit, so
        each new commit or branch changed the report's reason and opened a
        new report: 30 in a week from one job (sd:15853). The attention
        line is one fixed line per checkout; the report lists the branches."""
        f = self.fixture()
        repo = f.repo()

        def night(branch):
            f.git(repo, "switch", "-q", "-c", branch)
            f.commit(repo, f"{branch}.txt", "local\n", f"work on {branch}")
            f.git(repo, "switch", "-q", "main")
            result = f.run("nightly", expect=0)
            self.assertIn(f"LOCAL    branch {branch} ", result.stdout)
            return attention(result)

        first = night("one")
        self.assertEqual(len([line for line in first if ": hygiene: " in line]), 1, first)
        self.assertIn("branches wait to land or go; the report lists them", first[-1])
        self.assertEqual(night("two"), first)

    def test_nightly_is_silent_when_hygiene_finds_nothing(self):
        """NEW. Criterion 8, second half: a clean fleet reports nothing."""
        f = self.fixture()
        f.repo()

        result = f.run("nightly", expect=0)

        self.assertEqual(attention(result), [])
        self.assertFalse(
            f.notify_log.exists(),
            f.notify_log.read_text() if f.notify_log.exists() else "",
        )


SD_SHIP_STUB = """#!/bin/sh
# Test stub for the pack's sd-ship: records its arguments, prints
# $SD_SHIP_DIR/<checkout name>.out when there is one, and exits with the
# number in <checkout name>.rc, else 0.
printf '%s\\n' "$*" >> "$SD_SHIP_DIR/calls"
name=$(basename "$2")
[ ! -e "$SD_SHIP_DIR/$name.out" ] || cat "$SD_SHIP_DIR/$name.out"
[ ! -e "$SD_SHIP_DIR/$name.rc" ] || exit "$(cat "$SD_SHIP_DIR/$name.rc")"
exit 0
"""


class LaneProofTest(unittest.TestCase):
    """NEW (sd:5701). A builder branch merged into a lane bundle that landed
    by squash is on the default branch by none of hygiene's three ways. The
    pack's `sd-ship lane prune --dry-run --json` proves it landed (pack
    sd:5700); hygiene takes that proof for a branch at exactly the tip
    listed, and the rest of its delete path stays."""

    def fixture(self):
        f = HygieneFixture()
        self.addCleanup(f.destroy)
        self.ship = f.tmp / "sd-ship-stub"
        self.ship.mkdir()
        (f.sd_pack / "bin" / "sd-ship").write_text(SD_SHIP_STUB)
        (f.sd_pack / "bin" / "sd-ship").chmod(0o755)
        self.env = {"SD_SHIP_DIR": str(self.ship)}
        return f

    def bundled(self, f, repo, name="builder-a"):
        """A pushed builder branch whose commit landed only inside a bundle
        squash with another change, then was edited on main, so no rule of
        hygiene's own proves it."""
        f.git(repo, "switch", "-q", "-c", name)
        tip = f.commit(repo, f"{name}.txt", "builder\n", "builder work")
        f.git(repo, "push", "-q", "-u", "origin", name)
        f.git(repo, "switch", "-q", "main")
        (repo / f"{name}.txt").write_text("builder\n")
        (repo / "bundle.txt").write_text("bundle\n")
        f.git(repo, "add", f"{name}.txt", "bundle.txt")
        f.git(repo, "commit", "-q", "-m", "bundle squash")
        # A later edit of the same file makes merging the branch conflict,
        # so the path probe (sd:9241) proves nothing either.
        f.commit(repo, f"{name}.txt", "builder, edited later\n", "later edit")
        f.git(repo, "push", "-q", "origin", "main")
        return tip

    def answer(self, repo, rows=None, raw=None, rc=None):
        """What the stub prints for `repo`: a dry run listing `rows`
        (branch, tip), or the text `raw`; and its exit code."""
        if raw is None:
            raw = json.dumps({"ok": True, "dry_run": True, "deleted": [], "kept": [],
                              "landed": [{"branch": b, "tip": t} for b, t in rows or []]})
        name = pathlib.Path(repo).name
        (self.ship / f"{name}.out").write_text(raw)
        if rc is not None:
            (self.ship / f"{name}.rc").write_text(str(rc))

    def asked(self):
        """Each stub call as (checkout name, the arguments after -C <dir>)."""
        path = self.ship / "calls"
        lines = path.read_text().splitlines() if path.exists() else []
        return [(pathlib.Path(l.split()[1]).name, " ".join(l.split()[2:])) for l in lines]

    def test_a_branch_the_lane_lists_at_its_tip_is_deleted(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        self.answer(repo, [("builder-a", tip)])

        result = f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual("", f.branch_sha(repo, "builder-a"))
        self.assertIn(f"deleted branch builder-a {tip} (landed by a merged lane head;",
                      result.stdout)
        self.assertEqual([("proj", "lane prune --dry-run --json")], self.asked())

    def test_a_branch_the_lane_lists_at_another_tip_is_kept(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        self.answer(repo, [("builder-a", f.git(repo, "rev-parse", "main"))])

        f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual(tip, f.branch_sha(repo, "builder-a"))

    def test_an_answer_that_proves_nothing_deletes_only_by_todays_rule(self):
        """A failed, garbled or older-pack answer adds a note, proves no
        branch, and fails no run; a branch landed by hygiene's own rule
        still goes."""
        cases = {
            "older pack": ("usage: sd-ship lane: invalid choice: 'prune'\n", 2),
            "refused": (json.dumps({"ok": False, "error": "hub down"}), 3),
            "garbage": ("not json at all\n", 0),
            "ok false": (json.dumps({"ok": False, "dry_run": True, "landed": []}), 0),
            "not a dry run": None,
            "short tip": None,
        }
        for case, answer in cases.items():
            with self.subTest(case=case):
                f = self.fixture()
                repo = f.repo()
                tip = self.bundled(f, repo)
                f.git(repo, "branch", "ff-landed")
                if answer:
                    self.answer(repo, raw=answer[0], rc=answer[1])
                else:
                    row = {"branch": "builder-a",
                           "tip": tip if case == "not a dry run" else tip[:12]}
                    self.answer(repo, raw=json.dumps({
                        "ok": True, "dry_run": case != "not a dry run", "landed": [row]}))

                result = f.run("hygiene", "--apply", expect=0, extra_env=self.env)

                self.assertEqual(tip, f.branch_sha(repo, "builder-a"))
                self.assertEqual("", f.branch_sha(repo, "ff-landed"))
                self.assertIn("note: no lane proof", result.stdout)

    def test_a_missing_sd_ship_is_silent(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        (f.sd_pack / "bin" / "sd-ship").unlink()

        result = f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual(tip, f.branch_sha(repo, "builder-a"))
        self.assertNotIn("lane proof", result.stdout)

    def test_report_mode_lists_it_and_deletes_nothing(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        self.answer(repo, [("builder-a", tip)])

        result = f.run("hygiene", expect=1, extra_env=self.env)

        self.assertEqual(tip, f.branch_sha(repo, "builder-a"))
        self.assertIn(f"would delete branch builder-a {tip} (landed by a merged lane head)",
                      result.stdout)

    def test_a_listed_branch_in_a_dirty_worktree_is_kept(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        wt = f.tmp / "wt" / "builder-a"
        wt.parent.mkdir(parents=True)
        f.git(repo, "worktree", "add", "-q", str(wt), "builder-a")
        (wt / "scratch.txt").write_text("unsaved\n")
        self.answer(repo, [("builder-a", tip)])

        result = f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual(tip, f.branch_sha(repo, "builder-a"))
        self.assertTrue((wt / "scratch.txt").exists())
        self.assertIn("KEEP     branch builder-a", result.stdout)

    def test_a_stale_default_ref_deletes_no_listed_branch_and_asks_nothing(self):
        f = self.fixture()
        repo = f.repo()
        tip = self.bundled(f, repo)
        self.answer(repo, [("builder-a", tip)])
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "update-ref", "refs/heads/main", f.git(repo, "rev-parse", "main~1"))

        f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual(tip, f.branch_sha(repo, "builder-a"))
        self.assertEqual([], self.asked())

    def test_each_repo_is_asked_once_and_reads_only_its_own_answer(self):
        f = self.fixture()
        first = f.repo("a/proj")
        second = f.repo("b/other")
        tips = {first: self.bundled(f, first), second: self.bundled(f, second)}
        f.git(first, "branch", "builder-b", "builder-a")
        self.answer(first, [])
        self.answer(second, [("builder-a", tips[second])])

        f.run("hygiene", "--apply", expect=0, extra_env=self.env)

        self.assertEqual(tips[first], f.branch_sha(first, "builder-a"))
        self.assertEqual(tips[first], f.branch_sha(first, "builder-b"))
        self.assertEqual("", f.branch_sha(second, "builder-a"))
        self.assertEqual([("proj", "lane prune --dry-run --json"),
                          ("other", "lane prune --dry-run --json")], self.asked())


if __name__ == "__main__":
    unittest.main()
