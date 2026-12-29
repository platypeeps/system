"""`machine-setup.sh promote` and the hub role as a state (hub failover slice 4, sd:4012).

docs/work/archive/2026-10/2026-10-10-hub-failover/design.md, "The verb and its steps" and its
failure table. Every case runs the script against a fixture home with stubs:
`sd db` (fence and restore --newest), `sd`, `tailscale`, `launchctl` and the
step-9 session never reach this Mac, its Tailscale node or a hub. Each step's
case stops the run there and checks the next run finishes it or undoes it.
"""

import datetime
import json
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import unittest

from tests import fixture_config
from tests.test_backbone import PACK, ROUTE_PRESENT, SCRIPT, Fixture, write_stub

PREFIX = fixture_config.LABEL_PREFIX
HUB = "hub.example.test"


def utc_today():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
ROLE_AGENTS = [f"{PREFIX}.sd-dashboard", f"{PREFIX}.sd-serve"]
ROLE_JOBS = ["sd-db-backup", "sd-db-backup-hourly", "offsite-verify", "shadow-sync-hourly",
             "runner-backup-nightly", "night-build", "build-dispatch", "needs-sweep-nightly", "skill-intake-weekly"]
# The role jobs the cron stage installs here. The fixtures' step copies
# keep their own calendars (50 * * * *), so the stage holds
# runner-backup-nightly and its steps run on those calendars (sd:13704).
INSTALLED_ROLE_JOBS = [j for j in ROLE_JOBS if j != "runner-backup-nightly"]
# The logins the role needs and no machine copies (sd:5986, #31094): promote
# lists each login, the hand-back each sign-out.
# The Google logins are listed again (sd:11928): the promoted hub serves
# mail and Drive with them.
# Slack is not one (sd:12227): the work satellite keeps its own Slack login,
# so promote asks for none and the hand-back clears none.
ACCOUNTS = ("work Google account", "personal Google account", "Notion")
# The one Slack line promote and the drill keep: a promoted hub takes the
# Slack followups of a satellite with no plugin login (sd:12227).
SLACK_LOGIN = "\n    Slack: log in to the Slack plugin MCP (needed for satellites without one)\n"
# The jobs the repository's own common.cron names: the cron stage installs them
# on every machine, whoever holds the hub role (sd:8607). Read them from that
# file, so a job added there needs no edit here.
FLEET_LABELS = {
    f"{PREFIX}.cron." + line.split("#", 1)[0].strip()
    for line in (SCRIPT.parent / "examples/profiles/common.cron").read_text().splitlines()
    if line.split("#", 1)[0].strip()
}


def role_plists(folder):
    """The labels installed under folder, less the fleet-wide cron jobs.

    These cases weigh what the hub role installs, so a fleet job the cron
    stage puts in beside it is no answer about the role.
    """
    if not folder.exists():
        return []
    return sorted(p.stem for p in folder.glob("*.plist") if p.stem not in FLEET_LABELS)

# The pack's bin/sd, `sd db` only: `fence` prints the state in $STUB_FENCE (a file, so
# `tailscale set` can move it), `restore --newest` installs a database named
# after the first root's newest folder, or fails with STUB_RESTORE_RC, or
# never answers with STUB_RESTORE_HANG.
SD_DB_STUB = fixture_config.STALL + r'''
[ "$1" = db ] || exit 2
shift
echo "$*" >> "$STUB_LOG"
case "$1" in
  fence)
    # STUB_FENCE_FAIL_FROM: from that call on, the probe fails with no answer.
    n=$(( $(cat "$STUB_LOG.fences" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_LOG.fences"
    if [ -n "$STUB_FENCE_FAIL_FROM" ] && [ "$n" -ge "$STUB_FENCE_FAIL_FROM" ]; then exit 3; fi
    state=$(cat "$STUB_FENCE")
    echo "sd-db: fence: $state: fixture"
    [ -z "$STUB_FENCE_RC" ] || exit "$STUB_FENCE_RC"
    case "$state" in holder|off) exit 0 ;; esac
    exit 1 ;;
  restore)
    [ -z "$STUB_RESTORE_HANG" ] || stall
    if [ -n "$STUB_RESTORE_RC" ]; then echo "sd-db: refused: fixture" >&2; exit "$STUB_RESTORE_RC"; fi
    # As the pack reports a root it cannot list, and goes on with the others.
    for r in "$@"; do case $r in restore|--newest) ;; *) [ -d "$r" ] || echo "sd-db: refused $r: [Errno 2] No such file or directory" ;; esac; done
    newest=$(ls "$3" | sort | tail -1)
    mkdir -p "$HOME/.local/share/sd"
    # The row `restore` writes, which step 9 compares through the session; the pack builds the file.
    "$STUB_REAL_PYTHON" -I -c 'import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from sd_db import database, writes
from sd_db.migrate import initialise
path = Path(sys.argv[2])
if not path.exists():
    initialise(path)
c = database.open_local(path, write=True, create=False)
writes.record_state(c, "restore", key=sys.argv[3], body={"restored_at": "fixture"})
c.commit()
c.close()' "$STUB_PYTHONPATH" "$HOME/.local/share/sd/sd.db" "$newest"
    echo "sd-db: restored $3/$newest (checkpoint 2026-10-14T08:50:00+00:00) to $HOME/.local/share/sd"
    echo "sd-db: released 1 lease(s) abandoned at promotion: run-7"
    exit 0 ;;
  repo)
    # STUB_REPO_DEAD: the registry read goes to a hub that is gone.
    if [ -n "$STUB_REPO_DEAD" ]; then echo "sd-db: hub unavailable: connection refused" >&2; exit 1; fi
    printf '%s' "$STUB_REPOS"; exit 0 ;;
  # The drill's loopback server: the pack's own.
  serve) shift; exec "$STUB_REAL_PYTHON" -I -c 'import sys
sys.path.insert(0, sys.argv[1])
from sd_db import serve
sys.exit(serve.main(sys.argv[2:]))' "$STUB_PYTHONPATH" "$@" ;;
  backup)
    if [ -n "$STUB_BACKUP_RC" ]; then echo "sd-db backup: fixture failure" >&2; exit "$STUB_BACKUP_RC"; fi
    name=${STUB_BACKUP_NAME:-2026-10-14.6}
    mkdir -p "$3/$name"
    echo '{"run_id": "run-handback"}' > "$3/$name/backup-manifest.json"
    echo "sd-db backup: $3/$name — 3 row(s) across 1 table(s), restored and compared; fixture; row prune skipped (--no-row-prune)"
    exit 0 ;;
esac
exit 2
'''

# tailscale: `status --json` lists $STUB_PEER as a peer when set; `set
# --hostname=` logs and makes the fence read holder; `serve status` as the
# backbone's stub, or fails with STUB_SERVE_RC.
TAILSCALE_STUB = r'''
echo "tailscale $*" >> "$STUB_LOG"
case "$1 $2" in
  "serve status") [ -z "${STUB_SERVE_RC:-}" ] || exit "$STUB_SERVE_RC"; cat "$STUB_SERVE_STATUS"; exit 0 ;;
  "status --json")
    if [ -n "$STUB_PEER" ]; then
      printf '{"Peer": {"k": {"HostName": "%s", "DNSName": "%s.tailnet.example.test."}}}\n' "$STUB_PEER" "$STUB_PEER"
    else
      echo '{"Peer": {}}'
    fi
    exit 0 ;;
esac
case "$1" in set) echo holder > "$STUB_FENCE" ;; esac
exit 0
'''

# sd: the satellite's own `config get sd.hub_name` and the drain's gate read.
SD_STUB = r'''
case "$*" in
  "config get sd.hub_name") [ -n "$STUB_HUB_NAME" ] || exit 1; echo "$STUB_HUB_NAME" ;;
  "config get sd.lane_root")
    # STUB_SD_DEAD: sd reaches the dead hub, as a satellite's sd may.
    if [ -n "$STUB_SD_DEAD" ]; then echo "sd: hub unavailable: connection refused" >&2; exit 1; fi
    echo "sd.lane_root is not set" >&2; exit 1 ;;
  "gate status --json")
    # STUB_GATE_COUNT: a gate from before holds a slot for the first two reads.
    n=$(cat "$STUB_GATE_COUNT" 2>/dev/null || echo 2); echo $((n + 1)) > "${STUB_GATE_COUNT:-/dev/null}"
    # STUB_GATE_QUEUED, a pid: it waits at the first read, then is listed
    # nowhere, as between its ticket and its holder record.
    if [ -n "$STUB_GATE_QUEUED" ] && [ "$n" = 0 ]; then echo "{\"holders\": [], \"waiters\": [{\"place\": 1, \"pid\": $STUB_GATE_QUEUED}]}"
    elif [ -n "$STUB_GATE_QUEUED" ]; then echo '{"holders": [], "waiters": []}'
    elif [ "$n" -lt 2 ]; then echo '{"holders": [{"slot": 1, "pid": 7, "since": "t0"}], "waiters": []}'
    else echo '{"holders": [], "waiters": []}'; fi ;;
  *) exit 2 ;;
esac
'''

# The step-9 session: the pack's interpreter, asked to connect. Asked for the
# satellite check, it prints STUB_SATELLITE_LINE, the proof line by default.
SATELLITE_CASE = """case "$5" in sd_db.satellite)
  line=${STUB_SATELLITE_LINE-ok}
  [ "$line" != ok ] || line="  ok      sd_db fixture build 1 matches the hub's"
  echo "$line"; exit 0 ;;
  # hub-ready's backup age line: the pinned pack's own checkpoint reader.
  backup-age) exec "$STUB_REAL_PYTHON" "$@" ;;
esac
"""
PROVE_STUB = SATELLITE_CASE + 'shift 3\necho "prove $*" >> "$STUB_LOG"\nexit "${STUB_PROVE_RC:-0}"\n'

# git: the hub-pin tag and the two checkouts' heads; anything else is the real git.
GIT_STUB = r'''
case "$*" in
  *"rev-parse -q --verify refs/tags/hub-pin^{commit}") [ -n "$STUB_PIN" ] || exit 1; echo "$STUB_PIN" ;;
  *"tag -l --format=%(contents) hub-pin") printf 'hub-pin\n\npack=%s\n' "$STUB_PIN_PACK" ;;
  "-C $SD_PACK_ROOT rev-parse HEAD") echo "$STUB_PACK_HEAD" ;;
  *"rev-parse HEAD") echo "$STUB_SYSTEM_HEAD" ;;
  *) exec "$STUB_REAL_GIT" "$@" ;;
esac
'''

# gh: `api graphql` prints STUB_GH_JSON and logs the query.
GH_STUB = 'echo "gh $*" >> "$STUB_LOG"\nprintf "%s" "$STUB_GH_JSON"\n[ -n "$STUB_GH_JSON" ] || exit 1\n'

# launchd: a bootstrap loads its label, a bootout unloads it, and print finds
# a loaded label (113, launchd's "no such service", otherwise). STUB_BOOTSTRAP_FAIL
# names one label whose bootstrap fails after its plist is written;
# STUB_BOOTOUT_FAIL one that stays loaded.
LAUNCHCTL_STUB = r'''echo "launchctl $*" >> "$STUB_LOG"
loaded="$STUB_LOG.loaded"
case "$1" in
  print) [ -z "${STUB_PRINT_RC:-}" ] || exit "$STUB_PRINT_RC"
         grep -qxF "${2##*/}" "$loaded" 2>/dev/null || exit 113
         echo "	stdout path = /nonexistent/launchd.log" ;;
  bootstrap) label=$(basename "$3" .plist)
             [ "$label" != "${STUB_BOOTSTRAP_FAIL:-}" ] || exit 5
             [ "${STUB_BOOTSTRAP_RC:-0}" = 0 ] || exit "$STUB_BOOTSTRAP_RC"
             echo "$label" >> "$loaded" ;;
  bootout) label=${2##*/}; [ -z "${3:-}" ] || label=$(basename "$3" .plist)
           [ "$label" != "${STUB_BOOTOUT_FAIL:-}" ] || exit 5
           [ ! -f "$loaded" ] || { grep -vxF "$label" "$loaded" > "$loaded.new" || :; mv "$loaded.new" "$loaded"; } ;;
esac
exit 0
'''


def link_sd_lib(pack):
    """The pack's settings reader, which the drain imports; a link, never
    written. Since pack sd:11310 it sits in lib/sd_pack, which the
    fixture's lib/ link already holds; before, in bin/."""
    if (PACK / "bin/sd_lib.py").is_file():
        (pack / "bin/sd_lib.py").symlink_to(PACK / "bin/sd_lib.py")


def private_lib(pack):
    """Swap the fixture's lib/ link for a folder of links to the pinned
    pack's lib/ entries, less sd_pack, so a test that moves sd_lib never
    writes into the pinned copy. Returns the sd_lib the pack had."""
    source = next(PACK / rel for rel in ("lib/sd_pack/sd_lib.py", "bin/sd_lib.py") if (PACK / rel).is_file())
    (pack / "bin/sd_lib.py").unlink(missing_ok=True)
    (pack / "lib").unlink()
    (pack / "lib").mkdir()
    for child in (PACK / "lib").iterdir():
        if child.name != "sd_pack":
            (pack / "lib" / child.name).symlink_to(child)
    return source


