"""Tests for pinned checkouts: `sync` and `nightly` leave them alone, and
`repo-sync.sh refresh` moves them on the operator's command (sd:3097).

A checkout on a detached HEAD is pinned. The hub runs system and the command
pack from such checkouts, so they change only when the operator refreshes
them. Every fixture is a clone of a bare origin in a temporary directory, as
in `test_hygiene.py`; `make` is a stub that records its arguments.

Each case names its kind, as in `test_repo_sync.py`. The cases here are all
NEW: written before pinning existed and seen to fail against the script
without it.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_hygiene import HygieneFixture  # noqa: E402
from test_repo_sync import FOLDER  # noqa: E402

MAKE_STUB = """#!/bin/sh
# Test stub for make: record the call, exit with MAKE_RC.
printf '%s\\n' "$*" >> "$MAKE_LOG"
eval "${MAKE_HOOK:-}"
exit "${MAKE_RC:-0}"
"""

# Test stub for brew: `doctor` prints BREW_DOCTOR on stderr and exits
# BREW_DOCTOR_RC (0, with no output, when unset), as a machine with a clean
# brew; any other verb does nothing. No case reaches the machine's own brew.
BREW_STUB = """#!/bin/sh
case "$1" in
  doctor) [ -z "${BREW_DOCTOR:-}" ] || printf '%b' "$BREW_DOCTOR" >&2
          exit "${BREW_DOCTOR_RC:-0}" ;;
esac
exit 0
"""

# Refresh drains the lanes through `sd` (sd:3099). The stub answers the two
# calls it makes: an idle gate, unless SD_GATE_SCRIPT prints another answer,
# and an unset sd.lane_root, unless SD_LANE_ROOT_SETTING names one.
SD_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$SD_LOG"
case "$*" in
  "gate status --json")
    if [ -n "${SD_GATE_SCRIPT:-}" ]; then exec sh "$SD_GATE_SCRIPT"; fi
    echo '{"holders": [], "waiters": []}' ;;
  "config get sd.lane_root")
    if [ -n "${SD_CONFIG_BROKEN:-}" ]; then echo "sd: invalid sd.lane_root policy" >&2; exit 1; fi
    if [ -n "${SD_LANE_ROOT_SETTING:-}" ]; then echo "$SD_LANE_ROOT_SETTING"; exit 0; fi
    echo "sd: sd.lane_root is not set (the lane folder). Run:" >&2
    exit 1 ;;
  *) echo "sd stub: unexpected $*" >&2; exit 2 ;;
esac
"""


# launchd for refresh's library consumers (sd:3279): a file per loaded label
# under LAUNCHD_STATE; print exits 113, launchctl's "could not find service",
# for one that is not. bootout and bootstrap go to MAKE_LOG, so a case reads
# their order against make setup. LAUNCHCTL_FAIL names the one call that
# fails, "<verb> <label>"; LAUNCHCTL_PRINT_FAIL a label whose print fails
# otherwise. LAUNCHCTL_UNLOAD_DELAY keeps a booted-out label loaded for that
# many prints, as launchd can; LAUNCHCTL_NO_LOAD a label whose bootstrap
# exits 0 and loads nothing. A bootstrap of a loaded label fails, as it does.
LAUNCHCTL_STUB = """#!/bin/sh
case "$1" in
  print)
    label=${2##*/}
    [ "$label" != "${LAUNCHCTL_PRINT_FAIL:-}" ] || exit 5
    if [ -e "$LAUNCHD_STATE/$label.pending" ]; then
      n=$(cat "$LAUNCHD_STATE/$label.pending")
      if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$LAUNCHD_STATE/$label.pending"; exit 0; fi
      rm -f "$LAUNCHD_STATE/$label" "$LAUNCHD_STATE/$label.pending"
    fi
    [ -e "$LAUNCHD_STATE/$label" ] || exit 113
    exit 0 ;;
  bootout) label=${2##*/} ;;
  bootstrap) label=$(basename "$3" .plist) ;;
  *) echo "launchctl stub: unexpected $*" >&2; exit 2 ;;
esac
printf 'launchctl %s %s\\n' "$1" "$label" >> "$MAKE_LOG"
[ "$1 $label" != "${LAUNCHCTL_FAIL:-}" ] || exit 5
if [ "$1" = bootout ]; then
  if [ -n "${LAUNCHCTL_UNLOAD_DELAY:-}" ]; then
    echo "$LAUNCHCTL_UNLOAD_DELAY" > "$LAUNCHD_STATE/$label.pending"
  else
    rm -f "$LAUNCHD_STATE/$label"
  fi
else
  [ ! -e "$LAUNCHD_STATE/$label" ] || exit 5
  [ "$label" = "${LAUNCHCTL_NO_LOAD:-}" ] || : > "$LAUNCHD_STATE/$label"
fi
"""

SERVE = "local.system-tools.sd-serve"
DASHBOARD = "local.system-tools.sd-dashboard"


class PinFixture(HygieneFixture):
    def __init__(self):
        super().__init__()
        (self.bin / "make").write_text(MAKE_STUB)
        (self.bin / "make").chmod(0o755)
        (self.bin / "brew").write_text(BREW_STUB)
        (self.bin / "brew").chmod(0o755)
        self.make_log = self.tmp / "make.log"
        self.others = 0
        (self.bin / "sd").write_text(SD_STUB)
        (self.bin / "sd").chmod(0o755)
        (self.bin / "launchctl").write_text(LAUNCHCTL_STUB)
        (self.bin / "launchctl").chmod(0o755)
        self.launchd = self.tmp / "launchd"
        self.launchd.mkdir()
        self.database = self.tmp / "sd.db"
        # The drain reads the repo registry through the pack's bin/sd-db
        # (SD_PACK_ROOT, the Fixture's stub): `repo list` prints REPO_LIST,
        # or fails with REPO_LIST_RC.
        self.sd_log = self.tmp / "sd.log"
        self.lanes = self.tmp / "lanes"
        self.lanes.mkdir()
        helper = FOLDER / "refresh_drain.py"
        if helper.exists():
            shutil.copy(helper, self.folder / "refresh_drain.py")

    def run(self, *args, expect=0, extra_env=None):
        env = {"MAKE_LOG": str(self.make_log), "SD_LOG": str(self.sd_log),
               "SD_LANE_ROOT": str(self.lanes), "LAUNCHD_STATE": str(self.launchd),
               "REPO_SYNC_SD_DB": str(self.database), "SYSTEM_TOOLS_LABEL_PREFIX": "local.system-tools",
               "XDG_STATE_HOME": str(self.tmp / "state"), **(extra_env or {})}
        return super().run(*args, expect=expect, extra_env=env)

    def head(self, repo):
        return self.git(repo, "rev-parse", "HEAD")

    def short(self, repo, rev="HEAD"):
        return self.git(repo, "rev-parse", "--short", rev)

    def branch(self, repo):
        return self.git(repo, "symbolic-ref", "-q", "--short", "HEAD", check=False)

    def pin(self, repo):
        self.git(repo, "switch", "-q", "--detach", "HEAD")

    def advance_origin(self, repo, path="later", content="later\n"):
        """Push one commit to `repo`'s origin from another clone, so only a
        fetch shows it here. Returns the new origin sha."""
        self.others += 1
        other = self.tmp / "other" / str(self.others)
        other.parent.mkdir(parents=True, exist_ok=True)
        bare = self.git(repo, "remote", "get-url", "origin")
        self.git(self.tmp, "clone", "-q", "-b", "main", bare, str(other))
        (other / path).parent.mkdir(parents=True, exist_ok=True)
        sha = self.commit(other, path, content, f"advance {path}")
        self.git(other, "push", "-q", "origin", "main")
        return sha

    def make_calls(self):
        if not self.make_log.exists():
            return []
        return self.make_log.read_text().splitlines()

    def no_pause(self):
        """A `sleep` that returns at once, for a case that waits out svc_wait's
        bound: it still polls launchd 50 times, without the 10 s between them
        (sd:3962)."""
        (self.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "sleep").chmod(0o755)


