#!/usr/bin/env python3
"""The local-secrets values Pass 2 and mask look for (sd:13543).

A secret moved from env.sh into the store has no export left to read, and
most carry no well-known prefix, so the pattern pass cannot see them. This
reads every registry name through local-secrets' reader (one `op inject`,
a Keychain read per keychain: ref) and prints `secret:line-<N>=<value>`
lines on stdout, which scan-for-secrets.sh keeps in S4S_PAIRS. Nothing is
written to disk or put on an argument list; a value env.sh already exports
(S4S_PAIRS on entry) is left out, as is one that cannot be a search line:
shorter than 12 characters, or holding a newline, a CR or a NUL. A value
holding a quote or a backslash stays: Pass 2 searches it raw and
JSON-escaped, and mask_files.py masks it as JSON holds it (sd:13543).

An item that does not read is no failure: the scan goes on with env.sh's
values and every store value that did read, and stderr names each item
that did not and why, never a value. A registry that does not read, or
registered items none of which read (op down), exits 1: the scan then
searched no store value and must not pass as clean (sd:13819).

An item is named by its registry line (`secret:line-<N>`, `registry line
<N>`), never by its name or reference column: a credential pasted into
either would reach the weekly scan's log and every mask written in a file
(lane review of sd:13543).
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "local-secrets"))
import secrets_cache as sc

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def registry_names(env) -> list[tuple[str, str]]:
    """(name, ref, line number) of each registry line, first per name."""
    registry = sc.stc.root(env) / "secrets" / "secrets.list"
    if not registry.is_file():
        return []
    found, seen = [], set()
    try:
        text = registry.read_text(errors="replace")
    except OSError as error:
        raise Unread(f"{registry}: {error.strerror or error}") from None
    for number, line in enumerate(text.splitlines(), 1):
        cols = line.split()
        if not cols or cols[0].startswith("#") or cols[0] in seen or not NAME.fullmatch(cols[0]):
            continue
        seen.add(cols[0])
        found.append((cols[0], cols[1] if len(cols) > 1 else "-", number))
    return found


class Unread(Exception):
    """The registry itself did not read."""


#: read_all's words for a failure no single read can avoid: op cannot sign
#: in, or it timed out; reading the rest one by one would only wait again.
WHOLE = ("no terminal", "timed out")


def read_each(names, env, err) -> dict[str, bytes]:
    """Every value that reads. One batch first; when it fails, each name
    alone, so one missing or broken item costs that item only (review of
    sd:13543). Each name that does not read is named on `err`, never a
    value; after a failure no single read avoids, op is not asked again."""
    why = io.StringIO()
    values = sc.read_all([(name, ref) for name, ref, _ in names], env, why)
    if values is not None:
        return values
    values, op_down = {}, False
    for name, ref, number in names:
        if op_down and not sc.ref_for(name, ref, env).startswith("keychain:"):
            print(f"local-secrets value not read: registry line {number}: op did not answer for an earlier item",
                  file=err)
            continue
        why = io.StringIO()
        got = sc.read_all([(name, ref)], env, why)
        if got is None:
            reason = " ".join(why.getvalue().split()).removesuffix("; nothing written") or "no reason given"
            op_down = op_down or any(word in reason for word in WHOLE)
            # The reason can quote the name or reference column, where a credential pasted by mistake would land
            # in the weekly scan's log (lane review of sd:13543): name the registry line, never either column.
            reason = redact(reason, {sc.ref_for(name, ref, env): "<reference>", ref: "<reference>", name: "<name>"})
            print(f"local-secrets value not read: registry line {number}: {reason}", file=err)
            continue
        values.update(got)
    return values


def redact(reason: str, marks: dict[str, str]) -> str:
    """`reason` with each word that is exactly a key of `marks`, bare or
    in the punctuation read_all puts round it, replaced by its mark. Whole
    words only: a short name must not garble the rest of the reason."""
    words = []
    for word in reason.split():
        core = word.strip("():;,")
        if word in marks:
            word = marks[word]
        elif core in marks:
            word = word.replace(core, marks[core])
        words.append(word)
    return " ".join(words)


def pairs(env, err) -> tuple[list[str], bool]:
    """The pair lines, and whether the store read: False when the registry
    did not, or it names items and none of them read."""
    try:
        names = registry_names(env)
    except Unread as error:
        print(f"local-secrets values not read: {error}", file=err)
        return [], False
    if not names:
        return [], True
    values = read_each(names, env, err)
    if not values:
        print(f"local-secrets values not read: none of {len(names)} registered items read;"
              " no store value is searched", file=err)
        return [], False
    lines = {name: number for name, _, number in names}
    known = {line.split("=", 1)[1] for line in env.get("S4S_PAIRS", "").split("\n") if "=" in line}
    out = []
    for name, raw in values.items():
        try:
            value = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if len(value) < 12 or any(c in value for c in "\n\r\0") or value in known:
            continue
        known.add(value)
        out.append(f"secret:line-{lines[name]}={value}")
    return out, True


def main() -> int:
    lines, read = pairs(dict(os.environ), sys.stderr)
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0 if read else 1


if __name__ == "__main__":
    sys.exit(main())