def link_sd_pack(pack, source):
    """Give the fixture a lib/sd_pack of links to every entry beside
    source, so an sd_lib that imports a sibling module still loads
    (sd:13870). Links, not one folder link: the drain's import writes
    __pycache__ here, never into the pinned copy."""
    (pack / "lib/sd_pack").mkdir()
    for child in source.parent.iterdir():
        if child.name != "__pycache__":
            (pack / "lib/sd_pack" / child.name).symlink_to(child)


class PromoteCase(unittest.TestCase):
    """A satellite of a dead hub, ready to be promoted; no tests of its own."""

    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.destroy)
        f = self.fixture
        self.tmp = pathlib.Path(f.tmp.name)
        (f.state / "profile").write_text("work\n")
        self.config = fixture_config.copy_config(self.tmp)
        self.log = self.tmp / "stub.log"
        self.fence = self.tmp / "fence"
        self.fence.write_text("elsewhere\n")
        write_stub(f.stubs, "tailscale", TAILSCALE_STUB)
        write_stub(f.stubs, "sd", SD_STUB)
        write_stub(f.stubs, "launchctl", LAUNCHCTL_STUB)
        self.prove = write_stub(f.stubs, "prove-python", PROVE_STUB)
        write_stub(f.stubs, "git", GIT_STUB)
        write_stub(f.stubs, "hostname", "#!/bin/sh\necho Satellite-One\n")
        write_stub(f.stubs, "gh", GH_STUB)
        write_stub(f.stubs, "notify", "exit 0\n")
        write_stub(f.stubs, "jev", "exit 0\n")
        fixture_config.seal(self, f.stubs)
        (f.pack / "bin").mkdir()
        link_sd_lib(f.pack)
        write_stub(f.pack / "bin", "sd", SD_DB_STUB)
        # The NAS: two roots, each with dated snapshot folders.
        self.nas = self.tmp / "nas"
        for folder, names in (("sd-backups-hourly", ("2026-10-14.4", "2026-10-14.5")),
                              ("sd-backups", ("2026-10-13.1",))):
            for name in names:
                (self.nas / folder / name).mkdir(parents=True)
                (self.nas / folder / name / "backup-manifest.json").write_text("{}\n")
        # This satellite's own hub-role job files; the hourly one names a local root.
        # Named as the job example's default local root, not as the NAS's hourly root.
        self.hourly = self.tmp / "local-backups" / "sd-backups"
        self.hourly.parent.mkdir()
        jobs = self.config / "cron-jobs" / "jobs"
        jobs.mkdir(parents=True)
        for job in ROLE_JOBS + ["mirror-sync-nightly"]:
            body = 'JOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n'
            if job == "sd-db-backup-hourly":
                body = f'SD_DB_BACKUP_HOURLY_DESTINATION="{self.hourly}"\n' + body
            (jobs / f"{job}.job").write_text(body)
        self.hub_json = f.home / ".config/sd/hub.json"
        self.hub_json.parent.mkdir(parents=True)
        self.port = self.closed_port()
        self.hub_json.write_text(json.dumps({"hub": HUB, "port": self.port}) + "\n")
        self.marker = f.home / ".local/state/sd/promote-intent"
        self.lanes = self.tmp / "lanes"
        self.lanes.mkdir()
        (self.config / "notify").mkdir(exist_ok=True)
        (self.config / "notify/.env").write_text("NOTIFY_EMAIL_TO=ops@example.test\nEMAIL_FROM=ops@example.test\n")
        # The satellite stage's Jev step finds its shadow file, and the
        # kill switch a profile without `.optional` leaves off (sd:11294).
        (f.home / ".config/jev").mkdir(parents=True)
        (f.home / ".config/jev/shadow").write_text("on\n")
        (f.home / ".config/jev/enabled").write_text("off\n")
        # A weekly gate pass from an hour ago; the job's stamp is not there.
        self.gate_record = f.home / ".local/state/machine-setup/doctor-gate-last"
        self.gate_stamp = self.tmp / "logs" / ".doctor-gate-nightly.stamp"
        self.write_gate_record("pass", datetime.timedelta(hours=1))

    def write_gate_record(self, verdict, ago, system_exit=0, pack_exit=0):
        """The record `doctor gate` writes after a decisive run that ended `ago` before now."""
        ended = (datetime.datetime.now(datetime.timezone.utc) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.gate_record.parent.mkdir(parents=True, exist_ok=True)
        self.gate_record.write_text(f"verdict={verdict}\nended={ended}\nsystem={'c' * 40}\nsystem_exit={system_exit}\n"
                                    f"pack={'d' * 40}\npack_exit={pack_exit}\n")
        return ended

    @staticmethod
    def closed_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def promote_env(self, **extra):
        return {**fixture_config.env(self.config), "STUB_LOG": self.log, "STUB_FENCE": self.fence,
                "OFFSITE_VERIFY_ROOT": self.nas, "SD_DB_PYTHON": self.prove,
                "XDG_STATE_HOME": self.fixture.home / ".local/state", "SD_LANE_ROOT": self.lanes,
                "PROMOTE_PROBE_SECONDS": "1", "STUB_HUB_NAME": HUB, "STUB_REAL_GIT": shutil.which("git"),
                "STUB_PIN": "a" * 40, "STUB_SYSTEM_HEAD": "a" * 40, "STUB_PIN_PACK": "b" * 40,
                "STUB_PACK_HEAD": "b" * 40, "DOCTOR_GATE_STAMP": self.gate_stamp, **extra}

    def run_promote(self, *args, expect=0, **extra):
        result = self.fixture.run("promote", *args, **self.promote_env(**extra))
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return result

    def marker_step(self):
        if not self.marker.exists():
            return None
        return dict(line.split("=", 1) for line in self.marker.read_text().splitlines())["step"]

    def calls(self, word):
        return [line for line in self.log.read_text().splitlines() if word in line] if self.log.exists() else []

    def installed(self):
        return role_plists(self.fixture.home / "Library/LaunchAgents")

    def moved(self):
        return sorted(self.hub_json.parent.glob("hub.json.promoted-*"))



class Promote(PromoteCase):
    # Dry run and step 1.

    def test_a_dry_run_prints_hub_ready_and_moves_nothing(self):
        out = self.run_promote().stdout
        self.assertIn("== hub-ready", out)
        self.assertIn(f"  ok      sd.hub_name is {HUB}", out)
        self.assertNotIn("NOT-READY", out)
        self.assertTrue(self.hub_json.exists())
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.calls("restore"))

    def test_step_1_refuses_while_the_hub_answers(self):
        with socket.socket() as hub:
            hub.bind(("127.0.0.1", 0))
            hub.listen()
            self.hub_json.write_text(json.dumps({"hub": "127.0.0.1", "port": hub.getsockname()[1]}))
            result = self.run_promote("--apply", expect=1)
        self.assertIn("answers; promote only a dead hub's satellite", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertIsNone(self.marker_step())

    def test_step_1_refuses_an_old_hub_with_no_hub_json(self):
        """The hand-back entry: an old hub that skipped the copy of hub.json."""
        self.hub_json.unlink()
        self.fixture.db.parent.mkdir(parents=True)
        self.fixture.db.write_text("")
        result = self.run_promote("--apply", expect=1)
        self.assertIn("this machine is not a satellite", result.stderr)
        self.assertIsNone(self.marker_step())

    def test_step_1_refuses_a_hub_ready_line_that_is_not_ok(self):
        (self.config / "cron-jobs/jobs/offsite-verify.job").unlink()
        result = self.run_promote("--apply", expect=1)
        self.assertIn("NOT-READY no job file offsite-verify.job", result.stdout)
        self.assertIn("a hub-ready line is not ok; nothing moved", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.calls("restore"))

    def test_step_1_refuses_with_no_backup_root(self):
        result = self.run_promote("--apply", expect=1, OFFSITE_VERIFY_ROOT="")
        self.assertIn("NOT-READY no backup root", result.stdout)
        self.assertTrue(self.hub_json.exists())

    def promote_from_usb(self):
        """Round 3: the NAS unmounted, the hub's USB disk passed as --from."""
        # The stub restores from the first root; the hourly root holds the
        # names its NAS copy took today.
        usb = self.tmp / "usb" / "sd-backups"
        (usb / "2026-10-14.7").mkdir(parents=True)
        (usb / "2026-10-14.7" / "backup-manifest.json").write_text("{}\n")
        usb_hourly = self.tmp / "usb" / "sd-backups-hourly"
        (usb_hourly / f"{utc_today()}.3").mkdir(parents=True)
        gone = self.tmp / "nas-unmounted"
        args = ("--apply", "--from", str(usb), "--from", str(usb_hourly))
        return usb, usb_hourly, gone, args, self.run_promote(*args, expect=1, OFFSITE_VERIFY_ROOT=gone)

    def test_a_usb_snapshot_promotes_while_the_nas_roots_cannot_be_read(self):
        """One readable root with a snapshot is enough; restore --newest reports the others."""
        today = utc_today()
        usb, usb_hourly, gone, _, result = self.promote_from_usb()
        self.assertIn(f"  --      backup root not readable now: {gone}/sd-backups-hourly", result.stdout)
        self.assertNotIn("NOT-READY", result.stdout)
        self.assertTrue(self.fixture.db.exists())
        self.assertIn(f"restore --newest {usb} {usb_hourly} {gone}/sd-backups-hourly", self.calls("restore")[0])
        self.assertIn(f"not read    : {gone}/sd-backups-hourly {gone}/sd-backups", result.stdout)
        # The unread NAS cannot name today's snapshots; the USB root does, so they are held.
        self.assertTrue((self.hourly / "2026-10-14.7" / "backup-manifest.json").exists(), "the restored snapshot was not seeded")
        self.assertEqual([], list((self.hourly / f"{today}.3").iterdir()))
        # The hub serves, but the NAS's names of today are not held: the
        # promotion pauses at its hold step, and hub-ready says so.
        self.assertIn("hub failover report", result.stdout)
        self.assertIn("promote: paused: the hub serves; the NAS copies wait until promote --apply runs again after this:\n"
                      f"  {gone}/sd-backups-hourly cannot be listed\n  {gone}/sd-backups cannot be listed\n", result.stderr)
        self.assertEqual("hold", self.marker_step())
        self.assertIn(f"NOT-READY promote stopped before its end: {self.marker} names step hold", self.run_promote().stdout)

    def test_a_paused_promotion_holds_the_nas_names_once_the_nas_is_back(self):
        _, _, gone, args, _ = self.promote_from_usb()
        (gone / "sd-backups-hourly" / f"{utc_today()}.9").mkdir(parents=True)
        # A nightly name is no pair of the hourly root's snapshot of that name.
        (gone / "sd-backups" / f"{utc_today()}.1").mkdir(parents=True)
        (gone / "sd-backups" / f"{utc_today()}.1" / "backup-manifest.json").write_text("nightly\n")
        (self.hourly / f"{utc_today()}.1").mkdir()
        (self.hourly / f"{utc_today()}.1" / "backup-manifest.json").write_text("hourly\n")
        self.run_promote(*args, OFFSITE_VERIFY_ROOT=gone)
        self.assertEqual([], list((self.hourly / f"{utc_today()}.9").iterdir()))
        self.assertIsNone(self.marker_step())

    def test_a_paused_promotion_that_cannot_read_the_nas_setting_stays_paused(self):
        """A failed read of OFFSITE_VERIFY_ROOT is no answer, not a NAS with nothing to hold."""
        _, _, _, args, _ = self.promote_from_usb()
        env = self.config / "mirror-sync" / ".env"
        env.parent.mkdir(exist_ok=True)
        env.write_text("OFFSITE_VERIFY_ROOT=/Volumes/example\n")
        env.chmod(0)
        self.addCleanup(env.chmod, 0o600)
        result = self.run_promote(*args, expect=1, OFFSITE_VERIFY_ROOT="")
        self.assertIn("could not read OFFSITE_VERIFY_ROOT for the NAS roots", result.stderr)
        self.assertEqual("hold", self.marker_step())

    def test_a_snapshot_taken_while_paused_under_a_nas_name_keeps_the_pause(self):
        """The hourly job writes here while its NAS copy waits; that name may be on the NAS."""
        _, _, gone, args, _ = self.promote_from_usb()
        name = f"{utc_today()}.9"
        # The rerun may come after UTC midnight: yesterday's snapshot still collides.
        before = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%d.9")
        (gone / "sd-backups").mkdir(parents=True)
        for root, body in ((gone / "sd-backups-hourly", "nas\n"), (self.hourly, "taken here\n")):
            for n in (name, before):
                (root / n).mkdir(parents=True)
                (root / n / "backup-manifest.json").write_text(body)
        result = self.run_promote(*args, expect=1, OFFSITE_VERIFY_ROOT=gone)
        for n in (name, before):
            self.assertIn(f"  {self.hourly}/{n} is not the snapshot of that name in {gone}/sd-backups-hourly; move it aside",
                          result.stderr)
        self.assertEqual("hold", self.marker_step())
        # Moved aside, today's name is held, and the promotion ends.
        (self.hourly / name).rename(self.tmp / "aside")
        (self.hourly / before).rename(self.tmp / "aside-before")
        self.run_promote(*args, OFFSITE_VERIFY_ROOT=gone)
        self.assertEqual([], list((self.hourly / name).iterdir()))
        self.assertIsNone(self.marker_step())

    def test_a_paused_promotion_stays_paused_while_the_nas_cannot_be_listed(self):
        _, _, gone, args, _ = self.promote_from_usb()
        result = self.run_promote(*args, expect=1, OFFSITE_VERIFY_ROOT=gone)
        self.assertIn("promote: paused:", result.stderr)
        self.assertEqual("hold", self.marker_step())
        self.assertEqual(1, len(self.calls("restore")))

    def test_no_readable_root_is_not_ready(self):
        """With no root it can read, promote has no path: it refuses before anything moves."""
        result = self.run_promote("--apply", expect=1, OFFSITE_VERIFY_ROOT=self.tmp / "nas-unmounted")
        self.assertIn("NOT-READY backup root not readable:", result.stdout)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.calls("restore"))

    # The whole run.

    def test_a_promotion_restores_seeds_takes_the_name_and_installs_the_role(self):
        result = self.run_promote("--apply")

        self.assertFalse(self.hub_json.exists())
        self.assertEqual(1, len(self.moved()))
        self.assertTrue(self.fixture.db.exists())
        self.assertIn(f"restore --newest {self.nas}/sd-backups-hourly {self.nas}/sd-backups", self.calls("restore")[0])
        self.assertTrue((self.hourly / "2026-10-14.5" / "backup-manifest.json").exists(), "the hourly root was not seeded")
        self.assertEqual(["tailscale set --hostname=hub"], self.calls("tailscale set"))
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]), self.installed())
        self.assertEqual([f"prove {self.fixture.pack}/lib {HUB} {self.port} {self.fixture.db} 2026-10-14.5"],
                         self.calls("prove"))
        self.assertIn("writes after this time are lost", result.stdout)
        self.assertIn("leases released: run-7", result.stdout)
        self.assertIsNone(self.marker_step())

    # The full role (sd:5986): the builder jobs and the logins; workspace-mcp
    # left it (sd:11919).

    def test_the_role_moves_the_builder_jobs_not_workspace_mcp(self):
        """sd:11919: the work satellite runs workspace-mcp and its watch job
        from its own profile, so the role neither adds nor stops them."""
        self.run_promote("--apply")
        for label in ("cron.night-build", "cron.build-dispatch"):
            self.assertIn(f"{PREFIX}.{label}", self.installed())
        for label in ("google-workspace-mcp", "cron.workspace-mcp-watch"):
            self.assertNotIn(f"{PREFIX}.{label}", self.installed())

    def test_a_standby_without_the_workspace_mcp_plist_is_ready(self):
        (self.config / f"machine-setup/launchagents/{PREFIX}.google-workspace-mcp.plist").unlink()
        self.assertNotIn("NOT-READY no plist", self.run_promote().stdout)

    def test_a_standby_from_before_the_sweep_job_is_ready_and_promotes(self):
        """Review: needs-sweep-nightly joined the role after standbys were
        set up, so a standby without its job file read NOT-READY, though
        the cron stage seeds the bundled example. It reads ready, and
        promote installs the seeded job."""
        (self.config / "cron-jobs/jobs/needs-sweep-nightly.job").unlink()
        out = self.run_promote().stdout
        self.assertNotIn("NOT-READY no job file needs-sweep-nightly", out)
        self.assertIn("ok      job file needs-sweep-nightly (seeded from", out)
        self.run_promote("--apply")
        self.assertIn(f"{PREFIX}.cron.needs-sweep-nightly", self.installed())

    def test_a_standby_needs_no_nas_bulk_copy_job(self):
        """Review (sd:10899): mirror-sync-nas copies the hub's own
        /Volumes/change-me-backup-disk/Backup, which a standby lacks, as the iCloud
        mirror does. It is no role job: a standby set up before it
        reads ready, and promote installs no copy of it."""
        out = self.run_promote().stdout
        self.assertNotIn("mirror-sync-nas", out)
        self.assertNotIn("NOT-READY", out)
        self.run_promote("--apply")
        self.assertNotIn(f"{PREFIX}.cron.mirror-sync-nas", self.installed())

    def test_a_role_job_install_cannot_install_is_not_ready(self):
        """sd:10772: hub-ready took a role job's file for the job, so one
        whose file runs `exit 0`, or whose JOB_SCHEDULE install refuses,
        read ok, and the cron stage failed it only after promote moved
        the hub. hub-ready asks `cron-jobs.sh list <job>` for each."""
        job = self.config / "cron-jobs/jobs/night-build.job"
        good = job.read_text()
        # A step that never ends the render, or a cross-product it renders
        # for hours, hung an attended promote: bound_step skips its bound
        # there (sd:10772 review).
        for text, why in ((good + "exit 0\n", "ended before its end"),
                          (good + 'JOB_SCHEDULE="0 25 * * *"\n', "JOB_SCHEDULE '0 25 * * *'"),
                          (good + 'JOB_SCHEDULE="*/0 3 * * *"\n', "JOB_SCHEDULE '*/0 3 * * *'"),
                          (good + 'JOB_SCHEDULE="*/1 */1 */1 */1 */1"\n', "names 3749760 calendar")):
            with self.subTest(why=why):
                job.write_text(text)
                out = self.run_promote().stdout
                self.assertIn("NOT-READY job file night-build does not load: ERROR:", out)
                self.assertIn(why, out)
                self.assertNotIn("ok      job file night-build\n", out)
                self.run_promote("--apply", expect=1)
                self.assertEqual([], self.moved())
        job.write_text(good)
        self.assertIn("ok      job file night-build\n", self.run_promote().stdout)

    def test_role_jobs_come_from_the_folders_cron_jobs_reads(self):
        """sd:10797: hub-ready, no_standby and job_destination found job
        files through a Python copy of the lookup, which reads the .env
        as text: a CRON_JOBS_EXTRA_DIRS built from another variable named
        a folder the copy missed, so a host copy of shadow-sync read ok
        and the hourly root came from the shared file, not the job that
        runs. The job reads $BASE from the .env, as its run does."""
        extra = self.tmp / "extra-jobs"
        extra.mkdir()
        env_file = self.config / "cron-jobs" / ".env"
        env_file.write_text(f'BASE="{self.tmp}"\nCRON_JOBS_EXTRA_DIRS="$BASE/extra-jobs"\n')
        self.addCleanup(env_file.unlink, missing_ok=True)
        own = extra / "shadow-sync-hourly.job"
        own.write_text('JOB_SCHEDULE="20 2 * * *"\nJOB_COMMAND="true"\n')
        other = self.tmp / "other-backups" / "sd-backups-hourly"
        other.parent.mkdir()
        hourly = (self.config / "cron-jobs/jobs/sd-db-backup-hourly.job").read_text()
        (extra / "sd-db-backup-hourly.job").write_text(
            hourly + 'SD_DB_BACKUP_HOURLY_DESTINATION="$BASE/other-backups/sd-backups-hourly"\n')
        out = self.run_promote().stdout
        self.assertIn(f"NOT-READY {own} overrides the shared hourly job", out)
        self.assertIn(f"ok      hourly backup root: {other}\n", out)

    def test_a_standby_without_a_builder_job_file_is_not_ready(self):
        (self.config / "cron-jobs/jobs/night-build.job").unlink()
        self.assertIn("NOT-READY no job file night-build.job", self.run_promote().stdout)

    def test_a_standby_runs_the_shared_shadow_sync_job(self):
        """sd:10433: a standby's own shadow-sync-hourly.job overrides the
        shared hourly job with its lock retries, so alerts went a day stale
        after promotion. A copy in a folder of its own is NOT-READY."""
        self.assertIn("ok      shadow-sync-hourly runs the shared job file", self.run_promote().stdout)
        host = self.config / "cron-jobs/jobs" / "standby-host"
        extra = self.tmp / "extra-jobs"
        for folder, env in ((host, {"CRON_JOBS_HOST": "standby-host"}),
                            (extra, {"CRON_JOBS_EXTRA_DIRS": str(extra)})):
            with self.subTest(folder=folder.name):
                folder.mkdir()
                own = folder / "shadow-sync-hourly.job"
                own.write_text('JOB_SCHEDULE="20 2 * * *"\nJOB_COMMAND="true"\n')
                out = self.run_promote(**env).stdout
                self.assertIn(f"NOT-READY {own} overrides the shared hourly job; remove the host copy", out)
                self.assertNotIn("runs the shared job file", out)
                self.run_promote("--apply", expect=1, **env)
                self.assertEqual([], self.moved())
                shutil.rmtree(folder)

    def test_each_shadow_sync_remedy_ends_ready(self):
        """Review: promotion needs a shadow-sync-hourly job file, and the
        standby writes none of its own, so every remedy must name the shared
        copy: README step 2, and the override line when no shared file is
        there to fall back on."""
        readme = (SCRIPT.parent / "REFERENCE.md").read_text()
        step2 = readme.split("\n2. On the standby", 1)[1].split("\n3. ", 1)[0]
        self.assertIn("local-cron-jobs/examples/shadow-sync-hourly.job", step2)
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-hourly.job").unlink()
        host = shared / "standby-host"
        host.mkdir()
        (host / "shadow-sync-hourly.job").write_text('JOB_SCHEDULE="20 2 * * *"\nJOB_COMMAND="true"\n')
        out = self.run_promote(CRON_JOBS_HOST="standby-host").stdout
        self.assertIn(f"remove the host copy, and copy local-cron-jobs/examples/shadow-sync-hourly.job "
                      f"to {shared}/", out)

    def test_a_shared_copy_under_the_old_name_says_rename_it(self):
        """sd:13815: the job was shadow-sync-nightly. A config folder that
        still holds only that copy is NOT-READY, and the line names the
        rename, not a fresh copy beside the old one: both would run."""
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-hourly.job").rename(shared / "shadow-sync-nightly.job")
        out = self.run_promote().stdout
        self.assertIn(f"NOT-READY {shared}/shadow-sync-nightly.job is the job's old name; "
                      f"rename it shadow-sync-hourly.job, and {self.PROFILE_LINE} (sd:13815)", out)
        self.assertNotIn("copy local-cron-jobs/examples/shadow-sync-hourly.job", out)

    def test_a_copy_of_its_own_under_the_old_name_is_not_ready(self):
        """Review of sd:13815: a host or extra copy named shadow-sync-nightly
        read ok beside the shared hourly file, and the cron stage then ran
        both names each hour. Each folder of its own is NOT-READY."""
        host = self.config / "cron-jobs/jobs" / "standby-host"
        extra = self.tmp / "extra-jobs"
        for folder, env in ((host, {"CRON_JOBS_HOST": "standby-host"}),
                            (extra, {"CRON_JOBS_EXTRA_DIRS": str(extra)})):
            with self.subTest(folder=folder.name):
                folder.mkdir()
                own = folder / "shadow-sync-nightly.job"
                own.write_text('JOB_SCHEDULE="20 * * * *"\nJOB_COMMAND="true"\n')
                out = self.run_promote(**env).stdout
                self.assertIn(f"NOT-READY {own} is the job's old name; remove it: "
                              f"the shared shadow-sync-hourly runs in its place (sd:13815)", out)
                self.run_promote("--apply", expect=1, **env)
                self.assertEqual([], self.moved())
                shutil.rmtree(folder)

    JOB_BODY = 'JOB_SCHEDULE="20 * * * *"\nJOB_COMMAND="true"\n'
    # Lane review of sd:13815: both shared-copy remedies moved the job
    # file alone. The hub's profile still asked for shadow-sync-nightly,
    # which then had no job file and no example, so the standby read
    # ready while the hub ran no sync. Each names the profile line too.
    PROFILE_LINE = "change the hub profile's .cron line shadow-sync-nightly to shadow-sync-hourly"

    def test_both_shared_copy_remedies_name_the_profile_line(self):
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-nightly.job").write_text(self.JOB_BODY)
        both = self.run_promote().stdout
        (shared / "shadow-sync-hourly.job").unlink()
        old_only = self.run_promote().stdout
        for case, out in (("both names", both), ("the old name alone", old_only)):
            with self.subTest(case=case):
                line = [text for text in out.splitlines()
                        if f"{shared}/shadow-sync-nightly.job is the job's old name" in text]
                self.assertEqual(len(line), 1, out)
                self.assertIn(self.PROFILE_LINE, line[0])

    def test_an_old_shared_copy_beside_the_new_one_is_removed_not_renamed(self):
        """Round 3 of sd:13815: with both names in the shared folder the
        line said rename, which overwrites the hourly file there."""
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-nightly.job").write_text(self.JOB_BODY)
        out = self.run_promote().stdout
        self.assertIn(f"NOT-READY {shared}/shadow-sync-nightly.job is the job's old name; remove it, "
                      f"and {self.PROFILE_LINE}: {shared}/shadow-sync-hourly.job already holds the job "
                      f"(sd:13815)", out)
        self.assertNotIn("rename it", out)

    def test_a_host_copy_beside_an_old_shared_one_names_no_example_copy(self):
        """Round 3: the override line said copy the example to the shared
        folder while the old-name line said rename onto that same file."""
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-hourly.job").rename(shared / "shadow-sync-nightly.job")
        host = shared / "standby-host"
        host.mkdir()
        (host / "shadow-sync-hourly.job").write_text(self.JOB_BODY)
        out = self.run_promote(CRON_JOBS_HOST="standby-host").stdout
        self.assertIn(f"NOT-READY {host}/shadow-sync-hourly.job overrides the shared hourly job; "
                      f"remove the host copy\n", out)
        self.assertIn(f"{shared}/shadow-sync-nightly.job is the job's old name; "
                      f"rename it shadow-sync-hourly.job, and {self.PROFILE_LINE} (sd:13815)", out)
        self.assertNotIn("copy local-cron-jobs/examples/shadow-sync-hourly.job", out)

    def test_an_old_host_copy_with_no_shared_file_names_the_example(self):
        """Round 3: "the shared shadow-sync-hourly runs in its place" was
        said with no shared file; removing the copy alone left no job."""
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-hourly.job").unlink()
        host = shared / "standby-host"
        host.mkdir()
        (host / "shadow-sync-nightly.job").write_text(self.JOB_BODY)
        out = self.run_promote(CRON_JOBS_HOST="standby-host").stdout
        self.assertIn(f"NOT-READY {host}/shadow-sync-nightly.job is the job's old name; remove it, and copy "
                      f"local-cron-jobs/examples/shadow-sync-hourly.job to {shared}/ (sd:13815)", out)
        self.assertNotIn("runs in its place", out)

    def test_an_old_host_copy_and_an_old_shared_one_each_get_their_line(self):
        """Round 3: only the copy that wins the lookup was named, and its
        line promised a shared hourly file that was not there."""
        shared = self.config / "cron-jobs/jobs"
        (shared / "shadow-sync-hourly.job").rename(shared / "shadow-sync-nightly.job")
        host = shared / "standby-host"
        host.mkdir()
        (host / "shadow-sync-nightly.job").write_text(self.JOB_BODY)
        out = self.run_promote(CRON_JOBS_HOST="standby-host").stdout
        self.assertIn(f"NOT-READY {host}/shadow-sync-nightly.job is the job's old name; remove it (sd:13815)\n", out)
        self.assertIn(f"NOT-READY {shared}/shadow-sync-nightly.job is the job's old name; "
                      f"rename it shadow-sync-hourly.job, and {self.PROFILE_LINE} (sd:13815)", out)
        self.assertNotIn("copy local-cron-jobs/examples", out)

    def test_the_written_rename_steps_check_the_new_name_first(self):
        """Round 3: README step 2 said copy the example when the hourly
        file is missing, before it named the rename; the example's own
        comment said rename with no word on a copy already there."""
        step2 = (SCRIPT.parent / "REFERENCE.md").read_text().split("\n2. On the standby", 1)[1].split("\n3. ", 1)[0]
        lacks = step2.index("lacks `shadow-sync-hourly.job`")
        self.assertLess(step2.index("rename a `shadow-sync-nightly.job`", lacks), step2.index("copy `local-cron-jobs/examples/shadow-sync-hourly.job`", lacks))
        self.assertIn("With both names there, remove the old file", step2)
        example = " ".join((SCRIPT.parent.parent / "local-cron-jobs/examples/shadow-sync-hourly.job")
                           .read_text().replace("#", "").split())
        self.assertIn("where no copy has the new name", example)
        # Round 4: "remove ... its profile line" left a hub whose profile
        # named only the old job with no shadow sync: no role list seeds
        # shadow-sync-hourly on a plain hub. The line is changed, never dropped.
        for text in (step2, example):
            self.assertNotRegex(text, r"remove the old (one|copy) and its (profile )?line")
            self.assertIn("change its profile line to", text)
        self.assertIn("a hub with no `shadow-sync-hourly` profile line runs no sync", step2)

    def test_promotion_stops_the_old_name_left_loaded(self):
        """Review of sd:13815: a plist installed under the old name before
        the rename kept running beside the role's shadow-sync-hourly."""
        old = f"{PREFIX}.cron.shadow-sync-nightly"
        agents = self.fixture.home / "Library/LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / f"{old}.plist").write_text("<plist/>\n")
        (self.tmp / "stub.log.loaded").write_text(f"{old}\n")
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())
        self.assertNotIn(old, self.installed())
        self.assertNotIn(old, (self.tmp / "stub.log.loaded").read_text().split())
        self.assertIn(f"{PREFIX}.cron.shadow-sync-hourly", self.installed())

    def test_the_old_name_stays_hub_only_but_is_no_role_job(self):
        """sd:13815: a satellite still sweeps an old cron.shadow-sync-nightly
        plist as hub only, while the role installs only the new name."""
        text = fixture_config.source_text()
        hub_only = re.search(r'^SD_HUB_ONLY_AGENTS="([^"]*)"', text, re.M).group(1).split()
        except_ = re.search(r'^SD_HUB_ROLE_EXCEPT="([^"]*)"', text, re.M).group(1).split()
        self.assertIn("cron.shadow-sync-nightly", hub_only)
        self.assertIn("cron.shadow-sync-nightly", except_)
        self.assertIn("cron.shadow-sync-hourly", hub_only)
        self.assertNotIn("cron.shadow-sync-hourly", except_)

    def test_readiness_reads_no_login(self):
        """#31094: the logins wait for a promotion, so hub-ready names none."""
        out = self.run_promote().stdout
        for name in ACCOUNTS:
            self.assertNotIn(name, out)

    def test_the_report_lists_each_account_login(self):
        """#31094: each login is made here by hand after the promotion, and
        the block repeats on every run until the marker goes."""
        _, _, gone, args, first = self.promote_from_usb()
        again = self.run_promote(*args, expect=1, OFFSITE_VERIFY_ROOT=gone)
        self.assertEqual("hold", self.marker_step())
        for result in (first, again):
            self.assertIn("  accounts    : log in to each here by hand; no login or secret is copied from the hub",
                          result.stdout)
            for name in ACCOUNTS:
                self.assertRegex(result.stdout, rf"\n    {name}[^\n]*: [^\n]*(start_google_auth|Authenticate)")
            self.assertIn(SLACK_LOGIN, result.stdout)
        self.assertFalse((self.fixture.home / ".google_workspace_mcp").exists())

    def test_an_apply_holds_the_lanes_first(self):
        """Step 2: the run goes through refresh_drain.py, which holds each lane's lock."""
        (self.lanes / "some-repo").mkdir()
        result = self.run_promote("--apply")
        self.assertIn("lanes held:", result.stdout + result.stderr)

    def test_the_drain_reads_the_lane_root_here_while_sd_cannot_reach_the_dead_hub(self):
        """Step 2 runs while the hub is dead: the lane root comes from this machine's pack config, not sd."""
        (self.lanes / "some-repo/lane").mkdir(parents=True)
        env = self.fixture.env()
        config = pathlib.Path(env.get("XDG_CONFIG_HOME") or self.fixture.home / ".config")
        (config / "sd-ai-command-pack").mkdir(parents=True, exist_ok=True)
        (config / "sd-ai-command-pack/config.json").write_text(
            json.dumps({"config": {"sd": {"lane_root": str(self.lanes)}}}) + "\n")
        result = self.run_promote("--apply", SD_LANE_ROOT="", STUB_SD_DEAD="1")
        self.assertIn(f"lanes held: 1 runner lock(s) under {self.lanes}", result.stdout + result.stderr)

    def test_the_drain_reads_the_lane_root_from_lib_sd_pack(self):
        """sd:13828: pack sd:11310 moves sd_lib to lib/sd_pack; bin/ has none."""
        link_sd_pack(self.fixture.pack, private_lib(self.fixture.pack))
        self.test_the_drain_reads_the_lane_root_here_while_sd_cannot_reach_the_dead_hub()

    def test_the_drain_reads_a_split_sd_lib(self):
        """sd:13870: pack sd:13871 splits sd_lib into sibling modules, so
        the fixture's lib/sd_pack must carry its siblings, not sd_lib.py alone."""
        source = private_lib(self.fixture.pack)
        split = self.tmp / "split-pack/sd_pack"
        split.mkdir(parents=True)
        for child in source.parent.iterdir():
            if child.name not in ("sd_lib.py", "__pycache__"):
                (split / child.name).symlink_to(child)
        (split / "sd_lib_core.py").symlink_to(source)
        (split / "sd_lib.py").write_text("from sd_lib_core import file_setting  # noqa: F401\n")
        link_sd_pack(self.fixture.pack, split / "sd_lib.py")
        self.test_the_drain_reads_the_lane_root_here_while_sd_cannot_reach_the_dead_hub()

    def test_a_lane_root_that_cannot_be_read_here_refuses_and_nothing_moves(self):
        """No pack settings reader: no answer, so no guess at the default root."""
        private_lib(self.fixture.pack)
        result = self.run_promote("--apply", expect=1, SD_LANE_ROOT="")
        self.assertIn("sd.lane_root was not read from this machine's pack config", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.calls("restore"))

    def test_a_hub_name_the_dead_hub_cannot_give_is_unread_not_refused(self):
        """The preflight's one read through the hub: unanswered, it reads `--`, and step 7 checks the restored copy."""
        result = self.run_promote(STUB_HUB_NAME="")
        self.assertIn("  --      sd.hub_name not read from the hub", result.stdout)
        self.assertNotIn("NOT-READY", result.stdout)

    def test_the_hub_name_line_takes_the_fences_rule(self):
        """sd:4683: a bare machine name matches the full MagicDNS name, as the
        fence's `_matches` has it; two full names must agree whole."""
        for named, setting, ready in [("hub", HUB, True), (HUB, "hub", True), (HUB, "HUB.example.test.", True),
                                      (HUB, " Hub.Example.Test.. ", True), (HUB, "hub.other.test", False), ("hub", "other.example.test", False),
                                      (HUB, "other", False)]:
            with self.subTest(named=named, setting=setting):
                self.hub_json.write_text(json.dumps({"hub": named, "port": self.port}) + "\n")
                out = self.run_promote(STUB_HUB_NAME=setting).stdout
                line = f"  ok      sd.hub_name is {setting}"
                (self.assertIn if ready else self.assertNotIn)(line, out)
                self.assertEqual(not ready, f"NOT-READY sd.hub_name is {setting}," in out)

    def test_a_nas_list_whose_destination_holds_other_folders_is_not_ready(self):
        """sd:4683: a NAS pair named by the share's parent folder would trim the
        share's other folders on a pass with --delete; the dated snapshot
        folders an additive pass keeps are no finding, and nothing is deleted."""
        share = self.tmp / "share"
        for name in ("sd-backups/2026-10-13.1", "Photos", "Tax records"):
            (share / name).mkdir(parents=True)
        local = self.tmp / "local-nightly"
        (local / "sd-backups/2026-10-14.1").mkdir(parents=True)
        # A source behind a folder it cannot enter is no answer, not an empty source.
        locked = self.tmp / "locked"
        (locked / "sd-backups").mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        # A dangling link is no folder: a pass with --delete puts the link where the folder was.
        dangling = self.tmp / "dangling"
        dangling.mkdir()
        (dangling / "Photos").symlink_to(self.tmp / "missing")
        (dangling / "Tax records").mkdir()
        (dangling / "sd-backups").mkdir()
        lists = self.config / "mirror-sync"
        lists.mkdir(exist_ok=True)
        cases = [(f"{local}|{share}\n",
                  f"  NOT-READY mirrors-nas.conf: {share} holds Photos, Tax records, which {local} lacks; "
                  "a pass with --delete deletes them: pair the sd-backups folder itself"),
                 (f"# the per-folder pair\n{local}/sd-backups|{share}/sd-backups\n",
                  f"  ok      mirrors-nas.conf: {share}/sd-backups holds no folder {local}/sd-backups lacks"),
                 (f"{local}|{self.tmp}/unmounted\n",
                  f"  --      mirrors-nas.conf: {self.tmp}/unmounted not readable now; its folders were not compared"),
                 (f"{locked}/sd-backups|{share}\n",
                  f"  --      mirrors-nas.conf: {locked}/sd-backups not readable now; its folders were not compared"),
                 (f"{dangling}|{share}\n",
                  f"  NOT-READY mirrors-nas.conf: {share} holds Photos, which {dangling} lacks; "
                  "a pass with --delete deletes them: pair the sd-backups folder itself")]
        for conf, line in cases:
            with self.subTest(conf=conf):
                (lists / "mirrors-nas.conf").write_text(conf)
                out = self.run_promote().stdout
                self.assertIn(line + "\n", out)
                self.assertEqual("NOT-READY" in line, "NOT-READY" in out)
        self.assertEqual(["Photos", "Tax records", "sd-backups"], sorted(p.name for p in share.iterdir()))

    def test_the_drain_waits_for_a_gate_from_before(self):
        """A gate run by hand outside every lane lock ends before the role moves."""
        count = self.tmp / "gate.count"
        count.write_text("0\n")
        result = self.run_promote("--apply", STUB_GATE_COUNT=count)
        self.assertIn("waiting for the gate: 1 holder(s) that started before the lanes were held (pid 7)",
                      result.stdout)
        self.assertIsNone(self.marker_step())

    def test_the_drain_waits_for_a_gate_queued_before_it(self):
        """A gate queued before the drain runs once a slot frees; the role does not move until its process ends."""
        count = self.tmp / "gate.count"
        count.write_text("0\n")
        # Started from a shell that exits, so init reaps it as it would a real gate's parent.
        pid = int(subprocess.run(["sh", "-c", "sleep 3 >/dev/null 2>&1 & echo $!"],
                                 capture_output=True, text=True, check=True).stdout)
        self.addCleanup(lambda: subprocess.run(["kill", "-9", str(pid)], capture_output=True))
        result = self.run_promote("--apply", STUB_GATE_COUNT=count, STUB_GATE_QUEUED=pid)
        self.assertIn(f"(pid {pid})", result.stdout)
        gone = subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0
        self.assertTrue(gone, "the role moved while the queued gate ran")

    def test_a_held_ship_lock_stops_the_drain_and_nothing_moves(self):
        """A ship run by hand holds its satellite ship lock; the role does not move under it."""
        lock = self.fixture.home / ".local/state/sd/ship-locks" / ("a" * 64 + ".lock")
        lock.parent.mkdir(parents=True)
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\nh = open(sys.argv[1], 'a')\n"
                                   "fcntl.flock(h, fcntl.LOCK_EX)\nprint('locked', flush=True)\ntime.sleep(60)\n",
                                   str(lock)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdout.close()))
        self.assertEqual("locked", holder.stdout.readline().strip())
        result = self.run_promote("--apply", expect=1, REPO_SYNC_DRAIN_WAIT="2")
        self.assertIn(f"a ship (it holds {lock})", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.calls("restore"))

    # Step 5.

    def test_a_restore_that_restores_nothing_puts_hub_json_back(self):
        result = self.run_promote("--apply", expect=1, STUB_RESTORE_RC="1")
        self.assertIn("nothing restored", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.moved())
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.installed())

    # Kills between steps: the marker is where a killed run left it.

    def write_marker(self, **fields):
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        base = {"hub": HUB, "port": self.port}
        self.marker.write_text("".join(f"{k}={v}\n" for k, v in {**base, **fields}.items()))

    def test_killed_after_the_marker_a_rerun_moves_hub_json_and_goes_on(self):
        """Between 3 and 4: the marker names step 4, hub.json is still there."""
        self.write_marker(step=4)
        self.run_promote("--apply")
        self.assertFalse(self.hub_json.exists())
        self.assertTrue(self.fixture.db.exists())
        self.assertIsNone(self.marker_step())

    def test_killed_after_the_move_a_rerun_restores(self):
        """Between 4 and 5: hub.json aside under the name the marker holds."""
        moved = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.write_marker(step=4, moved=moved)
        self.hub_json.rename(moved)
        self.run_promote("--apply")
        self.assertEqual([moved], self.moved())
        self.assertTrue(self.fixture.db.exists())
        self.assertIsNone(self.marker_step())

    def test_killed_after_the_restore_a_rerun_seeds_without_a_second_restore(self):
        moved = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.hub_json.rename(moved)
        self.fixture.db.parent.mkdir(parents=True)
        self.fixture.db.write_text("")
        self.write_marker(step=6, moved=moved, snapshot=self.nas / "sd-backups-hourly/2026-10-14.5")
        self.run_promote("--apply")
        self.assertEqual([], self.calls("restore"))
        self.assertTrue((self.hourly / "2026-10-14.5").is_dir())

    def test_a_seed_cut_short_is_copied_again(self):
        moved = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.hub_json.rename(moved)
        self.fixture.db.parent.mkdir(parents=True)
        self.fixture.db.write_text("")
        (self.hourly / "2026-10-14.5.seeding").mkdir(parents=True)
        self.write_marker(step=6, moved=moved, snapshot=self.nas / "sd-backups-hourly/2026-10-14.5")
        self.run_promote("--apply")
        self.assertTrue((self.hourly / "2026-10-14.5" / "backup-manifest.json").exists())
        self.assertFalse((self.hourly / "2026-10-14.5.seeding").exists())

    def test_a_seed_left_on_the_nas_is_not_deleted(self):
        """Review round 5: an hourly root that leads onto the NAS keeps what is there; promote stops."""
        moved = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.hub_json.rename(moved)
        self.fixture.db.parent.mkdir(parents=True)
        self.fixture.db.write_text("")
        (self.tmp / "nas-link").symlink_to(self.nas)
        (self.config / "cron-jobs/jobs/sd-db-backup-hourly.job").write_text(
            f'SD_DB_BACKUP_HOURLY_DESTINATION="{self.tmp}/nas-link/sd-backups-hourly"\n'
            'JOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n')
        on_nas = self.nas / "sd-backups-hourly/2026-10-13.1.seeding"
        on_nas.mkdir()
        self.write_marker(step=6, moved=moved, snapshot=self.nas / "sd-backups/2026-10-13.1")
        result = self.run_promote("--apply", expect=1)
        self.assertIn("on the NAS", result.stderr)
        self.assertTrue(on_nas.exists(), "promote deleted a folder on the NAS")
        self.assertEqual("6", self.marker_step())

    def test_killed_inside_step_3_a_marker_with_no_step_starts_again(self):
        """codex: a marker cut short before its step names nothing moved."""
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text(f"hub={HUB}\n")
        self.run_promote("--apply")
        self.assertFalse(self.hub_json.exists())
        self.assertIsNone(self.marker_step())

    # Step 7.

    def test_a_fence_that_says_holder_but_fails_is_no_holder(self):
        """codex: the exit status counts, not only the words."""
        self.fence.write_text("holder\n")
        result = self.run_promote("--apply", expect=1, STUB_FENCE_RC="1")
        self.assertEqual("7", self.marker_step(), result.stdout + result.stderr)
        self.assertEqual([], self.installed())

    def test_a_peer_holding_the_name_stops_at_step_7_with_the_console_step(self):
        result = self.run_promote("--apply", expect=1, STUB_PEER="hub")
        self.assertIn("Stop that machine first: power it off, or unload its sd-serve and lane agents.", result.stderr)
        self.assertIn("If you cannot reach it, remove it in the Tailscale admin console.", result.stderr)
        self.assertIn("Then rename or remove it in the admin console, and rerun:", result.stderr)
        self.assertEqual("7", self.marker_step())
        self.assertEqual([], self.calls("tailscale set"))
        self.assertEqual([], self.installed(), "a hub-role service went in before the name")

        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())
        self.assertIn(f"{PREFIX}.sd-serve", self.installed())

    def test_an_unset_hub_name_in_the_restored_database_refuses_before_the_name(self):
        """The A decision on sd:4044: promote refuses while sd.hub_name is unset."""
        self.fence.write_text("off\n")
        result = self.run_promote("--apply", expect=1)
        self.assertIn("sd.hub_name is unset in the restored database", result.stderr)
        self.assertIn(f"sd config set sd.hub_name {HUB}", result.stderr)
        self.assertEqual("7", self.marker_step())
        self.assertEqual([], self.calls("tailscale set"))
        self.assertEqual([], self.installed())

    # Step 8.

    def test_a_stage_that_fails_part_way_stops_at_step_8_and_a_rerun_installs_the_rest(self):
        result = self.run_promote("--apply", expect=1, STUB_BOOTSTRAP_RC="5")
        self.assertIn("stage did not finish; rerun", result.stderr)
        self.assertEqual("8", self.marker_step())
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]), self.installed())

    def test_a_backup_job_launchd_did_not_load_stops_at_step_8(self):
        """Round 4: the cron stage logs a failed bootstrap and exits 0, and the
        plist is written first; step 8 asks launchd for each role label."""
        label = f"{PREFIX}.cron.sd-db-backup-hourly"
        result = self.run_promote("--apply", expect=1, STUB_BOOTSTRAP_FAIL=label)
        self.assertIn(label, self.installed(), "the plist was not written before the bootstrap")
        self.assertIn(f"the hub role is not running: launchd has not loaded {label}; rerun", result.stderr)
        self.assertEqual("8", self.marker_step())
        self.assertEqual([], self.calls("prove"))
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())

    def test_a_launchd_that_does_not_answer_stops_before_the_session(self):
        """A failed probe is no answer, not a loaded label; the rerun asks again."""
        result = self.run_promote("--apply", expect=1, STUB_PRINT_RC="1")
        self.assertIn("could not ask launchd whether", result.stderr)
        self.assertEqual("9", self.marker_step())
        self.assertEqual([], self.calls("prove"))

    def test_a_fence_that_fails_during_the_stages_stops_at_step_8(self):
        """codex: the stages skip the role on an unread fence and exit 0;
        step 8 checks the role is installed before it moves on."""
        result = self.run_promote("--apply", expect=1, STUB_FENCE_FAIL_FROM="3")
        self.assertEqual("8", self.marker_step(), result.stdout + result.stderr)
        self.assertIn("the hub role is not installed", result.stderr)
        (self.log.parent / "stub.log.fences").unlink()
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]), self.installed())

    # Step 9.

    # Hand-back: the repaired hub keeps its hub profile (round 2, sd:4012).

    def hub_profile(self, satellite=False):
        """The repaired old hub, demoted by the README: hub.json copied in, its hub profile kept."""
        profiles = self.config / "machine-setup/profiles"
        (profiles / "personal.agent").write_text("\n".join(ROLE_AGENTS) + "\n")
        (profiles / "personal.cron").write_text("\n".join(ROLE_JOBS) + "\n")
        if satellite:
            (profiles / "personal.satellite").write_text(f"{HUB}:8769\n")
        (self.fixture.state / "profile").write_text("personal\n")

    def test_a_hub_profile_takes_the_role_back(self):
        """Hand-back step 2: its profile lists the role, and the fence, not the profile, says it holds it."""
        self.hub_profile()
        self.run_promote("--apply")
        # A plain hub also seeds its NAS bulk copy and its preview's refresh, no role jobs (sd:10899, sd:16406).
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]
                                + [f"{PREFIX}.cron.{j}" for j in ("mirror-sync-nas", "sd-preview-copy")]), self.installed())
        self.assertEqual(1, len(self.calls("prove")))
        self.assertIsNone(self.marker_step())

    def test_a_hub_profile_that_rejoined_as_a_satellite_takes_the_role_back(self):
        """A hub profile that also names a satellite: holding the role still installs its hub-only labels."""
        self.hub_profile(satellite=True)
        self.run_promote("--apply")
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]), self.installed())
        self.assertIsNone(self.marker_step())

    def test_a_hub_profile_stopped_at_step_9_reads_as_the_holder(self):
        """hub-ready names the role it holds, not a missing hub.json."""
        self.hub_profile()
        self.run_promote("--apply", expect=1, STUB_PROVE_RC="1")
        self.assertEqual("9", self.marker_step())
        out = self.run_promote().stdout
        self.assertIn("  ok      this machine holds the hub role", out)
        self.assertNotIn("is not a satellite", out)

    def test_a_hub_profile_that_lacks_a_role_label_names_the_profile(self):
        """Its profile, not the role, decides what it installs; a gap stops step 8 and says where."""
        self.hub_profile()
        (self.config / "machine-setup/profiles/personal.cron").write_text("sd-db-backup\n")
        result = self.run_promote("--apply", expect=1)
        self.assertEqual("8", self.marker_step())
        self.assertIn("personal.cron", result.stderr)

    def test_a_failed_session_keeps_the_marker_and_a_rerun_proves_again(self):
        result = self.run_promote("--apply", expect=1, STUB_PROVE_RC="1")
        self.assertIn("no session on", result.stderr)
        self.assertEqual("9", self.marker_step())
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())

    def test_a_label_launchd_lost_after_step_8_sends_the_rerun_back_to_step_8(self):
        """Round 4: killed at step 9, then a reboot drops a backup job; the rerun
        asks launchd again, not the plist, and step 8's stages load it."""
        label = f"{PREFIX}.cron.sd-db-backup-hourly"
        self.run_promote("--apply", expect=1, STUB_PROVE_RC="1")
        self.assertEqual("9", self.marker_step())
        loaded = self.tmp / "stub.log.loaded"
        loaded.write_text("".join(f"{line}\n" for line in loaded.read_text().split() if line != label))
        result = self.run_promote("--apply", expect=1)
        self.assertIn(f"launchd has not loaded {label}", result.stderr)
        self.assertEqual("8", self.marker_step())
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())
        self.assertIn(label, loaded.read_text().split())

    def test_a_snapshot_size_du_cannot_read_is_not_ready(self):
        """A failed probe is no answer, named as such; an empty size once ended the run on an arithmetic error."""
        write_stub(self.fixture.stubs, "du", "exit 1\n")
        out = self.run_promote().stdout
        self.assertIn("NOT-READY could not read the size of", out)
        self.assertNotIn("ok      free disk", out)

    def test_a_rerun_at_step_9_asks_the_fence_again(self):
        """codex pass: a rerun at step 9 follows a change of holder; it proves nothing for another hub."""
        self.run_promote("--apply", expect=1, STUB_PROVE_RC="1")
        self.assertEqual("9", self.marker_step())
        self.fence.write_text("elsewhere\n")
        before = len(self.calls("prove"))
        result = self.run_promote("--apply", expect=1)
        self.assertIn("this machine does not hold the hub role now", result.stderr)
        self.assertEqual("9", self.marker_step())
        self.assertEqual(before, len(self.calls("prove")))

    def test_step_9_refuses_a_session_that_reaches_another_database(self):
        """codex pass: the session must reach this machine's restored database, not any server by that name."""
        # A wrapper runs the proof with the pack's own `remote.connect` answering from STUB_REMOTE_DB.
        import sys
        prelude = ("import os, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
                   "from sd_db import database, remote\n"
                   "remote.connect = lambda *a, **k: database.open_local(Path(os.environ['STUB_REMOTE_DB']), "
                   "write=False, create=False)\n")
        other = self.tmp / "other.db"
        subprocess.run([sys.executable, "-I", "-c", "import sys\nsys.path.insert(0, sys.argv[1])\n"
                        "from sd_db.migrate import initialise\ninitialise(sys.argv[2])",
                        str(PACK / "lib"),
                        str(other)], check=True, capture_output=True, timeout=60)
        python = write_stub(self.fixture.stubs, "fake-lib-python",
                            f'code=$3; shift 3\nexec "{sys.executable}" -I -c "{prelude}$code" "$@"\n')
        result = self.run_promote("--apply", expect=1, SD_DB_PYTHON=python, STUB_REMOTE_DB=str(other))
        self.assertIn("reached a database without this restore", result.stderr)
        self.assertEqual("9", self.marker_step())
        self.run_promote("--apply", SD_DB_PYTHON=python, STUB_REMOTE_DB=str(self.fixture.db))
        self.assertIsNone(self.marker_step())

    # Step 9: the dashboard by its answer, not its label (sd:4661).

    def dashboard_curl(self):
        """curl, logged: a URL holding STUB_CURL_DOWN does not connect; an
        https URL answers STUB_CURL_ROUTE_BODY and STUB_CURL_ROUTE_CODE when set;
        STUB_CURL_RC is curl's exit after it wrote the body."""
        write_stub(self.fixture.stubs, "curl", (
            'echo "curl $*" >> "$STUB_LOG"\nout=""\nurl=""\n'
            'while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; url="$1"; shift; done\n'
            'case "$url" in *"${STUB_CURL_DOWN:-//none/}"*) echo "curl: (7) Failed to connect" >&2; exit 7 ;; esac\n'
            'body=$STUB_CURL_BODY\ncode=${STUB_CURL_CODE:-200}\n'
            'case "$url" in https:*) body=${STUB_CURL_ROUTE_BODY:-$body}; code=${STUB_CURL_ROUTE_CODE:-$code} ;; esac\n'
            'printf "%s" "$body" > "$out"\nprintf "%s" "$code"\nexit "${STUB_CURL_RC:-0}"\n'))

    def test_step_9_asks_the_dashboard_on_its_port_and_its_route_bounded(self):
        self.dashboard_curl()
        out = self.run_promote("--apply").stdout
        self.assertIn("step 9  : the dashboard answers on http://127.0.0.1:8767/health", out)
        self.assertIn("step 9  : the dashboard answers on https://host.example-tailnet.invalid:8443/health", out)
        asked = self.calls("curl ")
        self.assertEqual(2, len(asked))
        for call in asked:
            self.assertIn("--max-time 10", call)
            self.assertIn("--retry-max-time 30", call)

    def test_a_loaded_dashboard_that_does_not_answer_sends_the_rerun_back_to_step_8(self):
        """Its label is loaded, so the round-4 check passes; the answer is what step 9 proves."""
        self.dashboard_curl()
        result = self.run_promote("--apply", expect=1, STUB_CURL_DOWN="127.0.0.1:8767")
        self.assertIn("promote: refused: the dashboard does not answer on http://127.0.0.1:8767/health "
                      "(no answer: curl: (7) Failed to connect)", result.stderr)
        self.assertIn(f"{PREFIX}.sd-dashboard", (self.tmp / "stub.log.loaded").read_text().split())
        self.assertEqual("8", self.marker_step())
        self.assertNotIn("hub failover report", result.stdout)
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())

    def test_a_route_that_does_not_answer_refuses_at_step_9(self):
        self.dashboard_curl()
        result = self.run_promote("--apply", expect=1, STUB_CURL_DOWN=":8443")
        self.assertIn("the dashboard does not answer on https://host.example-tailnet.invalid:8443/health", result.stderr)
        self.assertEqual("8", self.marker_step())

    def test_a_route_to_a_local_only_dashboard_refuses_and_names_the_front_door(self):
        self.dashboard_curl()
        result = self.run_promote("--apply", expect=1, STUB_CURL_ROUTE_CODE="403",
                                  STUB_CURL_ROUTE_BODY='{"error": "Untrusted dashboard host."}')
        self.assertIn("(HTTP 403, Untrusted dashboard host: the service runs a local-only configuration", result.stderr)
        self.assertEqual("8", self.marker_step())

    def test_an_unhealthy_dashboard_refuses_with_its_reason(self):
        self.dashboard_curl()
        result = self.run_promote("--apply", expect=1, STUB_CURL_CODE="503",
                                  STUB_CURL_BODY='{"service": "sd-dashboard", "ok": false, "error": "database is locked"}')
        self.assertIn("on http://127.0.0.1:8767/health (HTTP 503, unhealthy: database is locked)", result.stderr)
        self.assertEqual("8", self.marker_step())

    def test_a_healthy_body_on_a_failed_answer_is_no_answer(self):
        """codex: the body alone proves nothing; curl must succeed with HTTP 200."""
        self.dashboard_curl()
        for extra in ({"STUB_CURL_RC": "18"}, {"STUB_CURL_CODE": "503"}):
            with self.subTest(**extra):
                result = self.run_promote("--apply", expect=1, **extra)
                self.assertIn("the dashboard does not answer on http://127.0.0.1:8767/health", result.stderr)
                self.assertEqual("8", self.marker_step())

    def test_no_dashboard_route_sends_the_rerun_back_to_step_8_whose_sd_stage_adds_it(self):
        from tests.test_backbone import ROUTE_ABSENT
        self.dashboard_curl()
        self.fixture.serve_status.write_text(ROUTE_ABSENT)
        result = self.run_promote("--apply", expect=1)
        self.assertIn("the dashboard has no private route: tailscale serve https:8443 not 127.0.0.1:8767", result.stderr)
        self.assertEqual("8", self.marker_step())
        self.assertEqual([], self.calls("curl "))
        self.assertIn("tailscale serve --bg --https=8443 --set-path=/ http://127.0.0.1:8767", self.calls("serve --bg"))
        self.fixture.serve_status.write_text(ROUTE_PRESENT)
        self.run_promote("--apply")
        self.assertIsNone(self.marker_step())

    def test_a_serve_status_that_does_not_answer_is_no_answer(self):
        """A failed read is no answer, not a missing route: the marker stays and step 9 asks again."""
        self.dashboard_curl()
        result = self.run_promote("--apply", expect=1, STUB_SERVE_RC="1")
        self.assertIn("could not read tailscale serve status for the dashboard's route", result.stderr)
        self.assertEqual("9", self.marker_step())
        self.assertEqual([], self.calls("curl "))

    def test_the_seed_holds_every_nas_name_of_the_day(self):
        """codex pass: the hourly job takes the first free name of the UTC day, so each NAS name is held."""
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        today, yesterday = now.strftime("%Y-%m-%d"), (now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        for name in (f"{yesterday}.2", today, f"{today}.9"):
            (self.nas / "sd-backups-hourly" / name).mkdir(exist_ok=True)
            (self.nas / "sd-backups-hourly" / name / "backup-manifest.json").write_text("{}\n")
        self.run_promote("--apply")
        self.assertTrue((self.hourly / f"{today}.9" / "backup-manifest.json").exists(), "the restored snapshot was not copied")
        self.assertEqual([], list((self.hourly / today).iterdir()), "an earlier name is held by an empty folder")
        self.assertFalse((self.hourly / f"{yesterday}.2").exists(), "an earlier day was held")

    def test_hub_ready_names_a_marker_left_behind(self):
        self.write_marker(step=7)
        out = self.run_promote().stdout
        self.assertIn("NOT-READY promote stopped before its end", out)
        self.assertIn("names step 7", out)

    # The readiness lines --undo's slice adds (sd:4048).

    def test_hub_ready_refuses_checkouts_off_the_hub_pin(self):
        result = self.run_promote("--apply", expect=1, STUB_PACK_HEAD="c" * 40)
        self.assertIn(f"NOT-READY system at {'a' * 40} and pack at {'c' * 40}, not hub-pin's", result.stdout)
        self.assertIn("a hub-ready line is not ok; nothing moved", result.stderr)
        self.assertTrue(self.hub_json.exists())

    def test_hub_ready_names_a_missing_hub_pin_tag(self):
        self.assertIn("NOT-READY no hub-pin tag", self.run_promote(STUB_PIN="").stdout)

    def test_hub_ready_names_a_build_the_hub_refuses(self):
        out = self.run_promote(STUB_SATELLITE_LINE="  DIFFERS sd_db build: satellite 1, hub 2 — follow").stdout
        self.assertIn("NOT-READY sd_db build: satellite 1, hub 2", out)

    def test_a_dead_hub_leaves_the_build_unread_not_ok(self):
        out = self.run_promote(STUB_SATELLITE_LINE="  SKIP    sd hub did not answer").stdout
        self.assertIn("  --      the hub did not answer; the sd_db build was not compared", out)
        self.assertNotIn("sd_db build matches", out)

    def lane_repos(self):
        host = "satellite-one"  # the stubbed `hostname -s`, lower-cased
        return ("sd-db: ~/repos/a  git@github.com:owner-a/one.git  yes  local  hub  auto\n"
                f"sd-db: ~/repos/b b  https://github.com/owner-b/two  yes  local  {host}  auto\n"
                "sd-db: ~/repos/c  https://github.com/owner-c/three  yes  local  other-host  auto\n")

    def test_hub_ready_names_lane_repositories_the_gh_login_cannot_push(self):
        data = {"data": {"viewer": {"login": "fixture"}, "r0": {"viewerPermission": "WRITE"}, "r1": None}}
        result = self.run_promote("--apply", expect=1, STUB_REPOS=self.lane_repos(), STUB_GH_JSON=json.dumps(data))
        self.assertIn("NOT-READY gh login fixture cannot push to 1 lane repositories: owner-b/two", result.stdout)
        query = self.calls("gh api graphql")[0]
        self.assertIn('owner: "owner-a", name: "one"', query)
        self.assertNotIn("owner-c", query, "another machine's lane was asked for")

    def test_hub_ready_reads_push_access_for_every_lane_repository(self):
        data = {"data": {"viewer": {"login": "fixture"}, "r0": {"viewerPermission": "ADMIN"},
                         "r1": {"viewerPermission": "WRITE"}}}
        out = self.run_promote(STUB_REPOS=self.lane_repos(), STUB_GH_JSON=json.dumps(data)).stdout
        self.assertIn("  ok      gh login fixture pushes to all 2 lane repositories", out)

    def test_hub_ready_reads_the_remote_of_a_row_with_a_field_between_ci_and_the_lane_host(self):
        """The remote is field 2 whatever the row's length: a github_issues field must not move it."""
        rows = ("sd-db: ~/repos/a  git@github.com:owner-a/one.git  yes  local  no  hub  auto\n"
                "sd-db: ~/repos/c  https://github.com/owner-c/three  yes  local  no  other-host  auto\n")
        data = {"data": {"viewer": {"login": "fixture"}, "r0": {"viewerPermission": "WRITE"}}}
        out = self.run_promote(STUB_REPOS=rows, STUB_GH_JSON=json.dumps(data)).stdout
        self.assertIn("  ok      gh login fixture pushes to all 1 lane repositories", out)
        self.assertIn('owner: "owner-a", name: "one"', self.calls("gh api graphql")[0])

    def test_a_gh_that_does_not_answer_is_not_ok(self):
        out = self.run_promote(STUB_REPOS=self.lane_repos(), STUB_GH_JSON="").stdout
        self.assertIn("  --      gh api did not answer; push access not checked", out)
        self.assertNotIn("  ok      gh", out)

    def test_a_repository_list_the_dead_hub_cannot_give_is_unread_not_refused(self):
        """The gh line reads the registry from the hub promote replaces; no answer is `--`, never NOT-READY."""
        out = self.run_promote(STUB_REPOS=self.lane_repos(), STUB_REPO_DEAD="1").stdout
        self.assertIn("  --      the repository list was not read from the hub; gh push access not checked", out)
        self.assertNotIn("NOT-READY gh", out)

    def test_hub_ready_refuses_an_unset_notify_email_channel(self):
        (self.config / "notify/.env").write_text("NOTIFY_EMAIL_TO=change-me@example.test\n")
        result = self.run_promote("--apply", expect=1)
        self.assertIn("NOT-READY notify's email channel lacks NOTIFY_EMAIL_TO EMAIL_FROM", result.stdout)
        self.assertTrue(self.hub_json.exists())

    def test_an_unreadable_ntfy_token_does_not_stop_promotion(self):
        """The probe asks only whether values are set; it never reads a
        secret, so a store outage cannot abort a failover (sd:11312 review)."""
        for name in ("op", "security"):
            write_stub(self.fixture.stubs, name, "exit 1\n")
        (self.config / "notify/.env").write_text(
            "NOTIFY_EMAIL_TO=ops@example.test\nEMAIL_FROM=hub@example.test\n"
            "NTFY_TOKEN=@secret:notify-ntfy-token\n")
        out = self.run_promote().stdout
        self.assertIn("  ok      notify's email channel is set", out)

    def test_a_notify_with_ntfy_and_no_email_is_ready(self):
        """sd:4683 (d): a machine that keeps ntfy and drops email is ready; a
        placeholder topic is no channel."""
        (self.config / "notify/.env").write_text("NTFY_TOPIC=example-topic\n#NOTIFY_EMAIL_TO=ops@example.test\n")
        out = self.run_promote().stdout
        self.assertIn("  ok      notify reaches you by ntfy; email is off here\n", out)
        self.assertNotIn("NOT-READY", out)
        (self.config / "notify/.env").write_text("NTFY_TOPIC=change-me\n")
        out = self.run_promote().stdout
        self.assertIn("NOT-READY notify's email channel lacks NOTIFY_EMAIL_TO EMAIL_FROM", out)
        self.assertNotIn("by ntfy", out)


# A share that stalls: ls, du and test hang on any path under $STUB_STALL, as
# an SMB root did for 2 h in machine-setup-update-nightly (sd:4786); every
# other path gets the real command. test runs as the shell's builtin here.
# fixture_config.STALL says how a stall ends.
STALL = (fixture_config.STALL + 'case "$*" in *"${STUB_SLOW:-//}"*) sleep 2 ;; esac\n'
         'case "$*" in *"$STUB_STALL"*) stall ;; esac\n')
STALL_BOUND = fixture_config.STALL_BOUND
STALL_STUBS = {"ls": STALL + 'exec "$STUB_REAL_LS" "$@"\n',
               "du": STALL + 'exec "$STUB_REAL_DU" "$@"\n',
               "test": STALL + 'test "$@"\n'}


class StalledShare(PromoteCase):
    """Every hub-ready probe of a backup root or a NAS pair ends within its
    bound in an unattended run, and a stall is no answer: never ok, an empty
    folder or a size of zero. A stall of a probe promote needs is NOT-READY,
    so promote and the drill refuse; elsewhere it reads `--`, as a read
    failure did before (sd:4786 review round 1)."""

    def setUp(self):
        super().setUp()
        for name, body in STALL_STUBS.items():
            write_stub(self.fixture.stubs, name, body)

    def hub_ready(self, stall, **extra):
        """promote's dry run, which prints hub-ready, unattended: stdin is no terminal."""
        env = self.fixture.env(**self.promote_env(
            STUB_STALL=stall, STUB_REAL_LS=shutil.which("ls"), STUB_REAL_DU=shutil.which("du"),
            MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND), ST_BOUNDED_GRACE="1", **extra))
        try:
            result = subprocess.run([str(SCRIPT), "promote"], env=env, capture_output=True, text=True,
                                    cwd=str(self.tmp), stdin=subprocess.DEVNULL, timeout=60)
        except subprocess.TimeoutExpired:
            self.fail(f"hub-ready did not end within its bound while {stall} stalls")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout

    def test_a_slow_probe_that_answers_is_no_stall(self):
        """A loaded machine slows a probe that answers: it reads ok, never a
        timeout. The gate read the hourly root's parent as timed out at
        load 44 (sd:6157); STUB_SLOW stands in for the load."""
        out = self.hub_ready(str(self.tmp / "nothing-stalls-here"), STUB_SLOW=str(self.hourly.parent))
        self.assertIn(f"  ok      hourly backup root: {self.hourly}\n", out)
        self.assertNotIn("NOT-READY", out)

    def test_a_stalled_backup_root_reads_not_readable_now(self):
        hourly = self.nas / "sd-backups-hourly"
        out = self.hub_ready(str(hourly))
        self.assertIn(f"  --      backup root not readable now: {hourly}; its listing timed out\n", out)
        self.assertNotIn(f"ok      backup root readable: {hourly}", out)
        self.assertIn(f"  ok      backup root readable: {self.nas}/sd-backups\n", out)
        self.assertNotIn("NOT-READY", out)

    def test_every_backup_root_stalled_is_not_ready(self):
        """No root answered, so there is no snapshot to restore: promote and the
        drill refuse before they move anything, as for a root that cannot be read."""
        out = self.hub_ready(str(self.nas))
        for root in ("sd-backups-hourly", "sd-backups"):
            self.assertIn(f"  NOT-READY backup root not readable: {self.nas}/{root}; its listing timed out\n", out)
        self.assertIn(f"  NOT-READY no backup root answered in {STALL_BOUND}s; no dated snapshot read\n", out)
        self.assertNotIn("ok      backup root readable", out)
        self.assertNotIn("ok      free disk", out)

    def test_a_stalled_nas_pair_is_not_compared(self):
        share = self.tmp / "share"
        (share / "sd-backups/2026-10-13.1").mkdir(parents=True)
        (share / "Photos").mkdir()
        local = self.tmp / "local-nightly"
        (local / "sd-backups").mkdir(parents=True)
        (self.config / "mirror-sync").mkdir(exist_ok=True)
        conf = self.config / "mirror-sync/mirrors-nas.conf"
        for pair, stall, side in ((f"{local}|{share}", share, share), (f"{share}|{local}", share, share)):
            with self.subTest(pair=pair):
                conf.write_text(pair + "\n")
                out = self.hub_ready(str(stall))
                self.assertIn(f"  --      mirrors-nas.conf: {side} not readable now; its folders were not compared\n", out)
                self.assertNotIn("ok      mirrors-nas.conf", out)
                self.assertNotIn("NOT-READY", out)

    def test_a_stalled_existence_probe_is_not_compared(self):
        """Both listings answer; the source's -e probe of each name stalls."""
        share = self.tmp / "share"
        (share / "Photos").mkdir(parents=True)
        local = self.tmp / "local-nightly"
        local.mkdir()
        (self.config / "mirror-sync").mkdir(exist_ok=True)
        (self.config / "mirror-sync/mirrors-nas.conf").write_text(f"{local}|{share}\n")
        write_stub(self.fixture.stubs, "sh", fixture_config.STALL
                   + 'case "$*" in *"$STUB_STALL_SH"*) stall ;; esac\nexec /bin/sh "$@"\n')
        out = self.hub_ready(str(self.tmp / "nothing-stalls-here"), STUB_STALL_SH=str(local))
        self.assertIn(f"  --      mirrors-nas.conf: {local} not readable now; its folders were not compared\n", out)
        self.assertNotIn("mirrors-nas.conf: " + str(share) + " holds", out)
        self.assertNotIn("NOT-READY", out)

    def test_a_stalled_du_is_not_ready(self):
        """Without the size the free disk is unchecked: restore could fill it."""
        newest = self.nas / "sd-backups-hourly" / "2026-10-14.5"
        out = self.hub_ready(str(newest))
        self.assertIn(f"  NOT-READY the size of {newest} was not read in time (du timed out), so the free disk is not checked\n", out)
        self.assertNotIn("ok      free disk", out)
        self.assertEqual(1, out.count("NOT-READY"), out)

    def test_a_stalled_hourly_root_parent_is_not_ready(self):
        """Promote seeds the hourly root at step 6, after the restore."""
        parent = self.hourly.parent
        out = self.hub_ready(str(parent))
        self.assertIn(f"  NOT-READY the hourly backup root's parent not readable: {self.hourly}; its test timed out\n", out)
        self.assertNotIn("ok      hourly backup root", out)
        self.assertNotIn("parent is missing", out)
        self.assertEqual(1, out.count("NOT-READY"), out)

    def test_a_parent_test_that_fails_otherwise_is_not_ready(self):
        """Only exit 1 says missing; another failure of the probe is no
        answer, and promote needs the answer."""
        write_stub(self.fixture.stubs, "test", 'case "$*" in *"$STUB_STALL"*) exit 2 ;; esac\ntest "$@"\n')
        out = self.hub_ready(str(self.hourly.parent))
        self.assertIn(f"  NOT-READY the hourly backup root's parent not readable: {self.hourly}; its test exited 2\n", out)
        self.assertNotIn("parent is missing", out)
        self.assertEqual(1, out.count("NOT-READY"), out)



