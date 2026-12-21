"""Crash reports and swap that are, and are not, findings (sd:15205).

Each case is one `health-check.sh check` run on a fixture HOME, with
`sysctl`, `memory_pressure` and `vm_stat` stubbed first on PATH.
"""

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

    def crash(self, name, sender, pid=200, by=100):
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        (self.reports / f"{name}-{stamp}.ips").write_text(
            REPORT % {"name": name, "sender": sender, "pid": pid, "by": by})

    def check(self, about, **extra):
        """The `check` run's findings whose headline starts with `about`."""
        env = dict(os.environ, HOME=str(self.tmp / "home"),
                   PATH=f"{self.tmp / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                   HEALTH_CHECK_SYSTEM_REPORTS=str(self.tmp / "none"),
                   HEALTH_CHECK_TOOLS_ROOT=str(self.tmp / "tools"),
                   HEALTH_CHECK_STATE=str(self.tmp / "state"), **extra)
        proc = subprocess.Popen(["sh", str(SCRIPT), "check"], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env,
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=RUN_TIMEOUT)
        finally:
            kill_group(proc.pid)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertIn("status sweep:", out)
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


if __name__ == "__main__":
    unittest.main()
