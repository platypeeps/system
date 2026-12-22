"""The alert half of the night triage job (sd:8143): claim, release, apply.

The model never writes an alert. This script claims this machine's open
alerts before the model runs, and after it reads the model's reply and
settles each one: a fix with evidence for every open followup is
acknowledged; a filed bug or hub followup, or an operator action, gets
one note and stays on Today. Every write goes through the pack's `sd`;
this opens no database.

A report takes no status through `sd task status`: the pack gives the
`report` kind no status choices and refuses `in_progress` (sd:8143
review). So the claim is a note, `night-triage on <host> claims it`, and
the settle note releases it. An alert is someone else's while the latest
note by anyone but the ingest and this job is a claim, under CLAIM_HOURS
old; it is skipped.

The claims file holds one line per alert held: `<id> <claim note id>`.
The row goes in before the claim note, with `-` for the id, so a run that
dies after the note but before the row holds its id still leaves a row.
The next release writes a release note on each row whose latest note from
this job is still its claim. A row leaves the file only after that: an
`sd` outage keeps it and exits 1.

Settling writes the note with `--if-revision` of the state it judged, and
acknowledges with `--if-revision` of the state the note left. A writer
that slips in between refuses the write: the job judges again from the
new state, so a followup it added is never resolved unseen. A note from
any session but the ingest after the claim means another writer is on it;
the alert is then left to them, with a note that says so.

An unattended run closes only the ingest's own followups on its word: a
followup a person wrote needs a fix or a passing check that person accepts,
so it leaves the alert open (operator rule, pinned in local-agent-prompt).

Usage:
  night_triage.py claim <sd> <host> <claims> <context.json>
  night_triage.py release <sd> <host> <claims>
  night_triage.py apply <sd> <host> <claims> <context.json> <reply>
"""

import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path

WHO = "night-triage"
PARK = "park"  # verdict's second value for an alert that waits on a dated run
ITEM = re.compile(r"^sd:\d+$")
WAIT_DAYS = 8  # a wait names a run within this many days: a weekly job and a day's slack
# This job's wait note, as verdict() writes it: the date first, at a fixed
# place, so a date in the model's run name or summary is never read (sd:9243
# review); then the run and the job's run count.
WAITS = re.compile(r": waits until (\d{4}-\d{2}-\d{2}) on (.+?): .*\(runs: (\d+)\)\.$", re.S)
PENDING = "-"  # a claim row written before its claim note landed
TRIES = 3  # settle attempts while other writers keep moving the report
# The session `sd reports ingest` writes its followups under: the pack's
# sd_db.reporting.INGEST_SESSION, pinned by tests/test_night_triage.py.
INGEST_SESSION = "cron"
# Another session's claim note is never cleared; one older than this is a
# session that crashed, and no longer holds the alert (sd:9272).
CLAIM_HOURS = 24
# The pack's audit line for a park or an unpark (sd_db.workflow.edit_item);
# a park made with `--reason` carries it after a colon (pack sd:9520).
PARK_MARK = re.compile(r"^(Parked|Unparked) by \S+(?:: (.+))?$", re.M)
# One line of the audit comment the pack's edit_item writes, as its
# workflow.AUDIT_LINE: a park mark counts only in such a note, never in a
# followup or comment someone wrote (sd:9282 round 1).
AUDIT_LINE = re.compile(
    r"(?:Updated [a-z_]+(?:, [a-z_]+)*|Changed kind \S+ -> \S+|Unparked) by \S+|Parked by \S+(?:: .+)?")


def is_audit(note):
    lines = str(note.get("body") or "").splitlines()
    return note.get("kind") == "comment" and bool(lines) and all(AUDIT_LINE.fullmatch(x) for x in lines)


def mine(host):
    return f"{WHO} on {host}"


def is_ours(note, host):
    return note["body"].startswith(mine(host))


def park_reason(note, host):
    """The `--park --reason` text for the wait `note` verdict() wrote: one
    line, in WAITS's shape, so the pack's park note alone proves the park
    was this job's and when it wakes (sd:9348, after pack sd:9520)."""
    on, run, runs = WAITS.search(note).groups()
    return f"{mine(host)}: waits until {on} on {' '.join(run.split())}: parked (runs: {runs})."


def own_reason(reason, host):
    """The wait park_reason() wrote for this host, or None."""
    return re.fullmatch(re.escape(mine(host)) + WAITS.pattern, reason or "", re.S)


def is_own_park(note, host):
    """The pack's audit note for a park this job made on this host."""
    return is_audit(note) and any(m.group(1) == "Parked" and own_reason(m.group(2), host)
                                  for m in PARK_MARK.finditer(note["body"]))


