"""Tests for refresh's backup, migrate and recovery (pack design D2, sd:3345).

When the database's schema is below the SCHEMA_VERSION of the pack's lib/
that refresh moves to, refresh backs the database up and writes one record,
the rollback point, before anything moves. Then it moves, migrates, and on a
failure puts the database and both checkouts back at the record. Every rerun
reuses the record. These cases run against a real database and the pack's
real `bin/sd-db` and `lib/sd_db`, copied from the pack the gate pins
(`SD_ACCEPTANCE_PACK`), with fixture migrations added after its last one.
`make` and `launchctl` are the stubs of `test_pinned.py`.

A kill is the make stub killing refresh during the pack's `make setup`, after
the move and before the migrate. A state no hook reaches, such as a kill
inside `migrate` or during the recovery, is built by running the same real
steps by hand. Every case is NEW: written before the change and seen to fail
against the script without it.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_follow import FollowFixture  # noqa: E402
from test_pinned import DASHBOARD, SERVE  # noqa: E402
from test_repo_sync import FOLDER, GIT_WRAPPER  # noqa: E402

ROOT = FOLDER.parent

# Copies the record, when there is one, so a case can read what refresh wrote
# after it deleted it. The make stub runs this at every make setup.
CAPTURE = '[ ! -e "$XDG_STATE_HOME/repo-sync/refresh-intent" ] || cp "$XDG_STATE_HOME/repo-sync/refresh-intent" "$RECORD_SEEN"'
# A kill of refresh after the pack moved, before the migrate.
KILL = CAPTURE + '; kill -KILL $PPID'
# A write after the rollback backup, as a cron report makes with the old
# lib/ before the pack moves (sd:3507). Once: the recovery's make setup runs
# the hook again.
WRITE = CAPTURE + """; [ -e "$WROTE" ] || { sqlite3 "$REPO_SYNC_SD_DB" "INSERT INTO state (kind, key, timestamp) VALUES ('heartbeat', 'window-write', '2026-10-14T00:00:00+00:00')" && touch "$WROTE"; }"""

# Logs each bootstrap with the database's schema and whether the record is
# there, then runs LAUNCHCTL_HOOK and the stub of test_pinned.py.
# Holds the database locked through the sqlite3 CLI, as a writer or an sd
# call's checkpoint at close does, from "locked" on stdout until 2 s after the
# dashboard's bootout is in MAKE_LOG: refresh's first read of the database
# comes right after it.
LOCK_HOLDER = """
import pathlib, subprocess, sys, time
database, log, line = sys.argv[1:]
cli = subprocess.Popen(["sqlite3", database], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
cli.stdin.write("PRAGMA locking_mode=EXCLUSIVE;\\nBEGIN EXCLUSIVE;\\nSELECT 'locked';\\n")
cli.stdin.flush()
while cli.stdout.readline().strip() not in ("locked", ""):
    pass
print("locked", flush=True)
deadline = time.monotonic() + 60
while time.monotonic() < deadline:
    path = pathlib.Path(log)
    if path.exists() and line in path.read_text().splitlines():
        break
    time.sleep(0.05)
time.sleep(2)
cli.stdin.close()
cli.wait()
"""

LAUNCHCTL_SEEN = """#!/bin/sh
if [ "$1" = bootstrap ]; then
  record=no
  [ ! -e "$XDG_STATE_HOME/repo-sync/refresh-intent" ] || record=yes
  printf '%s schema=%s record=%s\\n' "$(basename "$3" .plist)" \\
    "$(sqlite3 -readonly "$REPO_SYNC_SD_DB" 'PRAGMA user_version' 2>/dev/null)" "$record" >> "$STARTS_LOG"
  eval "${LAUNCHCTL_HOOK:-}"
fi
exec "$(dirname "$0")/launchctl-stub" "$@"
"""


def source_pack():
    """The pack the gate pins, or an AssertionError that says how to get one."""
    pack = pathlib.Path(os.environ.get("SD_ACCEPTANCE_PACK") or ROOT / ".ci" / "pack")
    if not (pack / "bin" / "sd-db").is_file() or not (pack / "lib" / "sd_db" / "schema.py").is_file():
        raise AssertionError(f"no pack with bin/sd-db and lib/sd_db at {pack}: run `make check`, "
                             "which fetches the pack at the pin into .ci/pack, or set SD_ACCEPTANCE_PACK")
    return pack


def schema_of(text):
    return next(int(line.split("=")[1]) for line in text.splitlines() if line.startswith("SCHEMA_VERSION = "))


class MigrateFixture(FollowFixture):
    """A hub: a pinned system and a pinned pack, each behind its origin, a
    real database at the pack's schema N, and both services loaded."""

    def __init__(self, old_cli=False):
        super().__init__()
        source = source_pack()
        (self.bin / "launchctl").rename(self.bin / "launchctl-stub")
        (self.bin / "launchctl").write_text(LAUNCHCTL_SEEN)
        (self.bin / "launchctl").chmod(0o755)
        # bin/sd-db runs `env python3`; this run's interpreter is new enough.
        (self.bin / "python3").symlink_to(sys.executable)
        self.home = self.tmp / "home"
        self.database = self.home / ".local/share/sd/sd.db"
        self.state = self.tmp / "state" / "repo-sync"
        self.record = self.state / "refresh-intent"
        self.backups = self.state / "refresh-backups"
        self.record_seen = self.tmp / "record.seen"
        self.starts_log = self.tmp / "starts.log"

        self.system = self.system_repo()
        self.pack = self.repo("a/pack")
        # The whole bin/: sd-db needs sd_lib, in bin/ before pack sd:11310,
        # and execs bin/sd after (pack sd:11278).
        shutil.copytree(source / "bin", self.pack / "bin", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.pack / "bin" / "sd_install.py").write_text("")
        shutil.copytree(source / "lib", self.pack / "lib",
                        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "build"))
        if old_cli:
            # A pack from before pack sd:11278: `sd` has no `db` group, and
            # bin/sd-db is the database verbs' own entrypoint (sd:13762).
            sd = self.pack / "bin" / "sd"
            sd.rename(sd.with_name("sd.real"))
            sd.write_text('#!/bin/sh\n[ "$1" = db ] && { echo "sd: invalid choice: \'db\'" >&2; exit 2; }\n'
                          'exec "$(dirname "$0")/sd.real" "$@"\n')
            sd.chmod(0o755)
            (sd.parent / "sd-db").unlink(missing_ok=True)
            (sd.parent / "sd-db").write_text('#!/bin/sh\nexec "$(dirname "$0")/sd.real" db "$@"\n')
            (sd.parent / "sd-db").chmod(0o755)
        self.git(self.pack, "add", "-A")
        self.git(self.pack, "commit", "-q", "-m", "the pack's bin/sd-db and lib/")
        self.git(self.pack, "push", "-q", "origin", "main")
        self.n = schema_of((self.pack / "lib/sd_db/schema.py").read_text())
        for repo in (self.system, self.pack):
            self.pin(repo)
        self.a_system, self.a_pack = self.head(self.system), self.head(self.pack)
        self.b_system = self.advance_origin(self.system)
        # The pack's origin, written through one clone that gains each fixture migration.
        self.upstream = self.tmp / "upstream"
        self.git(self.tmp, "clone", "-q", "-b", "main", self.bare(self.pack), str(self.upstream))
        self.sd_db("init")
        for label in (SERVE, DASHBOARD):
            (self.launchd / label).touch()

    def run(self, *args, expect=0, extra_env=None):
        env = {"REPO_SYNC_SD_DB": str(self.database), "RECORD_SEEN": str(self.record_seen),
               "STARTS_LOG": str(self.starts_log), "MAKE_HOOK": CAPTURE,
               "SYSTEM_TOOLS_CONFIG": str(self.tmp / "config"), "PYTHONDONTWRITEBYTECODE": "1",
               **(extra_env or {})}
        return super().run(*args, expect=expect, extra_env=env)

    def sd_db(self, *args, check=True):
        """The pack checkout's bin/sd-db, as refresh runs it, on the fixture home.

        Its backup root is the record's backup folder, as refresh names it for
        the migrate: unset, the pack's default is this machine's backup disk."""
        root = self.tmp / "no-backups"
        if self.record.exists():
            root = pathlib.Path(self.field(self.record.read_text(), "backup")).parent
        env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1",
               "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "SD_DB_BACKUP_ROOT": str(root)}
        result = subprocess.run([str(self.pack / "bin" / "sd-db"), *args], env=env,
                                capture_output=True, text=True, check=False)
        if check and result.returncode != 0:
            raise AssertionError(f"sd-db {' '.join(args)} exited {result.returncode}: {result.stderr}")
        return result

    def upstream_migrations(self, *bodies, replace=False):
        """Push one commit to the pack's origin adding a migration per body,
        after the last one there, and bumping SCHEMA_VERSION. With `replace`,
        rewrite the last migration's body instead. Returns the new sha."""
        schema = self.upstream / "lib/sd_db/schema.py"
        text = schema.read_text()
        version = schema_of(text)
        folder = self.upstream / "lib/sd_db/schema"
        if replace:
            (path,) = folder.glob(f"{version:03d}_*.sql")
            path.write_text(bodies[0])
        else:
            for body in bodies:
                version += 1
                (folder / f"{version:03d}_fixture_{version}.sql").write_text(body)
            schema.write_text(text.replace(f"SCHEMA_VERSION = {schema_of(text)}\n", f"SCHEMA_VERSION = {version}\n"))
        self.git(self.upstream, "add", "-A")
        self.git(self.upstream, "commit", "-q", "-m", f"schema {version}")
        self.git(self.upstream, "push", "-q", "origin", "main")
        return self.head(self.upstream)

    @staticmethod
    def good(name):
        return f"CREATE VIEW fixture_{name} AS SELECT 1 AS a;\n"

    @staticmethod
    def bad(name):
        return f"CREATE VIEW fixture_{name} AS SELECT 1 AS a;\nINSERT INTO fixture_no_such_table VALUES (1);\n"

    def version(self):
        # The sqlite3 CLI, as refresh reads it: only sd_db opens the store from Python.
        return int(self.read_only("PRAGMA user_version"))

    def restores(self):
        return [line for line in self.read_only("SELECT body FROM state WHERE kind = 'restore'").splitlines() if line]

    def restored_from(self):
        """The backup the one restore record names."""
        (restore,) = self.restores()
        return json.loads(restore)["from"]

    def read_only(self, sql):
        return subprocess.run(["sqlite3", str(self.database), sql],
                              check=True, capture_output=True, text=True).stdout.strip()

    def all_backups(self):
        if not self.backups.exists():
            return []
        return sorted(str(d) for root in self.backups.iterdir() for d in root.iterdir() if d.is_dir())

    def backup_dirs(self):
        """The rollback points: the first backup in each folder. A second one,
        taken right before the migrate, is named for its day with a suffix."""
        def order(path):
            day, _, index = pathlib.Path(path).name.partition(".")
            return day, int(index or 0)
        folders = {}
        for path in self.all_backups():
            folders.setdefault(pathlib.Path(path).parent, []).append(path)
        return sorted(min(paths, key=order) for paths in folders.values())

    def second_backup(self, first):
        """The one backup beside `first` taken after it."""
        (second,) = [b for b in self.all_backups() if b != first and pathlib.Path(b).parent == pathlib.Path(first).parent]
        return second

    def loaded(self):
        return sorted(p.name for p in self.launchd.iterdir() if p.suffix != ".pending")

    def starts(self):
        return self.starts_log.read_text().splitlines() if self.starts_log.exists() else []

    def stop_services(self):
        """What a refresh killed after its bootouts leaves: both listed, neither loaded."""
        for label in (SERVE, DASHBOARD):
            (self.launchd / label).unlink(missing_ok=True)
        stopped = self.state / "refresh-stopped"
        stopped.parent.mkdir(parents=True, exist_ok=True)
        stopped.write_text(f"{SERVE}\n{DASHBOARD}\n")

    def take_backup(self):
        """A backup the way refresh takes one; returns its directory."""
        root = self.backups / f"by-hand-{len(self.backup_dirs())}"
        self.sd_db("backup", "--destination", str(root), "--no-row-prune")
        (directory,) = [d for d in root.iterdir() if d.is_dir()]
        return directory

    def hand_migrate(self, check=True):
        """The migrate as settle() runs it after the moves: first a read-only
        backup with the moved pack into the record's folder, which the record
        then names, since the pack's migrate takes only such a backup
        (sd:3507, sd:4028)."""
        record = self.record.read_text()
        first = self.field(record, "backup")
        self.sd_db("backup", "--destination", str(pathlib.Path(first).parent), "--no-row-prune")
        self.write_record(record.replace(f"backup={first}\n", f"backup={self.second_backup(first)}\n"))
        return self.sd_db("migrate", check=check)

    def write_record(self, text):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        self.record.write_text(text)

    def window_writes(self, database=None):
        """The rows WRITE made in `database`, the live one by default."""
        return subprocess.run(["sqlite3", str(database or self.database),
                               "SELECT count(*) FROM state WHERE key = 'window-write'"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def record_text(self, system, pack, schema, backup):
        return f"system={system}\npack={pack}\nschema={schema}\nbackup={backup}\n"

    def field(self, text, name):
        return next(line.split("=", 1)[1] for line in text.splitlines() if line.startswith(f"{name}="))


class RefreshMigrateTest(unittest.TestCase):
    def setUp(self):
        self.f = MigrateFixture()
        self.addCleanup(self.f.destroy)

    # --- helpers that read one end state -----------------------------------

    def assert_at_first_pair(self, f, backups=2):
        """Recovered: schema N, both checkouts at A, no record, the services
        started at N with no record, no hub-pin, no new backup."""
        self.assertEqual(f.n, f.version())
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertFalse(f.record.exists())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertEqual([f"{SERVE} schema={f.n} record=no", f"{DASHBOARD} schema={f.n} record=no"], f.starts())
        self.assertIsNone(f.hub_pin(f.system))
        self.assertEqual(backups, len(f.all_backups()))
        # Old code opens the database: the pack at A answers status.
        self.assertEqual(0, f.sd_db("status", check=False).returncode)

    def assert_stuck(self, f, result, record):
        """Unknown or failed: nothing started, the record unchanged, no hub-pin."""
        self.assertEqual([], f.loaded())
        self.assertEqual([], f.starts())
        self.assertEqual(record, f.record.read_text())
        self.assertIsNone(f.hub_pin(f.system))
        self.assertIn("step(s) failed", result.stdout)

    def second_record(self, f):
        """The record once the second backup is in it."""
        (first,) = f.backup_dirs()
        return f.record_text(f.a_system, f.a_pack, f.n, f.second_backup(first))

    def killed_after_the_move(self, f):
        """Run a refresh that the make stub kills during the pack's make setup."""
        f.run("refresh", expect=None, extra_env={"MAKE_HOOK": KILL})
        self.assertTrue(f.record.exists())
        return f.record.read_text()

    # --- the flow ------------------------------------------------------------

    def test_a_schema_bump_backs_up_migrates_and_starts(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"), f.good("two"))
        result = f.run("refresh", expect=0)
        self.assertEqual(f.n + 2, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertFalse(f.record.exists())
        (backup,) = f.backup_dirs()
        self.assertEqual(f.record_text(f.a_system, f.a_pack, f.n, backup), f.record_seen.read_text())
        self.assertEqual([f"{SERVE} schema={f.n + 2} record=no", f"{DASHBOARD} schema={f.n + 2} record=no"],
                         f.starts())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))
        self.assertNotIn("migrates nothing", result.stdout)

    def test_the_migrate_reads_the_refresh_backup_folder_as_its_backup_root(self):
        # The pack's migrate refuses unless the newest snapshot under
        # SD_DB_BACKUP_ROOT verifies (sd:3507). Refresh's backup sits in its
        # own folder outside that root, so refresh names the folder for the
        # migrate call. The target pack's bin/sd-db logs each verb's variable.
        f = self.f
        launcher = f.upstream / "bin" / "sd-db"
        launcher.rename(launcher.with_name("sd-db.real"))
        launcher.write_text('#!/bin/sh\nprintf \'%s %s\\n\' "$1" "${SD_DB_BACKUP_ROOT-unset}" >> "$SD_DB_ENV_LOG"\n'
                            'exec "$(dirname "$0")/sd-db.real" "$@"\n')
        launcher.chmod(0o755)
        f.upstream_migrations(f.good("one"))
        log = f.tmp / "sd-db-env.log"
        f.run("refresh", expect=0, extra_env={"SD_DB_ENV_LOG": str(log)})
        self.assertEqual(f.n + 1, f.version())
        (backup,) = f.backup_dirs()
        self.assertIn(f"migrate {pathlib.Path(backup).parent}", log.read_text().splitlines())

    def test_an_unreadable_database_moves_nothing(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.database.write_bytes(b"not a database")
        for suffix in ("-wal", "-shm"):
            pathlib.Path(f"{f.database}{suffix}").unlink(missing_ok=True)
        result = f.run("refresh", expect=1)
        self.assertIn(f"cannot read the schema version of {f.database}", result.stdout)
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertEqual([], f.backup_dirs())
        self.assertFalse(f.record.exists())
        self.assertEqual([], f.loaded())

    def test_a_refusal_names_its_reason_on_stderr(self):
        # The lane's post-merge report keeps stderr alone when there is any,
        # and a step line always is: a reason on stdout alone was lost (sd:4045).
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.database.write_bytes(b"not a database")
        for suffix in ("-wal", "-shm"):
            pathlib.Path(f"{f.database}{suffix}").unlink(missing_ok=True)
        result = f.run("refresh", expect=1)
        self.assertIn(f"!!! refused: cannot read the schema version of {f.database}", result.stderr)
        self.assertIn("refresh : 2 step(s) failed", result.stderr)

    def test_a_locked_database_is_waited_for(self):
        # sqlite3 fails at once on a lock; refresh read that as no answer and
        # refused, nothing moved (sd:4045).
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        holder = subprocess.Popen([sys.executable, "-c", LOCK_HOLDER, str(f.database), str(f.make_log),
                                   f"launchctl bootout {DASHBOARD}"], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual("locked", holder.stdout.readline().strip())
        holder.stdout.close()
        f.run("refresh", expect=0)
        self.assertEqual(target, f.head(f.pack))
        self.assertEqual(f.n + 1, f.version())

    def test_a_failed_backup_moves_nothing_and_starts_the_services(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.state.mkdir(parents=True)
        f.backups.write_text("a file where the backups go\n")
        result = f.run("refresh", expect=1)
        self.assertIn("the backup before the migrate failed; nothing moved, no record written", result.stdout)
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertFalse(f.record.exists())
        self.assertEqual(f.n, f.version())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertNotIn(f"-C {f.pack} setup", f.make_calls())
        self.assertIsNone(f.hub_pin(f.system))

    def test_a_failed_record_write_moves_nothing_and_keeps_the_backup(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        (f.state / "refresh-intent.tmp").mkdir(parents=True)
        result = f.run("refresh", expect=1)
        self.assertIn(f"cannot write {f.record}; nothing moved", result.stdout)
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertFalse(f.record.exists())
        self.assertEqual(1, len(f.backup_dirs()))
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertIsNone(f.hub_pin(f.system))

    def test_a_kill_before_the_record_takes_a_second_backup_on_rerun(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        # The state a kill between the backup and the record leaves: a
        # backup, no record, nothing moved, the services stopped.
        (f.state / "refresh-intent.tmp").mkdir(parents=True)
        f.run("refresh", expect=1)
        (f.state / "refresh-intent.tmp").rmdir()
        (first,) = f.backup_dirs()
        f.stop_services()
        f.run("refresh", expect=0)
        backups = f.backup_dirs()
        self.assertEqual(2, len(backups))
        self.assertIn(first, backups)
        second = next(b for b in backups if b != first)
        self.assertEqual(f.record_text(f.a_system, f.a_pack, f.n, second), f.record_seen.read_text())
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(target, f.head(f.pack))

    def test_a_record_left_with_nothing_moved_is_reused(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        record = f.record_text(f.a_system, f.a_pack, f.n, f.take_backup())
        f.write_record(record)
        f.stop_services()
        result = f.run("refresh", expect=0)
        self.assertIn("reused, no new backup", result.stdout)
        self.assertEqual(record, f.record_seen.read_text())
        self.assertEqual(1, len(f.backup_dirs()))
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertFalse(f.record.exists())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())

    def test_old_backups_go_once_the_record_does_and_the_newest_three_stay(self):
        # Nothing pruned the backup folders (sd:4022). While a record is left
        # its refresh is not done, so its backup and every other one stays.
        f = self.f
        old = [f"2020010{day}T000000Z-{day}" for day in range(1, 5)]
        for name in (*old, "by-hand"):
            (f.backups / name).mkdir(parents=True)
            (f.backups / name / "sd.db").write_text("old\n")
        f.upstream_migrations(f.good("one"))
        record = self.killed_after_the_move(f)
        backup = pathlib.Path(f.field(record, "backup")).parent.name
        self.assertEqual(sorted([*old, "by-hand", backup]), sorted(p.name for p in f.backups.iterdir()))
        result = f.run("refresh", expect=0)
        self.assertEqual(sorted([*old[2:], "by-hand", backup]), sorted(p.name for p in f.backups.iterdir()))
        self.assertIn(f"refresh: removed the old backup {f.backups / old[0]}", result.stdout)

    def test_a_kill_after_the_move_reuses_the_record_and_migrates_before_a_start(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"), f.good("two"))
        record = self.killed_after_the_move(f)
        self.assertEqual(target, f.head(f.pack))
        self.assertEqual(f.n, f.version())
        self.assertEqual([], f.loaded())
        f.record_seen.unlink()
        f.run("refresh", expect=0)
        self.assertEqual(record, f.record_seen.read_text())
        self.assertEqual(1, len(f.backup_dirs()))
        self.assertEqual(f.n + 2, f.version())
        self.assertEqual([f"{SERVE} schema={f.n + 2} record=no", f"{DASHBOARD} schema={f.n + 2} record=no"],
                         f.starts())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))

    # --- the second backup, right before the migrate (sd:3507) --------------

    def write_after_the_backup(self, f, expect):
        result = f.run("refresh", expect=expect,
                       extra_env={"MAKE_HOOK": WRITE, "WROTE": str(f.tmp / "wrote")})
        self.assertTrue((f.tmp / "wrote").exists())
        return result

    def test_a_write_after_the_rollback_backup_is_in_the_backup_the_migrate_reads(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        result = self.write_after_the_backup(f, 0)
        self.assertEqual(f.n + 1, f.version())
        (first,) = f.backup_dirs()
        self.assertEqual(f.record_text(f.a_system, f.a_pack, f.n, first), f.record_seen.read_text())
        self.assertEqual(2, len(f.all_backups()))
        second = f.second_backup(first)
        self.assertEqual(("0", "1"), (f.window_writes(f"{first}/sd.db"), f.window_writes(f"{second}/sd.db")))
        self.assertIn(f"{f.record} names the second backup {second}", result.stdout)
        self.assertFalse(f.record.exists())

    def test_a_failed_migrate_restores_the_second_backup_and_keeps_the_write(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        self.write_after_the_backup(f, 1)
        self.assert_at_first_pair(f, backups=2)
        (first,) = f.backup_dirs()
        self.assertEqual(f.second_backup(first), f.restored_from())
        self.assertEqual("1", f.window_writes())

    def test_a_failed_second_backup_runs_no_migrate_and_recovers(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        locked = 'chmod 500 "$XDG_STATE_HOME"/repo-sync/refresh-backups/*'
        self.addCleanup(lambda: [os.chmod(d, 0o700) for d in f.backups.iterdir()])
        result = f.run("refresh", expect=1, extra_env={"MAKE_HOOK": f"{CAPTURE}; {locked}"})
        self.assertIn("!!! failed: the second backup into", result.stdout)
        self.assertIn("refresh: no migrate", result.stdout)
        self.assertNotIn("bin/sd-db migrate: schema", result.stdout)
        self.assert_at_first_pair(f, backups=1)
        self.assertEqual([], f.restores())

    def test_a_failed_record_rewrite_runs_no_migrate_and_recovers(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        blocked = 'mkdir -p "$XDG_STATE_HOME/repo-sync/refresh-intent.tmp"'
        result = f.run("refresh", expect=1, extra_env={"MAKE_HOOK": f"{CAPTURE}; {blocked}"})
        (first,) = f.backup_dirs()
        self.assertIn(f"cannot write {f.record}; it still names {first}", result.stdout)
        self.assertNotIn("bin/sd-db migrate: schema", result.stdout)
        self.assert_at_first_pair(f, backups=2)
        self.assertEqual([], f.restores())

    def by_hand_second_backup(self, f, record):
        """What a kill right after the second backup leaves: the record, and a
        backup the moved pack took beside the first."""
        first = f.field(record, "backup")
        f.sd_db("backup", "--destination", str(pathlib.Path(first).parent), "--no-row-prune")
        return f.second_backup(first)

    def test_a_kill_after_the_second_backup_takes_another_on_rerun(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        record = self.killed_after_the_move(f)
        self.by_hand_second_backup(f, record)
        f.record_seen.unlink()
        result = f.run("refresh", expect=0)
        self.assertEqual(record, f.record_seen.read_text())
        self.assertEqual(3, len(f.all_backups()))
        self.assertIn("names the second backup", result.stdout)
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertFalse(f.record.exists())
        self.assertEqual([f"{SERVE} schema={f.n + 1} record=no", f"{DASHBOARD} schema={f.n + 1} record=no"],
                         f.starts())

    def test_a_kill_after_the_record_rewrite_reuses_it_and_migrates(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        record = self.killed_after_the_move(f)
        second = self.by_hand_second_backup(f, record)
        rewritten = f.record_text(f.a_system, f.a_pack, f.n, second)
        f.write_record(rewritten)
        f.record_seen.unlink()
        result = f.run("refresh", expect=0)
        self.assertIn("reused, no new backup", result.stdout)
        self.assertEqual(rewritten, f.record_seen.read_text())
        self.assertEqual(3, len(f.all_backups()))
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertFalse(f.record.exists())

    # --- an unknown rollback point -----------------------------------------

    def refused_on_record(self, record):
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.write_record(record)
        result = f.run("refresh", expect=1)
        self.assertIn(f"{f.record} is left by a migrate that did not finish, and its rollback point is unknown",
                      result.stdout)
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertEqual(f.n, f.version())
        self.assert_stuck(f, result, record)
        return result

    def test_an_unreadable_record_refuses_and_keeps_services_stopped(self):
        self.refused_on_record("not a record\n")

    def test_a_missing_backup_refuses_and_keeps_services_stopped(self):
        f = self.f
        backup = f.take_backup()
        shutil.rmtree(backup)
        result = self.refused_on_record(f.record_text(f.a_system, f.a_pack, f.n, backup))
        self.assertIn(f"its backup {backup}/sd.db is missing or unreadable", result.stdout)

    def test_a_backup_at_another_version_refuses_and_keeps_services_stopped(self):
        f = self.f
        backup = f.take_backup()
        result = self.refused_on_record(f.record_text(f.a_system, f.a_pack, f.n + 5, backup))
        self.assertIn(f"reads schema {f.n}, not the record's {f.n + 5}", result.stdout)

    # --- a failed migrate ----------------------------------------------------

    def test_a_first_migration_that_fails_moves_both_back_without_a_restore(self):
        f = self.f
        f.upstream_migrations(f.bad("one"))
        result = f.run("refresh", expect=1)
        self.assertIn("bin/sd-db migrate", result.stdout)
        self.assert_at_first_pair(f)
        self.assertEqual([], f.restores())
        setups = [c for c in f.make_calls() if c == f"-C {f.pack} setup"]
        self.assertEqual(2, len(setups))

    def test_a_later_migration_that_fails_restores_the_backup(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        result = f.run("refresh", expect=1)
        self.assertIn(f"schema {f.n + 1} back to {f.n}", result.stdout)
        self.assert_at_first_pair(f)
        (backup,) = f.backup_dirs()
        self.assertEqual(f.second_backup(backup), f.restored_from())

    def test_a_failed_restore_keeps_services_stopped_and_the_record(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        lock = f.home / ".local/share/sd/operation-locks/control.lock"
        lock.parent.mkdir(mode=0o700, exist_ok=True)
        holder = f.hold(lock, 600)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdout.close()))
        result = f.run("refresh", expect=1)
        self.assertIn("!!! failed: " + str(f.pack) + "/bin/sd-db migrate", result.stdout)
        self.assertIn("!!! failed: the restore of", result.stdout)
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(f.a_pack, f.head(f.pack))
        self.assert_stuck(f, result, self.second_record(f))

    def test_a_failed_move_back_keeps_services_stopped_and_the_record(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        # A tracked change the target holds makes the switch back refuse.
        # The move locked the file read-only (sd:13541); the edit unlocks it.
        dirty = ('grep -q fixture-dirty "$2/lib/sd_db/schema.py" '
                 '|| { chmod u+w "$2/lib/sd_db/schema.py"; '
                 'echo "# fixture-dirty" >> "$2/lib/sd_db/schema.py"; }; ' + CAPTURE)
        result = f.run("refresh", expect=1, extra_env={"MAKE_HOOK": dirty})
        self.assertIn("!!! failed: " + str(f.pack) + "/bin/sd-db migrate", result.stdout)
        self.assertIn(f"!!! failed: cannot put {f.pack} back at {f.a_pack}", result.stdout)
        self.assertEqual(f.n + 1, f.version())
        self.assert_stuck(f, result, self.second_record(f))

    # --- reruns --------------------------------------------------------------

    def test_a_kill_after_one_migration_then_a_failing_next_recovers_to_the_first_pair(self):
        """Review round 6 of the design, with a target that moved on (B to C)."""
        f = self.f
        b = f.upstream_migrations(f.good("one"))
        self.killed_after_the_move(f)
        self.assertEqual(b, f.head(f.pack))
        f.hand_migrate()  # what a kill after N+1 committed leaves
        self.assertEqual(f.n + 1, f.version())
        f.upstream_migrations(f.bad("two"))
        f.run("refresh", expect=1)
        # The refresh's backup, the hand migrate's, and the rerun's.
        self.assert_at_first_pair(f, backups=3)
        self.assertEqual(1, len(f.restores()))

    def test_a_kill_after_the_first_of_two_migrations_finishes_both_before_a_start(self):
        f = self.f
        first = f.upstream_migrations(f.good("one"))
        target = f.upstream_migrations(f.good("two"))
        self.killed_after_the_move(f)
        self.assertEqual(target, f.head(f.pack))
        # What a kill between the two migrations' commits leaves: the real
        # migrate of the first alone, from the commit that adds it.
        f.git(f.pack, "switch", "-q", "--detach", first)
        f.hand_migrate()
        f.git(f.pack, "switch", "-q", "--detach", target)
        self.assertEqual(f.n + 1, f.version())
        f.run("refresh", expect=0)
        self.assertEqual(f.n + 2, f.version())
        self.assertEqual(1, len(f.backup_dirs()))
        self.assertFalse(f.record.exists())
        self.assertEqual([f"{SERVE} schema={f.n + 2} record=no", f"{DASHBOARD} schema={f.n + 2} record=no"],
                         f.starts())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))

    def test_a_migrate_that_exits_nonzero_after_its_last_commit_recovers(self):
        """Review round 0, finding 2: the exit is the proof, not the version.
        The target's bin/sd-db runs the real migrate, then exits 1, as a
        process killed after its last commit does. A wrapper, not an edit of
        the entry's text: from pack sd:11278 bin/sd-db is a shim for `sd db`."""
        f = self.f
        f.upstream_migrations(f.good("one"))
        entry = f.upstream / "bin" / "sd-db"
        entry.rename(entry.with_name("sd-db.real"))
        entry.write_text('#!/bin/sh\n"$(dirname "$0")/sd-db.real" "$@"; rc=$?\n'
                         '[ "$1" = migrate ] && exit 1\nexit "$rc"\n')
        entry.chmod(0o755)
        f.git(f.upstream, "add", "-A")
        f.git(f.upstream, "commit", "-q", "-am", "sd-db exits 1 after its verb")
        f.git(f.upstream, "push", "-q", "origin", "main")
        result = f.run("refresh", expect=1)
        self.assertIn("migrate exited 1", result.stdout)
        self.assert_at_first_pair(f)
        self.assertEqual(1, len(f.restores()))

    def test_a_restore_ignores_a_provisioned_copy_at_the_partial_version(self):
        """Review round 0, finding 3: bin/sd-db restore would take a .venv
        copy built for the partly migrated database, which migrates the
        restored copy up to its own version."""
        f = self.f
        f.upstream_migrations(f.good("one"))
        venv = f.pack / ".venv/lib/python3.14/site-packages/sd_db"
        shutil.copytree(f.upstream / "lib/sd_db", venv, ignore=shutil.ignore_patterns("__pycache__"))
        f.upstream_migrations(f.bad("two"))
        f.run("refresh", expect=1)
        self.assert_at_first_pair(f)

    def test_a_sha_that_cannot_be_read_writes_no_record(self):
        """Review round 0, finding 1: an empty system sha in the record would
        skip system's move back."""
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.wrap_git("before", "*'/a/system rev-parse HEAD'",
                   'if [ -d "$XDG_STATE_HOME/repo-sync/refresh-backups" ]; then echo boom >&2; exit 1; fi')
        result = f.run("refresh", expect=1)
        self.assertIn("cannot read the system or pack sha; nothing moved, no record written", result.stdout)
        self.assertFalse(f.record.exists())
        self.assertEqual((f.a_system, f.a_pack), (f.head(f.system), f.head(f.pack)))
        self.assertEqual(f.n, f.version())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertEqual(1, len(f.backup_dirs()))

    def test_a_record_with_no_system_sha_is_unknown_on_a_hub_with_system(self):
        f = self.f
        backup = f.take_backup()
        self.refused_on_record(f.record_text("", f.a_pack, f.n, backup))

    def recovery_state(self, f, point):
        """The state a kill at `point` of a recovery leaves: the pack moved to
        B, whose second migration fails, and the first committed."""
        self.killed_after_the_move(f)
        f.hand_migrate(check=False)
        self.assertEqual(f.n + 1, f.version())
        if point == "before the restore":
            return
        f.git(f.pack, "switch", "-q", "--detach", f.a_pack)
        if point == "after the pack moved back":
            return
        # The record's backup, as recover restores it: the hand migrate's.
        f.sd_db("restore", f.field(f.record.read_text(), "backup"))
        self.assertEqual(f.n, f.version())
        if point == "after the restore":
            return
        f.git(f.system, "switch", "-q", "--detach", f.a_system)

    def test_a_kill_at_each_recovery_point_ends_at_the_first_pair(self):
        for point in ("before the restore", "after the pack moved back", "after the restore",
                      "before the record delete"):
            with self.subTest(point=point):
                f = MigrateFixture()
                self.addCleanup(f.destroy)
                f.upstream_migrations(f.good("one"), f.bad("two"))
                self.recovery_state(f, point)
                f.run("refresh", expect=1)
                self.assert_at_first_pair(f, backups=3)

    def test_a_kill_during_recovery_with_a_fixed_target_ends_at_the_target(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        self.recovery_state(f, "after the pack moved back")
        target = f.upstream_migrations(f.good("two"), replace=True)
        f.run("refresh", expect=0)
        self.assertEqual(f.n + 2, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertFalse(f.record.exists())
        self.assertEqual(1, len(f.backup_dirs()))
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))

    def test_a_rerun_after_a_failed_restore_takes_no_backup_and_starts_nothing_early(self):
        f = self.f
        f.upstream_migrations(f.good("one"), f.bad("two"))
        lock = f.home / ".local/share/sd/operation-locks/control.lock"
        lock.parent.mkdir(mode=0o700, exist_ok=True)
        holder = f.hold(lock, 600)
        f.run("refresh", expect=1)
        holder.kill()
        holder.wait()
        holder.stdout.close()
        self.assertTrue(f.record.exists())
        f.run("refresh", expect=1)
        # No new rollback point: the third backup is the one the migrate
        # checks the partly migrated database against.
        self.assert_at_first_pair(f, backups=3)
        self.assertEqual(1, len(f.backup_dirs()))

    def test_a_kill_after_the_record_delete_starts_on_rerun(self):
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        # A start that fails leaves what a kill after the record delete
        # leaves: migrated, no record, the services down. The checkouts and
        # the database are at the target, so hub-pin names them (sd:3710).
        f.run("refresh", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootstrap {SERVE}"})
        self.assertFalse(f.record.exists())
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual([], f.loaded())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))
        f.run("refresh", expect=0)
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))
        self.assertEqual(1, len(f.backup_dirs()))

    def test_a_rerun_at_the_first_pair_with_no_record_takes_a_fresh_backup(self):
        f = self.f
        f.upstream_migrations(f.bad("one"))
        f.run("refresh", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootstrap {SERVE}"})
        self.assertFalse(f.record.exists())
        self.assertEqual([], f.loaded())
        (first,) = f.backup_dirs()
        f.run("refresh", expect=1)
        backups = f.backup_dirs()
        self.assertEqual(2, len(backups))
        second = next(b for b in backups if b != first)
        # Seen at the recovery's make setup, once the record names the second backup.
        self.assertEqual(f.record_text(f.a_system, f.a_pack, f.n, f.second_backup(second)), f.record_seen.read_text())
        self.assertEqual(f.n, f.version())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())

    # --- hub-pin -------------------------------------------------------------

    def test_a_version_behind_before_the_push_pushes_no_hub_pin(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        behind = f'sqlite3 "$REPO_SYNC_SD_DB" "PRAGMA user_version = {f.n}"'
        result = f.run("refresh", expect=1, extra_env={"LAUNCHCTL_HOOK": behind})
        self.assertIn(f"hub-pin not published: the database reads schema {f.n}, the pack's lib/ {f.n + 1}",
                      result.stdout)
        self.assertIsNone(f.hub_pin(f.system))

    def test_a_failed_push_then_a_new_migration_takes_a_fresh_backup(self):
        f = self.f
        f.upstream_migrations(f.good("one"))
        f.wrap_git("before", "*push*hub-pin*", 'echo "push refused" >&2; exit 1')
        f.run("refresh", expect=1)
        self.assertEqual(f.n + 1, f.version())
        self.assertFalse(f.record.exists())
        self.assertEqual([DASHBOARD, SERVE], f.loaded())
        self.assertIsNone(f.hub_pin(f.system))
        (first,) = f.backup_dirs()
        (f.bin / "git").write_text(GIT_WRAPPER)
        b = f.head(f.pack)
        target = f.upstream_migrations(f.good("two"))
        f.run("refresh", expect=0)
        backups = f.backup_dirs()
        self.assertEqual(2, len(backups))
        second = next(d for d in backups if d != first)
        self.assertEqual(f.record_text(f.head(f.system), b, f.n + 1, second), f.record_seen.read_text())
        self.assertEqual(f.n + 2, f.version())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))

    # --- older state ---------------------------------------------------------

    def test_a_pack_left_ahead_of_the_database_by_an_older_refresh_is_migrated(self):
        """The previous repo-sync moved the pack and printed the migrate steps."""
        f = self.f
        target = f.upstream_migrations(f.good("one"))
        f.git(f.pack, "fetch", "-q", "origin")
        f.git(f.pack, "switch", "-q", "--detach", target)
        f.run("refresh", expect=0)
        (backup,) = f.backup_dirs()
        self.assertEqual(f.record_text(f.a_system, target, f.n, backup), f.record_seen.read_text())
        self.assertEqual(f.n + 1, f.version())
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))


class OldPackCliTest(unittest.TestCase):
    """REGRESSION (review of sd:13762). Refresh moves the pack, so the
    pack it starts from, or moves to, may predate `sd db` (pack
    sd:11278). Every call refresh makes into a pack must work with
    such a pack: the registry read, both backups, the migrate and the
    fence before the hub-pin."""

    def test_a_pack_without_sd_db_refreshes_migrates_and_publishes(self):
        f = MigrateFixture(old_cli=True)
        self.addCleanup(f.destroy)
        target = f.upstream_migrations(f.good("one"))

        result = f.run("refresh", expect=0)

        self.assertEqual(f.n + 1, f.version())
        self.assertEqual(target, f.head(f.pack))
        self.assertNotIn("invalid choice", result.stdout + result.stderr)
        self.assertEqual((f.head(f.system), target), f.hub_pin(f.system))


if __name__ == "__main__":
    unittest.main()
