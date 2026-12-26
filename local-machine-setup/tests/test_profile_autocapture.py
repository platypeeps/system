"""Regression tests for profile-autocapture.sh.

The job records additive roster changes with nobody watching. When the
config folder is a git checkout it commits the roster files capture added
to, and only those, and pushes nothing (sd:13556).

The fixture is a throwaway config folder (standing in for
$SYSTEM_TOOLS_CONFIG) and a tools folder holding the job beside a stub
`machine-setup.sh`. The stub appends one roster line and exits with
STUB_RC, which is all this job depends on: these are tests of what the job
does with capture's result, not of capture. `MovedCronJob` alone runs the
real capture, as the job and capture must agree on what may leave a roster.

Each case says which kind it is. REGRESSION means it fails against a script
without the guard it names. PIN means it records a deliberate decision that
could be undone by accident.
"""

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import fixture_config, test_appstore_cron

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = os.environ.get(
    "PROFILE_AUTOCAPTURE_TEST_SCRIPT", str(FOLDER / "profile-autocapture.sh")
)

SCOPE = "machine-setup/profiles"
ROSTER = f"{SCOPE}/personal.cron"

# An additive capture reduced to what this job reads: the arguments it was
# given, one roster line written and recorded in MACHINE_SETUP_CAPTURE_LOG as
# write_manifest records it, and an exit code. STUB_NOTE and STUB_TOUCH stand
# in for the operator saving a file while capture runs: a new note, or a
# line added to the roster capture has just written.
STUB_MACHINE_SETUP = """#!/bin/sh
set -eu
P="$SYSTEM_TOOLS_CONFIG/machine-setup/profiles"
record() {
  [ -z "${MACHINE_SETUP_CAPTURE_LOG:-}" ] \\
    || printf '%s\\t%s\\n' "$(git hash-object --no-filters -- "$1")" "$1" >> "$MACHINE_SETUP_CAPTURE_LOG"
}
printf '%s\\n' "$*" > "$SYSTEM_TOOLS_CONFIG/stub-args"
echo "captured-entry" >> "$P/personal.cron"
record "$P/personal.cron"
[ -z "${STUB_NOTE:-}" ] || echo "operator note" > "$P/operator-note.md"
[ -z "${STUB_TOUCH:-}" ] || echo "operator-line" >> "$P/personal.cron"
[ -z "${STUB_OUT:-}" ] || printf '%s\n' "$STUB_OUT"
exit "${STUB_RC:-0}"
"""

# What capture prints for a held removal, as machine-setup.sh words it.
HELD_CRON = """    HELD    personal.cron — 1 entry(s) would be removed:
              - nightly-x
              not written. Re-run without --additive to accept, or"""
HELD_CASK = """    HELD    personal.cask — 1 entry(s) would be removed:
              - some-cask
              not written. Re-run without --additive to accept, or"""
HELD_TWO = """    HELD    personal.cask — 2 entry(s) would be removed:
              - some-cask
              - other-cask
              not written. Re-run without --additive to accept, or"""


def poisoned_profiles(case):
    """A second profile folder, committed in its own checkout, exported as
    MACHINE_SETUP_PROFILE_DIR; returns a check that nothing touched it."""
    folder = pathlib.Path(tempfile.mkdtemp(prefix="profile-autocapture-poison-"))
    case.addCleanup(shutil.rmtree, folder, ignore_errors=True)
    (folder / "personal.cron").write_text("operator-job\n")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "-A")
    git(folder, "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
        "commit", "-qm", "seed")
    head = git(folder, "rev-parse", "HEAD")
    patch = mock.patch.dict(os.environ, {"MACHINE_SETUP_PROFILE_DIR": str(folder)})
    patch.start()
    case.addCleanup(patch.stop)

    def untouched():
        case.assertEqual(git(folder, "rev-parse", "HEAD"), head)
        case.assertEqual(git(folder, "status", "--porcelain", "--ignored"), "")
    return untouched


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
        env=fixture_config.git_env(), stdin=subprocess.DEVNULL,
    ).stdout


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="profile-autocapture-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.config = pathlib.Path(self.tmp) / "config"
        (self.config / SCOPE).mkdir(parents=True)
        (self.config / ROSTER).write_text("seed-entry\n")

        # The job lives one level below the tools root, exactly as
        # local-machine-setup/profile-autocapture.sh does, and finds
        # machine-setup.sh beside itself.
        tool_dir = pathlib.Path(self.tmp) / "tools" / "local-machine-setup"
        tool_dir.mkdir(parents=True)
        self.script = tool_dir / "profile-autocapture.sh"
        shutil.copy(SCRIPT, self.script)
        shutil.copy(FOLDER / "profile_commit.py", tool_dir / "profile_commit.py")
        self.script.chmod(0o755)
        stub = tool_dir / "machine-setup.sh"
        stub.write_text(STUB_MACHINE_SETUP)
        stub.chmod(0o755)
        (tool_dir.parent / "lib").mkdir()
        shutil.copy(FOLDER.parent / "lib" / "bounded.sh", tool_dir.parent / "lib" / "bounded.sh")

    def run_job(self, *args, env=None):
        return subprocess.run(
            ["sh", str(self.script), *args],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            env={**fixture_config.git_env(), "SYSTEM_TOOLS_CONFIG": str(self.config),
                 "MACHINE_SETUP_STATE": str(pathlib.Path(self.tmp) / "state"),
                 # Empty reads as unset: never the caller's own profiles.
                 "MACHINE_SETUP_PROFILE_DIR": "",
                 **(env or {})},
        )

    def roster(self):
        return (self.config / ROSTER).read_text()


