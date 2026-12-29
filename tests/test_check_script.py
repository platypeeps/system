"""`tests/check.sh` against stub suites: its lanes and its pack source.

sd:9926: CPUs / gate cap (sd:2719) gave the hub 2 lanes and a 38-minute
gate. sd:11626: 8 fixed lanes ran 64 jobs under 8 slots; the gates share
32 jobs, at most 8 lanes each. The tools leg runs as 8 shards, and the venv is named
by a key of the pack's lib/ and the python, so gates share it. sd:2720: the pinned pack came
from GitHub in every gate; the machine's clone answers when it holds the pin.

A copy of `check.sh` runs in a temporary root beside a `ci-native.sh` and a
`run-macos-only.sh` that only record what ran and how many ran together.

sd:3534: builders ran a suite by hand against the live pack checkout, which
moves after every pack landing, while the gate runs it against the pin in
`.sd-pack-rev`; three gate failures had passed by hand. `check.sh suite`
(`make test SUITE=<name>`) runs one suite in the gate's environment, and
`run-macos-only.sh` takes the pinned `.ci/pack` instead of the live pack.

Stdlib and git only. This runs in the `tests/ci-native.sh` preflight as
`python3 tests/test_check_script.py` from the repository root, and the
preflight's unwired-suite guard fails when `tests/ci-native.sh` stops naming it.
"""

import fnmatch
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Each job counts the jobs running beside it as it starts, then holds its
# place for a moment so that a job started next to it is counted.
SUITE = """#!/bin/sh
if [ "$1" = preflight ]; then
  : > "$CI_SYSTEM_ROOT/preflight-ran"
  [ ! -f "$CI_SYSTEM_ROOT/leak-preflight" ] || launchctl list > /dev/null 2>&1 || :
  [ ! -f "$CI_SYSTEM_ROOT/fail-preflight" ] || exit 5
  exit 0
fi
if [ "$1" = venv ]; then : > "$CI_SYSTEM_ROOT/venv-ran"; exit 0; fi
running="$CI_SYSTEM_ROOT/running"
mkdir -p "$running"
: > "$running/$$"
ls "$running" | wc -l >> "$CI_SYSTEM_ROOT/counts"
sleep 0.5
rm "$running/$$"
echo "$1 ${2:-} ${SUITE_SHARD:-} ${SUITE_ONLY:-}" >> "$CI_SYSTEM_ROOT/ran"
echo "$1 ${2:-} $CI_VENV" >> "$CI_SYSTEM_ROOT/venvs"
echo "$1 ${2:-} TZ=${TZ:-} SUITE_FOLDERS=${SUITE_FOLDERS-unset}" >> "$CI_SYSTEM_ROOT/scopes"
# A failing suite may first wait, at most 20 seconds, for the slow ones to start.
if [ -f "$CI_SYSTEM_ROOT/fail-${2:-}" ] && [ -f "$CI_SYSTEM_ROOT/fail-waits-for" ]; then
  n=0
  while [ "$(cat "$CI_SYSTEM_ROOT/pids" 2>/dev/null | wc -l)" -lt "$(cat "$CI_SYSTEM_ROOT/fail-waits-for")" ] && [ "$n" -lt 200 ]; do
    sleep 0.1
    n=$((n + 1))
  done
fi
# With names-suite, a failing leg prints run_suite's named line first.
[ ! -f "$CI_SYSTEM_ROOT/fail-${2:-}" ] || [ ! -f "$CI_SYSTEM_ROOT/names-suite" ] || echo "shard inner-suite: 2s exit=3"
[ ! -f "$CI_SYSTEM_ROOT/fail-${2:-}" ] || exit 3
# A suite that reached the real launchctl and still exited 0.
[ ! -f "$CI_SYSTEM_ROOT/leak-${2:-}" ] || launchctl list > /dev/null 2>&1 || :
# A slow suite and a child of its own hold on until stopped (sd:3749); with
# ends-ok, the suite ends 0 when the stop reaches it, as one finishing then would.
# With ignores-term, the suite and its child ignore SIGTERM. With leaves, a
# suite ends 0 and leaves its child running. With fails-alone, a suite fails
# once stop exists, though no stop signalled it.
if [ -f "$CI_SYSTEM_ROOT/leaves-${2:-}" ]; then
  sleep 30 > /dev/null 2>&1 &
  echo $! >> "$CI_SYSTEM_ROOT/pids"
  exit 0
fi
if [ -f "$CI_SYSTEM_ROOT/fails-alone-${2:-}" ]; then
  mkdir "$CI_WORK_ROOT/stop"
  exit 4
fi
if [ -f "$CI_SYSTEM_ROOT/slow-${2:-}" ]; then
  [ ! -f "$CI_SYSTEM_ROOT/ends-ok-${2:-}" ] || trap 'exit 0' TERM
  [ ! -f "$CI_SYSTEM_ROOT/ignores-term-${2:-}" ] || trap '' TERM
  sleep 30 &
  echo $! >> "$CI_SYSTEM_ROOT/pids"
  echo $$ >> "$CI_SYSTEM_ROOT/pids"
  wait
fi
# A leg that holds the suite SUITE_ONLY names writes its log, as run_suite does.
[ -z "${SUITE_ONLY:-}" ] || [ ! -f "$CI_SYSTEM_ROOT/holds-${2:-}-$SUITE_ONLY" ] || echo ran > "$CI_WORK_ROOT/$SUITE_ONLY.log"
# A leg that holds the named suite in two parts writes each part's log.
[ -z "${SUITE_ONLY:-}" ] || [ ! -f "$CI_SYSTEM_ROOT/parts-${2:-}-$SUITE_ONLY" ] || {
  echo ran > "$CI_WORK_ROOT/$SUITE_ONLY-1.log"; echo ran > "$CI_WORK_ROOT/$SUITE_ONLY-2.log"; }
"""
# A python3.15 whose `-I -c` programs find setpgid denied, as a sandbox
# denies it (system sd:7913).
DENIED_PYTHON = """#!/bin/sh
if [ "$1" = -I ] && [ "$2" = -c ]; then
  code="$3"; shift 3
  exec REAL -I -c "import os
def deny(*args):
    raise PermissionError(1, 'Operation not permitted')
os.setpgid = deny
$code" "$@"
fi
exec REAL "$@"
"""
# A python3.15 whose setpgid probe crashes, the one `-I -c` program that
# catches OSError (system sd:7954).
CRASHING_PYTHON = """#!/bin/sh
if [ "$1" = -I ] && [ "$2" = -c ]; then
  case "$3" in *"except OSError"*) echo 'probe crashed' >&2; exit 7 ;; esac
fi
exec REAL "$@"
"""
MACOS = """#!/bin/sh
if [ "$1" = list ]; then echo 'one sh one.sh'; echo 'two sh two.sh'; exit 0; fi
exec /bin/sh "$(dirname "$0")/ci-native.sh" macos "$1"
"""
JOBS = 19 + (2 if platform.system() == "Darwin" else 0)


def own_repo_env():
    """The caller's env without GIT_*: a fixture repo is the one at cwd, never the caller's checkout."""
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def setUpModule():
    # check.sh, ci-native.sh and their git calls run in fixture roots too.
    saved = {key: os.environ.pop(key) for key in list(os.environ) if key.startswith("GIT_")}
    unittest.addModuleCleanup(os.environ.update, saved)


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, env=own_repo_env(), capture_output=True, text=True,
                          check=True).stdout.strip()


class GitHelperIgnoresCallerRepo(unittest.TestCase):
    def test_a_caller_git_dir_never_redirects_the_fixture(self):
        with tempfile.TemporaryDirectory() as decoy, tempfile.TemporaryDirectory() as own:
            subprocess.run(["git", "init", "-q", decoy], check=True)
            subprocess.run(["git", "init", "-q", own], check=True)
            with unittest.mock.patch.dict(os.environ, {"GIT_DIR": f"{decoy}/.git", "GIT_WORK_TREE": decoy}):
                found = git("rev-parse", "--absolute-git-dir", cwd=own)
            self.assertEqual(Path(found).resolve(), (Path(own) / ".git").resolve())


class CheckFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="check-script-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "root"
        (self.root / "tests").mkdir(parents=True)
        shutil.copy(ROOT / "tests/check.sh", self.root / "tests/check.sh")
        shutil.copy(ROOT / "tests/gate-scope.sh", self.root / "tests/gate-scope.sh")
        (self.root / "tests/ci-native.sh").write_text(SUITE)
        (self.root / "tests/run-macos-only.sh").write_text(MACOS)
        # The pack: one commit in a clone of its own, pinned.
        self.clone = self.base / "pack-clone"
        self.clone.mkdir()
        git("init", "-q", cwd=self.clone)
        (self.clone / "README").write_text("pack fixture\n")
        git("add", "README", cwd=self.clone)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "commit", "-qm", "pack", cwd=self.clone)
        self.pin = git("rev-parse", "HEAD", cwd=self.clone)
        (self.root / ".sd-pack-rev").write_text(self.pin + "\n")
        # check.sh asks for python3.15 by name.
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "python3.15").symlink_to(sys.executable)
        self.lanes = {}

    def check(self, *args, expect=0, **extra):
        environment = {key: value for key, value in os.environ.items()
                       if key not in ("CHECK_LANES", "SD_GATE_POOL_SIZE")}
        environment.update({"PATH": f"{self.bin}:{os.environ['PATH']}", "SD_PACK_ROOT": str(self.clone),
                            "CI_PACK_URL": str(self.base / "no-such-remote"),
                            "XDG_CACHE_HOME": str(self.base / "cache"),
                            "XDG_STATE_HOME": str(self.base / "state"), **self.lanes, **extra})
        done = subprocess.run(["sh", str(self.root / "tests/check.sh"), *(args or ("run",))], capture_output=True,
                              text=True, env=environment, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done

    def ran(self):
        path = self.root / "ran"
        return [line.split() for line in path.read_text().splitlines()] if path.exists() else []

    def counts(self):
        return [int(line) for line in (self.root / "counts").read_text().split()]


class CheckScript(CheckFixture):
    def test_the_lanes_share_32_jobs_across_the_gate_cap_at_most_8_each(self):
        # sd:11626: 8 slots ran 64 jobs. Up to a cap of 4, 8 lanes;
        # above it, 32 / cap; an unset, empty or bad cap counts as 1.
        for pool, lanes in (("", 8), ("1", 8), ("4", 8), ("5", 6), ("8", 4), ("16", 2), ("64", 1),
                            ("0", 8), ("08", 8), ("nope", 8), ("-3", 8), ("4\n8", 8),
                            ("9" * 40, 1)):
            for extra in ({"SD_GATE_POOL_SIZE": pool}, {"SD_GATE_POOL_SIZE": pool, "CHECK_LANES": "nope"}):
                with self.subTest(extra=extra):
                    (self.root / "ran").unlink(missing_ok=True)
                    (self.root / "counts").unlink(missing_ok=True)
                    done = self.check(**extra)
                    self.assertIn(f"check.sh: {JOBS} jobs, {lanes} at a time\n", done.stdout)
                    self.assertEqual(len((self.root / "ran").read_text().splitlines()), JOBS)
                    self.assertLessEqual(max(self.counts()), lanes, self.counts())

    def test_check_lanes_wins_over_the_gate_cap(self):
        done = self.check(CHECK_LANES="6", SD_GATE_POOL_SIZE="8")
        self.assertIn(f"check.sh: {JOBS} jobs, 6 at a time\n", done.stdout)

    def test_the_tools_leg_runs_as_eight_shards(self):
        self.check()
        shards = sorted(line[2] for line in self.ran() if line[1] == "tools")
        self.assertEqual([f"{n}/8" for n in range(1, 9)], shards)

    def test_each_machine_setup_suite_is_a_job_of_its_own(self):
        """sd:16319: machine-setup-2 in a tools shard took 41 minutes, the
        gate's time. One shard per suite, so a suite added to the leg
        without a shard fails here rather than doubling up in one job."""
        self.check()
        shards = sorted(line[2] for line in self.ran() if line[1] == "machine-setup")
        suites = re.findall(r"(?m)^\s*run_suite machine-setup-(\d) ", (ROOT / "tests/ci-native.sh").read_text())
        self.assertEqual([f"{n}/{len(suites)}" for n in sorted(suites)], shards)

    def test_check_lanes_sets_the_lanes(self):
        done = self.check(CHECK_LANES="3")
        self.assertIn(f"check.sh: {JOBS} jobs, 3 at a time\n", done.stdout)
        self.assertLessEqual(max(self.counts()), 3, self.counts())

    def test_every_job_gets_one_venv_named_by_the_pack_lib_and_python(self):
        self.check()
        venvs = {line.split()[-1] for line in (self.root / "venvs").read_text().splitlines()}
        self.assertEqual(1, len(venvs), venvs)
        [venv] = venvs
        self.assertRegex(venv, "^" + re.escape(str(self.base / "cache/system-check/venv-")) + "[0-9a-f]{16}$")
        # The same pack and python: the same venv, so a later gate reuses it.
        (self.root / "venvs").unlink()
        self.check()
        self.assertEqual({venv}, {line.split()[-1] for line in (self.root / "venvs").read_text().splitlines()})
        # A new lib/ tree: a new venv.
        (self.clone / "lib").mkdir()
        (self.clone / "lib/pyproject.toml").write_text("[project]\nname = 'x'\n")
        git("add", "lib", cwd=self.clone)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "lib", cwd=self.clone)
        (self.root / ".sd-pack-rev").write_text(git("rev-parse", "HEAD", cwd=self.clone) + "\n")
        (self.root / "venvs").unlink()
        self.check()
        [other] = {line.split()[-1] for line in (self.root / "venvs").read_text().splitlines()}
        self.assertNotEqual(venv, other)

    def test_the_venv_key_names_the_publication_protocol(self):
        # 0bf86d00 and older publish without the cache lock; their key is
        # the same pack lib tree and python without a protocol. This one
        # must never share their cache path.
        import hashlib
        unlocked = hashlib.sha256(" ".join(
            [self.pin, os.path.realpath(sys.executable), sys.version]).encode()).hexdigest()[:16]
        self.check()
        [venv] = {line.split()[-1] for line in (self.root / "venvs").read_text().splitlines()}
        self.assertNotEqual(Path(venv).name, f"venv-{unlocked}")

    def test_a_venv_unused_for_two_weeks_goes(self):
        cache = self.base / "cache/system-check"
        old, recent = cache / "venv-0000000000000000", cache / "venv-1111111111111111"
        for path in (old, recent):
            path.mkdir(parents=True)
        stale = time.time() - 15 * 86400
        os.utime(old, (stale, stale))
        self.check()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_a_failing_job_in_a_lane_fails_the_check_and_is_named(self):
        # An early leg, so jobs stay queued behind it. Both its shards fail;
        # either may end first and stop the other.
        (self.root / "fail-repo-sync").touch()
        done = self.check(expect=1, CHECK_LANES="4")
        self.assertRegex(done.stderr, r"check.sh: repo-sync-[12] exited 3")
        self.assertRegex(done.stderr, r"check.sh: failed: repo-sync-[12]( repo-sync-[12])?\n")
        # sd:3749: the jobs queued behind it never ran.
        self.assertLess(len(self.ran()), JOBS)

    def test_a_failing_run_removes_its_work_dir(self):
        """266 failed runs left /tmp/system-check.* behind (893 MB). Every
        job's log is in the output, and sd-check keeps a failure's whole output."""
        made = self.base / "made"
        (self.bin / "mktemp").write_text(f'#!/bin/sh\nd=$(/usr/bin/mktemp "$@") || exit\necho "$d" >> {made}\necho "$d"\n')
        (self.bin / "mktemp").chmod(0o755)
        (self.root / "fail-shared").touch()
        done = self.check(expect=1)
        self.assertIn("leg-shared exited 3", done.stderr)
        [work] = made.read_text().split()
        self.assertTrue(work.startswith("/tmp/system-check."), work)
        self.assertFalse(Path(work).exists(), work)

    def test_the_pack_comes_from_the_local_clone_when_it_holds_the_pin(self):
        done = self.check()
        self.assertIn(f"check.sh: fetching the pack from {self.clone}\n", done.stdout)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root / ".ci/pack"), self.pin)

    def test_the_pack_comes_from_the_url_when_the_clone_lacks_the_pin(self):
        other = self.base / "other-clone"
        other.mkdir()
        git("init", "-q", cwd=other)
        done = self.check(SD_PACK_ROOT=str(other), CI_PACK_URL=str(self.clone))
        self.assertIn(f"check.sh: fetching the pack from {self.clone}\n", done.stdout)
        self.assertNotIn(str(other), done.stdout)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root / ".ci/pack"), self.pin)

    def test_pack_fetches_the_pin_and_runs_no_suite(self):
        # sd:11317: a hand run with a *_TEST_SCRIPT override takes the pin
        # from `make pack` and runs unittest itself, on its own python.
        (self.bin / "python3.15").unlink()
        done = self.check("pack")
        self.assertIn(f"check.sh: fetching the pack from {self.clone}\n", done.stdout)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root / ".ci/pack"), self.pin)
        self.assertEqual(self.ran(), [])
        again = self.check("pack")
        self.assertNotIn("fetching", again.stdout)
        self.assertIn(f"check.sh: pack {self.pin} in {self.root}/.ci/pack\n", again.stdout)

    # sd:16290: two hand runs in one worktree; the other run's link lands
    # between this run's unlink and its link.
    def racing_ln(self, target):
        """An `ln` that meets another run's link to TARGET."""
        link = self.root / ".ci/bin/python3"
        stub = self.bin / "ln"
        stub.write_text(f"#!/bin/sh\n/bin/ln -sf {shlex.quote(str(target))} {shlex.quote(str(link))}\n"
                        f"echo 'ln: {link}: File exists' >&2\nexit 1\n")
        stub.chmod(0o755)

    def test_a_link_another_run_just_made_to_the_same_python_is_taken(self):
        self.racing_ln(self.bin / "python3.15")
        self.check("preflight")
        self.assertTrue((self.root / "preflight-ran").exists())

    def test_a_link_another_run_just_made_to_another_python_fails(self):
        self.racing_ln(self.base / "other-python")
        done = self.check("preflight", expect=1)
        self.assertIn("File exists", done.stderr)
        self.assertFalse((self.root / "preflight-ran").exists())

    # sd:13553: the gate took python3.15 alone; any 3.14 or later runs it,
    # 3.15 first, then 3.14 and python3. The pinned pack's lib/ needs 3.14.
    def old_python(self, name):
        """NAME in the fixture bin, a python that answers the version probe
        (`-I -c CODE`) as a 3.13 does."""
        stub = self.bin / name
        stub.unlink(missing_ok=True)
        stub.write_text(f"#!/bin/sh\nexec {sys.executable} -c 'import sys; sys.version_info = (3, 13, 0); "
                        "exec(sys.argv[3])' \"$@\"\n")
        stub.chmod(0o755)

    def chosen(self):
        return os.readlink(self.root / ".ci/bin/python3")

    def test_3_15_comes_first(self):
        (self.bin / "python3.14").symlink_to(sys.executable)
        self.check()
        self.assertEqual(self.chosen(), str(self.bin / "python3.15"))

    def test_an_older_name_runs_when_3_15_does_not(self):
        for name in ("python3.14", "python3"):
            with self.subTest(name=name):
                for old in ("python3.15", "python3.14", "python3"):
                    self.old_python(old)
                (self.bin / name).unlink()
                (self.bin / name).symlink_to(sys.executable)
                self.check()
                self.assertEqual(self.chosen(), str(self.bin / name))

    def test_no_python_3_14_or_later_refuses_the_run(self):
        for old in ("python3.15", "python3.14", "python3"):
            self.old_python(old)
        done = self.check(expect=1)
        self.assertIn("check.sh: no python 3.14 or later on PATH (python3.15, python3.14 "
                      "or python3); the suites need one\n", done.stderr)
        self.assertEqual([], self.ran())

