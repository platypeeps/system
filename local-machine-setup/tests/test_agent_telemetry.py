"""The hub's Claude and codex sessions export OTel to genai-traces (sd:6944).

On the hub the tooling stage adds the telemetry env block to settings.json and
an [otel] table to codex's config.toml, both at the one endpoint
`genai-traces.sh endpoint` prints; the source wins over another value. A
satellite gets neither. doctor warns when the block is on and genai-traces is
down. `genai-traces.sh` and `codex` are stubs.
"""

import http.server
import json
import sys
import threading
import tomllib
import unittest
from unittest import mock

from tests.test_claude_settings import SyntheticHome, write_exec
from tests.test_profile_prefs import Case

# `endpoint` prints what the real one prints by default, `endpoint tailnet`
# a satellite's hub (unless $TRACES_TAILNET is not 0); `status` exits
# $TRACES_STATUS.
TAILNET = "https://hub.example.test:4339"
TRACES_STUB = """#!/bin/sh
case "$1 $2" in
  "endpoint tailnet") [ "${TRACES_TAILNET:-0}" = 0 ] || exit 1
            echo OTEL_EXPORTER_OTLP_ENDPOINT=%s
            echo OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf ;;
esac
case "$1" in
  endpoint) [ -n "$2" ] && exit 0
            echo OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4337
            echo OTEL_EXPORTER_OTLP_PROTOCOL=grpc
            echo PHOENIX_UI=http://127.0.0.1:6016 ;;
  status) exit "${TRACES_STATUS:-0}" ;;
  mode) echo local ;;
esac
""" % TAILNET
# GENAI_TRACES_MODE=off (sd:12651): endpoint prints nothing.
TRACES_OFF_STUB = """#!/bin/sh
case "$1" in
  mode) echo off ;;
  status) exit 3 ;;
esac
exit 0
"""
#: The stubbed `hostname -s`, mixed case to prove the stage lower-cases it.
HOST = "satellite-one"
OTEL_ENV = {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_TRACES_EXPORTER": "otlp",
    "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4337",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
    "OTEL_RESOURCE_ATTRIBUTES": f"service.namespace=sd-workflow,host.name={HOST}",
    "OTEL_LOG_USER_PROMPTS": "0",
    "OTEL_LOG_TOOL_DETAILS": "0",
    "OTEL_LOG_TOOL_CONTENT": "0",
}
# genai-traces' collector with the pipelines sd:6942 adds, and without them.
COLLECTOR = ("service:\n  pipelines:\n    traces:\n      receivers: [otlp]\n"
             "    metrics:\n      receivers: [otlp]\n    logs:\n      receivers: [otlp]\n")
TRACES_ONLY = "service:\n  pipelines:\n    traces:\n      receivers: [otlp]\n"
CODEX_OTEL = ('[otel]\nenvironment = "sd-workflow"\n'
              'exporter = { otlp-grpc = { endpoint = "http://127.0.0.1:4337" } }\n'
              'trace_exporter = { otlp-grpc = { endpoint = "http://127.0.0.1:4337" } }\n'
              'metrics_exporter = { otlp-grpc = { endpoint = "http://127.0.0.1:4337" } }\n'
              'log_user_prompt = false\n')


