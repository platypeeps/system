#!/usr/bin/env python3
"""Check that each backup target holds a fresh, readable newest copy.

One line per target in <config>/mirror-sync/backup-verify.conf:

    name|absolute path|max age in hours[|glob]

The path is a folder of dated copies (a snapshot root, a tarball folder)
or one file. For a folder, the newest entry the glob matches (default
`*`, dot names skipped) is judged; for a file, the file itself. A target
passes when that entry exists, is no older than the bound, is not dated
more than an hour ahead of this clock, and can be read: a file is opened
and its first byte read (an empty file fails), a folder is listed.
Its content is checked too (sd:13700): a .gz or .tgz copy decompresses
to its end; a .tar.gz or .tgz is a whole tar with members, and a
system-config-* one holds a file under system/ (sd:16746); a snapshot's backup-manifest.json is an object with
non-empty counts and entries, and its sd.db hashes to the manifest's
sha256 for it.

offsite-verify restores the NAS snapshots; this checks the rest
(sd:13528). It reads only. Exit 0 when every target passes, 1 when one
fails, 3 when no target is configured.
"""
from __future__ import annotations

import fnmatch
import gzip
import hashlib
import json
import math
import os
import sys
import tarfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import system_tools_config  # noqa: E402

CONF_NAME = "backup-verify.conf"
SKEW_HOURS = 1.0

USAGE = """usage: backup-verify.py [run|help]

  run   check every target in <config>/mirror-sync/backup-verify.conf
        (backup-verify.conf.example shows the format). Exit 0 all pass,
        1 one fails, 3 nothing configured.
"""


class ConfError(ValueError):
    pass


def parse_line(line: str) -> tuple[str, Path, float, str]:
    """One conf line as (name, path, max_hours, glob); ConfError if bad."""
    fields = line.split("|")
    if len(fields) not in (3, 4):
        raise ConfError("needs name|path|max hours[|glob]")
    name, path, hours = (f.strip() for f in fields[:3])
    glob = fields[3].strip() if len(fields) == 4 and fields[3].strip() else "*"
    if not name:
        raise ConfError("the name is empty")
    if not path.startswith("/"):
        raise ConfError(f"{name}: the path must be absolute")
    if "change-me" in path or "change-me" in glob:
        raise ConfError(f"{name}: a field is still the change-me placeholder")
    try:
        if not hours.isascii():
            raise ValueError(hours)
        bound = float(hours)
    except ValueError:
        raise ConfError(f"{name}: max hours {hours!r} is not a number") from None
    if not math.isfinite(bound) or bound <= 0 or bound > 24 * 366:
        raise ConfError(f"{name}: max hours {hours!r} is not between 0 and a year")
    return name, Path(path), bound, glob


def read_conf(text: str) -> tuple[list[tuple[str, Path, float, str]], list[str]]:
    targets, errors = [], []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            targets.append(parse_line(line))
        except ConfError as exc:
            errors.append(f"line {number}: {exc}")
    return targets, errors


def newest(path: Path, glob: str) -> Path | None:
    if not path.is_dir():
        return path if path.exists() else None
    best, best_time = None, -math.inf
    for entry in os.scandir(path):
        if entry.name.startswith(".") or not fnmatch.fnmatchcase(entry.name, glob):
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if mtime > best_time:
            best, best_time = Path(entry.path), mtime
    return best


#: What a snapshot directory must hold (offsite-verify.py reads the same two).
SNAPSHOT_PARTS = ("sd.db", "backup-manifest.json")


def tar_damage(entry: Path) -> str | None:
    """None when `entry` is a whole gzip'd tar, and a config backup holds config files.

    tarfile stops without an error at bytes that are no member, past the
    first one, so the zero block that ends an archive is checked here.
    """
    try:
        with tarfile.open(entry, "r:gz") as tar:
            members = tar.getmembers()
            # shortcut: this rewinds the gzip, one more pass; stream it if a target grows large.
            tar.fileobj.seek(tar.offset)
            ended = tar.fileobj.read(tarfile.BLOCKSIZE) == tarfile.NUL * tarfile.BLOCKSIZE
    except (tarfile.TarError, EOFError, ValueError) as exc:
        return f"{entry} is no whole tar ({exc})"
    if not ended:
        return f"{entry} is no whole tar (its end is missing)"
    if not members:
        return f"{entry} is no whole tar (it holds no members)"
    # `._name` is macOS metadata, not a file of the folder.
    if entry.name.startswith("system-config-") and not any(
            m.isfile() and m.name.startswith("system/") and not os.path.basename(m.name).startswith("._")
            for m in members):
        return f"{entry} holds no file under system/"
    return None


