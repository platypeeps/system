"""The last error line of a failed run, as a report finding.

    python3 -I last_error.py JOB LOG OFFSET EXIT

cron-jobs.sh runs this once a run failed, with OFFSET where the run's
own output starts in LOG and EXIT its exit code, and appends what it
prints to LOG. A failed run with no finding filed its alert as `job
exited 1` alone, and the reader opened the log to learn why (sd:14613).

It prints one `SD_REPORT_ATTENTION: last error line: <line>` line: the
run's last line that reads as an error, else its first line that says
it held back or did not finish, else its last line. A run that held
back prints its summary lines after the cause, and the first such line
is the cause; the rest follow from it (sd:14730). It prints
nothing when the run printed nothing. The fixed label keeps a job's own
text from reading as another mark, such as the data-safe grade. Exits 0
on any failure: a finding is help, never a reason to change the run's
outcome.

The runner's own text is never quoted: it holds pids, times, run ids
and, in a timeout's process tree, full command lines, so quoted it
leaked arguments and kept a repeat failure from folding into its open
report. It is known wherever it stands in a line, not only at its
start: output with no newline, or a control character, comes before it.

- A line is what ends in a newline, as the runner writes one; no other
  character splits one (`str.splitlines` cut a row at a form feed).
- Control characters become spaces before any pattern is tried.
- From a runner prefix (`[<job>] `, `[.<job>.<record>] `), a mark
  (`SD_REPORT_...: `) or a process tree row to the line's end is the
  runner's; only what stands before it on the line is the job's.
- A process tree row is known by its shape, not by the timeout line
  before it, which a window may have cut off.
- A window that starts inside a line drops that line.
- A run that ended with the runner's timeout code names its limit
  alone, read from the runner's line.
"""

import re
import sys

#: The most of the log's tail read: a run's last lines are near its end.
TAIL_BYTES = 1 << 20
#: The longest line a finding quotes, in characters.
MAX_LINE = 200
#: The code run_bounded exits with at the job's limit (breaker_record).
TIMEOUT_CODE = 124
ERROR = re.compile(r"error|fail|fatal|exception|traceback|denied|refused|cannot|can't"
                   r"|not found|no such|timed out|panic|\binvalid\b", re.IGNORECASE)
#: Words of a run that held back or stopped short, whole words only:
#: `withheld` is not a hold.
SOFT = re.compile(r"\b(?:held|incomplete)\b", re.IGNORECASE)
#: Terminal escapes, then every control and format character: a line
#: holds no newline, so none of them ends one.
CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
#: A row of run_bounded's process tree: two spaces, then the header or
#: `pid ppid pgid elapsed command`.
TREE_ROW = r"  PID PPID PGID ELAPSED COMMAND|  \d+ \d+ \d+ [\d:-]+(?: |$)"


def last_error(job, text, code):
    """The finding line for a run's output, or "" when it holds none."""
    name = re.escape(job)
    runner = re.compile(r"(?:\[(?:" + name + r"|\." + name + r"\.[^\]]*)\] |SD_REPORT_[A-Z_]+: |"
                        + TREE_ROW + r").*$")
    limit = re.compile(r"\[" + name + r"\] \S+ (timed out after \d+s \(JOB_TIMEOUT\))")
    lines = []
    for raw in text.split("\n"):
        line = CONTROL.sub(" ", raw)
        if code == TIMEOUT_CODE and (hit := limit.search(line)):
            return f"SD_REPORT_ATTENTION: last error line: {hit[1]}"
        line = runner.sub("", line).strip()
        if line:
            lines.append(line)
    if not lines:
        return ""
    line = next((line for line in reversed(lines) if ERROR.search(line)),
                next((line for line in lines if SOFT.search(line)), lines[-1]))
    if len(line) > MAX_LINE:
        line = line[:MAX_LINE - 3] + "..."
    return f"SD_REPORT_ATTENTION: last error line: {line}"


def read_run(path, offset):
    with open(path, "rb") as stream:
        size = stream.seek(0, 2)
        if offset > size:
            return ""
        start = max(offset, size - TAIL_BYTES)
        if start > offset:
            # The window starts inside the run: from the byte before it,
            # the first line read is cut or empty, and dropped either way.
            stream.seek(start - 1)
            stream.readline()
        else:
            stream.seek(start)
        return stream.read().decode("utf-8", errors="replace")


def main(argv):
    try:
        job, path, offset, code = argv[1], argv[2], int(argv[3]), int(argv[4])
        line = last_error(job, read_run(path, max(offset, 0)), code)
    except (IndexError, ValueError, OSError):
        return 0
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
