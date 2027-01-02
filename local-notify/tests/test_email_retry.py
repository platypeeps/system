"""The email channel against a stub workspace-mcp that fails on purpose.

workspace-mcp sometimes accepts `initialize` and then never answers the
`notifications/initialized` call that follows (two lost mails on 2026-09-27,
eight `failed channels: email` lines in the cron logs before that). notify.sh
opens a fresh session and tries again when the session setup fails, and never
repeats the send itself, which might already have gone out.

Real curl against a local HTTP stub; the stub answers 500 where the server
hung, so the tests are fast.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NOTIFY = Path(__file__).resolve().parent.parent / "notify.sh"


SENT = "Email sent! Message ID: abc123"
LABELS = "Found 2 labels:\n  \u2022 Bills (ID: Label_1)\n  \u2022 !Followup (ID: Label_22)"
COMPACT = {"separators": (",", ":")}


def said(text, error=False, **style):
    """A reply with the tool's TEXT, as json.dumps writes it: with spaces."""
    return lambda request: json.dumps(
        {"jsonrpc": "2.0", "id": request,
         "result": {"content": [{"type": "text", "text": text}], "isError": error}}, **style).encode()


def stream(reply, end="\r\n"):
    """REPLY as server-sent events, after a notification of the server's own."""
    note = b'{"jsonrpc":"2.0","method":"notifications/message","params":{"data":"working"}}'
    return lambda request: b"".join(
        b"event: message" + end.encode() + b"data: " + data + 2 * end.encode()
        for data in (note, reply(request)))


class Stub:
    """Counts each MCP method and fails the first `fail_initialized` confirms.

    `replies` maps a tool to what it answers: a function of the request id
    that returns the body's bytes."""

    def __init__(self, fail_initialized=0, fail_send=False, cut_send=False, replies=None,
                 fail_initialize=0, close_status=200):
        self.replies = {"send_gmail_message": said(SENT), "list_gmail_labels": said(LABELS),
                        "modify_gmail_message_labels": said("Labels updated"), **(replies or {})}
        self.added = []
        self.opened, self.closed = [], []
        #: What a close answers; None never answers.
        self.close_status = close_status
        self.fail_initialize = fail_initialize
        self.over = threading.Event()
        self.fail_initialized = fail_initialized
        self.fail_send = fail_send
        self.calls = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_DELETE(self):
                stub.closed.append(self.headers["mcp-session-id"])
                if stub.close_status is None:
                    stub.over.wait(30)
                    return
                self.send_response(stub.close_status)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = body.get("method")
                name = body.get("params", {}).get("name", "")
                stub.calls.append(name or method)
                if method == "notifications/initialized" and stub.fail_initialized:
                    stub.fail_initialized -= 1
                    self.send_response(500)
                    self.end_headers()
                    return
                if name == "send_gmail_message" and stub.fail_send:
                    self.send_response(500)
                    self.end_headers()
                    return
                failing = method == "initialize" and stub.fail_initialize > 0
                stub.fail_initialize -= failing
                self.send_response(500 if failing else 200)
                if method == "initialize":
                    stub.opened.append(f"s{len(stub.calls)}")
                    self.send_header("mcp-session-id", stub.opened[-1])
                if name == "send_gmail_message" and cut_send:
                    self.send_header("Content-Length", "9999")
                self.end_headers()
                if method == "tools/call":
                    if name == "modify_gmail_message_labels":
                        stub.added.append(body["params"]["arguments"])
                    self.wfile.write(stub.replies[name](body["id"]))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp"

    def close(self):
        self.over.set()
        self.server.shutdown()
        self.server.server_close()