# A probe outside hub-ready that stalls: each stub hangs when its arguments
# hold the path in its own variable, and passes every other call to the real
# command. `test` runs as the shell's builtin; `sh` stalls rm_target's child;
# python3 stalls hold_names, from the STUB_STALL_PY_FROM-th matching call on
# (the first by default). A call whose arguments hold $STUB_SLOW answers 4 s
# late, past the 3 s bound these cases had: a loaded machine (sd:6253).
SLOW = fixture_config.STALL + 'case "$*" in *"${STUB_SLOW:-//}"*) sleep 4 ;; esac\n'
STEP_STALL_STUBS = {
    "test": SLOW + 'case "$*" in *"${STUB_STALL_TEST:-//}"*) stall ;; esac\ntest "$@"\n',
    "cp": SLOW + 'case "$*" in *"${STUB_STALL_CP:-//}"*) stall ;; esac\nexec /bin/cp "$@"\n',
    "sh": SLOW + 'case "$*" in *"${STUB_STALL_SH:-//}"*) stall ;; esac\nexec /bin/sh "$@"\n',
    "python3": SLOW + 'case "$*" in *"${STUB_STALL_PY:-//}"*)\n'
               '  n=$(( $(cat "$STUB_LOG.py" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_LOG.py"\n'
               '  [ "$n" -lt "${STUB_STALL_PY_FROM:-1}" ] || stall ;;\nesac\n'
               'exec "$STUB_REAL_PYTHON3" "$@"\n',
}


