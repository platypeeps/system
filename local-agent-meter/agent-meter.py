#!/usr/bin/env python3
"""agent-meter — append one agent-usage reading to a JSONL ledger.

Reads the meters and changes nothing else: per provider its usage (claude
from `cswap list --json`, codex from `codex app-server`, see usage_sources.py),
and `rtk gain` for the token-proxy savings. One JSON object per line, appended.

The ledger is `--out`, else AGENT_METER_FILE (exported, or set in
<config>/agent-meter/.env), else <config>/agent-meter/meter.jsonl, where
<config> is ${SYSTEM_TOOLS_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/system}.
Point AGENT_METER_FILE at wherever the consumer of the series reads it.

Cron-safe by design: a meter that fails is recorded as an `errors` entry and
the process still exits 0, because a gap in the series is worse than a noisy
log and a failing collector must not page anyone at 04:00.

Every record carries `prior_gap_s`, the seconds since the reading before it, so
a second collector appending to the same ledger is visible in the data itself.

Since sd:234 the reading is written twice: the JSONL line above, and one
`meter` cost row per provider per window in the sd database, through
`sd_db.sample`, so the later Usage-screen slice (8d) reads the same sample
the JSONL ledger does. The rows go in first, in one transaction on one connection, and
the JSONL line carries what happened: `sd_db.rows` when rows were written,
`errors.sd_db` when the library could not be imported or the database could
not be opened, `errors.sd_db.<provider>.<window>` when one sample was refused.
None of it changes the exit: the JSONL is still appended and the process still
exits 0. `--db PATH` names another database; `--no-db` skips the rows.

`sd_db` is the command pack checkout's `lib/` (sd:3279): `SD_PACK_ROOT`
names the checkout, else the home clone. That folder goes first on `sys.path`,
so no copy installed in the interpreter answers in its place. With no
`lib/sd_db` there, the import fails into `errors.sd_db` and the JSONL half
still lands, which is the point of the try.

Since sd:7322 each reading also carries `accounts`: per Claude account that
`cswap list --json` manages, keyed by its slot number, the seven-day `pct`,
`resetsAt`, `expectedPct`, the `scoped` (per-model) pcts by name, `active`,
`status` and `fetchedAt`, plus `alias` when cswap names the slot with a
short lower-case name (sd:9860). Only those fields are copied: no email, no
organization name, no UUID. A cswap that is missing or fails is
`accounts: null` and `errors.cswap`, with none of its output, since the
human list it may print holds emails. `CSWAP_BIN` names the binary, else
PATH and the BIN_DIRS below. No `meter` rows per account: `sd_db.sample`
takes only providers its registry names (pack change, not this script).

`agent-meter.py accounts` reads the ledger and prints, per account, the
current window's pct against its expected pace and, per past window, the
pct used at reset: the last reading before the reset. Readings come every
4 h, so that is a lower bound, printed with how long before the reset it
was read. Slot numbers follow `cswap swap` and `cswap move`.

Since sd:9256 and sd:9259 two live readings feed the dashboard, each
from a Settings list (a workflow database setting row) and each one
`heartbeat` state row per entry, the latest per key being the answer:
`usage` reads every 'usage providers' line (rows `usage:<provider>`),
`services` every 'status services' line (rows `service-status:<name>`).
A failed read is a row with status `unknown`, never `ok`; a provider with
no usage API is `no-source`; a key its list no longer names, or every key
of a cleared list, gets one row with status `removed`. Neither writes the
ledger.

A provider with no usage API a key can call but an error text that holds
its quota (Hugging Face ZeroGPU, sd:9586) gets its row from the caller:
`usage --huggingface-error TEXT` writes that one row, and a live run
leaves it standing until the next.

  agent-meter.py [record] [--out PATH] [--db PATH | --no-db] [--providers claude,codex] [--timeout S]
  agent-meter.py accounts [--out PATH]
  agent-meter.py usage|services [--db PATH]
  agent-meter.py usage --huggingface-error TEXT [--db PATH]
"""

import argparse
import datetime
import json
import math
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import system_tools_config  # noqa: E402

