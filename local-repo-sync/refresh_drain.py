"""Drain the lanes, then run `repo-sync.sh refresh` or `follow` as a child (sd:3099).

`repo-sync.sh refresh` and `follow` (sd:3100) call this first, because
POSIX sh cannot hold a flock. It takes every lane's runner lock under the lane root: while one is
held, that lane's `lane run` exits at once and its queued entries stay
pending. A running lane keeps its lock until its run ends. Each pass tries
every lock first and keeps the ones it gets, then waits for the busy ones:
waiting on one lane at a time let `lane run --hosted` go on to the next lane,
so the drain chased it through every queue (sd:3265). With every lock held it
waits until the gate holders `sd gate status --json` showed at that moment
have ended. A gate admitted later is no lane's: a lane gates only under its
held runner lock. Waiting for an idle gate starved a busy machine for hours,
since new gates kept arriving (sd:3265). Follow does not wait on the gate
(sd:4046): a lane's gate runs under its runner lock, which follow holds, and
waiting out gates started by hand left each satellite in BuildMismatch for
15 to 35 minutes after every hub migration. A refresh with
REPO_SYNC_LANES_ONLY=1, as `make post-merge` runs it, skips that wait too:
a gate run by hand outlasted the lane's 600-second cap on the target, and
the hub kept the old commit (sd:5799). `machine-setup.sh promote` (sd:4012)
does wait on them, and also holds every ship lock in this satellite's ship-lock
folder: a ship or gate run by hand holds no lane lock, and the role moves under
it. It reads the lane root from this machine's pack config, never through
`sd`, which may reach the dead hub. Then it runs the refresh steps with
REPO_SYNC_LANES_HELD=1 and exits with their status. The child inherits the lock descriptors and this process keeps its
copies, so the locks stay held until both have exited: a `kill -9` of this
process leaves them with the child until its last step ends. No step leaves
a process behind to keep them: services restart through launchd, which
passes no descriptor on, and the child's git runs gc and maintenance in the
foreground and starts no fsmonitor daemon. TERM, INT and HUP do not end
this process before the child; it waits for it.

A lane whose runner never ran has no lock file yet: every folder under the
lane root, every repository in the registry (`sd-db repo list`, which
`lane run --hosted` reads; for `refresh` only) and every name in
REPO_SYNC_LANE_NAMES (the conf's checkouts) gets one, made and held here; a
lane is named after its checkout's folder. A pass that takes a new lock
checks the gate again, so a gate a new lane's runner left is seen.

Before any lane lock it takes the machine's refresh lock, `refresh.lock`
in the lane root, and waits while another refresh or follow holds it
(sd:3999). Two drains at once each held part of the lane locks and waited
for the rest: a manual refresh and a lane's post-merge refresh, run once
that lane let go of its lock, waited on each other until the bound. The
second waits rather than exits 0: the first may have fetched before the
merge the second is for, or move other paths. The child inherits this lock
with the lane locks.

The wait is bounded: 45 minutes in total for the refresh lock, the lane
locks and the gate together (operator ruling), or REPO_SYNC_DRAIN_WAIT
seconds. Past it, refresh refuses with nothing moved and names what was
busy. Follow skips instead and exits 0 (sd:5111): it runs every five
minutes, so the next slot tries again, and a busy lane is no failure. A
refresh with REPO_SYNC_DEFER_BUSY=1, as `make post-merge` runs it, writes
the marker REPO_SYNC_DEFER_MARKER names and exits 0; the hub's follow
runs the paired refresh it asks for (sd:13508).

Usage: refresh_drain.py <repo-sync.sh> refresh|follow [path ...], or <machine-setup.sh> promote [args ...]
"""

import fcntl
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time

DEFAULT_WAIT = 45 * 60
NOTE_EVERY = 60
MANUAL = ("To move a checkout by hand while no lane runs: "
          "git -C <checkout> switch --detach origin/main; in the command pack, "
          "then make -C <checkout> setup.")


