"""lib/reclaim.py: when a RAM disk reclaim or an Xcode install may run (sd:14456).

`idle` asks the gate status and the process list; `holders` names who
holds a busy RAM disk (sd:13712). No case reads the machine's own gates
or processes: stubs on PATH and a fake pack answer.
"""

import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

LIB = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))
import reclaim  # noqa: E402

MOUNT = "/Volumes/sd-tmp"
SCRIPT = LIB / "reclaim.py"


def lsof(*records):
    """lsof -F pcn lines: each record a pid, a command and its names."""
    out = []
    for pid, command, names in records:
        out += [f"p{pid}", f"c{command}"] + [f"f{i}\nn{name}" for i, name in enumerate(names)]
    return "\n".join(out).splitlines(keepends=True)


class Holders(unittest.TestCase):
    def line(self, *records, mount=MOUNT):
        return reclaim.summary(reclaim.holders(lsof(*records), mount))

    def test_no_file_on_the_disk_is_an_empty_line(self):
        self.assertEqual(self.line(), "")
        self.assertEqual(self.line(("1", "sh", ["/Users/operator/x"])), "")

    def test_a_sibling_mount_with_the_same_prefix_is_not_the_disk(self):
        self.assertEqual(self.line(("1", "sh", ["/Volumes/sd-tmp-other/x"])), "")

    def test_folders_group_by_their_top_entry_busiest_first(self):
        got = self.line(("9", "VirtualMachine", [f"{MOUNT}/sd-local-gate-1-a/tree/x",
                                                 f"{MOUNT}/sd-local-gate-1-a/tree/y",
                                                 f"{MOUNT}/sd-local-gate-2-b"]),
                        ("3", "python3", [f"{MOUNT}/sd-tests-3-c/f"]))
        self.assertEqual(got, "VirtualMachine (pid 9, 3 handles) in sd-local-gate-1-a, sd-local-gate-2-b; "
                              "python3 (pid 3, 1 handles) in sd-tests-3-c")

    def test_the_mount_itself_and_a_trailing_slash(self):
        self.assertEqual(self.line(("1", "mds", [MOUNT]), mount=MOUNT + "/"), "mds (pid 1, 1 handles) in (root)")

    def test_many_folders_are_counted_not_listed(self):
        names = [f"{MOUNT}/sd-local-gate-{i}-x" for i in range(8)]
        got = self.line(("1", "vm", names))
        self.assertTrue(got.endswith(" and 3 more"), got)
        self.assertEqual(got.count("sd-local-gate-"), reclaim.SHOWN)

    def test_a_control_character_in_a_name_keeps_one_line(self):
        got = self.line(("1", "vm\x1b[31m", [f"{MOUNT}/a\tb"]))
        self.assertNotIn("\x1b", got)
        self.assertNotIn("\t", got)

    def test_a_name_line_before_any_pid_is_ignored(self):
        lines = [f"n{MOUNT}/orphan\n", "p2\n", "cvm\n", f"n{MOUNT}/kept\n"]
        self.assertEqual(reclaim.summary(reclaim.holders(lines, MOUNT)),
                         "vm (pid 2, 1 handles) in kept")

    def test_the_command_reads_bytes_that_are_not_utf8(self):
        data = b"p1\ncvm\nn" + MOUNT.encode() + b"/gate-\xff\n"
        done = subprocess.run([sys.executable, str(SCRIPT), "holders", MOUNT], input=data, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.decode(), "vm (pid 1, 1 handles) in gate-�\n")

    def test_a_relative_mount_is_refused(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "holders", "sd-tmp"], input=b"", capture_output=True)
        self.assertEqual(done.returncode, 2)



