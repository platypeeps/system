#!/usr/bin/env python3
"""The local-secrets values Pass 2 and mask look for (sd:13543).

A secret moved from env.sh into the store has no export left to read, and
most carry no well-known prefix, so the pattern pass cannot see them. This
reads every registry name through local-secrets' reader (one `op inject`,
a Keychain read per keychain: ref) and prints `secret:<name>=<value>`
lines on stdout, which scan-for-secrets.sh keeps in S4S_PAIRS. Nothing is
written to disk or put on an argument list; a value env.sh already exports
(S4S_PAIRS on entry) is left out, as is one that cannot be a search line:
shorter than 12 characters, or holding a newline or a NUL.

A store that does not read is no failure: the scan goes on with env.sh's
values, and stderr names why, never a value.
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "local-secrets"))
import secrets_cache as sc  # noqa: E402

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def registry_names(env) -> list[tuple[str, str]]:
    """(name, ref) of each registry line, first line per name."""
    registry = sc.stc.root(env) / "secrets" / "secrets.list"
    if not registry.is_file():
        return []
    found, seen = [], set()
    for line in registry.read_text(errors="replace").splitlines():
        cols = line.split()
        if not cols or cols[0].startswith("#") or cols[0] in seen or not NAME.fullmatch(cols[0]):
            continue
        seen.add(cols[0])
        found.append((cols[0], cols[1] if len(cols) > 1 else "-"))
    return found


def pairs(env, err) -> list[str]:
    names = registry_names(env)
    if not names:
        return []
    why = io.StringIO()
    values = sc.read_all(names, env, why)
    if values is None:
        for line in why.getvalue().splitlines():
            print(f"local-secrets values not read: {line}", file=err)
        return []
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
