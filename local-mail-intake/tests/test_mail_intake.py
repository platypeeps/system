"""Tests for local-mail-intake.

None of these touch the network. The server's replies are prose with fields
embedded rather than JSON, so the parsers are the part most likely to break
when the server changes, and they are tested against captured samples of the
real format.
"""

import fcntl
import io
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mail_intake as mi  # noqa: E402


SEARCH_SAMPLE = """Found 3 messages matching 'x':

\U0001F4E7 MESSAGES:
  1. Message ID: aaa1
     Web Link: https://mail.google.com/mail/u/0/#all/aaa1
     Thread ID: t1
     Thread Link: https://mail.google.com/mail/u/0/#all/t1

  2. Message ID: aaa2
     Web Link: https://mail.google.com/mail/u/0/#all/aaa2
     Thread ID: t1
     Thread Link: https://mail.google.com/mail/u/0/#all/t1

  3. Message ID: bbb1
     Web Link: https://mail.google.com/mail/u/0/#all/bbb1
     Thread ID: t2
     Thread Link: https://mail.google.com/mail/u/0/#all/t2

\U0001F4C4 PAGINATION: To get the next page, call search_gmail_messages again with page_token='TOK123'
"""

METADATA_SAMPLE = """Retrieved 2 messages:

Message ID: aaa2
Subject: Re: Meeting follow up - Action Items
From: Pat Quimby <pat.quimby@example.net>
Date: Sat, 19 Sep 2026 10:22:10 -0600
Message-ID: <7F4F@mail.example.net>
To: Sam Roe <sam.roe@example.net>
Cc: Lee <lee@example.org>, Example Board <board@example.org>
Web Link: https://mail.google.com/mail/u/0/#all/aaa2

---

Message ID: bbb1
Subject: Weed Control Service Confirmation
From: Acme Grounds Inc <mail@acme.example>
Date: 18 Sep 2026 17:09:59 -0500
Message-ID: <2026@mail.acme.example>
To: board@example.org
Cc: [not present in Gmail response]
Web Link: https://mail.google.com/mail/u/0/#all/bbb1
"""

CONF = (
    "account|owner@example.com\n"
    "me|owner@example.com\n"
    "alias|board|board@example.org\n"
    "alias|committee|committee@example.org\n"
    "window|21\n"
)


def config() -> mi.Config:
    parsed, problems = mi.parse_config(CONF)
    assert not problems, problems
    return parsed


class TestParsers(unittest.TestCase):
    def test_search_pairs_messages_to_threads(self):
        self.assertEqual(
            mi.parse_search(SEARCH_SAMPLE),
            [("aaa1", "t1"), ("aaa2", "t1"), ("bbb1", "t2")],
        )

    def test_metadata_blocks(self):
        blocks = mi.parse_metadata(METADATA_SAMPLE)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["Subject"], "Re: Meeting follow up - Action Items")
        self.assertEqual(blocks[0]["From"], "Pat Quimby <pat.quimby@example.net>")
        self.assertIn("board@example.org", blocks[0]["Cc"])

    def test_absent_cc_is_not_an_address(self):
        blocks = mi.parse_metadata(METADATA_SAMPLE)
        self.assertEqual(mi.addresses(blocks[1]["Cc"]), set())

    def test_display_name_falls_back_to_the_address(self):
        self.assertEqual(mi.display_name("Pat Quimby <pat.quimby@example.net>"), "Pat Quimby")
        self.assertEqual(mi.display_name("bare@example.com"), "bare@example.com")

    def test_date_without_a_weekday_still_parses(self):
        self.assertIsNotNone(mi.when("18 Sep 2026 17:09:59 -0500"))


class TestAliasAttribution(unittest.TestCase):
    def setUp(self):
        self.config = config()

    def test_alias_found_in_cc(self):
        blocks = mi.parse_metadata(METADATA_SAMPLE)
        self.assertEqual(mi.alias_for(blocks[0], self.config.aliases), "board")

    def test_alias_found_in_to(self):
        blocks = mi.parse_metadata(METADATA_SAMPLE)
        self.assertEqual(mi.alias_for(blocks[1], self.config.aliases), "board")

    def test_mail_touching_no_alias_is_somebody_elses(self):
        self.assertEqual(
            mi.alias_for({"To": "a@b.com", "From": "c@d.com"}, self.config.aliases), "")


