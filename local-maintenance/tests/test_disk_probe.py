"""Free space is sampled once per filesystem, and the probe cleans only under pressure (sd:10426).

A review fixture had two configured paths on one filesystem and got two du
runs of up to 600 s each. The 15-minute `probe` samples each filesystem
once, runs no du and no other maintenance while space is healthy, and under
pressure runs only the safe cleanup, under the nightly job's lock, then
records free bytes before and after.
"""

import fcntl
import pathlib

from tests.test_report import PARK_LOCK, Harness, _stub


class DiskProbeTest(Harness):
    def setUp(self):
        super().setUp()
        self.calls = self.tmp / "calls"
        self.calls.write_text("")
        self.used = self.tmp / "df-used"
        self.used.write_text("95\n")
        self.env.update(CALLS=str(self.calls), DF_USED_FILE=str(self.used))
        # 1024-blocks of 1000, Available 1000 - used: what df -Pk prints for a
        # mount point with a space in it; the used percent is read per call.
        _stub(self.bin / "df", 'echo "df $*" >> "$CALLS"\n'
              'u=$(cat "$DF_USED_FILE")\n'
              'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
              'echo "/dev/disk3s5 1000 $((u * 10)) $((1000 - u * 10)) ${u}% /System/Volumes/My Data"\n')
        _stub(self.bin / "du", 'echo "du $*" >> "$CALLS"\n')
        # brew cleanup frees space: after it df reports 80% used.
        _stub(self.bin / "brew", 'echo "brew $*" >> "$CALLS"\n'
              'case "$1" in cleanup) echo 80 > "$DF_USED_FILE" ;; esac\n')
        self.first = self.tmp / "first"
        self.second = self.tmp / "second"
        self.first.mkdir()
        self.second.mkdir()
        self.conf = f"disk|{self.first}|10\ndisk|{self.second}|15\n"
        # cron-jobs' LOG_DIR, under HOME since sd:13544.
        self.lock_dir = pathlib.Path(self.env["HOME"]) / ".local/state/system/cron-jobs/logs"
        self.lock_dir.mkdir(parents=True)

    def logged(self, tool):
        return [line for line in self.calls.read_text().splitlines() if line.split()[0] == tool]

    def test_the_nightly_run_scans_one_filesystem_once(self):
        run = self.maintenance(self.conf)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(len(self.logged("du")), 1, self.calls.read_text())
        # One finding for the filesystem, at the stricter threshold of its two paths.
        self.assertEqual(run.stdout.count("- disk: only 5% free"), 1, run.stdout)
        self.assertIn(f"- disk: only 5% free on {self.first} (threshold 15%)", run.stdout)

    def test_a_healthy_probe_samples_once_and_does_nothing_else(self):
        self.used.write_text("50\n")
        run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(len(self.logged("df")), 2, self.calls.read_text())
        self.assertEqual(self.logged("du"), [])
        self.assertEqual(self.logged("brew"), [])
        self.assertFalse((self.tmp / "sudo-calls").exists())
        self.assertEqual(run.stdout.count("disk: "), 1, run.stdout)
        self.assertIn(f"disk: 50% free (512000 bytes) on {self.first} (threshold 15%)", run.stdout)
        self.assertEqual(self.attention(run), [])

    def test_a_probe_under_pressure_cleans_and_records_free_bytes(self):
        run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.logged("brew"), ["brew cleanup -s"])
        self.assertEqual(self.logged("du"), [])
        # No OS or App Store update, no Sunday prune: only the safe cleanup.
        self.assertFalse((self.tmp / "sudo-calls").exists())
        self.assertIn(f"- disk: free on {self.first}: 51200 -> 204800 bytes (5% -> 20%, threshold 15%)",
                      run.stdout)
        self.assertEqual(self.attention(run), [])

    def test_a_probe_that_cleans_too_little_needs_attention(self):
        _stub(self.bin / "brew", 'echo "brew $*" >> "$CALLS"\n')
        run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(f"- disk: only 5% free on {self.first} after safe cleanup (threshold 15%)", run.stdout)
        self.assertEqual(self.attention(run),
                         [f"SD_REPORT_ATTENTION: maintenance on fixturehost: disk: under 15% free on {self.first}"])

    def test_a_probe_skips_while_the_nightly_run_holds_its_lock(self):
        with open(self.lock_dir / ".maintenance-nightly.flock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.logged("brew"), [])
        self.assertIn("maintenance-nightly holds its lock", run.stdout)

    def test_a_lock_parked_before_the_probe_takes_it_is_taken_again(self):
        # Round 7, class check-then-act: the probe opened the nightly
        # lock, then locked it, and never asked whether the path still
        # named it. Parked in between, it cleaned under a lock the nightly
        # run does not look at. brew, run by the cleanup, asks whether
        # the lock at the path is held.
        lock = self.lock_dir / ".maintenance-nightly.flock"
        lock.write_bytes(b"")
        _stub(self.bin / "perl", PARK_LOCK)
        answer = self.tmp / "answer"
        _stub(self.bin / "brew", 'case "$1" in cleanup) echo 80 > "$DF_USED_FILE"\n'
              f'  /usr/bin/perl -e \'use Fcntl ":flock"; open(my $f, ">>", $ARGV[0]) or exit 2; '
              f'print flock($f, LOCK_EX|LOCK_NB) ? "free" : "held"\' "{lock}" > "{answer}" ;;\nesac\n')
        run = self.maintenance(self.conf, "probe", PARK=str(lock))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertTrue(lock.with_name(lock.name + ".parked").exists())
        self.assertEqual(answer.read_text(), "held")

    def test_a_lock_moved_under_home_before_the_probe_takes_it_is_taken_there(self):
        # sd:14001: cron-jobs moved its logs/ between the probe's open and
        # its lock; the retry reopened the checkout path, made a new lock
        # there and cleaned under a lock the nightly run does not look at.
        legacy = self.tmp / "local-cron-jobs" / "logs"
        legacy.mkdir(parents=True)
        old = legacy / ".maintenance-nightly.flock"
        old.write_bytes(b"")
        new = self.lock_dir / ".maintenance-nightly.flock"
        _stub(self.bin / "perl", 'if [ -f "$FROM" ]; then\n'
              '  case "$2" in *LOCK_EX*) mv "$FROM" "$TO" ;; esac\n'
              'fi\nexec /usr/bin/perl "$@"\n')
        answer = self.tmp / "answer"
        _stub(self.bin / "brew", 'case "$1" in cleanup) echo 80 > "$DF_USED_FILE"\n'
              f'  /usr/bin/perl -e \'use Fcntl ":flock"; open(my $f, ">>", $ARGV[0]) or exit 2; '
              f'print flock($f, LOCK_EX|LOCK_NB) ? "free" : "held"\' "{new}" > "{answer}" ;;\nesac\n')
        run = self.maintenance(self.conf, "probe", FROM=str(old), TO=str(new))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(answer.read_text(), "held")
        self.assertFalse(old.exists())

    def test_before_cron_jobs_moved_its_logs_the_probe_locks_there(self):
        # Review of sd:13544: a lock made under HOME before cron-jobs moved
        # its logs/ is a file in both places, and the move then refuses
        # every run. Until the move, the probe takes the checkout's lock.
        self.lock_dir.rmdir()
        legacy = self.tmp / "local-cron-jobs" / "logs"
        legacy.mkdir(parents=True)
        with open(legacy / ".maintenance-nightly.flock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("maintenance-nightly holds its lock", run.stdout)
        self.assertFalse(self.lock_dir.exists())

    def test_once_cron_jobs_moved_its_logs_the_probe_locks_under_home(self):
        # Lane review of sd:13544: the moved logs/ stays a real folder with
        # its tracked .gitkeep (no link: an older pin must check out over
        # it). The probe then locks where cron-jobs' runs do, under HOME.
        legacy = self.tmp / "local-cron-jobs" / "logs"
        legacy.mkdir(parents=True)
        (legacy / ".gitkeep").write_text("")
        with open(self.lock_dir / ".maintenance-nightly.flock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("maintenance-nightly holds its lock", run.stdout)
        self.assertEqual(sorted(p.name for p in legacy.iterdir()), [".gitkeep"])

    def test_with_no_logs_folder_anywhere_the_probe_makes_its_own(self):
        # A checkout without logs/ and a fresh HOME: the probe still
        # takes its lock.
        self.lock_dir.rmdir()
        run = self.maintenance(self.conf, "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.logged("brew"), ["brew cleanup -s"])
        self.assertTrue((self.lock_dir / ".maintenance-nightly.flock").exists())

    def test_a_held_lock_still_names_a_path_that_failed(self):
        missing = self.tmp / "missing"
        _stub(self.bin / "df", 'case "$2" in *missing) exit 1 ;; esac\n'
              'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
              'echo "/dev/disk3s5 1000 950 50 95% /"\n')
        with open(self.lock_dir / ".maintenance-nightly.flock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = self.maintenance(f"disk|{self.first}|10\ndisk|{missing}|10\n", "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.attention(run),
                         [f"SD_REPORT_ATTENTION: maintenance on fixturehost: disk: cannot stat filesystem of {missing}"])

    def test_a_probe_that_measures_nothing_fails_and_needs_attention(self):
        # sd:10426 review: every check failing printed a line and exited 0, a pass.
        cases = (
            ("bad threshold", f"disk|{self.first}|ten\n", "exit 0\n",
             f"conf: bad disk threshold in maintenance.conf line 1: disk|{self.first}|ten"),
            ("no stat", f"disk|{self.first}|10\n", "exit 1\n", f"disk: cannot stat filesystem of {self.first}"),
            ("no disk line", "# nothing\n", "exit 0\n", "disk: no disk| line to probe"),
        )
        for name, conf, df, finding in cases:
            with self.subTest(name):
                _stub(self.bin / "df", df)
                run = self.maintenance(conf, "probe")
                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                self.assertIn(f"- {finding}", run.stdout)
                self.assertEqual(self.attention(run), [f"SD_REPORT_ATTENTION: maintenance on fixturehost: {finding}"])
                self.assertEqual(self.logged("brew"), [])

    def test_one_failed_path_beside_a_healthy_one_needs_attention(self):
        self.used.write_text("50\n")
        missing = self.tmp / "missing"
        _stub(self.bin / "df", 'case "$2" in *missing) exit 1 ;; esac\n'
              'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
              'echo "/dev/disk3s5 1000 500 500 50% /"\n')
        run = self.maintenance(f"disk|{self.first}|10\ndisk|{missing}|10\n", "probe")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.attention(run),
                         [f"SD_REPORT_ATTENTION: maintenance on fixturehost: disk: cannot stat filesystem of {missing}"])
