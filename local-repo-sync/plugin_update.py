"""The plugin step (sd:15527): bring each registered plugin checkout to its upstream, or to the hub's pin.

`repo-sync.sh follow` runs it on every hub pass. `sd plugin list` names the
checkouts; system and the pack are left out, as the hub pin moves those. One
that is behind gets `sd plugin update`, which fast-forwards it, validates the
manifest and goes back on a bad one. A current checkout prints nothing. One
that is dirty, on another branch, detached or locked by git prints one plain
line and stays as it is. A failure prints one SD_REPORT_ATTENTION line per
upstream commit, kept in the record file, and a plain line after that; the
next pass tries again, and the other checkouts still move.

Then the dashboard, which reads each plugin's manifest and Python at its start,
is asked which commit it loaded (sd:15529). Where a checkout differs from that
in either, one POST of Settings' own restart asks it to exit for launchd: it
checks first that a new start works, and else keeps serving. A restart loads
every registered checkout as it is, so none is asked for while one of them has
uncommitted files, or commits origin's default branch lacks that the dashboard
does not serve yet. Nothing is kept here, so a pass stopped before the restart
asks on the next.

On a satellite, `follow` gives the commits the hub-pin tag names (sd:16206), and
a checkout fast-forwards to the newest of them its origin's default branch
holds, never past it. It stays on its branch, so after a promote the machine
updates it as any hub does. The hub runs `--pins` as it publishes the tag: one
`plugin=<commit>` line per checkout whose HEAD origin's default branch holds.
The tag is public, so no line of it names a plugin. A satellite's sync runs
`--followed` and leaves the checkouts it prints to `follow`.

Exits 0 with each failure named; another exit is a fault of this script or a
pin that is no list of commits.
"""

import http.client
import json
import os
import pathlib
import re
import subprocess
import sys

USAGE = ("usage: plugin_update.py <the pack's bin/sd> <record file> <why fetches run over https, or ''> [<the pin's commits>]\n"
         "       plugin_update.py --pins <the pack's bin/sd>\n"
         "       plugin_update.py --followed <the pack's bin/sd> <the pin's commits>")
COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
BOUNDED = pathlib.Path(__file__).resolve().parents[1] / "lib" / "bounded.sh"
#: Seconds for one git call or the list. A pass runs every 5 minutes.
STEP = 60
#: Seconds for one `sd plugin update`: above the 120 s it gives its own fetch, so sd ends its git first.
UPDATE = 600
#: In the foreground: a detached auto-maintenance is a git at work in the checkout (sd:8271).
GIT = ("git", "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false", "-C")
#: The journal `sd plugin update` leaves in the git directory when it is cut off before it validated.
JOURNAL = "sd-plugin-update.json"
#: Seconds for one answer of the dashboard: above the 60 s its restart gives its start check.
DASHBOARD = 90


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
    return found


def upstream(top):
    """origin's default branch as a full remote-tracking ref, or "" when there is none."""
    return maybe(top, "symbolic-ref", "-q", "refs/remotes/origin/HEAD") or next(
        (ref for ref in ("refs/remotes/origin/main", "refs/remotes/origin/master")
         if maybe(top, "rev-parse", "-q", "--verify", ref)), "")


def holds(top, commit, ref):
    """Whether `ref` holds `commit`, both known to git."""
    return git(top, "rev-list", "--count", f"{ref}..{commit}") == "0"


def pinned(top, ref, pins):
    """The newest commit of `pins` that `ref` holds, or "". The pin names no checkout, so what holds a commit tells."""
    held = [pin for pin in pins if maybe(top, "rev-parse", "-q", "--verify", f"{pin}^{{commit}}") and holds(top, pin, ref)]
    return git(top, "rev-list", "--topo-order", "--max-count=1", *held) if held else ""


def follows(top, ref):
    """Whether `top` is on origin's default branch, `ref`, and follows it: `update` moves no other."""
    return (maybe(top, "symbolic-ref", "-q", "HEAD") == ref.replace("refs/remotes/origin/", "refs/heads/", 1)
            and maybe(top, "rev-parse", "--symbolic-full-name", "@{upstream}") == ref)