def is_claim(note, host):
    return note["body"].startswith(f"{mine(host)} claims it")


class Refused(Exception):
    """The model's reply cannot be read; every alert goes back as it was."""


# A satellite's `sd` names a hub it could not reach in this line (the
# pack's remote.HubUnreachable); a tailnet blip passes in a minute or two
# (sd:7650). A read waits HUB_WAITS seconds in turn and asks again before
# the run fails (sd:15466). A write is never asked again: a session that
# ended mid-request may have landed it. The waits are one budget for the
# process, so a hub that stays down ends inside each step's bound.
HUB_DOWN = re.compile(r"^sd: the sd hub at \S+ is unreachable: ", re.M)
HUB_WAITS = (30, 60, 90)
waits_left = list(HUB_WAITS)
READS = (("reports", "list"), ("task", "show"))


def sd(binary, *args):
    waits, waited = waits_left if args[:2] in READS else [], []
    while True:
        done = subprocess.run([binary, *args], capture_output=True, text=True, timeout=120)
        if not done.returncode:
            return done.stdout
        if not (waits and HUB_DOWN.search(done.stderr)):
            break
        waited.append(waits.pop(0))
        time.sleep(waited[-1])
    asked = f" (asked {len(waited) + 1} times over {sum(waited)} s)" if waited else ""
    raise RuntimeError(f"sd {' '.join(args[:3])}: exit {done.returncode}: {done.stderr.strip()}{asked}")


def show(binary, item):
    return json.loads(sd(binary, "task", "show", str(item), "--json"))


def report_fields(report):
    fields = report.get("fields") or "{}"
    fields = json.loads(fields) if isinstance(fields, str) else fields
    return (fields or {}).get("report") or {}


def runs_of(report):
    """How many runs the report holds: the pack folds a repeat into it."""
    fields = report.get("fields") or "{}"
    fields = json.loads(fields) if isinstance(fields, str) else fields
    return int(((fields or {}).get("repeats") or {}).get("count") or 1)


def _wait_date(text):
    """The date a `waiting` answer names, if it is a real one within WAIT_DAYS."""
    try:
        on = datetime.date.fromisoformat(text)
    except ValueError:
        return None
    today = datetime.date.today()
    return on if today <= on <= today + datetime.timedelta(days=WAIT_DAYS) else None


def wake(report, notes, host):
    """Why a parked alert comes back to triage, or None to leave it parked.

    Only a park this job made wakes: the latest park or unpark line in
    the pack's audit notes is a park whose reason is park_reason()'s. The
    park note itself is the proof, so no note of the job's before it is
    (sd:9348): a hand park, even after a wait note whose run died before
    its park, carries no reason or another one and stays; so does a hand
    unpark and park after the job's (sd:9272). It wakes the day after the
    dated run, or as soon as the job failed again, which the pack folds
    into this report without a note (sd:9243 review).
    """
    marks = [m for n in notes if is_audit(n) for m in PARK_MARK.finditer(n["body"])]
    if not marks:
        # A park with no park line read: the pack's audit text changed, and
        # no park of this job's can wake until the job reads it (sd:9348).
        print(f"night-triage: sd:{report.get('id')} is parked, but no note reads as the pack's park "
              "line; held", file=sys.stderr)
        return None
    kind, reason = marks[-1].groups()
    waited = own_reason(reason, host)
    if kind != "Parked" or not waited:
        return None
    on, run, runs = waited.groups()
    try:
        due = datetime.date.fromisoformat(on)
    except ValueError:
        return f"the wait note's date {on} is no date"
    if due < datetime.date.today():
        return f"the wait for {run} on {on} passed"
    if runs_of(report) > int(runs):
        return "the job failed again"
    return None


def host_of(report):
    return str(report_fields(report).get("host") or "").lower()


def _claims(path):
    path = Path(path)
    if not path.exists():
        return []
    return [line.split() for line in path.read_text().splitlines() if line.strip()]


def _write_claims(path, rows):
    Path(path).write_text("".join(" ".join(row) + "\n" for row in rows))


def _others(notes, host):
    """Notes by anyone but the ingest and this job, oldest first. The
    pack's audit note of the job's own park is the job's: its reason may
    name a run such as `claims-sync` (sd:9348 review)."""
    return [n for n in notes if n.get("session") != INGEST_SESSION and not is_ours(n, host)
            and not is_own_park(n, host)]


