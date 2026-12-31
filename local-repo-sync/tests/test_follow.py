"""Tests for `repo-sync.sh follow` and the hub-pin tag a hub refresh pushes (sd:3100).

After a refresh with no failure, the hub pushes one annotated tag, `hub-pin`,
to the system origin: it names the pinned system sha, and its message carries
`pack=<sha>`. A satellite, which `$HOME/.config/sd/hub.json` marks, fetches
that tag with `follow`, fetches the pack sha from the pack origin, drains its
own lanes, and moves both checkouts to exactly that pair, never to origin's
default branch. Each origin is a local bare repository; the lane root, `sd`
and the pack's `bin/sd` are the fixtures of `test_refresh_drain.py`.

Each case names its kind, as in `test_repo_sync.py`. A NEW case was written
before `follow` and the push existed and seen to fail against the script
without them; a PIN case keeps behaviour the change had to preserve.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unittest

FOLDER = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FOLDER / "tests"))
from test_pinned import DASHBOARD, SERVE  # noqa: E402
from test_refresh_drain import GATE_NEW_HOLDER_EACH_CALL, HOSTED_RUNNER, DrainFixture  # noqa: E402

#: The grade of a failed follow that moved nothing (sd:6030).
SAFE = "SD_REPORT_ATTENTION: data safe, one step failed: follow"


# For the make stub: record the HEAD each `make -C <dir> setup` ran at, and
# fail the first call only, as a pack setup that breaks at the hub's pin.
FAIL_FIRST_SETUP = ('git -C "$2" rev-parse HEAD >> "$MAKE_LOG.heads"; '
                    'if [ -e "$MAKE_LOG.failed" ]; then MAKE_RC=0; '
                    'else : > "$MAKE_LOG.failed"; MAKE_RC=1; fi')

# For the make stub: the pack's provisioning guard (sd:3218). `make setup`
# installs sd_db from the system checkout at SD_SYSTEM_CHECKOUT and records
# its HEAD in $MAKE_LOG.installed, but refuses, as bin/sd_install.py does, a
# system HEAD that is an ancestor of the sha installed.
GUARD_SETUP = ('s_head=$(git -C "$SD_SYSTEM_CHECKOUT" rev-parse HEAD); '
               's_inst=$(cat "$MAKE_LOG.installed"); '
               'if [ "$s_head" != "$s_inst" ] '
               '&& git -C "$SD_SYSTEM_CHECKOUT" merge-base --is-ancestor "$s_head" "$s_inst"; then '
               'echo "preserving installed sd_db $s_inst: $s_head is an ancestor of it"; MAKE_RC=1; '
               'else echo "$s_head" > "$MAKE_LOG.installed"; fi')


# For machine-setup.sh in the fixture's system checkout (sd:3168): log the
# arguments of each run, run UPDATE_HOOK, exit UPDATE_RC. A run of every
# stage, or of cron or agents, reinstalls the follow job's own LaunchAgent:
# launchd boots the job out, so the stub ends as a TERMed process does. A
# dry run ends with the line the real stage prints once it has checked the
# end state (PROOF); a hook that exits first leaves it out.
PROOF = {"bin": "  PATH         on PATH", "satellite": "  ok      sd_db 0.1 build 0123abcd matches the hub's"}
MACHINE_SETUP_STUB = ('[ -z "$UPDATE_LOG" ] || printf \'%s\\n\' "$*" >> "$UPDATE_LOG"\n'
                      'case "$2" in --apply|cron|agents) echo bootout >> "$UPDATE_LOG"; exit 143 ;; esac\n'
                      '[ -z "$UPDATE_HOOK" ] || eval "$UPDATE_HOOK"\n'
                      'if [ "$3" != --apply ]; then case "$2" in\n'
                      f'  bin) echo "{PROOF["bin"]}" ;;\n'
                      f'  satellite) echo "{PROOF["satellite"]}" ;;\n'
                      'esac; fi\n'
                      'exit "${UPDATE_RC:-0}"\n')


# For agent-prompt.sh in the fixture's system checkout (sd:3262): log the
# arguments of each run, run PROMPT_HOOK, exit PROMPT_RC.
AGENT_PROMPT_STUB = ('[ -z "$PROMPT_LOG" ] || printf \'%s\\n\' "$*" >> "$PROMPT_LOG"\n'
                     '[ -z "$PROMPT_HOOK" ] || eval "$PROMPT_HOOK"\n'
                     'exit "${PROMPT_RC:-0}"\n')
SHARED_MD = "local-agent-prompt/prompt/shared.md"

# What the real `refresh --apply` prints for a target edited in place.
PROMPT_DIFFERS = ("echo '  DIFFERS claude /home/.claude/CLAUDE.md — block edited in place; keep it with'; "
                  "echo \"          'capture claude --apply', or discard it with 'refresh --force'\"")


# The pack's `bin/sd db fence` (sd:4010): logs each call to FENCE_LOG,
# prints FENCE_LINE, and exits FENCE_RC (0, the holder, when unset).
FENCE_STUB = ('#!/bin/sh\n[ "$*" = "db fence" ] || exit 2\n'
              '[ -z "${FENCE_LOG:-}" ] || echo fence >> "$FENCE_LOG"\n'
              'echo "${FENCE_LINE:-holder: this machine holds the hub role}"\n'
              'exit "${FENCE_RC:-0}"\n')


# satellite_refresh.py (sd:5108): the request check follow asks first on a
# satellite. Exits SATELLITE_REFRESH_RC, 1 (nothing pending) when unset;
# test_satellite_refresh.py runs the real one against a real database.
SATELLITE_REFRESH_STUB = 'import os, sys\nsys.exit(int(os.environ.get("SATELLITE_REFRESH_RC", "1")))\n'
# satellite_tiles.py's stand-in (pack sd:6387): exits SATELLITE_TILES_RC, 0
# (nothing asked) when unset, with SATELLITE_TILES_ERR on stderr;
# test_satellite_tiles.py runs the real one against a real database.
SATELLITE_TILES_STUB = ('import os, sys\nsys.stderr.write(os.environ.get("SATELLITE_TILES_ERR", ""))\n'
                        'sys.exit(int(os.environ.get("SATELLITE_TILES_RC", "0")))\n')


class FollowFixture(DrainFixture):
    def __init__(self):
        super().__init__()
        (self.folder / "satellite_refresh.py").write_text(SATELLITE_REFRESH_STUB)
        (self.folder / "satellite_tiles.py").write_text(SATELLITE_TILES_STUB)
        # The hub's plugin step (sd:15527): no plugin is registered here;
        # test_plugin_update.py runs the pinned pack's real `sd plugin`.
        shutil.copy(FOLDER / "plugin_update.py", self.folder / "plugin_update.py")
        sd = self.sd_pack / "bin" / "sd"
        sd.write_text(sd.read_text().replace(
            "#!/bin/sh\n", "#!/bin/sh\n[ \"$*\" != 'plugin list --json' ] || { echo '[]'; exit 0; }\n", 1))

    def satellite(self):
        config = self.tmp / "home" / ".config" / "sd"
        config.mkdir(parents=True, exist_ok=True)
        (config / "hub.json").write_text(json.dumps({"hub": "hub.example.test", "port": 8769}))

    def system_repo(self, rel="a/system"):
        repo = self.repo(rel)
        bodies = {"local-repo-sync/repo-sync.sh": "",
                  "local-machine-setup/machine-setup.sh": MACHINE_SETUP_STUB,
                  "local-agent-prompt/agent-prompt.sh": AGENT_PROMPT_STUB,
                  SHARED_MD: "shared rules\n"}
        for path, body in bodies.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            self.commit(repo, path, body, f"add {path}")
        self.git(repo, "push", "-q", "origin", "main")
        return repo

    def pack_repo(self, rel="a/pack"):
        pack = self.repo(rel)
        (pack / "bin").mkdir()
        self.commit(pack, "bin/sd_install.py", "", "installer")
        # `sd db fence` (sd:4010): FENCE_RC, 0 when unset, with its line.
        self.commit(pack, "bin/sd", FENCE_STUB, "sd db fence")
        (pack / "bin" / "sd").chmod(0o755)
        self.git(pack, "add", "bin/sd")
        self.git(pack, "commit", "-q", "-m", "sd mode")
        self.git(pack, "push", "-q", "origin", "main")
        return pack

    def bare(self, repo):
        return self.git(repo, "remote", "get-url", "origin")

    def run(self, *args, expect=0, extra_env=None):
        # The hub's refresh makes an annotated tag, which needs a committer.
        # The state home holds follow's intent marker; it is the fixture's,
        # never the machine's.
        env = {"GIT_COMMITTER_NAME": "Hub", "GIT_COMMITTER_EMAIL": "hub@example.test",
               "XDG_STATE_HOME": str(self.tmp / "state"), "UPDATE_LOG": str(self.update_log),
               "PROMPT_LOG": str(self.prompt_log),
               **(extra_env or {})}
        return super().run(*args, expect=expect, extra_env=env)

    def set_hub_pin(self, system, sha, pack=None, body=None):
        """The hub-pin tag on system's origin, as the hub's refresh makes it:
        naming `sha`, with `pack=<pack>` in its message unless `body` is given."""
        message = body if body is not None else f"hub-pin\n\npack={pack}"
        self.git(self.bare(system), "tag", "-f", "-a", "-m", message, "hub-pin", sha)

    def hub_pin(self, system):
        """(system sha, pack sha) from the hub-pin tag on system's origin, or None."""
        bare = self.bare(system)
        if not self.git(bare, "rev-parse", "-q", "--verify", "refs/tags/hub-pin", check=False):
            return None
        body = self.git(bare, "cat-file", "tag", "hub-pin")
        packs = [line[len("pack="):] for line in body.splitlines() if line.startswith("pack=")]
        return self.git(bare, "rev-parse", "hub-pin^{commit}"), (packs[0] if packs else None)

    def refs(self, repo, pattern="*hub-pin*"):
        return self.git(self.bare(repo), "for-each-ref", "--format=%(refname)", f"refs/**/{pattern}")

    @property
    def intent(self):
        return self.tmp / "state" / "repo-sync" / "follow-intent"

    def leave_intent(self, system_sha, pack_sha):
        """The marker a follow killed after it wrote it leaves behind."""
        self.intent.parent.mkdir(parents=True, exist_ok=True)
        self.intent.write_text(f"system={system_sha}\npack={pack_sha}\n")

    def setup_heads(self):
        """The pack HEAD at each make setup FAIL_FIRST_SETUP saw."""
        heads = pathlib.Path(f"{self.make_log}.heads")
        return heads.read_text().splitlines() if heads.exists() else []

    @property
    def update_log(self):
        return self.tmp / "update.log"

    @property
    def prompt_log(self):
        return self.tmp / "prompt.log"

    def prompt_calls(self):
        """The arguments of each agent-prompt.sh run the stub logged."""
        return self.prompt_log.read_text().splitlines() if self.prompt_log.exists() else []

    def update_calls(self):
        """The arguments of each machine-setup.sh run the stub logged."""
        return self.update_log.read_text().splitlines() if self.update_log.exists() else []

    def gate_calls(self):
        if not self.sd_log.exists():
            return []
        return [line for line in self.sd_log.read_text().splitlines() if line.startswith("gate")]