class FailFast(CheckFixture):
    """sd:3749: a failed job stops the run. Lanes claim no new job, and each
    running job's process group is ended, so nothing it started outlives the
    run. The failed job's log and tail still print, the stopped ones read
    `stopped`, and the run exits 1."""

    def setUp(self):
        super().setUp()
        self.jobs = (["macos-one", "macos-two"] if platform.system() == "Darwin" else []) + [
            "repo-sync-1", "repo-sync-2", *[f"machine-setup-{n}" for n in range(1, 9)],
            *[f"tools-{n}" for n in range(1, 9)], "leg-shared"]
        # Every job at once: a failing leg-shared waits for the slow ones.
        self.lanes = {"CHECK_LANES": str(len(self.jobs))}

    def slow(self, *legs, ends_ok=(), ignores_term=()):
        for leg in legs:
            (self.root / f"slow-{leg}").touch()
        for leg in ends_ok:
            (self.root / f"ends-ok-{leg}").touch()
        for leg in ignores_term:
            (self.root / f"ignores-term-{leg}").touch()

    def all_slow_but_a_failing_shared(self, ends_ok=(), ignores_term=()):
        """Every other job holds on; leg-shared fails once they all run."""
        self.slow("repo-sync", "machine-setup", "tools", "one", "two", ends_ok=ends_ok, ignores_term=ignores_term)
        (self.root / "fail-shared").touch()
        (self.root / "fail-waits-for").write_text(f"{2 * (len(self.jobs) - 1)}\n")

    def pids(self):
        path = self.root / "pids"
        return [int(pid) for pid in path.read_text().split()] if path.exists() else []

    def assert_all_ended(self, pids):
        self.assertTrue(pids)
        deadline = time.monotonic() + 5
        alive = pids
        while alive and time.monotonic() < deadline:
            alive = [pid for pid in alive if alive_pid(pid)]
            time.sleep(0.1)
        self.assertEqual([], alive, "a job's process outlived the run")

    def test_a_failure_stops_the_running_jobs_and_their_children(self):
        self.all_slow_but_a_failing_shared()
        started = time.monotonic()
        done = self.check(expect=1)
        self.assertLess(time.monotonic() - started, 15, "the slow jobs ran out their time")
        self.assertIn("check.sh: leg-shared exited 3", done.stderr)
        self.assertIn("check.sh: failed: leg-shared\n", done.stderr)
        others = [job for job in self.jobs if job != "leg-shared"]
        for job in others:
            self.assertRegex(done.stdout, rf"(?m)^== {job} \(\d+s, stopped\)$")
        self.assertIn("check.sh: stopped: " + " ".join(others) + "\n", done.stderr)
        self.assertRegex(done.stdout, r"(?m)^== leg-shared \(\d+s\)$")
        self.assertIn("== tail of leg-shared", done.stdout)
        self.assertNotIn("== tail of tools-1", done.stdout)
        self.assert_all_ended(self.pids())

    def test_after_a_failure_no_lane_claims_a_job(self):
        first = self.jobs[0]
        (self.root / f"fail-{leg_of(first)}").touch()
        done = self.check(expect=1, CHECK_LANES="1")
        self.assertIn(f"check.sh: {self.jobs.__len__()} jobs, 1 at a time", done.stdout)
        self.assertEqual(1, len(self.ran()), self.ran())
        self.assertIn(f"check.sh: failed: {first}\n", done.stderr)
        self.assertIn("check.sh: stopped: " + " ".join(self.jobs[1:]) + "\n", done.stderr)

    def test_a_job_that_ends_0_as_the_stop_reaches_it_passed(self):
        """The stop races the job's own finish: the job's status, 0, stands."""
        self.all_slow_but_a_failing_shared(ends_ok=("repo-sync",))
        done = self.check(expect=1)
        self.assertRegex(done.stdout, r"(?m)^== repo-sync-1 \(\d+s\)$")
        self.assertNotRegex(done.stderr, r"check.sh: (failed|stopped):.* repo-sync-1( |$)")
        self.assert_all_ended(self.pids())

    def test_a_job_that_ignores_sigterm_is_killed(self):
        """Codex review: TERM alone left the run waiting on such a job."""
        self.all_slow_but_a_failing_shared(ignores_term=("repo-sync",))
        started = time.monotonic()
        done = self.check(expect=1)
        self.assertLess(time.monotonic() - started, 20, "the run waited out the job that ignores SIGTERM")
        self.assertRegex(done.stdout, r"(?m)^== repo-sync-1 \(\d+s, stopped\)$")
        self.assert_all_ended(self.pids())

    def test_a_denied_process_group_refuses_the_run_and_runs_nothing(self):
        """system sd:7913: a sandbox that denies setpgid crashed every
        job's leader. Without groups of their own, what a job leaves
        running outlives it, so the run refuses, by name, before any job."""
        real = self.bin / "python3.15"
        real.unlink()
        real.write_text(DENIED_PYTHON.replace("REAL", sys.executable))
        real.chmod(0o755)
        done = self.check(expect=1)
        self.assertIn("check.sh: process group denied (Operation not permitted); the gate needs its own "
                      "process groups, nothing was run\n", done.stderr)
        self.assertEqual([], self.ran())
        self.assertFalse((self.root / "preflight-ran").exists(), "the preflight ran")

    def test_a_crashed_process_group_probe_is_named_with_its_status(self):
        """system sd:7954: a probe that crashed read "process group
        denied (the probe failed)", as if setpgid were denied. A failed
        probe is no answer: it gets a line of its own, named, with its
        exit status, and the run still refuses before any job."""
        real = self.bin / "python3.15"
        real.unlink()
        real.write_text(CRASHING_PYTHON.replace("REAL", sys.executable))
        real.chmod(0o755)
        done = self.check(expect=1)
        self.assertRegex(done.stderr, r"(?m)^check\.sh: the process group probe \(.*python3\.15 -I -c\) "
                         r"exited 7; nothing was run$")
        self.assertNotIn("process group denied", done.stderr)
        self.assertEqual([], self.ran())
        self.assertFalse((self.root / "preflight-ran").exists(), "the preflight ran")

    def test_what_a_passing_job_leaves_running_ends_with_it(self):
        """Codex review: a job's group no longer hears sd-check's end of make's
        group, so the lane ends the group when the job ends."""
        (self.root / "leaves-shared").touch()
        done = self.check()
        self.assertIn("check.sh: every suite passed", done.stdout)
        self.assert_all_ended(self.pids())

    def test_a_job_that_fails_on_its_own_after_the_stop_reads_failed(self):
        """Codex review: only a job the stop signalled, or kept from starting,
        reads stopped; another failure keeps its exit code and tail."""
        (self.root / "fails-alone-shared").touch()
        done = self.check(expect=1)
        self.assertIn("check.sh: leg-shared exited 4", done.stderr)
        self.assertRegex(done.stderr, r"check.sh: failed: leg-shared\n")
        self.assertIn("== tail of leg-shared", done.stdout)

    def test_a_job_claimed_as_the_stop_lands_does_not_start(self):
        """A lane checks for a stop, then claims; a stop landing between the two
        is seen by the job's leader, which then runs nothing."""
        (self.bin / "mkdir").write_text('#!/bin/sh\n/bin/mkdir "$@" || exit\n'
                                        'case "$1" in */leg-shared.claim) /bin/mkdir "${1%/*}/stop" ;; esac\n')
        (self.bin / "mkdir").chmod(0o755)
        done = self.check(expect=1)
        self.assertNotIn("shared", [words[1] for words in self.ran()])
        self.assertRegex(done.stdout, r"(?m)^== leg-shared \(\d+s, stopped\)$")
        self.assertNotIn("check.sh: failed:", done.stderr)

    def test_a_signal_to_the_run_ends_every_job_and_removes_its_work_dir(self):
        """sd-check ends the group make leads, and the EXIT trap must end the
        jobs, which lead groups of their own; a TERM to check.sh alone too."""
        made = self.base / "made"
        (self.bin / "mktemp").write_text(f'#!/bin/sh\nd=$(/usr/bin/mktemp "$@") || exit\necho "$d" >> {made}\necho "$d"\n')
        (self.bin / "mktemp").chmod(0o755)
        self.slow("shared", "repo-sync", "machine-setup", "tools")
        for whom in ("group", "script"):
            with self.subTest(whom=whom):
                for name in ("pids", "made"):
                    (self.base / name if name == "made" else self.root / name).unlink(missing_ok=True)
                environment = dict(os.environ)
                environment.update({"PATH": f"{self.bin}:{os.environ['PATH']}", "SD_PACK_ROOT": str(self.clone),
                                    "XDG_CACHE_HOME": str(self.base / "cache"), **self.lanes})
                process = subprocess.Popen(["sh", str(self.root / "tests/check.sh"), "run"], env=environment,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
                try:
                    deadline = time.monotonic() + 30
                    while len(self.pids()) < 38 and time.monotonic() < deadline:
                        time.sleep(0.1)
                    self.assertEqual(38, len(self.pids()), "the slow jobs did not start")
                    if whom == "group":
                        os.killpg(process.pid, signal.SIGTERM)
                    else:
                        process.send_signal(signal.SIGTERM)
                    self.assertNotEqual(0, process.wait(timeout=20))
                finally:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                self.assert_all_ended(self.pids())
                [work] = made.read_text().split()
                self.assertFalse(Path(work).exists(), work)


# What the pack reads a failed suite by (sd:13509): sd-check's
# FAILED_SHARD, which fills failed_shards, and the metrics screen's SUITE,
# which buckets `sd reports health`. Copied from the pack at the pin.
FAILED_SHARD = re.compile(r"^shard \S+: \d+s exit=(?!0$)\d+$", re.MULTILINE)
METRICS_SUITE = re.compile(r"\bshard ([\w./-]+): \S+ exit=[1-9]|\bmake target ([\w./-]+)")


def named_failures(text):
    """The suites a gate refusal names, as `sd reports health` reads them."""
    return [match.group(1) for line in FAILED_SHARD.findall(text) for match in [METRICS_SUITE.search(line)]]


class NamedFailure(CheckFixture):
    """sd:13509: `gate platypeeps/system unnamed` led `sd reports health`:
    check.sh named a failed job only as `check.sh: failed: tools-4`, a form
    the pack's sd-check keeps but its health screen cannot bucket. Each
    failure now ends in `shard <name>: <n>s exit=<code>`."""

    def test_a_failed_job_with_no_named_suite_is_named_by_its_job(self):
        (self.root / "fail-repo-sync").touch()
        done = self.check(expect=1, CHECK_LANES="4")
        names = named_failures(done.stdout + done.stderr)
        self.assertTrue(names, done.stdout + done.stderr)
        self.assertTrue(set(names) <= {"repo-sync-1", "repo-sync-2"}, names)

    def test_a_failed_macos_job_is_named_by_its_suite(self):
        # Linux runs no macOS job, so nothing fails there.
        darwin = platform.system() == "Darwin"
        (self.root / "fail-one").touch()
        done = self.check(expect=1 if darwin else 0)
        self.assertEqual(["one"] if darwin else [], named_failures(done.stdout + done.stderr))

    def test_a_job_that_named_its_suite_adds_no_job_line(self):
        (self.root / "fail-shared").touch()
        (self.root / "names-suite").touch()
        done = self.check(expect=1)
        self.assertEqual(["inner-suite"], named_failures(done.stdout + done.stderr))

    def test_a_failed_preflight_is_named(self):
        (self.root / "fail-preflight").touch()
        # The preflight's own exit code, as before.
        done = self.check(expect=5)
        self.assertEqual(["preflight"], named_failures(done.stdout + done.stderr))
        self.assertEqual([], self.ran())


class RunSuiteNamesItsFailure(unittest.TestCase):
    """run_suite in tests/ci-native.sh names the suite that failed, the line
    check.sh prints whole in the job's log (sd:13509)."""

    def run_suite(self, command):
        text = (ROOT / "tests/ci-native.sh").read_text()
        function = re.search(r"^run_suite\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL).group(0)
        with tempfile.TemporaryDirectory(prefix="run-suite-") as work:
            script = ("set -euo pipefail\nmine() { :; }\nwanted() { :; }\nsuite_in_scope() { :; }\n"
                      f"CI_WORK_ROOT={work}\n{function}run_suite example-suite {command}\necho after\n")
            return subprocess.run(["bash", "--noprofile", "--norc", "-c", script], capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, timeout=60, check=False)

    def test_a_failing_suite_prints_its_named_line_and_stops_the_leg(self):
        done = self.run_suite("sh -c 'echo Ran 1 test in 0.1s; exit 4'")
        self.assertEqual(4, done.returncode)
        self.assertEqual(["example-suite"], named_failures(done.stdout))
        self.assertRegex(done.stdout, r"(?m)^shard example-suite: \d+s exit=4$")
        self.assertNotIn("after", done.stdout)

    def test_a_suite_with_no_summary_is_named_with_exit_1(self):
        done = self.run_suite("true")
        self.assertEqual(1, done.returncode)
        self.assertEqual(["example-suite"], named_failures(done.stdout))

    def test_a_passing_suite_prints_no_failure(self):
        done = self.run_suite("sh -c 'echo Ran 3 tests in 0.1s'")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], named_failures(done.stdout))
        self.assertIn("after", done.stdout)


