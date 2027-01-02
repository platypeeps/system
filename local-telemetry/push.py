"""Push host, sd lane and plan-window readings to the collector as OTLP metrics.

`telemetry.sh push` runs this (sd:12652). One run sends one OTLP/HTTP JSON
request to <endpoint>/v1/metrics; the collector's metrics pipeline writes it
to storage/raw/metrics.jsonl. Sources, each its own resource (service.name):

- host: load1/5/15, memory, disk free, read here on the Mac. The collector's
  hostmetrics receiver would read Docker Desktop's VM, not the load the
  builder cap and the gate's start limit read.
- sd-workflow: from the workflow database, no new store. Per build that
  ended, its duration; per item that shipped, its review rounds, cost, the
  count of runs and lane passes with no price (`sd.item.cost.unpriced`), and
  lane wait (build end to ship); now, the gate's holders and waiters. An item
  ships at its `shipped_at`, a publication's, or else when the pack's
  `today.delivered` says its code landed (sd:16691).
- agent-meter: each plan-window reading (`cost` rows of source `meter`).

The database sources run on the hub alone (no ~/.config/sd/hub.json): a
satellite reads the hub's rows, and both sending them would count twice.

state/push-cursor.json holds how far each event source got: for builds and
shipped items the events of the last minutes, so one that commits late still
goes (`unsent`). It moves only after the collector took every point and no
source failed, so a failed or stopped run sends the same points again; a point
is the same point twice (same time, same attributes), so a reader keeps one. A
lock keeps two runs from both sending.
Deliveries have no mark: each run reads the last DELIVERED_DAYS and sends what
the cursor's `delivered` map, item to [landed ns, commit], does not hold. That
replays what a first run or an outage missed, and the second note of one
delivery, often days later, sends nothing.
Exit 0 sent, 1 failed. Stdlib only, as agent-meter: the cron job runs
`python3 -I`.
"""

import argparse
import datetime
import fcntl
import http.client
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

PACK_LIB = Path(os.environ.get("SD_PACK_ROOT") or Path.home() / "repos/platypeeps/sd-workflow").expanduser() / "lib"
DB = Path.home() / ".local/share/sd/sd.db"
HUB_JSON = Path.home() / ".config/sd/hub.json"
SCOPE = {"name": "local-telemetry"}
#: How far back a run looks for deliveries: the bound on a replay.
DELIVERED_DAYS = 30


def ns(stamp):
    """The ISO time STAMP as an OTLP timeUnixNano string; None when it is not one."""
    if not isinstance(stamp, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return str(int(moment.timestamp()) * 10**9 + moment.microsecond * 1000)


def now_ns():
    return str(int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 10**9))


def attrs(**values):
    out = []
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            out.append({"key": key, "value": {"stringValue": str(value)}})
        else:
            out.append({"key": key, "value": {"intValue": str(value)}})
    return out


class Source:
    """One resource's gauges: name -> (unit, data points)."""

    def __init__(self, service):
        self.service = service
        self.metrics = {}

    def point(self, name, unit, value, stamp, **labels):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return
        self.metrics.setdefault(name, (unit, []))[1].append(
            {"timeUnixNano": stamp, "asDouble": float(value), "attributes": attrs(**labels)})

    def otlp(self, host):
        return {
            "resource": {"attributes": attrs(**{"service.name": self.service, "host.name": host})},
            "scopeMetrics": [{"scope": SCOPE, "metrics": [
                {"name": name, "unit": unit, "gauge": {"dataPoints": points}}
                for name, (unit, points) in sorted(self.metrics.items())]}],
        }


def available_memory():
    """Free plus inactive pages from vm_stat, in bytes; None when it does not answer."""
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    page, pages = None, 0
    for line in out.splitlines():
        if "page size of" in line:
            words = [w for w in line.split() if w.isdigit()]
            page = int(words[0]) if words else None
        elif line.startswith(("Pages free:", "Pages inactive:")):
            count = line.split(":", 1)[1].strip().rstrip(".")
            if count.isdigit():
                pages += int(count)
    return page * pages if page else None


