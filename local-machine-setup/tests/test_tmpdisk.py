"""The tmpdisk stage keeps a RAM disk for the gate's and test runs' temp folders (sd:7092).

fs_usage on the hub put about 13,000 of 54,801 file writes in 30 s under
$TMPDIR, in sd-tests-* and sd-local-gate-* folders, while fseventsd grew
to 17 GB. The stage keeps a small RAM disk with FSEvents logging and
Spotlight off, and writes `.tmpdisk-ready` only once a mount has read
both markers, so a consumer never takes a disk that is half made.

No case calls the real hdiutil or diskutil: fakes on PATH keep
the disks in a JSON file, and the volumes folder is a temporary one. A
case that stops the process between two steps writes the state that stop
leaves, and the next run must finish it or undo it.

Every call the fakes see must come while the stage holds its lock: the
login agent and the nightly update are two triggers that can meet. The
stage detaches only a device it attached in the same run, after its
erase failed; any other RAM disk may be the operator's, so it is named
with the command to detach it by hand and left alone.

The disk is APFS: HFS+ keeps whole-second mtimes, and pack tests that
see a change by mtime missed writes on it (sd:7594).
"""

import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "machine-setup.sh"
EXAMPLE = HERE.parent / "examples/launchagents/local.system-tools.tmpdisk.plist"

DRIFT_WORDS = re.compile(r"DIFFERS|MISSING|STALE|ABSENT|UNLOADED|EXTRA")
MB = 64
SECTORS = MB * 2048

# hdiutil and diskutil over a JSON file of images: dev, sectors, path
# (None for ram://), name, mount, fs, and for APFS its volume device.
# A mounted volume is a folder under MACHINE_SETUP_TMPDISK_VOLUMES; an
# unmount moves it to a stash, as a RAM disk keeps its files while it
# is attached. FAKE_FAIL names the verbs that exit 1, as a busy volume
# or a refused attach does. APFS is what macOS 27.2 showed on a probe
# disk (sd:7594): the erase makes a synthesized container and volume
# that `hdiutil info` lists under the ram:// image, and `diskutil
# mount` of the physical store fails; only the volume mounts. The fake
# lists the container first, with a shorter number than the device, as
# a reused low number can make it: the stage must find the device by
# its content hint, not by name (sd:7636). FAKE_HIDE_VOLUME leaves the
# APFS volume out of `hdiutil info`.
FAKE = r'''
import json, os, pathlib, plistlib, shutil, sys
state_file = pathlib.Path(os.environ["FAKE_DISKS"])
volumes = pathlib.Path(os.environ["MACHINE_SETUP_TMPDISK_VOLUMES"])
stash = state_file.parent / "stash"
tool = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
lock = pathlib.Path(os.environ["FAKE_LOCK"])
try:
    holder = int(os.readlink(lock))
    os.kill(holder, 0)
    held = "locked"
except (OSError, ValueError):
    held = "unlocked"
with open(state_file.parent / "calls.log", "a") as log:
    log.write(" ".join([tool, *args]) + "\n")
with open(state_file.parent / "locks.log", "a") as log:
    log.write(f"{held} {tool} {' '.join(args)}\n")
if args and args[0] in os.environ.get("FAKE_FAIL", "").split(","):
    print(f"{tool}: {args[0]} failed", file=sys.stderr)
    sys.exit(int(os.environ.get("FAKE_FAIL_RC") or 1))
# FAKE_FAIL_NTH=verb:n fails only the nth call of that verb.
nth_verb, _, nth = os.environ.get("FAKE_FAIL_NTH", "").partition(":")
if args and args[0] == nth_verb:
    seen = state_file.parent / f"seen-{nth_verb}"
    count = int(seen.read_text()) + 1 if seen.exists() else 1
    seen.write_text(str(count))
    if count == int(nth):
        print(f"{tool}: {args[0]} failed", file=sys.stderr)
        sys.exit(1)
state = json.loads(state_file.read_text())
images = state["images"]

def image(key, value):
    for item in images:
        if item.get(key) == value:
            return item
    print(f"{tool}: no such disk {value}", file=sys.stderr)
    sys.exit(1)

APFS_CONTAINER = "EF57347C-0000-11AA-AA11-00306543ECAC"
APFS_VOLUME = "41504653-0000-11AA-AA11-00306543ECAC"

MARKERS = {".fseventsd", ".metadata_never_index", ".tmpdisk-ready"}
# FAKE_LATE names a folder a consumer makes at the first read of an
# unmarked disk: one that read the mark before the stage took it away.
late = os.environ.get("FAKE_LATE")
if late and tool == "hdiutil" and args[:1] == ["info"] and not (state_file.parent / "late.log").exists():
    for item in images:
        mount = pathlib.Path(item["mount"]) if item.get("mount") else None
        if mount and mount.is_dir() and not (mount / ".tmpdisk-ready").exists():
            try:
                (mount / late).mkdir()
                outcome = "made"
            except OSError:
                outcome = "refused"
            (state_file.parent / "late.log").write_text(outcome)
            break

if tool == "hdiutil" and args[:2] == ["info", "-plist"]:
    out = []
    for item in images:
        entities = [{"content-hint": "", "dev-entry": item["dev"]}]
        if item.get("fs") == "apfs":
            entities.insert(0, {"content-hint": APFS_CONTAINER, "dev-entry": item["vol"][:-2]})
            if not os.environ.get("FAKE_HIDE_VOLUME"):
                entities.append({"content-hint": APFS_VOLUME, "dev-entry": item["vol"]})
        if item.get("mount"):
            entities[-1]["mount-point"] = item["mount"]
        entry = {"image-path": item.get("path") or f"ram://{item['sectors']}", "system-entities": entities}
        if item.get("pid"):
            entry["hdid-pid"] = item["pid"]
        out.append(entry)
    sys.stdout.buffer.write(plistlib.dumps({"images": out}))
elif tool == "hdiutil" and args[:2] == ["attach", "-nomount"]:
    dev = f"/dev/disk{state['next']}"
    state["next"] += 1
    images.append({"dev": dev, "sectors": int(args[2].split("//", 1)[1]), "mount": None})
    print(dev + "          \t")
elif tool == "hdiutil" and args[0] == "detach":
    item = image("dev", args[1])
    if item.get("mount"):
        # What a detach destroys beyond the stage's markers.
        lost = sorted(set(os.listdir(item["mount"])) - MARKERS)
        if lost:
            with open(state_file.parent / "lost.log", "a") as log:
                log.write("\n".join(lost) + "\n")
        os.chmod(item["mount"], 0o755)
        shutil.rmtree(item["mount"])
    shutil.rmtree(stash / item["dev"].rsplit("/", 1)[1], ignore_errors=True)
    images.remove(item)
elif tool == "diskutil" and args[0] == "erasevolume":
    item = image("dev", args[3])
    mount = volumes / args[2]
    (mount / ".fseventsd").mkdir(parents=True)
    item.update(name=args[2], mount=str(mount), fs="apfs" if args[1].lower() == "apfs" else "hfs")
    if item["fs"] == "apfs":
        item["vol"] = f"/dev/disk{state.get('cnext', 1)}s1"
        state["cnext"] = state.get("cnext", 1) + 1
elif tool == "diskutil" and args[0] == "unmount":
    item = image("mount", args[1])
    stash.mkdir(exist_ok=True)
    shutil.move(item["mount"], stash / item["dev"].rsplit("/", 1)[1])
    item["mount"] = None
elif tool == "diskutil" and args[0] == "mount":
    item = next((i for i in images if args[1] in (i["dev"], i.get("vol"))), None) or image("dev", args[1])
    if item.get("fs") == "apfs" and args[1] != item["vol"]:
        print(f"Volume on {args[1]} failed to mount because it appears to be\n"
              "an APFS Physical Store (or is the APFS Container already mounted?)", file=sys.stderr)
        sys.exit(1)
    mount = volumes / item["name"]
    shutil.move(stash / item["dev"].rsplit("/", 1)[1], mount)
    item["mount"] = str(mount)
else:
    print(f"{tool}: the fake does not know {args}", file=sys.stderr)
    sys.exit(2)
state_file.write_text(json.dumps(state))
'''


