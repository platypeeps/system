"""The night triage job against a fake `sd` (`sd db fence` too), `claude` and `hostname` (sd:8143).

The fake `sd` keeps its items in a JSON file and logs every call; nothing
reaches the real model, launchd or the workflow database. The machine is
`node1`; `node2` is another machine of the fleet.
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FOLDER = Path(__file__).resolve().parents[1]


def day(offset):
    """A date `offset` days from today, local time, as the job reads it."""
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()

FAKE_SD = r'''#!PYTHON
import datetime, json, os, sys
path = os.environ["FAKE_SD_STATE"]

def stamp():
    """A note's time, as the pack writes it."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

state = json.load(open(path))
args = sys.argv[1:]
if args == ["db", "fence"]:
    print("fence: holder: node1"); sys.exit(0)
state["log"].append(args)
items = state["items"]
# FAKE_SD_DOWN names a verb ("task note") that fails as an outage does.
if " ".join(args).startswith(os.environ.get("FAKE_SD_DOWN") or "\0"):
    json.dump(state, open(path, "w")); print("database unavailable", file=sys.stderr); sys.exit(1)

def save():
    json.dump(state, open(path, "w"))

def show(key):
    item = items[key]
    return {"item": {"id": int(key), "status": item["status"], "parked_at": item.get("parked_at")},
            "notes": item["notes"],
            "revision": str(item["revision"])}

def flag(name):
    return args[args.index(name) + 1] if name in args else None

# Each verb takes only the flags the pinned pack's parser does: an unknown
# one exits 2, as argparse does (sd:8143 review: `sd today --all`).
FLAGS = {"reports list": {"--json"}, "today": {"--json", "--only"}, "task show": {"--json"},
         "task status": {"--json", "--if-revision", "--reason"}, "task note": {"--json", "--if-revision"},
         "reports acknowledge": {"--json", "--if-revision",
                                 # pack sd:11276 renames the note kind and its flag
                                 "--resolve-actions" if os.environ.get("FAKE_SD_RENAMED")
                                 else "--resolve-followups"},
         "task edit": {"--json", "--if-revision", "--park", "--unpark", "--reason"}}
verb = "today" if args[:1] == ["today"] else " ".join(args[:2])
if verb not in FLAGS or any(a.startswith("--") and a not in FLAGS[verb] for a in args):
    save(); print("fake sd: unrecognized arguments: " + " ".join(args), file=sys.stderr); sys.exit(2)

if args[:2] == ["reports", "list"]:
    print(json.dumps([{"id": int(k), "kind": "report", "status": v["status"], "title": v["title"],
                       "parked_at": v.get("parked_at"),
                       "fields": json.dumps({"report": {"host": v["host"], "job": "job-" + k},
                                             **({"repeats": {"count": v["runs"]}} if "runs" in v else {})})}
                      for k, v in items.items()]))
elif args[:1] == ["today"]:
    print("Attention (1)\n\nOperations, this machine (1)\n#1  job-1  a finding on node1\n\nDecisions (0)")
elif args[:2] == ["task", "show"]:
    print(json.dumps(show(args[2])))
elif args[:2] == ["task", "status"]:
    # As the pack: a report takes no status through task controls.
    save(); print(f"sd: report item {args[2]} cannot move to {args[3]} through task controls", file=sys.stderr)
    sys.exit(1)
elif args[:2] == ["task", "note"]:
    item = items[args[2]]
    claiming = "claims it" in args[3]
    # FAKE_SD_RACE: another writer adds followup 78 just before this write.
    race = os.environ.get("FAKE_SD_RACE")
    if race == "note" and not claiming and not state.get("raced"):
        state["raced"] = True
        item["notes"].append({"id": 78, "kind": "followup", "session": "cron", "body": "failed again",
                              "resolved_at": None})
        item["revision"] += 1
    if flag("--if-revision") not in (None, str(item["revision"])):
        save(); print("refused: the item changed", file=sys.stderr); sys.exit(1)
    item["notes"].append({"id": 900 + len(item["notes"]), "kind": "comment", "session": "login",
                          "body": args[3], "resolved_at": None, "timestamp": stamp()})
    item["revision"] += 1
    save()
    # FAKE_SD_LOSE: the claim note commits, then its answer is lost.
    if os.environ.get("FAKE_SD_LOSE") and claiming:
        print("connection reset", file=sys.stderr); sys.exit(1)
    # FAKE_SD_CRASH: the claim note commits, then the process that wrote it dies.
    if os.environ.get("FAKE_SD_CRASH") and claiming:
        import signal; os.kill(os.getppid(), signal.SIGKILL); sys.exit(1)
    if "--json" in args:
        print(json.dumps(show(args[2])))
elif args[:2] == ["task", "edit"]:
    item = items[args[2]]
    if os.environ.get("FAKE_SD_RACE") == "park" and "--park" in args and not state.get("raced"):
        state["raced"] = True
        item["notes"].append({"id": 78, "kind": "followup", "session": "cron", "body": "failed again",
                              "resolved_at": None})
        item["revision"] += 1
    if flag("--if-revision") not in (None, str(item["revision"])):
        save(); print("refused: the item changed", file=sys.stderr); sys.exit(1)
    item["parked_at"] = None if "--unpark" in args else "2026-11-17T15:40:00+00:00"
    # As the pack's edit_item: an audit note names who parked it, and a
    # park's `--reason` after a colon (pack sd:9520).
    reason = f": {flag('--reason')}" if flag("--reason") else ""
    item["notes"].append({"id": 900 + len(item["notes"]), "kind": "comment", "session": "login",
                          "body": ("Unparked by login" if "--unpark" in args else "Parked by login" + reason),
                          "resolved_at": None, "timestamp": stamp()})
    item["revision"] += 1
elif args[:2] == ["reports", "acknowledge"]:
    item = items[args[2]]
    if os.environ.get("FAKE_SD_RACE") == "ack" and not state.get("raced"):
        state["raced"] = True
        item["notes"].append({"id": 78, "kind": "followup", "session": "cron", "body": "failed again",
                              "resolved_at": None})
        item["revision"] += 1
    if flag("--if-revision") not in (None, str(item["revision"])):
        save(); print("refused: the item changed", file=sys.stderr); sys.exit(1)
    open_followups = [n for n in item["notes"] if n["kind"] in ("followup", "action") and not n["resolved_at"]]
    if open_followups and not {"--resolve-followups", "--resolve-actions"} & set(args):
        save(); sys.exit(1)
    for note in open_followups:
        note["resolved_at"] = "now"
    item["status"] = "done"; item["revision"] += 1
else:
    save(); print("fake sd: unknown " + " ".join(args), file=sys.stderr); sys.exit(2)