# A claim note opens with the claim, in any case: a session's `claimed`
# (`claimed: triaging`, `Claimed by me`) or `<who> claims it`, up to
# three words, as this job writes on another host. A note that only
# mentions a claim later, a run named `claims-sync`, or one that says
# nobody holds it (`Claimed by no one`, `Nobody claims it`) claims
# nothing; a reason after the claim that opens with `none` still holds
# (sd:9348 review, sd:9578).
NOBODY = r"(?:nobody|no one|noone|none)(?![\w-])"
CLAIM = re.compile(r"\s*(?!%s)(?:claimed\b(?!\s+by\s+%s)|(?:\S+ ){0,3}claims it\b)"
                   % (NOBODY, NOBODY), re.I)


def held_by_other(notes, host):
    others = _others(notes, host)
    if not others or not CLAIM.match(others[-1]["body"]):
        return False
    try:
        age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(
            others[-1]["timestamp"])
    except (KeyError, TypeError, ValueError):
        # An age it cannot read is no proof the claim is stale.
        print(f"night-triage: claim note {others[-1].get('id')} has no readable timestamp; held",
              file=sys.stderr)
        return True
    return age < datetime.timedelta(hours=CLAIM_HOURS)


# A report triage takes: open, or parked from open. The pack made a park
# a status of its own (pack sd:11275); before, a `parked_at` flag rode on
# `planning`, and an older pack pin still answers that way.
OPEN = ("planning", "parked")


def parked(row):
    """Whether an item or report row reads as parked, either pack shape."""
    return row.get("status") == "parked" or bool(row.get("parked_at"))


def claim(binary, host, claims, context):
    """Claim each unclaimed alert of this host with a note; write what the model reads."""
    held, found = _claims(claims), []
    for report in json.loads(sd(binary, "reports", "list")):
        if report.get("kind") != "report" or host_of(report) != host:
            continue
        if report.get("status") == "in_progress":
            print(f"night-triage: sd:{report['id']} is claimed; skipped", file=sys.stderr)
            continue
        if report.get("status") not in OPEN:
            continue
        current = show(binary, report["id"])
        if current["item"]["status"] not in OPEN:
            continue
        # Before any unpark: a skipped alert stays as it was (sd:9272).
        if held_by_other(current["notes"], host):
            print(f"night-triage: sd:{report['id']} is claimed; skipped", file=sys.stderr)
            continue
        # A parked alert waits on a dated scheduled run (sd:9243).
        if parked(report) or parked(current["item"]):
            why = wake(report, current["notes"], host)
            if not why:
                print(f"night-triage: sd:{report['id']} is parked; skipped", file=sys.stderr)
                continue
            sd(binary, "task", "edit", str(report["id"]), "--unpark", "--if-revision", current["revision"])
            sd(binary, "task", "note", str(report["id"]), f"{mine(host)}: unparked: {why}.")
            current = show(binary, report["id"])
            # A claim that came in with the unpark.
            if held_by_other(current["notes"], host):
                print(f"night-triage: sd:{report['id']} is claimed; skipped", file=sys.stderr)
                continue
        # Record the intent first: a crash after the note still leaves a row.
        row = [str(report["id"]), PENDING]
        held.append(row)
        _write_claims(claims, held)
        try:
            moved = json.loads(sd(binary, "task", "note", str(report["id"]),
                                  f"{mine(host)} claims it: an unattended triage run; its settle note "
                                  "releases it.", "--json", "--if-revision", current["revision"]))
        except RuntimeError as error:  # lost, or another writer came first
            print(f"night-triage: sd:{report['id']} not claimed: {error}", file=sys.stderr)
            continue  # the pending row is released when this run settles
        row[1] = str(max(n["id"] for n in moved["notes"] if is_claim(n, host)))
        _write_claims(claims, held)
        fields = report_fields(report)
        found.append({"id": report["id"], "title": report.get("title"), "job": fields.get("job"),
                      "runs": runs_of(report),
                      "basis": fields.get("attention_basis"), "log": fields.get("source_path"),
                      "followups": _open_followups(moved["notes"]),
                      "notes": _history(moved["notes"], host)})
    Path(context).write_text(json.dumps(found, indent=1))
    print(len(found))


# The note kinds that block an acknowledge, each with the flag that resolves
# it: pack sd:11276 renames followup to action, with no alias; both are read
# so the job works on either side of that change.
RESOLVE = {"followup": "--resolve-followups", "action": "--resolve-actions"}


def _open_followups(notes):
    return [{"id": n["id"], "kind": n["kind"], "body": n["body"][:2000], "session": n.get("session")}
            for n in notes if n["kind"] in RESOLVE and not n.get("resolved_at")]