# The script's own folder: `python -I` (the job's launch) leaves it off.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_status  # noqa: E402
import usage_sources  # noqa: E402

PACK_LIB = Path(os.environ.get("SD_PACK_ROOT") or Path.home() / "repos/platypeeps/sd-workflow").expanduser() / "lib"
sys.path.insert(0, str(PACK_LIB))

TOOL = "agent-meter"
# The config directory's own ledger. Created on first use; a ledger named by
# AGENT_METER_FILE or --out is not, because a missing parent there means the
# place it points at moved.
DEFAULT_OUT = str(system_tools_config.config_dir(TOOL) / "meter.jsonl")


def default_out():
    """AGENT_METER_FILE, exported (an empty value too) or from <config>/agent-meter/.env, else DEFAULT_OUT.
    An exported value wins without reading the file, so a line it refuses
    stops no run that overrides it."""
    return system_tools_config.setting("AGENT_METER_FILE", saved_env("AGENT_METER_FILE")) or DEFAULT_OUT


def saved_env(name):
    """The tool's .env, or `{}` when `name` is exported and wins anyway."""
    return {} if name in os.environ else system_tools_config.read_env(TOOL, sourced=False)


PROVIDERS = ["claude", "codex"]
# launchd runs with a minimal PATH that finds neither Homebrew nor ~/.local
BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin")]
# Below this many seconds between readings, assume two collectors rather than one
# slow schedule. The cadence is four-hourly, so the floor is generous on purpose:
# it clears a real interval by 3x and still catches a duplicate landing seconds
# after its twin. On 2026-09-03 the LaunchAgent this module replaced was left
# armed beside the job for several hours and nothing in the series showed it.
DUP_GAP_S = 3600
# Where `sd_db.connect` looks when given no path: `$HOME/.local/share/sd/sd.db`,
# read at call time (`default_path` in the pack's `lib/sd_db/database.py`). Named
# here for `--help` only; `--db` left unset hands None to the library, so the
# two cannot drift.
DEFAULT_DB = "~/.local/share/sd/sd.db"
#: The Settings lists the live readings follow (the pack's `setting_rows.LISTS`
#: shows them), and the `heartbeat` state key prefix of each reading's row.
USAGE_LIST = "dashboard.usage_providers"
SERVICES_LIST = "dashboard.status_services"
USAGE_KEY = "usage:"
SERVICES_KEY = "service-status:"
#: Reads at once in a live run: 25 services at the 20 s timeout fit 5 minutes.
WORKERS = 8


def find_bin(name):
    found = shutil.which(name)
    if found:
        return found
    for d in BIN_DIRS:
        cand = os.path.join(d, name)
        # `X_OK`, not `isfile`: a present-but-not-executable file would pass the
        # cheaper test and then fail inside `subprocess.run` with an OSError.
        if os.access(cand, os.X_OK):
            return cand
    return None


def prior_ts(path):
    """UTC timestamp of the last readable reading in path, or None if none parses.

    Never raises. A collector that cannot read its own ledger still has a
    reading to write, and the gap is an annotation on that reading rather than
    the reason for it. Reads a bounded tail, not the file: the ledger only grows.

    A bad line is skipped, not fatal, and that distinction is the whole point of
    the field. The last line of an append-only ledger is the one a truncated
    write leaves half-finished, and the 64K seek lands mid-line besides -- so
    giving up on the first line that will not parse would drop the duplicate
    signal exactly when the file is already saying something went wrong.
    """
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 65536))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return None
    for line in reversed(tail):
        if not line.strip():
            continue
        try:
            return datetime.datetime.strptime(
                usage_sources.decode(line)["ts"], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=datetime.timezone.utc)
        except Exception:
            continue
    return None


