#!/usr/bin/env python3
"""Cron steps that call the pack's `sd`, kept out of inline job shell.

usage: sd_steps.py shadow-sync|skill-intake|fleet-drift|preview-copy|runner STEP...|calendars STEP...|help

  shadow-sync   `sd shadow sync --strict`; a run still locked out after
                sd's own wait retries up to SHADOW_SYNC_RETRIES times
                (default 4), SHADOW_SYNC_RETRY_WAIT seconds apart (default
                120): about 10 minutes in all (sd:8437, sd:8550). Any other
                failure fails at once with sd's exit code.
  skill-intake  `sd skill intake --review-watched --json` (system sd:13408).
                A pack without the flag logs one `skipped` line and exits
                0; a pack whose help fails fails the run. The verb exits 0
                when one repository's review fails, so its report is read:
                a failed entry, an unknown outcome or an unreadable report
                fails the run.
  fleet-drift   `sd fleet stamp --dry-run --json` (sd:16243). Prints one
                SD_REPORT_ATTENTION line with the repositories that lack
                part of the baseline and that the stamp can write; one it
                refuses is only logged. A failed dry run or an unreadable
                report fails the run.
  preview-copy  replace the preview dashboard's copy of the database,
                ~/.local/share/sd/preview.db, with the newest snapshot
                sd-db-backup wrote (sd:16406), by the pack's
                sd_db.preview_copy.refresh_copy. The snapshot root is
                SD_DB_BACKUP_DESTINATION as the sd-db-backup job file
                sets it, else the root its backup command names. With no
                <prefix>.sd-dashboard LaunchAgent that sets SD_PREVIEW, it
                logs one `skipped` line and exits 0. A failed refresh
                leaves the old copy and fails the run.
  runner STEP...
                run each step job in order through `cron-jobs.sh run`
                (sd:13527), each with its own log, lock and record. A step
                the cron stage does not want on this machine is skipped and
                named: its record, ~/.local/state/cron-jobs/wanted, holds
                the jobs it decided by profile, hub role and `!` line
                (sd:13704). With no usable record, every step with a job
                file runs and one with none is skipped and named. A step
                a `!name` line in this machine's <profile>.cron drops is
                skipped and named on every run, record or none. A failed
                step does not stop the next; the runner exits 1 when any
                failed, with one `SD_REPORT_ATTENTION: data safe, one step
                failed: <step>` line each. A step's own SD_REPORT_ lines
                stay out of the runner's log: the step's report files
                them. While a step it would run keeps a calendar of
                its own (not "manual") with its plist installed, the
                runner runs no step and prints one SD_REPORT_ATTENTION
                line naming each such file; the steps' calendars run.
  calendars STEP...
                print "<step> keeps its own calendar (<cal>) in <file>"
                for each step whose job file sets one, "<step> has no
                job file", or "<step> is unknown: <why>" (exit 3) for
                one that cannot be read; machine-setup's cron stage
                reads these to hold a runner and restore a calendar.

The pack is SD_PACK_ROOT, default ~/repos/platypeeps/sd-workflow, read
when the step runs: the job runs this after ~/.config/shell/env.sh.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.parsers.expat import ExpatError

HERE = Path(__file__).resolve().parent

#: A job name as cron-jobs.sh takes one: no path, no option.
JOB_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
# A profile name as machine-setup takes it: capitals, `_` and `.` too,
# but no slash and no leading dot, so it names a file in the profiles
# folder and nothing outside it (sd:14017).
PROFILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
#: Under HOME: one job name per line, written whole by machine-setup's
#: cron stage (stage_cron) when it could read every list it decides from.
WANTED = ".local/state/cron-jobs/wanted"

#: The outcomes `--review-watched` reports for a repository that is fine.
FINE = ("reviewed", "unchanged", "lost")


def sd_path(environ) -> str:
    root = environ.get("SD_PACK_ROOT") or os.path.join(
        environ.get("HOME", os.path.expanduser("~")), "repos/platypeeps/sd-workflow")
    return os.path.join(root, "bin", "sd")


def count(environ, name: str, default: int) -> int:
    """A nonnegative whole number from the environment; the default when unset."""
    raw = environ.get(name, "")
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit()):
        raise ValueError(f"{name}={raw!r} is not a whole number of 0 or more")
    return int(raw)


def shadow_sync(environ, run=subprocess.run, sleep=time.sleep) -> int:
    sd = sd_path(environ)
    pause = count(environ, "SHADOW_SYNC_RETRY_WAIT", 120)
    left = count(environ, "SHADOW_SYNC_RETRIES", 4)
    while True:
        done = run([sd, "shadow", "sync", "--strict"], stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        out = done.stdout.decode("utf-8", "replace")
        print(out, end="" if out.endswith("\n") or not out else "\n", flush=True)
        if done.returncode == 0:
            return 0
        if "database is locked" not in out or left <= 0:
            return done.returncode
        print(f"shadow sync: database is locked; retry in {pause}s, {left} left", flush=True)
        left -= 1
        sleep(pause)


def flat(value) -> str:
    """One line of at most 300 characters: a report field can carry newlines."""
    return " ".join(str(value or "").split())[:300]


def read_report(text: str) -> list[dict]:
    entries = json.loads(text)["reviewed"]
    if not isinstance(entries, list) or not all(isinstance(each, dict) for each in entries):
        raise TypeError("reviewed is not a list of objects")
    return entries


def skill_intake(environ, run=subprocess.run) -> int:
    sd = sd_path(environ)
    helped = run([sd, "skill", "intake", "--help"], stdout=subprocess.PIPE,
                 stdin=subprocess.DEVNULL)
    if helped.returncode != 0:
        print(f"failed: {sd} skill intake --help", file=sys.stderr)
        return 1
    if "--review-watched" not in helped.stdout.decode("utf-8", "replace"):
        print("skipped: the pack has no sd skill intake --review-watched (pack sd:13302)")
        return 0
    done = run([sd, "skill", "intake", "--review-watched", "--json"], stdout=subprocess.PIPE,
               stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        return done.returncode
    try:
        entries = read_report(done.stdout.decode("utf-8", "replace"))
    except (ValueError, LookupError, TypeError):
        print("failed: unreadable --review-watched report", file=sys.stderr)
        return 1
    bad = 0
    for each in entries:
        outcome = each.get("outcome")
        bad += outcome not in FINE
        print(flat(each.get("url")), flat(outcome), flat(each.get("why") or each.get("result")))
    if bad:
        print(f"failed: {bad} of {len(entries)} watched repositories", file=sys.stderr)
        return 1
    print(f"ok: {len(entries)} watched repositories")
    return 0


def read_stamp(text: str) -> list[dict]:
    repos = json.loads(text)["repos"]
    if not repos or not isinstance(repos, list):
        raise TypeError("repos is not a list with entries")
    for repo in repos:
        if not isinstance(repo["changes"], list) or not isinstance(repo["refused"], list):
            raise TypeError("changes or refused is not a list")
        repo["name"] = flat(repo["slug"] or repo["repo"])
        repo["paths"] = ", ".join(flat(change["path"]) for change in repo["changes"])
    return sorted(repos, key=lambda repo: repo["name"])


def fleet_drift(environ, run=subprocess.run) -> int:
    done = run([sd_path(environ), "fleet", "stamp", "--dry-run", "--json"],
               stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    # 3 says that one repository or more is refused, as each guest is.
    if done.returncode not in (0, 3):
        print(f"failed: sd fleet stamp --dry-run exited {done.returncode}", file=sys.stderr)
        return 1
    try:
        repos = read_stamp(done.stdout.decode("utf-8", "replace"))
    except (ValueError, LookupError, TypeError):
        print("failed: unreadable sd fleet stamp report", file=sys.stderr)
        return 1
    drifted = [repo for repo in repos if repo["changes"] and not repo["refused"]]
    for repo in repos:
        for reason in repo["refused"]:
            print(f"refused {repo['name']}: {flat(reason)}")
    for repo in drifted:
        print(f"{repo['name']}: {repo['paths']}")
    print(f"{len(repos)} repositories read, {len(drifted)} to stamp")
    if drifted:
        print("SD_REPORT_ATTENTION: these repositories lack part of the fleet baseline: "
              + ", ".join(repo["name"] for repo in drifted) + "; run `sd fleet stamp` in each checkout")
    return 0


def wanted_jobs(environ) -> set[str] | None:
    """The jobs the cron stage wants on this machine, from the record its
    last full run wrote; None when there is no usable record.

    Not the installed plists: a plist can be lost by a failed reinstall,
    and one stays for a job the profile dropped (sd:7335), so neither its
    presence nor its absence says what this machine runs (sd:13704)."""
    home = environ.get("HOME") or os.path.expanduser("~")
    try:
        text = (Path(home) / WANTED).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    return {line for line in text.split("\n") if JOB_NAME.fullmatch(line)} or None


def profile_drops(environ) -> set[str]:
    """The names the `!name` lines of this machine's <profile>.cron drop,
    read as machine-setup reads them (load_profile, profile_drops); none
    when no profile is recorded or its file cannot be read.

    Read on each run: the record changes only when the cron stage
    applies, so a `!` line added since went unheeded (sd:13704)."""
    home = environ.get("HOME") or os.path.expanduser("~")
    name = environ.get("MACHINE_SETUP_PROFILE", "")
    try:
        if not name:
            state = environ.get("MACHINE_SETUP_STATE") or os.path.join(home, ".config/machine-setup")
            name = Path(state, "profile").read_text(encoding="utf-8").split("\n", 1)[0].strip()
        folder = environ.get("MACHINE_SETUP_PROFILE_DIR") or os.path.join(
            environ.get("SYSTEM_TOOLS_CONFIG") or os.path.join(
                environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "system"),
            "machine-setup", "profiles")
        if not PROFILE_NAME.fullmatch(name):
            return set()
        text = Path(folder, f"{name}.cron").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return set()
    drops = set()
    for line in text.split("\n"):
        line = line.split("#", 1)[0].strip()
        if line.startswith("!") and line[1:].split():
            drops.add(line[1:].split()[0])
    return drops


#: Not a job file's calendar: a manual job runs only when started.
MANUAL = "manual"
#: Unknown: the job folders or the file's calendar could not be read.
UNKNOWN = object()


def job_file(step: str, run=subprocess.run):
    """The job file cron-jobs.sh runs for the step: the first in its
    folders' lookup order, as its job_file picks; None when no folder
    holds one; UNKNOWN when the folders cannot be asked."""
    try:
        asked = run(["sh", str(HERE / "cron-jobs.sh"), "dirs"], stdout=subprocess.PIPE,
                    stdin=subprocess.DEVNULL)
    except OSError:
        return UNKNOWN
    if asked.returncode != 0:
        return UNKNOWN
    for folder in asked.stdout.decode("utf-8", "surrogateescape").splitlines():
        if folder and Path(folder, f"{step}.job").is_file():
            return Path(folder, f"{step}.job")
    return None


def own_calendar(path: Path, run=subprocess.run, name: str = "JOB_SCHEDULE"):
    """The step file's JOB_SCHEDULE, or its `name`, loaded as cron-jobs.sh
    loads it (sourced, ROOT set); UNKNOWN when the file does not load or
    sets none."""
    try:
        done = run(["sh", "-c", '. "$1" >/dev/null 2>&1 || exit 1; printf %s "$' + name + '"',
                    "sh", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, env={**os.environ, "ROOT": str(HERE)}, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    value = done.stdout.decode("utf-8", "replace").strip()
    return value if done.returncode == 0 and value else UNKNOWN


def installed_agent(step: str, environ) -> str | None:
    """The step's label when its own plist is installed, at the path
    cron-jobs.sh install writes (plist_for):
    ~/Library/LaunchAgents/<prefix>.cron.<step>.plist, the prefix as
    st_label_prefix reads it. None when it cannot be told: the runner
    then runs the step rather than leave it to no agent."""
    home = environ.get("HOME") or os.path.expanduser("~")
    try:
        # Here, not at the top: the other steps need no lib/ beside them.
        if str(HERE.parent / "lib") not in sys.path:
            sys.path.insert(0, str(HERE.parent / "lib"))
        import system_tools_config
        prefix = system_tools_config.label_prefix(dict(environ))
        label = f"{prefix}.cron.{step}"
        return label if Path(home, "Library/LaunchAgents", f"{label}.plist").is_file() else None
    except (ImportError, OSError, ValueError, UnicodeError):
        return None


# launchctl print's exit for a label launchd does not hold ("could not
# find service"), as local-repo-sync's svc_state reads it.
NOT_LOADED = 113


def loaded_agent(label: str, run=subprocess.run) -> bool | None:
    """Whether launchd holds the label: a plist on disk that a failed
    bootstrap or a bootout left unloaded runs no calendar (sd:13920).
    False only on launchctl's own not-found exit; None when it gives no
    answer (a timeout, a signal, another exit, no launchctl). Unknown is
    no "not loaded": the step's calendar may still run it, and a second
    run of sd-db-backup pushes an older snapshot out (sd:14085)."""
    try:
        code = run(["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    return True if code == 0 else False if code == NOT_LOADED else None


def job_names(steps: list[str]) -> list[str]:
    bad = [step for step in steps if not JOB_NAME.fullmatch(step)]
    if not steps or bad:
        raise ValueError(f"runner needs job names, not {bad or 'none'}")
    return steps


def kept_calendar(step: str, path, run=subprocess.run, say=print) -> str | None:
    """"<step> keeps its own calendar (<cal>) in <file>" when the step's
    job file sets one other than manual; None for a manual, missing or
    unread one. An unread file runs nowhere: cron-jobs.sh loads it the
    same way and fails, so it holds no calendar beside a runner."""
    if not isinstance(path, Path):
        return None
    calendar = own_calendar(path, run)
    if calendar is UNKNOWN:
        say(f"cannot read the calendar of {step} in {path}; running it")
        return None
    if calendar == MANUAL:
        return None
    return f"{step} keeps its own calendar ({calendar}) in {path}"


def plan(environ, step: str, run=subprocess.run, say=print) -> tuple[bool, str | None]:
    """Whether the runner runs the step here, and the calendar it keeps,
    if its own plist is installed to run that calendar. `say` logs why."""
    # Read on each call: machine-setup-update is a step, and its cron
    # stage rewrites the record; a profile pull can add a `!` line.
    wanted = wanted_jobs(environ)
    if step in profile_drops(environ):
        say(f"skipped: {step} is dropped by `!{step}` in this machine's profile")
        return False, None
    path = job_file(step, run)
    if wanted is None:
        # No cron stage has applied here yet, or the machine is set up
        # by hand: a step with a job file is one it can run; one with
        # none it never ran, and the call would only fail (sd:13704).
        # Folders that cannot be asked are no licence to skip.
        if path is None:
            say(f"skipped: {step} has no job file here, and there is no record "
                f"of this machine's jobs (~/{WANTED})")
            return False, None
    elif step not in wanted:
        say(f"skipped: {step} is not one of this machine's jobs (~/{WANTED})")
        return False, None
    kept = kept_calendar(step, path, run, say)
    if kept:
        label = installed_agent(step, environ)
        if label is None:
            # A lost plist runs no calendar: left out, the step ran nowhere
            # (lead review, sd:13704).
            say(f"runs here: {step} has a calendar but no installed agent")
            kept = None
        else:
            loaded = loaded_agent(label, run)
            if loaded is False:
                say(f"runs here: {step} has a calendar but launchd has not loaded its agent")
                kept = None
            elif loaded is None:
                # The calendar guard holds: run beside a calendar that
                # may still fire, the step ran twice (sd:14085).
                kept = (kept.replace(" keeps ", " may keep ", 1)
                        + f": launchctl could not say whether {label} is loaded")
    return True, kept


def runner(environ, steps: list[str], run=subprocess.run) -> int:
    """Run the steps in order, or none of them while one keeps its own
    calendar: run beside it, a later step ran before the step it needs,
    and offsite-verify passed on a 36 h old snapshot (sd:13704 lane
    review). The steps' own calendars then run as before."""
    quiet = lambda line: None  # the loop below logs each step once
    kept = [k for _, k in (plan(environ, step, run, quiet) for step in job_names(steps)) if k]
    if kept:
        print("SD_REPORT_ATTENTION: this runner ran none of its steps: " + "; ".join(kept)
              + f'; set JOB_SCHEDULE="{MANUAL}" there to run them in order', flush=True)
        return 0
    rc = 0
    safe = []  # the failed steps that filed their own report; None once one filed none
    for step in steps:
        go, kept_now = plan(environ, step, run, lambda line: print(line, flush=True))
        if kept_now:
            # Changed mid-chain, as machine-setup-update may: never twice.
            print(f"SD_REPORT_ATTENTION: skipped: {kept_now}", flush=True)
            continue
        if not go:
            continue
        if wanted_jobs(environ) is None:
            print(f"no record of this machine's jobs (~/{WANTED}); running {step}, "
                  "which has a job file", flush=True)
        # `run` reads the job file and needs no plist. A file, not a pipe:
        # a daemon the step leaves behind would hold a pipe open.
        with tempfile.TemporaryFile() as out:
            failed = run(["sh", str(HERE / "cron-jobs.sh"), "run", step], stdin=subprocess.DEVNULL,
                         stdout=out, stderr=subprocess.STDOUT).returncode
            out.seek(0)
            kept = list(out)
        # The step's outcome line says a retry record or a report holds
        # its run: cron-jobs.sh saves the record before it prints the line,
        # and files the report from the step's own log. Its SD_REPORT_ lines stop here
        # then, or this runner files each finding a second time, and so do
        # its wrapper's `[<step>] ` lines: they hold a time, and the
        # runner's last error line quoted `[<step>] <time> FAILED rc=N`, a
        # new report each run (sd:15853). A wrapper line also follows
        # output with no last newline, so it is cut where it starts.
        # With no outcome line the step ended before its log (its lock is
        # held, or will not open) and filed nothing: its lines stay, the
        # only cause anywhere, and a failed one gets a second fixed line.
        mark = f"[{step}] ".encode()
        reported = any(re.search(re.escape(mark) + rb"\S+ (done|FAILED rc=\d+)$", line.rstrip(b"\n"))
                       for line in kept)
        if reported:
            cut = (line if mark not in line else line[:line.index(mark)] for line in kept)
            kept = [line if line.endswith(b"\n") else line + b"\n" for line in cut
                    if line and not line.startswith((b"SD_REPORT_", f"[.{step}.".encode()))]
        text = b"".join(kept).decode("utf-8", "replace")
        print(text, end="" if text.endswith("\n") or not text else "\n", flush=True)
        if failed:
            if not reported:
                safe = None
                print(f"SD_REPORT_ATTENTION: one step ended before it filed a report: {step}; "
                      "its lines are in the runner's log", flush=True)
            elif safe is not None:
                safe.append(step)
            rc = 1
    # The runner's own grade: it touched no data. A step's report carries
    # the step's grade and its push. A step that filed none (its lock
    # would not open, its wrapper was killed mid-run) sent no push either,
    # and cron-jobs.sh reads any data-safe line of a run as the run's
    # grade. So the lines wait for the last step, and one step with no
    # report leaves none: the runner's failure reads as at risk, and pushes.
    for step in safe or ():
        print(f"SD_REPORT_ATTENTION: data safe, one step failed: {step}", flush=True)
    return rc