def _history(notes, host):
    """Every earlier note but this job's claims and releases, oldest first.

    The model reads them so it does not re-ask a finding a note settled
    (sd:8374).
    """
    return [{"id": n["id"], "kind": n["kind"], "session": n.get("session"), "body": n["body"][:2000],
             "resolved": bool(n.get("resolved_at"))} for n in notes
            if not is_claim(n, host) and "claim released" not in n["body"]]


def _release_one(binary, host, row, reason):
    """Release one claim. True: a release note went in; False: nothing held.

    The claim is still held while this job's latest note on the alert is
    its claim; a pending row whose note never landed holds nothing. An
    outage raises, and the caller keeps the row.
    """
    ours = [n for n in show(binary, row[0])["notes"] if is_ours(n, host)]
    if not ours or not is_claim(ours[-1], host):
        return False
    sd(binary, "task", "note", row[0], f"{mine(host)}: {reason}; claim released.")
    return True


def _settle_claims(binary, claims, each):
    """Run `each(row)` over the claims; drop a row only when it returns."""
    rows, failed = _claims(claims), 0
    for row in list(rows):
        try:
            each(row)
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            failed += 1
            print(f"night-triage: sd:{row[0]}: claim kept: {error}", file=sys.stderr)
            continue
        rows.remove(row)
        _write_claims(claims, rows)
    if not rows:
        Path(claims).unlink(missing_ok=True)
    return 1 if failed else 0


def release(binary, host, claims):
    """Release every claim still held, as an earlier or this run left it."""
    return _settle_claims(binary, claims,
                          lambda row: _release_one(binary, host, row, "the run that claimed it did not finish"))


def _reply(text):
    decoder, start = json.JSONDecoder(), text.find("{")
    while start >= 0:
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict) and isinstance(value.get("alerts"), list):
            # An id that is no int or text keys nothing, and true would key
            # alert 1: either answers no alert.
            return {entry["id"]: entry for entry in value["alerts"]
                    if isinstance(entry, dict) and isinstance(entry.get("id"), (int, str))
                    and not isinstance(entry["id"], bool)}
        start = text.find("{", start + 1)
    raise Refused("the reply holds no object with an `alerts` list")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def verdict(alert, entry, host):
    """The note for one alert, and what follows it: True acknowledges, PARK parks."""
    if not entry:
        return f"{WHO} on {host}: not settled: the run gave no answer for this alert.", False
    outcome, summary = entry.get("outcome"), _text(entry.get("summary"))
    on = _wait_date(_text(entry.get("on"))) if outcome == "waiting" else None
    people = [f"#{f['id']} ({f.get('session') or 'unknown'})" for f in alert.get("followups") or []
              if f.get("session") != INGEST_SESSION]
    job = _text(alert.get("job"))
    if on and people:
        # A park hides the alert; a followup a person wrote stays in view
        # (sd:9243 lane review).
        return (f"{WHO} on {host}: not parked: followups a person wrote stay in view: "
                f"{', '.join(people)}. Reported wait: {summary or '(none)'}"), False
    if on and _text(entry.get("run")) != job:
        # A report that names no job cannot vouch for the wait (sd:9243
        # lane review), so it stays in view.
        return (f"{WHO} on {host}: not parked: the wait names {_text(entry.get('run')) or '(none)'}, "
                f"not this alert's job {job or '(none: the report names no job)'}. "
                f"Reported: {summary or '(none)'}"), False
    if on and _text(entry.get("run")) and summary:
        # The note carries YYYY-MM-DD whatever spelling the answer used:
        # WAITS reads only that, and an unread wait never wakes.
        return (f"{WHO} on {host}: waits until {on.isoformat()} on {_text(entry['run'])}: {summary}; "
                f"parked until then (runs: {alert.get('runs', 1)})."), PARK
    if outcome == "fixed":
        # The reply is the model's: a field of another type is no answer.
        evidence = entry.get("evidence") if isinstance(entry.get("evidence"), list) else []
        evidence = [_text(line) for line in evidence if _text(line)]
        followups = entry.get("followups") if isinstance(entry.get("followups"), dict) else {}
        if people:
            return (f"{WHO} on {host}: not acknowledged: followups a person wrote need a fix or "
                    f"check they accept: {', '.join(people)}. Reported: {summary or '(none)'}"), False
        missing = [str(f["id"]) for f in alert["followups"] if not _text(followups.get(str(f["id"])))]
        if summary and evidence and not missing:
            lines = [f"{WHO} on {host} fixed it: {summary}", *(f"Evidence: {line}" for line in evidence)]
            lines += [f"Followup #{f['id']}: {_text(followups[str(f['id'])])}" for f in alert["followups"]]
            return "\n".join(lines), True
        why = (f"open followups without evidence: {', '.join('#' + m for m in missing)}" if missing
               else "a fix needs a summary and evidence")
        return f"{WHO} on {host}: not acknowledged: {why}. Reported: {summary or '(none)'}", False
    if outcome == "filed" and ITEM.match(_text(entry.get("item"))) and summary:
        return f"{WHO} on {host}: filed as {_text(entry['item'])}: {summary}", False
    if outcome == "operator" and _text(entry.get("action")) and _text(entry.get("why")):
        return (f"{WHO} on {host}: needs the operator: {_text(entry['action'])}\n"
                f"No tool can: {_text(entry['why'])}"), False
    return f"{WHO} on {host}: not settled: the answer was incomplete ({outcome!r}). {summary}", False


