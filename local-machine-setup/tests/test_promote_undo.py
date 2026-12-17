"""`machine-setup.sh promote --undo`: a promoted satellite hands the role back (sd:4048).

docs/work/archive/2026-10/2026-10-10-hub-failover/design.md, "How the records leave" and the
failure table's undo rows. Each case starts from a promoted satellite: no
hub.json, the restored database, the fence reading holder and the hub role
installed. The new hub's session is the pack's own `remote.connect`, answering
from a fixture database; the fence's tailnet name is STUB_TAILNET_NAME. Each
step's case stops the run there and checks the next run finishes it or undoes it.
"""

import hashlib
import json
import subprocess
import sys

from tests import fixture_config
from tests.test_backbone import write_stub
from tests.test_promote import (ACCOUNTS, HUB, PREFIX, ROLE_AGENTS, ROLE_JOBS, SATELLITE_CASE, PromoteCase,
                                run_stalled, stall_steps)

# test_backbone puts the pinned pack's lib/ on the path.
from sd_db import database, writes  # noqa: E402
from sd_db.migrate import initialise  # noqa: E402

PROMOTED = "2026-10-14.5"
DRILL_MARK = ".sd-promote-drill"
# Names a backup root may hold that are not snapshot folders `sd-db backup` names.
NEAR_MISSES = ("2026-10-14.5.old", "2026-10-14-copy", "2026-10-14.05", "2026-10-14.0", "2026-1-14", "x2026-10-14")
HANDBACK = "2026-10-14.6"

# The pack's interpreter: the step-3 checks run for real, with `remote.connect`
# answering from STUB_REMOTE_DB (no file: no answer) and the tailnet name from
# STUB_TAILNET_NAME; the satellite check prints STUB_SATELLITE_LINE.
PRELUDE = ("import os, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
           "from sd_db import database, hub, remote\n"
           "def connect(*a, **k):\n"
           "    if not os.path.exists(os.environ.get('STUB_REMOTE_DB', '')): raise OSError('no answer')\n"
           "    return database.open_local(Path(os.environ['STUB_REMOTE_DB']), write=False, create=False)\n"
           "remote.connect = connect\n"
           "hub._this_name = lambda: os.environ['STUB_TAILNET_NAME']\n")


