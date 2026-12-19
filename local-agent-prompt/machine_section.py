"""The claude target's machine section (sd:14787).

<config>/agent-prompt/<host>.md is rendered below the shared block in the
claude target alone (ruling on sd:14787: codex, gemini, copilot and
opencode keep their own text), so the section lives in the private config
repo and a reinstall does not lose it.

usage: machine_section.py HOSTFILE STATE_DIR
       state|status|refresh|capture|grow TARGET [APPLY FORCE FRESH]

FRESH=1: the target was missing or empty before refresh wrote its block.

HOSTFILE is empty when the host has no usable name: then nothing happens.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path

BEGIN = b"<!-- shared-prompt:start -->"
END = b"<!-- shared-prompt:end -->"
RERUN = "; nothing written"


def norm(text: bytes) -> bytes:
    # Leading and trailing blank lines are layout, not content.
    return text.strip(b"\r\n")


def below(content: bytes) -> bytes:
    """The text after the block's end marker; none in a file with no block."""
    if BEGIN not in content and END not in content:
        return b""
    # Checked in full before anything reads or writes the text below.
    if content.count(BEGIN) != 1 or content.count(END) != 1 or content.find(END) < content.find(BEGIN):
        raise ValueError(f"invalid managed block markers{RERUN}")
    return content[content.find(END) + len(END):]


def rendered(text: bytes) -> bytes:
    # One blank line after the end marker, as the hand-written sections had.
    return b"\n\n" + norm(text) + b"\n" if norm(text) else b"\n"


def digest(text: bytes) -> str:
    return hashlib.sha256(norm(text)).hexdigest()


def state(content: bytes, host: bytes | None, record: str | None) -> str:
    """none | unsaved | current | stale | edited.

    A target whose text still matches what refresh or capture last recorded
    is stale (the host file moved); any other difference is an edit in place.
    """
    here = norm(below(content))
    if host is None:
        return "unsaved" if here else "none"
    if here == norm(host):
        return "current"
    # An empty section is a fresh target only with no record; with one,
    # someone cut it, and refresh must not put it back unasked.
    if digest(here) == record or (not here and record is None):
        return "stale"
    return "edited"


def place(content: bytes, host: bytes) -> bytes:
    """The target with its text below the block replaced by the host file."""
    return content[:content.find(END) + len(END)] + rendered(host)


def write(path: Path, data: bytes) -> None:
    """Write a sibling, flush it, then rename it over the file (sd:8807)."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if not os.access(path, os.W_OK):
            raise PermissionError(f"{path}: not writable")
        mode = path.stat().st_mode & 0o7777
    else:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def main(argv: list[str]) -> int:
    hostfile, state_dir, op, target = argv[:4]
    apply, force, fresh = (argv[4:7] + ["0", "0", "0"])[:3]
    if not hostfile:
        if op in ("state", "grow"):
            print("none" if op == "state" else 0)
        return 0
    host_path, record_path = Path(hostfile), Path(state_dir) / "claude.machine"
    content = read(Path(target)) or b""
    host = read(host_path)
    if host is not None and (BEGIN in host or END in host):
        raise ValueError(f"{host_path} holds a shared-prompt marker{RERUN}")
    raw = read(record_path)
    record = raw.decode("ascii").strip() if raw else None
    # A missing target (a reinstall) is no cut section: the record, if the
    # state folder survived, must not hold its section back.
    now = state(content, host, None if fresh == "1" or not content.strip() else record)
    name = f"claude machine section {host_path}"

    def keep(text: bytes) -> None:
        # What capture or refresh left there, so a later edit reads as one.
        if digest(text) != record:
            write(record_path, (digest(text) + "\n").encode())

    if op == "state":
        print(now)
    elif op == "grow":
        # Bytes a refresh adds to the file; a file with no block gets "\n"
        # after the appended block.
        old = below(content) if END in content else b"\n"
        print(len(rendered(host)) - len(old) if host is not None and now in ("current", "stale") else 0)
    elif op == "status":
        line = {
            "none": "",
            "unsaved": f"  DIFFERS claude: the text below the block is in no file;"
                       f" 'capture claude --apply' copies it to {host_path}",
            "current": f"  ok      {name}",
            "stale": f"  STALE   {name} moved; 'refresh --apply' writes it",
            "edited": f"  DIFFERS {name}: edited in place in {target}; keep it with"
                      " 'capture claude --apply', or discard it with 'refresh --force'",
        }[now]
        if line:
            print(line)
    elif op == "refresh":
        if now == "edited" and force != "1":
            print(f"  kept    {name} — edited in place, left as it is")
            return 2
        if now == "current" and apply == "1":
            assert host is not None
            keep(host)  # A section that already matched gets its baseline.
        if now in ("none", "unsaved", "current"):
            return 0
        if apply != "1":
            print(f"  [dry-run] would write {name} ({now})")
            return 0
        if END not in content:
            raise ValueError(f"no managed block to place the section below{RERUN}")
        if now == "edited":
            saved = Path(state_dir) / f"claude.machine.replaced-{time.strftime('%Y%m%d%H%M%S')}.md"
            write(saved, norm(below(content)) + b"\n")
            print(f"  saved   the replaced machine section in {saved}")
        assert host is not None
        write(Path(target), place(content, host))
        keep(host)
        print(f"  wrote   {name} ({now})")
    elif op == "capture":
        if now == "current" and apply == "1":
            keep(below(content))
        if now not in ("unsaved", "edited"):
            return 0
        if now == "edited" and (host is None or digest(host) != record):
            raise ValueError(f"both {host_path} and the text below the claude block changed since"
                             " the last refresh; nothing captured: merge the text into the host file,"
                             " then run refresh --apply --force (it saves the replaced text)")
        if apply != "1":
            print(f"  [dry-run] would capture the text below the claude block -> {host_path}")
            return 0
        write(host_path, norm(below(content)) + b"\n")
        keep(below(content))
        print(f"  captured the text below the claude block -> {host_path}")
    else:
        raise ValueError(f"unknown operation {op!r}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, UnicodeError, ValueError) as error:
        print(f"agent-prompt.sh: {error}", file=sys.stderr)
        sys.exit(1)