def _writers_since_claim(notes, host):
    """Sessions other than the ingest that wrote after this job's latest claim."""
    claims = [n["id"] for n in notes if is_claim(n, host)]
    after = [n for n in notes if claims and n["id"] > claims[-1]]
    return sorted({str(n.get("session") or "unknown") for n in _others(after, host)})


def apply(binary, host, claims, context, reply):
    """Settle each claimed alert: one note, then acknowledge a proven fix.

    Both writes carry `--if-revision`, so a writer between the read and a
    write refuses it rather than having its followup resolved unseen.
    """
    alerts = {str(a["id"]): a for a in json.loads(Path(context).read_text())}
    answers = _reply(Path(reply).read_text())

    def unchanged_since(item, revision):
        return show(binary, item)["revision"] == revision

    def settle(row):
        item, alert = row[0], alerts.get(row[0])
        if alert is None:  # the claim's answer was lost: give it back
            _release_one(binary, host, row, "the claim did not reach the run")
            return
        entry = answers.get(alert["id"]) or answers.get(str(alert["id"]))
        for _ in range(TRIES):
            current = show(binary, item)
            writers = _writers_since_claim(current["notes"], host)
            if writers:
                note, acknowledge = (f"{mine(host)}: not settled: {', '.join(writers)} wrote on it during "
                                     "the run; left to them; claim released."), False
            else:
                # Judge against the followups open now: a rerun that failed
                # again adds one, and the resolve flag would close it.
                opened = _open_followups(current["notes"])
                note, acknowledge = verdict(dict(alert, followups=opened), entry, host)
                if current["item"]["status"] != "planning":
                    acknowledge = False
            try:
                noted = json.loads(sd(binary, "task", "note", item, note, "--json",
                                      "--if-revision", current["revision"]))
                break
            except RuntimeError:
                if unchanged_since(item, current["revision"]):
                    raise  # an outage, not another writer
        else:
            raise RuntimeError(f"the report kept changing; not settled after {TRIES} reads")
        if acknowledge == PARK:
            # The park carries its own proof as its reason, on the revision
            # the wait note left: nothing lands between the two.
            try:
                sd(binary, "task", "edit", item, "--park", "--reason", park_reason(note, host),
                   "--if-revision", noted["revision"])
            except RuntimeError:
                if unchanged_since(item, noted["revision"]):
                    raise
                sd(binary, "task", "note", item, f"{mine(host)}: not parked: the report changed after "
                                                 "the note above; the next run settles it.")
            return
        if not acknowledge:
            return
        try:
            # Only the flag the open notes' kind needs: no pack parses both,
            # and with none open, none is needed. Mixed kinds pass both, and
            # the pack refuses the call.
            sd(binary, "reports", "acknowledge", item, "--if-revision", noted["revision"],
               *sorted({RESOLVE[f["kind"]] for f in opened}))
        except RuntimeError:
            if unchanged_since(item, noted["revision"]):
                raise
            sd(binary, "task", "note", item, f"{mine(host)}: not acknowledged: the report changed after "
                                             "the note above; the next run settles it.")

    return _settle_claims(binary, claims, settle)


def main(argv):
    verb, args = (argv[1], argv[2:]) if len(argv) > 1 else ("", [])
    try:
        if verb == "claim" and len(args) == 4:
            claim(*args)
        elif verb == "release" and len(args) == 3:
            return release(*args)
        elif verb == "apply" and len(args) == 5:
            return apply(*args)
        else:
            print(__doc__.split("Usage:")[1], file=sys.stderr)
            return 2
    except (Refused, RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(f"night-triage: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
