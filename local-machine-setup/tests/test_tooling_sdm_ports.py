"""The tooling stage adds sdm's prod ports to readonly-targets.json (sd:14800).

`sdm_ports.py` reads `sdm status` and keeps the local port of every resource
whose name holds `prod` as a whole word. It adds to the `ports` key alone,
never drops a port, and keeps the file on a bad read: no sdm, signed out
(exit 9), another exit, or no prod row. The rows below follow the runbook's sample layout: name,
status (two words when not connected), address, type; names are synthetic.
"""

import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"
sys.path.insert(0, str(FOLDER))
import sdm_ports  # noqa: E402

STATUS = """\
DATASOURCE NAME                              STATUS          PORT              TYPE        TAGS
a1.us-east-1.prod.example-primary-postgres   not connected   127.0.0.1:10342   postgres    tier=prod
a1.us-east-1.int.example-primary-postgres    connected       127.0.0.1:10343   postgres    tier=int
a1-prod-cache                                not connected   localhost:10400   redis
a1.eu.production.example-mongo               not connected   127.0.0.1:10401   mongo
a1.eu.prod.example-raw\tconnected\t127.0.0.1:10402\trawtcp
CLUSTER NAME                                 STATUS          PORT              TYPE
a1.us-east-1.prod.example                    connected       127.0.0.1:10500   k8s
WEBSITE NAME                                 STATUS          URL
a1.prod.example-web                          connected       https://a1.prod.example.test
prod-only-name
prod.bad-port                                connected       127.0.0.1:99999   rawtcp
"""
TARGETS = {"kube_contexts": ["*.prod.*"], "hosts": ["*.prod.example.test"], "ports": [10342, 11111],
           "aws_profiles": ["acme-*"]}


class ParseTest(unittest.TestCase):
    def test_keeps_prod_word_rows_with_a_local_address(self):
        self.assertEqual(sdm_ports.prod_ports(STATUS), [10342, 10400, 10402, 10500])

    def test_empty_non_ascii_and_markup_input_gives_nothing(self):
        for text in ("", "\n\n", "prod\n", "<b>prod</b> 127.0.0.1:1\n",
                     "prodüction 127.0.0.1:10\n", "x.prod 127.0.0.1:0\n", "x.prod 127.0.0.1:\n"):
            self.assertEqual(sdm_ports.prod_ports(text), [], text)

    def test_a_port_is_matched_whole_not_as_a_substring(self):
        self.assertEqual(sdm_ports.prod_ports("x.prod 10.127.0.0.1:10 127.0.0.1:10x\n"), [])


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "readonly-targets.json"
        self.path.write_text(json.dumps(TARGETS))
        self.path.chmod(0o600)

    def run_refresh(self, status, apply=True):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = sdm_ports.refresh(str(self.path), apply, status=lambda: status)
        return rc, out.getvalue()

    def test_apply_rewrites_only_the_ports_key(self):
        rc, out = self.run_refresh((STATUS, None))
        self.assertEqual(rc, 0)
        self.assertIn("DIFFERS readonly-targets ports: 3 new prod port(s)", out)
        data = json.loads(self.path.read_text())
        self.assertEqual(data, {**TARGETS, "ports": [10342, 10400, 10402, 10500, 11111]})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(os.listdir(self.tmp.name), ["readonly-targets.json"])
        rc, out = self.run_refresh((STATUS, None))
        self.assertIn("  ok      readonly-targets ports (4 prod, 5 listed, from sdm status)", out)

    def test_a_hand_listed_port_is_kept(self):
        # 11111 is no sdm resource's port: the operator listed it by hand,
        # and a refresh adds ports, never drops one (sd:14800 review).
        self.run_refresh(("a1.prod.example 127.0.0.1:10342 postgres\n", None))
        self.assertEqual(json.loads(self.path.read_text())["ports"], [10342, 11111])
        self.path.write_text(json.dumps({**TARGETS, "ports": [11111]}))
        rc, out = self.run_refresh(("a1.prod.example 127.0.0.1:10342 postgres\n", None))
        self.assertIn("1 new prod port(s)", out)
        self.assertEqual(json.loads(self.path.read_text())["ports"], [10342, 11111])

    def test_a_dry_run_names_the_drift_and_writes_nothing(self):
        before = self.path.read_text()
        rc, out = self.run_refresh((STATUS, None), apply=False)
        self.assertIn("DIFFERS", out)
        self.assertIn("[dry-run]", out)
        self.assertEqual(self.path.read_text(), before)

    def test_a_bad_read_keeps_the_file(self):
        before = self.path.read_text()
        for status in ((None, "sdm signed out"), (None, "no sdm"), ("", None),
                       ("a1.int.example 127.0.0.1:1 postgres\n", None)):
            rc, out = self.run_refresh(status)
            self.assertEqual(rc, 0, out)
            self.assertIn("SKIP", out)
            self.assertEqual(self.path.read_text(), before)

    def test_an_invalid_file_is_reported_and_left_alone(self):
        for text in ("{", "[]", '{"ports": ["x"]}', '{"other": []}'):
            self.path.write_text(text)
            rc, out = self.run_refresh((STATUS, None))
            self.assertIn("is not valid", out)
            self.assertEqual(self.path.read_text(), text)

    def test_a_link_stays_a_link_to_the_rewritten_file(self):
        real = self.path.with_name("real.json")
        self.path.rename(real)
        self.path.symlink_to(real.name)
        self.run_refresh((STATUS, None))
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(json.loads(real.read_text())["ports"], [10342, 10400, 10402, 10500, 11111])


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class StageTest(unittest.TestCase):
    """The tooling stage runs it on the config folder's file, with a stub sdm."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        repo = base / "repo"
        self.folder = repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.config_root = fixture_config.copy_config(base)
        self.targets = self.config_root / "machine-setup/readonly-targets.json"
        self.targets.write_text(json.dumps(TARGETS))
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.stubs = base / "stubs"
        write_exec(self.stubs / "brew", "#!/bin/sh\nexit 0\n")
        (base / "status.txt").write_text(STATUS)
        self.sdm_rc = "0"
        write_exec(self.stubs / "sdm", f'#!/bin/sh\n[ "$*" = status ] || exit 2\n'
                                       f'cat "{base}/status.txt"\nexit "$SDM_RC"\n')
        fixture_config.seal(self, self.stubs)

    def tooling(self, *flags):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "SD_PACK_ROOT": str(self.tmp.name) + "/no-pack",
            "SDM_RC": self.sdm_rc,
        }
        r = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "tooling", *flags],
                           env=env, capture_output=True, text=True, cwd=self.tmp.name,
                           stdin=subprocess.DEVNULL, timeout=60)
        return r.stdout + r.stderr

    def test_apply_adds_the_prod_ports(self):
        out = self.tooling("--apply")
        self.assertIn("DIFFERS readonly-targets ports: 3 new prod port(s)", out)
        self.assertEqual(json.loads(self.targets.read_text())["ports"], [10342, 10400, 10402, 10500, 11111])

    def test_signed_out_keeps_the_file(self):
        self.sdm_rc = "9"
        before = self.targets.read_text()
        out = self.tooling("--apply")
        self.assertIn("SKIP    readonly-targets ports: sdm signed out; kept as is", out)
        self.assertEqual(self.targets.read_text(), before)


if __name__ == "__main__":
    unittest.main()
