"""workspace-mcp.sh update against a real git checkout and stub uv, launchctl and curl.

The checkout sits where the entrypoint looks for it, under the test's HOME,
and its origin is a folder beside it. Each upstream commit carries the state
it leaves the server in: restart.sh copies `server` into the curl double's
mode, so a release whose `server` says `hang` never answers `status`.
"""

from __future__ import annotations

import fcntl
import os
import pathlib
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import workspace_update
from tests.test_workspace_mcp import DOUBLES, TOOL, WorkspaceMcpCase

RESTART = """#!/bin/sh
cd "$(dirname "$0")/../.." || exit 1
echo "restart $(cat version)" >> "$FAKE_DIR/journal"
echo "someone@example.test read mail"
[ ! -e restart_fails ] || exit 1
cat server > "$FAKE_DIR/curl_mode"
"""
PENDING = "refs/workspace-mcp/pending"
SERVED = "refs/workspace-mcp/served"


class UpdateCase(WorkspaceMcpCase):
    def setUp(self) -> None:
        super().setUp()
        self.given()
        self.origin = self.tmp / "origin"
        self.repo = self.tmp / "home/repos/ai/google_workspace_mcp"
        self.repo.parent.mkdir(parents=True)
        (self.tmp / "home/.gitconfig").write_text("[user]\nname = operator\nemail = operator@example.test\n")
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.origin))
        restart = self.origin / "scripts/launchd/restart.sh"
        restart.parent.mkdir(parents=True)
        restart.write_text(RESTART)
        restart.chmod(0o755)
        self.release("v1.9.0", server="ok\n", notes="first\n")
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.repo))
        self.git(self.repo, "checkout", "-q", "-b", "local/service")
        self.commit(self.repo, local="kept\n")
        self.before = self.serve()

    def git(self, where: pathlib.Path, *args: str) -> str:
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["git", "-C", str(where), *args], env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, where: pathlib.Path, **files: str) -> None:
        for name, text in files.items():
            (where / name).write_text(text)
        self.git(where, "add", "-A")
        self.git(where, "commit", "-q", "-m", "change")

    def release(self, tag: str, **files: str) -> None:
        self.commit(self.origin, version=tag + "\n", **files)
        self.git(self.origin, "tag", tag)

    def head(self) -> str:
        return self.git(self.repo, "rev-parse", "HEAD")

    def serve(self) -> str:
        """HEAD, recorded as the commit an earlier run proved the server runs."""
        self.git(self.repo, "update-ref", SERVED, "HEAD")
        return self.head()

    def pending(self) -> str:
        return self.git(self.repo, "for-each-ref", "--format=%(objectname)", PENDING)

    def update(self) -> subprocess.CompletedProcess:
        # One probe a deploy: the fake clock's poll spends the whole limit.
        return self.run_sh("update", WORKSPACE_MCP_RESTART_WAIT="60", WORKSPACE_MCP_POLL="60",
                           PYTHON=str(DOUBLES / "python-clock"))

    def served(self) -> list[str]:
        """What the update did to the server, in order."""
        path = self.fake / "journal"
        return [ln for ln in path.read_text().splitlines() if ln.startswith(("uv ", "restart "))]

    def assert_failed(self, r: subprocess.CompletedProcess, *said: str) -> None:
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        last = (r.stdout.splitlines() or [""])[-1]
        for text in ("workspace-mcp: ", *said):
            self.assertIn(text, last, r.stderr)