def leg_of(job):
    """The name the stub suite gets as $2 for a job: its leg, its macOS
    suite, or the leg a shard (`tools-1`, `repo-sync-2`) belongs to."""
    kind, name = job.split("-", 1)
    return name if kind in ("leg", "macos") else job.rsplit("-", 1)[0]


def alive_pid(pid):
    """Whether `pid` runs: a zombie, ended but not yet reaped, does not."""
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return bool(state.stdout.strip()) and not state.stdout.strip().startswith("Z")


class OneSuite(CheckFixture):
    """sd:3534: `check.sh suite <name>`, which `make test SUITE=<name>` runs."""

    def test_a_suite_builds_the_venv_then_runs_only_that_suite_against_the_pin(self):
        """sd:10177: a suite run skips the preflight's repository-wide
        checks (150 of 187 s for one suite) and the legs after the one that
        ran it; `make check` keeps both."""
        (self.root / "holds-repo-sync-repo-sync").touch()
        done = self.check("suite", "repo-sync")
        self.assertFalse((self.root / "preflight-ran").exists(), "a suite run ran the preflight")
        self.assertTrue((self.root / "venv-ran").exists())
        self.assertEqual([["leg", "repo-sync", "repo-sync"]], self.ran())
        self.assertIn("check.sh: suite repo-sync passed", done.stdout)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root / ".ci/pack"), self.pin)

    def with_suite_lines(self, *lines):
        """The stub plus run_suite lines after an exit, as check.sh reads
        them, and a `quick` mode that records its scope and fails when
        quick-fails exists."""
        stub = self.root / "tests/ci-native.sh"
        quick = ('if [ "$1" = quick ]; then echo "$SUITE_FOLDERS" > "$CI_SYSTEM_ROOT/quick-ran"; '
                 '[ ! -f "$CI_SYSTEM_ROOT/quick-fails" ] || exit 5; exit 0; fi\n')
        body = stub.read_text().replace("#!/bin/sh\n", "#!/bin/sh\n" + quick, 1)
        stub.write_text(body + "exit 0\n" + "".join(f"    run_suite {line}\n" for line in lines))

    def test_a_suite_runs_the_quick_preflight_scoped_to_its_folder(self):
        """NEW (sd:13507): half the lane's gate failures were the
        preflight's lint and contract guards, which a suite run skipped."""
        self.with_suite_lines("example sh local-example/example.sh test -v",
                              "example-wide sh local-other/other.sh test -v")
        (self.root / "holds-shared-example").touch()
        done = self.check("suite", "example")
        self.assertEqual("local-example", (self.root / "quick-ran").read_text().strip())
        self.assertIn("== quick preflight: local-example", done.stdout)
        self.assertFalse((self.root / "preflight-ran").exists(), "a suite run ran the full preflight")
        self.assertIn("SUITE_FOLDERS=*", (self.root / "scopes").read_text())

    def test_a_suite_in_parts_lints_the_folder_of_each_part(self):
        self.with_suite_lines("split-1 sh local-split/split.sh test -v -p 'a*.py'",
                              "split-2 sh local-split/split.sh test -v -p 'b*.py'")
        (self.root / "parts-repo-sync-split").touch()
        self.check("suite", "split")
        self.assertEqual("local-split", (self.root / "quick-ran").read_text().strip())

    def test_a_failing_quick_preflight_fails_before_the_suite(self):
        self.with_suite_lines("example sh local-example/example.sh test -v")
        (self.root / "holds-shared-example").touch()
        (self.root / "quick-fails").touch()
        done = self.check("suite", "example", expect=5)
        self.assertEqual([], self.ran())
        self.assertNotIn("passed", done.stdout)

    def test_a_suite_in_parts_runs_by_its_whole_name(self):
        """NEW (sd:3962). repo-sync runs as repo-sync-1 and repo-sync-2;
        `make test SUITE=repo-sync` still names it, and runs both."""
        (self.root / "parts-repo-sync-repo-sync").touch()
        done = self.check("suite", "repo-sync")
        self.assertIn("check.sh: suite repo-sync passed", done.stdout)

    def test_a_macos_only_suite_runs_through_its_runner(self):
        self.check("suite", "two")
        self.assertEqual([["macos", "two"]], self.ran())
        # The runner builds its own venv (sd:10177).
        self.assertFalse((self.root / "preflight-ran").exists(), "a macOS suite ran the preflight")
        self.assertFalse((self.root / "venv-ran").exists(), "a macOS suite built the venv twice")

    def test_a_suite_in_a_later_leg_runs_after_the_earlier_legs_find_nothing(self):
        (self.root / "holds-shared-example").touch()
        self.check("suite", "example")
        self.assertEqual([["leg", leg, "example"] for leg in ("repo-sync", "machine-setup", "tools", "shared")],
                         self.ran())

    def test_a_full_run_still_runs_the_preflight(self):
        self.check("run")
        self.assertTrue((self.root / "preflight-ran").exists())
        self.assertFalse((self.root / "venv-ran").exists())

    def test_a_name_no_suite_has_fails_and_says_where_the_names_are(self):
        done = self.check("suite", "nope", expect=1)
        self.assertIn("check.sh: no suite named nope; the run_suite lines in tests/ci-native.sh", done.stderr)
        self.assertNotIn("passed", done.stdout)

    def test_a_failing_suite_fails_the_run(self):
        (self.root / "holds-shared-example").touch()
        (self.root / "fail-shared").touch()
        done = self.check("suite", "example", expect=3)
        self.assertNotIn("passed", done.stdout)

    def test_a_suite_that_reached_launchctl_fails_as_in_the_gate(self):
        """NEW (codex round): the full run fails a leak a suite swallowed;
        one suite must too."""
        (self.root / "holds-repo-sync-repo-sync").touch()
        (self.root / "leak-repo-sync").touch()
        done = self.check("suite", "repo-sync", expect=1)
        self.assertIn("== launchctl calls that missed their stub", done.stdout)
        self.assertNotIn("passed", done.stdout)

    def test_suite_takes_exactly_one_name(self):
        for args in (("suite",), ("suite", ""), ("suite", "a", "b")):
            with self.subTest(args=args):
                self.check(*args, expect=1)

    def test_make_test_passes_suite_to_check_sh(self):
        run = subprocess.run(["make", "-n", "test", "SUITE=repo-sync"], cwd=ROOT, capture_output=True, text=True,
                             check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual('sh tests/check.sh suite "repo-sync"', run.stdout.strip())


# A stand-in for a folder's test entrypoint: it records that it ran and
# prints the unittest summary run_suite asks for.
ENTRYPOINT = """#!/bin/sh
echo "$0" >> "$CI_WORK_ROOT/entrypoints"
echo 'Ran 1 test in 0.001s'
echo
echo OK
"""


class LegWithSuiteOnly(unittest.TestCase):
    """sd:3534: `ci-native.sh leg` with SUITE_ONLY runs that one run_suite
    line. The temporary root holds only the named folder's entrypoint, so a
    leg that ran any other line fails on the missing file."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ci-native-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root, self.work, pack, bin_dir = base / "root", base / "work", base / "pack", base / "bin"
        for folder in (self.root / "tests", self.work / "venv/bin", pack / "bin", bin_dir):
            folder.mkdir(parents=True)
        shutil.copy(ROOT / "tests/ci-native.sh", self.root / "tests/ci-native.sh")
        shutil.copy(ROOT / "tests/gate-scope.sh", self.root / "tests/gate-scope.sh")
        for name in ("sd-ship", "sd-docs-lint"):
            (pack / "bin" / name).write_text("")
        (self.work / "venv/bin/python").symlink_to(sys.executable)
        (bin_dir / "python3").symlink_to(sys.executable)
        self.environment = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(base), "CI_SYSTEM_ROOT": str(self.root),
                            "CI_WORK_ROOT": str(self.work), "SD_ACCEPTANCE_PACK": str(pack)}

    def entrypoint(self, path):
        (self.root / path).parent.mkdir(parents=True)
        (self.root / path).write_text(ENTRYPOINT)

    def leg(self, leg, only):
        return subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), "leg", leg], cwd=self.root,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                              env={**self.environment, "SUITE_ONLY": only})

    def test_only_the_named_suite_of_the_leg_runs(self):
        self.entrypoint("local-bin-links/bin-links.sh")
        done = self.leg("tools", "bin-links")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual("local-bin-links/bin-links.sh\n", (self.work / "entrypoints").read_text())
        self.assertTrue((self.work / "bin-links.log").exists())

    def test_repo_sync_runs_in_a_leg_of_its_own(self):
        """sd:3750: the tools leg dealt its suites round-robin to three jobs,
        and the one holding repo-sync, the longest suite, took 13 minutes. Its
        own leg is a job of its own. sd:3962: whole, that leg took 450 s, so
        it holds two suites, and each of its two shards runs one."""
        legs = subprocess.run(["sh", str(ROOT / "tests/check.sh"), "legs"], capture_output=True, text=True,
                              check=True).stdout.split()
        self.assertIn("repo-sync", legs)
        self.entrypoint("local-repo-sync/repo-sync.sh")
        for shard, ran in (("", ["repo-sync-1", "repo-sync-2"]), ("1/2", ["repo-sync-1"]), ("2/2", ["repo-sync-2"])):
            with self.subTest(shard=shard):
                done = subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), "leg", "repo-sync"],
                                      cwd=self.root, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                      timeout=60, env={**self.environment, "SUITE_SHARD": shard})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual("local-repo-sync/repo-sync.sh\n" * len(ran), (self.work / "entrypoints").read_text())
                self.assertEqual(ran, sorted(log.stem for log in self.work.glob("repo-sync*.log")))
                for path in [self.work / "entrypoints", *self.work.glob("repo-sync*.log")]:
                    path.unlink()
        done = self.leg("tools", "repo-sync-1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.work / "entrypoints").exists(), "the tools leg still runs repo-sync")

    def test_machine_setup_runs_in_a_leg_of_its_own_one_suite_a_shard(self):
        """sd:16319: shard n of the leg runs machine-setup-n alone, the whole
        name runs every part, and the tools leg runs none."""
        self.entrypoint("local-machine-setup/machine-setup.sh")
        parts = [f"machine-setup-{n}" for n in range(1, 9)]
        for leg, extra, ran in (*(("machine-setup", {"SUITE_SHARD": f"{n}/8"}, [parts[n - 1]]) for n in range(1, 9)),
                                ("machine-setup", {"SUITE_ONLY": "machine-setup"}, parts),
                                ("tools", {"SUITE_ONLY": "machine-setup"}, [])):
            with self.subTest(leg=leg, extra=extra):
                done = subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), "leg", leg],
                                      cwd=self.root, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                      timeout=60, env={**self.environment, **extra})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran, sorted(log.stem for log in self.work.glob("machine-setup*.log")))
                for path in self.work.glob("machine-setup*.log"):
                    path.unlink()

    def test_the_whole_name_runs_every_part(self):
        """NEW (sd:3962). SUITE_ONLY=repo-sync runs repo-sync-1 and
        repo-sync-2; the name of one part runs that part alone."""
        self.entrypoint("local-repo-sync/repo-sync.sh")
        for only, ran in (("repo-sync", ["repo-sync-1", "repo-sync-2"]), ("repo-sync-2", ["repo-sync-2"]),
                          ("repo-syn", [])):
            with self.subTest(only=only):
                done = self.leg("repo-sync", only)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran, sorted(log.stem for log in self.work.glob("repo-sync*.log")))
                for path in [self.work / "entrypoints", *self.work.glob("repo-sync*.log")]:
                    path.unlink(missing_ok=True)

    def test_the_repo_sync_suites_split_its_test_modules_between_them(self):
        """sd:3962: each repo-sync suite takes the modules its -p pattern
        matches. Every module must match exactly one, or it runs twice or
        never."""
        patterns = re.findall(r"(?m)^\s*run_suite repo-sync-\d sh local-repo-sync/repo-sync\.sh test -v -p '([^']+)'",
                              (ROOT / "tests/ci-native.sh").read_text())
        self.assertEqual(2, len(patterns), patterns)
        modules = sorted(path.name for path in (ROOT / "local-repo-sync/tests").glob("test_*.py"))
        self.assertTrue(modules)
        for module in modules:
            self.assertEqual(1, sum(fnmatch.fnmatch(module, pattern) for pattern in patterns), module)
        self.assertTrue(all(any(fnmatch.fnmatch(module, pattern) for module in modules) for pattern in patterns),
                        "a pattern that matches no module runs no test")

    def test_the_machine_setup_suites_split_its_tests_by_stage(self):
        """sd:13794: each machine-setup suite names the modules of its stages
        with -k, or, for test_promote, a half of its tests by name
        (sd:16319). Every test must match exactly one suite, or it runs twice
        or never; a new module that matches none joins its stage's line."""
        text = (ROOT / "tests/ci-native.sh").read_text().replace("\\\n", " ")
        lines = re.findall(r"(?m)^\s*run_suite (machine-setup-[1-9]) sh local-machine-setup/machine-setup\.sh test -v (.*)$",
                           text)
        self.assertEqual(text.count("run_suite machine-setup-"), len(lines), lines)
        suites = {}
        for name, options in lines:
            words = shlex.split(options)
            self.assertEqual({"-k"}, set(words[::2]), f"{name} selects by something other than its stages")
            suites[name] = words[1::2]
        self.assertEqual(len(lines), len(suites), "a suite name is used twice")
        tests = [f"tests.{path.stem}.AnyCase.{test}"
                 for path in sorted((ROOT / "local-machine-setup/tests").glob("test_*.py"))
                 for test in ["test_any", *re.findall(r"(?m)^\s+def (test_\w+)\(", path.read_text())]]
        self.assertTrue(tests)
        for test in tests:
            found = [name for name, patterns in suites.items()
                     if any(fnmatch.fnmatchcase(test, pattern) for pattern in patterns)]
            self.assertEqual(1, len(found), f"{test}: {found}")
        for name, patterns in suites.items():
            for pattern in patterns:
                # unittest reads a pattern with no `*` as a substring
                self.assertRegex(pattern, r"^tests\.test_\w+(\.|_|\.\*\.test_[\w!\[\]]+)\*$", name)
                self.assertTrue(any(fnmatch.fnmatchcase(test, pattern) for test in tests),
                                f"{name}: {pattern} matches no test")

    def test_a_scoped_leg_runs_only_the_suites_of_its_folders(self):
        """sd:11314: SUITE_FOLDERS names the folders whose suites run; a
        suite of another folder is skipped, and unset or `*` runs all."""
        self.entrypoint("local-repo-sync/repo-sync.sh")
        for folders, ran in (("", []), ("local-jev", []), ("local-jev local-repo-sync", ["repo-sync-1", "repo-sync-2"]),
                             ("*", ["repo-sync-1", "repo-sync-2"]), (None, ["repo-sync-1", "repo-sync-2"])):
            with self.subTest(folders=folders):
                scope = {} if folders is None else {"SUITE_FOLDERS": folders}
                done = subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), "leg", "repo-sync"],
                                      cwd=self.root, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                      timeout=60, env={**self.environment, **scope})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran, sorted(log.stem for log in self.work.glob("repo-sync*.log")))
                for path in [self.work / "entrypoints", *self.work.glob("repo-sync*.log")]:
                    path.unlink(missing_ok=True)

    def test_the_lib_suites_run_when_lib_is_in_scope(self):
        """sd:11314 class pass: lib's suites read every tool folder, so
        the scope names lib for any tool change and its lines then run."""
        for name in ("test_config.py", "test_bounded.py", "test_reclaim.py", "test_runtime_move.py",
                     "test_brew_python.py", "test_program_paths.py"):
            (self.root / "lib/tests").mkdir(parents=True, exist_ok=True)
            (self.root / "lib/tests" / name).write_text("print('Ran 1 test in 0.001s')\n")
        for folders, ran in (("local-none", []),
                             ("local-none lib", ["lib", "lib-bounded", "lib-brew-python",
                                                 "lib-program-paths", "lib-reclaim",
                                                 "lib-runtime-move"])):
            with self.subTest(folders=folders):
                done = subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), "leg", "tools"],
                                      cwd=self.root, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                      timeout=60, env={**self.environment, "SUITE_FOLDERS": folders})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran, sorted(log.stem for log in self.work.glob("lib*.log")))
                for path in self.work.glob("lib*.log"):
                    path.unlink()

    def test_a_leg_without_the_named_suite_runs_nothing(self):
        for leg in ("shared", "tools"):
            with self.subTest(leg=leg):
                done = self.leg(leg, "repo-sync-1")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertFalse((self.work / "entrypoints").exists())
                self.assertFalse((self.work / "repo-sync-1.log").exists())


