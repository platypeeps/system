"""What a snapshot's backup-manifest.json says, for sd-backup-publish.sh.

Everything is read from stdin, as launchd may refuse python a path on a
volume.

  run       manifest: print the run it names, its own top-level key alone,
            or "unknown"
  database  manifest: print "<sha256> <file>" for the database it names, in
            the form it names: `sd.db`, or `sd.db.zst` once compressed
  sums      manifest: print "<sha256>  ./<name>" for each file it names, as
            `shasum -c` reads it; nothing when an entry is none it can check
  differs   manifest, a NUL, then the folder's names, a folder's with one
            slash after it and a link's or special file's with two: print
            one line per name the two disagree on, nothing when they agree
              no plain file <name, quoted>
              twin <file>   the database's other form, raw or compressed
              lacks|extra <name, quoted>
              no usable manifest
  agrees    the local manifest, a NUL, then the NAS one; the argument is the
            size of the local database file: exit 0 only when both say the
            same of their run, the database's form apart, and a compressed
            form is one the pack restores
  unpacks   a raw database, and on fd 3 a compressed one: exit 0 only when
            the second unpacks to the bytes of the first, all of them

`differs` compares names, not contents. The names the pack's own check of a
moved copy passes over are passed over here, and no other: what a stopped
rsync left is named like an operator's own file (sd:16821).
"""

import json
import os
import re
import sys

MANIFEST = "backup-manifest.json"
#: sd_db.backup's RUNNER_LOCK and FINDER_METADATA.
IGNORED = re.compile(r"runner-journal/[0-9a-f]{32}\.lock|(?:.*/)?(?:\.DS_Store|\._[^/]*)")


def read(data):
    """The manifest object; None when it is none, or an object in it names a key twice: json keeps the last."""
    def once(pairs):
        return dict(pairs) if len(dict(pairs)) == len(pairs) else None
    try:
        # From bytes json also takes a byte order mark and UTF-16; the restore check reads plain UTF-8.
        manifest = json.loads(data.decode("utf-8"), object_pairs_hook=once)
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


def sums(manifest):
    """A line per file the manifest names, or none: a name that leaves the folder or breaks a line proves nothing."""
    if database(manifest) is None:
        return []
    lines = []
    for name, digest in manifest["entries"].items():
        if re.search(r"[\\\r\n]|\A/|(?:\A|/)\.\.(?:/|\Z)", name) or not (digest is None or matches("[0-9a-f]{64}", digest)):
            return []
        if digest and not IGNORED.fullmatch(name):
            lines.append(f"{digest}  ./{name}")
    return lines


def differs(manifest, listing):
    named = database(manifest)
    if named is None:
        return ["no usable manifest"]
    listed = {name if digest else f"{name}/" for name, digest in manifest["entries"].items()}
    found = {name.removeprefix("./") for name in listing.split("\n") if name} - {MANIFEST}
    # A link passes a hash check, yet its bytes are elsewhere.
    odd = {name for name in found if name.endswith("//")}
    lines = [f"no plain file {name[:-2]!r}" for name in sorted(odd)]
    for name in sorted(found - listed - odd):
        if name == named[1]:
            lines.append(f"twin {name}")
        elif not IGNORED.fullmatch(name):
            lines.append(f"extra {name!r}")
    return lines + [f"lacks {name!r}" for name in sorted(listed - found) if not IGNORED.fullmatch(name)]


def account(manifest):
    """All a manifest says of its run, the database as its raw digest, whatever form holds it."""
    stored, other, digest = database(manifest)
    form = {"compressed", "packed_size", "raw_sha256"} if "compressed" in manifest else set()
    said = {key: value for key, value in manifest.items() if key not in form}
    said["entries"] = {name: value for name, value in manifest["entries"].items() if name not in (stored, other)}
    # As text: to Python, true and 1.0 equal 1.
    return json.dumps([said, manifest.get("raw_sha256") if form else digest], sort_keys=True)


def agrees(local, held, size):
    if database(local) is None or database(held) is None:
        return False
    if "compressed" in local and (local["compressed"], str(local.get("packed_size"))) != ("zstd", size):
        return False
    return account(local) == account(held)


def unpacks(raw, packed):
    """Whether the zstd file `packed` unpacks to the bytes of `raw`, no fewer and no more."""
    from compression import zstd  # Python 3.14; with an older one the caller keeps the file
    try:
        with zstd.open(packed) as whole:
            while chunk := raw.read(1 << 20):
                if whole.read(len(chunk)) != chunk:
                    return False
            return not whole.read(1)
    except (zstd.ZstdError, EOFError):
        return False


def main(argv):
    if argv == ["unpacks"]:
        return 0 if unpacks(sys.stdin.buffer, os.fdopen(3, "rb")) else 1
    data, listing = sys.stdin.buffer.read(), b""
    if argv[:1] == ["agrees"] and len(argv) == 2:
        local, _, held = data.partition(b"\0")
        return 0 if agrees(read(local), read(held), argv[1]) else 1
    if argv == ["differs"]:
        data, _, listing = data.partition(b"\0")
    manifest = read(data)
    if argv == ["run"]:
        print(run_of(manifest))
    elif argv == ["database"] and (named := database(manifest)):
        print(named[2], named[0])
    elif argv == ["sums"]:
        sys.stdout.buffer.write(b"".join(os.fsencode(line) + b"\n" for line in sums(manifest)))
    elif argv == ["differs"]:
        sys.stdout.buffer.write(b"".join(os.fsencode(line) + b"\n" for line in differs(manifest, os.fsdecode(listing))))
    else:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