def name_followed(sd, pins):
    """Print each checkout that `follow` keeps at a commit of `pins`; a pull would take it past the hub.

    One git cannot read or fetch is printed too: whose commit the pin names is not known."""
    for top in checkouts(sd):
        if hub_moves(top):
            continue
        try:
            ref = upstream(top)
            if not ref or not follows(top, ref):
                continue
            git(top, "fetch", "-q", "origin", kind="fetch")
            if not pinned(top, ref, pins):
                continue
        except (Failed, OSError):
            pass
        print(os.path.realpath(top))


def update(top, root, sd, pins=()):
    """Bring one checkout to its upstream, or to its commit of `pins`; the line to print, or None when it is there."""
    if pins and maybe(top, "rev-parse", "-q", "--verify", "HEAD") in pins:
        return None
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
    if pins:
        target = pinned(top, ref, pins)
        if not target:
            return "skipped: the hub's pin names no commit of its origin's default branch"
        if not holds(top, "HEAD", target):
            return f"skipped: it holds commits the hub's pin, {target[:12]}, lacks"
    elif holds(top, ref, "HEAD") and not (folder / JOURNAL).exists():
        return None
    if git(top, "status", "--porcelain", "--untracked-files=all"):
        return "skipped: an update waits, and it has uncommitted or untracked files"
    # The hub validated the commit it pins; `sd plugin update` to a commit would detach HEAD.
    step = (*GIT, top, "merge", "-q", "--ff-only", "--no-overwrite-ignore", target) if pins else (sd, "plugin", "update", root)
    code, _, why = run(UPDATE, *step)
    if code:
        if (folder / "index.lock").exists():
            return locked
        raise Failed(f"{'git merge' if pins else 'sd plugin update'}: {why}", "update")
    return f"{old[:12]} -> {git(top, 'rev-parse', '--verify', 'HEAD')[:12]}"


def code_moved(top, loaded):
    """Whether a manifest or Python file differs between `loaded` and HEAD; yes when git cannot compare them.

    The dashboard names no commit for a plugin it skipped, and the change may be the fix."""
    if not COMMIT.fullmatch(str(loaded)):
        return True
    code, names, _ = run(STEP, *GIT, top, "diff", "--name-only", "--no-renames", "-z", loaded, "HEAD", "--")
    return code != 0 or any(n.endswith(".py") or n.rsplit("/", 1)[-1] == "sd-plugin.json" for n in names.split("\0"))


def unmerged(top, fresh):
    """What `top` holds that a restart would load and origin's default branch lacks, or "".

    `fresh` says the dashboard loaded another commit; one it serves already is not loaded anew. A state git does
    not read holds too: it is not known to be merged."""
    try:
        ref = upstream(top)
        if fresh and (not ref or git(top, "rev-list", "--count", f"{ref}..HEAD") != "0"):
            return "commits origin's default branch does not have"
        return "uncommitted or untracked files" if git(top, "status", "--porcelain", "--untracked-files=all") else ""
    except Failed as error:
        return f"a state git did not read ({error})"


