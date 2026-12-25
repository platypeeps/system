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

    def test_a_process_that_crashed_once_is_a_note(self):
        """One report of a process is nothing to act on, and each night's
        other one-off changed the report's reason, so it opened anew
        (sd:15853). A process that crashed again within the day is the
        finding; the others go to the notes, which the job log keeps."""
        self.crash("once", "mygtimeout")
        self.crash("twice", "mygtimeout")
        self.crash("twice", "mygtimeout", ago=120)
        self.check("app crash report(s)", "run")
        findings, _, rest = self.out.partition("\nnotes:\n")
        notes, _, attention = rest.partition("SD_REPORT_ATTENTION: ")
        self.assertIn("- app crash report(s) in the last day: twice(2) \n", findings)
        self.assertNotIn("once", findings)
        self.assertIn("- app crash report(s) in the last day, one of a process: once(1) \n", notes)
        self.assertIn("app crash report(s) in the last day: twice\n", attention)
        self.assertNotIn("once", attention)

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

    def faults(self, verb, body):
        """The fault lines of a `verb` run on a baseline of 100, and the
        baseline it leaves, with `log` running `body`."""
        (self.tmp / "state").mkdir(exist_ok=True)
        baseline = self.tmp / "state/fault-count"
        baseline.write_text("100\n")
        self.stub("log", f': > "{self.tmp}/log-ran"\n{body}')
        return self.check("log fault", verb), baseline.read_text()

    def test_a_hand_check_does_not_read_the_day_of_log(self):
        """The count took over 2 minutes of each hand run (sd:15255)."""
        self.assertEqual(self.faults("check", "echo fault"),
                         (["log faults not counted: only `run` reads the 24 h log"], "100\n"))
        self.assertFalse((self.tmp / "log-ran").exists())

    def test_the_nightly_run_counts_against_the_baseline(self):
        line = "2026-01-01 00:00:00.000 F  Some App[1a:2b] text"
        heads, baseline = self.faults("run", f"yes '{line}' | head -50001")
        self.assertEqual(heads, ["log faults jumped: 50001 in 24h (baseline 100); "
                                 "top: Some App(50001)"])
        self.assertEqual(baseline, "50001\n")

    def test_a_count_that_does_not_finish_keeps_the_baseline(self):
        """124 is st_bounded's code at its bound; a part of the day is no count."""
        for code in (1, 124):
            with self.subTest(code=code):
                self.assertEqual(self.faults("run", f"echo fault; exit {code}"),
                                 ([f"log fault count did not finish (exit {code})"], "100\n"))
