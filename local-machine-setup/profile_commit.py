#!/usr/bin/env python3
"""Commit the roster files an additive capture wrote (sd:13556).

profile-autocapture.sh calls it twice, around `capture --apply --additive`:

    profile_commit.py dirty  <profile-dir>            > before
    profile_commit.py commit <profile-dir> <before>
    profile_commit.py undo   <profile-dir> <before>   (capture failed)

`dirty` prints, NUL-separated, every path under the profile folder git
already sees as changed; `commit` commits only paths changed since then, so
a person's uncommitted edit is never swept into the job's commit. It stages
those files alone (never `git add -A`), skips the commit when the index
already held staged changes or a merge is open, and commits a tracked file
only when every entry HEAD had is still there: the rule capture's own
additive check applies. It pushes nothing.

A write of the job's own that it does not commit, for any of those reasons
or a failed commit, it undoes: back to HEAD, or removed when it was new.
Left behind, the next run's `dirty` would list it as a person's edit and
the roster would never be committed again. `undo` does the same for a
capture that failed. The installed state is the source; the next run
writes it again.

Exit 0 when it committed, had nothing to commit, or skipped by rule;
1 when a git call or an undo failed, with the cause on stderr.
"""

import os
import subprocess
import sys

TIMEOUT = 60
# Literal pathspecs: a roster name with `*` or `:` is one file, not a pattern.
ENV = {**os.environ, "GIT_LITERAL_PATHSPECS": "1", "GIT_TERMINAL_PROMPT": "0"}
MESSAGE = "profile-autocapture: record additive roster changes"


class GitFailed(Exception):
    pass


def git(cwd, *args, check=True):
    try:
        done = subprocess.run(["git", "-C", cwd, *args], capture_output=True, env=ENV,
                              stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitFailed(f"git {args[0]}: {error}") from error
    if check and done.returncode != 0:
        raise GitFailed(f"git {args[0]} exited {done.returncode}: "
                        f"{done.stderr.decode(errors='replace').strip()}")
    return done


def top(profile_dir):
    """The checkout holding the profile folder, or None when there is none."""
    done = git(profile_dir, "rev-parse", "--show-toplevel", check=False)
    return done.stdout.decode(errors="surrogateescape").strip() or None if done.returncode == 0 else None


def changes(profile_dir):
    """(status, path) per changed path under the profile folder, path from the checkout's top."""
    raw = git(profile_dir, "status", "--porcelain=v1", "-z", "--untracked-files=all",
              "--", ".").stdout.decode(errors="surrogateescape")
    fields = raw.split("\0")
    out, i = [], 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if status[0] in "RC":
            i += 1  # the rename's source path follows; the entry is refused below
        out.append((status, path))
    return out


def entries(data):
    """The roster's entries as capture's manifest_entries reads them: no comments, no blanks."""
    lines = (line.split("#", 1)[0].strip() for line in data.decode(errors="surrogateescape").splitlines())
    return {line for line in lines if line}


def additive(repo, status, path):
    """None when committing `path` adds only, else why it does not."""
    if status == "??":
        return None
    if status != " M":
        return f"status {status.strip() or status!r} is not an edit of a tracked file"
    full = os.path.join(repo, path)
    if os.path.islink(full) or not os.path.isfile(full):
        return "not a regular file"
    old = entries(git(repo, "show", f"HEAD:{path}").stdout)
    with open(full, "rb") as handle:
        gone = old - entries(handle.read())
    return f"would remove {len(gone)} entry(s)" if gone else None


def own_writes(profile_dir, before_file):
    """(repo, [(status, path)]) for each path capture changed this run."""
    repo = top(profile_dir)
    if repo is None:
        return None, []
    with open(before_file, "rb") as handle:
        before = set(handle.read().decode(errors="surrogateescape").split("\0")) - {""}
    own = []
    for status, path in changes(profile_dir):
        if path in before:
            print(f"profile-autocapture: {path} was edited before capture; left uncommitted.")
        else:
            own.append((status, path))
    return repo, own


def restore(repo, own):
    """Undo the job's own uncommitted writes, so the next run starts clean.

    Each path was clean before capture: equal to HEAD, or absent. A path
    HEAD holds goes back to HEAD's copy (index too); one it does not hold
    leaves the index and the disk.
    """
    if not own:
        return
    paths = [path for _, path in own]
    git(repo, "reset", "--quiet", "--", *paths)
    held = set(git(repo, "ls-tree", "-z", "--name-only", "HEAD", "--", *paths)
               .stdout.decode(errors="surrogateescape").split("\0")) - {""}
    if held:
        git(repo, "checkout", "--quiet", "HEAD", "--", *sorted(held))
    for path in paths:
        if path not in held:
            try:
                os.remove(os.path.join(repo, path))
            except FileNotFoundError:
                pass
            except OSError as error:
                raise GitFailed(f"undo {path}: {error}") from error
    print(f"profile-autocapture: undid {len(paths)} uncommitted roster write(s); the next run retries.")


def commit(profile_dir, before_file):
    repo, own = own_writes(profile_dir, before_file)
    if not own:
        return 0
    try:
        return commit_own(repo, own)
    except GitFailed:
        try:
            restore(repo, own)
        except GitFailed as error:
            print(f"profile-autocapture: cannot undo the rosters: {error}", file=sys.stderr)
        raise


def commit_own(repo, own):
    if git(repo, "diff", "--cached", "--quiet", check=False).returncode != 0:
        print(f"profile-autocapture: changes are already staged in {repo}; rosters left uncommitted.")
        restore(repo, own)
        return 0
    merge_head = git(repo, "rev-parse", "--git-path", "MERGE_HEAD").stdout.decode(errors="surrogateescape").strip()
    if os.path.exists(os.path.join(repo, merge_head)):
        print(f"profile-autocapture: a merge is open in {repo}; rosters left uncommitted.")
        restore(repo, own)
        return 0
    keep, refused = [], []
    for status, path in own:
        why = additive(repo, status, path)
        if why:
            print(f"profile-autocapture: {path}: {why}; left uncommitted.")
            refused.append((status, path))
        else:
            keep.append(path)
    restore(repo, refused)
    if not keep:
        return 0
    git(repo, "add", "--", *keep)
    git(repo, "commit", "--quiet", "--only", "-m", MESSAGE, "--", *keep)
    print(f"profile-autocapture: committed {len(keep)} roster file(s) in {repo}; not pushed.")
    return 0


def undo(profile_dir, before_file):
    repo, own = own_writes(profile_dir, before_file)
    restore(repo, own)
    return 0


def dirty(profile_dir):
    if top(profile_dir) is not None:
        sys.stdout.write("".join(path + "\0" for _, path in changes(profile_dir)))
    return 0


def main(argv):
    try:
        if len(argv) == 2 and argv[0] == "dirty":
            return dirty(argv[1])
        if len(argv) == 3 and argv[0] == "commit":
            return commit(argv[1], argv[2])
        if len(argv) == 3 and argv[0] == "undo":
            return undo(argv[1], argv[2])
    except GitFailed as error:
        doing = {"dirty": "list", "undo": "undo"}.get(argv[0], "commit")
        print(f"profile-autocapture: cannot {doing} the rosters: {error}", file=sys.stderr)
        return 1
    print("usage: profile_commit.py dirty <profile-dir> | commit|undo <profile-dir> <before-file>",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
