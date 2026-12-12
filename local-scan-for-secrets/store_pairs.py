#!/usr/bin/env python3
"""The local-secrets values Pass 2 and mask look for (sd:13543).

A secret moved from env.sh into the store has no export left to read, and
most carry no well-known prefix, so the pattern pass cannot see them. This
reads every registry name through local-secrets' reader (one `op inject`,
a Keychain read per keychain: ref) and prints `secret:<name>=<value>`
lines on stdout, which scan-for-secrets.sh keeps in S4S_PAIRS. Nothing is
written to disk or put on an argument list; a value env.sh already exports
(S4S_PAIRS on entry) is left out, as is one that cannot be a search line:
shorter than 12 characters, or holding a newline, a CR or a NUL. A value
holding a quote or a backslash stays: Pass 2 searches it raw and
JSON-escaped, and mask_files.py masks it as JSON holds it (sd:13543).

A store that does not read is no failure: the scan goes on with env.sh's
values and every store value that did read, and stderr names each name
that did not and why, never a value.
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
    """(name, ref) of each registry line, first line per name."""
    registry = sc.stc.root(env) / "secrets" / "secrets.list"
    if not registry.is_file():
        return []
    found, seen = [], set()
    try:
        text = registry.read_text(errors="replace")
    except OSError as error:
        raise Unread(f"{registry}: {error.strerror or error}") from None
    for line in text.splitlines():
        cols = line.split()
        if not cols or cols[0].startswith("#") or cols[0] in seen or not NAME.fullmatch(cols[0]):
            continue
        seen.add(cols[0])
        found.append((cols[0], cols[1] if len(cols) > 1 else "-"))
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
    values = sc.read_all(names, env, why)
    if values is not None:
        return values
    values, op_down = {}, False
    for name, ref in names:
        if op_down and not sc.ref_for(name, ref, env).startswith("keychain:"):
            print(f"local-secrets value not read: {name}: op did not answer for an earlier name", file=err)
            continue
        why = io.StringIO()
        got = sc.read_all([(name, ref)], env, why)
        if got is None:
            reason = " ".join(why.getvalue().split()).removesuffix("; nothing written") or "no reason given"
            # The diagnostic can quote the reference column, where a credential pasted by mistake would land in
            # the weekly scan's log (lane review of sd:13543): name the item, never the reference text.
            for text in {ref, sc.ref_for(name, ref, env)} - {"", None}:
                reason = reason.replace(text, "<reference>")
            op_down = op_down or any(word in reason for word in WHOLE)
            print(f"local-secrets value not read: {name}: {reason}", file=err)
            continue
        values.update(got)
    return values


def pairs(env, err) -> list[str]:
    try:
        names = registry_names(env)
    except Unread as error:
        print(f"local-secrets values not read: {error}", file=err)
        return []
    if not names:
        return []
    values = read_each(names, env, err)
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
        out.append(f"secret:{name}={value}")
    return out


def main() -> int:
    lines = pairs(dict(os.environ), sys.stderr)
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
