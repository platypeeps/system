"""The hub's plugin step (sd:15527): bring each registered plugin checkout to its upstream.

`repo-sync.sh follow` runs it on every hub pass. `sd plugin list` names the
checkouts; system and the pack are left out, as the hub pin moves those. One
that is behind gets `sd plugin update`, which fast-forwards it, validates the
manifest and goes back on a bad one. A current checkout prints nothing. One
that is dirty, on another branch, detached or locked by git prints one plain
line and stays as it is. A failure prints one SD_REPORT_ATTENTION line per
upstream commit, kept in the record file, and a plain line after that; the
next pass tries again, and the other checkouts still move.

Exits 0 with each failure named; another exit is a fault of this script.
"""

import json
import os
import pathlib
import subprocess
import sys

USAGE = "usage: plugin_update.py <the pack's bin/sd> <record file> <why fetches run over https, or ''>"
BOUNDED = pathlib.Path(__file__).resolve().parents[1] / "lib" / "bounded.sh"
#: Seconds for one git call or the list. A pass runs every 5 minutes.
STEP = 60
#: Seconds for one `sd plugin update`: above the 120 s it gives its own fetch, so sd ends its git first.
UPDATE = 600
#: In the foreground: a detached auto-maintenance is a git at work in the checkout (sd:8271).
GIT = ("git", "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false", "-C")
#: The journal `sd plugin update` leaves in the git directory when it is cut off before it validated.
JOURNAL = "sd-plugin-update.json"


class Failed(Exception):
    """A step that failed: `kind` keeps a fetch and an update apart in the record."""

    def __init__(self, why, kind="read"):
        super().__init__(why)
        self.kind = kind