class TestWaitingOn(unittest.TestCase):
    def setUp(self):
        self.config = config()

    def message(self, sender: str) -> mi.Message:
        return mi.Message("m", "t", "s", "who", sender,
                          datetime(2026, 9, 19, tzinfo=timezone.utc), "board")

    def test_their_reply_leaves_it_with_you(self):
        self.assertEqual(mi.waiting_on(self.message("someone@else.com"), self.config), "you")

    def test_your_reply_leaves_it_with_them(self):
        self.assertEqual(mi.waiting_on(self.message("owner@example.com"), self.config), "them")

    def test_case_in_the_header_does_not_matter(self):
        self.assertEqual(mi.waiting_on(self.message("OWNER@example.com".lower()), self.config), "them")


class TestThreads(unittest.TestCase):
    def setUp(self):
        self.config = config()

    def make(self, mid, tid, day, sender="x@y.com"):
        return mi.Message(mid, tid, "subj", "Who", sender,
                          datetime(2026, 9, day, tzinfo=timezone.utc), "board")

    def test_latest_wins_within_a_thread(self):
        latest = mi.latest_per_thread([
            self.make("m1", "t1", 1), self.make("m3", "t1", 3), self.make("m2", "t1", 2)])
        self.assertEqual(latest["t1"].message_id, "m3")

    def test_a_thread_with_no_new_message_produces_no_row(self):
        latest = {"t1": self.make("m3", "t1", 3)}
        rows = mi.diff(latest, {"t1": "m3"}, self.config, "now")
        self.assertEqual(rows, [])

    def test_one_more_reply_produces_exactly_one_row(self):
        latest = {"t1": self.make("m4", "t1", 4)}
        rows = mi.diff(latest, {"t1": "m3"}, self.config, "now")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["message_id"], "m4")

    def test_direction_reflects_the_sender(self):
        latest = {"t1": self.make("m1", "t1", 1, sender="owner@example.com")}
        rows = mi.diff(latest, {}, self.config, "now")
        self.assertEqual(rows[0]["direction"], "sent")
        self.assertEqual(rows[0]["waiting_on"], "them")


class TestLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "mail-arrivals.csv"
        self.addCleanup(self.tmp.cleanup)

    def row(self, mid, at):
        return {"detected_at": at, "thread_id": "t" + mid, "message_id": mid,
                "alias": "board", "subject": "s", "who": "w", "direction": "received",
                "waiting_on": "you", "sent_at": at, "reported_at": ""}

    def test_appends_never_replace(self):
        mi.append_arrivals(self.log, [self.row("a", "2026-09-01T00:00:00+00:00")])
        mi.append_arrivals(self.log, [self.row("b", "2026-09-02T00:00:00+00:00")])
        self.assertEqual(len(mi.read_arrivals(self.log)), 2)

    def test_stamp_through_leaves_later_rows_pending(self):
        mi.append_arrivals(self.log, [self.row("a", "2026-09-01T00:00:00+00:00")])
        mi.append_arrivals(self.log, [self.row("b", "2026-09-09T00:00:00+00:00")])
        stamped = mi.stamp_arrivals(self.log, "2026-09-01T00:00:00+00:00", "now")
        self.assertEqual(stamped, 1)
        pending = [r["message_id"] for r in mi.read_arrivals(self.log)]
        self.assertEqual(pending, ["b"])

    def test_stamp_through_hours_ago_stamps_only_rows_past_todays_window(self):
        # hoa sd:14647: nothing stamped the log after the digest dropped mail (sd:4878), so
        # "undelivered" only grew. The daily job stamps what Today's 48-hour window has aged out.
        now = datetime.now(tz=timezone.utc).astimezone()
        old, recent = (now - timedelta(hours=72)).isoformat(timespec="seconds"), now.isoformat(timespec="seconds")
        mi.append_arrivals(self.log, [self.row("old", old), self.row("recent", recent)])
        state = self.log.parent
        (state / "threads.csv").write_text("thread_id\n", encoding="utf-8")
        out = io.StringIO()
        self.assertEqual(mi.main(["stamp", "--through", "48h"], {"MAIL_INTAKE_STATE": str(state)}, out), mi.EXIT_FOUND,
                         out.getvalue())
        self.assertEqual([r["message_id"] for r in mi.read_arrivals(self.log)], ["recent"])

    def test_stamp_compares_instants_not_text_across_a_daylight_saving_change(self):
        # Lead review: 09:30-06:00 is 08:30-07:00, after a 08:00-07:00 cutoff, yet sorts before it as text.
        mi.append_arrivals(self.log, [self.row("dst", "2026-11-01T09:30:00-06:00")])
        self.assertEqual(mi.stamp_arrivals(self.log, "2026-11-01T08:00:00-07:00", "now"), 0)
        self.assertEqual(mi.stamp_arrivals(self.log, "2026-11-01T09:00:00-07:00", "now"), 1)

    def test_stamp_through_refuses_a_value_that_is_neither_a_time_nor_hours(self):
        out = io.StringIO()
        self.assertEqual(mi.main(["stamp", "--through", "48x"], {"MAIL_INTAKE_STATE": str(self.log.parent)}, out), mi.EXIT_ERROR)
        self.assertIn("--through", out.getvalue())

    def test_stamped_rows_stay_in_the_history(self):
        mi.append_arrivals(self.log, [self.row("a", "2026-09-01T00:00:00+00:00")])
        mi.stamp_arrivals(self.log, "2026-12-01T00:00:00+00:00", "now")
        self.assertEqual(len(mi.read_arrivals(self.log)), 0)
        self.assertEqual(len(mi.read_arrivals(self.log, unreported_only=False)), 1)


class TestConfig(unittest.TestCase):
    def test_missing_me_is_refused(self):
        parsed, problems = mi.parse_config("account|a@b.com\nalias|x|y@z.com\n")
        self.assertIsNone(parsed)
        self.assertTrue(any("no me rows" in p for p in problems))

    def test_missing_alias_is_refused(self):
        parsed, problems = mi.parse_config("account|a@b.com\nme|a@b.com\n")
        self.assertIsNone(parsed)
        self.assertTrue(any("no alias rows" in p for p in problems))

    def test_the_account_always_counts_as_me(self):
        parsed, _ = mi.parse_config("account|a@b.com\nme|other@b.com\nalias|x|y@z.com\n")
        self.assertIn("a@b.com", parsed.me)


