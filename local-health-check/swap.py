#!/usr/bin/env python3
"""Print why swap in use is a fault, or nothing when it is not one.

Swap over LIMIT_MB matters only when less than half of memory is free or
pages come back from swap: dead pages parked there cost nothing (ruling on
sd:14916, sd:15205). A reading that does not answer counts as a fault.
"""

import os
import re
import subprocess
import time

LIMIT_MB = 8192
MIN_FREE = 50


def reading(pattern, *command):
    """The number `pattern` captures in the command's output, or None."""
    try:
        out = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             universal_newlines=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(pattern, out, re.MULTILINE)
    return float(found.group(1)) if found else None


def swapins():
    return reading(r"^Swapins:\s*(\d+)", "vm_stat")


def why(wait):
    """What makes the swap in use a fault, or None."""
    free = reading(r"free percentage:\s*(\d+)%", "memory_pressure", "-Q")
    if free is None:
        return "free memory unreadable"
    if free < MIN_FREE:
        return f"{free:.0f}% of memory free"
    before = swapins()
    time.sleep(wait)
    after = swapins()
    if before is None or after is None:
        return "swapins unreadable"
    return f"{after - before:.0f} pages read back in {wait:.0f} s" if after != before else None


def main():
    # HEALTH_CHECK_SWAP_WAIT is a seam for tests, not a per-machine setting.
    wait = float(os.environ.get("HEALTH_CHECK_SWAP_WAIT", "30"))
    used = reading(r"used = ([0-9.]+)M", "sysctl", "-n", "vm.swapusage")
    if used is not None and used > LIMIT_MB:
        reason = why(wait)
        if reason:
            print(f"swap in use: {used:.0f}MB, {reason}")


if __name__ == "__main__":
    main()
