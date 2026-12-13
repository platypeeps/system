#!/usr/bin/env python3
"""agent-meter — record one agent-usage reading as `meter` rows.

`record` reads the meters and changes nothing else: per provider its usage
(claude from `cswap list --json`, codex from `codex app-server`, see
usage_sources.py), written as one `meter` cost row per provider per window
in the sd database through `sd_db.sample` (sd:234). The pack's Metrics
screen and local-telemetry read those rows.

The JSONL ledger beside it is retired (sd:13554): no reading is appended
to a file, and the `accounts` report that read it is gone. The rows go in
one transaction on one connection; the cron log's one line says how many
landed, and one `error` line per failure follows it.

A meter that fails is an `error` line and the process still exits 0: a
provider's failed read must not page anyone at 04:00. The rows are the
reading's only record, so a run whose store took none of its windows (the
import, the open or the transaction failed, or every window was refused)
exits 1. `--db PATH` names another database.

`sd_db` is the command pack checkout's `lib/` (sd:3279): `SD_PACK_ROOT`
names the checkout, else the home clone. That folder goes first on `sys.path`,
so no copy installed in the interpreter answers in its place. With no
`lib/sd_db` there, the import fails into an `error sd_db` line and exit 1.

Since sd:9256 and sd:9259 two live readings feed the dashboard, each
from a Settings list (a workflow database setting row) and each one
`heartbeat` state row per entry, the latest per key being the answer:
`usage` reads every 'usage providers' line (rows `usage:<provider>`),
`services` every 'status services' line (rows `service-status:<name>`).
A failed read is a row with status `unknown`, never `ok`; a provider with
no usage API is `no-source`; a key its list no longer names, or every key
of a cleared list, gets one row with status `removed`.

A provider with no usage API a key can call but an error text that holds
its quota (Hugging Face ZeroGPU, sd:9586) gets its row from the caller:
`usage --huggingface-error TEXT` writes that one row, and a live run
leaves it standing until the next.

  agent-meter.py [record] [--db PATH] [--providers claude,codex] [--timeout S]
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


def saved_env(name):
    """The tool's .env, or `{}` when `name` is exported and wins anyway."""
    return {} if name in os.environ else system_tools_config.read_env(TOOL, sourced=False)


PROVIDERS = ["claude", "codex"]
# launchd runs with a minimal PATH that finds neither Homebrew nor ~/.local
BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin")]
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
    """The fields of one cswap account a reading keeps, and no other.

    A whitelist on purpose: cswap's entry also holds the email, the
    organization name and its UUID, and none of them may reach a row.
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
    an SQLite error), which is the run's and not one window's. The cron
    log's lines record all of it, and the exit stays 0 for the reason at
    the top.

    One connection and one transaction for the run: the windows of one reading
    land together or, when the commit fails, not at all -- `sd_db.transaction`
    nests each sample as a savepoint, so one refused window costs that window
    and nothing else. A row carries its reading's own time.
    """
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
    record = {"usage": {}, "errors": {}}
    brief = []

    accounts, err = read_accounts(a.timeout)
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

    write_rows(record, a)
    # The cron log's one line: no rows and why is ERR; some rows with a
    # refused window among them names the count. One line per error follows.
    refused = sum(1 for key in record["errors"] if key.startswith("sd_db."))
    counts = record["sd_db"]
    brief.append("sd_db %s" % (
        "ERR" if "sd_db" in record["errors"]
        else ", ".join(["%d rows" % counts["rows"]] + [
            "%d %s" % (n, name) for name, n in (("refused", refused),
                                                ("stale", counts.get("stale")),
                                                ("seen", counts.get("seen"))) if n])))
    print("agent-meter: %s" % "  ".join(brief))
    for key, error in sorted(record["errors"].items()):
        print(error_line(key, error))
    # The rows are the reading's only record (sd:13554): a store that took
    # none of a reading's windows lost it, so the run fails and the job
    # framework reports it. A partial write, a reading stored before, or
    # no reading at all (every provider failed) stays exit 0.
    if lost(record):
        sys.exit(1)


def lost(record):
    """True when the store took no window of a reading that had some:
    the import, the open or the transaction failed, or every window
    was refused."""
    if "sd_db" in record["errors"]:
        return True
    counts = record["sd_db"]
    refused = any(key.startswith("sd_db.") for key in record["errors"])
    return refused and not counts["rows"] and not counts.get("seen")


def error_line(key, error):
    """One bounded log line per error: a line break in the text cannot
    forge a second line, and a long text is cut."""
    return "agent-meter: error %s: %s" % (key, " ".join(str(error).split())[:500])


def fmt_pct(value):
    return "?" if value is None else "%.0f" % value


def main() -> None:
    p = argparse.ArgumentParser(prog="agent-meter.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["record", "usage", "services", "help"],
                   help="record (the default): one meter row per provider "
                        "window; usage: one row per 'usage "
                        "providers' line; services: one row per 'status "
                        "services' line")
    p.add_argument("--providers", default=",".join(PROVIDERS),
                   help="comma-separated providers record reads "
                        "(default: %(default)s)")
    p.add_argument("--timeout", type=int, default=120,
                   help="seconds per meter command (default 120)")
    p.add_argument("--db", default=None, metavar="PATH",
                   help="sd database to write the rows to "
                        "(default: %s, sd_db's own default)" % DEFAULT_DB)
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
    if a.huggingface_error is not None and a.command != "usage":
        p.error("--huggingface-error goes with usage")
    if a.huggingface_error is not None:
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
