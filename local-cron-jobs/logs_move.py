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

Entries are kept or moved by unit (`unit`): every name with the same
first dot-separated part. A job name may hold dots, so `a` and `a.b`
are one unit; a parse of the name split one job's record from its log
three ways (sd:14065 review). Only the names of one listing move: a
record a held run files after it stays beside its log.

Exit 0: moved, or nothing to move, or only other jobs' files wait.
3: JOB's files wait, the reason on stderr; the caller writes in OLD.
1: the move failed. 2: bad arguments.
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

def waits(why, who):
    print(f"cron-jobs: {why}; the files of {who} and {who}.* stay in the checkout's logs/,"
          " and their move waits",
          file=sys.stderr)


#: `<job>.debug.<run id>.log`, the run id as cron-jobs.sh's is_run_id
#: reads one: only that tells a debug file from the log of a job named
#: `<job>.debug.x`.
DEBUG_FILE = re.compile(r".+\.debug\.\d{8}T\d{6}Z-\d[^.]*\.log", re.S)


def unit(name):
    """The unit entry or job `name` moves with: its first dot-separated
    part, a leading dot apart. A job name may hold dots and a writer
    adds suffixes (`.tmp`, a run id, a new kind), so no parse can tell
    `a.b`'s `.a.b.unreported` from a kind of `a`'s; `a`, `a.b` and each
    file of either are one unit, kept or moved whole (sd:14065 review).
    A shared file is a unit no job holds: `failures` and `watchdog-stale`.
    """
    return name[1:].split(".", 1)[0] if name.startswith(".") else name.split(".", 1)[0]


def lock_names(names):
    """Every lock to hold: the ones there, and one for each job log.

    launchd opens `<job>.log` before the runner makes `.<job>.flock`. With
    that lock made and held here, such a runner skips; without it, the
    runner took its new lock and wrote while its log was parked.
    """
    locks = {n for n in names if fnmatch.fnmatch(n, ".*.flock")}
    for name in names:
        if (name.endswith(".log") and not name.startswith(".") and name != "failures.log"
                and not DEBUG_FILE.fullmatch(name)):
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
            who = unit(name)
            try:
                lock = open(path, "ab")
            except OSError as exc:
                kept.setdefault(who, f"cannot open the lock {name} ({exc.strerror})")
                continue
            held.append(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                kept.setdefault(who, f"a run holds its lock ({name})")
        names = os.listdir(old)
        both = set(runtime_move.in_both(old, new))
        for name in sorted(names):
            if not WAITING.fullmatch(name):
                continue
            who = unit(name)
            mine = sorted(n for n in both if unit(n) == who)
            if mine and who not in kept:
                kept[who] = f"a report waits ({name}) and {mine[0]} is in both places"
        for who, why in sorted(kept.items()):
            waits(why, who)
        # This one listing alone: a held run may file a record after it,
        # and that record stays beside its log (review of sd:14065).
        if not runtime_move.move_pair(old, new, False, True,
                                      only=[n for n in names if unit(n) not in kept]):
            return 1
        # 3: the caller's own files stayed, so it writes where they are.
        return 3 if job is not None and unit(job) in kept else 0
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