class HubPushTest(unittest.TestCase):
    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        return f

    def pinned_pair(self, f):
        system, pack = f.system_repo(), f.pack_repo()
        for repo in (system, pack):
            f.pin(repo)
            f.advance_origin(repo)
        return system, pack

    def test_help_lists_follow(self):
        """NEW. Every subcommand appears in `help`."""
        f = self.fixture()
        self.assertIn("follow", f.run("help").stdout)

    def test_a_hub_refresh_pushes_one_tag_naming_both_pins(self):
        """NEW (round 1). One push publishes both: the hub-pin tag on the
        system origin names the system sha and carries pack=<sha>. The pack
        origin gets no hub-pin ref, and neither main is touched."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        mains = []
        for repo in (system, pack):
            f.pin(repo)
            mains.append(f.advance_origin(repo))

        result = f.run("refresh", expect=0)

        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))
        self.assertEqual("", f.refs(pack))
        self.assertEqual("refs/tags/hub-pin", f.refs(system))
        self.assertEqual(mains, [f.git(f.bare(r), "rev-parse", "refs/heads/main") for r in (system, pack)])
        self.assertIn("hub-pin : system", result.stdout)

    def test_hub_pin_may_move_backwards(self):
        """NEW. A hub-pin tag on a commit the new pin does not descend from is
        replaced: that one tag may move backwards."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.pin(pack)
        side = f.advance_origin(system, path="side")
        f.set_hub_pin(system, side, pack=f.head(pack))
        f.git(f.bare(system), "update-ref", "refs/heads/main", f.head(system))

        f.run("refresh", expect=0)

        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))

    def apply_case(self, path, rc=0):
        """A hub whose last hub-pin is its system HEAD, and whose origin then
        changes `path`. satellite_refresh.py logs its verbs and exits `rc`."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.pin(pack)
        f.git(system, "tag", "-a", "-m", "hub-pin", "hub-pin")
        f.advance_origin(system, path=path)
        log = f.tmp / "ask.log"
        (f.folder / "satellite_refresh.py").write_text(
            "import os, sys\n"
            f"open({str(log)!r}, 'a').write(sys.argv[1] + '\\n')\n"
            f"rc = int(os.environ.get('ASK_RC', {rc}))\n"
            "print('ab12') if not rc else sys.stderr.write('HubUnreachable: no answer\\n')\n"
            "sys.exit(rc)\n")
        return f, log, system

    def test_a_pin_across_machine_setup_asks_satellites_to_apply(self):
        """NEW (sd:6949). A pin that moved across local-machine-setup/ writes
        one Refresh satellites request, which each satellite's follow answers
        with a full machine-setup apply."""
        f, log, _ = self.apply_case("local-machine-setup/stage.sh")

        result = f.run("refresh", expect=0)

        self.assertEqual("request\n", log.read_text())
        self.assertIn("satellites: machine-setup changed; refresh requested (ab12)", result.stdout)

    def test_a_pin_that_leaves_machine_setup_asks_nothing(self):
        """NEW (sd:6949). Any other change publishes the pin and asks nothing."""
        f, log, _ = self.apply_case("local-repo-sync/other")

        f.run("refresh", expect=0)

        self.assertFalse(log.exists())

    def test_a_request_that_fails_fails_the_refresh_by_name(self):
        """NEW (sd:6949). A request the hub's database does not take exits 1
        and names the dashboard control; the pin stays published."""
        f, _, system = self.apply_case("local-machine-setup/stage.sh", rc=3)

        result = f.run("refresh", expect=1)

        self.assertIn("!!! failed: machine-setup changed and no refresh request was written: "
                      "HubUnreachable: no answer; use Refresh satellites in the dashboard", result.stdout)
        self.assertEqual(f.head(system), f.hub_pin(system)[0])

    def test_a_push_that_failed_still_asks_on_the_next_refresh(self):
        """NEW (sd:6949, review round 1). A failed hub-pin push moves the
        local tag; the next refresh still compares from the last pin it
        asked for, so it publishes and asks."""
        f, log, system = self.apply_case("local-machine-setup/stage.sh")
        f.wrap_git("before", "*push*hub-pin*", '[ -z "$PUSH_FAIL" ] || { echo "push refused" >&2; exit 1; }')

        f.run("refresh", expect=1, extra_env={"PUSH_FAIL": "1"})
        self.assertFalse(log.exists())
        result = f.run("refresh", expect=0)

        self.assertEqual("request\n", log.read_text())
        self.assertIn("refresh requested (ab12)", result.stdout)
        self.assertEqual(f.head(system), f.hub_pin(system)[0])

    def test_a_request_that_failed_is_asked_again_on_the_next_refresh(self):
        """NEW (sd:6949, review round 1). A request the database refused
        is asked again by the next refresh, with the pin already out; one
        that succeeded is not asked twice."""
        f, log, _ = self.apply_case("local-machine-setup/stage.sh", rc=3)

        f.run("refresh", expect=1)
        f.run("refresh", expect=0, extra_env={"ASK_RC": "0"})
        f.run("refresh", expect=0, extra_env={"ASK_RC": "0"})

        self.assertEqual("request\nrequest\n", log.read_text())

    def test_a_failed_push_exits_1_and_says_satellites_keep_the_old_pins(self):
        """NEW. A push the origin refuses fails the refresh by name."""
        f = self.fixture()
        system, _ = self.pinned_pair(f)
        f.wrap_git("before", "*push*hub-pin*", 'echo "push refused" >&2; exit 1')

        result = f.run("refresh", expect=1)

        self.assertIn("satellites keep the old pins; run refresh again", result.stdout)
        self.assertIsNone(f.hub_pin(system))

    def test_a_fenced_hub_publishes_no_pins(self):
        """NEW (sd:4010). A returning old hub, which `sd-db fence` answers
        elsewhere or unknown for, pushes no hub-pin: the refresh exits 1, names
        the fence's own line, and the old tag stays."""
        f = self.fixture()
        system, _ = self.pinned_pair(f)
        log = f.tmp / "fence.log"

        result = f.run("refresh", expect=1, extra_env={
            "FENCE_RC": "1", "FENCE_LOG": str(log),
            "FENCE_LINE": "elsewhere: sd.hub_name names hub.example.test; this machine is old.example.test"})

        self.assertIn("!!! refused: hub-pin not published: this machine may not be the hub: "
                      "elsewhere: sd.hub_name names hub.example.test", result.stdout)
        self.assertIsNone(f.hub_pin(system))
        self.assertEqual("fence\n", log.read_text())

    def test_the_fence_holder_publishes_the_pins(self):
        """PIN. The holder, or a machine with no sd.hub_name, which the
        fence answers 0 for, pushes as before, after one fence call."""
        f = self.fixture()
        system, pack = self.pinned_pair(f)
        log = f.tmp / "fence.log"

        f.run("refresh", expect=0, extra_env={"FENCE_LOG": str(log)})

        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))
        self.assertEqual("fence\n", log.read_text())

    def test_a_pinned_system_without_a_pinned_pack_publishes_nothing(self):
        """NEW (round 1). A pair the hub cannot name is not published: the
        refresh exits 1 and the old tag stays."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.advance_origin(system)

        result = f.run("refresh", expect=1)

        self.assertIn("hub-pin not published", result.stdout)
        self.assertIsNone(f.hub_pin(system))
        self.assertEqual("main", f.branch(pack))

    def test_a_refresh_moves_system_before_the_pack(self):
        """NEW (sd:3218). A merge installs sd_db newer than the pinned system,
        and the pack's make setup refuses a system older than that copy. With
        the pack listed first in the conf, refresh still moves system first,
        so the setup passes and the hub pin is pushed in one run."""
        f = self.fixture()
        pack, system = f.pack_repo(), f.system_repo()
        f.pin(system)
        f.pin(pack)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.git(system, "fetch", "-q", "origin")
        pathlib.Path(f"{f.make_log}.installed").write_text(pinned[0] + "\n")

        result = f.run("refresh", expect=0,
                       extra_env={"MAKE_HOOK": GUARD_SETUP, "SD_SYSTEM_CHECKOUT": str(system)})

        self.assertNotIn("preserving installed", result.stdout)
        self.assertEqual(pinned, f.hub_pin(system))

    def test_a_failed_hub_refresh_pushes_nothing(self):
        """PIN. A satellite must not follow a refresh that did not finish."""
        f = self.fixture()
        system, _ = self.pinned_pair(f)
        (system / "README").write_text("local edit\n")

        f.run("refresh", expect=1)

        self.assertIsNone(f.hub_pin(system))

    # sd:3710: the hub served a pack hub-pin did not name, so every satellite
    # call failed its build check until a later refresh published the pin.
    # hub-pin names what the hub serves, so only a failure that leaves system
    # or the pack unknown withholds it.

    def test_another_checkouts_failure_still_publishes_the_hub_pin(self):
        """NEW (sd:3710, sd:3535 row 1). A dirty unrelated pinned checkout
        fails the refresh, and the hub, already on the new pair, publishes it."""
        f = self.fixture()
        system, pack = self.pinned_pair(f)
        other = f.repo("a/other")
        f.pin(other)
        f.advance_origin(other)
        (other / "README").write_text("local edit\n")

        result = f.run("refresh", expect=1)

        self.assertIn(f"!!! refused: {other} has uncommitted changes", result.stdout)
        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))
        self.assertIn("refresh : 1 step(s) failed", result.stdout)

    def test_a_refused_pack_holds_system_back_and_stops_nothing(self):
        """NEW (codex round, sd:3535 row 2). System and the pack move together
        or not at all: a dirty pack keeps system at its old sha, and with
        nothing of the hub's to move, no service stops."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        for repo in (system, pack):
            f.pin(repo)
        old = f.head(system)
        for repo in (system, pack):
            f.advance_origin(repo)
        for label in (SERVE, DASHBOARD):
            (f.launchd / label).touch()
        (pack / "README").write_text("local edit\n")

        result = f.run("refresh", expect=1)

        self.assertIn(f"!!! held: {system} stays at", result.stdout)
        self.assertEqual(old, f.head(system))
        self.assertNotIn("stopped ", result.stdout)
        self.assertIsNone(f.hub_pin(system))

    def test_another_checkouts_failed_move_still_publishes_the_hub_pin(self):
        """NEW (sd:3710). A switch git refuses in another checkout, an
        untracked file where origin now adds one, leaves the hub's pair
        published."""
        f = self.fixture()
        system, pack = self.pinned_pair(f)
        other = f.repo("a/other")
        f.pin(other)
        f.advance_origin(other, path="later", content="from origin\n")
        (other / "later").write_text("untracked here\n")

        result = f.run("refresh", expect=1)

        self.assertIn(f"switch to origin/main in {other}", result.stdout)
        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))

    def test_a_service_that_does_not_start_again_still_publishes_the_hub_pin(self):
        """NEW (sd:3710). sd-serve is back on the new pack and the dashboard's
        bootstrap failed: satellites talk to sd-serve, so the pin goes out."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        (pack / "lib/sd_db").mkdir(parents=True)
        f.commit(pack, "lib/sd_db/schema.py", "SCHEMA_VERSION = 5\n", "schema 5")
        f.git(pack, "push", "-q", "origin", "main")
        for repo in (system, pack):
            f.pin(repo)
            f.advance_origin(repo)
        subprocess.run(["sqlite3", str(f.database), "PRAGMA user_version = 5"], check=True)
        for label in (SERVE, DASHBOARD):
            (f.launchd / label).touch()

        result = f.run("refresh", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootstrap {DASHBOARD}"})

        self.assertIn(f"launchctl bootstrap {DASHBOARD}", result.stdout)
        self.assertTrue((f.launchd / SERVE).exists())
        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))

    def test_a_failed_pack_setup_still_publishes_the_hub_pin(self):
        """NEW (sd:10986). sd-serve runs the checkout's lib/, not what make
        setup installs, so after a failed setup the hub serves the moved
        HEAD; withholding hub-pin refused every satellite for hours."""
        f = self.fixture()
        system, pack = self.pinned_pair(f)

        result = f.run("refresh", expect=1, extra_env={"MAKE_RC": "2"})

        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))
        self.assertIn(f"make -C {pack} setup", result.stdout)
        self.assertIn("refresh : 1 step(s) failed", result.stdout)

    def test_a_failed_pack_switch_still_withholds_the_hub_pin(self):
        """PIN (sd:3710). A switch that fails leaves the pack's HEAD
        unknown, so the hub publishes nothing."""
        f = self.fixture()
        system, pack = self.pinned_pair(f)
        # An ignored file the target commit tracks: --no-overwrite-ignore
        # refuses the switch.
        (pack / ".git" / "info" / "exclude").write_text("blocker\n")
        (pack / "blocker").write_text("local\n")
        f.advance_origin(pack, path="blocker")

        result = f.run("refresh", expect=1)

        self.assertIn(f"switch to origin/main in {pack}", result.stdout)

        self.assertIsNone(f.hub_pin(system))

    def test_follow_on_the_hub_is_a_no_op_that_says_so(self):
        """NEW. The hub moves its checkouts with refresh, never follow."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        before = f.head(system)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.head(pack))

        result = f.run("follow", expect=0)

        self.assertIn("this machine is the hub", result.stdout)
        self.assertEqual(before, f.head(system))