class HubTelemetry(SyntheticHome):
    """The fixture's personal profile lists the sd agents: it is the hub."""

    def setUp(self):
        super().setUp()
        write_exec(self.repo / "local-telemetry/telemetry.sh", TRACES_STUB)
        self.collector = self.repo / "local-telemetry/collector.yaml"
        self.collector.write_text(COLLECTOR)
        write_exec(self.stubs / "codex", "#!/bin/sh\nexit 0\n")
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho Satellite-One\n")
        self.codex = self.home / ".codex/config.toml"
        self.codex.parent.mkdir(parents=True)
        self.codex.write_text('model = "gpt-5"\n\n[otel]\nexporter = "none"\n\n[tui]\nnotifications = true\n')
        # The stage's python3 is this one, with tomllib, whatever /usr/bin holds.
        self.python3(with_tomllib=True)

    def python3(self, with_tomllib):
        """Stub python3 as this interpreter; a tomllib.py first on its path hides the real one."""
        hide = ""
        if not with_tomllib:
            blocker = self.stubs.parent / "no-tomllib"
            blocker.mkdir(exist_ok=True)
            (blocker / "tomllib.py").write_text('raise ImportError("no tomllib")\n')
            hide = f'PYTHONPATH="{blocker}" '
        write_exec(self.stubs / "python3", f'#!/bin/sh\n{hide}exec "{sys.executable}" "$@"\n')

    def test_a_dry_run_names_the_block_and_writes_nothing(self):
        out = self.run_tooling()
        self.assertIn("MISSING settings.json env.CLAUDE_CODE_ENABLE_TELEMETRY=1", out)
        self.assertIn("STALE   codex config.toml [otel]", out)
        self.assertNotIn("CLAUDE_CODE_ENABLE_TELEMETRY", self.settings.read_text())
        self.assertIn('exporter = "none"', self.codex.read_text())

    def test_apply_sets_the_block_at_the_genai_traces_endpoint(self):
        self.run_tooling("--apply")
        env = json.loads(self.settings.read_text())["env"]
        self.assertEqual({key: env.get(key) for key in OTEL_ENV}, OTEL_ENV)
        self.assertEqual(self.codex.read_text(),
                         'model = "gpt-5"\n\n' + CODEX_OTEL + '\n[tui]\nnotifications = true\n')

    def test_the_source_wins_over_prompt_logging_and_an_old_endpoint(self):
        self.settings.write_text(json.dumps({"env": {"OTEL_LOG_USER_PROMPTS": "1",
                                                     "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1"}}))
        out = self.run_tooling("--apply")
        self.assertIn("STALE   settings.json env.OTEL_LOG_USER_PROMPTS=0", out)
        env = json.loads(self.settings.read_text())["env"]
        self.assertEqual(env["OTEL_LOG_USER_PROMPTS"], "0")
        self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://127.0.0.1:4337")

    def test_a_second_apply_changes_nothing(self):
        self.run_tooling("--apply")
        before = (self.settings.read_bytes(), self.codex.read_bytes())
        out = self.run_tooling("--apply")
        self.assertIn("ok      settings.json baseline", out)
        self.assertIn("ok      codex config.toml [otel]", out)
        self.assertEqual((self.settings.read_bytes(), self.codex.read_bytes()), before)

    def satellite(self):
        hub_json = self.home / ".config/sd/hub.json"
        hub_json.parent.mkdir(parents=True)
        hub_json.write_text('{"hub": "hub.example.test", "port": 8769}\n')

    def test_a_satellite_exports_to_the_hub_over_the_tailnet(self):
        """sd:6945: hub.json names the hub, and both agents export there."""
        self.satellite()
        self.run_tooling("--apply")
        env = json.loads(self.settings.read_text())["env"]
        want = {**OTEL_ENV, "OTEL_EXPORTER_OTLP_ENDPOINT": TAILNET,
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf"}
        self.assertEqual({key: env.get(key) for key in want}, want)
        otel = tomllib.loads(self.codex.read_text())["otel"]
        self.assertEqual(otel["exporter"]["otlp-http"]["endpoint"], TAILNET + "/v1/logs")
        # sd:12652: codex's traces and metrics go where Claude Code's do.
        self.assertEqual(otel["trace_exporter"]["otlp-http"]["endpoint"], TAILNET + "/v1/traces")
        self.assertEqual(otel["metrics_exporter"]["otlp-http"]["endpoint"], TAILNET + "/v1/metrics")

    def test_a_satellite_whose_hub_has_no_name_gets_no_telemetry(self):
        self.satellite()
        write_exec(self.repo / "local-telemetry/telemetry.sh",
                   TRACES_STUB.replace("${TRACES_TAILNET:-0}", "1"))
        out = self.run_tooling("--apply")
        self.assertIn("SKIP    agent telemetry: telemetry.sh endpoint tailnet did not answer", out)
        self.assertNotIn("CLAUDE_CODE_ENABLE_TELEMETRY", self.settings.read_text())
        self.assertIn('exporter = "none"', self.codex.read_text())


    def turn_off(self):
        self.run_tooling("--apply")
        self.settings_before = json.loads(self.settings.read_text())
        write_exec(self.repo / "local-telemetry/telemetry.sh", TRACES_OFF_STUB)

    def test_mode_off_takes_the_export_out_of_both_agents(self):
        """Review class C: off must undo what an earlier run applied."""
        self.turn_off()
        out = self.run_tooling()
        self.assertIn("STALE   settings.json env.CLAUDE_CODE_ENABLE_TELEMETRY (telemetry off)", out)
        self.assertIn("STALE   codex config.toml [otel] (telemetry off)", out)
        self.run_tooling("--apply")
        settings = json.loads(self.settings.read_text())
        for key in OTEL_ENV:
            self.assertNotIn(key, settings["env"])
        self.assertEqual(settings["env"]["DISABLE_AUTOUPDATER"], "1")
        config = tomllib.loads(self.codex.read_text())
        self.assertNotIn("otel", config)
        self.assertEqual(config["model"], "gpt-5")
        self.assertEqual(config["tui"], {"notifications": True})
        out = self.run_tooling("--apply")
        self.assertIn("ok      settings.json baseline", out)
        self.assertIn("ok      codex config.toml [otel] (telemetry off)", out)

    def test_mode_off_on_a_satellite_takes_it_out_too(self):
        self.satellite()
        self.turn_off()
        self.run_tooling("--apply")
        self.assertNotIn("CLAUDE_CODE_ENABLE_TELEMETRY", self.settings.read_text())
        self.assertNotIn("[otel]", self.codex.read_text())

    def test_a_collector_without_metrics_and_logs_pipelines_gets_no_telemetry(self):
        """Claude exports metrics and logs, codex logs: a traces-only collector drops them."""
        self.collector.write_text(TRACES_ONLY)
        out = self.run_tooling("--apply")
        self.assertIn("SKIP    agent telemetry: local-telemetry has no metrics and logs pipelines", out)
        self.assertNotIn("CLAUDE_CODE_ENABLE_TELEMETRY", self.settings.read_text())
        self.assertIn('exporter = "none"', self.codex.read_text())

    def assert_codex_otel_replaced(self, before):
        """Nested [otel.*] tables go with [otel]: a leftover child made the file invalid."""
        self.codex.write_text(before)
        self.run_tooling("--apply")
        config = tomllib.loads(self.codex.read_text())
        self.assertEqual(config["otel"], tomllib.loads(CODEX_OTEL)["otel"])
        self.assertEqual(config["model"], "gpt-5")
        self.assertEqual(config["tui"], {"notifications": True})
        out = self.run_tooling("--apply")
        self.assertIn("ok      codex config.toml [otel]", out)

    def test_a_nested_grpc_exporter_table_is_replaced_whole(self):
        self.assert_codex_otel_replaced(
            'model = "gpt-5"\n\n[otel]\nenvironment = "dev"\n\n[otel.exporter.otlp-grpc]\n'
            'endpoint = "http://127.0.0.1:1"\n\n[tui]\nnotifications = true\n')

    def test_a_nested_http_exporter_table_with_no_parent_header_is_replaced_whole(self):
        self.assert_codex_otel_replaced(
            'model = "gpt-5"\n\n[otel.exporter.otlp-http]\nendpoint = "http://127.0.0.1:1/v1/logs"\n'
            'protocol = "binary"\n\n[tui]\nnotifications = true\n\n[otel.exporter.otlp-http.headers]\n'
            '"x-a" = "b"\n')


    def test_quoted_and_spaced_otel_headers_are_replaced_whole(self):
        for header in ("['otel']", '["otel"]', "[ otel ]", "[ 'otel' . exporter . otlp-grpc ]"):
            with self.subTest(header=header):
                body = "exporter = 'none'" if "exporter" not in header else 'endpoint = "http://127.0.0.1:1"'
                self.assert_codex_otel_replaced(
                    f'model = "gpt-5"\n\n{header}\n{body}\n\n[tui]\nnotifications = true\n')

    def test_a_quoted_table_key_with_header_characters_survives(self):
        """A `,`, `=` or bracket in a quoted key once made [projects."…"] otel's."""
        for path in ("/a,b", "/a=b", "/a[b]", "/a]b", "/a,'b"):
            with self.subTest(path=path):
                self.assert_codex_otel_replaced(
                    f'model = "gpt-5"\n\n[otel]\nexporter = "none"\n\n'
                    f'[projects."{path}"]\ntrust_level = "trusted"\n\n'
                    '[tui]\nnotifications = true\n')
                projects = tomllib.loads(self.codex.read_text())["projects"]
                self.assertEqual(projects, {path: {"trust_level": "trusted"}})

    def test_a_root_otel_key_is_reported_and_left_alone(self):
        """A dotted or inline root key cannot be replaced by table: the file stays as it is."""
        for key in ("otel.exporter = 'none'", "otel = { exporter = 'none' }", "'otel'.exporter = 'none'"):
            with self.subTest(key=key):
                before = f'model = "gpt-5"\n{key}\n\n[tui]\nnotifications = true\n'
                self.codex.write_text(before)
                out = self.run_tooling("--apply")
                self.assertIn("DIFFERS codex config.toml sets otel by a root key; set [otel] by hand", out)
                self.assertEqual(self.codex.read_text(), before)

    def test_a_merge_that_would_not_parse_is_refused(self):
        """An [otel] line inside a multi-line string fools the scanner; tomllib catches it."""
        before = 'model = "gpt-5"\nnotes = """\n[otel]\n"""\n\n[tui]\nnotifications = true\n'
        self.codex.write_text(before)
        self.run_tooling("--apply")
        self.assertEqual(self.codex.read_text(), before)

    def test_a_merge_without_tomllib_is_refused(self):
        """/usr/bin's 3.9 has no tomllib: the line scan alone must not rewrite the file."""
        self.python3(with_tomllib=False)
        before = self.codex.read_text()
        out = self.run_tooling("--apply")
        self.assertIn("DIFFERS codex config.toml [otel] needs Python 3.11+ (tomllib) "
                      "to check the merge; set [otel] by hand", out)
        self.assertEqual(self.codex.read_text(), before)


class TomlHolds(unittest.TestCase):
    def test_no_tomllib_holds_nothing(self):
        """Fail closed: without tomllib no merge is checked, so none holds."""
        import claude_settings
        before = 'model = "gpt-5"\n'
        with mock.patch.object(claude_settings, "tomllib", None):
            self.assertFalse(claude_settings.toml_holds(before, before + "\n" + CODEX_OTEL, CODEX_OTEL))


class Answer(http.server.BaseHTTPRequestHandler):
    """The collector's OTLP/HTTP receiver: any HTTP answer is an answer."""

    def do_GET(self):
        self.send_response(405)
        self.end_headers()

    def log_message(self, *args):
        pass


class DoctorSatelliteTelemetry(Case):
    """sd:6945: a satellite's doctor asks the hub's endpoint, not genai-traces here."""

    def doctor(self, endpoint):
        write_exec(self.folder.parent / "local-telemetry/telemetry.sh", TRACES_STUB)
        hub_json = self.home / ".config/sd/hub.json"
        hub_json.parent.mkdir(parents=True)
        hub_json.write_text('{"hub": "hub.example.test", "port": 8769}\n')
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1",
                                                "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}}, indent=2))
        return self.run_script("doctor", TRACES_STATUS="3").stdout

    def test_an_endpoint_that_answers_is_ok(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_address[1]}"
        out = self.doctor(endpoint)
        self.assertIn(f"  ok      agent telemetry: the hub's collector answers over {endpoint}", out)
        self.assertNotIn("WARN    agent telemetry", out)

    def test_an_endpoint_that_does_not_answer_warns(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        endpoint = f"http://127.0.0.1:{server.server_address[1]}"
        server.server_close()
        self.assertIn(f"  WARN    agent telemetry is on but {endpoint} does not answer", self.doctor(endpoint))


class DoctorTelemetry(Case):
    def doctor(self, status):
        write_exec(self.folder.parent / "local-telemetry/telemetry.sh", TRACES_STUB)
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1"}}, indent=2))
        return self.run_script("doctor", TRACES_STATUS=str(status)).stdout

    def test_telemetry_on_and_genai_traces_down_warns(self):
        self.assertIn("  WARN    agent telemetry is on but local-telemetry status is not 0", self.doctor(3))

    def test_telemetry_on_and_genai_traces_up_is_ok(self):
        out = self.doctor(0)
        self.assertIn("  ok      agent telemetry: local-telemetry answers", out)
        self.assertNotIn("WARN    agent telemetry", out)


if __name__ == "__main__":
    unittest.main()
