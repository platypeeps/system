"""The last error line of a failed run, as a report finding.

    python3 -I last_error.py JOB LOG OFFSET

cron-jobs.sh runs this once a run failed, with OFFSET where the run's
own output starts in LOG, and appends what it prints to LOG. A failed
run with no finding filed its alert as `job exited 1` alone, and the
reader opened the log to learn why (sd:14613).

It prints one `SD_REPORT_ATTENTION: last error line: <line>` line: the
run's last line that reads as an error, else its last line, without
the runner's own lines. It prints nothing when the run printed nothing.
A timeout names its limit alone: the runner's process tree after it
holds pids, times and full command lines, so quoted it leaked arguments
and kept a repeat failure from folding into its open report.
The fixed label keeps a job's own text from reading as another mark,
such as the data-safe grade. Exits 0 on any failure: a finding is help,
never a reason to change the run's outcome.
"""

import re
import sys

#: The most of the log's tail read: a run's last lines are near its end.
TAIL_BYTES = 1 << 20
#: The longest line a finding quotes, in characters.
MAX_LINE = 200
ERROR = re.compile(r"error|fail|fatal|exception|traceback|denied|refused|cannot|can't"
                   r"|not found|no such|timed out|panic", re.IGNORECASE)
CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x1f\x7f]")


def last_error(job, text):
    """The finding line for a run's output, or "" when it holds none."""
    # The runner's own lines start `[<job>] <time> `; one glued to output
    # with no newline ends it (`error[demo] ... FAILED rc=7`).
    own = re.compile(r"\[" + re.escape(job) + r"\] \d{4}-\d\d-\d\dT\S+ .*$")
    # Any other runner line: `[<job>] ` with no time, or a retry record's
    # file name, `[.<job>.unreported] `; each quotes run ids and offsets.
    runner = re.compile(r"\[(?:" + re.escape(job) + r"|\." + re.escape(job) + r"\.[^\]]*)\] ")
    timeout = re.compile(r"\[" + re.escape(job) + r"\] \S+ (timed out after \d+s \(JOB_TIMEOUT\))")
    lines = []
    for raw in text.splitlines():
        if limit := timeout.match(raw):
            return f"SD_REPORT_ATTENTION: last error line: {limit[1]}"
        if raw.startswith("SD_REPORT_") or runner.match(raw):
            continue
        line = own.sub("", CONTROL.sub(" ", raw)).strip()
        if line:
            lines.append(line)
    if not lines:
        return ""
    line = next((line for line in reversed(lines) if ERROR.search(line)), lines[-1])
    if len(line) > MAX_LINE:
        line = line[:MAX_LINE - 3] + "..."
    return f"SD_REPORT_ATTENTION: last error line: {line}"


def read_run(path, offset):
    with open(path, "rb") as stream:
        size = stream.seek(0, 2)
        if offset > size:
            return ""
        stream.seek(max(offset, size - TAIL_BYTES))
        return stream.read().decode("utf-8", errors="replace")


def main(argv):
    try:
        job, path, offset = argv[1], argv[2], int(argv[3])
        line = last_error(job, read_run(path, max(offset, 0)))
    except (IndexError, ValueError, OSError):
        return 0
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
