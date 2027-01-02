#!/usr/bin/env python3
"""What the backup path has to keep true (sd:1107).

Two programs are under test. `mirror-sync.sh` grew per-pair excludes and an
additive mode, and the things to hold are that excludes stay per pair, that a
destination whose parent is missing -- which is what a detached drive looks
like -- fails loudly instead of quietly mirroring nothing, and that the repo
fleet's copy outlives a `git reset --hard`. `offsite-verify.py` is the check
that reports a silent absence of the database snapshot on the NAS, so its own
failure paths are what matter: a share that is not there, a snapshot that will
not open, and counts that do not match the manifest.

The verifier imports the pinned pack's sd_db (`SD_ACCEPTANCE_PACK`, else
`.ci/pack`): run this with `make test SUITE=mirror-sync`, which fetches it.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import shutil
import signal
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

#: Settings a case passes when it wants them: one the caller exported
#: must not change what a case tests (sd:8592).
SET_BY_CASE = ("MIRROR_SYNC_ADDITIVE", "MIRROR_SYNC_BACKUP_ROOT",
               "MIRROR_SYNC_BACKUP_KEEP_DAYS", "MIRROR_SYNC_IO_TIMEOUT",
               "MIRROR_SYNC_MATERIALIZE_WAIT", "MIRROR_SYNC_PAIR_BOUND",
               "MIRROR_SYNC_PROBE_TIMEOUT", "MIRROR_SYNC_PAIRS")

FOLDER = Path(__file__).resolve().parent.parent
#: The command pack checkout whose lib/ holds the sd_db the verifier imports
#: (sd:3279), as the script names it.
PACK = Path(os.environ.get("SD_ACCEPTANCE_PACK")
            or Path(__file__).resolve().parents[2] / ".ci/pack")
sys.path.insert(0, str(FOLDER.parent / "lib"))
import system_tools_config  # noqa: E402

MIRROR_SYNC = FOLDER / "mirror-sync.sh"
OFFSITE_VERIFY = FOLDER / "offsite-verify.py"
NAS_FULL_COPY = FOLDER / "nas-full-copy.sh"


def _load_verifier():
    """Import offsite-verify.py, whose file name is not an identifier."""
    spec = importlib.util.spec_from_file_location("offsite_verify", OFFSITE_VERIFY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="mirror-sync-test-"))
        self.addCleanup(self._remove, self.work)

    @staticmethod
    def _remove(path: Path) -> None:
        import shutil

        shutil.rmtree(path, ignore_errors=True)

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_sync(
        self,
        conf: Path,
        mode: str = "sync",
        *,
        backup_root: Path | None = None,
        additive: bool = False,
        keep_days: str | None = None,
    ) -> subprocess.CompletedProcess:
        environment = {name: value for name, value in os.environ.items() if name not in SET_BY_CASE}
        environment["MIRROR_SYNC_CONF"] = str(conf)
        if backup_root is not None:
            environment["MIRROR_SYNC_BACKUP_ROOT"] = str(backup_root)
        if additive:
            environment["MIRROR_SYNC_ADDITIVE"] = "1"
        if keep_days is not None:
            environment["MIRROR_SYNC_BACKUP_KEEP_DAYS"] = keep_days
        return subprocess.run(
            ["/bin/sh", str(MIRROR_SYNC), mode],
            capture_output=True,
            text=True,
            env=environment,
        )


# A `stat` or `date` of one flavour, for PruneReplaced.fake_tools. "gnu" reads
# stat -f as file-system mode and date -r as a reference file; "bsd" has no
# stat -c and no date -d; "none" is a BSD stat with a date that formats no
# epoch at all. Only the flags mirror-sync.sh can use are modelled.
FAKE_TOOL = """#!{python}
import os, sys, time
flavour, tool, args = "{flavour}", "{tool}", sys.argv[1:]
with open("{log}", "a") as log:
    log.write(" ".join([tool] + args) + "\\n")

def fail(message):
    print(tool + ": " + message, file=sys.stderr)
    sys.exit(1)

def fmt_stat(fmt, path):
    try:
        st = os.stat(path)
    except OSError as error:
        fail(str(error))
    return fmt.replace("%d", str(st.st_dev)).replace("%i", str(st.st_ino))

def fmt_date(fmt, when):
    return fmt.replace("%s", str(int(when))) if fmt == "%s" else time.strftime(fmt, time.localtime(when))

if tool == "stat":
    fmt, fs, files = None, False, []
    while args:
        arg = args.pop(0)
        if arg == "--":
            files += args
            break
        if arg == "-c" and flavour == "gnu":
            fmt = args.pop(0)
        elif arg == "-f" and flavour == "gnu":
            fs = True
        elif arg == "-f":
            fmt = args.pop(0)
        elif arg.startswith("-"):
            fail("illegal option -- " + arg[1:])
        else:
            files.append(arg)
    status = 0
    for path in files:
        if fs:
            try:
                os.statvfs(path)
                print("  File: " + path + "\\n    ID: 0 Namelen: 255 Type: apfs")
            except OSError as error:
                print("stat: cannot read file system information for " + path + ": " + str(error), file=sys.stderr)
                status = 1
        else:
            print(fmt_stat(fmt or "%d %i", path))
    sys.exit(status)

when, fmt = time.time(), "%a %b %d %H:%M:%S %Z %Y"
while args:
    arg = args.pop(0)
    if arg.startswith("+"):
        fmt = arg[1:]
    elif arg == "-d" and flavour == "gnu":
        value = args.pop(0)
        if not value.startswith("@"):
            fail("unsupported -d value " + value)
        when = int(value[1:])
    elif arg == "-r" and flavour == "gnu":
        name = args.pop(0)
        try:
            when = os.stat(name).st_mtime
        except OSError as error:
            fail(name + ": " + str(error))
    elif arg == "-r" and flavour == "bsd":
        value = args.pop(0)
        when = int(value) if value.isdigit() else os.stat(value).st_mtime
    else:
        fail("illegal option -- " + arg.lstrip("-"))
print(fmt_date(fmt, when))
"""


class CaseSettings(unittest.TestCase):
    """An exported MIRROR_SYNC_PAIR_BOUND reached every case and failed
    the unbounded one (sd:8638): each setting the script reads is scrubbed
    but MIRROR_SYNC_CONF, which every helper sets."""

    def test_every_setting_the_script_reads_is_scrubbed(self) -> None:
        read = set(re.findall(r"MIRROR_SYNC_[A-Z_]+", MIRROR_SYNC.read_text()))
        self.assertEqual(sorted(read - {"MIRROR_SYNC_CONF"} - set(SET_BY_CASE)), [])


class PerPairExcludes(Fixture):
    def test_third_field_excludes_only_its_own_pair(self) -> None:
        first = self.work / "first"
        second = self.work / "second"
        self.write(first / "keep.txt", "keep\n")
        self.write(first / "node_modules" / "junk.js", "junk\n")
        self.write(second / "keep.txt", "keep\n")
        self.write(second / "node_modules" / "wanted.js", "wanted\n")
        conf = self.write(
            self.work / "pairs.conf",
            f"{first}|{self.work}/first-mirror|node_modules/\n"
            f"{second}|{self.work}/second-mirror\n",
        )

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "first-mirror" / "keep.txt").is_file())
        self.assertFalse((self.work / "first-mirror" / "node_modules").exists())
        # The same pattern, one line further down, must not have been applied.
        self.assertTrue((self.work / "second-mirror" / "node_modules" / "wanted.js").is_file())

    def test_several_patterns_are_comma_separated(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        self.write(source / "target" / "debug.o", "o\n")
        self.write(source / "a" / "__pycache__" / "m.pyc", "pyc\n")
        self.write(source / "b" / "x.pyc", "pyc\n")
        conf = self.write(
            self.work / "pairs.conf",
            f"{source}|{self.work}/mirror|target/, __pycache__/ ,*.pyc\n",
        )

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        mirror = self.work / "mirror"
        self.assertTrue((mirror / "keep.txt").is_file())
        self.assertFalse((mirror / "target").exists())
        self.assertFalse((mirror / "a" / "__pycache__").exists())
        self.assertFalse((mirror / "b" / "x.pyc").exists())

    def test_excluded_path_already_in_the_destination_is_removed(self) -> None:
        source = self.work / "source"
        mirror = self.work / "mirror"
        self.write(source / "keep.txt", "keep\n")
        self.write(mirror / "node_modules" / "stale.js", "stale\n")
        conf = self.write(
            self.work / "pairs.conf",
            f"{source}|{mirror}|node_modules/\n",
        )

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((mirror / "node_modules").exists())

    def test_two_field_line_still_mirrors_everything(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        self.write(source / "node_modules" / "wanted.js", "wanted\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/mirror\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "mirror" / "node_modules" / "wanted.js").is_file())

    def test_list_names_the_excludes(self) -> None:
        conf = self.write(
            self.work / "pairs.conf",
            f"{self.work}/a|{self.work}/b|node_modules/,target/\n",
        )

        result = self.run_sync(conf, "list")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("excluding node_modules/,target/", result.stdout)


class InlinePairs(Fixture):
    def test_mirror_sync_pairs_replaces_the_list(self) -> None:
        """sd:9070: the nightly job copies the snapshot folder as its own
        step, from a pair it names, whatever the installed list holds."""
        source = self.work / "sd-backups"
        self.write(source / "snap" / "db.sqlite", "db\n")
        self.write(source / "runner-journal" / "a.lock", "")
        environment = {name: value for name, value in os.environ.items() if name not in SET_BY_CASE}
        environment["MIRROR_SYNC_CONF"] = str(self.work / "absent.conf")
        environment["MIRROR_SYNC_PAIRS"] = f"{source}|{self.work}/nas|runner-journal/*.lock"
        result = subprocess.run(["/bin/sh", str(MIRROR_SYNC), "sync"],
                                capture_output=True, text=True, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.work / "nas" / "snap" / "db.sqlite").is_file())
        self.assertFalse((self.work / "nas" / "runner-journal" / "a.lock").exists())
        self.assertIn("all 1 pair(s) mirrored", result.stdout)


class SpecialFiles(Fixture):
    """A socket in a source is skipped, not recreated: openrsync's
    mkstempsock failed on the backup disk and failed the whole pair."""

    def _source_with_socket(self) -> Path:
        import socket

        source = self.work / "s"
        self.write(source / "keep.txt", "keep\n")
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(source / "k"))
        return source

    def test_a_socket_is_skipped_and_the_pair_succeeds(self) -> None:
        source = self._source_with_socket()
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/m\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "m" / "keep.txt").is_file())
        self.assertFalse(os.path.lexists(self.work / "m" / "k"))

    def test_an_additive_pass_skips_the_socket_too(self) -> None:
        source = self._source_with_socket()
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/m\n")

        result = self.run_sync(conf, additive=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "m" / "keep.txt").is_file())
        self.assertFalse(os.path.lexists(self.work / "m" / "k"))


class UnmountedShare(Fixture):
    """A detached drive or unmounted share is a missing destination parent, and must be loud."""

    def test_missing_destination_parent_fails_and_writes_nothing(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        absent = self.work / "Volumes" / "Offsite" / "Backup" / "mirror" / "repos"
        conf = self.write(self.work / "pairs.conf", f"{source}|{absent}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("destination parent missing", result.stdout + result.stderr)
        self.assertFalse(absent.exists())
        self.assertFalse(absent.parent.exists())

    def run_on_volumes(self, conf: Path, mounted: str = "", backup_root: Path | None = None,
                       **extra: str) -> subprocess.CompletedProcess:
        """mirror-sync.sh from a copy whose /Volumes is a folder here, with a stub `mount` printing `mounted`."""
        repo = self.work / "repo"
        (repo / "local-mirror-sync").mkdir(parents=True, exist_ok=True)
        (repo / "lib").mkdir(exist_ok=True)
        shutil.copy(FOLDER.parent / "lib" / "config.sh", repo / "lib" / "config.sh")
        shutil.copy(FOLDER.parent / "lib" / "bounded.sh", repo / "lib" / "bounded.sh")
        script = repo / "local-mirror-sync" / "mirror-sync.sh"
        script.write_text(MIRROR_SYNC.read_text().replace("\nVOLUMES=/Volumes\n", f"\nVOLUMES={self.work / 'Volumes'}\n"))
        stubs = self.work / "stubs"
        stubs.mkdir(exist_ok=True)
        self.write(stubs / "mount", f"#!/bin/sh\nprintf '%s' '{mounted}'\n").chmod(0o755)
        environment = {name: value for name, value in os.environ.items() if name not in SET_BY_CASE}
        environment.update(MIRROR_SYNC_CONF=str(conf), PATH=f"{stubs}:{os.environ['PATH']}", **extra)
        if backup_root is not None:
            environment["MIRROR_SYNC_BACKUP_ROOT"] = str(backup_root)
        return subprocess.run(["/bin/sh", str(script), "sync"], capture_output=True, text=True, env=environment)

    def test_an_empty_mountpoint_left_by_an_ejected_disk_is_refused(self) -> None:
        # REGRESSION sd:3540: the parent exists, so the copy landed on the system disk under the stale mountpoint.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Offsite"
        volume.mkdir(parents=True)
        dest = volume / "mirror"
        conf = self.write(self.work / "pairs.conf", f"{source}|{dest}\n")

        result = self.run_on_volumes(conf, mounted="/dev/disk3s1 on / (apfs, local)\n")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"destination volume not mounted: {volume}", result.stderr)
        self.assertIn(f"{dest} (volume not mounted)", result.stdout)
        self.assertEqual(list(volume.iterdir()), [])

    def test_a_volume_whose_name_extends_the_wanted_one_does_not_count(self) -> None:
        # REGRESSION sd:3522 review: " on /Volumes/Offsite " matched the mount line of "/Volumes/Offsite Disk".
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Offsite"
        volume.mkdir(parents=True)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        result = self.run_on_volumes(conf, mounted=f"/dev/disk9s1 on {volume} Disk (apfs, local, journaled)\n")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"destination volume not mounted: {volume}", result.stderr)
        self.assertEqual(list(volume.iterdir()), [])

    def test_a_mounted_volume_is_mirrored(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Offsite Disk"
        volume.mkdir(parents=True)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        result = self.run_on_volumes(conf, mounted=f"/dev/disk9s1 on {volume} (apfs, local, journaled)\n")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((volume / "mirror" / "keep.txt").read_text(), "keep\n")

    def test_a_share_that_does_not_answer_is_skipped_with_exit_75(self) -> None:
        # REGRESSION sd:8549: a stale smbfs mount passed every check, then
        # rsync hung on it until the job's bound, every hour. A write probe
        # under a short bound now finds it first; nothing is copied.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Share"
        volume.mkdir(parents=True)
        stubs = self.work / "stubs"
        real = shutil.which("mktemp")
        self.write(stubs / "mktemp", "#!/bin/sh\n"
                   f'case "$*" in *mirror-sync-probe*) exec tail -f /dev/null ;; esac\nexec {real} "$@"\n').chmod(0o755)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        started = time.monotonic()
        result = self.run_on_volumes(conf, mounted=f"//operator@nas.example.test/Share on {volume} (smbfs)\n",
                                     MIRROR_SYNC_PROBE_TIMEOUT="1")

        self.assertLess(time.monotonic() - started, 20, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertIn(f"destination does not answer within 1s: {volume}/mirror", result.stderr)
        self.assertIn(f"{volume}/mirror (share unresponsive)", result.stdout)
        self.assertFalse((volume / "mirror").exists())

    def test_an_unanswering_share_beside_another_failure_exits_1(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Share"
        volume.mkdir(parents=True)
        stubs = self.work / "stubs"
        real = shutil.which("mktemp")
        self.write(stubs / "mktemp", "#!/bin/sh\n"
                   f'case "$*" in *mirror-sync-probe*) exec tail -f /dev/null ;; esac\nexec {real} "$@"\n').chmod(0o755)
        conf = self.write(self.work / "pairs.conf",
                          f"{source}|{volume}/mirror\n{self.work}/gone|{self.work}/other\n")

        result = self.run_on_volumes(conf, mounted=f"//operator@nas.example.test/Share on {volume} (smbfs)\n",
                                     MIRROR_SYNC_PROBE_TIMEOUT="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("(share unresponsive)", result.stdout)
        self.assertIn("(missing source)", result.stdout)

    def test_an_unwritable_destination_is_a_failure_not_a_skip(self) -> None:
        # sd:8549 review: a probe that fails at once is no stale share; the
        # pass exits 1 and shows mktemp's own reason.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Share"
        (volume / "mirror").mkdir(parents=True)
        (volume / "mirror").chmod(0o555)
        self.addCleanup((volume / "mirror").chmod, 0o755)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        result = self.run_on_volumes(conf, mounted=f"//operator@nas.example.test/Share on {volume} (smbfs)\n")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{volume}/mirror (cannot write)", result.stdout)
        self.assertNotIn("share unresponsive", result.stdout)
        self.assertIn("mktemp", result.stderr)

    def test_a_missing_destination_parent_on_a_share_is_still_no_parent(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Share"
        volume.mkdir(parents=True)
        dest = volume / "gone" / "mirror"
        conf = self.write(self.work / "pairs.conf", f"{source}|{dest}\n")

        result = self.run_on_volumes(conf, mounted=f"//operator@nas.example.test/Share on {volume} (smbfs)\n")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{dest} (no parent)", result.stdout)
        self.assertNotIn("share unresponsive", result.stdout)

    def test_a_probe_bound_that_is_not_seconds_stops_the_pass(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/mirror\n")

        result = self.run_on_volumes(conf, MIRROR_SYNC_PROBE_TIMEOUT="soon")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("MIRROR_SYNC_PROBE_TIMEOUT", result.stderr)
        self.assertFalse((self.work / "mirror").exists())

    def test_a_probe_bound_of_zero_stops_the_pass(self) -> None:
        # sd:8592: alarm 0 turns the bound off, so a stale share hangs again.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/mirror\n")

        result = self.run_on_volumes(conf, MIRROR_SYNC_PROBE_TIMEOUT="0")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("MIRROR_SYNC_PROBE_TIMEOUT must be at least 1", result.stderr)
        self.assertFalse((self.work / "mirror").exists())

    def test_a_probe_denied_its_process_group_says_so(self) -> None:
        # sd:8592: st_bounded exits 125 when it ran nothing; that is no
        # "cannot write", and no share to skip either.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Share"
        volume.mkdir(parents=True)
        stubs = self.work / "stubs"
        stubs.mkdir(exist_ok=True)
        self.write(stubs / "perl", "#!/bin/sh\n"
                   "echo 'st_bounded: process group denied' >&2\nexit 125\n").chmod(0o755)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        result = self.run_on_volumes(conf, mounted=f"//operator@nas.example.test/Share on {volume} (smbfs)\n")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"probe not run: no process group for its bound: {volume}/mirror", result.stderr)
        self.assertIn(f"{volume}/mirror (probe not run)", result.stdout)
        self.assertNotIn("cannot write", result.stdout + result.stderr)
        self.assertFalse((volume / "mirror").exists())

    def test_bounds_the_caller_exported_do_not_reach_a_case(self) -> None:
        # sd:8592: run_on_volumes passed the caller's bounds through, so an
        # exported MIRROR_SYNC_PROBE_TIMEOUT changed what a case tested.
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Offsite Disk"
        volume.mkdir(parents=True)
        conf = self.write(self.work / "pairs.conf", f"{source}|{volume}/mirror\n")

        with unittest.mock.patch.dict(os.environ, MIRROR_SYNC_PROBE_TIMEOUT="soon",
                                      MIRROR_SYNC_IO_TIMEOUT="ten"):
            result = self.run_on_volumes(conf, mounted=f"/dev/disk9s1 on {volume} (apfs, local)\n")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((volume / "mirror" / "keep.txt").read_text(), "keep\n")

    def test_a_backup_root_on_an_unmounted_volume_stops_the_pass(self) -> None:
        source = self.work / "source"
        self.write(source / "keep.txt", "keep\n")
        volume = self.work / "Volumes" / "Offsite"
        volume.mkdir(parents=True)
        conf = self.write(self.work / "pairs.conf", f"{source}|{self.work}/mirror\n")

        result = self.run_on_volumes(conf, backup_root=volume / "replaced")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"MIRROR_SYNC_BACKUP_ROOT is on {volume}, which is not mounted", result.stderr)
        self.assertFalse((self.work / "mirror").exists())

    def test_missing_source_fails_rather_than_emptying_the_destination(self) -> None:
        mirror = self.work / "mirror"
        self.write(mirror / "precious.txt", "precious\n")
        conf = self.write(self.work / "pairs.conf", f"{self.work}/gone|{mirror}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue((mirror / "precious.txt").is_file())


class FileDestinationLabels(Fixture):
    """A file source needs a folder destination. The summary must say which
    way it is wrong, the same way the stderr line says it (review of #453)."""

    def test_a_missing_folder_is_labelled_missing(self) -> None:
        source = self.write(self.work / "notes.txt", "notes\n")
        absent = self.work / "inbox"
        conf = self.write(self.work / "pairs.conf", f"{source}|{absent}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("file destination missing: ", result.stderr)
        self.assertIn(f"{absent} (file destination missing)", result.stdout)

    def test_a_file_where_the_folder_should_be_is_labelled_not_a_directory(self) -> None:
        source = self.write(self.work / "notes.txt", "notes\n")
        blocker = self.write(self.work / "inbox", "not a folder\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{blocker}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("file destination is not a directory: ", result.stderr)
        self.assertIn(f"{blocker} (file destination not a directory)", result.stdout)
        self.assertNotIn("(file destination missing)", result.stdout)
        self.assertEqual(blocker.read_text(), "not a folder\n")


# Stand-ins for the tools behind an evicted destination file and a source
# that loses files mid-pass. Neither can be staged for real in CI: a dataless
# file needs iCloud, and a vanished file needs a race. State lives in files
# under $MS_FAKE: `changed` names what a pass would copy, `dataless` lists the
# destination paths iCloud has evicted, `stderr` and `rc` script a failure.
# The dry run lists a non-ASCII byte as openrsync does, as `\#` and three
# octal digits: an em dash comes out as `\#342\#200\#224` (sd:3404).
FAKE_RSYNC = """#!{python}
import os, sys
def listed(name):
    return "".join(c if ord(c) < 128 else "".join("\\\\#%03o" % b for b in c.encode()) for c in name)
state = os.environ["MS_FAKE"]
def lines(name):
    try:
        with open(os.path.join(state, name)) as f:
            return [l.rstrip("\\n") for l in f if l.strip()]
    except FileNotFoundError:
        return []
args = sys.argv[1:]
with open(os.path.join(state, "rsync.log"), "a") as log:
    log.write(" ".join(args).replace("\\r", "<CR>") + "\\n")
changed = lines("changed")
if "--dry-run" in args and lines("dryblock"):
    # A dry run stuck on a share that does not answer (sd:8814).
    import signal
    while True:
        signal.pause()
if "--dry-run" in args:
    print("Transfer starting: %d files" % len(changed))
    for name in changed:
        print(listed(name))
    sys.exit(0)
dst = args[-1].rstrip("/")
evicted = set(lines("dataless"))
# Anchored --exclude-from patterns name files the pass leaves alone. As in
# openrsync, a backslash escapes only in a pattern with a wildcard.
import re
excluded = set()
for i, arg in enumerate(args[:-1]):
    if arg == "--exclude-from":
        for pattern in open(args[i + 1]).read().splitlines():
            if pattern.startswith("/"):
                if re.search(r"[[*?]", pattern):
                    pattern = re.sub(r"\\\\(.)", r"\\1", pattern)
                excluded.add(pattern[1:])
changed = [name for name in changed if name not in excluded]
for name in changed:
    if os.path.join(dst, name) in evicted:
        print("rsync(2): error: " + name + ": mmap: Resource deadlock avoided", file=sys.stderr)
        print("rsync(1): error: unexpected end of file", file=sys.stderr)
        sys.exit(11)
for line in lines("stderr"):
    print(line, file=sys.stderr)
if lines("block"):
    # Stuck in write(2) on a hung share: rsync's own --timeout never runs,
    # and TERM does nothing; only KILL ends it (sd:8629).
    import signal
    with open(os.path.join(state, "rsync.pid"), "w") as f:
        f.write(str(os.getpid()))
    sys.stderr.flush()
    # GNU rsync's sender and generator answer the group TERM with a
    # "received SIGINT, SIGTERM, or SIGHUP (code 20)" line while the
    # stuck receiver stays (sd:8638).
    def answer(signum, frame):
        for line in lines("term"):
            print(line, file=sys.stderr)
        sys.stderr.flush()
    signal.signal(signal.SIGTERM, answer)
    while True:
        signal.pause()
rc = int((lines("rc") or ["0"])[0])
if lines("once"):
    # The fault was this run's alone: the next run is clean.
    for name in ("stderr", "rc"):
        if os.path.exists(os.path.join(state, name)):
            os.remove(os.path.join(state, name))
sys.exit(rc)
"""

# A BSD stat that reports SF_DATALESS (0x40000000) for the listed paths.
FAKE_BSD_STAT = """#!{python}
import os, sys, time
state = os.environ["MS_FAKE"]
args = sys.argv[1:]
if args[0] != "-f":
    print("stat: illegal option -- " + args[0].lstrip("-"), file=sys.stderr)
    sys.exit(1)
fmt, path = args[1], args[-1]
if fmt == "%Xf":
    with open(os.path.join(state, "stat.log"), "a") as log:
        log.write(path + "\\n")
    time.sleep(float(os.environ.get("MS_STAT_DELAY", "0")))
    with open(os.path.join(state, "dataless")) as f:
        evicted = {{l.rstrip("\\n") for l in f}}
    print("40008060" if path in evicted else "8040")
    sys.exit(0)
try:
    st = os.stat(path)
except OSError as error:
    print("stat: " + str(error), file=sys.stderr)
    sys.exit(1)
print(fmt.replace("%d", str(st.st_dev)).replace("%i", str(st.st_ino)))
"""

# brctl download: iCloud fetches the file, so it is evicted no longer, unless
# the path is listed in `stuck`.
FAKE_BRCTL = """#!{python}
import os, sys
state = os.environ["MS_FAKE"]
path = sys.argv[2]
with open(os.path.join(state, "brctl.log"), "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
stuck_file = os.path.join(state, "stuck")
stuck = open(stuck_file).read().splitlines() if os.path.exists(stuck_file) else []
if os.path.exists(os.path.join(state, "brctlblock")):
    # brctl stuck on a permission check under launchd (sd:8814).
    import signal
    while True:
        signal.pause()
if path not in stuck:
    name = os.path.join(state, "dataless")
    kept = [l for l in open(name).read().splitlines() if l != path]
    with open(name, "w") as f:
        f.write("".join(l + "\\n" for l in kept))
"""


class FakeTools(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.state = self.work / "state"
        self.state.mkdir()
        (self.state / "dataless").write_text("")
        bin_dir = self.work / "fake-bin"
        bin_dir.mkdir()
        for name, body in (("rsync", FAKE_RSYNC), ("stat", FAKE_BSD_STAT), ("brctl", FAKE_BRCTL)):
            tool = bin_dir / name
            tool.write_text(body.format(python=sys.executable))
            tool.chmod(0o755)
        self.source = self.work / "s"
        self.write(self.source / "vault" / ".gitignore", "new\n")
        self.mirror = self.work / "m"
        self.write(self.mirror / "vault" / ".gitignore", "old\n")
        self.conf = self.write(self.work / "pairs.conf", f"{self.source}|{self.mirror}\n")

    def state_file(self, name: str, lines: list[str]) -> None:
        (self.state / name).write_text("".join(line + "\n" for line in lines))

    def sync(self, **extra: str) -> subprocess.CompletedProcess:
        environment = {name: value for name, value in os.environ.items() if name not in SET_BY_CASE}
        environment.update(
            MIRROR_SYNC_CONF=str(self.conf),
            MS_FAKE=str(self.state),
            MIRROR_SYNC_MATERIALIZE_WAIT="2",
            PATH=f"{self.work / 'fake-bin'}:{os.environ['PATH']}",
            **extra,
        )
        return subprocess.run(
            ["/bin/sh", str(MIRROR_SYNC), "sync"], capture_output=True, text=True, env=environment,
            timeout=20,
        )

    def rsync_runs(self) -> list[str]:
        log = self.state / "rsync.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [line for line in lines if "--dry-run" not in line]


class EvictedDestination(FakeTools):
    """An evicted iCloud file at the destination cannot be rsync's basis:
    openrsync answers "Resource deadlock avoided" and aborts the pair, with
    or without -W (sd:1947). The pass downloads what it is about to update
    and tries the pair once more; it never deletes the evicted copy."""

    def test_an_evicted_file_is_downloaded_and_the_pair_retried(self) -> None:
        evicted = f"{self.mirror}/vault/.gitignore"
        self.state_file("changed", ["vault/.gitignore"])
        self.state_file("dataless", [evicted])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state / "brctl.log").read_text(), f"download {evicted}\n")
        self.assertEqual(len(self.rsync_runs()), 2)
        self.assertIn(f"--- downloaded: {evicted}", result.stdout)
        self.assertTrue((self.mirror / "vault" / ".gitignore").is_file())

    def test_a_dry_run_that_hangs_is_bounded(self) -> None:
        """sd:8814: the recovery's dry run ends at the pair's bound."""
        self.state_file("changed", ["vault/.gitignore"])
        self.state_file("dataless", [f"{self.mirror}/vault/.gitignore"])
        self.state_file("dryblock", ["1"])

        result = self.sync(MIRROR_SYNC_IO_TIMEOUT="1", ST_BOUNDED_GRACE="0.2")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"evicted-file dry run ended 124: {self.mirror}", result.stderr)
        self.assertFalse((self.state / "brctl.log").exists())

    def test_a_download_that_hangs_is_bounded(self) -> None:
        """sd:8814: each brctl download ends at the materialize wait."""
        evicted = f"{self.mirror}/vault/.gitignore"
        self.state_file("changed", ["vault/.gitignore"])
        self.state_file("dataless", [evicted])
        self.state_file("stuck", [evicted])
        self.state_file("brctlblock", ["1"])

        result = self.sync(ST_BOUNDED_GRACE="0.2")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"brctl download failed: {evicted}", result.stderr)
        self.assertIn(f"still evicted after 2s: {evicted}", result.stderr)

    def test_downloads_share_one_wall_bound(self) -> None:
        """sd:10898: each brctl call had its own bound, so a hung brctl
        held the pair once per evicted file. One bound covers them all."""
        names = [f"vault/n{i}.md" for i in range(5)]
        for name in names:
            self.write(self.source / name, "new\n")
            self.write(self.mirror / name, "old\n")
        evicted = [f"{self.mirror}/{name}" for name in names]
        self.state_file("changed", names)
        self.state_file("dataless", evicted)
        self.state_file("stuck", evicted)
        self.state_file("brctlblock", ["1"])

        result = self.sync(ST_BOUNDED_GRACE="0.2")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len((self.state / "brctl.log").read_text().splitlines()), 1)
        self.assertIn(f"no time left to ask for the rest: {self.mirror}", result.stderr)

    def test_only_evicted_files_the_pass_would_update_are_downloaded(self) -> None:
        self.write(self.mirror / "untouched.txt", "stays evicted\n")
        evicted = f"{self.mirror}/vault/.gitignore"
        self.state_file("changed", ["vault/.gitignore"])
        self.state_file("dataless", [evicted, f"{self.mirror}/untouched.txt"])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state / "brctl.log").read_text(), f"download {evicted}\n")

    def test_a_file_that_stays_evicted_is_left_and_the_rest_copied(self) -> None:
        """sd:10898: 168 files iCloud kept evicted past the wait failed the
        whole pair every night. The retry leaves them alone, keeps them
        (no --delete-excluded), and the pass names them for Reports."""
        evicted = f"{self.mirror}/vault/.gitignore"
        self.write(self.source / "vault" / "new.md", "new\n")
        self.state_file("changed", ["vault/.gitignore", "vault/new.md"])
        self.state_file("dataless", [evicted])
        self.state_file("stuck", [evicted])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"still evicted after 2s: {evicted}", result.stderr)
        runs = self.rsync_runs()
        self.assertEqual(len(runs), 2)
        self.assertIn("--delete-excluded", runs[0])
        self.assertNotIn("--delete-excluded", runs[1])
        self.assertIn("--delete ", runs[1])
        self.assertIn(
            "SD_REPORT_ATTENTION: evicted iCloud files left as they were, "
            f"the next pass asks again: 1 in {self.mirror}",
            result.stdout,
        )

    def test_a_wildcard_name_that_stays_evicted_is_excluded_literally(self) -> None:
        names = ["notes/x[1] *.md", "notes/a\\b.md"]
        for name in names:
            self.write(self.source / name, "new\n")
            self.write(self.mirror / name, "old\n")
        evicted = [f"{self.mirror}/{name}" for name in names]
        self.state_file("changed", names)
        self.state_file("dataless", evicted)
        self.state_file("stuck", evicted)

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"2 in {self.mirror}", result.stdout)

    def test_a_pair_without_evicted_files_reports_nothing(self) -> None:
        self.state_file("changed", ["vault/.gitignore"])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
        self.assertIn("--delete-excluded", self.rsync_runs()[0])

    def test_the_wait_is_bounded_in_seconds_not_in_passes(self) -> None:
        # sd:5064: each pass stats every pending file, so counting passes let
        # a long list wait many times MIRROR_SYNC_MATERIALIZE_WAIT. One pass
        # here takes longer than the 2 s wait: the listing's check and one
        # pass, then the pair fails.
        evicted = f"{self.mirror}/vault/.gitignore"
        self.state_file("changed", ["vault/.gitignore"])
        self.state_file("dataless", [evicted])
        self.state_file("stuck", [evicted])

        result = self.sync(MS_STAT_DELAY="2.5")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"still evicted after 2s: {evicted}", result.stderr)
        self.assertEqual((self.state / "stat.log").read_text().splitlines(), [evicted, evicted])