def run(seconds, *command):
    """(exit, stdout, the line of stderr that says why) of `command`, ended with its children at `seconds`."""
    done = subprocess.run(["sh", "-c", '. "$0"; st_bounded "$@"', str(BOUNDED), str(seconds), *command],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", check=False)
    lines = [" ".join(line.split()) for line in done.stderr.splitlines() if line.strip()]
    said = [line for line in lines if line.startswith(("sd: ", "fatal: ", "error: "))] or lines[-1:]
    return done.returncode, done.stdout.strip(), (said or [f"exit {done.returncode}"])[0][:500]


def git(top, *args, kind="read"):
    code, out, why = run(STEP, *GIT, top, *args)
    if code:
        raise Failed(f"git {args[0]}: {why}", kind)
    return out


def maybe(top, *args):
    """git's answer, or "" for a ref that is not there (1, or 128 for no upstream); any other exit fails."""
    code, out, why = run(STEP, *GIT, top, *args)
    if code not in (0, 1, 128):
        raise Failed(f"git {args[0]}: {why}")
    return "" if code else out


def hub_moves(top):
    """Whether `top` is system or the pack, by the files repo-sync.sh's hub_checkout reads."""
    return any(pathlib.Path(top, name).is_file() for name in ("bin/sd_install.py", "local-repo-sync/repo-sync.sh"))


def checkouts(sd):
    """{checkout: a plugin root in it}, each once; a plugin outside git has nothing to update."""
    code, out, why = run(STEP, sd, "plugin", "list", "--json")
    if code:
        raise Failed(f"sd plugin list: {why}")
    try:
        entries = json.loads(out)
        found = {}
        for entry in entries:
            if entry.get("checkout"):
                found.setdefault(os.fspath(entry["checkout"]), os.fspath(entry["root"]))
            elif not entry.get("readable"):
                print(f"plugins: {entry['root']} skipped: {entry.get('why')}")
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise Failed(f"sd plugin list: not the list expected: {type(error).__name__}: {error}") from None
    return {top: root for top, root in found.items() if not hub_moves(top)}


def upstream(top):
    """origin's default branch as a full remote-tracking ref, or "" when there is none."""
    return maybe(top, "symbolic-ref", "-q", "refs/remotes/origin/HEAD") or next(
        (ref for ref in ("refs/remotes/origin/main", "refs/remotes/origin/master")
         if maybe(top, "rev-parse", "-q", "--verify", ref)), "")


def update(top, root, sd):
    """Bring one checkout to its upstream; the line to print, or None when it is current."""
    code, on, why = run(STEP, *GIT, top, "symbolic-ref", "-q", "--short", "HEAD")
    if code == 1:
        return "skipped: its HEAD is detached, so it is pinned"
    if code:
        raise Failed(f"git symbolic-ref: {why}")
    ref = upstream(top)
    if ref != f"refs/remotes/origin/{on}" or maybe(top, "rev-parse", "--symbolic-full-name", "@{upstream}") != ref:
        return f"skipped: on {on}, which is not origin's default branch following origin"
    folder = pathlib.Path(git(top, "rev-parse", "--absolute-git-dir"))
    locked = f"skipped: {folder / 'index.lock'} exists, so a git may be at work in it"
    if (folder / "index.lock").exists():
        return locked
    git(top, "fetch", "-q", "origin", kind="fetch")
    old = git(top, "rev-parse", "--verify", "HEAD")
    cut_off = (folder / JOURNAL).exists()
    if git(top, "rev-list", "--count", f"HEAD..{ref}") == "0" and not cut_off:
        return None
    if git(top, "status", "--porcelain", "--untracked-files=all"):
        return "skipped: an update waits, and it has uncommitted or untracked files"
    code, _, why = run(UPDATE, sd, "plugin", "update", root)
    if code:
        if (folder / "index.lock").exists():
            return locked
        raise Failed(f"sd plugin update: {why}", "update")
    new = git(top, "rev-parse", "--verify", "HEAD")
    names = git(top, "diff", "--name-only", "--no-renames", "-z", old, new).split("\0")
    # A finished cut-off update moved HEAD in an earlier pass, so its diff is not known here.
    code_moved = cut_off or any(n.endswith(".py") or n.rsplit("/", 1)[-1] == "sd-plugin.json" for n in names)
    return f"{old[:12]} -> {new[:12]}" + ("; restart pending: the dashboard loads its code at start" if code_moved else "")


def read_record(path):
    """{checkout: {kind: the upstream commit its failure was named at}}; one that does not read names none."""
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in held.items() if isinstance(v, dict)} if isinstance(held, dict) else {}


def fail(path, top, error, ref="@{upstream}"):
    """Name one failure: for attention the first time at `ref`'s commit now, plainly after that."""
    at = run(STEP, *GIT, top, "rev-parse", "-q", "--verify", ref)[1]
    kind = getattr(error, "kind", "read")
    line = f"plugin checkout {top} not updated, at {at[:12] or 'an unknown commit'}: {error}"
    record = read_record(path)
    if record.get(top, {}).get(kind) == at:
        print(f"plugins: {line} (named before; the next run tries again)", flush=True)
        return
    # Printed before it is recorded: a stop between the two names it twice, never not at all.
    print(f"SD_REPORT_ATTENTION: {line}", flush=True)
    record.setdefault(top, {})[kind] = at
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        scratch.write_text(json.dumps(record), encoding="utf-8")
        scratch.replace(path)
    except OSError as unwritten:
        print(f"plugins: {path} not written, so the next run names this again: {unwritten}", flush=True)


def main(argv):
    if len(argv) != 3:
        print(USAGE, file=sys.stderr)
        return 2
    sd, path, https = argv[0], pathlib.Path(argv[1]), argv[2]
    try:
        found = checkouts(sd)
    except Failed as error:
        fail(path, str(pathlib.Path(sd).parents[1]), error, "HEAD")
        return 0
    for top, root in found.items():
        try:
            said = update(top, root, sd)
        except (Failed, OSError) as error:
            if https and getattr(error, "kind", "") == "fetch":
                error = Failed(f"{error}{https}", "fetch")
            fail(path, top, error)
            continue
        if said:
            print(f"plugins: {top} {said}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
