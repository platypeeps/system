"""What a snapshot's backup-manifest.json says, for sd-backup-publish.sh.

Everything is read from stdin, as launchd may refuse python a path on a
volume.

  run       manifest: print the run it names, its own top-level key alone,
            or "unknown"
  database  manifest: print "<sha256> <file>" for the database it names, in
            the form it names: `sd.db`, or `sd.db.zst` once compressed
  differs   manifest, a NUL, then the folder's `find . -mindepth 1`: print
            one line per name the two disagree on, nothing when they agree
              twin <file>   the database's other form, raw or compressed
              temp <file>   what a stopped rsync left of a listed file
              lacks|extra <name, quoted>
              no usable manifest

Names are compared, not contents. The names the pack's own check of a moved
copy passes over are passed over here (sd:16821).
"""

import json
import os
import re
import sys

MANIFEST = "backup-manifest.json"
#: sd_db.backup's RUNNER_LOCK and FINDER_METADATA.
IGNORED = re.compile(r"runner-journal/[0-9a-f]{32}\.lock|(?:.*/)?(?:\.DS_Store|\._[^/]*)")
#: rsync writes `.<name>.<random>` and renames it: 6 characters, openrsync 10.
TEMP = re.compile(r"(.*/)?\.([^/]+)\.[A-Za-z0-9]{6,10}")


def read(data):
    """The manifest object; None when it is none, or an object in it names a key twice: json keeps the last."""
    def once(pairs):
        return dict(pairs) if len(dict(pairs)) == len(pairs) else None
    try:
        manifest = json.loads(data, object_pairs_hook=once)
    except (ValueError, RecursionError):
        return None
    return manifest if isinstance(manifest, dict) else None


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def run_of(manifest):
    run = manifest.get("run_id") if manifest else None
    return run if matches("[0-9a-f]{32}", run) else "unknown"


def database(manifest):
    """(the database file the manifest names, its other form, its sha256), or None when it names none."""
    name, entries = (manifest or {}).get("database"), (manifest or {}).get("entries")
    # The shell joins this name to a folder and may remove it there.
    if not matches(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) or not isinstance(entries, dict):
        return None
    forms = [name, name + ".zst"]
    stored, other = reversed(forms) if "compressed" in manifest else forms
    return (stored, other, entries[stored]) if matches("[0-9a-f]{64}", entries.get(stored)) else None


def differs(manifest, listing):
    named = database(manifest)
    if named is None:
        return ["no usable manifest"]
    listed = set(manifest["entries"])
    found = {name.removeprefix("./") for name in listing.split("\n") if name} - {MANIFEST}
    lines = []
    for name in sorted(found - listed):
        temp = TEMP.fullmatch(name)
        if name == named[1]:
            lines.append(f"twin {name}")
        elif temp and (temp[1] or "") + temp[2] in {*listed, named[1], MANIFEST}:
            lines.append(f"temp {name}")
        elif not IGNORED.fullmatch(name):
            lines.append(f"extra {name!r}")
    return lines + [f"lacks {name!r}" for name in sorted(listed - found) if not IGNORED.fullmatch(name)]


def main(argv):
    data, _, listing = sys.stdin.buffer.read().partition(b"\0")
    manifest = read(data)
    if argv == ["run"]:
        print(run_of(manifest))
    elif argv == ["database"] and (named := database(manifest)):
        print(named[2], named[0])
    elif argv == ["differs"]:
        sys.stdout.buffer.write(b"".join(os.fsencode(line) + b"\n" for line in differs(manifest, os.fsdecode(listing))))
    else:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
