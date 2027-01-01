"""tool_updates.py (sd:16256) with stub npm, uv, cmake, go, pgrep and kev.sh, and real git checkouts.

HOME, the config folder and PATH's first entry are the test's. Each stub
installs or builds a copy that carries its version, so a test reads from the
copy in place which release is in use.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "tool_updates.py"
sys.path.insert(0, str(HERE.parent))
import tool_updates  # noqa: E402

# An MCP server; $FAKE/<version>.json holds what that release does.
SERVER = f"""#!{sys.executable}
import json, os, pathlib, sys, time
version = "@VERSION@"
fake = pathlib.Path(os.environ["FAKE"])
does = json.loads((fake / (version + ".json")).read_text())
with open(fake / "starts", "a") as log:
    print(version, *sys.argv[1:], os.environ.get("SERVER_KEY", "no key"), file=log)
print("starting up, not json")
folder = pathlib.Path(__file__).parents[2]
here = (True, folder.name)  # dies and hangs: everywhere, or only in the folder of that name
if does.get("writes"):  # its state, with a journal as sqlite keeps one
    state = folder / does["writes"]
    state.with_name("journal").touch()
    state.write_text(version)
    state.with_name("journal").unlink()
if does.get("dies") in here:
    print("SECRET-in-a-traceback", file=sys.stderr)
    sys.exit(3)
if does.get("hangs") in here:
    (fake / "pid").write_text(str(os.getpid()))
    time.sleep(60)
for line in sys.stdin:
    asked = json.loads(line)
    if "id" not in asked:
        continue
    if asked["method"] == "initialize":
        result = {{"protocolVersion": does.get("protocol", "2025-06-18"), "serverInfo": {{}}}}
    else:
        page = int(asked["params"].get("cursor", 0))
        result = {{"tools": [{{"name": does["tools"][page], "inputSchema": {{"type": "object"}}}}]}}
        if page + 1 < len(does["tools"]):
            result["nextCursor"] = str(page + 1)
        result = does.get("listed", result)
    print(json.dumps({{"jsonrpc": "2.0", "method": "notifications/message"}}), flush=True)
    print(json.dumps({{"jsonrpc": "2.0", "id": asked["id"], "result": result}}), flush=True)
"""

INSTALL = r"""
install() { # folder of the program, version
  mkdir -p "$1"
  sed "s/@VERSION@/$2/" "$FAKE/server" > "$1/example-mcp"
  chmod +x "$1/example-mcp"
}
"""
NPM = "#!/bin/sh\n" + INSTALL + r"""
echo "npm $*" >> "$FAKE/calls"
case "$1" in
  view) cat "$FAKE/latest.json" ;;
  install)
    [ ! -e "$FAKE/npm_fails" ] || { echo "npm error code E404" >&2; exit 1; }
    for last in "$@"; do :; done
    install node_modules/.bin "${last##*@}"
    mkdir -p "node_modules/${last%@*}"
    echo "{\"version\": \"${last##*@}\"}" > "node_modules/${last%@*}/package.json" ;;
