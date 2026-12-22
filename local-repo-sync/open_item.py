"""Whether a local branch is unpushed work of an open item (sd:15468).

hygiene lists a branch with commits on no remote ref as LOCAL, and the
nightly run raises attention for it. A branch whose item is still open
is that item's work: a ruling keeps it (sd:15412, note #151387), and
its alert came back every night. hygiene notes such a branch instead.

The reads go through the pack's `sd`, so a satellite, which holds no
copy of the database, answers too. The item is the build row's for a
`build` number; a build number with no row is a branch named after its
item (`build/sd-<item>-pr2`). It counts only in this checkout's repo.

Usage: open_item.py <sd> <checkout> build|item <n>
Prints `sd:<item> <status>` and exits 0 for an open item; exits 1 for
none (`sd: no item <n>`), a done one or another repo's; exits 2 when `sd` fails or its
answer has another shape, so the branch stays listed.
"""

import json
import os
import subprocess
import sys

# The pack's item statuses but `done` (sd_db.writes.STATUSES); a status
# it adds later reads as closed, and the branch stays listed.
OPEN = {"planning", "ready", "in_progress", "ready_to_send", "blocked", "parked"}
TIMEOUT = 30


class Unanswered(Exception):
    pass


def ask(sd, *args):
    return subprocess.run([sd, *args, "--json"], capture_output=True, text=True,
                          timeout=TIMEOUT, stdin=subprocess.DEVNULL)


def item_of_build(sd, build):
    done = ask(sd, "builds", "get", str(build))
    if done.returncode == 0:
        row = json.loads(done.stdout)
        if isinstance(row, dict) and type(row.get("id")) is int and row["id"] == build \
                and type(row.get("item")) is int:
            return row["item"]
        raise Unanswered(f"build {build}: no item in the answer")
    if done.stderr.strip() == f"sd: no build {build}":
        return build
    raise Unanswered(f"sd builds get {build}: exit {done.returncode}")


def repo_keys(checkout):
    """The forms the item's repo column takes: the path, its real path,
    and `~/<rel>` under the home (the pack's paths.key)."""
    home, keys = os.environ.get("HOME", ""), set()
    for path in (checkout, os.path.realpath(checkout)):
        keys.add(path)
        if home and path.startswith(home + "/"):
            keys.add("~/" + path[len(home) + 1:])
    return keys


def open_item(sd, checkout, kind, number):
    """`sd:<n> <status>` for an open item of this checkout, else None."""
    if number < 1:
        return None
    item = item_of_build(sd, number) if kind == "build" else number
    done = ask(sd, "task", "show", str(item))
    # A number in a branch name that is no item is an answer: the hub is up.
    if done.returncode and done.stderr.strip() == f"sd: no item {item}":
        return None
    if done.returncode:
        raise Unanswered(f"sd task show {item}: exit {done.returncode}")
    row = json.loads(done.stdout).get("item")
    if not (isinstance(row, dict) and type(row.get("id")) is int and row["id"] == item
            and isinstance(row.get("repo"), str) and isinstance(row.get("status"), str)):
        raise Unanswered(f"sd:{item}: the answer has another shape")
    if row["repo"] in repo_keys(checkout) and row["status"] in OPEN:
        return f"sd:{item} {row['status']}"
    return None


def main(argv):
    if len(argv) != 5 or argv[3] not in ("build", "item") or not (argv[4].isascii() and argv[4].isdigit()):
        print(__doc__.split("Usage:")[1], file=sys.stderr)
        return 2
    try:
        found = open_item(argv[1], argv[2], argv[3], int(argv[4]))
    except (Unanswered, ValueError, AttributeError, OSError, subprocess.TimeoutExpired) as error:
        print(f"open_item: {error}", file=sys.stderr)
        return 2
    if found:
        print(found)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
