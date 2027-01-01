"""backup-verify.py: one freshness and readability check per target (sd:13528)."""
import gzip
import importlib.util
import io
import json
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "backup-verify.py"
spec = importlib.util.spec_from_file_location("backup_verify", SCRIPT)
bv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bv)


def real_db(path: Path, rows: int = 1) -> None:
    """A snapshot's sd.db and the manifest `sd-db backup` writes beside
    it, its digest the file's own. Not a database: nothing here opens
    the sd store (tests/test_one_store.py)."""
    body = b"SQLite format 3\0" + b"x" * 200 * rows
    path.write_bytes(body)
    (path.parent / "backup-manifest.json").write_text(json.dumps(
        {"counts": {"items": rows}, "entries": {"sd.db": hashlib.sha256(body).hexdigest()}}))


def tarball(*names: str, body: bytes = b"x") -> bytes:
    """A gzip'd tar of `names`, as system-config-backup.sh lays them out; a name ending `/` is a folder."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name in names:
            member = tarfile.TarInfo(name.rstrip("/"))
            member.type = tarfile.DIRTYPE if name.endswith("/") else tarfile.REGTYPE
            member.size = 0 if member.isdir() else len(body)
            tar.addfile(member, None if member.isdir() else io.BytesIO(body))
    return out.getvalue()


CONFIG = tarball("system/", "system/shared.env", "system/notify/notify.conf")


class Targets(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="backup-verify-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)]))
        self.config = self.tmp / "config"
        (self.config / "mirror-sync").mkdir(parents=True)
        self.env = {"SYSTEM_TOOLS_CONFIG": str(self.config), "HOME": str(self.tmp)}

    def conf(self, text: str) -> None:
        (self.config / "mirror-sync" / "backup-verify.conf").write_text(text)

    def run_main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = bv.main(list(argv), self.env)
        return rc, out.getvalue()

    def copy(self, name: str, age_hours: float, body: bytes = CONFIG) -> Path:
        path = self.tmp / "roots" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        stamp = time.time() - age_hours * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_no_conf_is_nothing_to_check(self) -> None:
        rc, out = self.run_main("run")
        self.assertEqual(rc, 3, out)

    def test_a_fresh_readable_newest_copy_passes(self) -> None:
        self.copy("system-config-a-2026-12-01.tar.gz", 50)
        self.copy("system-config-a-2026-12-03.tar.gz", 2)
        self.copy(".partial-1.tar.gz", 0)
        self.conf(f"cfg|{self.tmp}/roots|30|system-config-*.tar.gz\n")
        rc, out = self.run_main("run")
        self.assertEqual((rc, out), (0, "ok    cfg\n"))

    def test_a_snapshot_directory_must_hold_its_database_and_manifest(self) -> None:
        """Lane review of sd:13528: a fresh dated snapshot with no sd.db passed, as only its
        timestamp was read. A snapshot holds sd.db and backup-manifest.json, as offsite-verify
        reads them; an empty or partial one fails."""
        snap = self.tmp / "roots" / "2026-12-11"
        snap.mkdir(parents=True)
        self.conf(f"nightly|{self.tmp}/roots|30|20*\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL  nightly: ", out)
        self.assertIn("sd.db", out)
        real_db(snap / "sd.db")
        manifest = (snap / "backup-manifest.json").read_bytes()
        (snap / "backup-manifest.json").unlink()
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("backup-manifest.json", out)
        (snap / "backup-manifest.json").write_bytes(manifest)
        rc, out = self.run_main()
        self.assertEqual((rc, out), (0, "ok    nightly\n"))

    def test_a_damaged_newest_copy_fails(self) -> None:
        """sd:13700: a one-byte gzip, a truncated sd.db or a {} manifest
        passed, as only a byte was read; a real copy passes."""
        whole = CONFIG
        self.copy("cut/system-config-a.tar.gz", 1, whole[: len(whole) // 2])
        self.copy("byte/system-config-a.tar.gz", 1, whole[:1])
        self.copy("good/system-config-a.tar.gz", 1, whole)
        snaps = {}
        for name in ("onebyte", "truncated", "emptyjson", "good"):
            snap = self.tmp / "snaps" / name / "2026-12-11"
            snap.mkdir(parents=True)
            real_db(snap / "sd.db", rows=200)
            snaps[name] = snap
        (snaps["onebyte"] / "sd.db").write_bytes(b"x")
        db = snaps["truncated"] / "sd.db"
        db.write_bytes(db.read_bytes()[: db.stat().st_size // 2])
        (snaps["emptyjson"] / "backup-manifest.json").write_bytes(b"{}")
        self.conf("".join(f"{n}|{self.tmp}/roots/{n}|30|*.tar.gz\n" for n in ("cut", "byte", "good"))
                  + "".join(f"s-{n}|{self.tmp}/snaps/{n}|30|20*\n" for n in snaps))
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        for name in ("cut", "byte", "s-onebyte", "s-truncated", "s-emptyjson"):
            self.assertIn(f"FAIL  {name}: ", out)
        self.assertIn("ok    good\n", out)
        self.assertIn("ok    s-good\n", out)

    def test_a_config_tarball_must_be_a_whole_tar_of_the_config_folder(self) -> None:
        """REGRESSION (sd:16746): any whole gzip passed, so an empty
        payload, plain text or half a tar was reported as a backup."""
        inner = gzip.decompress(tarball("system/", "system/a", "system/b", body=b"y" * 2000))
        cases = {
            "nopayload": (b"", "is no whole tar"),
            "nomembers": (gzip.decompress(tarball()), "is no whole tar (it holds no members)"),
            "text": (b"payload" * 1000, "is no whole tar"),
            "midfile": (inner[:5 * 512], "is no whole tar"),
            "atheader": (inner[:6 * 512], "is no whole tar (its end is missing)"),
            "garbage": (inner[:6 * 512] + b"payload" * 1000, "is no whole tar (its end is missing)"),
            "layout": (gzip.decompress(tarball("etc/", "etc/hosts")), "holds no file under system/"),
            "folderonly": (gzip.decompress(tarball("system/", "system/._a")), "holds no file under system/"),
        }
        for name, (body, _) in cases.items():
            self.copy(f"{name}/system-config-a-2026-12-03.tar.gz", 1, gzip.compress(body))
        self.copy("good/system-config-a-2026-12-03.tar.gz", 1, gzip.compress(inner))
        self.conf("".join(f"{n}|{self.tmp}/roots/{n}|30\n" for n in (*cases, "good")))
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        for name, (_, reason) in cases.items():
            with self.subTest(name):
                [line] = [line for line in out.splitlines() if f" {name}" in line.partition(": ")[0]]
                self.assertTrue(line.startswith("FAIL  "), line)
                self.assertIn(reason, line)
        self.assertIn("ok    good\n", out)

    def test_another_tarball_has_its_own_layout_and_a_plain_gzip_none(self) -> None:
        self.copy("other/site-2026-12-03.tgz", 1, tarball("www/index.html"))
        self.copy("dump/mail-2026-12-03.gz", 1, gzip.compress(b"payload"))
        self.copy("broken/site-2026-12-03.tgz", 1, gzip.compress(b"payload"))
        self.conf("".join(f"{n}|{self.tmp}/roots/{n}|30\n" for n in ("other", "dump", "broken")))
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("ok    other\nok    dump\n", out)
        self.assertIn("FAIL  broken: ", out)

    def test_a_snapshot_db_must_match_its_manifest_digest(self) -> None:
        """sd:13700: one byte changed past the header, the size kept, is
        a damaged copy; so is a manifest that names no sd.db digest."""
        snap = self.tmp / "roots" / "2026-12-11"
        snap.mkdir(parents=True)
        real_db(snap / "sd.db", rows=5)
        self.conf(f"nightly|{self.tmp}/roots|30|20*\n")
        self.assertEqual(self.run_main(), (0, "ok    nightly\n"))
        db = snap / "sd.db"
        body = bytearray(db.read_bytes())
        body[100] ^= 1
        db.write_bytes(bytes(body))
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("differs from its manifest's digest", out)
        (snap / "backup-manifest.json").write_text(
            json.dumps({"counts": {"items": 5}, "entries": {"other": "0" * 64}}))
        rc, out = self.run_main()
        self.assertIn("records no digest for sd.db", out)

    def test_an_unreadable_snapshot_part_fails(self) -> None:
        """Lead review of sd:13528: a part that exists but cannot be read passed."""
        snap = self.tmp / "roots" / "2026-12-11"
        snap.mkdir(parents=True)
        (snap / "sd.db").write_bytes(b"x")
        (snap / "backup-manifest.json").write_bytes(b"{}")
        self.conf(f"nightly|{self.tmp}/roots|30|20*\n")
        real = open
        def refuse(path, *a, **k):
            if str(path).endswith("sd.db"):
                raise PermissionError(13, "Permission denied")
            return real(path, *a, **k)
        from unittest import mock
        with mock.patch("builtins.open", refuse):
            rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("cannot be read", out)

    def test_a_conf_error_alone_says_the_data_is_safe(self) -> None:
        """Lead review of sd:13528: a change-me conf failed the run with no
        backup read, and the runner paged data at risk. A conf error alone
        prints the data-safe marker; a bad copy beside it does not."""
        self.conf("nightly|/Volumes/change-me-disk/sd-backups|30|20*\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: ", out)
        self.copy("2026-12-01", 40)
        self.conf(f"nightly|/Volumes/change-me-disk/sd-backups|30|20*\nold|{self.tmp}/roots|30\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertNotIn("data safe", out)

    def test_a_change_me_glob_or_an_unreadable_conf_is_a_conf_error(self) -> None:
        """Lead review of sd:13528: a change-me glob failed as a missing
        backup, and an unreadable conf raised before the data-safe marker."""
        (self.tmp / "roots").mkdir()
        self.conf(f"cfg|{self.tmp}/roots|30|system-config-change-me-host-*.tar.gz\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("change-me placeholder", out)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: ", out)
        from unittest import mock
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied")):
            rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("cannot be read", out)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: ", out)

    def test_a_stale_newest_copy_fails_by_name(self) -> None:
        self.copy("2026-12-01", 40)
        self.conf(f"nightly|{self.tmp}/roots|30\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL  nightly: ", out)
        self.assertIn("h old, over 30 h", out)

    def test_an_empty_or_missing_or_future_copy_fails(self) -> None:
        self.copy("empty/2026-12-03.tar.gz", 1, b"")
        self.copy("future/2026-12-03.tar.gz", -5)
        self.conf(f"e|{self.tmp}/roots/empty|30\nm|{self.tmp}/absent|30\n"
                  f"n|{self.tmp}/roots/none|30\nf|{self.tmp}/roots/future|30\n")
        (self.tmp / "roots" / "none").mkdir()
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("is empty", out)
        self.assertIn("absent is missing", out)
        self.assertIn("none holds no copy", out)
        self.assertIn("in the future", out)

    def test_an_unreadable_copy_fails(self) -> None:
        path = self.copy("2026-12-03.tar.gz", 1)
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        self.conf(f"r|{path}|30\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("cannot be read", out)

    def test_a_bad_line_fails_and_the_good_ones_still_run(self) -> None:
        self.copy("2026-12-03", 1)
        self.conf(f"ok|{self.tmp}/roots|30\nbroken line\n")
        rc, out = self.run_main()
        self.assertEqual(rc, 1, out)
        self.assertIn("ok    ok", out)
        self.assertIn("FAIL  backup-verify.conf line 2: needs", out)

    def test_extreme_hours_and_paths_are_refused(self) -> None:
        for hours in ("0", "-1", "inf", "-inf", "nan", "1e309", "", "abc",
                      "9" * 400, "1e-320", "５"):
            with self.subTest(hours=hours):
                if hours == "1e-320":  # subnormal: positive, finite, accepted
                    self.assertEqual(bv.parse_line(f"n|/x|{hours}")[2], 1e-320)
                    continue
                with self.assertRaises(bv.ConfError):
                    bv.parse_line(f"n|/x|{hours}")
        for line in ("|/x|1", "n|relative/x|1", "n|/Volumes/change-me-disk|1",
                     "n|/x", "n|/x|1|g|extra"):
            with self.subTest(line=line):
                with self.assertRaises(bv.ConfError):
                    bv.parse_line(line)
        self.assertEqual(bv.parse_line("nämé|/x/ü|1.5|"), ("nämé", Path("/x/ü"), 1.5, "*"))

    def test_help_exits_zero_and_a_bad_word_exits_one(self) -> None:
        ok = subprocess.run([sys.executable, str(SCRIPT), "help"], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0)
        self.assertIn("usage:", ok.stdout)
        bad = subprocess.run([sys.executable, str(SCRIPT), "bogus"], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)


if __name__ == "__main__":
    unittest.main()