class EscapedEvictedName(FakeTools):
    """openrsync lists a non-ASCII name with octal escapes. The pass decodes
    them before it asks whether the file is evicted, so the real path is
    downloaded (sd:3404)."""

    def test_an_evicted_file_with_an_em_dash_is_downloaded(self) -> None:
        name = "notes/draft \u2014 example.md"
        self.write(self.source / name, "new\n")
        self.write(self.mirror / name, "old\n")
        evicted = f"{self.mirror}/{name}"
        self.state_file("changed", [name])
        self.state_file("dataless", [evicted])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state / "brctl.log").read_text(), f"download {evicted}\n")
        self.assertEqual(len(self.rsync_runs()), 2)
        self.assertIn(f"--- downloaded: {evicted}", result.stdout)

    def test_a_name_that_only_looks_escaped_is_downloaded_as_listed(self) -> None:
        # openrsync does not escape a backslash, so a real name can hold
        # "\\#101". Its decoded twin is not there; the listed path is.
        name = "notes/a\\#101 b\\c.md"
        self.write(self.source / name, "new\n")
        self.write(self.mirror / name, "old\n")
        evicted = f"{self.mirror}/{name}"
        self.state_file("changed", [name])
        self.state_file("dataless", [evicted])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state / "brctl.log").read_text(), f"download {evicted}\n")


class VanishedSource(FakeTools):
    """A live tree loses files during a pass. openrsync exits 23 for that, as
    for any partial transfer; when every error is a vanished source file the
    pass copied all that still exists and must not alarm (sd:1947)."""

    VANISHED = "rsync(9): error: {src}/logs/.job.attempt: open (2) in /home/example: No such file or directory"

    def test_only_vanished_files_is_not_a_failure(self) -> None:
        self.state_file("stderr", [self.VANISHED.format(src=self.source)])
        self.state_file("rc", ["23"])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("vanished during the pass", result.stderr)
        self.assertIn("all 1 pair(s) mirrored", result.stdout)

    def test_gnu_rsync_vanished_exit_is_not_a_failure(self) -> None:
        self.state_file("stderr", ["file has vanished: \"/example/logs/.job.attempt\""])
        self.state_file("rc", ["24"])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_vanished_file_beside_another_error_still_fails(self) -> None:
        self.state_file(
            "stderr",
            [
                "rsync(9): error: hoa/downloads: unlinkat: Directory not empty",
                self.VANISHED.format(src=self.source),
            ],
        )
        self.state_file("rc", ["23"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_a_partial_transfer_without_error_lines_still_fails(self) -> None:
        self.state_file("rc", ["23"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)


class InterruptedOpen(FakeTools):
    """An open that fails with EINTR is a stalled permission check, not a bad
    file: the 2026-10-24 NAS pass lost one runner-journal lock that way while
    every other file arrived, and the job's alert read as a failed backup
    (sd:6030). The pair is tried once more; any other error keeps it failed."""

    INTERRUPTED = ("rsync(83005): error: {src}/sd-backups/2026-10-24/runner-journal/a.lock:"
                   " open (2) in /home/example: Interrupted system call")

    def test_an_interrupted_open_is_retried_once(self) -> None:
        self.state_file("stderr", [self.INTERRUPTED.format(src=self.source)])
        self.state_file("rc", ["23"])
        self.state_file("once", ["yes"])

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.rsync_runs()), 2)
        self.assertIn(f"--- retrying after an interrupted open: {self.source}", result.stdout)
        self.assertIn("all 1 pair(s) mirrored", result.stdout)

    def test_an_open_interrupted_again_fails_the_pair(self) -> None:
        self.state_file("stderr", [self.INTERRUPTED.format(src=self.source)])
        self.state_file("rc", ["23"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(self.rsync_runs()), 2)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_an_interrupted_open_beside_another_error_is_not_retried(self) -> None:
        self.state_file("stderr", ["rsync(9): error: hoa/downloads: unlinkat: Directory not empty",
                                   self.INTERRUPTED.format(src=self.source)])
        self.state_file("rc", ["23"])
        self.state_file("once", ["yes"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(self.rsync_runs()), 1)


class ReplacedLink(FakeTools):
    """openrsync with --backup-dir dies when a destination symlink turns
    into a regular file: it moves the link into the backup directory, then
    fails to back it up again, and the receiver exits mid-pass. The
    2026-12-05 repos pass stopped that way at an AGENTS.md that had been a
    link (sd:12450). The link is already in the backup, so the pair is tried
    once more, into its own backup directory; any other error keeps it failed."""

    LINK = ("rsync(27574): error: research/AGENTS.md: {step}: {keep}/research/AGENTS.md:"
            " No such file or directory")

    def link_errors(self, keep: str) -> list[str]:
        return [self.LINK.format(step="backup_file", keep=keep),
                self.LINK.format(step="backup_to_dir", keep=keep),
                "rsync(27571): error: unexpected end of file"]

    def test_a_replaced_link_is_retried_once_into_a_fresh_backup_dir(self) -> None:
        replaced = self.work / "replaced"
        self.state_file("stderr", self.link_errors(str(replaced)))
        self.state_file("rc", ["1"])
        self.state_file("once", ["yes"])

        result = self.sync(MIRROR_SYNC_BACKUP_ROOT=str(replaced), MIRROR_SYNC_ADDITIVE="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runs = self.rsync_runs()
        self.assertEqual(len(runs), 2)
        self.assertIn(f"/{self.mirror.name}.relinked ", runs[1])
        self.assertIn(f"--- retrying after a replaced link: {self.source}", result.stdout)

    def test_a_link_failure_again_fails_the_pair(self) -> None:
        replaced = self.work / "replaced"
        self.state_file("stderr", self.link_errors(str(replaced)))
        self.state_file("rc", ["1"])

        result = self.sync(MIRROR_SYNC_BACKUP_ROOT=str(replaced), MIRROR_SYNC_ADDITIVE="1")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(self.rsync_runs()), 2)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_a_link_failure_beside_another_error_is_not_retried(self) -> None:
        replaced = self.work / "replaced"
        self.state_file("stderr", ["rsync(9): error: hoa/downloads: unlinkat: Directory not empty",
                                   *self.link_errors(str(replaced))])
        self.state_file("rc", ["1"])
        self.state_file("once", ["yes"])

        result = self.sync(MIRROR_SYNC_BACKUP_ROOT=str(replaced), MIRROR_SYNC_ADDITIVE="1")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(self.rsync_runs()), 1)

    def test_without_a_backup_root_the_pair_is_not_retried(self) -> None:
        self.state_file("stderr", self.link_errors(str(self.work / "elsewhere")))
        self.state_file("rc", ["1"])
        self.state_file("once", ["yes"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(self.rsync_runs()), 1)


class IdleBound(FakeTools):
    """A pair whose share stops moving data must not hang the pass: the
    11-10 NAS copy sat two hours on a stalled smbfs write (sd:8436).
    Every rsync carries --timeout, which exits when no data moves."""

    def test_every_rsync_carries_a_1800_second_idle_bound(self) -> None:
        # 600 s failed every NAS copy while nas-full-copy loads the share
        # (sd:8499); 1800 s still stops a two-hour hang (sd:8436).
        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runs = self.rsync_runs()
        self.assertTrue(runs)
        for run in runs:
            self.assertIn("--timeout=1800", run.split())

    def test_the_environment_overrides_the_bound(self) -> None:
        result = self.sync(MIRROR_SYNC_IO_TIMEOUT="30")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--timeout=30", self.rsync_runs()[0].split())

    def test_a_bound_that_is_not_seconds_stops_the_pass(self) -> None:
        result = self.sync(MIRROR_SYNC_IO_TIMEOUT="ten")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("MIRROR_SYNC_IO_TIMEOUT", result.stderr)
        self.assertEqual(self.rsync_runs(), [])

    def test_a_bound_of_zero_stops_the_pass(self) -> None:
        # sd:8592: rsync reads --timeout=0 as no bound at all.
        result = self.sync(MIRROR_SYNC_IO_TIMEOUT="0")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("MIRROR_SYNC_IO_TIMEOUT must be at least 1", result.stderr)
        self.assertEqual(self.rsync_runs(), [])

    def test_a_bound_the_caller_exported_does_not_reach_a_case(self) -> None:
        with unittest.mock.patch.dict(os.environ, MIRROR_SYNC_IO_TIMEOUT="ten",
                                      MIRROR_SYNC_PROBE_TIMEOUT="soon"):
            result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--timeout=1800", self.rsync_runs()[0].split())

    # GNU rsync's two lines for an idle bound, as it prints them (exit 30).
    GNU_TIMEOUT = [
        "[receiver] io timeout after 1800 seconds -- exiting",
        "rsync error: timeout in data send/receive (code 30) at io.c(201) [receiver=3.4.1]",
    ]

    def test_a_timed_out_pair_is_an_unresponsive_share(self) -> None:
        # sd:8549: a pair that moved no data for the bound is the share not
        # answering; the pass exits 75, which the backup jobs read as a skip.
        self.state_file("rc", ["30"])
        self.state_file("stderr", self.GNU_TIMEOUT)

        result = self.sync()

        self.assertEqual(result.returncode, 75, result.stdout)
        self.assertIn(f"{self.source} (share unresponsive)", result.stdout)

    def test_openrsync_poll_timeout_is_an_unresponsive_share(self) -> None:
        # REGRESSION sd:8549: openrsync exits 1 with "error: poll: timeout".
        self.state_file("rc", ["1"])
        self.state_file("stderr", ["rsync(12794): error: poll: timeout"])

        result = self.sync()

        self.assertEqual(result.returncode, 75, result.stdout)
        self.assertIn(f"{self.source} (share unresponsive)", result.stdout)

    def test_poll_timeout_beside_another_error_still_exits_1(self) -> None:
        # REGRESSION sd:8549: a timeout hides no other error; the backup
        # jobs read exit 75 as a skip, so a full or denied share stays 1.
        for other in (
            "rsync(12794): error: write: No space left on device",
            "rsync(12794): error: dst/a: open: Permission denied",
        ):
            with self.subTest(other=other):
                self.state_file("rc", ["1"])
                self.state_file("stderr", [other, "rsync(12794): error: poll: timeout"])

                result = self.sync()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"{self.source} (rsync error)", result.stdout)
                self.assertNotIn("share unresponsive", result.stdout)

    def test_exit_30_beside_another_error_still_exits_1(self) -> None:
        # REGRESSION sd:8549: GNU rsync records a per-file error, then a
        # stall ends the pass with exit 30; the error must still fail it.
        for other in (
            'rsync: [sender] send_files failed to open "/s/a": Permission denied (13)',
            'rsync: [receiver] write failed on "/m/a": No space left on device (28)',
        ):
            with self.subTest(other=other):
                self.state_file("rc", ["30"])
                self.state_file("stderr", [other, *self.GNU_TIMEOUT])

                result = self.sync()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"{self.source} (rsync error)", result.stdout)
                self.assertNotIn("share unresponsive", result.stdout)

    def test_exit_30_with_no_timeout_line_still_exits_1(self) -> None:
        # Exit 30 alone proves nothing: only the timeout lines make a skip.
        self.state_file("rc", ["30"])
        self.state_file("stderr", ["rsync: some other failure"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_a_file_named_after_the_timeout_is_no_timeout(self) -> None:
        # REGRESSION sd:8549: the timeout is a whole line, not a substring;
        # a file whose name holds the text is an ordinary error.
        for line in (
            "rsync(12794): error: m/error: poll: timeout: open: Permission denied",
            "rsync(12794): error: m/error: poll: timeout",
            'rsync: [receiver] write failed on "/m/[receiver] io timeout after 1 seconds -- exiting": No space left on device (28)',
        ):
            with self.subTest(line=line):
                self.state_file("rc", ["1"])
                self.state_file("stderr", [line])

                result = self.sync()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_any_other_rsync_error_still_exits_1(self) -> None:
        self.state_file("rc", ["1"])
        self.state_file("stderr", ["rsync(1): error: write: No space left on device"])

        result = self.sync()

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)


#: What GNU rsync prints on a TERM, before its optional "at" suffix.
CODE_20 = "rsync error: received SIGINT, SIGTERM, or SIGHUP (code 20)"


class PairBound(FakeTools):
    """rsync's --timeout never fired while the receiver sat in write(2) on a
    hung smbfs share: three hourly NAS copies ran to the job's 2700 s step
    bound (sd:8629). A job that sets MIRROR_SYNC_PAIR_BOUND runs each rsync
    under st_bounded at that wall bound; unset, none applies (operator,
    2026-11-13)."""

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(self.kill_blocked)

    def kill_blocked(self) -> None:
        """End a fake rsync the pass left behind, as main left one hung."""
        pid_file = self.state / "rsync.pid"
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def bounded_sync(self, **extra: str) -> subprocess.CompletedProcess:
        """sync() with a 1 s KILL grace, failing the case at 30 s, not hanging."""
        environment = {name: value for name, value in os.environ.items() if name not in SET_BY_CASE}
        environment.update(
            MIRROR_SYNC_CONF=str(self.conf),
            MS_FAKE=str(self.state),
            ST_BOUNDED_GRACE="0.2",
            PATH=f"{self.work / 'fake-bin'}:{os.environ['PATH']}",
            **extra,
        )
        return subprocess.run(["/bin/sh", str(MIRROR_SYNC), "sync"], capture_output=True,
                              text=True, env=environment, timeout=30)

    def block_forever(self) -> None:
        """The fake rsync ignores TERM and never returns, as one in write(2) on a hung share."""
        self.state_file("block", ["1"])

    def test_an_rsync_that_never_returns_is_an_unresponsive_share(self) -> None:
        # REGRESSION sd:8629: the pair hung until the job's step bound.
        self.block_forever()

        started = time.monotonic()
        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")
        elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertLess(elapsed, 15, result.stdout + result.stderr)
        self.assertIn(f"!!! rsync did not finish within 2s: {self.source}", result.stderr)
        self.assertIn(f"{self.source} (share unresponsive)", result.stdout)
        self.assertNotIn("rsync error", result.stdout)
        self.assertEqual(len(self.rsync_runs()), 1)

    def test_a_hung_pair_beside_another_failure_exits_1(self) -> None:
        self.block_forever()
        self.conf.write_text(f"{self.source}|{self.mirror}\n{self.work}/gone|{self.work}/other\n")

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{self.source} (share unresponsive)", result.stdout)
        self.assertIn("(missing source)", result.stdout)

    def test_a_hung_pair_after_an_interrupted_open_is_not_retried(self) -> None:
        # The retry for an interrupted open must not spend a second bound,
        # and the error line before the hang keeps it a failure.
        self.block_forever()
        self.state_file("stderr", ["rsync(1): error: a: open (2) in /s: Interrupted system call"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(self.rsync_runs()), 1)

    def test_an_error_before_the_hang_fails_the_pair(self) -> None:
        # A full or denied share that then hangs is a failure, not a skip:
        # the backup jobs read exit 75 as one.
        self.block_forever()
        self.state_file("stderr", ["rsync(1): error: b: write: No space left on device"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("share unresponsive", result.stdout)
        self.assertIn("No space left on device", result.stderr)

    def test_gnu_rsync_answering_the_bound_s_term_still_skips(self) -> None:
        # REGRESSION sd:8638: the code 20 line read as an rsync error.
        for line in (CODE_20 + " at rsync.c(713) [sender=3.2.7]", CODE_20):
            with self.subTest(line=line):
                self.block_forever()
                self.state_file("term", [line, CODE_20 + " at io.c(504) [generator=3.2.7]"])

                result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

                self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
                self.assertIn(line, result.stderr)
                self.assertIn(f"{self.source} (share unresponsive)", result.stdout)
                self.kill_blocked()

    def test_a_code_20_line_beside_another_error_fails_the_pair(self) -> None:
        self.block_forever()
        self.state_file("term", [CODE_20, "rsync: [receiver] write failed on \"x\": Input/output error (5)"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("share unresponsive", result.stdout)

    def test_a_code_20_line_before_the_bound_expired_fails_the_pair(self) -> None:
        # Another signal ended the copy before the bound sent its TERM.
        self.block_forever()
        self.state_file("stderr", [CODE_20 + " at rsync.c(713) [sender=3.2.7]"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("share unresponsive", result.stdout)

    def test_an_unread_stderr_is_no_hang(self) -> None:
        # A classifier that cannot read the lines knows nothing: the pair
        # fails loud rather than skip.
        self.block_forever()
        self.write(self.work / "fake-bin" / "awk", "#!/bin/sh\nexit 2\n").chmod(0o755)

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_a_code_20_exit_without_the_bound_is_an_rsync_error(self) -> None:
        self.state_file("stderr", [CODE_20 + " at rsync.c(713) [sender=3.2.7]"])
        self.state_file("rc", ["20"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{self.source} (rsync error)", result.stdout)

    def test_rsync_timeout_lines_before_the_hang_still_skip(self) -> None:
        self.block_forever()
        self.state_file("stderr", ["rsync(1): error: poll: timeout"])

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)

    def test_without_the_key_no_wall_bound_applies(self) -> None:
        # The nightly mirrors set no key: a long first copy must finish.
        # A perl that runs nothing would fail any bounded rsync.
        self.write(self.work / "fake-bin" / "perl", "#!/bin/sh\n"
                   "echo 'st_bounded: process group denied' >&2\nexit 125\n").chmod(0o755)

        result = self.bounded_sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.rsync_runs()), 1)

    def test_the_key_must_be_a_whole_number_of_at_least_one_second(self) -> None:
        for value in ("0", "000", "-1", "1.5", "30s"):
            with self.subTest(value=value):
                result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND=value)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("refusing: MIRROR_SYNC_PAIR_BOUND", result.stderr)
                self.assertEqual(self.rsync_runs(), [])

    def test_a_leading_zero_is_no_octal_number(self) -> None:
        self.block_forever()

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="08")

        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertIn("timed out after 8s: rsync", result.stderr)

    def test_an_rsync_that_finishes_inside_the_bound_succeeds(self) -> None:
        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2", MIRROR_SYNC_IO_TIMEOUT="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("share unresponsive", result.stdout)
        self.assertIn("--timeout=1", self.rsync_runs()[0].split())

    def test_a_bound_denied_its_process_group_runs_no_rsync(self) -> None:
        # st_bounded exits 125 when it ran nothing: a failure, not a skip.
        self.write(self.work / "fake-bin" / "perl", "#!/bin/sh\n"
                   "echo 'st_bounded: process group denied' >&2\nexit 125\n").chmod(0o755)

        result = self.bounded_sync(MIRROR_SYNC_PAIR_BOUND="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"!!! rsync not run: no process group for its bound: {self.source}", result.stderr)
        self.assertIn(f"{self.source} (rsync not run)", result.stdout)
        self.assertNotIn("share unresponsive", result.stdout)
        self.assertEqual(self.rsync_runs(), [])


class NestedByIdentity(Fixture):
    """Source and destination must not nest, however either is spelled.

    The text rail sees two unrelated paths when one runs through a link to the
    other. The identity rail compares device and inode, as the backup root
    check does.
    """

    def setUp(self) -> None:
        super().setUp()
        self.work = self.work.resolve()

    def test_a_destination_reached_through_a_link_into_the_source_is_refused(self) -> None:
        source = self.work / "source"
        self.write(source / "work.md", "work\n")
        alias = self.work / "alias"
        alias.symlink_to(source, target_is_directory=True)
        for destination in (alias, alias / "copy"):
            with self.subTest(destination=destination):
                conf = self.write(self.work / "pairs.conf", f"{source}|{destination}\n")

                result = self.run_sync(conf)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("by identity", result.stderr)
                self.assertFalse((source / "copy").exists())
                self.assertEqual(sorted(p.name for p in source.iterdir()), ["work.md"])

    def test_a_source_reached_through_a_link_into_the_destination_is_refused(self) -> None:
        # Unrefused, --delete would remove mirror/inner: the source itself.
        mirror = self.work / "mirror"
        inner = self.write(mirror / "inner" / "work.md", "work\n")
        alias = self.work / "alias"
        alias.symlink_to(mirror, target_is_directory=True)
        conf = self.write(self.work / "pairs.conf", f"{alias / 'inner'}|{mirror}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("by identity", result.stderr)
        self.assertEqual(inner.read_text(), "work\n")

    def test_unrelated_paths_through_links_still_mirror(self) -> None:
        # The guard on the two above: a link is not by itself an overlap.
        source = self.work / "source"
        self.write(source / "work.md", "work\n")
        (self.work / "disk").mkdir()
        alias = self.work / "alias"
        alias.symlink_to(self.work / "disk", target_is_directory=True)
        conf = self.write(self.work / "pairs.conf", f"{source}|{alias / 'mirror'}\n")

        result = self.run_sync(conf)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.work / "disk" / "mirror" / "work.md").read_text(), "work\n")


class VersionedMirror(Fixture):
    """An exact mirror copies a destructive edit as faithfully as a useful one."""

    def test_a_deleted_source_file_survives_in_the_destination(self) -> None:
        source = self.work / "source"
        mirror = self.work / "mirror"
        self.write(source / "keep.txt", "keep\n")
        self.write(source / "work.md", "uncommitted work\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{mirror}\n")
        self.assertEqual(self.run_sync(conf, additive=True).returncode, 0)

        # What `git reset --hard` did in sd:1107: the work is gone from the
        # source, and an exact mirror would carry that into the only other copy.
        (source / "work.md").unlink()
        result = self.run_sync(conf, additive=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((mirror / "work.md").read_text(), "uncommitted work\n")

    def test_an_exact_pass_still_deletes(self) -> None:
        # Additive is opt-in. The local lists must keep the semantics they
        # have, or this change would quietly rewrite what they mean.
        source = self.work / "source"
        mirror = self.work / "mirror"
        self.write(source / "keep.txt", "keep\n")
        self.write(source / "work.md", "work\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{mirror}\n")
        self.assertEqual(self.run_sync(conf).returncode, 0)

        (source / "work.md").unlink()
        self.assertEqual(self.run_sync(conf).returncode, 0)

        self.assertFalse((mirror / "work.md").exists())

    def test_an_overwritten_file_keeps_its_previous_contents(self) -> None:
        source = self.work / "source"
        mirror = self.work / "mirror"
        replaced = self.work / "replaced"
        self.write(source / "work.md", "the good version\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{mirror}\n")
        self.assertEqual(
            self.run_sync(conf, backup_root=replaced, additive=True).returncode, 0
        )

        self.write(source / "work.md", "clobbered\n")
        self.assertEqual(
            self.run_sync(conf, backup_root=replaced, additive=True).returncode, 0
        )

        kept = list(replaced.rglob("work.md"))
        self.assertEqual(len(kept), 1, f"expected one preserved copy, got {kept}")
        self.assertEqual(kept[0].read_text(), "the good version\n")
        self.assertEqual((mirror / "work.md").read_text(), "clobbered\n")

    def test_a_backup_root_inside_the_destination_is_refused(self) -> None:
        source = self.work / "source"
        mirror = self.work / "mirror"
        self.write(source / "keep.txt", "keep\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{mirror}\n")

        result = self.run_sync(conf, backup_root=mirror / "replaced", additive=True)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("inside the destination", result.stdout + result.stderr)

    def test_versioning_is_off_unless_the_root_is_set(self) -> None:
        source = self.work / "source"
        mirror = self.work / "mirror"
        self.write(source / "work.md", "work\n")
        conf = self.write(self.work / "pairs.conf", f"{source}|{mirror}\n")
        self.assertEqual(self.run_sync(conf).returncode, 0)
        (source / "work.md").unlink()
        self.write(source / "other.txt", "other\n")

        self.assertEqual(self.run_sync(conf).returncode, 0)

        self.assertFalse((mirror / "work.md").exists())
        self.assertEqual([p.name for p in mirror.iterdir()], ["other.txt"])


class FolderBecameLink(Fixture):
    """sd:14149: a runtime folder moved out of a checkout left a symlink.
    The additive backup still held the real folder, rsync could not replace
    it, and every repos pass failed. The real rsync runs here."""

    def setUp(self) -> None:
        super().setUp()
        # The prune walks only a root that is its own physical path.
        self.work = self.work.resolve()
        self.source = self.work / "source"
        self.mirror = self.work / "mirror"
        self.replaced = self.work / "replaced"
        self.write(self.source / "tool" / "readme", "new\n")
        self.write(self.mirror / "tool" / "kev" / "sub" / "file", "last copy\n")
        self.conf = self.write(self.work / "pairs.conf", f"{self.source}|{self.mirror}|skipped\n")

    def sync(self, root: bool = True) -> subprocess.CompletedProcess:
        return self.run_sync(self.conf, backup_root=self.replaced if root else None, additive=True)

    def kept(self, name: str) -> list[str]:
        return [path.read_text() for path in self.replaced.glob(f"kept-folders/mirror/*/{name}")]

    def test_the_folder_is_kept_and_the_link_copied(self) -> None:
        (self.source / "tool" / "kev").symlink_to("/nowhere/kev")

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(os.readlink(self.mirror / "tool" / "kev"), "/nowhere/kev")
        self.assertEqual(self.kept("tool/kev/sub/file"), ["last copy\n"])
        self.assertEqual((self.mirror / "tool" / "readme").read_text(), "new\n")
        again = self.sync()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("moved aside", again.stdout)

    def test_the_age_prune_never_takes_the_moved_folder(self) -> None:
        # The folder holds what the source dropped long ago, so the backup
        # may be its last copy: an overwrite expires, this must not.
        self.write(self.source / "tool" / "readme", "newer\n")
        self.write(self.mirror / "tool" / "readme", "the overwritten version\n")
        (self.source / "tool" / "kev").symlink_to("/nowhere/kev")
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.kept("tool/kev/sub/file"), ["last copy\n"])
        time.sleep(1.1)  # the next run folder has its own name, to the second

        result = self.run_sync(self.conf, backup_root=self.replaced, additive=True, keep_days="0")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("pruned replaced run: ", result.stdout)
        self.assertEqual(self.kept("tool/kev/sub/file"), ["last copy\n"])

    def test_every_such_folder_moves_in_one_pass(self) -> None:
        (self.source / "tool" / "kev").symlink_to("/nowhere/kev")
        (self.source / "tool" / "br\u00fccke \u2014 [a]*").symlink_to("gone")
        self.write(self.mirror / "tool" / "br\u00fccke \u2014 [a]*" / "f", "odd name\n")
        self.write(self.source / "plain", "now a file\n")
        self.write(self.mirror / "plain" / "f", "was a folder\n")

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.mirror / "plain").read_text(), "now a file\n")
        self.assertTrue((self.mirror / "tool" / "br\u00fccke \u2014 [a]*").is_symlink())
        self.assertEqual(self.kept("plain/f"), ["was a folder\n"])
        self.assertEqual(len(list(self.replaced.glob("kept-folders/mirror/*/tool/*"))), 2)

    def test_an_excluded_folder_stays(self) -> None:
        (self.source / "skipped").symlink_to("gone")
        self.write(self.mirror / "skipped" / "f", "kept\n")
        (self.source / "tool" / "kev").symlink_to("/nowhere/kev")

        result = self.sync()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.mirror / "skipped" / "f").read_text(), "kept\n")

    def test_without_a_backup_root_the_folder_stays_and_the_pair_fails(self) -> None:
        (self.source / "tool" / "kev").symlink_to("/nowhere/kev")

        result = self.sync(root=False)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual((self.mirror / "tool" / "kev" / "sub" / "file").read_text(), "last copy\n")


class BlockedFolders(Fixture):
    """blocked_folders.py alone: what rsync's stderr may and may not move."""

    def setUp(self) -> None:
        super().setUp()
        self.source = self.work / "source"
        self.mirror = self.work / "mirror"
        self.aside = self.work / "aside"
        self.source.mkdir()
        self.write(self.mirror / "kev" / "f", "last copy\n")

    def move(self, *lines: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", str(FOLDER / "blocked_folders.py"),
             str(self.source), str(self.mirror), str(self.aside)],
            input="".join(line + "\n" for line in lines), capture_output=True, text=True)

    @staticmethod
    def line(name: str) -> str:
        return f"rsync(7): error: {name}: unlinkat: Directory not empty"

    def assert_unmoved(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual((self.mirror / "kev" / "f").read_text(), "last copy\n")

    def test_gnu_rsync_wording_and_escapes_are_read(self) -> None:
        (self.source / "k\u00fc").symlink_to("gone")
        self.write(self.mirror / "k\u00fc" / "f", "x\n")

        result = self.move("cannot delete non-empty directory: k\\#303\\#274",
                           "could not make way for new symlink: k\\#303\\#274")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.aside / "k\u00fc" / "f").is_file())

    def test_a_folder_still_in_the_source_stays(self) -> None:
        (self.source / "kev").mkdir()
        self.assert_unmoved(self.move(self.line("kev")))

    def test_a_path_gone_from_the_source_stays(self) -> None:
        self.assert_unmoved(self.move(self.line("kev")))

    def test_a_path_outside_the_destination_stays(self) -> None:
        outside = self.write(self.work / "outside" / "kev" / "f", "x\n")
        (self.mirror / "link").symlink_to(self.work / "outside")
        (self.source / "link").mkdir()
        self.write(self.source / "link" / "kev", "x\n")
        self.write(self.work / "kev", "x\n")
        for name in ("link/kev", "../outside/kev", str(outside.parent), "", ".", "kev/.."):
            with self.subTest(name=name):
                self.assert_unmoved(self.move(self.line(name)))
                self.assertTrue(outside.is_file())

    def test_a_folder_already_set_aside_is_not_written_over(self) -> None:
        (self.source / "kev").symlink_to("gone")
        self.write(self.aside / "kev" / "f", "first\n")

        result = self.move(self.line("kev"))

        self.assert_unmoved(result)
        self.assertIn("could not move aside", result.stderr)
        self.assertEqual((self.aside / "kev" / "f").read_text(), "first\n")

    def test_a_rerun_after_the_move_moves_nothing(self) -> None:
        # A pass cut between the move and the copy: the next one finds no
        # folder there, and rsync copies the link.
        (self.source / "kev").symlink_to("gone")
        self.assertEqual(self.move(self.line("kev")).returncode, 0)
        self.assertEqual(self.move(self.line("kev")).returncode, 1)
        self.assertEqual((self.aside / "kev" / "f").read_text(), "last copy\n")


