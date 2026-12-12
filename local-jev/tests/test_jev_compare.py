"""The comparison arms: a Kev and a Haiku row beside every live Jev call.

Every endpoint here is a stub on loopback, and `claude` is a stub on PATH, so
no case reaches Kev, Anthropic, OpenRouter, Baseten or a real Claude login.
The arms run in a detached child process, so each case waits for the rows to
appear in a database of its own, bounded, and never sleeps a fixed time.

The promises checked:

* the caller's stdout, exit code and wait are Jev's alone, including when an
  arm hangs and the caller reads through a pipe;
* every arm gets the redacted request and nothing else;
* each arm writes one row with the Jev row's pair id, its own provider and
  model, the answer as a number, the distribution as numbers, tokens, cost;
* an unkeyed, refused, slow or switched-off arm costs the caller nothing.
"""

import errno
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class ArmServer(ThreadingHTTPServer):
    # The Haiku arm opens MAX_HAIKU_QUESTIONS connections at once; the default
    # listen backlog of 5 lets macOS reset the rest under load.
    request_queue_size = 64
from pathlib import Path

import jev
import jev_compare

from .test_jev import ENTRYPOINT, Stub
from .test_jev_metering import SENTINEL, MeteringCase, connect

import sd_db  # noqa: E402  (test_jev_metering puts it on the path)

#: The child is a fresh interpreter; it finds `sd_db` the way this one did.
SD_DB_PATH = str(Path(sd_db.__file__).resolve().parents[1])

#: How long a case waits for the arm children it started. A child bounds
#: itself once running; under gate load its start alone took over 20 s
#: (sd:3063). ponytail: fixed ceiling; a child slower than this is killed
#: and its case fails, raise it if a loaded gate ever needs more.
CHILD_CEILING = 120.0


