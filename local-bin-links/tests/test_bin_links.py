"""bin-links.sh no longer links the sd-workflow's commands, and sweeps the old links.

The pack's own installer links its commands into ~/.local/bin. A link in the
bin dir that this script made earlier shadows that install, and a link whose
command the pack dropped dangles. So any symlink whose target is inside the
pack checkout is swept, but only when the pack's installer has put the same
command in `$HOME/.local/bin` as an executable regular file whose symlink chain
avoids the bin dir, and that directory is on PATH, or when the link dangles. Otherwise the link is the only copy of a working
command and stays, with a message. `remove` deletes them all on request.
A regular file, or a link that points elsewhere, is never touched.

Fixtures: a fake pack checkout and a scratch bin dir, both through the
environment the script already reads.
"""

import os
import pathlib
import subprocess
import tempfile
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = FOLDER / "bin-links.sh"


class BinLinksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.pack = base / "pack"
        self.bin = base / "bin-common"
        self.home = base / "home"
        self.installed = self.home / ".local/bin"
        (self.pack / "bin").mkdir(parents=True)
        for name in ("sd", "sd-status", "sd-review"):
            self.command(name)
        # Not commands: a module, an executable with an extension, a
        # non-executable file, a directory, and something not named sd.
        (self.pack / "bin/sd_lib.py").write_text("")
        self.command("sd-helper.sh")
        (self.pack / "bin/sd-notes").write_text("#!/bin/sh\n")
        (self.pack / "bin/sd-dir").mkdir()
        self.command("other-tool")

    def command(self, name):
        path = self.pack / "bin" / name
        path.write_text("#!/bin/sh\necho ok\n")
        path.chmod(0o755)
        return path

    def run_script(self, verb, on_path=True, optional=None):
        path = os.environ["PATH"]
        if on_path:
            path = f"{self.installed}:{path}"
        env = dict(os.environ, BIN_LINKS_DIR=str(self.bin), SD_PACK_ROOT=str(self.pack),
                   HOME=str(self.home), PATH=path)
        env.pop("BIN_LINKS_OPTIONAL", None)
        if optional is not None:
            env["BIN_LINKS_OPTIONAL"] = optional
        result = subprocess.run([str(SCRIPT), verb], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def pack_links(self):
        return sorted(p.name for p in self.bin.iterdir()
                      if p.is_symlink() and os.readlink(p).startswith(str(self.pack)))

    def line(self, out, name):
        return next(line for line in out.splitlines() if line.split()[:1] == [name])

    def old_links(self, *names):
        """Links as an earlier bin-links made them: one per pack command."""
        self.bin.mkdir(exist_ok=True)
        for name in names:
            (self.bin / name).symlink_to(self.pack / "bin" / name)

    def install_replacement(self, *names):
        """The pack installer's copy: an executable in ~/.local/bin."""
        self.installed.mkdir(parents=True, exist_ok=True)
        for name in names:
            (self.installed / name).symlink_to(self.pack / "bin" / name)

    def test_install_links_no_pack_command(self):
        out = self.run_script("install")
        self.assertEqual(self.pack_links(), [])
        self.assertNotIn("sd-status", out)
        self.assertNotIn("sd-workflow not found", out)

    def test_install_removes_an_old_pack_link_and_prints_it(self):
        self.old_links("sd", "sd-status")
        self.install_replacement("sd", "sd-status")
        out = self.run_script("install")
        self.assertEqual(self.pack_links(), [])
        self.assertFalse(os.path.lexists(self.bin / "sd"))
        self.assertIn("removed", self.line(out, "sd-status"))

    def test_install_removes_a_dangling_pack_link(self):
        self.old_links("sd-review")
        (self.pack / "bin/sd-review").unlink()
        self.run_script("install")
        self.assertFalse(os.path.lexists(self.bin / "sd-review"))

    def test_a_pack_link_with_no_installed_replacement_is_kept(self):
        self.old_links("sd")
        out = self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))
        self.assertIn("kept pack link sd: no installed replacement (run make setup in the pack)", out)

    def test_a_pack_link_is_kept_when_the_replacement_is_not_on_path(self):
        self.old_links("sd")
        self.install_replacement("sd")
        out = self.run_script("install", on_path=False)
        self.assertTrue(os.path.islink(self.bin / "sd"))
        self.assertIn("kept pack link sd", out)
        self.assertIn("not on PATH", out)

    def test_a_pack_link_is_kept_when_the_replacement_is_not_executable(self):
        self.old_links("sd-notes")
        self.installed.mkdir(parents=True)
        (self.installed / "sd-notes").write_text("#!/bin/sh\n")
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd-notes"))

    # A replacement counts only when it runs on its own: an executable regular
    # file whose symlink chain never passes through the bin dir being swept.

    def test_a_pack_link_is_kept_when_the_replacement_is_a_directory(self):
        self.old_links("sd")
        (self.installed / "sd").mkdir(parents=True, mode=0o755)
        out = self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))
        self.assertIn("kept pack link sd: installed replacement is not an executable file", out)

    def test_a_pack_link_is_kept_when_the_replacement_is_a_fifo(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        os.mkfifo(self.installed / "sd", 0o755)
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_kept_when_the_replacement_dangles(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to(self.pack / "bin/gone")
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_kept_when_the_replacement_loops(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to("sd")
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_kept_when_the_replacement_links_to_it(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to(self.bin / "sd")
        out = self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))
        self.assertIn("kept pack link sd: installed replacement resolves through", out)

    def test_a_pack_link_is_kept_when_the_replacement_links_to_it_relatively(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to("../../../bin-common/sd")
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_kept_when_the_replacement_reaches_the_bin_dir_by_a_dir_link(self):
        self.old_links("sd")
        alias = pathlib.Path(self.tmp.name) / "alias"
        alias.symlink_to(self.bin)
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to(alias / "sd")
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_kept_when_the_replacement_links_to_another_swept_link(self):
        self.old_links("sd", "sd-status")
        self.install_replacement("sd-status")
        (self.installed / "sd").symlink_to(self.bin / "sd-status")
        self.run_script("install")
        self.assertFalse(os.path.lexists(self.bin / "sd-status"))
        self.assertTrue(os.path.islink(self.bin / "sd"))

    def test_a_pack_link_is_removed_when_the_replacement_links_relatively_into_the_pack(self):
        self.old_links("sd")
        self.installed.mkdir(parents=True)
        (self.installed / "sd").symlink_to("../../../pack/bin/sd")
        self.run_script("install")
        self.assertFalse(os.path.lexists(self.bin / "sd"))

    def test_a_pack_link_to_a_directory_is_not_ours(self):
        self.old_links("sd-dir")
        self.installed.mkdir(parents=True)
        (self.installed / "sd-dir").write_text("#!/bin/sh\n")
        (self.installed / "sd-dir").chmod(0o755)
        self.run_script("install")
        self.assertTrue(os.path.islink(self.bin / "sd-dir"))
        self.assertNotIn("sd-dir", self.run_script("status").split())

    def test_status_does_not_call_a_link_stale_when_the_replacement_is_a_directory(self):
        self.old_links("sd")
        (self.installed / "sd").mkdir(parents=True, mode=0o755)
        row = self.line(self.run_script("status"), "sd")
        self.assertIn("MISSING", row)
        self.assertNotIn("STALE", row)

    def test_a_pack_link_is_removed_when_the_replacement_is_on_path(self):
        self.old_links("sd")
        self.install_replacement("sd")
        out = self.run_script("install")
        self.assertFalse(os.path.lexists(self.bin / "sd"))
        self.assertIn("removed pack link", out)

    def test_the_installers_own_directory_is_never_swept(self):
        self.install_replacement("sd")
        env_bin = self.installed
        env = dict(os.environ, BIN_LINKS_DIR=str(env_bin), SD_PACK_ROOT=str(self.pack),
                   HOME=str(self.home), PATH=f"{env_bin}:{os.environ['PATH']}")
        subprocess.run([str(SCRIPT), "install"], env=env, capture_output=True, text=True, check=True)
        self.assertTrue(os.path.islink(env_bin / "sd"))

    def test_status_names_a_replaced_pack_link_stale(self):
        self.old_links("sd-status")
        self.install_replacement("sd-status")
        self.assertIn("STALE", self.line(self.run_script("status"), "sd-status"))
        self.assertTrue(os.path.islink(self.bin / "sd-status"))

    def test_status_names_an_unreplaced_pack_link_missing_its_replacement(self):
        self.old_links("sd-status")
        row = self.line(self.run_script("status"), "sd-status")
        self.assertIn("MISSING", row)
        self.assertIn("make setup", row)

    def test_a_real_file_with_a_pack_name_is_never_removed(self):
        self.bin.mkdir()
        (self.bin / "sd").write_text("#!/bin/sh\n")
        self.run_script("install")
        self.assertEqual((self.bin / "sd").read_text(), "#!/bin/sh\n")
        self.assertNotIn("sd", self.run_script("status").split())

    def test_a_link_elsewhere_is_not_ours(self):
        self.bin.mkdir()
        elsewhere = pathlib.Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "sd-live").write_text("#!/bin/sh\n")
        (self.bin / "sd-live").symlink_to(elsewhere / "sd-live")
        (self.bin / "sd-foreign").symlink_to(elsewhere / "sd-foreign")
        self.run_script("install")
        self.assertTrue(os.path.lexists(self.bin / "sd-live"))
        self.assertTrue(os.path.lexists(self.bin / "sd-foreign"))

    def test_remove_takes_old_pack_links(self):
        self.old_links("sd", "sd-review")
        self.run_script("remove")
        self.assertEqual(self.pack_links(), [])

    def test_repo_rows_are_still_linked(self):
        out = self.run_script("install")
        self.assertIn("repo-sync", out)
        self.assertTrue((self.bin / "repo-sync").is_symlink())

    def test_secrets_is_linked_and_runs_through_the_link(self):
        """sd:14538: `secrets doctor` was not on PATH on any machine."""
        self.run_script("install")
        link = self.bin / "secrets"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.path.realpath(link),
                         os.path.realpath(FOLDER.parent / "local-secrets/secrets.sh"))
        # Through the link the script must still find ../lib/config.sh.
        env = dict(os.environ, HOME=str(self.home), SYSTEM_TOOLS_CONFIG=str(self.home / "config"))
        done = subprocess.run([str(link), "help"], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("doctor", done.stdout)


class OptionalLinksTest(unittest.TestCase):
    """sd:11296: jev is opt-in; only a machine that names it gets the link."""

    setUp = BinLinksTest.setUp
    command = BinLinksTest.command
    run_script = BinLinksTest.run_script

    def test_jev_is_not_linked_unless_named(self):
        out = self.run_script("install")

        self.assertFalse((self.bin / "jev").exists() or (self.bin / "jev").is_symlink())
        self.assertIn("off", next(line for line in out.splitlines() if line.startswith("jev ")))

    def test_jev_is_linked_when_named(self):
        self.run_script("install", optional="other jev")

        self.assertTrue((self.bin / "jev").is_symlink())

    def test_a_name_that_only_contains_jev_does_not_opt_in(self):
        self.run_script("install", optional="jevx xjev")

        self.assertFalse((self.bin / "jev").is_symlink())

    def test_an_old_jev_link_goes_and_status_calls_it_extra(self):
        """machine-setup passes the profile's list, empty when it names nothing."""
        self.run_script("install", optional="jev")
        self.assertIn("EXTRA", next(line for line in self.run_script("status", optional="").splitlines()
                                    if line.startswith("jev ")))

        self.run_script("install", optional="")

        self.assertFalse((self.bin / "jev").is_symlink())

    def test_a_standalone_install_keeps_an_opted_in_jev_link(self):
        """sd:11296 review: a bare `install` knows no profile, so it neither adds nor removes jev."""
        self.run_script("install", optional="jev")

        out = self.run_script("install")
        status = self.run_script("status")

        self.assertTrue((self.bin / "jev").is_symlink())
        self.assertNotIn("removed", next(line for line in out.splitlines() if line.startswith("jev ")))
        self.assertNotIn("EXTRA", next(line for line in status.splitlines() if line.startswith("jev ")))

    def test_a_foreign_jev_is_left_alone(self):
        self.bin.mkdir(parents=True)
        (self.bin / "jev").write_text("#!/bin/sh\n")

        self.run_script("install")

        self.assertEqual((self.bin / "jev").read_text(), "#!/bin/sh\n")


if __name__ == "__main__":
    unittest.main()