class PruneReplaced(Fixture):
    """The replaced store keeps a run folder for MIRROR_SYNC_BACKUP_KEEP_DAYS.

    Every keep test also plants a stale run and asserts it went, so each one
    proves the kept folder survived a pass that did prune.
    """

    def setUp(self) -> None:
        super().setUp()
        # The prune logs the physical path; /var is /private/var here.
        self.work = self.work.resolve()
        self.source = self.work / "source"
        self.mirror = self.work / "mirror"
        self.replaced = self.work / "replaced"
        self.write(self.source / "work.md", "work\n")
        self.conf = self.write(self.work / "pairs.conf", f"{self.source}|{self.mirror}\n")

    def run_dir(self, days_old: float, *, name: str | None = None) -> Path:
        # Named the way mirror-sync.sh names BACKUP_RUN: local time, to the
        # second, of that instant, so a DST change in between shifts nothing.
        if name is None:
            name = datetime.datetime.fromtimestamp(time.time() - days_old * 86400).strftime("%Y-%m-%dT%H%M%S")
        return self.write(self.replaced / name / "mirror" / "work.md", "old\n").parent.parent

    def prune(
        self,
        *,
        mode: str = "sync",
        root: Path | str | None = None,
        keep_days: str | None = None,
        path: str | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess:
        environment = dict(os.environ, MIRROR_SYNC_CONF=str(self.conf), MIRROR_SYNC_ADDITIVE="1")
        if path is not None:
            environment["PATH"] = path
        environment["MIRROR_SYNC_BACKUP_ROOT"] = str(root) if root is not None else str(self.replaced)
        environment.pop("MIRROR_SYNC_BACKUP_KEEP_DAYS", None)
        if keep_days is not None:
            environment["MIRROR_SYNC_BACKUP_KEEP_DAYS"] = keep_days
        # A bound, so a resolver that loops on a link cycle fails the test
        # instead of hanging the suite.
        return subprocess.run(
            ["/bin/sh", str(MIRROR_SYNC), mode],
            capture_output=True,
            text=True,
            env=environment,
            timeout=60,
            cwd=cwd,
        )

    def test_a_run_older_than_the_window_is_pruned_and_logged(self) -> None:
        stale = self.run_dir(30)

        result = self.prune()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertIn(f"pruned replaced run: {stale}", result.stdout)

    def test_a_recent_run_is_kept(self) -> None:
        stale, recent = self.run_dir(30), self.run_dir(10)

        self.assertEqual(self.prune().returncode, 0)

        self.assertFalse(stale.exists())
        self.assertTrue((recent / "mirror" / "work.md").exists())

    def test_the_current_run_is_kept(self) -> None:
        stale = self.run_dir(30)
        self.assertEqual(self.prune().returncode, 0)
        self.write(self.source / "work.md", "clobbered\n")

        # Zero days puts every earlier second outside the window; the run this
        # pass is writing into must survive anyway.
        result = self.prune(keep_days="0")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        kept = list(self.replaced.rglob("work.md"))
        self.assertEqual([p.read_text() for p in kept], ["work\n"], result.stdout)

    def test_a_folder_not_named_like_a_run_is_kept(self) -> None:
        # An old timestamp, but not in the shape BACKUP_RUN writes.
        stale = self.run_dir(30)
        others = [self.run_dir(0, name=name) for name in ("keep-me", "20200101000000")]
        for other in others:
            os.utime(other, (0, 0))

        self.assertEqual(self.prune().returncode, 0)

        self.assertFalse(stale.exists())
        for other in others:
            self.assertTrue((other / "mirror" / "work.md").exists(), other)

    def test_a_symlinked_run_folder_is_not_followed(self) -> None:
        stale = self.run_dir(30)
        elsewhere = self.write(self.work / "elsewhere" / "precious.txt", "precious\n")
        name = datetime.datetime.fromtimestamp(time.time() - 40 * 86400).strftime("%Y-%m-%dT%H%M%S")
        link = self.replaced / name
        link.symlink_to(elsewhere.parent, target_is_directory=True)

        self.assertEqual(self.prune().returncode, 0)

        self.assertFalse(stale.exists())
        self.assertTrue(link.is_symlink())
        self.assertEqual(elsewhere.read_text(), "precious\n")

    def test_a_root_that_is_not_its_own_physical_path_is_not_walked(self) -> None:
        # The rule: the prune walks the root only when the root as written,
        # trailing slashes aside, is already its physical path. A link as the
        # root (however many slashes follow it), a link in any component, or a
        # "." component is skipped; the pass itself still succeeds.
        link = self.work / "link"
        link.symlink_to(self.replaced, target_is_directory=True)
        holder = self.work / "holder"
        holder.symlink_to(self.work, target_is_directory=True)
        for root in (f"{link}/", f"{link}///", str(holder / "replaced"), f"{self.work}/./replaced"):
            with self.subTest(root=root):
                stale = self.run_dir(30)

                result = self.prune(root=root)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(stale.exists())
                self.assertIn("not pruning", result.stderr)
                shutil.rmtree(stale)

    def test_a_plain_root_with_trailing_slashes_is_still_pruned(self) -> None:
        # A guard on the rule above: slashes alone do not make a root indirect.
        stale = self.run_dir(30)

        result = self.prune(root=f"{self.replaced}//")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())

    def test_nothing_is_pruned_when_the_root_is_unset(self) -> None:
        # A guard, not a behaviour: without a root there is nothing to find.
        stale = self.run_dir(30)

        result = self.run_sync(self.conf, additive=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stale.exists())
        self.assertNotIn("pruned", result.stdout)

    def test_a_root_inside_a_destination_is_not_pruned(self) -> None:
        # The pair is refused for this root; the prune must not act on it.
        self.replaced = self.mirror / "replaced"
        stale = self.run_dir(30)

        result = self.prune(root=self.replaced)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(stale.exists())

    def test_a_dot_segment_root_inside_a_destination_is_not_pruned(self) -> None:
        # The same folder as above, spelled so no text prefix matches. A str,
        # because pathlib would drop the "." on the way in.
        self.replaced = self.mirror / "replaced"
        stale = self.run_dir(30)

        result = self.prune(root=f"{self.work}/./mirror/replaced")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("inside the destination", result.stderr)
        self.assertTrue(stale.exists())

    def test_a_root_reached_through_a_symlink_into_a_destination_is_not_pruned(self) -> None:
        # Only an intermediate component is a link; the root itself is a
        # real folder, so a check of the last component sees nothing.
        self.replaced = self.mirror / "replaced"
        stale = self.run_dir(30)
        alias = self.work / "alias"
        alias.symlink_to(self.mirror, target_is_directory=True)

        result = self.prune(root=alias / "replaced")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("inside the destination", result.stderr)
        self.assertTrue(stale.exists())

    def test_a_destination_spelled_indirectly_still_encloses_the_root(self) -> None:
        # The other side of the comparison: the root is plain, the pair list
        # names the destination through "." or a link.
        self.replaced = self.mirror / "replaced"
        stale = self.run_dir(30)
        alias = self.work / "alias"
        alias.symlink_to(self.mirror, target_is_directory=True)
        for dst in (f"{self.work}/./mirror", str(alias)):
            with self.subTest(dst=dst):
                self.write(self.conf, f"{self.source}|{dst}\n")

                result = self.prune(root=self.replaced)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("inside the destination", result.stderr)
                self.assertTrue(stale.exists())

    def test_a_root_resolving_inside_a_destination_fails_before_any_pair_runs(self) -> None:
        # rsync takes the root as --backup-dir, so a check after the pairs
        # is too late: an overwrite would already sit inside the mirror.
        alias = self.work / "alias"
        alias.symlink_to(self.mirror, target_is_directory=True)
        # The last one climbs out of a folder that does not exist, so nothing
        # can resolve it; rsync would create "nothing" and land in the mirror.
        for root, said in (
            (f"{self.work}/./mirror/replaced", "inside the destination"),
            (str(alias / "replaced"), "inside the destination"),
            (f"{self.work}/nothing/../mirror/replaced", "does not resolve"),
        ):
            with self.subTest(root=root):
                self.write(self.mirror / "work.md", "the copy\n")
                self.write(self.source / "work.md", "changed\n")

                result = self.prune(root=root)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(said, result.stderr)
                self.assertFalse((self.mirror / "replaced").exists())
                self.assertEqual((self.mirror / "work.md").read_text(), "the copy\n")

    def test_a_destination_that_cannot_be_resolved_counts_as_enclosing(self) -> None:
        # "nothing" does not exist, so the destination has no physical path.
        # Its text must not stand in for one: that text misses the root.
        self.replaced = self.mirror / "replaced"
        stale = self.run_dir(30)
        self.write(self.conf, f"{self.source}|{self.work}/nothing/../mirror\n")

        result = self.prune(root=self.replaced)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(stale.exists())

    def test_a_destination_that_is_or_resolves_to_slash_encloses_every_root(self) -> None:
        # "/" with its slash stripped is empty, which reads as no destination.
        to_root = self.work / "to-root"
        to_root.symlink_to("/", target_is_directory=True)
        for dst in ("/", "//", str(to_root), f"{self.work}/{'../' * len(self.work.parts)}"):
            with self.subTest(dst=dst):
                stale = self.run_dir(30)
                self.write(self.conf, f"{self.source}|{dst}\n")

                result = self.prune()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("inside the destination", result.stderr)
                self.assertTrue(stale.exists())
                shutil.rmtree(stale)

    def test_a_root_that_encloses_a_source_or_destination_is_refused(self) -> None:
        # The prune owns every run-shaped child of the root. A source or a
        # destination under it, named like a run, would be deleted as one.
        # The linked case names the source through a link into the root, so
        # its text does not start with the root's.
        data = self.work / "data"
        alias = self.work / "alias"
        alias.symlink_to(data, target_is_directory=True)
        for side, linked in (("source", False), ("destination", False), ("source", True)):
            with self.subTest(side=side, linked=linked):
                inner = data / "2020-01-01T000000"
                self.write(inner / "work.md", "live\n")
                named = alias / inner.name if linked else inner
                if side == "source":
                    pair = f"{named}|{self.mirror}"
                else:
                    pair = f"{self.source}|{named}"
                self.write(self.conf, pair + "\n")

                result = self.prune(root=data)

                self.assertTrue((inner / "work.md").exists(), result.stdout)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"encloses the {side}", result.stderr)
                shutil.rmtree(data)

    def test_a_root_inside_a_source_is_refused_and_prunes_nothing(self) -> None:
        # Pass 7: root data/replaced inside source data pruned a run, because
        # only destinations were checked for enclosing the root. The alias
        # spelling reaches the same folder through a link, so its text does
        # not start with the source's.
        data = self.work / "data"
        alias = self.work / "alias"
        alias.symlink_to(data, target_is_directory=True)
        self.write(self.conf, f"{data}|{self.mirror}\n")
        for root in (data / "replaced", alias / "replaced"):
            with self.subTest(root=str(root)):
                self.replaced = data / "replaced"
                stale = self.run_dir(30)

                result = self.prune(root=root)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("is inside the source", result.stderr)
                self.assertTrue(stale.exists(), result.stdout)
                self.assertFalse(self.mirror.exists(), result.stdout)
                shutil.rmtree(data)

    def test_a_root_equal_to_a_source_or_destination_is_refused(self) -> None:
        alias = self.work / "alias"
        alias.symlink_to(self.work, target_is_directory=True)
        for side in ("source", "destination"):
            for spelled in ("plain", "linked"):
                with self.subTest(side=side, spelled=spelled):
                    path = self.source if side == "source" else self.mirror
                    self.write(path / "work.md", "live\n")
                    root = path if spelled == "plain" else alias / path.name

                    result = self.prune(root=root)

                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(f"is the {side}", result.stderr)
                    self.assertTrue((path / "work.md").exists())

    def test_a_source_or_destination_that_cannot_be_resolved_stops_the_pass(self) -> None:
        # "nothing" does not exist, so ".." after it has no physical meaning.
        stale = self.run_dir(30)
        unresolved = f"{self.work}/nothing/../elsewhere"
        for side, pair in (
            ("source", f"{unresolved}|{self.mirror}"),
            ("destination", f"{self.source}|{unresolved}"),
        ):
            with self.subTest(side=side):
                self.write(self.conf, pair + "\n")

                result = self.prune()

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"the {side} {unresolved}, which does not resolve", result.stderr)
                self.assertTrue(stale.exists())

    def test_a_source_that_resolves_to_slash_encloses_every_root(self) -> None:
        # "/" as a source must count as enclosing the root. rsync is a stub
        # that fails loudly, so a regression cannot copy the whole disk.
        to_root = self.work / "to-root"
        to_root.symlink_to("/", target_is_directory=True)
        stub = self.write(self.work / "stub" / "rsync", "#!/bin/sh\necho 'stub rsync ran' >&2\nexit 99\n")
        stub.chmod(0o755)
        path = f"{stub.parent}:{os.environ['PATH']}"
        for src in ("/", "//", str(to_root)):
            with self.subTest(src=src):
                stale = self.run_dir(30)
                self.write(self.conf, f"{src}|{self.mirror}\n")

                result = self.prune(path=path)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("is inside the source", result.stderr)
                self.assertTrue(stale.exists())
                shutil.rmtree(stale)

    def link_to_a_file_under_backups(self) -> tuple[Path, Path, Path]:
        # Round 5: source /data/current, a link to a FILE under a run-shaped
        # folder of the root. cd -P resolves only directories, so the link name
        # stood in for its target and the prune deleted the source's data.
        backups = self.work / "backups"
        target = self.write(backups / "2020-01-01T000000" / "work.txt", "live\n")
        self.mirror.mkdir()
        return backups, target, self.work / "current"

    def test_a_source_linked_to_a_file_inside_the_root_is_refused(self) -> None:
        backups, target, current = self.link_to_a_file_under_backups()
        current.symlink_to(target)
        for src in (str(current), f"{current}/"):
            with self.subTest(src=src):
                self.write(self.conf, f"{src}|{self.mirror}\n")

                result = self.prune(root=backups)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("encloses the source", result.stderr)
                self.assertEqual(target.read_text(), "live\n")

    def test_a_chain_of_links_to_a_file_inside_the_root_is_refused(self) -> None:
        # Absolute, then relative, then through a linked directory: each hop
        # must be followed, not only the first.
        backups, target, current = self.link_to_a_file_under_backups()
        hops = self.work / "hops"
        hops.mkdir()
        (self.work / "dir-alias").symlink_to(target.parent, target_is_directory=True)
        (hops / "third").symlink_to(self.work / "dir-alias" / target.name)
        (hops / "second").symlink_to("../hops/third")
        current.symlink_to(hops / "second")
        self.write(self.conf, f"{current}|{self.mirror}\n")

        result = self.prune(root=backups)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("encloses the source", result.stderr)
        self.assertEqual(target.read_text(), "live\n")

    def test_a_dangling_link_into_the_root_is_refused_on_either_side(self) -> None:
        # The target does not exist yet; where it points still decides.
        backups, target, current = self.link_to_a_file_under_backups()
        current.symlink_to(target.parent / "not-yet")
        for side, pair in (
            ("source", f"{current}|{self.mirror}"),
            ("destination", f"{self.source}|{current}"),
        ):
            with self.subTest(side=side):
                self.write(self.conf, pair + "\n")

                result = self.prune(root=backups)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"encloses the {side}", result.stderr)
                self.assertEqual(target.read_text(), "live\n")

    def test_a_dangling_link_keeps_the_rest_of_the_path(self) -> None:
        # lk/sub, with lk a link to a folder that does not exist yet, is
        # missing/sub: the part after the link still counts.
        missing = self.work / "missing"
        (self.work / "lk").symlink_to(missing, target_is_directory=True)
        self.write(self.conf, f"{self.work / 'lk' / 'sub'}|{self.mirror}\n")

        result = self.prune(root=missing / "sub")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("is the source", result.stderr)

    def test_a_link_loop_or_a_climb_out_of_a_file_does_not_resolve(self) -> None:
        backups, target, current = self.link_to_a_file_under_backups()
        (self.work / "loop-a").symlink_to(self.work / "loop-b")
        (self.work / "loop-b").symlink_to(self.work / "loop-a")
        current.symlink_to(target)
        for src in (str(self.work / "loop-a"), f"{current}/../elsewhere"):
            with self.subTest(src=src):
                self.write(self.conf, f"{src}|{self.mirror}\n")

                result = self.prune(root=backups)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"the source {src}, which does not resolve", result.stderr)
                self.assertEqual(target.read_text(), "live\n")

    def test_a_source_linked_to_a_file_outside_the_root_still_runs(self) -> None:
        # The guard on the tests above: a file link is not refused as such.
        outside = self.write(self.work / "outside" / "work.txt", "outside\n")
        current = self.work / "current"
        current.symlink_to(outside)
        self.mirror.mkdir()
        self.write(self.conf, f"{current}|{self.mirror}\n")
        stale = self.run_dir(30)

        result = self.prune()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertEqual(outside.read_text(), "outside\n")

    def case_insensitive(self) -> bool:
        # APFS by default folds case; a case-sensitive volume does not. Each
        # case test asserts whichever holds for the folder the tests run in.
        probe = self.work / "CaseProbe"
        probe.mkdir()
        try:
            return (self.work / "caseprobe").exists()
        finally:
            probe.rmdir()

    def test_a_case_alias_of_a_source_is_compared_by_identity(self) -> None:
        # Round 6: pwd -P keeps the case as typed, so root /Backups and
        # source /backups/2020-01-01T000000 differed as text, and the prune
        # deleted the live source as an old run.
        folded = self.case_insensitive()
        backups = self.work / "backups"
        live = self.write(backups / "2020-01-01T000000" / "work.md", "live\n")
        data = self.work / "data"
        self.write(data / "work.md", "live\n")
        for label, src, root, said in (
            ("encloses", live.parent, self.work / "Backups", "encloses the source"),
            ("inside", data, self.work / "DATA" / "replaced", "is inside the source"),
            ("equal", data, self.work / "Data", "is the source"),
        ):
            with self.subTest(case=label, folded=folded):
                self.write(self.conf, f"{src}|{self.mirror}\n")

                result = self.prune(root=root)

                self.assertEqual(live.read_text(), "live\n")
                if folded:
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(said, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                shutil.rmtree(self.mirror, ignore_errors=True)

    def test_a_firmlinked_spelling_of_a_source_is_compared_by_identity(self) -> None:
        # /private/var is a firmlink into /System/Volumes/Data: two physical
        # spellings of one folder, and cd -P keeps whichever was typed. Where
        # the temp folder has no such twin, a linked parent stands in for it.
        data = self.work / "data"
        self.write(data / "work.md", "live\n")
        twin = Path("/System/Volumes/Data" + str(data))
        if not (twin.exists() and os.path.samefile(twin, data)):
            twin = self.work / "twin"
            twin.symlink_to(self.work, target_is_directory=True)
            twin = twin / "data"
        self.write(self.conf, f"{data}|{self.mirror}\n")
        for root, said in (
            (twin / "replaced", "is inside the source"),
            (twin, "is the source"),
            (twin.parent, "encloses the source"),
        ):
            with self.subTest(root=str(root)):
                result = self.prune(root=root)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(said, result.stderr)
                self.assertFalse(self.mirror.exists(), result.stdout)

    def test_a_root_that_does_not_exist_yet_is_judged_by_its_existing_part(self) -> None:
        # Under a source, however deep the missing part runs. The last case
        # has a missing part on both sides, spelled in different case: it is
        # refused whether or not the volume folds case, erring toward refusal.
        data = self.work / "data"
        self.write(data / "work.md", "live\n")
        for src, root in (
            (data, data / "new" / "deeper" / "replaced"),
            (data, self.work / "DATA" / "new" / "replaced")
            if self.case_insensitive()
            else (data, data / "New" / "replaced"),
            (data / "NotYet", data / "notyet" / "replaced"),
        ):
            with self.subTest(src=str(src), root=str(root)):
                self.write(self.conf, f"{src}|{self.mirror}\n")

                result = self.prune(root=root)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("is inside the source", result.stderr)
                self.assertFalse(root.exists())

    def test_an_identity_that_cannot_be_read_stops_the_pass(self) -> None:
        # stat is a stub that fails: no identity, so no overlap can be ruled
        # out, and the pass must not go on as if none were found.
        stale = self.run_dir(30)
        stub = self.write(self.work / "stub" / "stat", "#!/bin/sh\nexit 1\n")
        stub.chmod(0o755)

        result = self.prune(path=f"{stub.parent}:{os.environ['PATH']}")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("resolves to /, or does not resolve", result.stderr)
        self.assertTrue(stale.exists())
        self.assertFalse(self.mirror.exists())

    def test_a_missing_sibling_of_a_missing_path_is_not_an_overlap(self) -> None:
        # The guard on the case above: a shared existing parent is not by
        # itself an overlap, or a first pass with a new destination and a new
        # root beside it could never run.
        stale = self.run_dir(30)
        self.write(self.conf, f"{self.source}|{self.work / 'fresh' / 'mirror'}\n")
        (self.work / "fresh").mkdir()

        result = self.prune(root=self.replaced)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())

    def test_the_same_missing_names_under_different_folders_do_not_overlap(self) -> None:
        # A missing part is compared by name only below the SAME existing
        # folder: p1/new and p2/new/replaced share a name, not a folder.
        for parent in ("p1", "p2"):
            (self.work / parent).mkdir()
        self.write(self.conf, f"{self.source}|{self.work / 'p1' / 'new'}\n")

        result = self.prune(root=self.work / "p2" / "new" / "replaced")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.work / "p1" / "new" / "work.md").read_text(), "work\n")

    def test_a_root_that_resolves_to_slash_is_refused(self) -> None:
        link = self.work / "to-root"
        link.symlink_to("/", target_is_directory=True)
        dotted = str(self.work.resolve()) + "/.." * (len(self.work.resolve().parts) - 1)
        for root in (str(link), dotted):
            with self.subTest(root=root):
                result = self.prune(root=root)

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("MIRROR_SYNC_BACKUP_ROOT resolves to /, or does not resolve", result.stderr)

    def test_the_keep_days_value_is_honoured(self) -> None:
        older, newer = self.run_dir(5), self.run_dir(1)

        self.assertEqual(self.prune(keep_days="3").returncode, 0)

        self.assertFalse(older.exists())
        self.assertTrue(newer.exists())

    def test_a_keep_days_value_with_leading_zeros_is_decimal(self) -> None:
        # Shell arithmetic reads 08 as bad octal and 010 as eight.
        for keep_days, pruned, kept in (("08", 9, 7), ("010", 11, 9), ("00", 1, None)):
            with self.subTest(keep_days=keep_days):
                old, recent = self.run_dir(pruned), kept and self.run_dir(kept)

                result = self.prune(keep_days=keep_days)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(old.exists())
                if recent:
                    self.assertTrue(recent.exists())

    def test_a_keep_days_value_that_is_not_a_number_fails_and_prunes_nothing(self) -> None:
        stale = self.run_dir(30)

        result = self.prune(keep_days="two weeks")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("MIRROR_SYNC_BACKUP_KEEP_DAYS", result.stderr)
        self.assertTrue(stale.exists())

    def test_plan_names_the_stale_run_and_deletes_nothing(self) -> None:
        stale = self.run_dir(30)

        result = self.prune(mode="plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"would prune replaced run: {stale}", result.stdout)
        self.assertTrue(stale.exists())

    def test_a_name_that_is_not_a_real_date_and_time_is_kept(self) -> None:
        # The shape alone lets impossible stamps through: month 99, 29 February
        # of a common year, hour 24. Such a name was not written by BACKUP_RUN.
        stale = self.run_dir(30)
        leap = self.run_dir(0, name="2020-02-29T235959")
        others = [
            self.run_dir(0, name=name)
            for name in (
                "2020-99-99T999999",
                "2020-13-01T000000",
                "2020-00-10T000000",
                "2020-04-31T000000",
                "2021-02-29T000000",
                "1900-02-29T000000",
                "2020-01-00T000000",
                "2020-01-01T240000",
                "2020-01-01T006000",
                "2020-01-01T000060",
            )
        ]

        result = self.prune()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertFalse(leap.exists(), "a real leap day is a run like any other")
        for other in others:
            self.assertTrue((other / "mirror" / "work.md").exists(), other)

    def test_a_bad_keep_days_value_stops_the_pass_before_any_pair_runs(self) -> None:
        # Checked before the pair loop, not at prune time: a value that cannot
        # prune must not first let the pass mirror under a root it cannot keep.
        stale = self.run_dir(30)
        for mode in ("sync", "plan"):
            with self.subTest(mode=mode):
                result = self.prune(mode=mode, keep_days="two weeks")

                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("MIRROR_SYNC_BACKUP_KEEP_DAYS", result.stderr)
                self.assertNotIn("===", result.stdout)
                self.assertFalse(self.mirror.exists())
                self.assertTrue(stale.exists())

    def fake_tools(self, flavour: str, tools: tuple[str, ...] = ("stat", "date")) -> tuple[str, Path]:
        """Put a GNU- or BSD-flavoured `stat` and `date` first on PATH.

        Both are Python fakes, so every platform runs both branches. Each
        call is logged, one line per call, to the returned file.
        """
        folder = self.work / f"fake-{flavour}"
        log = self.work / f"calls-{flavour}.log"
        for tool in tools:
            script = folder / tool
            self.write(script, FAKE_TOOL.format(python=sys.executable, flavour=flavour, tool=tool, log=log))
            script.chmod(0o755)
        return f"{folder}:{os.environ['PATH']}", log

    def test_each_stat_and_date_flavour_is_driven_with_its_own_flags(self) -> None:
        # GNU stat reads -f as "file system" and GNU date reads -r as a
        # reference FILE; BSD has no stat -c and no date -d. The pass must
        # probe which it has and never hand one the other's flags. The cwd
        # holds a file named like the stat format, which GNU stat -f would
        # happily read, and one named like an epoch, which GNU date -r would.
        cwd = self.work / "cwd"
        self.write(cwd / "%d:%i", "not a format\n")
        flags = {"gnu": {"stat": "-c", "date": "-d"}, "bsd": {"stat": "-f", "date": "-r"}}
        probes = {"stat": ["stat", "-c", "%d:%i", "--", "/"], "date": ["date", "-d", "@0", "+%s"]}
        for flavour, wrong in (("gnu", {"stat": "-f", "date": "-r"}), ("bsd", {"stat": "-c", "date": "-d"})):
            with self.subTest(flavour=flavour):
                stale, recent = self.run_dir(30), self.run_dir(10)
                path, log = self.fake_tools(flavour)

                result = self.prune(path=path, cwd=cwd)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(stale.exists())
                self.assertTrue(recent.exists())
                calls = [line.split() for line in log.read_text().splitlines()]
                for tool in ("stat", "date"):
                    used = [call for call in calls if call[0] == tool]
                    self.assertTrue(any(flags[flavour][tool] in call for call in used), used)
                    # The other flavour's flag appears at most once: in the
                    # probe, on a fixed input, which fails here.
                    wrong_calls = [call for call in used if wrong[tool] in call]
                    self.assertIn(wrong_calls, ([], [probes[tool]]), used)
                shutil.rmtree(self.replaced)
                shutil.rmtree(self.mirror)

    def test_a_gnu_date_is_never_asked_for_a_reference_file(self) -> None:
        # GNU date alone, with the system stat: `date -r EPOCH` would read a
        # file of that name in the cwd as the reference time, so the cutoff
        # must come from `date -d @EPOCH` and -r must never be passed.
        stale, recent = self.run_dir(30), self.run_dir(10)
        path, log = self.fake_tools("gnu", tools=("date",))

        result = self.prune(path=path)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(stale.exists())
        self.assertTrue(recent.exists())
        calls = [line.split() for line in log.read_text().splitlines()]
        self.assertEqual([call for call in calls if "-r" in call], [])
        self.assertTrue(any(call[1:2] == ["-d"] and call[2] != "@0" for call in calls), calls)

    def test_no_usable_date_fails_the_prune_and_deletes_nothing(self) -> None:
        # Neither flavour's epoch flag works: no cutoff, so nothing is judged
        # old; the pass says so rather than pruning against a guess.
        stale = self.run_dir(30)
        path, _log = self.fake_tools("none")

        result = self.prune(path=path)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("not pruning", result.stderr)
        self.assertTrue(stale.exists())


class SnapshotPublish(Fixture):
    """A snapshot root and a NAS folder for `sd-backup-publish.sh`."""

    MODE: str
    NAME = f"{datetime.datetime.now(datetime.UTC):%Y-%m-%d}.1"
    HERE, OTHER = "a" * 32, "b" * 32

    def setUp(self) -> None:
        super().setUp()
        self.root, self.nas = self.work / "local root", self.work / "the nas"
        self.nas.mkdir()
        self.marks = self.nas / ".whole"

    def snapshot(self, folder: Path, run: str, body: str) -> Path:
        self.write(folder / "sd.db", body)
        self.manifest(folder, run, "sd.db")
        return folder

    def manifest(self, folder: Path, run: str, stored: str, **fields: object) -> None:
        digest = hashlib.sha256((folder / stored).read_bytes()).hexdigest()
        self.write(folder / "backup-manifest.json", json.dumps(
            {"format": "sd-db-backup", "counts": {"state": 1}, "run_id": run, "version": 1, "database": "sd.db",
             "entries": {stored: digest}, **fields}) + "\n")

    def compressed(self, folder: Path, run: str) -> Path:
        """`folder` as the pack leaves a snapshot it compressed, its database "this run"."""
        from compression import zstd

        folder.mkdir(parents=True, exist_ok=True)
        packed = zstd.compress(b"this run")
        (folder / "sd.db.zst").write_bytes(packed)
        self.manifest(folder, run, "sd.db.zst", compressed="zstd", packed_size=len(packed),
                      raw_sha256=hashlib.sha256(b"this run").hexdigest())
        (folder / "sd.db").unlink(missing_ok=True)
        return folder

    def publish(self, **extra: str) -> subprocess.CompletedProcess:
        environment = {k: v for k, v in os.environ.items() if k not in SET_BY_CASE}
        return subprocess.run(
            ["/bin/sh", str(FOLDER / "sd-backup-publish.sh"), self.MODE,
             str(self.root), str(self.nas)],
            capture_output=True, text=True, env={**environment, **extra},
        )

    def files(self, folder: Path) -> list[str]:
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))

    @staticmethod
    def twice(first: str, last: str, key: str = "run_id") -> str:
        """A manifest that names its run twice; a JSON reader keeps the last."""
        return f'{{"run_id": "{first}", "counts": {{}}, "{key}": "{last}"}}\n'

    def assert_collision(self, result: subprocess.CompletedProcess, held: Path) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{held} holds run {self.OTHER}, not {self.HERE}", result.stderr)
        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assertIn(self.OTHER, (held / "backup-manifest.json").read_text())


