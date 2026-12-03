"""`status` answers convention 6: 0 healthy, 3 nothing to check, 1 up and broken.

sd:1387 found two ways it passed a collector that was not working:

- the probe accepted any HTTP answer, so a 404 or a 500 read as
  "answering" and exited 0;
- a crashed container reads as "not running", exit 3, because `docker run
  --rm` removes it, and nothing recorded that it had ever been started.

The script runs from a copy in a temporary folder, so the `state/started`
marker it writes lands there and never in this checkout. `docker` is a stub
whose one piece of state is a file standing for the running container;
deleting that file is a crash. `curl` is the real one, pointed at a local
HTTP server that answers with whatever code the test asks for, on the
health_check path only.

sd:8811: the probe asked zpages, which config.yaml does not enable, so the
shipped collector read as broken. It asks the health_check extension now.
"""

import http.server
import re
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
ENTRYPOINT = FOLDER / "opentelemetry-collector.sh"

DOCKER = """\
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1" in
  ps) [ -f "$STUB_RUNNING" ] && echo 0123456789ab ;;
  run) : > "$STUB_RUNNING"; echo 0123456789ab ;;
  stop) rm -f "$STUB_RUNNING" ;;
esac
exit 0
"""


class HealthCheck(http.server.BaseHTTPRequestHandler):
    code = 200

    def do_GET(self):
        # health_check answers on its root path; any other path is a 404.
        self.send_response(self.server.code if self.path == "/" else 404)
        if getattr(self.server, "truncate", False):
            # Promise more body than is sent, then close: curl reports the
            # 200 and exits 18 (partial transfer).
            self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(b'{"status":"Server available"}\n')

    def log_message(self, *args):
        pass


class StatusCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "local-opentelemetry-collector"
        self.folder.mkdir()
        shutil.copy(ENTRYPOINT, self.folder / ENTRYPOINT.name)
        # The entrypoint sources ../lib/config.sh beside its folder.
        shutil.copytree(ENTRYPOINT.parents[1] / "lib", self.root / "lib")
        stubs = self.root / "bin"
        stubs.mkdir()
        (stubs / "docker").write_text(DOCKER, encoding="utf-8")
        (stubs / "docker").chmod(0o755)
        self.running = self.root / "running"
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("OTLP_EXPORT_", "OTELCOL_"))
        }
        self.env.update(
            PATH=f"{stubs}:{os.environ['PATH']}",
            STUB_LOG=str(self.root / "docker.log"),
            STUB_RUNNING=str(self.running),
            OTLP_EXPORT_URL="https://otlp.example.invalid/v1/abc",
            OTLP_EXPORT_AUTH="k",
            # Never read the operator's real config directory.
            SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
        )
        # status asks for the config folder before anything (sd:11883).
        (self.root / "config" / "opentelemetry-collector").mkdir(parents=True)

    def health(self, code, truncate=False):
        server = http.server.HTTPServer(("127.0.0.1", 0), HealthCheck)
        server.code = code
        server.truncate = truncate
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env["OTELCOL_HEALTH_PORT"] = str(server.server_address[1])

    def closed_port(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), HealthCheck)
        port = server.server_address[1]
        server.server_close()
        self.env["OTELCOL_HEALTH_PORT"] = str(port)

    def run_verb(self, *args, expect):
        done = subprocess.run(
            ["/bin/sh", str(self.folder / ENTRYPOINT.name), *args],
            capture_output=True, text=True, input="", env=self.env, timeout=60,
        )
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done

    def marker(self):
        return self.folder / "state" / "started"


class TheHealthProbe(StatusCase):
    def setUp(self):
        super().setUp()
        self.run_verb("start", expect=0)

    def test_a_2xx_is_healthy(self):
        self.health(200)
        done = self.run_verb("status", expect=0)
        self.assertIn("OK", done.stdout)

    def test_a_404_is_broken_not_answering(self):
        # sd:1387 item 1. curl without -f exits 0 on a 404, and status
        # said "OK".
        self.health(404)
        done = self.run_verb("status", expect=1)
        self.assertTrue(done.stdout.startswith("local-opentelemetry-collector: FAIL"), done.stdout)

    def test_a_500_is_broken(self):
        self.health(500)
        self.run_verb("status", expect=1)

    def test_a_redirect_is_broken(self):
        # PR #564 review. `curl -f` still exits 0 on a 3xx, so a moved
        # path that redirects read as healthy. Only a 2xx is.
        self.health(302)
        done = self.run_verb("status", expect=1)
        self.assertIn("HTTP 302", done.stdout)

    def test_a_200_whose_body_is_cut_short_is_broken(self):
        # PR #564 local review. Reading only the HTTP code passed a 200 whose
        # transfer failed; curl's own exit has to be clean as well.
        self.health(200, truncate=True)
        done = self.run_verb("status", expect=1)
        self.assertIn("did not complete", done.stdout)

    def test_nothing_listening_is_broken(self):
        self.closed_port()
        self.run_verb("status", expect=1)


