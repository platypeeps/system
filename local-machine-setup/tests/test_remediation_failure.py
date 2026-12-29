"""One failing remediation is reported and the run goes on (sd:3543).

do_stages runs each stage bare under `set -e`, and the stage loops are
pipelines. A bare `run` whose command failed ended the loop, the stage and the
run: one dead formula stopped `setup --apply` before every later formula,
cask and stage. `run` now prints a FAILED line, the run goes on, and the run
ends with a summary of what failed and exit 1, so a nightly caller still sees
it. Stubs on PATH stand in for brew and launchctl; nothing real runs.
"""

import hashlib
import os
import pathlib
import pty
import select
import shutil
import stat
import time
import subprocess
import tempfile
import unittest

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
# The folders machine-setup.sh reads from its repository in these cases:
# itself, lib/ and the folders its envs stage seeds (ENVS).
COPIED = ("local-machine-setup", "lib", "local-notify", "local-statusline")

# Installs nothing; `install --formula bad-formula` fails, every call is logged. brew
# info reports each formula not installed, and pouring from a bottle.
BREW_STUB = r"""#!/bin/sh
printf '%s\n' "$*" >> "$BREW_LOG"
case "$*" in
  "install --formula bad-formula") echo "Error: bad-formula: download failed" >&2; exit 1 ;;
  "info --json=v2 --formula "*)
    printf '{"formulae": [{"name": "%s", "full_name": "%s", "installed": []}]}\n' "$4" "$4" ;;
  "install --dry-run --formula "*) printf '==> Would install 1 formula:\n%s 1.0\n' "$4" ;;
  "info --formula "*) printf '==> %s: stable 1.0 (bottled)\n' "$3" ;;
esac
exit 0
"""

# Nothing is loaded; bootout fails as it does for a label launchd does not
# hold, and bootstrap fails for the agent named in $BOOTSTRAP_FAILS.
LAUNCHCTL_STUB = r"""#!/bin/sh
printf '%s\n' "$*" >> "$LAUNCHCTL_LOG"
case "$1" in
  print|bootout) exit 1 ;;
  bootstrap) case "$3" in *"/$BOOTSTRAP_FAILS.plist") exit 5 ;; esac ;;
esac
exit 0
"""


# A stand-in for a real tool that fails when its last argument is $FAIL_TARGET
# (cp, mkdir) or names it, and runs the real tool otherwise.
FAILING_STUB = r"""#!/bin/sh
for last; do :; done
case "$last" in "$FAIL_TARGET") echo "{name}: $last: refused" >&2; exit 1 ;; esac
exec {real} "$@"
"""


def failing(name):
    return FAILING_STUB.replace("{name}", name).replace("{real}", shutil.which(name))


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def tracked_copy(target):
    """The tracked files the script reads, copied under `target`.

    No git-ignored file comes along: run from the checkout, live_env read
    an ignored local-notify/.env there (sd:6394).
    """
    names = subprocess.run(["git", "-C", str(FOLDER.parent), "ls-files", "-z", "--",
                            *COPIED], capture_output=True, text=True, check=True).stdout
    for name in filter(None, names.split("\0")):
        if "/tests/" in name:
            continue
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(FOLDER.parent / name, dst)
    return target

COMMIT = ("-c", "user.name=operator", "-c", "user.email=operator@example.test",
          "commit", "-q", "--allow-empty", "-m", "fixture")