class HourlyPublish(SnapshotPublish):
    """`sd-backup-publish.sh hourly` skips a NAS copy only for the run it holds.

    REGRESSION (sd:16743): a marker under the same dated name was proof
    enough, so a folder of another run passed for this one's copy.
    """

    MODE = "hourly"

    def marked(self) -> list[str]:
        return sorted(p.name for p in self.marks.iterdir())

    def test_a_new_snapshot_is_marked_with_its_run_and_then_skipped(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")

        first = self.publish()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual((self.nas / self.NAME / "sd.db").read_text(), "this run")
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.HERE}"])

        # The marker alone answers the next hour: no copy is read or synced.
        (self.nas / self.NAME / "backup-manifest.json").unlink()
        second = self.publish()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertFalse((self.nas / self.NAME / "backup-manifest.json").exists())

    def test_a_legacy_marker_over_another_run_fails_and_keeps_both(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")
        self.write(self.marks / self.NAME, "")

        self.assert_collision(self.publish(), held)
        self.assertEqual(self.marked(), [self.NAME])
        # It is not silent the next hour either.
        self.assert_collision(self.publish(), held)

    def test_a_marker_of_another_run_fails_and_keeps_both(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")
        self.write(self.marks / f"{self.NAME}@{self.OTHER}", "")

        self.assert_collision(self.publish(), held)
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.OTHER}"])

    def test_an_unmarked_copy_of_another_run_is_not_overwritten(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")

        self.assert_collision(self.publish(), held)
        self.assertEqual(self.marked(), [])

    def test_a_stage_of_another_run_is_not_mixed_into(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / ".incoming" / self.NAME, self.OTHER,
                             "the older good copy")

        self.assert_collision(self.publish(), held)
        self.assertFalse((self.nas / self.NAME).exists())

    def test_a_collision_does_not_hold_back_the_other_snapshots(self) -> None:
        older = self.NAME
        newest = self.NAME[:-1] + "2"
        self.snapshot(self.root / newest, self.HERE, "this run")
        self.snapshot(self.root / older, "c" * 32, "an older run")
        held = self.snapshot(self.nas / newest, self.OTHER, "the older good copy")

        self.assert_collision(self.publish(), held)
        self.assertEqual((self.nas / older / "sd.db").read_text(), "an older run")
        self.assertEqual(self.marked(), [f"{older}@{'c' * 32}"])

    def test_a_legacy_marker_over_the_same_run_is_renewed_without_a_copy(self) -> None:
        # The local snapshot was compressed since: a sync would put
        # sd.db.zst beside the copy's sd.db.
        source = self.snapshot(self.root / self.NAME, self.HERE, "this run")
        (source / "sd.db").rename(source / "sd.db.zst")
        self.snapshot(self.nas / self.NAME, self.HERE, "this run")
        self.write(self.marks / self.NAME, "")

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.HERE}"])
        self.assertFalse((self.nas / self.NAME / "sd.db.zst").exists())

    def test_an_unmarked_copy_of_the_same_run_is_completed_and_marked(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        self.snapshot(self.nas / self.NAME, self.HERE, "this run")
        (self.nas / self.NAME / "sd.db").unlink()

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.nas / self.NAME / "sd.db").read_text(), "this run")
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.HERE}"])

    def test_a_copy_stopped_before_its_manifest_is_completed(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        (self.nas / self.NAME).mkdir()

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.nas / self.NAME / "sd.db").read_text(), "this run")

    def test_a_marked_copy_that_lost_its_manifest_is_not_overwritten(self) -> None:
        # The marker proves a whole copy; no manifest says which run's.
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        for marker in (self.NAME, f"{self.NAME}@{self.OTHER}"):
            with self.subTest(marker=marker):
                shutil.rmtree(self.nas)
                held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")
                (held / "backup-manifest.json").unlink()
                self.write(self.marks / marker, "")

                result = self.publish()

                self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)
                self.assertEqual([p.name for p in held.iterdir()], ["sd.db"])
                self.assertEqual(self.marked(), [marker])

    def test_a_gone_marker_does_not_hold_back_a_new_copy(self) -> None:
        # The copy went, so its marker says nothing of the empty new stage.
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        self.write(self.marks / f"{self.NAME}@{self.OTHER}", "")

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.nas / self.NAME / "sd.db").read_text(), "this run")
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.HERE}"])

    def test_a_manifest_with_no_run_id_is_reported_on_either_side(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, "not a run id", "the older good copy")
        self.write(self.marks / self.NAME, "")
        result = self.publish()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)

        self.snapshot(self.root / self.NAME, "", "this run")
        result = self.publish()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{self.root / self.NAME} has no run id in its manifest", result.stderr)
        self.assertEqual((held / "sd.db").read_text(), "the older good copy")

    def test_a_nested_run_id_proves_no_match(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")
        self.write(held / "backup-manifest.json",
                   json.dumps({"run_id": self.OTHER, "store": {"run_id": self.HERE}}))

        self.assert_collision(self.publish(), held)

    def test_a_run_id_named_twice_proves_no_match(self) -> None:
        # REGRESSION (sd:16820 review): the last of two keys read as the run.
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")
        self.write(held / "backup-manifest.json", self.twice(self.OTHER, self.HERE))

        result = self.publish()

        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)

    def test_a_local_run_id_named_twice_is_not_copied(self) -> None:
        source = self.snapshot(self.root / self.NAME, self.HERE, "this run")
        self.write(source / "backup-manifest.json", self.twice(self.HERE, self.OTHER))
        held = self.snapshot(self.nas / self.NAME, self.OTHER, "the older good copy")

        result = self.publish()

        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{source} has no run id in its manifest", result.stderr)

    def test_a_marker_whose_copy_is_gone_proves_nothing(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        stage = self.nas / ".incoming" / self.NAME
        for marker in (self.NAME, f"{self.NAME}@{self.HERE}"):
            with self.subTest(marker=marker):
                shutil.rmtree(self.nas)
                self.write(self.marks / marker, "")
                # A stopped stage of this run, its database not there yet.
                (self.snapshot(stage, self.HERE, "this run") / "sd.db").unlink()

                result = self.publish()

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.nas / self.NAME / "sd.db").read_text(), "this run")

    def test_markers_of_both_kinds_go_with_their_pruned_snapshot(self) -> None:
        for name in ("2026-01-01.1", f"2026-01-01.2@{self.OTHER}", "notes@home"):
            self.write(self.marks / name, "")

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.marked(), ["notes@home"])

    def assert_compressed_copy(self, result: subprocess.CompletedProcess) -> None:
        held = self.nas / self.NAME
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db.zst"])
        self.assertEqual(json.loads((held / "backup-manifest.json").read_text())["compressed"], "zstd")
        self.assertEqual(self.marked(), [f"{self.NAME}@{self.HERE}"])

    def assert_raw_copy_kept(self, held: Path) -> None:
        self.assertEqual((held / "sd.db").read_text(), "this run")
        self.assertNotIn("compressed", json.loads((held / "backup-manifest.json").read_text()))
        self.assertEqual(self.marked(), [])

    def unmarked_copies(self):
        """Each place a stopped run leaves an unmarked copy: its name, and its stage."""
        for place in (self.NAME, f".incoming/{self.NAME}"):
            shutil.rmtree(self.nas)
            self.nas.mkdir()
            yield self.nas / place

    def test_a_raw_copy_of_a_snapshot_compressed_since_becomes_the_compressed_one(self) -> None:
        # REGRESSION (sd:16821): the retry put sd.db.zst beside sd.db and
        # marked the mix whole; no prune takes a copy its manifest does not list.
        self.compressed(self.root / self.NAME, self.HERE)
        for held in self.unmarked_copies():
            self.snapshot(held, self.HERE, "this run")

            self.assert_compressed_copy(self.publish())

    def test_a_mixed_copy_is_settled_and_then_marked(self) -> None:
        # What a stop before the raw file goes leaves, and what the retry
        # before sd:16821 left, which a name-only marker may call whole.
        self.compressed(self.root / self.NAME, self.HERE)
        for marker in (None, self.NAME):
            for held in self.unmarked_copies():
                self.compressed(held, self.HERE)
                self.write(held / "sd.db", "this run")
                if marker and held.parent == self.nas:
                    self.write(self.marks / marker, "")

                self.assert_compressed_copy(self.publish())

    def test_a_stopped_retry_keeps_the_raw_copy_usable(self) -> None:
        self.compressed(self.root / self.NAME, self.HERE)
        stub = self.work / "stop"
        self.write(stub / "rsync", f"#!/bin/sh\n{shutil.which('rsync')} \"$@\"\necho stopped >&2\nexit 20\n")
        (stub / "rsync").chmod(0o755)
        for held in self.unmarked_copies():
            self.snapshot(held, self.HERE, "this run")

            result = self.publish(PATH=f"{stub}:{os.environ['PATH']}")

            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assert_raw_copy_kept(held)
            self.assert_compressed_copy(self.publish())

    def both_forms(self):
        """Each form the local snapshot may have: how to make one, and its database file."""
        yield self.compressed, "sd.db.zst"
        yield (lambda folder, run: self.snapshot(folder, run, "this run")), "sd.db"

    def local(self, make) -> Path:
        shutil.rmtree(self.root, ignore_errors=True)
        return make(self.root / self.NAME, self.HERE)

    def assert_unmarked(self, result: subprocess.CompletedProcess, folder: Path, why: str) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{folder} does not match its manifest ({why})", result.stderr)
        self.assertEqual([name for name in self.marked() if "@" in name], [])

    def test_a_damaged_local_database_never_replaces_the_nas_copy(self) -> None:
        for make, stored in self.both_forms():
            for held in self.unmarked_copies():
                with self.subTest(stored, held=held):
                    source = self.local(make)
                    self.write(source / stored, "rotted")
                    self.snapshot(held, self.HERE, "this run")

                    self.assert_unmarked(self.publish(), source, f"damaged {stored}")
                    self.assert_raw_copy_kept(held)

    def test_a_damaged_nas_database_is_never_marked(self) -> None:
        # REGRESSION (sd:16821 review): names agreed, so the copy was marked;
        # only a copy that held both forms had its database hashed.
        for make, stored in self.both_forms():
            for marker in (None, self.NAME):
                for held in self.unmarked_copies():
                    if marker and held.parent != self.nas:
                        continue
                    with self.subTest(stored, marker=marker, held=held):
                        source = self.local(make)
                        shutil.copytree(source, held)
                        # Other bytes under the same size and time, which
                        # rsync's quick check passes over.
                        was = (source / stored).stat()
                        (held / stored).write_bytes(b"x" * was.st_size)
                        os.utime(held / stored, ns=(was.st_atime_ns, was.st_mtime_ns))
                        if marker:
                            self.write(self.marks / marker, "")

                        self.assert_unmarked(self.publish(), held, f"another {stored}")

    def with_companion(self, folder: Path) -> Path:
        """`folder` with a companion file and its folder, both in the manifest."""
        manifest = folder / "backup-manifest.json"
        value = json.loads(manifest.read_text())
        self.write(folder / "config" / "commands.yaml", "good")
        value["entries"] |= {"config": None, "config/commands.yaml": hashlib.sha256(b"good").hexdigest()}
        self.write(manifest, json.dumps(value) + "\n")
        return folder

    def test_a_damaged_local_companion_never_replaces_the_nas_copy(self) -> None:
        # REGRESSION (sd:16821 lane review): only the database was hashed, so
        # a damaged companion replaced the good one and the copy was marked.
        for make, _ in self.both_forms():
            for marker in (None, self.NAME):
                for held in self.unmarked_copies():
                    with self.subTest(make=make, marker=marker, held=held):
                        source = self.with_companion(self.local(make))
                        shutil.copytree(source, held)
                        self.write(held / "sd.db", "this run")
                        self.write(source / "config" / "commands.yaml", "rotted")
                        if marker and held.parent == self.nas:
                            (held / "config" / "commands.yaml").unlink()
                            self.write(self.marks / marker, "")
                        before = {n: (held / n).read_bytes() for n in self.files(held) if (held / n).is_file()}

                        self.assert_unmarked(self.publish(), source, "damaged config/commands.yaml")
                        self.assertEqual({n: (held / n).read_bytes() for n in before}, before)

    def test_a_damaged_nas_companion_is_never_marked(self) -> None:
        for make, _ in self.both_forms():
            for marker in (None, self.NAME):
                for held in self.unmarked_copies():
                    if marker and held.parent != self.nas:
                        continue
                    with self.subTest(make=make, marker=marker, held=held):
                        source = self.with_companion(self.local(make))
                        shutil.copytree(source, held)
                        good, bad = (f / "config" / "commands.yaml" for f in (source, held))
                        bad.write_text("evil")
                        os.utime(bad, ns=(good.stat().st_atime_ns, good.stat().st_mtime_ns))
                        if marker:
                            self.write(self.marks / marker, "")

                        self.assert_unmarked(self.publish(), held, "another config/commands.yaml")

    def test_a_nas_file_with_other_bytes_is_not_overwritten(self) -> None:
        # REGRESSION (sd:16821 review, three times): the copy held this run's
        # manifest and someone else's file, which the local one replaced.
        def packed(held: Path) -> Path:
            self.write(held / "sd.db.zst", "the older good copy")
            return held / "sd.db.zst"

        def packed_alone(held: Path) -> Path:
            (held / "sd.db").unlink()
            return packed(held)

        def packed_and_named(held: Path) -> Path:
            shutil.copy(self.root / self.NAME / "backup-manifest.json", held)
            return packed(held)

        def companion(held: Path) -> Path:
            self.write(held / "config" / "commands.yaml", "someone's own")
            return held / "config" / "commands.yaml"

        def in_a_folders_place(held: Path) -> Path:
            self.write(held / "config", "someone's own")
            return held / "config"

        for plant in (packed, packed_alone, packed_and_named, companion, in_a_folders_place):
            for marker in (None, self.NAME):
                for held in self.unmarked_copies():
                    with self.subTest(plant.__name__, marker=marker, held=held):
                        self.with_companion(self.local(self.compressed))
                        self.snapshot(held, self.HERE, "this run")
                        theirs = plant(held)
                        before = theirs.read_bytes()
                        manifest = (held / "backup-manifest.json").read_bytes()
                        if marker and held.parent == self.nas:
                            self.write(self.marks / marker, "")

                        result = self.publish()

                        self.assertTrue(theirs.is_file() and theirs.read_bytes() == before, result.stderr)
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn(f"{held} does not match its manifest", result.stderr)
                        self.assertEqual((held / "backup-manifest.json").read_bytes(), manifest)
                        self.assertEqual([name for name in self.marked() if "@" in name], [])

    def test_a_manifest_that_says_something_else_never_replaces_the_nas_one(self) -> None:
        # REGRESSION (sd:16821 review): a local manifest whose files all hash
        # but whose row counts were damaged replaced the good one, and the raw
        # database it vouched for went. No restore check takes such a copy.
        self.compressed(self.root / self.NAME, self.HERE)
        source = self.root / self.NAME / "backup-manifest.json"
        good = json.loads(source.read_text())
        for damage in ({"counts": {"state": 2}}, {"checkpoint": False}):
            self.write(source, json.dumps({**good, **damage}))
            for marker in (None, self.NAME):
                for held in self.unmarked_copies():
                    with self.subTest(damage, marker=marker, held=held):
                        self.snapshot(held, self.HERE, "this run")
                        if marker and held.parent == self.nas:
                            self.write(self.marks / marker, "")
                        before = (held / "backup-manifest.json").read_bytes()
                        # A name-only marker over a copy that proves itself needs no sync.
                        if (self.marks / self.NAME).exists():
                            self.assertEqual(self.publish().returncode, 0)
                        else:
                            self.assert_unmarked(self.publish(), held, "another backup-manifest.json")
                        self.assertEqual((held / "backup-manifest.json").read_bytes(), before)
                        self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db"])

    def test_a_copy_no_restore_takes_is_never_marked(self) -> None:
        # REGRESSION (sd:16821 lane review): with no other manifest to compare
        # with, or under a name-only marker, a damaged field went unread.
        for damage in ({"counts": None}, {"counts": {}}, {"counts": {"state": True}}, {"version": 2}, {"format": None},
                       {"compressed": "gzip"}, {"packed_size": 1}, {"packed_size": None},
                       {"raw_sha256": "0" * 64}, {"raw_sha256": None}):
            for marker in (None, self.NAME):
                with self.subTest(damage, marker=marker):
                    shutil.rmtree(self.nas)
                    self.nas.mkdir()
                    source = self.local(self.compressed)
                    good = json.loads((source / "backup-manifest.json").read_text())
                    self.write(source / "backup-manifest.json", json.dumps({**good, **damage}))
                    if marker:
                        shutil.copytree(source, self.nas / self.NAME)
                        self.write(self.marks / marker, "")

                    self.assertEqual(self.publish().returncode, 1)
                    self.assertEqual([name for name in self.marked() if "@" in name], [])

    def test_an_entry_that_is_an_object_never_replaces_the_nas_manifest(self) -> None:
        # REGRESSION (sd:16821 review): one that named a key twice was read as
        # null, a folder's entry, so the raw database beside it was deleted.
        source = self.with_companion(self.local(self.compressed))
        good = (source / "backup-manifest.json").read_text()
        self.assertIn('"config": null', good)
        for entry in ('{"x": 1, "x": 2}', '{"x": 1}', '[]'):
            self.write(source / "backup-manifest.json", good.replace('"config": null', f'"config": {entry}'))
            for held in self.unmarked_copies():
                with self.subTest(entry, held=held):
                    self.with_companion(self.snapshot(held, self.HERE, "this run"))

                    self.assertEqual(self.publish().returncode, 1)
                    self.assert_raw_copy_kept(held)
                    self.assertEqual(self.marked(), [])

    def test_a_check_that_fails_to_run_overwrites_nothing(self) -> None:
        # REGRESSION (sd:16821 lane review): a checksum command that ended
        # with an error and no word about a file passed for a good check.
        stub = self.work / "broken"
        self.write(stub / "shasum", '#!/bin/sh\ncase "$(pwd -P)" in *"the nas"*) exit 2 ;; esac\n'
                                    f'exec {shutil.which("shasum")} "$@"\n')
        (stub / "shasum").chmod(0o755)
        self.with_companion(self.local(self.compressed))
        for marker in (None, self.NAME):
            for held in self.unmarked_copies():
                with self.subTest(marker=marker, held=held):
                    self.with_companion(self.compressed(held, self.HERE))
                    self.write(held / "sd.db", "this run")
                    self.write(held / "config" / "commands.yaml", "someone's own")
                    if marker and held.parent == self.nas:
                        self.write(self.marks / marker, "")

                    result = self.publish(PATH=f"{stub}:{os.environ['PATH']}")

                    self.assertEqual((held / "config" / "commands.yaml").read_text(), "someone's own")
                    self.assertEqual((held / "sd.db").read_text(), "this run")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual([name for name in self.marked() if "@" in name], [])

    def test_a_database_damaged_by_the_last_sync_keeps_the_raw_copy(self) -> None:
        # REGRESSION (sd:16821 lane review): the compressed database was
        # proven before the sync that copies the manifest, not after it.
        self.compressed(self.root / self.NAME, self.HERE)
        stub = self.work / "late"
        self.write(stub / "rsync", f"#!/bin/sh\n{shutil.which('rsync')} \"$@\" || exit\n"
                                   'for d in "$NAS"/2* "$NAS"/.incoming/2*; do\n'
                                   '  ! grep -qs compressed "$d/backup-manifest.json" || echo "$ROT" > "$d/$WHAT"; done\n')
        (stub / "rsync").chmod(0o755)
        for what in ("sd.db.zst", "backup-manifest.json"):
            for held in self.unmarked_copies():
                with self.subTest(what, held=held):
                    self.snapshot(held, self.HERE, "this run")

                    result = self.publish(PATH=f"{stub}:{os.environ['PATH']}", NAS=str(self.nas), WHAT=what,
                                          ROT="rotted compressed")

                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual((held / "sd.db").read_text(), "this run")
                    self.assertEqual(self.marked(), [])

    def test_a_link_in_place_of_a_file_never_stands_in_for_it(self) -> None:
        # REGRESSION (sd:16821 review): the hash followed a link out of the
        # snapshot, so the link was copied and the NAS's own database deleted.
        outside = self.work / "outside"
        for make, stored in self.both_forms():
            for held in self.unmarked_copies():
                with self.subTest(stored, held=held):
                    source = self.local(make)
                    outside.write_bytes((source / stored).read_bytes())
                    (source / stored).unlink()
                    (source / stored).symlink_to(outside)
                    self.snapshot(held, self.HERE, "this run")

                    self.assert_unmarked(self.publish(), source, f"no plain file '{stored}'")
                    self.assert_raw_copy_kept(held)
                    self.assertFalse((held / stored).is_symlink())

    def test_a_file_in_place_of_a_folder_blocks_the_marker(self) -> None:
        for make, _ in self.both_forms():
            for held in self.unmarked_copies():
                with self.subTest(make=make, held=held):
                    source = self.with_companion(self.local(make))
                    shutil.rmtree(source / "config")
                    self.write(source / "config", "")
                    value = json.loads((source / "backup-manifest.json").read_text())
                    del value["entries"]["config/commands.yaml"]
                    self.write(source / "backup-manifest.json", json.dumps(value))

                    self.assert_unmarked(self.publish(), source, "extra 'config'")

    def test_a_manifest_with_bytes_after_its_end_names_no_run(self) -> None:
        # REGRESSION (sd:16821 lane review): all after a NUL was dropped, so a
        # malformed NAS manifest named this run and its files were replaced.
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        for tail in (b"\0", b"\0rest"):
            for held in self.unmarked_copies():
                with self.subTest(tail=tail, held=held):
                    self.snapshot(held, self.HERE, "the older good copy")
                    with (held / "backup-manifest.json").open("ab") as manifest:
                        manifest.write(tail)

                    result = self.publish()

                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)
                    self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                    self.assertEqual(self.marked(), [])

    def test_a_manifest_no_restore_check_can_decode_names_no_run(self) -> None:
        # REGRESSION (sd:16821 review): json reads bytes with a mark or in
        # UTF-16, a text reader does not, so such a manifest replaced a good one.
        source = self.compressed(self.root / self.NAME, self.HERE)
        good = (source / "backup-manifest.json").read_text()
        for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-32"):
            (source / "backup-manifest.json").write_bytes(good.encode(encoding))
            for held in self.unmarked_copies():
                with self.subTest(encoding, held=held):
                    self.snapshot(held, self.HERE, "this run")

                    result = self.publish()

                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{source} has no run id in its manifest", result.stderr)
                    self.assert_raw_copy_kept(held)

    def test_a_compressed_database_damaged_on_its_way_keeps_the_raw_copy(self) -> None:
        self.compressed(self.root / self.NAME, self.HERE)
        stub = self.work / "damage"
        self.write(stub / "rsync", f"#!/bin/sh\n{shutil.which('rsync')} \"$@\" || exit\n"
                                   'for f in "$NAS"/*/sd.db.zst "$NAS"/.incoming/*/sd.db.zst; do\n'
                                   '  [ ! -f "$f" ] || echo rotted > "$f"; done\n')
        (stub / "rsync").chmod(0o755)
        for held in self.unmarked_copies():
            self.snapshot(held, self.HERE, "this run")

            result = self.publish(PATH=f"{stub}:{os.environ['PATH']}", NAS=str(self.nas))

            self.assert_unmarked(result, held, "damaged sd.db.zst")
            self.assert_raw_copy_kept(held)

    def test_files_with_no_manifest_are_kept_whatever_form_the_snapshot_has(self) -> None:
        # REGRESSION (sd:16821 review): they may be another run's only
        # database, and the compressed retry deleted it as its own raw form.
        for make, stored in self.both_forms():
            self.local(make)
            for held in self.unmarked_copies():
                with self.subTest(stored, held=held):
                    self.write(held / "sd.db", "the older good copy")

                    result = self.publish()

                    self.assertEqual(self.files(held), ["sd.db"])
                    self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)
                    self.assertEqual(self.marked(), [])

    def test_a_raw_database_that_is_not_this_runs_is_kept(self) -> None:
        # What the old retry left where the folder held another run's files.
        # Only the whole database is this run's raw form: not its first bytes.
        self.compressed(self.root / self.NAME, self.HERE)
        for body in ("the older good copy", "thi", ""):
            for held in self.unmarked_copies():
                with self.subTest(body=body, held=held):
                    self.compressed(held, self.HERE)
                    self.write(held / "sd.db", body)

                    result = self.publish()

                    self.assertIn("sd.db", self.files(held))
                    self.assertEqual((held / "sd.db").read_text(), body)
                    self.assert_unmarked(result, held, "twin sd.db")

    def test_a_file_named_like_a_partial_copy_is_kept(self) -> None:
        # REGRESSION (sd:16821 review, twice): a file named as rsync names a
        # partial one was deleted, then one whose bytes began the database,
        # as a backup of it does. Neither says whose file it is.
        cases = ((".sd.db.backup", "this run"), (".sd.db.aB3dE6gH9j", "thi"), (".sd.db.backup", ""),
                 (".backup-manifest.json.before", "the operator's own"))
        for make, stored in self.both_forms():
            self.local(make)
            for name, body in cases:
                for held in self.unmarked_copies():
                    with self.subTest(stored, name=name, body=body, held=held):
                        self.snapshot(held, self.HERE, "this run")
                        self.write(held / name, body)

                        result = self.publish()

                        self.assertIn(name, self.files(held) if held.exists() else [])
                        self.assertEqual((held / name).read_text(), body)
                        self.assert_unmarked(result, held, f"extra {name!r}")

    def test_a_file_the_manifest_does_not_name_is_kept_and_blocks_the_marker(self) -> None:
        self.snapshot(self.root / self.NAME, self.HERE, "this run")
        for held in self.unmarked_copies():
            self.write(self.snapshot(held, self.HERE, "this run") / "a note.txt", "mine")

            result = self.publish()

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(f"{held} does not match its manifest (extra 'a note.txt')", result.stderr)
            self.assertEqual((held / "a note.txt").read_text(), "mine")
            self.assertEqual(self.marked(), [])

    def test_a_local_snapshot_unlike_its_manifest_is_not_copied(self) -> None:
        source = self.root / self.NAME
        cases = {"twin sd.db": lambda: self.write(self.compressed(source, self.HERE) / "sd.db", "this run"),
                 "lacks 'sd.db'": lambda: (self.snapshot(source, self.HERE, "") / "sd.db").unlink(),
                 "no usable manifest": lambda: self.write(
                     source / "backup-manifest.json",
                     json.dumps({"run_id": self.HERE, "database": "../sd.db", "entries": {}}))}
        for why, damage in cases.items():
            with self.subTest(why):
                shutil.rmtree(self.root, ignore_errors=True)
                damage()
                held = self.snapshot(self.nas / self.NAME, self.HERE, "this run")

                result = self.publish()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{source} does not match its manifest ({why})", result.stderr)
                self.assert_raw_copy_kept(held)

    def test_a_real_snapshot_compressed_since_restores_from_its_copy(self) -> None:
        from sd_db import testing

        backup = importlib.import_module("sd_db.backup")
        state = self.work / "hub/.local/share/sd"
        state.mkdir(parents=True)
        testing.make_store(state / "sd.db")
        now = datetime.datetime.now(datetime.UTC)
        first = backup.run(home=self.work / "hub", destination=self.root, when=now)
        self.assertEqual(self.publish().returncode, 0)
        shutil.rmtree(self.marks)
        second = backup.run(home=self.work / "hub", destination=self.root, when=now)
        self.assertEqual(second.compressed, [first.directory])

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        held = self.nas / first.directory.name
        self.assertEqual(self.files(held), self.files(first.directory))
        verifier = _load_verifier()
        report = verifier.Report()
        verifier._prove_restore(held, report)
        self.assertEqual(report.failures, [], report.lines)
        # The prune's own check: it takes only a copy its manifest lists.
        later = now + datetime.timedelta(days=30)
        self.assertEqual(
            {path.name for path in backup.prune_older(self.nas, 7, now=later, moved=True, dry_run=True)},
            {first.directory.name, second.directory.name})


