"""Wait until a job's folder answers a read.

    python3 folder_ready.py FOLDER
    python3 folder_ready.py --dialogs

On some mornings macOS holds each read under a protected folder for about
20 s and then ends it with EINTR, "Interrupted system call". Python and most
tools do not try such a read again, so the job died on its first one: five
vault-autosave runs between 2026-12-07 and 2026-12-27 (sd:16059).
cron-jobs.sh runs this under a bound before a job starts, so the retry
repeats a read and never the job's own work.

Exits 0 once the folder answers. Any answer but EINTR counts, a refusal
too: the job's own `cd` or read reports that. It never gives up by itself;
the caller's bound ends it.

--dialogs prints which access dialogs stand open on the screen, as
`UserNotificationCenter, CoreServicesUIAgent`, or nothing. Nothing under
launchd can answer one, and each read behind it waits: 17 jobs failed in
one night with 17 different errors (sd:16926). cron-jobs.sh asks once the
bound ended the wait, as a held read lets this process say nothing.
"""

import os
import subprocess
import sys
import time

#: Seconds between two tries.
PAUSE = 1
#: The programs that draw macOS's access dialogs.
DIALOGS = ("UserNotificationCenter", "CoreServicesUIAgent")
#: Prints the owner of each window on the screen (1: on-screen only). An
#: owner's name needs no Screen Recording grant; a window's title does.
OWNERS = """ObjC.import("CoreGraphics");
ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1, 0)))
  .map(w => w.kCGWindowOwnerName).join("\\n")"""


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


def dialogs():
    """The open access dialogs' programs; an unreadable list raises."""
    owners = subprocess.run(["osascript", "-l", "JavaScript", "-e", OWNERS], check=True,
                            stdout=subprocess.PIPE).stdout.decode(errors="replace").splitlines()
    return ", ".join(name for name in DIALOGS if name in owners)


if __name__ == "__main__":
    if sys.argv[1] == "--dialogs":
        print(dialogs())
    else:
        wait(sys.argv[1])