class Refused(Exception):
    def __init__(self, message, manual=False, busy=False):
        super().__init__(message)
        self.manual = manual
        self.busy = busy


def lane_root(env, local=False):
    """The pack's lane_root(): SD_LANE_ROOT, the sd.lane_root setting, the state default.
    `local` reads the setting from this machine's pack config, never through `sd`."""
    value = env.get("SD_LANE_ROOT") or (lane_root_file(env) if local else lane_root_setting(env))
    if value:
        return pathlib.Path(os.path.expanduser(value))
    return state_home(env) / "sd" / "lanes"


def state_home(env):
    state = env.get("XDG_STATE_HOME", "")
    if not os.path.isabs(state):
        state = os.path.join(env.get("HOME") or os.path.expanduser("~"), ".local/state")
    return pathlib.Path(state)


def pack_root(env):
    return pathlib.Path(env.get("SD_PACK_ROOT") or pathlib.Path.home() / "repos/platypeeps/sd-workflow").expanduser()


def lane_root_file(env):
    """sd.lane_root as the pack's own `file_setting` reads it from this machine's
    config file. Promote drains while the hub is dead, and an `sd` that reaches
    it would refuse the drain before anything moved (sd:4012). A failed read is
    no answer, so it refuses rather than guess the default."""
    # sd_lib sits in lib/sd_pack since pack sd:11310, in bin/ before it.
    dirs = [str(pack_root(env) / "lib" / "sd_pack"), str(pack_root(env) / "bin")]
    sys.path[:0] = dirs
    try:
        import sd_lib  # noqa: PLC0415 - the pack's copy, found only here
        return sd_lib.file_setting("lane_root", env)
    except Exception as error:  # noqa: BLE001 - any failure is no answer
        raise Refused(f"sd.lane_root was not read from this machine's pack config "
                      f"(sd_lib.py in {' or '.join(dirs)}): "
                      f"{type(error).__name__}: {error}", manual=True) from None
    finally:
        for folder in dirs:
            sys.path.remove(folder)


def lane_root_setting(env):
    """The sd.lane_root setting, or None when it is unset or sd is absent."""
    try:
        out = subprocess.run(["sd", "config", "get", "sd.lane_root"], capture_output=True,
                             text=True, env=env, timeout=120)
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        raise Refused("sd config get sd.lane_root did not answer in 120s", manual=True) from None
    if out.returncode == 0:
        return out.stdout.strip() or None
    # Only "unset" falls back: guessing past a broken setting drains the wrong folder.
    if "is not set" in out.stderr:
        return None
    raise Refused(f"sd config get sd.lane_root failed: {out.stderr.strip()[-300:]}", manual=True)


def wait(busy, deadline, limit):
    """Call busy() each second until it returns None; it names what is busy."""
    noted = None
    while True:
        what = busy()
        if what is None:
            return
        now = time.monotonic()
        if now >= deadline:
            raise Refused(f"still waiting for {what} after {limit}s", busy=True)
        if noted is None or now - noted >= NOTE_EVERY:
            print(f"waiting for {what}", flush=True)
            noted = now
        time.sleep(1)


def take_refresh_lock(root, deadline, limit):
    """Take the machine's refresh lock in root, waiting while another drain
    holds it; returns its path and handle."""
    lock = root / "refresh.lock"
    try:
        root.mkdir(parents=True, exist_ok=True)
        handle = open(lock, "a", encoding="utf-8")
    except OSError as error:
        raise Refused(f"cannot open {lock}: {error.strerror}") from None

    def busy():
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return f"another refresh or follow (it holds {lock})"
        return None

    wait(busy, deadline, limit)
    return lock, handle


