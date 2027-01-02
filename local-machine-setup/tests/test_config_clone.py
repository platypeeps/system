"""The repos stage joins the config root to its private clone (sd:9091).

The config root is a clone of the operator's private config repository.
MACHINE_SETUP_CONFIG_REMOTE names it. `update repos --apply` joins a root
that is no clone yet and keeps every file on disk. Every run reports
uncommitted or unpushed config as DIFFERS, so an edit lands in git.
"""

import os
import re
import subprocess

from tests import fixture_config
from tests import test_brew_stage as brew
from tests import test_claude_settings as base

GIT_ENV = {"GIT_AUTHOR_NAME": "operator", "GIT_AUTHOR_EMAIL": "operator@example.test",
           "GIT_COMMITTER_NAME": "operator", "GIT_COMMITTER_EMAIL": "operator@example.test",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class ConfigClone(base.SyntheticHome):
    def setUp(self):
        super().setUp()
        self.remote = self.home.parent / "system-config.git"
        seed = self.home.parent / "seed"
        self.git(None, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(None, "clone", "-q", str(self.remote), str(seed))
        (seed / "remote-only.txt").write_text("from the remote\n")
        (seed / "shared.env").write_text("A=remote\n")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(seed, "push", "-q", "origin", "main")
        (self.config_root / "shared.env").write_text("A=local\n")

    def git(self, cwd, *args):
        cmd = ["git"] + (["-C", str(cwd)] if cwd else []) + list(args)
        subprocess.run(cmd, check=True, env={**os.environ, **GIT_ENV}, capture_output=True)

    def run_update(self, *args, remote=True, **extra):
        env = {"HOME": str(self.home), "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
               "LANG": "en_US.UTF-8", "MACHINE_SETUP_STATE": str(self.state),
               **fixture_config.env(self.config_root), **GIT_ENV,
               "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
               "SD_PACK_ROOT": str(self.home / "no-pack"),
               "MACHINE_SETUP_CONFIG_REMOTE": str(self.remote) if remote else "", **extra}
        return subprocess.run([str(self.folder / "machine-setup.sh"), "update", *args],
                              env=env, capture_output=True, text=True, cwd=self.cwd,
                              stdin=subprocess.DEVNULL, timeout=120)

    def run_repos(self, *flags, **extra):
        result = self.run_update("repos", *flags, **extra)
        return result.stdout + result.stderr

    def test_a_dry_run_names_the_missing_clone_and_writes_nothing(self):
        out = self.run_repos()

        self.assertIn(f"MISSING config root {self.config_root} is no clone", out)
        self.assertFalse((self.config_root / ".git").exists())

    def test_apply_joins_and_keeps_the_files_on_disk(self):
        out = self.run_repos("--apply")

        self.assertIn(f"JOINED  config root {self.config_root}", out)
        self.assertEqual((self.config_root / "remote-only.txt").read_text(), "from the remote\n")
        self.assertEqual((self.config_root / "shared.env").read_text(), "A=local\n")
        self.assertIn(f"DIFFERS config root {self.config_root} has", out)
        self.assertIn("uncommitted change(s)", out)

    def test_a_committed_clone_is_ok_and_an_unpushed_commit_differs(self):
        self.run_repos("--apply")
        self.git(self.config_root, "add", "-A")
        self.git(self.config_root, "commit", "-q", "-m", "host files")

        out = self.run_repos(remote=False)
        self.assertIn("DIFFERS", out)
        self.assertIn("1 unpushed commit(s)", out)

        self.git(self.config_root, "push", "-q", "origin", "main")
        out = self.run_repos(remote=False)
        self.assertIn(f"ok      config root {self.config_root} committed", out)
        self.assertNotIn("config root", out.replace(f"ok      config root {self.config_root} committed", ""))

    def test_no_remote_and_no_clone_says_nothing(self):
        out = self.run_repos(remote=False)

        self.assertNotIn("config root", out)

    def push_from_elsewhere(self, name):
        other = self.home.parent / name
        self.git(None, "clone", "-q", str(self.remote), str(other))
        (other / "new.txt").write_text(f"{name}\n")
        self.git(other, "add", "-A")
        self.git(other, "commit", "-q", "-m", name)
        self.git(other, "push", "-q", "origin", "main")
        return other

    def committed_root(self):
        self.run_repos("--apply")
        self.git(self.config_root, "add", "-A")
        self.git(self.config_root, "commit", "-q", "-m", "host files")
        self.git(self.config_root, "push", "-q", "origin", "main")

    def head(self, repo):
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_apply_fast_forwards_a_clean_root_behind_main(self):
        self.committed_root()
        other = self.push_from_elsewhere("other")

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(self.head(self.config_root), self.head(other))
        self.assertEqual((self.config_root / "new.txt").read_text(), "other\n")

    #: What ssh says with no key in the agent; the stub counts its calls.
    NO_KEY = '#!/bin/sh\necho call >> "$SSH_CALLS"\necho "Permission denied (publickey)." >&2\nexit 255\n'

    def no_key(self, https=None):
        """Env for a GitHub ssh origin with an empty ssh agent; https, when
        the retry takes it, is the local folder HTTPS (sd:14333)."""
        # Named ssh: git asks any other name which ssh it is, one more call.
        ssh = self.home.parent / "no-key/ssh"
        ssh.parent.mkdir(exist_ok=True)
        ssh.write_text(self.NO_KEY)
        ssh.chmod(0o755)
        self.ssh_calls = self.home.parent / "ssh-calls"
        return {"GIT_SSH_COMMAND": str(ssh), "SSH_CALLS": str(self.ssh_calls),
                "REPO_SYNC_GITHUB_HTTPS": https or f"file://{self.remote.parent}/"}

    def failed(self, out):
        return [line for line in out.splitlines() if "FAILED" in line]

    def test_an_empty_ssh_agent_pulls_over_https(self):
        """sd:14333: after a reboot the agent holds no key, and each full
        update failed on this fetch alone. The origin stays ssh."""
        self.committed_root()
        for origin in ("git@github.com:system-config.git", "ssh://git@github.com/system-config.git"):
            with self.subTest(origin=origin):
                other = self.push_from_elsewhere(origin.partition(":")[0])
                self.git(self.config_root, "remote", "set-url", "origin", origin)
                out = self.run_repos("--apply", **self.no_key())
                self.assertEqual(self.failed(out), [])
                self.assertEqual(self.head(self.config_root), self.head(other))
                self.assertIn(origin, (self.config_root / ".git/config").read_text())

    def test_an_empty_ssh_agent_joins_over_https(self):
        out = self.run_repos("--apply", **{
            **self.no_key(), "MACHINE_SETUP_CONFIG_REMOTE": "git@github.com:system-config.git"})

        self.assertIn(f"JOINED  config root {self.config_root}", out)
        self.assertEqual(self.failed(out), [])

    def test_an_empty_ssh_agent_names_a_copy_over_https(self):
        """The remote's tip is read over https too, so a dry run names a
        copy; a failed read called the same file DIFFERS."""
        self.committed_root()
        self.push_from_elsewhere("other")
        (self.config_root / "new.txt").write_text("other\n")
        self.git(self.config_root, "fetch", "-q", "origin")
        self.git(self.config_root, "remote", "set-url", "origin", "git@github.com:system-config.git")

        out = self.run_repos(**self.no_key())
        self.assertIn(f"STALE   config root {self.config_root}/new.txt", out)
        self.assertNotIn("DIFFERS config root", out)

    def test_a_fetch_https_refuses_too_fails_once(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        before = self.head(self.config_root)
        self.git(self.config_root, "remote", "set-url", "origin", "git@github.com:system-config.git")

        out = self.run_repos("--apply", **self.no_key(https="nope://example.test/"))
        failed = f"  FAILED  git -C {self.config_root} fetch -q origin (exit 128)"
        self.assertEqual([line for line in self.failed(out) if line == failed], [failed])
        self.assertEqual(self.head(self.config_root), before)

    def test_only_a_github_ssh_origin_tries_https(self):
        """Another host's origin has no https twin, so it is asked once."""
        self.committed_root()
        self.git(self.config_root, "remote", "set-url", "origin", "git@git.example.test:system-config.git")

        out = self.run_repos("--apply", **self.no_key())
        self.assertIn("FAILED  git -C", out)
        self.assertEqual(self.ssh_calls.read_text().splitlines(), ["call"])

    def test_a_dry_run_does_not_pull(self):
        self.committed_root()
        before = self.head(self.config_root)
        self.push_from_elsewhere("other")

        out = self.run_repos()
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.head(self.config_root), before)

    def test_dirty_diverged_or_off_main_roots_are_left_as_they_are(self):
        self.committed_root()
        self.push_from_elsewhere("other")

        (self.config_root / "shared.env").write_text("A=edited\n")
        before = self.head(self.config_root)
        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.head(self.config_root), before)
        self.assertEqual((self.config_root / "shared.env").read_text(), "A=edited\n")

        self.git(self.config_root, "commit", "-q", "-am", "local edit")
        before = self.head(self.config_root)
        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertIn("1 unpushed commit(s)", out)
        self.assertEqual(self.head(self.config_root), before)

        self.git(self.config_root, "reset", "-q", "--hard", "HEAD~1")
        self.git(self.config_root, "switch", "-q", "-c", "join/host")
        before = self.head(self.config_root)
        out = self.run_repos("--apply")
        self.assertIn("is on join/host, not main", out)
        self.assertEqual(self.head(self.config_root), before)

    def behind(self, n):
        return (f"  DIFFERS config root {self.config_root} is {n} commit(s) behind origin/main;"
                " this run did not pull them\n")

    def test_apply_names_a_root_its_pull_left_behind(self):
        """sd:16843: the DIFFERS line of a local edit does not say that
        origin/main holds config this machine did not get."""
        self.committed_root()
        self.push_from_elsewhere("other")
        edited = self.config_root / "shared.env"
        edited.write_text("A=edited\n")
        self.assertIn(self.behind(1), self.run_repos("--apply"))
        self.assertEqual(edited.read_text(), "A=edited\n")
        self.assertFalse((self.config_root / "new.txt").exists())

        self.git(self.config_root, "commit", "-q", "-am", "local edit")
        self.push_from_elsewhere("another")
        self.assertIn(self.behind(2), self.run_repos("--apply"))

        self.git(self.config_root, "reset", "-q", "--hard", "HEAD~1")
        self.git(self.config_root, "switch", "-q", "-c", "join/host")
        self.push_from_elsewhere("third")
        self.assertIn(self.behind(3), self.run_repos("--apply"))

    def test_a_root_that_holds_all_of_origin_main_is_not_behind(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        self.assertNotIn("behind origin/main", self.run_repos())
        self.assertNotIn("behind origin/main", self.run_repos("--apply"))

        (self.config_root / "shared.env").write_text("A=edited\n")
        out = self.run_repos("--apply")
        self.assertIn("1 uncommitted change(s)", out)
        self.assertNotIn("behind origin/main", out)

    def test_an_unpushed_root_whose_fetch_fails_fails_once(self):
        """What origin/main holds is unknown then, never "not behind"."""
        self.committed_root()
        (self.config_root / "shared.env").write_text("A=edited\n")
        self.git(self.config_root, "commit", "-q", "-am", "local edit")
        self.remote.rename(self.remote.with_suffix(".gone"))

        out = self.run_repos("--apply")
        self.assertEqual(len([line for line in self.failed(out) if "fetch" in line and "exit" in line]), 1, out)
        self.assertNotIn("behind origin/main", out)

    def status(self):
        return subprocess.run(["git", "-C", str(self.config_root), "status", "--porcelain", "-uall"],
                              check=True, capture_output=True, text=True).stdout

    def test_an_untracked_copy_of_an_origin_file_is_named_and_pulled_past(self):
        """sd:11815 lead ruling: a file byte for byte origin/main's is
        no reason to stop the pull, and the pull leaves it in place."""
        self.committed_root()
        other = self.push_from_elsewhere("other")
        self.git(self.config_root, "fetch", "-q", "origin")
        copy = self.config_root / "new.txt"
        copy.write_text("other\n")
        copy.chmod(0o600)
        (self.config_root / "notes.txt").write_text("mine\n")
        before = self.head(self.config_root)

        out = self.run_repos("--apply")
        self.assertIn(f"STALE   config root {copy} is identical to origin/main's;"
                      " --apply pulls past it once nothing else is uncommitted", out)
        self.assertIn(f"DIFFERS config root {self.config_root} has 1 uncommitted", out)
        self.assertNotIn("notes.txt", out)
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.head(self.config_root), before)
        self.assertIn("?? new.txt\n", self.status())

        (self.config_root / "notes.txt").unlink()
        out = self.run_repos()
        self.assertIn(f"STALE   config root {copy}", out)
        self.assertNotIn("DIFFERS", out)
        self.assertNotIn("ok      config root", out)

        stat = copy.stat()
        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(self.head(self.config_root), self.head(other))
        self.assertEqual(self.status(), "")
        self.assertIn(f"ok      config root {self.config_root} committed", out)
        self.assertNotIn("STALE   config root", out)
        after = copy.stat()
        self.assertEqual((after.st_ino, after.st_mode, after.st_mtime_ns),
                         (stat.st_ino, stat.st_mode, stat.st_mtime_ns))

    def test_an_edit_that_matches_origin_main_is_pulled_past(self):
        self.committed_root()
        other = self.home.parent / "other"
        self.git(None, "clone", "-q", str(self.remote), str(other))
        (other / "remote-only.txt").write_text("changed\n")
        self.git(other, "commit", "-q", "-am", "change")
        self.git(other, "push", "-q", "origin", "main")
        (self.config_root / "remote-only.txt").write_text("changed\n")

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(self.status(), "")

    def test_a_failed_pull_past_a_copy_leaves_it_untracked(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        copy = self.config_root / "new.txt"
        copy.write_text("other\n")
        before = self.head(self.config_root)
        base.write_exec(self.stubs / "git", "#!/bin/sh\n"
                        'case " $* " in *" merge "*) exit 1 ;; esac\n'
                        'exec /usr/bin/git "$@"\n')

        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.head(self.config_root), before)
        self.assertEqual(self.status(), "?? new.txt\n")
        self.assertIn(f"STALE   config root {copy}", out)

    def test_a_copy_an_interrupted_run_left_staged_is_pulled_past(self):
        self.committed_root()
        other = self.push_from_elsewhere("other")
        (self.config_root / "new.txt").write_text("other\n")
        self.git(self.config_root, "add", "new.txt")

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(self.status(), "")

    def index_text(self, path):
        return subprocess.run(["git", "-C", str(self.config_root), "show", f":{path}"],
                              check=True, capture_output=True, text=True).stdout

    def test_an_index_only_edit_is_kept_and_blocks_the_pull(self):
        """Review round 5: staging the worktree file over an index entry
        the operator changed lost that edit."""
        self.committed_root()
        other = self.home.parent / "other"
        self.git(None, "clone", "-q", str(self.remote), str(other))
        (other / "remote-only.txt").write_text("changed\n")
        self.git(other, "commit", "-q", "-am", "change")
        self.git(other, "push", "-q", "origin", "main")
        target = self.config_root / "remote-only.txt"
        target.write_text("staged by hand\n")
        self.git(self.config_root, "add", "remote-only.txt")
        target.write_text("changed\n")
        before = self.head(self.config_root)

        out = self.run_repos("--apply")
        self.assertEqual(self.index_text("remote-only.txt"), "staged by hand\n")
        self.assertEqual(self.head(self.config_root), before)
        self.assertNotIn("PULLED", out)
        self.assertIn("1 uncommitted change(s)", out)

    def test_a_failed_pull_keeps_a_copy_the_operator_staged(self):
        """Review round 5: the unstage after a failed pull reset an
        entry the operator had staged."""
        self.committed_root()
        self.push_from_elsewhere("other")
        (self.config_root / "new.txt").write_text("other\n")
        self.git(self.config_root, "add", "new.txt")
        base.write_exec(self.stubs / "git", "#!/bin/sh\n"
                        'case " $* " in *" merge "*) exit 1 ;; esac\n'
                        'exec /usr/bin/git "$@"\n')

        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.status(), "A  new.txt\n")

    # sd:11815: a job file the cron stage seeds is byte for byte its
    # repository example, so it is no config of the operator's to
    # commit: untracked, it is not DIFFERS and blocks no pull. Nothing
    # publishes, moves or removes it (review rounds 2 and 3): a file
    # origin/main also holds reads as any other untracked file does.
    SEED_JOB = "demo-hourly"
    SEED_BODY = 'JOB_SCHEDULE="5 * * * *"\nJOB_COMMAND="true"\n'

    def seed_example(self):
        example = self.repo / "local-cron-jobs/examples" / f"{self.SEED_JOB}.job"
        example.parent.mkdir(parents=True, exist_ok=True)
        example.write_text(self.SEED_BODY)
        seed = self.config_root / "cron-jobs/jobs" / f"{self.SEED_JOB}.job"
        seed.parent.mkdir(parents=True, exist_ok=True)
        return seed

    def push_seed_from_elsewhere(self):
        other = self.push_from_elsewhere("other")
        job = other / "cron-jobs/jobs" / f"{self.SEED_JOB}.job"
        job.parent.mkdir(parents=True, exist_ok=True)
        job.write_text(self.SEED_BODY)
        self.git(other, "add", "-A")
        self.git(other, "commit", "-q", "-m", "seed")
        self.git(other, "push", "-q", "origin", "main")
        return other

    def test_an_untracked_seed_is_not_differs(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)

        out = self.run_repos()
        self.assertNotIn("DIFFERS", out)
        self.assertIn(f"ok      config root {self.config_root} committed"
                      " (1 seeded job file(s) untracked)", out)

    def test_an_untracked_seed_blocks_no_pull_and_is_not_touched(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        seed.chmod(0o600)
        before = seed.stat()
        other = self.push_from_elsewhere("other")

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual((self.config_root / "new.txt").read_text(), "other\n")
        after = seed.stat()
        self.assertEqual((after.st_ino, after.st_mode, after.st_mtime_ns),
                         (before.st_ino, before.st_mode, before.st_mtime_ns))
        self.assertNotIn("DIFFERS", out)
        self.assertFalse((self.config_root / ".git/seed-aside").exists())

    def test_a_seed_origin_also_holds_is_kept_whole_and_pulled_past(self):
        """Review round 3: the pull dropped the local file for origin's,
        and with it a mode, an xattr or an ACL git cannot restore. The
        lead ruling: such a copy must not stop the pull either."""
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        seed.chmod(0o600)
        before = seed.stat()
        other = self.push_seed_from_elsewhere()

        out = self.run_repos("--apply")
        after = seed.stat()
        self.assertEqual((after.st_ino, after.st_mode, after.st_mtime_ns),
                         (before.st_ino, before.st_mode, before.st_mtime_ns))
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(self.head(self.config_root), self.head(other))
        self.assertEqual(self.status(), "")
        self.assertNotIn("DIFFERS", out)
        self.assertFalse((self.config_root / ".git/seed-aside").exists())

    def push_job_from_elsewhere(self, body):
        other = self.push_from_elsewhere("other")
        job = other / "cron-jobs/jobs" / f"{self.SEED_JOB}.job"
        job.parent.mkdir(parents=True, exist_ok=True)
        job.write_text(body)
        self.git(other, "add", "-A")
        self.git(other, "commit", "-q", "-m", "published")
        self.git(other, "push", "-q", "origin", "main")
        return other

    def test_a_seed_origin_holds_changed_takes_origins_in_place(self):
        """sd:12078: another machine published the job file with other
        bytes; the untracked seed here then blocked every pull."""
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        seed.chmod(0o600)
        before = seed.stat()
        published = self.SEED_BODY + "# operator\n"
        other = self.push_job_from_elsewhere(published)
        self.git(self.config_root, "fetch", "-q", "origin")

        dry = self.run_repos()
        self.assertIn(f"STALE   config root {seed} is a seeded job file", dry)
        self.assertNotIn("DIFFERS", dry)
        self.assertEqual(seed.read_text(), self.SEED_BODY)

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(seed.read_text(), published)
        self.assertEqual(seed.stat().st_mode, before.st_mode)
        self.assertEqual(self.status(), "")
        self.assertNotIn("DIFFERS", out)

        again = self.run_repos("--apply")
        self.assertNotIn("PULLED", again)
        self.assertIn(f"ok      config root {self.config_root} committed", again)

    def held_seed(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        self.push_job_from_elsewhere(self.SEED_BODY + "# operator\n")
        return seed

    def test_an_interrupted_fill_leaves_the_job_file_whole(self):
        """Review round 1: the fill truncated the live job file, so a
        write that died halfway left cron an empty or partial job."""
        seed = self.held_seed()
        # The writer dies after a few bytes of the new file.
        base.write_exec(self.stubs / "python3", "#!/bin/sh\n"
                        'case "$*" in *cc-held*) printf JOB_S >"$5"; kill -9 $$ ;; esac\n'
                        'exec /usr/bin/python3 "$@"\n')

        self.run_repos("--apply")
        self.assertEqual(seed.read_text(), self.SEED_BODY)

        (self.stubs / "python3").unlink()
        out = self.run_repos("--apply")
        self.assertIn("PULLED", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY + "# operator\n")
        self.assertEqual(self.status(), "")

    def test_a_copying_mv_cannot_leave_the_job_file_partial(self):
        """Review round 2: mv copies when its source is on another
        filesystem, so the job file is replaced by rename(2) alone."""
        seed = self.held_seed()
        # mv as it acts across filesystems, dying mid-copy.
        base.write_exec(self.stubs / "mv", "#!/bin/sh\n"
                        'for a; do d=$a; done\n'
                        'case "$*" in *cc-held*) printf JOB_S >"$d"; kill -9 $$ ;; esac\n'
                        'exec /bin/mv "$@"\n')

        self.run_repos("--apply")
        self.assertIn(seed.read_text(),
                      (self.SEED_BODY, self.SEED_BODY + "# operator\n"))

    def test_a_leftover_scratch_file_blocks_no_pull(self):
        seed = self.held_seed()
        (self.config_root / ".git/cc-held.new").write_text("JOB_S")

        out = self.run_repos("--apply")
        self.assertIn("PULLED", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY + "# operator\n")
        self.assertEqual(self.status(), "")

    def test_no_file_of_the_operators_beside_a_seed_is_removed(self):
        """Review round 3: the scratch file sat beside the job file, and
        --apply removed any file of that name, the operator's too."""
        seed = self.held_seed()
        mine = seed.parent / f".{seed.name}.cc-held"
        mine.write_text("mine\n")

        out = self.run_repos("--apply")
        self.assertEqual(mine.read_text(), "mine\n")
        self.assertIn("1 uncommitted change(s)", out)
        self.assertNotIn("PULLED", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY)

    def test_a_held_seed_is_named_only_at_the_remotes_tip(self):
        """Review round 3: the remote dropped the job after the last
        fetch, and the cached origin/main still promised its bytes."""
        seed = self.held_seed()
        self.git(self.config_root, "fetch", "-q", "origin")
        other = self.home.parent / "other"
        self.git(other, "rm", "-q", f"cron-jobs/jobs/{seed.name}")
        self.git(other, "commit", "-q", "-m", "drop the job")
        self.git(other, "push", "-q", "origin", "main")

        out = self.run_repos()
        self.assertNotIn("is a seeded job file", out)
        self.assertIn("1 uncommitted change(s)", out)

    def test_a_seed_of_an_older_example_origin_holds_is_pulled_past(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        self.git(None, "init", "-q", "-b", "main", str(self.repo))
        self.git(self.repo, "add", "local-cron-jobs/examples")
        self.git(self.repo, "commit", "-q", "-m", "example v1")
        example = self.repo / "local-cron-jobs/examples" / f"{self.SEED_JOB}.job"
        example.write_text(self.SEED_BODY + "JOB_TIMEOUT=60\n")
        self.git(self.repo, "commit", "-qam", "example v2")
        other = self.push_job_from_elsewhere(self.SEED_BODY + "JOB_TIMEOUT=60\n")

        out = self.run_repos("--apply")
        self.assertIn(f"PULLED  config root {self.config_root} to {self.head(other)[:7]}", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY + "JOB_TIMEOUT=60\n")
        self.assertEqual(self.status(), "")

    def test_a_seed_beside_other_dirt_is_not_rewritten(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        (self.config_root / "notes.txt").write_text("mine\n")
        self.push_job_from_elsewhere(self.SEED_BODY + "# operator\n")

        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertIn("1 uncommitted change(s)", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY)

    def test_an_edited_seed_origin_holds_is_differs_and_kept(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY + "# mine\n")
        self.push_job_from_elsewhere(self.SEED_BODY + "# operator\n")

        out = self.run_repos("--apply")
        self.assertNotIn("PULLED", out)
        self.assertIn("1 uncommitted change(s)", out)
        self.assertEqual(seed.read_text(), self.SEED_BODY + "# mine\n")

    def test_an_edited_or_linked_seed_is_differs(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY + "# mine\n")
        self.assertIn("1 uncommitted change(s)", self.run_repos())
        seed.unlink()
        target = self.config_root.parent / "target.job"
        target.write_text(self.SEED_BODY)
        seed.symlink_to(target)
        self.assertIn("1 uncommitted change(s)", self.run_repos())
        seed.unlink()
        host = seed.parent / "fixturehost"
        host.mkdir()
        (host / seed.name).write_text(self.SEED_BODY)
        self.assertIn("1 uncommitted change(s)", self.run_repos())

    def test_a_seed_beside_other_dirt_is_not_counted(self):
        self.committed_root()
        seed = self.seed_example()
        seed.write_text(self.SEED_BODY)
        (self.config_root / "notes.txt").write_text("mine\n")
        self.push_from_elsewhere("other")
        before = self.head(self.config_root)

        out = self.run_repos("--apply")
        self.assertIn("1 uncommitted change(s)", out)
        self.assertNotIn("PULLED", out)
        self.assertEqual(self.head(self.config_root), before)

    def test_an_untracked_file_unlike_origin_main_is_no_copy(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        self.git(self.config_root, "fetch", "-q", "origin")
        cases = {"bytes": ("other\r\n", 0o644), "mode": ("other\n", 0o755)}
        for name, (text, mode) in cases.items():
            with self.subTest(name):
                copy = self.config_root / "new.txt"
                copy.write_text(text, newline="")
                copy.chmod(mode)
                out = self.run_repos()
                self.assertNotIn("STALE   config root", out)
                self.assertIn("1 uncommitted change(s)", out)
                copy.unlink()
        link = self.config_root / "new.txt"
        target = self.config_root.parent / "target.txt"
        target.write_text("other\n")
        link.symlink_to(target)
        out = self.run_repos()
        self.assertNotIn("STALE   config root", out)
        self.assertIn("1 uncommitted change(s)", out)

    def test_a_copy_in_a_new_folder_with_a_non_ascii_name_is_named(self):
        self.committed_root()
        other = self.home.parent / "nested"
        self.git(None, "clone", "-q", str(self.remote), str(other))
        (other / "dir").mkdir()
        (other / "dir" / "café.env").write_text("B=1\n")
        self.git(other, "add", "-A")
        self.git(other, "commit", "-q", "-m", "nested")
        self.git(other, "push", "-q", "origin", "main")
        self.git(self.config_root, "fetch", "-q", "origin")
        (self.config_root / "dir").mkdir()
        (self.config_root / "dir" / "café.env").write_text("B=1\n")

        out = self.run_repos()
        self.assertIn(f"STALE   config root {self.config_root}/dir/café.env", out)
        self.assertNotIn("DIFFERS", out)

    def a_copy(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        self.git(self.config_root, "fetch", "-q", "origin")
        copy = self.config_root / "new.txt"
        copy.write_text("other\n")
        return copy

    def assert_no_copy(self, out):
        self.assertNotIn("STALE   config root", out)
        self.assertIn("1 uncommitted change(s)", out)

    def test_a_private_copy_is_a_copy(self):
        """git keeps no mode but the exec bit, and the pull rewrites no
        copy, so a 0600 copy is one; an exec bit origin lacks is not."""
        copy = self.a_copy()
        copy.chmod(0o600)

        self.assertIn(f"STALE   config root {copy}", self.run_repos())

    def test_a_cached_origin_main_behind_the_remote_names_no_copy(self):
        self.a_copy()
        other = self.home.parent / "other"
        self.git(other, "rm", "-q", "new.txt")
        self.git(other, "commit", "-q", "-m", "drop new.txt")
        self.git(other, "push", "-q", "origin", "main")

        self.assert_no_copy(self.run_repos())

    def test_apply_fetches_then_pulls_past_a_copy(self):
        self.committed_root()
        self.push_from_elsewhere("other")
        copy = self.config_root / "new.txt"
        copy.write_text("other\n")

        self.assertNotIn("STALE   config root", self.run_repos())
        out = self.run_repos("--apply")
        self.assertIn("PULLED  config root", out)
        self.assertEqual(copy.read_text(), "other\n")

    # sd:16844: brew ran before repos pulled the config root, so a new
    # formula waited for the next update.

    def with_brew(self):
        """A committed root, and a script of the brew and repos stages alone."""
        self.committed_root()
        script = self.folder / "machine-setup.sh"
        script.write_text(re.sub(r'^STAGES="[^"]*"', 'STAGES="brew repos"', script.read_text(),
                                 count=1, flags=re.M))
        self.log = self.home.parent / "brew.log"
        base.write_exec(self.stubs / "brew", brew.BREW_STUB)
        base.write_exec(self.stubs / "python3", brew.PYTHON3_STUB)
        base.write_exec(self.stubs / "socketfilterfw", brew.FIREWALL_STUB)
        for name in ("defaults", "sudo", "launchctl"):
            base.write_exec(self.stubs / name, brew.EXIT_1_STUB)

    def update(self, *args):
        return self.run_update(*args, PINS=str(self.log), FORMULAE="jq", INSTALLS_STICK="1")

    def installs(self):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [line for line in lines if line.startswith("install ")]

    def new_formula_upstream(self):
        self.with_brew()
        other = self.home.parent / "other"
        self.git(None, "clone", "-q", str(self.remote), str(other))
        with open(other / "machine-setup/profiles/personal.brew", "a", encoding="utf-8") as f:
            f.write("example-formula\n")
        self.git(other, "add", "-A")
        self.git(other, "commit", "-q", "-m", "new formula")
        self.git(other, "push", "-q", "origin", "main")

    def test_one_update_installs_a_formula_new_upstream_once(self):
        self.new_formula_upstream()

        result = self.update("--apply")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertEqual(self.installs(), ["install --formula example-formula"], out)
        self.assertEqual(out.count("PULLED  config root"), 1, out)
        # Synced once a run, and before brew.
        self.assertEqual(out.count(f"ok      config root {self.config_root} committed"), 1, out)
        self.assertLess(out.index("PULLED  config root"), out.index("== brew"))

        again = self.update("--apply")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(len(self.installs()), 1, again.stdout)

    def test_a_dry_run_or_one_stage_of_brew_pulls_nothing(self):
        self.new_formula_upstream()
        before = self.head(self.config_root)
        for args in ((), ("brew", "--apply")):
            with self.subTest(args=args):
                out = self.update(*args).stdout
                self.assertNotIn("PULLED", out)
                self.assertEqual(self.installs(), [])
                self.assertEqual(self.head(self.config_root), before)

    def test_an_edited_root_is_kept_and_its_own_list_applied(self):
        self.new_formula_upstream()
        before = self.head(self.config_root)
        mine = self.config_root / "machine-setup/profiles/personal.brew"
        text = (mine.read_text() if mine.exists() else "") + "example-local\n"
        mine.write_text(text)

        out = self.update("--apply").stdout
        self.assertNotIn("PULLED", out)
        self.assertIn("DIFFERS config root", out)
        self.assertEqual(self.installs(), ["install --formula example-local"])
        self.assertEqual((self.head(self.config_root), mine.read_text()), (before, text))

    def test_a_failed_fetch_fails_the_run_once_and_brew_still_runs(self):
        self.with_brew()
        self.git(self.config_root, "remote", "set-url", "origin", str(self.home / "gone.git"))

        result = self.update("--apply")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertEqual(len(self.failed(out)), 1, out)
        self.assertIn("== brew", out)
