"""Exit 0 when a crash report's abort came from outside the process.

Python's faulthandler raises a SIGABRT again on itself after it prints the
stack, so the report names Python, not the timeout, as the sender (sd:15568).
The frame below `_sigtramp` is where the first signal arrived: `pthread_kill`
or `os_kill_impl` when the process aborted itself, any other code when another
process sent it. A report that cannot be read or judged raises: it counts.
"""

import json
import re
import sys


def reraised(report):
    end = report["termination"]
    if (end["namespace"], end["code"], end["byPid"]) != ("SIGNAL", 6, report["pid"]):
        return False
    frames = [f.get("symbol", "") for f in report["threads"][report["faultingThread"]]["frames"]]
    at = frames.index("faulthandler_fatal_error")
    interrupted = frames[frames.index("_sigtramp", at) + 1]
    return bool(interrupted) and not re.search("kill|abort|raise", interrupted)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as ips:
        next(ips)  # the one-line header
        sys.exit(0 if reraised(json.load(ips)) else 1)
