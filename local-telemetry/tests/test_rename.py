"""The rename from local-genai-traces (sd:12652): the old config folder,
the alias, and the one move of the old folder's data and records."""

import fcntl
import gzip
import shutil
import threading
import time

from .test_status import COLLECTOR, FOLDER, PHOENIX, StatusCase, run_grouped

ALIAS = FOLDER.parent / "local-genai-traces" / "genai-traces.sh"


class Base(StatusCase):
    def setUp(self):
        super().setUp()
        self.old = self.root / "local-genai-traces"
        self.old.mkdir()
        shutil.copy(ALIAS, self.old / ALIAS.name)

    def old_data(self):
        """What a hub's old folder holds after the checkout moved past the rename."""
        files = {
            "storage/raw/traces.jsonl": b'{"span": 1}\n',
            "storage/raw/metrics-2026-12-01T00-00-00.000-size.jsonl": b"{}\n",
            "storage/phoenix/phoenix.db": b"sqlite",
            "storage/phoenix/.hidden": b"x",
            "state/started": b"2026-12-01T00:00:00+0000\n",
        }
        for rel, data in files.items():
            path = self.old / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.old / "storage" / ".gitkeep").write_bytes(b"")
        (self.old / "state" / ".gitkeep").write_bytes(b"")
        return files

    def moved(self, rel):
        """Where adopt puts an old entry: under HOME (sd:13544)."""
        if rel.startswith("storage/"):
            return self.data / rel[len("storage/"):]
        return self.state / rel[len("state/"):]

    def docker_calls(self):
        # No log yet: a refusal before the containers stop calls no docker.
        log = self.root / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