class HubDeferTest(unittest.TestCase):
    """sd:13508, design docs/work/2026-12-12-deferred-post-merge-refresh.
    `make post-merge` sets REPO_SYNC_DEFER_BUSY=1: a busy lane past the
    bound leaves one marker and exits 0, nothing moved. The hub's follow
    runs the paired refresh of system and the pack; the marker goes only
    when a refresh of both exits 0. One test per failure-table row."""

    DEFER = {"REPO_SYNC_DRAIN_WAIT": "1", "REPO_SYNC_LANES_ONLY": "1", "REPO_SYNC_DEFER_BUSY": "1"}

    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        return f

    @staticmethod
    def marker(f):
        return f.tmp / "state" / "repo-sync" / "refresh-deferred"

    def deferred(self, f, text="deferred\n"):
        self.marker(f).parent.mkdir(parents=True, exist_ok=True)
        self.marker(f).write_text(text)
        return self.marker(f)

    def behind_pair(self, f, pack_files=None):
        """System and the pack pinned, each one commit behind origin; the
        pack first gets `pack_files`, {path: body}."""
        system, pack = f.system_repo(), f.pack_repo()
        for path, body in (pack_files or {}).items():
            (pack / path).parent.mkdir(parents=True, exist_ok=True)
            f.commit(pack, path, body, f"add {path}")
        if pack_files:
            f.git(pack, "push", "-q", "origin", "main")
        befores, news = [], []
        for repo in (system, pack):
            f.pin(repo)
            befores.append(f.head(repo))
            news.append(f.advance_origin(repo))
        return system, pack, befores, news

    def busy(self, f, seconds=30):
        proc = f.hold(f.lane("busy-repo"), seconds)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))
        return proc

    SCHEMA = {"lib/sd_db/schema.py": "SCHEMA_VERSION = 5\n"}

    def services(self, f):
        """sd-serve and the dashboard loaded, at the pack lib's schema."""
        subprocess.run(["sqlite3", str(f.database), "PRAGMA user_version = 5"], check=True)
        for label in (SERVE, DASHBOARD):
            (f.launchd / label).touch()

    def loaded(self, f):
        return sorted(p.name for p in f.launchd.iterdir() if p.suffix != ".pending")

    # post-merge drain: lanes busy past the bound
    def test_post_merge_busy_lane_writes_marker_and_exits_0(self):
        """NEW. An unrelated lane holds its runner lock: post-merge's
        refresh defers, exits 0 and moves nothing (the item's check)."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        self.busy(f)

        result = f.run("refresh", str(system), expect=0, extra_env=self.DEFER)

        self.assertIn("deferred, nothing moved", result.stdout)
        self.assertIn("busy-repo", self.marker(f).read_text())
        self.assertEqual(befores, [f.head(system), f.head(pack)])

    def test_a_deferral_keeps_the_first_deferral_time(self):
        """NEW. A second deferral rewrites the marker, so a refresh that
        started before it keeps it, but keeps the first one's time, so the
        6 h line counts from the oldest merge waiting."""
        f = self.fixture()
        system, _, _, _ = self.behind_pair(f)
        marker = self.deferred(f, "first\n")
        os.utime(marker, (1_000_000, 1_000_000))
        self.busy(f)

        f.run("refresh", str(system), expect=0, extra_env=self.DEFER)

        self.assertNotEqual("first\n", marker.read_text())
        self.assertEqual(1_000_000, int(marker.stat().st_mtime))

    def test_without_the_switch_a_busy_refresh_still_refuses(self):
        """PIN. A hand refresh keeps its refusal and writes no marker."""
        f = self.fixture()
        system, _, _, _ = self.behind_pair(f)
        self.busy(f)

        f.run("refresh", str(system), expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "1"})

        self.assertFalse(self.marker(f).exists())

    def test_a_defer_value_other_than_1_refuses(self):
        """PIN. An unknown value is no answer: refuse, nothing moved."""
        f = self.fixture()
        system, _, befores, _ = self.behind_pair(f)

        result = f.run("refresh", str(system), expect=1, extra_env={"REPO_SYNC_DEFER_BUSY": "yes"})

        self.assertIn("REPO_SYNC_DEFER_BUSY", result.stderr)
        self.assertEqual(befores[0], f.head(system))

    # post-merge marker write: the write fails
    def test_post_merge_marker_write_fails_exits_1(self):
        """NEW. A deferral that cannot be recorded is not reported as one."""
        f = self.fixture()
        system, _, befores, _ = self.behind_pair(f)
        self.busy(f)
        (f.tmp / "state").mkdir(parents=True, exist_ok=True)
        (f.tmp / "state" / "repo-sync").write_text("a file, not a folder\n")

        result = f.run("refresh", str(system), expect=1, extra_env=self.DEFER)

        self.assertIn("deferral was not recorded", result.stderr)
        self.assertEqual(befores[0], f.head(system))

    # post-merge drain: any other refusal
    def test_post_merge_other_refusal_writes_no_marker(self):
        """PIN. A dirty checkout refuses as today, deferral or not."""
        f = self.fixture()
        system, _, befores, _ = self.behind_pair(f)
        (system / "README").write_text("uncommitted\n")
        f.git(system, "add", "README")

        f.run("refresh", str(system), expect=1, extra_env=self.DEFER)

        self.assertFalse(self.marker(f).exists())
        self.assertEqual(befores[0], f.head(system))

    # tick, no marker
    def test_hub_follow_without_marker_does_nothing(self):
        """PIN. No marker: the hub's follow says so and moves nothing."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)

        result = f.run("follow", expect=0)

        self.assertIn("nothing deferred", result.stdout)
        self.assertEqual(befores, [f.head(system), f.head(pack)])

    def test_hub_follow_runs_the_paired_refresh_then_post_merge_steps(self):
        """NEW. The tick moves system and the pack together, publishes
        hub-pin, deletes the marker, then runs post-merge's last two
        lines: the prompt refresh and the dashboard health check."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(
            f, {"dashboard/dashboard.sh": 'echo "$*" >> "$DASH_LOG"\n'})
        dash_log = f.tmp / "dash.log"
        self.deferred(f)

        result = f.run("follow", expect=0, extra_env={"DASH_LOG": str(dash_log)})

        self.assertIn("refresh : done", result.stdout)
        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertEqual((f.head(system), f.head(pack)), f.hub_pin(system))
        self.assertFalse(self.marker(f).exists())
        self.assertEqual(["refresh --apply"], f.prompt_calls())
        self.assertEqual("health --wait 30\n", dash_log.read_text())

    # tick drain: lanes busy past 60 s
    def test_hub_follow_busy_keeps_marker(self):
        """NEW. A busy lane: the marker stays, follow says deferred, exits
        0, and moves nothing and refreshes no prompts."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        self.deferred(f)
        self.busy(f)

        result = f.run("follow", expect=0, extra_env={"REPO_SYNC_DRAIN_WAIT": "1"})

        self.assertIn("deferred, nothing moved", result.stdout)
        self.assertEqual(["refresh-deferred"], sorted(p.name for p in self.marker(f).parent.iterdir()
                                                      if p.name.startswith("refresh-deferred")))
        self.assertEqual(befores, [f.head(system), f.head(pack)])
        self.assertEqual([], f.prompt_calls())

    def test_hub_follow_waits_longer_once_the_deferral_is_old(self):
        """NEW, sd:16263. A 60 s try never met a gap between two busy
        lanes, so the hub stayed behind for hours: a deferral over 2 h old
        waits a gate out, a young one still stops the lanes for 60 s only."""
        for hours, wait in ((1, "60"), (3, "2700")):
            with self.subTest(hours=hours):
                f = self.fixture()
                self.behind_pair(f)
                marker = self.deferred(f)
                old = marker.stat().st_mtime - hours * 3600
                os.utime(marker, (old, old))
                log = f.tmp / "waits"
                stub = f.bin / "python3"
                stub.write_text(f'#!/bin/sh\ncase "$*" in *"refresh_drain.py"*" refresh "*)'
                                f' echo "$REPO_SYNC_DRAIN_WAIT" >> "{log}" ;; esac\nexec "{sys.executable}" "$@"\n')
                stub.chmod(0o755)

                f.run("follow", expect=0)

                self.assertEqual([wait], log.read_text().split())
                self.assertFalse(marker.exists())

    def test_hub_follow_old_marker_reports_once(self):
        """NEW. A marker over 6 h old gets one attention line, not one
        every five minutes."""
        f = self.fixture()
        self.behind_pair(f)
        marker = self.deferred(f)
        old = marker.stat().st_mtime - 7 * 3600
        os.utime(marker, (old, old))
        self.busy(f)
        env = {"REPO_SYNC_DRAIN_WAIT": "1"}

        first = f.run("follow", expect=0, extra_env=env)
        second = f.run("follow", expect=0, extra_env=env)

        self.assertIn("SD_REPORT_ATTENTION: a deferred refresh has waited over 6 h", first.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", second.stdout)

    # tick fetch: SSH agent empty after a reboot
    def test_hub_follow_empty_agent_fails_fast_and_keeps_marker(self):
        """NEW. No key and no https: the tick's ssh runs in batch mode, so
        it fails at once rather than hang; the marker stays for the next."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        for repo, name in ((system, "system"), (pack, "pack")):
            f.git(repo, "remote", "set-url", "origin", f"git@github.com:a/{name}")
        ssh_log = f.tmp / "ssh.log"
        ssh = f.bin / "ssh-stub"
        # Without batch mode, ssh would wait on a passphrase prompt.
        ssh.write_text(f'#!/bin/sh\necho "$*" >> {ssh_log}\n'
                       'case "$*" in *BatchMode=yes*) exit 255 ;; esac\nsleep 60\n')
        ssh.chmod(0o755)
        self.deferred(f)

        result = f.run("follow", expect=1, extra_env={"GIT_SSH_COMMAND": str(ssh)})

        self.assertTrue(self.marker(f).exists())
        self.assertEqual(befores, [f.head(system), f.head(pack)])
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: deferred refresh", result.stdout)
        self.assertTrue(all("BatchMode=yes" in line for line in ssh_log.read_text().splitlines()))

    def test_a_replay_with_no_ssh_key_fetches_and_publishes_over_https(self):
        """NEW. After a reboot the cron job's agent holds no key: the tick
        retries over https, as sync does (sd:7676), so the pair moves."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(f)
        for repo, name in ((system, "system"), (pack, "pack")):
            f.git(repo, "remote", "set-url", "origin", f"git@github.com:a/{name}")
        self.deferred(f)

        f.run("follow", expect=0, extra_env={"REPO_SYNC_GITHUB_HTTPS": f"file://{f.tmp}/bare/"})

        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertFalse(self.marker(f).exists())

    # tick refresh, plan: one hub checkout refused
    def test_hub_follow_one_refused_moves_neither(self):
        """NEW. A dirty pack holds system too; the marker stays."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        (pack / "dirty").write_text("uncommitted\n")
        f.git(pack, "add", "dirty")
        self.deferred(f)

        result = f.run("follow", expect=1)

        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: deferred refresh", result.stdout)
        self.assertTrue(self.marker(f).exists())
        self.assertEqual(befores, [f.head(system), f.head(pack)])
        self.assertEqual([], f.prompt_calls())

    def test_an_unrelated_pinned_checkout_failure_holds_nothing(self):
        """PIN. The tick refreshes system and the pack alone: another
        pinned checkout that refuses is not touched and keeps no marker."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(f)
        other, other_before, _ = f.pinned_behind("a/other")
        (other / "README").write_text("uncommitted\n")
        f.git(other, "add", "README")
        self.deferred(f)

        result = f.run("follow", expect=0)

        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertEqual(other_before, f.head(other))
        self.assertNotIn(str(other), result.stdout)
        self.assertFalse(self.marker(f).exists())

    # tick refresh, move: the hub pair split within one refresh
    def test_a_failed_system_switch_holds_the_pack(self):
        """NEW, review. System moves first: one that does not switch holds
        the pack, so the hub never serves a split pair; the marker stays."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        # Untracked, so the plan passes; the switch would overwrite it.
        (system / "later").write_text("in the way\n")
        self.deferred(f)

        result = f.run("follow", expect=1)

        self.assertIn("held", result.stdout)
        self.assertEqual(befores, [f.head(system), f.head(pack)])
        self.assertIsNone(f.hub_pin(system))
        self.assertTrue(self.marker(f).exists())

    def test_a_failed_pack_switch_puts_system_back(self):
        """NEW, review. The pack moves last: one that does not switch puts
        system back, so the hub never serves a split pair."""
        f = self.fixture()
        system, pack, befores, _ = self.behind_pair(f)
        (pack / "later").write_text("in the way\n")
        self.deferred(f)

        result = f.run("follow", expect=1)

        self.assertIn(f"put {system} back", result.stdout)
        self.assertEqual(befores, [f.head(system), f.head(pack)])
        self.assertIsNone(f.hub_pin(system))
        self.assertTrue(self.marker(f).exists())

    def test_a_failed_put_back_publishes_nothing_and_keeps_marker(self):
        """NEW, review. System cannot go back after the pack failed: the
        split is named with its hand command, no hub-pin goes out, and
        the marker stays for the next tick, which moves the pack."""
        f = self.fixture()
        system, pack, befores, news = self.behind_pair(f)
        (pack / "later").write_text("in the way\n")
        real = f.bin / "git"
        (f.bin / "git.real").write_text(real.read_text())
        (f.bin / "git.real").chmod(0o755)
        real.write_text('#!/bin/sh\ncase "$*" in *switch*' + befores[0] + '*) exit 1 ;; esac\n'
                        f'exec {f.bin / "git.real"} "$@"\n')
        self.deferred(f)

        result = f.run("follow", expect=1)

        self.assertIn(f"cannot put {system} back", result.stdout)
        # The pair is split, which is not `data safe`: the line names the
        # checkout, with no sha, so a repeat folds into one report (sd:15895).
        self.assertNotIn("data safe", result.stdout)
        self.assertIn(f"SD_REPORT_ATTENTION: deferred refresh could not put {system} back; ", result.stdout)
        self.assertEqual([news[0], befores[1]], [f.head(system), f.head(pack)])
        self.assertIsNone(f.hub_pin(system))
        self.assertTrue(self.marker(f).exists())
        (pack / "later").unlink()

        f.run("follow", expect=0)

        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertFalse(self.marker(f).exists())

    # tick refresh, move and settle: failed mid-move
    def test_hub_follow_killed_mid_move_retries(self):
        """NEW. The pack's make setup fails after the move: the refresh
        exits 1, so the marker stays, and the next tick sets it up again
        and ends the deferral."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(f)
        self.deferred(f)

        f.run("follow", expect=1, extra_env={"MAKE_RC": "2"})
        self.assertTrue(self.marker(f).exists())
        setups = [c for c in f.make_calls() if c == f"-C {pack} setup"]

        f.run("follow", expect=0)

        self.assertFalse(self.marker(f).exists())
        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertEqual(len(setups) + 1, len([c for c in f.make_calls() if c == f"-C {pack} setup"]))

    # tick refresh, restart: start_consumers fails with the pair at origin
    def test_hub_follow_failed_restart_keeps_marker_and_restarts(self):
        """NEW, blocker 2184. A failed restart with the pair at origin
        kept no recovery: the dashboard stayed down. The marker stays, and
        the next tick's refresh starts what refresh-stopped lists."""
        f = self.fixture()
        self.behind_pair(f, self.SCHEMA)
        self.services(f)
        self.deferred(f)

        f.run("follow", expect=1, extra_env={"LAUNCHCTL_FAIL": f"bootstrap {DASHBOARD}"})
        self.assertNotIn(DASHBOARD, self.loaded(f))
        self.assertTrue(self.marker(f).exists())

        f.run("follow", expect=0)

        self.assertEqual([DASHBOARD, SERVE], self.loaded(f))
        self.assertFalse(self.marker(f).exists())

    # tick, after the refresh: the delete fails
    def test_hub_follow_marker_delete_fails_reports(self):
        """NEW. A marker the refresh cannot delete is named; the move and
        the post-merge steps stand, and the next tick refreshes again."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(f)
        # A folder: `rm -f` cannot delete it.
        (self.marker(f) / "stuck").mkdir(parents=True)

        result = f.run("follow", expect=0)

        self.assertIn("could not delete", result.stdout)
        self.assertTrue(self.marker(f).exists())
        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertEqual(["refresh --apply"], f.prompt_calls())

    # tick, prompt refresh: refused or failed
    def test_hub_follow_prompt_failure_reports_once(self):
        """NEW. A failed prompt refresh says so once, data safe, and does
        not queue the refresh again."""
        f = self.fixture()
        system, pack, _, news = self.behind_pair(f)
        self.deferred(f)

        result = f.run("follow", expect=1, extra_env={"PROMPT_RC": "1"})
        again = f.run("follow", expect=0, extra_env={"PROMPT_RC": "1"})

        self.assertEqual(news, [f.head(system), f.head(pack)])
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: agent-prompt.sh refresh --apply",
                      result.stdout)
        self.assertFalse(self.marker(f).exists())
        self.assertIn("nothing deferred", again.stdout)
        self.assertEqual(["refresh --apply"], f.prompt_calls())

    # hand refresh of both hub checkouts
    def test_hand_refresh_clears_marker(self):
        """NEW. A hand refresh that moves both hub checkouts and exits 0
        serves what the deferral asked for: the marker goes."""
        f = self.fixture()
        self.behind_pair(f)
        self.deferred(f)

        f.run("refresh", expect=0)

        self.assertFalse(self.marker(f).exists())

    def test_a_refresh_of_system_alone_keeps_marker(self):
        """NEW. The deferral asks for the pair: system alone is not it."""
        f = self.fixture()
        system, _, _, _ = self.behind_pair(f)
        self.deferred(f)

        f.run("refresh", str(system), expect=0)

        self.assertTrue(self.marker(f).exists())

    def test_a_deferral_written_during_the_refresh_stays(self):
        """NEW. A merge that deferred while the refresh ran may not be in
        what it fetched: its marker stays for the next tick."""
        f = self.fixture()
        self.behind_pair(f)
        marker = self.deferred(f)

        f.run("refresh", expect=0, extra_env={"MAKE_HOOK": f"echo later > {marker}"})

        self.assertEqual("later\n", marker.read_text())


class FollowTest(unittest.TestCase):
    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        f.satellite()
        return f

    def pair(self, f, pin=True):
        """A system and a pack checkout, each with a newer commit on origin;
        returns them and their old heads."""
        system, pack = f.system_repo(), f.pack_repo()
        if pin:
            f.pin(system)
            f.pin(pack)
        return system, pack, (f.head(system), f.head(pack))

    def test_follow_moves_both_to_the_tag_not_origin_main(self):
        """NEW. The satellite drains first, then moves system and pack to the
        tag's pair and never past it to origin/main."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        later = f.advance_origin(system, path="later2")
        f.advance_origin(pack, path="later2")
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertNotEqual(later, f.head(system))
        self.assertEqual(("", ""), (f.branch(system), f.branch(pack)))
        self.assertIn("lanes held", result.stdout)
        self.assertEqual([], f.gate_calls())  # sd:4046
        self.assertEqual([f"-C {pack} setup"], f.make_calls())

    def test_follow_across_a_schema_change_names_no_hub_step(self):
        """REGRESSION (sd:16276). The hub migrates its database before it
        pushes hub-pin; a satellite has neither the database nor sd-serve."""
        f = self.fixture()
        system, pack, _ = self.pair(f, pin=False)
        schema = "lib/sd_db/schema.py"
        (pack / schema).parent.mkdir(parents=True)
        f.commit(pack, schema, "SCHEMA_VERSION = 24\n", "schema 24")
        f.git(pack, "push", "-q", "origin", "main")
        f.pin(system)
        f.pin(pack)
        pinned = f.advance_origin(pack, path=schema, content="SCHEMA_VERSION = 25\n")
        f.set_hub_pin(system, f.head(system), pack=pinned)

        result = f.run("follow", expect=0)

        self.assertEqual(pinned, f.head(pack))
        for step in ("sd-serve", "db backup", "migrate"):
            self.assertNotIn(step, result.stdout)

    def test_follow_leaves_both_checkouts_read_only(self):
        """NEW (sd:13541). A satellite's pinned checkouts lock as the hub's."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        f.run("follow", expect=0)

        for repo in (system, pack):
            for name in f.git(repo, "ls-files").splitlines():
                self.assertFalse(os.stat(repo / name).st_mode & 0o222, f"{repo}/{name}")

    def test_a_failed_lock_fails_follow_and_moves_nothing_back(self):
        """NEW (sd:13541). The lock is protection, not the move: a failed one
        keeps the pins and fails the run, naming it."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        (f.folder / "pin_lock.py").write_text("import sys\nsys.exit(1)\n")

        result = f.run("follow", expect=1)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn("read-only lock", result.stdout)
        self.assertNotIn("put ", result.stdout)

    def test_a_backward_pin_without_the_helper_skips_the_lock(self):
        """NEW (sd:13796). Following a pin back past sd:13541 removes
        pin_lock.py from the running sync's folder; the run skips the lock
        and passes, not calling a missing file."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        (f.folder / "pin_lock.py").unlink(missing_ok=True)

        result = f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertNotIn("No such file", result.stdout + result.stderr)
        self.assertIn("read-only lock skipped", result.stdout)

    def locked(self, f, repo):
        return all(not os.stat(repo / name).st_mode & 0o222
                   for name in f.git(repo, "ls-files").splitlines())

    def test_checkouts_already_at_the_pin_are_locked(self):
        """NEW (review of sd:13541). A satellite whose old repo-sync moved it
        to this change stays at the pin; follow locks it all the same."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        f.set_hub_pin(system, f.head(system), pack=f.head(pack))

        f.run("follow", expect=0)

        self.assertTrue(self.locked(f, system))
        self.assertTrue(self.locked(f, pack))

    def test_a_checkout_at_the_pin_is_locked_when_the_other_moves(self):
        """NEW (review of sd:13541)."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        moved = f.advance_origin(pack)
        f.set_hub_pin(system, f.head(system), pack=moved)

        f.run("follow", expect=0)

        self.assertEqual(moved, f.head(pack))
        self.assertTrue(self.locked(f, system))
        self.assertTrue(self.locked(f, pack))

    def test_a_failed_lock_at_the_pin_fails_follow(self):
        """NEW (review of sd:13541). Nothing moves, and the run says so."""
        f = self.fixture()
        system, pack, heads = self.pair(f)
        f.set_hub_pin(system, heads[0], pack=heads[1])
        (f.folder / "pin_lock.py").write_text("import sys\nsys.exit(1)\n")

        result = f.run("follow", expect=1)

        self.assertEqual(heads, (f.head(system), f.head(pack)))
        self.assertIn("read-only lock", result.stdout)
        self.assertIn(f"{SAFE} at the hub's pin, a read-only lock failed\n", result.stdout)

    def test_a_move_that_removes_the_lock_helper_still_locks(self):
        """NEW (review of sd:13544). A pin that moves this script's own
        checkout back to before pin_lock.py removes the helper mid-run: the
        lock runs the copy taken before the move. A post-checkout hook in
        system removes it, as such a switch would."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        hook = system / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\nrm -f '{f.folder / 'pin_lock.py'}'\n")
        hook.chmod(0o755)

        result = f.run("follow", expect=0)

        self.assertFalse((f.folder / "pin_lock.py").exists())
        self.assertNotIn("read-only lock", result.stdout)
        self.assertTrue(self.locked(f, system))
        self.assertTrue(self.locked(f, pack))

    def test_follow_moves_the_local_hub_pin_tag_too(self):
        """NEW (sd:4683). promote's hub-ready reads the local hub-pin tag, so
        follow moves it to origin's, over an older one and backwards too."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.git(system, "fetch", "-q", "origin", "+refs/tags/hub-pin:refs/tags/hub-pin")
        f.set_hub_pin(system, old[0], pack=old[1])

        f.run("follow", expect=0)

        self.assertEqual(f.git(f.bare(system), "rev-parse", "refs/tags/hub-pin"),
                         f.git(system, "rev-parse", "refs/tags/hub-pin"))

    def test_a_hub_that_refuses_this_build_follows_from_the_snapshot(self):
        """NEW (sd:3983). After a hub migration the hub refuses this
        satellite's older sd_db until it follows. The list's database read
        fails then, so follow finds system and the pack in the last answer,
        and moves both."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        f.run("list", expect=0)
        f.write_conf("")
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=0, extra_env={"CLONES_RC": "1"})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn("the hub refused this build", result.stderr)
        self.assertIn(str(f.snapshot()), result.stderr)

    def test_follow_pins_a_branch_checkout(self):
        """NEW. A satellite's system on `main` is detached by the move, so a
        later hand `git pull` refuses."""
        f = self.fixture()
        system, pack, old = self.pair(f, pin=False)
        pinned = f.advance_origin(system)
        f.advance_origin(system, path="later2")
        f.set_hub_pin(system, pinned, pack=old[1])

        f.run("follow", expect=0)

        self.assertEqual(pinned, f.head(system))
        self.assertEqual("", f.branch(system))

    def test_a_failed_tag_fetch_refuses_and_moves_nothing(self):
        """NEW. Without the tag nothing is known: refuse, nothing moved."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.wrap_git("before", "*'/a/system '*' fetch'*hub-pin*", 'echo "fatal: unreachable" >&2; exit 128')

        result = f.run("follow", expect=1)

        # git's own last line, not the bounded step's "exited 128" (sd:3536).
        self.assertIn(f"cannot fetch the hub-pin tag in {system}: fatal: unreachable", result.stdout)
        self.assertIn("nothing moved", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))

    def test_a_follow_that_moved_nothing_says_the_data_is_safe(self):
        """A failed job with no `data safe` line is titled "data at risk"
        and pushes to the phone (sd:6030). Follow knows better in two
        cases and said so only in prose: it refused before a move, or it
        put each checkout back (sd:15853). The line holds no sha or count,
        so a repeat folds into the open report."""
        safe = "SD_REPORT_ATTENTION: data safe, one step failed: follow"
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.wrap_git("before", "*'/a/system '*' fetch'*hub-pin*", 'echo "fatal: unreachable" >&2; exit 128')
        refused = f.run("follow", expect=1)
        self.assertIn(f"{safe} refused, nothing moved\n", refused.stdout)

        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        back = f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertIn(f"{safe} failed, each checkout is back at its old sha\n", back.stdout)

    def test_a_refused_follow_beside_an_unfinished_move_does_not_say_safe(self):
        """The marker of an earlier follow means its move, or its way
        back, was not proven: the checkouts may be split. A run that
        refuses before it looks at them graded that "data safe ...
        nothing moved", and the grade stops the at-risk push."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.leave_intent(*old)
        f.wrap_git("before", "*'/a/system '*' fetch'*hub-pin*", 'echo "fatal: unreachable" >&2; exit 128')
        refused = f.run("follow", expect=1)
        self.assertNotIn("data safe", refused.stdout)
        self.assertIn("follow  : refused, nothing moved\n", refused.stdout)
        self.assertIn("an earlier follow is unfinished", refused.stdout)
        self.assertTrue(f.intent.exists())

    def test_a_pack_sha_it_cannot_fetch_refuses_and_moves_nothing(self):
        """NEW (round 1). The pack sha is fetched before any move: one the
        pack origin does not have leaves system unmoved too."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack="f" * 40)

        result = f.run("follow", expect=1)

        self.assertIn(f"cannot fetch the hub's pack pin {'f' * 40}", result.stdout)
        self.assertIn("nothing moved", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertNotIn("lanes held", result.stdout)

    def test_a_pack_origin_over_ssh_with_no_key_fetches_over_https(self):
        """REGRESSION (sd:7676, fleet sd:7674). terra's follow failed every
        5 minutes: its system origin is https and fetched, its new pack
        clone's origin is ssh, and the cron job's agent holds no key, so
        git ended "...and the repository exists". A failed fetch now tries
        https once; a public repo needs no key there."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        f.git(pack, "remote", "set-url", "origin", "git@github.com:a/pack")

        result = f.run("follow", expect=0,
                       extra_env={"REPO_SYNC_GITHUB_HTTPS": f"file://{f.tmp}/bare/"})

        self.assertNotIn("cannot fetch", result.stdout)
        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertEqual("git@github.com:a/pack", f.git(pack, "remote", "get-url", "origin"))

    def test_the_https_fallback_ends_with_its_fetch(self):
        """REGRESSION (sd:7676 review). The fallback exported its insteadOf
        and GIT_TERMINAL_PROMPT=0 into the run, so the update follow
        starts sent every GitHub repo, private ones too, over https."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        f.git(pack, "remote", "set-url", "origin", "git@github.com:a/pack")
        seen = f.tmp / "update-env"
        # Other GIT_CONFIG_* entries (the drain's own) may stand; no
        # insteadOf may.
        hook = (f'echo "$(env | grep -c "^GIT_CONFIG_KEY_[0-9]*=.*[.]insteadOf$") ${{GIT_TERMINAL_PROMPT:-none}} '
                f'${{REPO_SYNC_HTTPS:-none}}" >> {seen}')

        f.run("follow", expect=0, extra_env={
            "REPO_SYNC_GITHUB_HTTPS": f"file://{f.tmp}/bare/", "UPDATE_HOOK": hook})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        lines = seen.read_text().splitlines()
        self.assertTrue(lines)
        self.assertEqual({"0 none none"}, set(lines))

    def test_a_failed_fallback_names_the_first_error(self):
        """REGRESSION (sd:7676 review). The https retry wrote over git's
        error, so the refusal quoted the retry, not the fetch that failed."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.git(pack, "remote", "set-url", "origin", "git@github.com:a/pack")

        result = f.run("follow", expect=1,
                       extra_env={"REPO_SYNC_GITHUB_HTTPS": "nope://example.test/"})

        self.assertIn(f"in {pack}: and the repository exists.", result.stdout)
        self.assertNotIn("remote helper", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))

    def test_a_tag_without_a_pack_line_refuses_and_moves_nothing(self):
        """NEW (round 1). A tag that names system alone is half a pair."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), body="hub-pin")

        result = f.run("follow", expect=1)

        self.assertIn("carries no pack=<sha> line", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))

    def test_another_fetch_in_the_checkout_does_not_change_the_pin_read(self):
        """REGRESSION (sd:16575). Each `sd` call the hub's new build refuses
        starts a follow of its own, whose fetch of main wrote FETCH_HEAD
        between this run's fetch of the tag and its read: a commit carries
        no pack= line, so the run refused a whole pair."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        f.wrap_git("after", "*fetch*refs/tags/hub-pin:*",
                   f'"$REAL_GIT" -C "{system}" fetch -q origin main')

        f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))

    # The repo-sync-follow job's tick, whose request check meets a hub that
    # refuses this build (satellite_refresh.py exits 4).
    TICK = {"CRON_JOBS_RUN": "repo-sync-follow", "SATELLITE_REFRESH_RC": "4"}

    def refused(self):
        """A pair whose follow refuses with nothing moved: half a tag."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), body="hub-pin")
        self.addCleanup(lambda: self.assertEqual(old, (f.head(system), f.head(pack))))
        return f, system, old

    def test_one_tick_that_meets_a_new_hub_build_is_a_note(self):
        """NEW (sd:16575). The first tick that meets the mismatch and moves
        nothing exits 0 with a note; the second in a row exits 1 with the
        line it always had. A tick the hub accepts ends the row."""
        f, system, old = self.refused()

        first = f.run("follow", expect=0, extra_env=self.TICK)
        self.assertIn("follow: note: the hub refuses this sd_db build", first.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", first.stdout + first.stderr)

        for _ in range(2):
            again = f.run("follow", expect=1, extra_env=self.TICK)
            self.assertEqual(1, again.stdout.count(f"{SAFE} refused, nothing moved\n"))
            self.assertIn("!!! failed: refresh request not read", again.stdout)

        f.set_hub_pin(system, old[0], pack=old[1])
        f.run("follow", expect=0, extra_env={**self.TICK, "SATELLITE_REFRESH_RC": "1"})
        f.run("follow", expect=0, extra_env=self.TICK)

    def test_a_new_hub_build_before_its_pin_is_a_note_once(self):
        """NEW (sd:16575). The hub serves its new build before it pushes
        hub-pin, so follow finds itself at the pin and nothing to refuse."""
        f = self.fixture()
        system, _, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])

        first = f.run("follow", expect=0, extra_env=self.TICK)
        self.assertIn("follow: note: the hub refuses this sd_db build", first.stdout)
        f.run("follow", expect=1, extra_env=self.TICK)

    def test_every_other_refusal_fails_at_once(self):
        """NEW (sd:16575). No mismatch, a run that is not the job's tick (a
        hand run, or the follow an `sd` call starts, which reads the exit
        code), and a record that cannot be written: each exits 1."""
        cases = {"no mismatch": {"SATELLITE_REFRESH_RC": "1"}, "unread": {"SATELLITE_REFRESH_RC": "2"},
                 "hub away": {"SATELLITE_REFRESH_RC": "3"}, "by hand": {"CRON_JOBS_RUN": ""},
                 "another job": {"CRON_JOBS_RUN": "my-repo-sync-follow-2"}, "from sd": {"SD_FOLLOWED": "1"}}
        f, _, _ = self.refused()
        for name, env in cases.items():
            with self.subTest(name):
                result = f.run("follow", expect=1, extra_env={**self.TICK, **env})
                self.assertEqual(1, result.stdout.count(f"{SAFE} refused, nothing moved\n"))
        state = f.tmp / "state" / "system"
        shutil.rmtree(state, ignore_errors=True)
        state.write_text("a file where the folder goes\n")
        result = f.run("follow", expect=1, extra_env=self.TICK)
        self.assertIn(f"{SAFE} refused, nothing moved\n", result.stdout)

    def test_a_mismatch_beside_an_unfinished_follow_stays_loud(self):
        """NEW (sd:16575). Data at risk is never a note: not beside an
        earlier follow's marker, nor after a move that was put back."""
        f, _, old = self.refused()
        f.leave_intent(*old)
        result = f.run("follow", expect=1, extra_env=self.TICK)
        self.assertNotIn("data safe", result.stdout)

        f = self.fixture()
        system, pack, _ = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        result = f.run("follow", expect=1, extra_env={**self.TICK, "MAKE_HOOK": FAIL_FIRST_SETUP})
        self.assertIn(f"{SAFE} failed, each checkout is back at its old sha\n", result.stdout)

    def test_a_failed_pack_move_puts_system_back_and_the_next_run_recovers(self):
        """NEW (round 1). System moves first; when the pack's make setup then
        fails, both go back to the old pair, and the next run moves both."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertIn("back at its old sha, so a migrate note above does not apply; the next run retries",
                      result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        # Only the update's proof deletes the marker (sd:3168 class pass).
        self.assertTrue(f.intent.exists())

        f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertFalse(f.intent.exists())

    def test_the_rollback_reinstalls_the_pack_commands_at_the_old_sha(self):
        """NEW (round 2). A make setup that failed part way may have installed
        commands from the hub's pin: the rollback runs make setup again once
        the pack is back, so the commands match its HEAD."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertEqual([pinned[1], old[1]], f.setup_heads())
        self.assertNotIn("by hand", result.stdout)

    def test_a_failed_reinstall_prints_the_command_to_run_by_hand(self):
        """NEW (round 2). When make setup fails at the old sha too, follow
        names the one command that puts the commands back."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))

        result = f.run("follow", expect=1, extra_env={"MAKE_RC": "1"})

        self.assertIn(f"make setup at the old sha; the pack's commands may be from the hub's pin; "
                      f"by hand: make -C '{pack}' setup", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertEqual(2, len(f.make_calls()))

    def test_the_rollback_keeps_a_checkout_path_with_a_space(self):
        """NEW (round 2). The rollback list holds whole paths: under a root
        with a space, both checkouts still go back to the old pair."""
        f = self.fixture()
        f.root = f.tmp / "checkout root"
        f.root.mkdir()
        system, pack, old = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertIn(f"put {system} back", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertEqual([pinned[1], old[1]], f.setup_heads())

        f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))

    def test_follow_moves_system_before_the_pack(self):
        """PIN (sd:3218). The pack's make setup refuses a system older than
        the sd_db installed; with the pack listed first in the conf, follow
        still moves system first, so the setup finds system at the pin."""
        f = self.fixture()
        pack, system = f.pack_repo(), f.system_repo()
        f.pin(system)
        f.pin(pack)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        pathlib.Path(f"{f.make_log}.installed").write_text(pinned[0] + "\n")

        result = f.run("follow", expect=0,
                       extra_env={"MAKE_HOOK": GUARD_SETUP, "SD_SYSTEM_CHECKOUT": str(system)})

        self.assertNotIn("preserving installed", result.stdout)
        self.assertEqual(pinned, (f.head(system), f.head(pack)))

    def test_the_rollback_sets_the_pack_up_before_system_goes_back(self):
        """NEW (sd:3218). The sd_db installed is the hub's, newer than the old
        system. When the pack's setup fails at the pin, the pack goes back and
        sets up while system is still at the pin, so the guard refuses
        nothing; then system goes back, and the next run moves both."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        pathlib.Path(f"{f.make_log}.installed").write_text(pinned[0] + "\n")
        env = {"SD_SYSTEM_CHECKOUT": str(system),
               "MAKE_HOOK": ('if [ -e "$MAKE_LOG.failed" ]; then ' + GUARD_SETUP + '; '
                             'else : > "$MAKE_LOG.failed"; MAKE_RC=1; fi')}

        result = f.run("follow", expect=1, extra_env=env)

        self.assertNotIn("preserving installed", result.stdout)
        self.assertIn("each checkout it moved is back at its old sha", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))

        f.run("follow", expect=0, extra_env=env)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))

    def test_the_intent_marker_holds_the_pair_while_it_moves(self):
        """NEW (round 6). The marker names the target pair before any move,
        is there while make setup runs, and is gone once setup succeeded."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        seen = f.tmp / "seen"

        f.run("follow", expect=0, extra_env={"MAKE_HOOK": f'cat "$XDG_STATE_HOME/repo-sync/follow-intent" > "{seen}"'})

        self.assertEqual(f"system={pinned[0]}\npack={pinned[1]}\n", seen.read_text())
        self.assertFalse(f.intent.exists())

    def test_kill_in_a_fetch_keeps_the_marker_for_the_next_run(self):
        """NEW (round 6, kill point 1). A run that cannot fetch the tag
        refuses and leaves an earlier marker; the next run sets up again."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)
        f.wrap_git("before", "*'/a/system '*' fetch'*hub-pin*", 'echo "fatal: unreachable" >&2; exit 128')

        f.run("follow", expect=1)

        self.assertTrue(f.intent.exists())
        f.wrap_git("before", "*no-such-call*", ":")
        f.run("follow", expect=0)
        self.assertEqual([f"-C {pack} setup"], f.make_calls())
        self.assertFalse(f.intent.exists())

    def test_kill_in_the_drain_keeps_the_marker_for_the_next_run(self):
        """NEW (round 6, kill point 2). A drain that times out moves nothing and
        leaves the marker; the next run drains, sets up and deletes it. The
        timeout skips with exit 0 (sd:5111)."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)
        proc = f.hold(f.lane("busy-repo"), 30)

        result = f.run("follow", expect=0, extra_env={"REPO_SYNC_DRAIN_WAIT": "1"})

        proc.kill(), proc.wait(), proc.stdout.close()
        self.assertTrue(f.intent.exists())
        self.assertEqual([], f.make_calls())
        # Each busy tick said only `skipped`, and nothing of the move an
        # earlier follow left unfinished (sd:15895). A note, not a failure.
        self.assertIn(f"an earlier follow is unfinished ({f.intent})", result.stdout)
        self.assertNotIn("SD_REPORT_", result.stdout)
        f.run("follow", expect=0)
        self.assertEqual([f"-C {pack} setup"], f.make_calls())
        self.assertFalse(f.intent.exists())

    def test_kill_before_the_system_move_finishes_on_the_next_run(self):
        """NEW (round 6, kill point 3). Marker left, both checkouts still at
        the old pair: the next run moves both and deletes the marker."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        f.leave_intent(*pinned)

        f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertFalse(f.intent.exists())

    def test_kill_between_the_moves_finishes_on_the_next_run(self):
        """NEW (round 6, kill point 4). Marker left, system at the pin, pack
        behind: the next run moves the pack alone and deletes the marker."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = f.advance_origin(pack)
        f.set_hub_pin(system, old[0], pack=pinned)
        f.leave_intent(old[0], pinned)

        result = f.run("follow", expect=0)

        self.assertIn("system already at the hub's pin", result.stdout)
        self.assertEqual((old[0], pinned), (f.head(system), f.head(pack)))
        self.assertEqual([f"-C {pack} setup"], f.make_calls())
        self.assertFalse(f.intent.exists())

    def test_a_drained_follow_prints_each_status_line_once(self):
        """REGRESSION (sd:4721). The first pass printed its "already at the
        hub's pin" line, then drained and ran follow again as a child that
        printed it again: the system line showed twice and the pack move
        line was lost behind it."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = f.advance_origin(pack)
        f.set_hub_pin(system, old[0], pack=pinned)

        result = f.run("follow", expect=0)

        self.assertEqual((old[0], pinned), (f.head(system), f.head(pack)))
        self.assertEqual(1, result.stdout.count("system already at the hub's pin"))
        self.assertIn(f"=== follow pack {pack}", result.stdout)

    def test_kill_in_the_pack_setup_sets_up_again_at_the_pin(self):
        """NEW (round 6, kill points 5 to 7). Marker left with both HEADs at
        the pin, wherever make setup stopped: the next run drains, sets up
        again and deletes the marker; the run after does nothing."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)

        result = f.run("follow", expect=0)

        self.assertIn("a follow stopped before its make setup finished", result.stdout)
        self.assertEqual([f"-C {pack} setup"], f.make_calls())
        self.assertIn("lanes held", result.stdout)
        self.assertFalse(f.intent.exists())

        f.run("follow", expect=0)

        self.assertEqual(1, len(f.make_calls()))

    def test_a_failed_setup_at_the_pin_keeps_the_marker(self):
        """NEW (round 6). make setup at the pin that fails again exits 1, names
        the command and keeps the marker, so the next run tries again."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)

        result = f.run("follow", expect=1, extra_env={"MAKE_RC": "1"})

        self.assertIn(f"by hand: make -C '{pack}' setup", result.stdout)
        self.assertTrue(f.intent.exists())
        f.run("follow", expect=0)
        self.assertFalse(f.intent.exists())

    def test_a_failed_setup_names_an_unlinked_brew_python(self):
        """NEW (sd:4864). When make setup fails and brew doctor lists a python
        formula as unlinked, the report names it and the fix, and follow
        relinks nothing itself."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)

        result = f.run("follow", expect=1, extra_env={
            "MAKE_RC": "1", "BREW_DOCTOR_RC": "1",
            "BREW_DOCTOR": "Warning: Some kegs in your Cellar are not linked.\n"
                           "Run `brew link` on these:\n  example-keg\n  python@3.12\n\n"})

        self.assertIn("python@3.12 is unlinked; relink it: brew link python@3.12", result.stdout)
        self.assertNotIn("example-keg is unlinked", result.stdout)
        self.assertIn(f"by hand: make -C '{pack}' setup", result.stdout)

    def test_a_failed_setup_with_no_unlinked_python_names_none(self):
        """NEW (sd:4864). A clean doctor, or an unlinked keg that is no
        python, adds no relink line."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)

        for doctor, rc in (("", "0"), ("Warning: You have unlinked kegs in your Cellar.\n  example-keg\n\n", "1")):
            result = f.run("follow", expect=1, extra_env={
                "MAKE_RC": "1", "BREW_DOCTOR": doctor, "BREW_DOCTOR_RC": rc})
            self.assertNotIn("unlinked", result.stdout)
            self.assertNotIn("brew link", result.stdout)

    def test_a_failed_setup_says_when_brew_doctor_did_not_answer(self):
        """NEW (sd:4864). A doctor that fails is no answer: the report says it
        could not check, not that no python is unlinked."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])
        f.leave_intent(*old)

        result = f.run("follow", expect=1, extra_env={
            "MAKE_RC": "1", "BREW_DOCTOR": "Error: cannot read the Cellar\n", "BREW_DOCTOR_RC": "2"})

        self.assertIn("could not check brew for an unlinked python (brew doctor exit 2)", result.stdout)

    def test_kill_in_the_rollback_finishes_on_the_next_run(self):
        """NEW (round 6, kill point 8). A rollback killed after it put system
        back leaves the marker with the pack at the pin: the next run moves
        system and sets the pack up again."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = f.advance_origin(system)
        f.set_hub_pin(system, pinned, pack=old[1])
        f.leave_intent(pinned, old[1])

        f.run("follow", expect=0)

        self.assertEqual((pinned, old[1]), (f.head(system), f.head(pack)))
        self.assertEqual([f"-C {pack} setup"], f.make_calls())
        self.assertFalse(f.intent.exists())

    def test_a_failed_rollback_keeps_the_marker(self):
        """NEW (round 6). When make setup fails at the pin and again at the
        old sha, the marker stays, and the next run finishes the move."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])

        result = f.run("follow", expect=1, extra_env={"MAKE_RC": "1"})

        self.assertIn("follow-intent stays, so the next run finishes the move", result.stdout)
        # A rollback that did not finish proves nothing: no `data safe`
        # line, so the failed job grades as at risk.
        self.assertNotIn("data safe", result.stdout)
        self.assertEqual(f"system={pinned[0]}\npack={pinned[1]}\n", f.intent.read_text())
        f.run("follow", expect=0)
        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertFalse(f.intent.exists())

    def test_a_dirty_tree_refuses_and_moves_nothing(self):
        """NEW. Uncommitted changes in one checkout stop the whole follow,
        before the drain."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        (pack / "README").write_text("local edit\n")

        result = f.run("follow", expect=1)

        self.assertIn("uncommitted changes", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertNotIn("lanes held", result.stdout)

    def test_the_drain_runs_first(self):
        """REGRESSION (sd:5111). A busy lane past the bound skips before
        anything moves, and exits 0: the next slot tries again. Two busy-lane
        runs on 2026-10-18 exited 1 and opened a report (sd:5067)."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=old[1])
        proc = f.hold(f.lane("busy-repo"), 30)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdout.close()))

        result = f.run("follow", expect=0, extra_env={"REPO_SYNC_DRAIN_WAIT": "1"})

        self.assertIn("busy-repo", result.stdout)
        self.assertIn("repo-sync.sh follow: skipped, nothing moved", result.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout + result.stderr)
        self.assertEqual(old, (f.head(system), f.head(pack)))

    def test_a_refusal_other_than_a_busy_lane_still_fails(self):
        """NEW (sd:5111). Only the wait running out skips; any other drain
        refusal still exits 1 with nothing moved."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=old[1])

        result = f.run("follow", expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "abc"})

        self.assertIn("repo-sync.sh follow: refused, nothing moved", result.stderr)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertIn(f"{SAFE} refused, nothing moved\n", result.stdout)
        # Beside the marker of an unfinished follow the drain's refusal
        # does not say safe either: the checkouts may be split.
        f.leave_intent(*old)
        result = f.run("follow", expect=1, extra_env={"REPO_SYNC_DRAIN_WAIT": "abc"})
        self.assertNotIn("data safe", result.stdout)
        self.assertIn(f"follow  : an earlier follow is unfinished ({f.intent}), "
                      "so this run does not say the data is safe\n", result.stdout)

    def test_a_marker_it_cannot_write_refuses_and_says_the_data_is_safe(self):
        """The marker goes down before any move, so a failed write moved
        nothing. It printed no `data safe` line, and the job read as at
        risk (sd:15853)."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, f.advance_origin(system), pack=f.advance_origin(pack))
        f.intent.parent.parent.mkdir(parents=True, exist_ok=True)
        f.intent.parent.write_text("a file where the marker's folder goes\n")

        result = f.run("follow", expect=1)

        self.assertIn("!!! refused: cannot write", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertIn(f"{SAFE} refused, nothing moved\n", result.stdout)

    def test_a_busy_satellite_moves_within_one_bounded_window(self):
        """REGRESSION (sd:3265). New ships and gates keep arriving: a hosted
        runner goes lane to lane and the gate queue never empties. Follow
        moves both checkouts within the bound, and no ship runs while it
        moves them."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, *pinned)
        locks = [f.lane(f"lane-{n}") for n in range(5)]
        ships = f.tmp / "ships"
        runner = subprocess.Popen([sys.executable, "-c", HOSTED_RUNNER, str(ships), "3", *map(str, locks)],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (runner.kill(), runner.wait(), runner.stdout.close()))
        f.assert_line(runner.stdout.readline(), "locked")
        script = f.tmp / "gate.sh"
        script.write_text(GATE_NEW_HOLDER_EACH_CALL)

        f.run("follow", expect=0, extra_env={
            "REPO_SYNC_DRAIN_WAIT": "10", "MAKE_HOOK": f"echo move >> {ships}",
            "SD_GATE_SCRIPT": str(script), "GATE_COUNT": str(f.tmp / "gate.count")})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        running = 0
        for line in ships.read_text().splitlines():
            if line == "move":
                self.assertEqual(0, running, ships.read_text())
            running += {"start": 1, "end": -1}.get(line.split()[0], 0)

    def test_a_gate_holder_from_before_does_not_hold_the_follow(self):
        """REGRESSION (sd:4046). After each hub migration a satellite stays in
        BuildMismatch until follow moves it, and follow waited out every gate
        holder from before: 15 to 35 minutes a time. A lane gates only under
        its runner lock, which follow still holds, so follow reads no gate."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, *pinned)
        script = f.tmp / "gate.sh"
        script.write_text("echo '{\"holders\": [{\"slot\": 1, \"pid\": 7, \"since\": \"t0\"}], "
                          "\"waiters\": []}'\n")

        result = f.run("follow", expect=0, extra_env={
            "SD_GATE_SCRIPT": str(script), "REPO_SYNC_DRAIN_WAIT": "3"})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn("lanes held", result.stdout)
        self.assertEqual([], f.gate_calls())

    def test_follow_is_a_no_op_when_already_there(self):
        """NEW. At the hub's pair, follow drains nothing and runs no make."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.set_hub_pin(system, old[0], pack=old[1])

        result = f.run("follow", expect=0)

        self.assertIn("system already at the hub's pin", result.stdout)
        self.assertIn("pack already at the hub's pin", result.stdout)
        self.assertNotIn("lanes held", result.stdout)
        self.assertEqual([], f.make_calls())

    def origin_mains(self, f, *repos):
        return [f.git(repo, "rev-parse", "refs/remotes/origin/main") for repo in repos]

    def test_follow_brings_origin_main_up_and_keeps_the_pin(self):
        """NEW (sd:16209). Worktrees are cut from origin/main, which only the
        hub's refresh fetched. It moves on a pass that moves the pair, on one
        already at the pin and on one with no pin yet; the local main stays."""
        for case in ("moves", "at the pin", "no pin"):
            with self.subTest(case):
                f = self.fixture()
                system, pack, pinned = self.pair(f)
                mains = [f.git(repo, "rev-parse", "refs/heads/main") for repo in (system, pack)]
                if case == "moves":
                    pinned = (f.advance_origin(system), f.advance_origin(pack))
                if case != "no pin":
                    f.set_hub_pin(system, pinned[0], pack=pinned[1])
                later = [f.advance_origin(repo, path="later2") for repo in (system, pack)]

                f.run("follow", expect=0)

                self.assertEqual(later, self.origin_mains(f, system, pack))
                self.assertEqual(pinned, (f.head(system), f.head(pack)))
                self.assertEqual(mains, [f.git(repo, "rev-parse", "refs/heads/main") for repo in (system, pack)])

    def test_a_failed_fetch_of_origin_main_is_named_and_the_pin_moves(self):
        """NEW (sd:16209). Named for the report, the other checkout's too."""
        f = self.fixture()
        system, pack, _ = self.pair(f)
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        f.wrap_git("before", "*'/a/system '*refs/heads/main:*", 'echo "fatal: no route" >&2; exit 128')

        result = f.run("follow", expect=0)

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn(f"!!! failed: cannot fetch origin's main in {system}: fatal: no route", result.stdout)
        said = [line for line in result.stdout.splitlines() if line.startswith("SD_REPORT_ATTENTION")]
        self.assertEqual(1, len(said), result.stdout)
        self.assertIn("origin's default branch was not fetched in system;", said[0])
        self.assertEqual([pinned[1]], self.origin_mains(f, pack))

    def test_no_hub_pin_tag_is_a_no_op(self):
        """NEW. Until the hub pushes hub-pin, a satellite moves nothing."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        f.advance_origin(system)

        result = f.run("follow", expect=0)

        self.assertIn("no hub-pin tag yet", result.stdout)
        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertNotIn("lanes held", result.stdout)

    def test_follow_does_not_read_the_workflow_database(self):
        """NEW. A satellite's sd_db may be a build the hub refuses until follow
        moves it: follow and its drain read no registry, so it still moves."""
        f = self.fixture()
        system, pack, old = self.pair(f)
        pinned = f.advance_origin(system)
        f.set_hub_pin(system, pinned, pack=old[1])

        f.run("follow", expect=0, extra_env={"REPO_LIST_RC": "3"})

        self.assertEqual(pinned, f.head(system))


class FollowUpdateTest(unittest.TestCase):
    """follow runs `machine-setup.sh update --apply` inside the drain (sd:3168).

    The satellite job used to chain the update after follow, once the lane
    locks were released, so its satellite and bin stages could run under a
    live lane run.
    """

    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        f.satellite()
        return f

    def moved_pair(self, f):
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.pin(pack)
        old = (f.head(system), f.head(pack))
        pinned = (f.advance_origin(system), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        return system, pack, old, pinned

    def test_a_follow_that_moves_runs_the_update_while_the_lanes_are_held(self):
        """NEW. The update runs once, at the pin, with every lane lock held."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)
        lock = f.lane("some-repo")
        during = f.tmp / "during"
        hook = f'{sys.executable} {f.probe} {lock} >> {during}; git -C "{system}" rev-parse HEAD >> {during}'

        result = f.run("follow", expect=0, extra_env={"UPDATE_HOOK": hook})

        self.assertEqual(["update bin --apply", "update bin", "update satellite --apply", "update satellite"],
                         f.update_calls())
        self.assertEqual(["held", pinned[0]] * 4, during.read_text().splitlines())
        self.assertEqual("free", f.state(lock))
        self.assertIn("follow  : done", result.stdout)

    def test_the_update_never_reinstalls_the_follow_job_itself(self):
        """NEW (review round 1). A full update runs the cron and agents stages,
        which reinstall this job's own LaunchAgent; launchd then boots out the
        running follow mid-update. follow runs only the stages that need the
        locks, so it finishes and clears its marker."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)

        result = f.run("follow", expect=0)

        self.assertNotIn("bootout", f.update_calls())
        self.assertIn("follow  : done", result.stdout)
        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertFalse(f.intent.exists())

    def test_the_stages_follow_names_are_machine_setup_stages(self):
        """NEW. The stub accepts any name; the real script's STAGES must hold both."""
        script = pathlib.Path(__file__).resolve().parents[2] / "local-machine-setup" / "machine-setup.sh"
        line = next(l for l in script.read_text().splitlines() if l.startswith("STAGES="))
        for stage in ("bin", "satellite"):
            self.assertIn(stage, line.split('"')[1].split())

    def test_a_no_op_follow_runs_no_update(self):
        """PIN. At the hub's pair nothing moved, so nothing is updated."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.pin(pack)
        f.set_hub_pin(system, f.head(system), pack=f.head(pack))

        f.run("follow", expect=0)

        self.assertEqual([], f.update_calls())

    def test_a_rollback_runs_no_update(self):
        """PIN. A failed move puts the old pair back and updates nothing."""
        f = self.fixture()
        system, pack, old, _ = self.moved_pair(f)

        f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertEqual([], f.update_calls())

    def test_a_failed_update_exits_1_keeps_the_move_and_retries_next_run(self):
        """NEW. The move stays; one line names the command to run by hand.
        The marker stays too, so the next run sets up and updates again."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)

        result = f.run("follow", expect=1, extra_env={"UPDATE_RC": "1"})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn(f"!!! failed: machine-setup update bin; the checkouts stay at the hub's pin; "
                      f"by hand: sh '{system}/local-machine-setup/machine-setup.sh' update bin --apply",
                      result.stdout)
        self.assertNotIn("put ", result.stdout)
        self.assertTrue(f.intent.exists())

        f.run("follow", expect=0)

        self.assertEqual(["update bin --apply", "update bin --apply", "update bin",
                          "update satellite --apply", "update satellite"], f.update_calls())
        self.assertEqual(2, len(f.make_calls()))
        self.assertFalse(f.intent.exists())

    def test_an_update_that_exits_0_but_leaves_drift_is_a_failure(self):
        """NEW (review round 2). Neither stage's exit says its install worked:
        bin pipes bin-links through sed, and sd_db.satellite exits 0 when it
        could report. follow reads the stage's dry run after --apply, and a
        drift word there keeps the move and the marker, as a failed exit does."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)
        hook = '[ "$3" = --apply ] || [ "$2" != satellite ] || echo "  DIFFERS sd_db build: satellite 1, hub 2"'

        result = f.run("follow", expect=1, extra_env={"UPDATE_HOOK": hook})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn("  DIFFERS sd_db build: satellite 1, hub 2", result.stdout)
        self.assertIn(f"!!! failed: machine-setup update satellite left drift, named above; the checkouts stay "
                      f"at the hub's pin; by hand: sh '{system}/local-machine-setup/machine-setup.sh' "
                      f"update satellite --apply", result.stdout)
        self.assertNotIn("follow  : done", result.stdout)
        self.assertTrue(f.intent.exists())

        f.run("follow", expect=0)

        self.assertFalse(f.intent.exists())

    def test_a_dry_run_that_cannot_answer_is_a_failure(self):
        """NEW (review round 2). A failed check is an unknown result, not a pass."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)

        result = f.run("follow", expect=1, extra_env={"UPDATE_HOOK": '[ "$3" = --apply ] || exit 3'})

        self.assertIn("!!! failed: machine-setup update bin;", result.stdout)
        self.assertEqual(["update bin --apply", "update bin"], f.update_calls())
        self.assertTrue(f.intent.exists())

    def test_a_satellite_stage_that_skips_is_not_done(self):
        """NEW (class pass, review round 3). A SKIP is not drift, so no drift
        is no proof: a hub that did not answer left the build unchecked.
        follow wants the line the stage prints once the hub accepted this
        build; without it the move and the marker stay."""
        f = self.fixture()
        system, pack, _, pinned = self.moved_pair(f)
        skip = ("  SKIP    sd hub hub.example.test:8769 did not answer (timed out); "
                "the build and providers.yaml were not checked")
        hook = f'[ "$3" = --apply ] || [ "$2" != satellite ] || {{ echo "{skip}"; exit 0; }}'

        result = f.run("follow", expect=1, extra_env={"UPDATE_HOOK": hook})

        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertIn(skip, result.stdout)
        self.assertIn("!!! failed: machine-setup update satellite did not prove its end state, printed above; "
                      "the checkouts stay at the hub's pin", result.stdout)
        self.assertNotIn("follow  : done", result.stdout)
        self.assertTrue(f.intent.exists())

        f.run("follow", expect=0)

        self.assertFalse(f.intent.exists())

    def test_a_bin_status_that_stops_part_way_is_not_done(self):
        """NEW (class pass). bin pipes bin-links status through sed, so a
        status that stops part way exits 0 with no drift word. Its last
        line, PATH, is the proof that it read every link."""
        f = self.fixture()
        self.moved_pair(f)
        row = "  repo-sync        linked                 local-repo-sync/repo-sync.sh"
        hook = f'[ "$3" = --apply ] || [ "$2" != bin ] || {{ echo "{row}"; exit 0; }}'

        result = f.run("follow", expect=1, extra_env={"UPDATE_HOOK": hook})

        self.assertIn("!!! failed: machine-setup update bin did not prove its end state", result.stdout)
        self.assertEqual(["update bin --apply", "update bin"], f.update_calls())
        self.assertTrue(f.intent.exists())

    def test_the_proof_lines_are_the_ones_the_stages_print(self):
        """NEW (class pass). follow's proof patterns match what the real
        stages print: bin-links status's last line through stage_bin's sed,
        and sd_db.satellite's line for a build the hub accepted."""
        root = pathlib.Path(__file__).resolve().parents[2]
        here = (root / "local-repo-sync" / "repo-sync.sh").read_text()
        proof = {}
        for stage in PROOF:
            found = re.search(rf"^FOLLOW_PROOF_{stage}='([^']*)'$", here, re.M)
            self.assertIsNotNone(found, f"repo-sync.sh holds no FOLLOW_PROOF_{stage}='...' line")
            proof[stage] = found.group(1)
            self.assertRegex(PROOF[stage], proof[stage])
        f = self.fixture()
        links = f.tmp / "bin"
        status = subprocess.run(
            ["sh", "-c", 'sh "$1" status | sed "s/^/  /"', "sh", str(root / "local-bin-links" / "bin-links.sh")],
            capture_output=True, text=True, timeout=60, check=True,
            env={"HOME": str(f.tmp / "home"), "BIN_LINKS_DIR": str(links), "PATH": f"{links}:/usr/bin:/bin"})
        self.assertRegex(status.stdout.splitlines()[-1], proof["bin"])
        # The stage runs the pack's lib/sd_db (sd:3279).
        pack = pathlib.Path(os.environ.get("SD_ACCEPTANCE_PACK") or pathlib.Path(__file__).resolve().parents[2] / ".ci/pack")
        library = (pack / "lib" / "sd_db" / "satellite.py").read_text()
        self.assertIn('out.write(f"  {word:<7} {text}\\n")', library)
        self.assertIn('_line(out, "ok", f"sd_db {built[\'package\']} build {built[\'build\']} matches the hub\'s")',
                      library)
        self.assertRegex(f"  {'ok':<7} sd_db 0.1 build 0123abcd matches the hub's", proof["satellite"])

    def test_a_left_marker_with_no_pack_in_the_conf_still_updates(self):
        """NEW (class pass). With no pack checkout and system at the pin,
        nothing moves, and a marker an earlier failed update left is no
        proof the update ran: follow drains, runs both stages, and only
        then deletes it."""
        f = self.fixture()
        system = f.system_repo()
        f.pin(system)
        f.set_hub_pin(system, f.head(system), pack="e" * 40)
        f.leave_intent(f.head(system), "e" * 40)

        result = f.run("follow", expect=0)

        self.assertEqual(["update bin --apply", "update bin", "update satellite --apply", "update satellite"],
                         f.update_calls())
        self.assertIn("lanes held", result.stdout)
        self.assertFalse(f.intent.exists())

    def test_a_rollback_keeps_a_marker_an_earlier_update_left(self):
        """NEW (class pass). An update that failed at the old pair left the
        marker. A rollback from the next pair puts the checkouts back and
        runs make setup at the old sha, which proves nothing about that
        update, so the marker stays: when the hub pins the old pair again,
        follow sets up and updates instead of a no-op."""
        f = self.fixture()
        system, pack, old, pinned = self.moved_pair(f)
        f.leave_intent(*old)

        result = f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertEqual(old, (f.head(system), f.head(pack)))
        self.assertEqual([], f.update_calls())
        self.assertTrue(f.intent.exists())
        # Back at a pair whose update never ran: the rollback keeps the
        # earlier marker's grade, so the failed job reads as at risk.
        self.assertNotIn("data safe", result.stdout)
        self.assertIn(f"follow  : an earlier follow is unfinished ({f.intent}), "
                      "so this run does not say the data is safe\n", result.stdout)

        f.set_hub_pin(system, old[0], pack=old[1])
        f.run("follow", expect=0)

        self.assertEqual(["update bin --apply", "update bin", "update satellite --apply", "update satellite"],
                         f.update_calls())
        self.assertFalse(f.intent.exists())

    def test_follow_counts_the_drift_words_machine_setup_status_counts(self):
        """NEW. One vocabulary: follow's copy of status_stage's grep stays equal."""
        here = pathlib.Path(__file__).resolve().parents[1] / "repo-sync.sh"
        # status_stage lives in a file machine-setup.sh sources (sd:13792).
        script = here.parents[1] / "local-machine-setup" / "verbs" / "status.sh"
        status = re.search(r"grep -cE '(DIFFERS[^']*)'", script.read_text()).group(1)
        follow = re.search(r"^FOLLOW_DRIFT='([^']*)'$", here.read_text(), re.M)
        self.assertIsNotNone(follow, "repo-sync.sh holds no FOLLOW_DRIFT='...' line")
        self.assertEqual(status, follow.group(1))