def stall_steps(case):
    """Put STEP_STALL_STUBS on the case's PATH."""
    for name, body in STEP_STALL_STUBS.items():
        write_stub(case.fixture.stubs, name, body)


def run_stalled(case, *args, expect=1, **extra):
    """promote, unattended (stdin is no terminal), with every bound at
    STALL_BOUND. A run that outlives 90 s did not end at its bound."""
    env = case.fixture.env(**case.promote_env(
        MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND), ST_BOUNDED_GRACE="1", STUB_REAL_PYTHON3=REAL_PYTHON3,
        **extra))
    try:
        result = subprocess.run([str(SCRIPT), "promote", *args], env=env, capture_output=True, text=True,
                                cwd=str(case.tmp), stdin=subprocess.DEVNULL, timeout=90)
    except subprocess.TimeoutExpired:
        case.fail("promote did not end within its bound while a share stalls")
    case.assertEqual(expect, result.returncode, result.stdout + result.stderr)
    return result


REAL_PYTHON3 = shutil.which("python3")


class StalledShareInSteps(PromoteCase):
    """Every share probe in promote's steps ends within its bound in an
    unattended run, and a timeout refuses and moves nothing more: never an
    empty folder, a path that is not there or a restore (sd:4816)."""

    def setUp(self):
        super().setUp()
        stall_steps(self)
        self.aside = self.hub_json.parent / "hub.json.promoted-20261014T090000Z"
        self.snapshot = self.nas / "sd-backups-hourly/2026-10-14.5"

    def write_marker(self, **fields):
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        base = {"hub": HUB, "port": self.port}
        self.marker.write_text("".join(f"{k}={v}\n" for k, v in {**base, **fields}.items()))

    def restored(self):
        """Killed after step 5: hub.json aside, the database here, the marker at 6."""
        self.hub_json.rename(self.aside)
        self.fixture.db.parent.mkdir(parents=True)
        self.fixture.db.write_text("")
        self.write_marker(step=6, moved=self.aside, snapshot=self.snapshot)

    def test_a_stalled_restore_restores_nothing_and_puts_hub_json_back(self):
        self.write_marker(step=4)
        result = run_stalled(self, "--apply", STUB_RESTORE_HANG="1")
        self.assertIn("restore --newest failed (exit 124); nothing restored", result.stderr)
        self.assertTrue(self.hub_json.exists())
        self.assertEqual([], self.moved())
        self.assertIsNone(self.marker_step())
        self.assertEqual([], self.installed())

    def test_a_stalled_hourly_parent_seeds_nothing(self):
        self.restored()
        result = run_stalled(self, "--apply", STUB_STALL_TEST=str(self.hourly.parent))
        self.assertIn(f"the hourly backup root's parent did not answer (exit 124): {self.hourly}", result.stderr)
        self.assertNotIn("names no local root", result.stderr)
        self.assertEqual("6", self.marker_step())
        self.assertFalse(self.hourly.exists())

    def test_a_stalled_seed_probe_copies_nothing(self):
        self.restored()
        self.hourly.mkdir()
        seeded = self.hourly / "2026-10-14.5"
        result = run_stalled(self, "--apply", STUB_STALL_TEST=str(seeded))
        self.assertIn(f"the seed {seeded} did not answer (exit 124); rerun", result.stderr)
        self.assertFalse(seeded.exists())
        self.assertEqual("6", self.marker_step())

    def test_a_stalled_seed_target_deletes_and_copies_nothing(self):
        self.restored()
        self.hourly.mkdir()
        part = self.hourly / "2026-10-14.5.seeding"
        part.mkdir()
        result = run_stalled(self, "--apply", STUB_STALL_SH=str(part))
        self.assertIn(f"{part}: where it lies was not read in time (exit 124)", result.stderr)
        self.assertIn(f"will not delete {part}", result.stderr)
        self.assertTrue(part.exists())
        self.assertFalse((self.hourly / "2026-10-14.5").exists())
        self.assertEqual("6", self.marker_step())

    def test_a_stalled_seed_copy_stops_and_a_rerun_copies_again(self):
        self.restored()
        result = run_stalled(self, "--apply", STUB_STALL_CP=str(self.snapshot))
        self.assertIn("could not copy", result.stderr)
        self.assertFalse((self.hourly / "2026-10-14.5").exists())
        self.assertEqual("6", self.marker_step())
        # The share answers again: the part copy goes and the seed is whole.
        run_stalled(self, "--apply", expect=0)
        self.assertTrue((self.hourly / "2026-10-14.5" / "backup-manifest.json").exists())
        self.assertFalse((self.hourly / "2026-10-14.5.seeding").exists())
        self.assertIsNone(self.marker_step())

    def test_a_slow_step_that_answers_is_no_stall(self):
        """A loaded machine slows a seed copy that answers: the seed is
        whole, never a copy cut off at the bound (sd:6253)."""
        self.restored()
        run_stalled(self, "--apply", expect=0, STUB_SLOW=str(self.snapshot))
        self.assertTrue((self.hourly / "2026-10-14.5" / "backup-manifest.json").exists())
        self.assertIsNone(self.marker_step())

    def test_a_stalled_hold_at_the_seed_stops_at_step_6(self):
        self.restored()
        result = run_stalled(self, "--apply", STUB_STALL_PY=str(self.nas))
        self.assertIn("could not hold the NAS snapshot names", result.stderr)
        self.assertIn("(exit 124)", result.stderr)
        self.assertEqual("6", self.marker_step())
        self.assertEqual([], self.installed())
        # Names held before the bound are empty folders the rerun makes anyway.
        run_stalled(self, "--apply", expect=0)
        self.assertIsNone(self.marker_step())

    def test_a_stalled_hold_after_the_report_keeps_the_marker(self):
        """The hold step lists the NAS again after the report: no answer is
        no hold, so the marker stays and the NAS copies keep refusing."""
        self.restored()
        result = run_stalled(self, "--apply", STUB_STALL_PY=str(self.nas), STUB_STALL_PY_FROM="2")
        self.assertIn("hub failover report", result.stdout)
        self.assertIn("could not hold the NAS snapshot names", result.stderr)
        self.assertIn("(exit 124)", result.stderr)
        self.assertIsNotNone(self.marker_step())


