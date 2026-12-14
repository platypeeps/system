"""The containers' pins, caps, users and retention (sd:13548).

Image tags name a release, never `latest`, so `update` moves only when the
tag here moves. Each container has a memory cap and runs as a non-root
user; Docker Desktop maps a bind mount's files to whatever user writes
them, so the collector's raw files and Phoenix's store stay writable.
Phoenix keeps 14 days by default. The caps and the retention come from
the environment, or `<config>/telemetry/.env`, which `telemetry.sh`
exports to compose.
"""

import re

from .test_status import FOLDER, StatusCase

COMPOSE = (FOLDER / "docker-compose.yml").read_text(encoding="utf-8")
COLLECTOR_YAML = (FOLDER / "collector.yaml").read_text(encoding="utf-8")

# Also logs what compose would read from the environment.
ENV_LINE = ('echo "env collector=$GENAI_TRACES_COLLECTOR_MEM '
            'phoenix=$GENAI_TRACES_PHOENIX_MEM days=$GENAI_TRACES_RETENTION_DAYS" '
            '>> "$STUB_LOG"\n')


def service(name):
    """The compose text of one service, up to the next one."""
    match = re.search(rf"^  {name}:\n(.*?)(?=^  \S|\Z)", COMPOSE, re.M | re.S)
    assert match, name
    return match.group(1)


class Pins(StatusCase):
    def test_each_image_names_a_release_tag(self):
        images = re.findall(r"^\s+image:\s*(\S+)$", COMPOSE, re.M)
        self.assertEqual(len(images), 2, images)
        for image in images:
            with self.subTest(image):
                tag = image.rpartition(":")[2]
                self.assertNotIn(tag, ("latest", image))
                self.assertRegex(tag, r"\d+\.\d+\.\d+$")

    def test_each_container_has_a_memory_cap_with_an_override(self):
        self.assertIn("mem_limit: ${GENAI_TRACES_COLLECTOR_MEM:-512m}", service("collector"))
        self.assertIn("mem_limit: ${GENAI_TRACES_PHOENIX_MEM:-2g}", service("phoenix"))

    def test_no_container_runs_as_root(self):
        for name in ("collector", "phoenix"):
            with self.subTest(name):
                user = re.search(r'^\s+user:\s*"?(\d+):(\d+)"?$', service(name), re.M)
                self.assertIsNotNone(user, f"{name} sets no user")
                self.assertNotIn("0", user.groups())

    def test_phoenix_keeps_fourteen_days_by_default(self):
        self.assertIn("${GENAI_TRACES_RETENTION_DAYS:-14}", service("phoenix"))

    def test_the_collector_limits_its_memory_before_it_batches(self):
        # A cap alone ends in an OOM kill; the limiter refuses data first.
        self.assertIn("memory_limiter:", COLLECTOR_YAML)
        pipelines = re.findall(r"processors: \[(.*?)\]", COLLECTOR_YAML)
        self.assertEqual(len(pipelines), 3, pipelines)
        for line in pipelines:
            self.assertEqual(line, "memory_limiter, batch")

    def run_update(self):
        stub = self.root / "bin" / "docker"
        text = stub.read_text(encoding="utf-8")
        stub.write_text(text.replace('echo "$*" >> "$STUB_LOG"\n',
                                     'echo "$*" >> "$STUB_LOG"\n' + ENV_LINE, 1),
                        encoding="utf-8")
        self.run_verb("update", expect=0)
        return (self.root / "docker.log").read_text(encoding="utf-8")

    def test_compose_reads_the_defaults(self):
        self.assertIn("env collector=512m phoenix=2g days=14", self.run_update())

    def test_compose_reads_the_config_file_values(self):
        folder = self.config / "telemetry"
        folder.mkdir()
        (folder / ".env").write_text(
            "GENAI_TRACES_COLLECTOR_MEM=768m\nGENAI_TRACES_PHOENIX_MEM=3g\n"
            "GENAI_TRACES_RETENTION_DAYS=7\n", encoding="utf-8")
        self.assertIn("env collector=768m phoenix=3g days=7", self.run_update())
