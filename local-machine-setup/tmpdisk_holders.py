"""Who holds the RAM disk a reclaim could not detach (sd:13712).

`hdiutil detach` exits 16 when a process still holds a file on the disk,
though no entry shows: the 12-12 nightly found about 2,100 Docker VM
handles in two deleted gate folders, and the report said only "run lsof".
This reads `lsof -F pcn +f -- <mount>` on stdin and prints one line: each
holding process, its handle count and the top-level folders it holds, so
the report names the gate (its folder carries the gate's pid) without a
second run. It prints nothing when lsof named no file under the mount.

    lsof -F pcn +f -- /Volumes/sd-tmp | python3 tmpdisk_holders.py /Volumes/sd-tmp
"""

import io
import sys

#: Folders named per process; the rest are counted.
SHOWN = 5


def holders(lines, mount):
    """{(pid, command): {top-level entry: handles}} for files under `mount`."""
    root = mount.rstrip("/") + "/"
    held, pid, command = {}, "", ""
    for line in lines:
        line = line.rstrip("\n")
        tag, value = line[:1], line[1:]
        if tag == "p":
            pid, command = value, ""
        elif tag == "c":
            command = value
        elif tag == "n" and pid and (value + "/").startswith(root):
            top = value[len(root):].split("/", 1)[0] or "(root)"
            folders = held.setdefault((pid, command or "?"), {})
            folders[top] = folders.get(top, 0) + 1
    return held


def summary(held):
    """One line, the busiest holder first; empty for no holder."""
    parts = []
    for (pid, command), folders in sorted(held.items(), key=lambda kv: -sum(kv[1].values())):
        names = sorted(folders, key=lambda name: (-folders[name], name))
        shown = ", ".join(names[:SHOWN])
        more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
        # A name can carry a control character; the report is one line.
        text = f"{command} (pid {pid}, {sum(folders.values())} handles) in {shown}{more}"
        parts.append("".join(ch if ch.isprintable() else "?" for ch in text))
    return "; ".join(parts)


def main(argv):
    if len(argv) != 2 or not argv[1].startswith("/"):
        print("usage: tmpdisk_holders.py <absolute mount>  (lsof -F pcn output on stdin)", file=sys.stderr)
        return 2
    # A file name need not be UTF-8: one bad byte must not lose the line.
    lines = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    print(summary(holders(lines, argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