class StandbyStatus(PromoteCase):
    """sd:9638: status skips hub-ready on a satellite that is no standby.

    The shared jobs folder is the config clone every machine holds, so the
    hub's own role jobs sit there on a satellite that is no standby. A
    standby is told apart by what promote reads as its own: a role job file
    in a folder other than the shared one, or an hourly job that names a
    local root. Every other case shows the full block.
    """

    HOST = "standby-host"
    JOB = 'JOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n'

    def setUp(self):
        super().setUp()
        # status's macos stage reads preferences; none bear on hub-ready.
        write_stub(self.fixture.stubs, "defaults", "exit 1\n")
        self.jobs = self.config / "cron-jobs" / "jobs"

    def no_standby(self):
        """As a satellite that is no standby: the shared folder holds the
        hub's role jobs, its hourly job names no local root, and the
        builder jobs are missing."""
        (self.jobs / "sd-db-backup-hourly.job").write_text(self.JOB)
        for job in ("night-build", "build-dispatch"):
            (self.jobs / f"{job}.job").unlink()

    def run_status(self, **extra):
        return self.fixture.run("status", **self.promote_env(CRON_JOBS_HOST=self.HOST, **extra)).stdout

    def assert_full_block(self, out):
        self.assertNotIn("not a standby", out)
        self.assertIn("names hub.example.test", out)

    def test_a_host_with_no_hub_role_job_file_reports_one_line(self):
        self.no_standby()
        out = self.run_status()
        block = out.split("== hub-ready", 1)[1].split("\n\n", 1)[0]
        self.assertIn("skip    not a standby", block, out)
        self.assertNotIn("NOT-READY", out)

    def test_a_host_with_a_hub_role_job_file_checks_the_full_block(self):
        self.no_standby()
        host = self.jobs / self.HOST
        host.mkdir()
        (host / "offsite-verify.job").write_text(self.JOB)
        self.assert_full_block(self.run_status())

    def test_a_role_job_in_an_extra_dir_checks_the_full_block(self):
        self.no_standby()
        extra = self.tmp / "extra-jobs"
        extra.mkdir()
        (extra / "shadow-sync-hourly.job").write_text(self.JOB)
        self.assert_full_block(self.run_status(CRON_JOBS_EXTRA_DIRS=str(extra)))

    def test_shared_role_jobs_with_a_local_hourly_root_check_the_full_block(self):
        """The review's case: a standby set up with its role jobs in the
        shared folder, its hourly job naming a local root (the fixture's)."""
        for job in ("night-build", "build-dispatch"):
            (self.jobs / f"{job}.job").unlink()
        out = self.run_status()
        self.assert_full_block(out)
        self.assertIn("NOT-READY no job file night-build.job", out)

    def shared_default(self):
        """The shared hourly job file names a built-in root, on a disk this
        machine need not have, unless a machine sets its own (sd:16208)."""
        self.no_standby()
        (self.jobs / "sd-db-backup-hourly.job").write_text(
            'SD_DB_BACKUP_HOURLY_DESTINATION="${SD_DB_BACKUP_HOURLY_DESTINATION:-/Volumes/absent-disk/sd-backups}"\n'
            + self.JOB)

    def test_the_shared_files_default_root_is_no_choice_of_this_machine(self):
        self.shared_default()
        for env in (None, "", "OTHER=1\nSD_DB_BACKUP_HOURLY_DESTINATION=\n"):
            with self.subTest(env=env):
                if env is not None:
                    (self.config / "cron-jobs/.env").write_text(env)
                out = self.run_status()
                self.assertIn("skip    not a standby", out)
                self.assertNotIn("NOT-READY", out)

    def test_a_root_this_machine_sets_checks_the_full_block(self):
        """Set in the environment or the cron-jobs .env, with its disk absent, or as the default itself."""
        self.shared_default()
        for root in ("/Volumes/other-absent-disk/sd-backups", "/Volumes/absent-disk/sd-backups"):
            with self.subTest(root=root, by="environment"):
                self.assert_full_block(self.run_status(SD_DB_BACKUP_HOURLY_DESTINATION=root))
            with self.subTest(root=root, by=".env"):
                env = self.config / "cron-jobs/.env"
                env.write_text(f"SD_DB_BACKUP_HOURLY_DESTINATION={root}\n")
                self.assert_full_block(self.run_status())
                env.unlink()

    def test_an_unreadable_host_folder_checks_the_full_block(self):
        self.no_standby()
        host = self.jobs / self.HOST
        host.mkdir()
        host.chmod(0)
        self.addCleanup(host.chmod, 0o755)
        self.assert_full_block(self.run_status())

    def test_an_hourly_job_that_cannot_be_read_checks_the_full_block(self):
        """An hourly job file that does not source to its end, or exits 0
        before the reader's check, may name a local root;
        an empty value read from it is no proof that it does not. bash 5
        goes on after a failed `.` where set -e is off, so the script runs
        under it too, not only under /bin/sh."""
        hourly = self.jobs / "sd-db-backup-hourly.job"
        root = 'SD_DB_BACKUP_HOURLY_DESTINATION="$HOME/sd-backups-hourly"\n'
        shells = sorted({"/bin/sh"} | {p for p in map(shutil.which, ("bash", "dash")) if p})
        for case in ("unreadable", "failed command", "early exit 0"):
            for sh in shells:
                with self.subTest(case=case, sh=sh):
                    if hourly.exists():
                        hourly.chmod(0o644)
                    for job in ("night-build", "build-dispatch"):
                        (self.jobs / f"{job}.job").write_text(self.JOB)
                    self.no_standby()
                    if case == "failed command":
                        hourly.write_text(self.JOB + 'SD_DB_BACKUP_HOURLY_DESTINATION="$(false)"\n')
                    elif case == "early exit 0":
                        # Ends the reader's child with 0 before its check:
                        # no proof the file names no root.
                        hourly.write_text(self.JOB + "exit 0\n" + root)
                    else:
                        hourly.write_text(self.JOB + root)
                        hourly.chmod(0)
                        self.addCleanup(hourly.chmod, 0o644)
                    env = self.fixture.env(**self.promote_env(CRON_JOBS_HOST=self.HOST))
                    out = subprocess.run([sh, str(SCRIPT), "status"], env=env, capture_output=True,
                                         text=True, check=False).stdout
                    self.assert_full_block(out)

    def test_promote_still_checks_a_host_that_is_no_standby(self):
        self.no_standby()
        out = self.run_promote(CRON_JOBS_HOST=self.HOST).stdout
        self.assert_full_block(out)


