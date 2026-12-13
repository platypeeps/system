"""A credential-gated `status` asks for its config folder first (sd:11883).

A shared env.sh exports every tool's credentials on every machine, so a
variable that resolves no longer means the machine runs the tool. Each
`status` below exits 3 when `<config>/<tool>/` is absent, before it reads a
variable or reaches the network. Stdlib only, so it runs in the
`tests/ci-native.sh` preflight.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: A closed loopback port: a status that reaches for it fails fast, not 3.
CLOSED = "http://127.0.0.1:9"

#: (entrypoint, config folder, the variables a shared env.sh exports)
GATED = [
    ("local-ha-mcp/ha-mcp.sh", "ha-mcp", {
        "HA_MCP_URL": CLOSED, "HA_TOKEN": "example-token",
        "HA_MCP_NODE": "/nonexistent/node"}),
    ("local-opentelemetry-collector/opentelemetry-collector.sh", "opentelemetry-collector", {
        "OTLP_EXPORT_URL": CLOSED, "OTLP_EXPORT_AUTH": "Bearer example"}),
]


class StatusAsksForItsConfigFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config").mkdir()
        # A docker that lists no container, first on PATH: a real one in
        # /usr/bin would show this machine's running collector, and the
        # status would probe it (review of build 2878).
        stubs = self.root / "stubs"
        stubs.mkdir()
        self.docker_log = self.root / "docker.log"
        (stubs / "docker").write_text(f'#!/bin/sh\necho "$*" >> "{self.docker_log}"\n')
        (stubs / "docker").chmod(0o755)
        self.base = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(self.root),
                     "SYSTEM_TOOLS_CONFIG": str(self.root / "config")}
        # Each tool runs from a copy with no state/: a collector started
        # from this checkout leaves state/started, which the status reads
        # (lead review of build 2878).
        self.tree = self.root / "tree"
        for folder in {"lib", *(entry.split("/")[0] for entry, _, _ in GATED)}:
            shutil.copytree(ROOT / folder, self.tree / folder,
                            ignore=shutil.ignore_patterns("state", "logs"))

    def status(self, entry, extra):
        return subprocess.run(["/bin/sh", str(self.tree / entry), "status"],
                              env={**self.base, **extra}, capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)

    def test_exported_credentials_without_the_folder_are_nothing_to_check(self):
        for entry, folder, exported in GATED:
            with self.subTest(entry=entry):
                done = self.status(entry, exported)
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                # Exported values alone count for nothing here, so the line
                # names the remedy for a machine that does run the tool.
                self.assertIn(f"no {self.root / 'config' / folder}; make it to check here", done.stdout)

    def test_a_machine_with_no_config_root_is_checked_from_its_exports(self):
        # Review of build 2878, round 3: convention 3 lets a machine keep
        # no config folder at all and export every value. The folder gate
        # read that machine as not configured and silenced its failures.
        # Only a machine that keeps a config root says, by a missing tool
        # folder, that it does not run the tool.
        (self.root / "config").rmdir()
        want = {"ha-mcp": (1, "HA_MCP_NODE"),
                "opentelemetry-collector": (3, "container is not running")}
        for entry, folder, exported in GATED:
            with self.subTest(entry=entry):
                done = self.status(entry, exported)
                code, text = want[folder]
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertIn(text, done.stdout + done.stderr)
                self.assertNotIn("make it to check here", done.stdout)
        # The collector asked the stub, never a docker of this machine.
        self.assertIn("ps -q", self.docker_log.read_text())

    def test_the_folder_alone_keeps_the_variable_check(self):
        for entry, folder, _ in GATED:
            with self.subTest(entry=entry):
                (self.root / "config" / folder).mkdir()
                done = self.status(entry, {})
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertNotIn("no " + str(self.root / "config" / folder), done.stdout)


class StatusDeclarations(unittest.TestCase):
    """Convention 6's one sentence, worded one way (sd:13511): the intake
    tools' `status` keeps 0/3/1, so the sweep reads them."""

    DECLARED = ("local-drive-intake/drive-intake.sh", "local-mail-intake/mail-intake.sh")

    def help_text(self, entry):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run(["/bin/sh", str(ROOT / entry), "help"], capture_output=True, text=True,
                                  timeout=30, stdin=subprocess.DEVNULL, check=False,
                                  env={"PATH": "/usr/bin:/bin", "HOME": tmp,
                                       "SYSTEM_TOOLS_CONFIG": str(Path(tmp) / "config")})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_the_intake_tools_declare_their_status(self):
        for entry in self.DECLARED:
            with self.subTest(entry=entry):
                self.assertIn("local-health-check reads these codes", " ".join(self.help_text(entry).split()))

    def test_no_script_words_it_those_codes(self):
        found = [str(path.relative_to(ROOT)) for path in ROOT.glob("*/*.sh")
                 if "reads those codes" in path.read_text(encoding="utf-8", errors="replace")]
        self.assertEqual([], found)


if __name__ == "__main__":
    unittest.main()