def restart(tops, sd, path):
    """Restart the dashboard when it loaded other code than a checkout in `tops` holds, and each of them holds
    merged code only; a failure is named. System and the pack only hold: what moves them is not this step."""
    config = pathlib.Path.home() / ".config" / "sd" / "dashboard.json"
    if all(map(hub_moves, tops)) or not config.exists():
        return
    due = []
    try:
        port = json.loads(config.read_text(encoding="utf-8")).get("port", 8767)
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=DASHBOARD)

        def ask(method, where, headers, body=None):
            client.request(method, where, body, headers)
            answer = client.getresponse()
            return answer, answer.read()

        # The session a browser gets: its cookie, and the token in the page.
        answer, page = ask("GET", "/settings", {})
        token = re.search(rb'<meta name="sd-csrf" content="([0-9a-f]{64})">', page)
        if not token:
            raise Failed(f"/settings answered {answer.status} and opened no session")
        session = {"Cookie": answer.getheader("Set-Cookie", "").split(";")[0], "X-SD-CSRF": token[1].decode(),
                   "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        answer, body = ask("GET", "/api/settings", session)
        doc = json.loads(body)
        if answer.status != 200 or doc.get("installed") is None:
            raise Failed(f"/api/settings answered {answer.status}: {doc.get('error') or doc.get('plugins_reason') or 'no plugins'}")
        loaded = {row["root"]: row["loaded_head"] for row in doc["installed"]}
        changes = {row["root"]: row["change"] for row in doc["restart"]}

        def roots(top, *kinds):
            return [root for root, kind in changes.items() if kind in kinds and pathlib.Path(root).is_relative_to(top)]

        differ = [top for top in tops if not hub_moves(top) and any(code_moved(top, loaded.get(root)) for root in roots(top, "updated"))]
        if not differ:
            return
        held = {top: why for top in tops if (why := unmerged(top, bool(roots(top, "updated", "added"))))}
        if held:
            print(f"plugins: the dashboard does not restart to load {', '.join(differ)}: "
                  + "; ".join(f"{top} has {why}" for top, why in held.items()), flush=True)
            return
        due = differ
        answer, body = ask("POST", "/api/settings/restart", session, "{}")
        if answer.status != 202:
            raise Failed(f"the restart answered {answer.status}: {json.loads(body)['error']}")
    except ConnectionRefusedError:
        print("plugins: the dashboard is not running; it loads each checkout when it starts", flush=True)
    except (Failed, OSError, ValueError, TypeError, AttributeError, KeyError, http.client.HTTPException) as error:
        why = Failed(" ".join(f"{error if isinstance(error, Failed) else repr(error)}".split())[:500], "restart")
        for top in due or [str(pathlib.Path(sd).parents[1])]:
            fail(path, top, why, "HEAD")
    else:
        print(f"plugins: the dashboard restarts to load {', '.join(due)}", flush=True)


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
    state = "not served by the dashboard" if kind == "restart" else "not updated"
    line = f"plugin checkout {top} {state}, at {at[:12] or 'an unknown commit'}: {error}"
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


def name_pins(sd):
    """Print a `plugin=` line for each checkout satellites can follow; any other line is for the log."""
    for top in checkouts(sd):
        if hub_moves(top):
            continue
        try:
            ref = upstream(top)
            merged = ref and holds(top, "HEAD", ref)
            print(f"plugin={git(top, 'rev-parse', '--verify', 'HEAD')}" if merged
                  else f"plugins: {top} not in hub-pin: origin's default branch does not hold its HEAD")
        except (Failed, OSError) as error:
            print(f"plugins: {top} not in hub-pin: {error}")


def main(argv):
    if len(argv) == 2 and argv[0] == "--pins":
        try:
            name_pins(argv[1])
        except Failed as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if len(argv) == 3 and argv[0] == "--followed":
        pins = argv[2].split()
        try:
            if not all(map(COMMIT.fullmatch, pins)):
                raise Failed("a plugin= line of the hub-pin tag is no commit id")
            name_followed(argv[1], pins)
        except Failed as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if len(argv) not in (3, 4):
        print(USAGE, file=sys.stderr)
        return 2
    sd, path, https = argv[0], pathlib.Path(argv[1]), argv[2]
    pins = argv[3].split() if len(argv) == 4 else []
    if not all(map(COMMIT.fullmatch, pins)):
        print("plugins: a plugin= line of the hub-pin tag is no commit id, so no plugin checkout moves", file=sys.stderr)
        return 1
    try:
        found = checkouts(sd)
    except Failed as error:
        fail(path, str(pathlib.Path(sd).parents[1]), error, "HEAD")
        return 0
    for top, root in found.items():
        if hub_moves(top):
            continue
        try:
            said = update(top, root, sd, pins)
        except (Failed, OSError) as error:
            if https and getattr(error, "kind", "") == "fetch":
                error = Failed(f"{error}{https}", "fetch")
            fail(path, top, error)
            continue
        if said:
            print(f"plugins: {top} {said}", flush=True)
    if not pins:  # the dashboard is the hub's
        restart(list(found), sd, path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
