"""`agent-prompt.sh behaviour`: the eval file, the scores, the store and the runs (sd:16884, sd:16887).

No test calls a real model: the unit tests inject a runner, and the
entrypoint tests put a stub of each tool first on PATH.
"""

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("behaviour", FOLDER / "behaviour.py")
assert SPEC and SPEC.loader
bh = importlib.util.module_from_spec(SPEC)
sys.modules["behaviour"] = bh  # NamedTuple and the annotations look the module up
SPEC.loader.exec_module(bh)

ARMS = ("installed rules", "candidate rules")
TOKENS = dict.fromkeys(bh.TOKENS, 1)


def patterns_file(count=5, **more):
    return {"model": "m", "prompts": [{"prompt": f"ask {n}", "must": ["best"]} for n in range(count)], **more}


def judge_file(count=5, **more):
    return {"model": "m", "criterion": "Which is better?",
            "prompts": [{"prompt": f"ask {n}"} for n in range(count)], **more}


class Fixture(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.root = Path(made.name)
        self.file = self.root / "eval.json"
        self.asked = []

    def load(self, content):
        self.file.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return bh.load_eval(self.file)

    def store(self):
        store = bh.Store(self.root / "state/behaviour")
        self.addCleanup(store.lock.close)
        return store

    def runner(self, reply):
        """A runner that records each call; `reply` gives the answer text or raises."""
        def run(call):
            self.asked.append(call)
            return {"answer": reply(call), "tokens": dict(TOKENS)}
        return run


class EvalFile(Fixture):
    def test_both_ways_to_score_load(self):
        self.assertIsNone(self.load(patterns_file())["criterion"])
        found = self.load(judge_file())
        self.assertEqual(("Which is better?", "m"), (found["criterion"], found["judge_model"]))
        self.assertEqual("j", self.load(judge_file(judge_model="j"))["judge_model"])

    def test_each_bad_file_is_refused(self):
        row = {"prompt": "x", "must": ["y"]}
        cases = {
            "not JSON": ("{", "does not read"),
            "too deep": ("[" * 200000, "does not read"),
            "a list": ([], "needs `model`"),
            "no prompts": ({"model": "m"}, "needs `model`"),
            "no model": ({**patterns_file(), "model": 3}, "`model` is not a text"),
            "four prompts": (patterns_file(4), "4 distinct prompts of 4"),
            "a repeat": ({"model": "m", "prompts": [*patterns_file()["prompts"], {"prompt": " ASK  1", "must": ["x"]}]},
                         "5 distinct prompts of 6"),
            "patterns and criterion": (patterns_file(criterion="c"), "score by one of them"),
            "neither": ({"model": "m", "prompts": [{"prompt": f"ask {n}"} for n in range(5)]}, "nothing scores it"),
            "a bad pattern": ({"model": "m", "prompts": [{"prompt": "x", "must": ["("]}]}, "does not compile"),
            "patterns no list": ({"model": "m", "prompts": [{"prompt": "x", "must": "best"}]}, "not a list of patterns"),
            "a misspelt key": ({"model": "m", "prompts": [{**row, "must-not": ["z"]}]}, "holds 'must-not'"),
            "a misspelt top key": (judge_file(judge="j"), "holds 'judge'"),
            "judge_model alone": (patterns_file(judge_model="j"), "needs a `criterion`"),
            "blank criterion": (judge_file(criterion=" "), "`criterion` is not a text"),
            "a prompt read as an option": ({"model": "m", "prompts": [{**row, "prompt": "--help"}]}, "starts with '-'"),
            "a NUL": ({"model": "m", "prompts": [{**row, "prompt": "a\0b"}]}, "no command line takes"),
            "a lone surrogate": ({"model": "m", "prompts": [{**row, "prompt": "a\ud800"}]}, "no command line takes"),
            "a prompt that is no object": ({"model": "m", "prompts": ["x"]}, "is not an object"),
        }
        for name, (content, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(bh.BehaviourError, message):
                self.load(content)
        with self.assertRaisesRegex(bh.BehaviourError, "does not read"):
            bh.load_eval(self.root / "gone.json")

    def test_the_first_eval_file_loads(self):
        found = bh.load_eval(FOLDER / "behaviour/design-best-first.json")
        self.assertEqual(8, len(found["prompts"]))
        self.assertIn("more complete solution", found["criterion"])
        for row in found["prompts"]:
            self.assertTrue(row["prompt"].endswith("COST: <how long it takes to build>."), row)


class Score(unittest.TestCase):
    def test_the_sign_test(self):
        for better, worse, chance, passes in ((5, 0, 0.03125, True), (6, 1, 0.0625, False), (4, 0, 0.0625, False),
                                              (7, 1, 9 / 256, True), (0, 0, 1, False), (0, 5, 1, False)):
            with self.subTest(better=better, worse=worse):
                self.assertEqual(chance, bh.chance_of(better, worse))
                self.assertEqual(passes, bh.chance_of(better, worse) <= bh.ALPHA)

    def test_the_judge_needs_both_orders(self):
        # The installed answer is A first and B second.
        cases = {("B", "A"): "better", ("A", "B"): "worse", ("A", "A"): "same", ("B", "B"): "same",
                 ("SAME", "SAME"): "same", ("B", "SAME"): "same", ("SAME", "B"): "same"}
        for (forward, swapped), want in cases.items():
            with self.subTest(forward=forward, swapped=swapped):
                self.assertEqual(want, bh.by_judge(forward, swapped)[0])

    def test_patterns_count_must_and_must_not(self):
        row = bh.eval_prompt(1, {"prompt": "x", "must": ["^best"], "must_not": ["days"]}, False)
        self.assertEqual("better", bh.by_patterns(row, "three days", "ok\nBEST: two hours")[0])
        self.assertEqual("worse", bh.by_patterns(row, "best", "best in days")[0])
        self.assertEqual("same", bh.by_patterns(row, "best in days", "none")[0])


class Runs(Fixture):
    def answer(self, call):
        if call.judge:
            return "B" if call.prompt.index("installed says") < call.prompt.index("candidate says") else "A"
        return "installed says" if call.system == ARMS[0] else "candidate says best"

    def test_no_run_without_max_runs_and_the_count_is_named(self):
        store = self.store()
        for content, message in ((patterns_file(), "10 answers and 0 judge replies.*--max-runs 10"),
                                 (judge_file(), "10 answers and 10 judge replies.*--max-runs 20")):
            for allowed in (0, 9):
                with self.subTest(message=message, allowed=allowed), \
                        self.assertRaisesRegex(bh.BehaviourError, message):
                    bh.behaviour(self.load(content), ARMS, store, allowed, self.runner(self.answer))
        self.assertEqual([], self.asked)

    def test_a_judged_run_then_a_second_one_that_asks_nothing(self):
        found, store = self.load(judge_file()), self.store()
        beats, report = bh.behaviour(found, ARMS, store, 20, self.runner(self.answer))
        self.assertTrue(beats, report)
        self.assertIn("better on 5, same on 0, worse on 0 of 5 prompts, p=0.031: beats the installed prompt", report)
        self.assertIn("model runs now: 20", report)
        self.assertIn("tokens, judge: input 10", report)
        self.assertEqual(20, len(self.asked))
        for call in self.asked:
            if call.judge:
                self.assertIn("Which is better?", call.system)
                self.assertNotIn("rules", call.system + call.prompt)
        again, second = bh.behaviour(found, ARMS, store, 0, self.runner(self.answer))
        self.assertTrue(again)
        self.assertIn("model runs now: 0", second)
        self.assertEqual(20, len(self.asked))

    def test_a_pattern_run_that_changes_nothing_is_not_shown_to_beat(self):
        beats, report = bh.behaviour(self.load(patterns_file()), ARMS, self.store(), 10,
                                     self.runner(lambda call: "the best"))
        self.assertFalse(beats)
        self.assertIn("same on 5, worse on 0 of 5 prompts, p=1.000: not shown to beat the installed prompt", report)

    def test_equal_answers_make_one_judge_run(self):
        # Both orders are then the same call, so it is asked once.
        bh.behaviour(self.load(judge_file()), ARMS, self.store(), 20,
                     self.runner(lambda call: "SAME" if call.judge else "one text"))
        self.assertEqual(15, len(self.asked))

    def test_a_failed_run_keeps_the_finished_answers(self):
        found, store = self.load(patterns_file()), self.store()

        def reply(call):
            if call.prompt == "ask 4" and call.system == ARMS[1]:
                raise bh.BehaviourError("the stub broke")
            return self.answer(call)

        with self.assertRaisesRegex(bh.BehaviourError, "1 of 10 model runs failed.*the stub broke\n9 finished"):
            bh.behaviour(found, ARMS, store, 10, self.runner(reply))
        self.assertEqual(10, len(self.asked))
        beats, report = bh.behaviour(found, ARMS, store, 1, self.runner(self.answer))
        self.assertTrue(beats)
        self.assertIn("model runs now: 1", report)

    def test_a_fourth_word_is_an_error_and_is_not_kept(self):
        found, store = self.load(judge_file()), self.store()
        with self.assertRaisesRegex(bh.BehaviourError, "not A, B or SAME"):
            bh.behaviour(found, ARMS, store, 20, self.runner(lambda call: "Both" if call.judge else self.answer(call)))
        self.assertEqual(10, len(list(store.folder.glob("*.json"))))

    def test_a_broken_record_is_named_not_scored_or_asked_again(self):
        found, store = self.load(patterns_file()), self.store()
        bh.behaviour(found, ARMS, store, 10, self.runner(self.answer))
        record = next(store.folder.glob("*.json"))
        for content in ("", "[]", '{"answer": " ", "tokens": {}}', '{"answer": "x", "tokens": {"a": "1"}}'):
            record.write_text(content)
            with self.subTest(content), self.assertRaisesRegex(bh.BehaviourError, "no recorded reply"):
                bh.behaviour(found, ARMS, store, 10, self.runner(self.answer))
        self.assertEqual(10, len(self.asked))

    def test_a_reply_is_kept_per_tool_and_the_old_claude_keys_stay(self):
        # sha256 of ["m", "p", "s"]: replies recorded before --target existed are paid for.
        self.assertEqual("d82d77fc2344dddb", bh.Call("m", "p", "s").key()[:16])
        self.assertEqual(5, len({bh.Call("m", "p", "s", tool=tool).key() for tool in bh.TOOLS}))

    def test_another_tool_answers_and_claude_judges(self):
        found = {**self.load(judge_file()), "tool": "codex", "model": "x"}
        beats, report = bh.behaviour(found, ARMS, self.store(), 20, self.runner(self.answer))
        self.assertTrue(beats, report)
        self.assertIn("answers: codex, model x", report)
        self.assertEqual({(False, "codex", "x"), (True, "claude", "m")},
                         {(call.judge, call.tool, call.model) for call in self.asked})

    def test_a_tool_that_reports_no_tokens_is_named_so(self):
        self.assertEqual("tokens, installed: not reported", bh.token_line("installed", [{"tokens": {}}]))

    def test_a_second_run_at_once_is_refused(self):
        store = self.store()
        self.assertEqual(0o700, store.folder.stat().st_mode & 0o777)
        with self.assertRaisesRegex(bh.BehaviourError, "another behaviour run"):
            bh.Store(store.folder)


STUB = """#!/bin/sh
# Files per call: its argv, its stdin, its folder and the system text it was given.
at=$(mktemp "$STUB_LOG/call.XXXXXX")
for word in "$@"; do printf '%s\\n' "$word"; done > "$at"
cat > "$at.stdin"
printf '%s|%s|%s\\n' "$(ls -A | wc -l | tr -d ' ')" "$(wc -c < "$at.stdin" | tr -d ' ')" "$OTEL_RESOURCE_ATTRIBUTES" > "$at.env"
for last in "$@"; do :; done
cp "$last" "$at.system"
[ -z "${STUB_SLEEP:-}" ] || { sleep "$STUB_SLEEP" & echo $! > "$at.child"; wait; }
if grep -q "$STUB_BEST" "$last"; then answer=best; else answer=${STUB_ELSE:-plain}; fi
printf '{"result": "%s", "is_error": %s, "usage": {"input_tokens": 1, "cache_creation_input_tokens": 2, "cache_read_input_tokens": 3, "output_tokens": 4}}' "$answer" "${STUB_ERROR:-false}"
"""


#: Each tool's stub prints what the real one printed for a recorded run (sd:16887). It files its argv, the
#: names in its folder, the files in its config home, and the instructions file it was given.
TOOL_STUB = """#!/bin/sh
at=$(mktemp "$STUB_LOG/call.XXXXXX")
for word in "$@"; do printf '%s\\n' "$word"; done > "$at"
case ${0##*/} in
  codex) home=$CODEX_HOME file=AGENTS.md ;;
  gemini) home=$GEMINI_CLI_HOME/.gemini file=GEMINI.md ;;
  copilot) home=$COPILOT_HOME file=copilot-instructions.md ;;
  opencode) home=$XDG_CONFIG_HOME/opencode file=AGENTS.md ;;
esac
cp "$home/$file" "$at.system"
printf '%s|%s|%s\\n' "$(ls -A | wc -l | tr -d ' ')" "$(wc -c | tr -d ' ')" "$(ls -A "$home" | tr '\\n' ' ')" > "$at.env"
for name in config.json settings.json opencode.json; do [ ! -f "$home/$name" ] || cp "$home/$name" "$at.$name"; done
# A tool renews its sign-in: the write must reach the real file.
[ ! -f "$home/auth.json" ] || echo renewed > "$home/auth.json"
if grep -q "$STUB_BEST" "$home/$file"; then answer=best; else answer=plain; fi
case ${STUB_BAD:-} in
  exit) echo "bad key"; exit 1 ;;
  empty) exit 0 ;;
  text) echo "no JSON"; exit 0 ;;
esac
case ${0##*/} in
  codex) cat <<EOF
{"type":"thread.started","thread_id":"t"}
{"type":"item.completed","item":{"id":"item_0","type":"error","message":"a warning","severity":"warning"}}
{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"a first word"}}
{"type":"item.completed","item":{"id":"item_2","type":"agent_message","text":"$answer"}}
{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"cache_write_input_tokens":0,"output_tokens":7}}
EOF
  ;;
  gemini) echo '{"response": "'$answer'", "stats": {"models": {"m": {"tokens": {"input": 60, "prompt": 100, "candidates": 5, "cached": 40, "thoughts": 2}}}}}' ;;
  copilot) echo "$answer" ;;
  opencode) cat <<EOF
{"type":"step_start","part":{"type":"step-start"}}
{"type":"text","part":{"type":"text","text":"${answer%??}"}}
{"type":"text","part":{"type":"text","text":"${answer#${answer%??}}"}}
{"type":"step_finish","part":{"type":"step-finish","tokens":{"input":60,"output":5,"reasoning":2,"cache":{"read":40,"write":0}}}}
EOF
  ;;
esac
"""


class Entrypoint(Fixture):
    """The real agent-prompt.sh in a copied component, with a stub claude."""

    def setUp(self):
        super().setUp()
        self.component = self.root / "component"
        shutil.copytree(FOLDER, self.component, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(FOLDER.parent / "lib", self.root / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.log, stubs = self.root / "log", self.root / "stubs"
        for folder in (self.log, stubs, self.root / "tmp"):
            folder.mkdir()
        (stubs / "claude").write_text(STUB)
        (stubs / "claude").chmod(0o755)
        for name in ("codex", "gemini", "copilot", "opencode"):
            (stubs / name).write_text(TOOL_STUB)
            (stubs / name).chmod(0o755)
        home = self.root / "home"
        self.installed = home / ".claude/CLAUDE.md"
        self.installed.parent.mkdir(parents=True)
        self.extra = self.root / "config/agent-prompt/behaviour-extra"
        self.extra.parent.mkdir(parents=True)
        self.env = {"PATH": f"{stubs}:{os.environ['PATH']}", "HOME": str(home), "TMPDIR": str(self.root / "tmp"),
                    "SYSTEM_TOOLS_CONFIG": str(self.root / "config"), "XDG_STATE_HOME": str(self.root / "state"),
                    "AGENT_PROMPT_STATE": str(self.root / "hashes"), "STUB_LOG": str(self.log),
                    "STUB_BEST": "Lead with the whole solution"}
        self.installed.write_bytes(b"# By hand\n\n" + self.block() + b"\n\n# Machine\n\ncaf\xe9\n")
        self.file.write_text(json.dumps(patterns_file()))

    def block(self):
        shared, own = ((self.component / "prompt" / name).read_bytes() for name in ("shared.md", "claude-only.md"))
        notice = next(line for line in (self.component / "agent-prompt.sh").read_bytes().splitlines()
                      if line.startswith(b"GENERATED="))[len(b'GENERATED="'):-1]
        return b"<!-- shared-prompt:start -->\n" + notice + b"\n" + shared + b"\n" + own + b"<!-- shared-prompt:end -->"

    def change_prompt(self):
        shared = self.component / "prompt/shared.md"
        shared.write_bytes(shared.read_bytes() + b"Lead with the whole solution.\n")

    def run_verb(self, *args, expected, **env):
        done = subprocess.run(["/bin/sh", str(self.component / "agent-prompt.sh"), "behaviour", *map(str, args)],
                              env={**self.env, **env}, capture_output=True, text=True, timeout=180)
        self.assertEqual(expected, done.returncode, done.stdout + done.stderr)
        self.assertEqual([], list((self.root / "tmp").iterdir()), "a temp folder was left")
        return done

    def calls(self, suffix=""):
        return [path.read_bytes() for path in self.log.glob("call.??????" + suffix)]

    def test_equal_prompts_exit_3(self):
        self.assertIn("nothing to compare", self.run_verb(self.file, "--max-runs", 10, expected=3).stdout)
        self.assertEqual([], self.calls())

    def test_the_runs_their_argv_and_the_exit_codes(self):
        self.change_prompt()
        before = self.installed.read_bytes()
        self.assertIn("--max-runs 10 asks for them", self.run_verb(self.file, expected=1).stderr)
        self.assertEqual([], self.calls())
        done = self.run_verb(self.file, "--max-runs", "10", expected=0, OTEL_RESOURCE_ATTRIBUTES="host.name=hub")
        self.assertIn("beats the installed prompt", done.stdout)
        self.assertIn("tokens, candidate: input 5, cache_creation_input 10, cache_read_input 15, output 20", done.stdout)
        calls = [call.decode().splitlines() for call in self.calls()]
        self.assertEqual(10, len(calls))
        for argv in calls:
            self.assertRegex(argv.pop(1), r"^ask \d$")
            self.assertTrue(argv.pop().endswith("/system.md"))
            self.assertEqual(["-p", "--model", "m", "--safe-mode", "--restricted", "--tools", "",
                              "--no-session-persistence", "--output-format", "json", "--append-system-prompt-file"], argv)
        self.assertEqual({b"0|0|host.name=hub,openinference.project.name=agent-prompt-behaviour\n"},
                         set(self.calls(".env")))
        # The candidate is the file `refresh --apply` leaves, and the check wrote neither.
        self.assertEqual(before, self.installed.read_bytes())
        arms = {before, before.replace(before[before.index(b"<!-- shared"):before.index(b"<!-- shared-prompt:end")],
                                       self.block()[:-len(b"<!-- shared-prompt:end -->")])}
        self.assertEqual(arms, set(self.calls(".system")))
        # The reply changed for no prompt: not shown to beat.
        other = json.dumps({**patterns_file(), "model": "n"})
        self.file.write_text(other)
        self.run_verb(self.file, "--max-runs", "10", expected=2, STUB_ELSE="best")
        # Recorded, so no stub is asked.
        self.run_verb(self.file, expected=2, STUB_ERROR="true")
        self.assertEqual(20, len(self.calls()))

    def test_the_judge_reads_the_answers_on_stdin_never_on_argv(self):
        # Other processes can read argv, and an answer can hold private rules.
        self.change_prompt()
        self.file.write_text(json.dumps(judge_file(judge_model="j")))
        done = self.run_verb(self.file, "--max-runs", "20", expected=1, STUB_ELSE="private-answer")
        self.assertIn("the judge replied 'private-answer'", done.stderr)
        for call in self.calls():
            self.assertNotIn(b"private-answer", call)
        judged = [path for path in self.log.glob("call.??????") if b"\n--system-prompt-file\n" in path.read_bytes()]
        self.assertTrue(judged)
        for path in judged:
            argv = path.read_text().splitlines()
            self.assertTrue(argv.pop().endswith("/system.md"))
            self.assertEqual(["-p", "--model", "j", "--safe-mode", "--restricted", "--tools", "",
                              "--no-session-persistence", "--output-format", "json", "--system-prompt-file"], argv)
            request = Path(f"{path}.stdin").read_text()
            self.assertRegex(request, r"<request>\nask \d\n</request>")
            self.assertIn("\nprivate-answer\n</answer_", request)
            self.assertNotIn("Lead with the whole solution", request + Path(f"{path}.system").read_text())

    def test_a_model_error_exits_1(self):
        self.change_prompt()
        done = self.run_verb(self.file, "--max-runs", "10", expected=1, STUB_ERROR="true")
        self.assertIn("no answer", done.stderr)
        self.assertEqual("", done.stdout)

    def test_a_project_the_caller_names_stays(self):
        self.change_prompt()
        named = "a=b,openinference.project.name=mine"
        self.run_verb(self.file, "--max-runs", "10", expected=0, OTEL_RESOURCE_ATTRIBUTES=named)
        self.assertEqual({f"0|0|{named}\n".encode()}, set(self.calls(".env")))

    TARGETS = {"codex": ".codex/AGENTS.md", "gemini": ".gemini/GEMINI.md",
               "copilot": ".copilot/copilot-instructions.md", "opencode": ".config/opencode/AGENTS.md"}

    def install(self, tool):
        """The tool's target file, with the block this checkout renders for it and hand-written text."""
        shared = (self.component / "prompt/shared.md").read_bytes()
        whole = self.block()
        target = self.root / "home" / self.TARGETS[tool]
        target.parent.mkdir(parents=True, exist_ok=True)
        start = whole[:whole.index(shared)]
        target.write_bytes(b"# By hand\n\n" + start + shared + b"<!-- shared-prompt:end -->\n\ncaf\xe9\n")
        return target

    def test_each_other_target_gets_its_own_file_in_a_home_of_its_own(self):
        # A claude-only extra must not reach another tool.
        self.extra.write_text("#!/bin/sh\necho '# Claude hook text'\n")
        self.extra.chmod(0o755)
        before = {tool: self.install(tool) for tool in self.TARGETS}
        before = {tool: (path, path.read_bytes()) for tool, path in before.items()}
        self.change_prompt()
        tokens = "input 300, cache_creation_input 0, cache_read_input 200, output 35"
        want = {
            "codex": (["exec", "--model", "m2", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                       "--skip-git-repo-check", "--sandbox", "read-only", "--json"], "AGENTS.md ", tokens),
            "gemini": (["--model", "m2", "--output-format", "json", "--skip-trust", "--extensions", "none"],
                       "GEMINI.md settings.json ", tokens),
            "copilot": (["--model", "m2", "--silent", "--no-color", "--no-auto-update", "--disable-builtin-mcps",
                         "--no-ask-user", "--available-tools=ask_user"], "copilot-instructions.md ", "not reported"),
            "opencode": (["run", "--standalone", "--archived", "--title", "agent-prompt behaviour", "--format", "json",
                          "--model", "m2"], "AGENTS.md opencode.json ", tokens),
        }
        for tool, (argv, files, counted) in want.items():
            with self.subTest(tool):
                for old in self.log.iterdir():
                    old.unlink()
                done = self.run_verb(self.file, "--target", tool, "--model", "m2", "--max-runs", "10", expected=0)
                self.assertIn("beats the installed prompt", done.stdout)
                self.assertIn(f"answers: {tool}, model m2", done.stdout)
                self.assertIn(f"tokens, candidate: {counted}\n", done.stdout)
                calls = [call.decode().splitlines() for call in self.calls()]
                self.assertEqual(10, len(calls))
                for call in calls:
                    self.assertEqual(argv, call[:len(argv)])
                    self.assertRegex("\n".join(call[len(argv):]), r"(?:^|\n)ask \d$")
                    self.assertNotIn("whole solution", "\n".join(call))
                # An empty folder, nothing on stdin, and no file of the real home but the sign-in.
                self.assertEqual({f"0|0|{files}\n".encode()}, set(self.calls(".env")))
                path, installed = before[tool]
                self.assertEqual(installed, path.read_bytes())
                candidate = installed.replace(b"<!-- shared-prompt:end -->",
                                              b"Lead with the whole solution.\n<!-- shared-prompt:end -->")
                self.assertEqual({installed, candidate}, set(self.calls(".system")))
                # Recorded under this tool alone.
                self.run_verb(self.file, "--target", tool, "--model", "m2", expected=0, STUB_BAD="exit")
        self.assertIn("10 answers", self.run_verb(self.file, expected=1).stderr)

    def test_the_sign_in_is_linked_and_a_renewed_one_reaches_the_real_file(self):
        target = self.install("codex")
        (target.parent / "auth.json").write_text("old")
        (target.parent / "config.toml").write_text("model = 'x'")
        (self.install("copilot").parent / "config.json").write_text('{"user": "operator"}')
        self.change_prompt()
        self.run_verb(self.file, "--target", "codex", "--model", "m", "--max-runs", "10", expected=0)
        self.assertEqual({b"0|0|AGENTS.md auth.json \n"}, set(self.calls(".env")))
        self.assertEqual("renewed\n", (target.parent / "auth.json").read_text())
        self.run_verb(self.file, "--target", "copilot", "--model", "m", "--max-runs", "10", expected=0)
        self.assertEqual({b'{"user": "operator"}'}, set(self.calls(".config.json")))

    def test_gemini_keeps_only_the_sign_in_and_privacy_settings(self):
        home = self.install("gemini").parent
        self.change_prompt()
        kept = {"security": {"auth": {"selectedType": "oauth-personal"}}, "privacy": {"usageStatisticsEnabled": False}}
        (home / "settings.json").write_text(json.dumps({**kept, "mcpServers": {"x": {"command": "x"}}, "hooks": {}}))
        (home / "oauth_creds.json").write_text("{}")
        args = (self.file, "--target", "gemini", "--model", "m", "--max-runs", "10")
        self.run_verb(*args, expected=0)
        self.assertEqual({b"0|0|GEMINI.md oauth_creds.json settings.json \n"}, set(self.calls(".env")))
        for text in self.calls(".settings.json"):
            given = json.loads(text)
            self.assertEqual(kept, {name: given[name] for name in kept})
            self.assertEqual([], given["tools"]["core"])
            self.assertNotIn("mcpServers", given)
        asked = len(self.calls())
        self.file.write_text(json.dumps(patterns_file(6)))
        for bad in ("{ // a comment\n}", "[]"):
            (home / "settings.json").write_text(bad)
            with self.subTest(bad):
                self.assertIn("settings.json is not a JSON object", self.run_verb(*args, expected=1).stderr)
        self.assertEqual(asked, len(self.calls()))

    def test_opencode_has_no_tools(self):
        self.install("opencode")
        self.change_prompt()
        self.run_verb(self.file, "--target", "opencode", "--model", "p/m", "--max-runs", "10", expected=0)
        for text in self.calls(".opencode.json"):
            self.assertEqual([{"action": "*", "resource": "*", "effect": "deny"}], json.loads(text)["permissions"])

    def test_a_tool_with_no_answer_exits_1_and_keeps_nothing(self):
        for tool in self.TARGETS:
            self.install(tool)
        self.change_prompt()
        for tool in self.TARGETS:
            for bad in ("exit", "empty", "text"):
                if (tool, bad) == ("copilot", "text"):
                    continue  # its answer is plain text
                with self.subTest(tool=tool, bad=bad):
                    done = self.run_verb(self.file, "--target", tool, "--model", "m", "--max-runs", "10",
                                         expected=1, STUB_BAD=bad)
                    self.assertIn(f"the {tool} run exited {int(bad == 'exit')} with no answer", done.stderr)
                    if bad == "exit":
                        self.assertIn("bad key", done.stderr)
        self.assertEqual([], list((self.root / "state").rglob("*.json")))

    def test_bad_targets_and_a_missing_model_exit_1(self):
        self.install("codex")
        for args, message in ((("--target", "codex"), "--target codex needs --model"),
                              (("--target", "cursor", "--model", "m"), "unknown target 'cursor'"),
                              (("--target", ".*", "--model", "m"), "unknown target '.*'"),
                              (("--target",), "unknown target ''"),
                              (("--target", "codex", "--model=-x"), "`--model` starts with '-'"),
                              (("--target=gemini", "--model", "m"), ".gemini/GEMINI.md does not exist")):
            with self.subTest(args=args):
                self.assertIn(message, self.run_verb(self.file, *args, expected=1).stderr)
        self.assertEqual([], self.calls())

    def test_extras_reach_both_arms_once(self):
        self.change_prompt()
        self.extra.write_text(f"#!/bin/sh\necho ran >> '{self.root}/ran'\necho '# Mode rules'\n")
        self.extra.chmod(0o755)
        self.run_verb(self.file, "--max-runs", "10", expected=0)
        systems = self.calls(".system")
        self.assertEqual(10, len(systems))
        for text in systems:
            self.assertTrue(text.endswith(b"caf\xe9\n\n# Mode rules\n"), text[-60:])
        self.assertEqual("ran\n", (self.root / "ran").read_text())

    def test_extras_that_fail_or_cannot_run_stop_the_check(self):
        self.change_prompt()
        self.extra.write_text("#!/bin/sh\nexit 7\n")
        self.assertIn("is not executable", self.run_verb(self.file, "--max-runs", "10", expected=1).stderr)
        self.extra.chmod(0o755)
        self.assertIn("behaviour-extra exited 7", self.run_verb(self.file, "--max-runs", "10", expected=1).stderr)
        self.assertEqual([], self.calls())

    def test_the_example_prints_nothing(self):
        example = FOLDER / "behaviour-extra.example"
        done = subprocess.run([str(example)], capture_output=True, timeout=30)
        self.assertEqual((0, b"", b""), (done.returncode, done.stdout, done.stderr))

    def test_bad_arguments_and_targets_exit_1(self):
        for args, message in (((), "required: file"), ((self.file, "--max-runs", "x"), "invalid int"),
                              ((self.file, "--max-runs", "-1"), "less than 0"), ((self.file, "--max-run", "5"), "usage"),
                              ((self.root / "gone.json",), "does not read")):
            with self.subTest(args=args):
                self.assertIn(message, self.run_verb(*args, expected=1).stderr)
        self.installed.write_text("no block\n")
        self.assertIn("no managed block", self.run_verb(self.file, expected=1).stderr)
        self.installed.unlink()
        self.assertIn("does not exist", self.run_verb(self.file, expected=1).stderr)

    def test_help_lists_the_verb(self):
        done = self.run_verb("--help", expected=0)
        self.assertIn("behaviour FILE [--target TOOL --model NAME] [--max-runs N]", done.stdout)
        self.assertIn("p <= 0.05", done.stdout)


class Processes(Fixture):
    """A run that is stopped leaves no model process behind."""

    def setUp(self):
        super().setUp()
        stub = self.root / "claude"
        stub.write_text(STUB)
        stub.chmod(0o755)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(PATH=f"{self.root}:{saved['PATH']}", STUB_LOG=str(self.root), STUB_SLEEP="60",
                          STUB_BEST="x", TMPDIR=str(self.root))

    def children(self):
        return [int(text) for path in self.root.glob("call.??????.child") if (text := path.read_text())]

    def assert_gone(self, pids):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            left = []
            for pid in pids:
                try:
                    os.kill(pid, 0)
                    left.append(pid)
                except ProcessLookupError:
                    pass
            if not left:
                return
            time.sleep(0.05)
        self.fail(f"still running: {left}")

    def test_a_timeout_ends_the_whole_group(self):
        self.addCleanup(setattr, bh, "RUN_SECONDS", bh.RUN_SECONDS)
        bh.RUN_SECONDS = 6
        with self.assertRaisesRegex(bh.BehaviourError, "did not finish in 6 s"):
            bh.ask_model(bh.Call("m", "p", "s"), self.root)
        self.assertTrue(self.children())
        self.assert_gone(self.children())

    def test_a_term_ends_every_run(self):
        self.load(patterns_file())
        for name in ("installed", "candidate", "extra"):
            (self.root / name).write_text(name)
        run = subprocess.Popen([sys.executable, str(FOLDER / "behaviour.py"), str(self.file), "--max-runs", "10",
                                "--installed", str(self.root / "installed"), "--candidate", str(self.root / "candidate"),
                                "--extra", str(self.root / "extra"), "--store", str(self.root / "store"),
                                "--home", str(self.root)])
        self.addCleanup(run.wait)
        self.addCleanup(run.kill)
        end = time.monotonic() + 60
        while len(self.children()) < bh.AT_ONCE and time.monotonic() < end:
            time.sleep(0.05)
        pids = self.children()
        self.assertEqual(bh.AT_ONCE, len(pids))
        run.send_signal(signal.SIGTERM)
        self.assertEqual(128 + signal.SIGTERM, run.wait(timeout=60))
        self.assert_gone(pids)
        self.assertEqual(bh.AT_ONCE, len(self.children()), "a new run started after the TERM")


if __name__ == "__main__":
    unittest.main()
