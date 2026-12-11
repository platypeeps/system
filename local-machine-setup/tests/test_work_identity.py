"""The repos stage makes work checkouts commit as the work identity (sd:13353).

<config>/machine-setup/work.gitconfig holds the work [user] block; each
folder in MACHINE_SETUP_WORK_GITDIRS gets a global includeIf naming it, and
a checkout's own user.email that shadows it is dropped on --apply. The
identity is synthetic; `sd-db` fails, so the stage's other steps skip.
"""

import shutil
import subprocess

from tests import fixture_config
from tests import test_claude_settings as base

WORK = "[user]\n\tname = operator\n\temail = operator@work.example.test\n"


class WorkIdentity(base.SyntheticHome):
    def setUp(self):
        super().setUp()
        fixture_config.real_git(self.stubs)
        base.write_exec(self.home / "pack/bin/sd-db", "#!/bin/sh\nexit 1\n")
        self.conf = self.config_root / "machine-setup/work.gitconfig"
        self.conf.write_text(WORK)
        (self.home / ".gitconfig").write_text("[user]\n\temail = operator@personal.example.test\n")
        self.repo_a = self.checkout("repos/org/one")
        self.repo_b = self.checkout("repos/org/two")
        self.git(self.repo_b, "config", "user.email", "operator@personal.example.test")

    def checkout(self, rel):
        path = self.home / rel
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True,
                       stdin=subprocess.DEVNULL, env=fixture_config.git_env())
        return path

    def git(self, repo, *args):
        env = {"HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin"}
        return subprocess.run([shutil.which("git"), "-C", str(repo), *args], env=env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()

    def run_repos(self, *flags, dirs="~/repos/org/", extra=None, rc=0):
        env = {"HOME": str(self.home), "MACHINE_SETUP_STATE": str(self.state),
               "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
               "GIT_CONFIG_NOSYSTEM": "1",
               **fixture_config.env(self.config_root), "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
               "SD_PACK_ROOT": str(self.home / "pack"), "MACHINE_SETUP_WORK_GITDIRS": dirs,
               **(extra or {})}
        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "repos", *flags],
                                env=env, capture_output=True, text=True, cwd=self.cwd,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        return result.stdout

    def test_a_dry_run_names_the_drift_and_writes_nothing(self):
        out = self.run_repos()

        self.assertIn("MISSING git includeIf gitdir:~/repos/org/", out)
        self.assertIn(f"DIFFERS {self.repo_b} sets its own user.email", out)
        self.assertEqual(self.git(self.repo_a, "config", "user.email"), "operator@personal.example.test")

    def test_apply_commits_every_checkout_as_the_work_identity(self):
        self.run_repos("--apply")

        for repo in (self.repo_a, self.repo_b):
            self.assertEqual(self.git(repo, "config", "user.email"), "operator@work.example.test")
            self.assertEqual(self.git(repo, "config", "user.name"), "operator")
        out = self.run_repos("--apply")
        self.assertIn("ok      work git identity for 2 checkouts in ~/repos/org/", out)
        self.assertNotRegex(out, "MISSING|DIFFERS")
        includes = self.git(self.home, "config", "--global", "--get-all", "includeIf.gitdir:~/repos/org/.path")
        self.assertEqual(includes.splitlines(), [f"{self.conf}"] if not str(self.conf).startswith(str(self.home))
                         else ["~/" + str(self.conf.relative_to(self.home))])

    def test_a_checkout_outside_the_folders_keeps_its_identity(self):
        other = self.checkout("repos/mine")
        self.run_repos("--apply")
        self.assertEqual(self.git(other, "config", "user.email"), "operator@personal.example.test")

    def test_unset_folders_turn_it_off(self):
        out = self.run_repos("--apply", dirs="")
        self.assertIn("work git identity: MACHINE_SETUP_WORK_GITDIRS not set", out)
        self.assertEqual(self.git(self.repo_a, "config", "user.email"), "operator@personal.example.test")

    def test_a_config_without_an_address_is_drift(self):
        self.conf.write_text("[user]\n\tname = operator\n")
        out = self.run_repos("--apply")
        self.assertIn("sets no user.name or no user.email", out)
        self.assertEqual(self.git(self.repo_b, "config", "--local", "user.email"), "operator@personal.example.test")

    def test_a_failed_include_write_keeps_the_local_identity(self):
        # A held lock fails the write, as root too.
        locked = self.home / ".gitconfig.lock"
        locked.write_text("")
        # The failed write is reported, so the run exits 1.
        out = self.run_repos("--apply", rc=1)

        self.assertIn(f"SKIP    {self.repo_b} keeps its user.email", out)
        self.assertEqual(self.git(self.repo_b, "config", "--local", "user.email"), "operator@personal.example.test")

    def test_clearing_the_folders_removes_the_include(self):
        self.run_repos("--apply")

        out = self.run_repos(dirs="")
        self.assertIn("EXTRA   git includeIf gitdir:~/repos/org/", out)
        self.run_repos("--apply", dirs="")

        self.assertEqual(self.git(self.repo_a, "config", "user.email"), "operator@personal.example.test")
        out = self.run_repos(dirs="")
        self.assertNotIn("EXTRA", out)

    def test_an_include_for_a_listed_folder_stays(self):
        self.run_repos("--apply", dirs="~/repos/org/ ~/work/")
        out = self.run_repos("--apply", dirs="~/repos/org/")
        self.assertIn("EXTRA   git includeIf gitdir:~/work/", out)
        self.assertEqual(self.git(self.repo_a, "config", "user.email"), "operator@work.example.test")

    def test_a_nested_checkout_commits_as_the_work_identity(self):
        nested = self.checkout("repos/org/team/three")
        self.git(nested, "config", "user.email", "operator@personal.example.test")

        out = self.run_repos()
        self.assertIn(f"DIFFERS {nested} sets its own user.email", out)
        self.run_repos("--apply")

        self.assertEqual(self.git(nested, "config", "user.email"), "operator@work.example.test")
        self.assertIn("ok      work git identity for 3 checkouts", self.run_repos())

    def test_a_dry_run_reads_an_identity_a_later_block_shadows(self):
        self.run_repos("--apply")
        with (self.home / ".gitconfig").open("a") as f:
            f.write("[user]\n\tname = someone\n\temail = someone@example.test\n")

        out = self.run_repos()

        self.assertIn(f"DIFFERS {self.repo_a} commits with user.email 'someone@example.test'", out)
        self.assertIn(f"DIFFERS {self.repo_a} commits with user.name 'someone'", out)

    def commit(self, repo):
        self.git(repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.test",
                 "commit", "-q", "--allow-empty", "-m", "first")

    def test_a_worktree_of_a_repository_outside_keeps_that_identity(self):
        outside = self.checkout("repos/mine")
        self.git(outside, "config", "user.email", "operator@own.example.test")
        self.commit(outside)
        linked = self.home / "repos/org/linked"
        self.git(outside, "worktree", "add", "-q", str(linked))

        out = self.run_repos("--apply")

        self.assertEqual(self.git(outside, "config", "--local", "user.email"), "operator@own.example.test")
        self.assertIn(f"--      {linked} belongs to a repository outside ~/repos/org/", out)
        self.assertIn("ok      work git identity for 2 checkouts", self.run_repos())

    def test_a_checkout_inside_a_checkout_commits_as_the_work_identity(self):
        inner = self.checkout("repos/org/one/vendor/four")
        self.git(inner, "config", "user.email", "operator@personal.example.test")

        self.assertIn(f"DIFFERS {inner} sets its own user.email", self.run_repos())
        self.run_repos("--apply")

        self.assertEqual(self.git(inner, "config", "user.email"), "operator@work.example.test")
        self.assertIn("ok      work git identity for 3 checkouts", self.run_repos())

    def test_a_worktree_outside_with_its_own_config_commits_as_the_work_identity(self):
        self.commit(self.repo_a)
        # git names a linked worktree by its physical path.
        linked = self.home.resolve() / "elsewhere/linked"
        linked.parent.mkdir()
        self.git(self.repo_a, "worktree", "add", "-q", str(linked))
        self.git(self.repo_a, "config", "extensions.worktreeConfig", "true")
        self.git(linked, "config", "--worktree", "user.email", "operator@personal.example.test")

        self.assertIn(f"DIFFERS {linked} sets its own user.email", self.run_repos())
        self.run_repos("--apply")

        self.assertEqual(self.git(linked, "config", "user.email"), "operator@work.example.test")
        self.assertNotRegex(self.run_repos(), "MISSING|DIFFERS")

    def test_a_folder_not_on_this_machine_is_not_drift(self):
        out = self.run_repos("--apply", dirs="~/repos/org/ ~/absent/")
        self.assertIn("--      work git folder ~/absent/ is not on this machine", out)
        self.assertNotRegex(self.run_repos(dirs="~/repos/org/ ~/absent/"), "MISSING|DIFFERS")

    def test_a_git_folder_inside_a_virtualenv_is_not_a_checkout(self):
        # A package a virtualenv or node_modules vendors can carry a .git
        # git cannot read; it is not a checkout the operator owns.
        for env in ("venv", ".venv", "node_modules", "lib/site-packages"):
            vendored = self.home / "repos/org/pipeline" / env / "share/pkg/.git"
            vendored.mkdir(parents=True)
            (vendored / "HEAD").write_text("not a ref\n")
        self.run_repos("--apply")
        out = self.run_repos()
        self.assertNotIn("cannot read it as a checkout", out)
        self.assertIn("ok      work git identity for 2 checkouts in ~/repos/org/", out)