def host_source(errors):
    source = Source("host")
    stamp = now_ns()
    try:
        for minutes, value in zip((1, 5, 15), os.getloadavg()):
            source.point(f"system.cpu.load_average.{minutes}m", "1", value, stamp)
    except OSError as err:
        errors.append(f"host load: {err}")
    try:
        source.point("system.memory.total", "By",
                     os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"), stamp)
    except (OSError, ValueError) as err:
        errors.append(f"host memory: {err}")
    free = available_memory()
    if free is None:
        errors.append("host memory: vm_stat gave no free and inactive pages")
    source.point("system.memory.available", "By", free, stamp)
    try:
        disk = shutil.disk_usage("/")
        source.point("system.filesystem.free", "By", disk.free, stamp, mountpoint="/")
        source.point("system.filesystem.total", "By", disk.total, stamp, mountpoint="/")
    except OSError as err:
        errors.append(f"host disk: {err}")
    return source


#: How long after the newest event an older one may still commit. A writer
#: stamps its time, then may wait a minute for the database's lock.
OVERLAP = 300 * 10**9


def pairs(mark):
    """MARK's (time ns, id) pairs; before sd:16705 a mark was the newest [time, id] alone."""
    return {(int(at), event) for at, event in ([mark] if mark and not isinstance(mark[0], list) else mark or ())}


def since(mark):
    """The Unix second the overlap of MARK starts in, None without a mark: `unsent` needs no older row."""
    newest = max(pairs(mark), default=None)
    return None if newest is None else (newest[0] - OVERLAP) // 10**9


def unsent(rows, column, mark):
    """The (time, row) pairs of ROWS that MARK does not hold, and the mark that holds them all.

    MARK is each [time ns, id] of the last OVERLAP up to the newest event, so
    an id that commits late, in the newest one's second or a little before, is
    still new, and goes once (sd:16705). Before that a mark was the newest
    [time, id] alone: all up to that pair counts as sent."""
    old = bool(mark) and not isinstance(mark[0], list)
    held = pairs(mark)
    newest = max(held, default=None)
    new, seen = [], set(held)
    for row in rows:
        at = ns(row[column])
        if at is None:
            continue
        key = (int(at), row["id"])
        seen.add(key)
        if newest is None or (key > newest if old else key[0] >= newest[0] - OVERLAP and key not in held):
            new.append((at, row))
    floor = max(seen)[0] - OVERLAP if seen else 0
    return new, [[str(at), event] for at, event in sorted(seen) if at >= floor]


def pack_library():
    """The pack's `sd_db`, from SD_PACK_ROOT's lib/ (else the home clone), as agent-meter loads it.

    This repository opens no database of its own (tests/test_one_store.py):
    the pack's library opens it, read-only, and computes the review rounds and
    the deliveries."""
    sys.path.insert(0, str(PACK_LIB))
    import sd_db
    from sd_db import reads, today
    return sd_db, reads, today


def sd_sources(cursor, errors):
    """The sd-workflow and agent-meter sources, and the cursor they move to."""
    lane, meter = Source("sd-workflow"), Source("agent-meter")
    moved = dict(cursor)
    sd_db, reads, today = pack_library()
    conn = sd_db.connect(DB, write=False)
    try:
        # The range is SQL's (sd:16724). A time SQLite does not read, or no mark,
        # makes the comparison NULL: the row comes, and `ns` judges it.
        ended, moved["build"] = unsent(conn.execute(
                "SELECT build.id, build.item, build.status, build.started, build.ended, item.repo "
                "FROM build LEFT JOIN item ON item.id = build.item "
                "WHERE build.scope = 'build' AND build.ended IS NOT NULL AND ifnull(unixepoch(build.ended) >= ?, 1)",
                (since(cursor.get("build")),)), "ended", cursor.get("build"))
        for end, row in ended:
            start = ns(row["started"])
            if start is not None:
                lane.point("sd.build.duration", "s", (int(end) - int(start)) / 1e9, end,
                           build=row["id"], item=row["item"], status=row["status"], repo=row["repo"])

        rows = conn.execute("SELECT id, repo, shipped_at FROM item WHERE shipped_at IS NOT NULL").fetchall()
        explicit = {row["id"] for row in rows if ns(row["shipped_at"]) is not None}
        landed, moved["shipped"] = unsent(rows, "shipped_at", cursor.get("shipped"))
        sent = dict(cursor.get("delivered") or {})
        # A delivery already sent is the same work: one set of points per item.
        shipped = {row["id"]: (at, row["repo"]) for at, row in landed if str(row["id"]) not in sent}
        for row in today.delivered(conn, hours=DELIVERED_DAYS * 24):
            at, key = ns(row["landed"]), str(row["id"])
            if at is None or row["id"] in explicit or (key in sent and sent[key][1] == row["commit"]):
                continue
            shipped[row["id"]] = (at, row["repo"])
            sent[key] = [at, row["commit"]]
        # A day past the window, so no delivery the next run can still read is forgotten.
        oldest = int(now_ns()) - (DELIVERED_DAYS + 1) * 86400 * 10**9
        moved["delivered"] = {key: value for key, value in sent.items() if int(value[0]) >= oldest}
        # The build each item waited on: the newest that ended before it shipped.
        built = {}
        for row in conn.execute("SELECT item, ended FROM build "
                                "WHERE scope = 'build' AND status = 'done' AND ended IS NOT NULL "
                                "AND item IN (SELECT value FROM json_each(?))", (json.dumps(list(shipped)),)):
            end = ns(row["ended"])
            if end is not None and int(end) <= int(shipped[row["item"]][0]):
                built[row["item"]] = max(built.get(row["item"], 0), int(end))
        # An item the pack holds no run or pass for had no round and cost nothing.
        costs = reads.review_costs(conn, list(shipped)) if shipped else {}
        for item, (at, repo) in shipped.items():
            if item in built:
                lane.point("sd.item.lane_wait", "s", (int(at) - built[item]) / 1e9, at, item=item, repo=repo)
            cost = costs.get(item) or {"rounds": 0, "blocking": 0, "lane": 0, "usd": 0.0, "unpriced": 0}
            for key in ("rounds", "blocking", "lane"):
                lane.point(f"sd.item.review_rounds.{key}" if key != "rounds" else "sd.item.review_rounds", "1",
                           cost.get(key), at, item=item, repo=repo)
            lane.point("sd.item.cost", "USD", cost.get("usd"), at, item=item, repo=repo)
            # The runs and lane passes the amount leaves out: above 0 it is a floor.
            lane.point("sd.item.cost.unpriced", "1", cost.get("unpriced"), at, item=item, repo=repo)

        mark = cursor.get("meter")
        for row in conn.execute(
                "SELECT id, timestamp, provider, bill, window_minutes, used_percent FROM cost "
                "WHERE source = 'meter' AND id > ? ORDER BY id", (int(mark or 0),)):
            at = ns(row["timestamp"])
            if at is not None:
                meter.point("agent.plan.used_percent", "%", row["used_percent"], at,
                            provider=row["provider"], bill=row["bill"], window_minutes=row["window_minutes"])
            moved["meter"] = row["id"]
    finally:
        conn.close()
    gate(lane, errors)
    return [lane, meter], moved


def gate(source, errors):
    """Now: the gate's holders and waiters, from `sd gate status --json`."""
    try:
        out = subprocess.run(["sd", "gate", "status", "--json"], capture_output=True, text=True,
                             timeout=30, check=True).stdout
        status = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        errors.append(f"sd gate status: {type(err).__name__}")
        return
    if not isinstance(status, dict):
        errors.append("sd gate status: not a JSON object")
        return
    stamp = now_ns()
    for key in ("holders", "waiters"):
        if isinstance(status.get(key), list):
            source.point(f"sd.gate.{key}", "1", len(status[key]), stamp)
        else:
            errors.append(f"sd gate status: no {key} list")


def is_event(value):
    """True for a [time ns, id] pair, the time a string of digits."""
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and value[0].isdecimal() and type(value[1]) is int)


