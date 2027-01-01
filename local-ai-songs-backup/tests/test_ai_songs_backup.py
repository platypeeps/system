"""ai-songs-backup.sh mirrors WAV, MP3 and MP4 files and nothing else.

Every case runs against temporary folders and an empty config root, so a real
.env on this machine cannot leak in.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "ai-songs-backup.sh"


class AiSongsBackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.config = root / "config"
        self.source = root / "source"
        self.destination = root / "destination"
        for folder in ("song-one/audio", "song-one/video", "notes"):
            (self.source / folder).mkdir(parents=True)
        (self.destination / "removed").mkdir(parents=True)
        (self.source / "song-one/audio/song.mp3").write_text("audio\n")
        (self.source / "song-one/video/song.MP4").write_text("video\n")
        # Uppercase, because the WAV include is a bracket expression: a
        # lowercase fixture would pass whether or not the case folding is right.
        (self.source / "song-one/audio/master.WAV").write_text("master\n")
        (self.source / "notes/readme.txt").write_text("ignore\n")
        (self.destination / "removed/old.mp3").write_text("delete\n")
        (self.destination / "unrelated.txt").write_text("delete\n")

    def run_script(self, *args, cwd=None, **env):
        base = {k: v for k, v in os.environ.items()
                if k not in ("AI_SONGS_SOURCE", "AI_SONGS_DESTINATION")}
        base["SYSTEM_TOOLS_CONFIG"] = str(self.config)
        base.update(env)
        return subprocess.run(["sh", str(SCRIPT), *args], env=base, cwd=cwd,
                              capture_output=True, text=True)

    def sync(self, source=None):
        return self.run_script("sync", AI_SONGS_SOURCE=str(source or self.source),
                               AI_SONGS_DESTINATION=str(self.destination))

    def test_help_exits_zero(self):
        result = self.run_script("help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("AI_SONGS_SOURCE", result.stdout)

    def test_no_args_prints_usage_and_fails(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage:", result.stderr)

    def test_sync_copies_media_in_any_case(self):
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("song-one/audio/song.mp3", "song-one/video/song.MP4",
                     "song-one/audio/master.WAV"):
            self.assertEqual((self.destination / name).read_text(),
                             (self.source / name).read_text(), name)

    def test_sync_deletes_what_is_not_mirrored_media(self):
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("notes/readme.txt", "removed/old.mp3", "unrelated.txt"):
            self.assertFalse((self.destination / name).exists(), name)

    def test_a_source_without_media_is_refused(self):
        self.assertEqual(self.sync().returncode, 0)
        empty = pathlib.Path(self.tmp.name) / "empty-source"
        empty.mkdir()
        (empty / "readme.txt").write_text("not media\n")
        result = self.sync(source=empty)
        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to empty destination", result.stderr)
        self.assertTrue((self.destination / "song-one/audio/song.mp3").exists())

    def test_a_missing_variable_names_itself_and_both_remedies(self):
        result = self.run_script("list", AI_SONGS_DESTINATION=str(self.destination))
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stderr, r"(?s)AI_SONGS_SOURCE.*Export.*\.env\.example")

    def test_one_folder_under_two_names_is_refused_before_rsync(self):
        """sd:16688: the checks compared text, so a link to the source, or a
        `..` path, passed them and rsync would have deleted from the source."""
        root = pathlib.Path(self.tmp.name)
        stubs = root / "bin"
        stubs.mkdir()
        (stubs / "rsync").write_text(f"#!/bin/sh\necho ran >> '{root}/rsync-ran'\n")
        (stubs / "rsync").chmod(0o755)
        (root / "alias").symlink_to(self.source)
        (root / "parent").symlink_to(root)
        inner = self.source / "song-one"
        dotted = f"{self.destination}/../source"
        cases = {
            "equal": (self.source, self.source),
            "trailing slash": (self.source, f"{self.source}/"),
            "destination links to source": (self.source, root / "alias"),
            "source links to destination": (root / "alias", self.source),
            "dotted": (self.source, dotted),
            "destination inside source": (self.source, inner),
            "destination inside a linked source": (root / "alias", inner),
            "destination inside source by dots": (self.source, f"{dotted}/song-one"),
            "source inside destination": (inner, self.source),
            "source inside a linked destination": (inner, root / "alias"),
            "source below a link to its root": (self.source, root / "parent"),
        }
        for mode in ("list", "plan", "sync"):
            for name, (source, destination) in cases.items():
                with self.subTest(mode=mode, case=name):
                    result = self.run_script(
                        mode, AI_SONGS_SOURCE=str(source), AI_SONGS_DESTINATION=str(destination),
                        PATH=f"{stubs}:{os.environ['PATH']}")
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertRegex(result.stderr, "source equals destination|is inside")
        self.assertFalse((root / "rsync-ran").exists())
        self.assertEqual((self.source / "notes/readme.txt").read_text(), "ignore\n")

    def test_a_folder_name_is_never_read_as_another_folder(self):
        """sd:16688: `$(...)` drops trailing newlines, so the sync emptied a
        folder nobody named; `-` is an option to cd, not a folder."""
        root = pathlib.Path(self.tmp.name)
        bystander = root / "bystander"
        for odd in ("bystander\n", "bystander\n\n", "-"):
            for role in ("AI_SONGS_SOURCE", "AI_SONGS_DESTINATION"):
                with self.subTest(name=odd, role=role):
                    shutil.rmtree(bystander, ignore_errors=True)
                    bystander.mkdir()
                    (bystander / "keep.mp3").write_text("bystander\n")
                    (root / odd).mkdir(exist_ok=True)
                    (root / odd / "song.mp3").write_text("named\n")
                    target = root / "target"
                    shutil.rmtree(target, ignore_errors=True)
                    target.mkdir()
                    (target / "song.mp3").write_text("target\n")
                    folders = {"AI_SONGS_SOURCE": str(target), "AI_SONGS_DESTINATION": str(target),
                               role: odd if odd == "-" else str(root / odd)}
                    result = self.run_script("sync", cwd=root, **folders)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    want = "named\n" if role == "AI_SONGS_SOURCE" else "target\n"
                    for folder in (target, root / odd):
                        self.assertEqual((folder / "song.mp3").read_text(), want)
                    self.assertEqual([f.name for f in bystander.iterdir()], ["keep.mp3"])

    def test_a_disjoint_plan_through_links_still_runs_and_deletes_nothing(self):
        root = pathlib.Path(self.tmp.name)
        (root / "backup").symlink_to(self.destination)
        # A name that starts with the source's is beside it, not inside it.
        beside = root / "source-copy"
        beside.mkdir()
        for destination in (root / "backup", beside):
            with self.subTest(destination=destination.name):
                result = self.run_script("plan", AI_SONGS_SOURCE=str(self.source),
                                         AI_SONGS_DESTINATION=str(destination))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("plan complete: 3 media file(s)", result.stdout)
        self.assertTrue((self.destination / "unrelated.txt").exists())
        self.assertEqual(list(beside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
