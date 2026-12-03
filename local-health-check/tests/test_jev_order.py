"""The optional Jev ordering of findings, with the Jev call stubbed.

`health-check.sh check` is run once per contract case, against a
fixture tools root and a stub standing in for `local-jev/jev.sh`
(`HEALTH_CHECK_JEV`). No run touches the network: the stub answers from the
questions file it was handed, and CI would otherwise spend tokens and go red
on someone else's outage.

Every run also gets a stub `PATH` for the machine stages -- `log`, `sysctl`,
`route`, `ping`, `dscacheutil`, `diskutil`, `smartctl`, `hostname`, `date`,
`uptime` -- and a `HOME` in a temp dir. Not for speed alone (`log show --last
24h` takes tens of seconds on a lived-in Mac): a byte-for-byte comparison
between two runs needs the findings to be the same findings, and a real
machine does not promise that. The stages themselves are unchanged; only what
they read is fixed.

Python `unittest` and not sh for the reason CLAUDE.md gives for the sibling
suites: the CI wrapper asserts a unittest summary and refuses skips.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "health-check.sh"
PHRASE = "local-health-check reads these codes"
GATEWAY = "10.11.12.13"
HOSTNAME = "fixturehost"
# Private words the fixture puts where the machine stages read them: launchd
# labels named after personal routines, a crashing app, a faulting process.
# Each one is a string the report may print and the Jev payload must not carry.
NOT_LOADED = "local.system-tools.cron.diary-reminders"
# A second job in the same state: its shareable form is identical to the
# first one's, so Jev cannot tell the two apart.
NOT_LOADED_2 = "local.system-tools.cron.birthday-plans"
CRON_FAILED = "local.system-tools.cron.club-morning-digest"
LAST_EXIT = "local.system-tools.market-watch"
CRASHED_APP = "PrivateDiaryApp"
HOST_APP = "AaaHostOnlyApp"
FAULTING = "SecretProcName"
PRIVATE_WORDS = ("diary-reminders", "birthday-plans", "club-morning-digest", "market-watch",
                 "local.system-tools", CRASHED_APP, FAULTING)
RUN_TIMEOUT = 300

STUB_PY = '''\
import json, os, shutil, sys
log = os.environ["JEV_STUB_LOG"]
mode = os.environ.get("JEV_STUB_MODE", "answer")
verb = sys.argv[1] if len(sys.argv) > 1 else ""
with open(log, "a") as fh:
    fh.write(verb + "\\n")
# Everything handed to jev besides the files it is pointed at: its argv and
# its stdin, for every verb, so a test can read all of what one run sent.
with open(os.path.join(os.environ["JEV_STUB_DIR"], "wire"), "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read(),
                         "run": os.environ.get("JEV_RUN")}) + "\\n")
if verb == "enabled":
    # `jev enabled STAGE` reads the stage variable itself, and the stub has to
    # honour it or a caller that switched its stage off would still be ordered.
    stage = sys.argv[2] if len(sys.argv) > 2 else ""
    if stage and os.environ.get(stage, "").strip().lower() in (
            "0", "off", "false", "no", "disabled"):
        sys.exit(3)
    sys.exit(3 if mode == "disabled" else 0)
if verb != "ask":
    sys.exit(1)
args = sys.argv[2:]
opts = dict(zip(args[0::2], args[1::2]))
out = os.environ["JEV_STUB_DIR"]
shutil.copy(opts["--questions"], os.path.join(out, "questions.json"))
shutil.copy(opts["--state"], os.path.join(out, "state.json"))
questions = json.load(open(opts["--questions"]))
if mode == "fail":
    sys.stderr.write("stub: the endpoint said no\\n")
    sys.exit(1)
ids = sorted(questions, key=lambda k: int(k[1:]))
if mode == "short":
    ids = ids[:-1]
# As many answers as questions, but not the questions' ids: one id nobody
# asked in place of the last one.
if mode == "unknown":
    ids = ids[:-1] + ["f%d" % (len(questions) + 1)]
n = len(questions) + 1
answers = {qid: {"noul": round((i + 1) / n, 3)} for i, qid in enumerate(ids)}
text = json.dumps({"answers": answers}, indent=2, sort_keys=True)
# The same count again, with the first id answered twice and the last never:
# JSON with a repeated key, which only text can carry.
if mode == "dup":
    text = text.replace('"%s":' % ids[-1], '"%s":' % ids[0])
print(text)
'''


def _tool(root, folder, stem, body):
    d = root / folder
    d.mkdir()
    path = d / (stem + ".sh")
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def _stub(d, name, body):
    path = d / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def stamped(**ago):
    """The capture time in a report's file name, `-YYYY-MM-DD-HHMMSS`, that long ago.

    Local wall time of that instant, so a DST change in between moves no
    stamp an hour off (sd:11317)."""
    return datetime.fromtimestamp(time.time() - timedelta(**ago).total_seconds()).strftime("-%Y-%m-%d-%H%M%S")


class JevOrdering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = pathlib.Path(tempfile.mkdtemp(prefix="health-check-jev."))
        cls.home = cls.tmp / "home"
        cls.home.mkdir()

        # The stub jev.sh: a POSIX sh entrypoint, because health-check.sh calls
        # it with `sh`, wrapping the Python that does the answering.
        jevdir = cls.tmp / "jev"
        jevdir.mkdir()
        (jevdir / "stub.py").write_text(STUB_PY)
        cls.jev = jevdir / "jev.sh"
        cls.jev.write_text(
            "#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, jevdir / "stub.py"))
        cls.jev.chmod(0o755)

        # PATH stubs: the machine stages read these and nothing else.
        cls.bin = cls.tmp / "bin"
        cls.bin.mkdir()
        # 60001 faults against a seeded baseline of 1: the fault stage raises
        # its jump finding and names the top process.
        _stub(cls.bin, "log", """\
awk 'BEGIN { for (i = 0; i <= 60000; i++)
  print "2026-01-01 00:00:00.000 F  %s[1a:2b] fault" }'
""" % FAULTING)
        # Silent unless a run hands it a SMART status: then that text is a
        # machine-supplied word inside a finding's shareable form.
        _stub(cls.bin, "diskutil",
              '[ -z "$SMART_STUB" ] || echo "   SMART Status: $SMART_STUB"\n')
        # Silent unless a run hands it a media error count (sd:4664).
        _stub(cls.bin, "smartctl", '[ -z "$MEDIA_STUB" ] || echo "Media and Data Integrity Errors:    $MEDIA_STUB"\n'
                                   '[ -z "$WEAR_STUB" ] || echo "Percentage Used:                    $WEAR_STUB%"\n')
        # Two labels are not loaded; every other one is loaded, holds no pid,
        # and last exited 1.
        _stub(cls.bin, "launchctl", """\
case "$2" in
  *%s|*%s) exit 1 ;;
  *) printf '\\tlast exit code = 1\\n' ;;
