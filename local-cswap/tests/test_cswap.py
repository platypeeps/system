"""Regression tests for cswap.sh: one Claude account fleet-wide (sd:7323).

Each case runs a throwaway copy of the script, laid out beside copies of
lib/config.sh and lib/bounded.sh the way the tree is, with HOME pointed at a
directory of its own. Every program the script asks is a fake on PATH or
under a fake pack root:

- `cswap` keeps its accounts in a JSON file and logs each call;
- `sd db fence` prints the role the case names;
- `sd config get|set sys.cswap_account` keeps the row in a file;
- `launchctl` logs each call, so a case can see that none came.

So no case asks the real launchd, cswap or workflow database anything.
"""

import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
LIB = FOLDER.parent / "lib"

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
THREE = "33333333-3333-4333-8333-333333333333"
STRANGER = "99999999-9999-4999-8999-999999999999"

# Keychain items as the fake names them: `<service>#<account>`, the account
# being the organizationUuid of the cswap account the key belongs to.
ITEM1 = "claude-code-oauth-token-user1@example.test#" + ONE
ITEM2 = "claude-code-oauth-token-user2@example.test#" + TWO

# The accounts as `cswap list --json` names them. `auto --once` switches to
# FAKE_AUTO_TO when it is set and exits FAKE_AUTO_RC (default 2, no action).
# FAKE_MODEL_RC: a tick bound by a model (--model with a value) exits it
# and switches nothing, as when every account's model allowance is spent.
# FAKE_SWITCH_LOCKS names a folder a switch leaves read-only: the write
# after it fails. FAKE_LIST_FAIL_AFTER_SWITCH fails each list after one.
CSWAP = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_CSWAP_STATE"]
with open(os.environ["FAKE_CALLS"], "a") as log:
    log.write("cswap " + " ".join(sys.argv[1:]) + "\n")
with open(state) as f:
    data = json.load(f)
def save():
    with open(state, "w") as f:
        json.dump(data, f)
def switched(to):
    data["active"] = int(to)
    data["switched"] = True
    save()
    locks = os.environ.get("FAKE_SWITCH_LOCKS")
    if locks:
        os.makedirs(locks, exist_ok=True)
        os.chmod(locks, 0o500)
args = sys.argv[1:]
if args[:2] == ["list", "--json"]:
    if os.environ.get("FAKE_LIST_FAIL"):
        sys.exit(1)
    if os.environ.get("FAKE_LIST_FAIL_AFTER_SWITCH") and data.get("switched"):
        sys.exit(1)
    accounts = [{"number": n, "email": f"user{n}@example.test",
                 "organizationUuid": u, "active": n == data["active"]}
                for n, u in data["accounts"]]
    for a in accounts:  # FAKE_NO_EMAIL: an account cswap names no email for
        if str(a["number"]) == os.environ.get("FAKE_NO_EMAIL"):
            del a["email"]
        if str(a["number"]) == os.environ.get("FAKE_SAME_EMAIL"):  # as account 1's
            a["email"] = "user1@example.test"
    print(json.dumps({"schemaVersion": 1, "activeAccountNumber": data["active"],
                      "accounts": accounts}))
elif args[:1] == ["auto"]:
    model = ""
    for i, a in enumerate(args):
        if a == "--model" and i + 1 < len(args):
            model = args[i + 1]
        elif a.startswith("--model="):
            model = a[len("--model="):]
    if model and os.environ.get("FAKE_MODEL_RC"):
        sys.exit(int(os.environ["FAKE_MODEL_RC"]))
    to = os.environ.get("FAKE_AUTO_TO")
    if to:
        switched(to)
    sys.exit(int(os.environ.get("FAKE_AUTO_RC", "2")))
elif args[:1] == ["switch"]:
    if os.environ.get("FAKE_SWITCH_FAIL"):
        sys.exit(1)
    switched(args[1])
else:
    sys.exit(64)
"""

# `sd db fence`, which the `sd` fake hands here, prints the state
# FAKE_FENCE names and exits FAKE_FENCE_RC, else 0 for holder and off, 1
# for any other, as the pack's verb does.
SD_DB = r"""#!/bin/sh
echo "sd db $*" >> "$FAKE_CALLS"
[ "$1" = fence ] || exit 64
echo "sd-db: fence: $FAKE_FENCE: a reason"
if [ -n "${FAKE_FENCE_RC:-}" ]; then exit "$FAKE_FENCE_RC"; fi
case "$FAKE_FENCE" in holder|off) exit 0 ;; *) exit 1 ;; esac
"""

# The row lives in FAKE_ROW. FAKE_SD_DOWN is a database that does not open.
# FAKE_SD_MISMATCH is a hub on another sd_db build: as the pack's bin/sd
# does, it starts a follow unless SD_FOLLOWED is set (logged as `follow`),
# then prints the refusal the pack's tests pin (test_sd_follow.py).
SD = r"""#!/bin/sh
[ "$1" != db ] || { shift; exec "$(dirname "$0")/sd-db-fake" "$@"; }
echo "sd $*" >> "$FAKE_CALLS"
[ "$1 $3" = "config sys.cswap_account" ] || exit 64
if [ -n "${FAKE_SD_DOWN:-}" ]; then
  echo "sd: the workflow database did not open: OSError: no route to hub" >&2
  exit 1
fi
if [ -n "${FAKE_SD_UNREACHABLE:-}" ]; then
  echo "sd: the workflow database did not open: $FAKE_SD_UNREACHABLE" >&2
  exit 1
fi
# FAKE_SD_SLOW: what st_bounded prints and returns when the 60 s bound ends
# the read.
if [ -n "${FAKE_SD_SLOW:-}" ]; then
  echo "timed out after 60s: $0 $*" >&2
  exit 124
fi
if [ -n "${FAKE_SD_MISMATCH:-}" ]; then
  if [ -z "${SD_FOLLOWED:-}" ]; then
    echo "follow" >> "$FAKE_CALLS"
    echo "sd: sd_db build 0123456789abcdef here, fedcba9876543210 on the hub: following the hub's pins" >&2
  fi
  echo "sd: sd_db build mismatch: build digest 0123456789abcdef on this satellite, fedcba9876543210 on the hub; run \`repo-sync.sh follow\` on this satellite for sd_db fedcba9876543210. The hub ran no statement" >&2
  exit 1
fi
case "$2" in
  get)
    if [ -s "$FAKE_ROW" ]; then cat "$FAKE_ROW"; exit 0; fi
    echo "sd: sys.cswap_account is not set (the account). Run:" >&2
    exit 1 ;;
  set)
    [ -z "${FAKE_SET_FAIL:-}" ] || { echo "sd: not written" >&2; exit 1; }
    printf '%s\n' "$4" > "$FAKE_ROW" ;;
  *) exit 64 ;;
esac
"""

LAUNCHCTL = r"""#!/bin/sh
echo "launchctl $*" >> "$FAKE_CALLS"
exit 0
"""

# herdr's panes live in FAKE_HERDR as JSON: [pane, agent, status, session,
# screen] rows, and an optional sixth {"status", "session", "screen"}: the
# pane's state once its screen was read once, as a pane that changes
# between the read and the send. With "reads": N it is the state from
# the Nth read on, that read included: a pane that changes during a
# read; with "gets": N, from the Nth `agent get` on. `agent list` fails with FAKE_HERDR_DOWN
# (no server); `agent get` answers one pane; `agent read` prints its
# screen; `agent send-keys` types into the pane's box and enters it.
HERDR = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CALLS"], "a") as log:
    log.write("herdr " + " ".join(sys.argv[1:]) + "\n")
panes = json.load(open(os.environ["FAKE_HERDR"]))
args = sys.argv[1:]
# Like herdr: HERDR_SESSION names the session, and an inherited
# HERDR_SOCKET_PATH overrides it. The panes live in the session
# FAKE_HERDR_SESSION names (default sd); any other is running and empty.
if (os.environ.get("HERDR_SESSION") or "default") != os.environ.get("FAKE_HERDR_SESSION", "sd") \
        or os.environ.get("HERDR_SOCKET_PATH"):
    panes = []
read = os.environ["FAKE_HERDR"] + ".read"
seen = open(read).read().split() if os.path.exists(read) else []
def state(row):
    p, a, st, se, sc = row[:5]
    later = row[5] if len(row) > 5 else {}
    if "reads" in later:
        reading = args[:2] == ["agent", "read"] and args[2] == p
        later = later if seen.count(p) + reading >= later["reads"] else {}
    elif "gets" in later:
        # The state from the Nth `agent get` of the pane on, that get
        # included: a pane that changes while it is asked.
        gets = open(os.environ["FAKE_CALLS"]).read().splitlines().count("herdr agent get " + p)
        later = later if gets >= later["gets"] else {}
    elif p not in seen:
        later = {}
    return p, a, later.get("status", st), later.get("session", se), later.get("screen", sc)
def switch(path):
    # A new switch mark, later than the last, as owe_rc writes it.
    import time
    try:
        last = int(open(path).read().split()[0])
    except (OSError, ValueError, IndexError):
        last = 0
    with open(path, "w") as f:
        f.write("%d 424242\n" % max(time.time(), last + 1))
def agent(row):
    p, a, st, se, _ = state(row)
    # A session of None is herdr naming none: agent_session false.
    return {"agent": a, "agent_status": st, "pane_id": p,
            "agent_session": se is not None and {"agent": a, "kind": "id", "value": se}}
if args[:2] == ["agent", "list"]:
    import time
    if os.environ.get("FAKE_LIST_LOG"):
        with open(os.environ["FAKE_LIST_LOG"], "a") as f:
            f.write((os.environ.get("HERDR_SESSION") or "") + "\n")
    # A switch by another sync that lands while this list runs.
    if os.environ.get("FAKE_SWITCH_DURING_LIST"):
        switch(os.environ["FAKE_SWITCH_DURING_LIST"])
    # FAKE_HERDR_LIST_SLOW_IN: the one session whose list is slow.
    if os.environ.get("FAKE_HERDR_LIST_SLOW_IN") in (None, os.environ.get("HERDR_SESSION")):
        time.sleep(float(os.environ.get("FAKE_HERDR_LIST_SLOW") or 0))
    if os.environ.get("FAKE_HERDR_DOWN"):
        print("herdr: server not running", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"id": "cli:agent:list", "result": {"agents": [agent(r) for r in panes]}}))
elif args[:3] == ["session", "list", "--json"]:
    # The running sessions, FAKE_HERDR_SESSIONS (default "default sd");
    # FAKE_HERDR_SESSIONS_DOWN: no answer.
    # FAKE_HERDR_DOWN: no server runs, so none is listed running.
    if os.environ.get("FAKE_HERDR_SESSIONS_DOWN"):
        sys.exit(1)
    import time
    time.sleep(float(os.environ.get("FAKE_HERDR_SESSIONS_SLOW") or 0))
    # FAKE_HERDR_SESSIONS_RAW: the answer, as given.
    if "FAKE_HERDR_SESSIONS_RAW" in os.environ:
        print(os.environ["FAKE_HERDR_SESSIONS_RAW"])
        sys.exit(0)
    names = [] if os.environ.get("FAKE_HERDR_DOWN") else os.environ.get("FAKE_HERDR_SESSIONS", "default sd").split()
    print(json.dumps({"sessions": [{"name": n, "running": True} for n in names]
                      + [{"name": "stopped", "running": False}]}))
elif args[:2] == ["agent", "get"]:
    import time
    # A switch by another sync that lands during the pass.
    if os.environ.get("FAKE_SWITCH_DURING_GET"):
        switch(os.environ["FAKE_SWITCH_DURING_GET"])
    # FAKE_SWITCH_AT_GET=N: a switch that lands at the Nth get only.
    gets_so_far = open(os.environ["FAKE_CALLS"]).read().splitlines().count("herdr agent get " + args[2])
    if os.environ.get("FAKE_SWITCH_AT_GET") == str(gets_so_far):
        switch(os.environ["FAKE_SWITCH_AT_MARK"])
    time.sleep(float(os.environ.get("FAKE_HERDR_GET_SLOW") or 0))
    # FAKE_OWED_AT_GET: rc-owed as the get finds it, copied there.
    if os.environ.get("FAKE_OWED_AT_GET"):
        import shutil
        shutil.copy(os.path.join(os.environ["FAKE_STATE_DIR"], "rc-owed"),
                    os.environ["FAKE_OWED_AT_GET"])
    # FAKE_CLOCK_JUMP_GET=N moves the stub clock on at the Nth get.
    if os.environ.get("FAKE_CLOCK_JUMP_GET") == str(open(os.environ["FAKE_CALLS"]).read().count("herdr agent get ")):
        with open(os.environ["FAKE_CLOCK"], "w") as f:
            f.write(os.environ["FAKE_CLOCK_JUMP"])
    if os.environ.get("FAKE_HERDR_GET_FAIL"):
        print("herdr: no such pane", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"id": "cli:agent:get", "result": {"type": "agent_info", "agent": next(
        agent(r) for r in panes if r[0] == args[2])}}))
elif args[:2] == ["agent", "read"]:
    # Like herdr: the ANSI codes only with --format ansi. FAKE_HERDR_SLOW
    # seconds per read make a slow pane.
    import re, time
    time.sleep(float(os.environ.get("FAKE_HERDR_SLOW") or 0))
    # FAKE_HERDR_READ_FAIL=N fails the Nth read; FAKE_CLOCK_JUMP_AT=N
    # moves the stub clock FAKE_CLOCK_JUMP seconds on at the Nth read.
    nth = len(seen) + 1
    if os.environ.get("FAKE_HERDR_READ_FAIL") == str(nth):
        print("herdr: read failed", file=sys.stderr)
        sys.exit(1)
    if os.environ.get("FAKE_CLOCK_JUMP_AT") == str(nth):
        with open(os.environ["FAKE_CLOCK"], "w") as f:
            f.write(os.environ["FAKE_CLOCK_JUMP"])
    screen = next(state(r)[4] for r in panes if r[0] == args[2])
    # A /rc typed and not yet entered shows in the box.
    typed = os.environ["FAKE_HERDR"] + ".typed"
    if os.path.exists(typed) and args[2] in open(typed).read().split():
        # Its last ❯ line, the box's, holds the /rc; a suggestion goes.
        lines = screen.split("\n")
        last = max(i for i, l in enumerate(lines) if l.startswith("\u276f"))
        lines[last] = "\u276f\u00a0/rc"
        # FAKE_DRAFT_AT_GET=N: from the Nth get of the pane on, the
        # operator has replaced the /rc with a draft of their own.
        gets = open(os.environ["FAKE_CALLS"]).read().splitlines().count("herdr agent get " + args[2])
        if os.environ.get("FAKE_DRAFT_AT_GET") and gets >= int(os.environ["FAKE_DRAFT_AT_GET"]):
            lines[last] = "\u276f\u00a0my own draft"
        screen = os.environ.get("FAKE_TYPED_SCREEN") or "\n".join(lines)
    with open(read, "a") as f:
        f.write(args[2] + "\n")
    if args[3:5] != ["--format", "ansi"]:
        screen = re.sub(r"\x1b\[[0-9;]*m", "", screen)
    print(screen)
elif args[:2] == ["agent", "send-keys"]:
    # Like herdr 0.9.5: one key or character per argument, written at
    # once (sd:9427 ruling). Typed "/ r c" shows in the pane's input box
    # (FAKE_TYPED_SCREEN: the screen it shows instead, as a draft typed
    # meanwhile); "enter" submits it. FAKE_HERDR_KEYS_SLOW seconds make a
    # slow delivery: the keys reach the pane after it.
    import time
    p, keys = args[2], args[3:]
    time.sleep(float(os.environ.get("FAKE_HERDR_KEYS_SLOW") or 0))
    typed = os.environ["FAKE_HERDR"] + ".typed"
    if keys == ["/", "r", "c"]:
        with open(typed, "a") as f:
            f.write(p + "\n")
    elif keys == ["enter"]:
        if os.environ.get("FAKE_HERDR_ENTER_FAIL"):
            print("herdr: send-keys failed", file=sys.stderr)
            sys.exit(1)
        if os.environ.get("FAKE_DELIVERED"):
            with open(os.environ["FAKE_DELIVERED"], "a") as f:
                f.write(p + "\n")
        if os.path.exists(typed):
            rest = [t for t in open(typed).read().split() if t != p]
            open(typed, "w").write("".join(t + "\n" for t in rest))
    else:
        sys.exit(65)
    # FAKE_HERDR_KEYS_LATE seconds after the keys: herdr answers late.
    time.sleep(float(os.environ.get("FAKE_HERDR_KEYS_LATE") or 0))
else:
    sys.exit(64)
"""

# A pane's screen: a Remote Control line, then the input box. INPUT is the
# empty input line; the screen keeps older lines above the newest.
# The box rules as Claude draws them, in their own colour (read from a
# hub pane, 2026-11-20); a rule typed into a draft is plain text.
RULE = "\x1b[0m\x1b[38;2;136;136;136m" + "\u2500" * 20 + "\x1b[0m"
TYPED_RULE = "\u2500" * 20
INPUT = f"{RULE}\n\u276f\u00a0\n{RULE}\n  [model] | git:(main)"
# The banners as Claude prints them, colours and all (a hub pane, read
# with --format ansi). Prose that quotes their text is no banner.
YELLOW = "\x1b[0m\x1b[38;2;255;193;7m"
DROP_LINE = (f"{YELLOW}\u23fa\x1b[0m \x1b[0m{YELLOW}Remote Control disconnected \u2014 signed-in "
             "claude.ai account or organization changed on this machine \u2014 run\x1b[0m")
