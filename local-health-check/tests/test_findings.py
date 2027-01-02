"""Crash reports, swap and log faults that are, and are not, findings.

Each case is one `health-check.sh` run on a fixture HOME, with `log`,
`sysctl`, `memory_pressure` and `vm_stat` stubbed first on PATH (sd:15205).
"""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest

from .procgroup import kill_group
from .test_checkout_state import put, scratch_checkout

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "health-check.sh"
RUN_TIMEOUT = 300
REPORT = """{"app_name":"%(name)s","bug_type":"309"}
{
  "pid" : %(pid)d,
  "procName" : "%(name)s",
  "procPath" : "\\/opt\\/homebrew\\/*\\/%(name)s",
  "parentProc" : "Exited process",
  "parentPid" : 100,
  "termination" : {"flags":0,"code":6,"namespace":"SIGNAL","indicator":"Abort trap: 6","byProc":"%(sender)s","byPid":%(by)d}
}
"""


class Findings(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="health-check-findings."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.reports = self.tmp / "home/Library/Logs/DiagnosticReports"
        self.reports.mkdir(parents=True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "tools").mkdir()
        self.stub("log", "exit 0")
        # The network probes stay off the real network.
        self.stub("route", 'echo "    gateway: 192.0.2.1"')
        self.stub("ping", "exit 0")
        self.stub("dscacheutil", 'echo "ip_address: 192.0.2.2"')
        self.swap("120.00M", free=89, swapins=(5, 5))

    def stub(self, name, body):
        path = self.tmp / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def swap(self, used, free, swapins):
        """`free` or `swapins` None: the tool answers nothing."""
        self.stub("sysctl", f"""case "$*" in
  *vm.swapusage*) echo "total = 12288.00M  used = {used}  free = 1.00M  (encrypted)" ;;
  *vm_pressure_level*) echo 1 ;;
  *hw.ncpu*) echo 8 ;;
  *vm.loadavg*) echo "{{ 1.00 1.00 1.00 }}" ;;
  *) exit 1 ;;
esac""")
        self.stub("memory_pressure", "exit 1" if free is None else
                  f'echo "System-wide memory free percentage: {free}%"')
        first, second = swapins or ("", "")
        seen = self.tmp / "sampled"
        self.stub("vm_stat", "exit 1" if swapins is None else f"""n={first}
[ ! -e "{seen}" ] || n={second}
: > "{seen}"
echo "Swapins:                                  $n."
echo "Swapouts:                                 9." """)

    def crash(self, name, sender, pid=200, by=100, ago=0):
        stamp = time.strftime("%Y-%m-%d-%H%M%S", time.localtime(time.time() - ago))
        (self.reports / f"{name}-{stamp}.ips").write_text(
            REPORT % {"name": name, "sender": sender, "pid": pid, "by": by})

    def check(self, about, verb="check", **extra):
        """The run's findings and notes whose headline starts with `about`."""
        env = dict(os.environ, HOME=str(self.tmp / "home"),
                   PATH=f"{self.tmp / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                   HEALTH_CHECK_SYSTEM_REPORTS=str(self.tmp / "none"),
                   HEALTH_CHECK_TOOLS_ROOT=str(self.tmp / "tools"),
                   HEALTH_CHECK_STATE=str(self.tmp / "state"), **extra)
        proc = subprocess.Popen(["sh", str(SCRIPT), verb], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env,
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=RUN_TIMEOUT)
        finally:
            kill_group(proc.pid)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertIn("status sweep:", out)
        self.out = out
        return [l[2:].strip() for l in out.splitlines() if l.startswith(f"- {about}")]

    def test_only_an_abort_another_timeout_sent_is_left_out(self):
        self.crash("killed", "gtimeout")
        self.crash("killed-too", "timeout")
        # An inner timeout the outer one aborted, and one that died by itself.
        self.crash("timeout", "gtimeout", pid=300)
        self.crash("gtimeout", "gtimeout", pid=400, by=400)
        self.crash("selfabort", "selfabort", by=200)
        self.crash("lookalike", "mygtimeout")
        heads = self.check("app crash report(s)")
        self.assertEqual(len(heads), 1, heads)
        self.assertEqual(sorted(heads[0].partition(": ")[2].split()),
                         ["gtimeout(1)", "lookalike(1)", "selfabort(1)"])

    def parts(self):
        """The last run's findings, notes and attention lines."""
        findings, _, rest = self.out.partition("\nnotes:\n")
        notes, _, attention = rest.partition("SD_REPORT_ATTENTION: ")
        return findings, notes, attention

    def test_a_process_is_a_finding_once_it_crashed_on_two_nights(self):
        """One night's crashes are nothing to act on, however many, and each
        night's other one-off opened the report anew (sd:15853, sd:16806)."""
        day = 86400
        self.crash("one night", "mygtimeout")
        self.crash("one night", "mygtimeout", ago=120)
        self.crash("two nights", "mygtimeout")
        self.crash("two nights", "mygtimeout", ago=2 * day)
        self.crash("two nights", "mygtimeout", ago=3 * day)
        # No crash in the last day, and none but this night's within the week.
        self.crash("over", "mygtimeout", ago=2 * day)
        self.crash("long ago", "mygtimeout")
        self.crash("long ago", "mygtimeout", ago=8 * day)
        # A report that is no crash tonight is none on an earlier night.
        self.crash("bounded", "mygtimeout")
        self.crash("bounded", "gtimeout", ago=2 * day)
        self.crash("gtimeout", "gtimeout", pid=400, by=400)
        self.crash("gtimeout", "gtimeout", pid=500, by=500, ago=2 * day)
        self.crash("child", "child", ago=2 * day)
        child, = self.reports.glob("child-*.ips")
        child.write_text(child.read_text().replace('"parentPid" : 100', '"parentPid" : 500'))
        # A name is text, not a pattern, and one name can start another.
        self.crash("a.b", "mygtimeout")
        self.crash("axb", "mygtimeout", ago=2 * day)
        self.crash("two", "mygtimeout")
        # Twice: a second run the same night says the same.
        for _ in range(2):
            self.check("app crash report(s)", "run")
            findings, notes, attention = self.parts()
            self.assertIn("- app crash report(s) in the last day, and on an earlier night this week: "
                          "two nights(1) \n", findings)
            self.assertEqual(findings.count("app crash report(s)"), 1)
            line, = [l for l in notes.splitlines() if "app crash" in l]
            self.assertEqual(sorted(line.partition(": ")[2].replace(") ", ")\n").split("\n")[:-1]),
                             ["a.b(1)", "bounded(1)", "gtimeout(1)", "long ago(1)", "one night(2)", "two(1)"])
            self.assertIn("on one night only", line)
            self.assertIn("app crash report(s) in the last day: two nights\n", attention)
            self.assertEqual(attention.count("app crash"), 1)

    def test_a_panic_memory_pressure_and_a_failed_job_need_one_night(self):
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        (self.reports / f"panic-full-{stamp}.panic").write_text("panic")
        agents = self.tmp / "home/Library/LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "example.test.job.plist").write_text("")
        self.stub("launchctl", 'echo "	last exit code = 1"')
        stub = self.tmp / "bin/sysctl"
        stub.write_text(stub.read_text().replace("level*) echo 1", "level*) echo 2"))
        self.check("kernel panic", "run", SYSTEM_TOOLS_LABEL_PREFIX="example.test")
        findings, _, attention = self.parts()
        for head in ("kernel panic report(s)", "memory pressure level 2",
                     "launchd: example.test.job last exited 1"):
            with self.subTest(head=head):
                self.assertIn(f"- {head}", findings)
                self.assertIn(head, attention)

    def faulthandler_crash(self, name, *below, sender=200, code=6):
        """A report whose faulthandler raised signal `code` again, with the
        frames `below` its signal handler; a None frame has no symbol."""
        self.crash(name, name, by=sender)
        path, = self.reports.glob(f"{name}-*.ips")
        head, _, body = path.read_text().partition("\n")
        report = json.loads(body)
        report["termination"]["code"] = code
        frames = ["__pthread_kill", "pthread_kill", "raise",
                  "faulthandler_fatal_error", "_sigtramp", *below]
        report["faultingThread"] = 1
        report["threads"] = [{"frames": []}, {"frames": [
            {"imageIndex": 0, **({"symbol": f} if f else {})} for f in frames]}]
        path.write_text(f"{head}\n{json.dumps(report)}\n")
        return path

    def test_an_abort_faulthandler_raised_again_is_left_out(self):
        """The report names Python as the sender, not the timeout (sd:15568)."""
        self.faulthandler_crash("bounded", "nanosleep", "time_sleep")
        # Python aborted itself, or the report does not tell.
        self.faulthandler_crash("osabort", "pthread_kill", "abort", "os_abort")
        self.faulthandler_crash("oskill", "os_kill_impl")
        self.faulthandler_crash("nosymbol", None, "time_sleep")
        self.faulthandler_crash("noframe")
        self.faulthandler_crash("segfault", "PyObject_Vectorcall", code=11)
        self.faulthandler_crash("othersender", "nanosleep", sender=100)
        cut = self.faulthandler_crash("cutshort", "nanosleep")
        cut.write_text(cut.read_text()[:-20])
        heads = self.check("app crash report(s)")
        self.assertEqual(len(heads), 1, heads)
        self.assertEqual(sorted(heads[0].partition(": ")[2].split()),
                         ["cutshort(1)", "noframe(1)", "nosymbol(1)", "osabort(1)",
                          "oskill(1)", "othersender(1)", "segfault(1)"])

    def test_swap_that_nothing_reads_back_is_no_finding(self):
        self.swap("11055.00M", free=89, swapins=(673716, 673716))
        self.assertEqual(self.check("swap"), [])

    def test_swap_that_hurts_or_cannot_be_judged_is_a_finding(self):
        for why, free, swapins in (
                ("40% of memory free", 40, (7, 7)),
                ("51 pages read back in 0 s", 89, (7, 58)),
                ("free memory unreadable", None, (7, 7)),
                ("swapins unreadable", 89, None)):
            with self.subTest(why=why):
                (self.tmp / "sampled").unlink(missing_ok=True)
                self.swap("11055.00M", free, swapins)
                self.assertEqual(self.check("swap"), [f"swap in use: 11055MB, {why}"])

    def test_a_swap_check_that_fails_is_a_finding(self):
        self.swap("11055.00M", free=89, swapins=(7, 7))
        self.assertEqual(self.check("swap", HEALTH_CHECK_SWAP_WAIT="soon"),
                         ["swap check did not run"])

    def test_only_the_nightly_run_moves_the_launchd_baseline(self):
        """A hand check took the new agent into the baseline, so the nightly
        run never reported it (sd:16112)."""
        baseline = self.tmp / "state/launchd-baseline"
        self.assertEqual(self.check("launchd persistence baseline"),
                         ["launchd persistence baseline missing: `run` seeds it"])
        self.assertFalse(baseline.exists())
        self.assertEqual(len(self.check("launchd persistence baseline seeded", "run")), 1)
        agents = self.tmp / "home/Library/LaunchAgents"
        agents.mkdir()
        (agents / "net.example.new.plist").write_text("<plist/>\n")
        # The sweep comes after the comparison: a run cut short there has
        # printed no report, so the baseline must not hold the agent yet.
        tool = self.tmp / "tools/local-probe"
        tool.mkdir()
        (tool / "probe.sh").write_text(f'cp "{baseline}" "{self.tmp}/seen"\n')
        for verb, count in (("check", 1), ("check", 1), ("run", 1), ("run", 0)):
            heads = self.check("new launch daemon", verb)
            self.assertEqual(len(heads), count, (verb, heads))
            if count:
                self.assertIn("net.example.new.plist", heads[0])
                self.assertNotIn("net.example.new", (self.tmp / "seen").read_text())

    def faults(self, verb, body, stored="100\n"):
        """The fault lines of a `verb` run on the `stored` counts, and the
        counts it leaves, with `log` running `body`."""
        (self.tmp / "state").mkdir(exist_ok=True)
        baseline = self.tmp / "state/fault-count-filtered"
        baseline.write_text(stored)
        self.stub("log", f': > "{self.tmp}/log-ran"\n{body}')
        return self.check("log fault", verb), baseline.read_text()

    def test_a_hand_check_does_not_read_the_day_of_log(self):
        """The count took over 2 minutes of each hand run (sd:15255)."""
        self.assertEqual(self.faults("check", "echo fault"),
                         (["log faults not counted: only `run` reads the 24 h log"], "100\n"))
        self.assertFalse((self.tmp / "log-ran").exists())

    def night(self, count, stored):
        """A nightly run that counts `count` faults."""
        line = "2026-01-01 00:00:00.000 F  Some App[1a:2b] text"
        return self.faults("run", f"yes '{line}' | head -{count}", stored)

    def test_the_count_leaves_out_what_each_sandboxed_process_logs(self):
        """A night of many builds read as a fault jump (sd:16507)."""
        self.faults("run", f'printf "%s" "$*" > "{self.tmp}/log-ran"')
        asked = (self.tmp / "log-ran").read_text()
        self.assertIn('NOT eventMessage BEGINSWITH "forcing direct access mode on', asked)
        self.assertIn('NOT eventMessage BEGINSWITH "checkinWithServer: Failed bootstrap', asked)

    def test_counts_from_before_the_filter_are_no_baseline(self):
        """They hold the sandbox noise, so they would hide a real jump."""
        (self.tmp / "state").mkdir()
        old = self.tmp / "state/fault-count"
        old.write_text("2026-01-01 900000\n")
        self.assertEqual(self.night(50001, "2026-01-02 100\n")[0],
                         ["log faults jumped: 50001 in 24h (baseline 100); top: Some App(50001)"])
        self.assertFalse(old.exists())

    def test_the_nightly_run_counts_against_the_baseline(self):
        """A file from before sd:16041 holds one count and no date."""
        heads, counts = self.night(50001, "100\n")
        self.assertEqual(heads, ["log faults jumped: 50001 in 24h (baseline 100); "
                                 "top: Some App(50001)"])
        self.assertRegex(counts, r"\A100\n\d{4}-\d\d-\d\d 50001\n\Z")
        # A jump is a note: no one acts on a count (sd:16806).
        findings, notes, attention = self.parts()
        self.assertIn(heads[0], notes)
        self.assertNotIn("log fault", findings + attention)

    def test_a_usual_night_after_a_quiet_one_is_no_jump(self):
        """One quiet day made the next usual one a jump (sd:16041)."""
        for stored in ("2026-01-01 60000\n2026-01-02 90000\n2026-01-03 20000\n",
                       "2026-01-02 60000\n2026-01-03 20000\n"):
            with self.subTest(stored=stored):
                self.assertEqual(self.night(55000, stored)[0], [])

    def test_a_count_above_double_the_median_is_a_jump(self):
        """One loud night does not hide it either."""
        heads, _ = self.night(60001, "2026-01-01 30000\n2026-01-02 900000\n2026-01-03 20000\n")
        self.assertEqual(heads, ["log faults jumped: 60001 in 24h (baseline 30000); "
                                 "top: Some App(60001)"])

    def test_the_last_five_nights_are_kept_beside_today(self):
        nights = [f"2026-01-0{n} {n}00\n" for n in range(1, 7)]
        _, counts = self.night(7, "".join(nights) + "not a count\n")
        self.assertRegex(counts, r"\A" + "".join(nights[1:]) + r"\S+ 7\n\Z")

    def test_a_second_run_on_one_day_replaces_the_first(self):
        """It is compared with the same five nights before, not with itself.
        Without the oldest of these the median is 60000, and no jump."""
        stored = "".join(f"2026-01-0{n} {count}\n" for n, count in
                         enumerate((20000, 20000, 30000, 90000, 90000), 1))
        first, counts = self.night(60001, stored)
        self.assertEqual(first, ["log faults jumped: 60001 in 24h (baseline 30000); "
                                 "top: Some App(60001)"])
        heads, again = self.night(60001, counts)
        self.assertEqual(heads, first)
        self.assertEqual(again, counts)

    def test_a_count_that_does_not_finish_keeps_the_baseline(self):
        """124 is st_bounded's code at its bound; a part of the day is no count."""
        for code in (1, 124):
            with self.subTest(code=code):
                self.assertEqual(self.faults("run", f"echo fault; exit {code}"),
                                 ([f"log fault count did not finish (exit {code})"], "100\n"))

    def test_run_state_in_the_checkout_is_one_finding(self):
        """One finding, and one attention line for each place (sd:16244)."""
        tools = self.tmp / "tools"
        scratch_checkout(tools)
        put(tools, "local-a/state/x.reply", "local-b/b.log", "local-postgres/storage/18/x")
        self.assertEqual(self.check("git-ignored", verb="run"),
                         ["git-ignored files in the checkout's tool folders: local-a/state/, local-b/b.log"])
        self.assertEqual([l.partition("git-ignored ")[2] for l in self.out.splitlines()
                          if l.startswith("SD_REPORT_ATTENTION: ") and "git-ignored" in l],
                         ["file in the checkout's tool folders: local-a/state/",
                          "file in the checkout's tool folders: local-b/b.log"])

    def test_the_sweep_makes_no_finding_of_its_own(self):
        """Asked for help, milvus.sh wrote its sudo shim into the checkout,
        so each run's sweep made the finding the same run reported."""
        tools = self.tmp / "tools"
        scratch_checkout(tools)
        shutil.copytree(SCRIPT.parent.parent / "local-milvus", tools / "local-milvus",
                        ignore=shutil.ignore_patterns(".sudo-shim", "volumes", "*.yaml"))
        self.assertEqual(self.check("git-ignored"), [])

    def test_a_checkout_that_cannot_be_read_is_a_finding(self):
        tools = self.tmp / "tools"
        scratch_checkout(tools)
        (tools / ".git/HEAD").write_text("broken\n")
        self.assertEqual(self.check("checkout state"), ["checkout state check did not run"])

    def test_a_copy_outside_git_is_a_note(self):
        self.assertEqual(self.check("checkout state"),
                         [f"checkout state not checked: {self.tmp / 'tools'} is no git checkout"])
        self.assertNotIn("checkout state", self.out.partition("notes:")[0])