class Unheld(unittest.TestCase):
    """The disk's entries no process holds; markers and the root aside."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mount = pathlib.Path(tmp.name) / "sd-tmp"
        self.mount.mkdir()
        for name in (".fseventsd", ".metadata_never_index", ".tmpdisk-ready"):
            (self.mount / name).touch()

    def unheld(self, *records, mount=None):
        lines = lsof(*records)
        return reclaim.unheld(lines, str(mount or self.mount))

    def test_only_the_entry_s_own_holder_counts(self):
        (self.mount / "a").mkdir()
        (self.mount / "b").touch()
        m = str(self.mount)
        self.assertEqual(self.unheld(), ["a", "b"])
        self.assertEqual(self.unheld(("1", "mds", [m, f"{m}/.fseventsd/x", f"{m}/.tmpdisk-ready"])), ["a", "b"])
        self.assertEqual(self.unheld(("1", "py", [f"{m}/a/deep/file"])), ["b"])
        self.assertEqual(self.unheld(("1", "py", [f"{m}/a"]), ("2", "sh", [f"{m}/b"])), [])
        self.assertEqual(self.unheld(("1", "py", [f"{m}-other/b", f"{m}/ab"])), ["a", "b"])
        self.assertEqual(self.unheld(mount=m + "/"), ["a", "b"])

    def test_dot_names_newlines_and_links_are_entries(self):
        for name in (".hidden", "x\ny", "link"):
            if name == "link":
                (self.mount / name).symlink_to("/nonexistent")
            else:
                (self.mount / name).mkdir()
        self.assertEqual(self.unheld(), [".hidden", "link", "x\ny"])

    def test_an_unlistable_root_is_one_unheld_entry(self):
        self.mount.chmod(0o300)
        self.addCleanup(self.mount.chmod, 0o755)
        self.assertEqual(self.unheld(), ["(the root could not be listed)"])

    def test_the_command_prints_one_sanitized_line(self):
        (self.mount / "a\tb").mkdir()
        (self.mount / "c").mkdir()
        done = subprocess.run([sys.executable, str(SCRIPT), "unheld", str(self.mount)],
                              input=f"p1\ncvm\nn{self.mount}/c/f\n".encode(), capture_output=True)
        self.assertEqual((done.returncode, done.stdout.decode()), (0, "a?b\n"), done.stderr)
        done = subprocess.run([sys.executable, str(SCRIPT), "unheld", "rel"], input=b"", capture_output=True)
        self.assertEqual(done.returncode, 2)


def stub(folder, name, body):
    path = folder / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


class Idle(unittest.TestCase):
    """Each case the old gate_busy.py and toolchain_busy.sh handled."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.pack = self.base / "pack"
        (self.pack / "bin").mkdir(parents=True)
        self.pgrep_args = self.base / "pgrep.args"
        self.build(1)

    def build(self, rc):
        stub(self.bin, "pgrep", f'echo "$*" > "{self.pgrep_args}"\nexit {rc}\n')

    def gates(self, body):
        stub(self.pack / "bin", "sd", f'[ "$*" = "gate status --json" ] || exit 9\n{body}\n')

    def idle(self, *args, pack=True, extra=None):
        env = {**(extra or {}), "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.base),
               "SD_PACK_ROOT": str(self.pack) if pack else ""}
        return subprocess.run([sys.executable, str(SCRIPT), "idle", *args], env=env,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def assert_busy(self, why, *args):
        done = self.idle(*args)
        self.assertEqual((done.returncode, done.stdout), (1, why + "\n"), done.stderr)

    def test_an_idle_machine_is_idle(self):
        self.gates("""echo '{"holders": [], "waiters": []}'""")
        done = self.idle()
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        self.assertEqual(self.pgrep_args.read_text(), "-x cargo|rustc|clang|swift-build|xcodebuild\n")

    def test_a_gate_that_holds_or_waits_is_busy(self):
        for key, other in (("holders", "waiters"), ("waiters", "holders")):
            with self.subTest(key=key):
                self.gates(f"""echo '{{"{key}": [{{"label": "sd-check  tree"}}, {{"label": "sd-check tree"}}, {{}}], "{other}": []}}'""")
                self.assert_busy("a gate runs or waits (sd-check tree, a gate)")

    def test_unreadable_gate_status_is_busy(self):
        for body in ("exit 1", "echo not json", "echo '[]'", "echo '{}'",
                     """echo '{"holders": null, "waiters": []}'""", "printf '\\377'"):
            with self.subTest(body=body):
                self.gates(body)
                self.assert_busy("the gate status could not be read")

    def test_a_hung_status_is_busy(self):
        # The status and a child it started both end at the bound.
        child = self.base / "child.pid"
        self.gates(f'sleep 30 & echo $! > "{child}"; wait')
        done = self.idle(extra={"RECLAIM_GATE_BOUND": "1"})
        self.assertEqual((done.returncode, done.stdout), (1, "the gate status could not be read\n"))
        pid = int(child.read_text())
        # Killed, then reaped by launchd or init a moment later.
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail(f"the status's child {pid} outlived the bound")

    def test_no_pack_asks_only_the_process_list(self):
        self.build(0)
        done = self.idle(pack=False)
        self.assertEqual(done.stdout, "a build runs\n")

    def test_a_build_is_busy(self):
        self.gates("""echo '{"holders": [], "waiters": []}'""")
        self.build(0)
        self.assert_busy("a build runs")

    def test_an_unread_process_list_is_busy(self):
        self.gates("""echo '{"holders": [], "waiters": []}'""")
        self.build(3)
        self.assert_busy("the process list could not be read")

    def test_only_xcode_is_held_by_id(self):
        self.gates("""echo '{"holders": [{"label": "x"}], "waiters": []}'""")
        self.assert_busy("a gate runs or waits (x)", "--mas-id", reclaim.XCODE_ID)
        for other in ("4977998351", "49779983", ""):
            with self.subTest(other=other):
                done = self.idle("--mas-id", other)
                self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)

    def test_a_bad_call_is_not_idle(self):
        for args in ([], ["nope"], ["idle", "--mas-id"], ["holders"]):
            with self.subTest(args=args):
                done = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                                      text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(done.returncode, 2, done.stdout)


if __name__ == "__main__":
    unittest.main()
