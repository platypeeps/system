#!/usr/bin/env python3
"""The rewrite half of `scan-for-secrets.sh mask`: one file path per stdin line.

Your key values arrive in S4S_PAIRS (NAME=value lines) and the credential
patterns in S4S_PATTERNS, both through the environment, never argv or disk.
S4S_APPLY=1 rewrites; anything else is a dry run that exits 2 when there is
something to mask.

Besides your literal values, the well-known credential patterns are masked
too, with two adaptations: the URL-credentials class must not swallow quotes
or backslashes (it would corrupt JSONL), and PEM masking covers the whole
BEGIN..END block, not just the header line.

Every mask is as long as the bytes it replaces: `<masked:$NAME>` or
`<masked:pattern>`, padded with `*`, or all `*` when the match is shorter than
the label (sd:3042). The file length never changes, so mask writes each match
in place with one `pwrite` of its own span, on the same inode, and never
truncates. A session that appends while mask runs, through any descriptor,
keeps every byte: its writes land past the end mask read, which mask never
touches. Each span is read again just before its write. A span that changed,
or a failed or short write, stops the file, and mask prints the offset and
length of every match not yet fully written, because a half-masked value no
longer matches and the next run cannot find it. A failed fsync lists them
all. `git show 8aef46ba:docs/work/2026-10-08-mask-rewrite/design.md` has the failure table.

In a JSON file (a name holding `.json`, or text that opens with `{` or `[`)
a value is matched as a JSON writer holds it (`json_forms`, sd:13543), and
every mask stays inside one JSON string and starts and ends on an escape
boundary: a raw match on the tail of an escape (`\\n` then a value starting
`n`), inside `\\uXXXX` hex, in a number or across a quote would break the
record. A value match that does not fit is left and named with its offset
(`LEFT`), never cut, and fails the run; a pattern match is cut at the end of
its string, so it never reaches the next field or record, and one that
starts outside any string is left and named too. Re-encoding a
record would change its length, so the encoded form is searched instead,
and the mask stays in place.
"""

from __future__ import annotations

import bisect
import errno
import json
import os
import re
import sys
from typing import NamedTuple

PEM = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY(?: BLOCK)?-----"
    rb"(?:[\s\S]{0,10000}?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY(?: BLOCK)?-----)?"
)
MARK = b"<masked:pattern>"


class WriteFailed(Exception):
    """A file that holds a match and was not fully masked.
    Not an OSError, so the read-time skip in `main` does not swallow it."""


class Result(NamedTuple):
    count: int
    pcount: int
    left: list = []


def parse_pairs(text: str) -> list[tuple[str, bytes]]:
    pairs = []
    for line in text.split("\n"):
        if "=" in line:
            name, val = line.split("=", 1)
            pairs.append((name, val.encode()))
    return pairs


def parse_patterns(text: str) -> list[re.Pattern]:
    pats = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # A trailing "no letter or digit" boundary takes a character in ERE;
        # as a lookahead, the mask leaves that character alone (sd:4698).
        line = line.replace("([^A-Za-z0-9]|$)", "(?![A-Za-z0-9])")
        pats.append(PEM if "PRIVATE KEY" in line else re.compile(line.encode()))
    return pats


def fit(label: bytes, n: int) -> bytes:
    """`label` padded with `*` to `n` bytes, or `n` stars when it does not fit."""
    return label + b"*" * (n - len(label)) if n >= len(label) else b"*" * n


#: A `\\uXXXX` escape with its hex, after an even run of backslashes: an
#: escaped backslash followed by `u` is literal text, not an escape.
UNICODE_ESCAPE = re.compile(r"(?<!\\)((?:\\\\)*)\\u([0-9a-f]{4})")


def json_forms(val: bytes) -> list[bytes]:
    """`val` raw, then each way a JSON writer holds it: with and without
    ensure_ascii, `/` as `\\/`, and upper-case `\\u` hex. Pass 2, the mask
    file list and the masker all read this one list (sd:13543)."""
    forms = [val]
    try:
        text = val.decode("utf-8")
    except UnicodeDecodeError:
        return forms
    for ascii_only in (False, True):
        dumped = json.dumps(text, ensure_ascii=ascii_only)[1:-1]
        for form in (dumped, dumped.replace("/", "\\/")):
            upper = UNICODE_ESCAPE.sub(lambda m: m.group(1) + "\\u" + m.group(2).upper(), form)
            for each in (form, upper):
                if each.encode() not in forms:
                    forms.append(each.encode())
    return forms