def damage(entry: Path) -> str | None:
    """None when the copy's content checks out, else what is wrong.

    Reads only, and opens no database: nothing here opens the sd store
    (tests/test_one_store.py). sd.db must hash to the digest its
    manifest records, as `sd-db backup` writes and checks it."""
    if entry.is_dir():
        # SQLite opens a file shorter than its header as an empty database.
        with open(entry / "sd.db", "rb") as handle:
            if handle.read(16) != b"SQLite format 3\0":
                return f"{entry}/sd.db has no SQLite header"
        try:
            manifest = json.loads((entry / "backup-manifest.json").read_bytes())
        except ValueError as exc:
            return f"{entry}/backup-manifest.json does not parse ({exc})"
        if not isinstance(manifest, dict) or not all(
                isinstance(manifest.get(key), dict) and manifest[key] for key in ("counts", "entries")):
            return f"{entry}/backup-manifest.json lacks its counts or entries"
        digest = manifest["entries"].get("sd.db")
        if not isinstance(digest, str):
            return f"{entry}/backup-manifest.json records no digest for sd.db"
        with open(entry / "sd.db", "rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                return f"{entry}/sd.db differs from its manifest's digest"
        return None
    if entry.name.endswith((".gz", ".tgz")):
        try:
            with gzip.open(entry, "rb") as handle:
                while handle.read(1 << 20):
                    pass
        except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
            return f"{entry} is no whole gzip ({exc or 'cut short'})"
    if entry.name.endswith((".tar.gz", ".tgz")):
        return tar_damage(entry)
    return None


def check(path: Path, bound: float, glob: str, now: float) -> str | None:
    """None when the target passes, else the reason it fails."""
    try:
        entry = newest(path, glob)
    except OSError as exc:
        return f"{path} cannot be listed ({exc.strerror})"
    if entry is None:
        return f"{path} holds no copy" if path.is_dir() else f"{path} is missing"
    try:
        age = (now - entry.stat().st_mtime) / 3600
        if entry.is_dir():
            os.listdir(entry)
            # A snapshot directory holds the database and its manifest, as
            # offsite-verify reads them: a fresh but empty or partial one is
            # no copy (lane review of sd:13528).
            for part in SNAPSHOT_PARTS:
                held = entry / part
                if not held.is_file():
                    return f"{entry} holds no {part}"
                # Read a byte, as a file copy is checked: a part that exists
                # but cannot be read is no copy (lead review of sd:13528).
                with open(held, "rb") as handle:
                    if not handle.read(1):
                        return f"{entry}/{part} is empty"
        else:
            with open(entry, "rb") as handle:
                if not handle.read(1):
                    return f"{entry} is empty"
    except OSError as exc:
        return f"{entry} cannot be read ({exc.strerror})"
    if age < -SKEW_HOURS:
        return f"{entry} is dated {-age:.1f} h in the future"
    if age > bound:
        return f"{entry} is {age:.1f} h old, over {bound:g} h"
    try:
        return damage(entry)
    except OSError as exc:
        return f"{entry} cannot be read ({exc.strerror})"


def main(argv: list[str], environ: dict[str, str] | None = None) -> int:
    if argv and argv[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
        return 0
    if argv not in ([], ["run"]):
        print(USAGE, end="", file=sys.stderr)
        return 1
    conf = system_tools_config.config_dir("mirror-sync", environ) / CONF_NAME
    if not conf.is_file():
        print(f"backup-verify: nothing to check, no {conf}")
        return 3
    try:
        text = conf.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        # A conf that does not read is a conf error, not a bad backup: the
        # report opens and nothing pages (lead review of sd:13528).
        print(f"FAIL  {conf.name} cannot be read ({exc.strerror})")
        print(f"SD_REPORT_ATTENTION: data safe, one step failed: {conf.name} needs fixing")
        return 1
    targets, errors = read_conf(text)
    if not targets and not errors:
        print(f"backup-verify: nothing to check, {conf} names no target")
        return 3
    failed = [f"{conf.name} {e}" for e in errors]
    now = time.time()
    bad_copy = False
    for name, path, bound, glob in targets:
        reason = check(path, bound, glob, now)
        if reason is None:
            print(f"ok    {name}")
        else:
            failed.append(f"{name}: {reason}")
            bad_copy = True
    for line in failed:
        print(f"FAIL  {line}")
    if failed and not bad_copy:
        # Only the conf is wrong: no backup was found bad, so the report opens
        # and the runner pages nothing (lead review of sd:13528).
        print(f"SD_REPORT_ATTENTION: data safe, one step failed: {conf.name} needs fixing")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
