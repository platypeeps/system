"""Move a tool's runtime folder out of the checkout, once (sd:13544).

    python3 -I lib/runtime_move.py [--check|--link|--aside|--newer]... OLD NEW [OLD NEW ...]

Each pair moves OLD, a folder in the checkout, to NEW under ~/.local.
Nothing happens when OLD is missing or already a symlink. NEW takes OLD's
entries one rename each, so open files, locks and FIFOs keep their
inodes; an entry already in NEW is refused, never merged or written
over, and stays in OLD. An entry gone since the listing is skipped.
OLD stays, a real folder with its `.gitkeep`: a tracked folder must
stay one, or an older pin cannot check out over it (sd:13544 review).

--link is for an untracked folder alone (local-kev/kev, an ignored
clone): a missing NEW takes OLD in one rename, and a symlink to NEW
replaces OLD, so the venv's editable install still finds its files.
A rerun after a cut between the two makes the missing link.

--aside parks an entry that is in both, never refusing it: it goes to
NEW.from-checkout-<UTC time>, beside NEW, named on stderr. For logs,
where a refusal would stop every run: a checkout that moved back (a pin
a satellite follows, a revert) lets older code fill OLD again.
Entries that name each other (a record with an offset in a log) do not
stay together: a caller that holds such decides first, under the locks
of what writes there (local-cron-jobs/logs_move.py).

--newer is --aside for records (a cursor, a lock, a start record): of
an entry in both, the newer by mtime ends in NEW and the older is
parked. A checkout rolled back to older code makes such records again,
a push its lock and a fresh cursor; the newer cursor is the one that
went on (sd:13544 review).

--check moves nothing: it names each entry in both and exits 1, so a
caller can refuse before it stops what writes there.

One lock per NEW (NEW's parent/.NEW-name.move.lock, flock) makes a
second caller wait, then find the work done. Rename only: a move across
disks is refused, as copying gigabytes is not this helper's job.

Exit 0 when every pair is moved or had nothing to move; 1 with one line
per refusal on stderr; 2 on bad arguments.
"""

import errno
import fcntl
import os
import sys
import time

KEEP = ".gitkeep"


def refuse(old, new, why):
    print(f"runtime_move: {old} -> {new}: {why}", file=sys.stderr)


def in_both(old, new):
    """The names OLD and an existing NEW both hold, .gitkeep apart."""
    if os.path.islink(old) or not os.path.isdir(old) or not os.path.isdir(new):
        return []
    return [name for name in sorted(os.listdir(old))
            if name != KEEP and os.path.lexists(os.path.join(new, name))]


def park(old, new, name):
    """Rename OLD/name (OLD may be NEW) into a new folder beside NEW; its path."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    count = 0
    while True:
        aside = f"{new}.from-checkout-{stamp}" + (f"-{count}" if count else "")
        if not os.path.lexists(os.path.join(aside, name)):
            break
        count += 1
    os.makedirs(aside, exist_ok=True)
    os.rename(os.path.join(old, name), os.path.join(aside, name))
    return aside


def move_pair(old, new, link, aside=False, newer=False, only=None):
    """Move one pair; True when nothing is left to refuse. With `only`,
    just those names move, from the caller's own listing; any other
    stays in OLD untouched (logs_move.py: a held job's files)."""
    if os.path.islink(old):
        return True
    if not os.path.lexists(old):
        # A --link move cut between its rename and its symlink left OLD
        # gone; the editable install still names it (sd:13917).
        if link and os.path.isdir(new) and not os.path.islink(new) \
                and os.path.isdir(os.path.dirname(old)):
            try:
                os.symlink(new, old)
            except OSError as exc:
                refuse(old, new, f"{exc.strerror}; the link to the new path is missing")
                return False
        return True
    if not os.path.isdir(old):
        refuse(old, new, "the old path is no folder; nothing moved")
        return False
    if os.path.islink(new) or (os.path.lexists(new) and not os.path.isdir(new)):
        refuse(old, new, "the new path is no plain folder; nothing moved")
        return False
    try:
        if link and not os.path.lexists(new):
            os.rename(old, new)
        else:
            os.makedirs(new, exist_ok=True)
            left = []
            for name in sorted(os.listdir(old) if only is None else only):
                if name == KEEP:
                    continue
                try:
                    if not os.path.lexists(os.path.join(new, name)):
                        os.rename(os.path.join(old, name), os.path.join(new, name))
                    elif newer and (os.lstat(os.path.join(old, name)).st_mtime
                                    > os.lstat(os.path.join(new, name)).st_mtime):
                        where = park(new, new, name)
                        os.rename(os.path.join(old, name), os.path.join(new, name))
                        refuse(old, new, f"{name} is in both; the older one is kept in {where}")
                    elif aside or newer:
                        where = park(old, new, name)
                        refuse(old, new, f"{name} is in both; the old one is kept in {where}")
                    else:
                        left.append(name)
                except FileNotFoundError:
                    pass  # gone since the listing, as SQLite's -wal and -shm go
            if left:
                for name in left:
                    refuse(old, new, f"{name} is in both; nothing written over: "
                                     "keep both: move one out of the way, then run again")
                return False
            if link:
                if os.path.lexists(os.path.join(old, KEEP)):
                    os.unlink(os.path.join(old, KEEP))
                os.rmdir(old)
        if link:
            os.symlink(new, old)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            refuse(old, new, "on another disk; move it by hand")
        elif exc.errno == errno.ENOTEMPTY:
            refuse(old, new, "an entry arrived during the move; run again")
        else:
            refuse(old, new, f"{exc.strerror} ({exc.filename})")
        return False
    return True


def main(argv):
    flags = set()
    while argv and argv[0] in ("--link", "--aside", "--check", "--newer"):
        flags.add(argv[0])
        argv = argv[1:]
    link, pairs = "--link" in flags, argv
    if not pairs or len(pairs) % 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    for path in pairs:
        if not os.path.isabs(path) or "\n" in path:
            print(f"runtime_move: {path!r}: give an absolute path on one line", file=sys.stderr)
            return 2
    ok = True
    for old, new in zip(pairs[::2], pairs[1::2]):
        old, new = os.path.normpath(old), os.path.normpath(new)
        if old == new or new.startswith(old + os.sep) or old.startswith(new + os.sep):
            print(f"runtime_move: {old} and {new} overlap", file=sys.stderr)
            return 2
        if "--check" in flags:
            for name in in_both(old, new):
                refuse(old, new, f"{name} is in both; nothing written over: "
                                 "keep both: move one out of the way, then run again")
                ok = False
            continue
        parent = os.path.dirname(new)
        os.makedirs(parent, exist_ok=True)
        lock = os.path.join(parent, f".{os.path.basename(new)}.move.lock")
        with open(lock, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            ok = move_pair(old, new, link, "--aside" in flags, "--newer" in flags) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