#: A JSON string's content: no raw quote, backslash or newline but in an
#: escape. A raw newline is never inside a string, so a broken line ends there.
STRING = re.compile(rb'"((?:[^"\\\n]|\\[^\n])*)"')


def string_regions(data: bytes) -> list[tuple[int, int]]:
    """The content span of every JSON string in `data`, in order."""
    return [m.span(1) for m in STRING.finditer(data)]


def escape_start(data: bytes, i: int) -> int:
    """The start of the escape that covers byte `i`, or `i` when none does."""
    run = 0
    while i - run > 0 and data[i - run - 1] == 0x5C:
        run += 1
    if run % 2:
        return i - 1
    for back in range(2, 6):
        at = i - back
        if at >= 0 and data[at:at + 2] == b"\\u" and escape_start(data, at) == at:
            return at
    return i


def region_of(regions: list[tuple[int, int]], at: int) -> tuple[int, int] | None:
    """The string region that holds byte `at`, if any."""
    i = bisect.bisect_right(regions, (at, float("inf"))) - 1
    if i >= 0 and regions[i][0] <= at < regions[i][1]:
        return regions[i]
    return None


def fitted(data: bytes, regions, start: int, end: int, cut: bool) -> tuple[int, int] | None:
    """[start, end) inside one JSON string, both ends on escape boundaries;
    with `cut`, its end moved back until it fits. None when it cannot."""
    region = region_of(regions, start)
    if region is None or escape_start(data, start) != start:
        return None
    if end > region[1]:
        if not cut:
            return None
        end = region[1]
    if end < region[1] and escape_start(data, end) != end:
        if not cut:
            return None
        end = escape_start(data, end)
    return (start, end) if end > start else None


def literal_spans(data: bytes, val: bytes, regions, left: list) -> list[tuple[int, int]]:
    """Each span of `val` to mask, none overlapping; `regions` None reads the
    data as plain text. A JSON match that does not fit goes to `left`."""
    found: list[tuple[int, int]] = []
    missed: list[tuple[int, int]] = []
    for form in json_forms(val) if regions is not None else [val]:
        at = data.find(form)
        while at >= 0:
            end = at + len(form)
            if all(end <= s or at >= e for s, e in found):
                if regions is None or fitted(data, regions, at, end, cut=False):
                    found.append((at, end))
                    at = data.find(form, end)
                    continue
                missed.append((at, end))
            at = data.find(form, at + 1)
    # A miss that a later form's match covers is no leftover.
    left += [m for m in missed if m not in left and not any(s <= m[0] < e for s, e in found)]
    return sorted(found)


def masked(data: bytes, pairs, pats, json_aware: bool = False,
           left: list | None = None) -> tuple[bytes, int, int, list[tuple[int, int]]]:
    """Return the masked bytes, as long as `data`, the your-key count, the
    pattern count, and the sorted spans that changed, overlaps merged.
    `json_aware` keeps every mask inside one JSON string; each value match
    that does not fit goes to `left`. A mask adds no quote, backslash or
    newline, so the string regions found first stay true."""
    left = [] if left is None else left
    regions = string_regions(data) if json_aware else None
    new, count, spans = data, 0, []
    for name, val in pairs:
        if not val:
            continue
        found = literal_spans(new, val, regions, left)
        if found:
            buf = bytearray(new)
            for start, end in found:
                buf[start:end] = fit(b"<masked:$" + name.encode() + b">", end - start)
            new = bytes(buf)
            count += len(found)
            spans += found
    pcount = 0
    for pat in pats:
        found = [m.span() for m in pat.finditer(new)]
        if regions is not None:
            cut = [fitted(new, regions, s, e, cut=True) for s, e in found]
            left += [span for span, fits in zip(found, cut) if not fits and span not in left]
            found = [span for span in cut if span]
        buf = bytearray(new)
        for start, end in found:
            buf[start:end] = fit(MARK, end - start)
        new = bytes(buf)
        pcount += len(found)
        spans += found
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        elif end > start:
            merged.append((start, end))
    return new, count, pcount, merged