class NightlyPublish(SnapshotPublish):
    """`sd-backup-publish.sh nightly` writes no NAS copy of another run.

    REGRESSION (sd:16820): it staged no name the NAS held, then the root
    copy replaced that name's manifest and database and exited 0.
    """

    MODE = "nightly"
    NEWEST, SUFFIXED, OLDER = "2026-01-03", "2026-01-02.10", "2026-01-02"
    NAMES = (NEWEST, SUFFIXED, OLDER)

    def setUp(self) -> None:
        super().setUp()
        for name in self.NAMES:
            self.snapshot(self.root / name, self.HERE, f"this run {name}")

    def assert_copied(self, *names: str) -> None:
        for name in names:
            self.assertEqual((self.nas / name / "sd.db").read_text(), f"this run {name}")
            self.assertIn(self.HERE, (self.nas / name / "backup-manifest.json").read_text())

    def test_a_name_held_by_another_run_is_kept_and_the_rest_copied(self) -> None:
        for name in self.NAMES:
            with self.subTest(name=name):
                shutil.rmtree(self.nas)
                held = self.snapshot(self.nas / name, self.OTHER, "the older good copy")

                self.assert_collision(self.publish(), held)
                self.assertEqual((self.root / name / "sd.db").read_text(), f"this run {name}")
                self.assert_copied(*(set(self.NAMES) - {name}))
                # It is not silent the next night either.
                self.assert_collision(self.publish(), held)

    def test_a_copy_that_names_no_run_is_kept(self) -> None:
        for name in self.NAMES:
            for manifest in (None, "{}\n", "", '{"run_id": "not a run id"}\n'):
                with self.subTest(name=name, manifest=manifest):
                    shutil.rmtree(self.nas)
                    held = self.nas / name
                    self.write(held / "sd.db", "the older good copy")
                    if manifest is not None:
                        self.write(held / "backup-manifest.json", manifest)

                    result = self.publish()

                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)
                    self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                    self.assertEqual((held / "backup-manifest.json").exists(), manifest is not None)
                    self.assert_copied(*(set(self.NAMES) - {name}))

    def test_a_local_manifest_with_no_run_replaces_nothing(self) -> None:
        self.snapshot(self.root / self.OLDER, "", "this run")
        held = self.snapshot(self.nas / self.OLDER, self.OTHER, "the older good copy")

        result = self.publish()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{held} holds run {self.OTHER}, not unknown", result.stderr)
        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assert_copied(self.NEWEST, self.SUFFIXED)

    def test_a_copy_of_the_same_run_is_refreshed(self) -> None:
        for name in self.NAMES:
            # A stopped copy: the manifest arrived, the database did not.
            (self.snapshot(self.nas / name, self.HERE, "") / "sd.db").unlink()

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_copied(*self.NAMES)

    def test_a_copy_stopped_before_its_first_file_is_completed(self) -> None:
        for name in self.NAMES:
            (self.nas / name / "runner-journal").mkdir(parents=True)

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_copied(*self.NAMES)

    def test_a_local_folder_with_no_manifest_replaces_nothing(self) -> None:
        # No snapshot: promote holds a name as an empty folder. No conflict.
        (self.root / self.OLDER / "backup-manifest.json").unlink()
        held = self.snapshot(self.nas / self.OLDER, self.OTHER, "the older good copy")

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assert_copied(self.NEWEST, self.SUFFIXED)

    def test_a_stage_of_another_run_is_not_mixed_into(self) -> None:
        held = self.snapshot(self.nas / ".incoming" / self.NEWEST, self.OTHER,
                             "the older good copy")
        owner = self.write(self.nas / ".incoming" / f"{self.NEWEST}.owner", "/elsewhere")

        self.assert_collision(self.publish(), held)
        self.assertEqual(owner.read_text(), "/elsewhere")
        self.assertFalse((self.nas / self.NEWEST).exists())
        self.assert_copied(self.SUFFIXED, self.OLDER)

    def test_an_own_stage_of_another_run_is_kept_by_every_later_night(self) -> None:
        # The cleanup deleted it in the run that reported both copies kept.
        stage = self.snapshot(self.nas / ".incoming" / self.NEWEST, self.OTHER,
                              "the older good copy")
        self.write(self.nas / ".incoming" / f"{self.NEWEST}.owner", str(self.root))

        self.assert_collision(self.publish(), stage)
        self.assert_collision(self.publish(), stage)
        self.assertFalse((self.nas / self.NEWEST).exists())

        # A later night stages another name, and its cleanup runs to the end.
        later = "2026-01-04"
        self.snapshot(self.root / later, self.HERE, f"this run {later}")
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((stage / "sd.db").read_text(), "the older good copy")
        self.assert_copied(later, *self.NAMES)

    def test_an_owner_file_that_cannot_be_read_stops_before_the_cleanup(self) -> None:
        stage = self.snapshot(self.nas / ".incoming" / self.NEWEST, self.OTHER,
                              "the older good copy")
        owner = self.write(self.nas / ".incoming" / f"{self.NEWEST}.owner", str(self.root))
        owner.chmod(0)

        result = self.publish()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((stage / "sd.db").read_text(), "the older good copy")

    def test_a_nested_run_id_proves_no_match(self) -> None:
        nested = {"run_id": self.HERE}
        for manifest, run in (({"run_id": self.OTHER, "store": nested}, self.OTHER),
                              ({"store": nested}, "unknown"), ([nested], "unknown")):
            for folder in (self.nas, self.nas / ".incoming"):
                with self.subTest(manifest=manifest, folder=folder.name):
                    shutil.rmtree(self.nas)
                    held = self.snapshot(folder / self.NEWEST, self.OTHER, "the older good copy")
                    self.write(held / "backup-manifest.json", json.dumps(manifest))

                    result = self.publish()

                    self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} holds run {run}, not {self.HERE}", result.stderr)
                    self.assert_copied(self.SUFFIXED, self.OLDER)

    def test_a_local_nested_run_id_proves_no_match(self) -> None:
        held = self.snapshot(self.nas / self.OLDER, self.OTHER, "the older good copy")
        self.write(self.root / self.OLDER / "backup-manifest.json",
                   json.dumps({"run_id": self.HERE, "store": {"run_id": self.OTHER}}))

        self.assert_collision(self.publish(), held)

    def test_a_run_id_named_twice_proves_no_match(self) -> None:
        # REGRESSION (sd:16820 review): the last of two keys read as the run.
        for text in (self.twice(self.OTHER, self.HERE), self.twice(self.HERE, self.HERE),
                     self.twice(self.OTHER, self.HERE, key="run\\u005fid")):
            for folder in (self.nas, self.nas / ".incoming"):
                with self.subTest(text=text, folder=folder.name):
                    shutil.rmtree(self.nas)
                    held = self.snapshot(folder / self.NEWEST, self.OTHER, "the older good copy")
                    self.write(held / "backup-manifest.json", text)

                    result = self.publish()

                    self.assertEqual((held / "sd.db").read_text(), "the older good copy")
                    self.assertEqual(held.joinpath("backup-manifest.json").read_text(), text)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} holds run unknown, not {self.HERE}", result.stderr)
                    self.assert_copied(self.SUFFIXED, self.OLDER)

    def test_a_local_run_id_named_twice_proves_no_match(self) -> None:
        held = self.snapshot(self.nas / self.OLDER, self.OTHER, "the older good copy")
        self.write(self.root / self.OLDER / "backup-manifest.json",
                   self.twice(self.HERE, self.OTHER))

        result = self.publish()

        self.assertEqual((held / "sd.db").read_text(), "the older good copy")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{held} holds run {self.OTHER}, not unknown", result.stderr)
        self.assert_copied(self.NEWEST, self.SUFFIXED)

    def test_two_manifests_with_no_run_prove_no_match(self) -> None:
        for folder in (self.root, self.nas):
            self.snapshot(folder / self.OLDER, "", f"in {folder.name}")

        result = self.publish()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual((self.nas / self.OLDER / "sd.db").read_text(), "in the nas")

    def stub(self, tool: str, body: str) -> str:
        """A PATH whose `tool` runs `body` first, then the real one."""
        path = self.write(self.work / "bin" / tool,
                          f'#!/bin/sh\n{body}\nexec {shutil.which(tool)} "$@"\n')
        path.chmod(0o755)
        return f"{path.parent}:{os.environ['PATH']}"

    def test_a_name_taken_while_the_stage_copied_is_kept(self) -> None:
        other = self.snapshot(self.work / "other", self.OTHER, "the older good copy")
        held = self.nas / self.NEWEST
        # The other run lands just before the copy into the stage starts.
        path = self.stub("rsync", f'[ -e "{held}" ] || cp -R "{other}" "{held}"')

        self.assert_collision(self.publish(PATH=path), held)
        self.assertEqual(sorted(p.name for p in held.iterdir()), ["backup-manifest.json", "sd.db"])
        self.assert_copied(self.SUFFIXED, self.OLDER)

    def test_a_conflict_is_not_hidden_by_a_share_that_stops_answering(self) -> None:
        # 75 is the share-down skip, which the job passes.
        held = self.snapshot(self.nas / self.NEWEST, self.OTHER, "the older good copy")
        path = self.stub("rsync", 'echo "rsync(1): error: poll: timeout" >&2; exit 1')

        self.assert_collision(self.publish(PATH=path), held)

    def test_a_manifest_the_share_cannot_read_stops_the_copy(self) -> None:
        held = self.snapshot(self.nas / self.OLDER, self.OTHER, "the older good copy")
        (held / "backup-manifest.json").chmod(0)
        self.addCleanup((held / "backup-manifest.json").chmod, 0o644)

        result = self.publish()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((held / "sd.db").read_text(), "the older good copy")

    # A name the local root no longer has: its snapshot went with its age.
    PRUNED = "2025-12-01"
    SETTLED = ["backup-manifest.json", "sd.db.zst"]

    def mixed(self, name: str, raw: str = "this run", run: str = SnapshotPublish.HERE) -> Path:
        """The NAS copy `name` as the nightly copy before sd:16890 left it: both forms, a compressed manifest."""
        held = self.compressed(self.nas / name, run)
        self.write(held / "sd.db", raw)
        return held

    def compressed_here(self, *names: str) -> None:
        for name in names:
            self.compressed(self.root / name, self.HERE)

    def test_a_mixed_copy_keeps_only_the_form_its_manifest_names(self) -> None:
        # REGRESSION (sd:16890): the root copy put sd.db.zst beside sd.db,
        # and nothing removed the raw file.
        self.compressed_here(self.SUFFIXED, self.OLDER)
        copies = [self.mixed(name) for name in (self.SUFFIXED, self.OLDER, self.PRUNED)]

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for held in copies:
            self.assertEqual(self.files(held), self.SETTLED)
        self.assert_copied(self.NEWEST)

    def test_a_copy_of_a_snapshot_compressed_since_takes_its_form(self) -> None:
        self.assertEqual(self.publish().returncode, 0)
        for name in (self.SUFFIXED, self.OLDER):
            self.write(self.root / name / "sd.db", "this run")
            self.snapshot(self.nas / name, self.HERE, "this run")
        self.compressed_here(self.SUFFIXED, self.OLDER)
        self.write(self.root / self.OLDER / "runner-journal" / f"{'c' * 32}.lock", "")
        for folder in (self.root, self.nas):
            manifest = folder / self.OLDER / "backup-manifest.json"
            value = json.loads(manifest.read_text())
            value["entries"]["runner-journal"] = None
            self.write(manifest, json.dumps(value))

        result = self.publish()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.files(self.nas / self.SUFFIXED), self.SETTLED)
        # The pair keeps the journal's locks off the NAS (sd:6048).
        self.assertEqual(self.files(self.nas / self.OLDER), ["backup-manifest.json", "runner-journal", "sd.db.zst"])

    def test_a_raw_database_with_other_bytes_stays_and_is_named(self) -> None:
        self.compressed_here(self.OLDER, self.SUFFIXED)
        for name in (self.OLDER, self.PRUNED):
            for body in ("the older good copy", "thi", ""):
                with self.subTest(name=name, body=body):
                    shutil.rmtree(self.nas)
                    held, good = self.mixed(name, body), self.mixed(self.SUFFIXED)

                    for _night in range(2):
                        result = self.publish()

                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn(f"{held} does not match its manifest (twin sd.db)", result.stderr)
                        self.assertEqual((held / "sd.db").read_text(), body)
                        self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db", "sd.db.zst"])
                        # One bad copy holds back neither the others nor the copy.
                        self.assertEqual(self.files(good), self.SETTLED)
                        self.assert_copied(self.NEWEST)

    def test_a_raw_database_beside_a_damaged_compressed_one_stays(self) -> None:
        for name in (self.OLDER, self.PRUNED):
            with self.subTest(name=name):
                shutil.rmtree(self.nas)
                self.compressed_here(self.OLDER)
                held = self.mixed(name)
                (held / "sd.db.zst").write_bytes(b"rotted")

                result = self.publish()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{held} does not match its manifest", result.stderr)
                self.assertEqual((held / "sd.db").read_text(), "this run")
                self.assertEqual((held / "sd.db.zst").read_bytes(), b"rotted")

    def test_a_damaged_local_snapshot_leaves_the_raw_copy_as_it_is(self) -> None:
        for lost in (False, True):
            with self.subTest(lost=lost):
                shutil.rmtree(self.nas)
                self.compressed_here(self.OLDER)
                packed = self.root / self.OLDER / "sd.db.zst"
                packed.unlink() if lost else packed.write_bytes(b"rotted")
                held = self.snapshot(self.nas / self.OLDER, self.HERE, "this run")

                result = self.publish()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{self.root / self.OLDER} does not match its manifest", result.stderr)
                self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db"])
                self.assertNotIn("compressed", (held / "backup-manifest.json").read_text())

    def test_a_mixed_copy_that_is_not_this_snapshots_is_not_touched(self) -> None:
        self.compressed_here(self.SUFFIXED, self.OLDER)
        (self.root / self.SUFFIXED / "backup-manifest.json").unlink()
        copies = [self.mixed(self.SUFFIXED), self.mixed(self.OLDER, run=self.OTHER)]

        result = self.publish()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for held in copies:
            self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db", "sd.db.zst"])

    def test_a_mixed_copy_its_own_manifest_does_not_describe_is_kept(self) -> None:
        cases = {"extra 'a note.txt'": lambda held: self.write(held / "a note.txt", "mine"),
                 "no usable manifest": lambda held: self.write(held / "backup-manifest.json", "{}"),
                 "twin sd.db.zst": lambda held: self.manifest(held, self.HERE, "sd.db")}
        for why, change in cases.items():
            with self.subTest(why):
                shutil.rmtree(self.nas)
                held = self.mixed(self.PRUNED)
                change(held)
                before = self.files(held)

                result = self.publish()

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{held} does not match its manifest ({why})", result.stderr)
                self.assertEqual(self.files(held), before)

    def test_a_mixed_copy_no_restore_takes_keeps_its_raw_database(self) -> None:
        # REGRESSION (sd:16890 review): the raw file went before the proof
        # the restore asks for, as its hash and its bytes had agreed.
        for field, value in (("raw_sha256", "0" * 64), ("packed_size", 1)):
            with self.subTest(field):
                shutil.rmtree(self.nas)
                held = self.mixed(self.PRUNED)
                manifest = held / "backup-manifest.json"
                self.write(manifest, json.dumps(json.loads(manifest.read_text()) | {field: value}))

                for _night in range(2):
                    result = self.publish()

                    self.assertEqual(self.files(held), ["backup-manifest.json", "sd.db", "sd.db.zst"])
                    self.assertEqual((held / "sd.db").read_text(), "this run")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn(f"{held} does not match its manifest (no proof of sd.db.zst)", result.stderr)

    def test_a_settled_copy_is_not_hashed_again(self) -> None:
        self.compressed_here(self.SUFFIXED, self.OLDER)
        for name in (self.SUFFIXED, self.PRUNED):
            self.mixed(name)
        log = self.work / "hashed"
        path = self.stub("shasum", f'pwd >> "{log}"')

        first = self.publish(PATH=path)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        for name in (self.SUFFIXED, self.PRUNED):
            self.assertIn(f"/{name}\n", log.read_text())
        log.unlink()
        second = self.publish(PATH=path)

        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertFalse(log.exists(), log.exists() and log.read_text())

    def test_one_night_settles_only_what_fits_its_bound(self) -> None:
        self.compressed_here(self.SUFFIXED, self.OLDER)
        copies = [self.snapshot(self.nas / self.SUFFIXED, self.HERE, "this run"),
                  self.snapshot(self.nas / self.OLDER, self.HERE, "this run"), self.mixed(self.PRUNED)]
        clock = self.write(self.work / "clock", "1000")
        # Each look at the clock finds it 700 s on: one copy fits in 1200 s.
        path = self.stub("date", f'if [ "$*" = +%s ]; then t=$(cat "{clock}"); echo $((t + 700)) | tee "{clock}"; exit; fi')
        for done in (1, 2, 3):
            result = self.publish(PATH=path)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([self.files(held) == self.SETTLED for held in copies], [n < done for n in range(3)])
            self.assertEqual("settling stopped at its 1200 s bound" in result.stdout, done < 3, result.stdout)
            # A copy left for a later night is still whole, its manifest its own.
            if done == 1:
                self.assertEqual(self.files(copies[1]), ["backup-manifest.json", "sd.db"])
                self.assertNotIn("compressed", (copies[1] / "backup-manifest.json").read_text())

    def test_a_copy_that_cannot_be_listed_holds_back_no_other(self) -> None:
        shut = self.mixed("2025-12-02")
        shut.chmod(0)
        self.addCleanup(shut.chmod, 0o755)
        held = self.mixed(self.PRUNED)

        result = self.publish()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.files(held), self.SETTLED)
        self.assert_copied(*self.NAMES)

    def test_a_settling_that_stops_keeps_the_raw_copy_and_goes_on_next_night(self) -> None:
        self.compressed_here(self.OLDER)
        # The first pass of a settling leaves the manifest out.
        for error, code in (("rsync(1): error: poll: timeout", 75), ("rsync(1): error: no space", 1)):
            with self.subTest(error):
                shutil.rmtree(self.nas)
                held = self.snapshot(self.nas / self.OLDER, self.HERE, "this run")
                other = self.mixed(self.PRUNED)
                path = self.stub("rsync", 
                                 'for a; do ! grep -qsx /backup-manifest.json -- "$a" || '
                                 f'{{ echo "{error}" >&2; exit 1; }}; done')

                result = self.publish(PATH=path)

                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual((held / "sd.db").read_text(), "this run")
                self.assertNotIn("compressed", (held / "backup-manifest.json").read_text())
                self.assert_copied(self.NEWEST, self.SUFFIXED)
                # A failure is that copy's alone; a silent share ends the night.
                self.assertEqual(self.files(other) == self.SETTLED, code == 1)

                result = self.publish()

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual([self.files(held), self.files(other)], [self.SETTLED] * 2)


class SystemConfigBackup(Fixture):
    """`system-config-backup.sh` archives the folder the tools read.

    REGRESSION (sd:16745): it always took `$HOME/.config/system`, so a machine
    that moved its config root backed up a stale folder or none.
    """

    def setUp(self) -> None:
        super().setUp()
        self.home, self.out = self.work / "home", self.work / "the disk"
        self.home.mkdir()

    def backup(self, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(FOLDER / "system-config-backup.sh"), "run"],
            capture_output=True, text=True, cwd=self.work,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home),
                 "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
                 "SYSTEM_CONFIG_BACKUP_DESTINATION": str(self.out), **extra},
        )

    def fill(self, root: Path, body: str) -> Path:
        self.write(root / "a tool" / "pairs.conf", body)
        self.write(root / ".hidden", body)
        (root / "a tool" / "up").symlink_to("../.hidden")
        (root / "a tool" / "here").symlink_to("./pairs.conf")
        return root

    def extracted(self) -> Path:
        [archive] = self.out.iterdir()
        back = self.work / "back"
        shutil.rmtree(back, ignore_errors=True)
        back.mkdir()
        subprocess.run(["tar", "-xzf", str(archive), "-C", str(back)], check=True)
        return back

    def test_the_active_root_is_archived_under_system(self) -> None:
        default = self.home / ".config" / "system"
        cases = {
            "default": (default, {}),
            "xdg": (self.work / "xdg" / "system", {"XDG_CONFIG_HOME": str(self.work / "xdg")}),
            "explicit": (self.work / "my config", {"SYSTEM_TOOLS_CONFIG": str(self.work / "my config"),
                                                   "XDG_CONFIG_HOME": str(self.work / "xdg")}),
            "relative": (self.work / "near", {"SYSTEM_TOOLS_CONFIG": "near"}),
        }
        for name, (root, _) in cases.items():
            self.fill(root, name)
        (self.work / "linked").symlink_to(self.work / "my config")
        cases["linked"] = (self.work / "my config", {"SYSTEM_TOOLS_CONFIG": str(self.work / "linked")})
        for name, (root, extra) in cases.items():
            with self.subTest(name):
                result = self.backup(**extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                back = self.extracted()
                self.assertEqual([p.name for p in back.iterdir()], ["system"])
                body = (root / ".hidden").read_text()
                self.assertEqual((back / "system/.hidden").read_text(), body)
                self.assertEqual((back / "system/a tool/pairs.conf").read_text(), body)
                self.assertEqual(os.readlink(back / "system/a tool/up"), "../.hidden")
                self.assertEqual(os.readlink(back / "system/a tool/here"), "./pairs.conf")

    def test_a_missing_root_fails_by_name_and_writes_nothing(self) -> None:
        self.fill(self.home / ".config" / "system", "stale")
        for missing in (self.work / "gone", self.home / ".config/system/.hidden"):
            with self.subTest(missing.name):
                result = self.backup(SYSTEM_TOOLS_CONFIG=str(missing))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"no config folder at {missing}", result.stderr)
                self.assertFalse(self.out.exists())

    def test_a_tar_that_fails_leaves_no_partial_file(self) -> None:
        self.fill(self.home / ".config" / "system", "x")
        stub = self.write(self.work / "bin" / "tar", '#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
                          'echo secret > "$2"\nexit 1\n')
        stub.chmod(0o755)

        result = self.backup(PATH=f"{stub.parent}:{os.environ['PATH']}")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(list(self.out.iterdir()), [])


