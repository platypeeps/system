"""Make a pinned checkout's tracked files read-only (sd:13541).

`repo-sync.sh refresh` and `follow` run this after each move, so an agent of
any kind (Claude, Codex, OpenCode) that edits a file in the hub's system or
pack checkout gets EACCES from the OS, not only from Claude's checkout_guard.

Only regular files git tracks lose their write bits. Directories stay
writable: tools write git-ignored files beside tracked ones (logs/, state/,
.ci/, generated config, the pack's .venv), and git itself replaces a
read-only file by unlink and create, so the next move needs no unlock.
ponytail: a new untracked file still lands; checkout_guard covers that for
Claude. Lock the directories too only once every ignored writer moves out.

A symlink or submodule entry is skipped: chmod would follow a link out of
the checkout. A path that resolves outside the checkout is skipped too.
Run again, it changes nothing; a file git rewrote since comes back writable
and is locked again.

Usage: pin_lock.py DIR. Exit 0 when every tracked file is read-only, 1 when
git fails or a file could not be changed, naming each on stderr.
"""

import os
import stat
import subprocess
import sys

REGULAR = (b"100644", b"100755")
WRITE = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


def tracked(root):
    """(mode, path) for each index entry, from `git ls-files -s -z`."""
    out = subprocess.run(["git", "-C", root, "ls-files", "-s", "-z"],
                         capture_output=True, check=True, timeout=120).stdout
    for entry in out.split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            yield meta.split(b" ", 1)[0], os.fsdecode(path)


def lock(root):
    """Clear the write bits of every tracked regular file under `root`.
    Returns (changed, failures)."""
    real = os.path.realpath(root)
    changed, failures = 0, []
    for mode, path in tracked(real):
        if mode not in REGULAR:
            continue
        full = os.path.join(real, path)
        try:
            info = os.lstat(full)
            if not stat.S_ISREG(info.st_mode) or os.path.realpath(full) != full:
                continue
            if info.st_mode & WRITE:
                os.chmod(full, stat.S_IMODE(info.st_mode) & ~WRITE)
                changed += 1
        except FileNotFoundError:
            continue        # deleted in the work tree; nothing to lock
        except OSError as error:
            failures.append(f"{path}: {error.strerror}")
    return changed, failures


def main(argv):
    if len(argv) != 2 or argv[1] in ("-h", "--help", "help"):
        sys.stderr.write("usage: pin_lock.py DIR\n")
        return 0 if len(argv) == 2 else 1
    try:
        changed, failures = lock(argv[1])
    except (subprocess.SubprocessError, OSError) as error:
        sys.stderr.write(f"pin_lock: git ls-files failed in {argv[1]}: {error}\n")
        return 1
    for failure in failures:
        sys.stderr.write(f"pin_lock: not read-only: {failure}\n")
    print(f"read-only: {changed} tracked file(s) locked"
          + (f", {len(failures)} failed" if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