class Capture(Fixture):
    def test_runs_an_additive_applied_capture(self):
        """PIN: additive is what makes an unattended write safe.

        A mirror capture would write a removal away; the job must never ask
        for one.
        """
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.config / "stub-args").read_text().split(),
                         ["capture", "--apply", "--additive"])
        self.assertEqual(self.roster(), "seed-entry\ncaptured-entry\n")

    def test_a_held_removal_is_an_attention_line_not_a_failure(self):
        """REGRESSION: each new held removal failed the nightly (sd:13949).

        A held removal loses nothing: the roster keeps the entry. So it is a
        finding: one SD_REPORT_ATTENTION line per held manifest, naming the
        host, the manifest and the entries, and exit 0. The same held set
        prints the same line each night, which the report ingest folds into
        one open report; a changed set prints a new line, a new report.
        """
        held = {"STUB_RC": "3", "STUB_OUT": HELD_CRON}
        host = subprocess.run(["hostname", "-s"], capture_output=True,
                              text=True, check=True).stdout.strip()
        for _ in range(2):
            result = self.run_job(env=held)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            lines = [l for l in result.stdout.splitlines()
                     if l.startswith("SD_REPORT_ATTENTION:")]
            self.assertEqual(lines, [
                f"SD_REPORT_ATTENTION: held removal on {host}: "
                "personal.cron: nightly-x"])
        both = {"STUB_RC": "3", "STUB_OUT": HELD_CRON + "\n" + HELD_TWO}
        result = self.run_job(env=both)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            [l for l in result.stdout.splitlines() if "SD_REPORT_ATTENTION" in l], [
                f"SD_REPORT_ATTENTION: held removal on {host}: "
                "personal.cron: nightly-x",
                f"SD_REPORT_ATTENTION: held removal on {host}: "
                "personal.cask: some-cask, other-cask"])

    def test_a_refused_manifest_is_an_attention_line(self):
        """PIN: a REFUSED manifest is held too; its own words are the line."""
        out = ("    REFUSED personal.mas — capture found no entries where it "
               "lists 6; not written")
        result = self.run_job(env={"STUB_RC": "3", "STUB_OUT": out})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SD_REPORT_ATTENTION: held removal on ", result.stdout)
        self.assertIn(": personal.mas: capture found no entries where it "
                      "lists 6; not written", result.stdout)

    def test_a_held_exit_that_names_nothing_still_fails(self):
        """PIN: an unknown is not a finding (sd:6307): a held exit whose
        output names no held manifest exits 3 every night."""
        bare = {"STUB_RC": "3"}
        for _ in range(2):
            result = self.run_job(env=bare)
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
            self.assertNotIn("capture failed", result.stderr)

    def test_a_failing_capture_propagates(self):
        """REGRESSION: a failure must not read as success on a quiet night."""
        result = self.run_job(env={"STUB_RC": "9"})
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("capture failed (rc=9)", result.stderr)

    def test_a_missing_profile_directory_is_named(self):
        """PIN: no config means nothing to capture, said once with the path."""
        missing = os.path.join(self.tmp, "no-config")
        result = self.run_job(env={"SYSTEM_TOOLS_CONFIG": missing})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"no profile directory at {missing}/machine-setup/profiles",
                      result.stderr)


class Arguments(Fixture):
    def test_an_unknown_argument_is_refused_and_captures_nothing(self):
        """REGRESSION: a mistyped `--help` ran a real capture (sd:3546)."""
        result = self.run_job("--hlep")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("usage: profile-autocapture.sh", result.stderr)
        self.assertFalse((self.config / "stub-args").exists(), "the job ran a capture")
        self.assertEqual(self.roster(), "seed-entry\n")

    def test_help_prints_usage_and_captures_nothing(self):
        """PIN: convention 1, help exits 0."""
        result = self.run_job("help")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("usage: profile-autocapture.sh", result.stdout)
        self.assertFalse((self.config / "stub-args").exists(), "the job ran a capture")