def calendars(steps: list[str], run=subprocess.run) -> int:
    """For machine-setup's cron stage: one line per step that is not plainly
    manual. "<step> keeps its own calendar (<cal>) in <file>"; "<step> has
    no job file"; "<step> is unknown: <why>" for folders that cannot be
    listed or a file that does not load, which then exits 3. Silence is
    a manual step and nothing else (sd:13704 lead review)."""
    rc = 0
    for step in job_names(steps):
        path = job_file(step, run)
        if path is UNKNOWN:
            print(f"{step} is unknown: cannot list the job folders", flush=True)
            rc = 3
            continue
        if path is None:
            print(f"{step} has no job file", flush=True)
            continue
        calendar = own_calendar(path, run)
        if calendar is UNKNOWN:
            print(f"{step} is unknown: {path} does not load or sets no JOB_SCHEDULE", flush=True)
            rc = 3
        elif calendar != MANUAL:
            print(f"{step} keeps its own calendar ({calendar}) in {path}", flush=True)
    return rc


def preview_installed(home: Path) -> bool:
    """Whether a dashboard LaunchAgent here sets SD_PREVIEW, as the pack's
    `dashboard.sh install` writes it for a preview under its own prefix."""
    agents = home / "Library/LaunchAgents"
    for path in sorted(agents.iterdir()) if agents.is_dir() else ():
        if not path.name.endswith(".sd-dashboard.plist"):
            continue
        try:
            if plistlib.loads(path.read_bytes()).get("EnvironmentVariables", {}).get("SD_PREVIEW"):
                return True
        except (ExpatError, ValueError, AttributeError) as exc:
            raise ValueError(f"cannot read {path}: {exc}") from exc
    return False