class OffsiteVerify(Fixture):
    """The check that has to report an absence nobody else would notice."""

    @staticmethod
    def _entries(snapshot: Path) -> dict[str, str | None]:
        """The inventory `sd-db-backup` writes: every entry, directories as null.

        Recursive and relative, because the writer's is, and the verifier now
        holds the directory to it in both directions.
        """
        return {
            path.relative_to(snapshot).as_posix():
                None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(snapshot.rglob("*"))
            if path != snapshot / "backup-manifest.json"
        }

    @staticmethod
    def _writer_counts(database: Path) -> dict[str, int]:
        """The counts the manifest writer records: every table the store holds.

        `sd-db-backup` counts each table present, not only the ones the
        fixture fills, and the validator's counts come from the same
        function. A manifest holding only the filled tables is one the writer
        never produces, and the verifier now refuses it for the missing ones.
        """
        from sd_db.backup import check_restorable

        check = check_restorable(database)
        assert check.accepted, check.refusal
        return dict(check.counts)

    def rewrite_manifest(self, snapshot: Path, **changes) -> None:
        path = snapshot / "backup-manifest.json"
        manifest = json.loads(path.read_text())
        manifest.update(changes)
        path.write_text(json.dumps(manifest))

    @staticmethod
    def make_database(path: Path, version: int | None = None) -> dict[str, int]:
        """A real sd_db store, because the committed restore validator checks one.

        A toy two-table database would be refused for its schema alone, and
        then every failure test below would pass for the wrong reason. The
        fixture is the library's own: nothing outside `sd_db` opens the
        database, and `tests/test_one_store.py` greps this
        repository to keep it that way.
        """
        from sd_db.testing import make_store

        return make_store(path, version=version)

    def build_share(self) -> Path:
        root = self.work / "share" / "Backup"
        snapshot = root / "sd-backups" / "2026-09-21"
        snapshot.mkdir(parents=True)
        filled = self.make_database(snapshot / "sd.db")
        counts = self._writer_counts(snapshot / "sd.db")
        assert filled.items() <= counts.items(), (filled, counts)
        (snapshot / "providers.yaml").write_text("providers: []\n")
        (snapshot / "commands.yaml").write_text("commands: []\n")
        (snapshot / "backup-manifest.json").write_text(
            json.dumps(
                {
                    "format": "sd-db-backup",
                    "database": "sd.db",
                    "counts": counts,
                    "entries": self._entries(snapshot),
                }
            )
        )
        self.taken(snapshot, 0)
        # The hourly mirror's copy of a later run, as rsync leaves it: the
        # same files, with their times kept.
        shutil.copytree(snapshot, root / "sd-backups-hourly" / "2026-09-21.5")
        # The run's HOME, where tests put the things that are NOT on the share.
        (self.work / "home").mkdir()
        return root

    def run_verify(
        self, root: Path, *extra: str, pack: Path | None = None, isolated: bool = False
    ) -> subprocess.CompletedProcess:
        """`pack` is SD_PACK_ROOT. `isolated` runs `python -I`, which drops
        PYTHONPATH and the cwd, so only the pack's lib/ and the interpreter's
        own packages can supply `sd_db`."""
        environment = dict(os.environ, HOME=str(self.work / "home"))
        if pack is not None:
            environment["SD_PACK_ROOT"] = str(pack)
        return subprocess.run(
            [sys.executable, *(["-I"] if isolated else []), str(OFFSITE_VERIFY),
             "--root", str(root), "--allow-local-root", *extra],
            capture_output=True,
            text=True,
            env=environment,
        )

    def taken(self, snapshot: Path, hours: float, *, version: int | None = None) -> None:
        """Date `snapshot` as the writer does: its run's checkpoint row."""
        from sd_db import database, writes

        run_id = os.urandom(16).hex()
        when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=hours)
        # A store of an older schema opens for writes only as its own build.
        with unittest.mock.patch.object(database, "SCHEMA_VERSION",
                                        version or database.SCHEMA_VERSION):
            connection = database.connect(snapshot / "sd.db", home=self.work / "no-home")
            try:
                writes.record_state(connection, "checkpoint", key=run_id,
                                    body={"at": when.isoformat()})
                connection.execute("PRAGMA journal_mode = DELETE")
            finally:
                connection.close()
        self.rewrite_manifest(snapshot, run_id=run_id,
                              counts=self._writer_counts(snapshot / "sd.db"),
                              entries=self._entries(snapshot))

    def age(self, path: Path, hours: float) -> None:
        when = time.time() - hours * 3600
        os.utime(path, (when, when))

    def test_a_good_share_restores_the_nightly_and_the_hourly_copy(self) -> None:
        root = self.build_share()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("newest snapshot: sd-backups/2026-09-21", result.stdout)
        self.assertIn("newest snapshot: sd-backups-hourly/2026-09-21.5", result.stdout)
        self.assertIn("a full restore of 2026-09-21.5 into a throwaway home succeeded",
                      result.stdout)

    def test_a_stale_hourly_copy_fails(self) -> None:
        # The hourly mirror is the 1-hour recovery point (sd:4009). A copy
        # that stalled is reported the next run, not when a failover needs it.
        root = self.build_share()
        self.taken(root / "sd-backups-hourly" / "2026-09-21.5", 4)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("newest sd-backups-hourly snapshot is 4.0h old (limit 3h)", result.stderr)

    def test_a_fresh_file_time_does_not_make_a_stale_copy_pass(self) -> None:
        # REGRESSION (sd:16744): the age came from the mtime of sd.db on the
        # share, which a copy or a touch renews, so a stalled copy passed.
        for folder, name, hours, limit in (("sd-backups", "2026-09-21", 40, 36),
                                           ("sd-backups-hourly", "2026-09-21.5", 4, 3)):
            with self.subTest(folder):
                shutil.rmtree(self.work / "share", ignore_errors=True)
                shutil.rmtree(self.work / "home", ignore_errors=True)
                root = self.build_share()
                self.taken(root / folder / name, hours)
                self.age(root / folder / name / "sd.db", 0)

                result = self.run_verify(root)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"newest {folder} snapshot is {hours}.0h old (limit {limit}h)",
                              result.stderr)

    def test_an_old_file_time_does_not_fail_a_recent_copy(self) -> None:
        root = self.build_share()
        self.age(root / "sd-backups-hourly" / "2026-09-21.5" / "sd.db", 400)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("newest sd-backups-hourly snapshot is 0.0h old (limit 3h)", result.stdout)

    def test_a_checkpoint_in_the_future_fails_past_an_hour_of_skew(self) -> None:
        root = self.build_share()
        hourly = root / "sd-backups-hourly" / "2026-09-21.5"
        self.taken(hourly, -0.5)
        result = self.run_verify(root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.taken(hourly, -5)
        result = self.run_verify(root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("newest sd-backups-hourly snapshot is dated 5.0h in the future",
                      result.stderr)

    def test_a_copy_with_no_checkpoint_evidence_has_an_unknown_age(self) -> None:
        # A legacy record, a manifest that names no run, and a snapshot taken
        # read-only before a migration: none falls back to the file's time.
        cases = {"no row for its run": {"run_id": "f" * 32}, "no run id": {"run_id": None},
                 "no database name": {"database": None},
                 "read-only": {"run_id": "f" * 32, "checkpoint": False}}
        root = self.build_share()
        for name, changes in cases.items():
            with self.subTest(name):
                hourly = root / "sd-backups-hourly" / "2026-09-21.5"
                self.rewrite_manifest(hourly, **{"database": "sd.db", **changes})

                result = self.run_verify(root)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("newest sd-backups-hourly snapshot's age is unknown: ", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                # The restore checks still run, and still answer.
                self.assertIn("a full restore of 2026-09-21.5 into a throwaway home",
                              result.stdout + result.stderr)

    def full_copy_ran(self, started_hours: float, ended_hours: float) -> None:
        """nas-full-copy's state as its run leaves it: `target` written as
        the run starts, `state` as it ends, each so many hours ago."""
        state = self.work / "home/.local/state/system/mirror-sync/nas-full-copy"
        state.mkdir(parents=True)
        (state / "target").write_text("src\ndst\n")
        (state / "state").write_text("incomplete\n")
        self.age(state / "target", started_hours)
        self.age(state / "state", ended_hours)

    def test_an_hourly_gap_the_full_copy_held_counts_from_its_end(self) -> None:
        # sd:14470: the hourly NAS copy skips while nas-full-copy writes
        # (23:00-05:00), so at 05:12 the copy is about 6 h old every night.
        root = self.build_share()
        self.taken(root / "sd-backups-hourly" / "2026-09-21.5", 6.4)
        self.full_copy_ran(started_hours=6.2, ended_hours=0.2)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("newest sd-backups-hourly snapshot is 6.4h old; nas-full-copy held"
                      " the share until 0.2h ago (limit 3h)", result.stdout)

    def test_an_hourly_gap_no_full_copy_explains_still_fails(self) -> None:
        # sd:14470: the same age with no window, with a window that began
        # after the copy was already stale, with one still running (no end
        # after its start), and with an end in the future each fail.
        cases = {"no window": None, "began late": (2.0, 0.2),
                 "still running": (1.0, 30.0), "future end": (6.2, -1.0)}
        for name, window in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.work / "home/.local", ignore_errors=True)
                shutil.rmtree(self.work / "share", ignore_errors=True)
                shutil.rmtree(self.work / "home", ignore_errors=True)
                root = self.build_share()
                self.taken(root / "sd-backups-hourly" / "2026-09-21.5", 6.4)
                if window:
                    self.full_copy_ran(*window)
                result = self.run_verify(root)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("newest sd-backups-hourly snapshot is 6.4h old (limit 3h)",
                              result.stderr)

    def test_a_short_full_copy_before_the_deadline_still_fails(self) -> None:
        # sd:14470 lane finding: copy at 22:50, full copy 23:00-23:15,
        # verify at 02:00. The copy went stale at 01:50, long after the
        # window ended, so the window explains nothing.
        root = self.build_share()
        self.taken(root / "sd-backups-hourly" / "2026-09-21.5", 3.17)
        self.full_copy_ran(started_hours=3.0, ended_hours=2.75)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("newest sd-backups-hourly snapshot is 3.2h old (limit 3h)",
                      result.stderr)

    def test_the_nightly_copy_keeps_its_own_limit(self) -> None:
        # A nightly snapshot 30 hours old is one missed night, not a stall.
        root = self.build_share()
        self.taken(root / "sd-backups" / "2026-09-21", 30)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_share_without_hourly_copies_fails(self) -> None:
        root = self.build_share()
        shutil.rmtree(root / "sd-backups-hourly")

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"database snapshots directory exists: {root / 'sd-backups-hourly'}",
                      result.stderr)

    def test_a_partial_hourly_copy_fails(self) -> None:
        # A mirror stopped mid-directory leaves a snapshot without its
        # database; the newest copy is the one a failover would take.
        root = self.build_share()
        (root / "sd-backups-hourly" / "2026-09-21.5" / "sd.db").unlink()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("2026-09-21.5/sd.db is present", result.stderr)

    def test_unmounted_root_fails(self) -> None:
        result = self.run_verify(self.work / "not-mounted")

        self.assertEqual(result.returncode, 1)
        self.assertIn("off-machine backup root is not there", result.stderr)

    def test_a_good_share_passes(self) -> None:
        root = self.build_share()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("restore validator accepts the restored copy", result.stdout)
        tables = len(self._writer_counts(root / "sd-backups" / "2026-09-21" / "sd.db"))
        self.assertIn(f"{tables}/{tables} tables match the manifest", result.stdout)

    def test_the_named_packs_lib_is_the_sd_db_the_verifier_imports(self) -> None:
        # sd:3279: SD_PACK_ROOT's lib/ goes first, ahead of the copy the
        # interpreter or PYTHONPATH offers, so the stub is what answers.
        root = self.build_share()
        lib = self.work / "stub-pack" / "lib" / "sd_db"
        lib.mkdir(parents=True)
        (lib / "__init__.py").write_text("raise ImportError('the stub pack lib answered')\n")

        result = self.run_verify(root, pack=self.work / "stub-pack")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "the sd_db restore validator could not be imported (the stub pack lib answered)",
            result.stderr,
        )

    def test_an_isolated_interpreter_verifies_through_the_packs_lib(self) -> None:
        # No PYTHONPATH reaches `-I`: the pack's lib/ is the only way to sd_db
        # unless the interpreter holds a copy, and the real one passes.
        root = self.build_share()
        pack = self.work / "real-pack"
        pack.mkdir()
        (pack / "lib").symlink_to(PACK / "lib")

        result = self.run_verify(root, pack=pack, isolated=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("restore validator accepts the restored copy", result.stdout)

    def test_row_count_drift_fails_and_names_the_table(self) -> None:
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        counts = self._writer_counts(snapshot / "sd.db")
        counts["item"] = 99
        self.rewrite_manifest(snapshot, counts=counts)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("table item: 3 rows restored, manifest says 99", result.stderr)

    # sd:1410: a manifest that is malformed or incomplete is a named failure,
    # not a traceback and not a pass. Each of these passed or crashed before.

    def test_a_manifest_that_is_not_an_object_fails_by_name(self) -> None:
        root = self.build_share()
        manifest = root / "sd-backups" / "2026-09-21" / "backup-manifest.json"
        for body in ("[]", "null", '"counts"'):
            with self.subTest(body=body):
                manifest.write_text(body)

                result = self.run_verify(root)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("manifest is a JSON object", result.stderr)

    def test_a_manifest_missing_a_table_fails(self) -> None:
        # Walking only the manifest's tables reported `N/N` and passed while
        # the restored copy held a table nobody had counted.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        counts = self._writer_counts(snapshot / "sd.db")
        del counts["note"]
        self.rewrite_manifest(snapshot, counts=counts)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("table note is in the restored copy (3 rows) but the manifest"
                      " does not count it", result.stderr)

    def test_a_row_count_that_is_not_an_integer_fails_by_name(self) -> None:
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        counts = self._writer_counts(snapshot / "sd.db")
        counts["item"] = "3"
        counts["note"] = True
        self.rewrite_manifest(snapshot, counts=counts)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("manifest row counts are nonnegative integers (not for: item, note)",
                      result.stderr)

    def test_a_companion_the_manifest_does_not_name_fails(self) -> None:
        # Hashing only the listed names passed a manifest that had lost a
        # companion: the file was there, and nothing asked why it was unlisted.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        entries = self._entries(snapshot)
        del entries["commands.yaml"]
        self.rewrite_manifest(snapshot, entries=entries)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("commands.yaml is a file in the snapshot the manifest does not name",
                      result.stderr)

    def test_a_manifest_that_does_not_record_the_database_fails(self) -> None:
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        entries = self._entries(snapshot)
        del entries["sd.db"]
        self.rewrite_manifest(snapshot, entries=entries)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("the manifest records the database, sd.db, with a hash", result.stderr)

    def test_a_manifest_entry_that_is_not_a_hash_fails_by_name(self) -> None:
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        entries = self._entries(snapshot)
        entries["providers.yaml"] = 12345
        self.rewrite_manifest(snapshot, entries=entries)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("the manifest entry for 'providers.yaml' is neither a SHA256"
                      " nor a directory marker", result.stderr)

    def test_a_manifest_directory_that_is_not_there_fails(self) -> None:
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        entries = self._entries(snapshot)
        entries["executions"] = None
        self.rewrite_manifest(snapshot, entries=entries)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("executions is in the manifest but missing", result.stderr)

    def test_finder_metadata_on_the_share_is_not_a_difference(self) -> None:
        # Browsing the share in Finder leaves `.DS_Store` behind -- the live
        # share already has one beside the snapshots. The writer never records
        # it and restore never reads it, so it must not fail a night.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        (snapshot / ".DS_Store").write_bytes(b"\0Bud1")
        (snapshot / "._providers.yaml").write_bytes(b"\0\5\26\7")

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_foreign_key_violations_fail(self) -> None:
        # `sd-db restore` refuses a snapshot in this state -- it is a
        # forensic copy, not a restorable one -- so integrity_check and
        # matching counts must not be enough to report a good backup.
        from sd_db.testing import break_foreign_keys

        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        manifest = json.loads((snapshot / "backup-manifest.json").read_text())
        # The counts the fixture reports, so the manifest agrees with the
        # store: a mismatch here would fail this test for the other reason.
        manifest["counts"] = break_foreign_keys(snapshot / "sd.db")
        manifest["entries"] = self._entries(snapshot)
        (snapshot / "backup-manifest.json").write_text(json.dumps(manifest))

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("restore would refuse this snapshot", result.stderr)
        self.assertIn("foreign key violation", result.stderr)

    def test_a_linked_journal_entry_is_refused_not_dereferenced(self) -> None:
        # Copying the snapshot off the share must not repair it. `restore`
        # refuses a symlinked runner-journal entry ("unsafe run journal
        # entry"); a copy that dereferenced the link would hand restore an
        # ordinary file and report a snapshot as good that restore rejects.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        journal = snapshot / "runner-journal"
        journal.mkdir()
        real = snapshot / "elsewhere.json"
        real.write_text(json.dumps({"record": {"id": "a" * 32}}))
        (journal / f"{'a' * 32}.json").symlink_to(real)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("unsafe run journal entry", result.stderr)

    def run_with_restore_timeouts(self, root: Path, timeouts: int) -> subprocess.CompletedProcess:
        """Run the verifier with `restore` timing out its first `timeouts` calls.

        A `sitecustomize` on PYTHONPATH wraps the pack's `restore` before the
        script imports it, and makes `time.sleep` a no-op so the pause between
        attempts costs the test nothing (sd:6829).
        """
        site = self.work / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {str(PACK / 'lib')!r})\n"
            "import importlib\n"
            "backup = importlib.import_module('sd_db.backup')\n"
            "from sd_db.errors import BackupError\n"
            "real = backup.restore\n"
            f"left = [{timeouts}]\n"
            "def restore(*args, **kwargs):\n"
            "    if left[0] > 0:\n"
            "        left[0] -= 1\n"
            "        raise BackupError('restore timed out; stop database writers and retry')\n"
            "    return real(*args, **kwargs)\n"
            "backup.restore = restore\n"
            "time.sleep = lambda seconds: None\n"
        )
        environment = dict(os.environ, HOME=str(self.work / "home"),
                           PYTHONPATH=os.pathsep.join(
                               [str(site), os.environ.get("PYTHONPATH", "")]))
        return subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--root", str(root), "--allow-local-root"],
            capture_output=True, text=True, env=environment,
        )

    def test_a_restore_timeout_is_retried_and_then_passes(self) -> None:
        # 2026-10-30 06:01: the restore's 30-second copy deadline tripped
        # under the 06:00 load and raised a false "data at risk" alarm; the
        # 06:35 rerun passed every check.
        root = self.build_share()

        result = self.run_with_restore_timeouts(root, timeouts=1)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("restore attempt 1 of 3 timed out; retrying", result.stdout)
        self.assertNotIn("FAIL", result.stdout + result.stderr)

    def test_a_restore_that_times_out_every_attempt_still_fails(self) -> None:
        # The retry is bounded: a restore that never finishes is still a failure.
        root = self.build_share()

        result = self.run_with_restore_timeouts(root, timeouts=99)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("restore refused this snapshot: restore timed out", result.stderr)

    def test_a_snapshot_from_an_older_schema_still_counts(self) -> None:
        # Most of what a share holds was taken before the last migration.
        # `restore` validates such a snapshot against the shape it claims and
        # migrates a staged copy forward; refusing it here would report the
        # whole backup as broken on the day after any migration.
        from sd_db.schema import SCHEMA_VERSION

        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        (snapshot / "sd.db").unlink()
        self.make_database(snapshot / "sd.db", version=SCHEMA_VERSION - 1)
        # The writer that took it counted the tables that version had.
        self.taken(snapshot, 0, version=SCHEMA_VERSION - 1)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"schema v{SCHEMA_VERSION - 1}", result.stdout)

    def test_an_incompatible_table_set_fails(self) -> None:
        # The finding that closed this loop: hashes, counts, integrity_check
        # and foreign_key_check all pass on a database whose table set restore
        # will not accept. Only the committed validator sees it.
        from sd_db.testing import add_unknown_table

        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        add_unknown_table(snapshot / "sd.db")
        manifest = json.loads((snapshot / "backup-manifest.json").read_text())
        manifest["entries"] = self._entries(snapshot)
        (snapshot / "backup-manifest.json").write_text(json.dumps(manifest))

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("incompatible table set", result.stderr)

    def test_a_companion_file_that_came_back_changed_fails(self) -> None:
        root = self.build_share()
        (root / "sd-backups" / "2026-09-21" / "providers.yaml").write_text("tampered\n")

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("providers.yaml came back with different bytes", result.stderr)

    def test_a_missing_companion_file_fails(self) -> None:
        root = self.build_share()
        (root / "sd-backups" / "2026-09-21" / "commands.yaml").unlink()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("commands.yaml is in the manifest but missing", result.stderr)

    #: A runner journal lock as the snapshot writer copies it: an empty file.
    RUNNER_LOCK = "runner-journal/0123456789abcdef0123456789abcdef.lock"

    def lock_snapshot(self, root: Path) -> Path:
        """Add a runner journal lock to the nightly snapshot and its manifest."""
        snapshot = root / "sd-backups" / "2026-09-21"
        (snapshot / self.RUNNER_LOCK).parent.mkdir()
        (snapshot / self.RUNNER_LOCK).write_bytes(b"")
        self.rewrite_manifest(snapshot, entries=self._entries(snapshot))
        return snapshot / self.RUNNER_LOCK

    def test_a_listed_lock_that_vanished_passes(self) -> None:
        # sd:6048: the 2026-10-24 06:00 MDT run failed on a lock the manifest
        # named and the NAS copy lacked. A lock is not state restore reads.
        root = self.build_share()
        self.lock_snapshot(root).unlink()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(".lock", result.stderr)

    def test_an_unlisted_lock_passes(self) -> None:
        root = self.build_share()
        lock = self.lock_snapshot(root)
        snapshot = root / "sd-backups" / "2026-09-21"
        entries = self._entries(snapshot)
        del entries[self.RUNNER_LOCK]
        self.rewrite_manifest(snapshot, entries=entries)

        result = self.run_verify(root)

        self.assertTrue(lock.is_file())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_lock_that_cannot_be_opened_passes(self) -> None:
        # rsync's open of a lock failed on 2026-10-24 02:47 MDT; the copy off
        # the share and the hash pass must not open one either.
        root = self.build_share()
        self.lock_snapshot(root).chmod(0)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("a full restore of 2026-09-21 into a throwaway home succeeded",
                      result.stdout)

    def test_a_listed_journal_record_that_vanished_still_fails(self) -> None:
        # Only the lock is exempt; a run record is state restore reads.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        self.lock_snapshot(root)
        record = snapshot / "runner-journal" / "0123456789abcdef0123456789abcdef.json"
        record.write_text("{}\n")
        self.rewrite_manifest(snapshot, entries=self._entries(snapshot))
        record.unlink()

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("runner-journal/0123456789abcdef0123456789abcdef.json is in the manifest"
                      " but missing", result.stderr)

    def test_a_snapshot_that_will_not_open_fails(self) -> None:
        root = self.build_share()
        (root / "sd-backups" / "2026-09-21" / "sd.db").write_bytes(b"not a database at all")

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("restore would refuse this snapshot", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_backup_root_on_this_machine_fails(self) -> None:
        # Containment says the backups are under the root. It cannot say the
        # root left the machine: a `Backup` linked at local storage resolves
        # to a real directory and passes every other check, while the copies
        # it certifies would die with the Mac.
        root = self.build_share()
        environment = dict(os.environ, HOME=str(self.work / "home"))
        result = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--root", str(root)],
            capture_output=True, text=True, env=environment,
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("attached to this machine", result.stderr)

    def test_a_snapshot_linked_off_the_share_is_not_a_backup(self) -> None:
        # Everything below the snapshot follows links: the copy back, the
        # restore and the manifest hashes all pass against snapshots that
        # never left this machine. Losing the Mac would then destroy the
        # backups this run certified as being off it.
        root = self.build_share()
        snapshot = root / "sd-backups" / "2026-09-21"
        elsewhere = self.work / "home" / "local-snapshots"
        shutil.move(str(snapshot), str(elsewhere))
        snapshot.symlink_to(elsewhere)

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not a link off it", result.stderr)

    def test_a_manifest_naming_a_path_outside_the_snapshot_fails(self) -> None:
        # The manifest is only as trustworthy as the snapshot holding it. A
        # `..` name would have the companion check hash a file elsewhere on
        # the machine and report it as present in the backup.
        root = self.build_share()
        manifest_path = root / "sd-backups" / "2026-09-21" / "backup-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        outside = self.work / "home" / "elsewhere.yaml"
        outside.write_text("not in the snapshot\n")
        manifest["entries"]["../../../home/elsewhere.yaml"] = hashlib.sha256(
            outside.read_bytes()
        ).hexdigest()
        manifest_path.write_text(json.dumps(manifest))

        result = self.run_verify(root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not inside the snapshot", result.stderr)

class SnapshotOrder(unittest.TestCase):
    """The newest snapshot is the newest one, not the last one alphabetically."""

    def setUp(self) -> None:
        self.verifier = _load_verifier()
        self.work = Path(tempfile.mkdtemp(prefix="snapshot-order-test-"))
        self.addCleanup(self._remove, self.work)

    @staticmethod
    def _remove(path: Path) -> None:
        import shutil

        shutil.rmtree(path, ignore_errors=True)

    def test_a_two_digit_suffix_is_newer_than_a_one_digit_suffix(self) -> None:
        # `sd-db-backup` does not zero pad the suffix, so `sorted()` puts
        # "2026-09-21.9" after "2026-09-21.10" and the verifier would restore
        # the ninth run of the day while calling it the newest. The tenth
        # same-day snapshot is reachable today: the live tree already holds
        # 2026-09-21 and 2026-09-21.1.
        for name in ("2026-09-20", "2026-09-21", "2026-09-21.1", "2026-09-21.9", "2026-09-21.10"):
            (self.work / name).mkdir()

        newest = self.verifier._newest_snapshot(self.work)

        self.assertIsNotNone(newest)
        assert newest is not None
        self.assertEqual(newest.name, "2026-09-21.10")

    def test_a_bare_date_is_the_first_run_of_its_day(self) -> None:
        for name in ("2026-09-21.3", "2026-09-22"):
            (self.work / name).mkdir()

        newest = self.verifier._newest_snapshot(self.work)

        assert newest is not None
        self.assertEqual(newest.name, "2026-09-22")


class SnapshotListing(unittest.TestCase):
    """A listing that fails is named; it is not "no dated snapshot" (sd:2660).

    On some nights macOS stops answering permission checks for launchd jobs,
    and the open under `os.scandir` fails with EINTR. Reported as an empty
    directory, that sends the operator looking for a backup that is there.
    """

    def setUp(self) -> None:
        self.verifier = _load_verifier()
        self.work = Path(tempfile.mkdtemp(prefix="snapshot-listing-test-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.backups = self.work / "sd-backups"
        self.backups.mkdir()

    def verify(self, error: OSError | None = None) -> list[str]:
        """The failures of one run, with the listing of sd-backups raising `error`."""
        listing = os.scandir

        def scandir(path):
            if error is not None and Path(path) == self.backups:
                raise error
            return listing(path)

        report = self.verifier.Report()
        with unittest.mock.patch.object(self.verifier.os, "scandir", scandir):
            self.verifier.verify_database(
                self.work, report, max_age_hours=48,
                now=self.verifier.datetime.now(self.verifier.UTC),
            )
        return report.failures

    def test_an_interrupted_listing_names_the_directory_and_the_errno(self) -> None:
        failures = self.verify(InterruptedError(errno.EINTR, os.strerror(errno.EINTR)))

        self.assertEqual(failures, [
            f"cannot list {self.backups}: {os.strerror(errno.EINTR)} (errno {errno.EINTR})",
        ])

    def test_an_empty_directory_keeps_its_message(self) -> None:
        self.assertEqual(self.verify(), [f"a dated snapshot exists under {self.backups}"])

    def test_a_directory_gone_before_the_listing_keeps_the_empty_message(self) -> None:
        failures = self.verify(FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT)))

        self.assertEqual(failures, [f"a dated snapshot exists under {self.backups}"])


class ConfigDirTest(Fixture):
    """The pair lists live in <config>/mirror-sync/, not beside the script."""

    def run_named(self, name: str | None, config: Path) -> subprocess.CompletedProcess:
        environment = {k: v for k, v in os.environ.items() if k != "MIRROR_SYNC_CONF"}
        environment["SYSTEM_TOOLS_CONFIG"] = str(config)
        if name is not None:
            environment["MIRROR_SYNC_CONF"] = name
        return subprocess.run(["/bin/sh", str(MIRROR_SYNC), "list"],
                              capture_output=True, text=True, env=environment)

    def test_the_default_list_and_a_bare_name_resolve_in_the_config_dir(self) -> None:
        config = self.work / "config"
        self.write(config / "mirror-sync" / "mirrors.conf", "/src/default|/dst/default\n")
        self.write(config / "mirror-sync" / "mirrors-repos.conf", "/src/repos|/dst/repos\n")
        default = self.run_named(None, config)
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertIn("/src/default", default.stdout)
        named = self.run_named("mirrors-repos.conf", config)
        self.assertEqual(named.returncode, 0, named.stderr)
        self.assertIn("/src/repos", named.stdout)

    def test_a_missing_list_names_the_config_path_and_the_example(self) -> None:
        config = self.work / "config"
        result = self.run_named(None, config)
        self.assertEqual(result.returncode, 1)
        want = config / "mirror-sync" / "mirrors.conf"
        self.assertIn(f"copy local-mirror-sync/mirrors.conf.example to {want}", result.stderr)


FIXTURE_JOBS = FOLDER / "tests" / "fixtures" / "jobs"
CRON_EXAMPLES = FOLDER.parent / "local-cron-jobs" / "examples"


def _shipped_and_local(name: str) -> list[Path]:
    """The committed `<name>.example` list, plus this machine's `<name>` in
    `<config>/mirror-sync/` when it has one: the property holds for both."""
    found = [FOLDER / f"{name}.example"]
    live = system_tools_config.config_dir("mirror-sync") / name
    if live.is_file():
        found.append(live)
    return found


def _pairs(conf: Path) -> list[list[str]]:
    return [
        body.split("|")
        for body in (line.split("#", 1)[0].strip() for line in conf.read_text().splitlines())
        if body
    ]


class PairOrder(unittest.TestCase):
    """A pair that feeds another pair's source runs before that pair.

    `mirror-sync.sh` runs the pairs one at a time, in file order. Documents
    reaches iCloud in two hops: into /Volumes/change-me-backup-disk/Backup, then with that
    folder to iCloud. With the hops the wrong way round, iCloud gets the
    previous night's Documents, a day behind the local drive.
    """

    CONFS = _shipped_and_local("mirrors.conf")

    @staticmethod
    def _inside(path: str, tree: str) -> bool:
        return (path.rstrip("/") + "/").startswith(tree.rstrip("/") + "/")

    def test_no_pair_writes_into_a_tree_an_earlier_pair_already_read(self) -> None:
        for conf in self.CONFS:
            with self.subTest(conf=conf.name):
                pairs = [pair[:2] for pair in _pairs(conf)]
                self.assertTrue(pairs, f"{conf.name} lists no pair")
                late = [
                    f"{later_src} -> {later_dst} runs after {src} -> {dst}"
                    for i, (src, dst) in enumerate(pairs)
                    for later_src, later_dst in pairs[i + 1:]
                    if self._inside(later_dst, src)
                ]
                self.assertEqual(late, [])

    def test_file_order_is_run_order(self) -> None:
        # The property the committed order relies on: a two-hop chain listed
        # in order lands in one pass.
        work = Path(tempfile.mkdtemp(prefix="pair-order-test-"))
        self.addCleanup(shutil.rmtree, work, True)
        documents, local, icloud = work / "Documents", work / "local", work / "icloud"
        documents.mkdir()
        (documents / "note.md").write_text("tonight\n")
        (local / "Backup").mkdir(parents=True)
        (local / "Backup" / "keep").write_text("so the source is not empty\n")
        icloud.mkdir()
        conf = work / "pairs.conf"
        conf.write_text(f"{documents}|{local}/Backup/Documents\n{local}/Backup|{icloud}/Backup\n")

        run = subprocess.run(["/bin/sh", str(MIRROR_SYNC), "sync"], capture_output=True, text=True,
                             env=dict(os.environ, MIRROR_SYNC_CONF=str(conf)))

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual((icloud / "Backup" / "Documents" / "note.md").read_text(), "tonight\n")


class RepoMirror(unittest.TestCase):
    """The repo fleet's copy: its pair list and the job that runs it.

    These read the committed example list (and the local list when this
    checkout has one) and a neutral fixture job in tests/fixtures/jobs, the
    shape the real, local job has to keep: a guarantee the job does not ask
    for is no guarantee.
    """

    CONF_NAME = "mirrors-repos.conf"
    CONFS = _shipped_and_local(CONF_NAME)
    JOB = FIXTURE_JOBS / "repos-mirror.job"

    def setUp(self) -> None:
        run = subprocess.run(
            ["/bin/bash", "-c", f'. "{self.JOB}"; printf "%s\\n%s" "$JOB_SCHEDULE" "$JOB_COMMAND"'],
            capture_output=True, text=True, env=dict(os.environ, HOME="/home/operator"),
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.schedule, self.command = run.stdout.split("\n", 1)

    def test_the_fleet_is_one_repos_tree_to_one_repos_tree(self) -> None:
        for conf in self.CONFS:
            with self.subTest(conf=conf.name):
                pairs = _pairs(conf)
                self.assertEqual(len(pairs), 1, pairs)
                source, destination = pairs[0][:2]
                self.assertTrue(source.rstrip("/").endswith("/repos"), source)
                self.assertTrue(destination.rstrip("/").endswith("/repos"), destination)

    def test_the_excludes_are_regenerable_trees_only(self) -> None:
        for conf in self.CONFS:
            with self.subTest(conf=conf.name):
                patterns = {pattern.strip() for pattern in _pairs(conf)[0][2].split(",")}
                for regenerable in ("node_modules/", ".venv/", "target/", "__pycache__/"):
                    self.assertIn(regenerable, patterns)
                # Both names are also used for hand-written files, and
                # excluding them could lose uncommitted work.
                self.assertNotIn("dist/", patterns)
                self.assertNotIn("build/", patterns)

    def test_it_runs_every_twelve_hours(self) -> None:
        _minute, hours, *rest = self.schedule.split()
        self.assertEqual(rest, ["*", "*", "*"])
        first, second = (int(hour) for hour in hours.split(","))
        self.assertEqual(second - first, 12)

    def test_the_pass_is_additive_and_keeps_what_it_overwrites(self) -> None:
        # An exact mirror carries a `git reset --hard` into the copy within
        # twelve hours. Additive keeps deletions out; the backup root keeps
        # overwrites. Both have to be on.
        self.assertIn("MIRROR_SYNC_ADDITIVE=1", self.command)
        self.assertIn('MIRROR_SYNC_BACKUP_ROOT="/Volumes/change-me-backup-disk/Backup Local/replaced"', self.command)
        self.assertIn(f"MIRROR_SYNC_CONF={self.CONF_NAME} ", self.command)

    def test_a_backup_root_with_a_space_keeps_what_it_overwrites(self) -> None:
        # The real root is "Backup Local/replaced". A path with a space is the
        # one a missing quote in mirror-sync.sh would split.
        work = Path(tempfile.mkdtemp(prefix="repo-mirror-test-"))
        self.addCleanup(shutil.rmtree, work, True)
        source = work / "repos"
        source.mkdir()
        (source / "work.md").write_text("the good version\n")
        drive = work / "Backup Local"
        drive.mkdir()
        conf = work / "pairs.conf"
        conf.write_text(f"{source}|{drive}/repos|node_modules/\n")
        environment = dict(os.environ, MIRROR_SYNC_CONF=str(conf), MIRROR_SYNC_ADDITIVE="1",
                           MIRROR_SYNC_BACKUP_ROOT=str(drive / "replaced"))

        def sync() -> None:
            run = subprocess.run(["/bin/sh", str(MIRROR_SYNC), "sync"],
                                 capture_output=True, text=True, env=environment)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

        sync()
        (source / "work.md").write_text("clobbered\n")
        sync()

        kept = list((drive / "replaced").rglob("work.md"))
        self.assertEqual([path.read_text() for path in kept], ["the good version\n"])
        self.assertEqual((drive / "repos" / "work.md").read_text(), "clobbered\n")


class NasCopy(unittest.TestCase):
    """The USB disk's Backup folder to the NAS: its pair list and its job.

    These read the committed example list (and the local list when this
    checkout has one) and a neutral fixture job in tests/fixtures/jobs, the
    shape the real, local job has to keep.
    """

    CONF_NAME = "mirrors-nas.conf"
    CONFS = _shipped_and_local(CONF_NAME)
    JOBS = FIXTURE_JOBS

    def job(self, name: str, jobs: Path | None = None) -> tuple[str, str]:
        jobs = jobs or self.JOBS
        run = subprocess.run(
            ["/bin/bash", "-c", f'. "{jobs / (name + ".job")}"; printf "%s\\n%s" "$JOB_SCHEDULE" "$JOB_COMMAND"'],
            capture_output=True, text=True,
            env=dict(os.environ, HOME="/home/operator", ROOT=str(jobs.parent),
                     SD_DB_BACKUP_NAS_FOLDER="/Volumes/Offsite/Backup"),
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        schedule, command = run.stdout.split("\n", 1)
        return schedule, command

    def test_the_backup_folder_goes_to_one_backup_folder(self) -> None:
        for conf in self.CONFS:
            with self.subTest(conf=conf.name):
                # The snapshot folder may be its own pair, first (sd:9070);
                # a local list from before that copies Backup alone.
                pairs = _pairs(conf)
                self.assertIn(len(pairs), (1, 2), pairs)
                if len(pairs) == 2:
                    self.assertTrue(pairs[0][0].rstrip("/").endswith("/Backup/sd-backups"), pairs[0])
                    self.assertTrue(pairs[0][1].rstrip("/").endswith("/Backup/sd-backups"), pairs[0])
                    self.assertNotEqual(pairs[0][0], pairs[0][1])
                source, destination = pairs[-1][:2]
                self.assertTrue(source.rstrip("/").endswith("/Backup"), source)
                self.assertTrue(destination.rstrip("/").endswith("/Backup"), destination)
                self.assertNotEqual(source, destination)

    def test_the_pass_is_additive_and_keeps_no_overwrite_store(self) -> None:
        # The NAS Backup already holds sd-backups/ history the USB disk does
        # not have; an exact mirror would delete it on its first pass. The
        # operator wants no "replaced" folder on the NAS (2026-09-26).
        # The snapshot copy and the bulk copy are two jobs (sd:10899).
        # The example snapshot job hands its copy to sd-backup-publish.sh
        # (sd:13528), so the script carries the flag for it.
        publish = (MIRROR_SYNC.parent / "sd-backup-publish.sh").read_text()
        self.assertIn("export MIRROR_SYNC_ADDITIVE=1", publish)
        self.assertNotIn("MIRROR_SYNC_BACKUP_ROOT", publish)
        _schedule, command = self.job("sd-db-backup", CRON_EXAMPLES)
        self.assertIn("sd-backup-publish.sh", command)
        for jobs, name in ((self.JOBS, "sd-db-backup"), (CRON_EXAMPLES, "mirror-sync-nas")):
            with self.subTest(job=f"{jobs.name}/{name}"):
                _schedule, command = self.job(name, jobs)
                self.assertIn("MIRROR_SYNC_ADDITIVE=1", command)
                self.assertNotIn("MIRROR_SYNC_BACKUP_ROOT", command)
                self.assertNotIn("replaced", command)
        _schedule, command = self.job("mirror-sync-nas", CRON_EXAMPLES)
        self.assertIn(f"MIRROR_SYNC_CONF={self.CONF_NAME} ", command)
        _schedule, command = self.job("sd-db-backup", CRON_EXAMPLES)
        self.assertNotIn("MIRROR_SYNC_CONF", command)

    def test_the_copy_runs_only_after_the_snapshot_succeeded(self) -> None:
        # A separate schedule does not order them: after a night asleep,
        # launchd runs missed jobs together at wake, and a copy could read a
        # snapshot directory that is not finished. `&&` in one job does.
        _schedule, command = self.job("sd-db-backup")
        snapshot = command.index("bin/sd")
        preflight = command.index("--preflight-only")
        copy = command.index("mirror-sync.sh")
        self.assertLess(snapshot, preflight)
        self.assertLess(preflight, copy)
        self.assertIn(" && ", command[snapshot:preflight])
        self.assertIn(" && ", command[preflight:copy])

    def test_an_additive_pass_leaves_what_only_the_destination_holds(self) -> None:
        work = Path(tempfile.mkdtemp(prefix="nas-copy-test-"))
        self.addCleanup(shutil.rmtree, work, True)
        source = work / "local" / "Backup"
        (source / "sd-backups" / "2026-09-27").mkdir(parents=True)
        (source / "sd-backups" / "2026-09-27" / "sd.db").write_text("tonight\n")
        nas = work / "nas"
        (nas / "Backup" / "sd-backups" / "2026-09-20").mkdir(parents=True)
        (nas / "Backup" / "sd-backups" / "2026-09-20" / "sd.db").write_text("last week\n")
        (nas / "Backup" / "only-on-nas").mkdir()
        conf = work / "pairs.conf"
        conf.write_text(f"{source}|{nas}/Backup\n")

        run = subprocess.run(["/bin/sh", str(MIRROR_SYNC), "sync"], capture_output=True, text=True,
                             env={**{k: v for k, v in os.environ.items() if k != "MIRROR_SYNC_BACKUP_ROOT"},
                                  "MIRROR_SYNC_CONF": str(conf), "MIRROR_SYNC_ADDITIVE": "1"})

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual((nas / "Backup/sd-backups/2026-09-27/sd.db").read_text(), "tonight\n")
        self.assertEqual((nas / "Backup/sd-backups/2026-09-20/sd.db").read_text(), "last week\n")
        self.assertTrue((nas / "Backup" / "only-on-nas").is_dir())

    def test_a_lock_rsync_cannot_open_does_not_fail_the_copy(self) -> None:
        # sd:6048: on 2026-10-24 02:47 MDT rsync's open of a runner journal
        # lock in the new snapshot failed, and the night's copy failed with
        # it. The pair's excludes keep locks out; the run records stay.
        for conf in self.CONFS:
            with self.subTest(conf=conf.name):
                work = Path(tempfile.mkdtemp(prefix="nas-copy-test-"))
                self.addCleanup(shutil.rmtree, work, True)
                source = work / "local" / "Backup"
                journal = source / "sd-backups" / "2026-10-24" / "runner-journal"
                journal.mkdir(parents=True)
                (journal.parent / "sd.db").write_text("tonight\n")
                (journal / "0123456789abcdef0123456789abcdef.json").write_text("{}\n")
                lock = journal / "0123456789abcdef0123456789abcdef.lock"
                lock.write_bytes(b"")
                lock.chmod(0)
                nas = work / "nas" / "Backup"
                nas.mkdir(parents=True)
                # The bulk pair may leave sd-backups out: the nightly job
                # copies it itself with the same lock exclude (sd:9070).
                excludes = [",".join(e for e in field.split(",") if e != "/sd-backups")
                            for field in _pairs(conf)[0][2:]]
                pairs = work / "pairs.conf"
                pairs.write_text("|".join([str(source), str(nas), *excludes]) + "\n")

                run = subprocess.run(
                    ["/bin/sh", str(MIRROR_SYNC), "sync"], capture_output=True, text=True,
                    env={**{k: v for k, v in os.environ.items() if k != "MIRROR_SYNC_BACKUP_ROOT"},
                         "MIRROR_SYNC_CONF": str(pairs), "MIRROR_SYNC_ADDITIVE": "1"})

                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                copied = nas / "sd-backups" / "2026-10-24" / "runner-journal"
                self.assertTrue((copied / "0123456789abcdef0123456789abcdef.json").is_file())
                self.assertEqual(sorted(copied.glob("*.lock")), [])


class WriterPreflight(unittest.TestCase):
    """Both writers ask the root's question before they write, not after.

    The verifier rejecting a local root protects the morning report. It does
    not protect the night: a mount point with nothing mounted on it is an
    ordinary local directory, and a pass that finds one writes the whole
    backup onto the boot disk and reports success. These read a neutral
    fixture job in tests/fixtures/jobs, the shape the real, local job has to
    keep: a preflight nothing calls is no preflight.
    """

    JOBS = FIXTURE_JOBS

    def command(self, job: str, **environment: str) -> str:
        run = subprocess.run(
            ["/bin/bash", "-c", f'. "{self.JOBS / (job + ".job")}"; printf "%s" "$JOB_COMMAND"'],
            capture_output=True, text=True,
            env=dict(os.environ, ROOT=str(self.JOBS.parent), **environment),
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout

    def test_the_snapshot_names_the_directory_it_writes_into(self) -> None:
        env = {key: value for key, value in os.environ.items() if key != "SD_DB_BACKUP_DESTINATION"}
        run = subprocess.run(
            ["/bin/bash", "-c",
             f'. "{self.JOBS / "sd-db-backup.job"}"; printf "%s" "$JOB_COMMAND"'],
            capture_output=True, text=True, env=dict(env, ROOT=str(self.JOBS.parent)),
        )

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('--destination "/Volumes/change-me-backup-disk/Backup/sd-backups"', run.stdout)

    def test_the_snapshot_checks_the_disk_before_it_writes_anything(self) -> None:
        # /Volumes/change-me-backup-disk with the disk detached is a directory on the boot
        # disk. sd-db asks before it writes; the job has to pass the flag.
        env = {key: value for key, value in os.environ.items() if key != "SD_DB_BACKUP_DESTINATION"}
        run = subprocess.run(
            ["/bin/bash", "-c",
             f'. "{self.JOBS / "sd-db-backup.job"}"; printf "%s" "$JOB_COMMAND"'],
            capture_output=True, text=True, env=dict(env, ROOT=str(self.JOBS.parent)),
        )

        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("--require-mount /Volumes/change-me-backup-disk", run.stdout)

    def test_an_operator_who_names_the_destination_is_not_second_guessed(self) -> None:
        # The override is documented for a machine whose disk is mounted
        # elsewhere and for a one-off run to a local path. Somebody who says
        # where the snapshot goes has already answered the question.
        command = self.command("sd-db-backup", SD_DB_BACKUP_DESTINATION="/tmp/somewhere")

        self.assertNotIn("--require-mount", command)
        self.assertIn("/tmp/somewhere", command)
        # A promoted satellite names its own root (sd:4048); its nightly
        # snapshot still has to leave the machine, as the hourly one does.
        self.assertIn("--preflight-only", command)
        self.assertIn("mirror-sync.sh", command)

    def test_an_empty_nas_folder_takes_the_snapshot_only(self) -> None:
        # A one-off or a test says so with an empty NAS folder, as the hourly job does.
        command = self.command("sd-db-backup", SD_DB_BACKUP_DESTINATION="/tmp/somewhere", SD_DB_BACKUP_NAS_FOLDER="")

        self.assertIn("/tmp/somewhere", command)
        self.assertNotIn("mirror-sync.sh", command)
        self.assertNotIn("--preflight-only", command)

    def test_the_nas_copy_checks_the_share_before_it_writes_anything(self) -> None:
        command = self.command("sd-db-backup")

        self.assertIn("--preflight-only", command)
        self.assertLess(command.index("--preflight-only"), command.index("mirror-sync.sh"), command)
        self.assertIn(" && ", command[command.index("--preflight-only"):command.index("mirror-sync.sh")])
        # The default root, Backup, is judged, and so is the directory the
        # copy writes into. There is no overwrite store beside it any more.
        self.assertNotIn("--root", command)
        self.assertIn("--destination /Volumes/Offsite/Backup ", command)
        self.assertNotIn("Backup-replaced", command)


class BackupRootIdentity(unittest.TestCase):
    """The root must be served by another machine, and by the expected one.

    A different filesystem is not enough: an attached USB disk is one, and
    it is lost in the fire, theft or spilled drink that the off-machine copy
    exists to survive. Only the mount table says which machine serves the
    bytes, so these state a mount table and ask what the check makes of it.
    """

    def setUp(self) -> None:
        self.verifier = _load_verifier()
        self.work = Path(tempfile.mkdtemp(prefix="backup-root-test-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.point = self.verifier._mount_point(self.work)
        self.expected = "192.0.2.10/Offsite"
        # The preflight asks the pack's `sd db fence` (sd:4010); this stub
        # answers FENCE_RC, the holder when unset, and logs each call.
        pack = self.work / "pack"
        (pack / "bin").mkdir(parents=True)
        (pack / "bin" / "sd").write_text(
            '#!/bin/sh\n[ "$1 $2" = "db fence" ] || exit 2\necho fence >> "$FENCE_LOG"\n'
            'echo "${FENCE_LINE:-holder: this machine holds the hub role}"\nexit "${FENCE_RC:-0}"\n')
        (pack / "bin" / "sd").chmod(0o755)
        self.fence_log = self.work / "fence.log"
        # promote's marker lives under XDG_STATE_HOME; never the real one.
        self.patch_env = unittest.mock.patch.dict(
            os.environ, {"SD_PACK_ROOT": str(pack), "FENCE_LOG": str(self.fence_log),
                         "XDG_STATE_HOME": str(self.work / "state")})
        self.patch_env.start()
        self.addCleanup(self.patch_env.stop)

    def check(self, device: str, options: str, expected: str | None = None):
        report = self.verifier.Report()
        table = f"{device} on {self.point} ({options})\n"
        passed = self.verifier._off_machine(
            self.work,
            self.expected if expected is None else expected,
            report,
            table=table,
        )
        return passed, report

    def test_a_usb_disk_at_the_backup_root_is_not_off_the_machine(self) -> None:
        passed, report = self.check("/dev/disk4s1", "exfat, local, nodev, nosuid")

        self.assertFalse(passed)
        self.assertTrue(any("exfat" in failure and "attached to this machine" in failure
                            for failure in report.failures), report.failures)

    def test_a_disk_image_at_the_backup_root_is_not_off_the_machine(self) -> None:
        # A `Backup.dmg` mounted over the share's path is the same trap with
        # a different filesystem name, and it dies with the machine too.
        passed, report = self.check("/dev/disk9s1", "apfs, local, nodev, nosuid")

        self.assertFalse(passed)
        self.assertTrue(any("apfs" in failure for failure in report.failures), report.failures)

    def test_another_nas_mounted_at_the_backup_root_is_not_the_backup_share(self) -> None:
        # A network share proves another machine holds the bytes. It does not
        # prove it is the machine the backups were written to.
        passed, report = self.check("//guest@198.51.100.9/Someone-Else", "smbfs, nodev, nosuid")

        self.assertFalse(passed)
        self.assertTrue(any("expected share" in failure for failure in report.failures),
                        report.failures)

    def test_a_server_whose_address_merely_contains_the_expected_one_is_refused(self) -> None:
        # `192.0.2.100` contains `192.0.2.10`. A search for the expected
        # text accepts it, and it is a different machine's disk.
        passed, report = self.check("//user@192.0.2.100/Offsite", "smbfs, nodev")

        self.assertFalse(passed)
        self.assertTrue(any("expected share" in failure for failure in report.failures),
                        report.failures)

    def test_a_share_whose_name_merely_starts_with_the_expected_one_is_refused(self) -> None:
        # `Offsite-old` is a different share on the right server, and
        # it is where last year's backups went.
        passed, report = self.check("//user@192.0.2.10/Offsite-old", "smbfs, nodev")

        self.assertFalse(passed)
        self.assertTrue(any("expected share" in failure for failure in report.failures),
                        report.failures)

    def test_the_expected_share_is_accepted(self) -> None:
        passed, report = self.check(
            "//nasuser;token@192.0.2.10/Offsite", "smbfs, nodev, nosuid")

        self.assertTrue(passed, report.failures)
        self.assertEqual(report.failures, [])

    def test_an_unlisted_mount_point_is_not_off_the_machine(self) -> None:
        # The mount table is what the answer rests on. If it does not name the
        # root's mount, nothing has been shown, and nothing is what is said.
        report = self.verifier.Report()
        passed = self.verifier._off_machine(
            self.work, self.expected, report,
            table=f"//token@192.0.2.10/Offsite on {self.point}-elsewhere (smbfs)\n")

        self.assertFalse(passed)
        self.assertTrue(any("mount table does not list" in failure
                            for failure in report.failures), report.failures)

    def test_an_unset_root_fails_by_naming_its_variable(self) -> None:
        # There is no built-in root: a hardcoded mount that exists on no
        # machine failed every call that omitted --root (sd:2048).
        config = self.work / "config"
        (config / "mirror-sync").mkdir(parents=True)
        environment = {key: value for key, value in os.environ.items()
                       if key != "OFFSITE_VERIFY_ROOT"}
        environment["SYSTEM_TOOLS_CONFIG"] = str(config)
        result = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only"],
            capture_output=True, text=True, env=environment,
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("OFFSITE_VERIFY_ROOT is not set", result.stderr)
        self.assertNotIn("/Volumes/Offsite", result.stdout + result.stderr)

    def test_the_preflight_stops_before_the_rest_of_the_run(self) -> None:
        # A writer needs the root's answer before it writes, not the whole
        # verification pass, so the flag has to end the run where the root
        # checks end -- and still refuse a local root.
        local = self.work / "Backup"
        local.mkdir()
        allowed = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(local)],
            capture_output=True, text=True,
        )
        refused = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--root", str(local)],
            capture_output=True, text=True,
        )

        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertNotIn("sd-backups", allowed.stdout)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("attached to this machine", refused.stderr)

    def test_a_fenced_machine_writes_no_backup(self) -> None:
        # A returning old hub runs the same backup jobs; its NAS copy would
        # land beside the promoted hub's (sd:4010). `sd-db fence` exiting 1,
        # or anything but 0, refuses the preflight, so the job writes nothing.
        local = self.work / "Backup"
        local.mkdir()
        runs = {}
        for rc in ("1", "2"):
            runs[rc] = subprocess.run(
                [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
                 "--root", str(local)],
                capture_output=True, text=True,
                env={**os.environ, "FENCE_RC": rc,
                     "FENCE_LINE": "elsewhere: sd.hub_name names hub.example.test"},
            )

        for rc, result in runs.items():
            self.assertEqual(result.returncode, 1, rc + result.stdout + result.stderr)
            self.assertIn(f"sd-db fence exited {rc}: elsewhere: sd.hub_name names hub.example.test",
                          result.stderr)
        self.assertEqual("fence\nfence\n", self.fence_log.read_text())

    def test_a_fence_that_cannot_run_refuses_the_preflight(self) -> None:
        # No bin/sd is no answer, and no answer is not a pass.
        local = self.work / "Backup"
        local.mkdir()
        result = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(local)],
            capture_output=True, text=True,
            env={**os.environ, "SD_PACK_ROOT": str(self.work / "no-pack")},
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot ask", result.stderr)

    def test_an_unfinished_promotion_writes_no_backup(self) -> None:
        # promote --apply keeps its marker at the hold step while it cannot
        # list a NAS root, so today's names there are not held (sd:4012); a
        # copy then could overwrite one. The copies wait for the rerun.
        local = self.work / "Backup"
        local.mkdir()
        marker = self.work / "state" / "sd" / "promote-intent"
        marker.parent.mkdir(parents=True)
        marker.write_text("step=hold\n")
        result = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(local)],
            capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"a promotion has not finished: {marker} exists; rerun machine-setup.sh promote --apply",
                      result.stderr)

    def test_the_holder_passes_the_fence(self) -> None:
        local = self.work / "Backup"
        local.mkdir()
        result = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(local)],
            capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok    sd-db fence: holder", result.stdout)

    def test_a_write_destination_linked_off_the_share_is_refused(self) -> None:
        # The root can be the NAS while `sd-backups` under it is a link to
        # local storage: the preflight passes, the snapshot lands on the Mac,
        # and every later check follows the same link and agrees.
        root = self.work / "Backup"
        (root / "elsewhere").mkdir(parents=True)
        local = self.work / "local-snapshots"
        local.mkdir()
        destination = root / "sd-backups"
        destination.symlink_to(local)

        refused = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(root), "--destination", str(destination)],
            capture_output=True, text=True,
        )
        accepted = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(root), "--destination", str(root / "elsewhere")],
            capture_output=True, text=True,
        )

        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("outside", refused.stderr)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)

    def test_a_write_destination_the_writer_will_create_is_judged_by_its_parent(self) -> None:
        # The first run has no `sd-backups` yet. Judging a path that is not
        # there by the parent the writer will create it in is the difference
        # between checking the first night and checking none of it.
        root = self.work / "Backup"
        root.mkdir()

        accepted = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(root), "--destination", str(root / "sd-backups")],
            capture_output=True, text=True,
        )
        refused = subprocess.run(
            [sys.executable, str(OFFSITE_VERIFY), "--preflight-only", "--allow-local-root",
             "--root", str(root), "--destination", str(self.work / "not-the-share" / "new")],
            capture_output=True, text=True,
        )

        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("outside", refused.stderr)

    def test_a_linux_mount_line_is_read_too(self) -> None:
        # Linux writes the type after the mount point rather than inside the
        # parentheses. Misreading it would call every root unknown.
        entries = self.verifier._mount_entries(
            "/dev/sda1 on /mnt/backup type ext4 (rw,relatime)\n")

        self.assertEqual(entries["/mnt/backup"], ("/dev/sda1", "ext4"))


