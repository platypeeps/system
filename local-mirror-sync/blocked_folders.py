"""blocked_folders.py SOURCE DESTINATION ASIDE < RSYNC_STDERR

Move the folders that stopped an rsync pass out of its way (sd:14149).

An additive pass keeps what the source dropped, so rsync cannot replace a
full destination folder once its source path became a link or a file: it
names the path, copies the rest and exits 23. This reads those lines and
renames each such folder to ASIDE/<its path>, so a second pass can copy
what the source holds now.

Only a path rsync named moves, so the pair's excludes hold. It moves only
when it is a real folder inside DESTINATION, reached through no link, and
the source holds something there that is no folder. ASIDE must be on the
destination's disk: a rename moves the folder whole or not at all. The
folder may hold the last copy of what the source dropped, so ASIDE must be
a place nothing prunes.

Exit 0 when a folder moved, so another pass is worth it; 1 when none did.
"""

import os
import re
import stat
import sys

# openrsync, then GNU rsync. A path that holds a newline matches neither.
NAMED = (re.compile(rb"rsync\(\d+\): error: (.+): unlinkat: Directory not empty"),
         re.compile(rb"could not make way for new (?:symlink|regular file): (.+)"))


def named_paths(lines):
    """The paths rsync could not replace, in order, each once."""
    found = {}
    for line in lines:
        for pattern in NAMED:
            match = pattern.fullmatch(line.rstrip(b"\n"))
            if match:
                found[match.group(1)] = None
    return list(found)


def unescaped(name):
    """NAME with rsync's `\\#ooo` bytes decoded."""
    return re.sub(rb"\\#([0-3][0-7]{2})", lambda m: bytes([int(m.group(1), 8)]), name)


def is_folder(path):
    """True or False for what is at PATH itself, None when nothing is."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return None


def blocks(source, destination, name):
    """True when the folder NAME in DESTINATION stands where SOURCE has none."""
    parts = name.split(b"/")
    if any(part in (b"", b".", b"..") for part in parts):
        return False
    parent = os.path.join(os.path.realpath(destination), *parts[:-1])
    return (os.path.realpath(parent) == parent
            and is_folder(os.path.join(parent, parts[-1])) is True
            and is_folder(os.path.join(source, name)) is False)


def move(source, destination, aside, lines):
    """Move each blocking folder; how many moved."""
    moved = 0
    for listed in named_paths(lines):
        name = next((n for n in (listed, unescaped(listed))
                     if blocks(source, destination, n)), None)
        if name is None:
            continue
        old, new = os.path.join(destination, name), os.path.join(aside, name)
        try:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            if os.path.lexists(new):
                raise FileExistsError(17, "already there", new)
            os.rename(old, new)
        except OSError as exc:
            say(sys.stderr, b"!!! could not move aside: ", old, f": {exc.strerror}")
            continue
        say(sys.stdout, b"--- no folder in the source now, moved aside: ", old, " -> " + os.fsdecode(new))
        moved += 1
    return moved


def say(stream, what, path, rest):
    """One line, its path in the bytes the disk holds."""
    stream.buffer.write(what + path + os.fsencode(rest) + b"\n")
    stream.flush()


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(__doc__.splitlines()[0], file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if move(*map(os.fsencode, sys.argv[1:]), sys.stdin.buffer) else 1)
