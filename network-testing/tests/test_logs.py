"""network-testing.sh keeps its logs under HOME, not in the checkout (sd:16433)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent


class Logs(unittest.TestCase):
    def test_a_ping_run_logs_under_home_and_ping_issues_reads_it(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        tool = home / "checkout/network-testing"
        tool.mkdir(parents=True)
        shutil.copy(FOLDER / "network-testing.sh", tool)
        shutil.copytree(FOLDER.parent / "lib", home / "checkout/lib")
        hosts = home / "hosts.conf"
        hosts.write_text("ping gateway 192.0.2.1\n")
        stub = home / "bin/ping"
        stub.parent.mkdir()
        stub.write_text("#!/bin/sh\necho Request timeout\n")
        stub.chmod(0o755)
        env = dict(os.environ, HOME=str(home), NETWORK_TESTING_HOSTS=str(hosts),
                   PATH=f"{stub.parent}:{os.environ['PATH']}")

        def run(*args):
            return subprocess.run(["/bin/sh", str(tool / "network-testing.sh"), *args],
                                  env=env, capture_output=True, text=True, timeout=30)

        run("help")
        self.assertFalse((home / ".local").exists(), "help made a folder")
        self.assertEqual(run("ping", "gateway").returncode, 0)
        log = home / ".local/state/system/network-testing/ping_192.0.2.1.log"
        self.assertEqual(log.read_text(), "Request timeout\n")
        self.assertEqual(run("ping-issues").stdout, "Request timeout\n")
        self.assertEqual([p.name for p in tool.iterdir()], ["network-testing.sh"])


if __name__ == "__main__":
    unittest.main()