class NasFullCopy(unittest.TestCase):
    """nas-full-copy.sh: the nightly additive copy of one disk to the NAS (sd:3990).

    The script lived in the config folder, which holds values only; it now
    ships here and reads its two volumes from the environment or
    <config>/mirror-sync/.env. rsync, timeout, caffeinate and the notifier are
    stubs, so no case copies a file or asks the real mount table.
    """

    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="nas-full-copy-test-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.src = self.work / "src"
        self.dst = self.work / "dst"
        self.config = self.work / "config"
        self.state_home = self.work / "state-home"
        for folder in (self.src, self.dst, self.config / "mirror-sync"):
            folder.mkdir(parents=True)
        stubs = self.work / "stubs"
        stubs.mkdir()
        self.calls = self.work / "rsync-calls"
        self.notified = self.work / "notified"
        # STUB_RCS: one exit code per call, in order (sd:2268); STUB_RC after them.
        # STUB_DROP_SHARE: the call takes the share out of the mount table.
        # STUB_VANISH: the call removes that source path, as Google Drive does.
        # STUB_ERR: a call that exits non-zero prints it to stderr.
        # STUB_TERM_PARENT: the call sends TERM to the script, which stops it
        # before the cursor moves.
        # Each call's --files-from list is kept as rsync-calls.list<n>.
        self.stub(stubs / "rsync", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_CALLS"\n'
                                   'n=$(( $(wc -l < "$STUB_CALLS") ))\n'
                                   'for a; do case $a in --files-from=*) cp "${a#--files-from=}" "$STUB_CALLS.list$n";; esac; done\n'
                                   'set -- ${STUB_RCS:-} ""\nshift $(( n - 1 < $# - 1 ? n - 1 : $# - 1 ))\n'
                                   '[ -z "${STUB_DROP_SHARE:-}" ] || { grep -v smbfs "$STUB_MOUNTS" > "$STUB_MOUNTS.new"; '
                                   'mv "$STUB_MOUNTS.new" "$STUB_MOUNTS"; }\n'
                                   'code="${1:-${STUB_RC:-0}}"\n'
                                   '[ -z "${STUB_VANISH:-}" ] || rm -rf "$STUB_VANISH"\n'
                                   '[ "$code" -eq 0 ] || [ -z "${STUB_ERR:-}" ] || printf "%s\\n" "$STUB_ERR" >&2\n'
                                   '[ -z "${STUB_TERM_PARENT:-}" ] || kill -TERM "$PPID"\n'
                                   'exit "$code"\n')
        # The bounded marker check and prune is `timeout ... sh -c`.
        # STUB_PRUNE_SKIP: it exits with that code before it runs, a share that never answers.
        # STUB_PRUNE_RC: it runs, then exits with that code, a stall after the marker check.
        # STUB_PRUNE_MAKES: that folder appears first, after the run's own source check.
        self.stub(stubs / "timeout", '#!/bin/sh\nshift 2\n[ "$1" = sh ] || exec "$@"\n'
                                     '[ -z "${STUB_PRUNE_MAKES:-}" ] || mkdir -p "$STUB_PRUNE_MAKES"\n'
                                     '[ -z "${STUB_PRUNE_SKIP:-}" ] || exit "$STUB_PRUNE_SKIP"\n'
                                     '"$@"; rc=$?\nexit "${STUB_PRUNE_RC:-$rc}"\n')
        self.stub(stubs / "caffeinate", '#!/bin/sh\nshift\nexec "$@"\n')
        # `sd reports brief add ... <file>`: one line per call, then the brief's text, so a test reads both.
        self.stub(stubs / "sd", '#!/bin/sh\nfor last; do :; done\nprintf "%s\\n" "$*" >> "$STUB_NOTIFIED"\n'
                                'cat "$last" >> "$STUB_NOTIFIED.text"\nexit "${STUB_SD_RC:-0}"\n')
        self.stubs = stubs
        self.log_dir = self.src / "repo-storage/system/nas-full-copy"

    @staticmethod
    def stub(path: Path, text: str) -> None:
        path.write_text(text)
        path.chmod(0o755)

    def env(self, rc: int = 0, **extra: str | None) -> dict:
        env = {
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "HOME": str(self.work),
            "SYSTEM_TOOLS_CONFIG": str(self.config),
            "XDG_STATE_HOME": str(self.state_home),
            "NAS_COPY_SRC": str(self.src),
            "NAS_COPY_DST": str(self.dst),
            "NAS_COPY_RSYNC": str(self.stubs / "rsync"),
            "NAS_COPY_TIMEOUT": str(self.stubs / "timeout"),
            "STUB_NOTIFIED": str(self.notified),
            "NAS_COPY_SKIP_MOUNT_CHECK": "1",
            "NAS_COPY_HOUR": "23",
            "NAS_COPY_SECONDS": "3600",
            "NAS_COPY_RETRY_WAIT": "0",
            "STUB_CALLS": str(self.calls),
            "STUB_RC": str(rc),
            **extra,
        }
        return {key: value for key, value in env.items() if value is not None}

    def run_copy(self, *args: str, rc: int = 0, **extra: str | None) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(NAS_FULL_COPY), *(args or ("run",))], env=self.env(rc, **extra),
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)

    def attempts(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def test_no_timeout_named_takes_the_first_this_machine_has(self) -> None:
        """sd:15779: Homebrew's coreutils links `gtimeout` alone once the system ships `/usr/bin/timeout`, so the one
        default path was gone and every night refused. With no NAS_COPY_TIMEOUT the run takes one the machine has."""
        (self.src / "a.txt").write_text("a")
        done = self.run_copy(NAS_COPY_TIMEOUT=None)
        self.assertNotIn("missing", done.stdout + done.stderr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.attempts(), 1)

    def lists(self) -> list[list[str]]:
        """Each rsync call's --files-from names, NUL-separated (rsync -0)."""
        out = []
        for n in range(1, self.attempts() + 1):
            listed = Path(f"{self.calls}.list{n}")
            out.append([name for name in listed.read_bytes().decode().split("\0") if name] if listed.exists() else [])
        return out

    def tree(self, *names: str) -> None:
        for name in names:
            (self.src / name).parent.mkdir(parents=True, exist_ok=True)
            (self.src / name).write_text(name)

    @property
    def state_dir(self) -> Path:
        return self.state_home / "system/mirror-sync/nas-full-copy"

    def test_no_argument_prints_usage_and_help_exits_zero(self) -> None:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.work)}
        bare = subprocess.run(["sh", str(NAS_FULL_COPY)], env=env, capture_output=True, text=True)
        self.assertEqual(bare.returncode, 1)
        self.assertIn("usage: nas-full-copy.sh run|help", bare.stderr)
        helped = subprocess.run(["sh", str(NAS_FULL_COPY), "--help"], env=env, capture_output=True, text=True)
        self.assertEqual(helped.returncode, 0)
        self.assertIn("NAS_COPY_SRC", helped.stdout)

    def test_a_missing_volume_names_the_variable_and_both_remedies(self) -> None:
        result = self.run_copy(NAS_COPY_DST=None)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("NAS_COPY_DST is not set", result.stderr)
        self.assertIn("local-mirror-sync/.env.example", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_the_volumes_come_from_the_tools_env_file(self) -> None:
        (self.config / "mirror-sync/.env").write_text(f'NAS_COPY_SRC="{self.src}"\nNAS_COPY_DST="{self.dst}"\n')
        result = self.run_copy(NAS_COPY_SRC=None, NAS_COPY_DST=None)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"{self.src}/ {self.dst}/", self.calls.read_text())

    def test_outside_the_window_it_skips_without_copying(self) -> None:
        result = self.run_copy(NAS_COPY_HOUR="12")
        self.assertEqual(result.returncode, 0)
        self.assertIn("skipped: 12h is outside", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_an_unmounted_volume_is_refused(self) -> None:
        result = self.run_copy(NAS_COPY_SKIP_MOUNT_CHECK=None)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"refused: {self.src} is not mounted", result.stdout)
        self.assertFalse(self.calls.exists())

    def mount_table(self, *lines: str) -> None:
        self.stub(self.stubs / "mount", "#!/bin/sh\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF\n")

    def test_a_volume_path_is_matched_literally_against_the_mount_table(self) -> None:
        # A "." in the path stood for any character: Backup.NAS matched the mounted BackupXNAS.
        dst = self.work / "Backup.NAS"
        self.mount_table(f"/dev/disk1s1 on {self.src} (apfs, local, journaled)",
                         f"//host/share on {self.work}/BackupXNAS (smbfs, nodev, nosuid)")
        result = self.run_copy(NAS_COPY_SKIP_MOUNT_CHECK=None, NAS_COPY_DST=str(dst))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"refused: {dst} is not mounted", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_a_volume_that_is_in_the_mount_table_is_copied(self) -> None:
        dst = self.work / "Backup.NAS"
        dst.mkdir()  # a mounted share exists
        self.mount_table(f"/dev/disk1s1 on {self.src} (apfs, local, journaled)",
                         f"//host/share on {dst} (smbfs, nodev, nosuid)")
        result = self.run_copy(NAS_COPY_SKIP_MOUNT_CHECK=None, NAS_COPY_DST=str(dst))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.calls.exists())

    def test_rsync_is_additive_and_keeps_no_owners_or_modes(self) -> None:
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.calls.read_text().split()
        self.assertIn("-lt", call)
        self.assertEqual([flag for flag in call if flag.startswith("--delete")], [])
        self.assertTrue(self.log_dir.is_dir(), "the per-file logs sit on the source disk")

    def test_rsync_copies_the_listed_names_and_recurses_into_none(self) -> None:
        """sd:7088: one -r run from the top looked up all 2.29M entries over
        SMB, about 14 h, and every night restarted at the top: no run since
        2026-10-17 got past 30% of the tree. Each rsync now copies a list."""
        self.tree("a", "d/b", ".Trashes/t", ".fseventsd/f", "repo-storage/system/nas-full-copy/old.log")
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = self.calls.read_text().split()
        self.assertEqual([word for word in call if word.startswith("-r")], [])
        self.assertIn("-0", call)
        self.assertEqual(self.lists(), [["a", "d", "d/b", "repo-storage", "repo-storage/system"]],
                         "volume folders and the log folder stay out")

    def test_an_overwritten_file_keeps_its_prior_bytes_under_versions(self) -> None:
        """sd:10993: the copy overwrote a changed vault attachment on the
        share and kept no earlier version; rsync now moves the old file
        into .versions/<run date>/ first. Runs the real rsync."""
        self.tree("vault/a.png", "same")
        (self.dst / "vault").mkdir()
        (self.dst / "vault/a.png").write_text("before")
        os.utime(self.dst / "vault/a.png", (0, 0))
        (self.dst / "same").write_text("same")
        os.utime(self.dst / "same", ns=(os.stat(self.src / "same").st_mtime_ns,) * 2)
        result = self.run_copy(NAS_COPY_RSYNC=self.real_rsync())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.dst / "vault/a.png").read_text(), "vault/a.png")
        dated = [path.name for path in (self.dst / ".versions").iterdir() if path.is_dir()]
        self.assertEqual(len(dated), 1, dated)
        self.assertRegex(dated[0], r"^\d{4}-\d{2}-\d{2}$")
        runs = list((self.dst / ".versions" / dated[0]).iterdir())
        self.assertEqual(len(runs), 1, runs)
        self.assertEqual((runs[0] / "vault/a.png").read_text(), "before")
        self.assertFalse((runs[0] / "same").exists(), "an unchanged file is not versioned")

    def real_rsync(self) -> str:
        real = shutil.which("rsync")
        # openrsync starts its receiver as `rsync` from PATH: not the stub.
        (self.stubs / "rsync").unlink()
        return real

    def test_a_second_run_the_same_date_keeps_the_first_runs_backup(self) -> None:
        """Review of sd:10993: one folder per date let the second run's
        backup of a file replace the first run's, the only older copy."""
        self.tree("f")
        (self.dst / "f").write_text("v0")
        os.utime(self.dst / "f", (0, 0))
        real = self.real_rsync()
        first = self.run_copy(NAS_COPY_RSYNC=real)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (self.src / "f").write_text("v2")
        os.utime(self.src / "f", (86400, 86400))
        second = self.run_copy(NAS_COPY_RSYNC=real)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        kept = sorted(path.read_text() for path in (self.dst / ".versions").glob("*/*/f"))
        self.assertEqual(kept, ["f", "v0"], "both earlier versions stay")

    def test_version_folders_older_than_30_days_are_pruned(self) -> None:
        versions = self.owned_versions()
        recent = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        for name in ("2000-01-01", recent, "keep-me"):
            (versions / name).mkdir(parents=True)
            (versions / name / "f").write_text(name)
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(path.name for path in versions.iterdir()),
                         [".nas-full-copy-versions", recent, "keep-me"])
        self.assertIn("pruned 1 version folders older than 30 days", result.stdout)
        call = self.calls.read_text().split()
        self.assertIn("--backup", call)
        self.assertTrue(any(word.startswith(f"--backup-dir={versions}/") for word in call), call)

    def stuck_folders(self) -> Path:
        """An old version folder on a share that keeps some folders (sd:16897).

        `rm` and `rmdir` refuse each folder whose name matches STUB_STUCK, as
        the share did, until it has another name. STUB_RM_KEEPS: `rm` removes
        nothing. STUB_MV_KILLS: the prune is killed right after a rename.
        """
        self.stub(self.stubs / "rm", '#!/bin/sh\ncase "$2" in */.versions/*) ;; *) exec /bin/rm "$@";; esac\n'
                                     '[ -z "${STUB_RM_KEEPS:-}" ] || exit 1\n'
                                     'find "$2" -type f -exec /bin/rm -f {} +\n'
                                     'find "$2" -depth -type d ! -name "$STUB_STUCK" -exec /bin/rmdir {} \\; 2>/dev/null\n'
                                     '[ ! -e "$2" ] || { echo "rm: $2: Directory not empty" >&2; exit 1; }\n')
        self.stub(self.stubs / "rmdir", '#!/bin/sh\ncase "${1##*/}" in $STUB_STUCK) '
                                        'echo "rmdir: $1: No such file or directory" >&2; exit 1;; esac\n'
                                        'exec /bin/rmdir "$@"\n')
        self.stub(self.stubs / "mv", '#!/bin/sh\n/bin/mv "$@" || exit\n'
                                     '[ -z "${STUB_MV_KILLS:-}" ] || kill -KILL "$PPID"\n')
        nested = self.owned_versions() / "2000-01-01/2000-01-01T230000-1/Backup Local"
        nested.mkdir(parents=True)
        (nested / "f").write_text("old")
        return nested

    def test_an_empty_folder_the_share_will_not_remove_is_renamed_first(self) -> None:
        """sd:16897: two nights the share kept one empty folder, and its
        parents with it; a rename, then rmdir, cleared it by hand."""
        self.stuck_folders()
        result = self.run_copy(STUB_STUCK="Backup Local")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([path.name for path in (self.dst / ".versions").iterdir()], [".nas-full-copy-versions"])
        self.assertIn("pruned 1 version folders", result.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION: nas-full-copy: a version", result.stdout)

    def test_a_version_folder_that_still_holds_a_file_stays_and_is_reported(self) -> None:
        nested = self.stuck_folders()
        result = self.run_copy(STUB_STUCK="Backup Local", STUB_RM_KEEPS="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((nested / "f").read_text(), "old")
        self.assertIn(f"not pruned: {self.dst}/.versions/2000-01-01\n", result.stdout)
        self.assertIn("SD_REPORT_ATTENTION: nas-full-copy: a version folder was not pruned", result.stdout)

    def test_a_folder_the_rename_does_not_free_gets_its_name_back(self) -> None:
        nested = self.stuck_folders()
        result = self.run_copy(STUB_STUCK="*")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(nested.parent.iterdir()), [nested])
        self.assertIn(f"not pruned: {self.dst}/.versions/2000-01-01\n", result.stdout)

    def test_a_prune_stopped_after_its_rename_is_finished_by_the_next_run(self) -> None:
        # The version folder itself is renamed beside the others: a name the
        # next prune does not match would stay on the share for good.
        self.stuck_folders()
        stopped = self.run_copy(STUB_STUCK="2000-01-01", STUB_MV_KILLS="1")
        self.assertIn("SD_REPORT_ATTENTION: nas-full-copy: the version prune timed out", stopped.stdout)
        self.assertFalse((self.dst / ".versions/2000-01-01").exists())
        self.assertEqual(len(list((self.dst / ".versions").iterdir())), 2, "the renamed folder is left")
        # The new name can stick as well: it is renamed once more.
        again = self.run_copy(STUB_STUCK="0000-00-00")
        self.assertEqual([path.name for path in (self.dst / ".versions").iterdir()], [".nas-full-copy-versions"])
        self.assertIn("pruned 1 version folders", again.stdout)

    def owned_versions(self) -> Path:
        versions = self.dst / ".versions"
        versions.mkdir()
        (versions / ".nas-full-copy-versions").write_text("")
        return versions

    def test_a_bad_keep_setting_is_refused_before_anything_is_pruned(self) -> None:
        # 999999999999 days put the cutoff in year 1993525 and pruned
        # yesterday's folder (review of sd:10993).
        recent = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        for keep in ("0", "007", "x", "1 2", "999999999999", "3651"):
            with self.subTest(keep=keep):
                shutil.rmtree(self.dst / ".versions", ignore_errors=True)
                self.forget_calls()
                (self.owned_versions() / recent).mkdir()
                result = self.run_copy(NAS_COPY_KEEP_VERSION_DAYS=keep)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("NAS_COPY_KEEP_VERSION_DAYS", result.stdout)
                self.assertTrue((self.dst / ".versions" / recent).is_dir())
                self.assertFalse(self.calls.exists())

    def test_a_versions_folder_this_copy_did_not_make_is_refused(self) -> None:
        """Review of sd:10993: a source's own .versions, copied to the share
        before, sat where the prune deletes dated folders."""
        (self.dst / ".versions/2000-01-01").mkdir(parents=True)
        (self.dst / ".versions/2000-01-01/f").write_text("mirrored data")
        result = self.run_copy()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused:", result.stdout)
        self.assertEqual((self.dst / ".versions/2000-01-01/f").read_text(), "mirrored data")
        self.assertFalse(self.calls.exists())

    def test_a_source_with_its_own_versions_folder_is_refused(self) -> None:
        self.tree(".versions/2000-01-01/f", "a")
        result = self.run_copy()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"refused: {self.src}/.versions", result.stdout)
        self.assertFalse(self.calls.exists())
        self.assertFalse((self.dst / ".versions").exists())

    def test_a_first_run_marks_the_versions_folder_as_its_own(self) -> None:
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.dst / ".versions/.nas-full-copy-versions").is_file())

    def test_a_share_that_refuses_the_marker_is_refused_and_left_clean(self) -> None:
        # A .versions left without its marker would refuse every later run.
        self.dst.chmod(0o555)
        self.addCleanup(self.dst.chmod, 0o755)
        result = self.run_copy()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused: could not create", result.stdout)
        self.assertFalse((self.dst / ".versions").exists())
        self.assertFalse(self.calls.exists())

    def test_a_first_run_stopped_before_the_marker_does_not_block_the_next(self) -> None:
        """Review round 3 of sd:10993: a stall between mkdir and the marker
        left an unmarked .versions, which refused every later run."""
        (self.dst / ".versions").mkdir()
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.dst / ".versions/.nas-full-copy-versions").is_file())
        self.assertTrue(self.calls.exists())

    def test_a_share_that_never_answers_the_marker_check_gets_no_copy(self) -> None:
        # rsync's --backup-dir would make an unmarked .versions, or write
        # into one that is not this copy's.
        for code in ("124", "137", "2"):
            with self.subTest(code=code):
                result = self.run_copy(STUB_PRUNE_SKIP=code)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("refused:", result.stdout)
                self.assertFalse(self.calls.exists())
                self.assertFalse((self.dst / ".versions").exists())
        again = self.run_copy()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_a_source_versions_folder_made_after_the_check_is_not_copied(self) -> None:
        # Copied, it would sit in the share's .versions, where the prune deletes.
        self.tree("a")
        result = self.run_copy(STUB_PRUNE_MAKES=str(self.src / ".Versions/2000-01-01"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([name for name in self.lists()[0] if "ersions" in name], [])
        self.assertIn("left out", (self.log_dir / sorted(p.name for p in self.log_dir.glob("*.err"))[0]).read_text())

    def test_a_source_versions_folder_in_another_case_is_refused(self) -> None:
        # A case-insensitive share folds .Versions into .versions.
        self.tree(".Versions/2000-01-01/f")
        result = self.run_copy()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused:", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_a_prune_the_share_stalls_is_bounded_and_the_copy_goes_on(self) -> None:
        """Review of sd:10993: the prune ran unbounded on the share, so a
        stalled NAS held the run past 05:00 before rsync's own bound."""
        self.owned_versions()
        result = self.run_copy(STUB_PRUNE_RC="124")
        self.assertIn("SD_REPORT_ATTENTION: nas-full-copy: the version prune timed out", result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.calls.exists(), "the copy still runs")

    def test_a_log_folder_outside_the_source_is_not_excluded(self) -> None:
        self.tree("repo-storage/system/nas-full-copy/x")
        result = self.run_copy(NAS_COPY_LOG_DIR=str(self.work / "logs"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repo-storage/system/nas-full-copy/x", self.lists()[0])

    def test_each_excluded_folder_stays_out_of_the_copy(self) -> None:
        """sd:8932: rsync timed out reading regenerable chunk files under one
        repo's output folder and failed the night; NAS_COPY_EXCLUDE leaves
        such folders out, by name, so a sibling sharing a prefix stays in."""
        self.tree("a", "r/out/chunks/1.zst", "r/out/chunks-keep", "skip/x", "skipped")
        result = self.run_copy(NAS_COPY_EXCLUDE="r/out/chunks/,skip")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.lists(), [["a", "r", "r/out", "r/out/chunks-keep", "repo-storage",
                                         "repo-storage/system", "skipped"]])

    def forget_calls(self) -> None:
        for path in self.work.glob("rsync-calls*"):
            path.unlink()

    def test_a_closed_window_resumes_after_the_last_copied_chunk(self) -> None:
        self.tree("a", "b", "c", "d")
        closed = self.run_copy(STUB_RCS="0 124", NAS_COPY_CHUNK="2")
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        self.assertIn("continues tomorrow night", closed.stdout)
        self.assertEqual(self.lists(), [["a", "b"], ["c", "d"]])
        self.forget_calls()
        resumed = self.run_copy(NAS_COPY_CHUNK="2")
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(self.lists(), [["c", "d"], ["repo-storage", "repo-storage/system"]],
                         "the next night starts at the chunk the window closed on")
        self.assertIn("complete:", resumed.stdout)
        self.assertEqual(len(self.notified.read_text().splitlines()), 1)

    def test_a_new_destination_starts_a_new_pass(self) -> None:
        """sd:8813: the cursor belongs to one source and destination; a copy
        retargeted mid-pass copies every name to the new share."""
        self.tree("a", "b", "c", "d")
        closed = self.run_copy(STUB_RCS="0 124", NAS_COPY_CHUNK="2")
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        self.forget_calls()
        other = self.work / "other-dst"
        other.mkdir()
        resumed = self.run_copy(NAS_COPY_CHUNK="2", NAS_COPY_DST=str(other))
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(self.lists()[0], ["a", "b"], "the new share gets the whole pass")
        self.assertIn("complete:", resumed.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "synced")

    def test_a_cursor_with_no_target_starts_a_new_pass(self) -> None:
        """A cursor no target file vouches for belongs to no known source
        and destination, so the run starts the pass over."""
        self.tree("a", "b", "c", "d")
        closed = self.run_copy(STUB_RCS="0 124", NAS_COPY_CHUNK="2")
        self.assertEqual(closed.returncode, 0, closed.stdout + closed.stderr)
        (self.state_dir / "target").unlink()
        self.forget_calls()
        resumed = self.run_copy(NAS_COPY_CHUNK="2")
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(self.lists()[0], ["a", "b"], "the pass starts at the top")

    def test_a_completed_pass_starts_the_next_at_the_top(self) -> None:
        self.tree("a", "b", "c")
        first = self.run_copy(NAS_COPY_CHUNK="2")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(self.lists(), [["a", "b"], ["c", "repo-storage"], ["repo-storage/system"]])
        self.assertEqual((self.state_dir / "state").read_text().strip(), "synced")
        self.forget_calls()
        second = self.run_copy(NAS_COPY_CHUNK="2")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.lists()[0], ["a", "b"])

    def test_a_retry_resumes_at_the_failed_chunk(self) -> None:
        self.tree("a", "b", "c", "d")
        result = self.run_copy(STUB_RCS="0 23 0", NAS_COPY_CHUNK="2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.lists(), [["a", "b"], ["c", "d"], ["c", "d"], ["repo-storage", "repo-storage/system"]])
        self.assertIn("complete:", result.stdout)

    def test_names_resume_in_byte_order_not_as_numbers_or_escapes(self) -> None:
        # awk compares "9" and "10" as numbers, and -v reads "\b" as an escape.
        self.tree("10", "9", "a\\b", "a\\c")
        self.run_copy(STUB_RCS="0 0 124", NAS_COPY_CHUNK="1")
        self.assertEqual(self.lists(), [["10"], ["9"], ["a\\b"]])
        self.forget_calls()
        self.run_copy(STUB_RCS="124", NAS_COPY_CHUNK="1")
        self.assertEqual(self.lists(), [["a\\b"]])
        self.forget_calls()
        (self.state_dir / "cursor").write_text("a\\b\n")
        self.run_copy(STUB_RCS="124", NAS_COPY_CHUNK="1")
        self.assertEqual(self.lists(), [["a\\c"]])

    def test_a_name_with_a_newline_is_one_entry(self) -> None:
        self.tree("a\nb")
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("a\nb", self.lists()[0])

    def test_a_name_with_a_0x01_byte_is_left_out_and_logged(self) -> None:
        """sd:7136: a newline travels as 0x01, so a name that held 0x01 came
        back with a newline: "a\\x01b" and "a\\nb" became one name twice."""
        self.tree("a\x01b", "a\nb", "c", "d\x01e/f")
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.lists(), [["a\nb", "c", "repo-storage", "repo-storage/system"]],
                         "a 0x01 name and a 0x01 folder's contents stay out")
        [err] = self.log_dir.glob("*.err")
        text = err.read_text()
        self.assertIn("left out 2 names that hold a 0x01 byte", text)
        self.assertIn("./a^Ab", text)

    def test_a_symlink_to_nothing_is_left_out_and_logged(self) -> None:
        """sd:7185: openrsync stats each --files-from name through its link,
        so one link to a missing target failed every chunk it was in."""
        self.tree("a", "c")
        (self.src / "dead").symlink_to(self.work / "missing")
        (self.src / "live").symlink_to("a")
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.lists(), [["a", "c", "live", "repo-storage", "repo-storage/system"]],
                         "a link to nothing stays out; a working link stays in")
        [err] = self.log_dir.glob("*.err")
        text = err.read_text()
        self.assertIn("left out 1 links whose target is missing", text)
        self.assertIn("./dead", text)

    def vanish(self, name: str, line: str, rc: int = 23, **extra: str | None) -> subprocess.CompletedProcess:
        """A copy of a, b, c in chunks of 2 whose first rsync finds name gone."""
        self.tree("a", "b", "c")
        return self.run_copy(STUB_RCS=str(rc), NAS_COPY_CHUNK="2", STUB_VANISH=str(self.src / name),
                             STUB_ERR=line, **extra)

    def test_a_file_that_vanished_before_its_chunk_is_logged_and_the_pass_goes_on(self) -> None:
        """sd:7321: a Google Drive file gone between the listing and its
        chunk made openrsync exit 23; every retry failed the same chunk, and
        the job exited 1 (alert #7150, 2026-11-01). openrsync copies the
        rest of the chunk, so the cursor moves past it."""
        result = self.vanish("b", "rsync(4228): error: b: stat: No such file or directory")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("complete:", result.stdout)
        self.assertNotIn("retry", result.stdout)
        self.assertEqual(self.lists(), [["a", "b"], ["c", "repo-storage"], ["repo-storage/system"]])
        self.assertIn("1 names vanished", result.stdout)
        [err] = self.log_dir.glob("*.err")
        text = err.read_text()
        self.assertIn("vanished before rsync read them, left for the next pass: 1 names", text)
        self.assertIn("\nb\n", text)

    def test_rsync_exit_24_is_a_copied_chunk_and_names_the_vanished_files(self) -> None:
        """rsync's own code for "some files vanished before they could be
        transferred"."""
        result = self.vanish("b", f'file has vanished: "{self.src}/b"', rc=24)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("complete:", result.stdout)
        self.assertNotIn("retry", result.stdout)
        self.assertEqual(self.attempts(), 3)
        [err] = self.log_dir.glob("*.err")
        self.assertIn("left for the next pass: 1 names\nb\n", err.read_text())

    def test_a_vanished_file_beside_another_error_still_fails(self) -> None:
        """Never hide a read error: the file is still there to copy."""
        line = "rsync(1): error: b: stat: No such file or directory\nrsync(1): error: a: read: Input/output error"
        result = self.vanish("b", line, rc=23, STUB_RC="23")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED rc=23", result.stdout)
        self.assertFalse((self.state_dir / "cursor").exists(), "the cursor never moved")

    def test_a_stat_error_for_a_file_the_source_still_holds_fails(self) -> None:
        """Evidence class: the error names b, but b is still on the source."""
        result = self.vanish("nothing", "rsync(1): error: b: stat: No such file or directory", STUB_RC="23")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED rc=23", result.stdout)
        self.assertFalse((self.state_dir / "cursor").exists())

    def test_a_stat_error_for_a_name_outside_the_chunk_fails(self) -> None:
        """Evidence class: zz is gone, but it is not one of this chunk's names."""
        result = self.vanish("nothing", "rsync(1): error: zz: stat: No such file or directory", STUB_RC="23")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED rc=23", result.stdout)

    def test_exit_23_with_no_error_line_still_fails(self) -> None:
        """Failures class: an exit 23 that names nothing is unknown, not a pass."""
        result = self.vanish("b", "", STUB_RC="23")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED rc=23", result.stdout)

    def test_a_stop_after_a_vanished_chunk_copies_it_again_next_run(self) -> None:
        """Steps class: a TERM between the rsync and the cursor move leaves the
        cursor; the next run lists the source again without the gone file."""
        stopped = self.vanish("b", "rsync(1): error: b: stat: No such file or directory", STUB_TERM_PARENT="1")
        self.assertEqual(stopped.returncode, 143, stopped.stdout + stopped.stderr)
        self.assertFalse((self.state_dir / "cursor").exists(), "the cursor never moved")
        self.forget_calls()
        resumed = self.run_copy(NAS_COPY_CHUNK="2")
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(self.lists()[0], ["a", "c"])
        self.assertIn("complete:", resumed.stdout)

    def test_a_cursor_past_the_last_name_completes_the_pass(self) -> None:
        """The tree shrank below the saved cursor."""
        self.tree("a")
        self.assertEqual(self.run_copy().returncode, 0)
        (self.state_dir / "cursor").write_text("zz\n")
        self.forget_calls()
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 0)
        self.assertIn("complete:", result.stdout)
        self.assertFalse((self.state_dir / "cursor").exists(), "the next pass starts at the top")

    def test_a_source_that_cannot_be_listed_is_a_failure_not_a_pass(self) -> None:
        self.tree("a", "locked/x")
        (self.src / "locked").chmod(0)
        self.addCleanup((self.src / "locked").chmod, 0o755)
        result = self.run_copy()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED", result.stdout)
        self.assertNotIn("complete:", result.stdout)
        self.assertEqual(self.attempts(), 0)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "incomplete")

    def test_state_and_lock_sit_in_the_state_folder_not_the_config_folder(self) -> None:
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "synced")
        self.assertFalse(list((self.config / "mirror-sync").rglob("state")))
        self.assertFalse((self.state_dir / "lock").exists(), "the lock goes with the run")

    def test_a_completed_run_after_an_incomplete_one_notifies_once(self) -> None:
        first = self.run_copy()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(len(self.notified.read_text().splitlines()), 1)
        again = self.run_copy()
        self.assertEqual(again.returncode, 0)
        self.assertEqual(len(self.notified.read_text().splitlines()), 1, "a later complete run stays quiet")

    def test_the_completion_is_a_brief_in_the_workflow_database_not_a_push(self) -> None:
        result = self.run_copy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [call] = self.notified.read_text().splitlines()
        # The script's own env, so its zone and the test's agree when a caller sets TZ.
        day = subprocess.run(["date", "+%Y-%m-%d"], env=self.env(), capture_output=True, text=True,
                             check=True).stdout.strip()
        self.assertTrue(call.startswith(f"reports brief add --belongs-to {FOLDER.parent} --replace "), call)
        self.assertTrue(call.endswith(f"/{day} - NAS Full Copy.md"), call)
        text = Path(f"{self.notified}.text").read_text()
        self.assertTrue(text.startswith("---\njob: nas-full-copy\n---\n"), text)
        self.assertIn(f"{self.src} is fully copied to {self.dst}", text)

    def test_a_brief_that_cannot_be_filed_asks_for_a_person(self) -> None:
        result = self.run_copy(STUB_SD_RC="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SD_REPORT_ATTENTION: nas-full-copy: the completed copy's brief was not filed", result.stdout)

    def test_a_window_that_closes_is_incomplete_and_the_next_complete_run_notifies(self) -> None:
        closed = self.run_copy(rc=124)
        self.assertEqual(closed.returncode, 0)
        self.assertIn("continues tomorrow night", closed.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "incomplete")
        self.assertFalse(self.notified.exists())
        self.run_copy()
        self.assertEqual(len(self.notified.read_text().splitlines()), 1)

    def test_an_rsync_error_fails_the_job_and_stays_incomplete(self) -> None:
        self.run_copy()
        failed = self.run_copy(rc=23)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("FAILED rc=23", failed.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "incomplete")

    def test_a_failed_rsync_is_retried_and_a_good_retry_completes(self) -> None:
        """sd:2268: an SMB stall at 00:08 on 2026-10-17 failed rsync, and the
        night's last five hours went unused. A retry runs for what is left."""
        result = self.run_copy(STUB_RCS="23 0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 2)
        self.assertIn("rsync failed rc=23; retry 1 of 3", result.stdout)
        self.assertIn("complete:", result.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "synced")
        self.assertEqual(len(list(self.log_dir.glob("*.log"))), 2, "each attempt keeps its own log")
        self.assertEqual(len(list(self.log_dir.glob("*.err"))), 2, "each attempt keeps its own errors")

    def test_a_retry_the_window_closes_on_continues_tomorrow(self) -> None:
        result = self.run_copy(STUB_RCS="23 124")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 2)
        self.assertIn("continues tomorrow night", result.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "incomplete")

    def test_three_failed_retries_fail_the_job_as_before(self) -> None:
        result = self.run_copy(rc=23)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 4, "one run and three retries")
        self.assertIn("retry 3 of 3", result.stdout)
        self.assertNotIn("retry 4", result.stdout)
        self.assertIn("FAILED rc=23", result.stdout)
        self.assertEqual((self.state_dir / "state").read_text().strip(), "incomplete")

    def test_no_retry_when_the_wait_leaves_300s_or_less(self) -> None:
        result = self.run_copy(rc=23, NAS_COPY_SECONDS="400", NAS_COPY_RETRY_WAIT="150")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 1)
        self.assertIn("FAILED rc=23", result.stdout)

    def test_a_share_gone_before_a_retry_is_refused(self) -> None:
        dst = self.work / "Backup.NAS"
        dst.mkdir()  # a mounted share exists
        mounts = self.work / "mounts"
        mounts.write_text(f"/dev/disk1s1 on {self.src} (apfs, local, journaled)\n"
                          f"//host/share on {dst} (smbfs, nodev, nosuid)\n")
        self.stub(self.stubs / "mount", f"#!/bin/sh\ncat '{mounts}'\n")
        result = self.run_copy(rc=23, NAS_COPY_SKIP_MOUNT_CHECK=None, NAS_COPY_DST=str(dst),
                               STUB_MOUNTS=str(mounts), STUB_DROP_SHARE="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.attempts(), 1)
        self.assertIn(f"refused: {dst} is not mounted", result.stdout)
        self.assertIn("FAILED rc=23", result.stdout)

    def test_a_term_in_the_retry_wait_ends_the_run_and_frees_the_lock(self) -> None:
        """Steps class: the job's limit can stop the run between two attempts;
        it ends at once, and the lock goes with it."""
        process = subprocess.Popen(["sh", str(NAS_FULL_COPY), "run"],
                                   env=self.env(23, NAS_COPY_RETRY_WAIT="60"),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and os.killpg(process.pid, signal.SIGKILL))
        deadline = time.monotonic() + 20
        while not self.attempts() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.attempts(), 1, "rsync never ran")
        # Into the wait: the run names the retry just before it sleeps.
        for line in process.stdout:
            if "retry 1 of" in line:
                break
        os.killpg(process.pid, signal.SIGTERM)
        started = time.monotonic()
        out, err = process.communicate(timeout=30)
        self.assertLess(time.monotonic() - started, 10, "the wait held the TERM")
        self.assertEqual(process.returncode, 143, out + err)
        self.assertEqual(self.attempts(), 1)
        self.assertFalse((self.state_dir / "lock").exists(), "the lock goes with the run")

    def test_a_term_to_the_run_alone_ends_its_wait_child_too(self) -> None:
        """sd:11420: under load the group TERM reached the shell before it
        forked the wait's sleep, which then held the output pipes for the
        whole wait. A TERM the sleep never sees stands in for that order:
        the run must end its own wait child, whenever the TERM lands."""
        process = subprocess.Popen(["sh", str(NAS_FULL_COPY), "run"],
                                   env=self.env(23, NAS_COPY_RETRY_WAIT="60"),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True)
        def end_group() -> None:
            # The group outlives the shell when the sleep leaks; end it either way.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        self.addCleanup(end_group)
        for line in process.stdout:
            if "retry 1 of" in line:
                break
        os.kill(process.pid, signal.SIGTERM)
        try:
            out, err = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("the wait's sleep outlived the run and held its output")
        self.assertEqual(process.returncode, 143, out + err)
        self.assertFalse((self.state_dir / "lock").exists(), "the lock goes with the run")

    def test_a_live_lock_skips_and_a_stale_one_is_removed(self) -> None:
        lock = self.state_dir / "lock"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(f"{os.getppid()}\n")
        held = self.run_copy()
        self.assertEqual(held.returncode, 0)
        self.assertIn("skipped: run", held.stdout)
        self.assertFalse(self.calls.exists())
        (lock / "pid").write_text("999999\n")
        stale = self.run_copy()
        self.assertEqual(stale.returncode, 0, stale.stdout + stale.stderr)
        self.assertIn("removing stale lock", stale.stdout)
        self.assertTrue(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