def preview_copy(environ) -> int:
    if not preview_installed(Path.home()):
        print("skipped: no preview dashboard is installed here")
        return 0
    backup = job_file("sd-db-backup")
    root = own_calendar(backup, name="SD_DB_BACKUP_DESTINATION") if isinstance(backup, Path) else UNKNOWN
    if root is UNKNOWN and isinstance(backup, Path):
        # A copy whose change-me disk was replaced sets no variable: its
        # command names the root, quoted as the example writes it.
        command = own_calendar(backup, name="JOB_COMMAND")
        found = re.search(r'db backup --destination "([^"$`\\]+)"', command if command is not UNKNOWN else "")
        root = found[1] if found else UNKNOWN
    if root is UNKNOWN:
        raise ValueError("the sd-db-backup job file names no snapshot root; set SD_DB_BACKUP_DESTINATION there")
    pack = Path(sd_path(environ)).parent.parent
    # The pack's own Python: a compressed snapshot needs its 3.14 zstd.
    return subprocess.run([
        str(pack / ".venv/bin/python"), "-c",
        "import sys; from sd_db.preview_copy import refresh_copy; "
        "refresh_copy(sys.argv[2:], sys.argv[1], report=print)",
        str(Path.home() / ".local/share/sd/preview.db"), root],
        stdin=subprocess.DEVNULL, env={**environ, "PYTHONPATH": str(pack / "lib")}).returncode


STEPS = {"shadow-sync": shadow_sync, "skill-intake": skill_intake, "fleet-drift": fleet_drift,
         "preview-copy": preview_copy}


def main(argv: list[str], environ=os.environ) -> int:
    if argv and argv[0] in ("-h", "--help", "help"):
        print(__doc__.split("\n\n")[1])
        return 0
    if argv and argv[0] == "runner":
        call = lambda: runner(environ, argv[1:])
    elif argv and argv[0] == "calendars":
        call = lambda: calendars(argv[1:])
    elif len(argv) == 1 and argv[0] in STEPS:
        call = lambda: STEPS[argv[0]](environ)
    else:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 1
    try:
        return call()
    except (OSError, ValueError) as exc:
        print(f"failed: {argv[0]}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
