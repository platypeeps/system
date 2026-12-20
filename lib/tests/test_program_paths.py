"""lib/program_paths.py: the program paths a plist or a job command names
that are gone (sd:14872). Every path is under a temporary folder."""

import pathlib
import plistlib
import subprocess
import sys
import tempfile
import unittest

LIB = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))
import program_paths  # noqa: E402

SCRIPT = LIB / "program_paths.py"


class ProgramPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.here = self.root / "bin/sd"
        self.here.parent.mkdir()
        self.here.write_text("#!/bin/sh\n")
        self.gone = str(self.root / "bin/sd-db")

    def run_cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin,
                              capture_output=True, text=True, timeout=30)

    def plist(self, args):
        path = self.root / "agent.plist"
        path.write_bytes(plistlib.dumps({"Label": "local.example.agent", "ProgramArguments": args}))
        return str(path)

    def test_a_launcher_template_naming_a_deleted_program_fails(self):
        """The sd-serve shape: bash runs "$0", the program (sd:6427)."""
        result = self.run_cli("plist", self.plist(["/bin/bash", "-c", '"$0" db serve; exit $?', self.gone]))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, self.gone + "\n")

    def test_a_launcher_template_naming_a_present_program_passes(self):
        result = self.run_cli("plist", self.plist(["/bin/bash", "-c", '"$0" db serve; exit $?', str(self.here)]))
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_a_direct_program_and_an_interpreter_script_are_checked(self):
        self.assertEqual(program_paths.missing(program_paths.programs([self.gone, "x"])), [self.gone])
        script = str(self.root / "gone.sh")
        launcher = self.root / "bin/job-launch"
        launcher.write_text("")
        self.assertEqual(program_paths.missing(program_paths.programs(
            [str(launcher), "/bin/bash", script, "exec", "job"])), [script])

    def test_a_program_key_replaces_argv0(self):
        """With Program set, ProgramArguments[0] is argv[0] alone."""
        path = self.root / "program.plist"
        path.write_bytes(plistlib.dumps({"Program": "/bin/sh",
                                         "ProgramArguments": [self.gone, str(self.here)]}))
        self.assertEqual(program_paths.missing(program_paths.plist_programs(str(path))), [])
        path.write_bytes(plistlib.dumps({"Program": self.gone}))
        self.assertEqual(program_paths.missing(program_paths.plist_programs(str(path))), [self.gone])

    def test_a_launcher_that_is_gone_is_named(self):
        """Review of build 4451: the cron plist's job-launch was skipped as
        a prefix word, so a launcher that is gone passed."""
        launcher = str(self.root / "libexec/job-launch")
        self.assertEqual(program_paths.missing(program_paths.programs(
            [launcher, "/bin/bash", str(self.here), "exec", "job"])), [launcher])

    def test_a_script_under_a_bound_is_named(self):
        """Review of build 4451: st_step 5400 sh <script> passed unread."""
        script = str(self.root / "local-mirror-sync/sd-backup-publish.sh")
        for text in (f'st_step 5400 sh "{script}" nightly /a /b', f"st_bounded 60 {script}",
                     f"timeout 30 {script}"):
            with self.subTest(text=text):
                self.assertEqual(program_paths.missing(program_paths.command_programs(text)), [script])

    def test_a_script_after_timeout_options_is_named(self):
        """sd:14948: timeout -k 5 60 <cmd> read the 5 as the program."""
        script = str(self.root / "vault-autosave.sh")
        for text in (f"timeout -k 5 60 {script}", f"timeout --kill-after 5 -s TERM 60 {script}",
                     f"timeout --kill-after=5 --signal=KILL --preserve-status 60 sh {script}",
                     f"/usr/bin/timeout -v -k5 -- 60 {script} run", f"timeout -f -p 1m {script}"):
            with self.subTest(text=text):
                self.assertEqual(program_paths.missing(program_paths.command_programs(text)), [script])
        for text in ("timeout -k", "timeout -k 5", "timeout --", "timeout -s TERM -- 60"):
            with self.subTest(text=text):
                self.assertEqual(program_paths.missing(program_paths.command_programs(text)), [])

    def test_an_unreadable_plist_exits_2(self):
        bad = self.root / "bad.plist"
        bad.write_text("not a plist")
        self.assertEqual(self.run_cli("plist", str(bad)).returncode, 2)
        self.assertEqual(self.run_cli("plist", str(self.root / "none.plist")).returncode, 2)
        bad.write_bytes(plistlib.dumps({"ProgramArguments": "/bin/sh"}))
        self.assertEqual(self.run_cli("plist", str(bad)).returncode, 2)

    def test_a_job_command_naming_a_deleted_program_fails(self):
        """The sd-db-backup shape: a quoted absolute path, then arguments."""
        result = self.run_cli("command", stdin=f'"{self.gone}" backup --destination "/Volumes/x y"')
        self.assertEqual((result.returncode, result.stdout), (1, self.gone + "\n"), result.stderr)

    def test_each_command_of_a_list_is_checked(self):
        script = str(self.root / "gone.py")
        text = (f'. "{self.here}" && {{ FOO=1 sh -e "{self.gone}" run || python3 {script}; }}'
                f' | echo /not/a/program; exec "$HOME/x"')
        self.assertEqual(program_paths.missing(program_paths.command_programs(text)), [self.gone, script])

    def test_a_present_program_and_shell_lookups_pass(self):
        for text in (f'sh "{self.here}" run', "echo 'refusing' >&2; exit 1", 'sh -c "exit 75"',
                     '"${SD_DB_PYTHON:-python3}" /x.py', "st_step 60 ls -a /gone", ""):
            with self.subTest(text=text):
                result = self.run_cli("command", stdin=text)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_extreme_input_names_nothing_or_only_what_is_gone(self):
        for text in ('"unclosed', "\n\n", "é" * 10000, "<x>&amp;", "a" * 100000, "(((", "; ;; &&"):
            with self.subTest(text=text[:10]):
                self.assertEqual(program_paths.missing(program_paths.command_programs(text)), [])
        weird = str(self.root / "gé ne\nx")
        self.assertEqual(program_paths.missing(program_paths.programs([weird])), [weird])

    def test_bad_usage_exits_2(self):
        self.assertEqual(self.run_cli().returncode, 2)
        self.assertEqual(self.run_cli("plist").returncode, 2)
        self.assertEqual(self.run_cli("other").returncode, 2)


if __name__ == "__main__":
    unittest.main()