class SatelliteTest(unittest.TestCase):
    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        f.satellite()
        return f

    def test_sync_on_a_satellite_never_pulls_system_or_pack(self):
        """NEW. Only follow moves them there, even on a branch."""
        f = self.fixture()
        system = f.system_repo()
        before = f.head(system)
        f.advance_origin(system)

        result = f.run("sync", expect=0)

        self.assertEqual(before, f.head(system))
        self.assertEqual("main", f.branch(system))
        self.assertIn("follow moves it", result.stdout)
        self.assertEqual([], [c for c in f.git_verbs() if c.split()[:1] == ["pull"]])

    def test_nightly_on_a_satellite_never_pulls_pack(self):
        """NEW. nightly syncs too, and leaves a branch checkout of the pack
        where it was while origin moves."""
        f = self.fixture()
        pack = f.pack_repo()
        before = f.head(pack)
        f.advance_origin(pack)

        f.run("nightly", expect=None)

        self.assertEqual(before, f.head(pack))
        self.assertEqual("main", f.branch(pack))

    def test_sync_on_a_satellite_still_pulls_other_repos(self):
        """PIN. Every other checkout syncs as before."""
        f = self.fixture()
        other = f.repo("a/other")
        new = f.advance_origin(other)

        f.run("sync", expect=0)

        self.assertEqual(new, f.head(other))

    def test_refresh_on_a_satellite_refuses_and_names_follow(self):
        """NEW. A satellite never moves to origin/main on its own."""
        f = self.fixture()
        system = f.system_repo()
        f.pin(system)
        before = f.head(system)
        f.advance_origin(system)

        result = f.run("refresh", expect=1)

        self.assertIn("only follow moves", result.stderr)
        self.assertEqual(before, f.head(system))
        self.assertIsNone(f.hub_pin(system))