ACTIVE_LINE = ("  /remote-control is active\x1b[0m\x1b[38;2;153;153;153m \u00b7 Continue here, "
               "on your phone, or at \x1b[0m")
DROPPED = f"{DROP_LINE}\n{INPUT}"
CONNECTED = f"{ACTIVE_LINE}\n{INPUT}"


def newest_bash():
    """A bash 4 or later when the machine has one, else PATH's bash. macOS
    /bin/bash 3.2 reads `local x` as set, bash 5 as unset under set -u:
    a sync passed here and died under cron's Homebrew bash (sd:9427
    review), so the suite runs the bash that is stricter."""
    for candidate in ("/opt/homebrew/bin/bash", "/usr/local/bin/bash", shutil.which("bash")):
        if candidate and os.access(candidate, os.X_OK):
            done = subprocess.run([candidate, "-c", "echo ${BASH_VERSINFO[0]}"],
                                  capture_output=True, text=True)
            if done.stdout.strip().isdigit() and int(done.stdout) >= 4:
                return candidate
    return "bash"


BASH = newest_bash()


# The Keychain: FAKE_KEYCHAIN holds one `<service>#<account> <key>` line per
# item; as in the real Keychain, service and account together name it.
# `find-generic-password -s S [-a A] [-w]` exits 0 when such an item is
# held (the first with service S when no -a), -w prints its key;
# FAKE_STORE_FAIL makes `-i` store nothing and still exit 0;
# `-i` reads add-generic-password commands on stdin, as cswap.sh sends them,
# so no key is in argv. Every argv is logged; stdin is not.
SECURITY = r"""#!/bin/sh
echo "security $*" >> "$FAKE_CALLS"
case "$1" in
  find-generic-password)
    shift; s=; a=; w=
    while [ $# -gt 0 ]; do
      case "$1" in -s) s=$2; shift ;; -a) a=$2; shift ;; -w) w=1 ;; esac
      shift
    done
    if [ -n "$a" ]; then line=$(grep -F "$s#$a " "$FAKE_KEYCHAIN" 2>/dev/null | head -1)
    else line=$(grep -F "$s#" "$FAKE_KEYCHAIN" 2>/dev/null | head -1); fi
    [ -n "$line" ] || exit 44
    [ -z "$w" ] || printf '%s\n' "${line#* }" ;;
  -i)
    [ -z "${FAKE_STORE_FAIL:-}" ] || exit 0
    while read -r verb rest; do
      [ "$verb" = add-generic-password ] || continue
      service=$(printf '%s\n' "$rest" | sed -n 's/.*-s "\([^"]*\)".*/\1/p')
      account=$(printf '%s\n' "$rest" | sed -n 's/.*-a "\([^"]*\)".*/\1/p')
      key=$(printf '%s\n' "$rest" | sed -n 's/.*-w "\([^"]*\)".*/\1/p')
      grep -vF "$service#$account " "$FAKE_KEYCHAIN" > "$FAKE_KEYCHAIN.new" 2>/dev/null || :
      echo "$service#$account $key" >> "$FAKE_KEYCHAIN.new"
      mv "$FAKE_KEYCHAIN.new" "$FAKE_KEYCHAIN"
    done ;;
  *) exit 64 ;;
esac
"""

# The API: a key works when it is FAKE_GOOD_KEY (user1's organization) or
# FAKE_OTHER_KEY (user2's); FAKE_LIMITED_KEY is user1's at its usage limit,
# a 429 that still names the organization. The key arrives in the --config on stdin; argv
# is logged, so a key in argv shows in the calls.
CURL = r"""#!/bin/sh
echo "curl $*" >> "$FAKE_CALLS"
# curl reads ~/.curlrc unless -q comes first; a trace option there would
# write the Authorization header to a file.
[ "$1" = -q ] || { echo "curl without -q first" >> "$FAKE_CALLS"; exit 2; }
key=$(sed -n 's/.*Bearer \([^"]*\)".*/\1/p')
# FAKE_PROBE_STATUS: the API refuses the request itself, whatever the key
# (a model it does not know is a 404 or a 400).
if [ -n "${FAKE_PROBE_STATUS:-}" ]; then
  printf 'HTTP/2 %s \r\n\r\n' "$FAKE_PROBE_STATUS"; exit 0
fi
case "$key" in
  "$FAKE_GOOD_KEY") org=11111111-1111-4111-8111-111111111111 ;;
  "${FAKE_OTHER_KEY:-unset}") org=22222222-2222-4222-8222-222222222222 ;;
  "${FAKE_LIMITED_KEY:-unset}")
    printf 'HTTP/2 429 \r\nAnthropic-Organization-Id: %s\r\n\r\n' \
      11111111-1111-4111-8111-111111111111
    exit 0 ;;
  *) printf 'HTTP/2 401 \r\n\r\n'; exit 0 ;;
esac
printf 'HTTP/2 200 \r\nAnthropic-Organization-Id: %s\r\n\r\n' "$org"
# FAKE_CURL_EXIT: the headers came, then curl failed (28 is a timeout).
exit "${FAKE_CURL_EXIT:-0}"
"""