class UpdateTests(UpdateCase):
    def test_up_to_date_changes_nothing(self) -> None:
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "workspace-mcp: up to date at v1.9.0\n")
        self.assertEqual((self.head(), self.served()), (self.before, []))

    def test_the_newest_release_is_merged_synced_and_restarted(self) -> None:
        # v1.10.0 is newer than v1.9.9 by number, not by text; a prerelease,
        # another tag and a commit on main are no release.
        self.release("v1.9.9")
        self.release("v1.10.0", notes="second\n")
        for tag in ("v1.11.0rc1", "v2.0.0-beta.1", "nightly", "xv3.0.0"):
            self.release(tag, notes=tag + "\n")
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("workspace-mcp: updated v1.9.0 -> v1.10.0 (", r.stdout)
        self.assertEqual((self.repo / "notes").read_text(), "second\n")
        self.assertEqual((self.repo / "local").read_text(), "kept\n")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD^1", "HEAD^2").split(),
                         [self.before, self.git(self.origin, "rev-parse", "v1.10.0")])
        self.assertEqual(self.git(self.repo, "symbolic-ref", "--short", "HEAD"), "local/service")
        self.assertEqual(self.served(), ["uv sync --frozen", "restart v1.10.0"])
        self.assertEqual(self.pending(), "")
        again = self.update()
        self.assertEqual(again.stdout, "workspace-mcp: up to date at v1.10.0\n")
        self.assertEqual(len(self.served()), 2)

    def test_the_server_log_stays_out_of_the_report(self) -> None:
        # restart.sh prints the tail of the server's log when no listener
        # comes up, and that log names mail accounts.
        self.release("v1.10.0", restart_fails="")
        r = self.update()
        self.assert_failed(r, "restart.sh exited 1")
        self.assertNotIn("someone@example.test", r.stdout + r.stderr)

    def test_a_conflict_leaves_the_checkout_unchanged_and_names_the_files(self) -> None:
        self.commit(self.repo, notes="ours\n")
        before = self.serve()
        self.release("v1.10.0", notes="theirs\n")
        r = self.update()
        self.assert_failed(r, "v1.10.0 conflicts with local/service in 1 file(s)", "still at v1.9.0")
        self.assertIn("  conflict: notes\n", r.stdout)
        self.assertEqual((self.head(), self.pending(), self.served()), (before, "", []))
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def resolve_by_hand(self, server: str) -> str:
        """The operator's own merge of a release the update found in conflict."""
        self.commit(self.repo, notes="ours\n")
        self.serve()
        self.release("v1.10.0", notes="theirs\n", server=server)
        self.assert_failed(self.update(), "conflicts with")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "-X", "ours", "v1.10.0")
        return self.head()

    def test_a_conflict_resolved_by_hand_is_synced_and_restarted(self) -> None:
        # The branch holds the release then, but the server still runs the old one.
        ours = self.resolve_by_hand(server="ok\n")
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.served(), ["uv sync --frozen", "restart v1.10.0"])
        self.assertEqual(self.update().stdout, "workspace-mcp: up to date at v1.10.0\n")
        self.assertEqual((self.head(), len(self.served())), (ours, 2))

    def test_a_conflict_resolved_by_hand_that_fails_is_reported_each_run(self) -> None:
        ours = self.resolve_by_hand(server="hang\n")
        for _ in range(2):
            self.assert_failed(self.update(), "v1.10.0 failed", "not rolled back")
            self.assertEqual(self.head(), ours)

    def test_a_branch_put_back_after_a_failed_deploy_is_deployed_again(self) -> None:
        # The failed merge left its code and venv running; the commit before
        # was proven once, and is not what the server runs now.
        self.resolve_by_hand(server="hang\n")
        self.assert_failed(self.update(), "v1.10.0 failed", "not rolled back")
        self.git(self.repo, "reset", "-q", "--hard", "HEAD^1")
        self.assert_failed(self.update(), "conflicts with")
        self.assertEqual(self.served()[-2:], ["uv sync --frozen", "restart v1.9.0"])
        self.assertEqual((self.fake / "curl_mode").read_text(), "ok\n")

    def test_the_first_run_on_a_machine_proves_what_is_checked_out(self) -> None:
        self.git(self.repo, "update-ref", "-d", SERVED)
        self.assertEqual(self.update().returncode, 0)
        self.assertEqual(self.served(), ["uv sync --frozen", "restart v1.9.0"])

    def test_a_release_never_overwrites_an_ignored_local_file(self) -> None:
        # git merge replaces ignored files by default, and no commit holds them.
        self.commit(self.repo, **{".gitignore": "service.env\ndata/\n"})
        before = self.serve()
        (self.repo / "data").mkdir()
        for number, (mine, shipped) in enumerate((("service.env", "service.env"), ("data/kept", "data"))):
            with self.subTest(mine=mine):
                (self.repo / mine).write_text("mine\n")
                self.release(f"v1.10.{number}", **{shipped: "theirs\n"})
                self.assert_failed(self.update(), "git merge exited", shipped)
                self.assertEqual((self.repo / mine).read_text(), "mine\n")
                self.assertEqual((self.head(), self.pending(), self.served()), (before, "", []))
                (self.repo / mine).unlink()

    def test_a_release_that_fails_any_step_is_rolled_back(self) -> None:
        cases = (({"server": "hang\n"}, "did not answer", 2),
                 ({"restart_fails": ""}, "restart.sh exited 1", 2),
                 ({"uv_fails": ""}, "uv sync --frozen exited 2", 1))
        for number, (files, why, restarts) in enumerate(cases):
            with self.subTest(why=why):
                (self.fake / "journal").unlink(missing_ok=True)
                for name in ("restart_fails", "uv_fails"):
                    (self.origin / name).unlink(missing_ok=True)
                self.release(f"v1.10.{number}", **{"server": "ok\n", **files})
                r = self.update()
                self.assert_failed(r, f"v1.10.{number} failed: ", why, "rolled back to v1.9.0, which answers")
                self.assertEqual((self.head(), self.pending()), (self.before, ""))
                self.assertEqual((self.repo / "version").read_text(), "v1.9.0\n")
                served = self.served()
                self.assertEqual(served.count("uv sync --frozen"), 2)
                self.assertEqual(served[-1], "restart v1.9.0")
                self.assertEqual(len(served), 2 + restarts)

    def test_a_rollback_that_does_not_answer_says_so_and_is_retried(self) -> None:
        self.commit(self.repo, server="hang\n")
        before = self.serve()
        self.release("v1.10.0", notes="second\n")
        self.assert_failed(self.update(), "returned to v1.9.0, which fails too")
        self.assertEqual(self.head(), before)
        self.assertNotEqual(self.pending(), "")
        # The next run proves the old commit first, and merges nothing onto it.
        self.assert_failed(self.update(), "v1.9.0 failed", "not rolled back")
        self.assertEqual(self.head(), before)

    def interrupt(self) -> str:
        """The state a run killed between its merge and its proof leaves."""
        self.git(self.repo, "fetch", "-q", "--tags")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "v1.10.0")
        self.git(self.repo, "update-ref", PENDING, "HEAD")
        return self.head()

    def test_an_interrupted_update_is_proven_by_the_next_run(self) -> None:
        self.release("v1.10.0", notes="second\n")
        merged = self.interrupt()
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.served(), ["uv sync --frozen", "restart v1.10.0"])
        self.assertEqual((self.head(), self.pending()), (merged, ""))

    def test_an_interrupted_update_that_fails_is_rolled_back(self) -> None:
        self.release("v1.10.0", server="hang\n")
        self.interrupt()
        self.assert_failed(self.update(), "rolled back to v1.9.0, which answers")
        self.assertEqual((self.head(), self.pending()), (self.before, ""))

    def test_a_commit_made_since_the_merge_is_never_rolled_back(self) -> None:
        self.release("v1.10.0", server="hang\n")
        self.interrupt()
        self.commit(self.repo, local="fixed by hand\n")
        ours = self.head()
        self.assert_failed(self.update(), "not rolled back")
        self.assertEqual(self.head(), ours)

    def test_a_dirty_checkout_is_refused(self) -> None:
        self.release("v1.10.0")
        for name in ("notes", "untracked"):
            with self.subTest(name=name):
                (self.repo / name).write_text("mine\n")
                self.assert_failed(self.update(), "uncommitted changes")
                self.assertEqual((self.repo / name).read_text(), "mine\n")
                self.assertEqual(self.head(), self.before)
                self.git(self.repo, "checkout", "-q", "--", "notes")

    def test_a_detached_head_is_refused(self) -> None:
        self.release("v1.10.0")
        self.git(self.repo, "checkout", "-q", "--detach")
        self.assert_failed(self.update(), "git symbolic-ref exited")
        self.assertEqual(self.head(), self.before)

    def test_a_failed_fetch_is_no_up_to_date(self) -> None:
        self.origin.rename(self.tmp / "gone")
        self.assert_failed(self.update(), "git fetch --tags exited")

    def test_a_second_run_at_the_same_time_is_refused(self) -> None:
        self.release("v1.10.0")
        held = os.open(self.repo, os.O_RDONLY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        self.assert_failed(self.update(), "another update")
        self.assertEqual(self.head(), self.before)

    def test_a_folder_that_is_no_checkout_is_refused(self) -> None:
        # git would climb to a checkout above it and merge there.
        (self.repo / ".git").rename(self.tmp / "gone")
        self.assert_failed(self.update(), "no checkout at")

    def test_a_machine_without_the_agent_is_skipped(self) -> None:
        self.release("v1.10.0")
        (self.fake / "loaded").unlink()
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("is not loaded; no update", r.stdout)
        self.assertEqual(self.head(), self.before)


class SilentProbeTests(UpdateCase):
    """sd:16689: a probe that failed with nothing on stdout read as served.

    workspace_update.py runs from a copy beside a stub entrypoint, whose
    `status` fails as a wrapper that broke before its own message does.
    """

    def setUp(self) -> None:
        super().setUp()
        tool = self.tmp / "tools/local-workspace-mcp"
        tool.mkdir(parents=True)
        shutil.copy(TOOL / "workspace_update.py", tool)
        shutil.copytree(TOOL.parent / "lib", self.tmp / "tools/lib", ignore=shutil.ignore_patterns("tests"))
        (tool / "workspace-mcp.sh").write_text(
            '#!/bin/sh\ncase "$(cat "$FAKE_DIR/curl_mode")" in\n'
            "  ok) echo 'workspace-mcp: healthy'; exit 0 ;;\n"
            "  stderr) printf 'probe:\\n  no such tool\\n' >&2 ;;\n"
            "  stuck) /bin/sleep 300 ;;\nesac\nexit 1\n")
        self.script = tool / "workspace_update.py"

    def update(self, python: str = str(DOUBLES / "python-clock"), wait: int = 60) -> subprocess.CompletedProcess:
        env = {"PATH": f"{DOUBLES}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp / "home"),
               "TMPDIR": str(self.tmp), "FAKE_DIR": str(self.fake), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run([python, str(self.script), str(wait), str(wait)], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_a_silent_failed_probe_is_rolled_back_not_served(self) -> None:
        for number, (server, said) in enumerate((("silent\n", "status exited 1"),
                                                 ("stderr\n", "probe: no such tool"))):
            with self.subTest(server=server):
                self.release(f"v1.10.{number}", server=server)
                self.assert_failed(self.update(), f"v1.10.{number} failed: ", said, "rolled back to v1.9.0")
                self.assertEqual((self.head(), self.pending()), (self.before, ""))
                self.assertEqual(self.git(self.repo, "rev-parse", SERVED), self.before)

    def test_a_silent_rollback_keeps_the_pending_merge_unproven(self) -> None:
        self.commit(self.repo, server="silent\n")
        self.serve()
        self.release("v1.10.0", notes="second\n")
        self.assert_failed(self.update(), "returned to v1.9.0, which fails too: status exited 1")
        self.assertNotEqual(self.pending(), "")
        self.assertEqual(self.git(self.repo, "for-each-ref", SERVED), "")

    def test_exit_zero_is_served(self) -> None:
        self.release("v1.10.0", notes="second\n")
        r = self.update()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.git(self.repo, "rev-parse", SERVED), self.pending()), (self.head(), ""))

    def test_a_probe_that_never_ends_is_cut_at_the_limit(self) -> None:
        # Real time: the bound that ends the probe is a real timer.
        self.release("v1.10.0", server="stuck\n")
        r = self.update(sys.executable, wait=5)
        self.assert_failed(r, "v1.10.0 failed: no answer within 5s; rolled back to v1.9.0")
        self.assertEqual((self.head(), self.pending()), (self.before, ""))


class WaitLimitTests(unittest.TestCase):
    """sd:16736: the limit counted sleeps, so slow probes outlasted it."""

    def deploy(self, *probes: tuple[int, int], wait: int = 150, poll: int = 10) -> tuple[str | None, int, int]:
        """(why, elapsed, probe count); each probe is (seconds it takes, exit status), the last one repeats."""
        now, asked = [0], []

        def status(left: float | None = None) -> tuple[int, str]:
            took, code = probes[min(len(asked), len(probes) - 1)]
            asked.append(left)
            # A success may still come back late: the bound and the clock are two timers.
            if code and left is not None and took > left:
                took, code = left, 124
            now[0] += took
            return code, f"said {code}"

        clock = mock.Mock(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        with mock.patch.multiple(workspace_update, time=clock, status=status, step=mock.Mock()):
            return workspace_update.deploy(wait, poll), now[0], len(asked)

    def test_the_limit_bounds_fast_and_slow_probes(self) -> None:
        for took, probes in ((0, 15), (20, 5), (200, 1)):
            with self.subTest(took=took):
                why, elapsed, asked = self.deploy((took, 1))
                self.assertEqual((elapsed, asked), (150, probes))
                self.assertEqual(why, "no answer within 150s" if took == 200 else "said 1")

    def test_a_probe_cut_at_the_limit_keeps_the_reason_before_it(self) -> None:
        self.assertEqual(self.deploy((5, 1), (200, 1)), ("said 1", 150, 2))

    def test_a_prompt_answer_ends_the_wait(self) -> None:
        self.assertEqual(self.deploy((2, 0)), (None, 2, 1))
        self.assertEqual(self.deploy((2, 1), (2, 0)), (None, 14, 2))

    def test_an_answer_after_the_limit_proves_nothing(self) -> None:
        self.assertEqual(self.deploy((151, 0)), ("no answer within 150s", 151, 1))

    def test_a_limit_of_zero_still_probes(self) -> None:
        self.assertEqual(self.deploy((0, 0), wait=0), (None, 0, 1))


if __name__ == "__main__":
    unittest.main()
