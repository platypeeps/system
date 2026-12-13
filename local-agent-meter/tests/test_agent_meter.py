"""The collector's write: one `meter` row per provider per window in the
sd database, and no JSONL ledger line (sd:13554).

This drives `local-agent-meter/agent-meter.py`. A missing collector fails
rather than skipping.

The collector is driven as the job drives it, a subprocess with `--db`
and SYSTEM_TOOLS_CONFIG under a directory the test owns. Claude reads from a `cswap` the
test builds, Codex from a session log under a CODEX_HOME the test owns
(sd:9256 dropped codexbar).

The collector imports the pinned pack's sd_db (`SD_ACCEPTANCE_PACK`, else
`.ci/pack`): run this with `make test SUITE=agent-meter`, which fetches it.
"""

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import sd_db
from sd_db.migrate import initialise

SYSTEM = Path(__file__).resolve().parents[2]
SCRIPT = SYSTEM / "local-agent-meter/agent-meter.py"
#: The command pack checkout whose lib/ holds the sd_db the collector imports
#: (sd:3279), as the script names it.
PACK = Path(os.environ.get("SD_ACCEPTANCE_PACK")
            or Path(__file__).resolve().parents[2] / ".ci/pack")

#: The shipped file's two `start` entries on their two bills, which is what
#: the sampler names when it says `--provider claude` and `--provider codex`.
REGISTRY = """\
bills:
  anthropic: { cost: subscription }
  openai:    { cost: subscription }
providers:
  claude: { start: "claude -p",  vendor: anthropic, bill: anthropic, roles: [author, reviewer], reader: claude-json }
  codex:  { start: "codex exec", vendor: openai,    bill: openai,    roles: [author, reviewer], reader: codex-json }
roles:
  author:   [claude, codex]
  reviewer: [codex, claude]
"""

#: One Codex `token_count` event in the shape its rollout files hold:
#: the rate limits beside `info`, which carries what the ledger must not.
#: Its windows reset in 2100, so no run of these tests sees them reset.
CODEX_EVENT = {"timestamp": "2026-11-03T14:00:00.000Z", "type": "event_msg", "payload": {
    "type": "token_count",
    "info": {"cwd": "/Users/someone/example.test", "last_message": "who@example.test"},
    "rate_limits": {
        "limit_id": "codex", "plan_type": "pro",
        "primary": {"used_percent": 12.5, "window_minutes": 300, "resets_at": 4102444800},
        "secondary": {"used_percent": 23, "window_minutes": 10080, "resets_at": 4103049600},
        "credits": {"has_credits": False, "unlimited": False, "balance": None}}}}

#: A codexbar that leaves a mark: no meter path may call it (sd:9256).
CODEXBAR = """\
#!/bin/sh
touch "$CODEXBAR_MARK"
exit 1
"""

#: One `cswap list --json` answer in the live shape: per account its
#: number, email, organization and the seven-day window with its scoped
#: (per-model) windows. The email, organization name and UUID are what
#: the ledger must never hold.
CSWAP_LIST = {
    "schemaVersion": 1,
    "activeAccountNumber": 2,
    "accounts": [
        {"number": 1, "email": "first@example.test",
         "organizationName": "Example Org One",
         "organizationUuid": "00000000-0000-4000-8000-000000000001",
         "isOrganization": True, "active": False, "usageStatus": "ok",
         "usage": {
             "sevenDay": {"pct": 27.0, "resetsAt": "2026-11-03T18:00:00.222257+00:00",
                          "countdown": "3h 49m", "expectedPct": 97.7,
                          "aheadOfPace": False, "willLastToReset": True},
             "scoped": [{"pct": 5.0, "resetsAt": "2026-11-03T18:00:00+00:00",
                         "expectedPct": 97.7, "name": "Fable"}]},
         "usageFetchedAt": "2026-11-03T14:07:07Z", "usageAgeSeconds": 212.7},
        {"number": 2, "email": "second@example.test",
         "organizationName": "Example Org Two",
         "organizationUuid": "00000000-0000-4000-8000-000000000002",
         "isOrganization": True, "active": True, "usageStatus": "ok",
         "usage": {
             "sevenDay": {"pct": 67.0, "resetsAt": "2100-01-04T03:00:00+00:00",
                          "expectedPct": 92.3},
             "scoped": []},
         "usageFetchedAt": "2026-11-03T14:05:15Z"},
    ],
    "unclaimedCredentials": ["20260807T151943-000000000000-000000"],
}