def executable(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Machine(unittest.TestCase):
    """One machine: its accounts, its role and the published row."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="cswap-test."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        folder = self.tmp / "local-cswap"
        folder.mkdir()
        for name in ("cswap.sh", "cswap-auto.conf"):
            shutil.copy(FOLDER / name, folder / name)
        (self.tmp / "lib").mkdir()
        for name in ("config.sh", "bounded.sh"):
            shutil.copy(LIB / name, self.tmp / "lib" / name)
        self.script = folder / "cswap.sh"
        self.home = self.tmp / "home"
        (self.home / ".local/bin").mkdir(parents=True)
        executable(self.home / ".local/bin/cswap", CSWAP)
        pack = self.tmp / "pack" / "bin"
        pack.mkdir(parents=True)
        executable(pack / "sd-db-fake", SD_DB)
        executable(pack / "sd", SD)
        stubs = self.tmp / "stub-bin"
        stubs.mkdir()
        executable(stubs / "launchctl", LAUNCHCTL)
        executable(stubs / "security", SECURITY)
        executable(stubs / "curl", CURL)
        self.keychain = self.tmp / "keychain"
        self.calls = self.tmp / "calls.txt"
        self.calls.touch()
        self.state = self.tmp / "cswap.json"
        self.row = self.tmp / "row"
        self.env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(self.home),
                    "SYSTEM_TOOLS_CONFIG": str(self.tmp / "config"),
                    "SD_PACK_ROOT": str(self.tmp / "pack"), "FAKE_CALLS": str(self.calls),
                    "FAKE_CSWAP_STATE": str(self.state), "FAKE_ROW": str(self.row),
                    "FAKE_KEYCHAIN": str(self.keychain),
                    # Never the machine's own herdr: a test must not send /rc.
                    "CSWAP_HERDR_DIRS": ""}
        self.stubs = stubs
        self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=1)

    def accounts(self, pairs, active):
        self.state.write_text(json.dumps({"accounts": pairs, "active": active}))

    def active(self):
        return json.loads(self.state.read_text())["active"]

    def publish(self, uuid):
        self.row.write_text(uuid + "\n")

    def published(self):
        return self.row.read_text().strip() if self.row.exists() else None

    def run_verb(self, *args, bash=None, **extra):
        self.calls.write_text("")
        return subprocess.run([bash or BASH, str(self.script), *args], env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)

    def sync(self, fence, code=0, bash=None, **extra):
        result = self.run_verb("sync", bash=bash, FAKE_FENCE=fence, **extra)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def called(self, prefix):
        return [line for line in self.calls.read_text().splitlines() if line.startswith(prefix)]


class TheHubLeads(Machine):
    def test_the_hub_runs_auto_consume_first_and_publishes_its_account(self):
        self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=2)
        self.sync("holder")
        self.assertEqual(self.called("cswap auto"), ["cswap auto --once --strategy consume-first"])
        self.assertEqual(self.published(), TWO)

    def test_the_hub_publishes_the_account_auto_switched_to(self):
        self.publish(ONE)
        self.sync("holder", FAKE_AUTO_TO="3", FAKE_AUTO_RC="0")
        self.assertEqual(self.published(), THREE)

    def test_the_hub_keeps_the_configured_threshold(self):
        self.sync("holder", CSWAP_AUTO_ARGS="--threshold 85")
        self.assertEqual(self.called("cswap auto"),
                         ["cswap auto --once --threshold 85 --strategy consume-first"])

    def test_a_spent_model_allowance_rotates_on_the_general_limits(self):
        # sd:14589: every account's Fable allowance is used up, so the
        # model-bound tick is blocked (3); a second tick, the model
        # cleared, rotates on the 5h/7d limits alone.
        self.publish(ONE)
        self.sync("holder", CSWAP_AUTO_ARGS="--threshold=95 --model=Fable",
                  FAKE_MODEL_RC="3", FAKE_AUTO_TO="3", FAKE_AUTO_RC="0")
        self.assertEqual(self.called("cswap auto"), [
            "cswap auto --once --threshold=95 --model=Fable --strategy consume-first",
            "cswap auto --once --threshold=95 --strategy consume-first --model=",
        ])
        self.assertEqual(self.published(), THREE)

    def test_the_split_model_flag_is_cleared_too(self):
        self.sync("holder", CSWAP_AUTO_ARGS="--model Fable,Opus --threshold 90",
                  FAKE_MODEL_RC="3")
        self.assertEqual(self.called("cswap auto")[1:], [
            "cswap auto --once --threshold 90 --strategy consume-first --model=",
        ])

    def test_every_model_flag_shape_falls_back_on_each_bash(self):
        # sd:14589 review: macOS /bin/bash 3.2 reads an empty array as
        # unbound under set -u, so a model as the only flag skipped the
        # general tick there. Each shape runs on both bashes.
        shells = [BASH] + [b for b in ("/bin/bash",) if os.access(b, os.X_OK) and b != BASH]
        for bash in shells:
            for args, rest in (("--model=Fable", ""), ("--model Fable", ""),
                               ("--threshold 90 --model=Fable", "--threshold 90 ")):
                with self.subTest(bash=bash, args=args):
                    self.sync("holder", bash=bash, CSWAP_AUTO_ARGS=args, FAKE_MODEL_RC="3")
                    self.assertEqual(self.called("cswap auto")[1:], [
                        f"cswap auto --once {rest}--strategy consume-first --model="])

    def test_a_blocked_tick_without_a_model_runs_once(self):
        self.sync("holder", CSWAP_AUTO_ARGS="--threshold 90", FAKE_AUTO_RC="3")
        self.assertEqual(len(self.called("cswap auto")), 1)

    def test_a_model_tick_that_switched_runs_once(self):
        # Exit 0 switched: a second tick would switch again.
        self.sync("holder", CSWAP_AUTO_ARGS="--model=Fable",
                  FAKE_AUTO_TO="3", FAKE_AUTO_RC="0")
        self.assertEqual(len(self.called("cswap auto")), 1)

    def test_an_unchanged_account_writes_no_row(self):
        # One `setting` row per write: a minute job must not add 1440 a day.
        self.publish(ONE)
        self.sync("holder")
        self.assertEqual(self.called("sd config set"), [])

    def test_the_hub_never_switches_to_follow(self):
        self.publish(THREE)
        self.sync("holder")
        self.assertEqual(self.called("cswap switch"), [])
        self.assertEqual(self.published(), ONE)

    def test_a_failed_publish_fails_and_the_next_run_publishes(self):
        # Step: auto switched, then the row write failed. Recovery: the next
        # run compares the row with the active account again.
        self.publish(ONE)
        result = self.sync("holder", code=1, FAKE_AUTO_TO="2", FAKE_AUTO_RC="0", FAKE_SET_FAIL="1")
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync publish",
                      result.stdout)
        self.assertEqual(self.published(), ONE)
        self.sync("holder")
        self.assertEqual(self.published(), TWO)

    def test_a_failed_auto_still_publishes_the_active_account_and_fails(self):
        result = self.sync("holder", code=1, FAKE_AUTO_RC="1")
        self.assertEqual(self.published(), ONE)
        self.assertIn("cswap auto exited 1", result.stderr)

    def test_a_promoted_satellite_leads(self):
        # Failover: the satellite's fence reads holder, so it runs auto and
        # publishes under its own numbering; it follows nobody.
        self.accounts([(1, THREE), (2, ONE), (3, TWO)], active=1)
        self.publish(ONE)
        self.sync("holder")
        self.assertEqual(self.called("cswap auto"), ["cswap auto --once --strategy consume-first"])
        self.assertEqual(self.called("cswap switch"), [])
        self.assertEqual(self.published(), THREE)

    def test_a_fence_that_fails_does_not_lead(self):
        # Failures: the words count only with exit 0. An unknown fence must
        # not make a second leader; this one follows the row.
        self.publish(ONE)
        self.sync("holder", FAKE_FENCE_RC="1")
        self.assertEqual(self.called("cswap auto"), [])
        self.assertEqual(self.called("sd config set"), [])


class SatellitesFollow(Machine):
    def test_a_satellite_switches_to_the_published_account(self):
        self.publish(THREE)
        result = self.sync("elsewhere")
        self.assertEqual(self.called("cswap switch"), ["cswap switch 3"])
        self.assertEqual(self.active(), 3)
        self.assertEqual(self.called("cswap auto"), [])
        self.assertEqual(self.called("sd config set"), [])
        self.assertIn("switched to account 3", result.stdout)

    def test_a_satellite_maps_the_account_by_its_uuid_not_its_number(self):
        self.accounts([(1, THREE), (2, ONE), (3, TWO)], active=2)
        self.publish(TWO)
        self.sync("elsewhere")
        self.assertEqual(self.called("cswap switch"), ["cswap switch 3"])

    def test_a_satellite_on_the_account_does_not_switch(self):
        self.publish(ONE)
        result = self.sync("elsewhere")
        self.assertEqual(self.called("cswap switch"), [])
        self.assertIn("account 1 already active", result.stdout)

    def test_an_unknown_uuid_never_switches(self):
        self.publish(STRANGER)
        result = self.sync("elsewhere", code=1)
        self.assertEqual(self.called("cswap switch"), [])
        self.assertIn(f"no account here has organizationUuid {STRANGER}", result.stderr)

    def test_a_uuid_two_accounts_share_never_switches(self):
        self.accounts([(1, ONE), (2, TWO), (3, TWO)], active=1)
        self.publish(TWO)
        result = self.sync("elsewhere", code=1)
        self.assertEqual(self.called("cswap switch"), [])
        self.assertIn("2 accounts here have organizationUuid", result.stderr)

    def test_an_unreadable_hub_never_switches(self):
        self.publish(THREE)
        result = self.sync("unknown", code=1, FAKE_SD_DOWN="1")
        self.assertEqual(self.called("cswap switch"), [])
        self.assertIn("cannot read the hub's account", result.stderr)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)

    def test_an_unpublished_account_never_switches(self):
        result = self.sync("elsewhere", code=1)
        self.assertEqual(self.called("cswap switch"), [])
        self.assertIn("is not set", result.stderr)

    def test_a_row_that_is_no_uuid_never_switches(self):
        self.publish("not-a-uuid")
        self.sync("elsewhere", code=1)
        self.assertEqual(self.called("cswap switch"), [])

    def test_a_failed_switch_fails_and_the_next_run_switches(self):
        self.publish(TWO)
        self.sync("elsewhere", code=1, FAKE_SWITCH_FAIL="1")
        self.assertEqual(self.active(), 1)
        self.sync("elsewhere")
        self.assertEqual(self.active(), 2)

    def test_a_failed_account_list_never_switches(self):
        self.publish(TWO)
        self.sync("elsewhere", code=1, FAKE_LIST_FAIL="1")
        self.assertEqual(self.called("cswap switch"), [])


# What sd prints when the tailnet drops: the hub times out, or Tailscale
# cannot name this node (two satellites, 2026-11-05).
UNREACHABLE = ("HubUnreachable: the sd hub at hub.example.test:8769 is unreachable: "
               "timed out (named in /home/.config/sd/hub.json)")
# The hub's admission check could not ask Tailscale who the peer is.
WHOIS_FAILED = ("PeerRefused: refused the peer 192.0.2.7:4242: tailscale whois failed: "
                "peer not found; this hub admits only operator's untagged nodes")
TAILNET_DOWN = ("Fenced: refused: this machine is not the hub: Tailscale does not name "
                "this node, so it cannot match hub.example.test: this node is not "
                "connected to the Tailscale control plane, so its name may be stale")


class APinFollow(Machine):
    """The hub moved its sd_db build; this satellite has not followed yet.

    `repo-sync.sh follow` catches up within its job's slot and its 600 s
    bound, so a read refused for the build is no failure until it lasts
    (system sd:7407).
    """

    def count(self):
        path = self.tmp / "local-cswap/state/build-refusals"
        return path.read_text().split()[0] if path.exists() else None

    def seed(self, text, age=1800):
        # A bare count gets a first refusal `age` seconds ago, past the
        # window, so the count alone decides (sd:14001).
        if text.strip().isdigit() and int(text) > 0:
            text = f"{text.strip()} {int(time.time()) - age}\n"
        (self.tmp / "local-cswap/state").mkdir(exist_ok=True)
        (self.tmp / "local-cswap/state/build-refusals").write_text(text)

    def test_a_faster_installed_copy_fails_only_after_the_window(self):
        # sd:14001: an installed copy of the older two-minute job reached
        # 6 refusals after about 12 minutes and failed; the window is
        # time, so 6 quick refusals only skip.
        self.publish(THREE)
        self.seed("5", age=600)
        result = self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
        self.assertEqual(self.count(), "6")
        self.seed("6", age=1500)
        result = self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertIn("6 or more runs in a row could not read the hub's account", result.stderr)

    def test_a_count_without_its_first_epoch_starts_the_window(self):
        # Older state holds the count alone; a clock that went back
        # leaves a first epoch in the future. Both start the window now.
        self.publish(THREE)
        for text in ("5\n", f"5 {int(time.time()) + 3600}\n"):
            with self.subTest(text):
                (self.tmp / "local-cswap/state").mkdir(exist_ok=True)
                (self.tmp / "local-cswap/state/build-refusals").write_text(text)
                result = self.sync("elsewhere", FAKE_SD_MISMATCH="1")
                self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
                self.assertEqual(self.count(), "6")

    def test_a_read_the_hub_refuses_for_its_build_skips_and_switches_nothing(self):
        self.publish(THREE)
        result = self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertIn("skipped: the hub refuses this sd_db build until repo-sync.sh follow "
                      "catches up (run 1 of 6); nothing switched", result.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
        self.assertEqual(self.called("cswap switch"), [])
        self.assertEqual(self.active(), 1)
        self.assertEqual(self.count(), "1")
        # No count file yet is the normal first run, not an error (sd:14220).
        self.assertNotIn("No such file", result.stderr)

    def test_the_read_starts_no_follow_its_bound_would_cut(self):
        # sd's own follow takes up to 600 s; the 60 s bound killed it each
        # minute, part way through its move.
        self.publish(THREE)
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertEqual(self.called("follow"), [])

    def test_a_refusal_that_outlasts_the_follow_window_fails(self):
        self.publish(THREE)
        self.seed("4\n")
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertEqual(self.count(), "5")
        result = self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)
        self.assertIn("6 or more runs in a row could not read the hub's account", result.stderr)
        self.assertIn("this run: the hub refuses this sd_db build", result.stderr)
        self.assertEqual(self.called("cswap switch"), [])
        # It keeps failing, one open report, until a read passes.
        self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertEqual(self.count(), "7")

    def test_a_repeat_failure_prints_the_same_error_line(self):
        # The runner quotes a failed run's last error line as the alert's
        # basis (local-cron-jobs/last_error.py), and a repeat folds into
        # the open alert only while that line stays the same: the count
        # in it opened one alert a run, 30 in a week. The count stays on
        # stdout, in a line the runner does not read as an error.
        self.publish(THREE)
        self.seed("5\n")
        first = self.sync("elsewhere", code=1, FAKE_SD_UNREACHABLE=UNREACHABLE)
        second = self.sync("elsewhere", code=1, FAKE_SD_UNREACHABLE=UNREACHABLE)
        self.assertEqual(self.count(), "7")
        self.assertEqual(first.stderr, second.stderr)
        self.assertIn("run 6 in a row with no read of the hub's account", first.stdout)
        self.assertIn("run 7 in a row with no read of the hub's account", second.stdout)
        sys.path.insert(0, str(FOLDER.parent / "local-cron-jobs"))
        try:
            import last_error
        finally:
            sys.path.pop(0)
        lines = {last_error.last_error("cswap-sync", run.stdout + run.stderr, 1)
                 for run in (first, second)}
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("could not read the hub's account", lines.pop())

    def test_a_good_read_clears_the_count(self):
        self.publish(THREE)
        self.seed("5\n")
        self.sync("elsewhere")
        self.assertIsNone(self.count())
        self.assertEqual(self.active(), 3)
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertEqual(self.count(), "1")

    def test_a_count_that_is_no_number_starts_again(self):
        # Older state: a file a killed write left half written.
        self.publish(THREE)
        self.seed("")
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertEqual(self.count(), "1")

    def test_a_count_that_cannot_be_written_fails(self):
        # Failures: a run that cannot count would skip for ever.
        self.publish(THREE)
        (self.tmp / "local-cswap/state").write_text("a file where the folder goes\n")
        result = self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)
        self.assertEqual(self.called("cswap switch"), [])
        # A good read does not switch here: with no state folder the
        # reconnect lock does not open, and no lock means no switch
        # (sd:9427 class pass). The run fails, so it shows.
        result = self.sync("elsewhere", code=1)
        self.assertEqual(self.active(), 1)
        self.assertIn("one step failed: cswap sync lock", result.stdout)

    def test_another_read_failure_still_fails_at_once(self):
        self.publish(THREE)
        self.seed("3\n")
        result = self.sync("elsewhere", code=1, FAKE_SD_DOWN="1")
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)
        self.assertEqual(self.count(), "3")

    def test_an_unreachable_hub_skips_until_it_lasts(self):
        # A tailnet blip of a minute or two opened a report each time on
        # both satellites (sd:7650): an unreachable hub counts like a
        # build refusal and fails from the 6th run in a row.
        for text in (UNREACHABLE, TAILNET_DOWN):
            with self.subTest(text[:20]):
                self.publish(THREE)
                self.seed("0\n")
                result = self.sync("elsewhere", FAKE_SD_UNREACHABLE=text)
                self.assertIn("skipped: the hub is unreachable (run 1 of 6); "
                              "nothing switched", result.stdout)
                self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
                self.assertEqual(self.called("cswap switch"), [])
                self.assertEqual(self.count(), "1")
                self.seed("5\n")
                result = self.sync("elsewhere", code=1, FAKE_SD_UNREACHABLE=text)
                self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                              result.stdout)
                self.assertIn("6 or more runs in a row could not read the hub's account",
                              result.stderr)
                self.assertIn("this run: the hub is unreachable", result.stderr)

    def test_a_slow_or_unadmitted_read_then_a_good_one_files_no_report(self):
        # sd:11359: 145 reports in 30 days, each one read that hit its 60 s
        # bound on a busy hub, or a hub whose `tailscale whois` failed; the
        # next minute's read passed. One such read skips and counts.
        for env in ({"FAKE_SD_SLOW": "1"}, {"FAKE_SD_UNREACHABLE": WHOIS_FAILED}):
            with self.subTest(next(iter(env))):
                self.publish(THREE)
                self.seed("0\n")
                result = self.sync("elsewhere", **env)
                self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
                self.assertIn("(run 1 of 6); nothing switched", result.stdout)
                self.assertEqual(self.called("cswap switch"), [])
                result = self.sync("elsewhere")
                self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)
                self.assertIsNone(self.count())
                self.assertEqual(self.active(), 3)
                self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=1)

    def test_a_slow_read_that_lasts_fails(self):
        self.publish(THREE)
        self.seed("5\n")
        result = self.sync("elsewhere", code=1, FAKE_SD_SLOW="1")
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)
        self.assertIn("this run: the hub did not answer within 60 s", result.stderr)

    def test_a_peer_refusal_for_another_reason_fails_at_once(self):
        self.publish(THREE)
        result = self.sync("elsewhere", code=1, FAKE_SD_UNREACHABLE=(
            "PeerRefused: refused the peer 192.0.2.7:4242: a tagged node; "
            "this hub admits only operator's untagged nodes"))
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: cswap sync read",
                      result.stdout)

    def test_a_mixed_run_of_causes_fails_naming_both(self):
        # Build refusals and unreachable runs share one count (sd:7722):
        # 5 refusals and one unreachable run are no 6 unreachable runs.
        self.publish(THREE)
        self.seed("0\n")
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.seed("5\n")
        result = self.sync("elsewhere", code=1, FAKE_SD_UNREACHABLE=UNREACHABLE)
        self.assertNotIn("unreachable for 6 runs", result.stderr)
        self.assertIn("6 or more runs in a row could not read the hub's account, each one "
                      "a refused sd_db build, an unreachable hub or a read past its bound; "
                      "this run: the hub "
                      "is unreachable", result.stderr)

    def test_status_starts_no_follow_either(self):
        self.publish(ONE)
        result = self.run_verb("status", FAKE_FENCE="elsewhere", FAKE_SD_MISMATCH="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.called("follow"), [])


class RemoteControlReconnects(Machine):
    """sd:9427: a switch drops every Remote Control link; /rc restores it."""

    def panes(self, *rows, where=None):
        path = self.tmp / "herdr.json"
        path.write_text(json.dumps(rows))
        self.env["FAKE_HERDR"] = str(path)
        executable((where or self.stubs) / "herdr", HERDR)

    def prompts(self):
        """Each /rc submitted: the enter after it was typed (sd:9427
        ruling: two send-keys calls, not agent prompt)."""
        return [call for call in self.called("herdr agent send-keys") if call.endswith(" enter")]

    def owe(self, rows, since):
        """Seed rc-owed with rows of the switch at `since`, that switch's
        mark, and sd as listed for it: only the current switch's rows
        take a /rc."""
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        (state / "rc-pending").write_text(f"{since} 42\n")
        (state / "rc-listed").write_text(f"{since} 42 sd\n")
        (state / "rc-owed").write_text(rows)
        return state / "rc-owed"

    def owed(self):
        path = self.script.parent / "state/rc-owed"
        # A row with " sent" or " done" added is a pane sent /rc: no
        # longer owed.
        return [line.split()[1] for line in path.read_text().splitlines()
                if not line.endswith((" sent", " done"))] if path.exists() else []

    def test_rc_is_typed_then_entered_once_the_box_shows_it(self):
        # sd:9427 ruling #70122: herdr's agent prompt queues the Enter
        # 300 ms on with no deadline, so a killed client still delivers.
        # The keys go as two send-keys calls: "/ r c", a read that shows
        # exactly /rc in the box, then "enter".
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere")
        calls = [c for c in self.called("herdr agent") if " w1:p1" in c]
        self.assertEqual(calls[-6:], ["herdr agent send-keys w1:p1 / r c",
                                      "herdr agent read w1:p1 --format ansi",
                                      "herdr agent get w1:p1",
                                      "herdr agent read w1:p1 --format ansi",
                                      "herdr agent get w1:p1",
                                      "herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertEqual(self.called("herdr agent prompt"), [])
        self.assertIn("reconnect: sent /rc to w1:p1\n", result.stdout)
        self.assertEqual(self.owed(), [])

    def test_a_box_that_does_not_show_exactly_rc_gets_no_enter(self):
        # A draft typed in the gap mixes with the /rc: no Enter submits
        # it. No enter went, so the pane stays owed; its box no longer
        # shows exactly /rc, so no later pass types or enters into it.
        # A slash-command menu below the box is no reason to wait; a
        # dialog there is.
        menu = DROPPED.replace("\u276f\u00a0\n", "\u276f\u00a0/rc\n") + \
            "\n  /remote-control (rc)   Continue this session from another device"
        # sd:11172: the menu as Claude draws it (read 2026-11-30): the
        # /rc in the box in colour, and the selected row marked with a
        # \u276f of its own. That row is no second prompt; any other
        # \u276f line below the box, or a menu row inside it, still waits.
        lilac = "\x1b[0m\x1b[38;2;177;185;249m"
        grey = "\x1b[0m\x1b[38;2;153;153;153m"
        live = (f"{DROP_LINE}\n{RULE}\n\u276f\u00a0{lilac}/rc\x1b[0m\n{RULE}\n"
                f"  {lilac}\u276f /remote-control (\x1b[0m\x1b[1m\x1b[38;2;177;185;249mrc"
                f"{lilac})      Disconnect Remote Control\x1b[0m\n"
                f"  {grey}  /sd-resea\x1b[0m\x1b[1mrc{grey}h      Use when the user asks\x1b[0m")
        rows = [(DROPPED.replace("\u276f\u00a0\n", "\u276f\u00a0half a draft/rc\n"), False),
                (DROPPED, False),
                (DROPPED.replace("\u276f\u00a0\n", "\u276f\u00a0/rc\n") + "\n Do you want to proceed?\n 1. Yes",
                 False),
                (menu, True),
                (live, True),
                (live.replace("\u276f /remote-control", "\u276f remote-control"), False),
                (live + "\n  \u276f /rc-two      a second selected row", False),
                (live.replace(f"\u276f\u00a0{lilac}/rc\x1b[0m\n",
                              f"\u276f\u00a0{lilac}/rc\x1b[0m\n\u276f /remote-control\n"), False)]
        for typed, entered in rows:
            with self.subTest(typed=typed[-60:]):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                pathlib.Path(self.env["FAKE_HERDR"] + ".typed").unlink(missing_ok=True)
                result = self.sync("elsewhere", FAKE_TYPED_SCREEN=typed)
                self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
                self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"] if entered else [],
                                 result.stdout)
                self.assertEqual(self.owed(), [] if entered else ["w1:p1"], result.stdout)
                if not entered:
                    self.assertRegex(result.stdout, r"reconnect: typed /rc into w1:p1, but its box then "
                                                    r"showed \(.*\); no enter\n")
                (self.script.parent / "state/rc-owed").unlink(missing_ok=True)

    def test_a_failed_read_or_enter_after_the_typing_leaves_the_rc_to_the_operator(self):
        # Once "/ r c" went, the /rc may sit in the box: a read that
        # fails gets no enter, and the pane stays owed; an enter that
        # fails leaves it sent. Neither is typed into again, as a
        # second /rc would join the first, and no later sync enters
        # it: the operator may have typed that /rc (sd:9427 review).
        rows = [({"FAKE_HERDR_READ_FAIL": "4"}, r"typed /rc into w1:p1, but its box then showed "
                                                r"\(no read, exit 1\); no enter\n", False),
                ({"FAKE_HERDR_ENTER_FAIL": "1"}, r"the enter for /rc in w1:p1 failed or ran over "
                                                 r"5000 ms \(exit 1\); not sent again", True)]
        for fail, why, entered in rows:
            with self.subTest(fail=fail):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                for suffix in (".read", ".typed"):
                    pathlib.Path(self.env["FAKE_HERDR"] + suffix).unlink(missing_ok=True)
                result = self.sync("elsewhere", **fail)
                self.assertRegex(result.stdout, why)
                self.assertEqual(len(self.called("herdr agent send-keys w1:p1 enter")), int(entered))
                self.assertEqual(self.owed(), [] if entered else ["w1:p1"], result.stdout)
                result = self.sync("elsewhere")
                self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)
                self.assertEqual(self.owed(), [] if entered else ["w1:p1"], result.stdout)
                (self.script.parent / "state/rc-owed").unlink(missing_ok=True)

    def test_the_target_is_asked_again_before_the_enter(self):
        # sd:9427 review: the enter skipped the session, status and
        # switch checks. A pane that restarted, or turned busy, after
        # the typed read got the Enter in its new session, where it
        # could submit input or accept a dialog. The third get, the one
        # after the typing, finds the change; the enter does not go.
        mark = self.script.parent / "state/rc-pending"
        rows = [({}, {"gets": 3, "session": "s9"}, "s9"),
                ({}, {"gets": 3, "status": "blocked"}, "blocked"),
                ({"FAKE_SWITCH_AT_GET": "3", "FAKE_SWITCH_AT_MARK": str(mark)}, None, "a newer switch")]
        for env, later, why in rows:
            with self.subTest(why=why):
                self.publish(ONE if self.active() == 3 else THREE)
                row = ["w1:p1", "claude", "idle", "s1", DROPPED] + ([later] if later else [])
                self.panes(row)
                for suffix in (".read", ".typed"):
                    pathlib.Path(self.env["FAKE_HERDR"] + suffix).unlink(missing_ok=True)
                result = self.sync("elsewhere", **env)
                self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
                self.assertEqual(self.prompts(), [], result.stdout)
                self.assertIn("reconnect: typed /rc into w1:p1, but it changed before the enter", result.stdout)
                self.assertIn(why, result.stdout)
                self.assertIn("; no enter\n", result.stdout)
                (self.script.parent / "state/rc-owed").unlink(missing_ok=True)

    def test_a_new_session_during_the_last_read_gets_no_enter(self):
        # sd:9427 review: the session was asked before the last screen
        # read only. A pane that changed session during that read, and
        # drew the same /rc box, took the Enter in its new session. The
        # fourth get, after the last read, finds the change.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"gets": 4, "session": "s9"}])
        result = self.sync("elsewhere")
        self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertIn("reconnect: typed /rc into w1:p1, but it changed before the enter "
                      "(w1:p1 s9 idle); no enter\n", result.stdout)

    def test_an_operator_s_own_rc_in_an_owed_pane_gets_no_enter(self):
        # sd:9427 review: a box showing exactly /rc took the enter as
        # the typing of a stopped pass, though cswap typed nothing
        # there: the operator's own unsubmitted /rc was submitted. Only
        # a row cswap marked typed before it typed takes that enter.
        now = int(time.time())
        self.owe(f"sd w1:p1 s1 {now}\n", now)
        self.publish(ONE)  # no switch: the seeded mark is the one listed
        self.panes(["w1:p1", "claude", "idle", "s1",
                    DROPPED.replace("❯ \n", "❯ /rc\n")])
        result = self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)

    def test_no_later_pass_enters_a_rc_it_did_not_type(self):
        # sd:9427 review, class pass: a pass that found /rc in a sent or
        # typed row's box sent the enter as a stopped pass's recovery.
        # The operator may have cleared that /rc and typed their own:
        # the box reads the same. Only the pass that typed sends the
        # enter; a /rc left in a box waits for the operator.
        for mark in ("sent", "typed"):
            with self.subTest(mark=mark):
                now = int(time.time())
                self.owe(f"sd w1:p1 s1 {now} {mark}\n", now)
                self.publish(ONE)  # no switch: the seeded mark is the one listed
                self.panes(["w1:p1", "claude", "idle", "s1",
                            DROPPED.replace("\u276f\u00a0\n", "\u276f\u00a0/rc\n")])
                result = self.sync("elsewhere")
                self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)

    def test_the_enter_reads_the_gap_and_switch_after_the_sent_mark_moves_in(self):
        # sd:9427 review: the gap, budget and switch were read before
        # the sent mark moved in; a slow rename used up the gap, or a
        # switch landed during it, and the enter still went on the old
        # checks. They are read after the rename.
        # The gap leaves the checks room on a loaded gate (sd:10057).
        hooks = {"slow": 'mv() { case "${1-}" in *rc-owed.sent) sleep 6;; esac; command mv "$@"; }\n',
                 "switch": 'mv() { local s _; case "${1-}" in *rc-owed.sent)\n'
                           '  read -r s _ <"$RC_PENDING"; builtin printf "%s 4343\\n" $((s + 1)) >"$RC_PENDING";;\n'
                           'esac; command mv "$@"; }\n'}
        for why, hook in hooks.items():
            with self.subTest(why=why):
                env = self.tmp / f"mv-{why}.sh"
                env.write_text(hook)
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                pathlib.Path(self.env["FAKE_HERDR"] + ".typed").unlink(missing_ok=True)
                result = self.sync("elsewhere", BASH_ENV=str(env), CSWAP_RC_GAP_MS="5000")
                self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
                self.assertEqual(self.prompts(), [], result.stdout)
                (self.script.parent / "state/rc-owed").unlink(missing_ok=True)

    def test_a_draft_typed_during_the_last_get_gets_no_enter(self):
        # sd:9427 review: the operator replaced /rc with a draft while
        # the get after the typed read ran; the session still said idle,
        # and the Enter submitted the draft. The screen is read again
        # after that get and must match the typed read.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_DRAFT_AT_GET="3")
        self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertIn("reconnect: typed /rc into w1:p1, but it changed before the enter "
                      "(its screen moved during the check); no enter\n", result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"])

    def test_a_budget_spent_after_the_typing_still_sends_the_enter(self):
        # sd:9427 review (cswap.sh:640, :744, :185): the enter's calls
        # were cut by the pass budget, read in whole seconds, so a
        # typing let through with under a second left stranded /rc in
        # an idle box, where no later pass enters it. The typing waits
        # for a gap of budget; once typed, only the gap bounds the
        # enter. The stub clock jumps past the budget at the fifth
        # read, between the typing and the enter.
        clock = self.tmp / "clock"
        executable(self.stubs / "date", '#!/bin/sh\n'
                   'if [ "$1" = +%s ] && [ -f "$FAKE_CLOCK" ]; then\n'
                   '  echo $(( $(/bin/date +%s) + $(cat "$FAKE_CLOCK") )); exit 0\nfi\n'
                   'exec /bin/date "$@"\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_CLOCK=str(clock), FAKE_CLOCK_JUMP_AT="5", FAKE_CLOCK_JUMP="61")
        self.assertIn("herdr agent send-keys w1:p1 / r c", self.called("herdr agent send-keys"))
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertEqual(self.owed(), [])

    def test_the_shipped_gap_fits_the_checks_on_a_loaded_machine(self):
        # sd:9427 review (cswap.sh:77): the 1000 ms default was under
        # what the checks cost on a loaded machine, and every test here
        # raised the gap, so none ran the shipped value. herdr calls of
        # 250 ms each, as under load: the default gap sends /rc.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_HERDR_SLOW="0.25", FAKE_HERDR_GET_SLOW="0.25")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertEqual(self.owed(), [])

    def test_a_switch_sends_rc_to_idle_panes_only(self):
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED],
                   ["w1:p2", "claude", "done", "s2", DROPPED],
                   ["w1:p3", "claude", "working", "s3", DROPPED],
                   ["w1:p4", "claude", "blocked", "s4", DROPPED],
                   ["w1:p5", "codex", "idle", "s5", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter", "herdr agent send-keys w1:p2 enter"])
        self.assertEqual(self.owed(), ["w1:p3", "w1:p4"])
        # herdr took each send (sd:9427 review: --timeout without --wait
        # was refused before any key went out).
        self.assertIn("reconnect: sent /rc to w1:p1\n", result.stdout)
        self.assertIn("reconnect: sent /rc to w1:p2\n", result.stdout)
        self.assertIn("2 pane(s) still owe /rc", result.stdout)

    def test_a_busy_pane_gets_rc_once_it_is_idle(self):
        self.publish(THREE)
        self.panes(["w1:p3", "claude", "working", "s3", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.panes(["w1:p3", "claude", "idle", "s3", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p3 enter"])
        self.assertEqual(self.owed(), [])

    def test_slow_panes_neither_delay_the_switch_nor_outrun_the_budget(self):
        # sd:9282 lane review: owed panes were read before the account
        # sync, with no shared deadline. Now the switch comes first, and
        # the pass stops at its budget; the panes it did not reach stay
        # owed, and a later sync sends them.
        owed = self.script.parent / "state/rc-owed"
        owed.parent.mkdir(exist_ok=True)
        now = int(time.time())
        owed.write_text("".join(f"sd w1:p{n} s{n} {now}\n" for n in (1, 2, 3)))
        self.publish(THREE)
        self.panes(*(["w1:p%d" % n, "claude", "idle", "s%d" % n, DROPPED] for n in (1, 2, 3)))
        # w1:p1 takes five 1 s reads: the pass's, the send's two and
        # two between "/ r c" and "enter" (sd:9427 ruling #70122), and
        # four gets. A typing needs a gap of budget left for its enter
        # (sd:9427 review): w1:p2 is reached with less, and waits.
        result = self.sync("elsewhere", FAKE_HERDR_SLOW="1", CSWAP_RC_BUDGET="12", CSWAP_RC_GAP_MS="4000")
        calls = self.calls.read_text().splitlines()
        first_read = next(i for i, c in enumerate(calls) if c.startswith("herdr agent read"))
        self.assertLess(next(i for i, c in enumerate(calls) if c.startswith("cswap switch")), first_read)
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertEqual(self.owed(), ["w1:p2", "w1:p3"], result.stdout)
        self.assertIn("reconnect: the 12s budget ", result.stdout)
        self.assertEqual(self.called("herdr agent send-keys w1:p2"), [], result.stdout)
        self.assertEqual(self.called("herdr agent send-keys w1:p3"), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p2 enter", "herdr agent send-keys w1:p3 enter"],
                         result.stdout)
        self.assertEqual(self.owed(), [])

    def test_the_budget_bounds_each_herdr_call_not_only_pane_entry(self):
        # sd:9427 advisory: a pane entered near the deadline still made
        # herdr calls of 10 s each, and the agent list ran outside it.
        now = int(time.time())
        self.owe("sd w1:p1 s1 %d\n" % now, now)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        for slow in ({"FAKE_HERDR_SLOW": "8"}, {"FAKE_HERDR_LIST_SLOW": "8"}):
            with self.subTest(slow=slow):
                self.publish(ONE)
                start = time.monotonic()
                self.sync("elsewhere", CSWAP_RC_BUDGET="2", **slow)
                self.assertLess(time.monotonic() - start, 6)
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.owed(), ["w1:p1"])
        # Each running session (default, sd) gets its own budget and
        # at most one bounded list (sd:10687 review).
        self.assertLessEqual(len(self.called("herdr agent list")), 2)

    def test_a_slow_herdr_session_does_not_starve_the_next(self):
        # sd:10687 review: with one budget for the sync, a default
        # session whose list hangs spent it all, every sync, and sd's
        # panes never got /rc. Each session gets its own budget.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        start = time.monotonic()
        result = self.sync("elsewhere", CSWAP_RC_BUDGET="4", CSWAP_RC_GAP_MS="1000",
                           FAKE_HERDR_LIST_SLOW="30", FAKE_HERDR_LIST_SLOW_IN="default")
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_two_switches_in_one_second_each_owe_their_panes(self):
        # Owed rows carry their switch's second: a second switch within
        # it kept the first one's sent row, and its pane got no /rc. A
        # `date` stub holds the clock; each mark is later than the last.
        executable(self.stubs / "date", '#!/bin/sh\n[ "$1" = +%s ] && { echo 1795000000; exit 0; }\n'
                                        'exec /bin/date "$@"\n')
        for account in (THREE, ONE):
            self.publish(account)
            self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
            result = self.sync("elsewhere")
            self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_the_managed_herdr_session_is_the_one_asked(self):
        # Review on sd:9427: cron's herdr calls went to herdr's default
        # session, not local-herdr's `sd`; an empty default list cleared
        # the pending switch. A pane inside another session inherits its
        # socket path, which must not win either. HERDR_SESSION overrides,
        # as in local-herdr.
        for extra in ({}, {"HERDR_SOCKET_PATH": "/nowhere.sock"},
                      {"HERDR_SESSION": "work", "FAKE_HERDR_SESSION": "work"}):
            with self.subTest(extra=extra):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                self.sync("elsewhere", **extra)
                self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
                self.assertEqual(self.owed(), [])

    def test_every_running_herdr_session_is_asked(self):
        # sd:10687: the operator's own panes run in herdr's default
        # session, builders in sd; a sync asked sd only, and no
        # interactive pane got /rc. With no HERDR_SESSION a sync asks
        # each running session; a session list that does not answer
        # asks sd, as before.
        for session, extra in (("default", {}), ("sd", {}),
                               ("sd", {"FAKE_HERDR_SESSIONS_DOWN": "1"})):
            with self.subTest(session=session, extra=extra):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                result = self.sync("elsewhere", FAKE_HERDR_SESSION=session, **extra)
                self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
                self.assertEqual(self.owed(), [])

    def test_every_reconnect_pass_ends_by_twice_the_budget(self):
        # sd:10687 review: each session's pass had its own budget, so
        # many slow sessions plus the auto tick could pass the job's 5
        # minute limit. All passes together end by twice the budget.
        # Twice 6 s is 12; one budget per pass is at least 30. The 20 s
        # bound leaves 8 s for a loaded gate: 8 under twice 3 s failed
        # at 9.8 s under load 40 (sd:10699 lane).
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        start = time.monotonic()
        self.sync("elsewhere", CSWAP_RC_BUDGET="6", FAKE_HERDR_LIST_SLOW="60",
                  FAKE_HERDR_SESSIONS="a b c d")
        self.assertLess(time.monotonic() - start, 20)

    def test_reconnect_ends_inside_the_sync_limit(self):
        # sd:10687 lane review: the auto tick and the publish can use
        # most of JOB_TIMEOUT first, so reconnect ends by the time the
        # sync has left, not only by twice its budget.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        start = time.monotonic()
        self.sync("elsewhere", CSWAP_RC_BUDGET="4", CSWAP_RC_SYNC_LIMIT="2",
                  FAKE_HERDR_LIST_SLOW="30", FAKE_HERDR_SESSIONS="a b")
        self.assertLess(time.monotonic() - start, 6)

    def test_the_session_list_ends_inside_the_sync_limit(self):
        # sd:10689: the session list was bounded by the pass budget
        # (60 s), not by what the sync had left, so a slow list could
        # run past RC_SYNC_LIMIT.
        self.publish(THREE)
        self.panes()
        start = time.monotonic()
        self.sync("elsewhere", CSWAP_RC_SYNC_LIMIT="2", FAKE_HERDR_SESSIONS_SLOW="30")
        self.assertLess(time.monotonic() - start, 8)

    def test_each_sync_starts_from_the_next_session(self):
        # sd:10687 lane review: with the sessions always asked in one
        # order, slow early sessions kept the last from its turn until
        # its switch expired. The first session moves on every sync.
        self.publish(THREE)
        self.panes()
        log = self.calls.with_name("lists")
        firsts = []
        for account in (TWO, THREE, ONE):
            self.publish(account)
            log.write_text("")
            self.sync("elsewhere", FAKE_HERDR_SESSIONS="a b c",
                      FAKE_LIST_LOG=str(log))
            firsts.append((log.read_text().split() or [None])[0])
        self.assertEqual(firsts, ["a", "b", "c"])

    def test_a_sync_with_no_time_left_lists_no_session(self):
        # sd:10687 lane review: the session list ran even with the sync
        # past its limit, so it could still pass JOB_TIMEOUT.
        self.publish(THREE)
        self.panes()
        out = self.sync("elsewhere", CSWAP_RC_SYNC_LIMIT="0")
        self.assertNotIn("herdr session list --json", self.calls.read_text())
        self.assertIn("no time left", out.stdout)

    def test_a_fallback_sync_does_not_move_the_turn(self):
        # sd:10687 lane review: a sync whose session list failed asked
        # sd alone but moved the turn, so with listing and fallback syncs
        # in turn the same session went first every listing sync.
        self.panes()
        log = self.calls.with_name("lists")
        firsts = []
        for account, down in ((TWO, False), (THREE, True), (ONE, False)):
            self.publish(account)
            log.write_text("")
            extra = {"FAKE_HERDR_SESSIONS_DOWN": "1"} if down else {}
            self.sync("elsewhere", FAKE_HERDR_SESSIONS="a b",
                      FAKE_LIST_LOG=str(log), **extra)
            if not down:
                firsts.append((log.read_text().split() or [None])[0])
        self.assertEqual(firsts, ["a", "b"])

    def test_a_malformed_session_entry_drops_only_itself(self):
        # sd:10689: one entry that was no object raised in the session
        # list's reader, so every session fell back to sd and the sync
        # printed a traceback. A bad entry is skipped; a list of no
        # readable shape asks sd, with no traceback.
        good = '{"name": "default", "running": true}'
        for raw, session in (('{"sessions": [null, 7, "x", {"name": 3}, %s]}' % good, "default"),
                             ('{"sessions": [{"name": "a\\nb", "running": true}, %s]}' % good,
                              "default"),
                             ('{"sessions": null}', "sd"), ('[1]', "sd"), ('not json', "sd"),
                             ('', "sd")):
            with self.subTest(raw=raw):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                result = self.sync("elsewhere", FAKE_HERDR_SESSION=session,
                                   FAKE_HERDR_SESSIONS_RAW=raw)
                self.assertNotIn("Traceback", result.stdout + result.stderr)
                self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"],
                                 result.stdout)

    def test_an_expired_row_lists_no_session(self):
        # sd:10689: an unsent row of a switch older than RC_OWED_FOR, in
        # a session that stopped, made each sync list herdr's sessions;
        # no pass of that session ever ran to drop it. With no current
        # switch every unsent row is stale: it goes, and nothing lists.
        old = int(time.time()) - 2 * 86400
        owed = self.owe("stopped w1:p1 s1 %d\nsd w2:p1 s2 %d sent\n" % (old, old), old)
        self.publish(ONE)
        self.panes()
        for _ in range(2):
            self.sync("elsewhere")
            self.assertNotIn("herdr session list --json", self.calls.read_text())
        self.assertEqual(owed.read_text(), "sd w2:p1 s2 %d sent\n" % old)

    def test_a_drop_banner_printed_hours_after_the_switch_gets_rc(self):
        # sd:11814: an idle pane kept the old active banner for hours and
        # printed its drop only later; the 30-minute window had dropped
        # its row by then, so no /rc went. The row stays owed for a day.
        old = int(time.time()) - 3 * 3600
        self.owe("sd w1:p1 s1 %d\n" % old, old)
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", CONNECTED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"],
                         result.stdout)

    def test_session_names_compare_as_text(self):
        # sd:10687 review: awk compared session names as numbers, so a
        # sync over session 1 read session 01's owed row as its own,
        # found no such pane and dropped it.
        now = int(time.time())
        owed = self.owe("01 w1:p1 s1 %d\n" % now, now)
        self.publish(ONE)
        self.panes()
        self.sync("elsewhere", HERDR_SESSION="1", FAKE_HERDR_SESSION="1")
        self.assertEqual(owed.read_text(), "01 w1:p1 s1 %d\n" % now)

    def test_a_pane_owed_in_another_herdr_session_outlives_this_sync(self):
        # sd:9427 blocker (cswap.sh:409): the owed list kept no herdr
        # session, so a cron sync over sd read a pane owed in session
        # work as gone and dropped it. Each sync touches its own rows.
        work = {"HERDR_SESSION": "work", "FAKE_HERDR_SESSION": "work"}
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("elsewhere", **work)
        self.assertEqual(self.owed(), ["w1:p1"])
        # A later switch, listed in sd, owes sd's panes beside it.
        self.publish(ONE)
        result = self.sync("elsewhere", FAKE_HERDR_SESSION="work")
        self.assertNotIn("w1:p1 is gone", result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"])
        self.sync("elsewhere", FAKE_HERDR_SESSION="work")
        self.assertEqual(self.owed(), ["w1:p1"])
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere", **work)
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.assertEqual(self.owed(), [])

    def test_each_herdr_session_lists_its_panes_for_a_switch(self):
        # Review on sd:9427 (cswap.sh:374): the first session to list,
        # even an empty one, cleared the machine-wide mark, so the panes
        # of session work were never owed for that switch.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("elsewhere", FAKE_HERDR_SESSION="work")
        self.assertEqual(self.owed(), [])
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere", HERDR_SESSION="work", FAKE_HERDR_SESSION="work")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        # Once listed, a session lists no second time for one switch.
        self.sync("elsewhere", HERDR_SESSION="work", FAKE_HERDR_SESSION="work")
        self.assertEqual(self.prompts(), [])

    def test_a_sync_while_another_reconnects_leaves_the_state_alone(self):
        # Review on sd:9427 (cswap.sh:467): a cron sync and a manual one
        # each rewrote rc-owed through rc-owed.new; the last writer lost
        # the other's rows. One reconnect pass runs at a time: the other
        # sync skips, and its rows stay for the next.
        import fcntl
        now = int(time.time())
        rows = "sd w1:p1 s1 %d\n" % now
        owed = self.owe(rows, now)
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        with open(self.script.parent / "state/rc-lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(owed.read_text(), rows)
        self.assertIn("reconnect: skipped: another sync is reconnecting", result.stdout)
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_no_switch_lands_while_a_reconnect_pass_runs(self):
        # sd:9427 review (cswap.sh:889, :977): a sync switched while
        # another sync's pass ran, and before its new mark was in, that
        # pass sent /rc for the older mark under the new account. A
        # switch now takes the reconnect lock; held, the switch waits
        # for the next sync, and the account stays.
        import fcntl
        for fence, extra in (("elsewhere", {}),
                             ("holder", {"FAKE_AUTO_TO": "3", "FAKE_AUTO_RC": "0"})):
            with self.subTest(fence=fence):
                self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=1)
                self.publish(THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                (self.script.parent / "state").mkdir(exist_ok=True)
                with open(self.script.parent / "state/rc-lock", "a") as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    result = self.sync(fence, **extra)
                self.assertEqual(self.called("cswap switch") + self.called("cswap auto"), [],
                                 result.stdout)
                self.assertEqual(self.active(), 1)
                self.assertIn("another sync is reconnecting", result.stdout)
                self.sync(fence, **extra)
                self.assertEqual(self.active(), 3)

    def test_no_mark_write_while_another_sync_holds_the_lock(self):
        # sd:9427 review (cswap.sh:1002, :910, :924): a manual sync read
        # the active account before a scheduled sync's switch, then
        # wrote its mark over the new one; a fresh epoch listed every
        # pane again, and each got a second /rc. Every mark write now
        # goes under the reconnect lock, with the account read there.
        import fcntl
        now = int(time.time())
        for fence in ("elsewhere", "holder"):
            for mark_text in (f"{now} 1 {TWO}\n", "1000 1\n"):
                with self.subTest(fence=fence, mark=mark_text):
                    self.accounts([(1, ONE), (2, TWO)], active=1)
                    self.publish(ONE)
                    mark = self.script.parent / "state/rc-pending"
                    mark.parent.mkdir(exist_ok=True)
                    mark.write_text(mark_text)
                    with open(self.script.parent / "state/rc-lock", "a") as held:
                        fcntl.flock(held, fcntl.LOCK_EX)
                        self.sync(fence)
                    self.assertEqual(mark.read_text(), mark_text)

    def test_a_lock_that_does_not_open_switches_and_marks_nothing(self):
        # sd:9427 class pass (cswap.sh:1015, :916, :930): a lock that
        # did not open let the sync go on unlocked, so two such syncs
        # could still write over a newer switch mark and send /rc
        # twice. No lock now means no switch and no mark write: the
        # sync fails, and the next one that opens the lock does both.
        now = int(time.time())
        state = self.script.parent / "state"
        cases = [("elsewhere", {}, f"{now} 1 {TWO}\n"),
                 ("elsewhere", {}, "1000 1\n"),
                 ("holder", {"FAKE_AUTO_TO": "3", "FAKE_AUTO_RC": "0"}, f"{now} 1 {TWO}\n"),
                 ("holder", {"FAKE_AUTO_TO": "3", "FAKE_AUTO_RC": "0"}, "1000 1\n"),
                 ("holder", {}, f"{now} 1 {TWO}\n")]
        for fence, extra, mark_text in cases:
            with self.subTest(fence=fence, extra=extra, mark=mark_text):
                shutil.rmtree(state, ignore_errors=True)
                (state / "rc-lock").mkdir(parents=True)  # opens for no write
                (state / "rc-pending").write_text(mark_text)
                self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=1)
                self.publish(THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                result = self.sync(fence, code=1, **extra)
                self.assertEqual(self.called("cswap switch") + self.called("cswap auto"), [],
                                 result.stdout)
                self.assertEqual(self.active(), 1)
                self.assertEqual((state / "rc-pending").read_text(), mark_text)
                self.assertEqual(self.called("herdr"), [], result.stdout)
                self.assertIn("one step failed: cswap sync lock", result.stdout)
        shutil.rmtree(state)
        self.publish(THREE)
        self.sync("elsewhere")
        self.assertEqual(self.active(), 3)

    def test_no_sync_deletes_a_switch_mark(self):
        # Review on sd:9427 (cswap.sh:348): the expiry branch deleted
        # the mark, and a switch could land between its read and the
        # delete. An old mark owes nothing and keeps its epoch and pid;
        # a sync with no switch only adds the active account to one
        # that names none (sd:9427 class pass).
        mark = self.script.parent / "state/rc-pending"
        mark.parent.mkdir(exist_ok=True)
        mark.write_text("1000 1\n")
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(mark.read_text(), f"1000 1 {ONE}\n")
        self.sync("elsewhere")
        self.assertEqual(mark.read_text(), f"1000 1 {ONE}\n")
        self.assertEqual(self.called("herdr"), [])

    def test_a_list_marks_only_the_switch_it_read(self):
        # Review on sd:9427: a switch during the list must not be marked
        # listed by that list; the next sync lists again for it.
        mark = self.script.parent / "state/rc-pending"
        self.env["FAKE_HERDR_SESSIONS"] = "sd"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("elsewhere", FAKE_SWITCH_DURING_LIST=str(mark))
        self.sync("elsewhere")
        self.assertEqual(len(self.called("herdr agent list")), 1)
        listed = (self.script.parent / "state/rc-listed").read_text().split("\n")
        # The listed line names the switch by epoch and pid, not account.
        self.assertIn(" ".join(mark.read_text().split()[:2]) + " sd", listed)

    def test_rows_of_an_older_switch_get_no_rc(self):
        # Class pass, last round on sd:9427: the pass acted on owed rows
        # that were not the current switch's. Each row below is one way
        # an older switch's rows reach the pass; each sent /rc then, and
        # the newer switch's listing sent a second one to a pane whose
        # drop banner was not yet redrawn.
        # 1. The newer switch's owed write failed (review finding).
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        now = int(time.time())
        (state / "rc-pending").write_text(f"{now} 42\n")
        (state / "rc-owed").write_text(f"sd w1:p1 s1 {now - 60}\n")
        failing = self.tmp / "failing-printf.sh"
        failing.write_text(f'printf() {{ case "$*" in *"w1:p1 s1 {now}"*) return 1;; esac; builtin printf "$@"; }}\n')
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(failing))
        self.assertEqual(self.prompts(), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_switch_during_the_listing_leaves_its_rows_unsent(self):
        # 2. A newer switch landed while this sync listed the older one.
        mark = self.script.parent / "state/rc-pending"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_SWITCH_DURING_LIST=str(mark))
        self.assertEqual(self.prompts(), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_switch_during_the_pass_stops_the_send(self):
        # 3. A newer switch landed between the plan and the keys.
        mark = self.script.parent / "state/rc-pending"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_SWITCH_DURING_GET=str(mark))
        self.assertEqual(self.prompts(), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_an_unreadable_owed_list_is_never_replaced(self):
        # Review on sd:9427 (cswap.sh:380): a failed read of the other
        # sessions' rows was masked, and the rewrite dropped them.
        owed = self.script.parent / "state/rc-owed"
        owed.parent.mkdir(exist_ok=True)
        rows = "work w9:p9 s9 %d\n" % int(time.time())
        owed.write_text(rows)
        owed.chmod(0)
        self.addCleanup(owed.chmod, 0o600)
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        result = self.sync("elsewhere")
        owed.chmod(0o600)
        self.assertEqual(owed.read_text(), rows)
        self.assertIn("could not read", result.stdout)
        # Not marked listed: once the list reads, the next sync owes sd's panes.
        self.sync("elsewhere")
        self.assertEqual(sorted(self.owed()), ["w1:p1", "w9:p9"])

    def test_a_failed_write_publishes_no_partial_state_file(self):
        # Round-8 blocker on sd:9427 (cswap.sh:387): a grouped write
        # checked only its last command, so a failed write of the other
        # session's rows still moved a partial rc-owed or rc-listed in.
        # A printf that fails on the work session's rows stands in.
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        now = int(time.time())
        mark = f"{now} 42"
        (state / "rc-pending").write_text(mark + "\n")
        owed_rows = f"work w9:p9 s9 {now}\n"
        (state / "rc-owed").write_text(owed_rows)
        listed = f"{mark} work\n"
        (state / "rc-listed").write_text(listed)
        env_file = self.tmp / "failing-printf.sh"
        env_file.write_text('printf() { case "$*" in *w9:p9*|*" work"*) return 1;; esac; '
                            'builtin printf "$@"; }\n')
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(env_file))
        self.assertEqual((state / "rc-owed").read_text(), owed_rows, result.stdout)
        self.assertIn("could not write", result.stdout)
        self.assertEqual((state / "rc-listed").read_text(), listed, result.stdout)
        # rc-owed did not move, so sd stays unlisted; now let it list.
        (state / "rc-owed").write_text("")
        result = self.sync("elsewhere", BASH_ENV=str(env_file))
        self.assertEqual((state / "rc-listed").read_text(), listed, result.stdout)
        self.assertIn("could not mark sd listed", result.stdout)

    def test_no_switch_sends_nothing(self):
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.called("herdr"), [])

    def test_the_latest_remote_control_line_decides(self):
        # Lead review: an old "is active" line above a newer drop kept the
        # pane from its /rc; a newer "is active" means connected.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", CONNECTED + "\n" + DROPPED],
                   ["w1:p2", "claude", "idle", "s2", DROPPED + "\n" + CONNECTED],
                   ["w1:p3", "claude", "idle", "s3", "  nothing yet\n" + INPUT])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        # Not dropped yet: it stays owed, and is sent once it drops. An
        # active banner may be the old account's (sd:9427): it stays too.
        self.assertEqual(self.owed(), ["w1:p2", "w1:p3"])

    def test_an_old_active_banner_keeps_the_pane_owed_until_it_drops(self):
        # sd:9427 blocker: the first pass dropped a pane that still showed
        # the old account's active banner; its drop, printed later, was
        # never sent /rc.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", CONNECTED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1"])
        self.assertNotIn("is connected; not owed", result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", CONNECTED + "\n" + DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.assertEqual(self.owed(), [])

    def test_a_pane_with_typed_input_or_no_input_line_gets_no_keys(self):
        self.publish(THREE)
        typed = DROPPED.replace("\u276f\u00a0", "\u276f half a prompt")
        self.panes(["w1:p1", "claude", "idle", "s1", typed],
                   ["w1:p2", "claude", "idle", "s2", DROP_LINE])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1", "w1:p2"])
        self.assertIn("reconnect: w1:p1 wait: its input box holds text", result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_dim_suggestion_on_the_input_line_is_no_typed_text(self):
        # Lead live check: an idle pane showed `❯ what next here`, a dim
        # (SGR 2) prompt suggestion, and never got its /rc. Typed text,
        # even in a truecolor run whose parameters hold a 2, still blocks.
        self.publish(THREE)
        dim = DROPPED.replace("\u276f\u00a0", "\u276f\u00a0\x1b[0m\x1b[2mwhat next here\x1b[0m")
        typed = DROPPED.replace("\u276f\u00a0", "\u276f\u00a0\x1b[38;2;200;200;200mfix the\x1b[0m")
        mixed = DROPPED.replace("\u276f\u00a0", "\u276f\u00a0x\x1b[2m suggestion\x1b[22m")
        self.panes(["w1:p1", "claude", "idle", "s1", dim],
                   ["w1:p2", "claude", "idle", "s2", typed],
                   ["w1:p3", "claude", "idle", "s3", mixed])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.assertEqual(self.owed(), ["w1:p2", "w1:p3"])

    def test_each_way_a_screen_can_mislead(self):
        # Class pass on the screen read (lead re-review): each pane is one
        # row of the PR's failure table; True means it gets /rc.
        box = lambda *rows: "\n".join([RULE, *rows, RULE, "  [model] | git:(main)"])
        empty = "\u276f\u00a0"
        cases = {
            # Banner text quoted in prose, or both texts on one line.
            "quoted-drop": (f"{ACTIVE_LINE}\n  the job waits for Remote Control disconnected \u2014 x\n"
                            + box(empty), False),
            "quoted-active": (f"{DROP_LINE}\n> quote:   /remote-control is active \u00b7 here\n"
                              + box(empty), True),
            "both-one-line": (f"{ACTIVE_LINE}\n\u23fa Remote Control disconnected \u2014 then "
                              "/remote-control is active \u00b7 x\n" + box(empty), False),
            # A draft whose text is on a continuation line, typed or dim.
            "draft-line-2": (f"{DROP_LINE}\n" + box(empty, "  second line"), False),
            "dim-then-typed": (f"{DROP_LINE}\n" + box(empty + "\x1b[2mtry this\x1b[0m", "  typed"), False),
            # A box of two lines is doubt, even when both are dim.
            "dim-two-lines": (f"{DROP_LINE}\n" + box(empty + "\x1b[2mone", "  two\x1b[22m"), False),
            # SGR forms: colon truecolour and 256 colour hold a 2 that is no
            # dim; 0;2 is dim; a bare reset ends it.
            "colon-truecolour": (f"{DROP_LINE}\n" + box(empty + "\x1b[38:2::9:2:2mtyped\x1b[0m"), False),
            "256-colour": (f"{DROP_LINE}\n" + box(empty + "\x1b[38;5;2mtyped\x1b[0m"), False),
            "dim-combined": (f"{DROP_LINE}\n" + box(empty + "\x1b[0;2msuggestion\x1b[0m"), True),
            "bare-reset": (f"{DROP_LINE}\n" + box(empty + "\x1b[2mhint\x1b[mtyped"), False),
            # The box: a past prompt above it, or no rule below the ❯ line.
            "past-prompt": (f"\u276f an old prompt\n{DROP_LINE}\n" + box(empty), True),
            # Lane review (sd:9427): a turn finished after the drop; its
            # old prompt is history above the live box, not input.
            "finished-turn": (f"{DROP_LINE}\n\u276f\u00a0fix the tests\n"
                              "\u23fa Done.\n" + box(empty), True),
            "no-bottom-rule": (f"{DROP_LINE}\n{RULE}\n{empty}", False),
            "labelled-rule": (f"{DROP_LINE}\n" + box(empty).replace(RULE, RULE + " control \u2500", 1), True),
            # Bundle review: a draft that holds a rule line and a bare ❯
            # line looks like a box of its own; the screen waits.
            "draft-fake-box": (f"{DROP_LINE}\n" + box(empty, RULE, "\u276f"), False),
            "draft-text-fake-box": (f"{DROP_LINE}\n" + box(empty + "a", "  b", RULE, "\u276f\u00a0"), False),
            "two-boxes": (f"{DROP_LINE}\n" + box(empty) + "\n" + box(empty), False),
            # Review on sd:9427: a draft that types a drop banner, a rule
            # and a bare ❯ hid the real prompt above its fake banner, and
            # the real bottom rule closed the fake box. Typed text is
            # plain; Claude's own banner and rules carry colour.
            "draft-fake-banner": (f"{DROP_LINE}\n" + box(
                empty + "first line", "\u23fa Remote Control disconnected \u2014 x",
                TYPED_RULE, "\u276f"), False),
            # Class pass (sd:9427 review round 4): the check proved the
            # box empty by deleting what it read and finding nothing left.
            # Each deletion that can hide a draft is one row; the box is
            # empty only when the line is exactly ❯ and its NBSP, plus at
            # most a dim suggestion.
            # 1. strip(): a whitespace-only draft, ASCII or Unicode.
            "nbsp-draft": (f"{DROP_LINE}\n" + box(empty + "\u00a0"), False),
            "space-draft": (f"{DROP_LINE}\n" + box(empty + " "), False),
            "tab-draft": (f"{DROP_LINE}\n" + box(empty + "\t"), False),
            "ideographic-space-draft": (f"{DROP_LINE}\n" + box(empty + "\u3000"), False),
            # 2. plain(): a control sequence that is no colour, such as a
            #    cursor move that stands for typed blanks.
            "cursor-forward-draft": (f"{DROP_LINE}\n" + box(empty + "\x1b[3C"), False),
            "erase-after-separator": (f"{DROP_LINE}\n" + box(empty + "x\x1b[1D\x1b[K"), False),
            # 3. undimmed(): typed blanks before the dim suggestion.
            "space-then-dim": (f"{DROP_LINE}\n" + box(empty + " \x1b[2mhint\x1b[0m"), False),
            # The live shape of a suggestion (read 2026-11-20) still sends.
            "live-suggestion": (f"{DROP_LINE}\n" + box(empty + "\x1b[0m\x1b[2mwalk me\x1b[0m"), True),
            # Round 5 (sd:9427): an old empty box with a permission dialog
            # drawn below it. The box must be the last thing on screen:
            # below its bottom rule only footer lines, no dialog.
            "dialog-framed-below": (f"{DROP_LINE}\n" + box(empty) + "\n╭──╮\n"
                                    "│ Bash command │\n╰──╯", False),
            "dialog-numbered-below": (f"{DROP_LINE}\n" + box(empty) + "\n Do you want to proceed?\n"
                                      "   1. Yes\n   2. No", False),
            "dialog-esc-below": (f"{DROP_LINE}\n" + box(empty) + "\n Esc to cancel", False),
            "dialog-cursor-below": (f"{DROP_LINE}\n" + box(empty) + "\n ❯ 1. Yes\n   2. No", False),
            "dialog-rule-below": (f"{DROP_LINE}\n" + box(empty) + f"\n{RULE}\n Bash command", False),
            "dialog-typed-rule-below": (f"{DROP_LINE}\n" + box(empty) + f"\n{TYPED_RULE}\n Bash", False),
            "dialog-long-below": (f"{DROP_LINE}\n" + box(empty) + "\n line" * 9, False),
            # sd:10687: the operator's status line takes three lines; with
            # the mode line and Claude's right-aligned hints the footer
            # was six (read 2026-11-25), and every pane waited.
            "footer-status-lines": (f"{DROP_LINE}\n" + box(empty)
                                    + "\n  Context \u2588\u2591 11% \u2502 Cache expired"
                                    "\n  Tokens 1.9M (in: 42, out: 8k) \u2502 grinch"
                                    "\n  \u23f5\u23f5 auto mode on (shift+tab to cycle)"
                                    "\n" + " " * 60 + "new task? /clear to save 101.5k tokens"
                                    "\n" + " " * 80 + "/rc failed", True),
            # Footer lines Claude draws below the box still send.
            "footer-mode": (f"{DROP_LINE}\n" + box(empty) + "\n  ⏵⏵ auto mode on (shift+tab to cycle)",
                            True),
            "footer-bars": (f"{DROP_LINE}\n" + box(empty).replace("|", "│"), True),
            "draft-fake-banner-flush": (f"{DROP_LINE}\n" + box(
                empty + "first line", "\u23fa Remote Control disconnected \u2014 x",
                TYPED_RULE, "\u276f\u00a0"), False),
        }
        self.publish(THREE)
        self.panes(*[[f"w1:{name}", "claude", "idle", name, screen]
                     for name, (screen, _) in cases.items()])
        self.sync("elsewhere")
        sent = {line.split()[3][3:] for line in self.prompts()}
        self.assertEqual(sent, {name for name, (_, gets) in cases.items() if gets})

    def test_a_pane_that_changes_before_the_send_gets_no_keys(self):
        # Operator ruling 2026-11-18: re-read right before the send. Each
        # pane says send on its first read, then changes: text typed, a
        # turn started, another session, a reconnect. None gets keys; each
        # stays owed. The unchanged pane gets /rc.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"screen": DROPPED.replace("\u276f\u00a0", "\u276f\u00a0\u00a0")}],
                   ["w1:p2", "claude", "idle", "s2", DROPPED, {"status": "working"}],
                   ["w1:p3", "claude", "idle", "s3", DROPPED, {"session": "s9"}],
                   ["w1:p4", "claude", "idle", "s4", DROPPED, {"screen": CONNECTED}],
                   ["w1:p5", "claude", "idle", "s5", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p5 enter"])
        self.assertEqual(self.owed(), ["w1:p1", "w1:p2", "w1:p3", "w1:p4"])
        self.assertIn("reconnect: w1:p2 changed before the send (w1:p2 s2 working); still owed", result.stdout)
        self.assertIn("reconnect: w1:p1 changed before the send (wait: its input box holds text); still owed",
                      result.stdout)

    def test_a_session_that_changes_during_the_last_read_gets_no_keys(self):
        # Review on sd:9427: the last session check ran before a screen
        # read of up to 10 s. A new session that took the pane during
        # that read showed its own drop and empty box, and got /rc.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"session": "s9", "reads": 2}])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1"])
        self.assertIn("reconnect: w1:p1 changed before the send (w1:p1 s9 idle); still owed",
                      result.stdout)

    def test_a_session_that_changes_during_the_final_read_gets_no_keys(self):
        # sd:9427 review: the final screen read matched byte for byte
        # after a new session took the pane, as its screen can look the
        # same. The session is asked again after that read.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"session": "s9", "reads": 3}])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.assertIn("reconnect: w1:p1 changed before the send (w1:p1 s9 idle); still owed",
                      result.stdout)

    def test_a_draft_typed_during_the_last_get_gets_no_keys(self):
        # Review on sd:9427: typing during the final `agent get` left
        # session and status unchanged; within the gap, /rc joined the
        # draft. The screen is read again after the get and must match.
        self.publish(THREE)
        draft = DROPPED.replace("\u276f\u00a0", "\u276f\u00a0hello")
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"screen": draft, "gets": 1}])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1"])
        self.assertIn("reconnect: w1:p1 changed before the send", result.stdout)

    def test_a_slow_last_check_sends_no_keys(self):
        # Class pass (sd:9427 review round 4): each check before the keys
        # goes stale while a later herdr call runs. Typing during a slow
        # `agent get` left session and status unchanged, and /rc joined
        # the draft. No order closes it: the whole recheck, from the
        # screen read to the end of the get, must fit CSWAP_RC_GAP_MS.
        # Rows: a slow get (screen stale), a slow read (its snapshot and
        # the get both late): each call is cut at the gap. Two calls each
        # under the gap whose sum is over it: the timer refuses.
        rows = [({"FAKE_HERDR_GET_SLOW": "1.5"}, "1000", "herdr agent get w1:p1 failed"),
                ({"FAKE_HERDR_SLOW": "1.5"}, "1000", "herdr agent read w1:p1 failed"),
                ({"FAKE_HERDR_SLOW": "0.4", "FAKE_HERDR_GET_SLOW": "0.4"}, "600",
                 r"w1:p1 took \d+ ms to check, over 600 ms")]
        for slow, gap, why in rows:
            with self.subTest(slow=slow):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                result = self.sync("elsewhere", CSWAP_RC_GAP_MS=gap, **slow)
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.owed(), ["w1:p1"])
                self.assertRegex(result.stdout, rf"reconnect: {why}.*; still owed")
                (self.script.parent / "state/rc-owed").unlink()

    def test_a_slow_send_counts_in_the_gap(self):
        # Review on sd:9427: the gap ended before `agent prompt`, which
        # may take 10 s; a draft typed meanwhile took the /rc. The send
        # gets the gap's time left as its bound, and the whole
        # span from the last screen read to the send's end must fit it.
        # Review on sd:9427, next round: a send that ran over the gap left
        # the pane owed, and its drop banner, not yet redrawn, took a
        # second /rc. Since the two send-keys calls (ruling #70122) only
        # the enter submits: a typing that ran over stays owed, and the
        # enter goes only to a box that shows exactly /rc.
        # Rows: herdr times out; herdr acknowledges past the gap.
        # A 5000 ms gap: the checks fit it on a loaded gate, where they
        # took 2130 ms of a 2000 ms gap; the keys run past it.
        # A typing killed before it reached the pane leaves the box
        # empty: the next sync types and enters. One acknowledged late
        # left /rc in the box: no sync enters it (sd:9427 review).
        rows = [({"FAKE_HERDR_KEYS_SLOW": "7"}, "5000", ["herdr agent send-keys w1:p1 enter"]),
                ({"FAKE_HERDR_KEYS_LATE": "6"}, "5000", [])]
        for slow, gap, later in rows:
            with self.subTest(slow=slow):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                result = self.sync("elsewhere", CSWAP_RC_GAP_MS=gap, **slow)
                self.assertEqual(self.prompts(), [], result.stdout)
                self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
                self.assertRegex(result.stdout, rf"reconnect: typing /rc into w1:p1 .*over {gap} ms "
                                                r"\(exit \d+\); still owed")
                # Typed keys submit nothing (sd:9427 review).
                pathlib.Path(self.env["FAKE_HERDR"] + ".read").unlink(missing_ok=True)
                self.sync("elsewhere")
                self.assertEqual(self.prompts(), later)
                (self.script.parent / "state/rc-owed").unlink()
                pathlib.Path(self.env["FAKE_HERDR"] + ".typed").unlink(missing_ok=True)

    def test_a_budget_spent_before_the_send_keeps_the_pane_owed(self):
        # sd:9427 triage, HIGH: the budget ran out after the last screen
        # read; herdr's prompt never ran, yet the pane was marked sent
        # and printed "not sent again". The stub clock jumps past the
        # budget at the second get, the last check before the keys.
        clock = self.tmp / "clock"
        executable(self.stubs / "date", '#!/bin/sh\n'
                   'if [ "$1" = +%s ] && [ -f "$FAKE_CLOCK" ]; then\n'
                   '  echo $(( $(/bin/date +%s) + $(cat "$FAKE_CLOCK") )); exit 0\nfi\n'
                   'exec /bin/date "$@"\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_CLOCK=str(clock), FAKE_CLOCK_JUMP_GET="2",
                           FAKE_CLOCK_JUMP="61")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.assertIn("reconnect: the 60s budget is spent before the /rc to w1:p1; still owed",
                      result.stdout)
        self.assertNotIn("not sent again", result.stdout)
        # sd:9427 review: the row was marked typed before this budget
        # check, though nothing was typed; an operator's own /rc there
        # later took the enter. The mark goes only with the keys.
        self.assertNotIn(" typed", (self.script.parent / "state/rc-owed").read_text())
        self.sync("elsewhere", FAKE_CLOCK=str(clock))
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_an_entered_rc_is_done_before_the_pass_s_last_write(self):
        # sd:9427 review: after a good enter the row stayed sent until
        # the pass's last write; that write failed, the operator typed
        # /rc under a banner /rc had not redrawn, and the next sync's
        # resume entered it. The row is marked done right after the enter.
        failing = self.tmp / "failing-printf.sh"
        failing.write_text('printf() { [ "$1" = %s ] && case "$2" in *w1:p1*) return 1;; esac;'
                           ' builtin printf "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(failing))
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertIn("could not update", result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED.replace("\u276f\u00a0\n", "\u276f\u00a0/rc\n")])
        result = self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)

    def test_no_typing_without_budget_left_for_its_enter(self):
        # sd:9427 review, class pass: no later pass enters a /rc left in
        # a box, so a pass whose budget ran out between the typing and
        # the enter stranded it there. The typing waits unless the
        # budget left covers the enter's gap. The stub clock leaves 20 s
        # at the get before the typing, under the 30 s gap. A 2 s margin
        # ran out under a loaded gate, so each get here takes 1.5 s.
        clock = self.tmp / "clock"
        executable(self.stubs / "date", '#!/bin/sh\n'
                   'if [ "$1" = +%s ] && [ -f "$FAKE_CLOCK" ]; then\n'
                   '  echo $(( $(/bin/date +%s) + $(cat "$FAKE_CLOCK") )); exit 0\nfi\n'
                   'exec /bin/date "$@"\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_CLOCK=str(clock), FAKE_CLOCK_JUMP_GET="2",
                           FAKE_CLOCK_JUMP="40", CSWAP_RC_GAP_MS="30000", FAKE_HERDR_GET_SLOW="1.5")
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.assertIn("reconnect: the 60s budget leaves no 30000 ms for the enter after /rc to w1:p1; "
                      "still owed", result.stdout)

    def test_a_failed_herdr_call_is_named_as_the_cause(self):
        # sd:9427 triage: a read that failed was logged as the pane having
        # changed, or not at all. Rows: the pass's read, the send's two
        # reads, the get. Each keeps the pane owed and names the call.
        rows = [({"FAKE_HERDR_READ_FAIL": "1"}, "read"), ({"FAKE_HERDR_READ_FAIL": "2"}, "read"),
                ({"FAKE_HERDR_READ_FAIL": "3"}, "read"), ({"FAKE_HERDR_GET_FAIL": "1"}, "get")]
        for fail, call in rows:
            with self.subTest(fail=fail):
                self.publish(ONE if self.active() == 3 else THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                pathlib.Path(self.env["FAKE_HERDR"] + ".read").unlink(missing_ok=True)
                result = self.sync("elsewhere", **fail)
                self.assertEqual(self.prompts(), [])
                self.assertEqual(self.owed(), ["w1:p1"])
                self.assertIn(f"reconnect: herdr agent {call} w1:p1 failed (exit 1); still owed",
                              result.stdout)
                self.assertNotIn("changed before the send", result.stdout)
                (self.script.parent / "state/rc-owed").unlink()

    def test_a_herdr_down_with_panes_owed_is_one_skip_line(self):
        # sd:9427 triage: a failed list at a new switch was asked again
        # for the panes already owed: two calls, two skip lines.
        old = int(time.time()) - 5
        self.owe(f"sd w1:p1 s1 {old}\n", old)
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_HERDR_DOWN="1")
        self.assertEqual(len(self.called("herdr agent list")), 1)
        self.assertEqual(result.stdout.count("reconnect: skipped"), 1, result.stdout)

    def test_the_send_is_cut_at_the_gap_not_the_next_second(self):
        # sd:9427 review: the send's bound was the gap's time left
        # rounded up to a whole second, so with 600 ms of a 1000 ms gap
        # spent, a delivery 500 ms later still reached the pane, past the
        # gap, into whatever was typed meanwhile. The bound is the time
        # left to the millisecond.
        delivered = self.tmp / "delivered"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", CSWAP_RC_GAP_MS="1000", FAKE_HERDR_GET_SLOW="0.6",
                           FAKE_HERDR_KEYS_SLOW="0.5", FAKE_DELIVERED=str(delivered))
        self.assertFalse(delivered.exists(), result.stdout)

    def test_a_subsecond_send_bound_cuts_a_slow_send(self):
        # sd:9427 review: with the default 1000 ms gap each send's bound
        # is under a second, and perl's alarm read it as 0, no timer, so
        # a send-keys that took 1.5 s still typed and entered /rc.
        delivered = self.tmp / "delivered"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        started = time.monotonic()
        result = self.sync("elsewhere", CSWAP_RC_GAP_MS="1000", FAKE_HERDR_KEYS_SLOW="1.5",
                           FAKE_DELIVERED=str(delivered))
        self.assertFalse(delivered.exists(), result.stdout)
        self.assertNotIn("sent /rc", result.stdout)
        self.assertLess(time.monotonic() - started, 8, result.stdout)

    def test_a_switch_mark_that_does_not_read_keeps_every_row(self):
        # sd:9427 review: rc-pending that failed to read once read as no
        # current switch; the owed row went as stale, the sent row was
        # dropped, and rc-listed kept the switch from being listed again.
        now = int(time.time())
        owed = self.owe(f"sd w1:p1 s1 {now}\nsd w1:p2 s2 {now} sent\n", now)
        pending = owed.parent / "rc-pending"
        self.publish(ONE)  # no switch: the seeded mark is the one listed
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED], ["w1:p2", "claude", "idle", "s2", DROPPED])
        pending.chmod(0)
        try:
            result = self.sync("elsewhere")
        finally:
            pending.chmod(0o644)
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertIn(f"reconnect: could not read {pending}", result.stdout)
        self.assertEqual(owed.read_text(), f"sd w1:p1 s1 {now}\nsd w1:p2 s2 {now} sent\n")
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_herdr_down_at_the_switch_is_asked_again(self):
        # Fold-in: a list that failed at the switch owed nothing, and the
        # next sync (no switch) never asked again. One herdr session runs.
        self.env["FAKE_HERDR_SESSIONS"] = "sd"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere", FAKE_HERDR_DOWN="1")
        self.assertEqual(self.prompts(), [])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        # The mark stays for other herdr sessions, but sd listed once:
        # a later sync with nothing owed asks no herdr server; the
        # session list reads only herdr's files.
        self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent"), [])

    def test_a_list_that_is_not_the_agent_list_is_a_parse_failure(self):
        self.publish(THREE)
        for answer in ("null", '{"result": null}', '{"result": {"agents": [null]}}',
                       '{"result": {"agents": [{"agent": "claude", "pane_id": "w1:p1", "agent_session": 7}]}}'):
            executable(self.stubs / "herdr", f"#!/bin/sh\necho '{answer}'\n")
            result = self.run_verb("sync", FAKE_FENCE="elsewhere")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("gave no agent list this can parse", result.stdout, answer)
            self.assertNotIn("could not write", result.stdout, answer)
            self.assertTrue((self.script.parent / "state/rc-pending").exists(), answer)

    def test_a_pane_with_no_session_id_is_never_owed_or_sent(self):
        # Review on sd:9427: a missing or false session read as "-" in
        # both list and get, so a new session in the same pane passed
        # the recheck and got /rc.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", None, DROPPED],
                   ["w1:p2", "claude", "idle", "", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), [])

    def test_a_pane_whose_session_herdr_misses_once_stays_owed(self):
        # Review on sd:9427: herdr naming no session for a pane read as
        # the pane gone; its row went, and rc-listed kept the switch from
        # listing it again. A pane that exists keeps its row, and an
        # unknown session at the listing lists again next sync.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("elsewhere")
        self.panes(["w1:p1", "claude", "idle", None, DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_pane_with_no_session_at_the_listing_is_listed_again(self):
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", None, DROPPED],
                   ["w1:p2", "claude", "working", "s2", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.owed(), ["w1:p2"])
        self.assertIn("reconnect: w1:p1 names no session yet; sd lists again next sync", result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED],
                   ["w1:p2", "claude", "working", "s2", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.assertEqual(self.owed(), ["w1:p2"])

    def test_a_retried_listing_owes_no_sent_pane_again(self):
        # Review on sd:9427: a listing retried for a pane with no session
        # id rebuilt every row of the switch, and a pane already sent
        # /rc, its drop banner still on screen, got a second one.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED],
                   ["w1:p2", "claude", "working", None, DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED],
                   ["w1:p2", "claude", "idle", "s2", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p2 enter"], result.stdout)
        self.assertEqual(self.owed(), [])
        # The listing is complete now: a later sync sends nothing.
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])

    def test_a_failed_owed_write_leaves_its_panes_to_the_next_listing(self):
        # Review on sd:9427: rc-listed recorded each pane before rc-owed
        # was written; a failed rc-owed write left the panes recorded,
        # and the next sync owed none of them.
        failing = self.tmp / "failing-printf.sh"
        failing.write_text('printf() { case "$*" in *"w1:p1 s1"*) return 1;; esac; builtin printf "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(failing))
        self.assertIn("could not write", result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_failed_write_after_a_send_owes_the_pane_no_second_rc(self):
        # Class pass: the pass's last write after a send failed, the
        # sent row stayed owed, and its drop banner took a second /rc.
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        now = int(time.time())
        (state / "rc-pending").write_text(f"{now} 42\n")
        (state / "rc-listed").write_text(f"{now} 42 sd\n")
        (state / "rc-owed").write_text(f"sd w1:p1 s1 {now}\nsd w1:p2 s2 {now}\n")
        failing = self.tmp / "failing-printf.sh"
        failing.write_text('printf() { case "$*" in *w1:p2*) return 1;; esac; builtin printf "$@"; }\n')
        self.publish(ONE)  # no switch: the seeded mark is the one listed
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED],
                   ["w1:p2", "claude", "working", "s2", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(failing))
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
        self.assertIn("could not update", result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [], result.stdout)

    def test_a_pane_is_marked_sent_only_after_the_last_checks(self):
        # sd:9427 review: the sent mark was written before the send's
        # checks. A sync stopped during them, or a check that refused
        # and a last write that failed, left a pane that never had /rc
        # marked sent. The mark is written right before the prompt.
        snap = self.tmp / "owed-at-get"
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"status": "working", "gets": 1}])
        failing = self.tmp / "failing-printf.sh"
        # Only the pass's last write ("%s", no newline) fails.
        failing.write_text('printf() { [ "$1" = %s ] && case "$2" in *w1:p1*) return 1;; esac;'
                           ' builtin printf "$@"; }\n')
        result = self.sync("elsewhere", FAKE_OWED_AT_GET=str(snap), BASH_ENV=str(failing),
                           FAKE_STATE_DIR=str(self.script.parent / "state"))
        self.assertEqual(self.prompts(), [])
        self.assertNotIn(" sent", snap.read_text())
        self.assertIn("could not update", result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_pass_stopped_between_the_mark_and_the_keys_sends_nothing_later(self):
        # sd:9427 review: the pass marked the row sent before the
        # switch check that follows the mark. A job stopped during that
        # check sent no keys, and the next sync skipped the row. The
        # stub date stops the sync at its first call once the row is
        # marked sent: the switch check's, after the typing. The
        # next sync finds /rc in the box and leaves it to the operator.
        # The sync runs in a session of its own, and the stub kills
        # only that session's process group: nothing outside the test.
        killed = self.tmp / "killed"
        executable(self.stubs / "date", '#!/bin/sh\n'
                   'if [ ! -e "$FAKE_KILLED" ] && awk \'$5 == "sent" { f = 1 } END { exit !f }\' "$FAKE_OWED" 2>/dev/null; then\n'
                   '  : >"$FAKE_KILLED"\n'
                   '  kill -9 -- "-$(ps -o pgid= -p $$ | tr -d " ")"\n'
                   'fi\n'
                   'exec /bin/date "$@"\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.calls.write_text("")
        result = subprocess.run([BASH, str(self.script), "sync"], capture_output=True, text=True,
                                timeout=60, start_new_session=True,
                                env={**self.env, "FAKE_FENCE": "elsewhere", "FAKE_KILLED": str(killed),
                                     "FAKE_OWED": str(self.script.parent / "state/rc-owed")})
        self.assertEqual(result.returncode, -9, result.stdout + result.stderr)
        self.assertTrue(killed.exists(), result.stdout + result.stderr)
        self.assertEqual(self.prompts(), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)

    def run_in_own_group(self, **extra):
        """One sync in a session of its own, so a stub may kill its
        process group and nothing outside the test."""
        self.calls.write_text("")
        return subprocess.run([BASH, str(self.script), "sync"], capture_output=True, text=True,
                              timeout=60, start_new_session=True,
                              env={**self.env, "FAKE_FENCE": "elsewhere", **extra})

    def test_a_pass_stopped_after_the_sent_mark_leaves_the_rc_to_the_operator(self):
        # sd:9427 review: a sync stopped after the sent mark moved in
        # and before the enter leaves /rc in the box. No later sync
        # enters it: the operator may have cleared it and typed their
        # own, which reads the same (sd:9427 review). The stub mv stops
        # the sync right after the mark moves in.
        killed = self.tmp / "killed"
        executable(self.stubs / "mv", '#!/bin/sh\n'
                   '/bin/mv "$@" || exit\n'
                   'case "$1" in *rc-owed.sent) [ -e "$FAKE_KILLED" ] && exit 0\n'
                   '  : >"$FAKE_KILLED"; kill -9 -- "-$(ps -o pgid= -p $$ | tr -d " ")";; esac\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.run_in_own_group(FAKE_KILLED=str(killed))
        self.assertEqual(result.returncode, -9, result.stdout + result.stderr)
        self.assertEqual(self.prompts(), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)

    def test_a_refused_typing_never_marks_the_row_sent(self):
        # sd:9427 review: a refused launch (exit 125) left the row
        # marked sent until the pass's last write restored it; a sync
        # stopped before that write, here a last write that fails,
        # skipped the pane for good.
        env = self.tmp / "deny-and-fail.sh"
        env.write_text('perl() { case " $* " in *" send-keys "*)\n'
                       '  set -- "$1" "${2/setpgrp(0, 0)/0}" "${@:3}";; esac; command perl "$@"; }\n'
                       'printf() { [ "$1" = %s ] && case "$2" in *w1:p1*) return 1;; esac;'
                       ' builtin printf "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(env), CSWAP_RC_GAP_MS="5000")
        self.assertIn("never started (exit 125)", result.stdout)
        self.assertIn("could not update", result.stdout)
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_slow_sent_mark_sends_no_keys(self):
        # sd:9427 review: the sent mark is written inside the gap, and a
        # slow write used it up; /rc still went with the earlier
        # timeout, into whatever the pane drew meanwhile. The gap is
        # checked again after the mark; past it, the pane stays owed.
        slow = self.tmp / "slow-mark.sh"
        # A 5000 ms gap: the checks took 1542 ms of a 1000 ms one on a
        # loaded gate (sd:10057); the 6 s mark write still runs past it.
        slow.write_text('awk() { case "${2-}" in row=*) sleep 6;; esac; command awk "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(slow), CSWAP_RC_GAP_MS="5000")
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.assertIn("reconnect: typed /rc into w1:p1, but the gap ran out before the enter\n",
                      result.stdout)
        # The /rc stays in the box for the operator (sd:9427 review).
        self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [])

    def test_a_send_the_bound_refused_to_launch_stays_owed(self):
        # sd:9427 review: st_bounded exits 125 when a denied process
        # group kept herdr from running. That /rc never went out, so
        # the pane stays owed; it was kept as sent and never retried.
        deny = self.tmp / "deny-group.sh"
        deny.write_text('perl() { case " $* " in *" send-keys "*)\n'
                        '  set -- "$1" "${2/setpgrp(0, 0)/0}" "${@:3}";; esac; command perl "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(deny), CSWAP_RC_GAP_MS="5000")
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertIn("reconnect: /rc to w1:p1 never started (exit 125); still owed", result.stdout)
        self.assertEqual(self.owed(), ["w1:p1"], result.stdout)
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_switch_during_the_sent_mark_stops_the_send(self):
        # sd:9427 review: a switch runs outside the reconnect lock, and
        # one that landed while the sent mark was written still got the
        # old row's /rc; the newer switch then owes the pane again. The
        # switch is read again after the mark.
        during = self.tmp / "switch-at-mark.sh"
        during.write_text('awk() { local s _; case "${2-}" in row=*)\n'
                          '  read -r s _ <"$RC_PENDING"; builtin printf "%s 4343\\n" $((s + 1)) >"$RC_PENDING";;\n'
                          'esac; command awk "$@"; }\n')
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", BASH_ENV=str(during))
        self.assertEqual(self.prompts(), [], result.stdout)
        self.assertIn("reconnect: typed /rc into w1:p1, but it changed before the enter (a newer switch",
                      result.stdout)

    def test_a_session_herdr_stops_naming_gets_no_keys(self):
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED, {"session": None}])
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), ["w1:p1"])
        self.assertIn("w1:p1 changed before the send (no claude pane in the answer)", result.stdout)

    def test_a_gone_pane_or_new_session_is_not_owed(self):
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED],
                   ["w1:p2", "claude", "working", "s2", DROPPED])
        self.sync("elsewhere")
        self.panes(["w1:p2", "claude", "idle", "s9", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.owed(), [])

    def test_the_hub_s_auto_switch_sends_rc_even_when_its_publish_fails(self):
        # Step: auto switched, then the publish failed and the run exited 1.
        # Recovery: the owed list was written first; the next run sends.
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("holder", code=1, FAKE_AUTO_TO="2", FAKE_AUTO_RC="0", FAKE_SET_FAIL="1")
        self.assertTrue((self.script.parent / "state/rc-pending").exists())
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("holder")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_a_failed_switch_mark_fails_the_sync_and_is_retried(self):
        # sd:9427 review: a write of rc-pending that failed after a switch
        # was a warning with exit 0, the next sync saw no switch, and the
        # same pass sent the older mark's rows. Now the sync fails, sends
        # nothing, and a later sync whose mark names another account than
        # the active one owes /rc for the switch it missed.
        old = int(time.time()) - 100
        state = self.script.parent / "state"
        self.owe(f"sd w1:p1 s1 {old}\n", old)
        (state / "rc-pending").write_text(f"{old} 42 {TWO}\n")
        (state / "rc-lock").touch()
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        state.chmod(0o500)
        try:
            result = self.sync("elsewhere", code=1)
        finally:
            state.chmod(0o755)
        self.assertIn("could not write", result.stdout + result.stderr)
        self.assertEqual(self.called("herdr agent send-keys"), [], result.stdout)
        result = self.sync("elsewhere")
        self.assertIn("already active", result.stdout)
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_mark_naming_the_active_account_owes_nothing(self):
        # The retry above owes only on a mismatch: a sync with no switch
        # and a mark for the active account sends no /rc.
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        (state / "rc-pending").write_text(f"1000 42 {ONE}\n")
        self.sync("elsewhere")
        self.assertEqual(self.called("herdr agent send-keys"), [])
        self.assertEqual((state / "rc-pending").read_text(), f"1000 42 {ONE}\n")

    def test_the_hub_owes_rc_for_a_switch_its_mark_missed(self):
        # Same retry on the hub: auto made no switch this tick, but the
        # mark names account 1 and account 2 is active.
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        (state / "rc-pending").write_text(f"1000 42 {ONE}\n")
        self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=2)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("holder")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])
        self.assertIn(TWO, (state / "rc-pending").read_text())

    # sd:9427 class pass: the retry above read one form of the mark, one
    # that names an account. Each other form a sync can meet follows.

    def mark(self):
        path = self.script.parent / "state/rc-pending"
        return path.read_text() if path.exists() else None

    def test_a_sync_with_no_mark_names_the_active_account_and_owes_nothing(self):
        # No mark yet: a first switch whose mark failed left nothing to
        # compare. Every sync now leaves a mark naming the active
        # account; this one, at epoch 0, is no switch and owes nothing.
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("elsewhere")
        self.assertRegex(self.mark() or "", rf"^0 \d+ {ONE}\n$")
        self.assertEqual(self.called("herdr"), [])
        self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=2)
        (self.script.parent / "state/rc-pending").unlink()
        self.sync("holder")
        self.assertRegex(self.mark() or "", rf"^0 \d+ {TWO}\n$")
        self.assertEqual(self.called("herdr"), [])

    def test_a_first_switch_whose_mark_fails_is_owed_by_the_next_sync(self):
        # No mark, a switch, and the mark's write fails: the mark written
        # before the switch names the old account, so the next sync owes.
        state = self.script.parent / "state"
        for fence, extra in (("elsewhere", {}), ("holder", {"FAKE_AUTO_TO": "3", "FAKE_AUTO_RC": "0"})):
            with self.subTest(fence=fence):
                shutil.rmtree(state, ignore_errors=True)
                self.accounts([(1, ONE), (2, TWO), (3, THREE)], active=1)
                self.publish(THREE)
                self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
                try:
                    result = self.sync(fence, code=1, FAKE_SWITCH_LOCKS=str(state), **extra)
                finally:
                    state.chmod(0o755)
                self.assertEqual(self.active(), 3)
                self.assertIn("one step failed: cswap sync mark", result.stdout)
                self.assertEqual(self.called("herdr"), [], result.stdout)
                self.assertRegex(self.mark() or "", rf"^0 \d+ {ONE}\n$")
                result = self.sync(fence)
                self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)
                self.assertIn(THREE, self.mark())

    def test_a_two_field_mark_gains_the_account_and_lists_no_pane_again(self):
        # A mark an earlier build wrote names no account. It gains the
        # active one in place: same epoch and pid, so the switch it marks
        # is listed already and no pane is owed a second time.
        now = int(time.time())
        owed = self.owe(f"sd w1:p1 s1 {now} sent\n", now)
        self.env["FAKE_HERDR_SESSIONS"] = "sd"
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED], ["w1:p2", "claude", "idle", "s2", DROPPED])
        self.sync("elsewhere")
        self.assertEqual(self.mark(), f"{now} 42 {ONE}\n")
        self.assertEqual(self.called("herdr agent"), [])
        self.assertEqual(owed.read_text(), f"sd w1:p1 s1 {now} sent\n")

    def test_a_switch_after_a_two_field_mark_is_owed_when_its_mark_fails(self):
        old = int(time.time()) - 100
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        (state / "rc-pending").write_text(f"{old} 42\n")
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        try:
            self.sync("elsewhere", code=1, FAKE_SWITCH_LOCKS=str(state))
        finally:
            state.chmod(0o755)
        self.assertEqual(self.mark(), f"{old} 42 {ONE}\n")
        result = self.sync("elsewhere")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_mark_that_is_no_mark_is_replaced_and_owes_nothing(self):
        # Empty, one field, or words: none names a switch or an account.
        state = self.script.parent / "state"
        state.mkdir(exist_ok=True)
        self.publish(ONE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        for text, since in (("", "0"), ("12\n", "12"), ("x y z\n", "0"), (f"x 7 {ONE} more\n", "x")):
            with self.subTest(text=text):
                (state / "rc-pending").write_text(text)
                self.sync("elsewhere")
                if since == "x":  # it names the active account: left alone
                    self.assertEqual(self.mark(), text)
                else:
                    self.assertRegex(self.mark(), rf"^{since} \d+ {ONE}\n$")
                self.assertEqual(self.called("herdr"), [])

    def test_the_hub_owes_rc_when_a_step_after_auto_s_switch_fails(self):
        # Step: auto switched, then `cswap list` failed and the run exited
        # before the mark. Recovery: the mark from before auto names the
        # old account; the next sync owes.
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        self.sync("holder", code=1, FAKE_AUTO_TO="2", FAKE_AUTO_RC="0", FAKE_LIST_FAIL_AFTER_SWITCH="1")
        self.assertRegex(self.mark() or "", rf"^0 \d+ {ONE}\n$")
        self.assertEqual(self.called("herdr"), [])
        result = self.sync("holder")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"], result.stdout)

    def test_a_mark_that_cannot_be_written_fails_a_sync_with_no_switch(self):
        # No switch, and the mark cannot name the active account: said
        # now, exit 1, not at the switch that would find no mark. The
        # lock opens (it is there), the folder takes no new file.
        self.publish(ONE)
        state = self.tmp / "local-cswap/state"
        state.mkdir(exist_ok=True)
        (state / "rc-lock").touch()
        state.chmod(0o500)
        try:
            result = self.sync("elsewhere", code=1)
        finally:
            state.chmod(0o755)
        self.assertIn("one step failed: cswap sync mark", result.stdout)
        # No state folder at all: the lock does not open, and that is
        # the failure named.
        shutil.rmtree(state)
        state.write_text("a file where the folder goes\n")
        result = self.sync("elsewhere", code=1)
        self.assertIn("one step failed: cswap sync lock", result.stdout)

    def test_a_long_owed_pane_is_dropped_with_no_herdr_call(self):
        # sd:10689: a row of an expired switch goes with no herdr call,
        # so an unreadable herdr list no longer keeps it.
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "working", "s1", DROPPED])
        self.sync("elsewhere")
        self.owe("sd w1:p1 s1 1000\n", 1000)
        executable(self.stubs / "herdr",
                   "#!/bin/sh\necho \"herdr $*\" >>\"$FAKE_CALLS\"\necho '{not json'\n")
        result = self.sync("elsewhere")
        self.assertIn("reconnect: w1:p1 was owed for a switch that is no longer current", result.stdout)
        self.assertEqual(self.called("herdr"), [])
        self.assertEqual(self.owed(), [])

    def test_cron_s_path_without_herdr_finds_it_in_a_fallback_dir(self):
        self.publish(THREE)
        brew = self.tmp / "brew-bin"
        brew.mkdir()
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED], where=brew)
        self.sync("elsewhere", CSWAP_HERDR_DIRS=f"{self.tmp}/none {brew}")
        self.assertEqual(self.prompts(), ["herdr agent send-keys w1:p1 enter"])

    def test_no_herdr_is_one_skip_line_and_the_switch_stands(self):
        self.publish(THREE)
        result = self.sync("elsewhere")
        self.assertEqual(self.active(), 3)
        self.assertEqual([l for l in result.stdout.splitlines() if l.startswith("reconnect")],
                         ["reconnect: skipped: no herdr on PATH"])
        # Only a switch writes the mark: a sync with no herdr keeps it,
        # as a switch may have rewritten it meanwhile (sd:9427 review).
        self.assertTrue((self.script.parent / "state/rc-pending").exists())

    def test_a_herdr_that_does_not_answer_is_one_skip_line(self):
        self.publish(THREE)
        self.panes(["w1:p1", "claude", "idle", "s1", DROPPED])
        result = self.sync("elsewhere", FAKE_HERDR_DOWN="1")
        self.assertEqual(self.prompts(), [])
        self.assertIn("reconnect: skipped: herdr agent list did not answer", result.stdout)
        self.assertEqual(result.stdout.count("reconnect:"), 1)


class StateUnderHome(Machine):
    """sd:16222: a checkout under HOME writes no runtime file in itself."""

    def setUp(self):
        super().setUp()
        shutil.copy(LIB / "runtime_move.py", self.tmp / "lib")
        self.env.update(HOME=str(self.tmp), CSWAP_BIN=str(self.home / ".local/bin/cswap"))
        self.old = self.tmp / "local-cswap/state"
        self.old.mkdir()
        (self.old / ".gitkeep").touch()
        self.new = self.tmp / ".local/state/system/cswap"

    def names(self, folder):
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    def test_a_sync_writes_its_records_under_home(self):
        (self.tmp / "herdr.json").write_text(json.dumps([["w1:p1", "claude", "working", "s1", DROPPED]]))
        executable(self.stubs / "herdr", HERDR)
        self.publish(THREE)
        self.sync("elsewhere", FAKE_HERDR=str(self.tmp / "herdr.json"))
        self.assertEqual(self.names(self.new), ["rc-listed", "rc-lock", "rc-owed", "rc-pending", "rc-turn"])
        self.sync("elsewhere", FAKE_SD_MISMATCH="1")
        self.assertIn("build-refusals", self.names(self.new))
        self.assertEqual(self.names(self.old), [".gitkeep"])

    def test_the_checkouts_records_move_once_and_still_count(self):
        (self.old / "build-refusals").write_text(f"5 {int(time.time()) - 1800}\n")
        (self.old / "rc-lock").touch()
        self.publish(THREE)
        for verb in ("status", "help"):
            self.run_verb(verb, FAKE_FENCE="elsewhere")
            self.assertIn("build-refusals", self.names(self.old), verb)
        result = self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertIn("6 or more runs in a row", result.stderr)
        self.assertEqual(self.names(self.old), [".gitkeep"])
        self.assertEqual((self.new / "build-refusals").read_text().split()[0], "6")

    def test_records_an_older_checkout_wrote_again_replace_older_ones(self):
        self.new.mkdir(parents=True)
        (self.new / "build-refusals").write_text("1 1\n")
        os.utime(self.new / "build-refusals", (1, 1))
        (self.old / "build-refusals").write_text(f"5 {int(time.time()) - 1800}\n")
        self.publish(THREE)
        self.sync("elsewhere", code=1, FAKE_SD_MISMATCH="1")
        self.assertEqual((self.new / "build-refusals").read_text().split()[0], "6")

    def test_a_sync_of_older_code_that_runs_keeps_its_files(self):
        # It holds rc-lock in the checkout and writes its rows there: a
        # move under it would split them. This sync does nothing at all.
        import fcntl
        (self.old / "rc-owed").write_text("sd w1:p1 s1 1000\n")
        self.publish(THREE)
        with open(self.old / "rc-lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = self.sync("elsewhere")
        self.assertIn("skipped: another sync holds", result.stdout)
        self.assertEqual(self.active(), 1)
        self.assertEqual(self.names(self.old), [".gitkeep", "rc-lock", "rc-owed"])
        self.sync("elsewhere")
        self.assertEqual(self.active(), 3)
        self.assertEqual(self.names(self.old), [".gitkeep"])

    def test_a_move_that_is_refused_fails_the_sync_and_switches_nothing(self):
        (self.old / "rc-owed").write_text("sd w1:p1 s1 1000\n")
        self.new.parent.mkdir(parents=True)
        self.new.write_text("a file where the folder goes\n")
        self.publish(THREE)
        result = self.sync("elsewhere", code=1)
        self.assertIn("one step failed: cswap sync state", result.stdout)
        self.assertEqual(self.active(), 1)
        self.assertEqual(self.names(self.old), [".gitkeep", "rc-owed"])


class Status(Machine):
    def status(self, fence, **extra):
        return self.run_verb("status", FAKE_FENCE=fence, **extra)

    def test_a_satellite_on_the_hubs_account_is_healthy(self):
        self.publish(ONE)
        result = self.status("elsewhere")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("following the hub, same account (1)", result.stdout)

    def test_a_satellite_on_another_account_is_broken(self):
        self.publish(THREE)
        result = self.status("elsewhere")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("account 1 here, the hub is on account 3", result.stdout)

    def test_a_hub_account_unknown_here_is_broken(self):
        self.publish(STRANGER)
        result = self.status("elsewhere")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no account here", result.stdout)

    def test_an_unreadable_hub_is_broken(self):
        result = self.status("elsewhere", FAKE_SD_DOWN="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_the_hub_that_published_its_account_is_healthy(self):
        self.publish(ONE)
        result = self.status("holder")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("leads", result.stdout)
        self.assertEqual(self.called("cswap auto"), [])

    def test_the_hub_whose_row_differs_is_broken(self):
        self.publish(TWO)
        result = self.status("holder")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_no_published_account_is_nothing_to_check(self):
        result = self.status("elsewhere")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_no_cswap_is_nothing_to_check(self):
        (self.home / ".local/bin/cswap").unlink()
        result = self.status("elsewhere")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)


class Verbs(Machine):
    def test_help_declares_the_codes_to_the_health_check(self):
        result = self.run_verb("help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("local-health-check reads", result.stdout)
        self.assertIn("sync", result.stdout)

    def test_sync_without_cswap_fails_and_asks_nothing(self):
        # Guard: the deleted `run` refused a missing cswap with exit 78.
        (self.home / ".local/bin/cswap").unlink()
        self.publish(TWO)
        result = self.sync("elsewhere", code=1)
        self.assertIn("cswap not executable", result.stderr)
        self.assertEqual(self.called("sd"), [])

    def test_the_agent_verbs_are_gone(self):
        for verb in ("run", "start", "stop"):
            result = self.run_verb(verb)
            self.assertEqual(result.returncode, 1, verb)
            self.assertIn("usage:", result.stderr)

    def test_sync_and_status_ask_launchd_nothing(self):
        self.publish(ONE)
        self.sync("elsewhere")
        self.run_verb("status", FAKE_FENCE="elsewhere")
        self.assertEqual(self.called("launchctl"), [])


class HeadlessKeys(Machine):
    """One `claude setup-token` key per cswap account in the Keychain (sd:9905)."""

    GOOD = "sk-ant-oat01-good_Key-1"

    def keys(self, pasted, **extra):
        tty = self.tmp / "tty"
        tty.write_text(pasted)
        return self.run_verb("keys", CSWAP_KEYS_TTY=str(tty), FAKE_GOOD_KEY=self.GOOD, **extra)

    def held(self):
        if not self.keychain.exists():
            return {}
        return dict(line.split(" ", 1) for line in self.keychain.read_text().splitlines())

    def test_a_tripled_paste_keeps_one_copy_and_stores_a_working_key(self):
        result = self.keys(f"{self.GOOD}{self.GOOD} {self.GOOD}\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: self.GOOD})
        self.assertIn("stored as claude-code-oauth-token-user1@example.test", result.stdout)
        self.assertIn("user2@example.test: skipped", result.stdout)

    def test_a_key_that_does_not_work_is_not_stored(self):
        result = self.keys("sk-ant-oat01-bad\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {})
        self.assertIn("did not work; nothing stored", result.stdout)

    def test_a_console_api_key_is_named_and_not_probed(self):
        # sd:9941: a Console key read "did not work" or "belongs to another
        # account"; it is no setup token, so it is named and never sent.
        for console in ("sk-ant-api03-console_Key-1", "sk-ant-usr-console-2"):
            self.calls.write_text("")
            result = self.keys(f"{console}\n\n\n", FAKE_OTHER_KEY=console)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(self.held(), {})
            self.assertIn("user1@example.test: a Console API key, not a claude setup-token key; "
                          "nothing stored", result.stdout)
            self.assertNotIn("did not work", result.stdout)
            self.assertNotIn("another account", result.stdout)
            self.assertEqual(self.called("curl"), [])

    def test_a_key_at_its_usage_limit_works_and_is_stored(self):
        # A 429 with the organization header means the key authenticated.
        limited = "sk-ant-oat01-limited"
        result = self.keys(f"{limited}\n\n\n", FAKE_LIMITED_KEY=limited)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: limited})
        self.assertIn("user1@example.test: works (account at its usage limit); stored as",
                      result.stdout)

    def test_a_probe_that_fails_after_its_headers_keeps_the_old_key(self):
        # curl exiting non-zero is a failed probe, whatever headers it wrote.
        self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
        result = self.keys(f"{self.GOOD}\n\n\n", FAKE_CURL_EXIT="28")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})
        self.assertIn("user1@example.test: the key did not work; nothing stored",
                      result.stdout)

    def test_no_key_reaches_argv_stdout_or_stderr(self):
        result = self.keys(f"{self.GOOD}\nsk-ant-oat01-bad\n\n")
        self.assertNotIn("sk-ant-", result.stdout + result.stderr)
        self.assertNotIn("sk-ant-", self.calls.read_text())
        self.assertEqual(len(self.called("curl")), 2)

    def test_bash_x_traces_no_key(self):
        tty = self.tmp / "tty"
        tty.write_text(f"{self.GOOD}\nsk-ant-oat01-bad\n\n")
        self.calls.write_text("")
        result = subprocess.run(["bash", "-x", str(self.script), "keys"],
                                env={**self.env, "CSWAP_KEYS_TTY": str(tty), "FAKE_GOOD_KEY": self.GOOD},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertNotIn("sk-ant-", result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: self.GOOD})

    def test_a_failed_rotation_over_an_old_key_is_not_called_stored(self):
        self.keychain.write_text(f"{ITEM1} sk-ant-old\n")
        result = self.keys(f"{self.GOOD}\n\n\n", FAKE_STORE_FAIL="1")
        self.assertNotIn("stored as", result.stdout)
        self.assertIn("user1@example.test: works, but the Keychain did not store it", result.stdout)

    def test_one_key_pasted_on_two_lines_is_not_stored_for_the_next_account(self):
        result = self.keys(f"{self.GOOD}\n{self.GOOD}\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: self.GOOD})
        self.assertIn("user2@example.test: the key belongs to another account; nothing stored",
                      result.stdout)

    def test_a_working_key_at_the_wrong_prompt_keeps_the_other_item(self):
        other = "sk-ant-oat01-user2-key"
        self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
        result = self.keys(f"{other}\n\n\n", FAKE_OTHER_KEY=other)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})
        self.assertIn("user1@example.test: the key belongs to another account; nothing stored",
                      result.stdout)

    def test_accounts_that_share_an_organization_store_no_key(self):
        # A key names its organization only, so it cannot tell two members
        # of one organization apart: either could be the owner.
        self.accounts([(1, ONE), (2, ONE), (3, THREE)], active=1)
        self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
        result = self.keys(f"{self.GOOD}\n{self.GOOD}\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})
        for e in ("user1@example.test", "user2@example.test"):
            self.assertIn(f"{e}: 2 accounts share its organization", result.stdout)
        # Neither is asked, so the first line goes to user3, whose org differs.
        self.assertIn("user3@example.test: the key belongs to another account", result.stdout)

    def test_an_account_with_no_email_still_counts_in_its_organization(self):
        self.accounts([(1, ONE), (2, ONE), (3, THREE)], active=1)
        self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
        result = self.keys(f"{self.GOOD}\n\n", FAKE_NO_EMAIL="2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})
        self.assertIn("user1@example.test: 2 accounts share its organization", result.stdout)

    def test_the_probe_uses_haiku_by_default(self):
        result = self.keys(f"{self.GOOD}\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"model":"claude-haiku-4-5"', self.called("curl")[0])

    def test_cswap_probe_model_names_the_probe_model(self):
        # sd:13577: the probe model can retire; the operator names another.
        for model in ("claude-sonnet-4-5", "claude-3-5-haiku@20241022"):
            result = self.keys(f"{self.GOOD}\n\n\n", CSWAP_PROBE_MODEL=model)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f'"model":"{model}"', self.called("curl")[0])
            self.assertEqual(self.held(), {ITEM1: self.GOOD})

    def test_an_empty_cswap_probe_model_keeps_the_default(self):
        result = self.keys(f"{self.GOOD}\n\n\n", CSWAP_PROBE_MODEL="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"model":"claude-haiku-4-5"', self.called("curl")[0])

    def test_a_cswap_probe_model_that_would_break_the_json_is_refused(self):
        # It goes into a JSON body unescaped, so only a plain name passes,
        # and the refusal comes before any key is read or sent.
        self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
        for model in ('x","max_tokens":9999,"y":"', "a\nb", "a b", "-x",
                      "mod\u00e8le", "<b>", "x" * 129):
            result = self.keys(f"{self.GOOD}\n\n\n", CSWAP_PROBE_MODEL=model,
                               LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
            self.assertEqual(result.returncode, 1, model)
            self.assertIn("CSWAP_PROBE_MODEL", result.stderr)
            self.assertNotIn("Key for", result.stderr)
            self.assertEqual(self.called("curl"), [])
            self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})

    def test_a_probe_model_the_api_refuses_fails_the_run(self):
        # Review of sd:13577: a mistyped model read "the key did not work"
        # for every key and exited 0. The request, not the key, was refused.
        for status in ("404", "400"):
            self.keychain.write_text(f"{ITEM1} sk-ant-kept\n")
            result = self.keys(f"{self.GOOD}\n{self.GOOD}\n\n",
                               CSWAP_PROBE_MODEL="claude-haiku-4-9", FAKE_PROBE_STATUS=status)
            self.assertEqual(result.returncode, 1, status + result.stdout + result.stderr)
            self.assertIn(f"HTTP {status}", result.stderr)
            self.assertIn("CSWAP_PROBE_MODEL", result.stderr)
            self.assertIn("claude-haiku-4-9", result.stderr)
            self.assertNotIn("did not work", result.stdout)
            self.assertEqual(len(self.called("curl")), 1)
            self.assertEqual(self.held(), {ITEM1: "sk-ant-kept"})

    def test_a_refused_key_still_reads_did_not_work(self):
        for status in ("401", "403"):
            result = self.keys(f"{self.GOOD}\n\n\n", FAKE_PROBE_STATUS=status)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("user1@example.test: the key did not work; nothing stored",
                          result.stdout)

    def test_curl_reads_no_default_config(self):
        result = self.keys(f"{self.GOOD}\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.called("curl without -q"), [])
        self.assertEqual(self.held(), {ITEM1: self.GOOD})

    def test_two_accounts_with_one_email_each_keep_their_own_key(self):
        # An account is its email and its organization: the item names both,
        # so the second account's key neither overwrites nor reads the first's.
        other = "sk-ant-oat01-user2-key"
        result = self.keys(f"{self.GOOD}\n{other}\n\n", FAKE_SAME_EMAIL="2", FAKE_OTHER_KEY=other)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.held(), {ITEM1: self.GOOD,
                                       "claude-code-oauth-token-user1@example.test#" + TWO: other})

    def test_a_failed_store_is_not_read_back_from_the_other_organization(self):
        self.keychain.write_text(f"claude-code-oauth-token-user1@example.test#{TWO} {self.GOOD}\n")
        result = self.keys(f"{self.GOOD}\n\n\n", FAKE_SAME_EMAIL="2", FAKE_STORE_FAIL="1")
        self.assertNotIn("stored as", result.stdout)
        self.assertIn("user1@example.test: works, but the Keychain did not store it", result.stdout)

    def test_status_does_not_take_the_other_organizations_item(self):
        self.publish(ONE)
        self.keychain.write_text(f"claude-code-oauth-token-user1@example.test#{TWO} sk-ant-x\n")
        result = self.run_verb("status", FAKE_FENCE="elsewhere")
        self.assertIn("WARN no headless claude key for user1@example.test", result.stdout)

    def test_status_warns_per_account_with_no_key_and_names_the_email_only(self):
        self.publish(ONE)
        self.keychain.write_text(f"{ITEM2} sk-ant-x\n")
        result = self.run_verb("status", FAKE_FENCE="elsewhere")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("WARN no headless claude key for user1@example.test", result.stdout)
        self.assertIn("WARN no headless claude key for user3@example.test", result.stdout)
        self.assertNotIn("user2@example.test", result.stdout)
        self.assertNotIn("sk-ant-", result.stdout)


class TheJob(unittest.TestCase):
    def test_the_catalogue_runs_sync_every_five_minutes(self):
        # sd:13542: a run a minute woke launchd and read the hub's
        # database 1440 times a day; every 5 minutes does the same job.
        job = (FOLDER.parent / "local-cron-jobs/examples/cswap-sync.job").read_text()
        self.assertIn('JOB_SCHEDULE="*/5 * * * *"', job)
        self.assertIn("local-cswap/cswap.sh\\\" sync", job)
        self.assertIn("JOB_TIMEOUT=", job)

    def test_the_refusal_limit_still_spans_thirty_minutes(self):
        # The count exists to outlast repo-sync follow (5 min slots, up to
        # 10 min a follow): REFUSAL_LIMIT runs of the job's step must
        # still cover 30 minutes, not 150 (sd:13542).
        job = (FOLDER.parent / "local-cron-jobs/examples/cswap-sync.job").read_text()
        step = int(re.search(r'JOB_SCHEDULE="\*/(\d+) ', job).group(1))
        script = (FOLDER / "cswap.sh").read_text()
        limit = int(re.search(r"^REFUSAL_LIMIT=(\d+)$", script, re.M).group(1))
        self.assertEqual(step * limit, 30)


if __name__ == "__main__":
    unittest.main()