class Rename(Base):

    def test_the_old_config_folder_is_read_until_the_new_one_exists(self):
        old = self.config / "genai-traces"
        old.mkdir()
        (old / ".env").write_text("GENAI_TRACES_MODE=off\n", encoding="utf-8")
        self.assertEqual(self.run_verb("mode", expect=0).stdout, "off\n")
        (self.config / "telemetry").mkdir()
        self.assertEqual(self.run_verb("mode", expect=0).stdout, "local\n")

    def test_the_alias_runs_the_new_tool(self):
        self.assertEqual(self.run_alias("mode").stdout, "local\n")

    def test_the_alias_declares_no_status_so_the_sweep_checks_one_tool(self):
        # sd:12797: local-health-check asks each folder's `help` for the
        # convention-6 phrase; a passed-through help made the sweep run the
        # collector's status twice and report one fault twice.
        for verb in ("help", "-h", "--help"):
            with self.subTest(verb=verb):
                done = self.run_alias(verb)
                self.assertIn("local-telemetry/telemetry.sh", done.stdout)
                self.assertNotIn("local-health-check", done.stdout + done.stderr)

    def run_alias(self, *args):
        done = run_grouped(["/bin/sh", str(self.old / ALIAS.name), *args], self.env, 60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def test_start_moves_the_old_data_with_the_containers_stopped(self):
        files = self.old_data()
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        (self.containers / PHOENIX).write_text("", encoding="utf-8")
        self.run_verb("start", expect=0)
        for rel, data in files.items():
            self.assertFalse((self.old / rel).exists(), rel)
            if rel != "state/started":
                self.assertEqual(self.moved(rel).read_bytes(), data, rel)
        calls = self.docker_calls()
        down = next(i for i, c in enumerate(calls) if c.startswith("compose") and " down" in c)
        up = next(i for i, c in enumerate(calls) if " up " in c)
        self.assertLess(down, up, calls)
        self.assertTrue((self.old / "storage" / ".gitkeep").exists())
        # A second start has nothing left to move and stops nothing.
        before = len(self.docker_calls())
        self.run_verb("start", expect=0)
        self.assertFalse(any(" down" in c for c in self.docker_calls()[before:]))

    def test_an_entry_in_both_places_is_refused_and_kept(self):
        self.old_data()
        clash = self.data / "phoenix" / "phoenix.db"
        clash.parent.mkdir(parents=True)
        clash.write_bytes(b"new")
        done = self.run_verb("start", expect=1)
        self.assertIn("in both", done.stderr)
        self.assertEqual(clash.read_bytes(), b"new")
        self.assertEqual((self.old / "storage/phoenix/phoenix.db").read_bytes(), b"sqlite")
        self.assertFalse(any(" up " in c for c in self.docker_calls()))

    def test_nothing_moves_when_the_containers_do_not_stop(self):
        files = self.old_data()
        (self.containers / "docker-down").write_text("", encoding="utf-8")
        done = self.run_verb("start", expect=1)
        self.assertIn("nothing moved", done.stderr)
        for rel in files:
            self.assertTrue((self.old / rel).exists(), rel)

    def test_a_bad_config_stops_and_moves_nothing(self):
        """start and update refuse a config up would refuse before adopt stops the old collector."""
        configs = {"no endpoint": "GENAI_TRACES_MODE=external\n",
                   "bad header": "GENAI_TRACES_MODE=external\nGENAI_TRACES_OTLP_ENDPOINT=https://otlp.example.test\n"
                                 "GENAI_TRACES_OTLP_HEADERS=apikey=change-me\n"}
        for verb in ("start", "update"):
            for name, env in configs.items():
                with self.subTest(verb=verb, config=name):
                    files = self.old_data()
                    (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
                    folder = self.config / "telemetry"
                    folder.mkdir(exist_ok=True)
                    (folder / ".env").write_text(env, encoding="utf-8")
                    log = self.root / "docker.log"
                    before = len(self.docker_calls()) if log.exists() else 0
                    self.run_verb(verb, expect=1)
                    calls = self.docker_calls()[before:] if log.exists() else []
                    self.assertFalse(any(" down" in c for c in calls), calls)
                    for rel in files:
                        self.assertTrue((self.old / rel).exists(), rel)

    def test_update_moves_the_record_and_recreates_a_started_service(self):
        self.old_data()
        self.run_verb("update", expect=0)
        self.assertTrue(self.marker().exists())
        self.assertTrue(any(" up " in c for c in self.docker_calls()))


class BeforeAdopt(Base):
    """Class: a reader or writer of this tool's data or start record that
    looks in the new folder alone while a collector started before the
    rename still writes the old one (review round 1)."""

    def rotated_in_old(self, count=1):
        raw = self.old / "storage" / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        names = [f"traces-2026-12-01T00-00-{n:02d}.000-size.jsonl" for n in range(count)]
        for name in names:
            (raw / name).write_bytes(b'{"old": 1}\n')
        return raw, names

    def configure_archive(self):
        archive = self.root / "share"
        archive.mkdir()
        folder = self.config / "telemetry"
        folder.mkdir(exist_ok=True)
        (folder / ".env").write_text(f"GENAI_TRACES_ARCHIVE_DIR={archive}\n", encoding="utf-8")
        return archive

    def test_archive_moves_rotated_files_the_old_folder_holds(self):
        raw, names = self.rotated_in_old()
        archive = self.configure_archive()
        self.run_verb("archive", expect=0)
        self.assertEqual(gzip.decompress((archive / (names[0] + ".gz")).read_bytes()), b'{"old": 1}\n')
        self.assertFalse((raw / names[0]).exists())

    def test_the_backlog_counts_the_old_folder(self):
        self.rotated_in_old(20)
        done = self.run_verb("status", expect=1)
        self.assertIn("archive behind", done.stdout)

    def test_tail_follows_the_old_live_file_until_it_moves(self):
        raw = self.old / "storage" / "raw"
        raw.mkdir(parents=True)
        (raw / "traces.jsonl").write_bytes(b"")
        stub = self.root / "bin" / "tail"
        stub.write_text('#!/bin/sh\necho "$*"\n', encoding="utf-8")
        stub.chmod(0o755)
        done = self.run_verb("tail", expect=0)
        self.assertIn(str(raw / "traces.jsonl"), done.stdout)

    def test_stop_clears_the_old_record_so_update_starts_nothing(self):
        self.old_data()
        self.run_verb("stop", expect=0)
        self.assertFalse((self.old / "state" / "started").exists())
        before = len(self.docker_calls())
        self.run_verb("update", expect=0)
        self.assertFalse(any(" up " in c for c in self.docker_calls()[before:]))
        self.assertFalse(self.marker().exists())

    def test_status_reads_the_old_record(self):
        self.old_data()
        done = self.run_verb("status", expect=1)
        self.assertIn("started 2026-12-01", done.stdout)


class OutOfTheCheckout(Base):
    """sd:13544: this folder's own storage/ and state/ move under HOME."""

    def checkout_data(self):
        files = {
            "storage/raw/traces.jsonl": b'{"span": 2}\n',
            "storage/raw/traces-2026-12-01T00-00-00.000-size.jsonl": b"{}\n",
            "storage/phoenix/phoenix.db": b"sqlite",
            "state/push-cursor.json": b'{"build": "x"}',
        }
        for rel, data in files.items():
            path = self.folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.folder / "state" / ".gitkeep").write_bytes(b"")
        return files

    def test_start_moves_the_checkout_data_with_the_containers_stopped(self):
        files = self.checkout_data()
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        self.run_verb("start", expect=0)
        for rel, data in files.items():
            self.assertFalse((self.folder / rel).exists(), rel)
            self.assertEqual(self.moved(rel).read_bytes(), data, rel)
        calls = self.docker_calls()
        down = next(i for i, c in enumerate(calls) if c.startswith("compose") and " down" in c)
        up = next(i for i, c in enumerate(calls) if " up " in c)
        self.assertLess(down, up, calls)
        self.assertTrue(self.marker().exists())

    def test_status_reads_the_record_and_backlog_left_in_the_checkout(self):
        self.checkout_data()
        (self.folder / "state" / "started").write_text("2026-12-01T00:00:00+0000\n")
        done = self.run_verb("status", expect=1)
        self.assertIn("started 2026-12-01", done.stdout)
        raw = self.folder / "storage" / "raw"
        for n in range(20):
            (raw / f"logs-2026-12-01T00-00-{n:02d}.000-size.jsonl").write_bytes(b"{}\n")
        done = self.run_verb("status", expect=1)
        self.assertIn("rotated files", done.stdout)

    def test_push_keeps_the_checkout_cursor_until_start_moves_it(self):
        # A fresh cursor under HOME would send every event again.
        self.checkout_data()
        stub = self.root / "bin" / "python3"
        stub.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" > "$STUB_DIR/push-args"\n',
                        encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        self.run_verb("push", expect=0)
        args = (self.containers / "push-args").read_text().splitlines()
        self.assertEqual(args[args.index("--state") + 1], str(self.folder / "state"))
        (self.folder / "state" / "push-cursor.json").unlink()
        self.run_verb("push", expect=0)
        args = (self.containers / "push-args").read_text().splitlines()
        self.assertEqual(args[args.index("--state") + 1], str(self.state))

    def test_a_push_before_start_leaves_nothing_in_both_places(self):
        # Review of sd:13544: the checkout's state/ held push.lock and no
        # cursor, so push wrote its lock under HOME, and every start then
        # refused "push.lock is in both". While the checkout's state/
        # holds anything, push writes there; start moves it all.
        state = self.folder / "state"
        state.mkdir()
        (state / "push.lock").write_text("")
        (state / "started").write_text("2026-12-01T00:00:00+0000\n")
        # Not named python3: adopt runs the real one for the move.
        stub = self.root / "bin" / "push-python"
        stub.write_text('#!/bin/sh\nwhile [ "$1" != --state ]; do shift; done\n'
                        'mkdir -p "$2" && : > "$2/push.lock"\n', encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        self.run_verb("push", expect=0)
        self.assertFalse((self.state / "push.lock").exists())
        done = self.run_verb("start", expect=0)
        self.assertNotIn("in both", done.stderr)
        self.assertTrue((self.state / "push.lock").exists())
        self.assertFalse((state / "push.lock").exists())
        # After the move, push writes under HOME.
        self.run_verb("push", expect=0)
        self.assertFalse((state / "push.lock").exists())

    def test_a_push_before_start_uses_the_state_of_the_folder_before_the_rename(self):
        # Lane review of sd:13544: ../local-genai-traces/state held the
        # cursor and push.lock, this folder's state/ nothing. push chose
        # HOME's state, made a second push.lock there, and start then
        # refused "push.lock is in both". push reads the folders adopt
        # moves from, the one before the rename too.
        self.old_data()
        (self.old / "state" / "push.lock").write_text("")
        (self.old / "state" / "push-cursor.json").write_text("{}")
        stub = self.root / "bin" / "push-python"
        stub.write_text('#!/bin/sh\nwhile [ "$1" != --state ]; do shift; done\n'
                        'echo "$2" > "$STUB_DIR/push-state"\n'
                        'mkdir -p "$2" && : > "$2/push.lock"\n', encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        self.run_verb("push", expect=0)
        chosen = (self.containers / "push-state").read_text().strip()
        self.assertEqual(chosen, str(self.old / "state"))
        self.assertFalse((self.state / "push.lock").exists())
        done = self.run_verb("start", expect=0)
        self.assertNotIn("in both", done.stderr)
        self.assertEqual((self.state / "push-cursor.json").read_text(), "{}")
        self.assertTrue((self.state / "push.lock").exists())
        self.run_verb("push", expect=0)
        chosen = (self.containers / "push-state").read_text().strip()
        self.assertEqual(chosen, str(self.state))

    def test_a_rollback_and_its_push_never_stop_start(self):
        # Lane round 3 of sd:13544: after the move, the checkout rolled back
        # to older code, whose scheduled push made state/push.lock and a
        # cursor in the checkout again. Rolled forward, start refused both
        # as files in both places. Of a record in both the newer stays.
        import os
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "push.lock").write_text("")
        (self.state / "push-cursor.json").write_text('{"build": 1}')
        (self.state / "started").write_text("2026-12-01T00:00:00+0000\n")
        for name in ("push.lock", "push-cursor.json", "started"):
            os.utime(self.state / name, (1_000_000_000, 1_000_000_000))
        rolled = self.folder / "state"
        rolled.mkdir(exist_ok=True)
        (rolled / ".gitkeep").write_text("")
        (rolled / "push.lock").write_text("")
        (rolled / "push-cursor.json").write_text('{"build": 9}')
        # The base's start or update wrote its record there too.
        (rolled / "started").write_text("2026-12-12T00:00:00+0000\n")
        done = self.run_verb("start", expect=0)
        self.assertNotIn("settle", done.stderr)
        self.assertEqual((self.state / "push-cursor.json").read_text(), '{"build": 9}')
        self.assertTrue((self.state / "push.lock").exists())
        self.assertEqual(sorted(p.name for p in rolled.iterdir()), [".gitkeep"])
        [parked] = list(self.state.parent.glob("telemetry.from-checkout-*"))
        self.assertEqual((parked / "push-cursor.json").read_text(), '{"build": 1}')

    def test_a_failed_rollback_push_keeps_the_home_cursor(self):
        # sd:13917 (3): a rolled-back push failed and left only push.lock
        # in the checkout's state/. Rolled forward, a push before start
        # chose that folder, read no cursor and sent every event again.
        import os
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "push-cursor.json").write_text('{"build": 9}')
        rolled = self.folder / "state"
        rolled.mkdir(exist_ok=True)
        (rolled / "push.lock").write_text("")
        stub = self.root / "bin" / "push-python"
        stub.write_text('#!/bin/sh\nwhile [ "$1" != --state ]; do shift; done\n'
                        'echo "$2" > "$STUB_DIR/push-state"\n', encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        self.run_verb("push", expect=0)
        chosen = (self.containers / "push-state").read_text().strip()
        self.assertEqual(chosen, str(self.state))
        # A rolled-back cursor older than HOME's loses too; a newer one wins.
        (rolled / "push-cursor.json").write_text('{"build": 1}')
        os.utime(rolled / "push-cursor.json", (1_000_000_000, 1_000_000_000))
        self.run_verb("push", expect=0)
        self.assertEqual((self.containers / "push-state").read_text().strip(), str(self.state))
        os.utime(self.state / "push-cursor.json", (1_000_000_000, 1_000_000_000))
        os.utime(rolled / "push-cursor.json", None)
        self.run_verb("push", expect=0)
        self.assertEqual((self.containers / "push-state").read_text().strip(), str(rolled))

    def test_of_two_cursors_the_newer_one_under_home_stays(self):
        import os
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "push-cursor.json").write_text('{"build": 9}')
        rolled = self.folder / "state"
        rolled.mkdir(exist_ok=True)
        (rolled / "push-cursor.json").write_text('{"build": 1}')
        os.utime(rolled / "push-cursor.json", (1_000_000_000, 1_000_000_000))
        self.run_verb("start", expect=0)
        self.assertEqual((self.state / "push-cursor.json").read_text(), '{"build": 9}')
        [parked] = list(self.state.parent.glob("telemetry.from-checkout-*"))
        self.assertEqual((parked / "push-cursor.json").read_text(), '{"build": 1}')

    def test_start_waits_for_a_running_push_before_it_moves_state(self):
        # Round 6: a push holds push.lock in the checkout's state/ and
        # writes its cursor there as it ends. Moved from under it, the
        # cursor lands in both places, or its write fails and the events
        # go again. start takes the lock first and moves after the push.
        files = self.checkout_data()
        lock = self.folder / "state" / "push.lock"
        held = lock.open("a")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release = threading.Timer(1.5, held.close)
        release.start()
        self.addCleanup(release.cancel)
        began = time.monotonic()
        self.run_verb("start", expect=0)
        self.assertGreaterEqual(time.monotonic() - began, 1.4)
        self.assertEqual(self.moved("state/push-cursor.json").read_bytes(),
                         files["state/push-cursor.json"])
        self.assertTrue(self.moved("state/push.lock").exists())

    def gate(self):
        """The lock push and the move share; its folder is made here."""
        self.state.parent.mkdir(parents=True, exist_ok=True)
        return self.state.parent / ".telemetry.push-or-move.lock"

    def test_a_push_during_the_move_skips_and_writes_no_cursor(self):
        # Round 7, class check-then-act: push chose its state folder, then
        # ran. A start that moved state/ in between left push writing a
        # fresh cursor in the checkout: every event went again. push now
        # chooses under a lock the move holds, and skips while it moves.
        self.checkout_data()
        stub = self.root / "bin" / "push-python"
        stub.write_text('#!/bin/sh\n: > "$STUB_DIR/pushed"\n', encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        with self.gate().open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            done = self.run_verb("push", expect=0)
        self.assertIn("SKIP", done.stdout)
        self.assertFalse((self.containers / "pushed").exists())

    def test_start_waits_for_a_push_that_chose_the_checkout_state(self):
        files = self.checkout_data()
        held = self.gate().open("a")
        fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)
        release = threading.Timer(1.5, held.close)
        release.start()
        self.addCleanup(release.cancel)
        began = time.monotonic()
        self.run_verb("start", expect=0)
        self.assertGreaterEqual(time.monotonic() - began, 1.4)
        self.assertEqual(self.moved("state/push-cursor.json").read_bytes(),
                         files["state/push-cursor.json"])

    def test_an_entry_in_both_is_refused_before_the_containers_stop(self):
        # After a checkout moved back, older code started a new store in
        # this folder. start refused only after it had stopped the
        # containers, and they stayed down.
        self.checkout_data()
        (self.data / "phoenix").mkdir(parents=True)
        (self.data / "phoenix" / "phoenix.db").write_bytes(b"new")
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        done = self.run_verb("start", expect=1)
        self.assertIn("phoenix.db is in both", done.stderr)
        self.assertFalse(any(" down" in c for c in self.docker_calls()))
        self.assertTrue((self.containers / COLLECTOR).exists())
        self.assertEqual((self.folder / "storage/phoenix/phoenix.db").read_bytes(), b"sqlite")

    def test_a_missing_move_helper_is_refused_before_the_containers_stop(self):
        self.checkout_data()
        (self.root / "lib" / "runtime_move.py").unlink()
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        done = self.run_verb("start", expect=1)
        self.assertIn("runtime_move.py", done.stderr)
        self.assertFalse(any(" down" in c for c in self.docker_calls()))
        self.assertTrue((self.containers / COLLECTOR).exists())
