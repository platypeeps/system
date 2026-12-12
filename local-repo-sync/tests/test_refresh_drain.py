"""Tests for the lane drain in front of `repo-sync.sh refresh` (sd:3099).

Before refresh moves a pinned checkout, `refresh_drain.py` takes every
lane's `runner.lock` under the lane root and waits for the gate holders it
found to end (sd:3265). While
it holds a lock, that lane's `lane run` exits at once. The lane root here is
a fixture folder with real lock files, `sd` is the stub in `test_pinned.py`,
and the test holds a lock from a separate process, as a runner would.

Each case names its kind, as in `test_repo_sync.py`. The cases here are all
NEW: written before the drain existed and seen to fail against the script
without it.
"""

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_pinned import PinFixture  # noqa: E402
from test_repo_sync import FOLDER  # noqa: E402

HOLDER = """
import fcntl, sys, time
handle = open(sys.argv[1], "a")
fcntl.flock(handle, fcntl.LOCK_EX)
print("locked", flush=True)
time.sleep(float(sys.argv[2]))
"""

PROBE = """
import fcntl, sys
handle = open(sys.argv[1], "a")
try:
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("free")
except BlockingIOError:
    print("held")
"""

# Another post-merge's deferral: it reads the marker under the lock, then,
# once told, writes it back with its own path added and lets the lock go.
WRITER = """
import fcntl, os, pathlib, sys
marker = pathlib.Path(sys.argv[1])
lock = open(str(marker) + ".lock", "a")
fcntl.flock(lock, fcntl.LOCK_EX)
seen = marker.read_text().splitlines() if marker.exists() else []
print("locked", flush=True)
sys.stdin.readline()
tmp = marker.with_name("writer.tmp")
tmp.write_text("".join(line + "\\n" for line in sorted(set(seen) | {sys.argv[2]})))
os.replace(tmp, marker)
"""

# Answers `sd gate status --json` busy for the first two calls, then idle.
GATE_BUSY_TWICE = """
n=$(cat "$GATE_COUNT" 2>/dev/null || echo 0)
echo $((n + 1)) > "$GATE_COUNT"
if [ "$n" -lt 2 ]; then
  echo '{"holders": [{"pid": 1}], "waiters": []}'
else
  echo '{"holders": [], "waiters": []}'
fi
"""


def until(check, what, seconds=20):
    """Poll `check` until it is true; past `seconds`, fail naming `what`."""
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


class DrainFixture(PinFixture):
    def __init__(self):
        super().__init__()
        self.probe = self.tmp / "probe.py"
        self.probe.write_text(PROBE)

    def lane(self, name):
        lock = self.lanes / name / "lane" / "queue" / "runner.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        return lock

    def hold(self, lock, seconds):
        """Hold `lock` from another process for `seconds`, as a runner does."""
        proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(lock), str(seconds)],
                                stdout=subprocess.PIPE, text=True)
        self.assert_line(proc.stdout.readline(), "locked")
        return proc

    def start(self, *args, extra_env=None):
        """Start repo-sync.sh `args` with `run`'s environment and return the
        process, its stderr merged into its stdout; `run` waits for the end."""
        self.started = True
        try:
            return self.run(*args, expect=None, extra_env=extra_env)
        finally:
            self.started = False

    @staticmethod
    def assert_line(line, want):
        if line.strip() != want:
            raise AssertionError(f"wanted {want!r}, got {line!r}")

    def state(self, lock):
        out = subprocess.run([sys.executable, str(self.probe), str(lock)],
                             capture_output=True, text=True, check=True)
        return out.stdout.strip()

    def pinned_behind(self, rel="a/proj"):
        repo = self.repo(rel)
        self.pin(repo)
        before = self.head(repo)
        new = self.advance_origin(repo)
        return repo, before, new

    def pinned_pack(self):
        pack = self.repo("a/pack")
        (pack / "bin").mkdir()
        self.commit(pack, "bin/sd_install.py", "", "installer")
        self.git(pack, "push", "-q", "origin", "main")
        self.pin(pack)
        new = self.advance_origin(pack)
        return pack, new