# A python3 that records each call, and a gate-venv.sh that records its
# own; the venv's python passes every check.
RECORDER = "#!/bin/sh\necho \"$0 $*\" >> \"$CI_WORK_ROOT/calls\"\n"


class VenvOnly(unittest.TestCase):
    """sd:10177: `ci-native.sh venv` builds the venv and runs none of the
    preflight's repository-wide checks; `preflight` still runs them."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ci-native-venv-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root, self.work, pack, bin_dir = base / "root", base / "work", base / "pack", base / "bin"
        for folder in (self.root / "tests", self.work / "venv/bin", pack / "bin", pack / "lib/sd_db", bin_dir):
            folder.mkdir(parents=True)
        shutil.copy(ROOT / "tests/ci-native.sh", self.root / "tests/ci-native.sh")
        shutil.copy(ROOT / "tests/gate-scope.sh", self.root / "tests/gate-scope.sh")
        for name in ("sd-ship", "sd-docs-lint"):
            (pack / "bin" / name).write_text(RECORDER)
            (pack / "bin" / name).chmod(0o755)
        for path in (bin_dir / "python3", self.work / "venv/bin/python", self.root / "tests/gate-venv.sh"):
            path.write_text(RECORDER)
            path.chmod(0o755)
        self.environment = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(base), "CI_SYSTEM_ROOT": str(self.root),
                            "CI_WORK_ROOT": str(self.work), "SD_ACCEPTANCE_PACK": str(pack)}

    def run_mode(self, mode):
        done = subprocess.run(["bash", str(self.root / "tests/ci-native.sh"), mode], cwd=self.root,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                              env=self.environment)
        calls = (self.work / "calls").read_text() if (self.work / "calls").exists() else ""
        (self.work / "calls").unlink(missing_ok=True)
        return done, calls

    def test_venv_builds_the_venv_and_runs_no_repository_check(self):
        done, calls = self.run_mode("venv")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("gate-venv.sh", calls)
        self.assertNotIn("tests/test_", calls)

    def test_preflight_still_runs_the_repository_checks(self):
        _done, calls = self.run_mode("preflight")
        self.assertIn("tests/test_jev_contract.py", calls)


# Stand-ins for run-macos-only.sh: uname says Darwin, and python3 stops the
# run at its venv, after the line that names the pack it installs from.
UNAME = "#!/bin/sh\necho Darwin\n"
NO_PYTHON = "#!/bin/sh\nexit 9\n"


class MacosRunnerPack(unittest.TestCase):
    """sd:3534: run by hand, run-macos-only.sh installed sd_db from the live
    pack checkout; it takes the pinned .ci/pack, or SD_ACCEPTANCE_PACK."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="macos-runner-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root, self.home, bin_dir = self.base / "root", self.base / "home", self.base / "bin"
        for folder in (self.root / "tests", bin_dir):
            folder.mkdir(parents=True)
        shutil.copy(ROOT / "tests/run-macos-only.sh", self.root / "tests/run-macos-only.sh")
        (self.root / "tests/macos-only-suites.txt").write_text("one sh one.sh\n")
        for name, body in (("uname", UNAME), ("python3", NO_PYTHON)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.environment = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(self.home)}
        # The live pack, where the runner used to look, one commit past the pin.
        self.live = self.pack(self.home / "repos/platypeeps/sd-workflow", commits=2)
        self.pin = git("rev-parse", "HEAD~1", cwd=self.live)
        (self.root / ".sd-pack-rev").write_text(self.pin + "\n")

    @staticmethod
    def pack(path, commits=1):
        (path / "lib").mkdir(parents=True)
        (path / "bin").mkdir()
        (path / "bin/sd-ship").write_text("")
        git("init", "-q", cwd=path)
        for n in range(commits):
            (path / "lib/pyproject.toml").write_text(f"# {n}\n")
            git("add", "-A", cwd=path)
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", f"pack {n}",
                cwd=path)
        return path

    def run_it(self, **extra):
        return subprocess.run(["sh", str(self.root / "tests/run-macos-only.sh"), "one"], capture_output=True,
                              text=True, env={**self.environment, **extra}, stdin=subprocess.DEVNULL, timeout=60)

    def test_it_installs_from_ci_pack_at_the_pin(self):
        ci = self.root / ".ci/pack"
        ci.parent.mkdir()
        git("clone", "-q", str(self.live), str(ci), cwd=self.base)
        git("-c", "advice.detachedHead=false", "checkout", "-q", self.pin, cwd=ci)
        done = self.run_it()
        self.assertIn(f"== installing sd_db from {ci}/lib at {self.pin}", done.stdout, done.stderr)

    def test_with_no_pinned_copy_it_refuses_and_names_make_test(self):
        done = self.run_it()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f".ci/pack is not at the pin in .sd-pack-rev ({self.pin}); run make test SUITE=<suite>",
                      done.stderr)
        self.assertNotIn("installing", done.stdout)

    def test_a_copy_off_the_pin_is_refused(self):
        ci = self.root / ".ci/pack"
        ci.parent.mkdir()
        git("clone", "-q", str(self.live), str(ci), cwd=self.base)
        done = self.run_it()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(".ci/pack is not at the pin", done.stderr)

    def test_sd_acceptance_pack_still_names_the_pack(self):
        done = self.run_it(SD_ACCEPTANCE_PACK=str(self.live))
        self.assertIn(f"== installing sd_db from {self.live}/lib at {git('rev-parse', 'HEAD', cwd=self.live)}",
                      done.stdout, done.stderr)


