"""Move cron-jobs' logs/ out of the checkout, with every job lock held.

    python3 -I logs_move.py OLD NEW

cron-jobs.sh runs this before each run while OLD, the checkout's logs/,
is a real folder (sd:13544). The decision and the move are one step: a
probe that lets go before the move leaves a window in which a run takes
its lock, or files its report, and has the file parked under it.

Under lib/runtime_move.py's lock for NEW, it takes every `.<job>.flock`
in OLD without waiting, makes and takes the one of each job that has
only a `<job>.log` there, and keeps them through the move. A run that
starts meanwhile finds its lock held and skips, as for any overlap. A
run that writes in OLD takes its lock under the same lock for NEW
(cron-jobs.sh take_lock), so none makes a lock here mid-move.
Then, with no run able to write there:

- a lock some run holds: nothing moves, exit 3;
- a waiting report (`.<job>.unreported`, `.<job>.reporting.<run>`) and
  an entry in both places: nothing moves, exit 3. The record names a
  byte offset in its own log, so neither may be parked from the other;
- else runtime_move moves OLD's entries and parks an entry in both.
  OLD stays a real folder with its .gitkeep: an older pin checks it
  out again (sd:13544 review), so no link replaces it.

Exit 0: moved, or nothing to move. 3: the move waits, the reason on
stderr; the caller writes in OLD. 1: the move failed. 2: bad arguments.
"""

import fcntl
import fnmatch
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib"))
import runtime_move  # noqa: E402

# A report record by its whole name: `.<job>.reporting.<run id>`, the
# run id as cron-jobs.sh is_run_id reads it. A loose `.*.reporting.*`
# matched the lock of a job named `x.reporting.y`, which waited for ever
# (sd:14001).
WAITING = re.compile(r"\..+\.(unreported|reporting\.[0-9]{8}T[0-9]{6}Z-[0-9]+)")


def waits(why):
    print(f"cron-jobs: {why}; this run writes in the checkout's logs/, and the move waits", file=sys.stderr)
    return 3


def lock_names(names):
    """Every lock to hold: the ones there, and one for each job log.

    launchd opens `<job>.log` before the runner makes `.<job>.flock`. With
    that lock made and held here, such a runner skips; without it, the
    runner took its new lock and wrote while its log was parked.
    """
    locks = {n for n in names if fnmatch.fnmatch(n, ".*.flock")}
    for name in names:
        if (name.endswith(".log") and not name.startswith(".") and name != "failures.log"
                and not fnmatch.fnmatch(name, "*.debug.*.log")):
            locks.add(f".{name[:-len('.log')]}.flock")
    return sorted(locks)


def move(old, new):
    if os.path.islink(old) or not os.path.isdir(old):
        return 0
    held = []
    try:
        for name in lock_names(os.listdir(old)):
            path = os.path.join(old, name)
            if os.path.islink(path) or (os.path.lexists(path) and not os.path.isfile(path)):
                continue
            try:
                lock = open(path, "ab")
            except OSError as exc:
                return waits(f"cannot open the lock {name} ({exc.strerror})")
            held.append(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return waits(f"a run holds its lock ({name})")
        names = os.listdir(old)
        waiting = sorted(n for n in names if WAITING.fullmatch(n))
        both = runtime_move.in_both(old, new)
        if waiting and both:
            return waits(f"a report waits ({waiting[0]}) and {both[0]} is in both places")
        return 0 if runtime_move.move_pair(old, new, False, True) else 1
    finally:
        for lock in held:
            lock.close()


def main(argv):
    if len(argv) != 2 or not all(os.path.isabs(p) and "\n" not in p for p in argv):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    old, new = (os.path.normpath(p) for p in argv)
    parent = os.path.dirname(new)
    os.makedirs(parent, exist_ok=True)
    # runtime_move.main's lock for NEW: one mover at a time, of either kind.
    with open(os.path.join(parent, f".{os.path.basename(new)}.move.lock"), "a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        return move(old, new)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
