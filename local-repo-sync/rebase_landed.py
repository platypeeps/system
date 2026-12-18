"""Prove a rebase-merged branch landed and still holds (sd:14702).

`repo-sync.sh hygiene` asks this once its three tree probes fail. A rebase
merge replays each branch commit on the default branch under a new id, so
no id proves it, and the path probe fails once main edits the same files.

Every step is exact; no step searches for a like match:

1. The branch holds no merge commit: one has no patch to match.
2. A run of main commits, each the one parent of the next, carries the
   branch's patches in the branch's order. A patch is compared whole: its
   headers, modes, line numbers, context and whitespace. Only `index` lines
   are left out: their blob ids name the whole file, which main may have
   changed elsewhere.
3. Nothing after the run touched what it wrote. Each later first-parent
   commit is read in turn: one that changes a line the run wrote, inserts
   where the run deleted, or changes the mode of a file the run changed
   ends the proof. A commit elsewhere in the file only moves the lines.

A revert, whole, combined or partial, fails step 3 at the commit that made
it, whatever main did in another section. `git patch-id`, `git cherry` and
`git apply -R` each match by content at any offset, and lost that
(sd:14702 review rounds 1 and 2).

shortcut: a run replayed after main changed the file above the edit has
other line numbers and proves nothing, so the branch stays listed; match
by tracked position once such branches pile up.

Usage: rebase_landed.py REPO BRANCH DEFAULT MERGE_BASE. Exit 0 when the
branch is proved landed, 1 when it is not, or when git fails or prints a
patch this cannot read: a failed step proves nothing.
"""

import collections
import re
import subprocess
import sys

# Pin every setting user config could change in a patch's text.
PIN = ["-c", "core.quotePath=false", "-c", "diff.suppressBlankEmpty=false"]
DIFF = ["--no-color", "--no-ext-diff", "--no-textconv", "--no-relative", "--no-renames",
        "--binary", "--src-prefix=a/", "--dst-prefix=b/", "--ignore-submodules=none",
        "--submodule=short", "--diff-algorithm=myers", "--inter-hunk-context=0"]
HEADER = "--format=commit %H %P"
COMMIT = re.compile(rb"commit ([0-9a-f]{40,64})((?: [0-9a-f]{40,64})*)")
HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MODE = (b"old mode ", b"new mode ", b"deleted file mode ", b"new file mode ")

Commit = collections.namedtuple("Commit", "sha parents lines")
# hunks: (old start, old count, new start, new count), as `git diff -U0` prints.
Section = collections.namedtuple("Section", "mode hunks")
# spans: (first, last) lines the run wrote. gaps: g for a place between
# lines g and g + 1 where the run deleted lines.
Marks = collections.namedtuple("Marks", "spans gaps")


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *PIN, *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def commits(out):
    """The commits of a `git log -p HEADER` output, in its order. No patch
    line reads as a header or as empty: each carries a prefix."""
    found = []
    for line in out.split(b"\n"):
        header = COMMIT.fullmatch(line.rstrip(b" "))
        if header:
            found.append(Commit(header.group(1), header.group(2).split(), []))
        elif line and not line.startswith(b"index "):
            if not found:
                raise ValueError("a patch line before the first commit")
            found[-1].lines.append(line)
    return found


def sections(lines):
    """Each file's section of a -U0 patch, keyed by its `diff --git` line."""
    files = {}
    name = None
    for line in lines:
        if not line:
            continue
        if line.startswith(b"diff --git "):
            name = line
            if name in files:
                raise ValueError("a file with two sections")
            files[name] = Section(False, [])
        elif name is None:
            raise ValueError("a patch line before the first file")
        elif line.startswith(MODE):
            files[name] = files[name]._replace(mode=True)
        elif line.startswith(b"@@ "):
            hunk = HUNK.match(line)
            if not hunk:
                raise ValueError("a hunk header this cannot read")
            start, count, new, added = hunk.groups()
            files[name].hunks.append((int(start), 1 if count is None else int(count),
                                      int(new), 1 if added is None else int(added)))
    return files