esac
"""
UV = "#!/bin/sh\n" + INSTALL + r"""
echo "uv $*" >> "$FAKE/calls"
case "$1 $2" in
  "pip list")
    case "$*" in
      *--outdated*) cat "$FAKE/outdated.json" ;;
      *) echo '[{"name": "example-mcp", "version": "1.0.0"}, {"name": "mcp", "version": "1.0"}]' ;;
    esac ;;
  "pip freeze") # 1.1.0 needs mcp-core where 1.0.0 needed mcp
    case "$*" in
      *.tool-updates/*) printf 'example-mcp==1.1.0\nmcp-core==2.0\n' ;;
      *) printf 'example-mcp==1.0.0\nmcp==1.0\npip==26.0\n'; cat "$FAKE/also" 2>/dev/null || : ;;
    esac ;;
  "pip compile")
    for last in "$@"; do :; done
    [ "$(cat "$last")" = "example-mcp==1.0.0" ] && printf 'example-mcp==1.0.0\nmcp==1.3\n' ;;
  "venv --relocatable") mkdir -p "$5/bin"; echo "version_info = $4.1" > "$5/pyvenv.cfg" ;;
  "pip install") install "$(dirname "$4")" "${5##*=}" ;;
  "sync --extra") [ ! -e "$FAKE/sync_fails" ] || { echo "error: no wheel" >&2; exit 2; } ;;
esac
"""
# The agent serves what the checkout held at its last agent-install.
KEV = r"""#!/bin/sh
echo "kev $1" >> "$FAKE/calls"
KEV_DIR="$HOME/.local/share/system/kev"
case "$1" in
  install) git -C "$KEV_DIR" pull -q --ff-only && cd "$KEV_DIR" && uv sync --extra serve ;;
  agent-install) cat "$KEV_DIR/server" > "$FAKE/kev_code" ;;
  status) code=$(cat "$FAKE/kev_code" 2>/dev/null || echo 3); echo "kev: says $code"; exit "$code" ;;
esac
"""
# llama-server is LLAMA below, with the checkout's commit or $FAKE/commit's.
CMAKE = r"""#!/bin/sh
echo "cmake $*" >> "$FAKE/calls"
case "$1" in
  -B) mkdir -p "$2/bin" ;;
  --build)
    [ ! -e "$FAKE/build_fails" ] || { echo "main.cpp:1: error: no such thing" >&2; exit 2; }
    commit=$(cat "$FAKE/commit" 2>/dev/null || git rev-parse --short=9 HEAD)
    sed "s/@COMMIT@/$commit/" "$FAKE/llama-server" > "$2/bin/llama-server"
    cp "$FAKE/devices" "$2/bin/devices"
    [ ! -e "$FAKE/needs" ] || cp "$FAKE/needs" "$2/bin/needs"
    [ ! -e "$FAKE/notes" ] || cp "$FAKE/notes" "$2/bin/notes"
    [ ! -e "$FAKE/helps" ] || { mkdir "$2/bin/helps"; echo made > "$2/bin/helps/made"; }
    chmod +x "$2/bin/llama-server" ;;
esac
"""
# A `needs` file beside it names the folder it runs in, as an rpath does.
LLAMA = r"""#!/bin/sh
here=$(dirname "$0")
if [ -e "$here/needs" ] && [ "$(basename "$here")" != "$(cat "$here/needs")" ]; then
  echo "Library not loaded" >&2
  exit 134
fi
case "$1" in
  --version) echo "version: 1.2.0 (build 7, commit @COMMIT@)" >&2 ;;
  --list-devices) echo "Available devices:"; cat "$here/devices" ;;
esac
"""
GO = r"""#!/bin/sh
echo "go $*" >> "$FAKE/calls"
case "$1" in
  test) [ ! -e test_fails ] || { echo "--- FAIL: TestReview (0.00s)"; echo "    review_test.go:7: broken"; exit 1; } ;;
  build) printf '#!/bin/sh\necho "prism version %s"\n' "$(cat VERSION)" > "$5"; chmod +x "$5" ;;
esac
"""


class ToolUpdates(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.home, self.fake, stubs = self.tmp / "home", self.tmp / "fake", self.tmp / "stubs"
        for folder in (self.home, self.fake, stubs):
            folder.mkdir()
        # The repository, with a kev.sh that starts no agent.
        root = self.tmp / "root"
        root.mkdir()
        for name in ("lib", "local-llama-cpp"):
            (root / name).symlink_to(HERE.parents[1] / name)
        for path, body in ((stubs / "npm", NPM), (stubs / "uv", UV), (stubs / "cmake", CMAKE), (stubs / "go", GO),
                           (stubs / "pgrep", '#!/bin/sh\necho "pgrep $*" >> "$FAKE/calls"\n[ -e "$FAKE/runs" ]\n'),
                           (root / "local-kev/kev.sh", KEV)):
            self.program(path, body)
        (self.fake / "server").write_text(SERVER)
        (self.fake / "llama-server").write_text(LLAMA)
        (self.home / ".gitconfig").write_text("[user]\nname = operator\nemail = operator@example.test\n")
        env = {"HOME": str(self.home), "PATH": f"{stubs}:{os.environ['PATH']}", "FAKE": str(self.fake),
               "SYSTEM_TOOLS_CONFIG": str(self.tmp / "config"), "GIT_CONFIG_NOSYSTEM": "1",
               "LLAMA_RPC_BIND": "127.0.0.1"}
        # clear: an inherited LLAMA_BUILD_DIR or KEV_DIR names a real build or checkout.
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tool_updates, "ROOT", root),
                      mock.patch.object(tool_updates, "KEV_WAIT", 0),
                      mock.patch.object(os, "getloadavg", return_value=(99.0, 3.0, 99.0))):
            patch.start()
            self.addCleanup(patch.stop)

    def program(self, path: pathlib.Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    def update(self, code: int = 0) -> str:
        """main()'s output; it must exit CODE."""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            got = tool_updates.main()
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def calls(self, *starts: str) -> list[str]:
        path = self.fake / "calls"
        return [line for line in path.read_text().splitlines() if line.startswith(starts)] if path.exists() else []

    def git(self, where: pathlib.Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, where: pathlib.Path, **files: str) -> str:
        for name, text in files.items():
            (where / name).write_text(text)
        self.git(where, "add", "-A")
        self.git(where, "commit", "-q", "-m", "change")
        return self.git(where, "rev-parse", "HEAD")

    def test_a_machine_with_none_of_the_tools_says_nothing(self) -> None:
        self.assertEqual(self.update(), "")
        self.assertEqual(self.calls("npm", "uv", "cmake", "go"), [])

    def test_a_second_run_at_the_same_time_is_refused(self) -> None:
        state = self.home / ".local/state/system/machine-setup"
        state.mkdir(parents=True)
        held = os.open(state, os.O_RDONLY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        self.assertEqual(self.update(1), "FAILED tool updates: another run holds them\n")

    # MCP servers

    def server(self, kind: str, newest: str = "1.1.0", **does: object) -> pathlib.Path:
        """A 1.0.0 server that Claude (npm) or Codex (venv) starts, and what the NEWEST release does."""
        folder = self.home / ".local/mcp-servers/example-mcp"
        program = folder / ("node_modules/.bin" if kind == "npm" else ".venv/bin") / "example-mcp"
        self.program(program, SERVER.replace("@VERSION@", "1.0.0"))
        (self.fake / "1.0.0.json").write_text(json.dumps({"tools": ["find", "read"]}))
        (self.fake / "1.1.0.json").write_text(json.dumps({"tools": ["find", "read", "write"], **does}))
        (self.fake / "latest.json").write_text(json.dumps(newest))
        (self.fake / "outdated.json").write_text(json.dumps(
            [{"name": "mcp", "version": "1.0", "latest_version": "2.0"}]
            + [{"name": "example-mcp", "version": "1.0.0", "latest_version": newest}] * (newest != "1.0.0")))
        if kind == "npm":
            (folder / "package.json").write_text('{"dependencies": {"@example/mcp": "^1.0.0"}}')
            (folder / "node_modules/@example/mcp").mkdir(parents=True)
            (folder / "node_modules/@example/mcp/package.json").write_text('{"version": "1.0.0"}')
            os.environ["REAL_KEY"] = "k1"
            (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {
                "remote": {"type": "http", "url": "https://example.test"},
                "example": {"command": str(program), "args": ["--stdio"], "env": {"SERVER_KEY": "${REAL_KEY}"}}}}))
        else:
            (folder / ".venv/pyvenv.cfg").write_text("home = /x\nversion_info = 3.14.7\n")
            (self.home / ".codex").mkdir()
            (self.home / ".codex/config.toml").write_text(
                f'[mcp_servers.example]\ncommand = "{program}"\nargs = ["--stdio"]\nenv = {{ SERVER_KEY = "k1" }}\n')
        return program

    def assert_in_use(self, program: pathlib.Path, version: str, aside: bool = False) -> None:
        """VERSION is in use; a copy is set aside after an update, and with ASIDE."""
        self.assertIn(f'version = "{version}"', program.read_text())
        kept = [".example-mcp.old-copy"] if aside or version != "1.0.0" else []
        self.assertEqual(sorted(entry.name for entry in (self.home / ".local/mcp-servers").iterdir()),
                         [*kept, "example-mcp"])

    def old_copy(self, kept: pathlib.Path | None = None) -> pathlib.Path:
        """The one copy that is set aside in KEPT, the server's by default."""
        kept = kept or self.home / ".local/mcp-servers/.example-mcp.old-copy"
        (copy,) = [entry for entry in kept.iterdir() if entry.name != tool_updates.MARK]
        return copy

    def goes(self, copy: pathlib.Path) -> str:
        """What a report says of COPY, set aside on the date in its name."""
        return f"{copy}, which the first run after {date.fromisoformat(copy.name[:10]) + timedelta(14)} deletes"

    def test_a_server_moves_to_its_newest_release_built_beside_the_old_copy(self) -> None:
        for kind, installed in (("npm", "npm install --no-audit --no-fund @example/mcp@1.1.0"),
                                ("venv", "uv venv --relocatable --python 3.14 ")):
            with self.subTest(kind=kind):
                self.setUp()
                program = self.server(kind)
                self.assertEqual(self.update(),
                                 f"mcp example-mcp: updated 1.0.0 -> 1.1.0; the old copy is {self.goes(self.old_copy())}; "
                                 "copies in .example-mcp.old-copy: 1\n")
                self.assert_in_use(program, "1.1.0")
                self.assertEqual((self.fake / "starts").read_text().splitlines(),
                                 ["1.0.0 --stdio k1", "1.1.0 --stdio k1", "1.1.0 --stdio k1"])
                self.assertEqual(len(self.calls(installed)), 1, self.calls(""))

    def test_a_server_at_its_newest_release_is_not_started(self) -> None:
        for kind in ("npm", "venv"):
            with self.subTest(kind=kind):
                self.setUp()
                program = self.server(kind, newest="1.0.0")
                self.assertEqual(self.update(), "mcp example-mcp: up to date at 1.0.0\n")
                self.assert_in_use(program, "1.0.0")
                self.assertFalse((self.fake / "starts").exists())

    def test_a_release_that_does_not_answer_or_drops_a_tool_keeps_the_old_copy(self) -> None:
        for does, why in (({"dies": True}, "the server ended before it answered initialize"),
                          ({"tools": ["read", "write"]}, "these tools are gone: find"),
                          ({"protocol": "2099-01-01"}, "the server names no MCP protocol version this check knows")):
            for kind in ("npm", "venv"):
                with self.subTest(does=does, kind=kind):
                    self.setUp()
                    program = self.server(kind, **does)
                    said = self.update(1)
                    self.assertEqual(said, "FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed, "
                                           f"the old copy stays: {why}\n")
                    self.assert_in_use(program, "1.0.0")

    def test_a_release_may_speak_a_newer_protocol_but_no_older_one(self) -> None:
        for old, new, code in (("2024-11-05", "2025-06-18", 0), ("2025-06-18", "2024-11-05", 1)):
            with self.subTest(old=old, new=new):
                self.setUp()
                program = self.server("npm", protocol=new)
                (self.fake / "1.0.0.json").write_text(json.dumps({"tools": ["find"], "protocol": old}))
                self.update(code)
                self.assert_in_use(program, "1.0.0" if code else "1.1.0")

    def test_an_installed_server_that_does_not_answer_is_not_replaced(self) -> None:
        program = self.server("npm", tools=["other"])
        (self.fake / "1.0.0.json").write_text('{"dies": true}')
        self.assertIn("1.0.0 -> 1.1.0 not installed: the installed copy gives nothing to compare with: "
                      "the server ended before it answered initialize", self.update(1))
        self.assertEqual(self.calls("npm install"), [])
        self.assert_in_use(program, "1.0.0")

    def test_a_malformed_protocol_version_proves_nothing(self) -> None:
        for old, new in (("2024-11-05", "2025"), ("2024-11-05", "2025-01-99"), ("2024-11-05", 2025),
                         ("1", "2024-11-05")):
            with self.subTest(old=old, new=new):
                self.setUp()
                program = self.server("npm", protocol=new)
                (self.fake / "1.0.0.json").write_text(json.dumps({"tools": ["find"], "protocol": old}))
                self.assertIn("the server names no MCP protocol version this check knows", self.update(1))
                self.assert_in_use(program, "1.0.0")

    def test_a_malformed_tool_list_proves_nothing(self) -> None:
        def tool(name: object, schema: object) -> dict[str, object]:
            return {"name": name, "inputSchema": schema}

        empty = {"type": "object"}
        good = [tool("find", empty), tool("read", empty)]
        no_name = {"tools": [*good, tool(None, empty)]}
        for bad, listed in (("1.0.0", no_name), *(("1.1.0", listed) for listed in (
                no_name, {"tools": [*good, tool("", empty)]},
                {"tools": [*good, tool(["x"], empty)]}, {"tools": [*good, "write"]},
                {"tools": [*good, tool("write", None)]}, {"tools": {}}, {},
                {"tools": good, "nextCursor": 0}, {"tools": good, "nextCursor": ["1"]}))):
            with self.subTest(listed=listed, bad=bad):
                self.setUp()
                program = self.server("npm")
                for release in ("1.0.0", "1.1.0"):
                    says = listed if release == bad else {"tools": good, "nextCursor": None}
                    (self.fake / f"{release}.json").write_text(json.dumps({"tools": ["find"], "listed": says}))
                self.assertIn("the server's answer is no list of tools", self.update(1))
                self.assert_in_use(program, "1.0.0")

    def test_a_malformed_input_schema_proves_nothing(self) -> None:
        def deep(schema: object) -> dict[str, object]:
            return {"type": "object", "properties": {"a": schema}}

        for schema in ({}, {"type": 123}, {"type": "string"}, {"type": ["object"]}, deep({"type": 123})):
            for bad in ("1.0.0", "1.1.0"):
                with self.subTest(schema=schema, bad=bad):
                    self.setUp()
                    program = self.server("npm")
                    for release in ("1.0.0", "1.1.0"):
                        said = schema if release == bad else {"type": "object"}
                        (self.fake / f"{release}.json").write_text(json.dumps(
                            {"tools": ["find"], "listed": {"tools": [{"name": "find", "inputSchema": said}]}}))
                    self.assertIn("the input schema of a tool is malformed: find", self.update(1))
                    self.assert_in_use(program, "1.0.0")
        for schema in ({"type": 123}, {"type": None}, {"type": "object", "properties": []},
                       {"type": "object", "required": "a"}, {"type": "object", "required": [1]},
                       {"type": "object", "additionalProperties": "no"}, {"type": "object", "$defs": {"a": 1}},
                       deep("string"), deep({"type": 123}), deep({"type": []}), deep({"type": ["text"]}),
                       deep({"type": [["string"]]}), deep({"anyOf": {}}), deep({"anyOf": []}), deep({"oneOf": [1]}),
                       deep({"items": 1}), deep({"items": [1]}), deep({"enum": "x"}), deep(deep({"type": None}))):
            with self.subTest(schema=schema):
                self.assertFalse(tool_updates.is_schema(schema))

    def test_a_well_formed_input_schema_is_accepted(self) -> None:
        program = self.server("npm", listed={"tools": [{"name": name, "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "required": ["type"],
            "additionalProperties": False, "$defs": {"node": {"$ref": "#/$defs/node"}}, "properties": {
                "type": {"type": ["string", "null"], "enum": ["a", None], "description": "x"},
                "pair": {"type": "array", "items": [{"type": "number"}, True]},
                "any": {"anyOf": [{"type": "integer", "minimum": 1}, {"not": {}}], "default": {"type": 1}},
                "list": {"type": "array", "items": {"$ref": "#/$defs/node"}}}}} for name in ("find", "read")]})
        self.assertEqual(self.update(),
                         f"mcp example-mcp: updated 1.0.0 -> 1.1.0; the old copy is {self.goes(self.old_copy())}; "
                         "copies in .example-mcp.old-copy: 1\n")
        self.assert_in_use(program, "1.1.0")

    def test_a_release_that_breaks_when_moved_is_swapped_back(self) -> None:
        program = self.server("npm")
        real, places = tool_updates.answers, []

        def answers(command, env, cwd):
            places.append(command[0])
            if len(places) == 3:
                raise tool_updates.Failed("it does not run here")
            return real(command, env, cwd)

        with mock.patch.object(tool_updates, "answers", answers):
            self.assertIn("the old copy stays: it does not run here", self.update(1))
        self.assertEqual((places[0], places[2]), (str(program), str(program)))
        self.assert_in_use(program, "1.0.0", aside=True)

    #: Where a server may write: beside its package, and inside its folder of packages.
    STATE = (("npm", "node_modules/@example/mcp/state.db"), ("npm", "state.db"),
             ("venv", ".venv/state.db"), ("venv", "state.db"))

    def assert_undone(self, program: pathlib.Path, state: str, said: str) -> None:
        """1.0.0 is in use, and SAID names the 1.1.0 that was, with its STATE."""
        self.assert_in_use(program, "1.0.0", aside=True)
        self.assertEqual((self.old_copy() / state).read_text(), "1.1.0")
        self.assertIn(f"{program.parents[2]}: the unproven copy that was in use is now {self.goes(self.old_copy())}\n", said)

    def test_a_copy_that_fails_in_its_place_is_set_aside_with_its_state(self) -> None:
        for kind, state in self.STATE:
            with self.subTest(kind=kind, state=state):
                self.setUp()
                program = self.server(kind, writes=state, dies="example-mcp")
                said = self.update(1)
                self.assertIn("FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed, the old copy stays: "
                              "the server ended before it answered initialize\n", said)
                self.assert_undone(program, state, said)

    def test_a_copy_whose_run_was_killed_before_its_proof_is_set_aside_with_its_state(self) -> None:
        for kind, state in self.STATE:
            with self.subTest(kind=kind, state=state):
                self.setUp()
                program = self.killed_in_place(kind, state)
                self.server_says(newest="1.0.0")
                said = self.update()
                self.assertTrue(said.endswith("mcp example-mcp: up to date at 1.0.0\n"), said)
                self.assert_undone(program, state, said)

    def killed_in_place(self, kind: str, state: str) -> pathlib.Path:
        """The server after a run that was killed while it proved 1.1.0 in its place."""
        program = self.server(kind, writes=state, hangs="example-mcp")
        run = subprocess.Popen([sys.executable, str(SCRIPT)], stdout=subprocess.DEVNULL, start_new_session=True)
        pid = self.fake / "pid"
        self.wait(lambda: pid.exists() and pid.read_text())
        os.killpg(run.pid, signal.SIGTERM)
        run.wait()
        self.assertIn('version = "1.1.0"', program.read_text())
        return program

    def server_says(self, newest: str) -> None:
        """NEWEST is the newest release, for npm and for uv."""
        (self.fake / "latest.json").write_text(json.dumps(newest))
        (self.fake / "outdated.json").write_text(json.dumps(
            [{"name": "example-mcp", "version": "1.0.0", "latest_version": newest}]))

    def test_the_run_that_sets_an_unproven_copy_aside_does_not_delete_it(self) -> None:
        program = self.killed_in_place("npm", "node_modules/state.db")
        (self.fake / "1.1.0.json").write_text('{"tools": ["find", "read"]}')
        said = self.update()
        self.assertIn("mcp example-mcp: updated 1.0.0 -> 1.1.0; the old copy is ", said)
        self.assert_in_use(program, "1.1.0")
        kept = self.home / ".local/mcp-servers/.example-mcp.old-copy"
        (state,) = kept.glob("*/node_modules/state.db")
        self.assertIn(f"is now {self.goes(state.parents[1])}\n", said)
        self.assertTrue(said.endswith("; copies in .example-mcp.old-copy: 2\n"), said)

    def test_an_unproven_copy_that_cannot_be_set_aside_stays_with_the_old_one(self) -> None:
        program = self.killed_in_place("npm", "node_modules/state.db")
        folder = program.parents[2]
        kept = folder.with_name(".example-mcp.old-copy")
        shutil.rmtree(kept, ignore_errors=True)
        kept.mkdir()
        (kept / "mine").touch()
        for _ in range(2):  # the next run is refused too
            self.assertIn(f"{kept} is not this updater's; move it away; until then the old copy is in "
                          ".example-mcp.tool-updates/old\n", self.update(1))
            self.assertEqual((folder / "node_modules/state.db").read_text(), "1.1.0")
            self.assertIn('version = "1.0.0"', (folder.with_name(".example-mcp.tool-updates")
                                                / "old/node_modules/.bin/example-mcp").read_text())
        kept.rename(self.tmp / "moved")
        self.server_says(newest="1.0.0")
        self.assert_undone(program, "node_modules/state.db", self.update())

    def test_an_update_that_cannot_be_undone_does_not_say_the_old_copy_stays(self) -> None:
        self.server("npm", dies="example-mcp")
        self.llama()
        self.commit(self.repo, source="new\n")
        (self.fake / "needs").write_text("new")
        real = tool_updates.swap

        def swap(live, box, check, keep):
            def late() -> None:
                kept = live.with_name(f".{live.name}.old-copy")
                shutil.rmtree(kept, ignore_errors=True)
                kept.mkdir()
                (kept / "mine").touch()
                check()
            return real(live, box, late, keep)

        with mock.patch.object(tool_updates, "swap", swap):
            said = self.update(1)
        self.assertIn("FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not proven and not undone: ", said)
        self.assertRegex(said, r"FAILED llama\.cpp: \w+ -> \w+ not proven and not undone: ")
        self.assertNotRegex(said, "the old (copy|build) stays")

    def test_a_failed_install_keeps_the_old_copy_and_the_next_tool_still_runs(self) -> None:
        program = self.server("npm")
        (self.fake / "npm_fails").touch()
        checkout = self.llama()
        said = self.update(1)
        self.assertIn("  npm error code E404\nFAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed", said)
        self.assertIn(f"llama.cpp: up to date at {checkout[:9]}\n", said)
        self.assert_in_use(program, "1.0.0")

    def test_an_answer_from_npm_that_is_no_version_installs_nothing(self) -> None:
        for newest in ("--force", ["1.1.0"], {"error": "x"}):
            with self.subTest(newest=newest):
                self.setUp()
                self.server("npm")
                (self.fake / "latest.json").write_text(json.dumps(newest))
                self.assertIn("npm names no newest version of @example/mcp", self.update(1))
                self.assertEqual(self.calls("npm install"), [])

    def test_a_server_no_client_starts_is_named_and_left_alone(self) -> None:
        program = self.server("npm")
        # A longer folder name is another server's.
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {
            "other": {"command": f"{self.home}/.local/mcp-servers/example-mcp-2/run"}}}))
        self.assertIn("1.0.0 -> 1.1.0 not installed: neither Claude nor Codex starts it", self.update())
        self.assert_in_use(program, "1.0.0")

    def test_a_folder_with_the_operators_own_file_is_refused(self) -> None:
        program = self.server("npm")
        own = program.parents[2] / "notes.txt"
        own.write_text("mine")
        self.assertIn("a fresh copy would lose notes.txt", self.update(1))
        self.assertEqual(own.read_text(), "mine")

    def test_a_venv_that_a_plain_install_does_not_give_back_is_refused(self) -> None:
        for also, why in (("sse-extra==1.0\n", "a fresh copy would lose sse-extra"),
                          ("mcp-core==1.0\nb==1\na==1\n", "a fresh copy would lose a, b"),
                          ("fork @ git+https://SECRET@example.test/fork@abc\n", "fork is no registry release"),
                          ("-e file:///src/local-mcp\n", "local-mcp is no registry release")):
            with self.subTest(also=also):
                self.setUp()
                program = self.server("venv")
                (self.fake / "also").write_text(also)
                self.assertEqual(self.update(1), "FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed, "
                                                 f"the old copy stays: {why}\n")
                self.assert_in_use(program, "1.0.0")

    def test_a_file_the_old_server_writes_when_it_is_started_is_not_lost(self) -> None:
        for kind in ("npm", "venv"):
            with self.subTest(kind=kind):
                self.setUp()
                program = self.server(kind)
                (self.fake / "1.0.0.json").write_text('{"tools": ["find", "read"], "writes": "state.db"}')
                self.assertEqual(self.update(1), "FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed, "
                                                 "the old copy stays: a fresh copy would lose state.db\n")
                self.assertEqual((program.parents[2] / "state.db").read_text(), "1.0.0")
                self.assert_in_use(program, "1.0.0")

    def test_a_file_written_while_the_copies_are_swapped_is_not_lost(self) -> None:
        for kind in ("npm", "venv"):
            for when in ("before the rename", "in the old copy after it"):
                with self.subTest(kind=kind, when=when):
                    self.setUp()
                    folder = self.server(kind).parents[2]
                    real = tool_updates.swap

                    def swap(live, box, check, keep):
                        def late() -> None:  # a client's server, whose folder moved under it
                            (box / "old/state.db").write_text("mine")
                            check()

                        if when == "before the rename":
                            (live / "state.db").write_text("mine")
                        return real(live, box, check if when == "before the rename" else late, keep)

                    with mock.patch.object(tool_updates, "swap", swap):
                        self.assertIn("FAILED mcp example-mcp: 1.0.0 -> 1.1.0 not installed, "
                                      "the old copy stays: a fresh copy would lose state.db\n", self.update(1))
                    self.assertEqual((folder / "state.db").read_text(), "mine")

    def test_state_inside_the_packages_stays_in_the_copy_an_update_sets_aside(self) -> None:
        for kind, place in (("npm", "node_modules/@example/mcp/state.db"), ("venv", ".venv/lib/state.db")):
            with self.subTest(kind=kind):
                self.setUp()
                program = self.server(kind)
                state = program.parents[2] / place
                state.parent.mkdir(exist_ok=True)
                state.write_text("mine")
                said = self.update()
                self.assertEqual((self.old_copy() / place).read_text(), "mine")
                self.assertIn(f"; the old copy is {self.goes(self.old_copy())}; "
                              "copies in .example-mcp.old-copy: 1\n", said)
                self.assert_in_use(program, "1.1.0")

    def test_a_later_update_keeps_a_copy_set_aside_the_same_day(self) -> None:
        program = self.server("npm")
        state = program.parents[1] / "@example/mcp/state.db"
        state.write_text("mine")
        self.update()
        first = self.old_copy()
        for count, newest in ((2, "1.2.0"), (3, "1.3.0")):
            (self.fake / f"{newest}.json").write_text('{"tools": ["find", "read", "write"]}')
            self.server_says(newest=newest)
            said = self.update()
            self.assertEqual((first / "node_modules/@example/mcp/state.db").read_text(), "mine")
            self.assertTrue(said.endswith(f"; copies in .example-mcp.old-copy: {count}\n"), said)
            self.assert_in_use(program, newest)

    def test_a_folder_named_as_the_copy_set_aside_with_no_mark_is_refused(self) -> None:
        self.server("npm")
        kept = self.home / ".local/mcp-servers/.example-mcp.old-copy"
        kept.mkdir()  # empty: a run that ended before it left its mark
        self.assertIn("mcp example-mcp: updated", self.update())
        self.setUp()
        program = self.server("npm")
        mine = self.home / ".local/mcp-servers/.example-mcp.old-copy/mine"
        mine.parent.mkdir()
        mine.touch()
        self.assertIn(f"the old copy stays: {mine.parent} is not this updater's; move it away\n", self.update(1))
        self.assertTrue(mine.exists())
        self.assertIn('version = "1.0.0"', program.read_text())

    def test_a_client_file_that_does_not_parse_quotes_none_of_it(self) -> None:
        self.server("npm")
        (self.home / ".claude.json").write_text('{"mcpServers": {"example": {"env": {"KEY": "SECRET')
        said = self.update(1)
        self.assertIn("cannot read the servers in .claude.json", said)
        self.assertNotIn("SECRET", said)

    def died(self, live: pathlib.Path, when: str) -> pathlib.Path:
        """What a run that ended at WHEN leaves beside LIVE; returns the updater's folder."""
        box = live.with_name(f".{live.name}.tool-updates")
        box.mkdir()
        if when == "before its mark":
            return box
        (box / "made-by-tool-updates").touch()
        (box / "new").mkdir()
        if when == "in the clean-up":
            (box / "new").rename(box / "done")
            return box
        seen = (box / "new").stat()
        (box / "placed").write_text(f"{seen.st_ino} {seen.st_mtime_ns}")
        live.rename(box / "old")
        if when == "before the proof":
            (box / "new").rename(live)
        return box

    def test_a_swap_that_died_half_way_is_undone(self) -> None:
        for when in ("before its mark", "after the first rename", "before the proof", "in the clean-up"):
            with self.subTest(when=when):
                self.setUp()
                program = self.server("npm", newest="1.0.0")
                self.died(program.parents[2], when)
                said = self.update()
                self.assertTrue(said.endswith("mcp example-mcp: up to date at 1.0.0\n"), said)
                self.assert_in_use(program, "1.0.0", aside=when == "before the proof")

    def test_a_copy_the_operator_put_in_place_of_an_unproven_one_stays(self) -> None:
        for when in ("after the first rename", "before the proof"):
            with self.subTest(when=when):
                self.setUp()
                folder = self.server("npm", newest="1.0.0").parents[2]
                box = self.died(folder, when)
                if folder.exists():
                    folder.rename(self.tmp / "unproven")
                folder.mkdir()
                (folder / "package.json").write_text("mine")
                self.assertIn(f"the old copy is {box}/old", self.update(1))
                self.assertEqual((folder / "package.json").read_text(), "mine")
                self.assertTrue((box / "old/package.json").exists())

    def test_no_file_the_updater_did_not_make_is_deleted(self) -> None:
        folder = self.server("npm").parents[2]
        self.llama()
        self.commit(self.repo, source="new\n")
        repo = self.prism()
        self.release("v0.10.0")
        mine = [place.with_name(f".{place.name}.{kind}") / "mine"
                for place in (folder, self.repo / "build/bin", repo / "prism") for kind in ("new", "done")]
        mine += [self.repo / "build-weekly/mine", self.home / ".local/state/system/machine-setup/prism-build/mine"]
        for file in mine:
            file.parent.mkdir(parents=True)
            file.touch()
        self.update()
        self.assertEqual([str(file) for file in mine if not file.exists()], [])

    def test_a_folder_with_the_updaters_name_and_no_mark_is_refused(self) -> None:
        folder = self.server("npm").parents[2]
        self.llama()
        self.commit(self.repo, source="new\n")
        repo = self.prism()
        self.release("v0.10.0")
        mine = [place.with_name(f".{place.name}.tool-updates") / "old/mine"
                for place in (folder, self.repo / "build/bin", repo / "prism")]
        for file in mine:
            file.parent.mkdir(parents=True)
            file.touch()
        said = self.update(1)
        for tool, file in zip(("mcp example-mcp", "llama.cpp", "prism"), mine):
            self.assertIn(f"FAILED {tool}: {file.parents[1]} is not this updater's; move it away\n", said)
            self.assertTrue(file.exists())

    def test_a_run_that_is_ended_takes_its_server_along(self) -> None:
        program = self.server("npm", hangs=True)
        run = subprocess.Popen([sys.executable, str(SCRIPT)], stdout=subprocess.DEVNULL, start_new_session=True)
        pid = self.fake / "pid"
        self.wait(lambda: pid.exists() and pid.read_text())
        os.killpg(run.pid, signal.SIGTERM)
        run.wait()

        def gone() -> bool:
            try:
                os.kill(int(pid.read_text()), 0)
            except ProcessLookupError:
                return True
            return False

        self.wait(gone)
        (self.fake / "1.1.0.json").write_text('{"tools": ["find", "read"]}')
        self.assertEqual(self.update(),
                         f"mcp example-mcp: updated 1.0.0 -> 1.1.0; the old copy is {self.goes(self.old_copy())}; "
                         "copies in .example-mcp.old-copy: 1\n")
        self.assert_in_use(program, "1.1.0")

    def wait(self, done) -> None:
        end = time.monotonic() + 30
        while not done():
            self.assertLess(time.monotonic(), end, "nothing happened in 30 s")
            time.sleep(0.05)

    # Copies set aside

    def aged(self, kept: pathlib.Path, *names: str, mark: bool = True) -> None:
        """A copy with state in it for each of NAMES, in KEPT."""
        for name in names:
            (kept / name / "deep").mkdir(parents=True)
            (kept / name / "deep/state.db").write_text("mine")
        if mark:
            (kept / tool_updates.MARK).touch()

    def left(self, kept: pathlib.Path) -> list[str]:
        """The copies in KEPT that still hold their state."""
        return sorted(state.parents[1].name for state in kept.glob("*/deep/state.db"))

    def on(self, today: str) -> mock._patch:
        """Runs see TODAY; the names they give a copy keep the real date."""
        return mock.patch.object(tool_updates, "date", mock.Mock(wraps=date, today=lambda: date.fromisoformat(today)))

    def test_a_copy_set_aside_goes_after_two_weeks_with_no_new_release(self) -> None:
        self.server("npm", newest="1.0.0")
        head = self.llama()
        servers = self.home / ".local/mcp-servers"
        # The last is of a server that is no longer there.
        keeps = [servers / ".example-mcp.old-copy", self.repo / "build/.bin.old-copy", servers / ".gone.old-copy"]
        stay = ["2027-01-16-day14", "2027-01-31-ahead", "9999-12-31-ahead", "2027-02-30-nodate", "2026-W01-1-nodate",
                "20260101-nodate", "x2026-01-01-nodate", "2026-01-01", "mine"]
        for kept in keeps:
            self.aged(kept, "2027-01-15-day15", "2025-12-31-old", *stay)
            os.utime(kept / "2027-01-16-day14", (0, 0))  # a file time says nothing
            (kept / "2026-01-01-link").symlink_to(self.tmp / "elsewhere")
            (kept / "2026-01-01-file").touch()
        (self.tmp / "elsewhere").mkdir()
        with self.on("2027-01-30"):
            said = self.update()
            self.assertEqual(self.update(), "mcp example-mcp: up to date at 1.0.0\n"
                                            f"llama.cpp: up to date at {head[:9]}\n")
        for kept in keeps:
            self.assertEqual(self.left(kept), sorted(stay))
            self.assertTrue((kept / "2026-01-01-link").is_symlink() and (kept / "2026-01-01-file").exists())
            for name in ("2027-01-15-day15", "2025-12-31-old"):
                self.assertIn(f"old copies: deleted {kept / name}, set aside more than 14 days ago\n", said)
        self.assertEqual(said.count("deleted"), 6, said)

    def test_no_copy_goes_from_a_folder_without_the_mark(self) -> None:
        servers = self.home / ".local/mcp-servers"
        self.aged(servers / ".example-mcp.old-copy", "2026-01-01-old", mark=False)
        self.aged(self.tmp / "mine", "2026-01-01-old")
        (servers / ".linked.old-copy").symlink_to(self.tmp / "mine")
        self.assertEqual(self.update(), "")
        for kept in (servers / ".example-mcp.old-copy", self.tmp / "mine"):
            self.assertEqual(self.left(kept), ["2026-01-01-old"])

    def test_a_copy_that_cannot_be_deleted_is_named_and_the_rest_goes_on(self) -> None:
        program = self.server("npm")
        kept = self.home / ".local/mcp-servers/.example-mcp.old-copy"
        self.aged(kept, "2026-01-01-a", "2026-01-02-b")
        locked = kept / "2026-01-01-a/deep"
        locked.chmod(0o500)
        said = self.update(1)
        locked.chmod(0o700)
        self.assertIn(f"FAILED old copies: cannot delete {kept}/2026-01-01-a: ", said)
        self.assertIn(f"old copies: deleted {kept}/2026-01-02-b, ", said)
        self.assertIn("mcp example-mcp: updated 1.0.0 -> 1.1.0; ", said)
        self.assert_in_use(program, "1.1.0")
        # The next run deletes what is left of it.
        self.assertIn(f"old copies: deleted {kept}/2026-01-01-a, ", self.update())

    # kev

    def kev(self, server: str = "0\n") -> tuple[pathlib.Path, pathlib.Path, str]:
        origin, repo = self.tmp / "kev-origin", self.home / ".local/share/system/kev"
        self.git(self.tmp, "init", "-q", "-b", "main", str(origin))
        before = self.commit(origin, **{"server": server, "pyproject.toml": ""})
        self.git(self.tmp, "clone", "-q", str(origin), str(repo))
        (self.fake / "kev_code").write_text(server)
        return origin, repo, before

    def kev_state(self, repo: pathlib.Path) -> tuple[str, str, str]:
        """HEAD, the unproven update's ref, and what the agent answers."""
        return (self.git(repo, "rev-parse", "HEAD"), self.git(repo, "for-each-ref", tool_updates.KEV_BEFORE),
                (self.fake / "kev_code").read_text())

    def test_kev_moves_to_the_newest_commit_once(self) -> None:
        origin, repo, before = self.kev()
        after = self.commit(origin, server="0\n", notes="new\n")
        self.assertEqual(self.update(), f"kev: updated {before[:9]} -> {after[:9]}\n")
        self.assertEqual(self.kev_state(repo), (after, "", "0\n"))
        self.assertEqual(self.update(), f"kev: up to date at {after[:9]}\n")
        self.assertEqual(self.calls("kev install", "kev agent"), ["kev install", "kev agent-install"])

    def test_a_kev_that_fails_goes_back_to_the_old_commit(self) -> None:
        origin, repo, before = self.kev()
        self.commit(origin, server="1\n")
        said = self.update(1)
        self.assertIn(f"FAILED kev: says 1; rolled back to {before[:9]}, which answers\n", said)
        self.assertEqual(self.kev_state(repo), (before, "", "0\n"))

    def test_a_kev_that_serves_another_model_goes_back_to_the_old_commit(self) -> None:
        # sd:16700, with the real `kev.sh status`: a restart that left Kev on
        # its fallback run answered 200, and the update counted as done.
        origin, repo, before = self.kev("example/kev@v1\n")
        self.commit(origin, server="runs/smoke\n")
        curl = """#!/bin/sh
printf '{"models": [{"name": "kev-latest", "run": "%s"}]}\\n200' "$(cat "$FAKE/kev_code")"
"""
        self.program(self.tmp / "stubs/curl", curl)
        script = HERE.parents[1] / "local-kev/kev.sh"
        self.program(self.tmp / "root/local-kev/kev.sh",
                     KEV.replace('case "$1" in', f'[ "$1" != status ] || exec sh "{script}" status\ncase "$1" in', 1))
        with mock.patch.dict(os.environ, {"KEV_MODEL": "example/kev@v1", "KEV_DIR": str(repo)}):
            said = self.update(1)
        self.assertIn(f"serves 'runs/smoke', not 'example/kev@v1'; rolled back to {before[:9]}, which answers\n", said)
        self.assertEqual(self.kev_state(repo), (before, "", "example/kev@v1\n"))

    def test_a_kev_rollback_that_fails_is_tried_again(self) -> None:
        origin, repo, before = self.kev()
        after = self.commit(origin, server="0\n", notes="new\n")
        (self.fake / "sync_fails").touch()
        self.assertIn(f"returned to {before[:9]}, which fails too: `uv sync --extra serve` exited 2: error: no wheel",
                      self.update(1))
        self.assertNotEqual(self.kev_state(repo)[1], "")
        # As after a run that died with the agent down.
        (self.fake / "sync_fails").unlink()
        (self.fake / "kev_code").write_text("3\n")
        self.assertEqual(self.update(), f"kev: updated {before[:9]} -> {after[:9]}\n")
        self.assertEqual(self.kev_state(repo), (after, "", "0\n"))

    def test_a_kev_that_does_not_run_or_holds_local_work_is_left_alone(self) -> None:
        origin, repo, _ = self.kev()
        self.commit(origin, server="0\n", notes="new\n")
        (self.fake / "kev_code").write_text("3\n")
        self.assertEqual(self.update(), "kev: says 3; no update\n")
        (self.fake / "kev_code").write_text("0\n")
        (repo / "server").write_text("mine\n")
        self.assertIn("uncommitted changes; no update", self.update(1))
        mine = self.commit(repo, server="0\n", local="mine\n")
        self.assertIn("commits of its own; no update", self.update(1))
        self.assertEqual(self.kev_state(repo), (mine, "", "0\n"))
        self.assertEqual(self.calls("kev install", "kev agent"), [])

    def test_a_kev_that_is_broken_is_never_up_to_date(self) -> None:
        _, repo, before = self.kev()
        (self.fake / "kev_code").write_text("1\n")
        self.assertEqual(self.update(1), f"FAILED kev: says 1; no newer commit than {before[:9]} to install\n")
        self.assertEqual(self.kev_state(repo), (before, "", "1\n"))
        self.assertEqual(self.calls("kev install", "kev agent"), [])

    # llama.cpp

    def llama(self) -> str:
        """A checkout whose build/bin is built from its HEAD, which it returns."""
        self.repo = self.home / "repos/ai/llama.cpp"
        self.repo.mkdir(parents=True)
        self.git(self.repo, "init", "-q", "-b", "master")
        (self.fake / "devices").write_text("  MTL0: Example GPU (1 MiB, 1 MiB free)\n  BLAS: Accelerate (0 MiB)\n")
        head = self.commit(self.repo, **{".gitignore": "/build*\n"})
        subprocess.run(["sh", str(tool_updates.ROOT / "local-llama-cpp/llama-cpp.sh"), "build"], check=True,
                       capture_output=True)
        with open(self.fake / "calls", "r+") as log:
            log.truncate(0)
        return head

    def llama_commit(self, aside: bool = False) -> str:
        """The commit the build in use names; beside it only, with ASIDE, a copy set aside may be left."""
        self.assertEqual(sorted(p.name for p in self.repo.iterdir() if p.name.startswith("build")), ["build"])
        self.assertEqual(sorted(p.name for p in (self.repo / "build").iterdir()),
                         [".bin.old-copy", "bin"] if aside else ["bin"])
        return tool_updates.llama_facts(self.repo / "build/bin")[0]

    def test_the_fixture_builds_nothing_where_the_callers_environment_points(self) -> None:
        real = self.tmp / "real-build"
        with mock.patch.dict(os.environ, {"LLAMA_BUILD_DIR": str(real)}):
            self.setUp()
            self.llama()
        self.assertFalse(real.exists(), "the fixture wrote over a build that is not its own")

    def test_llama_is_rebuilt_only_when_the_source_moved(self) -> None:
        old = self.llama()
        self.assertEqual(self.update(), f"llama.cpp: up to date at {old[:9]}\n")
        self.assertEqual(self.calls("cmake"), [])
        new = self.commit(self.repo, source="new\n")
        said = self.update()
        aside = self.old_copy(self.repo / "build/.bin.old-copy")
        self.assertEqual(said, f"llama.cpp: updated {old[:9]} -> {new[:9]}; the old copy is {self.goes(aside)}; "
                               "copies in .bin.old-copy: 1\n")
        self.assertEqual(self.llama_commit(aside=True), new[:9])
        self.assertEqual(tool_updates.llama_facts(aside)[0], old[:9])
        configure, build = self.calls("cmake")
        self.assertIn(f"-B {self.repo}/build/.bin.tool-updates/build ", configure)
        self.assertIn("-DCMAKE_BUILD_RPATH=@loader_path", configure)
        self.assertEqual(build, f"cmake --build {self.repo}/build/.bin.tool-updates/build --config Release -j 6")

    def test_a_llama_build_that_fails_keeps_the_old_one(self) -> None:
        for file, text, why in (("build_fails", "", "main.cpp:1: error: no such thing"),
                                ("devices", "  BLAS: Accelerate (0 MiB)\n", "these devices are gone: MTL0"),
                                ("commit", "0123456789", "the source moved during the build"),
                                # It runs beside the old build, and not in its place.
                                ("needs", "new", "Library not loaded")):
            with self.subTest(file=file):
                self.setUp()
                old = self.llama()
                self.commit(self.repo, source="new\n")
                (self.fake / file).write_text(text)
                said = self.update(1)
                self.assertIn(f"FAILED llama.cpp: {old[:9]} -> ", said)
                self.assertIn(why, said)
                used = file == "needs"
                self.assertEqual(self.llama_commit(aside=used), old[:9])
                if used:
                    aside = self.old_copy(self.repo / "build/.bin.old-copy")
                    self.assertTrue((aside / "needs").exists())
                    self.assertIn(f"{self.repo}/build/bin: the unproven copy that was in use is now {self.goes(aside)}\n", said)

    def test_a_file_written_while_the_llama_builds_are_swapped_is_not_lost(self) -> None:
        for when in ("before the rename", "in the old copy after it"):
            with self.subTest(when=when):
                self.setUp()
                self.llama()
                new = self.commit(self.repo, source="new\n")
                real = tool_updates.swap

                def swap(live, box, check, keep=False):
                    def write(place) -> None:  # a benchmark, after keep_rest() copied what was there
                        (place / "results").mkdir()
                        (place / "results/run.json").write_text("mine")

                    def late() -> None:
                        write(box / "old")
                        check()

                    if when == "before the rename":
                        write(live)
                    return real(live, box, check if when == "before the rename" else late, keep)

                with mock.patch.object(tool_updates, "swap", swap):
                    said = self.update()
                aside = self.old_copy(self.repo / "build/.bin.old-copy")
                self.assertEqual((aside / "results/run.json").read_text(), "mine")
                self.assertIn(f"; the old copy is {self.goes(aside)}; ", said)
                self.assertEqual(self.llama_commit(aside=True), new[:9])

    def test_a_llama_build_whose_run_died_before_its_proof_is_set_aside(self) -> None:
        old = self.llama()
        live = self.repo / "build/bin"
        self.died(live, "before the proof")
        (live / "run.json").write_text("mine")
        said = self.update()
        aside = self.old_copy(self.repo / "build/.bin.old-copy")
        self.assertEqual(said, f"{live}: the unproven copy that was in use is now {self.goes(aside)}\n"
                               f"llama.cpp: up to date at {old[:9]}\n")
        self.assertEqual((aside / "run.json").read_text(), "mine")
        self.assertEqual(self.llama_commit(aside=True), old[:9])

    def test_a_llama_update_keeps_what_the_build_did_not_make(self) -> None:
        self.llama()
        new = self.commit(self.repo, source="new\n")
        live = self.repo / "build/bin"
        (self.fake / "helps").touch()  # the new build makes a helps/ folder too
        (live / "helps").mkdir()
        for name in ("helper", "helps/mine"):
            self.program(live / name, "mine")
        (live / "link").symlink_to("helper")
        (live / "gone").symlink_to("nowhere")
        (live / "results/deep").mkdir(parents=True)
        (live / "results/deep/run.json").write_text("{}")
        self.assertIn("llama.cpp: updated", self.update())
        self.assertEqual(self.llama_commit(aside=True), new[:9])
        self.assertEqual([(live / name).read_text() for name in ("helper", "helps/mine", "helps/made", "link",
                                                                 "results/deep/run.json")],
                         ["mine", "mine", "made\n", "mine", "{}"])
        self.assertEqual([os.readlink(live / name) for name in ("link", "gone")], ["helper", "nowhere"])
        self.assertTrue(os.access(live / "helper", os.X_OK))

    def test_a_llama_build_that_cannot_keep_a_file_changes_nothing(self) -> None:
        for made, mine in (("notes", "notes/mine"), ("helps", "helps")):  # a file for a folder, and the reverse
            with self.subTest(made=made):
                self.setUp()
                old = self.llama()
                self.commit(self.repo, source="new\n")
                (self.fake / made).touch()
                self.program(self.repo / "build/bin" / mine, "mine")
                self.assertIn(f"the old build stays: the new build would lose {made}", self.update(1))
                self.assertEqual((self.repo / "build/bin" / mine).read_text(), "mine")
                self.assertEqual(self.llama_commit(), old[:9])

    def test_a_llama_build_that_does_not_run_is_not_replaced(self) -> None:
        self.llama()
        self.commit(self.repo, source="new\n")
        needs = self.repo / "build/bin/needs"
        needs.write_text("elsewhere")  # as after a library moved
        said = self.update(1)
        self.assertIn("the build in use gives nothing to compare with", said)
        self.assertIn("Library not loaded", said)
        self.assertEqual(self.calls("cmake"), [])
        self.assertTrue(needs.exists())

    def test_a_llama_build_waits_for_load_and_for_a_running_server(self) -> None:
        old = self.llama()
        self.commit(self.repo, source="new\n")
        with mock.patch.object(os, "getloadavg", return_value=(0.0, 24.6, 0.0)):
            self.assertIn("waits a week: load5 is 24.6, above 24", self.update())
        (self.fake / "runs").touch()
        self.assertIn("waits a week: llama-server runs", self.update())
        self.assertEqual(self.calls("cmake", "pgrep"), ["pgrep -x llama-server"])
        self.assertEqual(self.llama_commit(), old[:9])

    # prism

    def prism(self) -> pathlib.Path:
        """A checkout on main, its local/patches at v0.9.0 with one commit of its own, and that build."""
        self.upstream, repo = self.tmp / "prism-upstream", self.home / "repos/ai/prism"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.upstream))
        self.release("v0.9.0", notes="first\n", **{".gitignore": "/prism\n"})
        self.git(self.tmp, "clone", "-q", "-o", "upstream", str(self.upstream), str(repo))
        self.git(repo, "checkout", "-q", "-b", "local/patches")
        self.before = self.commit(repo, local="kept\n")
        self.git(repo, "checkout", "-q", "main")
        self.program(repo / "prism", '#!/bin/sh\necho "prism version 0.9.0"\n')
        return repo

    def release(self, tag: str, **files: str) -> None:
        self.commit(self.upstream, **{"VERSION": tag[1:] + "\n", **files})
        self.git(self.upstream, "tag", tag)

    def prism_state(self, repo: pathlib.Path) -> tuple[str, str]:
        """The local branch's commit and the binary's version; nothing else may be left."""
        self.assertEqual(self.git(repo, "status", "--porcelain"), "")
        self.assertEqual(len(self.git(repo, "worktree", "list").splitlines()), 1)
        return self.git(repo, "rev-parse", "local/patches"), tool_updates.prism_version(repo / "prism")

    def test_prism_merges_the_newest_release_and_replaces_the_binary(self) -> None:
        repo = self.prism()
        self.assertEqual(self.update(), "prism: up to date at 0.9.0\n")
        # v0.10.0 is newer than v0.9.9 by number, not by text.
        for tag in ("v0.9.9", "v0.10.0"):
            self.release(tag, notes=tag)
        self.git(self.upstream, "tag", "v0.11.0-rc1")
        self.assertEqual(self.update(), "prism: updated 0.9.0 -> 0.10.0\n")
        branch, version = self.prism_state(repo)
        self.assertEqual(version, "0.10.0")
        self.assertEqual(self.git(repo, "rev-parse", f"{branch}^1", f"{branch}^2").split(),
                         [self.before, self.git(self.upstream, "rev-parse", "v0.10.0")])
        self.assertEqual(self.git(repo, "show", f"{branch}:local"), "kept")
        self.assertEqual(self.update(), "prism: up to date at 0.10.0\n")
        self.assertEqual(len(self.calls("go build")), 1)

    def test_a_prism_release_that_fails_changes_neither_branch_nor_binary(self) -> None:
        for files, why in (({"local": "theirs\n"}, "it conflicts in local"),
                           ({"test_fails": ""}, "    review_test.go:7: broken\nFAILED prism: 0.9.0 -> 0.10.0 not"),
                           ({"VERSION": "0.0.1\n"}, "the new build says version 0.0.1")):
            with self.subTest(files=files):
                self.setUp()
                repo = self.prism()
                self.release("v0.10.0", **files)
                self.assertIn(why, self.update(1))
                self.assertEqual(self.prism_state(repo), (self.before, "0.9.0"))

    def test_a_prism_binary_that_fails_in_place_takes_the_branch_back_too(self) -> None:
        repo = self.prism()
        self.release("v0.10.0")
        with mock.patch.object(tool_updates, "swap", side_effect=tool_updates.Failed("it does not run here")):
            self.assertIn("it does not run here", self.update(1))
        self.assertEqual(self.prism_state(repo), (self.before, "0.9.0"))

    def test_a_prism_conflict_merged_by_hand_is_built_by_the_next_run(self) -> None:
        repo = self.prism()
        self.release("v0.10.0", local="theirs\n")
        self.assertIn("conflicts in local", self.update(1))
        self.git(repo, "checkout", "-q", "local/patches")
        self.git(repo, "merge", "-q", "--no-edit", "-X", "ours", "v0.10.0")
        merged = self.git(repo, "rev-parse", "HEAD")
        # Checked out or not: there is nothing left to merge.
        self.assertEqual(self.update(), "prism: updated 0.9.0 -> 0.10.0\n")
        self.assertEqual(self.prism_state(repo), (merged, "0.10.0"))

    def test_a_prism_branch_that_is_checked_out_is_not_moved(self) -> None:
        repo = self.prism()
        self.release("v0.10.0")
        self.git(repo, "checkout", "-q", "local/patches")
        self.assertIn("local/patches is checked out", self.update(1))
        self.assertEqual(self.prism_state(repo), (self.before, "0.9.0"))

    def test_what_is_no_prism_binary_is_not_replaced(self) -> None:
        def folder(place: pathlib.Path) -> None:
            place.mkdir()
            (place / "mine").write_text("notes")

        def link(place: pathlib.Path) -> None:
            self.program(self.tmp / "elsewhere", '#!/bin/sh\necho "prism version 0.9.0"\n')
            place.symlink_to(self.tmp / "elsewhere")

        for make, why in ((folder, "is no regular file"), (link, "is no regular file"),
                          (lambda place: place.write_text("notes"), "gives nothing to compare with"),
                          (lambda place: self.program(place, "#!/bin/sh\necho my own tool\n"),
                           "names no prism version")):
            with self.subTest(why=why):
                self.setUp()
                binary = self.prism() / "prism"
                self.release("v0.10.0")
                binary.unlink()
                make(binary)
                before = tool_updates.identity(binary)
                self.assertIn(why, self.update(1))
                self.assertEqual(tool_updates.identity(binary), before)
                self.assertEqual(self.git(binary.parent, "rev-parse", "local/patches"), self.before)
                self.assertEqual(self.calls("go"), [])

    def test_a_worktree_an_ended_run_left_is_replaced(self) -> None:
        repo = self.prism()
        self.release("v0.10.0")
        box = repo / ".prism.tool-updates"
        box.mkdir()
        (box / "made-by-tool-updates").touch()
        left = box / "tree"
        self.git(repo, "worktree", "add", "-q", "--detach", str(left), "main")
        (left / "half").write_text("built")
        self.assertEqual(self.update(), "prism: updated 0.9.0 -> 0.10.0\n")
        self.assertEqual(self.prism_state(repo)[1], "0.10.0")


if __name__ == "__main__":
    unittest.main()