class Commit(Fixture):
    """The job commits the rosters capture added to, and nothing else (sd:13556)."""

    def setUp(self):
        super().setUp()
        self.bare = os.path.join(self.tmp, "origin.git")
        env = fixture_config.git_env()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.bare], check=True, env=env)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.config)], check=True, env=env)
        git(self.config, "config", "user.name", "fixture")
        git(self.config, "config", "user.email", "fixture@localhost")
        (self.config / SCOPE / "work.cask").write_text("one\n")
        git(self.config, "add", "-A")
        git(self.config, "commit", "-qm", "seed")
        git(self.config, "remote", "add", "origin", self.bare)
        git(self.config, "push", "-q", "-u", "origin", "main")
        self.head = git(self.config, "rev-parse", "HEAD").strip()

    def committed(self):
        return git(self.config, "diff", "--name-only", self.head, "HEAD").split()

    def test_an_added_entry_is_committed_and_not_pushed(self):
        """REGRESSION: the job left every roster edit uncommitted (sd:13556)."""
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [ROSTER])
        self.assertEqual(git(self.config, "status", "--porcelain", "--", SCOPE), "")
        self.assertEqual(git(self.bare, "rev-parse", "main").strip(), self.head)

    def test_an_exported_profile_folder_is_not_used(self):
        """REGRESSION: the job read the caller's MACHINE_SETUP_PROFILE_DIR,
        so a case could update and commit the operator's checkout."""
        untouched = poisoned_profiles(self)
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [ROSTER])
        untouched()

    def test_a_held_removal_still_commits_the_additions(self):
        """PIN: a held removal keeps the entries it did add."""
        result = self.run_job(env={"STUB_RC": "3", "STUB_OUT": HELD_CASK})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [ROSTER])

    def test_pre_staged_changes_skip_the_commit(self):
        """PIN: a person's staged work is never committed by the job."""
        (self.config / "shared.env").write_text("X=1\n")
        git(self.config, "add", "shared.env")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("already staged", result.stdout)
        self.assertEqual(git(self.config, "rev-parse", "HEAD").strip(), self.head)
        self.assertEqual(git(self.config, "diff", "--cached", "--name-only").split(), ["shared.env"])

    def test_an_edit_made_before_capture_is_left_alone(self):
        """PIN: only files capture changed this run are committed."""
        (self.config / SCOPE / "work.cask").write_text("hand-edit\n")
        (self.config / "shared.env").write_text("X=1\n")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [ROSTER])
        self.assertIn(f"{SCOPE}/work.cask was edited before capture", result.stdout)
        self.assertIn("work.cask", git(self.config, "status", "--porcelain"))

    def test_a_lost_entry_is_not_committed(self):
        """PIN: a file that lost an entry HEAD had is not committed; the
        job puts HEAD's copy back, so the next capture holds the removal."""
        stub = self.script.parent / "machine-setup.sh"
        original = stub.read_text()
        stub.write_text(STUB_MACHINE_SETUP.replace(
            'echo "captured-entry" >>', 'echo "captured-entry" >'))
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [])
        self.assertIn("would remove 1 entry(s)", result.stdout)
        stub.write_text(original)
        self.assert_next_run_commits()

    def test_a_declared_name_counts_only_for_its_roster_and_once_committed(self):
        """REGRESSION (sd:15939): capture wrote a roster less a job another
        list declares, and this check refused it. The same name logged for
        another roster, or declared in a file no commit holds, is no
        evidence: that commit is still refused."""
        for name in ("tracked", "untracked"):
            (self.config / name).write_text("seed-entry\n")
        git(self.config, "add", "tracked")
        git(self.config, "commit", "-qm", "declare")
        self.head = git(self.config, "rev-parse", "HEAD").strip()
        stub = self.script.parent / "machine-setup.sh"
        for source, roster, commits in (("tracked", "work.cask", []),
                                        ("untracked", "personal.cron", []),
                                        ("tracked", "personal.cron", [ROSTER])):
            log = (f"printf '=seed-entry\\t%s\\t%s\\n' \"$SYSTEM_TOOLS_CONFIG/{source}\""
                   f" \"$P/{roster}\" >> \"$MACHINE_SETUP_CAPTURE_LOG\"\nexit ")
            stub.write_text(STUB_MACHINE_SETUP.replace(
                'echo "captured-entry" >>', 'echo "captured-entry" >').replace("exit ", log))
            with self.subTest(source=source, roster=roster):
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.committed(), commits, result.stdout)

    def test_a_removal_is_committed_only_when_the_committed_file_names_the_job(self):
        """REGRESSION (lane review): the commit check compared the declaring
        file with HEAD and never asked whether it names the job, so a stale
        declaration let the removal through. For each committed content,
        working content and recorded declaration: the removal is committed
        only when HEAD's copy names the job and is the copy on disk, and
        `lost`, which capture asks, gives the same answer."""
        rosters = (None, "seed-entry\n", "x\n  seed-entry  # why\n", "other\n", "# seed-entry\n", "!seed-entry\n")
        files = (None, "one\n", "two\n")
        table = [("list.cron", held, disk, recorded) for held in rosters for disk in rosters
                 for recorded in (True, False)]
        table += [(name, held, disk, True) for name in ("seed-entry.job", "other.job")
                  for held in files for disk in files]
        base = self.head
        tool = str(self.script.parent / "profile_commit.py")
        before, log, body = (pathlib.Path(self.tmp) / name for name in ("before", "log", "body"))
        before.write_text("")
        body.write_text("captured-entry\n")
        proved = 0
        for name, held, disk, recorded in table:
            with self.subTest(file=name, held=held, disk=disk, recorded=recorded):
                git(self.config, "reset", "-q", "--hard", base)
                git(self.config, "clean", "-qfd")
                source, roster = self.config / name, self.config / ROSTER
                if held is not None:
                    source.write_text(held)
                    git(self.config, "add", "-A")
                    git(self.config, "commit", "-qm", "declare")
                self.head = git(self.config, "rev-parse", "HEAD").strip()
                source.unlink(missing_ok=True)
                if disk is not None:
                    source.write_text(disk)
                declared = pathlib.Path(self.tmp) / "declared"
                declared.write_text(f"seed-entry\t{source}\n" if recorded else "")
                asked = subprocess.run([sys.executable, tool, "lost", str(roster), str(body), str(declared)],
                                       capture_output=True, text=True, env=fixture_config.git_env())
                self.assertEqual(asked.returncode, 0, asked.stderr)
                roster.write_text("captured-entry\n")
                digest = git(self.config, "hash-object", "--no-filters", "--", ROSTER).strip()
                log.write_text(f"{digest}\t{roster}\n"
                               + (f"=seed-entry\t{source}\t{roster}\n" if recorded else ""))
                result = subprocess.run(
                    [sys.executable, tool, "commit", str(self.config / SCOPE), str(before), str(log)],
                    capture_output=True, text=True, env=fixture_config.git_env())
                self.assertEqual(result.returncode, 0, result.stderr)
                names = held is not None and (
                    name == "seed-entry.job" or (name == "list.cron" and held in rosters[1:3]))
                want = recorded and names and held == disk
                proved += want
                self.assertEqual(self.committed(), [ROSTER] if want else [], result.stdout)
                self.assertEqual(asked.stdout == "", want, asked.stdout)
                if not want:
                    self.assertIn("would remove 1 entry(s): seed-entry", result.stdout)
                    self.assertEqual(self.roster(), "seed-entry\n")
                    if recorded:
                        self.assertIn(f"declared in {source}, wh", result.stdout)
        self.assertEqual(proved, 4)

    def assert_next_run_commits(self):
        """The second run of a pair: the first left nothing it wrote behind,
        so a clean run commits the roster and leaves the folder clean."""
        self.assertEqual(self.roster(), "seed-entry\n", "the job's write was left behind")
        self.assertEqual(git(self.config, "status", "--porcelain", "--", SCOPE), "")
        again = self.run_job()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("edited before capture", again.stdout)
        self.assertEqual(self.committed(), [ROSTER])
        self.assertEqual(git(self.config, "status", "--porcelain", "--", SCOPE), "")

    def test_a_run_after_pre_staged_changes_commits(self):
        """REGRESSION: a run that skipped the commit for staged changes left
        its roster write behind; every later run read it as a person's edit
        and never committed the roster again."""
        (self.config / "shared.env").write_text("X=1\n")
        git(self.config, "add", "shared.env")
        first = self.run_job()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        git(self.config, "reset", "-q")
        self.assert_next_run_commits()

    def test_a_run_after_an_open_merge_commits(self):
        """REGRESSION: the same for a run that found a merge open."""
        merge_head = self.config / ".git" / "MERGE_HEAD"
        merge_head.write_text(self.head + "\n")
        first = self.run_job()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("a merge is open", first.stdout)
        merge_head.unlink()
        self.assert_next_run_commits()

    def test_a_run_after_a_failed_commit_commits(self):
        """REGRESSION: the same for a run whose commit a hook refused."""
        hook = self.config / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        first = self.run_job()
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        hook.unlink()
        self.assert_next_run_commits()

    def test_an_undo_removes_a_new_roster_and_keeps_a_persons_edit(self):
        """PIN: the undo takes back only what capture wrote this run: a new
        roster file goes, a person's earlier edit and new file stay."""
        stub = self.script.parent / "machine-setup.sh"
        stub.write_text(STUB_MACHINE_SETUP.replace(
            "exit ", 'echo "new" > "$P/new.brew"\nrecord "$P/new.brew"\nexit '))
        (self.config / SCOPE / "work.cask").write_text("hand-edit\n")
        (self.config / SCOPE / "mine.mas").write_text("person\n")
        hook = self.config / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        first = self.run_job()
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertFalse((self.config / SCOPE / "new.brew").exists())
        self.assertEqual(self.roster(), "seed-entry\n")
        self.assertEqual((self.config / SCOPE / "work.cask").read_text(), "hand-edit\n")
        self.assertEqual((self.config / SCOPE / "mine.mas").read_text(), "person\n")
        hook.unlink()
        again = self.run_job()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(sorted(self.committed()), [f"{SCOPE}/new.brew", ROSTER])

    def assert_note_kept(self, result):
        """The operator's note, saved while capture ran, is theirs: still on
        disk, untracked and in no commit."""
        note = self.config / SCOPE / "operator-note.md"
        self.assertTrue(note.exists(), "the job deleted the operator's file\n"
                        + result.stdout + result.stderr)
        self.assertEqual(note.read_text(), "operator note\n")
        self.assertNotIn(f"{SCOPE}/operator-note.md", self.committed())
        self.assertIn(f"?? {SCOPE}/operator-note.md",
                      git(self.config, "status", "--porcelain", "--untracked-files=all"))

    def test_a_file_saved_during_capture_survives_a_staged_index(self):
        """REGRESSION (data loss): with changes staged, the undo deleted a
        file the operator saved while capture ran, as if capture wrote it."""
        (self.config / "shared.env").write_text("X=1\n")
        git(self.config, "add", "shared.env")
        result = self.run_job(env={"STUB_NOTE": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_note_kept(result)
        self.assertEqual(self.roster(), "seed-entry\n")

    def test_a_file_saved_during_capture_survives_a_failed_capture(self):
        """REGRESSION (data loss): the failed-capture undo deleted it too."""
        result = self.run_job(env={"STUB_NOTE": "1", "STUB_RC": "9"})
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assert_note_kept(result)
        self.assertEqual(self.roster(), "seed-entry\n")

    def test_a_file_saved_during_capture_is_not_committed(self):
        """REGRESSION: with a clean index the job committed it."""
        result = self.run_job(env={"STUB_NOTE": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_note_kept(result)
        self.assertEqual(self.committed(), [ROSTER])

    def test_a_roster_edited_after_capture_wrote_it_is_left_alone(self):
        """REGRESSION: a line the operator added to a roster after capture
        wrote it was committed with a clean index, and undone with a staged
        one. A file that no longer holds what capture wrote is theirs."""
        edited = "seed-entry\ncaptured-entry\noperator-line\n"
        result = self.run_job(env={"STUB_TOUCH": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [])
        self.assertEqual(self.roster(), edited)
        git(self.config, "checkout", "-q", "--", ROSTER)
        (self.config / "shared.env").write_text("X=1\n")
        git(self.config, "add", "shared.env")
        result = self.run_job(env={"STUB_TOUCH": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.roster(), edited)

    def test_a_run_after_a_failed_capture_commits(self):
        """REGRESSION: the same for a capture that wrote, then failed."""
        first = self.run_job(env={"STUB_RC": "9"})
        self.assertEqual(first.returncode, 9, first.stdout + first.stderr)
        self.assert_next_run_commits()

    def test_a_run_after_an_unreadable_edit_list_commits(self):
        """REGRESSION: the same for a run that could not list prior edits:
        it captures nothing, as it could not tell its writes apart."""
        real = shutil.which("git")
        shim = pathlib.Path(self.tmp) / "shim"
        shim.mkdir()
        (shim / "git").write_text(f"""#!/bin/sh
case " $* " in *" status "*) exit 1 ;; esac
exec "{real}" "$@"
""")
        (shim / "git").chmod(0o755)
        first = self.run_job(env={"PATH": f"{shim}:{os.environ['PATH']}"})
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertIn("cannot list prior edits", first.stderr)
        self.assertFalse((self.config / "stub-args").exists(), "the job ran a capture")
        self.assert_next_run_commits()

    def test_a_new_comment_layout_with_the_same_entries_commits(self):
        """PIN: entries compare as capture compares them, not line by line."""
        stub = self.script.parent / "machine-setup.sh"
        stub.write_text(STUB_MACHINE_SETUP.replace(
            'echo "captured-entry" >>',
            'printf "# header\\ncaptured-entry\\n  seed-entry  # kept\\n" >'))
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.committed(), [ROSTER])

    def assert_staged_deletion_kept(self, staged):
        """Two runs leave the person's staged index as it was, and take back
        the roster capture wrote at the deleted name, so no untracked copy
        stays behind for later runs to skip."""
        for _ in range(2):
            result = self.run_job()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(git(self.config, "rev-parse", "HEAD").strip(), self.head)
            self.assertEqual(
                git(self.config, "diff", "--cached", "--no-renames", "--name-status").splitlines(),
                staged)
            self.assertFalse((self.config / ROSTER).exists(),
                             "capture's copy at the deleted name stayed\n" + result.stdout)
            self.assertNotIn("??", git(self.config, "status", "--porcelain", "--untracked-files=all", "--", SCOPE))

    def test_a_staged_rename_survives_a_capture_that_recreates_its_source(self):
        """REGRESSION: a person staged a roster rename; capture wrote the
        old name again, and the undo unstaged the rename's deletion, so the
        rename became an add; then the copy stayed untracked (sd:13898)."""
        renamed = f"{SCOPE}/renamed.cron"
        git(self.config, "mv", ROSTER, renamed)
        self.assert_staged_deletion_kept([f"D\t{ROSTER}", f"A\t{renamed}"])

    def test_a_staged_deletion_survives_a_capture_that_recreates_it(self):
        """REGRESSION: the same for a roster the person staged with git rm."""
        git(self.config, "rm", "-q", ROSTER)
        self.assert_staged_deletion_kept([f"D\t{ROSTER}"])

    def test_a_failed_capture_undo_keeps_a_staged_rename(self):
        """REGRESSION: the failed-capture undo took the same path."""
        renamed = f"{SCOPE}/renamed.cron"
        git(self.config, "mv", ROSTER, renamed)
        result = self.run_job(env={"STUB_RC": "9"})
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertEqual(
            git(self.config, "diff", "--cached", "--no-renames", "--name-status").splitlines(),
            [f"D\t{ROSTER}", f"A\t{renamed}"])
        self.assertFalse((self.config / ROSTER).exists())

    def test_a_persons_file_at_a_staged_deletion_is_left_alone(self):
        """PIN: a file the person put back at the deleted name before the
        run is theirs; the job neither removes nor stages it."""
        git(self.config, "rm", "-q", ROSTER)
        (self.config / ROSTER).write_text("person\n")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"{ROSTER} was edited before capture", result.stdout)
        self.assertTrue((self.config / ROSTER).exists())
        self.assertEqual(
            git(self.config, "diff", "--cached", "--name-status").splitlines(), [f"D\t{ROSTER}"])

    def test_a_stale_index_lock_exits_1_before_capture(self):
        """REGRESSION: with a stale index.lock the undo cannot run, so the
        job must refuse before capture writes anything (sd:13898)."""
        (self.config / ".git" / "index.lock").write_text("")
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("index.lock", result.stderr)
        self.assertFalse((self.config / "stub-args").exists(), "the job ran a capture")
        self.assertEqual(self.roster(), "seed-entry\n")

    def test_a_failed_commit_exits_1_and_unstages(self):
        """REGRESSION: a failed commit must alert and leave the index clean."""
        hook = self.config / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot commit the rosters", result.stderr)
        self.assertNotIn("capture failed", result.stderr)
        self.assertEqual(git(self.config, "diff", "--cached", "--name-only"), "")
        self.assertEqual(git(self.config, "rev-parse", "HEAD").strip(), self.head)


class FastForward(Fixture):
    """The job fast-forwards the config checkout before it captures.

    capture --apply refuses a checkout behind its upstream; on 2026-11-28
    one commit from another machine failed the night that way (sd:11058).
    """

    def setUp(self):
        super().setUp()
        self.bare = os.path.join(self.tmp, "origin.git")
        env = fixture_config.git_env()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.bare], check=True, env=env)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.config)], check=True, env=env)
        git(self.config, "add", "-A")
        git(self.config, "commit", "-qm", "seed")
        git(self.config, "remote", "add", "origin", self.bare)
        git(self.config, "push", "-q", "-u", "origin", "main")
        # Another machine pushes one commit the checkout lacks.
        other = os.path.join(self.tmp, "other")
        subprocess.run(["git", "clone", "-q", self.bare, other], check=True, env=env,
                       capture_output=True)
        pathlib.Path(other, "shared.env").write_text("SYSTEM_TOOLS_LABEL_PREFIX=example\n")
        git(other, "add", "-A")
        git(other, "commit", "-qm", "from another machine")
        git(other, "push", "-q")
        self.upstream = git(self.bare, "rev-parse", "main").strip()

    def run_isolated(self):
        return self.run_job(env=fixture_config.GIT_ISOLATION)

    def head_before_commit(self):
        """HEAD as the update left it, below the job's own roster commit (sd:13556)."""
        subject = git(self.config, "log", "-1", "--format=%s").strip()
        ref = "HEAD^" if subject == "profile-autocapture: record additive roster changes" else "HEAD"
        return git(self.config, "rev-parse", ref).strip()

    def test_a_checkout_behind_its_upstream_is_fast_forwarded_first(self):
        """REGRESSION (sd:11058): the job ran capture on the stale checkout."""
        result = self.run_isolated()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head_before_commit(), self.upstream,
                         result.stdout + result.stderr)
        self.assertIn("captured-entry", self.roster())
        self.assertEqual(git(self.bare, "rev-parse", "main").strip(), self.upstream)

    def commit_local(self, name, text):
        (self.config / name).write_text(text)
        git(self.config, "add", "-A")
        git(self.config, "commit", "-qm", "local")
        return git(self.config, "rev-parse", "HEAD").strip()

    def test_a_diverged_checkout_merges_its_upstream_first(self):
        """REGRESSION (sd:11552): a local unpushed commit plus one from
        another machine failed the night on 12-01 and 12-02: capture
        refused the checkout as behind. The job merges the upstream in."""
        local = self.commit_local("local-only", "x\n")
        result = self.run_isolated()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for want in (local, self.upstream):
            self.assertEqual(subprocess.run(
                ["git", "merge-base", "--is-ancestor", want, "HEAD"], cwd=self.config,
                env=fixture_config.git_env()).returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.config / "local-only").read_text(), "x\n")
        self.assertEqual(git(self.bare, "rev-parse", "main").strip(), self.upstream,
                         "the job pushed")
        self.assertTrue((self.config / "stub-args").exists(), "capture did not run")

    def test_a_conflicting_merge_is_not_started(self):
        """PIN: a merge that would conflict leaves HEAD and the tree as found."""
        head = self.commit_local("shared.env", "local line\n")
        result = self.run_isolated()
        self.assertEqual(self.head_before_commit(), head)
        self.assertFalse((self.config / ".git" / "MERGE_HEAD").exists())
        self.assertEqual((self.config / "shared.env").read_text(), "local line\n")
        self.assertIn("could not bring", result.stderr)
        self.assertTrue((self.config / "stub-args").exists(), "capture did not run")

    def ignore_local(self, name, text):
        with open(self.config / ".git" / "info" / "exclude", "a") as fh:
            fh.write(name + "\n")
        (self.config / name).write_text(text)

    def test_an_ignored_local_file_survives_a_fast_forward(self):
        """REGRESSION (sd:11552): git overwrites an ignored file the
        upstream adds; a local roster kept ignored was lost that way."""
        self.ignore_local("shared.env", "ignored local\n")
        result = self.run_isolated()
        self.assertEqual((self.config / "shared.env").read_text(), "ignored local\n")
        self.assertIn("could not bring", result.stderr)
        self.assertTrue((self.config / "stub-args").exists(), "capture did not run")

    def test_an_ignored_local_file_survives_a_merge(self):
        """REGRESSION (sd:11552): the same, on the diverged merge path."""
        head = self.commit_local("local-only", "x\n")
        self.ignore_local("shared.env", "ignored local\n")
        result = self.run_isolated()
        self.assertEqual((self.config / "shared.env").read_text(), "ignored local\n")
        self.assertEqual(self.head_before_commit(), head)
        self.assertIn("could not bring", result.stderr)

    def test_an_unrelated_ignored_file_does_not_block_the_update(self):
        """PIN: only an ignored file the update would write blocks it."""
        self.ignore_local("local-cache", "kept\n")
        result = self.run_isolated()
        self.assertEqual(self.head_before_commit(), self.upstream,
                         result.stdout + result.stderr)
        self.assertEqual((self.config / "local-cache").read_text(), "kept\n")
        self.assertNotIn("could not bring", result.stderr)
        # Up to date now: an empty change list blocks nothing either.
        result = self.run_isolated()
        self.assertNotIn("could not bring", result.stderr)

    def push_from_other(self, name, text):
        other = pathlib.Path(self.tmp) / "other"
        (other / name).parent.mkdir(parents=True, exist_ok=True)
        (other / name).write_text(text)
        git(other, "add", "-A")
        git(other, "commit", "-qm", "more from another machine")
        git(other, "push", "-q")

    def run_with_failing_git(self, verb):
        """The job with a git whose <verb> exits 1 and prints nothing."""
        real = shutil.which("git")
        shim = pathlib.Path(self.tmp) / "shim"
        shim.mkdir()
        (shim / "git").write_text(f"""#!/bin/sh
case " $* " in *" {verb} "*) exit 1 ;; esac
exec "{real}" "$@"
""")
        (shim / "git").chmod(0o755)
        return self.run_job(env={**fixture_config.GIT_ISOLATION,
                                 "PATH": f"{shim}:{os.environ['PATH']}"})

    def test_a_check_that_cannot_run_blocks_the_update(self):
        """REGRESSION (sd:11552): a failed `git diff` or `git ls-files`
        printed nothing, which read as "no ignored file in the way"."""
        for verb in ("diff", "ls-files"):
            with self.subTest(verb=verb):
                shutil.rmtree(pathlib.Path(self.tmp) / "shim", ignore_errors=True)
                head = git(self.config, "rev-parse", "HEAD").strip()
                if not (self.config / "local-only").exists():
                    head = self.commit_local("local-only", "x\n")
                    self.ignore_local("shared.env", "ignored local\n")
                result = self.run_with_failing_git(verb)
                self.assertEqual((self.config / "shared.env").read_text(), "ignored local\n")
                self.assertEqual(self.head_before_commit(), head)
                self.assertIn("could not bring", result.stderr)

    def test_an_ignored_file_where_the_upstream_puts_a_folder_survives(self):
        """REGRESSION (sd:11552): the upstream adds nest/file; an ignored
        local file named nest matched no checked path and was removed."""
        self.push_from_other("nest/file", "from upstream\n")
        for diverged in (False, True):
            with self.subTest(diverged=diverged):
                if diverged:
                    self.commit_local("local-only", "x\n")
                else:
                    self.ignore_local("nest", "ignored local\n")
                result = self.run_isolated()
                self.assertTrue((self.config / "nest").is_file(), result.stderr)
                self.assertEqual((self.config / "nest").read_text(), "ignored local\n")
                self.assertIn("could not bring", result.stderr)

    def test_a_file_git_assumes_unchanged_survives(self):
        """PIN: a tracked file marked assume-unchanged, which git may
        write over without looking, blocks the update."""
        self.push_from_other(ROSTER, "seed-entry\nfrom-upstream\n")
        git(self.config, "update-index", "--assume-unchanged", ROSTER)
        (self.config / ROSTER).write_text("seed-entry\nlocal-edit\n")
        result = self.run_isolated()
        self.assertIn("local-edit", self.roster())
        self.assertIn("could not bring", result.stderr)

    def test_an_odd_path_name_blocks_the_update(self):
        """PIN: a path the check cannot read plainly is not guessed at."""
        self.push_from_other("odd\tname", "x\n")
        head = git(self.config, "rev-parse", "HEAD").strip()
        result = self.run_isolated()
        self.assertEqual(self.head_before_commit(), head)
        self.assertIn("could not bring", result.stderr)

    def test_a_merge_opened_during_the_run_is_not_aborted(self):
        """REGRESSION (sd:11552): a merge someone opens while the fetch
        runs failed the job's own merge, and the job aborted theirs."""
        self.commit_local("shared.env", "local line\n")
        real = shutil.which("git")
        shim = pathlib.Path(self.tmp) / "shim"
        shim.mkdir()
        (shim / "git").write_text(f"""#!/bin/sh
"{real}" "$@"; rc=$?
case " $* " in *" fetch "*) "{real}" -C "{self.config}" merge -q '@{{u}}' >/dev/null 2>&1 ;; esac
exit $rc
""")
        (shim / "git").chmod(0o755)
        result = self.run_job(env={**fixture_config.GIT_ISOLATION,
                                   "PATH": f"{shim}:{os.environ['PATH']}"})
        self.assertTrue((self.config / ".git" / "MERGE_HEAD").exists(),
                        result.stdout + result.stderr)

    def test_an_open_merge_is_left_to_its_owner(self):
        """PIN: a merge someone left open is neither finished nor aborted."""
        self.commit_local("shared.env", "local line\n")
        subprocess.run(["git", "fetch", "-q"], cwd=self.config, env=fixture_config.git_env())
        subprocess.run(["git", "merge", "-q", "@{u}"], cwd=self.config,
                       env=fixture_config.git_env(), capture_output=True)
        self.assertTrue((self.config / ".git" / "MERGE_HEAD").exists())
        result = self.run_isolated()
        self.assertTrue((self.config / ".git" / "MERGE_HEAD").exists(), result.stderr)
        self.assertIn("a merge is open", result.stderr)

    def test_a_local_edit_the_upstream_touches_is_kept(self):
        """PIN: an uncommitted edit is never overwritten by the update."""
        (self.config / "shared.env").write_text("local edit\n")
        result = self.run_isolated()
        self.assertEqual((self.config / "shared.env").read_text(), "local edit\n")
        self.assertIn("could not bring", result.stderr)