class FollowPromptTest(unittest.TestCase):
    """follow refreshes the agent prompts when a move changes shared.md (sd:3262).

    A satellite's follow moved system but ran no update chain, so a new
    shared.md reached no agent's instructions file until someone ran
    `agent-prompt.sh refresh --apply` by hand.
    """

    def fixture(self):
        f = FollowFixture()
        self.addCleanup(f.destroy)
        f.satellite()
        return f

    def moved_pair(self, f, path="later"):
        system, pack = f.system_repo(), f.pack_repo()
        f.pin(system)
        f.pin(pack)
        pinned = (f.advance_origin(system, path=path, content="new rules\n"), f.advance_origin(pack))
        f.set_hub_pin(system, pinned[0], pack=pinned[1])
        return system, pack, pinned

    def test_a_move_that_changes_shared_md_refreshes_the_prompts(self):
        """REGRESSION. The refresh runs once, from the moved checkout, with
        the lanes still held, before follow says done."""
        f = self.fixture()
        system, _, pinned = self.moved_pair(f, path=SHARED_MD)
        lock = f.lane("some-repo")
        during = f.tmp / "during"
        hook = f'{sys.executable} {f.probe} {lock} >> {during}; cat "{system}/{SHARED_MD}" >> {during}'

        result = f.run("follow", expect=0, extra_env={"PROMPT_HOOK": hook})

        self.assertEqual(["refresh --apply"], f.prompt_calls())
        self.assertEqual(["held", "new rules"], during.read_text().splitlines())
        self.assertLess(result.stdout.index("agent-prompt.sh refresh --apply"),
                        result.stdout.index("follow  : done"))
        self.assertEqual(pinned[0], f.head(system))

    def test_a_move_that_changes_the_claude_only_rules_refreshes_the_prompts(self):
        """REGRESSION (sd:13539). The claude block also holds
        prompt/claude-only.md, so a move changing only it refreshes too."""
        f = self.fixture()
        self.moved_pair(f, path="local-agent-prompt/prompt/claude-only.md")

        f.run("follow", expect=0)

        self.assertEqual(["refresh --apply"], f.prompt_calls())

    def test_a_move_that_leaves_shared_md_alone_runs_no_refresh(self):
        """PIN. Only a change to shared.md calls agent-prompt.sh."""
        f = self.fixture()
        self.moved_pair(f)

        result = f.run("follow", expect=0)

        self.assertEqual([], f.prompt_calls())
        self.assertIn("follow  : done", result.stdout)

    def test_a_refused_target_is_logged_and_follow_still_exits_0(self):
        """REGRESSION. A DIFFERS target makes refresh exit 1 and write
        nothing; follow names the target and the commands, and the move
        stands."""
        f = self.fixture()
        system, pack, pinned = self.moved_pair(f, path=SHARED_MD)

        result = f.run("follow", expect=0, extra_env={"PROMPT_HOOK": PROMPT_DIFFERS, "PROMPT_RC": "1"})

        self.assertIn("  DIFFERS claude", result.stdout)
        self.assertIn(f"!!! agent-prompt.sh refresh --apply refused claude; the move stands; by hand: "
                      f"sh '{system}/local-agent-prompt/agent-prompt.sh' diff", result.stdout)
        self.assertIn("follow  : done", result.stdout)
        self.assertEqual(pinned, (f.head(system), f.head(pack)))
        self.assertFalse(f.intent.exists())

    def test_a_follow_stopped_before_the_refresh_refreshes_on_the_next_run(self):
        """REGRESSION. A run that moved system past a shared.md change and
        stopped before the refresh (here its update failed) leaves the
        marker; the next run finds system at the pin, and the marker makes
        it refresh."""
        f = self.fixture()
        system, _, pinned = self.moved_pair(f, path=SHARED_MD)
        f.run("follow", expect=1, extra_env={"UPDATE_RC": "1"})
        self.assertEqual([], f.prompt_calls())

        f.run("follow", expect=0)

        self.assertEqual(["refresh --apply"], f.prompt_calls())
        self.assertEqual(pinned[0], f.head(system))

    def test_a_rollback_runs_no_refresh(self):
        """PIN. A failed move puts system back, so its shared.md is the old one."""
        f = self.fixture()
        self.moved_pair(f, path=SHARED_MD)

        f.run("follow", expect=1, extra_env={"MAKE_HOOK": FAIL_FIRST_SETUP})

        self.assertEqual([], f.prompt_calls())


if __name__ == "__main__":
    unittest.main()