class TheShippedConfig(StatusCase):
    def test_start_publishes_the_health_check_the_config_enables(self):
        # sd:8811. config.yaml enables health_check alone; status must probe
        # a port start publishes onto that extension, bound beyond the
        # container's loopback.
        config = (FOLDER / "config.yaml").read_text(encoding="utf-8")
        found = re.search(r"^  health_check:\n(?:    #.*\n)*    endpoint: 0\.0\.0\.0:(\d+)$", config, re.M)
        self.assertIsNotNone(found, "health_check needs an endpoint on 0.0.0.0")
        self.assertIn("extensions: [health_check]", config)
        self.env["OTELCOL_HEALTH_PORT"] = "40123"
        self.run_verb("start", expect=0)
        log = (self.root / "docker.log").read_text(encoding="utf-8")
        self.assertIn(f"127.0.0.1:40123:{found.group(1)}", log)


class TheExportSettings(StatusCase):
    def test_a_missing_export_url_is_nothing_to_check(self):
        del self.env["OTLP_EXPORT_URL"]
        done = self.run_verb("status", expect=3)
        self.assertIn("not configured", done.stdout)

    def test_start_names_a_missing_export_setting(self):
        del self.env["OTLP_EXPORT_AUTH"]
        done = self.run_verb("start", expect=1)
        self.assertIn("OTLP_EXPORT_AUTH", done.stderr)

    def test_start_names_the_config_path_for_a_missing_setting(self):
        del self.env["OTLP_EXPORT_AUTH"]
        done = self.run_verb("start", expect=1)
        self.assertIn(
            str(self.root / "config" / "opentelemetry-collector" / ".env"),
            done.stderr,
        )

    def test_start_reads_the_setting_from_the_config_dir(self):
        del self.env["OTLP_EXPORT_AUTH"]
        conf = self.root / "config" / "opentelemetry-collector"
        conf.mkdir(parents=True, exist_ok=True)
        (conf / ".env").write_text("OTLP_EXPORT_AUTH=k\n", encoding="utf-8")
        done = self.run_verb("start", expect=0)
        self.assertNotIn("OTLP_EXPORT_AUTH", done.stderr)

    def test_a_placeholder_export_key_is_nothing_to_check(self):
        # Review of #226: the URL guard had no twin for the key, so a copied
        # .env.example with only the URL filled in read as configured.
        self.env["OTLP_EXPORT_AUTH"] = "change-me"
        done = self.run_verb("status", expect=3)
        self.assertIn("not configured", done.stdout)

    def test_start_rejects_a_placeholder_key_without_printing_it(self):
        self.env["OTLP_EXPORT_AUTH"] = "Bearer change-me"
        done = self.run_verb("start", expect=1)
        self.assertIn("OTLP_EXPORT_AUTH", done.stderr)
        self.assertIn("placeholder", done.stderr)
        self.assertNotIn("Bearer", done.stderr)
        self.assertFalse(self.marker().exists())

    def test_start_rejects_a_placeholder_url(self):
        self.env["OTLP_EXPORT_URL"] = "https://undefined/v1/abc"
        done = self.run_verb("start", expect=1)
        self.assertIn("placeholder", done.stderr)


class ConfiguredByExportsAlone(StatusCase):
    """Review of build 2878: with no config folder, status skipped a
    collector this machine started from exported values (sd:11883). A
    start marker or a running container proves the machine runs it."""

    def setUp(self):
        super().setUp()
        (self.root / "config" / "opentelemetry-collector").rmdir()

    def test_started_and_crashed_is_broken(self):
        self.run_verb("start", expect=0)
        self.running.unlink()
        done = self.run_verb("status", expect=1)
        self.assertIn("gone", done.stdout)

    def test_a_running_collector_is_probed(self):
        self.running.touch()
        self.closed_port()
        self.run_verb("status", expect=1)
        self.health(200)
        self.run_verb("status", expect=0)

    def test_never_started_is_nothing_to_check(self):
        done = self.run_verb("status", expect=3)
        self.assertIn(str(self.root / "config" / "opentelemetry-collector"), done.stdout)


class AContainerThatIsGone(StatusCase):
    def test_never_started_is_nothing_to_check(self):
        done = self.run_verb("status", expect=3)
        self.assertIn("SKIP", done.stdout)

    def test_started_and_crashed_is_broken(self):
        # sd:1387 item 2. --rm removes a crashed container, so `docker ps`
        # finds nothing and the old answer was 3, which the sweep never shows.
        self.run_verb("start", expect=0)
        self.assertTrue(self.marker().is_file())
        self.running.unlink()
        done = self.run_verb("status", expect=1)
        first = done.stdout.splitlines()[0]
        self.assertTrue(first.startswith("local-opentelemetry-collector: FAIL"), first)
        self.assertIn("gone", first)

    def test_stopped_on_purpose_is_nothing_to_check(self):
        self.run_verb("start", expect=0)
        self.run_verb("stop", expect=0)
        self.assertFalse(self.marker().exists())
        self.run_verb("status", expect=3)

    def test_update_clears_the_record_as_stop_does(self):
        self.run_verb("start", expect=0)
        self.run_verb("update", expect=0)
        self.assertFalse(self.marker().exists())
        self.run_verb("status", expect=3)

    def test_a_start_that_docker_refused_records_nothing(self):
        failing = self.root / "bin" / "docker"
        failing.write_text("#!/bin/sh\nexit 125\n", encoding="utf-8")
        self.run_verb("start", expect=125)
        self.assertFalse(self.marker().exists())


if __name__ == "__main__":
    unittest.main()