class Arm(BaseHTTPRequestHandler):
    """One stub for every HTTP arm: Kev's System One, Anthropic's Messages,
    and the OpenAI-compatible chat completions OpenRouter and Baseten speak."""

    # An event the arm waits on before it answers, when set: a test
    # releases it, never a fixed delay.
    hold = None
    status = 200
    seen = []
    # What a prompt-adapted model answers, as the JSON text it would write.
    reply = None
    # What OpenRouter reports the call cost; json.dumps writes inf as Infinity.
    cost = 0.000185
    # An answer object Kev returns in place of its usual one, when set.
    kev_answer = None
    # A chat completion with usage but no message, when set.
    no_message = False

    # A Location every POST is redirected to with a 302, when set.
    redirect = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        # Only a followed redirect gets here: every arm request is a POST.
        Arm.seen.append({"path": self.path, "body": None,
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        Arm.seen.append({"path": self.path, "body": body,
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
        if Arm.redirect is not None:
            self.send_response(302)
            self.send_header("Location", Arm.redirect)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if Arm.hold is not None:
            Arm.hold.wait(CHILD_CEILING)
        if Arm.status != 200:
            self.send_response(Arm.status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith("/v1/systemone"):
            out = self.kev(body)
        elif self.path.endswith("/v1/messages"):
            out = {"content": [{"type": "text", "text": self.text(body)}],
                   "usage": {"input_tokens": 120, "output_tokens": 9}}
        else:
            out = {"choices": [] if Arm.no_message else
                       [{"message": {"content": self.text(body)}}],
                   "usage": {"prompt_tokens": 130, "completion_tokens": 11}}
            # OpenRouter reports the call's cost; Baseten does not.
            if self.path.startswith("/api/"):
                out["usage"]["cost"] = Arm.cost
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def kev(body):
        answers = {}
        for qid, question in body["questions"].items():
            if Arm.kev_answer is not None:
                answers[qid] = Arm.kev_answer
            elif question["type"] == "noul":
                answers[qid] = {"type": "noul", "noul": 0.81}
            elif question["type"] == "choice":
                keys = list(question["criteria"])
                answers[qid] = {"type": "choice", "choice": keys[-1], "confidence": 0.4,
                                "probabilities": {k: (0.6 if k == keys[-1] else 0.4 / (len(keys) - 1))
                                                  for k in keys}}
            else:
                answers[qid] = {"type": "score", "score": 1.44, "confidence": 0.34,
                                "probabilities": {"0": 0.0, "1": 0.56, "2": 0.44}}
        return {"model": body["model"], "answers": answers,
                "usage": {"input_tokens": 101, "output_tokens": 16},
                # Kev's server reports a float rounded to one decimal.
                "latency_ms": 495.4}

    @staticmethod
    def text(body):
        if Arm.reply is not None:
            return Arm.reply
        return json.dumps({"probability": 0.3})


class CompareCase(MeteringCase):
    def setUp(self):
        super().setUp()
        # One stub per case: a detached child an earlier case left running
        # posts to a closed port, not into this case's `Arm.seen` (sd:3063).
        arms = ArmServer(("127.0.0.1", 0), Arm)
        arms.daemon_threads = True
        threading.Thread(target=arms.serve_forever, daemon=True).start()
        self.addCleanup(arms.server_close)
        self.addCleanup(arms.shutdown)
        self.base = "http://127.0.0.1:%d" % arms.server_address[1]
        # The arm children this case starts in-process, joined at its end.
        self.children = []
        popen = subprocess.Popen

        def spawn(*args, **kwargs):
            child = popen(*args, **kwargs)
            self.children.append(child)
            return child

        patcher = unittest.mock.patch.object(subprocess, "Popen", spawn)
        patcher.start()
        self.addCleanup(self.join_children)
        self.addCleanup(patcher.stop)
        Arm.hold = None
        Arm.status = 200
        Arm.seen = []
        Arm.reply = None
        Arm.cost = 0.000185
        Arm.kev_answer = None
        Arm.no_message = False
        self.bin = Path(tempfile.mkdtemp())
        # Runs first: a held arm answers before the children are joined.
        self.addCleanup(lambda: Arm.hold is not None and Arm.hold.set())

    def env(self, **extra):
        settings = {
            # Every stage these cases call under; an unlisted one runs no arm.
            "JEV_COMPARE_STAGES": "unknown, JEV_NOTIFY,JEV_SD_REVIEW_TRIAGE",
            # The arms start only on calls that reach Jev: not jev.sh's
            # local Kev default (sd:13552).
            "JEV_LOCAL_ONLY": "0",
            "JEV_COMPARE_KEV_URL": self.base + "/v1/systemone",
            "JEV_COMPARE_HAIKU_VIA": "off",
            "JEV_COMPARE_ANTHROPIC_URL": self.base + "/v1/messages",
            "JEV_COMPARE_OPENROUTER_URL": self.base + "/api/v1/chat/completions",
            "JEV_COMPARE_BASETEN_URL": self.base + "/v1/chat/completions",
            "JEV_COMPARE_TIMEOUT": "10",
            # The arms write at once, while the case reads: past the meter's
            # 250 ms a loaded gate dropped a row as contended (sd:6276), so
            # a case waits on the writes, not a count at a fixed moment.
            "JEV_METER_BUSY_MS": "30000",
            "PYTHONPATH": SD_DB_PATH,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.config),
        }
        settings.update(extra)
        return super().env(**settings)

    def join_children(self):
        for child in self.children:
            try:
                child.wait(timeout=CHILD_CEILING)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    def wait_rows(self, count, timeout=20.0):
        """Every row once `count` exist, or a failure naming what did.

        While an arm child of this case still runs, its row may still come,
        so the wait lasts until it exits, up to `CHILD_CEILING`.
        """
        started = time.monotonic()
        while True:
            # Polled before the read: a child that exits in between has
            # written its row by then.
            running = any(child.poll() is None for child in self.children)
            found = self.rows()
            waited = time.monotonic() - started
            if len(found) >= count or waited > CHILD_CEILING or (waited > timeout and not running):
                break
            time.sleep(0.05)
        self.assertGreaterEqual(len(found), count,
                                f"expected {count} rows, got {[dict(r) for r in found]}")
        return found

    def by_arm(self, rows):
        return {row["arm"]: row for row in rows}


class TheKevArm(CompareCase):
    def test_a_noul_writes_a_kev_row_paired_with_the_jev_row(self):
        code, out = self.run_main(["noul", "is it?", "--stage", "JEV_NOTIFY"])
        self.assertEqual((code, out), (0, "0.97\n"))
        rows = self.by_arm(self.wait_rows(2))
        jev_row, kev = rows["jev"], rows["kev"]
        self.assertIsNotNone(jev_row["pair"])
        self.assertEqual(kev["pair"], jev_row["pair"])
        self.assertEqual((kev["stage"], kev["primitive"]), ("JEV_NOTIFY", "noul"))
        self.assertEqual(kev["provider"], "local")
        self.assertEqual(kev["model"], "jaredpalmer/kev-4b@v1.0")
        self.assertEqual(kev["answer"], "0.81")
        self.assertEqual((kev["tokens_in"], kev["tokens_out"]), (101, 16))
        self.assertEqual(kev["server_ms"], 495)
        self.assertEqual(kev["usd"], 0.0)
        self.assertEqual(kev["changed"], "no")
        self.assertEqual(kev["outcome"], "ok")
        self.assertIsNotNone(kev["duration_ms"])

    def test_the_kev_row_carries_the_jev_row_s_call_context(self):
        """sd:2952: filtering the ledger by a run keeps its comparison rows."""
        self.run_main(["noul", "is it?", "--gate", "0.8", "--stage", "JEV_NOTIFY"],
                      JEV_RUN="sd-review-20261007T2000-ab12")
        rows = self.by_arm(self.wait_rows(2))
        for key in ("location", "run_id", "threshold", "prompt_hash"):
            self.assertEqual(rows["kev"][key], rows["jev"][key], key)
        self.assertEqual(rows["kev"]["run_id"], "sd-review-20261007T2000-ab12")
        self.assertIsInstance(rows["kev"]["load_avg"], float)

    def test_under_the_shadow_switch_the_kev_row_joins_the_pair(self):
        """sd:2761: the arm, the judgment and the caller's own answer are one pair."""
        code, out = self.run_main(["score", "how urgent?", "--levels", "a,b,c",
                                   "--fallback", "1", "--stage", "JEV_NOTIFY"],
                                  JEV_SHADOW="1")
        self.assertEqual((code, out), (0, "1\n"))
        rows = self.by_arm(self.wait_rows(3))
        self.assertEqual(set(rows), {"jev", "baseline", "kev"})
        self.assertIsNotNone(rows["jev"]["pair"])
        self.assertEqual({row["pair"] for row in rows.values()}, {rows["jev"]["pair"]})

    def test_kev_gets_the_same_redacted_request_under_its_own_model_name(self):
        secret = "ghp_" + "a" * 36
        self.run_main(["noul", "is it?"], stdin=f"token {secret} here")
        self.wait_rows(2)
        sent = [s for s in Arm.seen if s["path"].endswith("/v1/systemone")]
        self.assertEqual(len(sent), 1)
        body = sent[0]["body"]
        self.assertEqual(body["model"], "kev-latest")
        self.assertNotIn(secret, json.dumps(body))
        self.assertIn("[REDACTED]", body["state"])
        jev_sent = Stub.seen[0]["payload"]
        self.assertEqual(body["state"], jev_sent["state"])
        self.assertEqual(body["questions"], jev_sent["questions"])

    def test_a_choice_records_the_position_and_the_distribution(self):
        self.run_main(["choice", "which?", "--criteria", "desk,phone,mail"])
        rows = self.by_arm(self.wait_rows(2))
        kev = rows["kev"]
        self.assertEqual(kev["answer"], "3")
        self.assertAlmostEqual(kev["confidence"], 0.4)
        self.assertEqual(kev["probabilities"], "0.2000,0.2000,0.6000")
        # The jev row keeps its distribution too, in the caller's order.
        self.assertEqual(rows["jev"]["probabilities"], "0.0000,0.0000,0.0000")

    def test_a_kev_answer_with_no_usable_value_is_invalid(self):
        cases = ((["noul", "is it?"], {"type": "noul"}),
                 (["choice", "which?", "--criteria", "desk,phone"],
                  {"type": "choice", "choice": "fax", "confidence": 0.9}))
        for argv, answer in cases:
            with self.subTest(primitive=argv[0]):
                Arm.kev_answer = answer
                before = len(self.rows())
                self.run_main(argv)
                kev = self.by_arm(self.wait_rows(before + 2)[before:])["kev"]
                self.assertEqual((kev["outcome"], kev["cause"]), ("invalid", "invalid"))
                self.assertIsNone(kev["answer"])

    def test_a_refused_kev_records_unavailable(self):
        code, out = self.run_main(["noul", "is it?"],
                                  JEV_COMPARE_KEV_URL="http://127.0.0.1:9/v1/systemone")
        self.assertEqual((code, out), (0, "0.97\n"))
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual((kev["outcome"], kev["cause"]), ("unavailable", "unavailable"))
        self.assertIsNone(kev["answer"])
        # And why, as the local-only row says it (sd:2973).
        self.assertEqual((kev["error_class"], kev["error_detail"]),
                         ("ConnectionRefusedError", "ECONNREFUSED"))

    def test_a_kev_that_answers_503_records_the_status(self):
        Arm.status = 503
        self.run_main(["noul", "is it?"])
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual((kev["outcome"], kev["error_class"], kev["error_detail"]),
                         ("unavailable", "HTTPError", "503"))

    def test_a_slow_kev_past_its_timeout_records_timeout(self):
        Arm.hold = threading.Event()
        self.run_main(["noul", "is it?"], JEV_COMPARE_TIMEOUT="0.2")
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual((kev["outcome"], kev["cause"]), ("timeout", "timeout"))

    def test_a_kev_that_never_answers_writes_a_timeout_row_late(self):
        """sd:2824: the live Kev took the connection and never answered. Its
        row came a timeout after the Jev row, with the Jev row's pair."""
        hung = socket.socket()
        self.addCleanup(hung.close)
        hung.bind(("127.0.0.1", 0))
        hung.listen(8)          # connections queue here and are never accepted
        code, out = self.run_main(
            ["choice", "which tier?", "--criteria", "light,standard,deep",
             "--fallback", "standard", "--stage", "JEV_SD_REVIEW_TRIAGE"],
            JEV_SHADOW="1", JEV_COMPARE_TIMEOUT="0.2",
            JEV_COMPARE_KEV_URL="http://127.0.0.1:%d/v1/systemone" % hung.getsockname()[1])
        self.assertEqual((code, out), (0, "standard\n"))
        rows = self.by_arm(self.wait_rows(3))
        kev = rows["kev"]
        self.assertEqual((kev["outcome"], kev["cause"]), ("timeout", "timeout"))
        self.assertEqual(kev["pair"], rows["jev"]["pair"])
        self.assertGreaterEqual(kev["duration_ms"], 200)

    def test_no_arm_runs_when_the_meter_is_off(self):
        self.run_main(["noul", "is it?"], JEV_METER="0")
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_no_arm_calls_out_when_there_is_no_ledger_to_record_in(self):
        missing = Path(tempfile.mkdtemp()) / "absent.db"
        self.run_main(["noul", "is it?"], JEV_METER_DB=str(missing),
                      JEV_COMPARE_HAIKU_VIA="anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_no_arm_calls_out_when_the_ledger_predates_the_arms(self):
        old = Path(tempfile.mkdtemp()) / "old.db"
        old.write_bytes(self.store.read_bytes())
        connection = connect(old)
        connection.execute("PRAGMA user_version = 16")
        connection.close()
        self.run_main(["noul", "is it?"], JEV_METER_DB=str(old),
                      JEV_COMPARE_HAIKU_VIA="anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_no_arm_calls_out_when_the_library_predates_the_arms(self):
        # An sd_db from before migration 017: it names two arms and would
        # refuse a kev or haiku row after the call had been paid for.
        lib = Path(tempfile.mkdtemp())
        (lib / "sd_db").mkdir()
        (lib / "sd_db" / "__init__.py").write_text("")
        (lib / "sd_db" / "database.py").write_text(
            "class Connection:\n"
            "    def close(self):\n"
            "        pass\n"
            "def connect(path=None, busy_timeout=0, **kw):\n"
            "    return Connection()\n")
        (lib / "sd_db" / "judgment.py").write_text(
            "ARMS = ('jev', 'baseline')\n"
            "def record(connection, **event):\n"
            "    raise ValueError('arm must be one of jev, baseline')\n")
        self.run_main(["noul", "is it?"], PYTHONPATH=str(lib),
                      JEV_COMPARE_HAIKU_VIA="anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_no_arm_runs_when_jev_is_not_called(self):
        self.run_main(["noul", "is it?", "--fallback", "0.5"], TYPESAFE_API_KEY="")
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_a_refused_key_starts_no_arm(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump({"ghp_" + "b" * 36: 1}, fh)
        self.addCleanup(os.unlink, fh.name)
        self.run_main(["noul", "is it?", "--state", fh.name, "--state-format", "json",
                       "--fallback", "0.5"])
        self.join_children()
        self.assertEqual(Arm.seen, [])

    def test_retries_start_the_arms_once(self):
        Stub.throttle_first = 2
        self.run_main(["noul", "is it?"])
        self.wait_rows(2)
        self.join_children()
        self.assertEqual(len(Arm.seen), 1)

    def test_nothing_submitted_reaches_the_ledger_from_any_arm(self):
        Arm.reply = json.dumps({"probability": 0.2})
        self.run_main(["noul", f"is {SENTINEL}?"], stdin=f"state {SENTINEL}",
                      JEV_COMPARE_HAIKU_VIA="anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.wait_rows(3)
        self.assertNotIn(SENTINEL.encode(), self.store.read_bytes())
        sent = [json.dumps(s["body"]) for s in Arm.seen]
        self.assertTrue(all(SENTINEL in body for body in sent))


class TheHaikuArm(CompareCase):
    def haiku(self, via, argv=("noul", "is it?"), **extra):
        # Kev runs for every listed stage; a closed port keeps it off the stand-in.
        env = {"JEV_COMPARE_KEV_URL": "http://127.0.0.1:9/v1/systemone", "JEV_COMPARE_HAIKU_VIA": via}
        env.update(extra)
        before = len(self.rows())    # a subtest's earlier rows must not count
        code, _out = self.run_main(list(argv), **env)
        self.assertEqual(code, 0)
        return self.by_arm(self.wait_rows(before + 3)[before:])["haiku"]

    def test_anthropic_messages(self):
        Arm.reply = json.dumps({"probability": 0.25})
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="test-anthropic-key")
        self.assertEqual((row["provider"], row["model"]), ("anthropic", "claude-haiku-4-5"))
        self.assertEqual(row["answer"], "0.25")
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (120, 9))
        # Priced from the configured list price: 120 x $1 + 9 x $5 per million.
        self.assertAlmostEqual(row["usd"], (120 * 1 + 9 * 5) / 1e6)
        sent = Arm.seen[0]
        self.assertEqual(sent["headers"]["x-api-key"], "test-anthropic-key")
        self.assertEqual(sent["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(sent["body"]["model"], "claude-haiku-4-5")
        self.assertIn("json_schema", json.dumps(sent["body"]["output_config"]))
        self.assertIn("is it?", sent["body"]["messages"][0]["content"])
        self.assertIn("a sentence", sent["body"]["messages"][0]["content"])

    def test_haiku_prices_apply_only_to_the_haiku_model(self):
        # Another model's tokens cost what that model costs: without its
        # prices the row has no cost, as on Baseten.
        Arm.reply = json.dumps({"probability": 0.25})
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k",
                         JEV_COMPARE_HAIKU_MODEL="claude-sonnet-4-5")
        self.assertEqual((row["outcome"], row["model"]), ("ok", "claude-sonnet-4-5"))
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (120, 9))
        self.assertIsNone(row["usd"])
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k",
                         JEV_COMPARE_HAIKU_MODEL="claude-sonnet-4-5",
                         JEV_COMPARE_HAIKU_USD_IN="3", JEV_COMPARE_HAIKU_USD_OUT="15")
        self.assertAlmostEqual(row["usd"], (120 * 3 + 9 * 15) / 1e6)

    def test_the_operator_key_variable_is_never_read(self):
        row = self.haiku("anthropic", ANTHROPIC_API_KEY="from-the-profile")
        self.assertEqual((row["outcome"], row["cause"]), ("unavailable", "unkeyed"))
        self.assertEqual(Arm.seen, [])

    def test_openrouter_reports_its_own_cost(self):
        Arm.reply = "```json\n" + json.dumps({"probability": 0.9}) + "\n```"
        row = self.haiku("openrouter", JEV_COMPARE_OPENROUTER_KEY="or-key")
        self.assertEqual((row["provider"], row["model"]),
                         ("openrouter", "anthropic/claude-haiku-4.5"))
        self.assertEqual(row["answer"], "0.9")
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (130, 11))
        self.assertAlmostEqual(row["usd"], 0.000185)
        sent = Arm.seen[0]
        self.assertEqual(sent["headers"]["authorization"], "Bearer or-key")
        self.assertEqual(sent["body"]["response_format"]["type"], "json_schema")

    def test_baseten_needs_a_model_and_a_key(self):
        row = self.haiku("baseten", JEV_COMPARE_BASETEN_KEY="bt-key")
        self.assertEqual((row["outcome"], row["cause"]), ("unavailable", "unkeyed"))
        self.assertEqual(Arm.seen, [])

    def test_baseten(self):
        Arm.reply = json.dumps({"probability": 0.6})
        row = self.haiku("baseten", JEV_COMPARE_BASETEN_KEY="bt-key",
                         JEV_COMPARE_BASETEN_MODEL="example/model")
        self.assertEqual((row["provider"], row["model"]), ("baseten", "example/model"))
        self.assertEqual(row["answer"], "0.6")
        self.assertEqual(Arm.seen[0]["headers"]["authorization"], "Bearer bt-key")
        # Haiku's list price is not this model's: no price set, no cost.
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (130, 11))
        self.assertIsNone(row["usd"])

    def test_baseten_cost_comes_from_its_configured_prices(self):
        Arm.reply = json.dumps({"probability": 0.6})
        row = self.haiku("baseten", JEV_COMPARE_BASETEN_KEY="bt-key",
                         JEV_COMPARE_BASETEN_MODEL="example/model",
                         JEV_COMPARE_HAIKU_USD_IN="0.5", JEV_COMPARE_HAIKU_USD_OUT="1")
        self.assertAlmostEqual(row["usd"], (130 * 0.5 + 11 * 1) / 1e6)

    def test_claude_cli(self):
        log = self.bin / "claude.log"
        stub = self.bin / "claude"
        stub.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" > "{log}"\n'
            f'cat >> "{log}"\n'
            f'pwd >> "{log}"\n'
            "cat <<'EOF'\n"
            + json.dumps({"type": "result", "subtype": "success", "is_error": False,
                          "result": "", "structured_output": {"probability": 0.7},
                          "duration_ms": 2100, "duration_api_ms": 1500,
                          "total_cost_usd": 0.0123,
                          "usage": {"input_tokens": 10, "cache_creation_input_tokens": 3000,
                                    "cache_read_input_tokens": 200, "output_tokens": 20}})
            + "\nEOF\n")
        stub.chmod(0o755)
        row = self.haiku("claude-cli")
        self.assertEqual((row["provider"], row["model"]), ("claude-cli", "haiku"))
        self.assertEqual(row["answer"], "0.7")
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (3210, 20))
        self.assertAlmostEqual(row["usd"], 0.0123)
        self.assertEqual(row["server_ms"], 1500)
        argv = log.read_text()
        for flag in ("-p", "--model", "haiku", "--output-format", "json", "--json-schema",
                     "--system-prompt", "--tools", "--strict-mcp-config",
                     "--no-session-persistence", "--setting-sources"):
            self.assertIn(flag + "\n", argv)
        self.assertIn("is it?", argv)
        # Run from an empty folder, never from the caller's checkout.
        self.assertNotIn(os.getcwd() + "\n", argv)

    def claude_stub(self, result, status=0):
        stub = self.bin / "claude"
        stub.write_text("#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n"
                        + json.dumps(result) + f"\nEOF\nexit {status}\n")
        stub.chmod(0o755)

    def test_a_claude_cli_error_result_keeps_the_usage_it_reported(self):
        failed = {"type": "result", "subtype": "error_during_execution",
                  "is_error": True, "result": "", "total_cost_usd": 0.004,
                  "duration_api_ms": 900,
                  "usage": {"input_tokens": 10, "cache_read_input_tokens": 200,
                            "output_tokens": 3}}
        for status in (0, 1):
            with self.subTest(status=status):
                self.claude_stub(failed, status)
                row = self.haiku("claude-cli")
                self.assertEqual((row["outcome"], row["cause"]),
                                 ("unavailable", "unavailable"))
                self.assertIsNone(row["answer"])
                self.assertEqual((row["tokens_in"], row["tokens_out"]), (210, 3))
                self.assertAlmostEqual(row["usd"], 0.004)

    def test_a_response_with_no_message_keeps_the_usage_it_reported(self):
        Arm.no_message = True
        row = self.haiku("openrouter", JEV_COMPARE_OPENROUTER_KEY="k")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertIsNone(row["answer"])
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (130, 11))
        self.assertAlmostEqual(row["usd"], 0.000185)

    def test_a_ledger_held_for_a_moment_still_takes_every_row(self):
        """A loaded gate holds the ledger past the meter's own bound; the
        case's rows wait for it and none drops (sd:6276)."""
        Arm.hold = threading.Event()    # the arm answers once the ledger is locked

        def hold():
            # The lock starts once the arm has asked, after Jev's own row,
            # so the arm's write meets it. SQLite connections stay in the
            # thread that opened them.
            end = time.monotonic() + CHILD_CEILING
            while not Arm.seen and time.monotonic() < end:
                time.sleep(0.01)
            holder = connect(self.store)
            try:
                holder.execute("BEGIN IMMEDIATE")
                Arm.hold.set()
                time.sleep(0.2)
                holder.execute("ROLLBACK")
            finally:
                holder.close()

        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual(row["outcome"], "ok")

    def test_an_unknown_transport_is_invalid_and_sends_nothing(self):
        row = self.haiku("carrier-pigeon")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertEqual(Arm.seen, [])

    def test_a_probability_that_is_not_a_finite_number_is_invalid(self):
        # json.loads reads NaN and Infinity, and float() takes a bool or a string.
        for value in ("NaN", "Infinity", "-Infinity", "true", '"0.5"'):
            with self.subTest(value=value):
                Arm.reply = '{"probability": %s}' % value
                row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
                self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
                self.assertIsNone(row["answer"])

    def test_an_unusable_reply_keeps_the_tokens_and_cost_it_was_billed(self):
        Arm.reply = "I think probably yes."
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (120, 9))
        self.assertAlmostEqual(row["usd"], (120 * 1 + 9 * 5) / 1e6)

    def test_a_reported_cost_that_is_not_finite_is_no_cost(self):
        Arm.cost = float("inf")    # 1.0 would read as one dollar, not as a fallback
        row = self.haiku("openrouter", JEV_COMPARE_OPENROUTER_KEY="k")
        self.assertEqual(row["outcome"], "ok")
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (130, 11))
        # The reported cost is dropped, so the list price prices the tokens.
        self.assertAlmostEqual(row["usd"], (130 * 1 + 11 * 5) / 1e6)

    def test_a_reply_that_is_not_json_is_invalid(self):
        Arm.reply = "I think probably yes."
        row = self.haiku("anthropic", JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertIsNone(row["answer"])

    def test_a_choice_is_asked_over_the_callers_keys_and_mapped_back(self):
        Arm.reply = json.dumps({"probabilities": {"desk": 0.1, "phone": 0.7, "mail": 0.2}})
        row = self.haiku("anthropic", ("choice", "which?", "--criteria",
                                       "desk=front desk,phone,mail"),
                         JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual(row["answer"], "2")
        self.assertEqual(row["probabilities"], "0.1000,0.7000,0.2000")
        # (0.7 - 1/3) / (1 - 1/3), the reference adapter's choice confidence.
        self.assertAlmostEqual(row["confidence"], 0.55, places=4)
        prompt = Arm.seen[0]["body"]["messages"][0]["content"]
        self.assertIn("desk: front desk", prompt)
        schema = Arm.seen[0]["body"]["output_config"]["format"]["schema"]
        self.assertEqual(schema["properties"]["probabilities"]["required"],
                         ["desk", "phone", "mail"])

    def test_a_choice_reply_missing_an_option_is_invalid(self):
        Arm.reply = json.dumps({"probabilities": {"phone": 1.0}})
        row = self.haiku("anthropic", ("choice", "which?", "--criteria", "desk,phone,mail"),
                         JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertIsNone(row["answer"])
        self.assertIsNone(row["probabilities"])

    def test_a_choice_reply_with_an_option_nobody_asked_for_is_invalid(self):
        Arm.reply = json.dumps({"probabilities": {"desk": 0.1, "phone": 0.6,
                                                  "mail": 0.2, "fax": 0.1}})
        row = self.haiku("anthropic", ("choice", "which?", "--criteria", "desk,phone,mail"),
                         JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual((row["outcome"], row["cause"]), ("invalid", "invalid"))
        self.assertIsNone(row["answer"])

    def test_a_score_is_the_expected_level(self):
        Arm.reply = json.dumps({"probabilities": {"0": 0.0, "1": 0.5, "2": 0.5}})
        row = self.haiku("anthropic", ("score", "how bad?", "--levels", "calm,cross,angry"),
                         JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual(row["answer"], "1.5")
        self.assertEqual(row["probabilities"], "0.0000,0.5000,0.5000")

    def test_a_batch_asks_one_request_per_question(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump({"a": {"type": "noul", "instructions": "first?"},
                       "b": {"type": "noul", "instructions": "second?"}}, fh)
        self.addCleanup(os.unlink, fh.name)
        row = self.haiku("anthropic", ("ask", "--questions", fh.name),
                         JEV_COMPARE_ANTHROPIC_KEY="k")
        self.assertEqual(len(Arm.seen), 2)
        prompts = sorted(s["body"]["messages"][0]["content"] for s in Arm.seen)
        self.assertIn("first?", prompts[0])
        self.assertNotIn("second?", prompts[0])
        self.assertEqual((row["questions"], row["tokens_in"]), (2, 240))
        self.assertIsNone(row["answer"])


class TheCallerDoesNotWait(CompareCase):
    """The reason the arms run in a detached child, through the real entrypoint."""

    def test_a_hung_arm_does_not_delay_a_piped_caller(self):
        # The arm answers only after the caller has returned: a caller
        # that waited for it hangs until the run's timeout fails the case.
        Arm.hold = threading.Event()
        env = dict(os.environ)
        env.update(self.env(PYTHON=sys.executable))
        result = subprocess.run(["sh", str(ENTRYPOINT), "noul", "is it?"],
                                input="a sentence", capture_output=True, text=True,
                                env=env, timeout=30)
        Arm.hold.set()
        self.assertEqual((result.returncode, result.stdout), (0, "0.97\n"), result.stderr)
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual(kev["outcome"], "ok")


class TheConfigFile(CompareCase):
    """jev.sh reads the arms' settings from <config>/jev/.env; the environment wins."""

    def test_the_config_file_sets_the_arms_and_an_exported_value_wins(self):
        folder = self.config / "jev"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".env").write_text(
            'JEV_COMPARE_KEV_URL="http://192.0.2.1:9/v1/systemone"\n'
            'JEV_COMPARE_HAIKU_VIA="openrouter"\n'
            'JEV_COMPARE_OPENROUTER_KEY="or-key"\n'
            'JEV_COMPARE_STAGES="unknown"\n')
        Arm.reply = json.dumps({"probability": 0.6})
        env = dict(os.environ)
        env.update(self.env(PYTHON=sys.executable))
        del env["JEV_COMPARE_HAIKU_VIA"]
        del env["JEV_COMPARE_STAGES"]
        result = subprocess.run(["sh", str(ENTRYPOINT), "noul", "is it?"],
                                input="a sentence", capture_output=True, text=True,
                                env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.by_arm(self.wait_rows(3))
        self.assertEqual(rows["kev"]["outcome"], "ok")
        self.assertEqual((rows["haiku"]["provider"], rows["haiku"]["outcome"]),
                         ("openrouter", "ok"))

    def test_an_exported_empty_switch_beats_an_on_value_in_the_config_file(self):
        folder = self.config / "jev"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".env").write_text(
            'JEV_COMPARE_STAGES="unknown"\n'
            'JEV_COMPARE_HAIKU_VIA="openrouter"\n'
            'JEV_COMPARE_OPENROUTER_KEY="or-key"\n')
        result = self.via_entrypoint(JEV_COMPARE_STAGES="", JEV_COMPARE_HAIKU_VIA="")
        self.assertEqual(result.returncode, 0, result.stderr)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(self.rows()) < 2:
            time.sleep(0.05)
        self.assertEqual([row["arm"] for row in self.rows()], ["jev"])
        self.assertEqual(Arm.seen, [])

    def via_entrypoint(self, drop=(), **extra):
        env = dict(os.environ)
        env.update(self.env(PYTHON=sys.executable, **extra))
        # JEV_STAGE too: an exported stage outside the case's list runs no arm.
        for name in ("JEV_COMPARE_KEV_URL", "JEV_COMPARE_KEV_MODEL", "KEV_MODEL",
                     "KEV_PORT", "KEV_API_KEY", "JEV_STAGE", *drop):
            if name not in extra:
                env.pop(name, None)
        return subprocess.run(["sh", str(ENTRYPOINT), "noul", "is it?"],
                              input="a sentence", capture_output=True, text=True,
                              env=env, timeout=30)

    def kev_config(self, text):
        folder = self.config / "kev"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".env").write_text(text)

    def test_the_kev_arm_follows_the_kev_service_config(self):
        # The service and the arm read one file: a checkpoint, port or key
        # changed for kev.sh serve is the one the arm asks and records.
        port = self.base.rsplit(":", 1)[1]
        self.kev_config(f'KEV_PORT="{port}"\n'
                        'KEV_MODEL="example/kev-other"\n'
                        'KEV_API_KEY="kev-test-key"\n')
        result = self.via_entrypoint()
        self.assertEqual(result.returncode, 0, result.stderr)
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual((kev["outcome"], kev["model"]), ("ok", "example/kev-other"))
        sent = [s for s in Arm.seen if s["path"] == "/v1/systemone"]
        self.assertEqual(sent[0]["headers"]["authorization"], "Bearer kev-test-key")

    def test_an_exported_empty_key_beats_the_kev_service_config(self):
        # An exported empty KEV_API_KEY switches auth off: the service key
        # must not reach a server the caller pointed the arm at.
        port = self.base.rsplit(":", 1)[1]
        self.kev_config(f'KEV_PORT="{port}"\nKEV_API_KEY="kev-test-key"\n')
        result = self.via_entrypoint(KEV_API_KEY="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.by_arm(self.wait_rows(2))["kev"]["outcome"], "ok")
        sent = [s for s in Arm.seen if s["path"] == "/v1/systemone"]
        self.assertNotIn("authorization", sent[0]["headers"])

    def keychain_secret(self, service, value):
        # A stand-in `security` on the case's PATH answers one Keychain item.
        (self.config / "shared.env").write_text("SECRETS_BACKEND=keychain\n")
        stub = self.bin / "security"
        stub.write_text('#!/bin/sh\n'
                        f'case "$*" in *"-s {service} "*) printf %s "{value}" ;; *) exit 44 ;; esac\n')
        stub.chmod(0o755)

    def test_a_secret_ref_key_in_the_kev_service_config_resolves(self):
        # kev.sh resolves `@secret:` refs through st_source_env; the arm read
        # the file raw and sent "Bearer @secret:kev-key" (sd:11498).
        port = self.base.rsplit(":", 1)[1]
        self.keychain_secret("system-tools/kev-key", "kev-from-keychain")
        self.kev_config(f'KEV_PORT="{port}"\nKEV_API_KEY="@secret:kev-key"\n')
        result = self.via_entrypoint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.by_arm(self.wait_rows(2))["kev"]["outcome"], "ok")
        sent = [s for s in Arm.seen if s["path"] == "/v1/systemone"]
        self.assertEqual(sent[0]["headers"]["authorization"], "Bearer kev-from-keychain")

    def test_a_command_that_sends_nothing_reads_no_secret(self):
        # `jev enabled` is a free readiness check: a Keychain or 1Password
        # read for the Kev key stalled it, `jev status` and `jev --help`; the
        # ref is read only as a Kev request goes (sd:11498 review).
        log = self.bin / "lookups"
        (self.config / "shared.env").write_text("SECRETS_BACKEND=keychain\n")
        stub = self.bin / "security"
        stub.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nprintf kev-from-keychain\n')
        stub.chmod(0o755)
        self.kev_config('KEV_API_KEY="@secret:kev-key"\n')
        env = dict(os.environ)
        env.update(self.env(PYTHON=sys.executable))
        for name in ("JEV_COMPARE_KEV_URL", "KEV_PORT", "KEV_API_KEY"):
            env.pop(name, None)
        for command in (["enabled"], ["--help"], ["status"]):
            with self.subTest(command=command):
                subprocess.run(["sh", str(ENTRYPOINT), *command], capture_output=True,
                               text=True, env=env, timeout=30)
                self.assertFalse(log.exists() and log.read_text(), command)

    def test_an_unresolved_kev_key_ref_is_never_sent(self):
        port = self.base.rsplit(":", 1)[1]
        self.keychain_secret("system-tools/other", "unused")
        self.kev_config(f'KEV_PORT="{port}"\nKEV_API_KEY="@secret:kev-key"\n')
        log = self.bin / "arms.log"
        result = self.via_entrypoint(JEV_COMPARE_LOG=str(log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_rows(2)
        sent = [s for s in Arm.seen if s["path"] == "/v1/systemone"]
        self.assertNotIn("authorization", sent[0]["headers"])
        # The ref is read as the arm sends, so its reason lands in the arm's log.
        self.assertIn("KEV_API_KEY", log.read_text())

    def test_a_trace_never_shows_the_kev_key(self):
        # `sh -x jev.sh` traced each assignment and export of the key the
        # kev .env names, resolved ref or plain value (sd:11498 review).
        port = self.base.rsplit(":", 1)[1]
        self.keychain_secret("system-tools/kev-key", "kev-from-keychain")
        for n, (line, value) in enumerate((('KEV_API_KEY="@secret:kev-key"', "kev-from-keychain"),
                                           ('KEV_API_KEY="kev-plain-test-key"', "kev-plain-test-key")), 1):
            with self.subTest(line=line):
                self.kev_config(f'KEV_PORT="{port}"\n{line}\n')
                env = dict(os.environ)
                env.update(self.env(PYTHON=sys.executable))
                for name in ("JEV_COMPARE_KEV_URL", "KEV_PORT", "KEV_API_KEY", "JEV_STAGE"):
                    env.pop(name, None)
                result = subprocess.run(["sh", "-x", str(ENTRYPOINT), "noul", "is it?"],
                                        input="a sentence", capture_output=True, text=True,
                                        env=env, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("+ ", result.stderr)  # the trace ran
                self.assertNotIn(value, result.stderr)
                self.wait_rows(2 * n)

    def test_an_overridden_kev_url_gets_no_service_key(self):
        # The kev .env key belongs to the server kev.sh serves; a URL the
        # caller set may be another server (sd:11498 review).
        for n, line in enumerate(('KEV_API_KEY="@secret:kev-key"',
                                  'KEV_API_KEY="kev-plain-test-key"'), 1):
            with self.subTest(line=line):
                Arm.seen = []
                self.keychain_secret("system-tools/kev-key", "kev-from-keychain")
                self.kev_config(f'KEV_PORT="9"\n{line}\n')
                result = self.via_entrypoint(JEV_COMPARE_KEV_URL=self.base + "/v1/systemone")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.wait_rows(2 * n)
                sent = [s for s in Arm.seen if s["path"] == "/v1/systemone"]
                self.assertEqual(len(sent), 1)
                self.assertNotIn("authorization", sent[0]["headers"])

    def key_sent(self, kev_port, url):
        """The Authorization header one call sends with this kev port and URL."""
        Arm.seen = []
        self.calls = getattr(self, "calls", 0) + 1
        self.kev_config(f'KEV_PORT="{kev_port}"\nKEV_API_KEY="kev-plain-test-key"\n')
        result = self.via_entrypoint(JEV_COMPARE_KEV_URL=url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.wait_rows(2 * self.calls)
        sent = [s for s in Arm.seen if s["path"].startswith("/v1/systemone")]
        self.assertEqual(len(sent), 1)
        return sent[0]["headers"].get("authorization")

    def test_an_explicit_url_of_the_kev_service_keeps_its_key(self):
        # The key follows the server, not whether a URL is set: the URL
        # kev.sh serves, written out, is still that service (review 3).
        port = self.base.rsplit(":", 1)[1]
        self.assertEqual(self.key_sent(port, self.base + "/v1/systemone"),
                         "Bearer kev-plain-test-key")

    def test_a_url_that_only_resembles_the_kev_service_gets_no_key(self):
        port = self.base.rsplit(":", 1)[1]
        url = self.base + "/v1/systemone"
        # A port that is a prefix of the URL's, a pattern, and no port.
        for kev_port in (port[:-1], "*", port + "/v1/systemone#", ""):
            with self.subTest(kev_port=kev_port):
                self.assertIsNone(self.key_sent(kev_port, url))

    def test_the_kev_arm_follows_no_redirect_with_its_key(self):
        # urllib's default opener follows a 302 and keeps Authorization, so
        # a redirecting endpoint took the service key elsewhere (review 4).
        port = self.base.rsplit(":", 1)[1]
        Arm.redirect = self.base + "/elsewhere"
        self.addCleanup(setattr, Arm, "redirect", None)
        self.kev_config(f'KEV_PORT="{port}"\nKEV_API_KEY="kev-plain-test-key"\n')
        result = self.via_entrypoint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.by_arm(self.wait_rows(2))["kev"]["outcome"], "unavailable")
        self.assertEqual([s["path"] for s in Arm.seen if s["path"] == "/elsewhere"], [])

    def test_a_jev_compare_setting_beats_the_kev_service_config(self):
        self.kev_config('KEV_PORT="9"\nKEV_MODEL="example/kev-other"\n')
        result = self.via_entrypoint(
            JEV_COMPARE_KEV_URL=self.base + "/v1/systemone",
            JEV_COMPARE_KEV_MODEL="example/kev-pinned")
        self.assertEqual(result.returncode, 0, result.stderr)
        kev = self.by_arm(self.wait_rows(2))["kev"]
        self.assertEqual((kev["outcome"], kev["model"]), ("ok", "example/kev-pinned"))


class TheArmsAreOptIn(CompareCase):
    """An unlisted stage runs no arm: a live Jev call stays what it was."""

    def call_with(self, **settings):
        from unittest import mock
        env = self.env()
        env.pop("JEV_COMPARE_HAIKU_VIA", None)
        # None unsets a variable, so a case can drop the default stage list.
        for name, value in settings.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        spawned = []
        saved = sys.stdin
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as fake, \
                mock.patch("subprocess.Popen",
                           side_effect=lambda argv, **kw: spawned.append(argv)):
            fake.write("a sentence")
            fake.seek(0)
            sys.stdin = fake
            try:
                code = jev.main(["noul", "is it?"], out=out, env=env,
                                sleep=lambda _s: None)
            finally:
                sys.stdin = saved
        self.assertEqual(code, 0)
        return spawned

    def test_with_no_stage_listed_no_arm_starts_and_no_row_is_written(self):
        self.assertEqual(self.call_with(JEV_COMPARE_STAGES=None), [])
        self.assertEqual(Arm.seen, [])
        rows = self.rows()
        self.assertEqual([row["arm"] for row in rows], ["jev"])
        self.assertIsNone(rows[0]["pair"])

class TheStageList(TheArmsAreOptIn):
    """sd:2824: an arm runs only for a stage `JEV_COMPARE_STAGES` lists."""

    def test_an_unset_or_empty_list_starts_no_arm(self):
        for stages in (None, "", " , "):
            with self.subTest(stages=stages):
                self.assertEqual(self.call_with(JEV_COMPARE_STAGES=stages), [])

    def test_only_a_listed_stage_starts_an_arm(self):
        listed = self.call_with(JEV_STAGE="JEV_SD_REVIEW_TRIAGE", JEV_COMPARE_STAGES="JEV_NOTIFY, JEV_SD_REVIEW_TRIAGE")
        self.assertEqual(len(listed), 1)
        self.assertEqual(self.call_with(JEV_STAGE="JEV_NOTIFY", JEV_COMPARE_STAGES="JEV_SD_REVIEW_TRIAGE"), [])

    def child(self, stage, **settings):
        """The child run as `jev.py` runs it; its arms finish before it returns."""
        job = {"caller": "c", "stage": stage, "pair": "0123456789abcdef",
               "question_id": None, "primitive": "noul", "questions": 1,
               "payload": {"model": "jev-latest", "state": "x",
                           "questions": {"q": {"type": "noul", "instructions": "is it?"}}}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(job, fh)
        env = self.env(**{"JEV_COMPARE_HAIKU_VIA": "anthropic", "JEV_COMPARE_ANTHROPIC_KEY": "k", **settings})
        Arm.reply = json.dumps({"probability": 0.2})
        self.assertEqual(jev_compare.main([fh.name], env=env), 0)
        return sorted(s["path"] for s in Arm.seen)

    def test_the_child_sends_nothing_for_an_unlisted_stage(self):
        self.assertEqual(self.child("JEV_NOTIFY", JEV_COMPARE_STAGES="JEV_SD_REVIEW_TRIAGE"), [])
        self.assertEqual(self.rows(), [])

    def test_the_child_asks_every_arm_for_a_listed_stage(self):
        self.assertEqual(self.child("JEV_SD_REVIEW_TRIAGE", JEV_COMPARE_STAGES="JEV_SD_REVIEW_TRIAGE"),
                         ["/v1/messages", "/v1/systemone"])
        self.assertEqual(sorted(row["arm"] for row in self.rows()), ["haiku", "kev"])

    def test_an_off_word_leaves_the_haiku_arm_out(self):
        for word in ("", "off", "0", "disabled"):
            with self.subTest(word=word):
                Arm.seen = []
                self.assertEqual(self.child("JEV_SD_REVIEW_TRIAGE", JEV_COMPARE_STAGES="JEV_SD_REVIEW_TRIAGE",
                                            JEV_COMPARE_HAIKU_VIA=word), ["/v1/systemone"])

    #: `JEV_COMPARE_STAGES` as the hub sets it on 2026-10-08 (sd:3011).
    HUB_STAGES = ("JEV_SD_REVIEW_TRIAGE", "JEV_SD_TASK_DEDUPE",
                  "JEV_SD_DOCS_LINT", "JEV_SD_FACT_CHECK", "JEV_SD_PROSE_SCORE", "JEV_SD_PUBLISH", "JEV_SD_PLAN",
                  "JEV_ADVERSARIAL_GATE", "JEV_MAIL_INTAKE", "JEV_DRIVE_INTAKE", "JEV_NOTIFY", "JEV_HEALTH_CHECK",
                  "JEV_OBSIDIAN_REVIEW", "JEV_JOB_TRIAGE", "JEV_REPO_SYNC_HYGIENE",
                  "JEV_GENAI_FIELD_AUDIT", "JEV_WEEKLY_DIGEST")

    def test_every_stage_the_hub_lists_runs_all_three_arms(self):
        # The stage list is the one switch (sd:3011).
        stages = ",".join(self.HUB_STAGES)
        for stage in self.HUB_STAGES:
            with self.subTest(stage=stage):
                self.assertEqual(len(self.call_with(JEV_STAGE=stage, JEV_COMPARE_STAGES=stages,
                                                    JEV_COMPARE_HAIKU_VIA="anthropic")), 1)
                Arm.seen = []
                self.assertEqual(self.child(stage, JEV_COMPARE_STAGES=stages),
                                 ["/v1/messages", "/v1/systemone"])
        arms = {(row["stage"], row["arm"]) for row in self.rows()}
        for stage in self.HUB_STAGES:
            self.assertLessEqual({(stage, "jev"), (stage, "kev"), (stage, "haiku")}, arms, stage)



class KevKeyTimeoutTest(unittest.TestCase):
    def test_a_secret_store_that_does_not_answer_sends_no_key_in_time(self):
        """REGRESSION (sd:11498 lane review): the ref read had no bound, so
        a secret store waiting on an unlock stalled the call before its
        request timeout started."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            (root / "config").mkdir()
            (root / "config" / "shared.env").write_text("SECRETS_BACKEND=keychain\n")
            stub = root / "bin" / "security"
            stub.write_text("#!/bin/sh\nexec sleep 30\n")
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{root / 'bin'}:/usr/bin:/bin", HOME=str(root),
                       SYSTEM_TOOLS_CONFIG=str(root / "config"))
            started = time.monotonic()
            self.assertEqual(jev.kev_key("@secret:kev-key", env, timeout=1), "")
            self.assertLess(time.monotonic() - started, 10)


class KevOpenerTest(unittest.TestCase):
    def test_the_kev_arm_uses_no_proxy(self):
        """REGRESSION (sd:11498 lead review): the Kev opener took urllib's
        default proxy handler, so with http_proxy set the resolved service
        key went through the proxy."""
        import importlib
        import urllib.request
        with unittest.mock.patch.dict(os.environ, {"http_proxy": "http://proxy.example.test:3128", "no_proxy": ""}):
            module = importlib.reload(jev_compare)
        self.addCleanup(importlib.reload, jev_compare)
        proxies = [h.proxies for h in module.KEV_OPENER.handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertEqual([p for p in proxies if p], [])

class NoRetiredStage(unittest.TestCase):
    """pack sd:8972 deletes `JEV_SD_REVIEW` and `JEV_SD_REVIEW_BLIND`, so no
    example or stage list here may name them (sd:8973)."""

    RETIRED = re.compile(r"\bJEV_SD_REVIEW(_BLIND)?\b")

    def test_no_example_names_a_retired_stage(self):
        here = Path(__file__).resolve().parent.parent
        for name in ("README.md", ".env.example"):
            with self.subTest(name=name):
                self.assertIsNone(self.RETIRED.search((here / name).read_text()))

    def test_the_hub_list_names_no_retired_stage(self):
        for stage in TheStageList.HUB_STAGES:
            self.assertIsNone(self.RETIRED.fullmatch(stage), stage)


class TheOutputCap(CompareCase):
    """The Haiku request's output cap holds the whole reply it asks for."""

    def ask(self, keys):
        job = {"payload": {"state": "s", "questions": {"q": {
            "type": "choice", "instructions": "which?",
            "criteria": {key: None for key in keys}}}}}
        env = {"JEV_COMPARE_ANTHROPIC_URL": self.base + "/v1/messages",
               "JEV_COMPARE_ANTHROPIC_KEY": "k", "JEV_COMPARE_TIMEOUT": "10"}
        return jev_compare.haiku_arm(job, env, "anthropic")

    def test_the_cap_fits_a_reply_over_every_option_kev_takes(self):
        keys = [f"option-number-{i:03d}" for i in range(255)]
        reply = json.dumps({"probabilities": {key: 0.0039 for key in keys}})
        Arm.reply = reply
        self.ask(keys)
        self.assertGreaterEqual(Arm.seen[0]["body"]["max_tokens"], len(reply.encode()))

    def test_a_reply_no_cap_could_hold_is_declined_before_the_call(self):
        keys = [f"{i:03d}-" + "x" * 600 for i in range(255)]
        with self.assertRaises(jev_compare.Declined) as caught:
            self.ask(keys)
        self.assertEqual(caught.exception.cause, "invalid")
        self.assertEqual(Arm.seen, [])


class TheHaikuOptionLimit(CompareCase):
    def test_a_choice_over_the_ledgers_option_limit_is_declined_before_any_call(self):
        job = {"payload": {"state": "s", "questions": {"q": {
            "type": "choice", "instructions": "which?",
            "criteria": {f"k{i:03d}": None for i in range(256)}}}}}
        env = {"JEV_COMPARE_ANTHROPIC_URL": self.base + "/v1/messages",
               "JEV_COMPARE_ANTHROPIC_KEY": "k", "JEV_COMPARE_TIMEOUT": "10"}
        Arm.reply = json.dumps({"probabilities": {f"k{i:03d}": 1 / 256 for i in range(256)}})
        with self.assertRaises(jev_compare.Declined) as caught:
            jev_compare.haiku_arm(job, env, "anthropic")
        self.assertEqual(caught.exception.cause, "invalid")
        self.assertEqual(Arm.seen, [])


class TheHaikuBatchLimit(CompareCase):
    """One Haiku request per question, so a batch is bounded before any call."""

    def ask(self, count):
        job = {"payload": {"state": "s", "questions": {
            f"q{i}": {"type": "noul", "instructions": "is it?"} for i in range(count)}}}
        env = {"JEV_COMPARE_ANTHROPIC_URL": self.base + "/v1/messages",
               "JEV_COMPARE_ANTHROPIC_KEY": "k", "JEV_COMPARE_TIMEOUT": "10"}
        return jev_compare.haiku_arm(job, env, "anthropic")

    def test_a_batch_at_the_limit_is_asked(self):
        self.ask(jev_compare.MAX_HAIKU_QUESTIONS)
        self.assertEqual(len(Arm.seen), jev_compare.MAX_HAIKU_QUESTIONS)

    def test_a_batch_over_the_limit_is_declined_before_any_call(self):
        with self.assertRaises(jev_compare.Declined) as caught:
            self.ask(getattr(jev_compare, "MAX_HAIKU_QUESTIONS", 8) + 1)
        self.assertEqual(caught.exception.cause, "invalid")
        self.assertEqual(Arm.seen, [])


class LocalOnly(CompareCase):
    """sd:2761: `--local-only` asks the local Kev and nothing else. Every arm
    is switched on and Jev is keyed, so a request that went anywhere but Kev
    would show in `Stub.seen` (Jev), `Arm.seen` (the Haiku path) or the
    mocked `start_arms`."""

    def env(self, **extra):
        settings = {"JEV_COMPARE_HAIKU_VIA": "anthropic",
                    "JEV_COMPARE_ANTHROPIC_KEY": "test-key"}
        settings.update(extra)
        return super().env(**settings)

    def run_local(self, argv, **extra):
        with unittest.mock.patch.object(jev, "start_arms") as arms:
            result = self.run_verbose(argv + ["--local-only"], **extra)
        self.assertEqual(arms.call_count, 0, "local-only started the arms")
        return result

    def kev_requests(self):
        return [s for s in Arm.seen if s["path"].endswith("/v1/systemone")]

    def test_it_asks_kev_alone_and_prints_its_answer(self):
        code, out, _ = self.run_local(["noul", "is it?", "--stage", "JEV_DOCS"])
        self.assertEqual((code, out), (0, "0.81\n"))
        self.assertEqual(Stub.seen, [])
        self.assertEqual([s["path"] for s in Arm.seen], ["/v1/systemone"])
        row = self.only()
        self.assertEqual((row["arm"], row["provider"], row["model"], row["stage"],
                          row["answer"], row["outcome"]),
                         ("kev", "local", "jaredpalmer/kev-4b@v1.0", "JEV_DOCS", "0.81", "ok"))

    def test_kev_gets_the_text_unredacted_and_no_typesafe_key(self):
        secret = "ghp_" + "a" * 36
        self.run_local(["noul", "is it?"], stdin=f"token {secret} here")
        sent, = self.kev_requests()
        self.assertIn(secret, sent["body"]["state"])
        self.assertEqual(sent["body"]["model"], "kev-latest")
        self.assertNotIn("authorization", sent["headers"])

    def test_a_rejected_kev_key_names_kev_api_key(self):
        Arm.status = 401
        code, _, err = self.run_local(["noul", "is it?"])
        self.assertEqual(code, 1)
        self.assertIn("KEV_API_KEY", err)
        self.assertNotIn("TYPESAFE_API_KEY", err)

    def test_no_typesafe_key_is_needed(self):
        code, out, _ = self.run_local(["noul", "is it?"], TYPESAFE_API_KEY="")
        self.assertEqual((code, out), (0, "0.81\n"))

    def test_a_stage_named_local_only_is_local_without_the_flag(self):
        with unittest.mock.patch.object(jev, "start_arms") as arms:
            code, out = self.run_main(["noul", "is it?", "--stage", "JEV_SECRET_SCAN"])
        self.assertEqual((code, out, arms.call_count, Stub.seen), (0, "0.81\n", 0, []))
        self.assertEqual(len(self.kev_requests()), 1)

    def test_a_kev_url_that_is_not_loopback_is_refused_before_sending(self):
        for url in ("http://198.51.100.7:8009/v1/systemone",
                    "http://localhost:8009/v1/systemone",
                    "http://127.0.0.1@example.test/v1/systemone",
                    "http://127.0.0.1:invalid/v1/systemone",
                    "file:///etc/hosts"):
            with self.subTest(url=url), \
                    unittest.mock.patch.object(jev.LOCAL_OPENER, "open") as send:
                code, out, err = self.run_local(["noul", "is it?", "--fallback", "keep"],
                                                JEV_COMPARE_KEV_URL=url)
                self.assertEqual((code, out), (0, "keep\n"))
                self.assertIn("not a loopback address", err)
                self.assertEqual((send.call_count, Stub.seen, Arm.seen), (0, [], []))
                self.assertEqual(self.rows()[-1]["cause"], "unavailable")

    def test_post_itself_refuses_a_remote_url(self):
        """The second check, at the one place a request is sent."""
        conf = dict(jev.settings({}), local=True, url="http://203.0.113.9/v1/systemone")
        send = unittest.mock.Mock()
        with self.assertRaises(jev.JevError):
            jev.post(conf, {"state": "x", "questions": {}}, opener=send)
        self.assertEqual(send.call_count, 0)

    def test_kev_down_is_a_decline_with_the_fallback(self):
        code, out, _ = self.run_local(["noul", "is it?", "--fallback", "keep"],
                                      JEV_COMPARE_KEV_URL="http://127.0.0.1:9/v1/systemone",
                                      JEV_RETRIES="0")
        self.assertEqual((code, out, Stub.seen), (0, "keep\n", []))
        row = self.only()
        self.assertEqual((row["arm"], row["outcome"], row["cause"]),
                         ("kev", "fallback", "unavailable"))

    def test_a_refused_kev_says_why_and_is_asked_once(self):
        """sd:2973: a loopback connect that is refused, by nothing listening
        or by a sandbox, is sent once and the row names the errno."""
        for reason, name, detail in (
                (ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"),
                 "ConnectionRefusedError", "ECONNREFUSED"),
                (PermissionError(errno.EPERM, "Operation not permitted"),
                 "PermissionError", "EPERM")):
            with self.subTest(name=name), unittest.mock.patch.object(
                    jev.LOCAL_OPENER, "open",
                    side_effect=urllib.error.URLError(reason)) as send:
                code, out, _ = self.run_local(["noul", "is it?", "--fallback", "keep"])
                self.assertEqual((code, out, send.call_count), (0, "keep\n", 1))
                row = self.rows()[-1]
                self.assertEqual((row["cause"], row["error_class"], row["error_detail"]),
                                 ("unavailable", name, detail))

    def test_a_closed_kev_port_records_connection_refused(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.run_local(["noul", "is it?", "--fallback", "keep"],
                       JEV_COMPARE_KEV_URL=f"http://127.0.0.1:{port}/v1/systemone")
        row = self.only()
        self.assertEqual((row["error_class"], row["error_detail"]),
                         ("ConnectionRefusedError", "ECONNREFUSED"))

    def test_a_failure_past_the_connect_says_why_too(self):
        # A reset while reading arrives unwrapped, past `post`'s handlers.
        with unittest.mock.patch.object(
                jev.LOCAL_OPENER, "open",
                side_effect=ConnectionResetError(errno.ECONNRESET, "Connection reset")):
            self.run_local(["noul", "is it?", "--fallback", "keep"])
        row = self.only()
        self.assertEqual((row["error_class"], row["error_detail"]),
                         ("ConnectionResetError", "ECONNRESET"))

    def test_a_kev_that_answers_503_is_retried_and_says_503(self):
        Arm.status = 503
        self.run_local(["noul", "is it?", "--fallback", "keep"], JEV_RETRIES="2")
        self.assertEqual(len(self.kev_requests()), 3)
        row = self.only()
        self.assertEqual((row["error_class"], row["error_detail"]), ("HTTPError", "503"))

    def test_the_row_names_the_last_attempt_and_not_an_earlier_one(self):
        """A 503, then a reset: the row says the reset. A 503, then an answer:
        the row says nothing failed."""
        real = jev.LOCAL_OPENER.open
        for second, want in ((ConnectionResetError(errno.ECONNRESET, "Connection reset"),
                              ("ConnectionResetError", "ECONNRESET")),
                             (None, (None, None))):
            failures = iter([urllib.error.HTTPError(jev.KEV_URL, 503, "busy", {}, None), second])

            def send(request, timeout=None):
                failure = next(failures)
                if failure is not None:
                    raise failure
                return real(request, timeout=timeout)

            with self.subTest(second=want), unittest.mock.patch.object(
                    jev.LOCAL_OPENER, "open", side_effect=send), \
                    unittest.mock.patch.object(jev.time, "sleep"):
                self.run_local(["noul", "is it?", "--fallback", "keep"], JEV_RETRIES="1")
                row = self.rows()[-1]
                self.assertEqual((row["error_class"], row["error_detail"]), want)

    def test_the_kill_switch_still_stops_it(self):
        self.write_switch("off")
        code, out, _ = self.run_local(["noul", "is it?", "--fallback", "keep"])
        self.assertEqual((code, out, Arm.seen), (0, "keep\n", []))

    def test_a_shadow_pair_is_recorded_against_the_old_answer(self):
        code, out, _ = self.run_local(["noul", "real?", "--gate", "0.5", "--shadow", "yes",
                                       "--stage", "JEV_SECRET_SCAN"])
        self.assertEqual((code, out), (0, "yes\n"))
        kev, baseline = self.rows()
        self.assertEqual((kev["arm"], kev["changed"], baseline["answer"]),
                         ("kev", "no", "1"))
        self.assertEqual(kev["pair"], baseline["pair"])

    def test_enabled_answers_for_the_local_path(self):
        def enabled(*extra, **env):
            return self.run_main(["enabled", "JEV_SECRET_SCAN", *extra], **env)[0]
        self.assertEqual(enabled("--local-only", TYPESAFE_API_KEY=""), 0)
        self.assertEqual(enabled(TYPESAFE_API_KEY=""), 0)
        self.assertEqual(enabled("--local-only", JEV_SECRET_SCAN="0"), 3)
        self.assertEqual(enabled("--local-only",
                                 JEV_COMPARE_KEV_URL="http://198.51.100.7/v1/systemone"), 3)
        self.assertEqual(enabled("--local-only",
                                 JEV_COMPARE_KEV_URL="http://127.0.0.1:invalid/v1/systemone"), 3)
        self.assertEqual(Arm.seen, [])


class TheRequestFile(unittest.TestCase):
    """The redacted request never outlives the spawn."""

    def test_no_request_file_is_left_when_the_child_never_reads_it(self):
        from unittest import mock
        folder = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, folder)
        started = []
        saved = (jev._EVENT, jev._ENV, tempfile.tempdir)
        self.addCleanup(lambda: (setattr(jev, "_EVENT", saved[0]),
                                 setattr(jev, "_ENV", saved[1]),
                                 setattr(tempfile, "tempdir", saved[2])))
        jev._EVENT = {"caller": "c", "stage": "S", "primitive": "noul", "questions": 1}
        jev._ENV = {"JEV_METER": "1", "JEV_COMPARE_HAIKU_VIA": "off", "JEV_COMPARE_STAGES": "S"}
        tempfile.tempdir = folder
        # A child that dies before it reads: Popen starts nothing.
        with mock.patch("subprocess.Popen",
                        side_effect=lambda argv, **kw: started.append((argv, kw))):
            jev.start_arms({"questions": {"q": {"type": "noul"}}})
        self.assertEqual(len(started), 1)
        self.assertEqual(os.listdir(folder), [])
        argv, kw = started[0]
        self.assertNotIn(folder, " ".join(argv))


class Shaping(unittest.TestCase):
    """The adapter's arithmetic, without a process."""

    def test_a_distribution_the_ledger_would_refuse_is_no_distribution(self):
        # Jev's choice and score take any number of options. A distribution
        # the ledger refuses would cost the whole Jev row, so it is omitted.
        from sd_db.judgment import MAX_OPTIONS
        self.assertEqual(jev.MAX_DISTRIBUTION, MAX_OPTIONS)
        many = {f"k{i}": None for i in range(MAX_OPTIONS + 1)}
        answer = {"probabilities": {key: 1 / len(many) for key in many}}
        self.assertIsNone(jev.distribution_of(answer, {"type": "choice", "criteria": many}))
        fits = {f"k{i}": None for i in range(MAX_OPTIONS)}
        answer = {"probabilities": {key: 1 / len(fits) for key in fits}}
        self.assertIsNotNone(jev.distribution_of(answer, {"type": "choice", "criteria": fits}))
        self.assertIsNone(jev.distribution_of(
            {"probabilities": {"a": 1.2, "b": 0.0}},
            {"type": "choice", "criteria": {"a": None, "b": None}}))

    def test_a_distribution_that_is_not_finite_is_no_distribution(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad):
                self.assertIsNone(jev.distribution_of(
                    {"probabilities": {"a": bad, "b": 0.5}},
                    {"type": "choice", "criteria": {"a": None, "b": None}}))

    def test_a_price_or_timeout_that_is_not_finite_is_the_default(self):
        for text in ("inf", "Infinity", "1e309", "nan", "-inf"):
            with self.subTest(text=text):
                self.assertEqual(jev_compare.price({"P": text}, "P", 1.0), 1.0)
                self.assertEqual(jev_compare.timeout_of({"JEV_COMPARE_TIMEOUT": text}),
                                 jev_compare.DEFAULT_TIMEOUT)

    def test_confidences_mirror_the_reference_adapter(self):
        self.assertAlmostEqual(jev_compare.choice_confidence([0.47, 0.28, 0.25]),
                               (0.47 - 1 / 3) / (2 / 3))
        self.assertEqual(jev_compare.choice_confidence([1.0]), 1.0)
        self.assertEqual(jev_compare.score_confidence([0.0, 1.0, 0.0]), 1.0)
        self.assertAlmostEqual(jev_compare.score_confidence([1 / 3] * 3), 0.0)

    def test_a_distribution_is_clipped_and_normalised(self):
        self.assertEqual(jev_compare.normalised([2.0, 2.0]), [0.5, 0.5])
        self.assertEqual(jev_compare.normalised([0.0, 0.0]), [0.5, 0.5])
        self.assertEqual(jev_compare.normalised([-1.0, 1.0]), [0.0, 1.0])

    def test_the_jev_row_distribution_is_in_the_callers_order(self):
        answer = {"probabilities": {"b": 0.25, "a": 0.75}}
        self.assertEqual(jev.distribution_of(answer, {"type": "choice",
                                                      "criteria": {"a": None, "b": None}}),
                         "0.7500,0.2500")
        self.assertIsNone(jev.distribution_of({"probabilities": {"a": "x"}},
                                              {"type": "choice", "criteria": {"a": None}}))


if __name__ == "__main__":
    unittest.main()