def is_json(path: str, data: bytes) -> bool:
    """A JSON or JSONL file: by a name holding `.json` (a rotated `.jsonl.1`
    too), or by text that opens with `{` or `[` (a state file, no suffix)."""
    return ".json" in os.path.basename(path) or data.lstrip()[:1] in (b"{", b"[")


def mask_file(path: str, pairs, pats, apply: bool) -> Result:
    """Mask one file in place, one pwrite per match span, without changing its length."""
    try:
        fd = os.open(path, os.O_RDWR if apply else os.O_RDONLY)
        writable = True
    except OSError as e:
        if not apply or e.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        fd, writable = os.open(path, os.O_RDONLY), False
    with os.fdopen(fd, "rb") as f:
        data = f.read()
        left: list = []
        new, count, pcount, spans = masked(data, pairs, pats, is_json(path, data), left)
        if not (count or pcount) or not apply:
            return Result(count, pcount, left)
        if not writable:
            raise WriteFailed("%s: not writable; %d match(es) found, none masked" % (path, count + pcount))

        def stop(reason: str, left: list[tuple[int, int]]) -> WriteFailed:
            lines = ["    offset %d length %d" % (start, end - start) for start, end in left]
            return WriteFailed("%s: %s; %d match span(s) not fully masked (a second run cannot find a"
                               " half-masked value; rotate its key):\n%s" % (path, reason, len(left), "\n".join(lines)))

        for i, (start, end) in enumerate(spans):
            try:
                if os.pread(fd, end - start, start) != data[start:end]:
                    raise stop("changed while it was masked", spans[i:])
                n = os.pwrite(fd, new[start:end], start)
            except OSError as e:
                raise stop(str(e), spans[i:]) from e
            if n != end - start:
                raise stop("short write, %d of %d bytes" % (n, end - start), spans[i:])
        try:
            os.fsync(fd)
        except OSError as e:
            raise stop("fsync: %s, nothing is known to be on disk" % e, spans) from e
    return Result(count, pcount, left)


def print_forms() -> int:
    """`--forms`: each stdin line's forms, one per line, on stdout. The value
    comes on stdin, never argv (sd:13543)."""
    for line in sys.stdin.buffer.read().split(b"\n"):
        for form in json_forms(line) if line else []:
            sys.stdout.buffer.write(form + b"\n")
    return 0


def main() -> int:
    if sys.argv[1:] == ["--forms"]:
        return print_forms()
    apply = os.environ.get("S4S_APPLY") == "1"
    pairs = parse_pairs(os.environ.get("S4S_PAIRS", ""))
    pats = parse_patterns(os.environ.get("S4S_PATTERNS", ""))
    total = ptotal = files = failed = 0
    for path in sys.stdin.read().splitlines():
        if not path:
            continue
        try:
            result = mask_file(path, pairs, pats, apply)
        except OSError as e:
            print("  skip %s: %s" % (path, e), file=sys.stderr)
            continue
        except WriteFailed as e:
            print("  FAILED %s" % e, file=sys.stderr)
            failed += 1
            continue
        count, pcount = result.count, result.pcount
        if result.left:
            # Named by offset, never by text: the match is a secret.
            lines = ["    offset %d length %d" % (start, end - start) for start, end in sorted(result.left)]
            print("  LEFT %s: %d match(es) a mask would break the JSON at; edit or rotate:\n%s"
                  % (path, len(result.left), "\n".join(lines)), file=sys.stderr)
            failed += 1
        if count or pcount:
            files += 1
            total += count
            ptotal += pcount
            print("  %s: %d your-key value(s), %d pattern match(es)" % (path, count, pcount))
    if apply:
        print("== masked %d your-key value(s) + %d pattern match(es) in %d file(s); %d failed"
              % (total, ptotal, files, failed))
        return 1 if failed else 0
    print("== would mask %d your-key value(s) + %d pattern match(es) in %d file(s)"
          " (dry run; add --apply)" % (total, ptotal, files))
    return 2 if (total or ptotal or failed) else 0


if __name__ == "__main__":
    sys.exit(main())