class HubRole(unittest.TestCase):
    """The agents and cron stages add the hub-role labels only for the holder."""

    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.destroy)
        f = self.fixture
        self.tmp = pathlib.Path(f.tmp.name)
        (f.state / "profile").write_text("work\n")
        self.config = fixture_config.copy_config(self.tmp)
        self.log = self.tmp / "stub.log"
        self.fence = self.tmp / "fence"
        write_stub(f.stubs, "tailscale", TAILSCALE_STUB)
        write_stub(f.stubs, "launchctl", LAUNCHCTL_STUB)
        fixture_config.seal(self, f.stubs)
        (f.pack / "bin").mkdir()
        link_sd_lib(f.pack)
        write_stub(f.pack / "bin", "sd", SD_DB_STUB)
        f.db.parent.mkdir(parents=True)
        f.db.write_text("")
        (f.home / "Library/LaunchAgents").mkdir(parents=True)
        jobs = self.config / "cron-jobs" / "jobs"
        jobs.mkdir(parents=True)
        for job in ROLE_JOBS + ["mirror-sync-nightly"]:
            (jobs / f"{job}.job").write_text('JOB_SCHEDULE="50 * * * *"\nJOB_COMMAND="true"\n')

    def update(self, stage, fence):
        self.fence.write_text(fence + "\n")
        result = self.fixture.run("update", stage, "--apply", **fixture_config.env(self.config),
                                  STUB_LOG=self.log, STUB_FENCE=self.fence)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def installed(self):
        return role_plists(self.fixture.home / "Library/LaunchAgents")

    def test_no_hub_role_label_goes_in_before_the_fence_reads_holder(self):
        """The 7 to 8 order: elsewhere, unknown and off all install nothing."""
        for fence in ("elsewhere", "unknown", "off"):
            with self.subTest(fence=fence):
                self.update("agents", fence)
                self.update("cron", fence)
                self.assertEqual([], self.installed())

    def test_the_holder_gets_the_role_but_the_icloud_mirror(self):
        """The fixture's step copies keep their own calendars, so the
        backup runner waits and is not installed (sd:13704); its steps
        run on those calendars."""
        self.update("agents", "holder")
        self.update("cron", "holder")
        self.assertEqual(sorted(ROLE_AGENTS + [f"{PREFIX}.cron.{j}" for j in INSTALLED_ROLE_JOBS]),
                         self.installed())

    def test_the_live_hub_asks_no_fence(self):
        """A hub profile with no hub.json and no satellite: every stage runs as before the role existed."""
        (self.fixture.state / "profile").write_text("personal\n")
        for stage in ("sd", "cron", "agents", "satellite"):
            with self.subTest(stage=stage):
                self.update(stage, "holder")
                self.assertFalse(pathlib.Path(f"{self.log}.fences").exists(), f"the {stage} stage asked the fence")

    def test_a_demoted_hub_profile_says_so_and_builds_no_database(self):
        """Between demotion and take-back: hub profile, hub.json, no database. Not the hub's EXTRA, no init."""
        (self.fixture.state / "profile").write_text("personal\n")
        self.fixture.db.unlink()
        hub_json = self.fixture.home / ".config/sd/hub.json"
        hub_json.parent.mkdir(parents=True)
        hub_json.write_text(json.dumps({"hub": HUB, "port": 8769}))
        out = self.update("sd", "elsewhere")
        self.assertIn("this hub profile is demoted", out)
        self.assertNotIn("remove it", out)
        self.assertEqual([], [line for line in self.log.read_text().splitlines() if line == "init"]
                         if self.log.exists() else [])

    def test_a_demotion_cut_after_hub_json_writes_nothing(self):
        """sd:5986: the README's demotion copies hub.json in first, then moves
        the database aside. Cut between the two: no init, no role label, the
        database as it was, and the sd stage names step 2, not hub.json's removal."""
        (self.fixture.state / "profile").write_text("personal\n")
        self.fixture.db.write_text("stale records\n")
        hub_json = self.fixture.home / ".config/sd/hub.json"
        hub_json.parent.mkdir(parents=True)
        hub_json.write_text(json.dumps({"hub": HUB, "port": 8769}))
        out = self.update("sd", "elsewhere")
        for stage in ("agents", "cron"):
            self.update(stage, "elsewhere")
        self.assertIn(f"to demote this hub, move {self.fixture.db} to sd.db.demoted-<date> next", out)
        self.assertEqual("stale records\n", self.fixture.db.read_text())
        self.assertTrue(hub_json.exists())
        self.assertEqual([], self.installed())
        self.assertNotIn("init", self.log.read_text().splitlines() if self.log.exists() else [])

    def test_doctor_checks_the_sd_pieces_on_a_promoted_satellite(self):
        """sd:4648: the holder, not the profile, decides; a satellite still skips them."""
        env = dict(**fixture_config.env(self.config), STUB_LOG=self.log, STUB_FENCE=self.fence)
        self.fence.write_text("holder\n")
        out = self.fixture.run("doctor", "sd", **env).stdout
        self.assertNotIn("sd pieces not checked", out)
        self.assertIn(f"database {self.fixture.db}", out)
        self.fence.write_text("elsewhere\n")
        self.assertIn("sd pieces not checked", self.fixture.run("doctor", "sd", **env).stdout)

    def test_a_satellite_profile_still_holds_the_role_once_promoted(self):
        """A `<profile>.satellite` file keeps is_satellite true after hub.json moved."""
        (self.config / "machine-setup/profiles/work.satellite").write_text(f"{HUB}:8769\n")
        out = self.update("agents", "holder")
        self.assertNotIn("SKIP", out)
        self.assertIn(f"{PREFIX}.sd-serve", self.installed())
        sat = self.update("satellite", "holder")
        self.assertIn("this machine holds the hub role", sat)

    def test_the_role_stays_off_while_hub_json_is_here(self):
        hub_json = self.fixture.home / ".config/sd/hub.json"
        hub_json.parent.mkdir(parents=True)
        hub_json.write_text(json.dumps({"hub": HUB, "port": 8769}))
        self.update("agents", "holder")
        self.assertEqual([], self.installed())
        self.assertNotIn("fence", self.log.read_text() if self.log.exists() else "")


if __name__ == "__main__":
    unittest.main()
