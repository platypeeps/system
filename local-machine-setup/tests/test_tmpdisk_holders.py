"""tmpdisk_holders.py: the holders of a busy RAM disk, one line (sd:13712)."""

import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import tmpdisk_holders  # noqa: E402

MOUNT = "/Volumes/sd-tmp"
SCRIPT = pathlib.Path(tmpdisk_holders.__file__)


def lsof(*records):
    """lsof -F pcn lines: each record a pid, a command and its names."""
    out = []
    for pid, command, names in records:
        out += [f"p{pid}", f"c{command}"] + [f"f{i}\nn{name}" for i, name in enumerate(names)]
    return "\n".join(out).splitlines(keepends=True)


class Holders(unittest.TestCase):
    def line(self, *records, mount=MOUNT):
        return tmpdisk_holders.summary(tmpdisk_holders.holders(lsof(*records), mount))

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
        self.assertEqual(got.count("sd-local-gate-"), tmpdisk_holders.SHOWN)

    def test_a_control_character_in_a_name_keeps_one_line(self):
        got = self.line(("1", "vm\x1b[31m", [f"{MOUNT}/a\tb"]))
        self.assertNotIn("\x1b", got)
        self.assertNotIn("\t", got)

    def test_a_name_line_before_any_pid_is_ignored(self):
        lines = [f"n{MOUNT}/orphan\n", "p2\n", "cvm\n", f"n{MOUNT}/kept\n"]
        self.assertEqual(tmpdisk_holders.summary(tmpdisk_holders.holders(lines, MOUNT)),
                         "vm (pid 2, 1 handles) in kept")

    def test_the_command_reads_bytes_that_are_not_utf8(self):
        data = b"p1\ncvm\nn" + MOUNT.encode() + b"/gate-\xff\n"
        done = subprocess.run([sys.executable, str(SCRIPT), MOUNT], input=data, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.decode(), "vm (pid 1, 1 handles) in gate-�\n")

    def test_a_relative_mount_is_refused(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "sd-tmp"], input=b"", capture_output=True)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
