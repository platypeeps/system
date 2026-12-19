#!/usr/bin/env python3
"""Add the prod ports `sdm status` lists to readonly-targets.json (sd:14800).

readonly_guard.py keeps commands on the `ports` of
`<config>/machine-setup/readonly-targets.json` to reads. sdm gives each
resource its own local port, so a new prod resource stays unguarded until
the list names its port. The tooling stage runs this on every
`machine-setup.sh update`; with `--apply` it adds to the `ports` key alone,
atomically, the port of each resource whose name holds `prod` as a whole
word (split on `.`, `-` and `_`, as the `*.prod.*` globs read). It never
drops a port: one sdm does not list may be the operator's own.

A row is a resource name, then words, one of them its local address
(`127.0.0.1:10342` or `localhost:10342`); any other line is skipped.

A bad read keeps the file as is, so the guard never shrinks on one: no sdm,
signed out (exit 9), any other exit, a timeout, or no prod row. A file that
is not valid targets JSON is reported and left alone.

Usage: sdm_ports.py <readonly-targets.json> [--apply]
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from readonly_guard import validate  # the guard's own shape check

ADDRESS = re.compile(r"(?:127\.0\.0\.1|localhost):(\d{1,5})")
TIMEOUT = 60
LABEL = "readonly-targets ports"


def prod_ports(text):
    """The sorted local ports of the prod-named resources TEXT lists."""
    ports = set()
    for line in text.splitlines():
        words = line.split()
        if len(words) < 2 or "prod" not in re.split(r"[.\-_]", words[0].lower()):
            continue
        port = next((int(m.group(1)) for w in words[1:] if (m := ADDRESS.fullmatch(w))), 0)
        if 1 <= port <= 65535:
            ports.add(port)
    return sorted(ports)


def sdm_status():
    """`sdm status` output, or (None, why) when it gave no good read."""
    try:
        r = subprocess.run(["sdm", "status"], capture_output=True, text=True, errors="replace",
                           stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    except FileNotFoundError:
        return None, "no sdm"
    except subprocess.TimeoutExpired:
        return None, f"sdm status took over {TIMEOUT} s"
    except OSError as error:
        return None, f"sdm status did not run ({error})"
    if r.returncode == 9:
        return None, "sdm signed out"
    if r.returncode:
        return None, f"sdm status exited {r.returncode}"
    return r.stdout, None


def write_atomic(path, data):
    """Replace PATH's file with DATA as JSON, keeping its mode."""
    real = Path(os.path.realpath(path))  # a link keeps pointing at the rewritten file
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, real.stat().st_mode & 0o7777)
        os.replace(tmp, real)
    except BaseException:
        os.unlink(tmp)
        raise


def refresh(path, apply, status=sdm_status):
    """Print one stage line for PATH; rewrite its ports when APPLY. Returns the exit code."""
    text, why = status()
    if text is None:
        print(f"  SKIP    {LABEL}: {why}; kept as is")
        return 0
    want = prod_ports(text)
    if not want:
        print(f"  SKIP    {LABEL}: no prod resource in sdm status; kept as is")
        return 0
    try:
        data = json.loads(Path(path).read_text())
        validate(data)
    except (OSError, ValueError, RecursionError) as error:
        print(f"  DIFFERS {LABEL}: {path} is not valid ({str(error)[:80]}); not rewritten")
        return 0
    # Add only: a port sdm does not list may be one the operator set by hand.
    have = set(data.get("ports", []))
    added = sorted(set(want) - have)
    if not added:
        print(f"  ok      {LABEL} ({len(want)} prod, {len(have)} listed, from sdm status)")
        return 0
    print(f"  DIFFERS {LABEL}: {len(added)} new prod port(s) (from sdm status)")
    if not apply:
        print(f"  [dry-run] add them to ports in {path}")
        return 0
    data["ports"] = sorted(have | set(want))
    try:
        write_atomic(path, data)
    except OSError as error:
        print(f"sdm_ports.py: cannot write {path} ({error})", file=sys.stderr)
        return 1  # the stage's note_failure prints the FAILED line
    return 0


def main(argv):
    if len(argv) not in (1, 2) or argv[1:] not in ([], ["--apply"]) or argv[0] in ("-h", "--help"):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    return refresh(argv[0], argv[1:] == ["--apply"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