class MovedCronJob(test_appstore_cron.StageTest):
    """The job over the real capture: a cron entry another list declares
    leaves the roster once that list is committed; one gone everywhere is
    held (sd:15939)."""

    def setUp(self):
        super().setUp()
        (self.stubs / "git").unlink()
        test_appstore_cron.write_exec(self.stubs / "defaults", "#!/bin/sh\nexit 1\n")
        (self.profiles / "personal.agent").write_text("# no agents in a capture case\n")
        self.roster = self.profiles / "personal.cron"
        for job in ("kept-job", "moved-job"):
            self.job_file(self.jobs, job)
            self.install_plist(job)
        self.roster.write_text("kept-job\nmoved-job\n")
        self.tools = self.folder.parent
        # The three files that can declare moved-job in place of the roster.
        self.host_file = self.jobs / test_appstore_cron.HOST / "moved-job.job"
        self.common_file = self.profiles / "common.cron"
        self.repo_file = self.folder / "examples/profiles/common.cron"
        self.seed()
        self.seed(self.tools)

    def job_file(self, folder, job):
        (folder / f"{job}.job").write_text('JOB_SCHEDULE="0 4 * * *"\n')

    def seed(self, root=None):
        """The checkout as it is now, committed; the config folder's by default."""
        root = root or self.config_root
        if not (root / ".git").exists():
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "fixture")
            git(root, "config", "user.email", "fixture@localhost")
        git(root, "add", "-A")
        git(root, "commit", "-q", "--allow-empty", "-m", "seed")

    def run_job(self, *command):
        """The job, or the command given. Its environment is this list alone:
        an exported MACHINE_SETUP_* would reach the operator's own folders."""
        name, *args = command or ["profile-autocapture.sh"]
        return subprocess.run(
            ["sh", str(self.folder / name), *args],
            env={**fixture_config.GIT_ISOLATION, "HOME": str(self.home),
                 "TMPDIR": self.tmp.name, "MACHINE_SETUP_STATE": str(self.state),
                 "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
                 "LANG": "en_US.UTF-8", **fixture_config.env(self.config_root),
                 "MACHINE_SETUP_PROFILE_DIR": str(self.profiles),
                 "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
                 "CRON_JOBS_HOST": test_appstore_cron.HOST, "MAS_LIST": "",
                 "MAS_LOG": str(self.mas_log)},
            capture_output=True, text=True, cwd=self.tmp.name,
            stdin=subprocess.DEVNULL, timeout=120)

    def entries(self, text):
        return [l for l in text.splitlines() if l and not l.startswith("#")]

    def assert_left_the_roster(self, want):
        """The first run writes and commits the roster; the second is quiet."""
        for _ in range(2):
            result = self.run_job()
            out = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, out)
            self.assertNotIn("HELD", out)
            self.assertNotIn("REFUSED", out)
            self.assertNotIn("SD_REPORT_ATTENTION", out)
            self.assertEqual(self.entries(self.roster.read_text()), want, out)
            self.assertEqual(self.entries(git(self.config_root, "show", f"HEAD:{ROSTER}")), want, out)
            self.assertEqual(git(self.config_root, "status", "--porcelain", "--", ROSTER), "", out)

    def assert_uncommitted_is_held(self, source, root, tracked):
        """`source` declares moved-job, but no commit holds it so: a rebuild
        from HEAD would lose the job. Held with the reason; committing the
        file, as the line says, ends it."""
        before = 'JOB_SCHEDULE="0 5 * * *"\n' if source is self.host_file else "# none\n"
        after = 'JOB_SCHEDULE="0 4 * * *"\n' if source is self.host_file else "moved-job\n"
        source.unlink(missing_ok=True)
        if tracked:
            source.write_text(before)
        self.seed(root)
        source.write_text(after)
        self.assert_held("moved-job", f" — declared in {source}, which is not committed")
        self.seed(root)
        self.assert_left_the_roster(["kept-job"])

    def assert_held(self, job, why=""):
        before = self.roster.read_text()
        result = self.run_job()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("HELD    personal.cron — 1 entry(s) would be removed:\n"
                      f"              - {job}{why}\n", result.stdout, out)
        self.assertRegex(result.stdout,
                         rf"SD_REPORT_ATTENTION: .*: personal\.cron: {re.escape(job + why)}\n")
        self.assertEqual(self.roster.read_text(), before, out)
        self.assertEqual(git(self.config_root, "show", f"HEAD:{ROSTER}"), before, out)

    def test_a_job_moved_to_the_host_folder_is_not_held(self):
        """REGRESSION (sd:15939): it was held every night, though the cron
        stage installs it from the host folder."""
        (self.jobs / "moved-job.job").rename(self.jobs / test_appstore_cron.HOST / "moved-job.job")
        self.seed()
        self.assert_left_the_roster(["kept-job"])

    def test_the_rosters_last_jobs_moved_to_the_host_folder_leave_it_empty(self):
        """REGRESSION: the empty-roster refusal must not take over the hold."""
        for job in ("kept-job", "moved-job"):
            (self.jobs / f"{job}.job").rename(self.jobs / test_appstore_cron.HOST / f"{job}.job")
        self.seed()
        self.assert_left_the_roster([])

    def test_a_job_the_common_roster_names_is_not_held(self):
        """REGRESSION: the same for the config folder's common.cron."""
        with open(self.profiles / "common.cron", "a") as handle:
            handle.write("moved-job\n")
        self.seed()
        self.assert_left_the_roster(["kept-job"])

    def test_a_job_the_repository_names_is_not_held(self):
        """REGRESSION: the same for the repository's own common.cron."""
        self.repo_file.write_text("moved-job\n")
        self.seed(self.tools)
        self.assert_left_the_roster(["kept-job"])

    def test_a_modified_host_job_file_is_no_proof(self):
        """REGRESSION: the job committed the removal, though no commit held
        what replaced the line, and a rebuild from HEAD lost the job."""
        self.assert_uncommitted_is_held(self.host_file, self.config_root, tracked=True)

    def test_an_untracked_host_job_file_is_no_proof(self):
        """REGRESSION: the same."""
        self.assert_uncommitted_is_held(self.host_file, self.config_root, tracked=False)

    def test_a_modified_common_roster_is_no_proof(self):
        """REGRESSION: the same for the config folder's common.cron."""
        self.assert_uncommitted_is_held(self.common_file, self.config_root, tracked=True)

    def test_an_untracked_common_roster_is_no_proof(self):
        """REGRESSION: the same."""
        self.assert_uncommitted_is_held(self.common_file, self.config_root, tracked=False)

    def test_a_modified_repository_roster_is_no_proof(self):
        """REGRESSION: the same for the repository's own common.cron."""
        self.assert_uncommitted_is_held(self.repo_file, self.tools, tracked=True)

    def test_an_untracked_repository_roster_is_no_proof(self):
        """REGRESSION: the same."""
        self.assert_uncommitted_is_held(self.repo_file, self.tools, tracked=False)

    def each_place(self, check):
        """check(declaring file, its checkout, its text) per place, each from
        a clean start: moved-job in the roster and declared nowhere else."""
        for source, root in ((self.host_file, self.config_root), (self.common_file, self.config_root),
                             (self.repo_file, self.tools)):
            for path in (self.host_file, self.common_file, self.repo_file):
                path.unlink(missing_ok=True)
            self.roster.write_text("kept-job\nmoved-job\n")
            for name in ("mas", "launchctl"):
                test_appstore_cron.write_exec(self.stubs / name, "#!/bin/sh\nexit 0\n")
            self.seed()
            self.seed(self.tools)
            with self.subTest(source=source.relative_to(self.tmp.name)):
                check(source, root, ('JOB_SCHEDULE="0 4 * * *"\n' if source is self.host_file else "moved-job\n"))

    def hook(self, name, command):
        """Run `command` inside the job. `mas list` comes after capture noted
        where each job is declared and before it compares the rosters;
        `launchctl print-disabled` after it wrote them, before the commit."""
        verb = {"mas": "list", "launchctl": "print-disabled"}[name]
        test_appstore_cron.write_exec(
            self.stubs / name, f'#!/bin/sh\n[ "$1" != {verb} ] || {{ {command}; }} >&2\nexit 0\n')

    def assert_commit_refused(self, source, why):
        """Capture wrote the roster; the commit step refuses it by name."""
        before = self.roster.read_text()
        result = self.run_job()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertNotIn("HELD", out)
        self.assertIn(f"{ROSTER}: would remove 1 entry(s): moved-job — declared in {source}, {why};"
                      " left uncommitted.", result.stdout, out)
        self.assertEqual(self.roster.read_text(), before, out)
        self.assertEqual(git(self.config_root, "show", f"HEAD:{ROSTER}"), before, out)

    def test_a_declaration_restored_before_the_comparison_is_no_proof(self):
        """REGRESSION (lane review): capture noted a job a file named, the
        operator put the file back to HEAD, which lacks the job, and a file
        equal to HEAD was proof enough: the removal was committed."""
        def check(source, root, text):
            if source is self.host_file:
                undo, why = f"rm '{source}'", "which is gone"
            else:
                source.write_text("# none\n")
                self.seed(root)
                undo, why = f"git -C '{root}' checkout -q -- '{source}'", "whose committed copy does not name it"
            source.write_text(text)
            self.hook("mas", undo)
            self.assert_held("moved-job", f" — declared in {source}, {why}")
        self.each_place(check)

    def test_a_declaration_withdrawn_before_the_commit_is_no_proof(self):
        """REGRESSION: the same between the roster write and the commit: a
        commit that drops the job from the file, or renames its job file."""
        def check(source, root, text):
            source.write_text(text)
            self.seed(root)
            if source is self.host_file:
                change, why = f"git -C '{root}' mv '{source}' '{source}.retired'", "which is gone"
            else:
                change, why = f"echo '# none' > '{source}'", "whose committed copy does not name it"
            self.hook("launchctl", f"{change}; git -C '{root}' commit -qm withdraw -- '{source.parent}/"
                      + (f"{source.name}' '{source}.retired'" if source is self.host_file else f"{source.name}'"))
            self.assert_commit_refused(source, why)
        self.each_place(check)

    def test_a_declaring_file_deleted_before_the_commit_is_no_proof(self):
        """REGRESSION: the refusal named neither the job nor the file."""
        def check(source, root, text):
            source.write_text(text)
            self.seed(root)
            self.hook("launchctl", f"rm '{source}'")
            self.assert_commit_refused(source, "which is gone")
        self.each_place(check)

    def test_a_declaring_file_git_cannot_read_is_a_failure(self):
        """REGRESSION: read as "not committed", it sent the operator to
        commit a file that was, and exited 0. In capture and at the commit."""
        def check(source, root, text):
            source.write_text(text)
            self.seed(root)
            self.hook("launchctl", f"chmod 0 '{source}'")
            result = self.run_job()
            source.chmod(0o644)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("cannot commit the rosters: git hash-object", result.stderr)
            self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")
            self.hook("mas", f"chmod 0 '{source}'")
            result = self.run_job()
            source.chmod(0o644)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("cannot compare the rosters: git hash-object", result.stderr)
            self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")
        self.each_place(check)

    def test_a_declaring_folder_locked_before_the_commit_is_a_failure(self):
        """PIN: the look at the disk fails as git does: exit 1, and the
        roster capture wrote is taken back."""
        self.host_file.write_text('JOB_SCHEDULE="0 4 * * *"\n')
        self.seed()
        self.addCleanup(self.host_file.parent.chmod, 0o755)
        self.hook("launchctl", f"chmod 0 '{self.host_file.parent}'")
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot commit the rosters: ", result.stderr)
        self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")

    def test_a_git_that_cannot_answer_is_no_proof(self):
        """PIN: a failed look at HEAD stops capture; it is not a yes."""
        (self.jobs / "moved-job.job").rename(self.host_file)
        self.seed()
        test_appstore_cron.write_exec(self.stubs / "git", f"""#!/bin/sh
case " $* " in *" ls-tree "*) exit 1 ;; esac
exec "{shutil.which("git")}" "$@"
""")
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot compare", result.stderr)
        self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")

    def test_a_config_folder_in_no_checkout_has_no_commit_to_lose_from(self):
        """PIN: there the disk is all there is, for the roster as well."""
        (self.jobs / "moved-job.job").rename(self.host_file)
        shutil.rmtree(self.config_root / ".git")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("HELD", result.stdout)
        self.assertEqual(self.entries(self.roster.read_text()), ["kept-job"])

    def test_with_no_checkout_the_file_on_disk_must_still_name_the_job(self):
        """REGRESSION: with no HEAD to ask, a stale name was taken as is."""
        self.common_file.write_text("moved-job\n")
        shutil.rmtree(self.config_root / ".git")
        self.hook("mas", f"echo '# none' > '{self.common_file}'")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"- moved-job — declared in {self.common_file}, which no longer names it\n", result.stdout)
        self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")

    def test_an_exported_profile_folder_is_not_used(self):
        """REGRESSION: with MACHINE_SETUP_PROFILE_DIR exported, these cases
        ran the real capture on the operator's own profiles."""
        untouched = poisoned_profiles(self)
        (self.jobs / "moved-job.job").rename(self.host_file)
        self.seed()
        self.assert_left_the_roster(["kept-job"])
        result = self.run_job("machine-setup.sh", "capture", "--apply", "--additive", "--stale-ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        untouched()

    def test_a_job_gone_everywhere_is_held(self):
        """PIN: no list installs it any more, so a person rules on it.
        REGRESSION: the line names that job alone, not one that moved."""
        (self.jobs / "moved-job.job").rename(self.jobs / test_appstore_cron.HOST / "moved-job.job")
        self.job_file(self.jobs, "gone-job")
        self.roster.write_text("gone-job\nkept-job\nmoved-job\n")
        self.seed()
        (self.jobs / "gone-job.job").unlink()
        self.assert_held("gone-job")

    def test_another_kind_that_lost_a_declared_jobs_name_is_held(self):
        """PIN: the declared names are cron's alone; a cask is not a job."""
        (self.jobs / "moved-job.job").rename(self.jobs / test_appstore_cron.HOST / "moved-job.job")
        cask = self.profiles / "personal.cask"
        cask.write_text("moved-job\n")
        self.seed()
        result = self.run_job()
        self.assertIn("HELD    personal.cask — 1 entry(s) would be removed:\n"
                      "              - moved-job\n", result.stdout, result.stderr)
        self.assertNotIn("HELD    personal.cron", result.stdout)
        self.assertEqual(cask.read_text(), "moved-job\n")

    def test_a_roster_that_cannot_be_compared_is_not_written(self):
        """PIN: an unreadable roster is unknown, not one that lost nothing."""
        self.roster.chmod(0)
        result = self.run_job("machine-setup.sh", "capture", "--apply", "--additive", "--stale-ok")
        self.roster.chmod(0o644)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot compare", result.stderr)
        self.assertEqual(self.roster.read_text(), "kept-job\nmoved-job\n")

    def test_a_job_only_uninstalled_is_held(self):
        """PIN: a job file in the shared folder installs nothing by itself:
        the roster line is what asks for the job, so losing it is held."""
        self.plist_path("moved-job").unlink()
        self.assert_held("moved-job")


if __name__ == "__main__":
    unittest.main()
