"""When the gate RAM disk may be made again, or Xcode installed (sd:14456).

    reclaim.py idle [--mas-id ID]   exit 0 when no gate holds or waits for a
                                    slot and no compiler runs; else exit 1,
                                    the reason on stdout
    reclaim.py holders MOUNT        lsof -F pcn +f -- MOUNT on stdin: one
                                    line naming who holds the disk
    reclaim.py unheld MOUNT         the same input: the disk's entries no
                                    process holds, one line; empty when each
                                    is held

`idle` is asked by the tmpdisk stage before it takes the disk's ready
mark, and before an Xcode or Command Line Tools install, which swaps the
compiler under a gate or a build (sd:14307, sd:14358). A status or process
list that cannot be read is busy. With `--mas-id`, an App Store id that is
not Xcode's is idle at once. A caller reads any exit but 0 as busy, so a
crash holds the step. A machine with no command pack has no gates.

`holders` names each process that holds a file on the disk, its handle
count and the top-level folders it holds, so a report names the gate (its
folder carries its pid) without a second run (sd:13712). It prints an
empty line when lsof named no file under the mount.

`unheld` decides whether an entry on the disk is a live consumer's: only
a holder of a file under that entry counts. A holder of the root or of the
stage's markers (fseventsd, mds, a shell's cwd) proves no entry in use
(review of build 4239).
"""

import io
import json
import os
import signal
import subprocess
import sys

XCODE_ID = "497799835"  # Xcode's App Store id
COMPILERS = "cargo|rustc|clang|swift-build|xcodebuild"
#: Folders named per holder; the rest are counted.
SHOWN = 5
#: The tmpdisk stage's own entries: never a consumer's.
MARKERS = frozenset((".fseventsd", ".metadata_never_index", ".tmpdisk-ready"))


def bounded(argv, secs):
    """(exit code, stdout) of ARGV, or (None, b"") when it cannot start or
    outlives SECS; then its whole process group is killed."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None, b""
    try:
        out, _ = proc.communicate(timeout=secs)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return None, b""
    return proc.returncode, out


def gate_labels(status):
    """The labels of the gates in STATUS; ValueError for another shape."""
    labels = []
    for key in ("holders", "waiters"):
        rows = status.get(key) if isinstance(status, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"no {key} list")
        for row in rows:
            label = row.get("label") if isinstance(row, dict) else None
            labels.append(" ".join(str(label or "a gate").split()))
    return labels


def why_busy(environ=os.environ):
    """Why a reclaim or an Xcode install must wait; empty when idle."""
    pack = environ.get("SD_PACK_ROOT") or os.path.expanduser("~/repos/platypeeps/sd-workflow")
    sd = os.path.join(pack, "bin", "sd")
    if os.access(sd, os.X_OK):
        rc, out = bounded([sd, "gate", "status", "--json"], int(environ.get("RECLAIM_GATE_BOUND") or 60))
        try:
            if rc != 0:
                raise ValueError(f"exit {rc}")
            labels = gate_labels(json.loads(out))
        except ValueError:  # JSONDecodeError and UnicodeDecodeError too
            return "the gate status could not be read"
        if labels:
            return f"a gate runs or waits ({', '.join(dict.fromkeys(labels))})"
    rc, _ = bounded(["pgrep", "-x", COMPILERS], 30)
    if rc == 0:
        return "a build runs"
    if rc == 1:
        return ""
    return "the process list could not be read"


def holders(lines, mount):
    """{(pid, command): {top-level entry: handles}} for files under MOUNT."""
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


def unheld(lines, mount):
    """The top-level entries of MOUNT, markers aside, that no process in
    the lsof LINES holds; one stand-in entry when the root cannot be
    listed, as an unreadable disk counts as in use, not as empty."""
    held = set()
    for folders in holders(lines, mount).values():
        held.update(folders)
    try:
        names = os.listdir(mount)
    except OSError:
        return ["(the root could not be listed)"]
    return sorted(name for name in names if name not in MARKERS and name not in held)


def oneline(text):
    """TEXT with each control character as `?`: the report is one line."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def summary(held):
    """One line, the busiest holder first; empty for no holder."""
    parts = []
    for (pid, command), folders in sorted(held.items(), key=lambda kv: -sum(kv[1].values())):
        names = sorted(folders, key=lambda name: (-folders[name], name))
        shown = ", ".join(names[:SHOWN])
        more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
        # A name can carry a control character; the report is one line.
        text = f"{command} (pid {pid}, {sum(folders.values())} handles) in {shown}{more}"
        parts.append(oneline(text))
    return "; ".join(parts)


def main(argv):
    if argv[1:2] == ["idle"] and (len(argv) == 2 or (len(argv) == 4 and argv[2] == "--mas-id")):
        if len(argv) == 4 and argv[3] != XCODE_ID:
            return 0
        why = why_busy()
        if why:
            print(why)
            return 1
        return 0
    if argv[1:2] in (["holders"], ["unheld"]) and len(argv) == 3 and argv[2].startswith("/"):
        # A file name need not be UTF-8: one bad byte must not lose the line.
        lines = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
        if argv[1] == "holders":
            print(summary(holders(lines, argv[2])))
        else:
            print(oneline(", ".join(unheld(lines, argv[2]))))
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