class PinnedSyncTest(unittest.TestCase):
    def fixture(self):
        f = PinFixture()
        self.addCleanup(f.destroy)
        return f

    def test_sync_reports_a_pinned_checkout_and_does_not_pull_it(self):
        """NEW. A detached checkout is pinned: sync names it with its sha,
        runs no pull, and does not count it as failed."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)

        result = f.run("sync", expect=0)

        self.assertIn(f"pinned at {f.short(repo)}", result.stdout)
        self.assertNotIn("failed", result.stdout + result.stderr)
        self.assertIn("all repos synced", result.stdout)
        self.assertEqual(before, f.head(repo))
        pulls = [c for c in f.git_verbs() if c.split()[:1] == ["pull"]]
        self.assertEqual([], pulls)

    def test_a_pinned_checkout_behind_origin_shows_the_count(self):
        """NEW. Sync fetches a pinned checkout, so the summary says how far
        behind origin's default branch it sits; the checkout stays put."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.advance_origin(repo)
        f.advance_origin(repo, path="later2")

        result = f.run("sync", expect=0)

        self.assertIn(f"pinned at {f.short(repo)}, 2 behind origin/main", result.stdout)
        self.assertEqual(before, f.head(repo))

    def test_a_pinned_checkout_whose_fetch_fails_is_a_sync_failure(self):
        """NEW. Pinned is not a failure, but an unreachable origin still is,
        as it is for a checkout on a branch."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        f.git(repo, "remote", "set-url", "origin", str(f.tmp / "no-such-origin"))

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)
        self.assertIn(f"(fetch; pinned at {f.short(repo)})", result.stderr)

    def test_nightly_does_not_report_a_pinned_checkout(self):
        """NEW. A pinned checkout behind its origin is neither a sync failure
        nor a hygiene finding, so nightly exits 0 and reports nothing."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        f.advance_origin(repo)

        result = f.run("nightly", expect=0)

        self.assertIn("1 behind origin/main", result.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
        self.assertFalse(f.notify_log.exists(),
                         f.notify_log.read_text() if f.notify_log.exists() else "")


class DivergedBranchSyncTest(unittest.TestCase):
    """A branch other than the default, with its own commits, that its
    upstream moved past cannot fast-forward: that is work in progress, not a
    failed sync (sd:3125). Every night `!!! failed` named such a checkout."""

    def fixture(self):
        f = PinFixture()
        self.addCleanup(f.destroy)
        return f

    def diverged(self, f):
        """A checkout on branch `pr` tracking origin/main, one commit ahead
        and one behind."""
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "pr", "--track", "origin/main")
        mine = f.commit(repo, "mine", "mine\n", "local work")
        f.advance_origin(repo)
        return repo, mine

    def test_a_diverged_feature_branch_is_listed_not_failed(self):
        """NEW. Listed with its counts, left where it is, and sync exits 0."""
        f = self.fixture()
        repo, mine = self.diverged(f)

        result = f.run("sync", expect=0)

        self.assertIn("diverged: 1 checkout(s), left alone; rebase or merge by hand", result.stdout)
        self.assertIn("owner/proj on pr, 1 ahead, 1 behind origin/main", result.stdout)
        self.assertNotIn("failed", result.stdout + result.stderr)
        self.assertEqual((mine, "pr"), (f.head(repo), f.branch(repo)))

    def test_a_diverged_default_branch_still_fails(self):
        """PIN. Commits on the default branch itself are not a side branch."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, "mine", "mine\n", "local work on main")
        f.advance_origin(repo)

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)

    def test_a_feature_branch_whose_fetch_fails_still_fails(self):
        """PIN. An unreachable upstream is not a diverged branch."""
        f = self.fixture()
        repo, _ = self.diverged(f)
        f.git(repo, "remote", "set-url", "origin", str(f.tmp / "no-such-origin"))

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)
        self.assertNotIn("diverged:", result.stdout)


class NoUpstreamBranchSyncTest(unittest.TestCase):
    """A checkout on a local branch with no upstream is kept that way on
    purpose; `git pull` fails there with "no tracking information" and failed
    the nightly sync every night (sd:3744)."""

    def fixture(self):
        f = PinFixture()
        self.addCleanup(f.destroy)
        return f

    def local_branch(self, f):
        """A checkout on branch `keep`, one local commit, no upstream."""
        repo = f.repo()
        f.git(repo, "switch", "-q", "-c", "keep", "--no-track", "origin/main")
        mine = f.commit(repo, "mine", "mine\n", "local work")
        f.advance_origin(repo)
        return repo, mine

    def test_a_branch_with_no_upstream_is_fetched_kept_not_failed(self):
        """NEW. Listed as kept, fetched, left where it is, and sync exits 0."""
        f = self.fixture()
        repo, mine = self.local_branch(f)

        result = f.run("sync", expect=0)

        self.assertIn("kept: 1 checkout(s), on a local branch with no upstream", result.stdout)
        self.assertIn("owner/proj on keep", result.stdout)
        self.assertNotIn("failed", result.stdout + result.stderr)
        self.assertEqual((mine, "keep"), (f.head(repo), f.branch(repo)))
        f.git(repo, "rev-parse", "--verify", "-q", "refs/remotes/origin/main")

    def test_nightly_exits_0_for_a_branch_with_no_upstream(self):
        """NEW. The nightly run reports no failure for it."""
        f = self.fixture()
        self.local_branch(f)

        result = f.run("nightly", expect=0)

        self.assertIn("all repos synced", result.stdout)
        self.assertNotIn("repo(s) failed", result.stdout)

    def test_a_branch_with_no_upstream_whose_fetch_fails_still_fails(self):
        """PIN. An unreachable origin is unknown, not kept."""
        f = self.fixture()
        repo, _ = self.local_branch(f)
        f.git(repo, "remote", "set-url", "origin", str(f.tmp / "no-such-origin"))

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)
        self.assertNotIn("kept:", result.stdout)


class HeldLockSyncTest(unittest.TestCase):
    """A checkout whose index.lock another git process holds cannot be
    pulled tonight; that failed the nightly sync (sd:6308)."""

    def fixture(self):
        f = PinFixture()
        self.addCleanup(f.destroy)
        return f

    def test_a_held_index_lock_is_skipped_with_its_reason_not_failed(self):
        """NEW. Listed as skipped with the lock and its age, the lock left
        in place, the checkout where it was, and sync exits 0."""
        f = self.fixture()
        repo = f.repo()
        before = f.head(repo)
        f.advance_origin(repo)
        lock = pathlib.Path(repo) / ".git/index.lock"
        lock.write_text("")

        result = f.run("sync", expect=0)

        self.assertIn("skipped: 1 checkout(s), a git lock is held; not pulled", result.stdout)
        self.assertRegex(result.stdout, r"\n  owner/proj: \S*/a/proj/\.git/index\.lock exists"
                                        r" since \d{4}-\d\d-\d\d \d\d:\d\d ")
        self.assertIn("all other repos synced", result.stdout)
        self.assertNotIn("failed", result.stdout)
        self.assertTrue(lock.exists(), "sync removed the lock")
        self.assertEqual(before, f.head(repo))

    def held(self, f, hours):
        """A checkout behind origin whose index.lock is HOURS old."""
        repo = f.repo()
        f.advance_origin(repo)
        lock = pathlib.Path(repo) / ".git/index.lock"
        lock.write_text("")
        then = time.time() - hours * 3600
        os.utime(lock, (then, then))
        return repo, lock

    def hold(self, f, cwd, own=True):
        """A process named git, as pgrep sees it, running in CWD until the
        case ends. A symlink keeps sleep's signature, which a
        copy loses on macOS. With own=False it stands for another session's
        git, which the fixture's pgrep does not list."""
        holder = f.tmp / "holder"
        holder.mkdir(exist_ok=True)
        git = holder / "git"
        if not git.exists():
            git.symlink_to(shutil.which("sleep"))
        proc = subprocess.Popen([str(git), "300"], cwd=cwd)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        if own:
            with f.own_gits.open("a") as pids:
                pids.write(f"{proc.pid}\n")
        return proc

    def test_another_sessions_unreadable_git_keeps_no_fixture_lock(self):
        """REGRESSION (sd:13879). git_busy asks about every git of the user,
        and one lsof cannot read is an unknown answer, so another gate's git
        kept the fixture's stale lock and failed the suite now and then. The
        fixture's pgrep lists only the gits a case started for it."""
        f = self.fixture()
        _, lock = self.held(f, 1)
        self.hold(f, f.tmp, own=False)
        (f.bin / "lsof").write_text("#!/bin/sh\nexit 1\n")
        (f.bin / "lsof").chmod(0o755)

        result = f.run("sync", expect=0)

        self.assertRegex(result.stdout, r"removed stale \S*/\.git/index\.lock, 60 min old")
        self.assertFalse(lock.exists(), "another session's git kept the stale lock")

    def test_a_stale_lock_no_git_process_holds_is_removed_and_pulled(self):
        """NEW. sd:6480: a lock LOCK_CLEAR_MINUTES old in a checkout no
        git process works in was left by a git that died. sync removes
        it, says so, pulls, and exits 0."""
        f = self.fixture()
        repo, lock = self.held(f, 1)
        # The fetch's detached auto-maintenance is a git working in repo
        # until it exits; under load the sync's probe saw it (sd:8271).
        f.git(repo, "-c", "maintenance.autoDetach=false", "fetch", "-q")
        want = f.git(repo, "rev-parse", "origin/main")

        result = f.run("sync", expect=0)

        self.assertRegex(result.stdout, r"removed stale \S*/a/proj/\.git/index\.lock,"
                                        r" 60 min old, no git process in it")
        self.assertFalse(lock.exists(), "sync kept the stale lock")
        self.assertEqual(want, f.head(repo))
        self.assertIn("all repos synced", result.stdout)

    def test_a_stale_lock_in_an_up_to_date_checkout_is_removed(self):
        """NEW. sd:11719: `git pull` with nothing to fetch takes no index
        lock, so it succeeded and the cleaner never ran; a dead git's lock
        then sat for days and failed every hand pull and post-merge pull.
        sync now clears a provably stale lock before the pull."""
        f = self.fixture()
        repo = f.repo()
        lock = pathlib.Path(repo) / ".git/index.lock"
        lock.write_text("")
        then = time.time() - 3600
        os.utime(lock, (then, then))

        result = f.run("sync", expect=0)

        self.assertRegex(result.stdout, r"removed stale \S*/\.git/index\.lock, 60 min old")
        self.assertFalse(lock.exists(), "sync kept the stale lock in an up-to-date checkout")

    def test_a_stale_lock_on_a_fetch_only_checkout_is_removed(self):
        """REGRESSION (sd:11792): the cleaner ran only before a pull, so a
        checkout sync fetches but never pulls (no upstream, a diverged
        side branch, a pinned HEAD) kept a dead git's lock for weeks."""
        def no_upstream(f, repo):
            f.git(repo, "switch", "-q", "-c", "keep", "--no-track", "origin/main")

        def side_branch(f, repo):
            f.git(repo, "switch", "-q", "-c", "pr", "--track", "origin/main")
            f.commit(repo, "mine", "mine\n", "local work")
            f.advance_origin(repo)

        def pinned(f, repo):
            f.pin(repo)

        for setup in (no_upstream, side_branch, pinned):
            with self.subTest(setup=setup.__name__):
                f = self.fixture()
                repo = f.repo()
                setup(f, repo)
                lock = pathlib.Path(repo) / ".git/index.lock"
                lock.write_text("")
                then = time.time() - 3600
                os.utime(lock, (then, then))

                result = f.run("sync", expect=0)

                self.assertRegex(result.stdout, r"removed stale \S*/\.git/index\.lock, 60 min old")
                self.assertFalse(lock.exists(), "sync kept the stale lock")

    def test_the_fixture_leaves_no_detached_git_in_a_checkout(self):
        """REGRESSION (sd:13879). A fixture commit started a detached
        `git maintenance run --auto` in the checkout; under load it still
        ran when sync probed, so the stale lock stayed and the fetch-only
        case failed now and then. The fixture's git runs it in the
        foreground, as the script's own git does (sd:8271)."""
        f = self.fixture()
        trace = f.tmp / "git-trace"
        with unittest.mock.patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
            repo = f.repo()
            f.commit(repo, "more", "more\n", "more")
            f.advance_origin(repo)

        # A bare origin's receive-pack detaches too, but works in no
        # checkout sync probes; only a git with a worktree counts.
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        worktree = {e["sid"]: e["worktree"] for e in events
                    if e.get("event") == "def_repo" and "worktree" in e}
        detached = [(worktree[e["sid"]], e["argv"]) for e in events
                    if e.get("event") == "child_start" and "--detach" in e.get("argv", [])
                    and e["sid"] in worktree]
        self.assertEqual([], detached)

    def test_a_lock_with_content_is_never_removed(self):
        """NEW. sd:11719 review: a lock with content may hold the only copy
        of an index git wrote but never renamed into place. Only an empty
        lock goes, as on the refresh path."""
        f = self.fixture()
        repo = f.repo()
        lock = pathlib.Path(repo) / ".git/index.lock"
        lock.write_bytes(b"DIRC staged index")
        then = time.time() - 3600
        os.utime(lock, (then, then))

        f.run("sync", expect=0)

        self.assertEqual(lock.read_bytes(), b"DIRC staged index",
                         "sync removed a lock that holds content")

    def test_the_pull_leaves_no_detached_maintenance_in_the_checkout(self):
        """NEW. sd:8271: a pull's fetch starts `git maintenance run --auto
        --detach`, a git that works in the checkout until it exits. Under
        load git_busy then saw it and kept a stale lock. The pull runs
        maintenance in the foreground instead, so it is done by then."""
        f = self.fixture()
        repo, _lock = self.held(f, 1)

        f.run("sync", expect=0)

        pulls = [v for v in f.git_verbs() if "pull --ff-only" in v]
        self.assertTrue(pulls, f.git_verbs())
        for verb in pulls:
            self.assertIn("-c maintenance.autoDetach=false", verb)

    def test_every_fetch_runs_maintenance_in_the_foreground(self):
        """NEW. sd:8320: the pinned, no-upstream and side-branch fetches
        started detached maintenance too, and an older git detaches on
        gc.autoDetach. Every fetch and pull sets both keys false."""
        f = self.fixture()
        f.pin(f.repo("a/pinned"))
        f.git(f.repo("a/keep"), "switch", "-q", "-c", "keep", "--no-track", "origin/main")
        side = f.repo("a/side")
        f.git(side, "switch", "-q", "-c", "pr", "--track", "origin/main")
        f.repo("a/plain")

        f.run("sync", expect=0)

        verbs = [v for v in f.git_verbs() if " fetch" in v or " pull" in v]
        self.assertGreaterEqual(len(verbs), 4, f.git_verbs())
        for verb in verbs:
            self.assertIn("-c gc.autoDetach=false", verb)
            self.assertIn("-c maintenance.autoDetach=false", verb)

    def test_an_old_lock_a_git_process_works_in_is_kept(self):
        """NEW. sd:6480: a git whose cwd is the checkout may hold the lock,
        so an hour-old lock stays and is skipped as before."""
        f = self.fixture()
        repo, lock = self.held(f, 1)
        self.hold(f, repo)
        before = f.head(repo)

        result = f.run("sync", expect=0)

        self.assertIn("skipped: 1 checkout(s), a git lock is held", result.stdout)
        self.assertNotIn("removed", result.stdout)
        self.assertTrue(lock.exists(), "sync removed a lock a git process may hold")
        self.assertEqual(before, f.head(repo))

    def test_an_old_lock_is_kept_when_the_process_probe_fails(self):
        """NEW. sd:6480: lsof failing on a live git is an unknown answer,
        not "no git here", so the lock stays."""
        f = self.fixture()
        _, lock = self.held(f, 1)
        self.hold(f, f.tmp)
        (f.bin / "lsof").write_text("#!/bin/sh\nexit 1\n")
        (f.bin / "lsof").chmod(0o755)

        result = f.run("sync", expect=0)

        self.assertNotIn("removed", result.stdout)
        self.assertIn("skipped: 1 checkout(s), a git lock is held", result.stdout)
        self.assertTrue(lock.exists())

    def test_a_git_that_exited_but_is_not_reaped_keeps_no_lock(self):
        """REGRESSION (sd:14323). A git that exits between the pgrep and the
        lsof is a zombie until its parent reaps it: lsof reads nothing, ps
        still lists it, and sync took it for a live git it could not read.
        A zombie has no open file and no cwd, so it holds no lock."""
        f = self.fixture()
        _, lock = self.held(f, 1)
        gone = subprocess.Popen(["true"])
        self.addCleanup(gone.wait)
        # WNOWAIT: wait for the exit, and leave the zombie unreaped.
        os.waitid(os.P_PID, gone.pid, os.WEXITED | os.WNOWAIT)
        # macOS's pgrep leaves a zombie out; the race is one listed alive.
        (f.bin / "pgrep").write_text(f"#!/bin/sh\necho {gone.pid}\n")

        result = f.run("sync", expect=0)

        self.assertRegex(result.stdout, r"removed stale \S*/\.git/index\.lock, 60 min old")
        self.assertFalse(lock.exists(), "a git that had exited kept the stale lock")

    def test_an_old_lock_is_kept_when_ps_gives_no_answer(self):
        """sd:14323 class pass: ps exits 1 for a pid that is gone. Any other
        failure is unknown, and a live git may hold the lock."""
        f = self.fixture()
        _, lock = self.held(f, 1)
        self.hold(f, f.tmp)
        for name, code in (("lsof", 1), ("ps", 2)):
            (f.bin / name).write_text(f"#!/bin/sh\nexit {code}\n")
            (f.bin / name).chmod(0o755)

        result = f.run("sync", expect=0)

        self.assertNotIn("removed stale", result.stdout)
        self.assertTrue(lock.exists(), "a failed ps read as a git that is gone")

    def test_a_lock_younger_than_24_hours_is_skipped_with_its_age(self):
        """NEW. Operator ruling on sd:6308: under 24 h is a skip that
        lists the lock's age."""
        f = self.fixture()
        repo, lock = self.held(f, 23)
        self.hold(f, repo)

        result = f.run("sync", expect=0)

        self.assertRegex(result.stdout, r"\n  owner/proj: \S*/a/proj/\.git/index\.lock exists"
                                        r" since \d{4}-\d\d-\d\d \d\d:\d\d \S+, 23 h old\n")
        self.assertNotIn("failed", result.stdout)
        self.assertTrue(lock.exists())

    def test_a_lock_older_than_24_hours_fails_naming_its_path_and_age(self):
        """NEW. Operator ruling on sd:6308: a lock past 24 h is stale, so
        the run fails with exit 1 and names the lock and its age; the lock
        stays for the operator to remove."""
        f = self.fixture()
        repo, lock = self.held(f, 25)
        self.hold(f, repo)
        before = f.head(repo)

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)
        self.assertRegex(result.stdout, r"\n  owner/proj: \S*/a/proj/\.git/index\.lock exists"
                                        r" since .*, 25 h old; past 24 h it is stale, remove it")
        self.assertRegex(result.stderr, r"!!! failed: owner/proj: \S*index\.lock .*25 h old")
        self.assertNotIn("skipped:", result.stdout)
        self.assertTrue(lock.exists(), "sync removed the lock")
        self.assertEqual(before, f.head(repo))

    def test_a_stale_lock_with_content_says_move_it_aside_not_remove(self):
        """NEW. sd:11719 review: a lock with content may hold the only copy
        of a staged index. The pull fails on it, and the report says to
        move it aside, never to remove it."""
        f = self.fixture()
        repo, lock = self.held(f, 25)
        lock.write_bytes(b"DIRC staged index")
        then = time.time() - 25 * 3600
        os.utime(lock, (then, then))

        result = f.run("sync", expect=1)

        self.assertRegex(result.stdout, r"25 h old; past 24 h it is stale, and it has"
                                        r" content, maybe a staged index: move it aside"
                                        r" by hand \(mv -n '\S*index\.lock' '\S*index\.lock\.saved'\)")
        self.assertNotIn("remove it by hand", result.stdout)
        self.assertEqual(lock.read_bytes(), b"DIRC staged index")

    def test_a_pull_that_fails_for_another_reason_still_fails(self):
        """PIN. Only a held lock is a skip: a diverged default branch with a
        lock elsewhere on disk is still a failure."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, "mine", "mine\n", "local work on main")
        f.advance_origin(repo)
        (f.tmp / "index.lock").write_text("")

        result = f.run("sync", expect=1)

        self.assertIn("failed: 1 repo(s)", result.stdout)
        self.assertNotIn("skipped:", result.stdout)


class RefreshTest(unittest.TestCase):
    def fixture(self):
        f = PinFixture()
        self.addCleanup(f.destroy)
        return f

    def test_help_lists_refresh(self):
        """NEW. Every subcommand appears in `help`."""
        f = self.fixture()
        self.assertIn("refresh [path ...]", f.run("help").stdout)

    def test_refresh_moves_every_pinned_checkout_to_origin(self):
        """NEW. With no path, refresh moves each pinned conf checkout to
        origin's default branch, keeps it detached, and prints both shas."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        old = f.short(repo)
        new = f.advance_origin(repo)

        result = f.run("refresh", expect=0)

        self.assertEqual(new, f.head(repo))
        self.assertEqual("", f.branch(repo))
        self.assertIn(f"{old} -> {new[:len(old)]}", result.stdout)

    def test_refresh_leaves_the_tracked_files_read_only(self):
        """NEW (sd:13541). Any agent's edit of a pinned checkout fails at the
        OS; the folders stay writable for the files tools write there."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        f.advance_origin(repo, path="tool/run.sh", content="echo\n")

        result = f.run("refresh", expect=0)

        for name in f.git(repo, "ls-files").splitlines():
            self.assertFalse(os.stat(repo / name).st_mode & 0o222, name)
        self.assertTrue(os.stat(repo / "tool").st_mode & 0o200)
        self.assertIn("read-only:", result.stdout)

    def test_a_locked_checkout_refreshes_again_and_stays_locked(self):
        """NEW (sd:13541). git replaces a read-only file, and the rerun locks
        the file it wrote."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        f.advance_origin(repo, path="later", content="one\n")
        f.run("refresh", expect=0)
        new = f.advance_origin(repo, path="later", content="two\n")

        f.run("refresh", expect=0)

        self.assertEqual(new, f.head(repo))
        self.assertEqual("two\n", (repo / "later").read_text())
        self.assertFalse(os.stat(repo / "later").st_mode & 0o222)

    def test_a_lock_that_fails_fails_the_refresh_after_the_move(self):
        """NEW (sd:13541). The move stands and the run exits 1, naming it."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        new = f.advance_origin(repo)
        (f.folder / "pin_lock.py").write_text(
            "import sys\nsys.stderr.write('pin_lock: not read-only: x\\n')\nsys.exit(1)\n")

        result = f.run("refresh", expect=1)

        self.assertEqual(new, f.head(repo))
        self.assertIn("read-only lock", result.stdout)

    def test_refresh_takes_a_path(self):
        """NEW. A named path is refreshed even when no conf lists it."""
        f = self.fixture()
        repo = f.repo()
        f.write_conf("")
        f.pin(repo)
        new = f.advance_origin(repo)

        f.run("refresh", str(repo), expect=0)

        self.assertEqual(new, f.head(repo))

    def test_refresh_refuses_a_dirty_tree(self):
        """NEW. Uncommitted changes would ride along to the new commit, so
        refresh refuses, leaves the checkout where it was, and exits 1."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.advance_origin(repo)
        (repo / "README").write_text("local edit\n")

        result = f.run("refresh", expect=1)

        self.assertIn("uncommitted changes", result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual("local edit\n", (repo / "README").read_text())

    def test_refresh_leaves_a_branch_checkout_alone(self):
        """NEW. Only a pinned checkout moves: one on a branch is untouched,
        whether found in the conf or named as a path."""
        f = self.fixture()
        repo = f.repo()
        before = f.head(repo)
        f.advance_origin(repo)

        everything = f.run("refresh", expect=0)
        named = f.run("refresh", str(repo), expect=0)

        self.assertIn("no pinned checkouts", everything.stdout)
        self.assertIn("not pinned", named.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual("main", f.branch(repo))
        self.assertEqual([], f.make_calls())

    def test_refresh_runs_make_setup_in_the_pack_only(self):
        """NEW. The pack (it has bin/sd_install.py) installs its commands
        with `make setup` after the move; another checkout runs no make."""
        f = self.fixture()
        pack = f.repo("a/pack")
        (pack / "bin").mkdir()
        f.commit(pack, "bin/sd_install.py", "", "installer")
        f.git(pack, "push", "-q", "origin", "main")
        other = f.repo("a/other")
        for repo in (pack, other):
            f.pin(repo)
            f.advance_origin(repo)

        f.run("refresh", expect=0)

        self.assertEqual([f"-C {pack} setup"], f.make_calls())

    def test_a_failed_make_setup_fails_the_refresh(self):
        """NEW. The checkout has moved, so the failure names the command to
        rerun, and refresh exits 1."""
        f = self.fixture()
        pack = f.repo("a/pack")
        (pack / "bin").mkdir()
        f.commit(pack, "bin/sd_install.py", "", "installer")
        f.git(pack, "push", "-q", "origin", "main")
        f.pin(pack)
        new = f.advance_origin(pack)

        result = f.run("refresh", expect=1, extra_env={"MAKE_RC": "2"})

        self.assertEqual(new, f.head(pack))
        self.assertIn(f"make -C {pack} setup", result.stdout)

    def test_a_failed_fetch_fails_the_refresh(self):
        """NEW. An unreachable origin leaves the checkout where it was and
        exits 1."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.git(repo, "remote", "set-url", "origin", str(f.tmp / "no-such-origin"))

        result = f.run("refresh", expect=1)

        self.assertIn("fetch", result.stdout)
        self.assertEqual(before, f.head(repo))

    def test_a_path_that_is_no_checkout_fails_the_refresh(self):
        """NEW. A mistyped path is a failure, not a silent skip."""
        f = self.fixture()

        result = f.run("refresh", str(f.tmp / "no-such-checkout"), expect=1)

        self.assertIn("not a git checkout", result.stdout)

    def test_no_origin_default_branch_fails_the_refresh(self):
        """NEW. Without origin/HEAD, origin/main or origin/master there is
        nothing to move to: the checkout stays and refresh exits 1."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        bare = f.git(repo, "remote", "get-url", "origin")
        f.git(bare, "branch", "-m", "main", "trunk")
        f.git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        f.git(repo, "update-ref", "-d", "refs/remotes/origin/main")
        # git 2.48 and later recreate origin/HEAD on fetch unless told not to.
        f.git(repo, "config", "remote.origin.followRemoteHEAD", "never")

        result = f.run("refresh", expect=1)

        self.assertIn("no origin/HEAD, origin/main or origin/master", result.stdout)
        self.assertEqual(before, f.head(repo))

    def test_a_blocked_switch_fails_the_refresh_and_moves_nothing(self):
        """NEW. git refuses to overwrite an untracked file, and aborts the
        switch whole: the checkout stays where it was and refresh exits 1."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.advance_origin(repo, path="later", content="from origin\n")
        (repo / "later").write_text("untracked here\n")

        result = f.run("refresh", expect=1)

        self.assertIn("switch to origin/main", result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual("untracked here\n", (repo / "later").read_text())

    # lsof -V's own words for "no process has it open"; the last argument
    # is the file.
    LSOF_NONE = ('#!/bin/sh\nfor a; do f=$a; done\n'
                 'echo "lsof: no file use located: $f" >&2\nexit 1\n')

    def locked_refresh(self, lsof=None, age=2 * 3600, stubs=None, content=""):
        """A refresh whose switch an index.lock stops (0 bytes unless
        `content`): the flag line, the lock and the fixture. `lsof` is
        the stub's text."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.advance_origin(repo)
        lock = repo / ".git" / "index.lock"
        lock.write_text(content)
        then = time.time() - age
        os.utime(lock, (then, then))
        for name, text in {"lsof": lsof or self.LSOF_NONE, **(stubs or {})}.items():
            (f.bin / name).write_text(text)
            (f.bin / name).chmod(0o755)

        result = f.run("refresh", expect=1)

        flagged = [line for line in result.stdout.splitlines()
                   if "failed: switch" in line]
        self.assertEqual(1, len(flagged), result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertTrue(lock.exists())
        return flagged[0], lock

    def test_a_stale_index_lock_is_removed_and_the_switch_retried(self):
        """sd:10847: a 0-byte index.lock no process held failed every
        refresh for two days; naming it (sd:10796) left the serving
        build behind. A lock proven stale is removed, the switch runs
        once more, and the report names the lock it removed."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        new = f.advance_origin(repo)
        lock = repo / ".git" / "index.lock"
        lock.write_text("")
        then = time.time() - 2 * 3600
        os.utime(lock, (then, then))
        (f.bin / "lsof").write_text(self.LSOF_NONE)
        (f.bin / "lsof").chmod(0o755)

        result = f.run("refresh")

        self.assertEqual(new, f.head(repo))
        self.assertFalse(lock.exists())
        self.assertIn(f"removed {lock}; switching again", result.stdout)
        self.assertIn("120 min old", result.stdout)
        self.assertNotIn("failed: switch", result.stdout)

    def test_a_retried_switch_that_fails_again_is_flagged(self):
        """sd:10847: the retry runs once; a second failure flags the
        switch and moves nothing."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.advance_origin(repo, path="later", content="from origin\n")
        (repo / "later").write_text("untracked here\n")
        lock = repo / ".git" / "index.lock"
        lock.write_text("")
        then = time.time() - 2 * 3600
        os.utime(lock, (then, then))
        (f.bin / "lsof").write_text(self.LSOF_NONE)
        (f.bin / "lsof").chmod(0o755)

        result = f.run("refresh", expect=1)

        flagged = [line for line in result.stdout.splitlines()
                   if "failed: switch" in line]
        self.assertEqual(1, len(flagged), result.stdout)
        self.assertIn("after removing its stale index.lock", flagged[0])
        self.assertEqual(before, f.head(repo))
        self.assertEqual(1, result.stdout.count(f"removed {lock}"))

    def test_a_stale_lock_with_content_is_kept(self):
        """sd:10847 lead review: a lock git wrote an index into holds a
        change it never renamed into place; removing it loses that.
        Only a 0-byte lock is removed; this one is named for a hand mv
        aside, never an rm, which would lose that index (sd:11719)."""
        line, lock = self.locked_refresh(content="DIRC pending index\n")
        self.assertIn(f"mv -n '{lock}' '{lock}.saved'", line)
        self.assertNotIn("rm '", line)
        self.assertNotIn("removed", line)

    def test_a_held_index_lock_names_its_pids_and_no_rm(self):
        line, lock = self.locked_refresh(lsof="#!/bin/sh\nprintf 'p41\\nf3\\np57\\nf4\\n'\n")
        self.assertIn("held by pid 41 57: let it end", line)
        self.assertNotIn("rm '", line)

    def test_only_proof_of_a_stale_lock_earns_the_rm_line(self):
        """sd:10796 review, the class: the rm line asks the operator to
        delete a lock, so every reading it rests on must be a positive
        answer. A lookup that failed, said nothing, could not see the
        holder, or read another lock than the one named gives no rm."""
        touch = '#!/bin/sh\nfor a; do f=$a; done\n%s\necho "lsof: no file use located: $f" >&2\nexit 1\n'
        other_uid = ('#!/bin/sh\ncase "$*" in *index.lock*) ;; *) exit 1 ;; esac\n'
                     f'echo "{int(time.time()) - 7200} 4242"\n')
        cases = {
            # lsof -t turns warnings off, so an error looked like no match.
            "silent exit 1": dict(lsof="#!/bin/sh\nexit 1\n"),
            "error text": dict(lsof="#!/bin/sh\necho 'lsof: status error' >&2\nexit 1\n"),
            "odd exit": dict(lsof="#!/bin/sh\nexit 2\n"),
            "not found": dict(lsof="#!/bin/sh\nexit 127\n"),
            "exit 0, no pid": dict(lsof="#!/bin/sh\nexit 0\n"),
            "exit 0, no number": dict(lsof="#!/bin/sh\necho pabc\n"),
            "another file named": dict(
                lsof='#!/bin/sh\necho "lsof: no file use located: /elsewhere" >&2\nexit 1\n'),
            # A git that just took the lock, or wrote it between the reads.
            "a minute old": dict(age=60),
            "from the future": dict(age=-3600),
            "rewritten during the lookup": dict(lsof=touch % 'touch "$f"'),
            "replaced during the lookup": dict(
                lsof=touch % 'rm "$f"; : > "$f"; touch -t 202001010000 "$f"'),
            # lsof lists this user's processes alone.
            "another user's lock": dict(stubs={"stat": other_uid}),
            "no stat answer": dict(stubs={"stat": "#!/bin/sh\nexit 1\n"}),
            "a stat answer that is no number": dict(
                stubs={"stat": "#!/bin/sh\necho 'x y'\n"}),
        }
        for name, case in cases.items():
            with self.subTest(name):
                line, lock = self.locked_refresh(**case)
                self.assertIn(f"{lock}", line)
                self.assertNotIn("rm '", line)

    def test_an_ignored_file_origin_now_tracks_fails_the_refresh(self):
        """NEW. `git switch` overwrites an ignored file by default. Refresh
        must not: a local config or data file is often ignored, and origin
        may start tracking its path. The switch refuses, nothing moves, and
        refresh exits 1."""
        f = self.fixture()
        repo = f.repo()
        f.commit(repo, ".gitignore", "local.conf\n", "ignore local.conf")
        f.git(repo, "push", "-q", "origin", "main")
        f.pin(repo)
        before = f.head(repo)
        (repo / "local.conf").write_text("operator value\n")
        f.others += 1
        other = f.tmp / "other" / str(f.others)
        f.git(f.tmp, "clone", "-q", "-b", "main",
              f.git(repo, "remote", "get-url", "origin"), str(other))
        (other / "local.conf").write_text("from origin\n")
        f.git(other, "add", "-f", "local.conf")
        f.git(other, "commit", "-q", "-m", "track local.conf")
        f.git(other, "push", "-q", "origin", "main")

        result = f.run("refresh", expect=1)

        self.assertIn("switch to origin/main", result.stdout)
        self.assertEqual("operator value\n", (repo / "local.conf").read_text())
        self.assertEqual(before, f.head(repo))

    def test_a_checkout_with_submodules_is_refused(self):
        """NEW. `git submodule update` has no way to keep an ignored file a
        submodule checkout would overwrite, so refresh moves no checkout
        whose current or target commit holds a submodule."""
        f = self.fixture()
        repo = f.repo()
        f.pin(repo)
        before = f.head(repo)
        f.others += 1
        other = f.tmp / "other" / str(f.others)
        f.git(f.tmp, "clone", "-q", "-b", "main",
              f.git(repo, "remote", "get-url", "origin"), str(other))
        f.git(other, "update-index", "--add", "--cacheinfo",
              f"160000,{before},sub")
        f.git(other, "commit", "-q", "-m", "add a submodule")
        f.git(other, "push", "-q", "origin", "main")

        result = f.run("refresh", expect=1)

        self.assertIn("submodule", result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual([], [c for c in f.git_verbs() if c.startswith("submodule")])

    def test_refresh_prints_the_migrate_remedy_when_the_schema_changes(self):
        """NEW. A new SCHEMA_VERSION in the pack's lib/sd_db needs a migrate
        (sd:3279: the pack owns sd_db). Refresh names the pack's bin/sd-db
        steps and runs none of them."""
        f = self.fixture()
        repo = f.repo()
        schema = "lib/sd_db/schema.py"
        (repo / "lib" / "sd_db").mkdir(parents=True)
        f.commit(repo, schema, "SCHEMA_VERSION = 24\n", "schema 24")
        f.git(repo, "push", "-q", "origin", "main")
        f.pin(repo)
        f.advance_origin(repo, path=schema, content="SCHEMA_VERSION = 25\n")

        result = f.run("refresh", expect=0)

        self.assertIn("SCHEMA_VERSION 24 -> 25", result.stdout)
        self.assertIn(f"{repo}/bin/sd-db backup", result.stdout)
        self.assertIn(f"{repo}/bin/sd-db migrate", result.stdout)
        migrates = [c for c in f.git_verbs() if "migrate" in c]
        self.assertEqual([], migrates)

    def test_refresh_is_quiet_about_an_unchanged_schema(self):
        """NEW. No migrate remedy when SCHEMA_VERSION did not move."""
        f = self.fixture()
        repo = f.repo()
        schema = "lib/sd_db/schema.py"
        (repo / "lib" / "sd_db").mkdir(parents=True)
        f.commit(repo, schema, "SCHEMA_VERSION = 24\n", "schema 24")
        f.git(repo, "push", "-q", "origin", "main")
        f.pin(repo)
        f.advance_origin(repo)

        result = f.run("refresh", expect=0)

        self.assertNotIn("migrate", result.stdout)


class ConsumersTest(unittest.TestCase):
    """sd:3279: refresh stops the hub's sd_db consumers before it moves the
    pack or system, and starts them once the database's schema is the pack
    lib's. Each imports lazily, so a running one would load new modules
    into an old process. Design D2 steps 1 and 5."""

    def setUp(self):
        self.f = PinFixture()
        self.addCleanup(self.f.destroy)
        self.pack = self.f.repo("a/pack")
        (self.pack / "bin").mkdir()
        (self.pack / "lib/sd_db").mkdir(parents=True)
        self.f.commit(self.pack, "bin/sd_install.py", "", "installer")
        self.f.commit(self.pack, "lib/sd_db/schema.py", "SCHEMA_VERSION = 5\n", "schema 5")
        self.f.git(self.pack, "push", "-q", "origin", "main")
        self.f.pin(self.pack)
        self.new = self.f.advance_origin(self.pack)
        self.schema(5)
        self.load(SERVE, DASHBOARD)
        self.stopped = self.f.tmp / "state/repo-sync/refresh-stopped"

    def schema(self, version):
        # The sqlite3 CLI, as refresh reads it: only sd_db opens the store from Python.
        subprocess.run(["sqlite3", str(self.f.database), f"PRAGMA user_version = {version}"], check=True)

    def load(self, *labels):
        for label in labels:
            (self.f.launchd / label).touch()

    def loaded(self):
        return sorted(p.name for p in self.f.launchd.iterdir() if p.suffix != ".pending")

    def test_consumers_stop_before_the_move_and_start_after_it(self):
        self.f.run("refresh", expect=0)
        self.assertEqual([f"launchctl bootout {SERVE}", f"launchctl bootout {DASHBOARD}",
                          f"-C {self.pack} setup",
                          f"launchctl bootstrap {SERVE}", f"launchctl bootstrap {DASHBOARD}"],
                         self.f.make_calls())
        self.assertEqual(self.new, self.f.head(self.pack))
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())

    def test_a_database_at_another_schema_leaves_them_stopped_until_a_rerun(self):
        self.schema(4)
        result = self.f.run("refresh", expect=1)
        self.assertEqual([], self.loaded())
        self.assertIn("database schema 4, the pack's lib/ 5", result.stdout)
        self.assertIn(f"{self.pack}/bin/sd-db migrate", result.stdout)
        self.assertEqual(f"{SERVE}\n{DASHBOARD}\n", self.stopped.read_text())
        self.schema(5)
        self.f.run("refresh", expect=0)
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())

    def test_a_stop_that_fails_moves_nothing_and_starts_the_stopped_one_again(self):
        before = self.f.head(self.pack)
        result = self.f.run("refresh", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootout {DASHBOARD}"})
        self.assertIn("nothing moved", result.stdout)
        self.assertEqual(before, self.f.head(self.pack))
        self.assertNotIn(f"-C {self.pack} setup", self.f.make_calls())
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        # Its bootout fails again on start, so it stays listed for the next refresh.
        self.assertEqual(f"{DASHBOARD}\n", self.stopped.read_text())

    def test_a_move_that_fails_still_starts_them(self):
        self.f.run("refresh", expect=1, extra_env={"MAKE_RC": "2"})
        self.assertEqual([DASHBOARD, SERVE], self.loaded())

    def test_a_start_that_fails_stays_listed_for_the_rerun(self):
        result = self.f.run("refresh", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootstrap {SERVE}"})
        self.assertIn(f"bootstrap {SERVE}", result.stdout)
        self.assertEqual([], self.loaded())
        self.assertEqual(f"{SERVE}\n{DASHBOARD}\n", self.stopped.read_text())
        self.f.run("refresh", expect=0)
        self.assertEqual([DASHBOARD, SERVE], self.loaded())

    def test_a_refresh_killed_between_stop_and_start_is_finished_by_the_next(self):
        # The state a kill after both bootouts leaves: both listed, neither loaded.
        for label in (SERVE, DASHBOARD):
            (self.f.launchd / label).unlink()
        self.stopped.parent.mkdir(parents=True)
        self.stopped.write_text(f"{SERVE}\n{DASHBOARD}\n")
        self.f.run("refresh", expect=0)
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())

    # Round 2, class: a launchd state refresh assumed and never confirmed.

    def test_the_move_waits_until_launchd_has_unloaded_them(self):
        seen = self.f.tmp / "seen"
        self.f.run("refresh", expect=0, extra_env={
            "LAUNCHCTL_UNLOAD_DELAY": "3", "MAKE_HOOK": f'ls "$LAUNCHD_STATE" > {seen}'})
        self.assertEqual("", seen.read_text())
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())

    def test_an_unload_that_never_comes_moves_nothing_and_keeps_the_record(self):
        self.f.no_pause()
        before = self.f.head(self.pack)
        result = self.f.run("refresh", expect=1, extra_env={"LAUNCHCTL_UNLOAD_DELAY": "100000"})
        self.assertIn(f"{SERVE} did not unload", result.stdout)
        self.assertIn("nothing moved", result.stdout)
        self.assertEqual(before, self.f.head(self.pack))
        self.assertNotIn(f"-C {self.pack} setup", self.f.make_calls())
        self.assertIn(SERVE, self.stopped.read_text())

    def test_a_print_that_fails_is_no_answer_and_moves_nothing(self):
        before = self.f.head(self.pack)
        result = self.f.run("refresh", expect=1, extra_env={"LAUNCHCTL_PRINT_FAIL": DASHBOARD})
        self.assertIn(f"launchctl print {DASHBOARD}", result.stdout)
        self.assertEqual(before, self.f.head(self.pack))

    def test_a_listed_consumer_still_loaded_is_restarted_not_counted(self):
        # A registration that outlived its bootout, or a refresh killed after
        # the list write and before the bootout: still the old process.
        self.stopped.parent.mkdir(parents=True)
        self.stopped.write_text(f"{SERVE}\n{DASHBOARD}\n")
        other = self.f.repo("a/other")
        self.f.run("refresh", str(other), expect=0)
        self.assertEqual([f"launchctl bootout {SERVE}", f"launchctl bootstrap {SERVE}",
                          f"launchctl bootout {DASHBOARD}", f"launchctl bootstrap {DASHBOARD}"],
                         self.f.make_calls())
        self.assertFalse(self.stopped.exists())

    def test_a_bootstrap_that_loads_nothing_keeps_the_record(self):
        self.f.no_pause()
        result = self.f.run("refresh", expect=1, extra_env={"LAUNCHCTL_NO_LOAD": SERVE})
        self.assertIn(f"{SERVE} did not load", result.stdout)
        self.assertIn(SERVE, self.stopped.read_text())

    # sd:3535: three rows the D2 failure table lacked. Row 1, another
    # checkout's failure withholding hub-pin, is in test_follow.HubPushTest.

    def test_a_refused_refresh_never_stops_the_services(self):
        """NEW (sd:3535 row 2). Every check and fetch runs before the stop: a
        dirty pack or a fetch that fails moves nothing and costs no outage."""
        before = self.f.head(self.pack)
        (self.pack / "README").write_text("local edit\n")
        result = self.f.run("refresh", expect=1)
        self.assertIn("has uncommitted changes", result.stdout)
        (self.pack / "README").unlink()
        self.f.git(self.pack, "checkout", "-q", "--", "README")
        self.f.wrap_git("before", "*fetch*", 'echo "fetch: no network" >&2; exit 1')
        result = self.f.run("refresh", expect=1)
        self.assertIn("!!! failed: fetch in", result.stdout)
        self.assertEqual([], [c for c in self.f.make_calls() if c.startswith("launchctl")])
        self.assertEqual(before, self.f.head(self.pack))
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())

    def test_the_fetch_runs_before_the_stop(self):
        """NEW (sd:3535 row 2). A refresh that moves still fetches first,
        while the services serve, so the fetch's wall time is no downtime."""
        self.f.wrap_git("before", "*fetch*", f'echo fetch >> "{self.f.make_log}"')
        self.f.run("refresh", expect=0)
        calls = self.f.make_calls()
        self.assertLess(len(calls) - 1 - calls[::-1].index("fetch"), calls.index(f"launchctl bootout {SERVE}"))
        self.assertEqual(self.new, self.f.head(self.pack))

    def test_a_refresh_killed_in_the_plan_stopped_and_moved_nothing(self):
        """NEW (sd:3535 row 2). The plan lives in the run's temp folder: a
        kill during the pack's fetch leaves the services up and every checkout
        where it was, and the next refresh moves as if none ran."""
        before = self.f.head(self.pack)
        self.f.wrap_git("before", f"*{self.pack}*fetch*", 'kill -KILL $PPID')
        self.f.run("refresh", expect=None)
        self.assertEqual(before, self.f.head(self.pack))
        self.assertEqual([DASHBOARD, SERVE], self.loaded())
        self.assertFalse(self.stopped.exists())
        self.assertFalse((self.f.tmp / "state/repo-sync/refresh-intent").exists())
        self.f.wrap_git("before", "no-match", ":")
        self.f.run("refresh", expect=0)
        self.assertEqual(self.new, self.f.head(self.pack))
        self.assertEqual([DASHBOARD, SERVE], self.loaded())

    def test_a_database_above_the_library_moves_nothing_and_names_the_way_out(self):
        """NEW (sd:3535 row 3). A database restored from a newer backup is
        above the pack's lib/ at the target; no migrate goes down, so the
        refresh moves nothing and names pinning forward or an older backup,
        not a migrate."""
        before = self.f.head(self.pack)
        self.schema(6)
        result = self.f.run("refresh", expect=1)
        self.assertIn("is at schema 6, above the 5 of the pack's lib/ at origin/main; nothing moved", result.stdout)
        self.assertIn(f"no migrate goes down: move the default branch of {self.pack}'s origin to a commit whose "
                      "lib/ is at schema 6 or later, or restore a backup at schema 5 with the sd-db of a pack whose "
                      "lib/ is at schema 5, then refresh again\n", result.stdout)
        self.assertNotIn("sd-db migrate", result.stdout)
        self.assertEqual(before, self.f.head(self.pack))
        self.assertNotIn(f"-C {self.pack} setup", self.f.make_calls())
        self.assertFalse((self.f.tmp / "state/repo-sync/refresh-intent").exists())

    def test_a_refresh_of_no_hub_checkout_stops_nothing(self):
        other = self.f.repo("a/other")
        self.f.pin(other)
        self.f.advance_origin(other)
        self.f.run("refresh", str(other), expect=0)
        self.assertEqual([], [c for c in self.f.make_calls() if c.startswith("launchctl")])


if __name__ == "__main__":
    unittest.main()
