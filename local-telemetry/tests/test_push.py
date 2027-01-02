"""`push` (sd:12652): host, sd lane and plan-window readings as OTLP metrics.

push.py runs against a temporary HOME with a workflow database the pinned
pack's `sd_db` makes (`SD_ACCEPTANCE_PACK`, else `.ci/pack`: run this with
`make test SUITE=telemetry`), a stub `sd` for the gate, and a local HTTP
server in the collector's place that keeps each request it takes.
"""

import datetime
import http.server
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path
from unittest import mock

import sd_db
from sd_db import reads, today
from sd_db.migrate import initialise

FOLDER = Path(__file__).resolve().parent.parent
PACK = Path(os.environ.get("SD_ACCEPTANCE_PACK") or FOLDER.parent / ".ci/pack")
REGISTRY = """\
bills:
  openai: { cost: subscription }
providers:
  codex: { start: "codex exec", vendor: openai, bill: openai, roles: [author], reader: codex-json }
roles:
  author: [codex]
"""

SD = """#!/bin/sh
[ -f "$SD_FAIL" ] && exit 1
echo '{"holders": [{"pid": 1}], "waiters": [{"pid": 2}, {"pid": 3}]}'
"""

# Fixed pages, so no case reads this machine's memory (sd:12797).
VM_STAT = """#!/bin/sh
echo 'Mach Virtual Memory Statistics: (page size of 16384 bytes)'
echo 'Pages free:                               10.'
echo 'Pages inactive:                           5.'
"""

# The cursor check of push.py before sd:16705, at commit 0514b3e1, word for word.
OLD_CHECK = '''
for key in ("build", "shipped"):
    mark = value.get(key)
    if mark is not None and not (isinstance(mark, list) and len(mark) == 2
                                 and str(mark[0]).isdigit() and type(mark[1]) is int):
        sys.exit(f"local-telemetry: FAIL — {path} {key} is not [time, id]; fix or remove it")
'''