def take_locks(root, held, deadline, limit, names=()):
    """Take each runner lock under root not yet held, making the missing ones
    of lane folders and named lanes; returns how many were new. It tries them
    all before it waits, so a lane it already holds starts no new run."""
    lanes = {folder.parent.name for folder in root.glob("*/lane")} | set(names)
    locks = {root / name / "lane" / "queue" / "runner.lock" for name in lanes}
    new = [lock for lock in sorted(locks | set(root.glob("*/lane/queue/runner.lock"))) if lock not in held]
    for lock in new:
        try:
            lock.parent.mkdir(parents=True, exist_ok=True)
            held[lock] = open(lock, "a", encoding="utf-8")
        except OSError as error:
            raise Refused(f"cannot open {lock}: {error.strerror}") from None
    busy = list(new)

    def still_busy():
        for lock in list(busy):
            try:
                fcntl.flock(held[lock], fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            busy.remove(lock)
        if not busy:
            return None
        return "; ".join(f"lane {lock.parent.parent.parent.name} (its runner holds {lock})" for lock in busy)

    wait(still_busy, deadline, limit)
    return len(new)


def gate_holders(env, queued=None):
    """The holders `sd gate status --json` lists now, as a key per holder;
    `queued`, a set, gains the pid of each waiter."""
    try:
        out = subprocess.run(["sd", "gate", "status", "--json"], capture_output=True,
                             text=True, env=env, timeout=120)
    except subprocess.TimeoutExpired:
        raise Refused("sd gate status --json did not answer in 120s", manual=True) from None
    if out.returncode != 0:
        raise Refused(f"sd gate status --json exited {out.returncode}: {out.stderr.strip()[-300:]}",
                      manual=True)
    try:
        status = json.loads(out.stdout)
        holders, waiters = status["holders"], status["waiters"]
        if not isinstance(holders, list) or not isinstance(waiters, list) \
                or not all(isinstance(holder, dict) for holder in holders):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise Refused("sd gate status --json printed no holders and waiters lists", manual=True) from None
    if queued is not None:
        queued.update(waiter.get("pid") for waiter in waiters if isinstance(waiter, dict) and waiter.get("pid"))
    # A slot's next holder has another pid or start, so a key names one gate run.
    return {(holder.get("slot"), holder.get("pid"), holder.get("since")): holder for holder in holders}


def wait_gate(env, deadline, limit, queued=False):
    """Wait until each gate holder present now has ended; later ones do not count.
    With `queued`, a gate waiting now counts too, until its process ends:
    promote moves the role, and a gate queued before it would start under the
    old one. Its process, not the status list: between its ticket and its
    holder record, the list names it nowhere."""
    waiting = set() if queued else None
    first = gate_holders(env, waiting)

    def busy():
        left = [first[key] for key in gate_holders(env) if key in first]
        if queued:
            left += [{"pid": pid} for pid in sorted(waiting) if alive(pid)]
        if not left:
            return None
        pids = ", ".join(f"pid {holder.get('pid') or '?'}" for holder in left)
        return f"the gate: {len(left)} holder(s) that started before the lanes were held ({pids})"

    if first or waiting:
        wait(busy, deadline, limit)


def alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, OverflowError):
        return True
    return True