class PreflightAlone(CheckFixture):
    """sd:13840: `check.sh preflight`, which `make precheck` runs. sd-check runs a `precheck` target before
    its slot wait, and a build run's review runs it at each head; system had none, so a file-mode failure
    the touched suites missed reached the lane (sd:13543)."""

    def test_it_runs_the_preflight_and_no_suite(self):
        done = self.check("preflight")
        self.assertTrue((self.root / "preflight-ran").exists())
        self.assertFalse((self.root / "venv-ran").exists(), "the preflight builds its own venv; no leg ran")
        self.assertEqual(self.ran(), [])
        self.assertRegex(done.stdout, r"check\.sh: preflight passed in \d+s\n")
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root / ".ci/pack"), self.pin)

    def test_a_failing_preflight_fails_it_and_is_named(self):
        (self.root / "fail-preflight").touch()
        done = self.check("preflight", expect=5)
        self.assertRegex(done.stdout, r"shard preflight: \d+s exit=5\n")
        self.assertEqual(self.ran(), [])

    def test_a_preflight_that_reached_the_real_launchctl_fails(self):
        (self.root / "leak-preflight").touch()
        done = self.check("preflight", expect=1)
        self.assertIn("== launchctl calls that missed their stub", done.stdout)
        self.assertNotIn("preflight passed", done.stdout)

    def test_it_takes_no_argument(self):
        self.check("preflight", "extra", expect=1)
        self.assertFalse((self.root / "preflight-ran").exists())


