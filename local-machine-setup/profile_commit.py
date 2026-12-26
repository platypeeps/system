#!/usr/bin/env python3
"""Commit the roster files an additive capture wrote (sd:13556).

profile-autocapture.sh calls it twice, around `capture --apply --additive`:

    profile_commit.py dirty  <profile-dir>                 > before
    profile_commit.py commit <profile-dir> <before> <log>
    profile_commit.py undo   <profile-dir> <before> <log>  (capture failed)

capture itself calls it once per roster it is about to write:

    profile_commit.py lost <roster> <new-body> <declared>

`lost` prints each entry the new body drops and no committed file names
instead: what an additive capture holds. `<declared>` is a file of
`<name><tab><declaring file>` lines, or absent; capture gives one for cron
alone, from this host's job folder and both common.cron files (sd:15939).

`dirty` prints, NUL-separated, every path under the profile folder git
already sees as changed. `<log>` is MACHINE_SETUP_CAPTURE_LOG as capture
wrote it: each roster it wrote, with the git blob hash of those bytes,
and `=<name>`, the declaring file and the roster for each name it was
given as declared elsewhere.
`commit` touches only a path capture wrote, that was not changed before,
and that still holds the bytes capture wrote (sd:13554). Any other path,
a person's edit or a file saved while capture ran, it never stages,
commits, restores or removes. It stages
those files alone (never `git add -A`), skips the commit when the index
already held staged changes or a merge is open, and commits a tracked file
only when no entry HEAD had is lost, by the rule `lost` applies for
capture. It pushes nothing.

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
import pathlib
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
            i += 1  # the source follows; a file on disk there is its own `??` entry
        if status == "D ":
            # A staged deletion with nothing on disk: the index is the
            # person's, the path holds no file to keep. A file there later
            # is a `??` entry; restore takes back one capture wrote (sd:13898).
            continue
        out.append((status, path))
    return out


def entries(data):
    """The roster's entries as capture's manifest_entries reads them: no comments, no blanks."""
    lines = (line.split("#", 1)[0].strip() for line in data.decode(errors="surrogateescape").splitlines())
    return {line for line in lines if line}


def in_checkout(path):
    """Is `path` in a git checkout? Read from the disk, not asked of git: a
    git that fails would read as "no"."""
    return any((parent / ".git").exists() for parent in pathlib.Path(os.path.realpath(path)).parents)


def head_copy(path):
    """What HEAD holds for the file at `path`, or None when that is not the
    file on disk. A git call that fails raises: it is no answer."""
    folder, name = os.path.split(path)
    if not in_checkout(path):
        return None
    listed = git(folder, "ls-tree", "-z", "HEAD", "--", name).stdout.decode(errors="surrogateescape")
    if not listed:
        return None
    blob = listed.split("\t")[0].split()[2]
    if git(folder, "hash-object", "--", name).stdout.decode().strip() != blob:
        return None
    return git(folder, "cat-file", "blob", blob).stdout


def unproven(path, job, in_git):
    """Why the file at `path` does not prove `job` is declared, or None."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "which is gone"
    except OSError as error:
        raise GitFailed(f"cannot look at a declaring file: {error}") from error
    data = head_copy(path) if in_git else pathlib.Path(path).read_bytes()
    if data is None:
        return "which is not committed"
    # A job file declares the job it is named for, as job_names_in reads it.
    base = os.path.basename(path)
    if job in ({base[:-len(".job")]} if base.endswith(".job") else entries(data)):
        return None
    return "whose committed copy does not name it" if in_git else "which no longer names it"