save()
'''

FAKE_CLAUDE = """#!/bin/sh
printf '%s\\n' "$@" > "$CLAUDE_ARGS"
cat > "$CLAUDE_STDIN"
# CLAUDE_TOUCH: a rerun the model starts folds into the report it works on.
[ -z "$CLAUDE_TOUCH" ] || python3 -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)); s["items"][sys.argv[2]]["revision"] += 1; json.dump(s, open(p, "w"))' "$FAKE_SD_STATE" "$CLAUDE_TOUCH"
# CLAUDE_FAIL_AGAIN: the rerun fails, and its report adds followup 77 to alert 1.
[ -z "$CLAUDE_FAIL_AGAIN" ] || python3 -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)); i=s["items"]["1"]; i["revision"] += 1; i["notes"].append({"id": 77, "kind": "followup", "session": "cron", "body": "failed again", "resolved_at": None}); json.dump(s, open(p, "w"))' "$FAKE_SD_STATE"
[ -f "$CLAUDE_REPLY" ] && cat "$CLAUDE_REPLY"
exit "${CLAUDE_RC:-0}"
"""


def report(host, status="planning", followups=(), session="cron", kind="followup"):
    """A report; its followups are the ingest's (session `cron`) unless `session` says otherwise.

    `kind` is the note kind: `action` after pack sd:11276's rename.
    """
    return {"host": host, "status": status, "title": f"a job on {host}: needs attention", "revision": 1,
            "notes": [{"id": n, "kind": kind, "session": session, "body": f"followup {n}",
                       "resolved_at": None} for n in followups]}


def pinned_pack():
    pack = Path(os.environ.get("SD_ACCEPTANCE_PACK") or FOLDER.parent / ".ci" / "pack")
    if not (pack / "bin/sd").exists():
        raise AssertionError(f"no pinned pack at {pack}: run make test SUITE=night-triage, which fetches "
                             "it into .ci/pack, or set SD_ACCEPTANCE_PACK")
    return pack


class NightTriage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # A copy of the folder, so the job's state/ is the test's own.
        self.folder = self.tmp / "system/local-night-triage"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("state", "tests", "__pycache__"))
        shutil.copytree(FOLDER.parent / "lib", self.tmp / "system/lib")
        self.pack = self.tmp / "pack/bin"
        self.pack.mkdir(parents=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.tool(self.pack / "sd", FAKE_SD.replace("PYTHON", sys.executable))
        self.tool(self.bin / "claude", FAKE_CLAUDE)
        self.tool(self.bin / "hostname", "#!/bin/sh\necho Node1\n")
        self.state = self.tmp / "sd.json"
        # CLAUDE_BIN set to the fake: an inherited one is the real model.
        # HOME is the case's own too: with TMPDIR under the operator's HOME
        # the job takes this copy for a live checkout (st_run_state).
        self.env = dict(os.environ, HOME=str(self.tmp / "home"),
                        PATH=f"{self.bin}:{os.environ['PATH']}", SD_PACK_ROOT=str(self.tmp / "pack"),
                        CLAUDE_BIN=str(self.bin / "claude"),
                        FAKE_SD_STATE=str(self.state), CLAUDE_ARGS=str(self.tmp / "args"),
                        CLAUDE_STDIN=str(self.tmp / "prompt"), CLAUDE_REPLY=str(self.tmp / "reply"),
                        TMPDIR=str(self.tmp))

    def tool(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def given(self, items, reply=None):
        self.state.write_text(json.dumps({"items": items, "log": []}))
        if reply is not None:
            (self.tmp / "reply").write_text("Done.\n" + json.dumps({"alerts": reply}))

    def run_job(self, rc=0, **env):
        return subprocess.run(["sh", str(self.folder / "night-triage.sh"), "run"], capture_output=True, text=True,
                              env=dict(self.env, CLAUDE_RC=str(rc), **env), timeout=60)

    def items(self):
        return json.loads(self.state.read_text())["items"]

    def comments(self, key):
        """The job's verdict notes: claim and release notes left out."""
        return [n["body"] for n in self.items()[key]["notes"] if n["kind"] == "comment"
                and not n["body"].startswith("night-triage on node1 claims it")
                and "claim released" not in n["body"]
                and not re.fullmatch(r"(Parked|Unparked) by \S+(: .*)?", n["body"])]

    def notes(self, key, text):
        return [n["body"] for n in self.items()[key]["notes"] if text in n["body"]]

    def left_claim(self, row="1 800"):
        """An alert a crashed run claimed: its claim note is this job's latest note."""
        alert = report("node1")
        alert["revision"] = 5
        alert["notes"] = [{"id": 800, "kind": "comment", "session": "login", "resolved_at": None,
                           "body": "night-triage on node1 claims it: an unattended triage run"}]
        (self.folder / "state").mkdir()
        (self.folder / "state/claims").write_text(row + "\n")
        return alert

    def test_a_fixed_alert_with_evidence_is_acknowledged(self):
        self.given({"1": report("node1", followups=[41])}, [
            {"id": 1, "outcome": "fixed", "summary": "a stale lock; cleared and reran",
             "evidence": ["cron-jobs.sh run job-1: exit 0"], "followups": {"41": "the rerun passed: exit 0"}}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.items()["1"]
        self.assertEqual(item["status"], "done")
        self.assertEqual(len(self.comments("1")), 1)
        self.assertIn("Evidence: cron-jobs.sh run job-1: exit 0", self.comments("1")[0])
        self.assertIn("Followup #41: the rerun passed", self.comments("1")[0])
        self.assertIsNotNone(item["notes"][0]["resolved_at"])
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_checkout_under_home_keeps_its_state_under_home(self):
        """sd:16222: the claims file an earlier run left in the checkout
        moves and is still released; nothing but .gitkeep stays there."""
        alert = self.left_claim()
        (self.folder / "state/.gitkeep").touch()
        (self.folder / "state/2026-01-01.reply").write_text("an older reply")
        self.given({"1": alert}, [])
        state = self.tmp / ".local/state/system/night-triage"
        result = self.run_job(HOME=str(self.tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.notes("1", "claim released")), 1)
        self.assertEqual([p.name for p in (self.folder / "state").iterdir()], [".gitkeep"])
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["2026-01-01.reply", f"{day(0)}.reply"])
        # A run that ends with a note unwritten keeps its claims there too.
        (state / "claims").write_text("1 800\n")
        self.assertNotEqual(self.run_job(HOME=str(self.tmp), FAKE_SD_DOWN="task").returncode, 0)
        self.assertEqual((state / "claims").read_text(), "1 800\n")
        self.assertEqual([p.name for p in (self.folder / "state").iterdir()], [".gitkeep"])

    def test_a_case_under_the_operators_home_writes_nothing_there(self):
        """sd:16222 review: with TMPDIR under HOME the copy looked like the
        operator's checkout, and a case wrote the real day's reply."""
        home = self.tmp / "operator"
        (home / "tmp").mkdir(parents=True)
        with mock.patch.dict(os.environ, HOME=str(home)), mock.patch.object(tempfile, "tempdir", str(home / "tmp")):
            result = NightTriage("test_a_fixed_alert_with_evidence_is_acknowledged").run()
        self.assertEqual((result.testsRun, result.errors), (1, []))
        self.assertEqual([p.name for p in home.iterdir()], ["tmp"])
        self.assertTrue(result.wasSuccessful(), result.failures)

    def test_a_state_move_that_is_refused_stops_the_run_before_any_claim(self):
        self.given({"1": self.left_claim()}, [])
        (self.tmp / ".local/state/system").mkdir(parents=True)
        (self.tmp / ".local/state/system/night-triage").write_text("a file where the folder goes")
        result = self.run_job(HOME=str(self.tmp))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the new path is no plain folder", result.stderr)
        self.assertEqual(json.loads(self.state.read_text())["log"], [])
        self.assertEqual((self.folder / "state/claims").read_text(), "1 800\n")

    def test_an_action_note_after_the_pack_rename_is_judged_and_resolved(self):
        # Pack sd:11276 renames the note kind followup to action, and
        # --resolve-followups to --resolve-actions, with no alias.
        for kind, renamed in (("followup", ""), ("action", "1")):
            with self.subTest(kind=kind):
                self.given({"1": report("node1", followups=[41, 42], kind=kind)}, [
                    {"id": 1, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"],
                     "followups": {"41": "the rerun passed"}}])
                result = self.run_job(FAKE_SD_RENAMED=renamed)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.items()["1"]["status"], "planning")
                self.assertIn("open followups without evidence: #42", self.comments("1")[0])
                self.given({"1": report("node1", followups=[41], kind=kind)}, [
                    {"id": 1, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"],
                     "followups": {"41": "the rerun passed"}}])
                result = self.run_job(FAKE_SD_RENAMED=renamed)
                self.assertEqual(result.returncode, 0, result.stderr)
                item = self.items()["1"]
                self.assertEqual(item["status"], "done")
                self.assertIsNotNone(item["notes"][0]["resolved_at"])

    def test_a_fixed_alert_with_no_open_note_passes_no_resolve_flag(self):
        # Neither flag parses on both packs, so a call with none needs none.
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"]}])
        result = self.run_job(FAKE_SD_RENAMED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"]["status"], "done")

    def test_a_fix_without_evidence_for_each_followup_stays_open(self):
        self.given({"1": report("node1", followups=[41, 42])}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"], "followups": {"41": "ok"}}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertIn("open followups without evidence: #42", self.comments("1")[0])
        self.assertNotIn(["reports", "acknowledge", "1", "--resolve-followups"],
                         json.loads(self.state.read_text())["log"])

    def test_a_needs_operator_alert_stays_open_with_one_note(self):
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "operator", "summary": "a login expired",
             "action": "run `gh auth login` on node1", "why": "the login is interactive"}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertEqual(self.comments("1"), [
            "night-triage on node1: needs the operator: run `gh auth login` on node1\n"
            "No tool can: the login is interactive"])

    def test_a_filed_bug_stays_open_and_cites_the_item(self):
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "filed", "summary": "the parser drops a field", "item": "sd:77"}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertIn("filed as sd:77", self.comments("1")[0])

    def test_a_hub_session_handoff_is_filed_as_a_followup_not_an_operator_note(self):
        # sd:8969: 23 of 41 operator handoffs asked for a delete, restart or
        # rerun a hub session later did; the prompt routes those to a
        # followup item and the existing `filed` path settles it.
        prompt = (FOLDER / "prompt.md").read_text()
        self.assertIn("--kind followup --ref hub:<host>-<slug>", prompt)
        self.assertIn("restart the machine, a decision, a login, money", prompt)
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "filed", "summary": "delete the landed branch b1", "item": "sd:9"}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertEqual(self.comments("1"),
                         ["night-triage on node1: filed as sd:9: delete the landed branch b1"])

    def test_the_prompt_forbids_a_long_rerun_and_a_sleep(self):
        # sd:16054: a run reran two long nightly jobs and slept on them;
        # its bound ended it before it answered, so no claim was settled.
        prompt = (FOLDER / "prompt.md").read_text()
        self.assertIn("Never rerun `runner-maintenance-nightly`, `machine-setup-update-nightly`, `repo-sync-nightly` "
                      "or `health-check-nightly`", prompt)
        # Only a rerun goes to the hub: a login or a decision stays the
        # operator's, and a rerun before it would fail again.
        self.assertIn("When only the rerun is left, hand it to a hub session as above and answer `filed`; "
                      "a cause that needs the person (a login, a decision) is still `operator`.", prompt)
        self.assertIn("rerun a long nightly job or one outside its window", prompt)
        self.assertIn("Never `sleep`, and never wait for a job that is still running", prompt)

    def test_another_machines_alert_is_untouched(self):
        self.given({"1": report("node1"), "2": report("node2")}, [
            {"id": 1, "outcome": "filed", "summary": "s", "item": "sd:77"},
            {"id": 2, "outcome": "fixed", "summary": "s", "evidence": ["e"]}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["2"], report("node2"))
        self.assertNotIn('"id": 2', (self.tmp / "prompt").read_text())

    def test_a_claimed_alert_is_skipped(self):
        self.given({"1": report("node1", status="in_progress")}, [
            {"id": 1, "outcome": "fixed", "summary": "s", "evidence": ["e"]}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.items()["1"], report("node1", status="in_progress"))
        self.assertIn("sd:1 is claimed; skipped", result.stderr)

    def parked(self, on, runs=1, recorded=1):
        """An alert an earlier run parked to wait on job-1 on `on`, with the
        job's run count `recorded` then and `runs` now."""
        alert = dict(report("node1"), parked_at="2026-11-16T10:00:00+00:00", runs=runs)
        alert["notes"] = [{"id": 700, "kind": "comment", "session": "login", "resolved_at": None,
                           "timestamp": "2026-11-16T10:00:00+00:00",
                           "body": f"night-triage on node1: waits until {on} on job-1: a weekly fix; "
                                   f"parked until then (runs: {recorded})."},
                          {"id": 701, "kind": "comment", "session": "login", "resolved_at": None,
                           "timestamp": "2026-11-16T10:00:01+00:00",
                           "body": f"Parked by login: night-triage on node1: waits until {on} on job-1: "
                                   f"parked (runs: {recorded})."}]
        return alert

    def test_a_hand_park_after_an_unpark_is_never_woken(self):
        # sd:9272: the job's wait note was still its latest, so the wake
        # unparked a park the operator made by hand.
        alert = self.parked(day(-1))
        alert["notes"] += [{"id": 703, "kind": "comment", "session": "login", "resolved_at": None,
                            "body": "Unparked by login"},
                           {"id": 704, "kind": "comment", "session": "login", "resolved_at": None,
                            "body": "Parked by login"}]
        self.given({"1": json.loads(json.dumps(alert))}, [])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"], alert)
        self.assertIn("sd:1 is parked; skipped", result.stderr)

    def test_a_park_another_session_claimed_stays_parked(self):
        # sd:9272: the unpark ran before the claim check, so a skipped
        # alert was left unparked.
        alert = self.parked(day(-1))
        alert["notes"].append({"id": 702, "kind": "comment", "session": "abc", "resolved_at": None,
                               "body": "claimed: triaging"})
        self.given({"1": json.loads(json.dumps(alert))}, [])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"], alert)
        self.assertIn("sd:1 is claimed; skipped", result.stderr)

    def test_a_report_with_null_repeats_has_one_run(self):
        # sd:9272: `"repeats": null` raised AttributeError.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        self.assertEqual(night_triage.runs_of({"fields": json.dumps({"repeats": None})}), 1)
        self.assertEqual(night_triage.runs_of({"fields": {"repeats": None}}), 1)

    def test_a_claim_a_crashed_session_left_goes_stale(self):
        # sd:9272: a session's "claimed: triaging" note is never cleared,
        # so one that crashed kept the alert from triage forever.
        now = datetime.datetime.now(datetime.timezone.utc)
        for hours, taken in ((48, True), (1, False)):
            with self.subTest(hours=hours):
                alert = report("node1")
                alert["notes"].append({"id": 50, "kind": "comment", "session": "abc", "resolved_at": None,
                                       "body": "claimed: triaging", "timestamp":
                                       (now - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")})
                self.given({"1": alert}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(bool(self.notes("1", "filed as sd:7")), taken, result.stderr)

    def test_an_inherited_claude_bin_never_runs(self):
        # sd:9272: the tests passed CLAUDE_BIN through, which may name the
        # real model.
        marker = self.tmp / "real-model-ran"
        real = self.tmp / "real-claude"
        self.tool(real, f"#!/bin/sh\ntouch {marker}\n")
        with mock.patch.dict(os.environ, CLAUDE_BIN=str(real)):
            self.setUp()
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job()
        self.assertFalse(marker.exists())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_date_in_the_summary_never_becomes_the_wake_date(self):
        # sd:9243 review: a greedy parse took `on 2026-02-30:` from the
        # summary, and every later scan died on the impossible date.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import night_triage
        on = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
        note, then = night_triage.verdict(
            {"runs": 1, "job": "job-1"}, {"outcome": "waiting", "on": on, "run": "job-1",
                          "summary": "the vendor says on 2026-02-30: maybe"}, "node1")
        self.assertEqual(then, night_triage.PARK)
        self.assertIsNone(night_triage.wake({"fields": "{}"}, [{"body": note}], "node1"))

    def test_a_wait_never_parks_an_alert_with_a_persons_followup(self):
        # sd:9243 lane review: a park hid an operator's open followup.
        alert = report("node1", followups=[41], session="login")
        self.given({"1": alert}, [
            {"id": 1, "outcome": "waiting", "summary": "later", "run": "job-1", "on": day(3)}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.items()["1"].get("parked_at"))
        self.assertIn("not parked: followups a person wrote", self.comments("1")[0])

    def test_a_wait_naming_another_job_does_not_park(self):
        # sd:9243 lane review: any run name and date parked the alert.
        sys.path.insert(0, str(FOLDER))
        import night_triage
        note, then = night_triage.verdict(
            {"runs": 1, "job": "job-1"},
            {"outcome": "waiting", "on": day(3), "run": "other-job", "summary": "s"}, "node1")
        self.assertFalse(then)
        self.assertIn("not this alert's job job-1", note)

    def test_a_wait_on_a_report_with_no_job_does_not_park(self):
        # sd:9243 lane review: with no job to compare, any run parked it.
        sys.path.insert(0, str(FOLDER))
        import night_triage
        note, then = night_triage.verdict(
            {"runs": 1}, {"outcome": "waiting", "on": day(3), "run": "job-1", "summary": "s"}, "node1")
        self.assertFalse(then)
        self.assertIn("the report names no job", note)

    def test_a_parked_alert_is_skipped(self):
        # sd:9243: an alert parked by hand, or waiting on a date to come with
        # no new failure, is left alone.
        alerts = {"1": dict(report("node1"), parked_at="2026-11-16T10:00:00+00:00"),
                  "2": self.parked(day(3))}
        self.given(json.loads(json.dumps(alerts)), [])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items(), alerts)
        self.assertIn("sd:1 is parked; skipped", result.stderr)
        self.assertIn("sd:2 is parked; skipped", result.stderr)

    def test_a_wait_whose_date_passed_is_unparked_and_triaged(self):
        # sd:9243 review: the park wakes once the dated run should have run.
        self.given({"1": self.parked(day(-1))}, [
            {"id": 1, "outcome": "filed", "summary": "the weekly run failed too", "item": "sd:77"}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.items()["1"]["parked_at"])
        self.assertIn("filed as sd:77", self.comments("1")[-1])
        self.assertIn("unparked: the wait for job-1 on", self.comments("1")[1])

    def test_a_wait_whose_job_failed_again_is_unparked_and_triaged(self):
        # sd:9243 review: a repeat folds into the parked report and adds no
        # note; the run count it bumps wakes the park before the date.
        self.given({"1": self.parked(day(3), runs=2, recorded=1)}, [
            {"id": 1, "outcome": "operator", "summary": "s", "action": "a", "why": "w"}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.items()["1"]["parked_at"])
        self.assertIn("unparked: the job failed again", self.comments("1")[1])

    def test_an_alert_waiting_on_a_dated_run_is_noted_and_parked(self):
        # sd:9243: nothing can settle it before a scheduled run on a known date.
        on = day(5)
        alert = report("node1", followups=[41])
        alert["runs"] = 3
        self.given({"1": alert}, [
            {"id": 1, "outcome": "waiting", "summary": "the fix lands with the weekly run",
             "run": "job-1", "on": on}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.items()["1"]
        self.assertEqual(item["status"], "planning")
        self.assertIsNotNone(item.get("parked_at"))
        self.assertEqual(self.comments("1"), [
            f"night-triage on node1: waits until {on} on job-1: the fix lands with the weekly run; "
            "parked until then (runs: 3)."])
        # sd:9348: the park note itself carries the job's proof.
        self.assertEqual(item["notes"][-1]["body"],
                         f"Parked by login: night-triage on node1: waits until {on} on job-1: parked (runs: 3).")
        self.assertIn("waiting", (self.tmp / "prompt").read_text())

    def test_a_compact_wait_date_is_written_so_the_wake_reads_it(self):
        # sd:9243 review: fromisoformat takes 20261117; the note must carry
        # YYYY-MM-DD, or the wake never reads it and the park never ends.
        on = day(2)
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "waiting", "summary": "s", "run": "job-1", "on": on.replace("-", "")}])
        self.assertEqual(self.run_job().returncode, 0)
        note = self.comments("1")[0]
        self.assertIn(f"waits until {on} on job-1: s;", note)
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        alert = {"fields": json.dumps({"repeats": {"count": 2}})}
        park = {"kind": "comment", "body": f"Parked by login: {night_triage.park_reason(note, 'node1')}"}
        self.assertEqual(night_triage.wake(alert, [{"body": note}, park], "node1"), "the job failed again")

    def test_a_park_mark_in_a_followup_is_no_park(self):
        # sd:9282 round 1: a followup that quoted "Unparked by login" read
        # as a hand unpark, so the job's own park never woke.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        wait = self.parked(day(2))["notes"]
        alert = {"fields": json.dumps({"repeats": {"count": 2}})}
        for kind, body in (("followup", "Rerun it.\nUnparked by login"), ("comment", "Unparked by login, then retry")):
            with self.subTest(kind=kind):
                notes = wait + [{"kind": kind, "session": "abc", "body": body}]
                self.assertEqual(night_triage.wake(alert, notes, "node1"), "the job failed again")

    def test_a_hand_park_after_a_crash_before_the_job_s_park_stays(self):
        # sd:9348 lane review: the run died after its wait note and its
        # "parking this run." intent note, before its --park; the
        # operator's own park after them read as the job's and woke.
        for legacy in (True, False):
            with self.subTest(intent_note=legacy):
                alert = self.parked(day(-1))
                hand = dict(alert["notes"][1], body="Parked by login")
                intent = {"id": 701, "kind": "comment", "session": "login", "resolved_at": None,
                          "body": "night-triage on node1: parking this run."}
                alert["notes"][1:] = [intent, dict(hand, id=702)] if legacy else [hand]
                self.given({"1": json.loads(json.dumps(alert))}, [])
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.items()["1"], alert)
                self.assertIn("sd:1 is parked; skipped", result.stderr)

    def test_a_park_with_the_job_s_reason_wakes(self):
        # sd:9348: the park note's reason alone proves the job's park; no
        # note of the job's need sit before it.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        wait, park = self.parked(day(-1))["notes"]
        one, two = {"fields": json.dumps({"repeats": {"count": 1}})}, {"fields": json.dumps({"repeats": {"count": 2}})}
        other = {"kind": "comment", "session": "abc", "body": "a note"}
        self.assertIn("the wait for job-1 on", night_triage.wake(one, [park], "node1"))
        self.assertIn("the wait for job-1 on", night_triage.wake(one, [wait, other, park, other], "node1"))
        later = dict(park, body=park["body"].replace(day(-1), day(3)))
        self.assertEqual(night_triage.wake(two, [wait, later], "node1"), "the job failed again")
        self.assertIsNone(night_triage.wake(one, [wait, later], "node1"))

    def test_a_park_with_another_reason_or_none_stays(self):
        # sd:9348: only the latest park line counts, and only with this
        # job's reason for this host.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        wait, park = self.parked(day(-1))["notes"]
        alert = {"fields": json.dumps({"repeats": {"count": 2}})}
        bodies = ("Parked by login", "Parked by login: holding for the vendor",
                  park["body"].replace("on node1:", "on node2:"),
                  park["body"].replace("Parked by login: ", "Parked by login: see "),
                  park["body"].replace("(runs: 1).", "(runs: one)."))
        for body in bodies:
            with self.subTest(body=body):
                self.assertIsNone(night_triage.wake(alert, [wait, dict(park, body=body)], "node1"))
        for after in ("Unparked by login", "Parked by login"):
            with self.subTest(after=after):
                self.assertIsNone(night_triage.wake(alert, [wait, park, dict(park, body=after)], "node1"))
        # The reason quoted in a person's comment is no park note.
        quoted = {"kind": "comment", "session": "abc", "body": park["body"] + "\nso it waits"}
        self.assertIsNone(night_triage.wake(alert, [wait, dict(park, body="Parked by login"), quoted], "node1"))

    def test_a_run_named_claims_sync_wakes_its_own_park(self):
        # sd:9348 review: the job's own park note names its run; one named
        # claims-sync read as another session's claim and held the wake
        # 24 h. A note that mentions a claim later on claims nothing either.
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        for later in (None, "the job failed; no claim here"):
            with self.subTest(later=later):
                alert = self.parked(day(-1))
                for note in alert["notes"]:
                    note["body"] = note["body"].replace("job-1", "claims-sync")
                    note["timestamp"] = now
                if later:
                    alert["notes"].append({"id": 703, "kind": "comment", "session": "abc",
                                           "resolved_at": None, "timestamp": now, "body": later})
                self.given({"1": alert}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("is claimed; skipped", result.stderr)
                self.assertIsNone(self.items()["1"]["parked_at"])
                self.assertTrue(self.notes("1", "filed as sd:7"), result.stderr)

    def test_a_park_line_the_job_cannot_read_is_held_and_says_so(self):
        # sd:9348 (4): a pack whose park text drifted strands the park;
        # the run says so instead of holding it in silence.
        alert = self.parked(day(-1))
        alert["notes"][1]["body"] = "Parked (by login)"
        self.given({"1": json.loads(json.dumps(alert))}, [])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"], alert)
        self.assertIn("sd:1 is parked, but no note reads as the pack's park line; held", result.stderr)

    def test_a_run_that_dies_between_its_wait_note_and_its_park_strands_nothing(self):
        # A crash between the wait note and the park leaves an unparked
        # alert, which the next run triages as any other; a hand park
        # after it stays parked.
        on = day(2)
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "waiting", "summary": "s", "run": "job-1", "on": on}])
        died = self.run_job(FAKE_SD_DOWN="task edit 1 --park")
        self.assertNotEqual(died.returncode, 0)
        item = self.items()["1"]
        self.assertIsNone(item.get("parked_at"))
        self.assertTrue(item["notes"][-1]["body"].startswith(f"night-triage on node1: waits until {on}"))
        self.given({"1": item}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("filed as sd:7" in body for body in self.comments("1")), self.comments("1"))

    def test_a_writer_before_the_park_leaves_the_alert_unparked(self):
        # A followup between the wait note and the park refuses the park:
        # the alert stays in view, and the next run settles it.
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "waiting", "summary": "s", "run": "job-1", "on": day(2)}])
        result = self.run_job(FAKE_SD_RACE="park")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.items()["1"].get("parked_at"))
        self.assertIn("not parked: the report changed after the note above", self.comments("1")[-1])

    def test_a_claim_without_a_timestamp_is_held_and_says_so(self):
        alert = report("node1")
        alert["notes"].append({"id": 50, "kind": "comment", "session": "abc", "resolved_at": None,
                               "body": "claimed: triaging"})
        self.given({"1": alert}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("night-triage: claim note 50 has no readable timestamp; held", result.stderr)
        self.assertIn("sd:1 is claimed; skipped", result.stderr)

    def test_a_wait_without_a_real_near_date_is_not_parked(self):
        # sd:9243 review: a shape-only date check parked a past or impossible
        # date; the wait must fall within the next 8 days.
        for on in ("soon", "2026-99-99", day(-1), day(9)):
            with self.subTest(on=on):
                self.given({"1": report("node1")}, [
                    {"id": 1, "outcome": "waiting", "summary": "later", "run": "job-1", "on": on}])
                self.assertEqual(self.run_job().returncode, 0)
                self.assertIsNone(self.items()["1"].get("parked_at"))
                self.assertIn("not settled", self.comments("1")[0])

    def test_a_failed_model_run_leaves_the_alerts_as_they_were(self):
        self.given({"1": report("node1", followups=[41])}, [])
        result = self.run_job(rc=1)
        self.assertNotEqual(result.returncode, 0)
        item = self.items()["1"]
        self.assertEqual((item["status"], self.comments("1")), ("planning", []))
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_reply_field_of_the_wrong_shape_settles_that_alert_alone(self):
        # The model's reply is outside input: a field of the wrong type is
        # no answer for its alert, and the rest of the batch still settles.
        good = {"id": 2, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"],
                "followups": {"42": "the rerun passed"}}
        cases = {"followups as a list": ({"followups": ["the rerun passed"]}, "open followups without evidence"),
                 "followups as text": ({"followups": "the rerun passed"}, "open followups without evidence"),
                 "evidence as a number": ({"evidence": 7}, "a fix needs a summary and evidence"),
                 "evidence as text": ({"evidence": "exit 0"}, "a fix needs a summary and evidence")}
        for kind in ("followup", "action"):
            for name, (bad, why) in cases.items():
                with self.subTest(kind=kind, case=name):
                    first = {"id": 1, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"],
                             "followups": {"41": "the rerun passed"}, **bad}
                    self.given({"1": report("node1", followups=[41], kind=kind),
                                "2": report("node1", followups=[42], kind=kind)}, [first, good])
                    result = self.run_job(FAKE_SD_RENAMED="1" if kind == "action" else "")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.items()["1"]["status"], "planning")
                    self.assertIn(why, self.comments("1")[0])
                    self.assertEqual(self.items()["2"]["status"], "done")

    def test_an_answer_whose_id_is_not_a_key_is_no_answer(self):
        # A list or object id cannot key the answers, and true equals 1 as
        # a key: each answers nothing.
        for bad in ([1], {"id": 1}, True):
            with self.subTest(id=bad):
                self.given({"1": report("node1"), "2": report("node1")}, [
                    {"id": bad, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"]},
                    {"id": 2, "outcome": "fixed", "summary": "cleared", "evidence": ["exit 0"]}])
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("the run gave no answer", self.comments("1")[0])
                self.assertEqual(self.items()["2"]["status"], "done")

    def test_an_unreadable_reply_leaves_the_alerts_as_they_were(self):
        self.given({"1": report("node1")})
        (self.tmp / "reply").write_text("I could not finish.")
        self.assertNotEqual(self.run_job().returncode, 0)
        self.assertEqual((self.items()["1"]["status"], self.comments("1")), ("planning", []))

    def test_a_rerun_that_touches_the_alert_still_settles_it(self):
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job(CLAUDE_TOUCH="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertIn("filed as sd:7", self.comments("1")[0])
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_followup_added_during_the_run_blocks_the_acknowledge(self):
        self.given({"1": report("node1", followups=[41])}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"],
             "followups": {"41": "the rerun passed"}}])
        result = self.run_job(CLAUDE_FAIL_AGAIN="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.items()["1"]
        self.assertEqual(item["status"], "planning")
        self.assertIsNone(next(n for n in item["notes"] if n["id"] == 77)["resolved_at"])
        self.assertIn("open followups without evidence: #77", self.comments("1")[0])

    def test_a_report_is_claimed_by_a_note_not_a_status(self):
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = json.loads(self.state.read_text())["log"]
        self.assertFalse([c for c in calls if c[:2] == ["task", "status"]], calls)
        self.assertEqual(len(self.notes("1", "night-triage on node1 claims it")), 1)
        self.assertIn('"id": 1', (self.tmp / "prompt").read_text())
        self.assertIn("filed as sd:7", self.comments("1")[0])

    def test_another_sessions_claim_note_is_skipped(self):
        alert = report("node1")
        alert["notes"].append({"id": 50, "kind": "comment", "session": "operator", "resolved_at": None,
                               "body": "a session claims it: debugging the job"})
        self.given({"1": alert}, [])
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.items()["1"], alert)
        self.assertIn("sd:1 is claimed; skipped", result.stderr)

    def test_a_note_that_only_mentions_a_claim_is_no_claim(self):
        import night_triage
        for body in ("Nobody claims it now", "Claimed by no one", "the claim was released",
                     "No one claims it", "none claims it yet", "Noone claims it"):
            with self.subTest(body=body):
                notes = [{"id": 50, "kind": "comment", "session": "operator", "body": body}]
                self.assertFalse(night_triage.held_by_other(notes, "node1"))

    def test_the_claim_forms_are_claims(self):
        import night_triage
        for body in ("claimed: triaging", "night-triage on node2 claims it: a run",
                     "Claimed: investigating", "Night-triage on node2 Claims it: a run",
                     "a session claims it: debugging the job", "The operator claims it",
                     "nobody-else-bot claims it: a run"):
            with self.subTest(body=body):
                notes = [{"id": 50, "kind": "comment", "session": "operator", "body": body}]
                self.assertTrue(night_triage.held_by_other(notes, "node1"))

    def test_every_claim_form_main_honoured_still_holds(self):
        # sd:9578 review: the anchored matcher dropped claims the one before
        # it held. One body per form the old `\s*(?:claimed\b|(?:\S+ ){0,3}
        # claims it\b)` took: claimed with no colon, leading space, a bare
        # `claims it`, and one to three words before it.
        import night_triage
        for body in ("Claimed by me while I debug this", "claimed - looking", "claimed.",
                     "claimed", "  claimed: triaging", "\nThe operator claims it",
                     "claims it: debugging", "operator claims it", "the operator claims it"):
            with self.subTest(body=body):
                notes = [{"id": 50, "kind": "comment", "session": "operator", "body": body}]
                self.assertTrue(night_triage.held_by_other(notes, "node1"))

    def test_a_claim_whose_reason_opens_with_a_negation_still_holds(self):
        # sd:9578 review: only `claimed by <nobody>` denies ownership; a
        # reason after the claim that opens with `none` or `no one` does not.
        import night_triage
        for body in ("Claimed: none of the fixes worked; investigating",
                     "claimed: nobody else touch this", "Claimed - no one answered, so mine",
                     "claimed. Noone paged yet", "Claimed: none"):
            with self.subTest(body=body):
                notes = [{"id": 50, "kind": "comment", "session": "operator", "body": body}]
                self.assertTrue(night_triage.held_by_other(notes, "node1"))

    def test_a_claim_a_crashed_run_left_is_released_by_the_next_run(self):
        self.given({"1": self.left_claim()}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:77"}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(len(self.notes("1", "did not finish; claim released")), 1)
        # Released, then claimed and settled by this run.
        self.assertIn("filed as sd:77", self.comments("1")[0])
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_pending_claim_row_a_crash_left_is_reconciled(self):
        self.given({"1": self.left_claim(row="1 -")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:77"}])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(len(self.notes("1", "did not finish; claim released")), 1)
        self.assertIn("filed as sd:77", self.comments("1")[0])

    def test_a_left_claim_another_session_took_over_is_left_to_it(self):
        alert = self.left_claim()
        alert["notes"].append({"id": 801, "kind": "comment", "session": "operator", "resolved_at": None,
                               "body": "the operator claims it: debugging it"})
        self.given({"1": alert}, [])
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.comments("1"), ["the operator claims it: debugging it"])
        self.assertNotIn('"id": 1', (self.tmp / "prompt").read_text())
        self.assertFalse((self.folder / "state/claims").exists())

    def test_an_sd_outage_at_release_keeps_the_claim_and_fails(self):
        self.given({"1": self.left_claim()}, [])
        result = self.run_job(FAKE_SD_DOWN="task note")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.folder / "state/claims").read_text(), "1 800\n")
        # The next run, with sd back, releases it.
        self.run_job()
        self.assertEqual(len(self.notes("1", "did not finish; claim released")), 1)

    def test_an_sd_outage_while_settling_keeps_the_claim_and_fails(self):
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        # The outage starts after the claim: the model run turns sd's writes off.
        (self.bin / "claude").write_text(FAKE_CLAUDE.replace(
            'exit "${CLAUDE_RC:-0}"', 'touch "$FAKE_SD_STATE.down"; exit "${CLAUDE_RC:-0}"'))
        sd = (self.pack / "sd").read_text().replace(
            'if " ".join(args)', 'if os.path.exists(path + ".down") and args[:2] == ["task", "note"] or " ".join(args)')
        (self.pack / "sd").write_text(sd)
        result = self.run_job()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.comments("1"), [])
        self.assertTrue((self.folder / "state/claims").read_text().startswith("1 9"))

    def test_a_claim_whose_answer_is_lost_is_given_back_in_the_same_run(self):
        self.given({"1": report("node1")}, [])
        result = self.run_job(FAKE_SD_LOSE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.notes("1", "did not reach the run; claim released")), 1)
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_crash_after_the_claim_still_leaves_the_alert_released(self):
        self.given({"1": report("node1")}, [])
        result = self.run_job(FAKE_SD_CRASH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.notes("1", "claim released")), 1)
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_followup_added_before_the_note_is_judged_again(self):
        self.given({"1": report("node1", followups=[41])}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"],
             "followups": {"41": "the rerun passed"}}])
        result = self.run_job(FAKE_SD_RACE="note")
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.items()["1"]
        self.assertEqual(item["status"], "planning")
        self.assertIsNone(next(n for n in item["notes"] if n["id"] == 78)["resolved_at"])
        self.assertEqual(len(self.comments("1")), 1)
        self.assertIn("open followups without evidence: #78", self.comments("1")[0])

    def test_a_followup_added_before_the_acknowledge_is_not_resolved(self):
        self.given({"1": report("node1", followups=[41])}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"],
             "followups": {"41": "the rerun passed"}}])
        result = self.run_job(FAKE_SD_RACE="ack")
        self.assertEqual(result.returncode, 0, result.stderr)
        item = self.items()["1"]
        self.assertEqual(item["status"], "planning")
        self.assertIsNone(next(n for n in item["notes"] if n["id"] == 78)["resolved_at"])
        self.assertIn("not acknowledged: the report changed after the note", self.comments("1")[-1])

    def test_another_writer_during_the_run_leaves_the_alert_to_them(self):
        self.given({"1": report("node1")}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"], "followups": {}}])
        writes = ("import json,sys; p=sys.argv[1]; s=json.load(open(p)); i=s['items']['1']; i['revision'] += 1; "
                  "i['notes'].append({'id': 990, 'kind': 'comment', 'session': 'operator', "
                  "'body': 'looking at it too', 'resolved_at': None}); json.dump(s, open(p, 'w'))")
        (self.bin / "claude").write_text(FAKE_CLAUDE.replace(
            'exit "${CLAUDE_RC:-0}"', f'python3 -c "{writes}" "$FAKE_SD_STATE"; exit "${{CLAUDE_RC:-0}}"'))
        self.assertEqual(self.run_job().returncode, 0)
        self.assertEqual(self.items()["1"]["status"], "planning")
        self.assertEqual(len(self.notes("1", "not settled: operator wrote on it during the run")), 1)

    def test_forbidden_tools_are_absent_from_the_allow_list(self):
        self.given({}, [])
        self.assertEqual(self.run_job().returncode, 0)
        args = (self.tmp / "args").read_text().splitlines()
        allowed = args[args.index("--allowedTools") + 1]
        for word in ("git push", "git merge", "gh ", "sd-ship", "sudo", "sd task status", "sd task note",
                     "sd reports acknowledge", "crontab", "install", "uninstall", "chmod", "chown",
                     "security", "osascript", "mail", "slack", "Write", "Edit", "rm -rf", "launchctl bootout",
                     "mcp__"):
            self.assertNotIn(word, allowed, word)
        for flag in ("--restricted", "--strict-mcp-config"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--model") + 1], "sonnet")
        self.assertIn("Write Edit", args[args.index("--disallowedTools") + 1])

    #: The secret files no file tool may read: --restricted drops the
    #: operator's own Read deny rules, so the job carries them (sd:15853).
    SECRET_DENIES = ["Read(//**/.env)", "Read(//**/.env.*)", "Read(//**/*.env)", "Read(//**/.envrc)",
                     "Read(//**/secrets/**)", "Read(//**/*.key)",
                     "Read(//**/*-key.pem)", "Read(//**/*.p12)", "Read(//**/*.pfx)", "Read(//**/id_rsa)",
                     "Read(//**/id_ecdsa)", "Read(//**/id_ed25519)", "Read(//**/.netrc)", "Read(//**/.pypirc)",
                     "Read(~/.ssh/**)", "Read(~/.config/gh/hosts.yml)", "Read(~/.aws/credentials)"]

    def tool_lists(self, home):
        self.given({}, [])
        self.assertEqual(self.run_job(HOME=str(home)).returncode, 0)
        args = (self.tmp / "args").read_text().splitlines()

        def rules(name):
            text = args[args.index(name) + 1].replace(str(self.folder.parent), "<checkout>").replace(str(home), "~")
            return re.findall(r"Bash\([^)]*\)|\S+", text)
        return args, rules

    def test_the_run_reads_the_checkout_and_the_state_folder_and_no_secret_file(self):
        """Every rule the run holds. `tail` read any file on the machine,
        and nothing denied a secret file inside the working folder. It
        holds no delete: `rm -f <logs>/*` reached a live `.<job>.flock`
        and a queued report, and only the prompt's words stood between."""
        home = self.tmp / "home"
        (home / ".local/state/system").mkdir(parents=True)
        args, rules = self.tool_lists(home)
        self.assertEqual(args[args.index("--tools") + 1], "Read,Grep,Glob,Bash")
        self.assertEqual(args[args.index("--add-dir") + 1], f"{home}/.local/state/system")
        cron = "<checkout>/local-cron-jobs/cron-jobs.sh"
        self.assertEqual(rules("--allowedTools"), [
            "Read", "Grep", "Glob", "Bash(sd today:*)", "Bash(sd task show:*)", "Bash(sd note list:*)",
            "Bash(sd reports list:*)", "Bash(sd gate status:*)", "Bash(sd task add:*)",
            f"Bash({cron} status:*)", f"Bash({cron} list:*)", f"Bash({cron} logs:*)", f"Bash({cron} run:*)",
            "Bash(<checkout>/local-health-check/health-check.sh check:*)",
            "Bash(launchctl list)", "Bash(launchctl kickstart:*)",
            "Bash(df:*)", "Bash(du:*)", "Bash(ls:*)",
            "Bash(git status:*)", "Bash(git log:*)"])
        self.assertEqual(rules("--disallowedTools"), [
            "Write", "Edit", "NotebookEdit", "Bash(sudo:*)", "Bash(git push:*)", "Bash(gh:*)", "Bash(sd-ship:*)",
            "Bash(crontab:*)", "Bash(sd today*snooze*)", "Bash(git*--output*)",
        ] + self.SECRET_DENIES)
        # No rule names `rm`: with no allow rule an unattended run removes
        # nothing, so no deny is needed for it either.
        self.assertEqual([rule for rule in rules("--allowedTools") + rules("--disallowedTools") if re.search(r"\brm\b", rule)], [])
        # No `ps` either: `ps -p <pid>` prints the whole command line on
        # macOS, and no pattern bounds `ps aux` or `ps -ef`. No `pgrep`
        # (sd:15876): a clustered flag (`-xfl`) passed its denies and
        # printed arguments. The `status` rule above answers whether a
        # job's run lives, from the job's lock.
        self.assertEqual([rule for rule in rules("--allowedTools") + rules("--disallowedTools")
                          if re.search(r"\b(ps|pgrep)\b", rule)], [])

    def test_a_machine_with_no_state_folder_adds_no_working_folder(self):
        home = self.tmp / "bare-home"
        home.mkdir()
        self.assertNotIn("--add-dir", self.tool_lists(home)[0])

    def test_the_prompt_names_the_process_checks_that_print_no_secret(self):
        prompt = (FOLDER / "prompt.md").read_text()
        self.assertIn("You hold no `ps` or `pgrep`: each prints process arguments or environments, "
                      "which hold secrets.", prompt)
        self.assertIn("Ask whether a job's run lives with `cron-jobs.sh status <job>`: it tests the job's lock",
                      prompt)
        self.assertEqual(re.findall(r"\b(?:ps|pgrep)\b", prompt), ["ps", "pgrep"],
                         "the prompt names `ps` and `pgrep` once, as tools the run does not hold")
        # sd:15896: `launchctl print` and `launchctl list <label>` show a
        # service's arguments, and `print` its environment. The run reads
        # a job's launchd state through `status`, and bare `list` gives
        # each service's pid and last exit status.
        self.assertIn("You hold no `launchctl print` either", prompt)
        self.assertEqual(prompt.count("launchctl print"), 1, "named once, as a tool the run does not hold")
        self.assertIn("`cron-jobs.sh status <job>` prints launchd's state, last exit code and run count", prompt)
        self.assertIn("`launchctl list`, with no label, prints each service's pid and last exit status", prompt)
        self.assertIn("you hold no `tail` or `cat`", prompt)

    def test_the_prompt_names_no_file_removal(self):
        """The run removes no file: a stale lock or log is a finding it
        hands to a hub session. A `.<job>.unreported` or
        `.<job>.reporting.<run>` record is no stale file: it outlives
        its run by design, and the next run replays it."""
        prompt = (FOLDER / "prompt.md").read_text()
        for words in ("clear a file", "rm -f", "prove it stale"):
            self.assertNotIn(words, prompt)
        self.assertIn("remove a stale lock or log in `~/.local/state/system/cron-jobs/logs/`", prompt)
        self.assertIn("never a `.<job>.unreported` or `.<job>.reporting.<run>` record", prompt)
        # A job's log is a queued report's evidence: each record holds
        # a byte offset into it, so the item says when the log may go.
        self.assertIn("A job's log `<job>.log` is a queued report's evidence while a `.<job>.unreported` or "
                      "`.<job>.reporting.*` record is there: each holds a byte offset into it. "
                      "Write that into the item: remove the log only when no such record names it, "
                      "or leave it to the rotation.", prompt)

    def test_the_prompt_names_this_machine_and_its_operations(self):
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        self.run_job()
        prompt = (self.tmp / "prompt").read_text()
        self.assertIn("Machine: node1 (hub)", prompt)
        self.assertIn("a finding on node1", prompt)
        self.assertNotIn("Decisions", prompt)

    def test_the_prompt_carries_the_alerts_earlier_triage_notes(self):
        # sd:8374: a run re-asked the operator about findings a note had
        # settled hours earlier; the model never saw that note.
        alert = report("node1", followups=[41])
        alert["notes"].insert(0, {"id": 30, "kind": "comment", "session": "login", "resolved_at": None,
                                  "body": "settled: the crash is a known upstream bug; no action"})
        self.given({"1": alert}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        self.run_job()
        prompt = (self.tmp / "prompt").read_text()
        self.assertIn("settled: the crash is a known upstream bug; no action", prompt)
        self.assertNotIn("claims it: an unattended triage run", prompt)
        self.assertIn("a later note settles", (FOLDER / "prompt.md").read_text())

    def test_a_failed_sd_today_fails_the_run_and_gives_the_claims_back(self):
        self.given({"1": report("node1")}, [{"id": 1, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        result = self.run_job(FAKE_SD_DOWN="today")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.items()["1"]["status"], self.comments("1")), ("planning", []))
        self.assertFalse((self.tmp / "args").exists(), "the model ran without its Operations input")
        self.assertFalse((self.folder / "state/claims").exists())

    def test_a_followup_a_person_wrote_blocks_the_acknowledge(self):
        self.given({"1": report("node1", followups=[41], session="operator")}, [
            {"id": 1, "outcome": "fixed", "summary": "reran", "evidence": ["exit 0"],
             "followups": {"41": "it needs nothing"}}])
        self.assertEqual(self.run_job().returncode, 0)
        item = self.items()["1"]
        self.assertEqual(item["status"], "planning")
        self.assertIsNone(item["notes"][0]["resolved_at"])
        self.assertIn("followups a person wrote need a fix", self.comments("1")[0])
        self.assertIn("#41 (operator)", self.comments("1")[0])

    def test_the_ingest_session_matches_the_pinned_pack(self):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        source = (pinned_pack() / "lib/sd_db/reporting.py").read_text()
        self.assertIn(f'INGEST_SESSION = "{night_triage.INGEST_SESSION}"', source)

    def test_every_sd_call_parses_with_the_pinned_pack(self):
        self.given({"1": report("node1", followups=[41]), "2": report("node1"), "3": report("node1"),
                    "4": self.parked(day(-1))}, [
            {"id": 1, "outcome": "fixed", "summary": "s", "evidence": ["e"], "followups": {"41": "ok"}},
            {"id": 2, "outcome": "filed", "summary": "s", "item": "sd:7"},
            {"id": 3, "outcome": "waiting", "summary": "s", "run": "job-3", "on": day(2)}])
        self.assertEqual(self.run_job(CLAUDE_TOUCH="2").returncode, 0)
        calls = json.loads(self.state.read_text())["log"]
        verbs = {" ".join(c[:2]) if c[0] != "today" else "today" for c in calls}
        self.assertEqual(verbs, {"reports list", "today", "task show", "task note",
                                 "reports acknowledge", "task edit"})
        pack = pinned_pack()
        # bin/sd sets a path and runs lib/sd_pack/sd_main.py (pack sd:11310).
        check = ("import json, sys\n"
                 "sys.path[:0] = [sys.argv[1] + '/lib/sd_pack', sys.argv[1] + '/lib']\n"
                 "import sd_main\n"
                 "for call in json.loads(sys.stdin.read()): sd_main.build_parser().parse_args(call)\n")
        done = subprocess.run([sys.executable, "-c", check, str(pack)], input=json.dumps(calls),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def flaky_sd(self, fails, stderr):
        """An `sd` that fails its first `fails` calls with `stderr`, then
        answers `[]`; each call appends a line to its log."""
        log = self.tmp / "flaky.log"
        self.tool(self.bin / "flaky-sd",
                  f"#!/bin/sh\necho \"$*\" >> {log}\n"
                  f"[ \"$(wc -l < {log})\" -gt {fails} ] && {{ echo '[]'; exit 0; }}\n"
                  f"echo '{stderr}' >&2; exit 1\n")
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        budget = mock.patch.object(night_triage, "waits_left", list(night_triage.HUB_WAITS))
        budget.start()
        self.addCleanup(budget.stop)
        return night_triage, str(self.bin / "flaky-sd"), log

    def test_a_read_waits_for_an_unreachable_hub_and_asks_again(self):
        # sd:15466: one hub timeout at 08:51 failed the whole run.
        down = "sd: the sd hub at hub.example.test:8769 is unreachable: at 192.0.2.1: timed out"
        night_triage, sd, log = self.flaky_sd(2, down)
        with mock.patch.object(night_triage, "time") as clock:
            self.assertEqual(night_triage.sd(sd, "reports", "list"), "[]\n")
        self.assertEqual(len(log.read_text().splitlines()), 3)
        self.assertEqual([c.args[0] for c in clock.sleep.call_args_list], list(night_triage.HUB_WAITS[:2]))

    def test_a_hub_down_past_every_wait_fails_and_says_how_long(self):
        down = "sd: the sd hub at hub.example.test:8769 is unreachable: timed out"
        night_triage, sd, log = self.flaky_sd(99, down)
        with mock.patch.object(night_triage, "time"), self.assertRaises(RuntimeError) as raised:
            night_triage.sd(sd, "task", "show", "1", "--json")
        self.assertEqual(len(log.read_text().splitlines()), len(night_triage.HUB_WAITS) + 1)
        self.assertIn("is unreachable", str(raised.exception))
        self.assertIn(f"asked {len(night_triage.HUB_WAITS) + 1} times over "
                      f"{sum(night_triage.HUB_WAITS)} s", str(raised.exception))

    def test_one_process_waits_for_the_hub_once(self):
        # Review: release reads once per claim; each read waited 180 s again,
        # past the step's bound and, unbounded after a failure, the job's.
        down = "sd: the sd hub at hub.example.test:8769 is unreachable: timed out"
        night_triage, sd, log = self.flaky_sd(99, down)
        # The module's own clock: `subprocess` may poll a child that just ended with time.sleep(0.001).
        with mock.patch.object(night_triage, "time") as clock:
            for item in ("1", "2"):
                with self.assertRaises(RuntimeError):
                    night_triage.sd(sd, "task", "show", item, "--json")
        self.assertEqual([c.args[0] for c in clock.sleep.call_args_list], list(night_triage.HUB_WAITS))
        self.assertEqual(len(log.read_text().splitlines()), len(night_triage.HUB_WAITS) + 2)

    def test_a_write_or_another_error_is_never_asked_again(self):
        # A session that ended mid-request may have landed the note.
        down = "sd: the sd hub at hub.example.test:8769 is unreachable: session ended"
        night_triage, sd, log = self.flaky_sd(1, down)
        with mock.patch.object(night_triage, "time") as clock, self.assertRaises(RuntimeError):
            night_triage.sd(sd, "task", "note", "1", "a note")
        night_triage, sd, log = self.flaky_sd(99, "sd: database unavailable")
        with mock.patch.object(night_triage, "time"), self.assertRaises(RuntimeError):
            night_triage.sd(sd, "reports", "list")
        self.assertEqual(len(log.read_text().splitlines()), 2)
        clock.sleep.assert_not_called()

    def test_the_hub_down_line_is_the_pinned_pack_s(self):
        source = (pinned_pack() / "lib/sd_db/remote.py").read_text()
        self.assertIn('f"the sd hub at {host}:{port} is unreachable: {reason}"', source)

    def test_help_exits_zero_and_no_argument_exits_one(self):
        script = str(self.folder / "night-triage.sh")
        self.assertEqual(subprocess.run(["sh", script, "help"], capture_output=True).returncode, 0)
        self.assertEqual(subprocess.run(["sh", script], capture_output=True).returncode, 1)


class RealPack(unittest.TestCase):
    """The job against the pinned pack's real `sd` and library (sd:8143 review).

    The fake `sd` cannot prove a call the pack accepts: a report refused
    `sd task status` there while the fake moved it. Here the report comes
    from the pack's own ingest, in a database under a temporary HOME, and
    only `claude` and `hostname` are fakes.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.pack = pinned_pack().resolve()
        sys.path.insert(0, str(self.pack / "lib"))
        self.addCleanup(sys.path.remove, str(self.pack / "lib"))
        from sd_db.database import local_path
        from sd_db.migrate import initialise
        self.database = local_path(self.tmp)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        initialise(self.database)
        shutil.copytree(FOLDER, self.tmp / "system/local-night-triage",
                        ignore=shutil.ignore_patterns("state", "tests", "__pycache__"))
        shutil.copytree(FOLDER.parent / "lib", self.tmp / "system/lib")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("claude", FAKE_CLAUDE), ("hostname", "#!/bin/sh\necho Node1\n")):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    def ingest(self, run="r1", hour="08"):
        from contextlib import closing
        from unittest import mock
        from sd_db import connect, reporting
        log = self.tmp / "job.log"
        log.write_text("boom\n")
        with closing(connect(self.database)) as connection, \
                mock.patch("sd_db.ship.socket.gethostname", return_value="node1"):
            state = reporting.ingest_log(connection, job="job-a", run_id=run, started=f"2026-11-08T{hour}:00:00Z",
                                         ended=f"2026-11-08T{hour}:01:00Z", exit_code=1, log_path=str(log), offset=0)
        return state["item"]["id"]

    def run_job(self, reply):
        (self.tmp / "reply").write_text(json.dumps({"alerts": reply}))
        # CLAUDE_BIN set to the fake: an inherited one is the real model.
        env = dict(os.environ, HOME=str(self.tmp), PATH=f"{self.bin}:{os.environ['PATH']}",
                   SD_PACK_ROOT=str(self.pack), TMPDIR=str(self.tmp), CLAUDE_ARGS=str(self.tmp / "args"),
                   CLAUDE_STDIN=str(self.tmp / "prompt"), CLAUDE_REPLY=str(self.tmp / "reply"),
                   CLAUDE_BIN=str(self.bin / "claude"))
        return subprocess.run(["sh", str(self.tmp / "system/local-night-triage/night-triage.sh"), "run"],
                              capture_output=True, text=True, env=env, timeout=120)

    def test_an_inherited_claude_bin_never_runs(self):
        # sd:9272: the real-pack tests passed CLAUDE_BIN through.
        marker = self.tmp / "real-model-ran"
        real = self.tmp / "real-claude"
        real.write_text(f"#!/bin/sh\ntouch {marker}\n")
        real.chmod(0o755)
        item = self.ingest()
        with mock.patch.dict(os.environ, CLAUDE_BIN=str(real)):
            self.run_job([{"id": item, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        self.assertFalse(marker.exists())

    def test_a_repeat_folded_into_a_parked_report_wakes_it(self):
        # sd:9243 review: the pack folds a repeat into the parked report;
        # the next run unparks it and triages it.
        item = self.ingest()
        result = self.run_job([{"id": item, "outcome": "waiting", "summary": "s", "run": "job-a", "on": day(2)}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.state(item)["item"]["status"], "parked")
        self.assertEqual(self.ingest(run="r2", hour="09"), item)
        result = self.run_job([{"id": item, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state(item)
        self.assertNotEqual(state["item"]["status"], "parked", result.stderr)
        self.assertTrue(any("filed as sd:7" in n["body"] for n in state["notes"]))

    def state(self, item):
        from contextlib import closing
        from sd_db import connect, workflow
        with closing(connect(self.database)) as connection:
            return workflow.item_state(connection, item)

    def test_a_fixed_report_is_claimed_noted_and_acknowledged(self):
        item = self.ingest()
        # pack sd:11276 renamed the note kind followup to action.
        followup = next(n["id"] for n in self.state(item)["notes"] if n["kind"] in ("followup", "action"))
        result = self.run_job([
            {"id": item, "outcome": "fixed", "summary": "a stale lock; cleared and reran",
             "evidence": ["cron-jobs.sh run job-a: exit 0"], "followups": {str(followup): "the rerun passed"}}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'"id": {item}', (self.tmp / "prompt").read_text())
        state = self.state(item)
        self.assertEqual(state["item"]["status"], "done", result.stderr)
        bodies = [n["body"] for n in state["notes"]]
        self.assertTrue(any(b.startswith("night-triage on node1 claims it") for b in bodies), bodies)
        self.assertTrue(any("Evidence: cron-jobs.sh run job-a: exit 0" in b for b in bodies), bodies)
        self.assertIsNotNone(next(n for n in state["notes"] if n["id"] == followup)["resolved_at"])

    def test_the_audit_line_is_the_pack_s(self):
        # sd:9348: AUDIT_LINE is a copy of the pack's; a pack that changes
        # its audit text would strand every park. The gate's pin fails here.
        from sd_db import workflow
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import night_triage
        self.assertEqual(night_triage.AUDIT_LINE.pattern, workflow.AUDIT_LINE.pattern)

    def claimed_hours_ago(self, hours):
        """The job's run on a report another session claimed `hours` ago,
        through the pack's own `sd task show --json`; whether it filed."""
        from contextlib import closing
        from unittest import mock
        from sd_db import connect, writes
        item = self.ingest()

        # The pack writes the note and stamps it with its own clock and
        # format (lead re-review: hand SQL bound a format of its own);
        # only the clock is set back.
        class Earlier(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.datetime.now(tz) - datetime.timedelta(hours=hours)

        with closing(connect(self.database)) as connection, mock.patch.object(writes, "datetime", Earlier):
            writes.add_note(connection, item, "comment", "claimed: triaging", session="abc")
        result = self.run_job([{"id": item, "outcome": "filed", "summary": "s", "item": "sd:7"}])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("readable timestamp", result.stderr)
        return any("filed as sd:7" in n["body"] for n in self.state(item)["notes"]), result.stderr

    # sd:9282 round 1: the stale-claim check reads `timestamp` from the
    # pack's notes; these bind that name and its format to the pack.
    def test_a_day_old_claim_in_the_pack_is_stale(self):
        filed, stderr = self.claimed_hours_ago(48)
        self.assertTrue(filed, stderr)

    def test_an_hour_old_claim_in_the_pack_holds(self):
        filed, stderr = self.claimed_hours_ago(1)
        self.assertFalse(filed, stderr)
        self.assertIn("is claimed; skipped", stderr)

    def test_a_report_waiting_on_a_dated_run_is_parked(self):
        # sd:9243: the pack parks a report through `sd task edit --park`.
        item = self.ingest()
        result = self.run_job([
            {"id": item, "outcome": "waiting", "summary": "fixed by the weekly run",
             "run": "job-a", "on": day(2)}])
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state(item)
        # pack sd:11275: a park is a status of its own, not a flag.
        self.assertEqual(state["item"]["status"], "parked", result.stderr)


if __name__ == "__main__":
    unittest.main()