esac
""" % (NOT_LOADED, NOT_LOADED_2))
        agents = cls.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        for label in (NOT_LOADED, NOT_LOADED_2, CRON_FAILED, LAST_EXIT):
            (agents / (label + ".plist")).write_text("<plist/>\n")
        # The machine-wide folder is a fixture too: an empty one by default,
        # so a real crash on the host cannot reach a fixture report.
        cls.system_reports = cls.tmp / "system-reports"
        cls.system_reports.mkdir()
        cls.host_reports = cls.tmp / "host-reports"
        cls.host_reports.mkdir()
        (cls.host_reports / (HOST_APP + stamped(hours=1) + ".ips")).write_text("{}\n")
        reports = cls.home / "Library" / "Logs" / "DiagnosticReports"
        reports.mkdir(parents=True)
        (reports / (CRASHED_APP + stamped(hours=1) + ".ips")).write_text("{}\n")
        _stub(cls.bin, "route", 'echo "  gateway: %s"\n' % GATEWAY)
        _stub(cls.bin, "ping", "exit 1\n")
        _stub(cls.bin, "dscacheutil", "exit 0\n")
        _stub(cls.bin, "uptime", 'echo "up 1 day, 0 users, load averages: 1 1 1"\n')
        _stub(cls.bin, "hostname", 'echo "%s"\n' % HOSTNAME)
        # FAKE_DAY stands for the run's date, which the reason must not carry.
        # An offset call (the report age cutoffs) reaches the real date.
        _stub(cls.bin, "date", 'case "$1" in -v*|-d) exec /bin/date "$@" ;; esac\nif [ -n "$FAKE_DAY" ] && [ "$1" = "+%Y-%m-%d" ]; then echo "$FAKE_DAY"; '
                               'else echo "2026-01-01 00:00"; fi\n')
        _stub(cls.bin, "sysctl", """\
case "$2" in
  kern.memorystatus_vm_pressure_level) echo 1 ;;
  hw.ncpu) echo 8 ;;
  vm.loadavg) echo "{ 1.00 ${LOAD_STUB:-1.00} 1.00 }" ;;
  vm.swapusage) echo "total = 0.00M  used = 0.00M  free = 0.00M" ;;
  *) exit 1 ;;
esac
""")

        # Two tools roots: the ordinary one, and one where local-jev itself is
        # the tool that raised the finding.
        cls.root = cls.tmp / "tools"
        cls.root.mkdir()
        cls.broken_line = (
            "FAIL — widget down on %s at %s — see %s/Library/Logs/widget.log"
            % (HOSTNAME, GATEWAY, cls.home))
        cls.broken = _tool(cls.root, "local-declares-broken", "declares-broken", f"""\
case "${{1:-}}" in
  help)
    echo "usage: declares-broken.sh status"
    echo "  status  0 healthy, 3 nothing to check, 1 broken; {PHRASE}"
    exit 0 ;;
  status) echo "{cls.broken_line}"; exit 1 ;;
  *) echo "usage: declares-broken.sh status" >&2; exit 1 ;;
esac
""")
        _tool(cls.root, "local-declares-skip", "declares-skip", f"""\
case "${{1:-}}" in
  help)
    echo "usage: declares-skip.sh status"
    echo "  status  0 healthy, 3 nothing to check, 1 broken; {PHRASE}"
    exit 0 ;;
  status) echo "SKIP — not configured on this machine"; exit 3 ;;
  *) echo "usage: declares-skip.sh status" >&2; exit 1 ;;
esac
""")
        # local-cron-jobs, as the launchd stage and the sweep both ask it: a
        # job's own record says its last run failed, and the sweep's verdict
        # line names the job, the way the real tool's does.
        cron_job = CRON_FAILED[len("local.system-tools.cron."):]
        _tool(cls.root, "local-cron-jobs", "cron-jobs", f"""\
case "${{1:-}}" in
  help)
    echo "usage: cron-jobs.sh status [job]"
    echo "  status  0 healthy, 3 nothing installed, 1 a job failed; {PHRASE}"
    exit 0 ;;
  status)
    case "${{2:-}}" in
      ''|{cron_job}) echo "local-cron-jobs: FAIL — 1 job(s) whose last run failed: {cron_job}"; exit 1 ;;
      *) exit 3 ;;
    esac ;;
  *) echo "usage: cron-jobs.sh status" >&2; exit 1 ;;
esac
""")
        cls.jevroot = cls.tmp / "tools-with-jev"
        cls.jevroot.mkdir()
        _tool(cls.jevroot, "local-jev", "jev", f"""\
case "${{1:-}}" in
  help)
    echo "usage: jev.sh status"
    echo "  status  0 ok, 3 no key here, 1 configured and failing; {PHRASE}"
    exit 0 ;;
  status) echo "FAIL — the endpoint did not answer"; exit 1 ;;
  *) echo "usage: jev.sh status" >&2; exit 1 ;;
esac
""")
        # local-jev declares convention 6 in its own help, so the nightly
        # probes it. A machine with the switch off or no key answers 3, and a
        # 3 is silence: it must not become a finding, and it must not stop the
        # ordering either -- `jev enabled` is what decides that, one line down.
        cls.offroot = cls.tmp / "tools-with-jev-off"
        cls.offroot.mkdir()
        _tool(cls.offroot, "local-jev", "jev", f"""\
case "${{1:-}}" in
  help)
    echo "usage: jev.sh status"
    echo "  status  0 ok, 3 no key here, 1 configured and failing; {PHRASE}"
    exit 0 ;;
  status) echo "SKIP — no key on this machine"; exit 3 ;;
  *) echo "usage: jev.sh status" >&2; exit 1 ;;
esac
""")
        _tool(cls.offroot, "local-declares-broken", "declares-broken", f"""\
case "${{1:-}}" in
  help)
    echo "usage: declares-broken.sh status"
    echo "  status  0 healthy, 3 nothing to check, 1 broken; {PHRASE}"
    exit 0 ;;
  status) echo "{cls.broken_line}"; exit 1 ;;
  *) echo "usage: declares-broken.sh status" >&2; exit 1 ;;