def lost(roster, old, new, declared):
    """One line for each entry of `old` that `new` drops with no proof it is
    declared elsewhere: the entry, and the file said to declare it.

    `declared` is {name: files} as capture found them, which may be stale by
    now, so each file is read again here. The rule: the file is committed as
    it is on disk, and that committed file names the job. Anything less
    leaves a rebuild from HEAD without the entry (sd:15939). A roster in no
    checkout has no HEAD to lose the entry from, so there the file on disk
    has to name the job.

    Both sides through `entries`, not one raw and one cleaned: `mas list`
    right-aligns its IDs, and a stripped roster against an unstripped body
    read 12 of 18 App Store entries as removals on a machine that lost none.
    """
    in_git = in_checkout(roster)
    out = []
    for name in sorted(entries(old) - entries(new)):
        files = declared.get(name, [])
        why = [unproven(path, name, in_git) for path in files]
        if not files:
            out.append(name)
        elif None not in why:
            out.append(f"{name} \u2014 declared in {files[0]}, {why[0]}")
    return out


def additive(repo, status, path, declared):
    """None when committing `path` loses no entry, else why it does not."""
    if status == "??":
        return None
    if status != " M":
        return f"status {status.strip() or status!r} is not an edit of a tracked file"
    full = os.path.join(repo, path)
    if os.path.islink(full) or not os.path.isfile(full):
        return "not a regular file"
    old = git(repo, "show", f"HEAD:{path}").stdout
    with open(full, "rb") as handle:
        gone = lost(full, old, handle.read(), declared)
    return f"would remove {len(gone)} entry(s): {', '.join(gone)}" if gone else None


def holds(repo, path, digest):
    """True when the file at `path` still holds the bytes capture wrote."""
    full = os.path.join(repo, path)
    if os.path.islink(full) or not os.path.isfile(full):
        return False
    done = git(repo, "hash-object", "--no-filters", "--", path, check=False)
    return done.returncode == 0 and done.stdout.decode().strip() == digest


def written(repo, log_file):
    """{path from the checkout's top: hash} for each roster capture wrote, and
    {path: {name: declaring files}} as capture was given them."""
    try:
        with open(log_file, "rb") as handle:
            lines = handle.read().decode(errors="surrogateescape").splitlines()
    except OSError as error:
        raise GitFailed(f"cannot read the capture log: {error}") from error
    out, declared = {}, {}
    for line in lines:
        digest, sep, full = line.partition("\t")
        source = None
        if digest.startswith("="):
            source, sep, full = full.partition("\t")
        if not sep or not full:
            continue
        real = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        rel = os.path.relpath(real, repo)
        if rel.startswith(".." + os.sep) or rel == "..":
            continue
        if source is not None:
            declared.setdefault(rel, {}).setdefault(digest[1:], []).append(source)
        else:
            out[rel] = digest
    return out, declared


def own_writes(profile_dir, before_file, log_file):
    """(repo, [(status, path, hash, declared)]) for each path this run's
    capture wrote that was clean before it and still holds what capture wrote."""
    repo = top(profile_dir)
    if repo is None:
        return None, []
    with open(before_file, "rb") as handle:
        before = set(handle.read().decode(errors="surrogateescape").split("\0")) - {""}
    ours, declared = written(repo, log_file)
    own = []
    for status, path in changes(profile_dir):
        if path in before:
            print(f"profile-autocapture: {path} was edited before capture; left uncommitted.")
        elif path not in ours:
            print(f"profile-autocapture: {path} was not written by capture; left alone.")
        elif not holds(repo, path, ours[path]):
            print(f"profile-autocapture: {path} changed after capture wrote it; left alone.")
        else:
            own.append((status, path, ours[path], declared.get(path, {})))
    return repo, own


def still_ours(repo, own):
    """The entries of `own` whose file still holds what capture wrote."""
    kept = []
    for entry in own:
        if holds(repo, entry[1], entry[2]):
            kept.append(entry)
        else:
            print(f"profile-autocapture: {entry[1]} changed after capture wrote it; left alone.")
    return kept


def names(repo, *args):
    """The NUL-separated path names a git listing prints."""
    return set(git(repo, *args).stdout.decode(errors="surrogateescape").split("\0")) - {""}


