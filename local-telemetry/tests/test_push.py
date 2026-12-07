"""`push` (sd:12652): host, sd lane and plan-window readings as OTLP metrics.

push.py runs against a temporary HOME with a small workflow database, a stub
pack library for the review rounds, a stub `sd` for the gate, and a local
HTTP server in the collector's place that keeps each request it takes.
"""

import http.server
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent

SCHEMA = """
CREATE TABLE item (id INTEGER PRIMARY KEY, repo TEXT, shipped_at TEXT);
CREATE TABLE build (id INTEGER PRIMARY KEY, item INTEGER, scope TEXT, status TEXT,
                    started TEXT, ended TEXT);
CREATE TABLE cost (id INTEGER PRIMARY KEY, timestamp TEXT, provider TEXT, bill TEXT,
                   window_minutes INTEGER, used_percent REAL, source TEXT);
"""

READS = """
def review_costs(connection, items):
    return {item: {"rounds": 3, "blocking": 2, "lane": 1, "usd": 4.5} for item in items}
"""

SD = """#!/bin/sh
[ -f "$SD_FAIL" ] && exit 1
echo '{"holders": [{"pid": 1}], "waiters": [{"pid": 2}, {"pid": 3}]}'
"""


class Collector(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((self.path, json.loads(body)))
        self.send_response(self.server.code)
        self.end_headers()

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
        self.db = sqlite3.connect(db)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.executescript("""
            INSERT INTO item VALUES (10, '~/repos/example', '2026-12-01T12:00:00+00:00');
            INSERT INTO item VALUES (11, '~/repos/example', NULL);
            INSERT INTO build VALUES (1, 10, 'build', 'done',
                '2026-12-01T10:00:00+00:00', '2026-12-01T10:30:00+00:00');
            INSERT INTO build VALUES (2, 11, 'build', 'running', '2026-12-01T11:00:00+00:00', NULL);
            INSERT INTO cost VALUES (1, '2026-12-01T09:00:00+00:00', 'codex', 'openai', 10080, 47.0, 'meter');
            INSERT INTO cost VALUES (2, '2026-12-01T09:00:00+00:00', 'codex', 'openai', NULL, NULL, 'run');
        """)
        self.db.commit()
        pack = self.root / "pack"
        (pack / "lib/sd_db").mkdir(parents=True)
        (pack / "lib/sd_db/__init__.py").write_text("", encoding="utf-8")
        (pack / "lib/sd_db/reads.py").write_text(READS, encoding="utf-8")
        stubs = self.root / "bin"
        stubs.mkdir()
        (stubs / "sd").write_text(SD, encoding="utf-8")
        (stubs / "sd").chmod(0o755)
        self.state = self.root / "state"
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Collector)
        self.server.got, self.server.code = [], 200
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("GENAI_TRACES_", "TRACES_FORWARD_"))}
        self.env.update(HOME=str(self.home), SD_PACK_ROOT=str(pack),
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
        self.assertEqual(got[("sd-workflow", "sd.build.duration")][0]["asDouble"], 1800.0)
        self.assertEqual(got[("sd-workflow", "sd.item.lane_wait")][0]["asDouble"], 5400.0)
        self.assertEqual(got[("sd-workflow", "sd.item.review_rounds")][0]["asDouble"], 3.0)
        self.assertEqual(got[("sd-workflow", "sd.item.cost")][0]["asDouble"], 4.5)
        self.assertEqual(got[("sd-workflow", "sd.gate.waiters")][0]["asDouble"], 2.0)
        self.assertEqual(got[("agent-meter", "agent.plan.used_percent")][0]["asDouble"], 47.0)
        self.assertEqual(len(got[("agent-meter", "agent.plan.used_percent")]), 1)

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

    def test_a_refused_request_keeps_the_cursor(self):
        self.server.code = 500
        done = self.push(expect=1)
        self.assertIn("did not take", done.stdout)
        self.assertFalse((self.state / "push-cursor.json").exists())
        self.server.code = 200
        self.push()
        self.assertIn(("sd-workflow", "sd.build.duration"), self.metrics())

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
        (self.state / "push-cursor.json").write_text('{"build": "x"}', encoding="utf-8")
        done = self.push(expect=1)
        self.assertIn("not [time, id]", done.stderr)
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