def read_cursor(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        sys.exit(f"local-telemetry: FAIL — {path} does not read ({type(err).__name__}); fix or remove it")
    if not isinstance(value, dict):
        sys.exit(f"local-telemetry: FAIL — {path} is not a JSON object; fix or remove it")
    for key in ("build", "shipped"):
        mark = value.get(key)
        # The newest [time, id] alone is the shape before sd:16705.
        if mark is not None and not (is_event(mark) or isinstance(mark, list) and all(map(is_event, mark))):
            sys.exit(f"local-telemetry: FAIL — {path} {key} is not a list of [time, id]; fix or remove it")
    sent = value.get("delivered")
    if sent is not None and not (isinstance(sent, dict) and all(
            isinstance(entry, list) and len(entry) == 2 and str(entry[0]).isdigit() and isinstance(entry[1], str)
            for entry in sent.values())):
        sys.exit(f"local-telemetry: FAIL — {path} delivered is not item to [time, commit]; fix or remove it")
    if value.get("meter") is not None and type(value["meter"]) is not int:
        sys.exit(f"local-telemetry: FAIL — {path} meter is not an id; fix or remove it")
    return value


def write_cursor(path, value):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value) + "\n", encoding="utf-8")
    os.replace(tmp, path)


#: The most of an answer that is read. A whole delivery's answer is a few
#: bytes; one longer than this is not judged by its first part.
ANSWER_LIMIT = 1 << 16
INT64_MAX = (1 << 63) - 1


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer from somewhere else: urllib would follow a POST as a GET."""

    def redirect_request(self, *args, **kwargs):
        return None


def send(endpoint, body):
    """POST BODY; the HTTP status and the answer's body, one byte past the limit at most."""
    request = urllib.request.Request(endpoint.rstrip("/") + "/v1/metrics", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
        return answer.status, answer.read(ANSWER_LIMIT + 1)


def unique(pairs):
    """An object's pairs as a dict; a key given twice is refused, not the last one kept."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"key {key!r} twice")
        out[key] = value
    return out


def unproven(status, answer):
    """Why STATUS and ANSWER do not prove the collector took every point; None when they do.

    The cursor moves on None alone, so every other answer is a reason.
    OTLP/HTTP's whole delivery is HTTP 200 with an
    ExportMetricsServiceResponse: a JSON object whose `partialSuccess`, when
    it has one, rejects no point. `rejectedDataPoints` is an int64, a number
    or a string of digits in JSON; proto JSON also allows the field names
    `partial_success` and `rejected_data_points`, so both spellings count
    and each must be zero."""
    if status != 200:
        return f"answered HTTP {status}, not 200"
    if len(answer) > ANSWER_LIMIT:
        return f"gave an answer over {ANSWER_LIMIT} bytes"
    try:
        value = json.loads(answer, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return "gave an answer that is not one JSON object with each key once"
    if not isinstance(value, dict):
        return "gave an answer that is not a JSON object"
    for name in ("partialSuccess", "partial_success"):
        partial = value.get(name, {})
        if not isinstance(partial, dict):
            return f"gave a {name} that is not an object"
        for field in ("rejectedDataPoints", "rejected_data_points"):
            count = partial.get(field, 0)
            # Length first: int() refuses a string over 4300 digits with a
            # ValueError, and a count past int64 is no count (sd:12797).
            if isinstance(count, str) and count.isascii() and count.isdigit() and len(count) <= 19:
                count = int(count)
            if type(count) is not int or not 0 <= count <= INT64_MAX:
                return f"gave a {field} that is not a count"
            if count:
                message = "".join(c if c.isprintable() else " " for c in str(partial.get("errorMessage", "")))
                return f"rejected {count} point(s): {message[:200]}"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--endpoint", required=True, help="the collector's OTLP/HTTP base URL")
    parser.add_argument("--state", required=True, type=Path, help="the folder for the cursor and lock")
    args = parser.parse_args(argv)
    args.state.mkdir(parents=True, exist_ok=True)
    lock = open(args.state / "push.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("local-telemetry: SKIP — another push runs")
        return 0
    path = args.state / "push-cursor.json"
    cursor = read_cursor(path)
    errors = []
    sources = [host_source(errors)]
    moved = cursor
    if HUB_JSON.exists():
        print("local-telemetry: sd sources skipped: a satellite; the hub sends them")
    elif not DB.exists():
        print(f"local-telemetry: sd sources skipped: no database at {DB}")
    else:
        try:
            more, moved = sd_sources(cursor, errors)
            sources += more
        except Exception as err:  # the pack's library and the database: any failure is this source's
            errors.append(f"sd database: {type(err).__name__}: {err}")
    host = socket.gethostname()
    body = {"resourceMetrics": [s.otlp(host) for s in sources if s.metrics]}
    points = sum(len(p) for s in sources for _, p in s.metrics.values())
    try:
        status, answer = send(args.endpoint, body)
    except (OSError, http.client.HTTPException) as err:
        # A refused request, a redirect, a 4xx or 5xx, an answer cut short.
        print(f"local-telemetry: FAIL — the collector at {args.endpoint} did not take {points} point(s): "
              f"{type(err).__name__}: {err}")
        return 1
    why = unproven(status, answer)
    if why:
        print(f"local-telemetry: FAIL — the collector at {args.endpoint} {why}; the cursor stays")
        return 1
    # A source that failed keeps the cursor where it was: the next run
    # sends its points again rather than skip them for good.
    if moved != cursor and not errors:
        write_cursor(path, moved)
    for err in errors:
        print(f"local-telemetry: FAIL — {err}")
    if errors:
        return 1
    print(f"local-telemetry: OK — sent {points} point(s) to {args.endpoint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