def snapshot(folder, manifest=None):
    """A folder as `sd-db backup` writes one: its manifest carries the fields the pack always writes."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sd.db").write_text("records\n")
    (folder / "publications").mkdir()
    entries = {"sd.db": hashlib.sha256(b"records\n").hexdigest(), "publications": None}
    value = {"format": "sd-db-backup", "version": 1, "run_id": "a" * 32, "counts": {"state": 1}, "entries": entries}
    (folder / "backup-manifest.json").write_text(json.dumps(value if manifest is None else manifest) + "\n")
    return folder


def make_db(path, *, restored, checkpoint=None, hub_name=HUB):
    initialise(path)
    connection = database.open_local(path, write=True, create=False)
    try:
        writes.set_setting(connection, "sd.hub_name", hub_name)
        writes.record_state(connection, "restore", key=restored, body={"restored_at": "fixture"})
        if checkpoint:
            writes.record_state(connection, "checkpoint", key=checkpoint, body={"at": "fixture"})
        connection.commit()
    finally:
        connection.close()


class Undo(PromoteCase):
    def setUp(self):
        super().setUp()
        f = self.fixture
        self.python = write_stub(f.stubs, "undo-python", SATELLITE_CASE +
                                 f'code=$3; shift 3\nexec "{sys.executable}" -I -c "{PRELUDE}$code" "$@"\n')
        # The hub-role jobs' local roots, on this machine's disk.
        self.hourly = f.home / "hub-role/sd-backups-hourly"
        self.nightly = f.home / "hub-role/sd-backups"
        jobs = self.config / "cron-jobs/jobs"
        (jobs / "sd-db-backup-hourly.job").write_text(
            f'SD_DB_BACKUP_HOURLY_DESTINATION="{self.hourly}"\nJOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n')
        (jobs / "sd-db-backup.job").write_text(
            f'SD_DB_BACKUP_DESTINATION="{self.nightly}"\nJOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n')
        for root in (self.hourly, self.nightly):
            snapshot(root / PROMOTED)
        (self.config / "machine-setup/profiles/work.satellite").write_text(f"{HUB}:{self.port}\n")
        # Promoted: hub.json aside, the database restored, the role installed.
        self.aside = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.hub_json.rename(self.aside)
        f.db.parent.mkdir(parents=True)
        make_db(f.db, restored=PROMOTED)
        (f.db.parent / "providers.yaml").write_text("providers: {}\n")
        self.fence.write_text("holder\n")
        agents = f.home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        for label in ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in ROLE_JOBS]:
            (agents / f"{label}.plist").write_text("<plist/>\n")
        # ...and loaded: the test launchctl reads this list.
        self.loaded = self.tmp / "stub.log.loaded"
        self.loaded.write_text("".join(f"{label}\n" for label in ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in ROLE_JOBS]))
        self.marker = f.home / ".local/state/sd/promote-undo"
        # The new hub, once it restored the hand-back snapshot.
        self.new_hub = self.tmp / "new-hub.db"

    def new_hub_restores(self, restored=HANDBACK, checkpoint="run-handback"):
        make_db(self.new_hub, restored=restored, checkpoint=checkpoint)

    def run_undo(self, *args, expect=0, **extra):
        env = {"SD_DB_PYTHON": self.python, "STUB_REMOTE_DB": self.new_hub,
               "STUB_TAILNET_NAME": "work-satellite.tailnet.example.test", **extra}
        return self.run_promote("--undo", *args, expect=expect, **env)

    def write_marker(self, **fields):
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        base = {"hub": HUB, "port": self.port, "moved": self.aside, "nas": self.nas / "sd-backups-hourly"}
        self.marker.write_text("".join(f"{k}={v}\n" for k, v in {**base, **fields}.items()))

    def handed_back(self):
        """Steps 1 and 2 done, as a first run leaves them while the new hub is not up."""
        self.run_undo("--apply", expect=1)
        self.assertEqual("3", self.marker_step())
        self.new_hub_restores()

    def role_stopped(self):
        for plist in (self.fixture.home / "Library/LaunchAgents").glob("*.plist"):
            plist.unlink()
        self.loaded.write_text("")

    def still_loaded(self):
        return self.loaded.read_text().split() if self.loaded.exists() else []

    def records_here(self):
        return sorted(p.name for p in self.fixture.db.parent.glob("sd.db*")) if self.fixture.db.parent.exists() else []

    # Dry run and refusals before step 1.

    def test_a_dry_run_moves_nothing(self):
        out = self.run_undo().stdout
        self.assertIn("this machine holds the hub role", out)
        self.assertIn("4 delete the local records", out)
        self.assertTrue(self.fixture.db.exists())
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.calls("backup --destination"))

    def test_a_machine_without_the_role_refuses(self):
        self.fence.write_text("elsewhere\n")
        result = self.run_undo("--apply", expect=1)
        self.assertIn("this machine does not hold the hub role", result.stderr)
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.calls("backup --destination"))

    def test_a_hub_profile_that_holds_the_role_refuses(self):
        """Undo hands a standby's role back; a hub profile holds it as the hub, and is demoted by the README."""
        profiles = self.config / "machine-setup/profiles"
        (profiles / "personal.agent").write_text(f"{PREFIX}.sd-dashboard\n{PREFIX}.sd-serve\n")
        (self.fixture.state / "profile").write_text("personal\n")
        result = self.run_undo("--apply", expect=1)
        self.assertIn("this hub profile holds the role as the hub", result.stderr)
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.calls("backup --destination"))

    def test_an_unfinished_promotion_refuses(self):
        (self.fixture.home / ".local/state/sd/promote-intent").parent.mkdir(parents=True, exist_ok=True)
        (self.fixture.home / ".local/state/sd/promote-intent").write_text("hub=x\nstep=9\n")
        result = self.run_undo("--apply", expect=1)
        self.assertIn("finish the promotion first", result.stderr)
        self.assertEqual([], self.calls("backup --destination"))

    def test_an_unmounted_nas_root_refuses_and_is_not_created(self):
        nas = self.tmp / "unmounted"
        result = self.run_undo("--apply", expect=1, OFFSITE_VERIFY_ROOT=nas)
        self.assertIn("is not there; mount the share", result.stderr)
        self.assertFalse(nas.exists())
        self.assertIsNone(self.marker_step())

    # The whole hand-back.

    def test_a_hand_back_deletes_the_records_once_the_new_hub_serves_the_snapshot(self):
        first = self.run_undo("--apply", expect=1)
        self.assertIn(f"promote --apply: {self.nas}/sd-backups-hourly/{HANDBACK} is the newest", first.stderr)
        self.assertEqual([], self.installed(), "the hub role still runs after the hand-back snapshot")
        self.assertTrue((self.nas / "sd-backups-hourly" / HANDBACK / "backup-manifest.json").exists())
        self.assertTrue(self.hub_json.exists(), "hub.json is not back")
        self.assertEqual(["tailscale set --hostname="], self.calls("tailscale set"))
        self.assertTrue(self.fixture.db.exists(), "deleted before the new hub served the snapshot")

        self.new_hub_restores()
        result = self.run_undo("--apply")

        self.assertEqual([], self.records_here())
        # The restored configuration is not undo's to delete: the folder stays with it.
        self.assertTrue((self.fixture.db.parent / "providers.yaml").exists())
        self.assertFalse(self.hourly.exists())
        self.assertFalse(self.nightly.exists())
        self.assertTrue((self.nas / "sd-backups-hourly" / "2026-10-14.4").exists(), "a NAS copy was deleted")
        self.assertIsNone(self.marker_step())
        self.assertIn("hand-back report", result.stdout)
        self.assertEqual(1, len(self.calls("backup --destination")))

    def test_a_hand_back_starts_this_hosts_own_build_dispatch_again(self):
        """sd:7932: step 1 stops build-dispatch with the role; a lane
        satellite whose host folder holds it gets it back at step 5."""
        host = self.config / "cron-jobs/jobs/lane-satellite"
        host.mkdir(parents=True)
        (self.config / "cron-jobs/jobs/build-dispatch.job").rename(host / "build-dispatch.job")
        pack = fixture_config.dispatch_pack(self.fixture.pack, new=True)
        self.run_undo("--apply", expect=1, CRON_JOBS_HOST="lane-satellite", **pack)
        self.assertEqual([], self.installed(), "the hub role still runs after the hand-back snapshot")
        self.new_hub_restores()
        result = self.run_undo("--apply", CRON_JOBS_HOST="lane-satellite", **pack)
        self.assertIsNone(self.marker_step())
        self.assertEqual([f"{PREFIX}.cron.build-dispatch"], self.installed())
        self.assertIn("  build-dispatch: this host's own job, installed again", result.stdout)

    def test_a_hand_back_starts_a_profiles_build_dispatch_again(self):
        (self.config / "machine-setup/profiles/work.cron").write_text("build-dispatch\n")
        self.handed_back()
        result = self.run_undo("--apply", **fixture_config.dispatch_pack(self.fixture.pack, new=True))
        self.assertEqual([f"{PREFIX}.cron.build-dispatch"], self.installed())
        self.assertIn("  build-dispatch: this host's own job, installed again", result.stdout)

    def test_a_hand_back_on_an_old_pack_leaves_build_dispatch_off(self):
        """Round 2 of sd:7932: a pack before host scoping (pack sd:7933)
        would dispatch the hub's lanes a second time."""
        (self.config / "machine-setup/profiles/work.cron").write_text("build-dispatch\n")
        self.handed_back()
        pack = fixture_config.dispatch_pack(self.fixture.pack, new=False)
        result = self.run_undo("--apply", **pack)
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.installed())
        self.assertIn(f"  SKIP    build-dispatch — the pack at {pack['SD_PACK_ROOT']} does not hold", result.stdout)
        self.assertIn("  build-dispatch: this host's own job, not installed: the pack lacks", result.stdout)

    def test_an_unreadable_host_folder_stops_the_hand_back_at_step_5(self):
        """A host list that cannot be read is no answer, not "names none"."""
        self.handed_back()
        host = self.config / "cron-jobs/jobs/lane-satellite"
        host.mkdir(parents=True)
        host.chmod(0)
        self.addCleanup(host.chmod, 0o755)
        result = self.run_undo("--apply", expect=1, CRON_JOBS_HOST="lane-satellite")
        self.assertIn("cannot list this host's cron jobs", result.stderr)
        self.assertEqual("5", self.marker_step())
        host.chmod(0o755)
        self.run_undo("--apply", CRON_JOBS_HOST="lane-satellite")
        self.assertIsNone(self.marker_step())

    def test_a_hand_back_leaves_build_dispatch_off_where_this_host_names_none(self):
        self.handed_back()
        result = self.run_undo("--apply")
        self.assertEqual([], self.installed())
        self.assertNotIn("build-dispatch:", result.stdout)

    def test_a_hand_back_leaves_workspace_mcp_running(self):
        """sd:11919: the work satellite runs workspace-mcp from its own
        profile; the hand-back stops only the role's labels."""
        self.handed_back()
        mcp = f"{PREFIX}.google-workspace-mcp"
        with self.loaded.open("a") as loaded:
            loaded.write(f"{mcp}\n")
        self.run_undo("--apply")
        self.assertIsNone(self.marker_step())
        self.assertIn(mcp, self.still_loaded())

    def test_undo_lists_each_account_to_sign_out(self):
        """sd:5986, #31094: the logins promote listed are signed out of by
        hand; the report names each one, and the hand-back still ends."""
        self.handed_back()
        result = self.run_undo("--apply")
        self.assertIn("  accounts    : sign out of each here by hand; the hand-back does not", result.stdout)
        for name in ACCOUNTS:
            self.assertRegex(result.stdout, rf"\n    {name}[^\n]*: [^\n]*(credentials|Clear authentication)")
        # sd:12227: the Slack login promote names is the satellite's own too.
        self.assertNotIn("Slack", result.stdout)
        # sd:11928: a Google login the work satellite's own workspace-mcp
        # held before the promotion stays (sd:11919).
        for name in ("work Google account", "personal Google account"):
            self.assertRegex(result.stdout, rf"\n    {name}[^\n]*: [^\n]*credentials[^\n]*"
                                            r"unless this machine's own workspace-mcp")
        self.assertIsNone(self.marker_step())

    def test_a_hand_back_deletes_a_drill_folder_left_here(self):
        drill = self.fixture.home / ".local/state/sd/promote-drill/home/.local/share/sd"
        drill.mkdir(parents=True)
        (drill / "sd.db").write_text("records\n")
        (drill.parents[3] / DRILL_MARK).write_text("")
        self.handed_back()
        self.run_undo("--apply")
        self.assertFalse(drill.parents[3].exists())

    def test_a_root_outside_home_is_left(self):
        outside = self.tmp / "elsewhere/sd-backups"
        snapshot(outside / PROMOTED)
        (self.config / "cron-jobs/jobs/sd-db-backup.job").write_text(
            f'SD_DB_BACKUP_DESTINATION="{outside}"\nJOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n')
        self.handed_back()
        self.run_undo("--apply")
        self.assertTrue(outside.exists())
        self.assertFalse(self.hourly.exists())

    # Review round 6: undo deletes only what it can name as hub-role output,
    # then removes a root only when it is empty.

    def test_unrelated_files_and_near_miss_names_in_each_root_stay(self):
        for root in (self.hourly, self.nightly):
            (root / "notes.txt").write_text("mine\n")
            (root / "photos").mkdir()
            (root / "2026-10-14.7").write_text("a file, not a snapshot folder\n")
            for name in NEAR_MISSES:
                (root / name).mkdir()
        self.handed_back()
        result = self.run_undo("--apply")
        for root in (self.hourly, self.nightly):
            self.assertFalse((root / PROMOTED).exists())
            self.assertTrue((root / "notes.txt").exists(), f"undo deleted an unrelated file in {root}")
            self.assertTrue((root / "photos").is_dir())
            self.assertTrue((root / "2026-10-14.7").is_file())
            for name in NEAR_MISSES:
                self.assertTrue((root / name).is_dir(), f"undo deleted the near miss {name}")
            self.assertIn(f"kept    : {root} (not empty)", result.stdout)

    def test_the_database_folder_keeps_what_is_not_the_database(self):
        db = self.fixture.db
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).write_text("")
        db.with_name("sd.db.old").write_text("mine\n")
        (db.parent / "notes").mkdir()
        self.handed_back()
        self.run_undo("--apply")
        self.assertEqual(["sd.db.old"], self.records_here())
        self.assertTrue((db.parent / "notes").is_dir())
        self.assertTrue((db.parent / "providers.yaml").exists())

    def test_roots_with_only_sd_output_are_removed(self):
        for name in ("2026-10-14.6", "2026-10-14.10"):
            snapshot(self.hourly / name)
        (self.hourly / "2026-10-15").mkdir()  # promote's hold step: an empty folder
        (self.fixture.db.parent / "providers.yaml").unlink()
        self.handed_back()
        self.run_undo("--apply")
        self.assertFalse(self.hourly.exists())
        self.assertFalse(self.nightly.exists())
        self.assertFalse(self.fixture.db.parent.exists())

    def test_dated_folders_sd_db_backup_did_not_write_stay(self):
        """Review round 7: a dated name proves nothing; only the pack's manifest does."""
        foreign = {
            "2026-10-13": None,  # no manifest
            "2026-10-12": {"format": "other-tool", "version": 1, "run_id": "a" * 32},
            "2026-10-11": "not json",
            "2026-10-10": {"format": "sd-db-backup", "version": 1, "run_id": "not-hex"},
            "2026-10-09": {"format": "sd-db-backup", "version": "1", "run_id": "a" * 32},
            "2026-10-08": "link",  # a manifest that is a symlink to a valid one
            "2026-10-14.6.seeding": None,  # a seed promote's step 6 did not finish
        }
        real = snapshot(self.tmp / "elsewhere/2026-10-07")
        for name, manifest in foreign.items():
            folder = self.hourly / name
            folder.mkdir()
            (folder / "photo.jpg").write_text("mine\n")
            if manifest == "link":
                (folder / "backup-manifest.json").symlink_to(real / "backup-manifest.json")
            elif manifest == "not json":
                (folder / "backup-manifest.json").write_text("{\n")
            elif manifest is not None:
                (folder / "backup-manifest.json").write_text(json.dumps(manifest) + "\n")
        self.handed_back()
        result = self.run_undo("--apply")
        for name in foreign:
            with self.subTest(name=name):
                self.assertTrue((self.hourly / name / "photo.jpg").exists(), f"undo deleted {name}")
        self.assertFalse((self.hourly / PROMOTED).exists(), "the real sd snapshot stayed")
        self.assertIn(f"kept    : {self.hourly} (not empty)", result.stdout)
        self.assertIn(f"kept        : {self.hourly} holds what undo cannot name as its own", result.stdout)

    def test_a_snapshot_with_a_file_added_since_stays(self):
        """codex: the manifest is the pack's, but a file it does not list is not."""
        (self.hourly / PROMOTED / "personal.txt").write_text("mine\n")
        self.handed_back()
        self.run_undo("--apply")
        self.assertTrue((self.hourly / PROMOTED / "personal.txt").exists())
        self.assertFalse(self.nightly.exists(), "the matching snapshot stayed")

    def test_a_database_folder_that_links_out_of_home_fails_the_proof(self):
        """codex: the folder's link lies under $HOME, the database behind it does not; it stays, so the proof fails."""
        folder = self.fixture.db.parent
        elsewhere = self.tmp / "elsewhere-sd"
        folder.rename(elsewhere)
        folder.symlink_to(elsewhere)
        self.handed_back()
        result = self.run_undo("--apply", expect=1)
        self.assertIn("still here after the delete", result.stderr)
        self.assertTrue((elsewhere / "sd.db").exists())

    def test_a_root_that_is_a_link_loses_its_snapshots_and_stays(self):
        """codex: rmdir takes no link, so a linked root left empty blocked every rerun."""
        real = self.fixture.home / "real-hourly"
        self.hourly.rename(real)
        self.hourly.symlink_to(real)
        self.handed_back()
        result = self.run_undo("--apply")
        self.assertFalse((real / PROMOTED).exists())
        self.assertTrue(self.hourly.is_symlink())
        self.assertIn(f"kept    : {self.hourly} (a link)", result.stdout)

    def test_a_root_it_cannot_list_stops_the_delete_and_fails_the_proof(self):
        """codex: a glob over a folder it cannot list stays literal and names nothing."""
        self.handed_back()
        for step in ("4", "6"):
            with self.subTest(step=step):
                if step == "6":
                    # Everything else gone, as step 4 leaves it: only the root it cannot list remains.
                    subprocess.run(["rm", "-rf", str(self.nightly)], check=True)
                    for record in self.fixture.db.parent.glob("sd.db*"):
                        record.unlink()
                self.write_marker(step=step, snapshot=self.nas / "sd-backups-hourly" / HANDBACK)
                self.hourly.chmod(0o311)
                try:
                    result = self.run_undo("--apply", expect=1)
                finally:
                    self.hourly.chmod(0o755)
                self.assertIn("cannot list", result.stderr)
                self.assertTrue((self.hourly / PROMOTED).exists())

    def test_a_drill_folder_without_the_drill_marker_is_kept(self):
        drill = self.fixture.home / ".local/state/sd/promote-drill"
        (drill / "home").mkdir(parents=True)
        (drill / "notes.txt").write_text("mine\n")
        self.handed_back()
        result = self.run_undo("--apply")
        self.assertTrue((drill / "notes.txt").exists())
        self.assertIn(f"kept    : {drill} (not empty)", result.stdout)

    # Review round 5: a recursive delete proves its target first. The real
    # path (cd -P) lies under $HOME, off the NAS, and each root is one word.

    def nightly_at(self, path):
        (self.config / "cron-jobs/jobs/sd-db-backup.job").write_text(
            f'SD_DB_BACKUP_DESTINATION="{path}"\nJOB_SCHEDULE="10 2 * * *"\nJOB_COMMAND="true"\n')

    def hourly_at(self, path):
        (self.config / "cron-jobs/jobs/sd-db-backup-hourly.job").write_text(
            f'SD_DB_BACKUP_HOURLY_DESTINATION="{path}"\nJOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n')

    def test_a_root_that_climbs_out_of_home_through_dotdot_is_left(self):
        outside = self.tmp / "outside/sd-backups"
        snapshot(outside / PROMOTED)
        self.nightly_at(f"{self.fixture.home}/../outside/sd-backups")
        self.handed_back()
        self.run_undo("--apply")
        self.assertTrue((outside / PROMOTED).exists())
        self.assertFalse(self.hourly.exists())

    def test_a_root_behind_a_symlinked_ancestor_on_the_nas_is_left(self):
        (self.fixture.home / "nas-link").symlink_to(self.nas)
        self.nightly_at(self.fixture.home / "nas-link/sd-backups")
        self.handed_back()
        self.run_undo("--apply")
        self.assertTrue((self.nas / "sd-backups/2026-10-13.1").exists(), "undo deleted a NAS root")
        self.assertFalse(self.hourly.exists())

    def test_a_root_that_holds_the_nas_mount_is_left(self):
        """rm -rf crosses a mount point: a root over the NAS mount would empty the share."""
        mnt = self.fixture.home / "mnt"
        mnt.mkdir()
        (mnt / "nas").symlink_to(self.nas)
        self.nightly_at(mnt)
        self.run_undo("--apply", expect=1, OFFSITE_VERIFY_ROOT=mnt / "nas")
        self.new_hub_restores()
        result = self.run_undo("--apply", OFFSITE_VERIFY_ROOT=mnt / "nas")
        self.assertIn("holds the NAS", result.stderr, result.stdout)
        self.assertTrue((mnt / "nas").is_symlink())
        self.assertFalse(self.hourly.exists())

    def test_a_root_with_glob_characters_deletes_that_root_only(self):
        hourly = self.fixture.home / "hub-role/backups[old]"
        snapshot(hourly / PROMOTED)
        other = self.fixture.home / "hub-role/backupso"
        other.mkdir()
        self.hourly_at(hourly)
        self.handed_back()
        self.run_undo("--apply")
        self.assertFalse(hourly.exists())
        self.assertTrue(other.exists(), "the glob picked another folder")

    def test_a_root_with_spaces_in_its_name_is_deleted(self):
        hourly = self.fixture.home / "hub-role/hourly backups"
        snapshot(hourly / PROMOTED)
        (self.fixture.home / "hub-role/hourly").mkdir()
        self.hourly_at(hourly)
        self.handed_back()
        self.run_undo("--apply")
        self.assertFalse(hourly.exists())
        self.assertTrue((self.fixture.home / "hub-role/hourly").exists())

    def test_a_root_with_a_newline_in_its_name_stops_the_run_before_any_delete(self):
        """Split at the newline, the name would point at another folder; a root left out would pass the proof."""
        hourly = self.fixture.home / "hub-role/hourly\nbackups"
        snapshot(hourly / PROMOTED)
        other = self.fixture.home / "hub-role/hourly"
        other.mkdir()
        self.hourly_at(hourly)
        self.handed_back()
        result = self.run_undo("--apply", expect=1)
        self.assertIn("SD_DB_BACKUP_HOURLY_DESTINATION holds a newline", result.stderr)
        self.assertIn("fix its job file", result.stderr)
        self.assertEqual("4", self.marker_step())
        self.assertTrue(other.exists(), "the split name deleted another folder")
        self.assertTrue(hourly.exists())
        self.assertTrue(self.nightly.exists())

    def test_a_root_ending_in_a_newline_stops_the_run_before_any_delete(self):
        """$() strips a trailing newline, so the check saw `hourly` and
        the run would delete that other folder: both readers."""
        for name, at in (("SD_DB_BACKUP_HOURLY_DESTINATION", self.hourly_at),
                         ("SD_DB_BACKUP_DESTINATION", self.nightly_at)):
            with self.subTest(name=name):
                self.setUp()
                root = self.fixture.home / f"hub-role/{name}\n"
                snapshot(root / PROMOTED)
                other = self.fixture.home / f"hub-role/{name}"
                snapshot(other / PROMOTED)
                at(root)
                self.handed_back()
                result = self.run_undo("--apply", expect=1)
                self.assertIn(f"{name} holds a newline", result.stderr)
                self.assertTrue(other.exists(), "the stripped newline deleted another folder")
                self.assertTrue(root.exists())

    def test_a_job_that_exits_before_its_root_stops_the_run_before_any_delete(self):
        """An `exit 0` before the root reads as a job with no root, so the
        undo would leave that root out of its proof: both readers."""
        for name, job in (("SD_DB_BACKUP_HOURLY_DESTINATION", "sd-db-backup-hourly"),
                          ("SD_DB_BACKUP_DESTINATION", "sd-db-backup")):
            with self.subTest(name=name):
                self.setUp()
                root = self.fixture.home / f"hub-role/{job}"
                snapshot(root / PROMOTED)
                (self.config / f"cron-jobs/jobs/{job}.job").write_text(
                    f'JOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\nexit 0\n{name}="{root}"\n')
                self.handed_back()
                result = self.run_undo("--apply", expect=1)
                self.assertIn(f"{name} is not known", result.stderr)
                self.assertTrue(root.exists())

    def test_a_job_that_resets_its_arguments_still_names_its_root(self):
        """Review of 271a5a2b: the reader took the variable name from $2
        after sourcing the job, so a `set --` in the job made it read
        `$` and the undo left a valid root out: both readers."""
        for name, job in (("SD_DB_BACKUP_HOURLY_DESTINATION", "sd-db-backup-hourly"),
                          ("SD_DB_BACKUP_DESTINATION", "sd-db-backup")):
            with self.subTest(name=name):
                self.setUp()
                root = self.fixture.home / f"hub-role/{job}"
                snapshot(root / PROMOTED)
                (self.config / f"cron-jobs/jobs/{job}.job").write_text(
                    f'{name}="{root}"\nset -- a b\nJOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n')
                self.handed_back()
                result = self.run_undo("--apply")
                self.assertFalse(root.exists(), result.stderr)

    def test_a_root_that_leads_to_a_folder_ending_in_a_newline_is_left(self):
        """codex: $() strips a trailing newline from pwd -P, which then names another folder."""
        real = self.fixture.home / "records\n"
        snapshot(real / PROMOTED)
        other = self.fixture.home / "records"
        other.mkdir()
        (self.fixture.home / "alias").symlink_to(real)
        self.hourly_at(f"{self.fixture.home}/alias/")
        self.handed_back()
        result = self.run_undo("--apply")
        self.assertIn("its real path holds a newline", result.stderr)
        self.assertTrue(other.exists(), "the stripped newline deleted another folder")
        self.assertTrue((real / PROMOTED).exists())

    def test_a_database_folder_behind_a_symlinked_ancestor_is_not_deleted(self):
        share = self.fixture.home / ".local/share"
        elsewhere = self.tmp / "elsewhere-share"
        share.rename(elsewhere)
        share.symlink_to(elsewhere)
        self.handed_back()
        result = self.run_undo("--apply", expect=1)
        self.assertIn("still here after the delete", result.stderr)
        self.assertTrue((elsewhere / "sd/sd.db").exists())

    def test_a_root_it_cannot_resolve_stops_the_run(self):
        """A failed probe is no answer: the run stops at step 4; it does not count the root gone.
        codex: the folder it cannot enter sits two levels up, so the parent's own test fails too."""
        locked = self.fixture.home / "locked"
        snapshot(locked / "sub/hourly" / PROMOTED)
        self.hourly_at(locked / "sub/hourly")
        self.handed_back()
        locked.chmod(0o000)
        try:
            result = self.run_undo("--apply", expect=1)
        finally:
            locked.chmod(0o755)
        self.assertEqual("4", self.marker_step())
        self.assertTrue((locked / "sub/hourly" / PROMOTED).exists())
        self.assertIn(f"could not tell where {locked}/sub/hourly lies", result.stderr)

    # Row undo 1: the role stopped, the hand-back snapshot written.

    def test_a_snapshot_that_fails_starts_the_role_again_and_deletes_nothing(self):
        result = self.run_undo("--apply", expect=1, STUB_BACKUP_RC="1")
        self.assertIn("the hand-back snapshot failed", result.stderr)
        self.assertIn(f"{PREFIX}.sd-serve", self.installed(), "the role did not start again")
        self.assertIn(f"{PREFIX}.cron.sd-db-backup-hourly", self.installed())
        self.assertTrue(self.fixture.db.exists())
        self.assertFalse(self.hub_json.exists())
        self.assertIsNone(self.marker_step())

    def test_a_job_launchd_still_runs_takes_no_snapshot_and_the_role_starts_again(self):
        """Round 4: a bootout launchd refuses leaves the job running. Since
        sd:14591 cron-jobs.sh uninstall fails then, and keeps the plist."""
        label = f"{PREFIX}.cron.sd-db-backup-hourly"
        result = self.run_undo("--apply", expect=1, STUB_BOOTOUT_FAIL=label)
        self.assertIn("the sd-db-backup-hourly job did not stop (a run holds it, or launchd "
                      "kept it); rerun once it stops", result.stderr)
        self.assertEqual([], self.calls("backup --destination"))
        for role in (f"{PREFIX}.sd-serve", f"{PREFIX}.cron.sd-db-backup"):
            self.assertIn(role, self.still_loaded(), "the role did not start again")
        self.assertIsNone(self.marker_step())

    def test_a_role_label_the_satellite_profile_lists_stops_too(self):
        """Every role label is hub-only: one a satellite profile lists still writes after the snapshot."""
        label = f"{PREFIX}.sd-serve"
        with open(self.config / "machine-setup/profiles/work.agent", "a") as f:
            f.write(f"{label}\n")
        self.run_undo("--apply", expect=1)
        self.assertEqual("3", self.marker_step())
        backup = next(i for i, line in enumerate(self.log.read_text().splitlines()) if "backup --destination" in line)
        stopped = [i for i, line in enumerate(self.log.read_text().splitlines()) if "bootout gui/" in line and line.endswith(label)]
        self.assertTrue(stopped and stopped[0] < backup, "the listed role label was not stopped before the snapshot")

    def test_the_old_shadow_sync_name_stops_before_the_snapshot(self):
        """Review of sd:13815: a role job under its old name, installed
        before the rename, wrote after the hand-back snapshot."""
        old = f"{PREFIX}.cron.shadow-sync-nightly"
        (self.fixture.home / f"Library/LaunchAgents/{old}.plist").write_text("<plist/>\n")
        with open(self.loaded, "a") as f:
            f.write(f"{old}\n")
        self.run_undo("--apply", expect=1)
        self.assertEqual("3", self.marker_step())
        self.assertNotIn(old, self.still_loaded())
        self.assertNotIn(old, self.installed())
        lines = self.log.read_text().splitlines()
        backup = next(i for i, line in enumerate(lines) if "backup --destination" in line)
        stopped = [i for i, line in enumerate(lines) if "bootout gui/" in line and line.endswith(old)]
        self.assertTrue(stopped and stopped[0] < backup, "the old name was not stopped before the snapshot")

    def test_the_old_shadow_sync_name_launchd_still_runs_takes_no_snapshot(self):
        old = f"{PREFIX}.cron.shadow-sync-nightly"
        (self.fixture.home / f"Library/LaunchAgents/{old}.plist").write_text("<plist/>\n")
        with open(self.loaded, "a") as f:
            f.write(f"{old}\n")
        result = self.run_undo("--apply", expect=1, STUB_BOOTOUT_FAIL=old)
        self.assertIn("the shadow-sync-nightly job did not stop (a run holds it, or launchd "
                      "kept it); rerun once it stops", result.stderr)
        self.assertEqual([], self.calls("backup --destination"))

    def test_a_role_that_does_not_start_again_is_named(self):
        """The restart's stages log a failed bootstrap and exit 0; launchd says it."""
        label = f"{PREFIX}.cron.sd-db-backup-hourly"
        result = self.run_undo("--apply", expect=1, STUB_BACKUP_RC="1", STUB_BOOTSTRAP_FAIL=label)
        self.assertIn(f"promote --undo: {label} did not start again", result.stderr)
        self.assertNotIn(f"{PREFIX}.sd-serve did not start again", result.stderr)

    def test_a_loaded_agent_with_no_plist_is_stopped_before_the_snapshot(self):
        """A plist gone by hand does not stop its label."""
        label = f"{PREFIX}.sd-serve"
        (self.fixture.home / f"Library/LaunchAgents/{label}.plist").unlink()
        self.run_undo("--apply", expect=1)
        self.assertNotIn(label, self.still_loaded())
        self.assertEqual("3", self.marker_step())
        self.assertEqual(1, len(self.calls("backup --destination")))

    def test_a_launchd_that_does_not_answer_takes_no_snapshot(self):
        result = self.run_undo("--apply", expect=1, STUB_PRINT_RC="1")
        self.assertIn("could not ask launchd whether", result.stderr)
        self.assertEqual([], self.calls("backup --destination"))
        self.assertIsNone(self.marker_step())

    def test_killed_after_the_stop_a_rerun_writes_the_snapshot(self):
        """Between the stop and the snapshot: the marker names step 1 and the role is gone."""
        self.write_marker(step=1)
        self.role_stopped()
        self.run_undo("--apply", expect=1)
        self.assertEqual("3", self.marker_step())
        self.assertEqual(1, len(self.calls("backup --destination")))
        self.assertTrue(self.hub_json.exists())

    def test_killed_before_hub_json_went_back_a_rerun_writes_a_new_snapshot(self):
        """Past the snapshot with hub.json still aside, sd writes here still land: the old snapshot misses them."""
        old = self.nas / "sd-backups-hourly" / "2026-10-13.1"
        old.mkdir()
        (old / "backup-manifest.json").write_text('{"run_id": "run-older"}\n')
        for step in ("2", "3"):
            with self.subTest(step=step):
                self.write_marker(step=step, snapshot=old)
                self.role_stopped()
                self.run_undo("--apply", expect=1)
                self.assertEqual(1, len(self.calls("backup --destination")))
                self.assertIn(f"snapshot={self.nas}/sd-backups-hourly/{HANDBACK}", self.marker.read_text())
                self.assertTrue(self.hub_json.exists())
                self.assertTrue(self.fixture.db.exists())
                self.hub_json.rename(self.aside)
                self.log.write_text("")

    def test_killed_after_hub_json_went_back_in_step_1_a_rerun_keeps_the_snapshot(self):
        snapshot = self.nas / "sd-backups-hourly" / HANDBACK
        snapshot.mkdir()
        (snapshot / "backup-manifest.json").write_text('{"run_id": "run-handback"}\n')
        self.write_marker(step=1, snapshot=snapshot)
        self.role_stopped()
        self.aside.rename(self.hub_json)
        self.run_undo("--apply", expect=1)
        self.assertEqual([], self.calls("backup --destination"))
        self.assertEqual("3", self.marker_step())

    # Step 2: hub.json back, the tailnet name given up.

    def test_killed_after_hub_json_went_back_a_rerun_gives_up_the_name(self):
        snapshot = self.nas / "sd-backups-hourly" / HANDBACK
        snapshot.mkdir()
        (snapshot / "backup-manifest.json").write_text('{"run_id": "run-handback"}\n')
        self.write_marker(step=2, snapshot=snapshot)
        self.role_stopped()
        self.aside.rename(self.hub_json)
        self.new_hub_restores()
        self.run_undo("--apply")
        self.assertEqual(["tailscale set --hostname="], self.calls("tailscale set"))
        self.assertEqual([], self.records_here())

    # Row undo 3: nothing deleted until the new hub serves the snapshot.

    def test_a_new_hub_that_does_not_answer_deletes_nothing(self):
        self.run_undo("--apply", expect=1)
        result = self.run_undo("--apply", expect=1)
        self.assertIn("does not answer a session", result.stderr)
        self.assertEqual("3", self.marker_step())
        self.assertTrue(self.fixture.db.exists())
        self.assertTrue(self.hourly.exists())

    def test_a_new_hub_that_restored_another_snapshot_deletes_nothing(self):
        self.run_undo("--apply", expect=1)
        self.new_hub_restores(restored="2026-10-14.4")
        result = self.run_undo("--apply", expect=1)
        self.assertIn(f"last restored 2026-10-14.4, not the hand-back snapshot {HANDBACK}", result.stderr)
        self.assertTrue(self.fixture.db.exists())

    def test_a_new_hub_that_restored_nothing_deletes_nothing(self):
        self.run_undo("--apply", expect=1)
        initialise(self.new_hub)
        result = self.run_undo("--apply", expect=1)
        self.assertIn(f"last restored nothing, not the hand-back snapshot {HANDBACK}", result.stderr)
        self.assertTrue(self.fixture.db.exists())

    def test_a_new_hub_without_the_hand_back_checkpoint_deletes_nothing(self):
        """A snapshot of the same name from another root carries another checkpoint."""
        self.run_undo("--apply", expect=1)
        self.new_hub_restores(checkpoint="run-other")
        result = self.run_undo("--apply", expect=1)
        self.assertIn("holds no checkpoint run-handback", result.stderr)
        self.assertTrue(self.fixture.db.exists())

    def test_a_session_that_reaches_this_machine_deletes_nothing(self):
        """This machine's own database names its own promotion, not the hand-back."""
        self.run_undo("--apply", expect=1)
        result = self.run_undo("--apply", expect=1, STUB_REMOTE_DB=self.fixture.db)
        self.assertIn(f"last restored {PROMOTED}", result.stderr)
        self.assertTrue(self.fixture.db.exists())

    def test_a_machine_that_still_holds_the_name_deletes_nothing(self):
        self.handed_back()
        result = self.run_undo("--apply", expect=1, STUB_TAILNET_NAME=HUB)
        self.assertIn("the fence here reads holder, not elsewhere", result.stderr)
        self.assertTrue(self.fixture.db.exists())

    # Row undo 4: records deleted.

    def test_killed_mid_delete_a_rerun_deletes_the_rest(self):
        self.handed_back()
        self.write_marker(step=4, snapshot=self.nas / "sd-backups-hourly" / HANDBACK)
        subprocess.run(["rm", "-rf", str(self.hourly)], check=True)
        self.run_undo("--apply")
        self.assertEqual([], self.records_here())
        self.assertFalse(self.nightly.exists())
        self.assertIsNone(self.marker_step())

    # Row undo 5: hub.json back, the satellite stage.

    def test_a_satellite_stage_that_fails_stops_at_step_5_and_status_names_it(self):
        self.handed_back()
        result = self.run_undo("--apply", expect=1, STUB_SATELLITE_LINE="  DIFFERS sd_db build: satellite 1, hub 2")
        self.assertIn("the satellite stage did not prove this machine a satellite", result.stderr)
        self.assertEqual("5", self.marker_step())
        self.assertEqual([], self.records_here())
        out = self.run_promote().stdout
        self.assertIn("NOT-READY promote --undo stopped before its end", out)
        self.assertIn("names step 5", out)
        self.run_undo("--apply")
        self.assertIsNone(self.marker_step())


    # Stalled shares (sd:4816): each probe ends within its bound in an
    # unattended run, and a timeout refuses: nothing is deleted on no answer.

    def run_stalled_undo(self, *args, expect=1, **extra):
        env = {"SD_DB_PYTHON": self.python, "STUB_REMOTE_DB": self.new_hub,
               "STUB_TAILNET_NAME": "work-satellite.tailnet.example.test", **extra}
        return run_stalled(self, "--undo", *args, expect=expect, **env)

    def test_a_stalled_nas_root_refuses_before_step_1(self):
        stall_steps(self)
        nas = self.nas / "sd-backups-hourly"
        result = self.run_stalled_undo("--apply", STUB_STALL_TEST=str(nas))
        self.assertIn(f"the NAS hourly root {nas} did not answer (exit 124)", result.stderr)
        self.assertNotIn("is not there", result.stderr)
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.calls("backup --destination"))
        self.assertTrue(self.fixture.db.exists())

    def test_a_stalled_manifest_starts_the_role_again(self):
        stall_steps(self)
        snapshot = self.nas / "sd-backups-hourly" / HANDBACK
        result = self.run_stalled_undo("--apply", STUB_STALL_TEST=str(snapshot))
        self.assertIn(f"manifest did not answer (exit 124): {snapshot}", result.stderr)
        self.assertIn("the hub role starts again, nothing was deleted", result.stderr)
        self.assertFalse(self.hub_json.exists(), "hub.json went back without a hand-back snapshot")
        self.assertIsNone(self.marker_step())
        self.assertTrue(self.fixture.db.exists())

    def test_stalled_hand_back_checks_delete_nothing(self):
        self.handed_back()
        stall_steps(self)
        hang = write_stub(self.fixture.stubs, "hang-python",
                          fixture_config.STALL + f'case "$*" in *"hand-back point"*) stall ;; esac\n'
                          f'exec "{self.python}" "$@"\n')
        result = self.run_stalled_undo("--apply", SD_DB_PYTHON=hang)
        self.assertIn("the hand-back checks did not answer in time; nothing deleted", result.stderr)
        self.assertEqual("3", self.marker_step())
        self.assertNotEqual([], self.records_here())
        self.assertTrue((self.hourly / PROMOTED).exists())

    def test_a_stalled_delete_target_deletes_nothing(self):
        self.handed_back()
        stall_steps(self)
        result = self.run_stalled_undo("--apply", STUB_STALL_SH=str(self.hourly / PROMOTED))
        self.assertIn("where it lies was not read in time (exit 124)", result.stderr)
        self.assertEqual("4", self.marker_step())
        self.assertTrue((self.hourly / PROMOTED).exists())

    def test_a_backup_root_that_does_not_list_deletes_nothing(self):
        """A root that stalls is no listing, not an empty root. rm_target
        reads the root first, so the stub stalls the listing by its text."""
        self.handed_back()
        stall_steps(self)
        result = self.run_stalled_undo("--apply", STUB_STALL_SH='for e in "$1"/*')
        self.assertIn(f"{self.hourly}: cannot list it (exit 124)", result.stderr)
        self.assertIn(f"could not list {self.hourly}; rerun", result.stderr)
        self.assertEqual("4", self.marker_step())
        self.assertTrue((self.hourly / PROMOTED).exists())

    def test_a_snapshot_proof_that_does_not_end_keeps_the_folder(self):
        """A proof past its bound is unreadable, and unreadable is kept."""
        self.handed_back()
        stall_steps(self)
        result = self.run_stalled_undo("--apply", expect=0, STUB_STALL_PY=str(self.hourly / PROMOTED))
        self.assertTrue((self.hourly / PROMOTED).exists(), result.stdout + result.stderr)