#: Every value from the fixture that must stay out of the ledger.
PRIVATE = ("example.test", "Example Org", "00000000-0000-4000-8000",
           "20260807T151943")

CSWAP = """\
#!/bin/sh
# A cswap that answers `list --json` from a file.
[ "$1 $2" = "list --json" ] || { echo "unexpected: $*" >&2; exit 2; }
cat "$CSWAP_FIXTURE"
"""


def load_meter():
    """agent-meter.py as a module, for its pure helpers."""
    spec = importlib.util.spec_from_file_location("agent_meter", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MeterRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.bin = root / "bin"
        self.bin.mkdir()
        self.fixtures = root / "fixtures"
        self.fixtures.mkdir()
        self.codex_home = root / "codex"
        self.rollout = self.codex_home / "sessions/2026/11/03/rollout-2026-11-03T14-00-00-x.jsonl"
        self.rollout.parent.mkdir(parents=True)
        self.write_codex(CODEX_EVENT)
        self.executable(self.bin / "codexbar", CODEXBAR)
        self.executable(self.bin / "codex", "#!/bin/sh\nexit 1\n")
        self.cswap = root / "cswap-bin" / "cswap"
        self.cswap.parent.mkdir()
        self.executable(self.cswap, CSWAP)
        self.cswap_fixture = self.fixtures / "cswap.json"
        self.cswap_fixture.write_text(json.dumps(CSWAP_LIST), encoding="utf-8")
        # The config folder the retired ledger lived in; it must stay empty.
        self.config = root / "config"
        (self.config / "agent-meter").mkdir(parents=True)
        # A store as `sd db init` makes one, with the registry beside it as
        # the library reads it (`sd_db.registry.beside`). Seeding is the
        # library's, on the first sample through the writable connection.
        self.state = root / "state"
        self.state.mkdir()
        self.db = self.state / "sd.db"
        (self.state / "providers.yaml").write_text(REGISTRY, encoding="utf-8")
        initialise(self.db)

    def write_codex(self, event):
        self.rollout.write_text(json.dumps(event) + "\n" + json.dumps(
            {"timestamp": "2026-11-03T14:00:01.000Z", "type": "response_item",
             "payload": {"type": "message"}}) + "\n", encoding="utf-8")

    @staticmethod
    def executable(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def run_meter(self, *args, pythonpath=None, home=None, pack="", isolated=False, verb="record"):
        """`pack` is SD_PACK_ROOT; "" leaves the caller's, None removes it.
        `isolated` runs `python -I`, which drops PYTHONPATH and the cwd, so
        only the pack's lib/ and the interpreter's own packages can answer."""
        env = dict(os.environ)
        if home is not None:
            env["HOME"] = str(home)
        if pack is None:
            env.pop("SD_PACK_ROOT", None)
        elif pack != "":
            env["SD_PACK_ROOT"] = str(pack)
        env["SYSTEM_TOOLS_CONFIG"] = str(self.config)
        env.pop("AGENT_METER_FILE", None)
        env["PATH"] = os.pathsep.join([str(self.bin), env.get("PATH", "/usr/bin:/bin")])
        env["CODEXBAR_MARK"] = str(self.fixtures / "codexbar-called")
        env["CODEX_HOME"] = str(self.codex_home)
        # A codex whose app-server never answers: the rollout is the reading.
        env["CODEX_BIN"] = str(self.bin / "codex")
        # Never the real cswap under ~/.local/bin: its answer holds emails.
        env["CSWAP_BIN"] = str(self.cswap)
        env["CSWAP_FIXTURE"] = str(self.cswap_fixture)
        if pythonpath is not None:
            env["PYTHONPATH"] = pythonpath
        return subprocess.run(
            [sys.executable, *(["-I"] if isolated else []), str(SCRIPT), *([verb] if verb else []),
             "--timeout", "10", *args],
            capture_output=True, text=True, env=env, timeout=60,
        )

    @staticmethod
    def errors(done):
        """The run's `error <key>: <text>` lines, by key."""
        found = {}
        for line in done.stdout.splitlines():
            if line.startswith("agent-meter: error "):
                key, _, text = line[len("agent-meter: error "):].partition(": ")
                found[key] = text
        return found

    def meter_rows(self):
        connection = sd_db.connect(self.db, write=False)
        try:
            return [tuple(row) for row in connection.execute(
                "SELECT provider, bill, window_minutes, used_percent, timestamp, source, "
                "usd, tokens_in, tokens_out, build, pass, call_id "
                "FROM cost ORDER BY id"
            ).fetchall()]
        finally:
            connection.close()

    def test_a_reading_writes_no_ledger_file(self):
        """sd:13554: the JSONL ledger is retired; the rows are the record,
        even where a .env still names a ledger."""
        ledger = Path(self.tmp.name) / "ledger" / "meter.jsonl"
        ledger.parent.mkdir()
        (self.config / "agent-meter" / ".env").write_text(
            "AGENT_METER_FILE=%s\n" % ledger, encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(ledger.exists(), "a ledger line was appended")
        self.assertEqual(len(self.meter_rows()), 3)
        self.assertEqual(sorted(p.name for p in (self.config / "agent-meter").iterdir()),
                         [".env"])

    def test_a_reading_is_three_meter_rows_on_their_bills(self):
        """Claude's row is the active cswap account's seven days; Codex's
        two are its session log's windows."""
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("sd_db", self.errors(done))
        # Each row carries its reading's time, not the run's (sd:9256
        # review): cswap's fetch of the active account, Codex's event.
        fetched, event = "2026-11-03T14:05:15+00:00", "2026-11-03T14:00:00+00:00"
        self.assertEqual(
            self.meter_rows(),
            [("claude", "anthropic", 10080, 67.0, fetched, "meter") + (None,) * 6,
             ("codex", "openai", 300, 12.5, event, "meter") + (None,) * 6,
             ("codex", "openai", 10080, 23.0, event, "meter") + (None,) * 6],
        )
        self.assertIn("sd_db 3 rows", done.stdout)

    def test_a_future_stamped_event_is_skipped_and_logged_as_an_error(self):
        # sd:9499: one such event outranked every real reading for good.
        future = json.loads(json.dumps(CODEX_EVENT))
        future["timestamp"] = "2099-01-01T00:00:00.000Z"
        future["payload"]["rate_limits"]["primary"]["used_percent"] = 99.0
        self.rollout.write_text(json.dumps(CODEX_EVENT) + "\n" + json.dumps(future) + "\n",
                                encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.errors(done).get("usage.codex"),
                         "1 token_count event stamped after now, skipped")
        self.assertEqual({row[4] for row in self.meter_rows() if row[0] == "codex"},
                         {"2026-11-03T14:00:00+00:00"})

    def test_a_window_that_reset_after_its_reading_gets_no_row(self):
        # sd:9256 review: an idle Codex's old share was stamped as current.
        event = json.loads(json.dumps(CODEX_EVENT))
        event["payload"]["rate_limits"]["primary"]["resets_at"] = 1793700000
        self.write_codex(event)
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sd_db 2 rows, 1 stale", done.stdout)
        self.assertEqual([row[:3] for row in self.meter_rows()],
                         [("claude", "anthropic", 10080), ("codex", "openai", 10080)])

    def test_a_reading_already_stored_gets_no_second_row(self):
        # sd:9256 round 8: an idle Codex or a cached cswap reading carries
        # its own read time, and every run inserted the same rows again.
        self.assertEqual(self.run_meter("--db", str(self.db)).returncode, 0)
        event = json.loads(json.dumps(CODEX_EVENT))
        event["timestamp"] = "2026-11-03T15:00:00.000Z"
        self.write_codex(event)
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        # The repeat costs its own row only: Codex's new reading lands.
        self.assertIn("sd_db 2 rows, 1 seen", done.stdout)
        self.assertEqual([row[0] for row in self.meter_rows()], ["claude", "codex", "codex",
                                                                 "codex", "codex"])

    def test_deep_replies_cost_their_readings_not_the_run(self):
        # sd:9256 review: json.loads raised RecursionError on a reply
        # nested past its depth (200000 on 3.15), and the run wrote nothing.
        deep = "[" * 200000 + "]" * 200000
        self.cswap_fixture.write_text(deep, encoding="utf-8")
        self.rollout.write_text('{"type": "token_count", "rate_limits": %s}\n' % deep,
                                encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        errors = self.errors(done)
        self.assertEqual(errors["cswap"], "unparseable output")
        self.assertIn("usage.claude", errors)
        self.assertIn("usage.codex", errors)
        self.assertIn("sd_db 0 rows", done.stdout)
        self.assertEqual(self.meter_rows(), [])

    def test_a_cached_claude_week_that_reset_gets_no_row(self):
        # sd:9256 review: cswap's cached reading looked fresh.
        data = json.loads(json.dumps(CSWAP_LIST))
        data["accounts"][1]["usage"]["sevenDay"]["resetsAt"] = "2026-11-04T03:00:00+00:00"
        self.cswap_fixture.write_text(json.dumps(data), encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sd_db 2 rows, 1 stale", done.stdout)
        self.assertEqual([row[0] for row in self.meter_rows()], ["codex", "codex"])

    def test_no_meter_path_calls_codexbar(self):
        """sd:9256: done when no meter path calls codexbar."""
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.fixtures / "codexbar-called").exists())
        self.assertNotIn("codexbar", done.stdout)

    def test_the_scheduled_run_without_db_writes_to_the_store_under_home(self):
        """The job passes no `--db`, so `sd_db.connect(None)` picks
        `$HOME/.local/share/sd/sd.db` and its registry beside it. HOME here
        is a directory the test owns; PYTHONPATH names the library this
        suite imported, since a user site under the real HOME is not read."""
        home = Path(self.tmp.name) / "home"
        store = home / ".local/share/sd"
        store.mkdir(parents=True)
        (store / "providers.yaml").write_text(REGISTRY, encoding="utf-8")
        initialise(store / "sd.db")
        library = str(Path(sd_db.__file__).resolve().parents[1])
        done = self.run_meter(pythonpath=library, home=home)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("sd_db", self.errors(done))
        self.assertIn("sd_db 3 rows", done.stdout)
        self.db = store / "sd.db"
        self.assertEqual([row[:3] for row in self.meter_rows()],
                         [("claude", "anthropic", 10080),
                          ("codex", "openai", 300), ("codex", "openai", 10080)])

    def test_a_missing_database_is_an_error_line_and_exit_1(self):
        """sd:13554 review: the store is the reading's only record now."""
        gone = self.state / "elsewhere" / "sd.db"
        done = self.run_meter("--db", str(gone))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn("Traceback", done.stderr)
        error = self.errors(done)["sd_db"]
        self.assertIn("FileNotFoundError", error)
        self.assertIn(str(gone), error)
        self.assertIn("codex 12%/23%", done.stdout)
        self.assertEqual(self.meter_rows(), [])
        self.assertIn("sd_db ERR", done.stdout)

    def test_an_interpreter_without_sd_db_is_an_error_line(self):
        """`/opt/homebrew/bin/python3` cannot import `sd_db`; the job runs
        the pack's interpreter, and any other python3 must still read."""
        shadow = Path(self.tmp.name) / "shadow"
        shadow.mkdir()
        (shadow / "sd_db.py").write_text(
            "raise ImportError('no sd_db under this interpreter')\n", encoding="utf-8")
        # A pack with no lib/: the shadow on PYTHONPATH is all that answers.
        done = self.run_meter("--db", str(self.db), pythonpath=str(shadow),
                              pack=Path(self.tmp.name) / "no-pack")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(self.errors(done)["sd_db"],
                         "ImportError: no sd_db under this interpreter")
        self.assertEqual(self.meter_rows(), [])

    def stub_pack(self, root):
        """A pack whose lib/sd_db refuses to import, saying which pack it is."""
        lib = Path(root) / "lib/sd_db"
        lib.mkdir(parents=True)
        (lib / "__init__.py").write_text(
            "raise ImportError('the stub pack lib answered')\n", encoding="utf-8")
        return Path(root)

    def test_the_named_packs_lib_is_the_sd_db_the_collector_imports(self):
        """sd:3279: SD_PACK_ROOT's lib/ goes first, ahead of the copy that
        PYTHONPATH (and any site-packages) offers."""
        pack = self.stub_pack(Path(self.tmp.name) / "stub-pack")
        library = str(Path(sd_db.__file__).resolve().parents[1])
        done = self.run_meter("--db", str(self.db), pythonpath=library, pack=pack)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(self.errors(done)["sd_db"],
                         "ImportError: the stub pack lib answered")
        self.assertEqual(self.meter_rows(), [])

    def test_with_no_sd_pack_root_the_home_clone_is_the_pack(self):
        home = Path(self.tmp.name) / "home"
        self.stub_pack(home / "repos/platypeeps/sd-workflow")
        library = str(Path(sd_db.__file__).resolve().parents[1])
        done = self.run_meter("--db", str(self.db), pythonpath=library,
                              home=home, pack=None)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(self.errors(done)["sd_db"],
                         "ImportError: the stub pack lib answered")

    def test_an_isolated_interpreter_writes_the_rows_from_the_packs_lib(self):
        """The job's launch: no PYTHONPATH reaches it, so only the pack's
        lib/ can supply the rows' library."""
        pack = Path(self.tmp.name) / "real-pack"
        pack.mkdir()
        (pack / "lib").symlink_to(PACK / "lib")
        done = self.run_meter("--db", str(self.db), pack=pack, isolated=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("sd_db", self.errors(done))
        self.assertEqual(len(self.meter_rows()), 3)

    def test_the_ledger_flags_are_gone(self):
        """sd:13554: --out and --no-db named the retired ledger."""
        for flag in (["--out", str(Path(self.tmp.name) / "x.jsonl")], ["--no-db"]):
            with self.subTest(flag=flag[0]):
                done = self.run_meter(*flag)
                self.assertEqual(done.returncode, 2)
                self.assertIn("unrecognized arguments", done.stderr)

    def test_one_refused_window_costs_that_window_and_the_other_two_land(self):
        """A percentage a source reports outside 0..100 is refused by the
        library; the refusal is one error line and the run goes on."""
        event = json.loads(json.dumps(CODEX_EVENT))
        event["payload"]["rate_limits"]["primary"]["used_percent"] = 140
        self.write_codex(event)
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        errors = self.errors(done)
        self.assertIn("140", errors["sd_db.codex.primary"])
        self.assertNotIn("sd_db", errors)
        self.assertEqual([row[:3] for row in self.meter_rows()],
                         [("claude", "anthropic", 10080), ("codex", "openai", 10080)])
        self.assertIn("sd_db 2 rows, 1 refused", done.stdout)

    def test_a_reading_whose_every_window_is_refused_exits_1(self):
        """sd:13554 review: refused windows with none landing lose the
        whole reading, so the run is not a success."""
        event = json.loads(json.dumps(CODEX_EVENT))
        for limit in ("primary", "secondary"):
            event["payload"]["rate_limits"][limit]["used_percent"] = 140
        self.write_codex(event)
        self.cswap.unlink()
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("sd_db 0 rows, 2 refused", done.stdout)
        self.assertEqual(self.meter_rows(), [])

    def test_a_reading_already_stored_in_full_exits_0(self):
        """Nothing new is not a loss: every window was seen before."""
        self.assertEqual(self.run_meter("--db", str(self.db)).returncode, 0)
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("sd_db 0 rows, 3 seen", done.stdout)

    def test_no_provider_reading_writes_nothing_and_exits_0(self):
        """No reading is no loss: each failed read is its error line,
        and the 15-minute usage rows say the same."""
        self.cswap.unlink()
        self.rollout.unlink()
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("usage.codex", self.errors(done))

    def test_a_store_without_its_registry_is_one_top_level_error_and_no_row(self):
        """Only a `MeterRefused` is a per-window entry. A store with no
        `providers.yaml` beside it fails every sample for the same reason,
        which is not the window's: that is one `error sd_db`, the
        transaction rolls back and no row lands."""
        (self.state / "providers.yaml").unlink()
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn("Traceback", done.stderr)
        errors = self.errors(done)
        self.assertIn("providers.yaml", errors["sd_db"])
        self.assertEqual([key for key in errors if key.startswith("sd_db.")], [])
        self.assertEqual(self.meter_rows(), [])
        self.assertIn("sd_db ERR", done.stdout)

    def test_a_provider_that_did_not_read_gets_no_row(self):
        self.rollout.unlink()
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sd_db 1 rows", done.stdout)
        self.assertIn("usage.codex", self.errors(done))
        self.assertIn("codex ERR", done.stdout)
        self.assertEqual([row[0] for row in self.meter_rows()], ["claude"])

    def test_an_error_text_with_line_breaks_stays_one_bounded_line(self):
        """An error text is outside input: a line break in it cannot
        forge a second log line, and a long one is cut."""
        meter = load_meter()
        for text in ("a\nagent-meter: error sd_db: forged", "é\r\n\t" + "x" * 2000, "", 5):
            with self.subTest(text=str(text)[:20]):
                line = meter.error_line("usage.codex", text)
                self.assertEqual(line.splitlines(), [line] if line else [])
                self.assertTrue(line.startswith("agent-meter: error usage.codex: "))
                self.assertLessEqual(len(line), 600)

    # sd:7322: each cswap account, keyed by number, on every reading.

    def test_a_reading_counts_each_cswap_account(self):
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("cswap", self.errors(done))
        self.assertIn("cswap 2 accounts", done.stdout)

    def test_an_account_entry_keeps_only_its_whitelisted_fields(self):
        meter = load_meter()
        self.assertEqual([meter.account_entry(a) for a in CSWAP_LIST["accounts"]], [
            {"number": 1, "active": False, "status": "ok", "pct": 27.0,
             "resetsAt": "2026-11-03T18:00:00.222257+00:00", "expectedPct": 97.7,
             "scoped": {"Fable": 5.0}, "fetchedAt": "2026-11-03T14:07:07Z"},
            {"number": 2, "active": True, "status": "ok", "pct": 67.0,
             "resetsAt": "2100-01-04T03:00:00+00:00", "expectedPct": 92.3,
             "scoped": {}, "fetchedAt": "2026-11-03T14:05:15Z"},
        ])

    def test_a_cswap_alias_that_is_a_short_name_is_kept(self):
        """sd:9860: `cswap alias <num> <name>` labels an account; keep a
        short lower-case name, drop anything else (it may be an email)."""
        meter = load_meter()
        cases = [("work", "work"), ("x" * 65, None), (5, None), (None, None),
                 ("Operator", None), ("operator@example.test", None)]
        for alias, kept in cases:
            with self.subTest(alias=alias):
                account = json.loads(json.dumps(CSWAP_LIST["accounts"][0]))
                account["alias"] = alias
                entry = meter.account_entry(account)
                self.assertEqual(entry.get("alias"), kept)
                self.assertEqual("alias" in entry, kept is not None)

    def test_no_email_organization_or_uuid_reaches_the_output(self):
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        for value in PRIVATE:
            self.assertNotIn(value, done.stdout + done.stderr)

    def test_a_failing_cswap_is_an_error_line_without_its_output(self):
        """A failed list is unknown, not zero accounts; and its output,
        which may be the human list with emails, stays out of the log."""
        self.executable(self.cswap, "#!/bin/sh\n"
                        "echo '1 first@example.test Example Org One' >&2\nexit 1\n")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        errors = self.errors(done)
        self.assertEqual(errors["cswap"], "exit 1")
        self.assertIn("usage.claude", errors)
        self.assertNotIn("usage.codex", errors)
        self.assertIn("cswap ERR", done.stdout)
        self.assertEqual([row[0] for row in self.meter_rows()], ["codex", "codex"])
        for value in PRIVATE:
            self.assertNotIn(value, done.stdout + done.stderr)

    def test_unparseable_cswap_output_is_an_error_line_without_the_text(self):
        self.cswap_fixture.write_text("1 first@example.test Example Org One\n",
                                      encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.errors(done)["cswap"], "unparseable output")
        self.assertNotIn("example.test", done.stdout + done.stderr)

    def test_a_missing_cswap_is_an_error_line_and_exit_0(self):
        self.cswap.unlink()
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("cswap binary not found", self.errors(done)["cswap"])

    def test_an_account_without_a_number_fails_the_read_not_the_run(self):
        broken = json.loads(json.dumps(CSWAP_LIST))
        del broken["accounts"][1]["number"]
        self.cswap_fixture.write_text(json.dumps(broken), encoding="utf-8")
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("unexpected cswap shape", self.errors(done)["cswap"])
        self.assertNotIn("example.test", done.stdout + done.stderr)

    # sd:9256: a Codex event carries the session's text beside its limits.

    def test_no_codex_session_text_reaches_the_output(self):
        done = self.run_meter("--db", str(self.db))
        self.assertEqual(done.returncode, 0, done.stderr)
        for value in ("example.test", "/Users/someone", "plan_type"):
            self.assertNotIn(value, done.stdout + done.stderr)
        self.assertEqual([row[2] for row in self.meter_rows() if row[0] == "codex"],
                         [300, 10080])

    # Malformed values (review of 5295f10e).

    #: Values no pct, expectedPct or number may hold. NaN and Infinity
    #: are here because `json.loads` accepts them.
    EXTREME = ("27", True, False, float("nan"), float("inf"), float("-inf"),
               [], {}, [27], 10**400, -10**400)

    def test_a_malformed_cswap_value_is_an_error_line_not_a_reading(self):
        cases = [("accounts", v) for v in (5, "x", {}, None, [5], ["x"])]
        cases += [(field, v) for field in ("number", "pct", "expectedPct", "scoped")
                  for v in self.EXTREME]
        cases += [("number", 1.0), ("number", None), ("number", 0), ("number", -1),
                  ("number", 2**31), ("resetsAt", 5)]
        meter = load_meter()
        for field, value in cases:
            with self.subTest(field=field, value=value):
                reply = json.loads(json.dumps(CSWAP_LIST))
                if field == "accounts":
                    reply["accounts"] = value
                elif field == "number":
                    reply["accounts"][0]["number"] = value
                elif field == "scoped":
                    reply["accounts"][0]["usage"]["scoped"][0]["pct"] = value
                else:
                    reply["accounts"][0]["usage"]["sevenDay"][field] = value
                self.cswap_fixture.write_text(json.dumps(reply), encoding="utf-8")
                env = {"CSWAP_BIN": str(self.cswap), "CSWAP_FIXTURE": str(self.cswap_fixture)}
                with mock.patch.dict(os.environ, env):
                    accounts, error = meter.read_accounts(10)
                self.assertIsNone(accounts)
                self.assertIn("unexpected cswap shape", error)
                self.assertNotIn("example.test", error)

    def test_a_call_without_a_command_still_records_a_reading(self):
        """sd:11294 review: installed job copies call it with no command; they keep recording."""
        done = self.run_meter("--db", str(self.db), verb=None)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.meter_rows()), 3)

    def test_help_names_the_subcommands(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "--help"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("record", done.stdout)
        self.assertIn("usage providers", done.stdout)
        self.assertIn("status services", done.stdout)


if __name__ == "__main__":
    unittest.main()