class DrainTest(unittest.TestCase):
    def fixture(self):
        f = DrainFixture()
        self.addCleanup(f.destroy)
        return f

    def holder(self, f, lock, seconds):
        proc = f.hold(lock, seconds)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        return proc

    def test_the_bound_is_45_minutes_for_locks_and_gate_together(self):
        """NEW. Operator ruling: one 45-minute bound covers the lock wait and
        the gate wait together, and help says so."""
        f = self.fixture()
        sys.path.insert(0, str(FOLDER))
        try:
            import refresh_drain
        finally:
            sys.path.remove(str(FOLDER))
        self.assertEqual(45 * 60, refresh_drain.DEFAULT_WAIT)
        help_text = " ".join(f.run("help").stdout.split())
        self.assertIn("45 minutes in total for the lane locks and the gate together", help_text)

    def test_a_held_lock_makes_refresh_wait_then_proceed(self):
        """NEW. A busy lane holds its runner lock; refresh says it waits on
        that lane, and moves the checkout once the runner lets go.
        REGRESSION (sd:7339): the runner held the lock for a fixed 2 s, and
        on a loaded machine the drain reached the lock after that, found it
        free and printed no wait. The runner now lets go only once the
        refresh has said it waits."""
        f = self.fixture()
        repo, before, new = f.pinned_behind()
        lock = f.lane("busy-repo")
        runner = self.holder(f, lock, 600)
        refresh = f.start("refresh")
        self.addCleanup(lambda: (refresh.kill(), refresh.wait(), refresh.stdout.close()))
        lines = []

        def read():
            for line in refresh.stdout:
                lines.append(line)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        want = "waiting for lane busy-repo"
        until(lambda: refresh.poll() is not None or any(want in line for line in lines),
              f"refresh to print {want!r}", seconds=120)
        if refresh.poll() is not None:
            reader.join(60)  # it ended without the line: show all it said

        self.assertIn(want, "".join(lines))
        self.assertEqual(before, f.head(repo))
        runner.kill()
        runner.wait()
        code = refresh.wait(timeout=120)
        reader.join(60)
        self.assertEqual(0, code, "".join(lines))
        self.assertEqual(new, f.head(repo))

    def test_a_lock_held_past_the_bound_refuses_and_moves_nothing(self):
        """NEW. The wait is bounded. Past it, refresh names the busy lane,
        moves nothing, exits 1, and leaves no lock taken."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        free = f.lane("a-idle-repo")
        busy = f.lane("busy-repo")
        proc = self.holder(f, busy, 30)

        result = f.run("refresh", expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "2"})

        self.assertIn("busy-repo", result.stdout + result.stderr)
        self.assertIn("nothing moved", result.stdout + result.stderr)
        self.assertEqual(before, f.head(repo))
        self.assertEqual("free", f.state(free))
        proc.kill()
        proc.wait()
        self.assertEqual("free", f.state(busy))

    def test_a_lane_run_during_the_refresh_finds_the_lock_held(self):
        """NEW. While the refresh steps run, each lane's runner lock is held,
        so `lane run` (which tries it once) exits at once."""
        f = self.fixture()
        pack, new = f.pinned_pack()
        lock = f.lane("some-repo")
        hook = f'{sys.executable} {f.probe} {lock} >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("held\n", (f.tmp / "during").read_text())
        self.assertEqual(new, f.head(pack))
        self.assertEqual("free", f.state(lock))

    def test_kill_9_of_the_helper_leaves_the_locks_held_until_the_child_ends(self):
        """NEW (review round 4). The refresh child holds the locks too: kill -9
        of the helper mid-refresh leaves them held until the child exits."""
        f = self.fixture()
        f.pinned_pack()
        lock = f.lane("some-repo")
        during = f.tmp / "during"
        # make's parent is the refresh shell; that shell's parent is the helper.
        # Anything else is not the helper, and is left alone.
        hook = (f'helper=$(ps -o ppid= -p $PPID | tr -d " "); '
                f'case "$(ps -o command= -p "$helper")" in */local-repo-sync/refresh_drain.py*) ;; '
                f'*) echo nohelper >> {during}; exit 0 ;; esac; '
                f'kill -9 "$helper"; sleep 0.2; '
                f'{sys.executable} {f.probe} {lock} >> {during}')

        f.run("refresh", expect=None, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("held\n", during.read_text())
        self.assertEqual("free", f.state(lock))

    def test_git_in_the_refresh_leaves_no_process_behind(self):
        """NEW (review round 4). A detached gc or maintenance run, or an
        fsmonitor daemon, would hold the inherited locks after the refresh;
        the child's git runs each in the foreground or not at all."""
        f = self.fixture()
        f.pinned_pack()
        during = f.tmp / "during"
        hook = "; ".join(f"git config --get {key} >> {during}"
                         for key in ("gc.autoDetach", "maintenance.autoDetach", "core.fsmonitor"))

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("false\nfalse\nfalse\n", during.read_text())

    def test_the_gate_wait_waits_for_a_holder_from_before(self):
        """NEW, changed by sd:3265. With every lock held, refresh waits until
        each holder `sd gate status --json` showed then has ended."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text(GATE_BUSY_TWICE)

        result = f.run("refresh", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "GATE_COUNT": str(f.tmp / "gate.count")})

        self.assertIn("waiting for the gate: 1 holder(s) that started before the lanes were held (pid 1)",
                      result.stdout)
        # Two busy, one idle; the next pass takes no lock, so it checks no gate.
        self.assertEqual("3", (f.tmp / "gate.count").read_text().strip())
        self.assertEqual(new, f.head(repo))

    def test_a_busy_gate_past_the_bound_refuses(self):
        """NEW. A gate holder that stays refuses like a busy lane."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text("echo '{\"holders\": [{\"slot\": 1, \"pid\": 7, \"since\": \"t0\"}], "
                          "\"waiters\": []}'\n")

        result = f.run("refresh", expect=1, extra_env={
            "SD_GATE_SCRIPT": str(script), "REPO_SYNC_DRAIN_WAIT": "2"})

        self.assertIn("gate", result.stdout + result.stderr)
        self.assertIn("nothing moved", result.stdout + result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_lanes_only_moves_past_a_gate_run_by_hand(self):
        """NEW, sd:5799. With REPO_SYNC_LANES_ONLY=1, as `make post-merge`
        sets it, refresh waits on the lanes alone, as follow does (sd:4046):
        a gate left once every lane lock is held was run by hand."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text("echo '{\"holders\": [{\"slot\": 1, \"pid\": 7, \"since\": \"t0\"}], "
                          "\"waiters\": []}'\n")

        result = f.run("refresh", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1"})

        self.assertIn("gates not waited on", result.stdout)
        self.assertNotIn("waiting for the gate", result.stdout)
        self.assertEqual(new, f.head(repo))

    def test_lanes_only_still_waits_on_a_busy_lane_within_the_bound(self):
        """NEW, sd:5799. The switch skips the gate wait only: a lane's runner
        lock still holds refresh, bounded by REPO_SYNC_DRAIN_WAIT. With no
        path there is nothing to defer (sd:13508), so it refuses."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 30)

        result = f.run("refresh", expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1"})

        self.assertIn("busy-repo", result.stdout + result.stderr)
        self.assertIn("nothing moved", result.stdout + result.stderr)
        self.assertEqual(before, f.head(repo))
        self.assertFalse(self.marker(f).exists())
        proc.kill()
        proc.wait()

    @staticmethod
    def marker(f):
        return f.tmp / "state" / "repo-sync" / "refresh-deferred"

    def pending(self, f):
        """Every path still waiting for a replay: the marker and each taken file."""
        found = set()
        for path in self.marker(f).parent.glob("refresh-deferred*"):
            if path.name in ("refresh-deferred", "refresh-deferred.run") or ".taken." in path.name:
                found |= set(path.read_text().splitlines())
        return found

    @staticmethod
    def replayer(f, loaded=True):
        """Install the follow job's plist and load it, as the hub's cron
        stage does; with `loaded` false, the plist alone."""
        label = "local.system-tools.cron.repo-sync-follow"
        plist = f.tmp / "home" / "Library" / "LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_text("<plist/>\n")
        if loaded:
            (f.launchd / label).touch()
        return label

    def replay_env(self, f, **extra):
        """`make -C <path> post-merge` as the stub runs it: the lanes-only
        refresh, then one later step that records the checkout's head."""
        steps = f.tmp / "steps.log"
        hook = ('case "$*" in *post-merge*) REPO_SYNC_LANES_ONLY=1 REPO_SYNC_DRAIN_WAIT=2 '
                f'sh "{f.folder / "repo-sync.sh"}" refresh "$2" || exit $?; '
                f'echo "$2 $(git -C "$2" rev-parse HEAD)" >> "{steps}" ;; esac')
        return {"REPO_SYNC_DRAIN_WAIT": "2", "MAKE_HOOK": hook, **extra}, steps

    def test_a_post_merge_refresh_defers_past_an_unrelated_busy_lane(self):
        """NEW, sd:13508. `make post-merge` refreshes its own checkout with
        REPO_SYNC_LANES_ONLY=1; a busy lane of another repository made it
        fail and file a post-merge note. It now records the path, moves
        nothing and exits 0."""
        f = self.fixture()
        self.replayer(f)
        repo, before, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 30)

        result = f.run("refresh", str(repo), expect=0,
                       extra_env={"REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1"})

        self.assertIn("deferred, nothing moved", result.stdout)
        self.assertIn("busy-repo", result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual([str(repo)], self.marker(f).read_text().splitlines())
        proc.kill()
        proc.wait()

    def test_with_no_follow_job_installed_a_busy_lane_still_refuses(self):
        """NEW, review of sd:13508. The hub's documented roster had no job to
        replay a deferral, so a deferred post-merge reported success and
        nothing ever moved the checkout. With no follow job installed it
        refuses as before, and the lane files its note."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 30)

        result = f.run("refresh", str(repo), expect=1,
                       extra_env={"REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1"})

        self.assertIn("refused, nothing moved", result.stderr)
        self.assertIn("no repo-sync-follow job is installed", result.stderr)
        self.assertFalse(self.marker(f).exists())
        self.assertEqual(before, f.head(repo))
        proc.kill()
        proc.wait()

    def test_a_follow_job_launchd_does_not_hold_replays_nothing_so_it_refuses(self):
        """NEW, round 3 of sd:13508. The gate read the plist file alone: a
        job booted out, or one launchd gives no answer for, replays nothing
        either, so a deferral there was a success nothing completed."""
        for case, env in (("unloaded", {}),
                          ("no answer", {"LAUNCHCTL_PRINT_FAIL": "local.system-tools.cron.repo-sync-follow"})):
            with self.subTest(case=case):
                f = self.fixture()
                label = self.replayer(f, loaded=case == "no answer")
                self.assertEqual("local.system-tools.cron.repo-sync-follow", label)
                repo, before, _ = f.pinned_behind()
                proc = self.holder(f, f.lane("busy-repo"), 30)

                result = f.run("refresh", str(repo), expect=1, extra_env={
                    "REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1", **env})

                self.assertIn("refused, nothing moved", result.stderr)
                self.assertIn("no repo-sync-follow job is installed", result.stderr)
                self.assertFalse(self.marker(f).exists())
                self.assertEqual(before, f.head(repo))
                proc.kill()
                proc.wait()

    def test_a_queue_follow_cannot_read_is_kept_and_fails_follow(self):
        """NEW, round 4 of sd:13508. The loop read the taken file through a
        here-document, which hides a failed read: with no path read, follow
        deleted the queue and passed, and the acknowledged request was gone."""
        f = self.fixture()
        self.replayer(f)
        repo, before, _ = f.pinned_behind()
        left = self.marker(f).with_name("refresh-deferred.run")
        left.parent.mkdir(parents=True)
        left.write_text(f"{repo}\n")
        sort = f.bin / "sort"
        sort.write_text('#!/bin/sh\ncase "$*" in *refresh-deferred*) exit 2 ;; esac\nexec /usr/bin/sort "$@"\n')
        sort.chmod(0o755)

        result = f.run("follow", expect=1)

        self.assertIn("cannot read", result.stdout + result.stderr)
        self.assertEqual({str(repo)}, self.pending(f))
        self.assertEqual(before, f.head(repo))
        self.assertEqual([], f.make_calls())
        sort.unlink()
        env, _ = self.replay_env(f)
        f.run("follow", expect=0, extra_env=env)
        self.assertEqual(set(), self.pending(f))

    def test_a_run_file_in_the_first_queue_format_is_still_replayed(self):
        """NEW, round 3 of sd:13508. The first format kept the paths a
        follow had taken in `refresh-deferred.run`; the loop that replaced
        it read only `.taken.<pid>` files and left such a file for ever."""
        f = self.fixture()
        self.replayer(f)
        repo, _, new = f.pinned_behind()
        left = self.marker(f).with_name("refresh-deferred.run")
        left.parent.mkdir(parents=True)
        left.write_text(f"{repo}\n")
        env, steps = self.replay_env(f)

        f.run("follow", expect=0, extra_env=env)

        self.assertIn(f"-C {repo} post-merge", f.make_calls())
        self.assertEqual(new, f.head(repo))
        self.assertEqual([f"{repo} {new}"], steps.read_text().splitlines())
        self.assertFalse(left.exists())
        self.assertEqual(set(), self.pending(f))

    def test_a_refresh_without_lanes_only_still_refuses_a_busy_lane(self):
        """NEW, sd:13508. Only the post-merge switch defers: a hand refresh
        still refuses, naming the lane."""
        f = self.fixture()
        self.replayer(f)
        repo, before, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 30)

        result = f.run("refresh", str(repo), expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "2"})

        self.assertIn("refused, nothing moved", result.stderr)
        self.assertFalse(self.marker(f).exists())
        self.assertEqual(before, f.head(repo))
        proc.kill()
        proc.wait()

    def test_follow_replays_the_whole_post_merge_at_the_next_gap(self):
        """NEW, review of sd:13508. follow replays `make -C <path>
        post-merge`, so the steps after the refresh (the agent prompt
        refresh, the health check) run on the new revision, not only the
        refresh; the marker goes."""
        f = self.fixture()
        self.replayer(f)
        repo, _, new = f.pinned_behind()
        f.lane("busy-repo")
        self.marker(f).parent.mkdir(parents=True)
        self.marker(f).write_text(f"{repo}\n")
        env, steps = self.replay_env(f)

        result = f.run("follow", expect=0, extra_env=env)

        self.assertIn(f"-C {repo} post-merge", f.make_calls())
        self.assertIn("replaying the post-merge", result.stdout)
        self.assertEqual(new, f.head(repo))
        self.assertEqual([f"{repo} {new}"], steps.read_text().splitlines())
        self.assertEqual(set(), self.pending(f))

    def test_a_lane_still_busy_keeps_the_deferral_and_follow_passes(self):
        f = self.fixture()
        self.replayer(f)
        repo, before, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 30)
        self.marker(f).parent.mkdir(parents=True)
        self.marker(f).write_text(f"{repo}\n")
        env, _ = self.replay_env(f)

        result = f.run("follow", expect=0, extra_env=env)

        self.assertIn("deferred, nothing moved", result.stdout)
        self.assertEqual(before, f.head(repo))
        self.assertEqual({str(repo)}, self.pending(f))
        proc.kill()
        proc.wait()

    def test_a_failed_replay_keeps_the_path_and_fails_follow(self):
        f = self.fixture()
        self.replayer(f)
        repo, _, new = f.pinned_behind()
        self.marker(f).parent.mkdir(parents=True)
        self.marker(f).write_text(f"{repo}\n")

        result = f.run("follow", expect=None, extra_env={"MAKE_RC": "2"})

        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual({str(repo)}, self.pending(f))
        env, _ = self.replay_env(f)
        f.run("follow", expect=0, extra_env=env)
        self.assertEqual(new, f.head(repo))
        self.assertEqual(set(), self.pending(f))

    def test_a_taken_file_a_killed_follow_left_is_taken_up(self):
        f = self.fixture()
        self.replayer(f)
        repo, _, new = f.pinned_behind()
        left = self.marker(f).with_name("refresh-deferred.taken.99999")
        left.parent.mkdir(parents=True)
        left.write_text(f"{repo}\n")
        env, _ = self.replay_env(f)

        f.run("follow", expect=0, extra_env=env)

        self.assertEqual(new, f.head(repo))
        self.assertEqual(set(), self.pending(f))

    # A post-merge deferring while follow works: the writer replaces the
    # marker through a temp file and a rename, as refresh_drain.py does.
    RACE = """#!/bin/sh
case " $* " in *refresh-deferred*)
  if [ ! -e "$RACE_FLAG" ] && {{ [ -z "$RACE_ON" ] || case " $* " in *"$RACE_ON"*) true ;; *) false ;; esac; }}; then
    : > "$RACE_FLAG"
    printf '%s\\n' "$RACE_PATH" > "$RACE_MARKER.w" && {mv} "$RACE_MARKER.w" "$RACE_MARKER"
  fi ;;
