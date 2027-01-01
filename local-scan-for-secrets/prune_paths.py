"""The deletions of scan-for-secrets.sh's `mask` and `prune` (sd:16696).

    prune_paths.py logs < LINES   session files past retention, `DIR|DAYS` a line
    prune_paths.py builds ROOT    derived build directories under ROOT

Paths are relative to the working directory, which the script sets to $HOME.
A path goes from find to its deletion NUL-delimited, as a name may hold a
newline. S4S_APPLY=1 deletes; anything else prints the plan alone.
Exits 0 when there was nothing, 3 when there was something, 1 when a
deletion failed or find could not read all of a folder (sd:16718); what it
did read is still pruned. Errors of find, and of a session file's deletion,
name the folder given and the system's reason, never the path: a name can hold
a credential, `prune` reads no store to mask it by, and the nightly report
quotes them.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import subprocess
import sys

BUILDS = (".build", ".next", ".nuxt", ".output")
REASONS = {os.strerror(number) for number in errno.errorcode}


def shown(path: str) -> str:
    """One line per path: a name with a control character is quoted."""
    return path if path.isprintable() else ascii(path)


def find(folder: str, *args: str) -> tuple[list[str], bool]:
    """What find names in `folder`, and whether it read everything; it says why not."""
    done = subprocess.run(["find", folder, *args], capture_output=True, env={**os.environ, "LC_ALL": "C"})
    # An error can name a path that holds a newline: split before `find: ` only.
    said = [error for error in re.split(r"\n(?=find: )", os.fsdecode(done.stderr).strip()) if error]
    # Its tool deleted the path, or filled the empty folder, since find listed it.
    errors = [error for error in said if not error.endswith((": No such file or directory", ": Directory not empty"))]
    if done.returncode < 0 or (done.returncode and not said):
        errors.append("")
    # Only text that is a system reason whole is shown; any other can be a path.
    reasons = [error.rpartition(": ")[2] for error in errors]
    for why in dict.fromkeys(why if why in REASONS else f"find exited {done.returncode}" for why in reasons):
        print(f"  could not read all of {folder}: {why}", file=sys.stderr)
    return [os.fsdecode(path) for path in done.stdout.split(b"\0") if path], not (done.returncode and errors)


def present(folder: str) -> bool:
    """Whether to look in `folder`: one that cannot be checked is for find to name, not absent."""
    try:
        return stat.S_ISDIR(os.stat(folder).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def human(kib: float) -> str:
    for unit in "KMG":
        if kib < 1024:
            return f"{kib:.0f}{unit}"
        kib /= 1024
    return f"{kib:.1f}T"


def failed(what: str, why: object) -> None:
    print(f"  could not delete {what}: {why}", file=sys.stderr)


def logs(lines: list[str], apply: bool) -> int:
    dirs, old, complete = [], [], True
    for line in lines:
        folder, _, days = line.rpartition("|")
        if folder and present(folder):
            dirs.append(folder)
            # No -L: a link planted in a session folder leads nowhere else.
            found, whole = find(folder, "-type", "f", "-mtime", f"+{int(days)}", "-print0")
            old += [(folder, path) for path in found]
            complete = complete and whole
    if not old:
        print("  no prune dirs present" if not dirs else "  nothing past retention" if complete
              else "  found nothing past retention in what could be read")
        return 0 if complete else 1
    count = blocks = failures = 0
    for folder, path in old:
        try:
            size = os.lstat(path).st_blocks
            if apply:
                os.unlink(path)
        except FileNotFoundError:
            continue  # its tool deleted it since
        except OSError as why:
            failed(f"a file in {folder}", why.strerror)
            failures += 1
            continue
        count += 1
        blocks += size
    size = human(blocks / 2)
    if not apply:
        print(f"  would prune {count} file(s), {size} (dry run; add --apply)")
        return 1 if failures or not complete else 3
    # Folders not all readable: the scan said so once, and this would repeat it.
    if complete:
        complete = all([find(folder, "-mindepth", "1", "-type", "d", "-empty", "-delete")[1] for folder in dirs])
    print(f"  pruned {count} file(s), {size}")
    return 1 if failures or not complete else 3


def builds(root: str, apply: bool) -> int:
    names = [word for name in BUILDS for word in ("-o", "-name", name)][1:]
    found, complete = find(root, "(", "-name", "node_modules", "-o", "-name", ".git", ")", "-prune",
                           "-o", "-type", "d", "(", *names, ")", "-prune", "-print0") if present(root) else ([], True)
    if not found:
        print("  none found" if complete else "  found none in what could be read")
        return 0 if complete else 1
    failures = 0
    for path in found:
        if not apply:
            size = subprocess.run(["du", "-sh", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  encoding="utf-8", errors="replace").stdout.split()
            print(f"  would remove {shown(path)} ({size[0] if size else '?'})")
            continue
        done = subprocess.run(["rm", "-rf", path])  # names its own errors
        if done.returncode:
            failed(shown(path), f"rm exited {done.returncode}")
            failures += 1
        else:
            print(f"  removed {shown(path)}")
    if not apply:
        print("  (dry run; add --apply)")
    return 1 if failures or not complete else 3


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