class EmailRetryTest(unittest.TestCase):
    def send(self, stub, *options, recipient="operator@example.test"):
        env = {
            "HOME": os.environ.get("HOME", "/tmp"),
            "PATH": os.environ["PATH"],
            "EMAIL_FROM": "sender@example.com",
            "WORKSPACE_MCP_URL": stub.url,
            "NOTIFY_MCP_RETRY_WAIT": "0",
        }
        # An empty config directory, so a real <config>/notify/.env cannot
        # supply the recipient (or anything else) behind the test's back.
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        env["SYSTEM_TOOLS_CONFIG"] = str(folder / "config")
        script = NOTIFY
        if recipient:
            env["NOTIFY_EMAIL_TO"] = recipient
        return subprocess.run(["sh", str(script), "-t", "t", "-c", "email", *options, "body"],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def stub(self, **kw):
        stub = Stub(**kw)
        self.addCleanup(stub.close)
        return stub

    def test_a_clean_session_sends_once(self):
        stub = self.stub()
        done = self.send(stub)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(stub.calls, ["initialize", "notifications/initialized",
                                      "send_gmail_message"])

    def test_a_failed_session_setup_is_retried_in_a_fresh_session(self):
        stub = self.stub(fail_initialized=2)
        done = self.send(stub)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(stub.calls.count("initialize"), 3)
        self.assertEqual(stub.calls.count("send_gmail_message"), 1)
        self.assertIn("retrying", done.stderr)

    def test_three_failed_setups_fail_the_channel_without_sending(self):
        stub = self.stub(fail_initialized=3)
        done = self.send(stub)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(stub.calls.count("initialize"), 3)
        self.assertNotIn("send_gmail_message", stub.calls)
        self.assertIn("failed channels: email", done.stderr)

    def test_a_failed_send_is_never_repeated(self):
        # The send may have reached Gmail before it failed; a retry could
        # deliver the same mail twice.
        stub = self.stub(fail_send=True)
        done = self.send(stub)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(stub.calls.count("send_gmail_message"), 1)
        self.assertEqual(stub.calls.count("initialize"), 1)

    def test_every_way_to_write_a_success_counts_as_sent(self):
        bare = {"content": [{"type": "text", "text": SENT}]}
        shapes = {
            "compact": said(SENT, **COMPACT),
            "spaced": said(SENT),
            "indented": said(SENT, indent=2),
            "stream": stream(said(SENT, **COMPACT)),
            "spaced stream": stream(said(SENT), end="\n"),
            "stream with U+2028": stream(said(SENT + " \u2028 done", ensure_ascii=False)),
            "lone surrogate": said(SENT + " \ud800"),
            "no isError": lambda request: json.dumps({"id": request, "result": bare}).encode(),
        }
        for shape, reply in shapes.items():
            with self.subTest(shape):
                stub = self.stub(replies={"send_gmail_message": reply})
                done = self.send(stub)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(stub.calls.count("send_gmail_message"), 1)

    def test_a_reply_that_is_no_success_fails_and_is_not_sent_again(self):
        def raw(text):
            return lambda request: text.replace("ID", str(request)).encode()
        shapes = {
            "the tool failed: quota": said("quota", error=True),
            # The words of a success inside a failure's text.
            'the tool failed: "isError":false': said('"isError":false', error=True),
            "the tool failed: stream": stream(said("stream", error=True)),
            "error: ": raw('{"id": ID, "error": {"code": -32602, "message": "bad"}}'),
            '"gone"': raw('{"id": "server-error", "error": {"code": -32600, "message": "gone"}}'),
            "unknown: empty": raw(""),
            "unknown: <html>": raw("<html>"),
            "unknown: []": raw("[]"),
            "unknown: {\"id\": 99": raw('{"id": 99, "result": {"content": [], "isError": false}}'),
            '"isError": "false"': raw('{"id": ID, "result": {"content": [], "isError": "false"}}'),
            '"content": "x"': raw('{"id": ID, "result": {"content": "x", "isError": false}}'),
            '"result": null': raw('{"id": ID, "result": null}'),
            '{"id": 2, "result": {"con': raw('{"id": ID, "result": {"con'),
        }
        for reason, reply in shapes.items():
            with self.subTest(reason):
                stub = self.stub(replies={"send_gmail_message": reply})
                done = self.send(stub)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("failed channels: email", done.stderr)
                self.assertIn(reason, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertEqual(stub.calls.count("send_gmail_message"), 1)

    def test_a_whole_reply_on_a_cut_connection_counts_as_sent(self):
        stub = self.stub(cut_send=True)
        done = self.send(stub)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(stub.calls.count("send_gmail_message"), 1)

    def test_a_followup_is_labelled_by_the_id_the_mailbox_gives(self):
        for shape, wrap in {"json": lambda r: r, "stream": stream}.items():
            with self.subTest(shape):
                stub = self.stub(replies={"send_gmail_message": wrap(said(SENT)),
                                          "list_gmail_labels": wrap(said(LABELS)),
                                          "modify_gmail_message_labels": wrap(said("ok"))})
                done = self.send(stub, "-F")
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual([(a["message_id"], a["add_label_ids"]) for a in stub.added],
                                 [("abc123", ["Label_22", "IMPORTANT", "INBOX"])])

    def test_a_value_on_two_data_lines_is_read_whole(self):
        """sd:16853: one CRLF counted as the blank line that ends an event."""
        for end in ("\r\n", "\n", "\r"):
            with self.subTest(end=end):
                def split(request, end=end):
                    event = stream(said(SENT), end)(request)
                    return event.replace(b', "result"', b"," + end.encode() + b'data: "result"')
                stub = self.stub(replies={"send_gmail_message": split})
                done = self.send(stub)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(stub.calls.count("send_gmail_message"), 1)

    def test_only_the_label_with_the_exact_name_is_picked(self):
        """sd:16853: a name that ends in the label's, or holds its line."""
        others = ("  \u2022 Work/!Followup (ID: Label_7)\n  \u2022 Old !Followup (ID: Label_8)\n"
                  "  \u2022 !Followup (ID: Label_9) (ID: Label_10)")
        for listed, picked in ((others, []), (f"{others}\n  \u2022 !Followup (ID: Label_22)", ["Label_22"])):
            with self.subTest(picked=picked):
                stub = self.stub(replies={"list_gmail_labels": said(listed)})
                done = self.send(stub, "-F")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual([a["add_label_ids"] for a in stub.added],
                                 [[*picked, "IMPORTANT", "INBOX"]])

    def test_a_labelling_error_leaves_the_mail_sent(self):
        for tool, warning in {"list_gmail_labels": "not found in this mailbox",
                              "modify_gmail_message_labels": "sent, but labelling failed"}.items():
            for shape, reply in {"refused": said("no", error=True), "malformed": lambda _: b"<html>"}.items():
                with self.subTest(tool=tool, shape=shape):
                    stub = self.stub(replies={tool: reply})
                    done = self.send(stub, "-F")
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn(warning, done.stderr)
                    self.assertEqual(stub.calls.count("send_gmail_message"), 1)

    def test_every_session_opened_is_closed_once(self):
        """sd:16719: each mail left its session open in the server."""
        refused = {"send_gmail_message": said("quota", error=True)}
        for why, code, options, setup in (
                ("sent", 0, (), {}),
                ("labelled", 0, ("-F",), {}),
                ("labelling refused", 0, ("-F",),
                 {"replies": {"modify_gmail_message_labels": said("no", error=True)}}),
                ("refused", 1, (), {"replies": refused}),
                ("send failed", 1, (), {"fail_send": True}),
                ("initialize failed after its header", 0, (), {"fail_initialize": 2}),
                ("initialized failed", 1, (), {"fail_initialized": 3})):
            with self.subTest(why):
                stub = self.stub(**setup)
                done = self.send(stub, *options)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(stub.closed, stub.opened)
                self.assertLessEqual(stub.calls.count("send_gmail_message"), 1)

    def test_a_close_that_fails_changes_nothing(self):
        for status in (405, 501, None):
            for code, replies in ((0, {}), (1, {"send_gmail_message": said("no", error=True)})):
                with self.subTest(status=status, code=code):
                    stub = self.stub(close_status=status, replies=replies)
                    done = self.send(stub)
                    self.assertEqual(done.returncode, code, done.stderr)
                    self.assertNotIn("curl", done.stderr)
                    self.assertEqual(stub.calls.count("send_gmail_message"), 1)
                    self.assertEqual(stub.closed, stub.opened)

    def test_an_unset_recipient_fails_the_channel_by_name_without_sending(self):
        stub = self.stub()
        done = self.send(stub, recipient=None)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("NOTIFY_EMAIL_TO not set", done.stderr)
        self.assertEqual(stub.calls, [])


if __name__ == "__main__":
    unittest.main()
