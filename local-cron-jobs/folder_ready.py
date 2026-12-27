"""Wait until a job's folder answers a read.

    python3 folder_ready.py FOLDER

On some mornings macOS holds each read under a protected folder for about
20 s and then ends it with EINTR, "Interrupted system call". Python and most
tools do not try such a read again, so the job died on its first one: five
vault-autosave runs between 2026-12-07 and 2026-12-27 (sd:16059).
cron-jobs.sh runs this under a bound before a job starts, so the retry
repeats a read and never the job's own work.

Exits 0 once the folder answers. Any answer but EINTR counts, a refusal
too: the job's own `cd` or read reports that. It never gives up by itself;
the caller's bound ends it.
"""

import os
import sys
import time

#: Seconds between two tries.
PAUSE = 1


def read(folder):
    """The reads a job makes first: enter, name and list its folder."""
    os.chdir(folder)
    os.getcwd()
    with os.scandir(".") as entries:
        next(entries, None)


def wait(folder):
    said = False
    while True:
        try:
            return read(folder)
        except InterruptedError as exc:
            if not said:
                print(f"JOB_DIR {folder}: {exc.strerror}; trying again", file=sys.stderr, flush=True)
                said = True
            time.sleep(PAUSE)
        except OSError:
            return None


if __name__ == "__main__":
    wait(sys.argv[1])