class PrecheckRecord(CheckFixture):
    """sd:13843: the lane runs `make precheck`, then `make check` in the same worktree, and the preflight ran
    twice, about 3 minutes each. A precheck that passed at a clean head records it in .ci/; `run` at that
    head skips the preflight, builds the venv and says so in one line. Another head, a changed tree, no record
    or CHECK_FULL=1 runs the preflight."""

    def setUp(self):
        super().setUp()
        (self.root / ".gitignore").write_text(".ci/\nran\ncounts\nvenvs\nscopes\nrunning/\npreflight-ran\n"
                                             "venv-ran\npids\n")
        git("init", "-q", "-b", "main", cwd=self.root)
        commit(self.root, "base")
        self.head = git("rev-parse", "HEAD", cwd=self.root)

    def precheck_then_run(self, **extra):
        self.check("preflight")
        (self.root / "preflight-ran").unlink()
        return self.check("run", **extra)

    def test_run_at_the_head_the_precheck_passed_skips_the_preflight(self):
        done = self.precheck_then_run()
        self.assertFalse((self.root / "preflight-ran").exists(), done.stdout)
        self.assertTrue((self.root / "venv-ran").exists(), "a skipped preflight still builds the venv")
        self.assertIn(f"check.sh: make precheck passed at {self.head}; the preflight is skipped\n", done.stdout)
        self.assertEqual(len(self.ran()), JOBS)

    def test_run_at_another_head_runs_the_preflight(self):
        self.check("preflight")
        (self.root / "preflight-ran").unlink()
        (self.root / "new").write_text("x\n")
        commit(self.root, "next")
        done = self.check("run")
        self.assertTrue((self.root / "preflight-ran").exists())
        self.assertNotIn("the preflight is skipped", done.stdout)

    def test_a_changed_tree_runs_the_preflight(self):
        self.check("preflight")
        (self.root / "preflight-ran").unlink()
        (self.root / "untracked").write_text("x\n")
        self.check("run")
        self.assertTrue((self.root / "preflight-ran").exists())

    def test_a_precheck_on_a_changed_tree_records_nothing(self):
        (self.root / "untracked").write_text("x\n")
        self.check("preflight")
        self.assertFalse((self.root / ".ci/precheck-passed").exists())

    def test_no_record_runs_the_preflight(self):
        self.check("run")
        self.assertTrue((self.root / "preflight-ran").exists())

    def test_a_failed_precheck_removes_the_record(self):
        self.check("preflight")
        with open(self.root / ".git/info/exclude", "a") as exclude:
            exclude.write("fail-preflight\n")
        (self.root / "fail-preflight").touch()
        self.check("preflight", expect=5)
        self.assertFalse((self.root / ".ci/precheck-passed").exists())

    def test_a_full_run_runs_the_preflight(self):
        self.precheck_then_run(CHECK_FULL="1")
        self.assertTrue((self.root / "preflight-ran").exists())