esac
""")

        cls.runs = {}
        # `JEV_HEALTH_CHECK` switches the stage off and nothing switches it
        # on: unset is on. So the baseline -- today's output, with no Jev in
        # it -- is the run that sets it to 0, and `unset` is the run that
        # proves a machine nobody configured now gets the ordering.
        cls.runs["baseline"] = cls.run_check("baseline", {"JEV_HEALTH_CHECK": "0"})
        cls.runs["system-reports"] = cls.run_check(
            "system-reports", {"JEV_HEALTH_CHECK": "0",
                               "HEALTH_CHECK_SYSTEM_REPORTS": str(cls.host_reports)})
        cls.runs["off"] = cls.run_check(
            "off", {"JEV_HEALTH_CHECK": "0", "JEV_STUB_MODE": "answer"})
        cls.runs["unset"] = cls.run_check("unset", {"JEV_STUB_MODE": "answer"})
        cls.runs["disabled"] = cls.run_check(
            "disabled", {"JEV_STUB_MODE": "disabled"})
        cls.runs["ordered"] = cls.run_check(
            "ordered", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer"})
        cls.runs["failed"] = cls.run_check(
            "failed", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "fail"})
        cls.runs["short"] = cls.run_check(
            "short", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "short"})
        cls.runs["unknown"] = cls.run_check(
            "unknown", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "unknown"})
        cls.runs["dup"] = cls.run_check(
            "dup", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "dup"})
        # A path with a space in it, once under /Users and once under $HOME:
        # the redaction must take the words after the space too (sd:1224).
        cls.runs["spaced-users"] = cls.run_check(
            "spaced-users", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer",
                             "SMART_STUB": "Failing /Users/alice/Secret Project/budget.xlsx"})
        cls.runs["spaced-home"] = cls.run_check(
            "spaced-home", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer",
                            "SMART_STUB": "Failing %s/Hidden Folder/diary.txt" % cls.home})
        cls.runs["jevbroke"] = cls.run_check(
            "jevbroke", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer"},
            root=cls.jevroot)
        cls.runs["jevoff"] = cls.run_check(
            "jevoff", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer"},
            root=cls.offroot)
        # A copy of the script in which one finding forgot its shareable form,
        # which is what the next finding added to it would look like.
        cls.dns_site = ('"check DNS servers in System Settings > Network; '
                        'try dscacheutil -flushcache" =')
        text = SCRIPT.read_text()
        cls.dns_site_count = text.count(cls.dns_site)
        cls.forgetful = cls.tmp / "forgetful" / "health-check.sh"
        cls.forgetful.parent.mkdir()
        # The script reads ../lib/config.sh beside its folder.
        (cls.tmp / "lib").mkdir()
        shutil.copy(HERE.parents[1] / "lib" / "config.sh", cls.tmp / "lib" / "config.sh")
        cls.forgetful.write_text(text.replace(cls.dns_site, cls.dns_site[:-2]))
        cls.runs["unshareable"] = cls.run_check(
            "unshareable", {"JEV_HEALTH_CHECK": "1", "JEV_STUB_MODE": "answer"},
            script=cls.forgetful)

    @classmethod
    def run_check(cls, name, extra, root=None, script=SCRIPT, verb="check",
                  launchd_baseline=""):
        """One `check` (or `verb`), with its own state dir, stub log and payload dir."""
        d = cls.tmp / ("run-" + name)
        d.mkdir()
        (d / "state").mkdir()
        (d / "payload").mkdir()
        # Seeded baselines, so the fault and persistence stages compare and
        # raise their findings instead of seeding on this first run.
        (d / "state" / "fault-count").write_text("1\n")
        (d / "state" / "launchd-baseline").write_text(launchd_baseline)
        env = dict(os.environ)
        env.update({
            "HOME": str(cls.home),
            "PATH": "%s:%s" % (cls.bin, env.get("PATH", "")),
            "HEALTH_CHECK_TOOLS_ROOT": str(root or cls.root),
            "HEALTH_CHECK_STATE": str(d / "state"),
            "HEALTH_CHECK_STATUS_BOUND": "5",
            "HEALTH_CHECK_SYSTEM_REPORTS": str(cls.system_reports),
            "HEALTH_CHECK_JEV": str(cls.jev),
            "JEV_STUB_LOG": str(d / "calls"),
            "JEV_STUB_DIR": str(d / "payload"),
        })
        env.pop("JEV_HEALTH_CHECK", None)
        env.pop("JEV_RUN", None)
        # The fixture labels carry the default prefix.
        env.pop("SYSTEM_TOOLS_LABEL_PREFIX", None)
        env.update(extra)
        proc = subprocess.run(
            ["sh", str(script), verb], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            timeout=RUN_TIMEOUT)
        return {
            "rc": proc.returncode, "out": proc.stdout, "err": proc.stderr,
            "dir": d,
            "calls": (d / "calls").read_text().split() if (d / "calls").exists() else [],
        }

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers -----------------------------------------------------------

    def block(self, run, header):
        lines = run["out"].splitlines()
        if header not in lines:
            return []
        start = lines.index(header) + 1
        out = []
        for line in lines[start:]:
            if line and not line.startswith(" ") and line.endswith(":"):
                break
            if line.strip():
                out.append(line)
        return out

    def headlines(self, run, strip_label=True):
        heads = [l[2:] for l in self.block(run, "findings:") if l.startswith("- ")]
        if strip_label:
            heads = [h.split("  [jev: ")[0] for h in heads]
        return heads

    def payload(self, run, name):
        return (run["dir"] / "payload" / name).read_text()

    def shared_lines(self, run):
        """The line Jev saw for each question, by its 1-based number."""
        state = json.loads(self.payload(run, "state.json"))
        return {int(k[1:]): v for k, v in state["findings"].items()}

    def question_of(self, run):
        """The question each finding became, by the finding's 1-based number.

        The fixtures make exactly one pair of findings share a shareable form:
        the two unloaded jobs. Every other finding is its own question, and
        questions are numbered in the order their first finding appears.
        """
        heads = self.headlines(self.runs["baseline"])
        pair = [i for i, h in enumerate(heads, 1)
                if h.endswith(" has a plist but is not loaded")]
        self.assertEqual(len(pair), 2, heads)
        self.assertEqual(len(self.shared_lines(run)), len(heads) - 1)
        out, q = {}, 0
        for i in range(1, len(heads) + 1):
            if i == pair[1]:
                out[i] = out[pair[0]]
            else:
                q += 1
                out[i] = q
        return out

    def expected_order(self, run):
        question = self.question_of(run)
        # The stub scores question q as q/(n+1); every finding takes its
        # question's score, and ties keep the stages' order.
        return sorted(question, key=lambda i: (-question[i], i))

    # -- cases -------------------------------------------------------------

    def test_the_reason_follows_the_findings_not_the_day(self):
        """sd:4182: the ingest folds a run into the open report with its reason.
        The same findings on two nights give one reason, so one open report;
        a changed finding gives another (sd:3537: a checksum with digits
        erased made worker1 and worker2 one report)."""
        def reason(name, smart, day, jev="0"):
            run = self.run_check(name, {"JEV_HEALTH_CHECK": jev, "JEV_STUB_MODE": "answer",
                                        "SMART_STUB": smart, "FAKE_DAY": day}, verb="run")
            # Only the Jev run tags its findings: the order really moved.
            self.assertEqual("[jev: needs a human tonight" in run["out"], jev == "1", run["out"])
            return [l for l in run["out"].splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        first = reason("day-1", "Failing on worker1", "2026-10-12")
        again = reason("day-2", "Failing on worker1", "2026-10-13")
        other = reason("day-2-other", "Failing on worker2", "2026-10-13")
        # Jev reorders the printed findings and tags each one; the reason
        # names the findings, so it does not move with that order.
        ordered = reason("day-2-ordered", "Failing on worker1", "2026-10-13", jev="1")
        # sd:4664: one line per finding, so a smaller set is a subset the pack folds (pack sd:4658).
        for line in first:
            self.assertRegex(line, r"^SD_REPORT_ATTENTION: health check on \S+: \S")
        self.assertEqual(len(first), len(set(first)))
        self.assertEqual(again, first)
        self.assertNotEqual(other, first)
        self.assertEqual(ordered, first)

    def test_a_moving_measure_keeps_the_reason(self):
        """sd:4182: a load average of 30 one night and 40 the next, or an app
        that crashed once and then twice, is the same finding, so the same
        reason; the report still prints each measure."""
        def run(name, load="1.00", reports=None):
            out = self.run_check(name, {"JEV_HEALTH_CHECK": "0", "LOAD_STUB": load,
                                        "HEALTH_CHECK_SYSTEM_REPORTS": str(reports or self.system_reports)},
                                 verb="run")["out"]
            return out, [l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        more = self.tmp / "more-reports"
        more.mkdir()
        (more / (CRASHED_APP + stamped(hours=2) + ".ips")).write_text("{}\n")
        once, quiet = run("crash-once")
        twice, crashed = run("crash-twice", reports=more)
        thirty, busy = run("load-30", "30.00")
        forty, busier = run("load-40", "40.00")
        self.assertIn(CRASHED_APP + "(1)", once)
        self.assertIn(CRASHED_APP + "(2)", twice)
        self.assertIn("- 5-minute load average 30 on 8 cores", thirty)
        self.assertIn("- 5-minute load average 40 on 8 cores", forty)
        findings = once.split("\nfindings:\n", 1)[1].split("\n\nnotes:\n", 1)[0]
        self.assertEqual(len(quiet), findings.count("\n- ") + findings.startswith("- "), once)
        self.assertEqual(crashed, quiet)
        self.assertEqual(busier, busy)
        # sd:4664: the load finding gone, the rest is a subset of the busier night's lines (pack sd:4658).
        self.assertLess(set(quiet), set(busy))
        self.assertEqual([l for l in busy if l not in quiet],
                         [l for l in busy if "5-minute load average" in l])

    def test_report_age_is_the_capture_time_in_the_name(self):
        """sd:4828: a report touched now but captured 3 days ago is not new; a
        name with no date falls back to its mtime."""
        def run(name, files):
            reports = self.tmp / ("reports-" + name)
            reports.mkdir()
            for f, age in files.items():
                (reports / f).write_text("{}\n")
                if age is not None:
                    os.utime(reports / f, (time.time() - age, time.time() - age))
            out = self.run_check(name, {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                                 verb="run")["out"]
            # The fixture home holds one fresh crash of its own; keep this run's.
            return "\n".join(l for l in out.splitlines() if "kernel panic" in l or re.search(r"\b(Old|New|undated)", l))
        old = run("capture-old", {"Old-App" + stamped(days=3) + ".ips": None,
                                  "Kernel" + stamped(days=8)[:11] + ".panic": None})
        self.assertEqual(old, "")
        new = run("capture-new", {"New-App" + stamped(hours=2) + ".ips": 3 * 86400,
                                  "Kernel" + stamped(days=2)[:11] + ".panic": 30 * 86400})
        self.assertIn("New-App(1)", new)
        self.assertIn("kernel panic", new)
        # No date in the name: the file's mtime decides.
        self.assertEqual(run("undated-old", {"undated.ips": 3 * 86400}), "")
        self.assertIn("undated.ips(1)", run("undated-new", {"undated.ips": 60}))

    def test_each_crashing_app_and_panic_is_its_own_line(self):
        """sd:4664: one line per crashing app and per panic report, so a night
        with one of them gone is a subset the pack folds (pack sd:4658)."""
        def run(name, files=(), env=None):
            reports = self.tmp / ("reports-" + name)
            reports.mkdir()
            for f in files:
                (reports / f).write_text("{}\n")
            out = self.run_check(name, {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports),
                                        **(env or {})}, verb="run")["out"]
            return [l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        both = run("two-apps", ("Other-App" + stamped(hours=1) + ".ips", "Kernel" + stamped(days=1)[:11] + ".panic",
                             "Kernel" + stamped(days=2)[:11] + ".panic"))
        one = run("one-app", ("Kernel" + stamped(days=1)[:11] + ".panic",))
        self.assertLess(set(one), set(both))
        self.assertEqual(len([l for l in both if "kernel panic" in l]), 2, both)

    def test_crashes_count_once_per_process_and_jetsam_is_no_crash(self):
        """sd:5064: a JetsamEvent report is memory pressure, not a crash; an
        ExcUserFault_ report names the same process as its crash report; and a
        name with a space kept only its first word in the headline."""
        reports = self.tmp / "reports-dedupe"
        reports.mkdir()
        for f in ("JetsamEvent" + stamped(hours=1), "Example Helper" + stamped(hours=1),
                  "Example Helper" + stamped(hours=2), "ExcUserFault_Example Helper" + stamped(hours=3)):
            (reports / (f + ".ips")).write_text("{}\n")
        out = self.run_check("dedupe", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        self.assertNotIn("Jetsam", out)
        self.assertNotIn("ExcUserFault", out)
        self.assertIn("Example Helper(3) ", out)
        self.assertEqual([l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ") and "Example" in l],
                         [l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")
                          and l.endswith(": app crash report(s) in the last day: Example Helper")])
        self.assertEqual(len([l for l in out.splitlines() if l.endswith("last day: Example Helper")]), 1, out)

    def test_only_crash_bug_types_count_as_crashes(self):
        """sd:5323: an .ips header names its bug_type; a usage-analytics batch
        (58) is no crash, a crash (309, and 109 legacy) is, and a header with no
        readable bug_type still counts, as before."""
        reports = self.tmp / "reports-bug-type"
        reports.mkdir()
        for app, header in (("Analytics-Batch", '{"bug_type":"58","timestamp":"2026-10-19"}'),
                            ("Hang-Report", '{"app_name":"Hang-Report","bug_type":"288"}'),
                            ("New-Crash", '{"app_name":"New-Crash","bug_type":"309","os_version":"macOS"}'),
                            ("Legacy-Crash", '{"bug_type" : 109}'),
                            ("No-Header", "not json")):
            (reports / (app + stamped(hours=1) + ".ips")).write_text(header + "\n{}\n")
        out = self.run_check("bug-type", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        self.assertNotIn("Analytics-Batch", out)
        self.assertNotIn("Hang-Report", out)
        for app in ("New-Crash", "Legacy-Crash", "No-Header"):
            self.assertIn(app + "(1) ", out)

    def test_simulated_user_fault_is_no_crash(self):
        """sd:6647: an ExcUserFault_ report carries bug_type 309 but marks its
        header "is_simulated":1; the process ran on, so it is no crash. A real
        309 report of a faulted process still counts under its name."""
        reports = self.tmp / "reports-simulated"
        reports.mkdir()
        for name, header in (("ExcUserFault_Sim-App", '{"bug_type":"309","is_simulated":1,"app_name":"Sim-App"}'),
                             ("ExcUserFault_Spaced-App", '{"bug_type":"309", "is_simulated" : 1}'),
                             ("ExcUserFault_Real-App", '{"bug_type":"309","is_simulated":0}'),
                             ("Real-Crash", '{"app_name":"Real-Crash","bug_type":"309"}')):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(header + "\n{}\n")
        out = self.run_check("simulated", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        self.assertNotIn("Sim-App", out)
        self.assertNotIn("Spaced-App", out)
        self.assertIn("Real-App(1) ", out)
        self.assertIn("Real-Crash(1) ", out)

    def test_a_macos_system_daemon_crash_is_no_app_crash(self):
        """sd:10016: a daemon under /System/, /usr/libexec/ or a cryptex
        (redacted to /Volumes/VOLUME/*/) is Apple's to fix and buries a real
        crash. /bin/bash and an app still count."""
        reports = self.tmp / "reports-system-daemon"
        reports.mkdir()
        head = '{"bug_type":"309","is_first_party":1}\n'
        for name, path in (("Cryptex-Daemon", r"\/Volumes\/VOLUME\/*\/X.framework\/Support\/Cryptex-Daemon"),
                           ("System-Daemon", r"\/System\/Library\/PrivateFrameworks\/X\/System-Daemon"),
                           ("Libexec-Daemon", "/usr/libexec/Libexec-Daemon"),
                           ("bash", r"\/bin\/bash"),
                           ("Some-App", r"\/Applications\/Some-App.app\/Contents\/MacOS\/Some-App"),
                           ("Finder", r"\/System\/Library\/CoreServices\/Finder.app\/Contents\/MacOS\/Finder"),
                           ("my-cli", r"\/Volumes\/VOLUME\/*\/bin\/my-cli")):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(
                head + '{\n  "procPath" : "' + path + '",\n  "parentProc" : "launchd"\n}\n')
        out = self.run_check("system-daemon", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        for name in ("Cryptex-Daemon", "System-Daemon", "Libexec-Daemon"):
            self.assertNotIn(name, out)
        self.assertIn("bash(1) ", out)
        self.assertIn("Some-App(1) ", out)
        self.assertIn("Finder(1) ", out, "an app under /System/ still counts (lane review)")
        self.assertIn("my-cli(1) ", out, "a tool on a redacted volume still counts (lane review)")

    def test_a_timeout_re_raising_its_childs_signal_is_no_crash(self):
        """sd:10335: GNU timeout raises its child's death signal on itself,
        so a crashed child left a second report from gtimeout. Its own
        signal (byPid is its pid), with a child report naming it as
        parentPid, is that echo; the child still counts. A timeout with no
        child report, one another process signalled, or a crash of one
        still counts (review: the echo filter hid the only report)."""
        reports = self.tmp / "reports-timeout"
        reports.mkdir()
        head = '{"app_name":"gtimeout","bug_type":"309"}\n'
        def body(path, pid, by_pid, by_proc, parent="1"):
            return (head + '{\n  "pid" : ' + pid + ',\n  "procPath" : "' + path + '",\n'
                    '  "parentPid" : ' + parent + ',\n'
                    '  "termination" : {"flags":0,"code":5,"namespace":"SIGNAL",'
                    '"indicator":"Trace\\/BPT trap: 5","byProc":"' + by_proc
                    + '","byPid":' + by_pid + '}\n}\n')
        for name, text in (
                ("gtimeout", body(r"\/opt\/homebrew\/*\/gtimeout", "41577", "41577", "gtimeout")),
                ("timeout", body(r"\/usr\/local\/*\/timeout", "512", "512", "timeout")),
                ("example-child", body(r"\/Users\/USER\/*\/example-child", "41579", "41580",
                                       "exc handler", parent="41577")),
                ("other-child", body(r"\/Users\/USER\/*\/other-child", "513", "514",
                                     "exc handler", parent="512")),
                ("Lone-Timeout", body(r"\/opt\/homebrew\/*\/gtimeout", "900", "900", "gtimeout")),
                ("Pid-Prefix", body(r"\/opt\/homebrew\/*\/gtimeout", "4157", "4157", "gtimeout")),
                ("Killed-Timeout", body(r"\/opt\/homebrew\/*\/gtimeout", "700", "701", "kill")),
                ("Self-Raiser", body(r"\/opt\/homebrew\/*\/gtimeout-like", "800", "800",
                                     "gtimeout-like"))):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(text)
        # A child report days old names a reused pid: no echo of today's crash.
        (reports / ("old-child" + stamped(days=3) + ".ips")).write_text(
            body(r"\/Users\/USER\/*\/old-child", "901", "902", "exc handler", parent="900"))
        out = self.run_check("timeout", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        crashes = [l for l in out.splitlines() if l.startswith("- app crash report(s)")]
        self.assertEqual(len(crashes), 1, out)
        self.assertNotIn("gtimeout(", crashes[0])
        self.assertNotIn(" timeout(", crashes[0])
        for name in ("example-child", "other-child", "Lone-Timeout", "Pid-Prefix",
                     "Killed-Timeout", "Self-Raiser"):
            self.assertIn(name + "(1) ", crashes[0])

    def test_a_timeout_counts_when_its_childs_report_is_no_finding(self):
        """sd:10335 review round 3: the timeout's echo is dropped only
        beside a child report that is itself a crash finding. A child
        report the check leaves out (simulated, a system daemon, no crash
        bug_type, a JetsamEvent), sends to the cargo note, or that is a
        timeout's own, carries no finding, so the timeout's counts."""
        reports = self.tmp / "reports-timeout-child"
        reports.mkdir()
        dispatch = "local.system-tools.cron.build-dispatch"
        def write(name, pid, parent, path, head='{"bug_type":"309"}', by=None):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(
                head + '\n{\n  "pid" : ' + str(pid) + ',\n  "procPath" : "' + path + '",\n'
                '  "parentPid" : ' + str(parent) + ',\n  "coalitionName" : "' + dispatch + '",\n'
                '  "termination" : {"code":5,"byProc":"x","byPid":' + str(by or pid) + '}\n}\n')
        gtimeout, child = r"\/opt\/homebrew\/*\/gtimeout", r"\/Users\/USER\/*\/child"
        for n, (label, kwargs) in enumerate((
                ("Sim", {"head": '{"bug_type":"309","is_simulated":1}'}),
                ("Daemon", {"path": r"\/usr\/libexec\/child"}),
                ("Analytics", {"head": '{"bug_type":"58"}'}),
                ("Jetsam", {"name": "JetsamEvent-x"}),
                ("Cargo", {"name": "crate-64ac2bb2c9a0c249"}),
                ("Nested", {"path": gtimeout, "by": 1}),
                ("Real", {}))):
            pid = 1000 + 10 * n
            write(label + "-Timeout", pid, 1, gtimeout)
            write(kwargs.pop("name", label + "-Child"), pid + 1, pid,
                  kwargs.pop("path", child), by=kwargs.pop("by", pid + 2), **kwargs)
        out = self.run_check("timeout-child", {"JEV_HEALTH_CHECK": "0",
                                               "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)}, verb="run")["out"]
        crashes = [l for l in out.splitlines() if l.startswith("- app crash report(s)")]
        self.assertEqual(len(crashes), 1, out)
        for label in ("Sim", "Daemon", "Analytics", "Jetsam", "Cargo", "Nested"):
            self.assertIn(label + "-Timeout(1) ", crashes[0])
        self.assertNotIn("Real-Timeout", crashes[0])
        self.assertIn("Real-Child(1) ", crashes[0])

    def test_codex_sandbox_library_block_is_a_note_not_a_finding(self):
        """sd:6729: a codex child that dyld aborts at launch because the codex
        sandbox blocked its library is that defect, not an app crash. It is
        an upstream codex defect, so it is a counted note, no finding
        (operator 2026-12-03, sd:12006). The same abort under another
        parent, or another dyld reason, still counts as a crash."""
        reports = self.tmp / "reports-codex-sandbox"
        reports.mkdir()
        head = '{"app_name":"bash","bug_type":"309"}\n'
        blocked = ('"termination" : {"namespace":"DYLD","reasons":["Library not loaded: '
                   "/opt/homebrew/*/libreadline.8.dylib\",\"Reason: tried: '/opt/homebrew/*/"
                   "libreadline.8.dylib' (blocked by sandbox)\"]}")
        for name, body in (("bash", '{\n  "parentProc" : "codex",\n  ' + blocked + "\n}\n"),
                           ("Sbx-Other", '{\n  "parentProc" : "claude",\n  ' + blocked + "\n}\n"),
                           ("node", '{\n  "parentProc" : "codex",\n  "termination" : {"namespace":"DYLD",'
                                    '"reasons":["(no such file)"]}\n}\n')):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(head + body)
        out = self.run_check("codex-sandbox", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        crashes = [l for l in out.splitlines() if l.startswith("- app crash report(s)")]
        self.assertNotIn("bash(1) ", crashes[0])
        findings, notes = out.split("notes:", 1)
        self.assertNotIn("codex sandbox", findings, out)
        self.assertIn("- codex sandbox blocked a child's library load in the last day: bash(1)", notes)
        self.assertIn("Sbx-Other(1) ", out)
        self.assertIn("node(1) ", out)

    def test_a_test_binary_aborting_under_cargo_is_no_app_crash(self):
        """sd:8767: a test binary that aborts under cargo-nextest or cargo is
        a failed test, which the test run reports; it is a note, no finding.
        Another parent still counts."""
        reports = self.tmp / "reports-cargo"
        reports.mkdir()
        head = '{"app_name":"example_tests","bug_type":"309"}\n'
        for name, parent in (("example_tests-1a2b", "cargo-nextest"),
                             ("example_tests-1a2b", "cargo-nextest"),
                             ("example_bin", "cargo"),
                             ("Cargo-Other", "zsh")):
            (reports / (name + stamped(hours=1 + len(list(reports.iterdir()))) + ".ips")).write_text(
                head + '{\n  "parentProc" : "' + parent + '",\n  "procName" : "x"\n}\n')
        out = self.run_check("cargo", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        crashes = [l for l in out.splitlines() if l.startswith("- app crash report(s)")]
        self.assertEqual(len(crashes), 1, out)
        self.assertIn("Cargo-Other(1) ", crashes[0])
        self.assertNotIn("example_", crashes[0])
        note = "- test binary abort(s) under cargo in the last day: 3"
        self.assertIn(note, out.split("notes:")[-1], out)

    def test_a_test_binary_aborting_under_build_dispatch_is_no_app_crash(self):
        """sd:9088: a cargo test binary (<crate>-<16 hex>) outlives its
        parent, so parentProc reads 'Exited process'; under the
        build-dispatch cron job's coalition it is still a test abort. The
        same name in another coalition, or another name under build-dispatch,
        still counts."""
        reports = self.tmp / "reports-dispatch"
        reports.mkdir()
        head = '{"app_name":"cleanup","bug_type":"309"}\n'
        dispatch = "local.system-tools.cron.build-dispatch"
        for name, coalition in (("cleanup-64ac2bb2c9a0c249", dispatch),
                                ("Other-Hex-0123456789abcdef", "com.example.terminal"),
                                ("Dispatch-App", dispatch)):
            (reports / (name + stamped(hours=1) + ".ips")).write_text(
                head + '{\n  "parentProc" : "Exited process",\n  "coalitionName" : "'
                + coalition + '"\n}\n')
        out = self.run_check("dispatch", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        crashes = [l for l in out.splitlines() if l.startswith("- app crash report(s)")]
        self.assertEqual(len(crashes), 1, out)
        self.assertNotIn("cleanup-", crashes[0])
        self.assertIn("Other-Hex-0123456789abcdef(1) ", crashes[0])
        self.assertIn("Dispatch-App(1) ", crashes[0])
        note = "- test binary abort(s) under cargo in the last day: 1"
        self.assertIn(note, out.split("notes:")[-1], out)

    def test_crashes_of_one_process_with_different_pids_count_as_one_app(self):
        """sd:5253: a process named with its pid (`.claude-mem-<pid>.tmp`) is one app, not one per pid."""
        reports = self.tmp / "reports-pids"
        reports.mkdir()
        for f in (".claude-mem-1234.tmp" + stamped(hours=1), ".claude-mem-56789.tmp" + stamped(hours=2),
                  ".claude-mem-7.tmp" + stamped(hours=3), "Example Helper" + stamped(hours=1)):
            (reports / (f + ".ips")).write_text("{}\n")
        out = self.run_check("pids", {"JEV_HEALTH_CHECK": "0", "HEALTH_CHECK_SYSTEM_REPORTS": str(reports)},
                             verb="run")["out"]
        self.assertIn(".claude-mem.tmp(3) ", out)
        self.assertIn("Example Helper(1) ", out)
        self.assertEqual(len([l for l in out.splitlines() if l.endswith("last day: .claude-mem.tmp")]), 1, out)

    def test_ssd_wear_re_raises_in_5_percent_steps(self):
        """REGRESSION (sd:4682). Wear only grows; one key for 85% and over hid
        it growing after an acknowledgement. Each 5% step from 85 is a new
        line; growth inside a step is the same line."""
        def wear(percent):
            out = self.run_check("wear-" + percent, {"JEV_HEALTH_CHECK": "0", "WEAR_STUB": percent}, verb="run")["out"]
            return [l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ") and "SSD wear" in l]
        at86, at88, at91 = wear("86"), wear("88"), wear("91")
        self.assertEqual(len(at86), 1, at86)
        self.assertEqual(at88, at86)
        self.assertNotEqual(at91, at86)
        self.assertRegex(at91[0], r": SSD wear at 90% of rated life or more$")
        self.assertRegex(wear("117")[0], r": SSD wear at 100% of rated life or more$")
        self.assertEqual(wear("84"), [])
        # A leading zero is decimal, not octal (codex round 1).
        self.assertEqual(wear("085"), wear("85"))
        self.assertRegex(wear("0100")[0], r": SSD wear at 100% of rated life or more$")

    def test_a_growing_media_error_count_is_a_new_line(self):
        """REGRESSION (sd:4664 review). Media errors only grow, and growth means
        the disk is dying: 500 errors is a new finding after 3, so it cannot
        fold into a report someone acknowledged at 3."""
        def media(name, count):
            out = self.run_check(name, {"JEV_HEALTH_CHECK": "0", "MEDIA_STUB": count}, verb="run")["out"]
            return [l for l in out.splitlines() if l.startswith("SD_REPORT_ATTENTION: ") and "media" in l]
        three, five = media("media-3", "3"), media("media-500", "500")
        self.assertEqual(len(three), 1, three)
        self.assertRegex(five[0], r": SSD media/data integrity errors: 500$")
        self.assertNotEqual(three, five)

    def test_the_fixtures_produce_something_to_order(self):
        heads = self.headlines(self.runs["baseline"])
        self.assertIn("local-declares-broken: " + self.broken_line, heads)
        self.assertTrue(any(GATEWAY in h for h in heads), heads)
        self.assertGreaterEqual(len(heads), 2, heads)
        self.assertEqual(self.runs["baseline"]["rc"], 0, self.runs["baseline"]["err"])

    def test_the_stage_switched_off_is_byte_for_byte_todays_output(self):
        self.assertEqual(self.runs["off"]["out"], self.runs["baseline"]["out"])
        self.assertEqual(self.runs["off"]["rc"], self.runs["baseline"]["rc"])
        # Nothing was asked, not even whether Jev is enabled. `jev enabled`
        # reads the variable itself, so this is what switched off costs: one
        # local process, no network, and no ordering.
        self.assertEqual(self.runs["off"]["calls"], ["enabled"])

    def test_the_stage_unset_orders_like_the_stage_switched_on(self):
        # The flip: an integration nobody opted into runs. Every one of these
        # was opt-in at first, and a per-caller switch that defaults to off
        # makes each one added after it silently never run.
        self.assertEqual(self.runs["unset"]["calls"], ["enabled", "ask"])
        self.assertEqual(self.headlines(self.runs["unset"]),
                         self.headlines(self.runs["ordered"]))

    def test_jev_disabled_is_byte_for_byte_todays_output(self):
        self.assertEqual(self.runs["disabled"]["out"], self.runs["baseline"]["out"])
        self.assertEqual(self.runs["disabled"]["rc"], self.runs["baseline"]["rc"])
        # It asked the free question and stopped there.
        self.assertEqual(self.runs["disabled"]["calls"], ["enabled"])

    def test_an_answer_reorders_and_labels(self):
        run = self.runs["ordered"]
        self.assertEqual(run["calls"], ["enabled", "ask"])
        # The stub scores finding i as i/(n+1), so the last finding is the
        # loudest. Findings that sent Jev the same line form one group that
        # carries its highest score and keeps the stages' order inside it.
        self.assertEqual(self.headlines(run),
                         [self.headlines(self.runs["baseline"])[i - 1]
                          for i in self.expected_order(run)])
        labelled = [l for l in self.block(run, "findings:")
                    if l.startswith("- ") and "  [jev: needs a human tonight " in l]
        self.assertEqual(len(labelled), len(self.headlines(run)))
        self.assertIn('- jev ordered %d finding(s) by "needs a human tonight" (one request)'
                      % len(self.headlines(run)), self.block(run, "notes:"))

    def test_findings_jev_cannot_tell_apart_share_one_rank(self):
        run = self.runs["ordered"]
        base = self.headlines(self.runs["baseline"])
        pair = [h for h in base if h.endswith(" has a plist but is not loaded")]
        self.assertEqual(len(pair), 2, base)
        # Asked once, not twice: one judgment for identical evidence, so a
        # larger group cannot draw a higher answer than a lone finding.
        lines = list(self.shared_lines(run).values())
        self.assertEqual(len(lines), len(set(lines)), lines)
        self.assertEqual(len(lines), len(base) - 1, lines)
        labelled = [l[2:] for l in self.block(run, "findings:") if l.startswith("- ")]
        got = [l for l in labelled if l.split("  [jev: ")[0] in pair]
        # One number for both, and the stages' order between them.
        self.assertEqual([l.split("  [jev: ")[0] for l in got], pair)
        self.assertEqual(len({l.split("  [jev: ")[1] for l in got}), 1, got)

    def test_one_request_carries_every_finding(self):
        questions = json.loads(self.payload(self.runs["ordered"], "questions.json"))
        self.assertEqual(sorted(questions),
                         sorted("f%d" % q for q in self.shared_lines(self.runs["ordered"])))
        self.assertEqual(set(self.question_of(self.runs["ordered"]).values()),
                         set(self.shared_lines(self.runs["ordered"])))
        self.assertTrue(all(q["type"] == "noul" for q in questions.values()), questions)
        # One `ask`, not one call per finding.
        self.assertEqual(self.runs["ordered"]["calls"].count("ask"), 1)

    def test_the_fixtures_print_the_private_words_in_the_report(self):
        # The report keeps every name: it stays on this machine. Without this
        # the privacy test below could pass on a fixture that raised nothing.
        out = self.runs["baseline"]["out"]
        for word in PRIVATE_WORDS:
            self.assertIn(word, out)
        heads = self.headlines(self.runs["baseline"])
        for start in ("launchd: %s has a plist but is not loaded" % NOT_LOADED,
                      "launchd: %s has a plist but is not loaded" % NOT_LOADED_2,
                      "launchd: %s reports a failed run" % CRON_FAILED,
                      "launchd: %s last exited 1" % LAST_EXIT,
                      "app crash report(s) in the last day: " + CRASHED_APP,
                      "log faults jumped: ",
                      "new launch daemon(s)/agent(s) since last run: ",
                      "local-cron-jobs: FAIL"):
            self.assertTrue(any(h.startswith(start) for h in heads), (start, heads))

    def test_the_machine_wide_crash_folder_is_the_one_named(self):
        # The baseline reads only the fixture home and an empty machine-wide
        # folder; a crash on the host running the suite stays out of it.
        crash = [h for h in self.headlines(self.runs["baseline"])
                 if h.startswith("app crash report(s) in the last day: ")]
        self.assertEqual(crash, ["app crash report(s) in the last day: %s(1) " % CRASHED_APP])
        out = self.runs["system-reports"]["out"]
        self.assertIn(HOST_APP + "(1)", out)
        self.assertIn(CRASHED_APP + "(1)", out)

    def sent(self, run):
        """Everything one run handed to jev: argv, stdin and both files."""
        d = run["dir"] / "payload"
        return {name: (d / name).read_text()
                for name in ("wire", "state.json", "questions.json")
                if (d / name).exists()}

    def test_nothing_private_leaves_the_machine(self):
        sent = self.sent(self.runs["ordered"])
        self.assertEqual(sorted(sent), ["questions.json", "state.json", "wire"])
        for name, text in sent.items():
            for word in PRIVATE_WORDS + (
                    str(self.home), "/Users/", "/Library/", GATEWAY, HOSTNAME,
                    ".ts.net", "widget down"):
                self.assertNotIn(word, text, name)
        state = json.loads(sent["state.json"])
        findings = sorted(state["findings"].values())
        # Each finding is still recognisable by its kind: the stage's own
        # words, a placeholder for the name, and the numbers.
        for line in ("launchd: <cron job> has a plist but is not loaded",
                     "launchd: <cron job> reports a failed run that nothing has superseded",
                     "launchd: <agent> last exited 1",
                     "log faults jumped: 60001 in 24h (baseline 1)",
                     "local-cron-jobs: status reports broken (exit 1)",
                     "local-declares-broken: status reports broken (exit 1)",
                     "default gateway not answering ping"):
            self.assertIn(line, findings)
        # The crash and persistence stages also read /Library, which is the
        # real machine's, so only their shape is fixed: counts, never names.
        for shape in (r"^app crash report\(s\) in the last day: "
                      r"[1-9][0-9]* report\(s\) from [1-9][0-9]* app\(s\)$",
                      r"^new launch daemon\(s\)/agent\(s\) since last run: [1-9][0-9]*$"):
            self.assertEqual(len([f for f in findings if re.match(shape, f)]), 1,
                             (shape, findings))
        # Fix lines never leave: they are nothing but absolute paths.
        self.assertNotIn("by hand", " ".join(findings))

    def test_the_ask_names_the_findings_by_hash_and_the_run_is_one_id(self):
        """`--subject` hashes the shareable forms; both calls share `JEV_RUN` (sd:2953).

        The suite stubs `date`, so the run id's clock part is the stub's; its
        prefix and that one id reaches both calls are what this pins.
        """
        calls = [json.loads(line) for line in
                 self.sent(self.runs["ordered"])["wire"].splitlines()]
        self.assertEqual([c["argv"][0] for c in calls], ["enabled", "ask"])
        argv = calls[1]["argv"]
        self.assertRegex(argv[argv.index("--subject") + 1], r"^health-check:[0-9a-f]{16}$")
        runs = {c["run"] for c in calls}
        self.assertEqual(len(runs), 1, runs)
        self.assertTrue(runs.pop().startswith("health-check-"))

    def test_a_finding_without_a_shareable_form_stops_the_ordering(self):
        self.assertEqual(self.dns_site_count, 1, "the DNS finding site moved")
        run = self.runs["unshareable"]
        # Fails closed: the free gate ran, the control arm was recorded (which
        # sends nothing), and nothing was asked.
        self.assertEqual(run["calls"], ["enabled", "record"])
        self.assertEqual(sorted(self.sent(run)), ["wire"])
        self.assertEqual(self.block(run, "findings:"),
                         self.block(self.runs["baseline"], "findings:"))
        self.assertIn("- jev ordering skipped: 1 finding(s) have no shareable form",
                      self.block(run, "notes:"))

    def test_nothing_at_all_leaves_with_the_stage_off(self):
        for case in ("baseline", "off", "disabled"):
            wire = self.sent(self.runs[case])
            self.assertEqual(sorted(wire), ["wire"], case)
            calls = [json.loads(l) for l in wire["wire"].splitlines()]
            self.assertEqual([c["argv"][0] for c in calls], ["enabled"], case)
            self.assertEqual([c["stdin"] for c in calls], [""], case)

    def test_a_failed_ask_leaves_the_findings_and_the_exit_code_intact(self):
        run = self.runs["failed"]
        self.assertEqual(run["rc"], self.runs["baseline"]["rc"])
        self.assertEqual(self.block(run, "findings:"),
                         self.block(self.runs["baseline"], "findings:"))
        notes = self.block(run, "notes:")
        self.assertTrue(any(n.startswith("- jev ordering skipped: ask failed")
                            for n in notes), notes)

    def test_a_short_answer_set_orders_nothing(self):
        run = self.runs["short"]
        self.assertEqual(self.block(run, "findings:"),
                         self.block(self.runs["baseline"], "findings:"))
        notes = self.block(run, "notes:")
        self.assertTrue(any("usable answer(s) for" in n for n in notes), notes)

    def test_answers_under_ids_nobody_asked_order_nothing(self):
        # The count matches and the ids do not: an unknown id in place of a
        # real one, or one id answered twice. Either leaves a finding with no
        # answer of its own, so the stages' order stands (sd:1224).
        for case in ("unknown", "dup"):
            with self.subTest(case=case):
                run = self.runs[case]
                self.assertEqual(run["calls"], ["enabled", "ask", "record"])
                self.assertEqual(self.block(run, "findings:"),
                                 self.block(self.runs["baseline"], "findings:"))
                notes = self.block(run, "notes:")
                self.assertTrue(any(n.startswith("- jev ordering skipped: ")
                                    and "answer" in n for n in notes), notes)

    def test_a_path_with_a_space_leaves_no_word_behind(self):
        for case, words in (("spaced-users", ("Secret", "Project", "budget")),
                            ("spaced-home", ("Hidden", "Folder", "diary"))):
            with self.subTest(case=case):
                run = self.runs[case]
                # The report prints the path whole: it stays on this machine.
                self.assertIn("disk0 SMART status: Failing ", run["out"])
                self.assertIn(words[1], run["out"])
                sent = self.sent(run)
                self.assertIn("disk0 SMART status: Failing <path>",
                              json.loads(sent["state.json"])["findings"].values())
                for name, text in sent.items():
                    for word in words:
                        self.assertNotIn(word, text, name)

    def test_the_set_of_findings_is_identical_with_and_without_jev(self):
        # The whole point: ordering and a label, never a filter.
        for case in ("off", "disabled", "ordered", "failed", "short",
                     "unknown", "dup"):
            self.assertEqual(sorted(self.headlines(self.runs[case])),
                             sorted(self.headlines(self.runs["baseline"])),
                             case)

    def test_jevs_own_finding_stops_the_triage(self):
        run = self.runs["jevbroke"]
        heads = self.headlines(run)
        self.assertTrue(any(h.startswith("local-jev: ") for h in heads), heads)
        # The sweep asked local-jev's status, which is a request of its own.
        # Nothing asks the broken judge to rank its own failure.
        self.assertEqual(run["calls"], ["enabled"])
        self.assertIn("- jev ordering skipped: local-jev raised the finding it "
                      "would be asked about", self.block(run, "notes:"))

    def test_a_switched_off_jev_stays_silent_and_stops_nothing(self):
        # The sweep reads a 3 as silence, and this stage did not change that:
        # local-jev raises no finding, so the ordering is free to run.
        run = self.runs["jevoff"]
        self.assertNotIn("local-jev", run["out"])
        self.assertEqual(run["calls"], ["enabled", "ask"])
        heads = self.headlines(run)
        self.assertTrue(any(h.startswith("local-declares-broken: ") for h in heads), heads)
        labelled = [l for l in self.block(run, "findings:")
                    if l.startswith("- ") and "  [jev: needs a human tonight " in l]
        self.assertEqual(len(labelled), len(heads))

    def test_no_marker_word_moved(self):
        # A stage that stops printing its marker word makes the drift check
        # lie, so the ordering must not touch the words a stage printed.
        for case in ("ordered", "failed", "short"):
            for head in self.headlines(self.runs[case]):
                self.assertIn(head, self.runs["baseline"]["out"], case)

    def test_the_launchd_baseline_holds_across_locales(self):
        # launchd runs the nightly under the C locale and the operator runs
        # it by hand under UTF-8; the two sort "Zeta" and "alpha" apart, so
        # an unchanged folder read as new agents (sd:8115).
        home = self.tmp / "home-locale"
        agents = home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        for label in ("Zeta", "alpha", "_b", "a-c"):
            (agents / (label + ".plist")).write_text("<plist/>\n")
        listing = []
        for d in ("/Library/LaunchDaemons", "/Library/LaunchAgents", str(agents)):
            if os.path.isdir(d):
                listing += [os.path.join(d, n) for n in os.listdir(d)]
        baseline = "".join(p + "\n" for p in sorted(listing, key=os.fsencode))
        run = self.run_check(
            "locale", {"JEV_HEALTH_CHECK": "0", "HOME": str(home),
                       "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"},
            launchd_baseline=baseline)
        new = [h for h in self.headlines(run) if h.startswith("new launch")]
        self.assertEqual([], new)


if __name__ == "__main__":
    unittest.main()