def take_ship_locks(env, held, deadline, limit):
    """Take every ship lock in this satellite's ship-lock folder, waiting while
    a ship run by hand holds one. Held through the role move, so no ship that
    started as a satellite's runs on after it (sd:4012)."""
    folder = state_home(env) / "sd" / "ship-locks"
    locks = sorted(folder.glob("*.lock")) if folder.is_dir() else []
    for lock in locks:
        try:
            held[lock] = open(lock, "a", encoding="utf-8")
        except OSError as error:
            raise Refused(f"cannot open {lock}: {error.strerror}") from None
    busy = list(locks)

    def still_busy():
        for lock in list(busy):
            try:
                fcntl.flock(held[lock], fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            busy.remove(lock)
        return "; ".join(f"a ship (it holds {lock})" for lock in busy) or None

    wait(still_busy, deadline, limit)
    return len(locks)


def registry_names(script, env):
    """The checkout folder names of every repository `sd-db repo list` holds."""
    sd_db = pack_root(env) / "bin" / "sd"
    try:
        out = subprocess.run([str(sd_db), "db", "repo", "list"], capture_output=True,
                             text=True, env=env, timeout=120)
    except subprocess.TimeoutExpired:
        raise Refused(f"{sd_db} db repo list did not answer in 120s", manual=True) from None
    if out.returncode != 0:
        raise Refused(f"{sd_db} db repo list exited {out.returncode}: "
                      f"{(out.stderr or out.stdout).strip()[-300:]}", manual=True)
    # "sd-db: <path>  <remote>  ...": two spaces end the path, which may hold one.
    return [os.path.basename(line[len("sd-db: "):].split("  ")[0].rstrip("/"))
            for line in out.stdout.splitlines() if line.startswith("sd-db: ")]


def drain(env, names=(), gate=True, promote=False):
    """Hold the refresh lock, then every lane lock, and with `gate` outwait
    the gates from before; returns the held handles. `promote` reads the lane
    root here and holds the ship locks too."""
    raw = env.get("REPO_SYNC_DRAIN_WAIT", str(DEFAULT_WAIT))
    if not raw.isdigit():
        raise Refused(f"REPO_SYNC_DRAIN_WAIT must be a number of seconds, got {raw!r}")
    limit = int(raw)
    deadline = time.monotonic() + limit
    root = lane_root(env, local=promote)
    has_sd = gate and shutil.which("sd", path=env.get("PATH")) is not None
    if gate and not has_sd:
        print("sd is not on PATH: no gate to wait on", flush=True)
    refresh, handle = take_refresh_lock(root, deadline, limit)
    held = {}
    ships = take_ship_locks(env, held, deadline, limit) if promote else 0
    # A lane folder made during the gate wait is taken on the next pass, and
    # its runner's gate is seen: each pass that takes a lock checks the gate.
    # The first pass checks it even with no lane at all.
    first = True
    while True:
        new = take_locks(root, held, deadline, limit, names)
        if not new and not first:
            break
        first = False
        if has_sd:
            wait_gate(env, deadline, limit, queued=promote)
    done = "every gate from before is done" if gate else "gates not waited on: a lane gates under its lock"
    print(f"lanes held: {len(held) - ships} runner lock(s) under {root}; {done}"
          + (f"; {ships} ship lock(s) held" if promote else ""), flush=True)
    return {refresh: handle, **held}


def main(argv):
    # promote is machine-setup.sh's (hub failover, sd:4012): no ship may run
    # while the database moves onto this machine.
    if len(argv) < 3 or argv[2] not in ("refresh", "follow", "promote"):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    script, verb, args = argv[1], argv[2], argv[3:]
    env = dict(os.environ)
    try:
        names = env.get("REPO_SYNC_LANE_NAMES", "").split()
        # Not on a satellite: `lane run` refuses there, and its sd_db may be
        # a build the hub refuses until follow moves it.
        if verb == "refresh":
            names += registry_names(script, env)
        # Promote waits for the gates from before, as refresh does: a gate or
        # ship run by hand holds no lane lock (sd:4012). REPO_SYNC_LANES_ONLY=1,
        # which `make post-merge` sets, waits on the lanes alone, as follow
        # does: a hand-run gate outlasted the lane's cap on the target (sd:5799).
        lanes_only = env.get("REPO_SYNC_LANES_ONLY", "") if verb == "refresh" else ""
        if lanes_only not in ("", "1"):
            raise Refused(f"REPO_SYNC_LANES_ONLY must be 1 or unset, got {lanes_only!r}")
        if env.get("REPO_SYNC_DEFER_BUSY", "") not in ("", "1"):
            raise Refused(f"REPO_SYNC_DEFER_BUSY must be 1 or unset, "
                          f"got {env['REPO_SYNC_DEFER_BUSY']!r}")
        gate = verb == "promote" or (verb == "refresh" and lanes_only != "1")
        held = drain(env, names, gate=gate, promote=verb == "promote")
    except Refused as refusal:
        if verb == "refresh" and refusal.busy and env.get("REPO_SYNC_DEFER_BUSY") == "1":
            return defer(env, refusal)
        marker = state_home(env) / "repo-sync" / "follow-intent"
        if verb == "follow" and refusal.busy:
            print(f"repo-sync.sh follow: skipped, nothing moved: {refusal}; the next run tries again")
            # A note, not a failure: busy ticks said nothing of the move
            # an earlier follow left unfinished (sd:15895).
            if marker.exists():
                print(f"follow  : an earlier follow is unfinished ({marker}); this run did not finish it")
            return 0
        print(f"repo-sync.sh {verb}: refused, nothing moved: {refusal}", file=sys.stderr)
        # follow's grade, as its own refusals print it (follow_safe in
        # repo-sync.sh): not beside the marker of an unfinished follow.
        if verb == "follow" and marker.exists():
            print(f"follow  : an earlier follow is unfinished ({marker}), so this run does not say the data is safe")
        elif verb == "follow":
            print("SD_REPORT_ATTENTION: data safe, one step failed: follow refused, nothing moved")
        if refusal.manual:
            print(MANUAL, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"repo-sync.sh {verb}: interrupted, nothing moved", file=sys.stderr)
        return 130
    code = run_child(["sh", script, verb, *args], {**env, "REPO_SYNC_LANES_HELD": "1"}, held)
    for handle in held.values():
        handle.close()
    return code


# Git settings that would leave a process behind holding the inherited locks.
FOREGROUND_GIT = (("gc.autoDetach", "false"), ("maintenance.autoDetach", "false"),
                  ("core.fsmonitor", "false"))


def defer(env, refusal):
    """REPO_SYNC_DEFER_BUSY=1, as `make post-merge` sets it (sd:13508): a
    busy lane past the bound leaves the deferred-refresh marker and exits 0,
    nothing moved. The marker names no path and no sha: the hub's follow
    runs the paired refresh, which fetches origin itself. Each deferral
    writes new content, so a refresh that read the old one keeps this one,
    and keeps the first deferral's time for the 6 h attention line. A marker
    that cannot be written refuses, as the busy lane alone did."""
    marker = pathlib.Path(env.get("REPO_SYNC_DEFER_MARKER", ""))
    try:
        if not marker.is_absolute():
            raise OSError(f"REPO_SYNC_DEFER_MARKER is not an absolute path: {str(marker)!r}")
        marker.parent.mkdir(parents=True, exist_ok=True)
        first = marker.stat().st_mtime if marker.is_file() else None
        tmp = marker.with_name(f".{marker.name}.{os.getpid()}")
        tmp.write_text(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {time.time_ns()} {refusal}\n")
        if first is not None:
            os.utime(tmp, (first, first))
        os.replace(tmp, marker)
    except OSError as error:
        print(f"repo-sync.sh refresh: refused, nothing moved: {refusal}; "
              f"and the deferral was not recorded: {error}", file=sys.stderr)
        return 1
    print(f"repo-sync.sh refresh: deferred, nothing moved: {refusal}; "
          f"the hub's follow job refreshes at the next gap ({marker})")
    return 0


def foreground_git(env):
    """env with FOREGROUND_GIT added as command-line git config (GIT_CONFIG_COUNT)."""
    env = dict(env)
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    for key, value in FOREGROUND_GIT:
        env[f"GIT_CONFIG_KEY_{count}"], env[f"GIT_CONFIG_VALUE_{count}"] = key, value
        count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return env


def run_child(command, env, held):
    """Run the child in this process group and wait for it, through TERM, INT
    and HUP. One group, so a terminal's signal or a group kill reaches the
    child and its steps too, and the child keeps the terminal for a git
    prompt. A signal to this process alone is not passed on, so the refresh
    steps finish. The child gets the held lock descriptors."""
    child = subprocess.Popen(command, env=foreground_git(env),
                             pass_fds=[handle.fileno() for handle in held.values()])

    def hold(signum, _frame):
        print(f"refresh: got signal {signum}; the lanes stay held until the refresh steps end",
              file=sys.stderr, flush=True)

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, hold)
    code = child.wait()
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
