"""mcp_servers.write keeps the job's MCP configuration private (sd:14045)."""
import importlib.util
import os
import pathlib
import stat
import tempfile
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("mcp_servers", FOLDER / "mcp_servers.py")
mcp_servers = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mcp_servers)


class WriteIsPrivate(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = os.path.join(self.dir.name, "mcp.json")

    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)

    def test_a_fresh_write_is_owner_only(self):
        mcp_servers.write(self.out, {"mcpServers": {"s": {"env": {"TOKEN": "x"}}}})
        self.assertEqual(self.mode(self.out), 0o600)

    def test_a_leftover_readable_tmp_from_a_failed_run_does_not_publish_its_mode(self):
        tmp = self.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write("{}")
        os.chmod(tmp, 0o644)
        mcp_servers.write(self.out, {"mcpServers": {"s": {"env": {"TOKEN": "x"}}}})
        self.assertEqual(self.mode(self.out), 0o600)


if __name__ == "__main__":
    unittest.main()
