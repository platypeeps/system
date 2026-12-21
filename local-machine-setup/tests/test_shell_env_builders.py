"""The shell stage keeps env.sh out of a builder's shells (sd:15150).

A login bash and every zsh source ~/.config/shell/env.sh, so a headless
builder regained each credential its dispatcher had left out. The stage
guards the command that sources env.sh in ~/.bash_profile and ~/.zshenv: a
shell with SD_BUILD_RUN set skips it, and every other shell loads it as
before.
"""

import hashlib
import os
import shutil
import subprocess
import sys

from tests import test_claude_settings as base

TEST = '[ -f "$HOME/.config/shell/env.sh" ]'
SOURCE = '. "$HOME/.config/shell/env.sh"'
GUARD = '{ [ -n "${SD_BUILD_RUN:-}" ] || ' + SOURCE + '; }'
PROFILE = f"# keys live in ~/.config/shell/env.sh\nexport KEPT=1\nif {TEST}; then\n  {SOURCE}\nfi\nexport LAST=1\n"
ZSHENV = (f'if [ -z "$__ZSH_ENV_LOADED" ] && {TEST}; then\n  {SOURCE}\n'
          "  export __ZSH_ENV_LOADED=1\nfi\n")


class BuilderShells(base.SyntheticHome):
    def setUp(self):
        super().setUp()
        self.profile, self.zshenv = self.home / ".bash_profile", self.home / ".zshenv"
        env_sh = self.home / ".config/shell/env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text("export FAKE_SECRET=change-me\n")
        prefix = self.stubs.parent / "brew"
        base.write_exec(prefix / "bin/bash", "#!/bin/sh\nexit 0\n")
        base.write_exec(self.stubs / "brew", f'#!/bin/sh\n[ "$1" != --prefix ] || echo "{prefix}"\n')
        base.write_exec(self.stubs / "dscl", f'#!/bin/sh\necho "UserShell: {prefix}/bin/bash"\n')
        # No sudo here: the /etc/shells line is deferred, never written.
        base.write_exec(self.stubs / "sudo", "#!/bin/sh\nexit 1\n")
        self.zsh = shutil.which("zsh")
        if sys.platform == "darwin":
            self.assertIsNotNone(self.zsh, "macOS ships zsh")

    def stage(self, *flags):
        """The two stages that keep the loaders, in the order a full run has."""
        return self.run_tooling(*flags, stage="shell") + self.run_tooling(*flags, stage="dotfiles")

    def track(self, text):
        """The captured ~/.zshenv every profile shares."""
        self.tracked = self.config_root / "machine-setup/dotfiles/common/.zshenv"
        self.tracked.write_text(text)

    def write(self, profile=PROFILE, zshenv=ZSHENV):
        self.profile.write_text(profile)
        self.zshenv.write_text(zshenv)

    def loads(self, *argv, **env):
        """Whether the shell has the fake secret; its value is never printed."""
        run = subprocess.run([*argv, 'echo "${FAKE_SECRET+set}"'], capture_output=True, text=True, check=False,
                             env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", **env}, stdin=subprocess.DEVNULL)
        self.assertEqual((run.returncode, run.stderr), (0, ""), argv)
        return run.stdout == "set\n"

    def assert_only_builders_skip(self):
        for argv in [("/bin/bash", "-lc")] + ([(self.zsh, "-c")] if self.zsh else []):
            with self.subTest(argv=argv):
                self.assertFalse(self.loads(*argv, SD_BUILD_RUN="e3cb"))
                self.assertTrue(self.loads(*argv))
                self.assertTrue(self.loads(*argv, SD_BUILD_RUN=""))

    def backups(self, name):
        return [p.read_text() for p in self.backup_dir.glob(f"*/{name}.*")]

    def test_a_builder_shell_lacks_the_secret_and_another_has_it(self):
        self.write()
        self.stage("--apply")
        self.assert_only_builders_skip()

    def test_apply_changes_the_source_command_alone_once_after_a_backup(self):
        self.write()
        self.profile.chmod(0o600)
        out = self.stage("--apply")
        self.assertIn("DIFFERS ~/.bash_profile", out)
        self.assertIn("DIFFERS ~/.zshenv", out)
        self.assertEqual(self.profile.read_text(), PROFILE.replace("  " + SOURCE, "  " + GUARD))
        self.assertEqual(self.zshenv.read_text(), ZSHENV.replace("  " + SOURCE, "  " + GUARD))
        self.assertEqual(self.profile.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.backups(".bash_profile"), self.backups(".zshenv")), ([PROFILE], [ZSHENV]))
        after = self.profile.read_text(), self.zshenv.read_text()
        out = self.stage("--apply")
        self.assertIn("ok      ~/.bash_profile loads ~/.config/shell/env.sh, but not in a builder", out)
        self.assertIn("ok      ~/.zshenv loads ~/.config/shell/env.sh, but not in a builder", out)
        self.assertEqual((self.profile.read_text(), self.zshenv.read_text()), after)
        self.assertEqual(len(self.backups(".bash_profile")), 1)

    def test_a_dry_run_names_both_files_and_writes_nothing(self):
        self.write()
        out = self.stage()
        self.assertIn("DIFFERS ~/.bash_profile", out)
        self.assertIn("DIFFERS ~/.zshenv", out)
        self.assertEqual((self.profile.read_text(), self.zshenv.read_text()), (PROFILE, ZSHENV))
        self.assertEqual(self.backups(".bash_profile"), [])

    def test_each_spelling_of_the_loader_is_guarded(self):
        path = self.home / ".config/shell/env.sh"
        for line in (f"{TEST} && {SOURCE}", SOURCE, "source ~/.config/shell/env.sh", f". '{path}' 2>/dev/null",
                     f'[ ! -f "{path}" ] || . "${{HOME}}/.config/shell/env.sh" # keys', f"{TEST} && {SOURCE}; :"):
            with self.subTest(line=line):
                self.write(line, line)
                self.stage("--apply")
                self.assert_only_builders_skip()

    def test_a_missing_loader_is_added_guarded_on_its_own_line(self):
        self.write("# keys: ~/.config/shell/env.sh\nexport KEPT=1", "")
        out = self.stage("--apply")
        self.assertIn("MISSING ~/.bash_profile loader", out)
        self.assertFalse(self.loads("/bin/bash", "-lc", SD_BUILD_RUN="e3cb"))
        self.assertTrue(self.loads("/bin/bash", "-lc"))
        self.assertEqual(self.zshenv.read_text(), "")
        self.assertIn("ok      ~/.bash_profile loads", self.stage("--apply"))

    def test_an_absent_profile_is_created_with_the_guarded_loader(self):
        self.stage("--apply")
        self.assertFalse(self.loads("/bin/bash", "-lc", SD_BUILD_RUN="e3cb"))
        self.assertTrue(self.loads("/bin/bash", "-lc"))
        self.assertFalse(self.zshenv.exists())

    def test_a_loader_the_stage_cannot_guard_is_drift_and_untouched(self):
        for own in ('# SD_BUILD_RUN\nkeys="$HOME/.config/shell/env.sh"\n. "$keys"\n',
                    ". ~/.config/shell/env.sh2\n", ". ~/.config/shell/env.sh quiet\n"):
            with self.subTest(own=own):
                self.write(own)
                out = self.stage("--apply")
                self.assertIn("DIFFERS ~/.bash_profile names ~/.config/shell/env.sh in a form", out)
                self.assertEqual(self.profile.read_text(), own)

    def test_a_symlinked_file_stays_a_link(self):
        real = self.home / "dotfiles/zshenv"
        real.parent.mkdir()
        self.write()
        self.zshenv.rename(real)
        self.zshenv.symlink_to("dotfiles/zshenv")
        self.stage("--apply")
        self.assertEqual(os.readlink(self.zshenv), "dotfiles/zshenv")
        self.assertIn(GUARD, real.read_text())
        self.assertEqual([p.name for p in real.parent.iterdir()], ["zshenv"])

    def test_a_failed_step_leaves_the_file_whole_and_the_next_run_guards_it(self):
        # Each step in turn: the backup, the copy's rename, and the check
        # that no save came in between.
        for tool, only in (("cp", ".bash_profile."), ("mv", "sd15150"), ("cmp", "sd15150")):
            with self.subTest(tool=tool):
                self.write()
                stub = self.stubs / tool
                base.write_exec(stub, f'#!/bin/sh\ncase "$*" in *{only}*) exit 1 ;; esac\n'
                                      f'exec {shutil.which(tool)} "$@"\n')
                with self.assertRaisesRegex(AssertionError, "FAILED  "):  # the run exits 1
                    self.stage("--apply")
                self.assertEqual(self.profile.read_text(), PROFILE)
                self.assertEqual(list(self.home.glob("*sd15150*")), [])
                stub.unlink()
                self.stage("--apply")
                self.assert_only_builders_skip()

    def test_a_fresh_install_of_the_captured_zshenv_is_guarded(self):
        self.track(ZSHENV)
        self.stage("--apply")
        self.assertEqual(self.zshenv.read_text(), ZSHENV.replace("  " + SOURCE, "  " + GUARD))
        self.assertEqual(self.zshenv.stat().st_mode & 0o777, 0o600)
        self.assert_only_builders_skip()
        self.assertIn("ok      .zshenv\n", self.stage("--apply"))
        self.assertEqual(self.tracked.read_text(), ZSHENV)

    def test_the_guard_is_no_local_edit_so_the_captured_zshenv_still_refreshes(self):
        # As an install before the guard left it: the text and its record.
        record = self.state / "installed/dotfiles_.zshenv.sha"
        for moved_first in (False, True):
            with self.subTest(moved_first=moved_first):
                self.write()
                record.parent.mkdir(exist_ok=True)
                record.write_text(hashlib.sha256(ZSHENV.encode()).hexdigest() + "\n")
                self.track(ZSHENV)
                if not moved_first:
                    self.assertNotIn("edited here", self.stage("--apply"))
                    self.assert_only_builders_skip()
                self.track(ZSHENV + "export MOVED=1\n")
                self.assertIn("STALE   .zshenv", self.stage("--apply"))
                self.assertIn("export MOVED=1\n", self.zshenv.read_text())
                self.assert_only_builders_skip()
                self.assertIn("ok      .zshenv\n", self.stage("--apply"))

    def test_a_locally_edited_zshenv_is_guarded_and_keeps_its_edit(self):
        self.track(ZSHENV)
        self.write(zshenv=ZSHENV + "export MINE=1\n")
        self.assertIn("DIFFERS .zshenv", self.stage("--apply"))
        self.assertIn("export MINE=1\n", self.zshenv.read_text())
        self.assert_only_builders_skip()

    def test_a_guard_that_fails_installs_no_empty_zshenv(self):
        self.track(ZSHENV)
        self.write()
        stub = self.stubs / "sed"
        base.write_exec(stub, '#!/bin/sh\ncase "$*" in *SD_BUILD_RUN*) exit 1 ;; esac\n'
                              f'exec {shutil.which("sed")} "$@"\n')
        with self.assertRaisesRegex(AssertionError, "FAILED  "):  # the run exits 1
            self.run_tooling("--apply", "--force", stage="dotfiles")
        self.assertEqual(self.zshenv.read_text(), ZSHENV)