class RemediationFailure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.config = fixture_config.copy_config(self.base)
        self.profiles = self.config / "machine-setup/profiles"
        self.home = self.base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        self.brew_log = self.base / "brew.log"
        self.launchctl_log = self.base / "launchctl.log"
        write_exec(self.stubs / "brew", BREW_STUB)
        write_exec(self.stubs / "launchctl", LAUNCHCTL_STUB)
        fixture_config.seal(self, self.stubs)
        self.root = tracked_copy(self.base / "repo")

    def run_verb(self, *args, **extra):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config),
            "BREW_LOG": str(self.brew_log),
            "LAUNCHCTL_LOG": str(self.launchctl_log),
            **extra,
        }
        return subprocess.run([str(self.root / "local-machine-setup/machine-setup.sh"), *args], env=env,
                              capture_output=True, text=True, cwd=self.tmp.name,
                              stdin=subprocess.DEVNULL, timeout=120)

    def log(self, path):
        return path.read_text().splitlines() if path.exists() else []

    def test_a_failed_formula_does_not_stop_the_formulae_and_casks_after_it(self):
        (self.profiles / "personal.brew").write_text("bad-formula\ngood-formula\n")
        (self.profiles / "personal.cask").write_text("good-cask\n")
        result = self.run_verb("update", "brew", "--apply")
        out = result.stdout
        self.assertIn("install --formula good-formula", self.log(self.brew_log), out + result.stderr)
        self.assertIn("install --cask --adopt good-cask", self.log(self.brew_log))
        self.assertIn("  FAILED  brew install --formula bad-formula (exit 1)\n", out)
        # The summary prints after the stage loop, so the loop went on.
        self.assertIn("failed — 1 remediation(s) did not finish; fix them, then re-run:\n"
                      "    brew install --formula bad-formula\n", out)
        self.assertEqual(result.returncode, 1, out + result.stderr)

    def test_a_run_with_no_failure_prints_no_summary_and_exits_0(self):
        (self.profiles / "personal.brew").write_text("good-formula\n")
        result = self.run_verb("update", "brew", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("FAILED", result.stdout)
        self.assertNotIn("did not finish", result.stdout)

    def agent_prompt_refuses(self, body, rc=1):
        write_exec(self.root / "local-agent-prompt/agent-prompt.sh", f"#!/bin/sh\n{body}exit {rc}\n")
        return self.run_verb("update", "prompts", "--apply")

    EDITED = ("echo '  DIFFERS claude /h/.claude/CLAUDE.md \u2014 block edited in place; keep it with'\n"
              "echo \"          'capture claude --apply', or discard it with 'refresh --force'\"\n")

    def test_an_agent_prompt_block_edited_in_place_is_not_a_failed_run(self):
        # sd:6730: refresh refuses a block edited in place and exits 1; that
        # waits for a person to pick a side, as an in-place dotfile does, and
        # status asks for attention for it (sd:5064).
        # refresh exits 2 for that refusal alone.
        result = self.agent_prompt_refuses(self.EDITED, rc=2)
        self.assertIn("  DIFFERS claude /h/.claude/CLAUDE.md", result.stdout)
        self.assertNotIn("FAILED", result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_edit_does_not_hide_a_refresh_that_failed_otherwise(self):
        # Review of sd:6730: an edited target printed DIFFERS while another
        # target's error went to stderr only; the DIFFERS line passed it.
        result = self.agent_prompt_refuses(
            self.EDITED + "echo 'agent-prompt.sh: /h/.codex/AGENTS.md: invalid managed block markers' >&2\n")
        self.assertIn("  FAILED  agent-prompt.sh refresh --apply (exit 1)\n", result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_an_agent_prompt_refresh_that_fails_otherwise_is_a_failed_run(self):
        result = self.agent_prompt_refuses("echo 'agent-prompt.sh: no prompt/shared.md to distribute' >&2\n")
        self.assertIn("  FAILED  agent-prompt.sh refresh --apply (exit 1)\n", result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_update_moves_stray_copies_to_backups_and_prunes_old_ones(self):
        # sd:6731: one backups/<host>/ folder, pruned at 30 days. A copy left
        # beside a profile moves there with its clock restarted.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        backups = self.config / "machine-setup/backups/fixturehost"
        backups.mkdir(parents=True)
        old, young = backups / "personal.brew.20200101000000", backups / "personal.cask.20990101000000"
        old.write_text("old\n")
        young.write_text("young\n")
        os.utime(old, (time.time() - 31 * 86400,) * 2)
        stray = self.profiles / "personal.cron.pre-example-2020-01-01"
        stray.write_text("stray\n")
        os.utime(stray, (time.time() - 400 * 86400,) * 2)
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(old.exists(), result.stdout)
        self.assertTrue(young.exists())
        self.assertFalse(stray.exists())
        self.assertEqual((backups / f"machine-setup_profiles_{stray.name}").read_text(), "stray\n")
        self.assertIn("  pruned  backups/fixturehost/personal.brew.20200101000000", result.stdout)

    def test_migration_overwrites_no_copy_of_the_same_name(self):
        # Review of sd:6731: two strays of one name, and one already in
        # backups/, each keep their bytes.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        backups = self.config / "machine-setup/backups/fixturehost"
        backups.mkdir(parents=True)
        (backups / "machine-setup_profiles_x.bak-1").write_text("kept\n")
        (self.profiles / "x.bak-1").write_text("profiles\n")
        (self.config / "machine-setup/dotfiles/x.bak-1").write_text("dotfiles\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(p.read_text() for p in backups.iterdir()),
                         ["dotfiles\n", "kept\n", "profiles\n"], result.stdout)

    def test_a_config_root_with_a_trailing_slash_keeps_its_backups_ageing(self):
        # sd:16221: the backups folder did not match, so each update moved
        # its copies back into it with a new clock.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        backup = self.config / "machine-setup/backups/fixturehost/x.bak-1"
        backup.parent.mkdir(parents=True)
        backup.write_text("x\n")
        os.utime(backup, (time.time() - 31 * 86400,) * 2)

        result = self.run_verb("update", "prompts", "--apply", SYSTEM_TOOLS_CONFIG=f"{self.config}/")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(backup.parent.iterdir()), [], result.stdout)

    def test_a_stray_copy_anywhere_under_the_config_root_moves_and_ages_out(self):
        # sd:16221: only machine-setup's own folder was read, at depth 2, so
        # 52 copies elsewhere never aged out. The name keeps the folder.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        backups = self.config / "machine-setup/backups/fixturehost"
        strays = {"repo-sync/x.conf.bak-20260101": "repo-sync_x.conf.bak-20260101",
                  "notify/x.conf.bak-20260101": "notify_x.conf.bak-20260101",
                  "machine-setup/dotfiles/personal/.aws/config.bak-20261020043921":
                      "machine-setup_dotfiles_personal_.aws_config.bak-20261020043921"}
        kept = [".git/refs/heads/x.bak-1", "repo-sync/x.conf", "machine-setup/backups/otherhost/x.bak-1"]
        # A real repository: under a broken or empty one every copy stays.
        for args in (("init", "-q"), COMMIT):
            subprocess.run(["git", "-C", str(self.config), *args], check=True, env=fixture_config.git_env())
        for name in [*strays, *kept]:
            path = self.config / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{name}\n")
            os.utime(path, (time.time() - 400 * 86400,) * 2)
        # Only a file moves: a link stays.
        link = self.config / "repo-sync/link.bak-1"
        link.symlink_to(self.config / "repo-sync/gone")

        result = self.run_verb("update", "prompts", "--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in backups.iterdir()),
                         sorted(strays.values()), result.stdout)
        self.assertEqual([n for n in strays if (self.config / n).exists()], [])
        self.assertEqual([n for n in kept if not (self.config / n).exists()], [])
        self.assertTrue(link.is_symlink())

        for path in backups.iterdir():
            os.utime(path, (time.time() - 31 * 86400,) * 2)
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(backups.iterdir()), [], result.stdout)

    def test_a_folder_named_like_a_copy_stays_with_its_work(self):
        # sd:16221 review: a nested checkout named like a copy moved whole,
        # and its uncommitted work was deleted 30 days later.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        folders = [self.config / "repo-sync/archive.bak-1",
                   self.config / "machine-setup/backups/fixturehost/archive.bak-1"]
        work = [folder / name for folder in folders for name in ("work.txt", "work.txt.bak-1")]
        for folder in folders:
            folder.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(folder)], check=True, env=fixture_config.git_env())
        for path in work:
            path.write_text("uncommitted\n")
        for path in [*work, *folders]:
            os.utime(path, (time.time() - 31 * 86400,) * 2)
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([str(p) for p in work if not p.exists()], [], result.stdout)

    def test_a_tracked_file_named_like_a_copy_stays(self):
        # sd:16221: the config root can be a clone. A file git tracks is
        # no stray copy.
        # Unquoted, git reads a leading colon as pathspec magic.
        tracked = [self.config / "hooks.bak-1", self.config / ":x.bak-1"]
        for path in tracked:
            path.write_text("repos: []\n")
        stray = self.config / "repo-sync/x.conf.bak-1"
        stray.parent.mkdir()
        stray.write_text("stray\n")
        for args in (("init", "-q"), ("add", *(f"./{path.name}" for path in tracked)), COMMIT):
            subprocess.run(["git", "-C", str(self.config), *args], check=True,
                           env=fixture_config.git_env())
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.name for p in tracked if not p.exists()], [], result.stdout)
        self.assertFalse(stray.exists(), result.stdout)

    def test_a_tracked_file_stays_when_git_cannot_read_its_index(self):
        # sd:16221 review: git exits 128 on a corrupt index, which read as
        # untracked, so a tracked file moved and aged out.
        tracked = self.config / "hooks.bak-1"
        tracked.write_text("repos: []\n")
        for args in (("init", "-q"), ("add", tracked.name)):
            subprocess.run(["git", "-C", str(self.config), *args], check=True,
                           env=fixture_config.git_env())
        (self.config / ".git/index").write_text("corrupt\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(tracked.exists(), result.stdout)
        self.assertIn("  kept    hooks.bak-1: git cannot tell whether it is tracked", result.stdout)

    def test_a_tracked_file_stays_when_git_cannot_read_its_repository(self):
        # sd:16221 review: with a damaged HEAD git finds no repository at all,
        # as in a folder outside one, so a tracked file moved and aged out.
        tracked = self.config / "repo-sync/hooks.bak-1"
        tracked.parent.mkdir(exist_ok=True)
        tracked.write_text("repos: []\n")
        for args in (("init", "-q"), ("add", "repo-sync/hooks.bak-1")):
            subprocess.run(["git", "-C", str(self.config), *args], check=True,
                           env=fixture_config.git_env())
        (self.config / ".git/HEAD").write_text("corrupt\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(tracked.exists(), result.stdout)
        self.assertIn("  kept    repo-sync/hooks.bak-1: git cannot tell whether it is tracked",
                      result.stdout)

    def test_a_tracked_file_stays_when_the_index_is_gone(self):
        # sd:16221 review: git reads a missing index as an empty one, so a
        # committed file with a local edit moved and aged out.
        for name, commit, lost in (("committed", True, "index"), ("staged", False, "index"),
                                   ("nested", True, "sub/.git/HEAD"), ("parent", True, "")):
            with self.subTest(case=name):
                root = self.config / f"repo-{name}"
                tracked = root / "sub/hooks.bak-1"
                tracked.parent.mkdir(parents=True)
                tracked.write_text("repos: []\n")
                # nested: git skips a damaged repository and asks the parent.
                # parent: a repository made later inside one that tracks the file.
                repo = tracked.parent if name == "nested" else root
                calls = [(root, "init", "-q"), (repo, "init", "-q"), (repo, "add", str(tracked))]
                if commit:
                    calls.append((repo, *COMMIT))
                if name == "nested":
                    calls.append((root, "read-tree", "--empty"))
                if name == "parent":
                    calls += [(tracked.parent, "init", "-q"), (tracked.parent, "read-tree", "--empty")]
                for folder, *args in calls:
                    subprocess.run(["git", "-C", str(folder), *args], check=True, env=fixture_config.git_env())
                if name == "nested":
                    (root / lost).write_text("corrupt\n")
                elif lost:
                    (root / ".git" / lost).unlink()
                tracked.write_text("edited\n")
                result = self.run_verb("update", "prompts", "--apply")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(tracked.exists(), result.stdout)

    def test_an_untracked_live_dotfile_named_like_a_copy_stays(self):
        # sd:16221 review: `*.pre-*` matched .pre-commit-config.yaml, which
        # only git's index saved. A copy has its file's name before the mark.
        live = [self.config / ".pre-commit-config.yaml", self.config / "repo-sync/.pre-commit-hooks.yaml",
                self.config / "repo-sync/.bak-rules"]
        live[1].parent.mkdir()
        for path in live:
            path.write_text("live\n")
        copy = self.config / "repo-sync/.pre-commit-config.yaml.bak-1"
        copy.write_text("copy\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.name for p in live if not p.exists()], [], result.stdout)
        self.assertFalse(copy.exists(), result.stdout)

    def test_a_command_named_like_a_copy_stays(self):
        # sd:16223 review: each file in a dotfiles .local/bin is a command
        # (dotfile_list), whatever its name; the folder above still ages out.
        # MACHINE_SETUP_DOTFILE_DIR can name another folder under the root.
        copy = self.config / "machine-setup/dotfiles/personal/.local/x.conf.bak-1"
        commands = [self.config / f"{folder}/.local/bin/deploy.pre-migration-2026-12-29"
                    for folder in ("machine-setup/dotfiles/personal", "custom/work")]
        for path in (*commands, copy):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p for p in commands if not p.exists()], [], result.stdout)
        self.assertFalse(copy.exists(), result.stdout)

    def test_an_untracked_live_file_with_the_mark_inside_its_name_stays(self):
        # sd:16221 review: hooks.pre-commit.yaml moved, and was deleted 30
        # days later. Only a name that ends in a stamp is a copy.
        folder = self.config / "repo-sync"
        folder.mkdir()
        live = [folder / name for name in (
            "hooks.pre-commit.yaml", "hooks.pre-commit", "x.conf.pre-2", "x.bak-rules", "x.bak-1.yaml",
            "x.bak-1-rules", "x.pre-move-2026-01-01.yaml")]
        copies = [folder / name for name in (
            "x.conf.bak-14027-20261216-063805", "x.conf.bak-2026-11-25", "hooks.pre-commit.yaml.bak-3036",
            "x.conf.pre-move-2026-01-01")]
        for path in live + copies:
            path.write_text("x\n")
        result = self.run_verb("update", "prompts", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.name for p in live if not p.exists()], [], result.stdout)
        self.assertEqual([p.name for p in copies if p.exists()], [], result.stdout)

    def test_a_newline_in_a_name_reaches_no_other_file(self):
        # sd:16221 review: the loops read one path a line, so a name with a
        # newline named another file, which was moved or removed.
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho FixtureHost\n")
        live = self.base / "live.conf"
        live.write_text("live\n")
        # Its path is three lines, and the second is live's own path.
        nested = self.config / "a\n" / str(live.parent)[1:] / "live.conf\nz.bak-1"
        nested.parent.mkdir(parents=True)
        nested.write_text("copy\n")
        # A root whose first line is live's path.
        root = self.base / "live.conf\nroot"
        root.symlink_to(self.config)
        (self.config / "x.bak-1").write_text("copy\n")
        # Its second line is live's name in the folder the verb runs in.
        old = self.config / "machine-setup/backups/fixturehost/old\nlive.conf"
        old.parent.mkdir(parents=True)
        old.write_text("copy\n")
        os.utime(old, (time.time() - 31 * 86400,) * 2)
        for config in (self.config, root):
            with self.subTest(config=config.name):
                result = self.run_verb("update", "prompts", "--apply", SYSTEM_TOOLS_CONFIG=str(config))
                self.assertTrue(live.exists(), result.stdout)
                self.assertNotIn("pruned", result.stdout)
                self.assertTrue(nested.exists() and old.exists())
                live.write_text("live\n")

    def test_a_plist_whose_label_is_not_its_name_is_not_installed(self):
        # sd:3547: launchd loads a plist under its own Label. One that differs
        # read UNLOADED every run, and its bootstrap failed on the label
        # already loaded.
        labels = [line.strip() for line in (self.profiles / "personal.agent").read_text().splitlines()
                  if line.strip() and not line.startswith("#")]
        template = self.config / f"machine-setup/launchagents/{labels[0]}.plist"
        template.write_text(template.read_text().replace("@LABEL@", "org.example.renamed"))
        (self.home / "Library/LaunchAgents").mkdir(parents=True)
        result = self.run_verb("update", "agents", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {labels[0]} — {template} names Label 'org.example.renamed'; "
                      "launchd would load it under that name", out)
        self.assertFalse((self.home / f"Library/LaunchAgents/{labels[0]}.plist").exists(), out)
        bootstraps = [line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")]
        self.assertFalse([b for b in bootstraps if b.endswith(f"/{labels[0]}.plist")], bootstraps)
        self.assertTrue([b for b in bootstraps if b.endswith(f"/{labels[1]}.plist")], out + result.stderr)

    def test_a_refused_bootstrap_is_reported_and_the_next_agent_still_loads(self):
        labels = [line.strip() for line in (self.profiles / "personal.agent").read_text().splitlines()
                  if line.strip() and not line.startswith("#")]
        self.assertGreaterEqual(len(labels), 2)
        (self.home / "Library/LaunchAgents").mkdir(parents=True)
        result = self.run_verb("update", "agents", "--apply", BOOTSTRAP_FAILS=labels[0])
        out = result.stdout
        bootstraps = [line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")]
        self.assertTrue(any(line.endswith(f"/{labels[1]}.plist") for line in bootstraps), out + result.stderr)
        self.assertIn("  FAILED  launchctl bootstrap gui/", out)
        self.assertIn(f"/{labels[0]}.plist (exit 5)\n", out)
        self.assertEqual(result.returncode, 1, out + result.stderr)

    def test_a_bootout_of_a_label_launchd_does_not_hold_is_not_a_failure(self):
        # STALE: the installed plist is the recorded one, the repo moved. The
        # stage boots the old job out before it bootstraps the new file, and
        # bootout fails when launchd holds nothing under that label.
        label, _ = self.stale_agent()
        result = self.run_verb("update", "agents", "--apply")
        self.assertIn(f"  STALE   {label}", result.stdout, result.stdout + result.stderr)
        self.assertIn("bootout gui/", "\n".join(self.log(self.launchctl_log)))
        self.assertNotIn("FAILED", result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def stale_agent(self):
        """An installed plist this run sees as STALE: recorded, and the repo moved."""
        label = "local.system-tools.sd-serve"
        (self.profiles / "personal.agent").write_text(f"{label}\n")
        plist = self.home / "Library/LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("<plist>older</plist>\n")
        installed = self.state / "installed"
        installed.mkdir()
        digest = hashlib.sha256(b"<plist>older</plist>\n").hexdigest()
        (installed / f"agents_{label}.sha").write_text(digest + "\n")
        return label, plist

    def test_a_failed_backup_skips_the_overwrite_it_guards(self):
        # Under set -e a failed backup ended the run before the overwrite.
        # run now goes on, so the backup's failure must still stop the copy.
        label, plist = self.stale_agent()
        write_exec(self.stubs / "cp", '#!/bin/sh\ncase "$*" in */backups/*) exit 1 ;; esac\nexec /bin/cp "$@"\n')
        result = self.run_verb("update", "agents", "--apply")
        out = result.stdout
        self.assertIn(f"  FAILED  backup_file {plist} (exit 1)\n", out, out + result.stderr)
        self.assertEqual(plist.read_text(), "<plist>older</plist>\n")
        self.assertFalse([line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")])
        self.assertEqual(result.returncode, 1)

    def test_a_failed_env_append_is_not_recorded_so_the_next_run_retries(self):
        template = self.config / "machine-setup/envs/personal/local-notify.env"
        template.parent.mkdir(parents=True)
        template.write_text("A=1\nB=2\n")
        live = self.config / "notify/.env"
        live.parent.mkdir(parents=True)
        live.write_text("A=1\n")
        record = self.state / "installed/envs_local-notify.sha"
        record.parent.mkdir(parents=True)
        older = hashlib.sha256(b"A=1\n").hexdigest()
        record.write_text(older + "\n")
        live.chmod(0o400)
        first = self.run_verb("update", "envs", "--apply")
        self.assertIn(f"  FAILED  append B to {live} (exit ", first.stdout, first.stdout + first.stderr)
        self.assertEqual(first.returncode, 1)
        self.assertEqual(record.read_text().strip(), older)
        live.chmod(0o600)
        # The first run's backup kept the 0400 mode and, inside one second,
        # its name: the retry would fail to overwrite it.
        for backup in live.parent.glob(".env.bak-*"):
            backup.unlink()
        second = self.run_verb("update", "envs", "--apply")
        self.assertIn("appended from the template", second.stdout, second.stdout + second.stderr)
        self.assertEqual(live.read_text(), "A=1\nB=2\n")
        self.assertEqual(record.read_text().strip(), hashlib.sha256(b"A=1\nB=2\n").hexdigest())
        self.assertEqual(second.returncode, 0)

    # ------------------------------------------------- dependent steps ----
    # A step that later steps depend on stops them when it fails: the next
    # independent item still runs. Each case fails one step and checks that
    # nothing after it in the same sequence ran or was recorded.

    def test_a_failed_agent_copy_records_nothing_and_loads_nothing(self):
        # No LaunchAgents folder, so the copy of a MISSING agent fails.
        result = self.run_verb("update", "agents", "--apply")
        out = result.stdout
        self.assertIn("  FAILED  cp ", out, out + result.stderr)
        self.assertEqual([line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")], [], out)
        self.assertFalse((self.state / "installed").exists())
        self.assertEqual(result.returncode, 1)

    # A cp that fails part-way: a full disk leaves a part file behind.
    PART_COPY_STUB = r"""#!/bin/sh
for last; do :; done
case "$last" in "$FAIL_TARGET"|"$FAIL_TARGET.new") printf '<plist>trunc' > "$last"; exit 1 ;; esac
exec /bin/cp "$@"
"""

    def agent_branch(self, branch):
        """An installed agent that reaches one of the three overwrite branches."""
        label, plist = self.stale_agent()
        record = self.state / f"installed/agents_{label}.sha"
        if branch == "edited":
            record.write_text(sha("<plist>as installed</plist>\n") + "\n")
        elif branch == "unrecorded":
            record.unlink()
        return label, plist, record, ("--force",) if branch != "stale" else ()

    def assert_part_copy_leaves_the_job(self, branch, word, says):
        # The job stays loaded on its old plist: no bootout, no bootstrap,
        # and no part file in place of the plist.
        label, plist, record, extra = self.agent_branch(branch)
        before = record.read_text() if record.exists() else None
        write_exec(self.stubs / "cp", self.PART_COPY_STUB)
        result = self.run_verb("update", "agents", "--apply", *extra, FAIL_TARGET=str(plist))
        out = result.stdout
        self.assertIn(f"  {word} {label} — {says}", out, out + result.stderr)
        self.assertIn("  FAILED  cp ", out)
        self.assertEqual(plist.read_text(), "<plist>older</plist>\n", out)
        self.assertEqual(list(plist.parent.glob("*.new")), [])
        self.assertEqual(record.read_text() if record.exists() else None, before)
        self.assertEqual([line for line in self.log(self.launchctl_log)
                          if line.startswith(("bootout ", "bootstrap "))], [], out)
        self.assertEqual(result.returncode, 1)

    def test_a_part_copy_over_a_stale_agent_leaves_the_job_on_its_old_plist(self):
        self.assert_part_copy_leaves_the_job("stale", "STALE  ", "untouched here")

    def test_a_part_copy_over_an_edited_agent_leaves_the_job_on_its_old_plist(self):
        self.assert_part_copy_leaves_the_job("edited", "DIFFERS", "edited here; --force")

    def test_a_part_copy_over_an_unrecorded_agent_leaves_the_job_on_its_old_plist(self):
        self.assert_part_copy_leaves_the_job("unrecorded", "DIFFERS", "nothing recorded; --force")

    def test_a_failed_rename_loads_the_old_plist_back(self):
        # The job is out by then. A rename leaves no part file, so the plist
        # in place is the old one, whole, and it goes back in.
        label, plist, record, _ = self.agent_branch("stale")
        before = record.read_text()
        write_exec(self.stubs / "mv", failing("mv"))
        result = self.run_verb("update", "agents", "--apply", FAIL_TARGET=str(plist))
        out = result.stdout
        self.assertIn(f"  FAILED  mv {plist}.new {plist} (exit 1)\n", out, out + result.stderr)
        self.assertEqual(plist.read_text(), "<plist>older</plist>\n")
        self.assertEqual(list(plist.parent.glob("*.new")), [])
        self.assertEqual(record.read_text(), before)
        self.assertEqual([line for line in self.log(self.launchctl_log)
                          if line.startswith(("bootout ", "bootstrap "))],
                         [f"bootout gui/{os.getuid()}/{label}", f"bootstrap gui/{os.getuid()} {plist}"], out)
        self.assertEqual(result.returncode, 1)

    def test_a_part_copy_of_a_missing_agent_leaves_no_plist(self):
        # A part file would read as a local edit on the next run, which then
        # refuses to overwrite it without --force.
        label = "local.system-tools.sd-serve"
        (self.profiles / "personal.agent").write_text(f"{label}\n")
        plist = self.home / "Library/LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True)
        write_exec(self.stubs / "cp", self.PART_COPY_STUB)
        result = self.run_verb("update", "agents", "--apply", FAIL_TARGET=str(plist))
        out = result.stdout
        self.assertIn("  FAILED  cp ", out, out + result.stderr)
        self.assertEqual(list(plist.parent.iterdir()), [])
        self.assertEqual([line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")], [], out)
        self.assertEqual(result.returncode, 1)

    def test_a_stale_agent_whose_old_job_will_not_boot_out_is_not_bootstrapped_over(self):
        # The copy waits for the bootout: a new plist under the old loaded job
        # would read "ok" on the next run while launchd runs the old one.
        label, plist = self.stale_agent()
        record = self.state / f"installed/agents_{label}.sha"
        before = record.read_text()
        write_exec(self.stubs / "launchctl", '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$LAUNCHCTL_LOG"\n'
                   'case "$1" in bootout) exit 5 ;; esac\nexit 0\n')
        result = self.run_verb("update", "agents", "--apply")
        out = result.stdout
        self.assertEqual(plist.read_text(), "<plist>older</plist>\n", out)
        self.assertEqual(record.read_text(), before)
        self.assertIn("  FAILED  launchctl bootout gui/", out, out + result.stderr)
        self.assertIn(f"/{label} (exit 5)\n", out)
        self.assertEqual([line for line in self.log(self.launchctl_log) if line.startswith("bootstrap ")], [], out)
        self.assertEqual(result.returncode, 1)

    def dotfile(self, name, text):
        src = self.config / "machine-setup/dotfiles/common" / name
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(text)
        return self.home / name

    def test_a_failed_forced_dotfile_copy_is_not_recorded(self):
        # Recording the local edit as installed would let the next plain
        # update read it STALE and overwrite it without --force.
        dst = self.dotfile(".gitconfig", "[user]\n\tname = Example\n")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("[user]\n\tname = Edited here\n")
        write_exec(self.stubs / "cp", failing("cp"))
        result = self.run_verb("update", "dotfiles", "--apply", "--force", FAIL_TARGET=str(dst))
        out = result.stdout
        self.assertIn("  FAILED  cp ", out, out + result.stderr)
        self.assertEqual(dst.read_text(), "[user]\n\tname = Edited here\n")
        self.assertFalse((self.state / "installed/dotfiles_.gitconfig.sha").exists(), out)
        self.assertEqual(result.returncode, 1)

    def test_a_failed_dotfile_folder_skips_the_copy(self):
        dst = self.dotfile(".config/gh/config.yml", "git_protocol: ssh\n")
        write_exec(self.stubs / "mkdir", failing("mkdir"))
        result = self.run_verb("update", "dotfiles", "--apply", FAIL_TARGET=str(dst.parent))
        out = result.stdout
        self.assertIn(f"  FAILED  mkdir -p {dst.parent} (exit 1)\n", out, out + result.stderr)
        self.assertNotIn("FAILED  cp", out)
        self.assertFalse(dst.exists())
        self.assertEqual(result.returncode, 1)

    def test_a_dotfile_merge_whose_awk_fails_leaves_the_dotfile(self):
        # .aws/config keeps this machine's login_session lines through
        # keep_sessions_cp: awk writes a merge and mv puts it in place. A
        # failed awk must not move a half-written merge over the file.
        dst = self.home / ".aws/config"
        dst.parent.mkdir(parents=True)
        dst.write_text("[profile old]\nregion = us-east-1\n")
        installed = self.state / "installed"
        installed.mkdir()
        (installed / "dotfiles_.aws_config.sha").write_text(sha(dst.read_text()) + "\n")
        write_exec(self.stubs / "awk", '#!/bin/sh\ncase "$*" in *"-v re="*) exit 2 ;; esac\n'
                   f'exec {shutil.which("awk")} "$@"\n')
        result = self.run_verb("update", "dotfiles", "--apply")
        out = result.stdout
        self.assertIn("  STALE   .aws/config", out, out + result.stderr)
        self.assertIn("  FAILED  keep_sessions_cp .aws/config ", out)
        self.assertEqual(dst.read_text(), "[profile old]\nregion = us-east-1\n")
        self.assertEqual(list(dst.parent.glob("config.merge.*")), [])
        self.assertEqual(result.returncode, 1)

    def test_the_envs_stage_reads_the_root_the_case_controls(self):
        # sd:6394: the script ran from the checkout, so live_env's fallback
        # read a git-ignored local-notify/.env there and the seed case saw
        # DIFFERS where it wanted MISSING. A .env planted in the case's root
        # is the one the stage reads.
        template = self.config / "machine-setup/envs/personal/local-notify.env"
        template.parent.mkdir(parents=True)
        template.write_text("A=1\n")
        (self.root / "local-notify/.env").write_text("A=2\n")
        result = self.run_verb("update", "envs")
        self.assertIn("  DIFFERS local-notify/.env", result.stdout,
                      result.stdout + result.stderr)

    def test_a_failed_env_seed_records_no_template(self):
        template = self.config / "machine-setup/envs/personal/local-notify.env"
        template.parent.mkdir(parents=True)
        template.write_text("A=1\n")
        live = self.config / "notify/.env"
        live.parent.mkdir(parents=True)
        live.parent.chmod(0o500)
        self.addCleanup(live.parent.chmod, 0o700)
        result = self.run_verb("update", "envs", "--apply")
        out = result.stdout
        self.assertIn(f"  MISSING {live}", out, out + result.stderr)
        self.assertIn("  FAILED  ", out)
        self.assertFalse(live.exists())
        self.assertFalse((self.state / "installed/envs_local-notify.sha").exists(), out)
        self.assertEqual(result.returncode, 1)

    def test_a_failed_template_read_is_not_an_append(self):
        # sed piped into head reported head's status: a failed read of the
        # template appended nothing and still recorded the template.
        template = self.config / "machine-setup/envs/personal/local-notify.env"
        template.parent.mkdir(parents=True)
        template.write_text("A=1\nB=2\n")
        live = self.config / "notify/.env"
        live.parent.mkdir(parents=True)
        live.write_text("A=1\n")
        record = self.state / "installed/envs_local-notify.sha"
        record.parent.mkdir(parents=True)
        older = sha("A=1\n")
        record.write_text(older + "\n")
        write_exec(self.stubs / "sed", failing("sed"))
        result = self.run_verb("update", "envs", "--apply", FAIL_TARGET=str(template))
        out = result.stdout
        self.assertIn(f"  FAILED  append B to {live} (exit 1)\n", out, out + result.stderr)
        self.assertEqual(record.read_text().strip(), older)
        self.assertEqual(result.returncode, 1)

    def test_a_record_that_cannot_be_written_is_reported_and_the_run_goes_on(self):
        # A file where the record folder belongs: mkdir fails. Under set -e
        # that ended the run with no FAILED line.
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "installed").write_text("")
        first = self.dotfile(".gitconfig", "[user]\n\tname = Example\n")
        second = self.dotfile(".config/gh/config.yml", "git_protocol: ssh\n")
        result = self.run_verb("update", "dotfiles", "--apply")
        out = result.stdout
        self.assertIn("  FAILED  record_hash dotfiles/.gitconfig (exit 1)\n", out, out + result.stderr)
        self.assertIn("  FAILED  record_hash dotfiles/.config/gh/config.yml (exit 1)\n", out)
        self.assertTrue(first.exists() and second.exists(), out)
        self.assertEqual(result.returncode, 1)

    def claude(self, fail):
        """A `claude` stub that logs each call and fails `plugin $fail`."""
        self.claude_log = self.base / "claude.log"
        write_exec(self.stubs / "claude", '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$CLAUDE_LOG"\n'
                   f'case "$*" in "plugin {fail}"*) exit 1 ;; esac\nexit 0\n')

    def test_a_failed_marketplace_add_skips_the_plugin_install(self):
        self.claude("marketplace add")
        result = self.run_verb("update", "tooling", "--apply", CLAUDE_LOG=str(self.base / "claude.log"))
        out = result.stdout
        self.assertIn("  FAILED  claude plugin marketplace add jarrodwatts/claude-hud (exit 1)\n", out,
                      out + result.stderr)
        self.assertNotIn("plugin install claude-hud@claude-hud", self.log(self.claude_log))
        self.assertEqual(result.returncode, 1)

    def test_a_failed_hud_config_folder_skips_the_seeded_config(self):
        self.claude("none")
        folder = self.home / ".claude/plugins/claude-hud"
        write_exec(self.stubs / "mkdir", failing("mkdir"))
        result = self.run_verb("update", "tooling", "--apply", CLAUDE_LOG=str(self.base / "claude.log"),
                               FAIL_TARGET=str(folder))
        out = result.stdout
        self.assertIn(f"  FAILED  mkdir -p {folder} (exit 1)\n", out, out + result.stderr)
        self.assertNotIn("FAILED  cp", out)
        self.assertEqual(result.returncode, 1)

    def test_a_failed_settings_backup_skips_the_baseline_merge(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        # statusLine already set, so the statusline step leaves the file alone.
        current = '{"statusLine": {"command": "sh local-statusline/statusline.sh render"}}\n'
        settings.write_text(current)
        self.claude("none")
        # The plugin and its config are present, so only the baseline is due.
        (self.home / ".claude/plugins/cache/x/claude-hud/1.0").mkdir(parents=True)
        (self.home / ".claude/plugins/claude-hud").mkdir(parents=True)
        (self.home / ".claude/plugins/claude-hud/config.json").write_text('{"display": {"showEffortLevel": true}}\n')
        write_exec(self.stubs / "cp", '#!/bin/sh\ncase "$*" in */backups/*) exit 1 ;; esac\n'
                   f'exec {shutil.which("cp")} "$@"\n')
        result = self.run_verb("update", "tooling", "--apply", CLAUDE_LOG=str(self.base / "claude.log"))
        out = result.stdout
        self.assertIn(f"  FAILED  backup_file {settings} (exit 1)\n", out, out + result.stderr)
        self.assertEqual(settings.read_text(), current)
        self.assertEqual(result.returncode, 1)

    # ------------------------------------------------------ decommission ----

    def decommission(self, still_loaded):
        """`decommission --apply` on a terminal, typing the confirmation."""
        label = "local.system-tools.sd-serve"
        (self.profiles / "personal.agent").write_text(f"{label}\n")
        plist = self.home / "Library/LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("<plist/>\n")
        # bootout fails; print answers whether launchd still holds the job.
        write_exec(self.stubs / "launchctl", '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$LAUNCHCTL_LOG"\n'
                   'case "$1" in bootout) exit 5 ;; print) exit "$PRINT_RC" ;; esac\nexit 0\n')
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config),
            "LAUNCHCTL_LOG": str(self.launchctl_log),
            "PRINT_RC": "0" if still_loaded else "113",
        }
        # The case's root holds no local-cron-jobs, so cron-jobs.sh is
        # missing and its step fails: nothing real is uninstalled.
        folder = self.root / "local-machine-setup"
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.tmp.name)
            os.execve(str(folder / "machine-setup.sh"), [str(folder / "machine-setup.sh"),
                                                          "decommission", "--apply"], env)
        out = b""
        sent = False
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], 1)
            if not ready:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            if not sent and b'type "decommission"' in out:
                os.write(fd, b"decommission\n")
                sent = True
        _, status = os.waitpid(pid, 0)
        return plist, out.decode(errors="replace").replace("\r\n", "\n"), os.waitstatus_to_exitcode(status)

    def test_decommission_keeps_the_plist_of_an_agent_still_loaded(self):
        plist, out, rc = self.decommission(still_loaded=True)
        self.assertTrue(plist.exists(), out)
        self.assertIn("  FAILED  launchctl bootout gui/", out)
        self.assertIn(f"  KEPT    {plist}", out)
        self.assertEqual(rc, 1, out)

    def test_decommission_removes_the_plist_once_launchd_holds_no_job(self):
        plist, out, rc = self.decommission(still_loaded=False)
        self.assertFalse(plist.exists(), out)
        self.assertNotIn("FAILED  launchctl bootout", out)


if __name__ == "__main__":
    unittest.main()