class TestConfigLocation(unittest.TestCase):
    """The conf names real addresses, so it lives in the config folder."""

    def status(self, environ):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as state:
            environ = dict(environ, MAIL_INTAKE_STATE=state,
                           WORKSPACE_MCP_URL="http://127.0.0.1:9/mcp")
            mi.main(["status"], environ=environ, out=out)
        return out.getvalue()

    def test_default_is_the_config_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = self.status({"SYSTEM_TOOLS_CONFIG": tmp})
        expected = Path(tmp) / "mail-intake" / "mail-intake.conf"
        self.assertIn(f"config : {expected}", output)
        self.assertIn("mail-intake.conf.example", output)

    def test_an_absent_conf_is_nothing_to_check(self):
        # sd:3552. Convention 6: 3, not 1, for a tool never configured.
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            code = mi.main(["status"], out=out, environ={
                "SYSTEM_TOOLS_CONFIG": tmp, "MAIL_INTAKE_STATE": state,
                "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
        self.assertEqual(code, mi.EXIT_NONE)

    def test_a_machine_that_never_ran_it_is_nothing_to_check(self):
        # sd:13940: the tracked config folder ships the conf everywhere; no state folder
        # means this machine never ran mail-intake, so an unreachable server is not broken.
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "mail-intake.conf"
            conf.write_text(CONF, encoding="utf-8")
            code = mi.main(["status"], out=out, environ={
                "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": str(Path(tmp) / "no-state"),
                "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
        self.assertEqual(code, mi.EXIT_NONE, out.getvalue())
        self.assertIn("never ran mail-intake", out.getvalue())

    def test_a_machine_that_ran_it_still_reports_an_unreachable_server(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            conf = Path(tmp) / "mail-intake.conf"
            conf.write_text(CONF, encoding="utf-8")
            code = mi.main(["status"], out=out, environ={
                "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": state,
                "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
        self.assertEqual(code, mi.EXIT_ERROR, out.getvalue())

    def test_a_fetch_that_never_reached_the_server_still_fails_status(self):
        # Review of sd:13940: a daily job whose fetch never reaches the server
        # wrote no state, so status read the machine as one that never ran
        # mail-intake and exited 3; the health sweep never saw the outage.
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "mail-intake.conf"
            conf.write_text(CONF, encoding="utf-8")
            environ = {"MAIL_INTAKE_CONFIG": str(conf),
                       "MAIL_INTAKE_STATE": str(Path(tmp) / "state"),
                       "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"}
            self.assertEqual(mi.main(["fetch"], out=io.StringIO(), environ=environ),
                             mi.EXIT_ERROR)
            out = io.StringIO()
            code = mi.main(["status"], out=out, environ=environ)
        self.assertEqual(code, mi.EXIT_ERROR, out.getvalue())
        self.assertIn("server : ERROR", out.getvalue())

    def test_a_peek_marks_nothing(self):
        # A dry run writes nothing, the state folder included.
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "mail-intake.conf"
            conf.write_text(CONF, encoding="utf-8")
            mi.main(["peek"], out=io.StringIO(), environ={
                "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": str(Path(tmp) / "state"),
                "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
            self.assertFalse((Path(tmp) / "state").exists())

    def test_a_reachable_server_with_no_finished_fetch_is_broken(self):
        # A state folder means a fetch started here; no threads file means
        # none finished, which is no healthy "nothing yet".
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            conf = Path(tmp) / "mail-intake.conf"
            conf.write_text(CONF, encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(mi.Mcp, "connect", return_value=None):
                code = mi.main(["status"], out=out, environ={
                    "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": state,
                    "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
        self.assertEqual(code, mi.EXIT_ERROR, out.getvalue())
        self.assertIn("none finished", out.getvalue())

    def test_an_unreadable_conf_is_broken(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            conf = Path(tmp) / "mail-intake.conf"
            conf.mkdir()  # reading a directory fails, but not with "absent"
            code = mi.main(["status"], out=out, environ={
                "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": state,
                "WORKSPACE_MCP_URL": "http://127.0.0.1:9/mcp"})
        self.assertEqual(code, mi.EXIT_ERROR)

    # A value pasted by mistake: it must not reach the first line, which
    # local-health-check copies into its report.
    PASTED = "PASTED-SECRET-x7Qm2"

    def first_line(self, conf_text=None, conf_dir=False, url="http://127.0.0.1:9/mcp"):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            conf = Path(tmp) / "mail-intake.conf"
            if conf_dir:
                conf.mkdir()
            else:
                conf.write_text(conf_text, encoding="utf-8")
            out = io.StringIO()
            code = mi.main(["status"], out=out, environ={
                "MAIL_INTAKE_CONFIG": str(conf), "MAIL_INTAKE_STATE": state,
                "WORKSPACE_MCP_URL": url})
        self.assertEqual(code, mi.EXIT_ERROR, out.getvalue())
        return out.getvalue().splitlines()[0], out.getvalue()

    def test_a_failed_status_leads_with_the_failed_check(self):
        """sd:13819. local-health-check alerts with status's first line;
        it named the config path, not the server that did not answer."""
        first, text = self.first_line(CONF)
        self.assertEqual("failed : server", first)
        self.assertIn("server : ERROR", text)

    def test_the_first_line_quotes_nothing_from_the_conf(self):
        """Review of sd:13819: every line that can lead a failed status,
        each with a pasted value, leads with the check's name alone."""
        cases = {
            "unreadable line": dict(conf_text=CONF + f"{self.PASTED}\n"),
            "unreadable conf": dict(conf_dir=True),
            "server error": dict(conf_text=CONF, url=f"http://127.0.0.1:9/mcp?key={self.PASTED}"),
        }
        wants = {"unreadable line": "failed : config", "unreadable conf": "failed : config",
                 "server error": "failed : server"}
        for case, kwargs in cases.items():
            with self.subTest(case=case):
                first, _ = self.first_line(**kwargs)
                self.assertEqual(wants[case], first)
                self.assertNotIn(self.PASTED, first)

    def test_the_variable_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "elsewhere.conf"
            conf.write_text(CONF, encoding="utf-8")
            output = self.status({"SYSTEM_TOOLS_CONFIG": tmp,
                                  "MAIL_INTAKE_CONFIG": str(conf)})
        self.assertIn(f"config : {conf}", output)
        self.assertNotIn("does not exist", output)

    def test_the_example_parses(self):
        example = Path(mi.__file__).resolve().parent / "mail-intake.conf.example"
        config, problems = mi.parse_config(example.read_text(encoding="utf-8"))
        self.assertEqual(problems, [])
        self.assertEqual(sorted(config.aliases), ["board", "committee"])


class TestNeverSends(unittest.TestCase):
    def test_only_read_tools_are_named_anywhere_in_the_module(self):
        """A send would be a rule violation, so it is asserted, not assumed."""
        source = (Path(__file__).resolve().parent.parent / "mail_intake.py").read_text(encoding="utf-8")
        for forbidden in ("send_gmail_message", "draft_gmail_message",
                          "modify_gmail_message_labels", "manage_gmail_filter"):
            self.assertNotIn(forbidden, source, f"{forbidden} must never appear here")
        self.assertIn("search_gmail_messages", source)
        self.assertIn("get_gmail_messages_content_batch", source)

    def test_bodies_are_never_requested(self):
        source = (Path(__file__).resolve().parent.parent / "mail_intake.py").read_text(encoding="utf-8")
        self.assertIn('"format": "metadata"', source)
        self.assertNotIn('"format": "full"', source)


THROTTLED_SAMPLE = """Retrieved 3 messages:

Message ID: aaa1
Subject: Good one
From: A <a@y.com>
Date: Fri, 18 Sep 2026 16:22:28 -0600
To: Example Board <board@x.com>

---

\u26a0\ufe0f Message bbb9: <HttpError 429 when requesting https://gmail.googleapis.com/gmail/v1/users/me/messages/bbb9?format=metadata returned "Too many concurrent requests for user.". Details: "[{'message': 'Too many concurrent requests for user.', 'reason': 'rateLimitExceeded'}]">

---

\u26a0\ufe0f Message ccc7: <HttpError 429 when requesting https://gmail.googleapis.com/gmail/v1/users/me/messages/ccc7?format=metadata returned "Too many concurrent requests for user.".>
"""


class TestThrottling(unittest.TestCase):
    """Gmail 429s an over-wide batch, and a dropped message is a false alarm.

    Measured on the real mailboxes: at a batch of 25 the server lost eight to
    fifteen of 104 messages per run, a different set each time. Each loss hid a
    thread, and the next run reported that thread as newly arrived.
    """

    def test_a_throttled_message_is_collected_not_ignored(self):
        self.assertEqual(mi.parse_failures(THROTTLED_SAMPLE), ["bbb9", "ccc7"])

    def test_a_throttled_block_yields_no_bogus_headers(self):
        blocks = mi.parse_metadata(THROTTLED_SAMPLE)
        self.assertEqual([b["Message ID"] for b in blocks], ["aaa1"])

    def test_a_clean_batch_reports_no_failures(self):
        self.assertEqual(mi.parse_failures(METADATA_SAMPLE), [])

    def test_the_batch_is_small_enough_that_gmail_answers(self):
        self.assertLessEqual(mi.BATCH, 10)


class TestStateSurvivesAPartialRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "threads.csv"
        self.config = config()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, mid, tid, day):
        return mi.Message(mid, tid, "subj", "Who", "x@y.com",
                          datetime(2026, 9, day, tzinfo=timezone.utc), "board")

    def test_a_thread_this_run_could_not_see_keeps_its_row(self):
        mi.write_threads(self.path, {"t1": self.make("m1", "t1", 1),
                                     "t2": self.make("m2", "t2", 2)}, "then")
        carry = mi.read_thread_rows(self.path)
        # t2 was throttled away: it is simply absent from this run's results.
        mi.write_threads(self.path, {"t1": self.make("m1", "t1", 1)}, "now", carry)
        self.assertEqual(sorted(mi.read_threads(self.path)), ["t1", "t2"])

    def test_a_thread_lost_to_a_429_is_not_reported_as_new_next_run(self):
        mi.write_threads(self.path, {"t1": self.make("m1", "t1", 1),
                                     "t2": self.make("m2", "t2", 2)}, "then")
        carry = mi.read_thread_rows(self.path)
        mi.write_threads(self.path, {"t1": self.make("m1", "t1", 1)}, "now", carry)
        # Next run sees t2 again, unchanged. It must produce no arrival.
        rows = mi.diff({"t2": self.make("m2", "t2", 2)},
                       mi.read_threads(self.path), self.config, "now")
        self.assertEqual(rows, [])

    def test_a_real_new_message_still_reports(self):
        mi.write_threads(self.path, {"t1": self.make("m1", "t1", 1)}, "then")
        carry = mi.read_thread_rows(self.path)
        mi.write_threads(self.path, {"t1": self.make("m5", "t1", 5)}, "now", carry)
        row = mi.read_thread_rows(self.path)["t1"]
        self.assertEqual(row[1], "m5")

    def test_an_arrival_that_cannot_be_written_leaves_its_thread_unrecorded(self):
        """sd:4191: a fetch writes the arrival before the thread state. A thread recorded without its arrival would
        never report it, and Today would keep showing the older arrival; unrecorded, the next fetch tries again."""
        state, conf = Path(self.tmp.name) / "state", Path(self.tmp.name) / "mail-intake.conf"
        conf.write_text(CONF, encoding="utf-8")
        mi.write_threads(state / "threads.csv", {"t1": self.make("m1", "t1", 1)}, "then")
        with mock.patch.object(mi, "gather", return_value=([self.make("m5", "t1", 5)], [])), \
                mock.patch.object(mi, "append_arrivals", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                mi.cmd_fetch(conf, state, "http://127.0.0.1:9/mcp", io.StringIO())
        self.assertEqual(mi.read_threads(state / "threads.csv"), {"t1": "m1"})


class TestAThreadNeverRollsBack(unittest.TestCase):
    """sd:16693. A throttled fetch saw only an older message, saved it over the
    newer one, and the next full fetch reported the newer one again."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.conf = Path(tmp.name) / "mail-intake.conf"
        self.conf.write_text(CONF, encoding="utf-8")

    def message(self, number, sender="x@y.com", sent_at="by number", mid=None):
        if sent_at == "by number":
            sent_at = datetime(2026, 9, number, tzinfo=timezone.utc)
        return mi.Message(mid or f"m{number}", "t1", "subj", "Who", sender, sent_at, "board")

    def fetch(self, *messages, throttled=(), verb=mi.cmd_fetch, **options):
        with mock.patch.object(mi, "gather", return_value=(list(messages), list(throttled))):
            return verb(self.conf, self.state, "http://127.0.0.1:9/mcp", io.StringIO(), **options)

    def arrivals(self):
        return [(r["message_id"], r["waiting_on"]) for r in mi.read_arrivals(self.state / "mail-arrivals.csv")]

    def test_only_the_new_reply_arrives_after_a_throttled_fetch(self):
        one, two = self.message(1), self.message(2, sender="owner@example.com")
        self.fetch(one, two)
        self.assertEqual(self.fetch(one, throttled=["m2"]), mi.EXIT_NONE)
        self.assertEqual(self.fetch(one, throttled=["m2"], dry_run=True), mi.EXIT_NONE)
        self.assertEqual(mi.read_threads(self.state / "threads.csv"), {"t1": "m2"})
        self.assertEqual(self.fetch(one, two), mi.EXIT_NONE)
        self.assertEqual(self.arrivals(), [])
        self.assertEqual(self.fetch(one, two, self.message(3)), mi.EXIT_FOUND)
        self.assertEqual(self.arrivals(), [("m3", "you")])

    def test_a_poll_that_gathered_before_a_newer_one_saved_is_stale(self):
        one, two, three = self.message(1), self.message(2), self.message(3, sender="owner@example.com")
        self.fetch(one)

        def gather(*_):
            # Another fetch runs whole between this one's read and its lock.
            with mock.patch.object(mi, "gather", return_value=([one, two, three], [])):
                mi.cmd_fetch(self.conf, self.state, "http://127.0.0.1:9/mcp", io.StringIO())
            return [one, two], []

        with mock.patch.object(mi, "gather", side_effect=gather):
            self.assertEqual(mi.cmd_fetch(self.conf, self.state, "http://127.0.0.1:9/mcp", io.StringIO()),
                             mi.EXIT_NONE)
        self.assertEqual(mi.read_threads(self.state / "threads.csv"), {"t1": "m3"})
        self.assertEqual(self.arrivals(), [("m3", "them")])

    def test_messages_of_one_second_or_no_date_keep_one_order(self):
        # Gmail's ids grow, so they settle what the Date header cannot; the fetch order, which a retry changes, never does.
        noon = datetime(2026, 9, 2, 12, tzinfo=timezone.utc)
        for sent_at in (noon, None):
            with self.subTest(sent_at=sent_at):
                (self.state / "threads.csv").unlink(missing_ok=True)
                (self.state / "mail-arrivals.csv").unlink(missing_ok=True)
                old, new = (self.message(2, sent_at=sent_at, mid=mid) for mid in ("ff", "100"))
                self.fetch(old)
                self.assertEqual(self.fetch(new, old), mi.EXIT_FOUND)
                self.assertEqual(self.fetch(old, new), mi.EXIT_NONE)
                self.assertEqual(self.fetch(old, throttled=["100"]), mi.EXIT_NONE)
                self.assertEqual(self.arrivals(), [("100", "you")])

    def test_a_wrong_clock_never_silences_a_later_reply(self):
        # Each fetch of the future-dated message renewed its seen_at, which then outranked the reply (sd:16693).
        now = datetime.now(tz=timezone.utc)
        future = self.message(1, sent_at=datetime(2099, 1, 1, tzinfo=timezone.utc))
        reply = self.message(2, sent_at=now - timedelta(minutes=5))
        slow = self.message(3, sent_at=now - timedelta(days=1))
        for gathered in ([future, reply], [reply]):
            with self.subTest(still_in_the_window=future in gathered):
                (self.state / "threads.csv").unlink(missing_ok=True)
                (self.state / "mail-arrivals.csv").unlink(missing_ok=True)
                self.fetch(future)
                self.assertEqual(self.fetch(future), mi.EXIT_NONE)
                self.assertEqual(self.fetch(*gathered), mi.EXIT_FOUND)
                self.assertEqual(self.fetch(*gathered), mi.EXIT_NONE)
                self.assertEqual(self.fetch(*gathered, slow), mi.EXIT_FOUND)
                self.assertEqual(self.arrivals(), [("m2", "you"), ("m3", "you")])


class TestStateLock(unittest.TestCase):
    """NEW (sd:8806). stamp rewrites the log whole, so a fetch appending
    meanwhile loses its rows. Both take one lock on the state folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.conf = Path(self.tmp.name) / "mail-intake.conf"
        self.conf.write_text(CONF, encoding="utf-8")
        self.state.mkdir()

    def message(self, mid, day):
        return mi.Message(mid, "t1", "subj", "Who", "x@y.com",
                          datetime(2026, 9, day, tzinfo=timezone.utc), "board")

    def held(self, run):
        with open(self.state / "intake.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            worker = threading.Thread(target=run)
            worker.start()
            time.sleep(0.5)
            self.assertTrue(worker.is_alive(), "ran while the lock was held")
            fcntl.flock(lock, fcntl.LOCK_UN)
        worker.join(10)
        self.assertFalse(worker.is_alive())

    def test_stamp_waits_for_the_lock(self):
        mi.write_threads(self.state / "threads.csv", {"t1": self.message("m1", 1)}, "then")
        mi.append_arrivals(self.state / "mail-arrivals.csv", [{
            "detected_at": "2026-09-01T00:00:00+00:00", "thread_id": "t1", "message_id": "m1",
            "alias": "board", "subject": "s", "who": "w", "direction": "received",
            "waiting_on": "you", "sent_at": "2026-09-01T00:00:00+00:00", "reported_at": ""}])
        self.held(lambda: mi.cmd_stamp(self.state, None, io.StringIO()))
        self.assertEqual([], mi.read_arrivals(self.state / "mail-arrivals.csv"))

    def test_fetch_waits_for_the_lock(self):
        mi.write_threads(self.state / "threads.csv", {"t1": self.message("m1", 1)}, "then")
        with mock.patch.object(mi, "gather", return_value=([self.message("m5", 5)], [])):
            self.held(lambda: mi.cmd_fetch(self.conf, self.state, "http://127.0.0.1:9/mcp", io.StringIO()))
        self.assertEqual(mi.read_threads(self.state / "threads.csv"), {"t1": "m5"})


if __name__ == "__main__":
    unittest.main()


class TestAQuietDayIsNotAnError(unittest.TestCase):
    """`report` and `stamp` with no arrivals log: 3 when fetch has run, 1 when not.

    The README's own contract is "0 something changed, 3 nothing to do, 1 a
    real error. A quiet day must be 3 and not 1." Both verbs returned 1 for an
    absent log, so a machine whose baseline run found nothing new ever since
    failed every report with advice to run the fetch it had already run.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def report(self):
        out = io.StringIO()
        return mi.cmd_report(self.state, out), out.getvalue()

    def stamp(self):
        out = io.StringIO()
        return mi.cmd_stamp(self.state, None, out), out.getvalue()

    def test_report_with_state_and_no_log_is_nothing_to_do(self):
        (self.state / "threads.csv").write_text("thread_id\n", encoding="utf-8")
        code, text = self.report()
        self.assertEqual(code, mi.EXIT_NONE)
        self.assertIn("nothing undelivered", text)

    def test_report_with_no_state_still_says_run_fetch(self):
        code, text = self.report()
        self.assertEqual(code, mi.EXIT_ERROR)
        self.assertIn("run fetch first", text)

    def test_stamp_with_state_and_no_log_is_nothing_to_do(self):
        (self.state / "threads.csv").write_text("thread_id\n", encoding="utf-8")
        code, text = self.stamp()
        self.assertEqual(code, mi.EXIT_NONE)
        self.assertIn("nothing to stamp", text)

    def test_stamp_with_no_state_still_says_run_fetch(self):
        code, text = self.stamp()
        self.assertEqual(code, mi.EXIT_ERROR)
        self.assertIn("run fetch first", text)


class TestReportKeepsArrivalOrder(unittest.TestCase):
    """The report asks no model: rows keep arrival order, unmarked (sd:13552)."""

    def test_rows_keep_arrival_order_and_no_asks_mark(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "threads.csv").write_text("thread_id\n", encoding="utf-8")
            mi.append_arrivals(state / "mail-arrivals.csv", [
                {"detected_at": "2026-09-19T08:00:00+00:00", "thread_id": t,
                 "message_id": m, "alias": "board", "subject": subject,
                 "who": "Operator", "direction": "received",
                 "waiting_on": "you", "sent_at": "2026-09-19T07:00:00+00:00",
                 "reported_at": ""}
                for m, t, subject in (("m1", "t1", "Minutes"),
                                      ("m2", "t2", "Please approve the fence"))])
            out = io.StringIO()
            self.assertEqual(mi.cmd_report(state, out), mi.EXIT_FOUND)
        text = out.getvalue()
        self.assertLess(text.index("Minutes"), text.index("Please approve"))
        self.assertNotIn("(asks)", text)