def marks(section):
    """What a run's section wrote, or None when it has no hunk to track: a
    binary file, a mode alone, an empty file."""
    if not section.hunks:
        return None
    spans, gaps = [], []
    for _, removed, start, count in section.hunks:
        if count == 0:
            gaps.append(start)
        else:
            spans.append((start, start + count - 1))
            if removed:
                gaps += [start - 1, start + count - 1]
    return Marks(spans, gaps)


def step(held, later):
    """The marks after a later commit's section, or None when it touched
    them: a changed mode, no hunk to read, a changed line the run wrote or
    one beside a gap, or lines inserted inside a span or into a gap."""
    if later.mode or not later.hunks:
        return None
    for start, count, _, _ in later.hunks:
        if count == 0:
            if start in held.gaps or any(first <= start < last for first, last in held.spans):
                return None
        else:
            last_changed = start + count - 1
            if any(first <= last_changed and last >= start for first, last in held.spans):
                return None
            if any(start <= gap + 1 and last_changed >= gap for gap in held.gaps):
                return None

    def moved(line):
        return line + sum(added - count for start, count, _, added in later.hunks
                          if (start + count - 1 if count else start) < line)

    return Marks([(moved(first), moved(last)) for first, last in held.spans],
                 [moved(gap) for gap in held.gaps])


def run_base(on_main, tip, keys):
    """The parent of the run of main commits ending at `tip` that carries
    `keys` in order, or None when there is no such run."""
    at = tip
    for key in reversed(keys):
        commit = on_main.get(at)
        if commit is None or len(commit.parents) != 1 or b"\n".join(commit.lines) != key:
            return None
        at = commit.parents[0]
    return at


def intact(repo, base, tip, default):
    """True when no first-parent commit after `tip` touched what the run
    `base`..`tip` wrote."""
    run = sections(git(repo, "diff", "-U0", "--minimal", *DIFF, base.decode(), tip.decode()).split(b"\n"))
    if not run:
        return False
    held = {name: marks(section) for name, section in run.items()}
    later = commits(git(repo, "log", "-p", "-U0", "--minimal", "--reverse", "--first-parent",
                        "--diff-merges=first-parent", HEADER, *DIFF, f"{tip.decode()}..{default}"))
    at = tip
    for commit in later:
        # The walk must lead from the run to the default tip, one parent each.
        if not commit.parents or commit.parents[0] != at:
            return False
        at = commit.sha
        for name, section in sections(commit.lines).items():
            if name not in held:
                continue
            if held[name] is None:
                return False
            held[name] = step(held[name], section)
            if held[name] is None:
                return False
    return True


def landed(repo, branch, default, base):
    if int(git(repo, "rev-list", "--count", "--merges", f"{default}..{branch}")) != 0:
        return False
    mine = commits(git(repo, "log", "-p", "-U3", "--no-merges", "--reverse", "--topo-order",
                       HEADER, *DIFF, f"{default}..{branch}"))
    # An empty commit carries no patch, and a rebase merge drops it.
    keys = [b"\n".join(commit.lines) for commit in mine if commit.lines]
    if not keys:
        return False
    on_main = {commit.sha: commit for commit in commits(
        git(repo, "log", "-p", "-U3", "--no-merges", HEADER, *DIFF, f"{base}..{default}"))}
    for sha, commit in on_main.items():
        if b"\n".join(commit.lines) != keys[-1]:
            continue
        start = run_base(on_main, sha, keys)
        if start is not None and intact(repo, start, sha, default):
            return True
    return False


def main(argv):
    if len(argv) != 5:
        print("usage: rebase_landed.py REPO BRANCH DEFAULT MERGE_BASE", file=sys.stderr)
        return 1
    try:
        return 0 if landed(*argv[1:]) else 1
    except (subprocess.CalledProcessError, ValueError, OSError):
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