class Collector(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((self.path, json.loads(body)))
        self.send_response(self.server.code)
        for name, value in self.server.headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(self.server.answer)

    def do_GET(self):
        # Where a followed redirect lands: an answer that reads as a delivery.
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


class Push(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        (db.parent / "providers.yaml").write_text(REGISTRY, encoding="utf-8")
        initialise(db)
        self.db = sd_db.connect(db)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = OFF")
        now = "2026-12-01T00:00:00+00:00"
        self.db.execute("INSERT INTO item (id, kind, title, status, created_at, updated_at, repo, shipped_at) "
                        "VALUES (10, 'task', 'shipped', 'done', ?, ?, '~/repos/example', "
                        "'2026-12-01T12:00:00+00:00')", (now, now))
        self.db.execute("INSERT INTO item (id, kind, title, status, created_at, updated_at, repo) "
                        "VALUES (11, 'task', 'building', 'in_progress', ?, ?, '~/repos/example')", (now, now))
        self.db.execute("INSERT INTO build (id, item, role, scope, status, started, ended) VALUES "
                        "(1, 10, 'author', 'build', 'done', '2026-12-01T10:00:00+00:00', "
                        "'2026-12-01T10:30:00+00:00')")
        self.db.execute("INSERT INTO build (id, item, role, scope, status, started) VALUES "
                        "(2, 11, 'author', 'build', 'running', '2026-12-01T11:00:00+00:00')")
        self.db.execute("INSERT INTO cost (id, timestamp, provider, bill, window_minutes, used_percent, source) "
                        "VALUES (1, '2026-12-01T09:00:00+00:00', 'codex', 'openai', 10080, 47.0, 'meter')")
        self.db.execute("INSERT INTO cost (id, timestamp, provider, bill, tokens_in, usd, source, pass) "
                        "VALUES (2, '2026-12-01T09:00:00+00:00', 'codex', 'openai', 1, 0.01, 'run', 'run-1')")
        # One build run that left two blocking review rounds.
        self.db.execute("INSERT INTO runner_run (id, build, run, branch, owner, work_path, retained_path, "
                        "created_at, updated_at, review_round, released_at) VALUES "
                        "('run-1', 1, 1, 'build/example', 'operator', '/w', '/r', ?, ?, 2, ?)", (now, now, now))
        self.db.commit()
        self.rounds = reads.review_costs(self.db, [10])[10]
        self.assertGreater(self.rounds["rounds"], 0, self.rounds)
        stubs = self.root / "bin"
        stubs.mkdir()
        (stubs / "sd").write_text(SD, encoding="utf-8")
        (stubs / "sd").chmod(0o755)
        (stubs / "vm_stat").write_text(VM_STAT, encoding="utf-8")
        (stubs / "vm_stat").chmod(0o755)
        self.now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        self.state = self.root / "state"
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Collector)
        self.server.got, self.server.code, self.server.answer = [], 200, b"{}"
        self.server.headers = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("GENAI_TRACES_", "TRACES_FORWARD_"))}
        self.env.update(HOME=str(self.home), SD_PACK_ROOT=str(PACK),
                        PATH=f"{stubs}:{os.environ['PATH']}", SD_FAIL=str(self.root / "sd-fails"))

    def push(self, expect=0):
        done = subprocess.run(
            [sys.executable, "-I", str(FOLDER / "push.py"), "--state", str(self.state),
             "--endpoint", f"http://127.0.0.1:{self.server.server_address[1]}"],
            capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done

    def metrics(self, request=-1):
        path, body = self.server.got[request]
        self.assertEqual(path, "/v1/metrics")
        out = {}
        for resource in body["resourceMetrics"]:
            service = next(a["value"]["stringValue"] for a in resource["resource"]["attributes"]
                           if a["key"] == "service.name")
            for scope in resource["scopeMetrics"]:
                for metric in scope["metrics"]:
                    out[(service, metric["name"])] = metric["gauge"]["dataPoints"]
        return out

    def test_each_source_reaches_the_metrics_endpoint(self):
        self.push()
        got = self.metrics()
        self.assertIn(("host", "system.cpu.load_average.5m"), got)
        self.assertIn(("host", "system.filesystem.free"), got)
        self.assertEqual(got[("host", "system.memory.available")][0]["asDouble"], 15.0 * 16384)
        self.assertEqual(got[("sd-workflow", "sd.build.duration")][0]["asDouble"], 1800.0)
        self.assertEqual(got[("sd-workflow", "sd.item.lane_wait")][0]["asDouble"], 5400.0)
        # The pack's own count and cost for the item, whatever they are.
        self.assertEqual(got[("sd-workflow", "sd.item.review_rounds")][0]["asDouble"],
                         float(self.rounds["rounds"]))
        self.assertEqual(got[("sd-workflow", "sd.item.cost")][0]["asDouble"], float(self.rounds["usd"]))
        self.assertEqual(got[("sd-workflow", "sd.gate.waiters")][0]["asDouble"], 2.0)
        self.assertEqual(got[("agent-meter", "agent.plan.used_percent")][0]["asDouble"], 47.0)
        self.assertEqual(len(got[("agent-meter", "agent.plan.used_percent")]), 1)

    def test_a_cost_goes_with_the_count_of_its_unpriced_runs(self):
        # Each item's runs, by what each cost: None is a run with no price.
        runs = {20: [1.5, 0.5], 21: [1.5, None], 22: [0.0], 23: [None, None]}
        for item, costs in runs.items():
            self.item(item, shipped=1, built=2)
            build = self.db.execute("SELECT id FROM build WHERE item = ?", (item,)).fetchone()["id"]
            for run, usd in enumerate(costs, 1):
                self.db.execute("INSERT INTO runner_run (id, build, run, branch, owner, work_path, retained_path, "
                                "created_at, updated_at, released_at) VALUES "
                                "(?, ?, ?, 'build/example', 'operator', '/w', '/r', ?, ?, ?)",
                                (f"{item}-{run}", build, run, *[self.ago(2)] * 3))
                self.db.execute("INSERT INTO cost (timestamp, provider, bill, tokens_in, usd, source, pass) "
                                "VALUES (?, 'codex', 'openai', 1, ?, 'run', ?)", (self.ago(2), usd, f"{item}-{run}"))
        self.db.commit()
        self.push()
        # Nothing priced sends no dollar amount: $0 would read as free.
        self.assertEqual(self.points("sd.item.cost"), {20: [(1.0, 2.0)], 21: [(1.0, 1.5)], 22: [(1.0, 0.0)]})
        self.assertEqual(self.points("sd.item.cost.unpriced"),
                         {20: [(1.0, 0.0)], 21: [(1.0, 1.0)], 22: [(1.0, 0.0)], 23: [(1.0, 2.0)]})

    def test_a_second_run_sends_no_event_twice(self):
        self.push()
        self.push()
        got = self.metrics()
        self.assertNotIn(("sd-workflow", "sd.build.duration"), got)
        self.assertNotIn(("agent-meter", "agent.plan.used_percent"), got)
        self.assertIn(("host", "system.cpu.load_average.1m"), got)
        self.db.execute("UPDATE build SET status = 'done', ended = '2026-12-01T11:10:00+00:00' WHERE id = 2")
        self.db.commit()
        self.push()
        points = self.metrics()[("sd-workflow", "sd.build.duration")]
        self.assertEqual([p["asDouble"] for p in points], [600.0])

    # sd:16705: the cursor was the last [time, id], so an older id that
    # ended in the same second, committed after the poll, sorted behind it.
    LAST = "2026-12-01T10:30:00+00:00"

    def add_build(self, build, ended):
        self.db.execute("INSERT INTO build (id, item, role, scope, status, started, ended) VALUES "
                        "(?, 11, 'author', 'build', 'done', '2026-12-01T10:00:00+00:00', ?)", (build, ended))
        self.db.commit()

    def sent(self, name="sd.build.duration", label="build"):
        """The LABEL of each point the last request held."""
        return sorted(int(a["value"]["intValue"])
                      for p in self.metrics().get(("sd-workflow", name), ())
                      for a in p["attributes"] if a["key"] == label)

    def test_a_lower_id_of_the_same_second_is_sent_once(self):
        self.add_build(50, self.LAST)
        self.push()
        self.assertEqual(self.sent(), [1, 50])
        self.add_build(40, self.LAST)
        self.push()
        self.assertEqual(self.sent(), [40])
        self.push()
        self.assertEqual(self.sent(), [])

    def test_a_late_commit_of_an_earlier_second_is_sent_once(self):
        self.push()
        self.add_build(40, "2026-12-01T10:28:00+00:00")
        self.push()
        self.assertEqual(self.sent(), [40])
        self.push()
        self.assertEqual(self.sent(), [])

    def test_a_lower_item_shipped_in_the_same_second_is_sent_once(self):
        self.push()
        self.assertEqual(self.sent("sd.item.cost", "item"), [10])
        self.db.execute("INSERT INTO item (id, kind, title, status, created_at, updated_at, repo, shipped_at) "
                        "SELECT 9, kind, title, status, created_at, updated_at, repo, shipped_at "
                        "FROM item WHERE id = 10")
        self.db.commit()
        self.push()
        self.assertEqual(self.sent("sd.item.cost", "item"), [9])
        self.push()
        self.assertEqual(self.sent("sd.item.cost", "item"), [])

    def test_a_late_id_survives_a_refused_request(self):
        self.add_build(50, self.LAST)
        self.push()
        self.add_build(40, self.LAST)
        before = (self.state / "push-cursor.json").read_text(encoding="utf-8")
        self.server.code = 500
        self.push(expect=1)
        self.assertEqual((self.state / "push-cursor.json").read_text(encoding="utf-8"), before)
        self.server.code = 200
        self.push()
        self.assertEqual(self.sent(), [40])

    def test_a_cursor_of_the_old_shape_sends_nothing_again(self):
        # Before sd:16705 a mark was the last event's [time, id] alone.
        self.add_build(5, "2026-12-01T10:29:00+00:00")
        self.push()
        path = self.state / "push-cursor.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        at = "1796121000000000000"
        value["build"] = [at, 1]
        path.write_text(json.dumps(value), encoding="utf-8")
        self.push()
        self.assertEqual(self.sent(), [])
        self.add_build(4, "2026-12-01T10:29:00+00:00")
        self.push()
        self.assertEqual(self.sent(), [4])

    def test_the_readme_rollback_gives_older_code_a_cursor_it_reads(self):
        self.state = self.home / ".local/state/system/telemetry"
        path = self.state / "push-cursor.json"

        def old_check():
            exec(OLD_CHECK, {"value": json.loads(path.read_text(encoding="utf-8")), "path": path, "sys": sys})

        section = (FOLDER / "README.md").read_text(encoding="utf-8").partition("## Rolling back push.py")[2]
        command = textwrap.dedent(section.partition("```sh\n")[2].partition("   ```")[0])
        self.item(20, self.merged(5, "a"))
        # Of one second, the higher id is the newest.
        self.add_build(9, self.LAST)
        self.add_build(10, self.LAST)
        self.push()
        before = json.loads(path.read_text(encoding="utf-8"))
        with self.assertRaisesRegex(SystemExit, "build is not \\[time, id\\]"):
            old_check()
        # Twice: a second run finds the old shape and changes nothing.
        for _ in range(2):
            subprocess.run(["/bin/sh", "-c", command], check=True, env=self.env, timeout=60)
            old_check()
            after = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(after, dict(before, build=before["build"][-1], shipped=before["shipped"][-1]))
        self.assertEqual(after["build"][1], 10)
        self.assertEqual(list(after["delivered"]), ["20"])
        self.assertEqual(after["meter"], 1)
        self.push()
        self.assertEqual(self.sent() + self.sent("sd.item.cost", "item"), [])
        # A source with no event yet has an empty list.
        path.write_text(json.dumps(dict(before, shipped=[])), encoding="utf-8")
        subprocess.run(["/bin/sh", "-c", command], check=True, env=self.env, timeout=60)
        old_check()
        self.assertNotIn("shipped", json.loads(path.read_text(encoding="utf-8")))

    def test_the_cursor_holds_the_last_minutes_alone(self):
        for build in range(100, 120):
            self.add_build(build, f"2026-12-01T09:{build - 100:02d}:00+00:00")
        self.push()
        held = json.loads((self.state / "push-cursor.json").read_text(encoding="utf-8"))["build"]
        self.assertEqual([build for _, build in held], [1])

    def read(self, cursor, **patches):
        """`sd_sources` on CURSOR: what it exports, its next cursor, and each build end it read into Python."""
        spec = importlib.util.spec_from_file_location("push_under_test", FOLDER / "push.py")
        push = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(push)
        ends, connect = [], sd_db.connect

        def counting(path, **options):
            conn = connect(path, **options)

            def row(cursor, values):
                made = sqlite3.Row(cursor, values)
                if "ended" in made.keys():
                    ends.append(made["ended"])
                return made
            conn.row_factory = row
            return conn

        with mock.patch.multiple(push, DB=self.home / ".local/share/sd/sd.db", gate=lambda *_: None,
                                 pack_library=lambda: (sd_db, reads, today), **patches), \
                mock.patch.object(sd_db, "connect", counting):
            sources, moved = push.sd_sources(cursor, [])
        return [source.otlp("host.example.test") for source in sources], moved, ends

    def history(self):
        """400 old builds, then ends in and near the overlap, in each form a row can hold."""
        for build in range(1000, 1400):
            self.add_build(build, f"2026-11-{build % 28 + 1:02d}T08:00:00+00:00")
        for build, ended in ((40, "2026-12-01T10:25:00+00:00"), (41, "2026-12-01T10:24:59+00:00"),
                             (42, "2026-12-01T12:26:00+02:00"), (43, "2026-12-01T10:29:59.999999+00:00"),
                             (44, "2026-12-01T10:30:00Z"), (45, "2026-12-01T10:31:00"), (46, "yesterday"),
                             (47, "2026-12-01T05:24:00-05:00"), (48, "2026-12-02T09:25:30+23:00")):
            self.add_build(build, ended)

    MARK = "1796121000000000000"  # LAST, build 1's end

    # sd:16724: each run read every ended build, 4418 of them, twice.
    def test_old_builds_stay_in_the_database(self):
        self.history()
        _, moved, ends = self.read({"build": [[self.MARK, 1]], "shipped": [["1796126400000000000", 10]]})
        self.assertEqual([end for end in ends if end.startswith("2026-11")], [])
        self.assertLessEqual(len(ends), 10)
        # An item that ships reads its own builds alone.
        _, _, ends = self.read(dict(moved, shipped=[]))
        self.assertEqual([end for end in ends if end.startswith("2026-11")], [])

    def test_the_range_sends_what_the_whole_history_did(self):
        self.history()
        for mark in (None, [], [self.MARK, 1], [[self.MARK, 1]], [["1796120700000000000", 40], [self.MARK, 1]]):
            with self.subTest(mark=mark):
                cursor = {"build": mark, "shipped": None}
                got, moved, _ = self.read(cursor)
                whole, whole_moved, _ = self.read(cursor, since=lambda mark: None)
                self.assertEqual(got, whole)
                self.assertEqual(moved, whole_moved)

    # sd:16691: a task sd-ship closes has a delivery note and no shipped_at,
    # so none of 480 deliveries in a week reached the collector.
    SHA = {name: name * 40 for name in "abcdef"}

    def item(self, number, *notes, shipped=None, built=None):
        """Item NUMBER with (age, kind, body) NOTES; an age is hours before now."""
        self.db.execute("INSERT OR IGNORE INTO item (id, kind, title, status, created_at, updated_at, repo) VALUES "
                        "(?, 'task', 'delivered', 'done', ?, ?, '~/repos/example')", (number, self.ago(99), self.ago(99)))
        if shipped is not None:
            self.db.execute("UPDATE item SET shipped_at = ? WHERE id = ?", (self.ago(shipped), number))
        if built is not None:
            self.db.execute("INSERT INTO build (item, role, scope, status, started, ended) VALUES "
                            "(?, 'author', 'build', 'done', ?, ?)", (number, self.ago(built + 1), self.ago(built)))
        for age, kind, body in notes:
            self.db.execute("INSERT INTO note (item, timestamp, kind, body) VALUES (?, ?, ?, ?)",
                            (number, self.ago(age), kind, body))
        self.db.commit()

    def ago(self, hours):
        return (self.now - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")

    def merged(self, age, sha):
        return age, "comment", f"Code delivery https://example.test/o/r/pull/7 at {self.SHA[sha]}"

    def done(self, age, sha):
        return age, "status_change", f"in_progress -> done by sd-ship: delivered at {self.SHA[sha]}"

    def points(self, name, skip=10):
        """The last request's NAME points as {item: [(hours before now, value)]}, without the fixture's item."""
        out = {}
        for point in self.metrics().get(("sd-workflow", name), []):
            item = next(int(a["value"]["intValue"]) for a in point["attributes"] if a["key"] == "item")
            if item != skip:
                age = (self.now.timestamp() - int(point["timeUnixNano"]) / 1e9) / 3600
                out.setdefault(item, []).append((round(age, 3), point["asDouble"]))
        return out

    def test_a_delivery_with_no_shipped_at_is_sent_once(self):
        self.item(20, self.merged(5, "a"), built=6)                       # a merged pull request
        self.item(21, self.done(4, "b"), built=7)                         # a verified completion
        self.item(22, (3, "status_change", "ready -> done by operator: no longer needed"))  # closed by hand
        self.item(23, shipped=2, built=3)                                 # an explicit shipment
        self.item(24, self.merged(9, "c"), self.done(9, "c"), shipped=8, built=10)          # both records
        self.item(25, self.merged(24 * 40, "d"))                          # before the replay's bound
        self.push()
        self.assertEqual(self.points("sd.item.lane_wait"),
                         {20: [(5, 3600)], 21: [(4, 10800)], 23: [(2, 3600)], 24: [(8, 7200)]})
        for name in ("sd.item.review_rounds", "sd.item.review_rounds.lane", "sd.item.cost"):
            self.assertEqual(sorted(self.points(name)), [20, 21, 23, 24], name)
        self.push()
        self.assertEqual(self.points("sd.item.lane_wait"), {})
        self.assertEqual(self.points("sd.item.review_rounds"), {})

    def test_later_evidence_of_one_delivery_is_not_a_second_one(self):
        self.item(20, self.merged(5, "a"), built=6)
        self.item(21, self.merged(5, "b"))
        self.push()
        self.assertEqual(sorted(self.points("sd.item.cost")), [20, 21])
        self.item(20, self.done(1, "a"), (0.5, "status_change", "ready -> done by operator: checked"))
        self.item(21, shipped=1)
        self.push()
        self.assertEqual(self.points("sd.item.cost"), {})
        # Another commit is another delivery. A build that ended after it is not what it waited on.
        self.item(20, self.merged(0.4, "c"), built=0.1)
        self.push()
        self.assertEqual(self.points("sd.item.lane_wait"), {20: [(0.4, 5.6 * 3600)]})

    def test_a_cursor_from_before_deliveries_replays_them_and_no_shipment(self):
        self.item(20, self.merged(5, "a"))
        self.item(23, shipped=2)
        mark = [str(int((self.now.timestamp() - 3600)) * 10**9), 999]
        self.state.mkdir()
        (self.state / "push-cursor.json").write_text(json.dumps({"build": mark, "shipped": mark, "meter": 1}))
        self.server.code = 500
        self.push(expect=1)
        self.server.code = 200
        self.push()
        self.assertEqual(sorted(self.points("sd.item.cost")), [20])
        self.push()
        self.assertEqual(self.points("sd.item.cost"), {})

    def test_a_remembered_delivery_ages_out_of_the_cursor(self):
        self.item(20, self.merged(5, "a"))
        self.state.mkdir()
        old = str(int(self.now.timestamp() - 40 * 86400) * 10**9)
        (self.state / "push-cursor.json").write_text(json.dumps({"delivered": {"9": [old, self.SHA["b"]]}}))
        self.push()
        cursor = json.loads((self.state / "push-cursor.json").read_text())
        self.assertEqual(list(cursor["delivered"]), ["20"])

    def test_a_delivered_cursor_of_another_shape_is_refused(self):
        self.state.mkdir()
        for value in ([], {"20": "x"}, {"20": ["1"]}, {"20": ["x", "a"]}, {"20": ["1", 2]}):
            with self.subTest(value=value):
                (self.state / "push-cursor.json").write_text(json.dumps({"delivered": value}))
                self.assertIn("delivered", self.push(expect=1).stderr)

    def test_a_refused_request_keeps_the_cursor(self):
        self.server.code = 500
        done = self.push(expect=1)
        self.assertIn("did not take", done.stdout)
        self.assertFalse((self.state / "push-cursor.json").exists())
        self.server.code = 200
        self.push()
        self.assertIn(("sd-workflow", "sd.build.duration"), self.metrics())

    def test_a_partial_rejection_keeps_the_cursor(self):
        # Class: the collector's answer trusted before its body is read
        # (review round 1): 200 with rejected points is not a delivery.
        self.server.answer = b'{"partialSuccess": {"rejectedDataPoints": "2", "errorMessage": "bad"}}'
        done = self.push(expect=1)
        self.assertIn("rejected 2", done.stdout)
        self.assertFalse((self.state / "push-cursor.json").exists())

    def test_an_answer_of_another_shape_keeps_the_cursor(self):
        for answer in (b"<html>", b"[]", b'{"partialSuccess": []}',
                       b'{"partialSuccess": {"rejectedDataPoints": "x"}}'):
            with self.subTest(answer=answer):
                self.server.answer = answer
                self.push(expect=1)
                self.assertFalse((self.state / "push-cursor.json").exists())

    # Class (review round 3): the cursor moves on an answer that does not
    # prove the collector took every point. Each case below is an answer
    # that proves nothing, or says some points went; the cursor stays.
    REJECTION = b'{"partialSuccess": {"rejectedDataPoints": "2", "errorMessage": "bad"}}'

    def assert_unproven(self, answer=b"{}", code=200, headers=()):
        self.server.answer, self.server.code, self.server.headers = answer, code, list(headers)
        done = self.done = self.push(expect=1)
        self.assertIn("FAIL", done.stdout)
        self.assertNotIn("Traceback", done.stderr)
        self.assertFalse((self.state / "push-cursor.json").exists())

    def test_a_rejection_behind_a_megabyte_of_whitespace_keeps_the_cursor(self):
        self.assert_unproven(b" " * (1 << 20) + self.REJECTION)

    def test_an_answer_over_the_size_limit_keeps_the_cursor(self):
        self.assert_unproven(b'{"partialSuccess": {"errorMessage": "' + b"x" * (1 << 20) + b'"}}')

    def test_an_empty_answer_keeps_the_cursor(self):
        for answer in (b"", b" \n"):
            with self.subTest(answer=answer):
                self.assert_unproven(answer)

    def test_a_repeated_key_keeps_the_cursor(self):
        self.assert_unproven(b'{"partialSuccess": {"rejectedDataPoints": "2"}, "partialSuccess": {}}')
        self.assert_unproven(b'{"partialSuccess": {"rejectedDataPoints": "2", "rejectedDataPoints": "0"}}')

    def test_a_rejection_in_the_proto_field_names_keeps_the_cursor(self):
        self.assert_unproven(b'{"partial_success": {"rejected_data_points": "2"}}')
        self.assert_unproven(b'{"partialSuccess": {"rejected_data_points": 2}}')
        self.assert_unproven(b'{"partialSuccess": {}, "partial_success": {"rejectedDataPoints": 1}}')

    def test_a_count_in_another_number_form_keeps_the_cursor(self):
        for count in (b"2.0", b'"2.0"', b'"2e0"', b"-1", b"true", b"null", b'" 2"', b"[2]"):
            with self.subTest(count=count):
                self.assert_unproven(b'{"partialSuccess": {"rejectedDataPoints": ' + count + b"}}")

    def test_a_count_too_long_for_an_int64_keeps_the_cursor(self):
        # sd:12797: a 5000-digit string raised past int()'s digit limit
        # and left a traceback, not the delivery error text.
        for digits in (20, 40, 5000):
            with self.subTest(digits=digits):
                self.assert_unproven(b'{"partialSuccess": {"rejectedDataPoints": "'
                                     + b"9" * digits + b'"}}')
                self.assertIn("is not a count; the cursor stays", self.done.stdout)
                self.assertLess(len(self.done.stdout), 1000)

    def test_a_status_other_than_200_keeps_the_cursor(self):
        for code in (201, 202, 204, 206):
            with self.subTest(code=code):
                self.assert_unproven(code=code)

    def test_a_redirect_is_not_followed_to_a_delivery(self):
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                self.assert_unproven(code=code, headers=[("Location", "/elsewhere")])

    def test_an_answer_cut_short_keeps_the_cursor(self):
        self.assert_unproven(b'{"partialSuccess"', headers=[("Content-Length", "4096")])

    def test_a_zero_count_with_a_warning_is_a_delivery(self):
        for answer in (b'{"partialSuccess": {"rejectedDataPoints": "0", "errorMessage": "note"}}',
                       b'{"partialSuccess": {"rejectedDataPoints": 0}}', b"{}"):
            with self.subTest(answer=answer):
                self.server.answer = answer
                self.push()
        self.assertTrue((self.state / "push-cursor.json").exists())

    def test_an_empty_partial_success_is_a_delivery(self):
        self.server.answer = b'{"partialSuccess": {}}'
        self.push()
        self.assertTrue((self.state / "push-cursor.json").exists())

    def test_a_failed_source_fails_the_run_and_keeps_the_cursor(self):
        (self.root / "sd-fails").write_text("", encoding="utf-8")
        done = self.push(expect=1)
        self.assertIn("FAIL — sd gate status", done.stdout)
        self.assertNotIn("OK", done.stdout)
        self.assertFalse((self.state / "push-cursor.json").exists())

    def test_a_satellite_sends_host_readings_alone(self):
        (self.home / ".config/sd").mkdir(parents=True)
        (self.home / ".config/sd/hub.json").write_text('{"hub": "hub.example.test"}', encoding="utf-8")
        self.push()
        self.assertEqual({service for service, _ in self.metrics()}, {"host"})

    def test_a_bad_timestamp_is_skipped_not_sent(self):
        self.db.execute("UPDATE build SET ended = 'yesterday' WHERE id = 1")
        self.db.commit()
        self.push()
        self.assertNotIn(("sd-workflow", "sd.build.duration"), self.metrics())

    def test_a_cursor_of_another_shape_is_refused(self):
        self.state.mkdir()
        for mark in ('"x"', '[["1", 2], ["x", 3]]', '[["1", "2"]]', '[1]', '{"1": 2}', '["²", 1]', '[["²", 1]]'):
            with self.subTest(mark=mark):
                (self.state / "push-cursor.json").write_text('{"build": ' + mark + '}', encoding="utf-8")
                done = self.push(expect=1)
                self.assertIn("is not a list of [time, id]", done.stderr)
                self.assertEqual(self.server.got, [])

    def test_the_wrapper_sends_nothing_in_mode_off(self):
        config = self.root / "config" / "telemetry"
        config.mkdir(parents=True)
        (config / ".env").write_text("GENAI_TRACES_MODE=off\n", encoding="utf-8")
        # The test server in the collector's place: a wrong answer reaches no real one.
        env = dict(self.env, SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
                   GENAI_TRACES_HTTP_PORT=str(self.server.server_address[1]))
        done = subprocess.run(["/bin/sh", str(FOLDER / "telemetry.sh"), "push"], capture_output=True,
                              text=True, env=env,
                              timeout=60)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(self.server.got, [])


if __name__ == "__main__":
    unittest.main()