def write_stub(directory, name, body):
    path = directory / name
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# `sd config get|set sd.tmp_disk` over one file, as the pack answers:
# an unset key is "<key> is not set" on stderr and exit 1.
SD_FAKE = r'''#!/bin/sh
echo "$*" >> "$FAKE_SD_LOG"
case "$1 $2 $3" in
  "config get sd.tmp_disk")
    if [ -n "$FAKE_SD_GET_ERROR" ]; then echo "$FAKE_SD_GET_ERROR" >&2; exit 1; fi
    [ -f "$FAKE_SD_VALUE" ] && { cat "$FAKE_SD_VALUE"; exit 0; }
    echo "sd: sd.tmp_disk is not set" >&2; exit 1 ;;
  "config set sd.tmp_disk") printf '%s' "$4" > "$FAKE_SD_VALUE" ;;
  "config unset sd.tmp_disk") rm -f "$FAKE_SD_VALUE" ;;
  "gate status --json")
    [ -n "$FAKE_SD_GATES" ] || FAKE_SD_GATES='{"holders": [], "waiters": []}'
    printf '%s\n' "$FAKE_SD_GATES" ;;
  *) echo "fake sd: unexpected $*" >&2; exit 2 ;;
esac
'''


class TmpdiskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("work\n")
        self.volumes = base / "Volumes"
        self.volumes.mkdir()
        self.mount = self.volumes / "sd-tmp"
        self.fake = base / "fake"
        self.fake.mkdir()
        self.disks = self.fake / "disks.json"
        self.disks.write_text(json.dumps({"next": 10, "images": []}))
        self.stubs = base / "stubs"
        self.stubs.mkdir()
        for name in ("hdiutil", "diskutil"):
            write_stub(self.stubs, name, f"#!{sys.executable}\n{FAKE}")
        # The helper's RSS and the disk's use, in KiB, from FAKE_RSS and
        # FAKE_USED; unset, the read fails as a missing helper would.
        write_stub(self.stubs, "ps", '#!/bin/sh\n[ -n "$FAKE_RSS" ] || exit 1\necho "  $FAKE_RSS"\n')
        # The helper's physical footprint in bytes, from FAKE_FOOTPRINT,
        # in the layout of `footprint -f bytes --noCategories -p`.
        write_stub(self.stubs, "footprint", '#!/bin/sh\n[ -n "$FAKE_FOOTPRINT" ] || exit 1\n'
                   '[ "$*" = "-f bytes --noCategories -p 4242" ] || exit 2\n'
                   'echo "diskimages-helper [4242]: 64-bit    Footprint: $FAKE_FOOTPRINT B"\n'
                   'echo "Auxiliary data:"\n'
                   'echo "    phys_footprint: $FAKE_FOOTPRINT B"\n'
                   'echo "    phys_footprint_peak: 99999999999 B"\n')
        write_stub(self.stubs, "df", '#!/bin/sh\n[ -n "$FAKE_USED" ] || exit 1\n'
                   'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
                   'echo "/dev/disk1s1 65536 $FAKE_USED 1 1% $3"\n')
        # The holders of a busy disk, in lsof's -F pcn layout, from
        # FAKE_LSOF; unset, lsof names none and exits 1 as it does then.
        write_stub(self.stubs, "lsof", '#!/bin/sh\n[ -n "$FAKE_LSOF" ] || exit 1\n'
                   '[ "$1 $2 $3" = "-F pcn +f" ] || exit 2\nprintf "%s" "$FAKE_LSOF"\n')
        # No compiler runs unless FAKE_BUILD says pgrep found one.
        write_stub(self.stubs, "pgrep", '#!/bin/sh\nexit "${FAKE_BUILD:-1}"\n')
        self.lock = self.state / "tmpdisk.lock"
        self.record = self.state / "tmpdisk.device"
        fixture_config.seal(self, self.stubs)

    def run_stage(self, *flags, mb=str(MB), fail="", fail_nth="", hide_volume="", code=0, rss="", used="", late="",
                  extra=None, fail_rc="", footprint=""):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(),
            "MACHINE_SETUP_TMPDISK_VOLUMES": str(self.volumes),
            "FAKE_DISKS": str(self.disks),
            "FAKE_FAIL": fail,
            "FAKE_FAIL_RC": fail_rc,
            "FAKE_FAIL_NTH": fail_nth,
            "FAKE_HIDE_VOLUME": hide_volume,
            "FAKE_LOCK": str(self.lock),
            "FAKE_RSS": rss,
            "FAKE_FOOTPRINT": footprint,
            "FAKE_USED": used,
            "FAKE_LATE": late,
            "MACHINE_SETUP_TMPDISK_GRACE": "0",
            **(extra or {}),
        }
        if mb is not None:
            env["MACHINE_SETUP_TMPDISK_MB"] = mb
        result = subprocess.run([str(SCRIPT), "update", "tmpdisk", *flags], env=env,
                                capture_output=True, text=True, cwd=self.tmp.name,
                                stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        locks = self.fake / "locks.log"
        unlocked = [line for line in (locks.read_text().splitlines() if locks.exists() else [])
                    if not line.startswith("locked ")]
        self.assertEqual(unlocked, [], "the stage read or changed a disk without its lock")
        start = result.stdout.index("== tmpdisk\n") + len("== tmpdisk\n")
        return [line for line in result.stdout[start:].splitlines()
                if line.startswith(("  ", "SD_REPORT_ATTENTION: "))]

    def images(self):
        return json.loads(self.disks.read_text())["images"]

    def calls(self):
        log = self.fake / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def mutations(self):
        return [call for call in self.calls() if not call.startswith("hdiutil info")]

    def add_image(self, sectors=SECTORS, mount=None, path=None, name="sd-tmp", fs="apfs", pid=None):
        state = json.loads(self.disks.read_text())
        dev = f"/dev/disk{state['next']}"
        state["next"] += 1
        item = {"dev": dev, "sectors": sectors, "mount": str(mount) if mount else None,
                "path": path, "name": name, "fs": fs, "pid": pid}
        if fs == "apfs":
            item["vol"] = f"/dev/disk{state.get('cnext', 1)}s1"
            state["cnext"] = state.get("cnext", 1) + 1
        state["images"].append(item)
        self.disks.write_text(json.dumps(state))
        if mount:
            (pathlib.Path(mount) / ".fseventsd").mkdir(parents=True)
        return dev

    def left_alone(self, dev):
        return f"  --      {dev}: an unmounted RAM disk; left alone; detach it by hand: hdiutil detach {dev}"

    def blocked(self, dev):
        return (f"  DIFFERS {self.mount} is missing, and {dev} is an unmounted RAM disk of 64 MiB; "
                "no second disk is made beside it: detach it by hand, then rerun")

    def assert_ready(self):
        self.assertFalse(self.record.exists(), "the stage keeps no device record")
        self.assertFalse(os.path.lexists(self.lock), "the lock outlived the run")
        self.assertTrue((self.mount / ".fseventsd/no_log").is_file())
        self.assertTrue((self.mount / ".metadata_never_index").is_file())
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())
        # Another RAM disk a case left may still be named; it is not drift.
        lines = [line for line in self.run_stage() if not line.startswith("  --      ")]
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r"^  ok      .*/sd-tmp — RAM disk /dev/disk\d+, 64 MiB, FSEvents log and Spotlight off$")

    def test_off_without_a_size_reads_no_disk(self):
        lines = self.run_stage("--apply", mb=None)
        self.assertEqual(lines, ["  --      off: MACHINE_SETUP_TMPDISK_MB is unset"])
        self.assertEqual(self.calls(), [])

    def test_a_size_that_is_not_a_number_is_drift(self):
        for value in ("4g", "0", "-1", "08"):
            with self.subTest(value=value):
                lines = self.run_stage("--apply", mb=value)
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(lines[0].startswith(f"  DIFFERS MACHINE_SETUP_TMPDISK_MB='{value}' is not a size in MiB"),
                                lines)
        self.assertEqual(self.calls(), [])

    def test_absent_disk_is_missing_then_made_with_markers_before_the_last_mount(self):
        lines = self.run_stage()
        self.assertTrue(lines[0].startswith(f"  MISSING {self.mount} — no RAM disk of 64 MiB"), lines)
        self.assertNotRegex("\n".join(lines[1:]), DRIFT_WORDS)
        self.assertEqual(self.mutations(), [], "a dry run changed a disk")
        lines = self.run_stage("--apply")
        self.assertIn(f"  created {self.mount} — RAM disk /dev/disk10, 64 MiB, FSEvents log and Spotlight off", lines)
        self.assertEqual(self.mutations(), [
            f"hdiutil attach -nomount ram://{SECTORS}",
            "diskutil erasevolume APFS sd-tmp /dev/disk10",
            f"diskutil unmount {self.mount}",
            "diskutil mount /dev/disk1s1",
        ])
        # HFS+ keeps whole-second mtimes; pack tests that see a change by
        # mtime missed writes on it (sd:7594).
        self.assertEqual([image["fs"] for image in self.images()], ["apfs"])
        self.assertFalse(os.path.lexists(self.lock))
        self.assert_ready()

    def test_a_refused_attach_fails_and_leaves_no_disk(self):
        lines = self.run_stage("--apply", fail="attach", code=1)
        self.assertTrue(any(line.startswith("  FAILED  hdiutil attach -nomount") for line in lines), lines)
        self.assertEqual(self.images(), [])
        self.assertFalse(os.path.lexists(self.lock))

    def test_a_failed_erase_detaches_the_device(self):
        lines = self.run_stage("--apply", fail="erasevolume", code=1)
        self.assertTrue(any(line.startswith("  FAILED  diskutil erasevolume APFS sd-tmp /dev/disk10") for line in lines),
                        lines)
        self.assertEqual(self.images(), [])
        self.assertIn("hdiutil detach /dev/disk10", self.calls())
        self.assertFalse(os.path.lexists(self.lock))

    def test_a_failed_read_after_the_erase_leaves_it_for_the_next_run(self):
        # The erase made the volume; the read that names it failed.
        lines = self.run_stage("--apply", fail_nth="info:2", code=1)
        self.assertIn("  FAILED  hdiutil info -plist: the volume on /dev/disk10 is unknown (exit 1)", lines)
        self.assertFalse((self.mount / ".tmpdisk-ready").exists(), "ready before a mount read the markers")
        self.assertNotIn("hdiutil detach /dev/disk10", self.calls())
        lines = self.run_stage()
        self.assertTrue(lines[0].startswith(f"  DIFFERS {self.mount} lacks"), lines)
        self.run_stage("--apply")
        self.assertEqual([image["dev"] for image in self.images()], ["/dev/disk10"])
        self.assert_ready()

    def test_a_volume_missing_after_the_erase_is_named_as_the_lookup(self):
        lines = self.run_stage("--apply", hide_volume="1", code=1)
        self.assertIn("  FAILED  hdiutil info -plist lists no APFS volume on /dev/disk10 after its erase (exit 1)",
                      lines)
        self.assertNotIn("is not APFS", "\n".join(lines))
        self.assertFalse((self.mount / ".tmpdisk-ready").exists())
        self.assertNotIn("hdiutil detach /dev/disk10", self.calls())

    def test_a_volume_still_missing_on_the_next_run_is_unknown_not_hfs(self):
        # The erase made APFS; only the lookup lacks its volume (sd:7645).
        self.run_stage("--apply", hide_volume="1", code=1)
        lines = self.run_stage(hide_volume="1")
        self.assertEqual(lines, [self.no_volume("/dev/disk10")])
        self.assertNotIn("is not APFS", "\n".join(lines))

    def test_a_busy_remount_fails_and_the_next_run_finishes_it(self):
        lines = self.run_stage("--apply", fail="unmount", code=1)
        self.assertTrue(any(line.startswith(f"  FAILED  diskutil unmount {self.mount}") for line in lines), lines)
        self.assertFalse((self.mount / ".tmpdisk-ready").exists(), "ready before a mount read the markers")
        lines = self.run_stage()
        self.assertTrue(lines[0].startswith(f"  DIFFERS {self.mount} has not been mounted since its markers"), lines)
        self.run_stage("--apply")
        self.assert_ready()

    # Each state a stop between two steps leaves, and the run after it.

    def test_stopped_after_the_lock_a_dead_holder_is_cleared(self):
        dead = subprocess.run(["/bin/sh", "-c", "echo $$"], capture_output=True, text=True).stdout.strip()
        os.symlink(dead, self.lock)
        self.run_stage("--apply")
        self.assert_ready()

    def test_a_live_lock_taken_after_the_dead_one_was_read_stays(self):
        # A contender clears the dead lock and takes its own between this
        # run's read and its move: the mv stub plays that contender.
        dead = subprocess.run(["/bin/sh", "-c", "echo $$"], capture_output=True, text=True).stdout.strip()
        os.symlink(dead, self.lock)
        write_stub(self.stubs, "mv", f"""#!/bin/sh
case "$1" in
  "{self.lock}") rm -f "$1"; ln -s {os.getpid()} "$1" ;;
esac
exec /bin/mv "$@"
""")
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [f"  SKIP    another run (pid {os.getpid()}) took {self.lock}"])
        self.assertEqual(os.readlink(self.lock), str(os.getpid()))
        self.assertEqual(self.calls(), [])

    def test_a_live_holder_is_left_alone(self):
        os.symlink(str(os.getpid()), self.lock)
        for flags in ((), ("--apply",)):
            with self.subTest(flags=flags):
                lines = self.run_stage(*flags)
                self.assertEqual(lines, [f"  SKIP    another run (pid {os.getpid()}) holds {self.lock}"])
        # Not even a read: the other run's attach may sit between two steps.
        self.assertEqual(self.calls(), [])
        self.assertEqual(os.readlink(self.lock), str(os.getpid()))

    def test_a_lock_that_names_no_pid_is_never_removed(self):
        os.symlink("not-a-pid", self.lock)
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [f"  SKIP    {self.lock} names no pid; remove it once no run holds it"])
        self.assertEqual(os.readlink(self.lock), "not-a-pid")
        self.assertEqual(self.calls(), [])

    def test_a_folder_at_the_lock_path_is_never_taken(self):
        self.lock.mkdir()
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [f"  SKIP    {self.lock} names no pid; remove it once no run holds it"])
        self.assertEqual(list(self.lock.iterdir()), [])
        self.assertEqual(self.calls(), [])

    def test_the_lock_is_one_atomic_link_to_the_pid(self):
        text = fixture_config.source_text()
        self.assertIn('ln -s "$$" "$TMPDISK_LOCK"', text)
        self.assertNotIn("tmpdisk.lock/pid", text)

    def test_stopped_after_attach_the_device_is_left_and_no_second_is_made(self):
        # Attach done, erase not: an unmounted RAM disk of the size. The
        # stage cannot prove it its own, so it never detaches it.
        orphan = self.add_image(fs=None)
        lines = self.run_stage()
        self.assertEqual(lines, [self.left_alone(orphan), self.blocked(orphan)])
        self.run_stage("--apply")
        self.assertEqual(self.mutations(), [], "the stage changed a disk it cannot prove its own")
        self.assertEqual([image["dev"] for image in self.images()], [orphan])
        # The operator detaches it by hand; the next run makes the disk.
        self.disks.write_text(json.dumps({"next": 11, "images": []}))
        self.run_stage("--apply")
        self.assert_ready()

    def test_stopped_after_unmount_the_device_is_left_and_no_second_is_made(self):
        orphan = self.add_image(name="sd-tmp")
        (self.fake / "stash" / orphan.rsplit("/", 1)[1]).mkdir(parents=True)
        self.run_stage("--apply")
        self.assertEqual(self.mutations(), [])
        self.assertEqual([image["dev"] for image in self.images()], [orphan])

    def test_a_failed_remount_of_a_ready_disk_makes_no_second_disk(self):
        dev = self.add_image(mount=self.mount)
        (self.mount / ".tmpdisk-ready").touch()
        lines = self.run_stage("--apply", fail="mount", code=1)
        volume = self.images()[0]["vol"]
        self.assertTrue(any(line.startswith(f"  FAILED  diskutil mount {volume}") for line in lines), lines)
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [self.left_alone(dev), self.blocked(dev)])
        self.assertNotIn("hdiutil attach", "\n".join(self.calls()))
        self.assertEqual([image["dev"] for image in self.images()], [dev])

    def test_an_unmounted_ram_disk_of_another_size_is_left_alone(self):
        theirs = self.add_image(sectors=SECTORS * 2)
        lines = self.run_stage()
        self.assertIn(self.left_alone(theirs), lines)
        self.run_stage("--apply")
        self.assertNotIn(f"hdiutil detach {theirs}", self.calls())
        self.assertIn(theirs, [image["dev"] for image in self.images()])
        self.assert_ready()

    def test_the_stage_detaches_only_its_failed_erase_or_a_recycle(self):
        text = fixture_config.source_text()
        body = text[text.index("TMPDISK_NAME=sd-tmp"):text.index("do_stages() {")]
        self.assertEqual(body.count("hdiutil detach \"$"), 2, "a third detach path")
        self.assertNotIn("tmpdisk.device", text)

    # A RAM disk's helper keeps freed pages (sd:10992).

    def bloated_disk(self):
        dev = self.add_image(mount=self.mount, pid=4242)
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        return dev

    # 60 MiB resident, 1 MiB used: 59 MiB freed, over half of 64.
    BLOATED = {"rss": str(60 * 1024), "used": "1024"}

    def reclaim(self, mib):
        # Routine maintenance, not drift (sd:13477): only a failed
        # reclaim prints a drift marker.
        return (f"  ok      {self.mount}: its helper holds {mib} MiB its files no longer use; "
                "the stage reclaims it: makes it again while no consumer folder is on it")

    def test_freed_pages_over_half_the_disk_make_it_again_when_idle(self):
        dev = self.bloated_disk()
        lines = self.run_stage(**self.BLOATED)
        self.assertEqual(lines[0], self.reclaim(59))
        self.assertFalse([line for line in lines if DRIFT_WORDS.search(line)], lines)
        self.assertEqual(self.mutations(), [], "a dry run changed a disk")
        lines = self.run_stage("--apply", **self.BLOATED)
        self.assertEqual(lines[0], self.reclaim(59))
        self.assertFalse([line for line in lines if DRIFT_WORDS.search(line)], lines)
        self.assertEqual(self.mutations(), [
            f"hdiutil detach {dev}",
            f"hdiutil attach -nomount ram://{SECTORS}",
            "diskutil erasevolume APFS sd-tmp /dev/disk11",
            f"diskutil unmount {self.mount}",
            "diskutil mount /dev/disk2s1",
        ])
        self.assertEqual([image["dev"] for image in self.images()], ["/dev/disk11"])
        self.assert_ready()

    def test_freed_pages_under_half_the_disk_are_left(self):
        self.bloated_disk()
        lines = self.run_stage("--apply", rss=str(30 * 1024), used="1024")
        self.assertRegex(lines[0], r"^  ok      ")
        self.assertEqual(self.mutations(), [])

    def test_swapped_freed_pages_count_through_the_footprint(self):
        # RSS misses pages swapped or compressed away; the footprint
        # holds them (sd:13056): 29 MiB resident, 60 MiB footprint.
        self.bloated_disk()
        lines = self.run_stage(rss=str(29 * 1024), used="1024", footprint=str(60 * 1024 * 1024))
        self.assertEqual(lines[0], self.reclaim(59))
        lines = self.run_stage(rss=str(60 * 1024), used="1024", footprint=str(30 * 1024 * 1024))
        self.assertRegex(lines[0], r"^  ok      ")

    def test_an_unreadable_helper_size_is_left(self):
        self.bloated_disk()
        self.run_stage("--apply", used="1024")
        self.assertEqual(self.mutations(), [])

    def test_a_disk_with_a_consumer_folder_keeps_its_mark(self):
        self.bloated_disk()
        (self.mount / "sd-local-gate-1-example").mkdir()
        lines = self.run_stage("--apply", **self.BLOATED)
        self.assertIn(self.held, lines)
        self.assertEqual(self.mutations(), [])
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())

    def test_a_stop_in_the_grace_gives_the_mark_back(self):
        # A caller's bound (the satellite refresh, a cron limit) sends TERM
        # while the mark is away: the disk keeps serving consumers.
        self.bloated_disk()
        write_stub(self.stubs, "sleep", "#!/bin/sh\nkill -TERM $PPID\n")
        self.run_stage("--apply", code=143, **self.BLOATED)
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file(), "the stop left the disk unmarked")
        self.assertTrue(os.access(self.mount, os.W_OK))
        self.assertFalse(os.path.lexists(self.lock), "the lock outlived the run")
        self.assertEqual(self.mutations(), [])

    # sd:14456: the reclaim runs only while no gate or build runs; else
    # it is a SKIP, with no wait and no report: the next run tries again.

    def assert_skipped(self, lines, why):
        self.assertIn(f"  SKIP    {self.mount}: {why}; the next run reclaims it", lines)
        self.assertFalse([line for line in lines if DRIFT_WORDS.search(line) or "ATTENTION" in line], lines)
        self.assertEqual(self.mutations(), [])
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())

    def test_a_running_gate_skips_before_the_mark(self):
        self.bloated_disk()
        _, _, extra = self.sd_pack(have=str(self.mount))
        sleeps = self.fake / "sleeps"
        write_stub(self.stubs, "sleep", f'#!/bin/sh\necho x >> "{sleeps}"\n')
        for key in ("holders", "waiters"):
            with self.subTest(key=key):
                gates = json.dumps({"holders": [], "waiters": [], key: [{"label": "sd-local-gate  x"}]})
                lines = self.run_stage("--apply", extra={**extra, "FAKE_SD_GATES": gates}, **self.BLOATED)
                self.assert_skipped(lines, "a gate runs or waits (sd-local-gate x)")
        self.assertFalse(sleeps.exists(), "a busy run waited")

    def test_a_running_build_skips(self):
        self.bloated_disk()
        self.assert_skipped(self.run_stage("--apply", extra={"FAKE_BUILD": "0"}, **self.BLOATED), "a build runs")

    def test_an_unreadable_gate_status_skips(self):
        self.bloated_disk()
        _, _, extra = self.sd_pack(have=str(self.mount))
        lines = self.run_stage("--apply", extra={**extra, "FAKE_SD_GATES": "not json"}, **self.BLOATED)
        self.assert_skipped(lines, "the gate status could not be read")

    def test_an_entry_a_process_holds_is_a_skip(self):
        # No gate runs, but a test run keeps its folder open: a consumer.
        self.bloated_disk()
        (self.mount / "sd-tests-7-example").mkdir()
        lines = self.run_stage("--apply", extra={
            "FAKE_LSOF": f"p77\ncpython3\nf1\nn{self.mount}/sd-tests-7-example/x\n"}, **self.BLOATED)
        self.assert_skipped(lines, "in use by python3 (pid 77, 1 handles) in sd-tests-7-example")

    def test_a_mark_that_is_a_link_leaves_its_target_as_it_was(self):
        self.bloated_disk()
        (self.mount / "sd-tests-7-example").mkdir()
        kept = self.fake / "kept"
        kept.write_text("operator data\n")
        (self.mount / ".tmpdisk-ready").unlink()
        (self.mount / ".tmpdisk-ready").symlink_to(kept)
        self.run_stage("--apply", **self.BLOATED)
        self.assertEqual(kept.read_text(), "operator data\n")
        self.assertFalse((self.mount / ".tmpdisk-ready").is_symlink())
        # The mount-again path writes the mark too.
        (self.mount / ".tmpdisk-ready").unlink()
        (self.mount / ".tmpdisk-ready").symlink_to(kept)
        (self.mount / ".metadata_never_index").unlink()
        self.run_stage("--apply")
        self.assertEqual(kept.read_text(), "operator data\n")
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())

    # Review of build 4239: a handle anywhere on the disk made every entry
    # "in use". Only a holder of that entry counts; the markers' and the
    # root's holders (fseventsd, mds, a shell's cwd) prove nothing.

    def assert_unheld(self, lines, what=None):
        self.assertIn(what or self.held, lines)
        self.assertTrue([line for line in lines if line.startswith("SD_REPORT_ATTENTION: ")], lines)
        self.assertFalse([line for line in lines if line.startswith("  SKIP    ")], lines)
        self.assertEqual(self.mutations(), [])
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())

    def test_a_marker_or_root_holder_does_not_hide_an_abandoned_entry(self):
        for holder in (f"n{self.mount}/.fseventsd/0000\n", f"n{self.mount}\n",
                       f"n{self.mount}/.metadata_never_index\n"):
            with self.subTest(holder=holder):
                self.bloated_disk() if not self.images() else None
                (self.mount / "sd-tests-9-abandoned").mkdir(exist_ok=True)
                (self.fake / "calls.log").unlink(missing_ok=True)
                lines = self.run_stage("--apply", extra={"FAKE_LSOF": f"p88\ncmds\nf1\n{holder}"},
                                       **self.BLOATED)
                self.assert_unheld(lines)

    def test_a_held_entry_does_not_hide_an_abandoned_one(self):
        self.bloated_disk()
        (self.mount / "sd-tests-7-example").mkdir()
        (self.mount / "sd-tests-9-abandoned").mkdir()
        lines = self.run_stage("--apply", extra={
            "FAKE_LSOF": f"p77\ncpython3\nf1\nn{self.mount}/sd-tests-7-example/x\n"}, **self.BLOATED)
        self.assert_unheld(lines)
        self.assertIn("  --      not held by any process: sd-tests-9-abandoned", lines)

    def test_an_unrelated_holder_does_not_hide_a_late_entry(self):
        # The last look, after the root closed: the same rule.
        self.bloated_disk()
        write_stub(self.stubs, "chmod", "#!/bin/sh\nexit 0\n")
        lines = self.run_stage("--apply", late="sd-local-gate-2-example", extra={
            "FAKE_LSOF": f"p88\ncmds\nf1\nn{self.mount}/.fseventsd/0000\n"}, **self.BLOATED)
        self.assert_unheld(lines, f"  DIFFERS a consumer took {self.mount} during the wait; "
                                  "the next run makes it again")

    def test_the_dry_run_names_the_busy_check(self):
        self.bloated_disk()
        lines = self.run_stage(**self.BLOATED)
        self.assertIn(f"  [dry-run] unless a gate or build runs: remove {self.mount}/.tmpdisk-ready; "
                      "look once for a consumer entry; hdiutil detach /dev/disk10; make it again", lines)

    def test_a_consumer_that_takes_the_disk_after_the_grace_fails_the_run(self):
        self.bloated_disk()
        write_stub(self.stubs, "chmod", "#!/bin/sh\nexit 0\n")
        lines = self.run_stage("--apply", late="sd-local-gate-2-example", **self.BLOATED)
        self.assertIn(f"  DIFFERS a consumer took {self.mount} during the wait; "
                      "the next run makes it again", lines)

    @property
    def held(self):
        return f"  DIFFERS {self.mount} holds an entry the stage did not write; the next run makes it again"

    def test_a_hidden_entry_keeps_the_disk(self):
        # plain ls hides a dot name; the recycle would destroy it.
        self.bloated_disk()
        (self.mount / ".sd-cache").write_text("x")
        lines = self.run_stage("--apply", **self.BLOATED)
        self.assertIn(self.held, lines)
        self.assertEqual(self.mutations(), [])
        self.assertTrue((self.mount / ".sd-cache").is_file())

    def test_a_name_with_a_newline_is_not_taken_for_markers(self):
        self.bloated_disk()
        (self.mount / ".fseventsd\n.tmpdisk-ready").mkdir()
        lines = self.run_stage("--apply", **self.BLOATED)
        self.assertIn(self.held, lines)
        self.assertEqual(self.mutations(), [])

    def test_an_unreadable_root_counts_as_in_use(self):
        self.bloated_disk()
        self.mount.chmod(0o300)
        self.addCleanup(self.mount.chmod, 0o755)
        lines = self.run_stage("--apply", **self.BLOATED)
        self.assertIn(self.held, lines)
        self.assertEqual(self.mutations(), [])

    def test_a_late_consumer_cannot_claim_the_disk_before_its_detach(self):
        # It read the mark before the stage took it away, and makes its
        # folder after the wait: the closed root refuses it.
        self.bloated_disk()
        self.run_stage("--apply", late="sd-local-gate-2-example", **self.BLOATED)
        self.assertEqual((self.fake / "late.log").read_text(), "refused")
        self.assertFalse((self.fake / "lost.log").exists(), "the detach destroyed a consumer's folder")
        self.assert_ready()

    def test_stopped_after_the_root_closed_the_next_run_opens_and_marks_it(self):
        self.bloated_disk()
        (self.mount / ".tmpdisk-ready").unlink()
        self.mount.chmod(0o555)
        self.addCleanup(lambda: self.mount.exists() and self.mount.chmod(0o755))
        self.run_stage("--apply")
        self.assertTrue(os.access(self.mount, os.W_OK))
        self.assert_ready()

    def test_a_consumer_that_arrives_in_the_wait_keeps_the_disk(self):
        # The sleep stub plays a gate that read the mark before it went.
        self.bloated_disk()
        write_stub(self.stubs, "sleep", f'#!/bin/sh\nmkdir -p "{self.mount}/sd-tests-1-example"\n')
        lines = self.run_stage("--apply", **self.BLOATED)
        # Busy, not a finding: a test run that starts in the grace holds
        # no file yet, and each hourly run could open an alert (sd:15884).
        self.assert_skipped(lines, "a consumer made its folder during the grace")
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())

    def test_a_refused_detach_fails_and_restores_the_mark(self):
        dev = self.bloated_disk()
        lines = self.run_stage("--apply", fail="detach", code=1, **self.BLOATED)
        self.assertIn(f"  FAILED  hdiutil detach {dev} (exit 1)", lines)
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())
        self.assertEqual([image["dev"] for image in self.images()], [dev])
        self.assertNotIn("hdiutil attach", "\n".join(self.calls()))

    def test_a_busy_detach_keeps_the_disk_and_its_key(self):
        # A process still held a file on the disk: hdiutil detach exited
        # 16, "Resource busy", and the nightly failed and unset the key.
        dev = self.bloated_disk()
        value, _, extra = self.sd_pack(have=str(self.mount))
        lines = self.run_stage("--apply", fail="detach", fail_rc="16", extra=extra, **self.BLOATED)
        self.assertIn(f"  DIFFERS {self.mount} is busy: hdiutil detach {dev} exited 16; "
                      f"the next run makes it again; holders: lsof +f -- {self.mount}", lines)
        # The exit stays 0 (a nonzero one pages as data at risk), so the
        # attention line carries the failed reclaim to Today's report.
        # sd:13477: `on <host>:` files it under this machine's Operations
        # on Today, as the pack's report reader matches it.
        host = subprocess.run(["hostname", "-s"], capture_output=True, text=True, check=True).stdout.strip()
        self.assertIn(f"SD_REPORT_ATTENTION: sd-tmp reclaim on {host}: did not run: {self.mount} is busy: "
                      f"hdiutil detach {dev} exited 16; the next run makes it again; "
                      f"holders: lsof +f -- {self.mount}", lines)
        self.assertTrue((self.mount / ".tmpdisk-ready").is_file())
        self.assertEqual(value.read_text(), str(self.mount))
        self.assertEqual([image["dev"] for image in self.images()], [dev])

    def busy_with(self, listing, dev=None):
        dev = dev or self.bloated_disk()
        return dev, self.run_stage("--apply", fail="detach", fail_rc="16",
                                   extra={"FAKE_LSOF": listing}, **self.BLOATED)

    def test_a_busy_detach_names_its_holders(self):
        # sd:13712: the 12-12 report said only "run lsof"; by the time
        # someone did, the gate folders the Docker VM held were gone.
        gate = self.mount / "sd-local-gate-81537-example"
        dev, lines = self.busy_with(f"p4242\ncVirtualMachine\nf12\nn{gate}/tree/a\nf13\nn{gate}/tree/b\n"
                                    f"f14\nn{self.mount}/sd-local-gate-80043-example/tree\n")
        self.assertIn(f"  --      holders of {self.mount}: VirtualMachine (pid 4242, 3 handles) in "
                      "sd-local-gate-81537-example, sd-local-gate-80043-example", lines)
        self.assertIn(f"  DIFFERS {self.mount} is busy: hdiutil detach {dev} exited 16; "
                      f"the next run makes it again; holders: lsof +f -- {self.mount}", lines)

    def test_changing_holders_keep_one_attention_reason(self):
        # Review of build 3623: the report folds runs by their attention
        # lines, so a pid or a count in one opened a new report each night.
        reasons, dev = [], None
        for pid, count in (("4242", 1), ("5151", 3)):
            names = "".join(f"f{i}\nn{self.mount}/sd-local-gate-{pid}-x/{i}\n" for i in range(count))
            dev, lines = self.busy_with(f"p{pid}\ncVirtualMachine\n{names}", dev)
            reasons.append([line for line in lines if line.startswith("SD_REPORT_ATTENTION:")])
        self.assertEqual(reasons[0], reasons[1])
        self.assertEqual(len(reasons[0]), 1, reasons)

    def test_stopped_after_the_detach_the_next_run_makes_the_disk(self):
        self.bloated_disk()
        self.run_stage("--apply", fail="attach", code=1, **self.BLOATED)
        self.assertEqual(self.images(), [])
        self.run_stage("--apply")
        self.assert_ready()

    def test_stopped_after_erase_the_markers_are_written_and_mounted(self):
        self.add_image(mount=self.mount)
        lines = self.run_stage()
        self.assertTrue(lines[0].startswith(f"  DIFFERS {self.mount} lacks .fseventsd/no_log .metadata_never_index"), lines)
        self.run_stage("--apply")
        self.assertNotIn("hdiutil attach", "\n".join(self.calls()))
        self.assert_ready()

    def test_stopped_after_the_markers_the_disk_is_mounted_again(self):
        self.add_image(mount=self.mount)
        (self.mount / ".fseventsd/no_log").touch()
        (self.mount / ".metadata_never_index").touch()
        lines = self.run_stage()
        self.assertTrue(lines[0].startswith(f"  DIFFERS {self.mount} has not been mounted since its markers"), lines)
        self.run_stage("--apply")
        self.assertEqual(self.mutations(), [f"diskutil unmount {self.mount}", "diskutil mount /dev/disk1s1"])
        self.assert_ready()

    # What the stage leaves alone.

    def test_a_folder_that_is_not_a_ram_disk_is_drift_and_kept(self):
        self.mount.mkdir()
        (self.mount / "keep").write_text("x")
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [f"  DIFFERS {self.mount} exists and is not a RAM disk; move it away, then rerun"])
        self.assertEqual(self.mutations(), [])
        self.assertTrue((self.mount / "keep").exists())

    def test_a_disk_image_mounted_there_is_not_a_ram_disk(self):
        self.add_image(mount=self.mount, path="/Users/example/disk.dmg")
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [f"  DIFFERS {self.mount} exists and is not a RAM disk; move it away, then rerun"])
        self.assertEqual(self.mutations(), [])

    def test_a_ready_disk_is_left_as_it_is(self):
        self.add_image(mount=self.mount)
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        self.run_stage("--apply")
        self.assertEqual(self.mutations(), [])
        self.assert_ready()

    def sd_pack(self, have=None, get_error=""):
        """A pack whose `sd config` keeps sd.tmp_disk in a file; `get_error` fails every read."""
        pack = pathlib.Path(self.tmp.name) / "pack"
        (pack / "bin").mkdir(parents=True)
        write_stub(pack / "bin", "sd", SD_FAKE)
        value = pathlib.Path(self.tmp.name) / "sd-tmp-disk"
        if have is not None:
            value.write_text(have)
        log = pathlib.Path(self.tmp.name) / "sd.log"
        return value, log, {"SD_PACK_ROOT": str(pack), "FAKE_SD_VALUE": str(value),
                            "FAKE_SD_LOG": str(log), "FAKE_SD_GET_ERROR": get_error}

    def test_the_stage_names_its_disk_in_sd_tmp_disk(self):
        # Pack sd:11263: the gate takes the disk only at the path sd.tmp_disk
        # names; unset, it runs without one (sd:11637).
        self.add_image(mount=self.mount)
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        value, log, extra = self.sd_pack()
        lines = self.run_stage(extra=extra)
        self.assertIn(f"  DIFFERS sd setting sd.tmp_disk is unset, want {self.mount}", lines)
        self.assertFalse(value.exists(), "a dry run set the key")
        lines = self.run_stage("--apply", extra=extra)
        self.assertEqual(value.read_text(), str(self.mount))
        lines = self.run_stage("--apply", extra=extra)
        self.assertIn(f"  ok      sd setting sd.tmp_disk={self.mount}", lines)
        self.assertEqual(log.read_text().splitlines().count(f"config set sd.tmp_disk {self.mount}"), 1)

    def test_another_value_is_replaced(self):
        value, _, extra = self.sd_pack(have="/Volumes/elsewhere")
        lines = self.run_stage("--apply", extra=extra)
        self.assertIn(f"  DIFFERS sd setting sd.tmp_disk is /Volumes/elsewhere, want {self.mount}", lines)
        self.assertEqual(value.read_text(), str(self.mount))

    def test_a_failed_read_writes_nothing(self):
        value, log, extra = self.sd_pack(get_error="sd: database is locked")
        lines = self.run_stage("--apply", code=1, extra=extra)
        self.assertIn("  FAILED  sd config get sd.tmp_disk: sd: database is locked (exit 1)", lines)
        self.assertNotIn("config set", log.read_text())
        self.assertFalse(value.exists())

    # Review of build 2878: the stage set the key whatever it found, so a
    # resize pointed the gate at the old, undersized disk, still marked
    # ready. Each path that does not accept the disk unsets the key.
    def assert_rejected_unsets(self, **run):
        value, _, extra = self.sd_pack(have=str(self.mount))
        lines = self.run_stage("--apply", extra=extra, **run)
        self.assertIn(f"  DIFFERS sd setting sd.tmp_disk is {self.mount}, want unset: "
                      "the gate keeps $TMPDIR until the disk is right", lines)
        self.assertFalse(value.exists(), lines)
        lines = self.run_stage("--apply", extra=extra, **run)
        self.assertIn("  ok      sd setting sd.tmp_disk=unset", lines)

    def ready_markers(self):
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()

    def test_a_ready_disk_of_another_size_unsets_the_key(self):
        self.add_image(sectors=SECTORS * 2, mount=self.mount)
        self.ready_markers()
        self.assert_rejected_unsets()

    def test_a_disk_of_unknown_file_system_unsets_the_key(self):
        self.add_image(mount=self.mount, fs="hfs")
        self.ready_markers()
        self.assert_rejected_unsets()

    def test_a_folder_or_image_at_the_mount_point_unsets_the_key(self):
        self.add_image(mount=self.mount, path="/Users/example/disk.dmg")
        (self.mount / ".tmpdisk-ready").touch()
        self.assert_rejected_unsets()

    def test_a_plain_folder_at_the_mount_point_unsets_the_key(self):
        self.mount.mkdir()
        self.assert_rejected_unsets()

    def test_an_unmounted_disk_that_blocks_a_new_one_unsets_the_key(self):
        self.add_image()
        self.assert_rejected_unsets()

    def test_an_unreadable_disk_list_unsets_the_key(self):
        self.assert_rejected_unsets(fail="info", code=1)

    def test_a_failed_create_unsets_the_key(self):
        self.assert_rejected_unsets(fail="attach", code=1)

    def test_a_dry_run_names_the_unset_and_changes_nothing(self):
        self.add_image(sectors=SECTORS * 2, mount=self.mount)
        self.ready_markers()
        value, log, extra = self.sd_pack(have=str(self.mount))
        lines = self.run_stage(extra=extra)
        self.assertIn(f"  DIFFERS sd setting sd.tmp_disk is {self.mount}, want unset: "
                      "the gate keeps $TMPDIR until the disk is right", lines)
        self.assertEqual(value.read_text(), str(self.mount))
        self.assertNotIn("config unset", log.read_text())

    # Review of build 2878, last round: the stage returned before the key
    # on "off" and on a bad size, so the gate kept a disk the operator had
    # turned off. Every exit of the stage now settles the key.
    def test_off_unsets_a_key_that_names_the_stages_disk(self):
        self.add_image(mount=self.mount)
        self.ready_markers()
        value, log, extra = self.sd_pack(have=str(self.mount))
        lines = self.run_stage(mb=None, extra=extra)
        self.assertIn(f"  DIFFERS sd setting sd.tmp_disk is {self.mount}, want unset: "
                      "the gate keeps $TMPDIR until the disk is right", lines)
        self.assertEqual(value.read_text(), str(self.mount), "a dry run unset the key")
        self.run_stage("--apply", mb=None, extra=extra)
        self.assertFalse(value.exists())
        lines = self.run_stage("--apply", mb=None, extra=extra)
        self.assertEqual(lines, ["  --      off: MACHINE_SETUP_TMPDISK_MB is unset",
                                 "  ok      sd setting sd.tmp_disk=unset"])
        self.assertEqual(log.read_text().splitlines().count("config unset sd.tmp_disk"), 1)
        self.assertEqual(self.calls(), [])

    def test_off_leaves_a_key_that_names_another_disk(self):
        # Off, the stage owns no disk: a path the operator named stays.
        value, log, extra = self.sd_pack(have="/Volumes/elsewhere")
        lines = self.run_stage("--apply", mb=None, extra=extra)
        self.assertEqual(lines, ["  --      off: MACHINE_SETUP_TMPDISK_MB is unset"])
        self.assertEqual(value.read_text(), "/Volumes/elsewhere")
        self.assertNotIn("config unset", log.read_text() if log.exists() else "")

    # Lead review of build 2878: a bad size or a failed hdiutil read
    # unset a path the operator named for another disk.
    def assert_rejected_leaves_another_disk(self, mb, code=0, fail=""):
        value, log, extra = self.sd_pack(have="/Volumes/elsewhere")
        self.run_stage("--apply", mb=mb, code=code, fail=fail, extra=extra)
        self.assertEqual(value.read_text(), "/Volumes/elsewhere")
        self.assertNotIn("config unset", log.read_text() if log.exists() else "")

    def test_a_bad_size_leaves_a_key_that_names_another_disk(self):
        self.assert_rejected_leaves_another_disk("4g")

    def test_a_failed_read_leaves_a_key_that_names_another_disk(self):
        self.assert_rejected_leaves_another_disk(str(MB), code=1, fail="info")

    def test_off_with_a_failed_read_fails_and_writes_nothing(self):
        value, log, extra = self.sd_pack(have=str(self.mount), get_error="sd: database is locked")
        lines = self.run_stage("--apply", mb=None, code=1, extra=extra)
        self.assertIn("  FAILED  sd config get sd.tmp_disk: sd: database is locked (exit 1)", lines)
        self.assertEqual(value.read_text(), str(self.mount))

    def test_a_size_that_is_not_a_number_unsets_the_key(self):
        self.assert_rejected_unsets(mb="4g")

    def test_a_size_of_zero_unsets_the_key(self):
        self.assert_rejected_unsets(mb="0")

    def no_volume(self, dev):
        return (f"  DIFFERS {self.mount}: hdiutil info lists no APFS volume on {dev}, so its "
                "file system is unknown, and HFS+ mtimes hide changes from tests; "
                f"detach it while no gate runs ('hdiutil detach {dev}'), then rerun")

    def test_an_hfs_disk_is_drift_and_never_marked_ready(self):
        # The disk sd:7092 made: HFS+, its markers written, not marked.
        dev = self.add_image(mount=self.mount, fs="hfs")
        (self.mount / ".fseventsd/no_log").touch()
        (self.mount / ".metadata_never_index").touch()
        self.assertEqual(self.run_stage(), [self.no_volume(dev)])
        self.assertEqual(self.run_stage("--apply"), [self.no_volume(dev)])
        self.assertEqual(self.mutations(), [])
        self.assertFalse((self.mount / ".tmpdisk-ready").exists(), "an HFS+ disk was marked ready")

    def test_an_hfs_disk_marked_ready_loses_the_mark(self):
        dev = self.add_image(mount=self.mount, fs="hfs")
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        lines = self.run_stage()
        self.assertEqual(lines[0], self.no_volume(dev))
        self.assertTrue((self.mount / ".tmpdisk-ready").exists(), "a dry run removed the mark")
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [self.no_volume(dev),
                                 f"  removed {self.mount}/.tmpdisk-ready: consumers keep $TMPDIR"])
        self.assertFalse((self.mount / ".tmpdisk-ready").exists())
        self.assertEqual(self.mutations(), [], "the stage changed the disk itself")
        self.assertEqual([image["dev"] for image in self.images()], [dev])

    def test_an_hfs_disk_of_another_size_loses_the_mark(self):
        # The APFS check comes before the size check: a ready HFS+ disk
        # of another size must not keep its mark.
        dev = self.add_image(sectors=SECTORS * 2, mount=self.mount, fs="hfs")
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        lines = self.run_stage("--apply")
        self.assertEqual(lines, [self.no_volume(dev),
                                 f"  removed {self.mount}/.tmpdisk-ready: consumers keep $TMPDIR"])
        self.assertFalse((self.mount / ".tmpdisk-ready").exists())
        self.assertEqual(self.mutations(), [])

    def test_another_size_is_drift_and_never_detached(self):
        dev = self.add_image(sectors=SECTORS * 2, mount=self.mount)
        for name in (".fseventsd/no_log", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()
        lines = self.run_stage("--apply")
        self.assertIn(f"  DIFFERS {self.mount} is 128 MiB, MACHINE_SETUP_TMPDISK_MB wants 64; "
                      f"detach it while no gate runs ('hdiutil detach {dev}'), then rerun", lines)
        self.assertEqual(self.mutations(), [])

    def test_an_unreadable_disk_list_is_unknown_not_absent(self):
        lines = self.run_stage("--apply", fail="info", code=1)
        self.assertTrue(lines and lines[0].startswith("  FAILED  hdiutil info -plist"), lines)
        self.assertNotIn("ok", " ".join(line.split()[0] for line in lines))
        self.assertEqual(self.mutations(), [])

    def test_the_stage_runs_before_cron_and_agents(self):
        text = fixture_config.source_text()
        stages = re.search(r'^STAGES="([^"]*)"', text, re.M).group(1).split()
        self.assertLess(stages.index("tmpdisk"), stages.index("cron"), stages)
        self.assertLess(stages.index("tmpdisk"), stages.index("agents"), stages)

    def test_the_example_agent_makes_the_disk_at_login(self):
        import plistlib
        plist = plistlib.loads(EXAMPLE.read_bytes())
        self.assertEqual(plist["Label"], "@LABEL@")
        self.assertIs(plist["RunAtLoad"], True)
        self.assertEqual(plist["ProgramArguments"][-1], "@ROOT@/local-machine-setup/machine-setup.sh")
        self.assertEqual(plist["ProgramArguments"][2], '"$0" update tmpdisk --apply; exit $?')
        self.assertIn("SYSTEM_TOOLS_CONFIG", plist["EnvironmentVariables"])


if __name__ == "__main__":
    unittest.main()
