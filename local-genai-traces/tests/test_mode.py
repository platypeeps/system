"""GENAI_TRACES_MODE picks what runs on this machine (system sd:12651).

local (the default) runs the collector and Phoenix, as before; off runs
nothing, status exits 3 and endpoint prints nothing; external runs the
collector alone, which sends traces, metrics and logs to
GENAI_TRACES_OTLP_ENDPOINT. Same stubs as test_status.py.
"""

from .test_forward import ENDPOINT, OVERRIDE, SECRET, Forwarding
from .test_status import COLLECTOR, PHOENIX

# The forward an existing TRACES_FORWARD_* config had: traces alone. More
# signals leave the machine only under the new names (review class A).
FORWARD_TRACES = (
    "    traces:\n      exporters: [otlp/phoenix, file/raw, otlphttp/forward]\n"
    "    metrics:\n      exporters: [file/metrics]\n"
    "    logs:\n      exporters: [file/logs]\n")
FORWARD_ALL = (
    "    traces:\n      exporters: [otlp/phoenix, file/raw, otlphttp/forward]\n"
    "    metrics:\n      exporters: [file/metrics, otlphttp/forward]\n"
    "    logs:\n      exporters: [file/logs, otlphttp/forward]\n")
EXTERNAL_ALL = (
    "    traces:\n      exporters: [otlphttp/forward]\n"
    "    metrics:\n      exporters: [otlphttp/forward]\n"
    "    logs:\n      exporters: [otlphttp/forward]\n")


class Mode(Forwarding):
    def set_env(self, **values):
        folder = self.config / "genai-traces"
        folder.mkdir(exist_ok=True)
        (folder / ".env").write_text(
            "".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")

    def external(self, headers=f"apikey={SECRET}"):
        self.set_env(GENAI_TRACES_MODE="external", GENAI_TRACES_OTLP_ENDPOINT=ENDPOINT,
                     GENAI_TRACES_OTLP_HEADERS=headers)

    def up(self, name):
        return (self.containers / name).exists()


class Local(Mode):
    def test_mode_defaults_to_local(self):
        self.assertEqual(self.run_verb("mode", expect=0).stdout, "local\n")

    def test_an_existing_forward_still_sends_traces_alone(self):
        self.configure()
        self.run_verb("start", expect=0)
        self.assertIn(FORWARD_TRACES, self.overlay().read_text(encoding="utf-8"))

    def test_the_new_names_send_all_three_signals_beside_phoenix(self):
        self.set_env(GENAI_TRACES_OTLP_ENDPOINT=ENDPOINT,
                     GENAI_TRACES_OTLP_HEADERS=f"apikey={SECRET}")
        self.run_verb("start", expect=0)
        self.assertIn(FORWARD_ALL, self.overlay().read_text(encoding="utf-8"))
        self.assertTrue(self.up(PHOENIX))

    def test_both_destinations_at_once_are_refused(self):
        self.set_env(GENAI_TRACES_OTLP_ENDPOINT=ENDPOINT,
                     TRACES_FORWARD_OTLP_ENDPOINT=ENDPOINT)
        done = self.run_verb("start", expect=1)
        self.assertIn("TRACES_FORWARD_OTLP_ENDPOINT", done.stderr)
        self.assertFalse(self.overlay().exists())

    def test_applied_mode_is_empty_until_start_and_after_stop(self):
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "")
        self.run_verb("start", expect=0)
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "local\n")
        self.run_verb("stop", expect=0)
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "")

    def test_a_collector_from_before_the_label_is_local(self):
        (self.containers / COLLECTOR).write_text("", encoding="utf-8")
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "local\n")

    def test_applied_mode_is_the_containers_not_a_record(self):
        # Round 3, class: running state observed, not inferred. update
        # applies a mode too; no file may say otherwise afterwards.
        self.run_verb("start", expect=0)
        self.external()
        self.run_verb("update", expect=0)
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "external\n")
        self.assertEqual(sorted(p.name for p in (self.folder / "state").iterdir()),
                         ["forward.yaml", "started"])

    def test_docker_down_applies_nothing_and_does_not_fail(self):
        self.run_verb("start", expect=0)
        (self.containers / "docker-down").write_text("", encoding="utf-8")
        self.assertEqual(self.run_verb("mode", "--applied", expect=0).stdout, "")

    def test_status_of_local_still_running_external_is_broken(self):
        self.external()
        self.run_verb("start", expect=0)
        self.set_env()
        done = self.run_verb("status", expect=1)
        self.assertIn("start", done.stdout)

    def test_an_unknown_mode_is_refused_with_its_name(self):
        self.set_env(GENAI_TRACES_MODE="remote")
        for verb in ("start", "status", "endpoint", "mode"):
            with self.subTest(verb=verb):
                done = self.run_verb(verb, expect=1)
                self.assertIn("GENAI_TRACES_MODE", done.stderr)
        self.assertFalse(self.up(COLLECTOR))
        self.assertFalse(self.marker().exists())


