"""The tooling stage's roster check: Claude Code plugins and global skills.

Reads the roster lines of one kind on stdin, as `manifest plugin` or
`manifest skill` prints them, compares them with what HOME holds, and
prints rows the tooling stage acts on (sd:14732):

    plugin<TAB><plugin>@<marketplace><TAB><marketplace source or empty>
    skill<TAB><skill><TAB><source>

ask the stage to install one missing entry; an empty marketplace source
means the marketplace is here or an earlier row adds it. Every other row
is a report line, printed as it is.

Roster lines:  plugin  `<plugin>@<marketplace> <marketplace source>`
               skill   `<skill> <source>`
The name comes first, so a `!name` line drops it as in every manifest.

EXTRA is a report only: nothing here uninstalls. With --no-extra (no
roster file of the kind) nothing held beyond the roster is reported.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

# Capped: a name is a path component, and a long one fails a stat.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
# A source goes on argv: no leading dash, no whitespace, printable ASCII.
SOURCE = re.compile(r"[A-Za-z0-9][\x21-\x7e]*\Z")


def shown(line):
    """A roster line safe to print on one row: escaped and cut short."""
    text = ascii(line)[1:-1]
    return text if len(text) <= 80 else text[:77] + "..."


def parse(kind, lines):
    """(entries, report): entries maps name to source, in roster order."""
    entries, report, sources = {}, [], {}
    want = "<plugin>@<marketplace> <source>" if kind == "plugin" else "<skill> <source>"
    for line in lines:
        words = line.split()
        ok = len(words) == 2 and SOURCE.match(words[1])
        if ok and kind == "plugin":
            parts = words[0].split("@")
            ok = len(parts) == 2 and all(NAME.match(p) for p in parts)
        elif ok:
            ok = NAME.match(words[0])
        if not ok:
            report.append(f"  DIFFERS {kind} roster line '{shown(line)}' is malformed; want '{want}'")
            continue
        name, source = words
        sources.setdefault(name, set()).add(source)
        entries.setdefault(name, source)
    if kind == "plugin":
        # One marketplace has one source; two lines that disagree name both.
        market = {}
        for name in entries:
            market.setdefault(name.split("@")[1], set()).update(sources[name])
        for name in list(entries):
            if len(market[name.split("@")[1]]) > 1:
                sources[name] = market[name.split("@")[1]]
    for name in list(entries):
        if len(sources[name]) > 1:
            del entries[name]
            report.append(f"  DIFFERS {kind} {name}: roster lines name two sources"
                          f" ({' '.join(sorted(sources[name]))}); not installed")
    return entries, report


def has_version(folder):
    try:
        return any(p.is_dir() and not p.name.startswith(".") for p in folder.iterdir())
    except OSError:
        return False


def plugins(entries, home, named, extra):
    plugins_dir = home / ".claude/plugins"
    rows, adding = [], set()
    for name, source in entries.items():
        plugin, market = name.split("@")
        if has_version(plugins_dir / "cache" / market / plugin):
            rows.append(f"  ok      plugin {name}")
            continue
        rows.append(f"  MISSING plugin {name}")
        here = (plugins_dir / "marketplaces" / market).is_dir() or market in adding
        adding.add(market)
        rows.append(f"plugin\t{name}\t{'' if here else source}")
    if extra:
        cache = plugins_dir / "cache"
        held = []
        try:
            held = [(m.name, p.name) for m in cache.iterdir() if m.is_dir()
                    for p in m.iterdir() if has_version(p)]
        except OSError:
            pass
        for market, plugin in sorted(held):
            name = f"{plugin}@{market}"
            if name not in entries and plugin not in named:
                rows.append(f"  EXTRA   plugin {shown(name)}: no roster line names it")
    return rows


def skills(entries, home, extra):
    lock_path = home / ".agents/.skill-lock.json"
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        lock = {"skills": {}}
    except (OSError, ValueError):
        return ["  DIFFERS skill lock ~/.agents/.skill-lock.json does not read; skills not checked"]
    held = lock.get("skills") if isinstance(lock, dict) else None
    if not isinstance(held, dict) or not all(isinstance(v, dict) for v in held.values()):
        return ["  DIFFERS skill lock ~/.agents/.skill-lock.json has no skills object; skills not checked"]
    rows = []
    for skill, source in entries.items():
        locked = held.get(skill, {}).get("source")
        if locked == source and (home / ".agents/skills" / skill / "SKILL.md").is_file():
            rows.append(f"  ok      skill {skill}")
            continue
        why = f"; the lock names {shown(str(locked))}" if locked not in (None, source) else ""
        rows.append(f"  MISSING skill {skill} from {source}{why}")
        rows.append(f"skill\t{skill}\t{source}")
    if extra:
        for skill in sorted(held):
            if skill not in entries:
                rows.append(f"  EXTRA   skill {shown(skill)}: no roster line names it")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kind", choices=("plugin", "skill"))
    ap.add_argument("--named", action="append", default=[],
                    help="a plugin name held beyond the roster that is not EXTRA")
    ap.add_argument("--no-extra", action="store_true", help="report nothing held beyond the roster")
    args = ap.parse_args(argv)
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    entries, report = parse(args.kind, lines)
    home = Path(os.environ["HOME"])
    if args.kind == "plugin":
        rows = plugins(entries, home, set(args.named), not args.no_extra)
    else:
        rows = skills(entries, home, not args.no_extra)
    print("\n".join(report + rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
