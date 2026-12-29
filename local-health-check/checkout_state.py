"""Print the git-ignored files a checkout's tool folders hold, one place a line.

    checkout_state.py ROOT

Runs keep data and logs under HOME (AGENTS.md convention 4), so an ignored
file in a tool folder is run state in the wrong place, unless KEPT or CACHES
names it (sd:16244). A place is `<tool>/<entry>`, however many files it holds.
Any failure, git's too, is a traceback and a non-zero exit.
"""

import os
import subprocess
import sys

# The one list of convention 4's exceptions: what the frozen Docker wrappers
# keep or write on each start, and the generated pages the sd dashboard reads.
KEPT = {
    "docs/dashboard",
    "local-clickhouse/logs",
    "local-clickhouse/storage",
    "local-graphiti-mcp/falkordb_data",
    "local-graphiti-mcp/mcp_logs",
    "local-milvus/.sudo-shim",
    "local-milvus/embedEtcd.yaml",
    "local-milvus/user.yaml",
    "local-milvus/volumes",
    "local-postgres/storage",
}
# What build tools, Finder and a coding agent leave in any folder.
CACHES = {"__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".venv",
          "node_modules", ".DS_Store", ".claude"}


def ignored(root):
    """The ignored paths under root; a whole ignored folder ends in a slash."""
    # An inherited GIT_DIR would name another repository, and a status that
    # refreshes the index would take its lock in the pinned checkout.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    out = subprocess.run(["git", "--no-optional-locks", "-C", root, "status", "--porcelain", "-z",
                          "--ignored=matching", "--untracked-files=all"],
                         stdout=subprocess.PIPE, check=True, timeout=60, env=env).stdout
    return [os.fsdecode(entry[3:]) for entry in out.split(b"\0") if entry.startswith(b"!! ")]


def fail(error):
    raise error


def holds_nothing(path):
    """A link, whose files are elsewhere, or a folder with no file in it.
    A folder that cannot be read counts as one that holds some."""
    if os.path.islink(path.rstrip("/")):
        return True
    try:
        return path.endswith("/") and not any(files for _, _, files in os.walk(path, onerror=fail))
    except OSError:
        return False


def places(root):
    found = set()
    for path in ignored(root):
        parts = path.rstrip("/").split("/")
        place = "/".join(parts[:2])
        if (len(parts) == 1 or path.startswith(".") or place in KEPT
                or CACHES.intersection(parts) or holds_nothing(os.path.join(root, path))):
            continue
        found.add(place + "/" if len(parts) > 2 or path.endswith("/") else place)
    return sorted(found)


if __name__ == "__main__":
    for name in places(sys.argv[1]):
        print("".join(c if c.isprintable() else "?" for c in name))