class Off(Mode):
    def setUp(self):
        super().setUp()
        self.set_env(GENAI_TRACES_MODE="off")

    def test_start_refuses_and_runs_nothing(self):
        done = self.run_verb("start", expect=1)
        self.assertIn("off", done.stderr)
        self.assertFalse(any(" up" in c for c in self.compose_calls()))
        self.assertFalse(self.marker().exists())

    def test_status_is_nothing_to_check(self):
        done = self.run_verb("status", expect=3)
        self.assertIn("SKIP", done.stdout)

    def test_status_with_a_stale_record_is_still_nothing_to_check(self):
        self.marker().parent.mkdir(parents=True, exist_ok=True)
        self.marker().write_text("2026-12-05T00:00:00+0000\n", encoding="utf-8")
        self.run_verb("status", expect=3)

    def test_containers_left_running_are_a_fault(self):
        (self.containers / COLLECTOR).write_text("", encoding="utf-8")
        done = self.run_verb("status", expect=1)
        self.assertIn("stop", done.stdout)

    def test_endpoint_prints_nothing(self):
        for kind in ((), ("http",), ("docker",)):
            with self.subTest(kind=kind):
                self.assertEqual(self.run_verb("endpoint", *kind, expect=0).stdout, "")

    def test_stop_still_works(self):
        (self.containers / COLLECTOR).write_text("", encoding="utf-8")
        self.run_verb("stop", expect=0)
        self.assertFalse(self.up(COLLECTOR))

    def test_update_pulls_nothing(self):
        self.run_verb("update", expect=0)
        self.assertEqual(self.compose_calls(), [])


class External(Mode):
    def test_start_runs_the_collector_alone_with_every_signal_forwarded(self):
        self.external()
        done = self.run_verb("start", expect=0)
        self.assertTrue(self.up(COLLECTOR))
        self.assertFalse(self.up(PHOENIX))
        text = self.overlay().read_text(encoding="utf-8")
        self.assertIn(f'endpoint: "{ENDPOINT}"', text)
        self.assertIn(EXTERNAL_ALL, text)
        calls = self.compose_calls()
        ups = [c for c in calls if " up" in c]
        self.assertTrue(ups, calls)
        for call in ups:
            self.assertIn(OVERRIDE, call)
            self.assertIn("--no-deps collector", call)
        self.assert_no_secret(done)
        self.assertTrue(self.marker().is_file())

    def test_switching_from_local_removes_phoenix(self):
        self.run_verb("start", expect=0)
        self.assertTrue(self.up(PHOENIX))
        self.external()
        self.run_verb("start", expect=0)
        self.assertFalse(self.up(PHOENIX))
        self.assertTrue(self.up(COLLECTOR))

    def test_no_destination_is_refused(self):
        self.set_env(GENAI_TRACES_MODE="external")
        done = self.run_verb("start", expect=1)
        self.assertIn("GENAI_TRACES_OTLP_ENDPOINT", done.stderr)
        self.assertFalse(any(" up" in c for c in self.compose_calls()))

    def test_a_bad_header_is_refused_under_its_own_name(self):
        self.external(headers="apikey=change-me")
        done = self.run_verb("start", expect=1)
        self.assertIn("GENAI_TRACES_OTLP_HEADERS", done.stderr)
        self.assertFalse(self.overlay().exists())

    def test_endpoint_is_the_local_collector_without_phoenix(self):
        self.external()
        out = self.run_verb("endpoint", expect=0).stdout
        self.assertIn("OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4337", out)
        self.assertNotIn("PHOENIX_UI", out)
        self.assertNotIn(SECRET, out)

    def test_status_checks_the_collector_and_the_export_not_phoenix(self):
        self.external()
        self.run_verb("start", expect=0)
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        self.closed("GENAI_TRACES_UI_PORT")
        self.assertIn("OK", self.run_verb("status", expect=0).stdout)
        (self.containers / "collector.log").write_text(
            "2026-12-05T00:00:00Z error Exporting failed. Dropping data.\n", encoding="utf-8")
        done = self.run_verb("status", expect=1)
        self.assertIn("export", done.stdout)
        (self.containers / "collector.log").unlink()
        (self.containers / "logs-fail").write_text("", encoding="utf-8")
        self.run_verb("status", expect=1)

    def test_status_before_start_applies_the_mode_is_broken(self):
        # Review class B: the config says external, the containers still
        # run the local config; status must not call the export healthy.
        self.run_verb("start", expect=0)
        self.external()
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        done = self.run_verb("status", expect=1)
        self.assertIn("mode local", done.stdout)
        self.assertIn("start", done.stdout)
        self.run_verb("start", expect=0)
        self.run_verb("status", expect=0)

    def test_a_local_collector_without_a_record_is_not_called_external(self):
        # No start here: the containers came up some other way, on the
        # local config. The mode is read off the collector itself.
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        self.external()
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        done = self.run_verb("status", expect=1)
        self.assertIn("mode local", done.stdout)

    def test_a_local_start_that_stopped_halfway_is_not_called_external(self):
        # external ran; a start in local recreated the collector, then the
        # run stopped. Back on external, status must not report success.
        self.external()
        self.run_verb("start", expect=0)
        (self.containers / COLLECTOR).write_text("local", encoding="utf-8")
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        self.run_verb("status", expect=1)

    def test_status_of_a_gone_collector(self):
        self.external()
        self.run_verb("status", expect=3)
        self.run_verb("start", expect=0)
        (self.containers / COLLECTOR).unlink()
        self.run_verb("status", expect=1)