def restore(repo, own):
    """Undo the job's own uncommitted writes, so the next run starts clean.

    Each path was clean before capture: equal to HEAD, or absent. A path
    HEAD holds goes back to HEAD's copy (index too); one it does not hold
    leaves the index and the disk. A file that no longer holds what capture
    wrote is someone's since; it is left as it is. A path HEAD holds but
    the index does not is a deletion the person staged: the file goes, the
    index stays.
    """
    own = still_ours(repo, own)
    if not own:
        return
    paths = [entry[1] for entry in own]
    indexed = names(repo, "ls-files", "-z", "--", *paths)
    held = names(repo, "ls-tree", "-z", "--name-only", "HEAD", "--", *paths)
    # HEAD holds it, the index does not: a deletion the person staged, with
    # a rename or git rm. Their index stays; only capture's file goes (sd:13898).
    staged_gone = held - indexed
    reset = [path for path in paths if path not in staged_gone]
    if reset:
        git(repo, "reset", "--quiet", "--", *reset)
    if held - staged_gone:
        git(repo, "checkout", "--quiet", "HEAD", "--", *sorted(held - staged_gone))
    for path in paths:
        if path not in held or path in staged_gone:
            try:
                os.remove(os.path.join(repo, path))
            except FileNotFoundError:
                pass
            except OSError as error:
                raise GitFailed(f"undo {path}: {error}") from error
    print(f"profile-autocapture: undid {len(paths)} uncommitted roster write(s); the next run retries.")


def commit(profile_dir, before_file, log_file):
    repo, own = own_writes(profile_dir, before_file, log_file)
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
    for entry in own:
        why = additive(repo, entry[0], entry[1], entry[3])
        if why:
            print(f"profile-autocapture: {entry[1]}: {why}; left uncommitted.")
            refused.append(entry)
        else:
            keep.append(entry)
    restore(repo, refused)
    keep = [entry[1] for entry in still_ours(repo, keep)]
    if not keep:
        return 0
    git(repo, "add", "--", *keep)
    git(repo, "commit", "--quiet", "--only", "-m", MESSAGE, "--", *keep)
    print(f"profile-autocapture: committed {len(keep)} roster file(s) in {repo}; not pushed.")
    return 0


def undo(profile_dir, before_file, log_file):
    repo, own = own_writes(profile_dir, before_file, log_file)
    restore(repo, own)
    return 0


def dirty(profile_dir):
    repo = top(profile_dir)
    if repo is not None:
        # A stale lock would defeat the undo after capture wrote (sd:13898).
        lock = git(repo, "rev-parse", "--git-path", "index.lock").stdout.decode(errors="surrogateescape").strip()
        if os.path.lexists(os.path.join(repo, lock)):
            raise GitFailed(f"{os.path.join(repo, lock)} exists; remove it if no git runs")
        sys.stdout.write("".join(path + "\0" for _, path in changes(profile_dir)))
    return 0


def print_lost(roster, body, declared_file):
    declared = {}
    if os.path.exists(declared_file):
        for line in pathlib.Path(declared_file).read_bytes().decode(errors="surrogateescape").splitlines():
            name, _, path = line.partition("\t")
            declared.setdefault(name, []).append(path)
    for line in lost(roster, pathlib.Path(roster).read_bytes(), pathlib.Path(body).read_bytes(), declared):
        sys.stdout.buffer.write((line + "\n").encode(errors="surrogateescape"))
    return 0


def main(argv):
    try:
        if len(argv) == 4 and argv[0] == "lost":
            return print_lost(*argv[1:])
        if len(argv) == 2 and argv[0] == "dirty":
            return dirty(argv[1])
        if len(argv) == 4 and argv[0] == "commit":
            return commit(*argv[1:])
        if len(argv) == 4 and argv[0] == "undo":
            return undo(*argv[1:])
    except GitFailed as error:
        doing = {"dirty": "list", "undo": "undo", "lost": "compare"}.get(argv[0], "commit")
        print(f"profile-autocapture: cannot {doing} the rosters: {error}", file=sys.stderr)
        return 1
    print("usage: profile_commit.py dirty <profile-dir>"
          " | commit|undo <profile-dir> <before-file> <capture-log>"
          " | lost <roster> <new-body> <declared-file>",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
