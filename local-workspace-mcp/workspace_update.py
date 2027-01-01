"""workspace-mcp.sh update: merge the server's newest upstream release and prove it serves (sd:16253).

Usage: workspace_update.py WAIT POLL, the seconds to wait for a restarted
server, its probes included, and between probes. The entrypoint passes its own.

Local git calls end on their own; fetch, sync and restart run bounded. The
merge is built beside the checkout (`git merge-tree`), so a conflict touches
nothing. PENDING names it before the branch moves to it and goes once the
server answers: a run that dies between leaves PENDING, and the next run
proves or rolls back that merge before it looks for a release. SERVED names
the commit last proven: a HEAD that differs, as after a conflict resolved by
hand, is not what the server runs, so the next run syncs and restarts first.
SERVED goes before each sync, so a deploy that fails leaves no commit proven.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DIR = Path(__file__).resolve().parent
REPO = Path.home() / "repos/ai/google_workspace_mcp"
PENDING = "refs/workspace-mcp/pending"
SERVED = "refs/workspace-mcp/served"
RELEASE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
# The prefix that runs st_step or st_bounded, whose bound ends a command's children too.
BOUNDED = ("sh", "-c", '. "$1"; shift; "$@"', "sh", str(DIR.parent / "lib/bounded.sh"))


class Failed(Exception):
    """The run's one-line reason."""


def run(*cmd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")


def git(*args: str) -> str:
    done = run("git", "-C", str(REPO), *args)
    if done.returncode:
        said = " ".join(done.stderr.split())
        raise Failed(f"git {args[0]} exited {done.returncode}: {said}")
    return done.stdout.strip()


def ref(name: str) -> str:
    """The commit the ref NAME holds, or "" when there is none."""
    return git("for-each-ref", "--format=%(objectname)", name)


def proven(commit: str) -> None:
    git("update-ref", SERVED, commit)
    git("update-ref", "-d", PENDING)


def step(seconds: int, *cmd: str) -> None:
    """Run CMD in the checkout under st_step.

    Its stdout is dropped: restart.sh prints the server's log, which names
    mail accounts, and this output goes into a report.
    """
    code = subprocess.run([*BOUNDED, "st_step", str(seconds), *cmd],
                          cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).returncode
    if code:
        raise Failed(f"{' '.join([Path(cmd[0]).name, *cmd[1:3]])} exited {code}")


def newest(*args: str) -> str:
    """The newest vX.Y.Z tag `git tag ARGS` lists, or "" for none."""
    tags = [tag for tag in git("tag", *args).split() if RELEASE.fullmatch(tag)]
    return max(tags, key=lambda tag: [int(part) for part in tag[1:].split(".")], default="")


def name(commit: str) -> str:
    return newest("--merged", commit) or commit[:12]


def status(left: float | None = None) -> tuple[int, str]:
    """The probe's exit status, which alone says whether the server answers, and what it said.

    LEFT seconds bound the probe, which then exits 124. An alarm of 0 arms none.
    """
    bound = () if left is None else (*BOUNDED, "st_bounded", f"{max(left, 0.1):.1f}")
    done = run(*bound, "sh", str(DIR / "workspace-mcp.sh"), "status")
    said = done.stdout.strip().removeprefix("workspace-mcp: ") or " ".join(done.stderr.split())[:300]
    return done.returncode, said or f"status exited {done.returncode} and said nothing"


def deploy(wait: int, poll: int) -> str | None:
    """Sync, restart and probe the checked-out commit; the reason it does not serve, or None when it does."""
    try:
        step(600, "uv", "sync", "--frozen")
        step(120, str(REPO / "scripts/launchd/restart.sh"))
    except Failed as why:
        return str(why)
    wait = max(1, wait)   # a limit of 0 still probes
    why = f"no answer within {wait}s"
    deadline = time.monotonic() + wait
    while (left := deadline - time.monotonic()) > 0:
        code, said = status(left)
        left = deadline - time.monotonic()
        if code == 0 and left > 0:
            return None
        if code not in (0, 124):   # a probe cut at the limit, or late, says less than one before it
            why = said
        time.sleep(max(0, min(poll, left)))
    return why


def settle(wait: int, poll: int) -> None:
    """Prove the checked-out commit serves; roll the pending merge back when it does not."""
    pending = ref(PENDING)
    head = git("rev-parse", "HEAD")
    # A sync or restart ends what SERVED names, whether it fails or is killed.
    git("update-ref", "-d", SERVED)
    why = deploy(wait, poll)
    if why is not None:
        failed = f"{name(head)} failed: {why}"
        # Only this tool's own merge goes: a commit made since is the operator's.
        if git("rev-parse", "HEAD") != pending:
            raise Failed(f"{failed}; not rolled back")
        before = git("rev-parse", f"{pending}^1")
        git("reset", "-q", "--keep", before)
        again = deploy(wait, poll)
        if again is not None:
            raise Failed(f"{failed}; returned to {name(before)}, which fails too: {again}")
        proven(before)
        raise Failed(f"{failed}; rolled back to {name(before)}, which answers")
    proven(head)


def update(wait: int, poll: int) -> str:
    if git("status", "--porcelain"):
        raise Failed(f"{REPO} has uncommitted changes; no update")
    branch = git("symbolic-ref", "--short", "HEAD")
    if ref(PENDING) or ref(SERVED) != git("rev-parse", "HEAD"):
        settle(wait, poll)
    step(300, "git", "fetch", "--tags", "-q", "origin")
    head = git("rev-parse", "HEAD")
    old, new = name(head), newest()
    if new in ("", old):
        return f"up to date at {old}"
    tag = git("rev-parse", f"refs/tags/{new}^{{commit}}")
    tree = run("git", "-C", str(REPO), "merge-tree", "--write-tree", "--name-only", "--no-messages", head, tag)
    lines = tree.stdout.splitlines()
    if tree.returncode == 1:
        for path in lines[1:]:
            print(f"  conflict: {path}")
        raise Failed(f"{new} conflicts with {branch} in {len(lines) - 1} file(s); nothing merged, still at {old}")
    if tree.returncode:
        raise Failed(f"git merge-tree exited {tree.returncode}: {' '.join(tree.stderr.split())}")
    merged = git("commit-tree", lines[0], "-p", head, "-p", tag, "-m", f"chore: merge upstream {new} into {branch}")
    git("update-ref", PENDING, merged)
    try:
        # git's default replaces an ignored local file, which no commit holds.
        git("merge", "-q", "--ff-only", "--no-overwrite-ignore", merged)
    except Failed:
        git("update-ref", "-d", PENDING)
        raise
    settle(wait, poll)
    return f"updated {old} -> {new} ({head[:12]} -> {merged[:12]})"


def main() -> int:
    wait, poll = int(sys.argv[1]), max(1, int(sys.argv[2]))
    code, said = status()
    if code == 3:
        print(f"workspace-mcp: {said}; no update")
        return 0
    try:
        if not (REPO / ".git").exists():
            raise Failed(f"no checkout at {REPO}")
        # Held until this process ends; no child inherits it.
        lock = os.open(REPO, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failed("another update holds the checkout") from None
        print(f"workspace-mcp: {update(wait, poll)}")
    except Failed as why:
        print(f"workspace-mcp: {why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
