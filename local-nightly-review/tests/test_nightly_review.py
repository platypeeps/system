"""The nightly review job against a scratch database and a stub `claude` (sd:3638).

Each test builds a HOME of its own, initialises the workflow database there
with the pack's `bin/sd db` (SD_PACK_ROOT, the pinned pack in the gate), sets
`sd.bulk_storage_root` to a scratch folder, and puts a recording `claude`
first on PATH. Nothing reaches the real model, launchd or the live database.
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[1]
SCRIPT = FOLDER / "nightly-review.sh"
PACK = Path(os.environ.get("SD_ACCEPTANCE_PACK") or Path(__file__).resolve().parents[2] / ".ci/pack")
# The pack's library first: an older installed copy has no `review` module.
sys.path.insert(0, str(PACK / "lib"))
from sd_db import connect, review, workflow  # noqa: E402

# A `claude` that records its arguments and its stdin, the prompt, then
# prints the reply file. Call n exits with the nth word of CLAUDE_RC, or its
# last word past the end: "124 0" is a run that hit its bound, then one that
# passed (st_step passes the bound's 124 on as the command's own code).
FAKE_CLAUDE = """#!/bin/sh
printf '%s\\n' "$@" > "$CLAUDE_ARGS"
cat > "$CLAUDE_STDIN"
echo x >> "$CLAUDE_CALLS"
n=$(wc -l < "$CLAUDE_CALLS")
rc=0
for code in ${CLAUDE_RC:-0}; do rc=$code; n=$((n - 1)); [ "$n" -gt 0 ] || break; done
[ -f "$CLAUDE_REPLY" ] && cat "$CLAUDE_REPLY"
exit "$rc"
"""

SUGGESTIONS = {"questions": [
    {"subject": "lane:repeat-blocker", "text": "Add a lint for the repeat blocker\nSaves one review round a week.",
     "evidence": ["note #12", "log: example.test/lane.log"]},
    {"subject": "ops:stale-service", "text": "Restart the stale dashboard after a hub refresh", "evidence": []},
]}


class NightlyReview(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nightly-review-test."))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bulk = self.tmp / "bulk"
        self.bulk.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        claude = self.bin / "claude"
        claude.write_text(FAKE_CLAUDE)
        claude.chmod(0o755)
        self.reply = self.tmp / "reply"
        self.calls = self.tmp / "claude-calls"
        self.args = self.tmp / "claude-args"
        self.stdin = self.tmp / "claude-stdin"
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "SYSTEM_TOOLS_CONFIG", "CLAUDE_BIN",
                                   "XDG_STATE_HOME", "SD_LANE_ROOT")}
        self.env.update(HOME=str(self.home), PATH=f"{self.bin}:{os.environ['PATH']}", SD_PACK_ROOT=str(PACK),
                        CLAUDE_REPLY=str(self.reply), CLAUDE_CALLS=str(self.calls), CLAUDE_ARGS=str(self.args),
                        CLAUDE_STDIN=str(self.stdin))
        self.pack(PACK, "sd", "db", "init")
        self.pack(PACK, "sd", "config", "set", "sd.bulk_storage_root", str(self.bulk))
        self.today = date.today().isoformat()
        self.batch = self.bulk / "system" / "nightly-review" / f"{self.today}.json"

    def pack(self, pack, program, *args):
        done = subprocess.run([str(pack / "bin" / program), *args], env=self.env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def run_job(self, *args, reply=SUGGESTIONS, rc=0):
        if reply is None:
            self.reply.unlink(missing_ok=True)
        else:
            self.reply.write_text(reply if isinstance(reply, str) else json.dumps(reply))
        env = dict(self.env, CLAUDE_RC=str(rc))
        return subprocess.run(["sh", str(SCRIPT), *(args or ("run",))], env=env, capture_output=True, text=True,
                              timeout=120, stdin=subprocess.DEVNULL)

    def connection(self):
        connection = connect(self.home / ".local/share/sd/sd.db")
        self.addCleanup(connection.close)
        return connection

    def batches(self):
        rows = self.connection().execute(
            "SELECT id FROM item WHERE source = 'task-ref' AND external_id LIKE 'review:nightly:%' ORDER BY id")
        return [review.read(self.connection(), row["id"]) for row in rows]

    def model_runs(self):
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def file_earlier(self, name, subjects):
        """File a nightly batch from an earlier day through the job's own
        `batch` step, so it carries what the pack wants (sd:10422)."""
        reply = self.tmp / f"{name}.reply"
        reply.write_text(json.dumps({"questions": [{"subject": subject, "text": f"Do {subject}", "evidence": []}
                                                   for subject in subjects]}))
        path = self.tmp / f"{name}.json"
        subprocess.run([sys.executable, str(FOLDER / "nightly_review.py"), "batch", str(reply), str(path),
                        name, "system@0000000"], check=True)
        self.pack(PACK, "sd", "db", "review", "file", str(path))
        return next(found for found in self.batches() if found["header"]["batch"] == name)

    def rule(self, found, subject, option):
        connection = self.connection()
        item = found["item"]["id"]
        note = next(q["note"] for q in found["questions"] if q["subject"] == subject)
        review.rule(connection, item, note, option, who="test",
                    expected_revision=workflow.item_state(connection, item)["revision"])

    def written(self):
        return json.loads(self.batch.read_text())

    # ------------------------------------------------------------ one night

    def test_a_run_files_one_open_batch_of_the_models_suggestions(self):
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        written = self.written()
        self.assertEqual((written["queue"], written["batch"], written["mode"], written["limit"]),
                         ("nightly", self.today, "open", 5))
        self.assertEqual([q["options"] for q in written["questions"]], [["Approve", "Reject"]] * 2)
        # Every question is the model's own suggestion, so the page recommends Approve (sd:5634).
        self.assertEqual([q["evidence"][-1] for q in written["questions"]], ["Proposed label: Approve"] * 2)
        found = self.batches()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["ref"], f"review:nightly:{self.today}")
        self.assertEqual([q["subject"] for q in found[0]["questions"]], ["lane:repeat-blocker", "ops:stale-service"])
        self.assertEqual(found[0]["item"]["title"], f"Nightly review {self.today}")
        self.assertTrue(found[0]["header"]["source"].startswith("system@"), found[0]["header"])

    def test_the_filed_batch_says_what_it_asks(self):
        # sd:9480: the Review band shows Purpose, Rubric and Feeds lines,
        # one rubric line per option; the pack will refuse a batch without.
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [found] = self.batches()
        context = found["header"]["context"]
        self.assertIsNotNone(context, found["header"])
        self.assertTrue(context["purpose"] and context["feeds"], context)
        self.assertEqual([line.split(":", 1)[0] for line in context["rubric"]], ["Approve", "Reject"])
        self.assertIn("review-approved:", context["feeds"])
        # Bundle review: the pack files the task when the operator rules
        # (review.rule), not at the next run.
        self.assertIn("when you rule", context["feeds"])
        self.assertNotIn("06:15", context["feeds"])

    def test_a_batch_file_without_its_context_is_refused(self):
        # Re-review fold-in: purpose and feeds are nonblank strings, the
        # rubric a list of nonblank strings; any other shape is refused.
        good = {"purpose": "p", "rubric": ["Approve: a"], "feeds": "f"}
        for name, bad in (("no feeds", {"purpose": "p", "rubric": ["Approve: a"]}),
                          ("blank purpose", dict(good, purpose="  ")), ("number feeds", dict(good, feeds=7)),
                          ("list purpose", dict(good, purpose=["p"])), ("string rubric", dict(good, rubric="Approve: a")),
                          ("empty rubric", dict(good, rubric=[])), ("blank rubric line", dict(good, rubric=["Approve: a", " "])),
                          ("number rubric line", dict(good, rubric=[1]))):
            with self.subTest(name):
                written = self.tmp / "no-context.json"
                written.write_text(json.dumps({
                    "schema": 1, "queue": "nightly", "batch": self.today, "title": "Nightly review",
                    "source": "system@0000000", "mode": "open", "limit": 5, "context": bad,
                    "questions": [{"subject": "a", "text": "Do a", "options": ["Approve", "Reject"]}]}))
                result = subprocess.run([sys.executable, str(FOLDER / "nightly_review.py"), "check", str(written),
                                         self.today], capture_output=True, text=True)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("lacks one of the context lines", result.stderr)

    def test_a_run_sweeps_priorities_after_apply(self):
        # sd:6751: the pack's nightly priority sweep (pack sd:6726) runs from this job.
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("sd-db: priority sweep ranked", result.stdout)

    def test_a_second_run_the_same_day_runs_no_model_and_files_nothing_new(self):
        first = self.run_job()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = self.run_job(reply={"questions": [{"subject": "other:idea", "text": "Something else"}]})
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.model_runs(), 1)
        self.assertEqual(len(self.batches()), 1)
        self.assertIn("filed already", second.stdout)

    def test_the_model_gets_sonnet_and_no_write_tool(self):
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = self.args.read_text().splitlines()
        self.assertEqual(args[args.index("--model") + 1], "sonnet")
        tools = args[args.index("--allowedTools") + 1]
        for writer in ("Write", "Edit", "sd-db", "sd task add", "sd task note", "sd task status", "sd note",
                       "git -C", "Bash(sd:", "Bash(git", "Bash(sh", "Bash(python"):
            # REGRESSION sd:3638 review: git log and git show write a file through --output=<path>.
            self.assertNotIn(writer, tools)
        self.assertIn("Write", args[args.index("--disallowedTools") + 1])

    #: The secret files no file tool may read: --restricted drops the
    #: operator's own Read deny rules, so the job carries them (sd:15853).
    SECRET_DENIES = ["Read(//**/.env)", "Read(//**/.env.*)", "Read(//**/*.env)", "Read(//**/.envrc)",
                     "Read(//**/secrets/**)", "Read(//**/*.key)",
                     "Read(//**/*-key.pem)", "Read(//**/*.p12)", "Read(//**/*.pfx)", "Read(//**/id_rsa)",
                     "Read(//**/id_ecdsa)", "Read(//**/id_ed25519)", "Read(//**/.netrc)", "Read(//**/.pypirc)",
                     "Read(~/.ssh/**)", "Read(~/.config/gh/hosts.yml)", "Read(~/.aws/credentials)"]

    def test_the_model_reads_no_secret_file(self):
        """The model's file tools reach the checkout, the job logs and
        every session log, and nothing kept them off a secret file there.
        The `sd today` rule also reached `sd today snooze`, a write."""
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = self.args.read_text().splitlines()
        self.assertEqual(re.findall(r"Bash\([^)]*\)|\S+", args[args.index("--disallowedTools") + 1]),
                         ["Write", "Edit", "NotebookEdit", "Bash(sd today*snooze*)"] + self.SECRET_DENIES)

    def test_the_model_inherits_no_permission_or_mcp_server(self):
        # REGRESSION sd:3638 review: --allowedTools only adds grants; inherited Bash or MCP grants still applied.
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = self.args.read_text().splitlines()
        self.assertIn("--restricted", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(args[args.index("--tools") + 1], "Read,Grep,Glob,Bash")

    def test_the_log_names_the_model_step_without_its_prompt(self):
        # sd:7269: the prompt was an argument, so st_step wrote all of it into the job log three times.
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("You are the nightly review", self.stdin.read_text())
        self.assertNotIn("nightly review", self.args.read_text())
        step = [line for line in result.stderr.splitlines() if " claude -p " in line]
        self.assertEqual(len(step), 1, result.stderr)
        self.assertIn("--model sonnet", step[0])
        self.assertTrue(step[0].endswith("(bound 300s)"), step[0])
        self.assertNotIn("nightly review", result.stdout + result.stderr)

    def test_a_model_run_that_hangs_gets_two_more_tries(self):
        # sd:7269: three runs hung before any tool call until the 1200 s bound; a rerun passed each time.
        # sd:10387: on 2026-11-23 two tries in a row hung before any transcript; a third fits the 30 m job bound.
        result = self.run_job(rc="124 124 0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.model_runs(), 3)
        self.assertIn("trying once more", result.stderr)
        self.assertEqual(len(self.batches()[0]["questions"]), 2)

    def readable(self):
        """The folders the last model run was given past its own checkout."""
        args = self.args.read_text().splitlines()
        return args[args.index("--add-dir") + 1:args.index("--allowedTools")]

    def test_the_model_reads_the_cron_and_lane_logs_and_no_more(self):
        # sd:15608: both log folders were outside the allowed folders, so every read of them was blocked.
        # sd:10387: a grep -r over the whole bulk root ran past the 300 s bound and lost a finished reply.
        cron = self.home / ".local/state/system/cron-jobs/logs"
        lanes = self.home / ".local/state/sd/lanes"
        logs = [lanes / "Repo A" / "lane/logs", lanes / "repo-b" / "lane/logs"]
        for folder in (cron, *logs, lanes / "repo-b/lane/worktrees", lanes / "repo-c/lane/queue",
                       self.bulk / "repo-b/lane"):
            folder.mkdir(parents=True)
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.readable(), [str(self.home / ".claude/projects"), str(cron), *map(str, logs)])
        # The prompt names the folder the grant is for.
        self.assertIn(f"Lane root: {lanes}\n", self.stdin.read_text())

    def test_the_lane_logs_follow_the_packs_lane_root(self):
        setting, variable = self.home / "set-lanes", self.tmp / "env-lanes"
        for root in (setting, variable):
            (root / "repo-a/lane/logs").mkdir(parents=True)
        self.pack(PACK, "sd", "config", "set", "sd.lane_root", "~/set-lanes")
        for root, extra in ((setting, {}), (variable, {"SD_LANE_ROOT": str(variable)})):
            with self.subTest(root=root.name):
                self.batch.unlink(missing_ok=True)
                self.env.update(extra)
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.readable()[1:], [str(root / "repo-a/lane/logs")])

    def test_an_unread_lane_root_fails_before_the_model(self):
        # Only "is not set" reads the default: any other failure would review the wrong folder, or none.
        pack = self.tmp / "pack"
        (pack / "bin").mkdir(parents=True)
        fake = pack / "bin/sd"
        fake.write_text('#!/bin/sh\n[ "$*" != "config get sd.lane_root" ] || { echo "sd: no answer" >&2; exit 1; }\n'
                        f'exec "{PACK}/bin/sd" "$@"\n')
        fake.chmod(0o755)
        self.env["SD_PACK_ROOT"] = str(pack)
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("sd: no answer", result.stderr)
        self.assertEqual(self.model_runs(), 0)
        self.assertFalse(self.batch.exists())

    def test_a_third_hang_or_any_other_failure_fails_with_no_retry_after(self):
        for rc, runs in (("124", 3), ("1", 1)):
            with self.subTest(rc=rc):
                self.calls.unlink(missing_ok=True)
                result = self.run_job(rc=rc)
                self.assertEqual(result.returncode, int(rc), result.stdout + result.stderr)
                self.assertEqual(self.model_runs(), runs)
                self.assertFalse(self.batch.exists())
                self.assertEqual(self.batches(), [])

    def test_a_run_with_no_suggestions_files_nothing_and_passes(self):
        result = self.run_job(reply={"questions": []})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.written()["questions"], [])
        self.assertEqual(self.batches(), [])
        self.assertIn("no suggestions", result.stdout)

    def test_more_than_five_suggestions_file_the_first_five(self):
        many = {"questions": [{"subject": f"idea:{n}", "text": f"Idea {n}"} for n in range(1, 8)]}
        result = self.run_job(reply=many)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        found = self.batches()
        self.assertEqual([q["subject"] for q in found[0]["questions"]], [f"idea:{n}" for n in range(1, 6)])
        self.assertIn("idea:6: past the limit of 5", result.stdout)

    def test_long_evidence_keeps_four_lines_so_the_label_line_fits(self):
        # sd:6602: five lines plus the label made six, and sd-db refused the whole batch.
        good = SUGGESTIONS["questions"][0]
        for count in (5, 9):
            with self.subTest(count=count):
                for path in (self.batch, self.batch.with_name(self.batch.stem + ".reply")):
                    path.unlink(missing_ok=True)
                lines = [f"source {n}" for n in range(1, count + 1)]
                result = self.run_job(reply={"questions": [{**good, "evidence": lines}]})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                filed = json.loads(self.batch.read_text(encoding="utf-8"))["questions"]
                self.assertEqual(filed[0]["evidence"], [*lines[:4], "Proposed label: Approve"])

    # ------------------------------------------------------------ failures are unknown, not "no suggestions"

    def test_a_failed_model_run_writes_no_file_files_nothing_and_fails(self):
        result = self.run_job(rc=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.batch.exists())
        self.assertEqual(self.batches(), [])

    def test_a_reply_that_is_not_a_batch_writes_no_file_and_fails(self):
        for reply in ("I found nothing worth suggesting.", '{"questions": "none"}',
                      {"questions": [{"subject": "a:b"}]},
                      {"questions": [{"subject": "a:b", "text": "t", "options": ["Yes", "No"]}]}):
            with self.subTest(reply=reply):
                result = self.run_job(reply=reply)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(self.batch.exists())
                self.assertFalse(self.batch.with_name(self.batch.name + ".part").exists())
                self.assertEqual(self.batches(), [])

    def test_a_malformed_outer_object_reports_its_decode_error(self):
        # sd:8026: an inner suggestion decoded, so a broken outer object
        # refused as 'must be {"questions": [...]}' and hid the real error.
        whole = json.dumps(SUGGESTIONS)
        for name, reply in (("truncated", whole[:-2]), ("trailing comma", whole[:-1] + ", }")):
            with self.subTest(name):
                result = self.run_job(reply=reply)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("the reply is not JSON", result.stderr)
                self.assertFalse(self.batch.exists())

    def test_one_malformed_suggestion_drops_itself_and_the_rest_file(self):
        # sd:5732: an extra key on suggestion 2 refused the whole night's batch.
        good = SUGGESTIONS["questions"][0]
        for bad in ({**good, "rank": 2}, {**good, "evidence": "one string"}):
            with self.subTest(bad=bad):
                for path in (self.batch, self.batch.with_name(self.batch.stem + ".reply")):
                    path.unlink(missing_ok=True)
                result = self.run_job(reply={"questions": [good, bad]})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("suggestion 2 dropped", result.stderr)
                filed = json.loads(self.batch.read_text(encoding="utf-8"))["questions"]
                self.assertEqual([q["subject"] for q in filed], [good["subject"]])
                self.assertTrue(self.batch.with_name(self.batch.stem + ".reply").exists())

    def test_a_reply_wrapped_in_prose_or_a_fence_still_files(self):
        fenced = "Here are tonight's suggestions:\n```json\n" + json.dumps(SUGGESTIONS) + "\n```\n"
        result = self.run_job(reply=fenced)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.batches()[0]["questions"]), 2)

    def test_text_after_the_object_is_dropped_and_named_and_the_batch_files(self):
        # sd:7994: a second object, or a `}` in trailing prose, refused the night as "Extra data".
        second = json.dumps(SUGGESTIONS) + "\n\n" + json.dumps({"note": "nothing else tonight"})
        prose = json.dumps(SUGGESTIONS) + "\nI skipped {the stale ones} on purpose.\n"
        for name, reply in (("two objects", second), ("prose with a brace", prose)):
            with self.subTest(name):
                for path in (self.batch, self.batch.with_name(self.batch.stem + ".reply")):
                    path.unlink(missing_ok=True)
                result = self.run_job(reply=reply)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("text after the JSON object dropped", result.stderr)
                filed = json.loads(self.batch.read_text(encoding="utf-8"))["questions"]
                self.assertEqual([q["subject"] for q in filed], [q["subject"] for q in SUGGESTIONS["questions"]])

    def test_the_reply_object_is_found_past_a_prose_brace_and_must_be_one(self):
        # sd:8000: a `{` in prose before the object failed the night, and a
        # second schema-valid object was dropped with no refusal.
        other = {"questions": [{"subject": "x:y", "text": "t"}]}
        cases = (
            ("prose brace first", "I skipped {stale} ones.\n" + json.dumps(SUGGESTIONS), 0),
            ("two equal objects", json.dumps(SUGGESTIONS) + "\n" + json.dumps(SUGGESTIONS), 0),
            ("two differing objects", json.dumps(SUGGESTIONS) + "\n" + json.dumps(other), 1),
        )
        for name, reply, rc in cases:
            with self.subTest(name):
                for path in (self.batch, self.batch.with_name(self.batch.stem + ".reply")):
                    path.unlink(missing_ok=True)
                before = len(self.batches())
                result = self.run_job(reply=reply)
                self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
                if rc:
                    self.assertIn("2 different", result.stderr)
                    self.assertFalse(self.batch.exists())
                    self.assertEqual(len(self.batches()), before)
                    continue
                filed = json.loads(self.batch.read_text(encoding="utf-8"))["questions"]
                self.assertEqual([q["subject"] for q in filed], [q["subject"] for q in SUGGESTIONS["questions"]])

    def test_no_bulk_storage_root_fails_before_the_model(self):
        self.pack(PACK, "sd", "config", "unset", "sd.bulk_storage_root")
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("sd.bulk_storage_root", result.stderr)
        self.assertEqual(self.model_runs(), 0)

    def test_an_unmounted_bulk_storage_root_fails_before_the_model(self):
        self.bulk.rmdir()
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not a folder", result.stderr)
        self.assertEqual(self.model_runs(), 0)

    def test_a_pack_without_review_fails_before_the_model(self):
        """Older state: a pack rolled back before `sd db review` exits 1 at apply."""
        old = self.tmp / "old-pack" / "bin"
        old.mkdir(parents=True)
        (old / "sd").write_text('#!/bin/sh\n[ "$1" = db ] && { echo "sd: unknown verb $2" >&2; exit 2; }\n'
                                f'exec "{PACK}/bin/sd" "$@"\n')
        (old / "sd").chmod(0o755)
        self.env["SD_PACK_ROOT"] = str(old.parent)
        result = self.run_job()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.model_runs(), 0)
        self.assertFalse(self.batch.exists())

    def test_a_failed_read_of_earlier_rejections_fails_before_the_model(self):
        broken = self.tmp / "broken-pack" / "bin"
        broken.mkdir(parents=True)
        (broken / "sd").write_text(f'#!/bin/sh\n[ "$1" = store ] && exit 1\nexec "{PACK}/bin/sd" "$@"\n')
        (broken / "sd").chmod(0o755)
        self.env["SD_PACK_ROOT"] = str(broken.parent)
        result = self.run_job()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.model_runs(), 0)
        self.assertEqual(self.batches(), [])

    def test_a_batch_the_store_refuses_fails_and_files_nothing(self):
        long_subject = {"questions": [{"subject": "x" * 201, "text": "Too long a subject"}]}
        result = self.run_job(reply=long_subject)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.batches(), [])

    # ------------------------------------------------------------ the lead's guard: open batches only

    def test_the_job_files_no_blind_or_sealed_batch(self):
        """No blind or sealed batch until the Review page lands (lead, sd:3635 #16345)."""
        self.batch.parent.mkdir(parents=True)
        for mode, extra in (("blind", {}), ("sealed", {"seal": {"sha256": "0" * 64, "name": "key.csv"}})):
            with self.subTest(mode=mode):
                self.batch.write_text(json.dumps({
                    "schema": 1, "queue": "nightly", "batch": self.today, "title": "Nightly review",
                    "source": "system@0000000", "mode": mode, "limit": 5, **extra,
                    "questions": [{"subject": "a:b", "text": "t", "options": ["Approve", "Reject"]}]}))
                result = self.run_job()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("open batches only", result.stderr)
                self.assertEqual(self.batches(), [])
                self.assertEqual(self.model_runs(), 0)

    def test_a_reply_that_asks_for_a_mode_is_refused(self):
        result = self.run_job(reply={"mode": "blind", **SUGGESTIONS})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.batch.exists())
        self.assertEqual(self.batches(), [])

    def test_a_batch_file_for_another_queue_or_limit_is_refused(self):
        self.batch.parent.mkdir(parents=True)
        base = {"schema": 1, "queue": "nightly", "batch": self.today, "title": "Nightly review",
                "source": "system@0000000", "mode": "open", "limit": 5,
                "questions": [{"subject": "a:b", "text": "t", "options": ["Approve", "Reject"]}]}
        for change in ({"queue": "labels"}, {"limit": 500}, {"batch": "other"},
                       {"questions": [{"subject": "a:b", "text": "t", "options": ["Approve", "Reject", "Defer"]}]}):
            with self.subTest(change=change):
                self.batch.write_text(json.dumps({**base, **change}))
                result = self.run_job()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(self.batches(), [])

    # ------------------------------------------------------------ steps: a stop between each pair

    def test_a_stop_after_the_reply_before_the_rename_runs_the_model_again(self):
        """A `.part` left by a stopped run is not a batch: the rerun asks again and files once."""
        self.batch.parent.mkdir(parents=True)
        self.batch.with_name(self.batch.name + ".part").write_text('{"half": ')
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.model_runs(), 1)
        self.assertEqual(len(self.batches()), 1)

    def test_a_stop_after_the_rename_before_filing_files_without_the_model(self):
        """A batch file in place, as a run stopped before `sd-db review file` left it."""
        self.batch.parent.mkdir(parents=True)
        self.batch.write_text(json.dumps({
            "schema": 1, "queue": "nightly", "batch": self.today, "title": f"Nightly review {self.today}",
            "source": "system@0000000", "mode": "open", "limit": 5,
            "questions": [{"subject": "a:b", "text": "t", "evidence": [], "options": ["Approve", "Reject"]}]}))
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.model_runs(), 0)
        self.assertEqual([q["subject"] for q in self.batches()[0]["questions"]], ["a:b"])
        # A file the job wrote before sd:9480 carries no context; it files with the job's own.
        self.assertTrue(self.batches()[0]["header"]["context"]["purpose"].startswith("Tonight's suggestions:"))

    # ------------------------------------------------------------ apply and the rejected subjects

    def test_apply_turns_an_earlier_approval_into_a_task_first(self):
        earlier = self.file_earlier("2026-01-02", ["ops:disk-alert"])
        self.rule(earlier, "ops:disk-alert", "Approve")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        note = earlier["questions"][0]["note"]
        row = self.connection().execute("SELECT id FROM item WHERE external_id = ?",
                                        (f"review-approved:{note}",)).fetchone()
        self.assertIsNotNone(row, result.stdout)
        self.assertLess(result.stdout.index("approved note"), result.stdout.index(f"review:nightly:{self.today}, "))

    def test_the_model_hears_each_subject_rejected_in_90_days_and_a_repeat_is_dropped(self):
        earlier = self.file_earlier("2026-01-02", ["lane:repeat-blocker", "ops:kept-open"])
        self.rule(earlier, "lane:repeat-blocker", "Reject")
        self.rule(earlier, "ops:kept-open", "Approve")
        # The batch is closed by apply; its rejection still counts.
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        prompt = self.stdin.read_text()
        self.assertIn("- lane:repeat-blocker", prompt)
        self.assertNotIn("ops:kept-open", prompt)
        today = next(found for found in self.batches() if found["header"]["batch"] == self.today)
        self.assertEqual([q["subject"] for q in today["questions"]], ["ops:stale-service"])
        self.assertIn("dropped lane:repeat-blocker", result.stdout)

    # ------------------------------------------------------------ overlap

    def hold_lock(self):
        # The lock sits beside the batch in the bulk root, so a run from any checkout, a
        # worktree's too, meets the scheduled one there (sd:10418 review).
        lock = self.bulk / "system" / "nightly-review" / ".nightly-review.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock, "a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle

    def test_two_overlapping_runs_file_one_batch_and_call_the_model_once(self):
        # sd:10418: a hand run beside the 06:15 one called the model twice. The first run's model
        # waits for a file; the second run starts meanwhile and must add no model call.
        self.reply.write_text(json.dumps(SUGGESTIONS))
        gate = self.tmp / "go"
        slow = self.bin / "claude"
        slow.write_text(FAKE_CLAUDE.replace(
            "cat > \"$CLAUDE_STDIN\"\n",
            "cat > \"$CLAUDE_STDIN\"\nwhile [ ! -e \"$GATE\" ]; do sleep 0.1; done\n"))
        env = dict(self.env, GATE=str(gate))
        first = subprocess.Popen(["sh", str(SCRIPT), "run"], env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: first.poll() is None and first.kill())
        for _ in range(600):
            if self.stdin.exists():
                break
            time.sleep(0.1)
        second = subprocess.run(["sh", str(SCRIPT), "run"], env=env, capture_output=True, text=True,
                                timeout=120, stdin=subprocess.DEVNULL)
        gate.touch()
        out, err = first.communicate(timeout=120)
        self.assertEqual(first.returncode, 0, out + err)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("another run holds", second.stdout)
        self.assertEqual(self.model_runs(), 1)
        self.assertEqual(len(self.batches()), 1)

    def test_a_held_lock_skips_a_run_from_any_checkout_cron_or_hand(self):
        # A run in another checkout holds the bulk root's lock: this one, by hand or
        # under cron-jobs.sh (whose own lock is per checkout), calls no model.
        self.hold_lock()
        for cron in ("", "nightly-review"):
            with self.subTest(cron=cron):
                self.env["CRON_JOBS_RUN"] = cron
                result = self.run_job()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("another run holds", result.stdout)
                self.assertEqual(self.model_runs(), 0)
                self.assertFalse(self.batch.exists())
                self.assertEqual(self.batches(), [])

    # ------------------------------------------------------------ the entrypoint

    def test_help_and_no_argument(self):
        for form in ("help", "-h", "--help"):
            with self.subTest(form=form):
                result = self.run_job(form)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Usage", result.stdout)
        result = subprocess.run(["sh", str(SCRIPT)], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Usage", result.stderr)


if __name__ == "__main__":
    unittest.main()
