"""Move cron-jobs' logs/ out of the checkout, with every job lock held.

    python3 -I logs_move.py OLD NEW [JOB]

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
Then, with no run able to write there but the ones holding a lock:

- a job whose lock some run holds keeps its files in OLD, where that
  run writes: waiting for every lock at once starved the move, as a
  lane job holds its lock most of the time (sd:14065);
- a job with a waiting report (`.<job>.unreported`,
  `.<job>.reporting.<run>`) and an entry of its own in both places
  keeps its files too. The record names a byte offset in its own log,
  so neither may be parked from the other;
- runtime_move moves every other entry and parks one in both.
  OLD stays a real folder with its .gitkeep: an older pin checks it
  out again (sd:13544 review), so no link replaces it.

A job's files are `<job>.log`, `<job>.log.*`, `<job>.debug.*` and
`.<job>.*`, matched against the kept job's exact name; a name another
kept job's prefix also matches stays, the safe side.

Exit 0: moved, or nothing to move, or only other jobs' files wait.
3: JOB's files wait, the reason on stderr; the caller writes in OLD.
1: the move failed. 2: bad arguments.
"""

import fcntl
import fnmatch
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib"))
import runtime_move  # noqa: E402


def waits(why, job):
    print(f"cron-jobs: {why}; {job}'s files stay in the checkout's logs/, and their move waits",
          file=sys.stderr)


def owns(job, name):
    """Whether entry `name` in logs/ is one of `job`'s files."""
    return (name == f"{job}.log" or name.startswith((f"{job}.log.", f"{job}.debug.", f".{job}.")))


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


def move(old, new, job=None):
    if os.path.islink(old) or not os.path.isdir(old):
        return 0
    held, kept = [], {}
    try:
        for name in lock_names(os.listdir(old)):
            path = os.path.join(old, name)
            if os.path.islink(path) or (os.path.lexists(path) and not os.path.isfile(path)):
                continue
            owner = name[1:-len(".flock")]
            try:
                lock = open(path, "ab")
            except OSError as exc:
                kept[owner] = f"cannot open the lock {name} ({exc.strerror})"
                continue
            held.append(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                kept[owner] = f"a run holds its lock ({name})"
        names = os.listdir(old)
        both = set(runtime_move.in_both(old, new))
        for name in names:
            if fnmatch.fnmatch(name, ".*.unreported"):
                owner = name[1:-len(".unreported")]
            elif fnmatch.fnmatch(name, ".*.reporting.*"):
                owner = name[1:name.rindex(".reporting.")]
            else:
                continue
            mine = sorted(n for n in both if owns(owner, n))
            if mine and owner not in kept:
                kept[owner] = f"a report waits ({name}) and {mine[0]} is in both places"
        for owner, why in sorted(kept.items()):
            waits(why, owner)
        skip = {n for n in names if any(owns(k, n) for k in kept)}
        if not runtime_move.move_pair(old, new, False, True, skip=skip):
            return 1
        # 3: the caller's own files stayed, so it writes where they are.
        return 3 if job is not None and (job in kept or any(owns(job, n) for n in skip)) else 0
    finally:
        for lock in held:
            lock.close()


def main(argv):
    if (len(argv) not in (2, 3) or not all(os.path.isabs(p) and "\n" not in p for p in argv[:2])
            or (len(argv) == 3 and not argv[2])):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    old, new = (os.path.normpath(p) for p in argv[:2])
    job = argv[2] if len(argv) == 3 else None
    parent = os.path.dirname(new)
    os.makedirs(parent, exist_ok=True)
    # runtime_move.main's lock for NEW: one mover at a time, of either kind.
    with open(os.path.join(parent, f".{os.path.basename(new)}.move.lock"), "a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        return move(old, new, job)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