def run_json(cmd, timeout, echo=True):
    """Run cmd, parse stdout as JSON. Returns (data, error) — exactly one set.

    `echo=False` keeps the command's output out of the error, for a command
    whose output may hold personal values (cswap's human list has emails)."""
    try:
        # Bytes, not text=True: a reply that is not UTF-8 raised
        # UnicodeDecodeError out of the run (sd:9256 review).
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "timeout after %ds" % timeout
    except OSError as e:
        return None, str(e) if echo else type(e).__name__
    if r.returncode != 0:
        if not echo:
            return None, "exit %d" % r.returncode
        shown = (r.stderr or r.stdout).decode("utf-8", "replace")
        return None, "exit %d: %s" % (r.returncode, shown.strip()[:500])
    try:
        return usage_sources.decode(r.stdout), None
    except usage_sources.ReadFailed:
        if not echo:
            return None, "unparseable output"
        return None, "unparseable output: %s" % r.stdout.decode("utf-8", "replace").strip()[:500]


def is_number(value):
    """A real, finite number: not a bool, a string, NaN or an infinity,
    and no int past a float's range (10**400), which `isfinite` and `%f`
    cannot convert. `json.loads` accepts NaN, Infinity and such ints."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


#: A slot number is small and positive; 10**400 is not a slot.
MAX_SLOT = 2**31


def is_slot(value):
    return (isinstance(value, int) and not isinstance(value, bool)
            and 0 < value < MAX_SLOT)


def is_pct(value):
    """None (no window yet) or a finite number."""
    return value is None or is_number(value)


def is_time(value):
    return value is None or isinstance(value, str)


def either(value, kind):
    """value when it is a kind, an empty kind for null, else TypeError."""
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise TypeError("a %s field of another type" % kind.__name__)
    return value


def account_entry(account):
    """The fields of one cswap account the ledger keeps, and no other.

    A whitelist on purpose: cswap's entry also holds the email, the
    organization name and its UUID, and none of them may reach the ledger.
    A malformed value (a number that is not an integer, a pct that is not
    a finite number, a time that is not a string) raises TypeError,
    failing the whole read: one bad field makes the reply unknown."""
    number = account["number"]
    if not is_slot(number):
        raise TypeError("account number is not a slot number")
    # A flag is a JSON boolean and a container its own type, or null where
    # cswap leaves it out: bool("false") is True (sd:9256 review).
    active = account.get("active", False)
    if not isinstance(active, bool):
        raise TypeError("active is not a boolean")
    usage = either(account.get("usage"), dict)
    week = either(usage.get("sevenDay"), dict)
    entry = {"number": number, "active": active,
             "status": account.get("usageStatus"),
             "pct": week.get("pct"), "resetsAt": week.get("resetsAt"),
             "expectedPct": week.get("expectedPct"),
             "scoped": {s["name"]: s.get("pct") for s in either(usage.get("scoped"), list)
                        if isinstance(s, dict) and isinstance(s.get("name"), str)},
             "fetchedAt": account.get("usageFetchedAt")}
    pcts = [entry["pct"], entry["expectedPct"], *entry["scoped"].values()]
    if not all(is_pct(value) for value in pcts):
        raise TypeError("a pct is not a finite number")
    if not (is_time(entry["resetsAt"]) and is_time(entry["fetchedAt"])
            and is_time(entry["status"])):
        raise TypeError("a time or status is not a string")
    # `cswap alias <num> <name>` labels the slot (sd:9860). Only a short
    # lower-case name is kept: anything else may be an email, and an
    # optional label is no reason to fail the read.
    alias = account.get("alias")
    if isinstance(alias, str) and usage_sources.NAME.fullmatch(alias):
        entry["alias"] = alias
    return entry


def read_accounts(timeout):
    """`cswap list --json` as account entries. Returns (accounts, error).

    A failure is (None, reason): unknown, not an empty list. The reason
    never carries cswap's output (see `run_json`'s `echo`)."""
    cswap = os.environ.get("CSWAP_BIN") or find_bin("cswap")
    if not cswap or not os.access(cswap, os.X_OK):
        return None, "cswap binary not found" + (" at %s" % cswap if cswap else "")
    data, err = run_json([cswap, "list", "--json"], timeout, echo=False)
    if err is not None:
        return None, err
    try:
        accounts = data["accounts"]
        if not isinstance(accounts, list):
            raise TypeError("accounts is not a list")
        return [account_entry(account) for account in accounts], None
    except (TypeError, KeyError, AttributeError) as e:
        # The exception's class only: a message can quote a value.
        return None, "unexpected cswap shape: %s" % type(e).__name__


def write_rows(record, a) -> None:
    """One `meter` cost row per provider per window, or the reason there is none.

    Every failure is an `errors` entry on the record and never an exception:
    the import (the pack's `lib/` holds `sd_db`; a pack without it does not),
    the open (no database, a schema this library does not match), a refusal
    per window (a provider the registry does not name, a percentage a source
    reported outside 0..100: the library's `MeterRefused` and only that), or
    anything else on the way to the commit (no registry beside the store,
    an SQLite error), which is the run's and not one window's. The JSONL line that follows
    records all of it, and the exit stays 0 for the reason at the top.

    One connection and one transaction for the run: the windows of one reading
    land together or, when the commit fails, not at all -- `sd_db.transaction`
    nests each sample as a savepoint, so one refused window costs that window
    and nothing else. The rows carry the reading's own `ts`, so the row and
    the JSONL line of one sample agree to the second.
    """
    if a.no_db:
        record["sd_db"] = {"rows": 0, "skipped": "--no-db"}
        return
    try:
        import sd_db
        # Named import, so an installed build older than this script fails
        # here as one `errors.sd_db` entry and not once per window below.
        from sd_db.meter import MeterRefused, sample
        from sd_db.writes import stamp
        connection = open_store(a.db)
    except Exception as e:
        record["errors"]["sd_db"] = "%s: %s" % (type(e).__name__, e)
        record["sd_db"] = {"rows": 0}
        return
    rows = seen = 0
    # The readers drop a window that reset after its reading, so the live
    # row and this one agree; they count it (sd:9256 round 8).
    stale = sum(entry.get("stale") or 0 for entry in record["usage"].values())
    try:
        with sd_db.transaction(connection):
            for prov, entry in record["usage"].items():
                # A row is stamped when its reading was taken: Codex's
                # last event, cswap's fetch (sd:9256 review). A window
                # with no read time is never stamped as this run.
                taken = entry.get("read_at")
                windows = entry.get("windows") or []
                if windows and usage_sources.event_time(taken) is None:
                    record["errors"]["sd_db.%s" % prov] = "a reading with no read time"
                    continue
                for window in windows:
                    minutes, percent = window.get("window_minutes"), window.get("used_percent")
                    if minutes is None or percent is None:
                        continue
                    # An idle Codex or cswap's cache gives the same reading
                    # run after run: it is stored once (sd:9256 round 8).
                    if connection.execute(
                            "SELECT 1 FROM cost WHERE source = 'meter' AND provider = ? "
                            "AND window_minutes = ? AND timestamp = ?",
                            (prov, minutes, stamp(taken))).fetchone():
                        seen += 1
                        continue
                    try:
                        sample(connection, provider=prov, window_minutes=minutes,
                               used_percent=percent, now=taken)
                        rows += 1
                    except MeterRefused as e:
                        # The library's own refusal is this window's and no
                        # other's. Anything else (no registry beside the
                        # store, an SQLite error) is the run's, and reaches
                        # the handler below as one `errors.sd_db`.
                        record["errors"]["sd_db.%s.%s" % (prov, window["name"])] = str(e)
    except Exception as e:
        # The transaction rolled back, so the count is the truth: nothing landed.
        record["errors"]["sd_db"] = "%s: %s" % (type(e).__name__, e)
        rows = 0
    finally:
        connection.close()
    record["sd_db"] = {"rows": rows, **({"stale": stale} if stale else {}),
                       **({"seen": seen} if seen else {})}


def open_store(path):
    """The workflow database for writing. A statement a locked database
    refused outside a transaction, `BEGIN` among them, is sent again for
    about a minute: a lane run or a dispatch held the lock past
    busy_timeout, and every 5-minute run failed (sd:12965)."""
    import sd_db
    from sd_db.database import Patient
    return Patient(sd_db.connect(path, write=True))


def read_one(provider, accounts, accounts_error, now, cap=None, fixed=None):
    """One provider's reading: claude from cswap's accounts, codex from its
    app-server (its session logs when that fails), agy from `agy usage`,
    the rest from their own usage APIs."""
    if provider == "claude":
        return usage_sources.claude_reading(accounts, accounts_error, now)
    if provider == "codex":
        return usage_sources.codex_reading(
            now=now, binary=os.environ.get("CODEX_BIN") or find_bin("codex"))
    if provider == "agy":
        return usage_sources.agy_reading(os.environ.get("AGY_BIN") or find_bin("agy"), now)
    env = os.environ
    if provider == "twilio" and fixed is None:
        # The tool's .env under what is exported: it names TWILIO_ENV_FILE.
        # Only twilio reads it, and a .env that does not read costs this
        # row alone (sd:9718 review).
        try:
            env = {**saved_env("TWILIO_ENV_FILE"), **os.environ}
        except (OSError, ValueError) as e:
            return usage_sources.reading(provider, "unknown", "none",
                                         error="agent-meter .env does not read: %s" % type(e).__name__)
    return usage_sources.read_provider(provider, env, usage_sources.fetch_json, now, cap, fixed)


def live(a, list_key, starting, parse, read, row_key) -> None:
    """Read one Settings list, read each entry, write one `heartbeat` row each.

    The list is the setting row `list_key`. A database that never held it
    gets `starting`, written once, so Settings shows what the job reads;
    a cleared row is "not configured" and nothing is read. A refused line is
    an SD_REPORT_ATTENTION line and the rest still run. The rows land in one
    transaction: all of a run's readings, or none and the old ones stand.
    A store that does not open, read or take the rows exits 1.

    A key under `row_key` whose name the list no longer holds gets one
    `{"status": "removed"}` row, so its last reading stops being its
    newest; a cleared list removes every key (sd:9256 review).
    """
    try:
        import sd_db
        from sd_db import writes
    except Exception as e:  # any pack that does not import, as write_rows
        print("agent-meter %s: no sd_db in %s: %s: %s"
              % (a.command, PACK_LIB, type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
    try:
        connection = open_store(a.db)
    except Exception as e:
        print("agent-meter %s: the workflow database did not open: %s: %s"
              % (a.command, type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
    # The step the message names when one fails (sd:9256 round 8).
    stage = "reading the list"
    try:
        held = writes.read_settings(connection, [list_key])
        if list_key not in held:
            try:
                writes.set_setting(connection, list_key, starting, before=None)
                held = {list_key: starting}
                print("agent-meter %s: %s started with %d lines"
                      % (a.command, list_key, len(starting.splitlines())))
            except writes.SettingStale:
                held = writes.read_settings(connection, [list_key])
        text = held.get(list_key)
        if text is None:
            print("agent-meter %s: %s is cleared; nothing to read" % (a.command, list_key))
        entries, problems = parse(text) if text is not None else ([], [])
        for problem in problems:
            print("SD_REPORT_ATTENTION: %s %s" % (list_key, problem))
        now = datetime.datetime.now(datetime.timezone.utc)
        stage = "reading the entries"
        with ThreadPoolExecutor(WORKERS) as pool:
            readings = list(pool.map(lambda entry: read(entry, now), entries))
        named = {name for name, _ in readings}
        # A passed-in reading's row stands until its caller's next one.
        readings = [(name, body) for name, body in readings if body is not None]
        stage = "checking the rows are JSON"
        for _, body in readings:
            # A row is finite JSON or the run writes none (sd:9256 review).
            json.dumps(body, allow_nan=False)
        stage = "writing the rows"
        with sd_db.transaction(connection):
            readings += [(key[len(row_key):], REMOVED)
                         for key in newest_live(connection, row_key)
                         if key[len(row_key):] not in named]
            for name, body in readings:
                writes.record_state(connection, "heartbeat", key=row_key + name, body=body)
    except Exception as e:
        print("agent-meter %s: no rows written: %s failed: %s: %s"
              % (a.command, stage, type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
    finally:
        connection.close()
    counts = {}
    for _, body in readings:
        counts[body["status"]] = counts.get(body["status"], 0) + 1
    print("agent-meter %s: %d rows (%s)" % (a.command, len(readings), ", ".join(
        "%d %s" % (n, status) for status, n in sorted(counts.items()))))


#: The row a key gets when its list no longer names it (sd:9256 review).
REMOVED = {"status": "removed"}


def newest_live(connection, row_key):
    """Keys under row_key whose newest heartbeat row is not REMOVED."""
    end = row_key[:-1] + chr(ord(row_key[-1]) + 1)
    found = []
    for key, body in connection.execute(
            "SELECT key, body FROM state WHERE id IN (SELECT MAX(id) FROM state"
            " WHERE kind = 'heartbeat' AND key >= ? AND key < ? GROUP BY key)",
            (row_key, end)):
        try:
            if json.loads(body) == REMOVED:
                continue
        except (TypeError, ValueError):
            pass  # a NULL body or one that does not parse is removed too
        found.append(key)
    return sorted(found)


def read_usage(entry, now):
    name, cap, fixed = entry
    if name in usage_sources.PASSED:
        return name, None
    accounts, error = read_accounts(30) if name == "claude" else (None, None)
    return name, read_one(name, accounts, error, now, cap, fixed)


def record_passed(a, name, body):
    """One reading a caller passed in, as its `usage:<name>` row (sd:9586)."""
    try:
        import sd_db
        from sd_db import writes
        connection = open_store(a.db)
    except Exception as e:
        print("agent-meter usage: the workflow database did not open: %s: %s"
              % (type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
    try:
        with sd_db.transaction(connection):
            writes.record_state(connection, "heartbeat", key=USAGE_KEY + name, body=body)
    except Exception as e:
        print("agent-meter usage: no row written: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
    finally:
        connection.close()
    print("agent-meter usage: %s %s" % (name, body["status"]))


def read_service(entry, now):
    return entry[0], service_status.read_service(entry, now)


def collect(a) -> None:
    now = datetime.datetime.now(datetime.timezone.utc)
    record = {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "usage": {}, "accounts": None, "rtk": None, "errors": {}}
    brief = []

    accounts, err = read_accounts(a.timeout)
    record["accounts"] = accounts
    if err is None:
        brief.append("cswap %d accounts" % len(accounts))
    else:
        record["errors"]["cswap"] = err
        brief.append("cswap ERR")

    for prov in [p.strip() for p in a.providers.split(",") if p.strip()]:
        entry = read_one(prov, accounts, err, now)
        record["usage"][prov] = entry
        if entry["status"] == "ok":
            brief.append("%s %s" % (prov, "/".join(
                "%s%%" % fmt_pct(w["used_percent"]) for w in entry["windows"]) or "ok"))
            if entry.get("future"):
                # An ok reading still names what it skipped (sd:9499).
                record["errors"]["usage." + prov] = "%d token_count event%s stamped after now, skipped" % (
                    entry["future"], "" if entry["future"] == 1 else "s")
        else:
            record["errors"]["usage." + prov] = entry.get("error") or entry["status"]
            brief.append("%s %s" % (prov, "ERR" if entry["status"] == "unknown" else entry["status"]))

    rtk = find_bin("rtk")
    if rtk:
        data, err = run_json([rtk, "gain", "--format", "json"], a.timeout)
        if err is None:
            s = data.get("summary") if isinstance(data, dict) else None
            s = s if isinstance(s, dict) else {}
            # A value that is not a finite number is unset ("?"), not a crash
            # that loses the reading: rtk's JSON can hold a huge int or text.
            saved, pct = s.get("total_saved"), s.get("avg_savings_pct")
            # The ledger keeps these two numbers and nothing else of rtk's
            # answer, which can also hold project paths.
            record["rtk"] = {"summary": {
                key: value for key, value in
                (("total_saved", saved), ("avg_savings_pct", pct))
                if is_number(value)}}
            brief.append("rtk saved %s (%s%%)"
                         % ("%.1fM" % (saved / 1e6) if is_number(saved) else "?",
                            "%.1f" % pct if is_number(pct) else "?"))
        else:
            record["errors"]["rtk"] = err
            brief.append("rtk ERR")
    else:
        record["errors"]["rtk"] = "rtk binary not found"

    out = os.path.expanduser(a.out)
    parent = os.path.dirname(out)
    if out == DEFAULT_OUT:
        os.makedirs(parent, exist_ok=True)
    # A ledger named elsewhere may live in another checkout, which may simply
    # not be there. Say so instead of creating a lookalike tree that nothing
    # will ever read.
    if not os.path.isdir(parent):
        print("agent-meter: %s does not exist; did the ledger's location move? "
              "Set AGENT_METER_FILE, or copy local-agent-meter/.env.example to %s "
              "and fill it in." % (parent, system_tools_config.config_dir(TOOL) / ".env"),
              file=sys.stderr)
        sys.exit(1)
    # The rows first, so a JSONL line never says less than the database holds.
    write_rows(record, a)
    prev = prior_ts(out)
    gap = None if prev is None else int(
        (datetime.datetime.strptime(record["ts"], "%Y-%m-%dT%H:%M:%SZ")
         .replace(tzinfo=datetime.timezone.utc) - prev).total_seconds())
    record["prior_gap_s"] = gap
    if gap is not None and gap < DUP_GAP_S:
        print("agent-meter: WARNING previous reading %ds ago, under the %ds floor -- "
              "a second collector may be appending here. Check "
              "`cron-jobs.sh verify agent-meter` and ~/Library/LaunchAgents for a "
              "stray plist." % (gap, DUP_GAP_S), file=sys.stderr)
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")
    # The cron log's one line says what the JSONL line says: no rows and why
    # is ERR; some rows with a refused window among them names the count.
    refused = sum(1 for key in record["errors"] if key.startswith("sd_db."))
    brief.append("sd_db %s" % (
        "ERR" if "sd_db" in record["errors"]
        else "%d rows" % record["sd_db"]["rows"] + (", %d refused" % refused if refused else "")))
    print("agent-meter: %s -> %s" % ("  ".join(brief) or "nothing readable", out))
    # a partially failed reading is still a reading; exit 0 so cron stays quiet


def parse_time(text):
    """An ISO time, `Z` or offset, fractional seconds or none, as UTC."""
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(
        datetime.timezone.utc)


def window_key(reset):
    """resetsAt to the nearest minute: cswap's value jitters by fractions
    of a second between readings of one window."""
    return (reset + datetime.timedelta(seconds=30)).replace(second=0, microsecond=0)


def local(moment):
    return moment.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def report_accounts(a) -> None:
    """Per account: the current window's pace, then each past window's
    pct at reset (the last reading before it), newest first."""
    out = os.path.expanduser(a.out)
    try:
        # A line that is not UTF-8 is a malformed line, skipped below.
        with open(out, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError as e:
        print("agent-meter: cannot read the ledger %s: %s" % (out, e.strerror or e),
              file=sys.stderr)
        sys.exit(1)
    windows = {}   # number -> {reset: (read_at, pct, expectedPct)}
    active = {}    # number -> (read_at, active) of its latest reading
    # Skip, never raise: one malformed reading costs that reading only.
    malformed = (ValueError, KeyError, TypeError, AttributeError, OverflowError,
                 usage_sources.ReadFailed)
    for line in lines:
        try:
            record = usage_sources.decode(line)
            stamp = record["ts"]
            accounts = record.get("accounts") or []
            if not isinstance(accounts, list):
                continue
        except malformed:
            continue
        for account in accounts:
            try:
                number, pct, reset = account["number"], account.get("pct"), account.get("resetsAt")
                expected = account.get("expectedPct")
                if not is_slot(number):
                    continue
                if not (is_number(pct) and is_pct(expected)) or not reset:
                    continue
                read_at = parse_time(account.get("fetchedAt") or stamp)
                key = window_key(parse_time(reset))
                # Both print in local time; a date at the edge of the
                # calendar overflows there, so try it here.
                local(key), local(read_at)
                (key - read_at).total_seconds()
            except malformed:
                continue
            seen = windows.setdefault(number, {}).get(key)
            if seen is None or read_at >= seen[0]:
                windows[number][key] = (read_at, pct, expected)
            if number not in active or read_at >= active[number][0]:
                active[number] = (read_at, account.get("active") is True)
    if not windows:
        print("agent-meter: no account readings in %s" % out)
        return
    now = datetime.datetime.now(datetime.timezone.utc)
    print("agent-meter accounts: %s" % out)
    print("Readings come every 4 h: \"used\" is the last reading before the reset,")
    print("a lower bound; use after that reading is not in the ledger.")
    for number in sorted(windows):
        print()
        print("account %s%s" % (number, " (active)" if active[number][1] else ""))
        for reset in sorted(windows[number], reverse=True):
            read_at, pct, expected = windows[number][reset]
            if reset > now:
                print("  now  resets %s  %s%% used, %s%% expected (read %s)"
                      % (local(reset), fmt_pct(pct), fmt_pct(expected), local(read_at)))
            else:
                # A reading fetched after its own reset is the API's stale
                # answer; say so rather than print a negative gap.
                gap = (reset - read_at).total_seconds() / 3600
                print("  reset %s  used >= %s%% (last read %.1f h %s)"
                      % (local(reset), fmt_pct(pct), abs(gap),
                         "before" if gap >= 0 else "after"))


def fmt_pct(value):
    return "?" if value is None else "%.0f" % value


def main() -> None:
    p = argparse.ArgumentParser(prog="agent-meter.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["record", "accounts", "usage", "services", "help"],
                   help="record (the default): append one reading; accounts: per cswap "
                        "account, the pct used at each past 7-day reset and "
                        "the current pace; usage: one row per 'usage "
                        "providers' line; services: one row per 'status "
                        "services' line")
    # Resolved after parsing, for the commands that use it: it reads the
    # tool's .env, which must not stop a usage run (sd:9718 review).
    p.add_argument("--out", default=None,
                   help="JSONL ledger to append to (default: AGENT_METER_FILE, "
                        "else %s)" % DEFAULT_OUT.replace("%", "%%"))
    p.add_argument("--providers", default=",".join(PROVIDERS),
                   help="comma-separated providers the ledger reading holds "
                        "(default: %(default)s)")
    p.add_argument("--timeout", type=int, default=120,
                   help="seconds per meter command (default 120)")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--db", default=None, metavar="PATH",
                       help="sd database to write the meter rows to "
                            "(default: %s, sd_db's own default)" % DEFAULT_DB)
    where.add_argument("--no-db", action="store_true",
                       help="write the JSONL line only, no meter rows")
    p.add_argument("--huggingface-error", metavar="TEXT",
                   help="usage: write the huggingface row from a ZeroGPU quota "
                        "error, '(60s requested vs. 0s left)', and read nothing else")
    a = p.parse_args()
    # No command is `record`: installed job copies in the config folder call
    # it that way, and the example cannot reach them (sd:11294 review).
    if a.command is None:
        a.command = "record"
    if a.command == "help":
        p.print_help()
        return
    if a.out is None and a.command in ("record", "accounts"):
        a.out = default_out()
    if a.huggingface_error is not None and a.command != "usage":
        p.error("--huggingface-error goes with usage")
    if a.no_db and a.command in ("usage", "services"):
        p.error("--no-db: %s writes rows and nothing else" % a.command)
    if a.command == "accounts":
        report_accounts(a)
    elif a.huggingface_error is not None:
        body = usage_sources.huggingface_error(
            a.huggingface_error, datetime.datetime.now(datetime.timezone.utc))
        if body is None:
            print("agent-meter usage: no ZeroGPU quota in the error text; no row written",
                  file=sys.stderr)
            sys.exit(1)
        record_passed(a, "huggingface", body)
    elif a.command == "usage":
        live(a, USAGE_LIST, usage_sources.STARTING,
             usage_sources.parse_providers, read_usage, USAGE_KEY)
    elif a.command == "services":
        live(a, SERVICES_LIST, service_status.STARTING,
             service_status.parse_services, read_service, SERVICES_KEY)
    else:
        collect(a)


if __name__ == "__main__":
    main()
