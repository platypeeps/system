#!/usr/bin/env python3
"""The rewrite half of `scan-for-secrets.sh mask`: NUL-ended file paths on stdin.

Your key values arrive in S4S_PAIRS (NAME=value lines) and the credential
patterns in S4S_PATTERNS, both through the environment, never argv or disk.
S4S_APPLY=1 rewrites; anything else is a dry run that exits 2 when there is
something to mask. A failed file search exits 1 in both.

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

JSON is decided per record, never per file (sd:13543): the whole text
when it parses as one JSON document, else each line that parses, and a last
line still being written after one that did. Parsing alone decides, so a
document behind a byte-order mark or a bare number is JSON, and a shell
history that opens with `[ -f x ]` is plain text. Any
other line is plain text and is masked raw.

A value is searched as one pattern that matches it however it is escaped
(`value_pattern`); in a record a match is the value only when it decodes
back to it, and every mask stays inside JSON strings, on escape boundaries: a raw match
on the tail of an escape (`\\n` then a value starting `n`), inside
`\\uXXXX` hex, in a number or across a quote would break the record. A
value match that does not fit one string is left and named with its offset
(`LEFT`), never cut, and fails the run. A pattern is tried string by
string: a match that would run past its string's end is tried again inside
that string (a PEM header with no END in its record masks as the header, and the
search goes on right after it, so a later complete key is still found;
one whose END sits in a later string of the record masks through it,
and one whose END sits in a later record is `LEFT` whole, header and all);
one that needs more than one string (`"Authorization": "Bearer ..."`) is
kept inside its record and masks its part of every string it covers. A
match no string holds any part of is `LEFT` too. Re-encoding a record would
change its length, so the encoded form is searched instead, and the mask
stays in place.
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


#: The two-character escapes JSON has, by the character each stands for.
SHORT = {'"': '"', "\\": "\\", "/": "/", "\b": "b", "\f": "f", "\n": "n", "\r": "r", "\t": "t"}
META = frozenset("\\.^$*+?()[]{}|")


#: The characters of a value the file search reads. grep ran out of memory
#: on the pattern of a 9,000-character value and the error hid every
#: value sent with it; a copy of this much of a value is a finding, and
#: the masker still matches the whole value.
SEARCH_CHARS = 256


def value_pattern(val: bytes, limit: int | None = None) -> bytes:
    """A regex for `val` in every way text can hold it: each character
    raw, as its two-character escape, or as `\\uXXXX` in either hex case
    (a surrogate pair past U+FFFF). A list of the forms known writers
    produce missed one more each review round (Go's `\\u003c` and
    `\\u2028`, Gson's `\\u003d`); any mix that decodes to the value is the
    value. Pass 2, the mask file list and the masker all read this one
    pattern, so it keeps to what ripgrep, `grep -E` and Python share:
    groups, alternation, bracket pairs and escaped punctuation. Escapes
    come first: where a backslash starts one, that reading is the JSON one."""
    def literal(text: str) -> str:
        return "".join("\\" + c if c in META else c for c in text)

    def hexed(unit: int) -> str:
        return "\\\\u" + "".join("[%s%s]" % (c, c.upper()) if c.isalpha() else c for c in "%04x" % unit)

    try:
        text = val.decode("utf-8")
    except UnicodeDecodeError:
        return re.escape(val[:limit])       # bytes no JSON string holds: raw only
    out = []
    for c in text[:limit]:
        code = ord(c)
        units = [code] if code < 0x10000 else [0xD800 + ((code - 0x10000) >> 10), 0xDC00 + ((code - 0x10000) & 0x3FF)]
        alts = ["\\\\" + literal(SHORT[c])] if c in SHORT else []
        alts += ["".join(hexed(u) for u in units), literal(c)]
        out.append("(" + "|".join(alts) + ")")
    return "".join(out).encode()


#: A JSON string's content: no raw quote, backslash or newline but in an
#: escape. A raw newline is never inside a string, so a broken line ends there.
STRING = re.compile(rb'"((?:[^"\\\n]|\\[^\n])*)"')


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


def parses(text: bytes) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def json_spans(data: bytes) -> list[tuple[int, int]]:
    """The byte spans read as JSON, in order: the whole text when it is one
    JSON document, else each line that parses, and a last line with no
    newline yet (a record being written) after a line that did."""
    # Parsing alone decides: a first-byte test sent a document behind a
    # byte-order mark, or a bare number, to plain text (sd:13543).
    if parses(data):
        return [(0, len(data))]
    spans, start = [], 0
    while start < len(data):
        newline = data.find(b"\n", start)
        end = len(data) if newline < 0 else newline
        line = data[start:end]
        if parses(line) or (newline < 0 and spans and line.lstrip()[:1] in (b"{", b"[")):
            spans.append((start, end))
        start = end + 1
    return spans


def span_of(spans: list[tuple[int, int]], at: int) -> tuple[int, int] | None:
    """The span that holds byte `at`, if any: a JSON span or a string region."""
    i = bisect.bisect_right(spans, (at, float("inf"))) - 1
    if i >= 0 and spans[i][0] <= at < spans[i][1]:
        return spans[i]
    return None


def fitted(data: bytes, regions, start: int, end: int) -> bool:
    """Whether [start, end) lies in one JSON string, on escape boundaries."""
    region = span_of(regions, start)
    return (region is not None and end <= region[1] and escape_start(data, start) == start
            and (end == region[1] or escape_start(data, end) == end))


def parts(data: bytes, regions, start: int, end: int) -> list[tuple[int, int]]:
    """The part of [start, end) inside each JSON string it covers, widened to
    whole escapes."""
    found = []
    i = max(bisect.bisect_right(regions, (start, float("inf"))) - 1, 0)
    while i < len(regions) and regions[i][0] < end:
        low, high = max(start, regions[i][0]), min(end, regions[i][1])
        if low < high:
            low = escape_start(data, low)
            at = escape_start(data, high)
            if high < regions[i][1] and at != high:
                high = min(regions[i][1], at + (6 if data[at + 1:at + 2] == b"u" else 2))
            found.append((low, high))
        i += 1
    return found


def decoded(raw: bytes) -> bytes | None:
    """The text `raw` stands for inside a JSON string, or None when no
    string holds it so (a raw quote, a broken escape)."""
    try:
        return json.loads(b'"' + raw + b'"').encode("utf-8", "surrogatepass")
    except ValueError:
        return None


def literal_spans(data: bytes, val: bytes, spans, regions, left: list) -> list[tuple[int, int]]:
    """Each span of `val` to mask, none overlapping, however it is escaped
    (`value_pattern`). In plain text every match is one. In a record a
    match is the value only when it decodes back to it: `\\n` then text is
    a newline escape, not a value that starts with a backslash (sd:13543).
    One that does not fit one string goes to `left`."""
    found: list[tuple[int, int]] = []
    missed: list[tuple[int, int]] = []
    pat, pos = re.compile(value_pattern(val)), 0
    while True:
        m = pat.search(data, pos)
        if m is None:
            break
        at, end = m.span()
        pos = at + 1
        if span_of(spans, at) is None or (decoded(data[at:end]) == val and fitted(data, regions, at, end)):
            found.append((at, end))
            pos = end
        elif decoded(data[at:end]) == val:
            missed.append((at, end))
    # A miss that a later match covers is no leftover. `found` is sorted
    # and disjoint, so the one span that can cover a miss is the last to
    # start at or before it: a search, not a scan per miss, which was
    # quadratic on a file of repeated copies (sd:13819).
    starts, have = [s for s, _ in found], set(left)
    for m in missed:
        i = bisect.bisect_right(starts, m[0]) - 1
        if m not in have and not (i >= 0 and m[0] < found[i][1]):
            have.add(m)
            left.append(m)
    return found


def cut_short(data: bytes, pat, start: int, got: int, end: int, left: list) -> bool:
    """Whether a PEM key is cut at a record edge: its body and END lie past
    `got`. Nothing of it is masked then, the header neither: the header is
    the one signature a later run finds the key by, so the whole key goes
    to `left` and every run fails until it is edited out. A second BEGIN
    before the END is a later key of its own, found by the search that
    goes on after the header."""
    if pat is not PEM or got >= end or b"-----BEGIN " in data[start + 1:end]:
        return False
    if (start, end) not in left:
        left.append((start, end))
    return True


def pattern_spans(data: bytes, pat, spans, regions, left: list) -> tuple[int, list[tuple[int, int]]]:
    """The matches of `pat` and the spans to mask for them. Plain text is
    matched up to the next record. In a record a match is tried inside its
    string first, then inside its record, and the search goes on where that
    match ended, never where a longer one would have."""
    count, found, pos = 0, [], 0
    while True:
        m = pat.search(data, pos)
        if m is None:
            return count, found
        start, end = m.span()
        pos = max(end, start + 1)
        if end == start:
            continue
        record = span_of(spans, start)
        if record is None:
            i = bisect.bisect_right(spans, (start, float("inf")))
            limit = spans[i][0] if i < len(spans) else len(data)
            m = m if end <= limit else pat.match(data, start, limit)
            if m is None or m.end() == start:
                pos = start + 1
                continue
            pos = m.end()
            if not cut_short(data, pat, start, m.end(), end, left):
                count += 1
                found.append((start, m.end()))
            continue
        region = span_of(regions, start)
        inner = None if region is None else (m if end <= region[1] else pat.match(data, start, region[1]))
        whole = m if end <= record[1] else pat.match(data, start, record[1])
        # A record match that reaches further (a PEM END in a later string)
        # wins over the header alone: main masked it whole (sd:13543).
        if inner is None or inner.end() == start or (whole is not None and whole.end() > inner.end()):
            inner = whole
        if inner is None or inner.end() == start:
            pos = start + 1
            continue
        pos = inner.end()
        cover = parts(data, regions, start, inner.end())
        if cover and cut_short(data, pat, start, inner.end(), end, left):
            continue
        if cover:
            count += 1
            found += cover
        elif inner.span() not in left:
            left.append(inner.span())


def masked(data: bytes, pairs, pats, json_aware: bool = False,
           left: list | None = None) -> tuple[bytes, int, int, list[tuple[int, int]]]:
    """Return the masked bytes, as long as `data`, the your-key count, the
    pattern count, and the sorted spans that changed, overlaps merged.
    `json_aware` reads each record of `json_spans` as JSON and keeps every
    mask there inside JSON strings; a match that does not fit goes to
    `left`. Without it, all of `data` is plain text. A mask adds no quote,
    backslash or newline, so the records and strings found first stay true."""
    left = [] if left is None else left
    records = json_spans(data) if json_aware else []
    regions = [m.span(1) for start, end in records for m in STRING.finditer(data, start, end)]
    new, count, spans = data, 0, []
    for name, val in pairs:
        if not val:
            continue
        found = literal_spans(new, val, records, regions, left)
        if found:
            buf = bytearray(new)
            for start, end in found:
                buf[start:end] = fit(b"<masked:$" + name.encode() + b">", end - start)
            new = bytes(buf)
            count += len(found)
            spans += found
    pcount = 0
    for pat in pats:
        matches, found = pattern_spans(new, pat, records, regions, left)
        buf = bytearray(new)
        for start, end in found:
            buf[start:end] = fit(MARK, end - start)
        new = bytes(buf)
        pcount += matches
        spans += found
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        elif end > start:
            merged.append((start, end))
    return new, count, pcount, merged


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
        new, count, pcount, spans = masked(data, pairs, pats, True, left)
        if not (count or pcount) or not apply:
            return Result(count, pcount, left)
        if not writable:
            raise WriteFailed("not writable; %d match(es) found, none masked" % (count + pcount))

        def stop(reason: str, left: list[tuple[int, int]]) -> WriteFailed:
            lines = ["    offset %d length %d" % (start, end - start) for start, end in left]
            return WriteFailed("%s; %d match span(s) not fully masked (a second run cannot find a"
                               " half-masked value; rotate its key):\n%s" % (reason, len(left), "\n".join(lines)))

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


def print_patterns() -> int:
    """`--patterns`: one `value_pattern` line for each stdin line, over its
    first SEARCH_CHARS characters. The value comes on stdin, never argv
    (sd:13543)."""
    for line in sys.stdin.buffer.read().split(b"\n"):
        if line:
            sys.stdout.buffer.write(value_pattern(line, SEARCH_CHARS) + b"\n")
    return 0


def redact(text: str, pairs, pats=()) -> str:
    """`text` with every form of each value masked, and each pattern match:
    a file path printed in a report can hold a value (review of sd:13543)
    or a credential no pair names (review of sd:13932)."""
    data = text.encode("utf-8", "surrogateescape")
    return masked(data, pairs, list(pats))[0].decode("utf-8", "surrogateescape")


def main() -> int:
    if sys.argv[1:] == ["--patterns"]:
        return print_patterns()
    pairs = parse_pairs(os.environ.get("S4S_PAIRS", ""))
    pats = parse_patterns(os.environ.get("S4S_PATTERNS", ""))
    if sys.argv[1:] == ["--redact"]:
        # The scan's report lines, each value and pattern match masked,
        # stdin to stdout: a file name can hold either (sd:14049).
        sys.stdout.write(redact(sys.stdin.read(), pairs, pats))
        return 0
    apply = os.environ.get("S4S_APPLY") == "1"

    def say(text: str, **kwargs) -> None:   # each line names a path
        print(redact(text, pairs, pats), **kwargs)

    def shown(path: str) -> str:   # one line, whatever the name holds
        name = redact(path, pairs, pats)
        return name if name.isprintable() else ascii(name)

    total = ptotal = files = 0
    # (path, reason) per failed file: the count line names each (sd:13932).
    failures: list[tuple[str, str]] = []
    listed = sys.stdin.buffer.read().split(b"\0")
    # A failed search ends its list with NUL, "/", NUL (sd:16826). "/" is no
    # file, and the record before it is empty or a name cut short: dropped.
    failed = listed.count(b"/")
    if failed:
        print("== INCOMPLETE: %d file search(es) failed, so a file that holds a key may be missing here;"
              " run mask again, and if it repeats look for a file or folder you cannot read" % failed)
    # Both searches can list a file, and a name can hold a newline (sd:16786).
    paths = sorted({os.fsdecode(path) for path, after in zip(listed, listed[1:])
                    if path not in (b"", b"/") and after != b"/"})
    if not paths:
        if not failed:
            print("nothing to mask — no target file contains your keys or known patterns")
        return 1 if failed else 0
    for path in paths:
        name = shown(path)
        try:
            result = mask_file(path, pairs, pats, apply)
        except OSError as e:
            say("  skip %s: %s" % (name, e), file=sys.stderr)
            continue
        except WriteFailed as e:
            say("  FAILED %s: %s" % (name, e), file=sys.stderr)
            failures.append((name, str(e).split("\n", 1)[0]))
            continue
        count, pcount = result.count, result.pcount
        if result.left:
            # Named by offset, never by text: the match is a secret.
            lines = ["    offset %d length %d" % (start, end - start) for start, end in sorted(result.left)]
            reason = "%d match(es) a mask would break the JSON at; edit or rotate" % len(result.left)
            say("  LEFT %s: %s:\n%s" % (name, reason, "\n".join(lines)), file=sys.stderr)
            failures.append((name, reason))
        if count or pcount:
            files += 1
            total += count
            ptotal += pcount
            say("  %s: %d your-key value(s), %d pattern match(es)" % (name, count, pcount))
    if apply:
        say("== masked %d your-key value(s) + %d pattern match(es) in %d file(s); %d failed"
            % (total, ptotal, files, len(failures)))
        for name, reason in failures:
            say("  failed %s: %s" % (name, reason))
        return 1 if failures or failed else 0
    say("== would mask %d your-key value(s) + %d pattern match(es) in %d file(s)"
        " (dry run; add --apply)" % (total, ptotal, files))
    if failed:
        return 1
    return 2 if (total or ptotal or failures) else 0


if __name__ == "__main__":
    sys.exit(main())