esac
exec {real} "$@"
"""

    def race(self, f, tool, on=""):
        real = shutil.which(tool)
        (f.bin / tool).write_text(self.RACE.format(mv=shutil.which("mv"), real=real))
        (f.bin / tool).chmod(0o755)
        return {"RACE_FLAG": str(f.tmp / "race-flag"), "RACE_MARKER": str(self.marker(f)),
                "RACE_PATH": str(f.tmp / "landed-meanwhile"), "RACE_ON": on}

    def test_a_deferral_that_lands_while_follow_takes_the_marker_is_kept(self):
        """NEW, review of sd:13508. follow took the marker as a copy and a
        delete; a post-merge that deferred between the two lost its path to
        the delete. The marker now moves by one rename."""
        f = self.fixture()
        self.replayer(f)
        repo, _, new = f.pinned_behind()
        self.marker(f).parent.mkdir(parents=True)
        self.marker(f).write_text(f"{repo}\n")
        env, _ = self.replay_env(f)
        env.update(self.race(f, "rm"))
        env.update(self.race(f, "mv"))

        f.run("follow", expect=None, extra_env=env)

        made = [line for line in f.make_calls() if "landed-meanwhile" in line]
        self.assertTrue(made or str(f.tmp / "landed-meanwhile") in self.pending(f),
                        "the path that landed meanwhile was neither replayed nor kept")

    def test_a_failed_replay_never_writes_into_a_marker_a_writer_replaces(self):
        """NEW, review of sd:13508. A failed replay appended its paths to the
        marker; a post-merge replacing the marker meanwhile dropped them
        with the old file. They now stay in follow's own taken file."""
        f = self.fixture()
        self.replayer(f)
        repo, _, _ = f.pinned_behind()
        self.marker(f).parent.mkdir(parents=True)
        self.marker(f).write_text(f"{repo}\n")
        env = self.race(f, "cat", on=".run")
        env["MAKE_RC"] = "2"
        env["MAKE_HOOK"] = ('case "$*" in *post-merge*) '
                            f'REPO_SYNC_LANES_ONLY=1 REPO_SYNC_DRAIN_WAIT=2 sh "{f.folder / "repo-sync.sh"}" '
                            'refresh "$2"; exit 2 ;; esac')

        f.run("follow", expect=None, extra_env=env)

        self.assertIn(str(repo), self.pending(f))

    def test_two_deferrals_at_once_keep_both_paths(self):
        """NEW, review of sd:13508. Two writers each read the marker, then
        replaced it with their own path added: the later dropped the
        earlier's path. A writer now holds the marker's lock throughout."""
        f = self.fixture()
        self.replayer(f)
        repo, _, _ = f.pinned_behind()
        proc = self.holder(f, f.lane("busy-repo"), 60)
        self.marker(f).parent.mkdir(parents=True)
        other = f.tmp / "other-checkout"
        writer = subprocess.Popen([sys.executable, "-c", WRITER, str(self.marker(f)), str(other)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (writer.kill(), writer.wait()))
        f.assert_line(writer.stdout.readline(), "locked")
        refresh = f.start("refresh", str(repo),
                          extra_env={"REPO_SYNC_DRAIN_WAIT": "2", "REPO_SYNC_LANES_ONLY": "1"})
        self.addCleanup(lambda: (refresh.kill(), refresh.wait(), refresh.stdout.close()))
        try:
            refresh.wait(timeout=6)
        except subprocess.TimeoutExpired:
            pass
        writer.communicate("go\n", timeout=20)
        output = refresh.communicate(timeout=60)[0]

        self.assertEqual(0, refresh.returncode, output)
        self.assertEqual(sorted([str(repo), str(other)]), self.marker(f).read_text().splitlines())
        proc.kill()
        proc.wait()

    def test_a_lanes_only_value_other_than_1_refuses(self):
        """NEW, sd:5799. A value the switch does not know is no answer: it
        refuses with nothing moved rather than guess."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()

        result = f.run("refresh", expect=1, extra_env={"REPO_SYNC_LANES_ONLY": "yes"})

        self.assertIn("REPO_SYNC_LANES_ONLY", result.stderr)
        self.assertIn("nothing moved", result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_a_failing_gate_status_refuses(self):
        """NEW. An unreadable gate is not an idle one. The refusal names the
        manual move, for when a broken pack is what breaks `sd`."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text("echo boom >&2; exit 3\n")

        result = f.run("refresh", expect=1, extra_env={"SD_GATE_SCRIPT": str(script)})

        self.assertIn("git -C <checkout> switch --detach origin/main", result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_the_lane_root_setting_is_read_when_no_variable_names_one(self):
        """NEW. As the pack's lane_root(): SD_LANE_ROOT, else the sd.lane_root
        setting, else the state default."""
        f = self.fixture()
        f.pinned_behind()
        other = f.tmp / "configured-lanes"
        lock = other / "set-repo" / "lane" / "queue" / "runner.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        self.holder(f, lock, 30)

        result = f.run("refresh", expect=1, extra_env={
            "SD_LANE_ROOT": None, "SD_LANE_ROOT_SETTING": str(other),
            "REPO_SYNC_DRAIN_WAIT": "1"})

        self.assertIn("set-repo", result.stdout + result.stderr)

    def test_the_state_default_is_the_last_resort(self):
        """NEW. With no variable and no setting, the root is
        $XDG_STATE_HOME/sd/lanes."""
        f = self.fixture()
        f.pinned_behind()
        state = f.tmp / "state"
        lock = state / "sd" / "lanes" / "default-repo" / "lane" / "queue" / "runner.lock"
        lock.parent.mkdir(parents=True)
        lock.touch()
        self.holder(f, lock, 30)

        result = f.run("refresh", expect=1, extra_env={
            "SD_LANE_ROOT": None, "XDG_STATE_HOME": str(state),
            "REPO_SYNC_DRAIN_WAIT": "1"})

        self.assertIn("default-repo", result.stdout + result.stderr)

    def test_a_broken_lane_root_setting_refuses(self):
        """NEW. A setting sd cannot read is not "unset": falling back to the
        default would drain the wrong folder."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()

        result = f.run("refresh", expect=1, extra_env={
            "SD_LANE_ROOT": None, "SD_CONFIG_BROKEN": "1"})

        self.assertIn("sd.lane_root", result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_an_unopenable_lock_refuses(self):
        """NEW. A lock refresh cannot open is a lane it cannot hold."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        lock = f.lane("locked-out")
        lock.chmod(0)
        self.addCleanup(lock.chmod, 0o644)

        result = f.run("refresh", expect=1)

        self.assertIn(str(lock), result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_a_lane_that_appears_during_the_drain_is_held_too(self):
        """NEW. A lane folder made while refresh waits on the gate is held
        before any checkout moves."""
        f = self.fixture()
        pack, new = f.pinned_pack()
        late = f.lanes / "late-repo" / "lane" / "queue" / "runner.lock"
        script = f.tmp / "gate.sh"
        script.write_text(f'mkdir -p {late.parent}; touch {late}\n'
                          'echo \'{"holders": [], "waiters": []}\'\n')
        hook = f'{sys.executable} {f.probe} {late} >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "MAKE_HOOK": hook})

        self.assertEqual("held\n", (f.tmp / "during").read_text())
        self.assertEqual(new, f.head(pack))

    def test_locks_release_after_a_failed_refresh(self):
        """NEW. A refresh step that fails exits 1 with its own message, and
        every lock is free afterwards."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        lock = f.lane("some-repo")
        (repo / "README").write_text("local edit\n")

        result = f.run("refresh", expect=1)

        self.assertIn("uncommitted changes", result.stdout)
        self.assertIn("lanes held", result.stdout)
        self.assertEqual("free", f.state(lock))
        self.assertEqual(before, f.head(repo))


class ExclusionTest(unittest.TestCase):
    """Review round 3: the drain excludes every lane run and gate for the
    whole time the checkouts move. One case per row of the PR's table."""

    def fixture(self):
        f = DrainFixture()
        self.addCleanup(f.destroy)
        return f

    def test_a_signal_to_the_helper_keeps_the_locks_until_the_child_ends(self):
        """NEW. TERM or INT to the helper alone reaches the refresh child,
        and the helper holds every lock until that child has exited."""
        for name in ("TERM", "INT", "HUP"):
            with self.subTest(signal=name):
                f = self.fixture()
                f.pinned_pack()
                lock = f.lane("some-repo")
                during = f.tmp / "during"
                hook = (f'helper=$(ps -o ppid= -p $PPID | tr -d " "); '
                        f'case "$(ps -o command= -p "$helper")" in */local-repo-sync/refresh_drain.py*) ;; '
                        f'*) echo nohelper >> {during}; exit 0 ;; esac; '
                        f'kill -{name} "$helper"; sleep 0.5; '
                        f'{sys.executable} {f.probe} {lock} >> {during}')

                f.run("refresh", expect=None, extra_env={"MAKE_HOOK": hook})

                self.assertEqual("held\n", during.read_text())
                self.assertEqual("free", f.state(lock))

    def test_a_lane_folder_without_a_lock_file_is_held(self):
        """NEW. A lane folder whose runner never ran has no runner.lock yet;
        the drain makes it and holds it, so a first `lane run` exits."""
        f = self.fixture()
        f.pinned_pack()
        (f.lanes / "bare-repo" / "lane").mkdir(parents=True)
        lock = f.lanes / "bare-repo" / "lane" / "queue" / "runner.lock"
        hook = f'mkdir -p {lock.parent}; {sys.executable} {f.probe} {lock} >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("held\n", (f.tmp / "during").read_text())

    def test_a_conf_repo_with_no_lane_folder_is_held(self):
        """NEW. A repository in the conf whose lane never ran has no folder;
        a lane folder is named after the checkout, so the drain makes and
        holds that lock too."""
        f = self.fixture()
        f.pinned_pack()
        lock = f.lanes / "pack" / "lane" / "queue" / "runner.lock"
        hook = f'mkdir -p {lock.parent}; {sys.executable} {f.probe} {lock} >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("held\n", (f.tmp / "during").read_text())

    def test_a_registered_repo_with_no_lane_folder_is_held(self):
        """NEW (review round 4). A repository in the registry (`sd-db repo
        list`, which `lane run --hosted` reads) and not in the conf, whose
        lane never ran: the drain makes and holds its lock, named after the
        checkout's folder."""
        f = self.fixture()
        f.pinned_pack()
        listing = f.tmp / "repo-list"
        listing.write_text(f"sd-db: {f.tmp / 'elsewhere' / 'registered repo'}  -  file  yes  local  off  hub  auto\n")
        lock = f.lanes / "registered repo" / "lane" / "queue" / "runner.lock"
        hook = f'mkdir -p "{lock.parent}"; {sys.executable} {f.probe} "{lock}" >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook, "REPO_LIST": str(listing)})

        self.assertEqual("held\n", (f.tmp / "during").read_text())

    def test_an_unreadable_repo_registry_refuses(self):
        """NEW (review round 4). A registry the drain cannot read is a lane
        list it cannot hold: refuse, nothing moved, with the manual move."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()

        result = f.run("refresh", expect=1, extra_env={"REPO_LIST_RC": "3"})

        self.assertIn("repo list", result.stderr)
        self.assertIn("git -C <checkout> switch --detach origin/main", result.stderr)
        self.assertEqual(before, f.head(repo))

    def test_a_lane_made_during_the_gate_wait_has_its_gate_checked(self):
        """NEW, replaces the "last step is a gate check" case (sd:3265). A
        lane folder made while refresh waits on the gate is held on the next
        pass, and the gate its runner started before that is waited out."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        late = f.lanes / "late-repo" / "lane" / "queue" / "runner.lock"
        script = f.tmp / "gate.sh"
        script.write_text(f'''
n=$(cat "$GATE_COUNT" 2>/dev/null || echo 0)
echo $((n + 1)) > "$GATE_COUNT"
case "$n" in
  0) mkdir -p {late.parent}; touch {late}
     echo '{{"holders": [{{"pid": 1}}], "waiters": []}}' ;;
  1) echo '{{"holders": [{{"pid": 1}}], "waiters": []}}' ;;
  3|4) echo '{{"holders": [{{"pid": 2}}], "waiters": []}}' ;;
  *) echo '{{"holders": [], "waiters": []}}' ;;
esac
''')

        result = f.run("refresh", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "GATE_COUNT": str(f.tmp / "gate.count")})

        self.assertIn("(pid 1)", result.stdout)
        self.assertIn("(pid 2)", result.stdout)
        # Pass one: three calls; pass two takes late-repo: three more; pass three takes none.
        self.assertEqual("6", (f.tmp / "gate.count").read_text().strip())
        self.assertEqual(new, f.head(repo))


class TwoDrainsTest(unittest.TestCase):
    """sd:3999: a manual refresh and a lane's post-merge refresh ran at once.
    Each held part of the lane locks and waited for the rest, for 45 minutes."""

    def fixture(self):
        f = DrainFixture()
        self.addCleanup(f.destroy)
        return f

    def start(self, f, name, wait):
        """Run `refresh` in a thread. Its pack's `sd-db` stub writes its
        parent's pid, the drain's, to the returned file once, at the drain's
        registry read (`repo list`, bare), then runs the fixture's stub."""
        pidfile = f.tmp / f"{name}.pid"
        stub = f.tmp / name / "bin" / "sd-db"
        stub.parent.mkdir(parents=True)
        stub.write_text(f'#!/bin/sh\n[ "$*" != "repo list" ] || [ -e "{pidfile}" ] || echo "$PPID" > "{pidfile}"\n'
                        f'exec "{f.sd_pack / "bin" / "sd-db"}" "$@"\n')
        stub.chmod(0o755)
        results = []
        env = {"SD_PACK_ROOT": str(stub.parent.parent), "REPO_SYNC_DRAIN_WAIT": wait}
        thread = threading.Thread(target=lambda: results.append(f.run("refresh", expect=None, extra_env=env)))
        thread.start()
        self.addCleanup(thread.join, 60)
        return pidfile, thread, results

    def test_a_manual_refresh_and_a_post_merge_refresh_both_finish(self):
        """NEW. The incident: a runner holds the system lane's lock, and the
        manual refresh A holds every other lane's lock and waits for it. The
        runner lets go and its post-merge refresh B starts. Stopping A pins
        the race the incident lost: B's first pass comes before A's next
        poll. The old drain B took the system lock and waited for A's, and
        both refused at the bound; now B waits for A's whole refresh."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        system = f.lane("system")
        other = f.lane("other")
        runner = f.hold(system, 60)
        self.addCleanup(lambda: (runner.kill(), runner.wait(), runner.stdout.close()))

        a_pid, a, a_result = self.start(f, "a", "15")
        until(lambda: a_pid.exists() and f.state(other) == "held", "A to hold the other lane")
        pid = int(a_pid.read_text())
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(lambda: os.kill(pid, signal.SIGCONT) if a.is_alive() else None)
        runner.kill()
        runner.wait()
        b = f.start("refresh", extra_env={"REPO_SYNC_DRAIN_WAIT": "15"})
        self.addCleanup(lambda: (b.poll() is None and b.kill(), b.wait(), b.stdout.close()))
        # B's first pass is done once it says what it waits for.
        b_lines = []
        for line in b.stdout:
            b_lines.append(line)
            if line.startswith("waiting for "):
                break
        os.kill(pid, signal.SIGCONT)
        a.join(60)
        b_lines += b.stdout.readlines()
        b_code = b.wait(timeout=60)

        self.assertEqual([0, 0], [a_result[0].returncode, b_code],
                         a_result[0].stdout + a_result[0].stderr + "".join(b_lines))
        self.assertIn("waiting for another refresh or follow", "".join(b_lines))
        self.assertEqual(new, f.head(repo))

    def test_a_held_refresh_lock_past_the_bound_refuses_before_any_lane(self):
        """NEW. The refresh lock comes first: while another refresh holds it,
        this one takes no lane lock, and past the bound it refuses with
        nothing moved and names that refresh."""
        f = self.fixture()
        repo, before, _ = f.pinned_behind()
        lane = f.lane("some-repo")
        refresh = f.lanes / "refresh.lock"
        proc = f.hold(refresh, 30)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        run = f.start("refresh", extra_env={"REPO_SYNC_DRAIN_WAIT": "2"})
        self.addCleanup(lambda: (run.poll() is None and run.kill(), run.wait(), run.stdout.close()))
        # Probed while the refresh says it waits for the refresh lock.
        first = run.stdout.readline()
        seen = [f.state(lane)]
        output = first + run.stdout.read()

        self.assertEqual(1, run.wait(timeout=60), output)
        self.assertIn("waiting for another refresh or follow", first)
        self.assertIn(f"another refresh or follow (it holds {refresh})", output)
        self.assertIn("nothing moved", output)
        self.assertEqual(["free"], seen)
        self.assertEqual(before, f.head(repo))

    def test_the_refresh_steps_hold_the_refresh_lock(self):
        """NEW. The child gets the refresh lock with the lane locks, so a
        second refresh waits for the steps; it is free afterwards."""
        f = self.fixture()
        f.pinned_pack()
        refresh = f.lanes / "refresh.lock"
        hook = f'{sys.executable} {f.probe} {refresh} >> {f.tmp / "during"}'

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": hook})

        self.assertEqual("held\n", (f.tmp / "during").read_text())
        self.assertEqual("free", f.state(refresh))


# A gate queue that never empties (sd:3265): each call shows one new holder,
# and the one before it has ended.
GATE_NEW_HOLDER_EACH_CALL = """
n=$(cat "$GATE_COUNT" 2>/dev/null || echo 0)
echo $((n + 1)) > "$GATE_COUNT"
echo "{\\"holders\\": [{\\"slot\\": 1, \\"pid\\": $((n + 100)), \\"since\\": \\"t$n\\"}],"
echo " \\"waiters\\": [{\\"pid\\": $((n + 200))}]}"
"""

# A hosted lane job (sd:3265): try each lane's runner lock in turn, skip a
# held one, ship for argv[2] seconds under each lock it gets, and go straight
# on to the next lane. The cron slot starts it again 1.5 s later, more than
# the drain's 1 s poll. Each ship's start and end go to the log at argv[1].
HOSTED_RUNNER = """
import fcntl, sys, time
log, hold, locks = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
handles = [open(lock, "a") for lock in locks]
announced = False
while True:
    for lock, handle in zip(locks, handles):
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            continue
        with open(log, "a") as out:
            out.write(f"start {lock}\\n")
        if not announced:
            print("locked", flush=True)
            announced = True
        time.sleep(hold)
        with open(log, "a") as out:
            out.write(f"end {lock}\\n")
        fcntl.flock(handle, fcntl.LOCK_UN)
    time.sleep(1.5)
"""


class BusyMachineTest(unittest.TestCase):
    """sd:3265: on a busy machine new ships and gates keep arriving. The
    drain moves within one bounded window and breaks no ship."""

    def fixture(self):
        f = DrainFixture()
        self.addCleanup(f.destroy)
        return f

    def test_a_gate_that_keeps_re_queuing_does_not_hold_the_move(self):
        """REGRESSION. A gate queue that never empties used to refuse after
        the whole bound; the gates admitted after the lanes were held are
        no lane's, so refresh moves once the first holder ends."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text(GATE_NEW_HOLDER_EACH_CALL)

        result = f.run("refresh", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "GATE_COUNT": str(f.tmp / "gate.count"),
            "REPO_SYNC_DRAIN_WAIT": "5"})

        self.assertIn("every gate from before is done", result.stdout)
        self.assertEqual(new, f.head(repo))

    def test_a_waiter_alone_does_not_hold_the_move(self):
        """REGRESSION. A waiter has not started; when it starts, it is a
        gate admitted after the lanes were held, like any later arrival."""
        f = self.fixture()
        repo, _, new = f.pinned_behind()
        script = f.tmp / "gate.sh"
        script.write_text("echo '{\"holders\": [], \"waiters\": [{\"pid\": 1}]}'\n")

        f.run("refresh", expect=0, extra_env={"SD_GATE_SCRIPT": str(script), "REPO_SYNC_DRAIN_WAIT": "2"})

        self.assertEqual(new, f.head(repo))

    def test_a_hosted_runner_that_goes_lane_to_lane_is_not_chased(self):
        """REGRESSION. `lane run --hosted` runs one lane after another. The
        drain used to wait for one lane while the runner went on to the
        next, so it waited out every lane in turn. It now holds each free
        lock first, waits only for the running ship, and moves while no
        ship runs."""
        f = self.fixture()
        pack, new = f.pinned_pack()
        locks = [f.lane(f"lane-{n}") for n in range(5)]
        log = f.tmp / "ships"
        runner = subprocess.Popen([sys.executable, "-c", HOSTED_RUNNER, str(log), "3", *map(str, locks)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (runner.kill(), runner.wait(), runner.stdout.close()))
        f.assert_line(runner.stdout.readline(), "locked")

        f.run("refresh", expect=0, extra_env={
            "REPO_SYNC_DRAIN_WAIT": "10", "MAKE_HOOK": f"echo move >> {log}"})

        self.assertEqual(new, f.head(pack))
        running = 0
        for line in log.read_text().splitlines():
            if line == "move":
                self.assertEqual(0, running, log.read_text())
            running += {"start": 1, "end": -1}.get(line.split()[0], 0)


if __name__ == "__main__":
    unittest.main()