class ThePrecheckTarget(unittest.TestCase):
    """sd:13840: the Makefile declares `precheck`, the target sd-check and a build run's review look for."""

    def test_it_runs_the_preflight_in_the_gate_s_environment(self):
        run = subprocess.run(["make", "-n", "precheck"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([line for line in run.stdout.splitlines() if line.strip()], ["sh tests/check.sh preflight"])


class ThePostMergeTarget(unittest.TestCase):
    """sd:3568: the lane runs `make post-merge` after a merge (pack sd:3566)."""

    def test_it_refreshes_the_hub_then_the_prompt_then_checks_health(self):
        run = subprocess.run(["make", "-n", "post-merge"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = [line for line in run.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3, run.stdout)
        for line, tool in zip(lines, ("local-repo-sync/repo-sync.sh refresh",
                                      "local-agent-prompt/agent-prompt.sh refresh --apply",
                                      '/dashboard/dashboard.sh" health')):
            with self.subTest(tool=tool):
                self.assertIn(tool, line)

    def test_the_refresh_gives_up_on_the_gates_while_the_lane_cap_leaves_time_for_the_rest(self):
        # The lane ends `make post-merge` at the pack's POST_MERGE_SECONDS (600). The refresh's drain waited up to 45
        # minutes for gates run by hand, so the target timed out, and could be killed mid-move (sd:5799). Its bound
        # must leave the moves, the prompt refresh and the health check two minutes at least.
        run = subprocess.run(["make", "-n", "post-merge"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        refresh = run.stdout.splitlines()[0]
        wait = re.search(r"\bREPO_SYNC_DRAIN_WAIT=(\d+) ", refresh)
        self.assertIsNotNone(wait, refresh)
        self.assertLessEqual(int(wait.group(1)), 600 - 120, refresh)
        self.assertGreater(int(wait.group(1)), 0, refresh)
        # No lane starts an entry while it waits, and past it the follow job takes over: no longer than a tick (sd:16263).
        self.assertLessEqual(int(wait.group(1)), 60, refresh)

    def test_the_refresh_waits_on_the_lanes_not_on_gates_run_by_hand(self):
        # A gate run by hand outlasted the bound, so the hub kept the old commit (sd:5799 note #27210).
        run = subprocess.run(["make", "-n", "post-merge"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout.splitlines()[0], r"\bREPO_SYNC_LANES_ONLY=1 ")

    def test_a_busy_lane_defers_the_refresh_to_the_hub_follow_job(self):
        # A busy unrelated lane past the bound failed the merge's post-merge and starved system (sd:13508).
        run = subprocess.run(["make", "-n", "post-merge"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout.splitlines()[0], r"\bREPO_SYNC_DEFER_BUSY=1 ")

    def test_the_health_check_waits_for_the_restarted_dashboard(self):
        # The refresh restarts the dashboard; one try at --wait 0 failed while the new process started (sd:9120).
        run = subprocess.run(["make", "-n", "post-merge"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout.splitlines()[2], r'dashboard\.sh" health --wait 30$')


def commit(root, message):
    git("add", "-A", cwd=root)
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", message, cwd=root)


class GateScope(CheckFixture):
    """sd:11314: `check.sh run` runs the suites the change since origin/main
    needs. tests/gate-scope.sh maps the changed paths to tool folders."""

    def setUp(self):
        super().setUp()
        for folder, text in (("local-a", "a\n"), ("local-b", "calls local-a/a.sh\n"), ("local-c", "c\n"),
                             ("lib", "lib\n"), ("docs", "doc\n")):
            (self.root / folder).mkdir()
            (self.root / folder / "file").write_text(text)
        (self.root / ".gitignore").write_text(".ci/\nran\ncounts\nvenvs\nscopes\nrunning/\npreflight-ran\nvenv-ran\npids\nholds-*\n")
        git("init", "-q", "-b", "main", cwd=self.root)
        commit(self.root, "base")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.nightly()

    def nightly(self, verdict="pass", hours=1.0):
        """The doctor gate record of the last full run, `hours` ago."""
        record = self.base / "state/machine-setup/doctor-gate-last"
        record.parent.mkdir(parents=True, exist_ok=True)
        ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
        record.write_text(f"verdict={verdict}\nended={ended}\nsystem=abc\nsystem_exit=0\n")
        return record

    def scope(self, **extra):
        done = subprocess.run(["sh", "-c", '. tests/gate-scope.sh; gate_scope "$PWD"'], cwd=self.root,
                              capture_output=True, text=True, check=True, env={**os.environ, **extra})
        return done.stdout.strip()

    def change(self, path, text="changed\n"):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def test_a_tool_folder_runs_its_suites_its_callers_and_lib(self):
        self.change("local-a/file")
        commit(self.root, "a")
        self.assertEqual({"local-a", "local-b", "lib"}, set(self.scope().split()))

    def test_an_uncommitted_or_untracked_change_counts(self):
        self.change("local-c/new")
        self.assertEqual({"local-c", "lib"}, set(self.scope().split()))

    def test_a_path_a_pattern_scan_reads_runs_that_scan(self):
        """sd:11314 class pass: suites that read every tool folder by a
        pattern, not by name, run when a path they match changes."""
        for path, text, scanner in (("local-c/.env.example", "X=change-me\n", "local-config-check"),
                                    ("local-c/notify.conf.example", "x\n", "local-config-check"),
                                    ("local-c/c.plist.template", "x\n", "local-machine-setup"),
                                    ("local-c/file", "if jev enabled JEV_C_STAGE; then\n", "local-machine-setup")):
            with self.subTest(path=path):
                git("reset", "-q", "--hard", "origin/main", cwd=self.root)
                git("clean", "-qfd", cwd=self.root)
                self.change(path, text)
                commit(self.root, path)
                self.assertIn(scanner, self.scope().split())
                git("reset", "-q", "--hard", "origin/main", cwd=self.root)
        self.change("local-c/file", "plain\n")
        self.assertEqual({"local-c", "lib"}, set(self.scope().split()))

    def test_a_launcher_beside_a_plist_template_runs_machine_setup(self):
        """Lead review of sd:11314: test_launchagent_launchers reads the
        script a template launches from its own folder (@DIR@), so a
        change to that script alone runs local-machine-setup; a folder
        with no template does not."""
        self.change("local-c/c.plist.template", "<plist>@DIR@/c.sh</plist>\n")
        self.change("local-c/c.sh", "run\n")
        commit(self.root, "template")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.change("local-c/c.sh", "exec uv cache prune\n")
        commit(self.root, "launcher")
        self.assertIn("local-machine-setup", self.scope().split())
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.change("local-a/file", "y\n")
        self.assertNotIn("local-machine-setup", self.scope().split())

    def test_a_changed_folder_already_in_scope_still_gets_its_own_callers(self):
        """sd:11314 class pass: a folder in scope for another reason (a
        caller of an earlier folder, a pattern scanner, the JEV_ rule)
        that also changed keeps its own caller search and JEV_ check."""
        for folder in ("local-config-check", "local-machine-setup"):
            (self.root / folder).mkdir()
            (self.root / folder / "file").write_text("x\n")
        (self.root / "local-d").mkdir()
        (self.root / "local-d/file").write_text("calls local-b, local-config-check and local-machine-setup\n")
        commit(self.root, "callers")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        cases = (
            # local-b enters as local-a's caller, then changed itself.
            (("local-a/file", "x\n"), ("local-b/file", "calls local-a/a.sh, changed\n")),
            # local-config-check enters as the *.example scanner.
            (("local-a/.env.example", "X=change-me\n"), ("local-config-check/file", "changed\n")),
            # local-machine-setup enters as the *.plist.template scanner.
            (("local-a/a.plist.template", "x\n"), ("local-machine-setup/file", "changed\n")),
            # local-machine-setup enters through the JEV_ rule.
            (("local-a/file", "JEV_A_STAGE\n"), ("local-machine-setup/file", "changed\n")),
        )
        for changes in cases:
            with self.subTest(changes=changes):
                git("reset", "-q", "--hard", "origin/main", cwd=self.root)
                for path, text in changes:
                    self.change(path, text)
                # Committed: a new file then sorts with the tracked paths.
                commit(self.root, "change")
                self.assertIn("local-d", self.scope().split())
        # local-b enters as local-a's caller; its own diff drops a JEV_ word.
        git("reset", "-q", "--hard", "origin/main", cwd=self.root)
        self.change("local-b/file", "calls local-a/a.sh JEV_B_STAGE\n")
        commit(self.root, "reader")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.change("local-a/file", "x\n")
        self.change("local-b/file", "calls local-a/a.sh\n")
        self.assertIn("local-machine-setup", self.scope().split())

    def test_a_removed_jev_switch_reader_runs_machine_setup(self):
        self.change("local-c/file", "JEV_C_STAGE\n")
        commit(self.root, "reader")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.change("local-c/file", "gone\n")
        self.assertIn("local-machine-setup", self.scope().split())

    def test_docs_alone_run_no_tool_suite(self):
        self.change("docs/file")
        self.change("README.md")
        self.assertEqual("", self.scope())

    def test_lib_tests_a_root_file_or_an_odd_path_run_everything(self):
        # local-c: a folder deleted whole that no file names.
        for path in ("lib/file", "tests/new", "Makefile", "local-a/caf\u00e9", "local-c"):
            with self.subTest(path=path):
                git("reset", "-q", "--hard", "origin/main", cwd=self.root)
                git("clean", "-qfd", cwd=self.root)
                if path == "local-c":
                    shutil.rmtree(self.root / path)
                else:
                    self.change(path)
                self.assertEqual("*", self.scope())

    def test_no_base_runs_everything(self):
        self.change("local-a/file")
        self.assertEqual("*", self.scope(CHECK_BASE="no-such-ref"))

    def test_suite_in_scope(self):
        def in_scope(folders, *words):
            return subprocess.run(["sh", "-c", '. tests/gate-scope.sh; suite_in_scope "$@"', "sh", *words],
                                  cwd=self.root, env={**os.environ, "SUITE_FOLDERS": folders}).returncode == 0
        self.assertTrue(in_scope("local-a", "sh", "local-a/a.sh", "test", "-v"))
        self.assertFalse(in_scope("local-ab", "sh", "local-a/a.sh", "test"))
        self.assertFalse(in_scope("", "$PYTHON", "lib/tests/test_config.py"))
        self.assertTrue(in_scope("", "$PYTHON", "tests/test_findings_contract.py", "-v"))
        self.assertTrue(in_scope("*", "sh", "local-a/a.sh"))

    def test_run_passes_the_scope_and_utc_to_every_job(self):
        self.change("local-a/file")
        commit(self.root, "a")
        done = self.check()
        self.assertIn("check.sh: scope: lib local-a local-b\n", done.stdout)
        scopes = set((self.root / "scopes").read_text().splitlines())
        self.assertIn("leg tools TZ=UTC SUITE_FOLDERS=lib local-a local-b", scopes)
        (self.root / "scopes").unlink()
        done = self.check(CHECK_FULL="1")
        self.assertIn("check.sh: scope: every suite\n", done.stdout)
        self.assertIn("leg tools TZ=UTC SUITE_FOLDERS=*", (self.root / "scopes").read_text())

    def test_no_recent_passing_nightly_run_runs_every_suite(self):
        """sd:11314: the scope leans on the nightly full run. A machine whose
        job copy is still weekly, failed or never ran gates in full."""
        self.change("local-a/file")
        commit(self.root, "a")
        record = self.base / "state/machine-setup/doctor-gate-last"
        for case in ("stale", "fail", "future", "garbled", "missing"):
            with self.subTest(case=case):
                if case == "stale":
                    self.nightly(hours=27)
                elif case == "fail":
                    self.nightly(verdict="fail")
                elif case == "future":
                    self.nightly(hours=-1)
                elif case == "garbled":
                    record.write_text("verdict=pass\nended=yesterday\n")
                else:
                    record.unlink()
                done = self.check()
                self.assertIn("check.sh: scope: every suite", done.stdout)
                self.assertIn("no passing full run", done.stdout)
        self.nightly(hours=25)
        self.assertIn("check.sh: scope: lib local-a local-b\n", self.check().stdout)

    def test_a_suite_run_is_never_scoped(self):
        self.change("local-a/file")
        commit(self.root, "a")
        (self.root / "holds-shared-findings").write_text("")
        self.check("suite", "findings")
        self.assertIn("SUITE_FOLDERS=*", (self.root / "scopes").read_text())

    def test_a_macos_suite_of_a_folder_out_of_scope_is_left_out(self):
        (self.root / "tests/run-macos-only.sh").write_text(MACOS.replace("echo 'two sh two.sh'",
                                                                         "echo 'two sh local-c/two.sh'"))
        commit(self.root, "list")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.root)
        self.change("local-a/file")
        commit(self.root, "a")
        done = self.check()
        # Off a Mac no macOS job is listed at all.
        self.assertEqual(platform.system() == "Darwin", "== macos-one " in done.stdout)
        self.assertNotIn("== macos-two ", done.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1)
