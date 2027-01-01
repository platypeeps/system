"""The deletions of scan-for-secrets.sh's `mask` and `prune` (sd:16696).

    prune_paths.py logs < LINES   session files past retention, `DIR|DAYS` a line
    prune_paths.py builds ROOT    derived build directories under ROOT

Paths are relative to the working directory, which the script sets to $HOME.
A path goes from find to its deletion NUL-delimited, as a name may hold a
newline. S4S_APPLY=1 deletes; anything else prints the plan alone.
Exits 0 when there was nothing, 3 when there was something, 1 when a
deletion failed.
"""

from __future__ import annotations

import os
import subprocess
import sys

BUILDS = (".build", ".next", ".nuxt", ".output")


def find(*args: str) -> list[str]:
    """What find names. A folder it cannot read is not a failure, as before."""
    out = subprocess.run(["find", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    return [os.fsdecode(path) for path in out.split(b"\0") if path]


def shown(path: str) -> str:
    """One line per path: a name with a control character is quoted."""
    return path if path.isprintable() else ascii(path)


def human(kib: float) -> str:
    for unit in "KMG":
        if kib < 1024:
            return f"{kib:.0f}{unit}"
        kib /= 1024
    return f"{kib:.1f}T"


def failed(path: str, why: object) -> None:
    print(f"  could not delete {shown(path)}: {why}", file=sys.stderr)


def logs(lines: list[str], apply: bool) -> int:
    dirs, old = [], []
    for line in lines:
        folder, _, days = line.rpartition("|")
        if folder and os.path.isdir(folder):
            dirs.append(folder)
            # No -L: a link planted in a session folder leads nowhere else.
            old += find(folder, "-type", "f", "-mtime", f"+{int(days)}", "-print0")
    if not old:
        print("  nothing past retention" if dirs else "  no prune dirs present")
        return 0
    count = blocks = failures = 0
    for path in old:
        try:
            size = os.lstat(path).st_blocks
            if apply:
                os.unlink(path)
        except FileNotFoundError:
            continue  # its tool deleted it since
        except OSError as why:
            failed(path, why.strerror)
            failures += 1
            continue
        count += 1
        blocks += size
    size = human(blocks / 2)
    if not apply:
        print(f"  would prune {count} file(s), {size} (dry run; add --apply)")
        return 3
    find(*dirs, "-mindepth", "1", "-type", "d", "-empty", "-delete")
    print(f"  pruned {count} file(s), {size}")
    return 1 if failures else 3


def builds(root: str, apply: bool) -> int:
    names = [word for name in BUILDS for word in ("-o", "-name", name)][1:]
    found = find(root, "(", "-name", "node_modules", "-o", "-name", ".git", ")", "-prune",
                 "-o", "-type", "d", "(", *names, ")", "-prune", "-print0") if os.path.isdir(root) else []
    if not found:
        print("  none found")
        return 0
    failures = 0
    for path in found:
        if not apply:
            size = subprocess.run(["du", "-sh", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  encoding="utf-8", errors="replace").stdout.split()
            print(f"  would remove {shown(path)} ({size[0] if size else '?'})")
            continue
        done = subprocess.run(["rm", "-rf", path])  # names its own errors
        if done.returncode:
            failed(path, f"rm exited {done.returncode}")
            failures += 1
        else:
            print(f"  removed {shown(path)}")
    if not apply:
        print("  (dry run; add --apply)")
    return 1 if failures else 3


def main(argv: list[str]) -> int:
    apply = os.environ.get("S4S_APPLY") == "1"
    if argv == ["logs"]:
        return logs(sys.stdin.read().splitlines(), apply)
    if len(argv) == 2 and argv[0] == "builds":
        return builds(argv[1], apply)
    print("usage: prune_paths.py logs|builds ROOT", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
