"""The tooling stage's roster check: Claude Code plugins and global skills.

Reads the roster lines of one kind on stdin, as `manifest plugin` or
`manifest skill` prints them, compares them with what HOME holds, and
prints rows the tooling stage acts on (sd:14732):

    plugin<TAB><plugin>@<marketplace><TAB><marketplace source or empty>
    plugin-local<TAB><plugin>@<marketplace><TAB><checkout><TAB><source or empty>
    skill<TAB><skill><TAB><source>
    remove-plugin<TAB><plugin>@<marketplace>
    remove-skill<TAB><skill><TAB>skills|aws

ask the stage to install one missing entry, or to remove one a `!` line
drops (sd:14742); an empty marketplace source means the marketplace is
here. Every other row is a report line, printed
as it is. An opt-in tool (OPT_IN) installs only where the profile's
.optional names it, read from AR_OPTIONAL, one name a line (sd:11296).

Roster lines:  plugin  `<plugin>@<marketplace> <marketplace source>`, and a
                       third word `local:<checkout>` installs it at local
                       scope in that checkout, `/` or `~/` (sd:14804)
               skill   `<skill> <source>`, the source `aws:<profile>` for
                       an AWS Agent Toolkit skill
The name comes first, so a `!name` line drops it as in every manifest.

EXTRA is a name no roster line gives, a rejected line included: a report,
but one the profile's `!name` lines (AR_DROPS, one a line) name is removed: a plugin Claude Code records, a skill the skills
lock or an .aws-skill-metadata file names. Other skills (the pack's, a
person's own) are never removed. With --no-extra (no roster file of the
kind) nothing held beyond the roster is reported.
"""

import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path

# Capped: a name is a path component, and a long one fails a stat.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
# A source goes on argv: no leading dash, no whitespace, printable ASCII.
SOURCE = re.compile(r"[A-Za-z0-9][\x21-\x7e]*\Z")
# The opt-in tools no machine gets unasked; README's `.optional` row.
OPT_IN = ("jev", "claude-mem")
# On every machine's roster, so never EXTRA.
ALWAYS = "claude-hud"
# AWS profiles a roster line may not install with (the auto-mode deny list).
AWS_REFUSED = re.compile(r"(default|admin-.*)\Z")
# A checkout: absolute or under ~/, printable ASCII, capped like PATH_MAX.
LOCAL = re.compile(r"local:(~|~/[\x21-\x7e]{0,1000}|/[\x21-\x7e]{0,1000})\Z")


def local_ok(word):
    """A `local:` word naming a normalized path: no `.`, `..` or `//`."""
    if not LOCAL.match(word):
        return False
    path = word[6:]
    path = "/" + path[2:] if path.startswith("~") else path
    return path == "/" or (posixpath.normpath(path) == path and not path.startswith("//"))


def shown(line):
    """A roster line safe to print on one row: escaped and cut short."""
    text = ascii(line)[1:-1]
    return text if len(text) <= 80 else text[:77] + "..."


def parse(kind, lines):
    """(entries, report): entries maps (name, where) to source, in roster
    order; where is a plugin line's `local:<checkout>` word, else empty."""
    entries, report, sources = {}, [], {}
    want = "<plugin>@<marketplace> <source> [local:<checkout>]" if kind == "plugin" else "<skill> <source>"
    for line in lines:
        words = line.split()
        where = words.pop() if kind == "plugin" and len(words) == 3 and local_ok(words[2]) else ""
        ok = len(words) == 2 and SOURCE.match(words[1])
        if ok and kind == "plugin":
            parts = words[0].split("@")
            ok = len(parts) == 2 and all(NAME.match(p) for p in parts)
        elif ok:
            ok = NAME.match(words[0]) and (not words[1].startswith("aws:") or NAME.match(words[1][4:]))
        if not ok:
            report.append(f"  DIFFERS {kind} roster line '{shown(line)}' is malformed; want '{want}'")
            continue
        name, source = words
        if kind == "skill" and source.startswith("aws:") and AWS_REFUSED.match(source[4:]):
            report.append(f"  DIFFERS skill {name}: profile {source[4:]} is refused; not installed")
            continue
        sources.setdefault(name, set()).add(source)
        entries.setdefault((name, where), source)
    if kind == "plugin":
        # One marketplace has one source; two lines that disagree name both.
        market = {}
        for name, _ in entries:
            market.setdefault(name.split("@")[1], set()).update(sources[name])
        for name in sources:
            if len(market[name.split("@")[1]]) > 1:
                sources[name] = market[name.split("@")[1]]
    for name in sources:
        if len(sources[name]) > 1:
            for key in [k for k in entries if k[0] == name]:
                del entries[key]
            report.append(f"  DIFFERS {kind} {name}: roster lines name two sources"
                          f" ({' '.join(sorted(sources[name]))}); not installed")
    return entries, report


def has_version(folder):
    try:
        return any(p.is_dir() and not p.name.startswith(".") for p in folder.iterdir())
    except OSError:
        return False


def gated(kind, name, short, opted):
    """A SKIP row when `short` is an opt-in tool the profile leaves off."""
    if short in OPT_IN and short not in opted:
        return f"  SKIP    {kind} {name}: opt-in; .optional does not name {short}"
    return None


def held_plugins(plugins_dir):
    """(`plugin@market`, where) pairs with a version folder in the cache
    that Claude Code also records, where empty at user scope and the
    projectPath at local scope; None when the record does not read.
    An uninstall edits the record and may leave the cache; a stale record
    may outlive the cache. With no record, the cache alone, at user scope."""
    try:
        cached = {f"{p.name}@{m.name}" for m in (plugins_dir / "cache").iterdir() if m.is_dir()
                  for p in m.iterdir() if has_version(p)}
    except OSError:
        cached = set()
    try:
        record = json.loads((plugins_dir / "installed_plugins.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {(name, "") for name in cached}
    except (OSError, ValueError):
        return None
    held = record.get("plugins") if isinstance(record, dict) else None
    if not isinstance(held, dict) or not all(isinstance(v, list) for v in held.values()):
        return None
    pairs = set()
    for name, installs in held.items():
        for i in installs:
            if name in cached and isinstance(i, dict) and i.get("scope") == "user":
                pairs.add((name, ""))
            elif name in cached and isinstance(i, dict) and i.get("scope") == "local" \
                    and isinstance(i.get("projectPath"), str):
                pairs.add((name, i["projectPath"]))
    return pairs


def checkout_of(where, home):
    """The folder a `local:` word names, `~` read as HOME."""
    path = where[6:]
    return str(home) + path[1:] if path.startswith("~") else path


def extra_line(kind, name, drops):
    """(the EXTRA line, whether to remove it): a `!` line drops a valid name."""
    if name in drops and all(NAME.match(p) for p in name.split("@")):
        return f"  EXTRA   {kind} {name}: a '!' line drops it; --apply removes it", True
    return f"  EXTRA   {kind} {shown(name)}: no roster line names it", False


def plugins(entries, home, opted, extra, drops, named):
    plugins_dir = home / ".claude/plugins"
    held = held_plugins(plugins_dir)
    if held is None:
        return ["  DIFFERS plugin record ~/.claude/plugins/installed_plugins.json does not read;"
                " plugins not checked"]
    rows = []
    for (name, where), source in entries.items():
        plugin, market = name.split("@")
        skip = gated("plugin", name, plugin, opted)
        if skip:
            rows.append(skip)
            continue
        checkout = checkout_of(where, home) if where else ""
        # The roster's own word: checked printable ASCII, never cut short.
        label = f"{name} {where}" if where else name
        if where and not checkout.isprintable():
            rows.append(f"  DIFFERS plugin {label}: HOME is not printable; not installed")
            continue
        if where and not os.path.isdir(checkout):
            rows.append(f"  SKIP    plugin {label}: no such checkout; not installed")
            continue
        # Claude Code records the folder it ran in, a link resolved.
        keys = {(name, checkout), (name, os.path.realpath(checkout))} if where else {(name, "")}
        if keys & held:
            rows.append(f"  ok      plugin {label}")
            continue
        rows.append(f"  MISSING plugin {label}")
        # Each row carries the source while the marketplace is absent: the
        # stage adds it once and holds the rest when the add fails.
        source = "" if (plugins_dir / "marketplaces" / market).is_dir() else source
        rows.append(f"plugin-local\t{name}\t{checkout}\t{source}" if where else f"plugin\t{name}\t{source}")
    if extra:
        held = sorted(name for name, where in held if not where)
        for name in held:
            plugin = name.split("@")[0]
            if name not in named and plugin != ALWAYS and plugin not in opted:
                line, remove = extra_line("plugin", name, drops)
                rows.append(line)
                if remove:
                    rows.append(f"remove-plugin\t{name}")
    return rows


def aws_held(skills_dir):
    """Skill folders the AWS Agent Toolkit installed."""
    try:
        return {d.name for d in skills_dir.iterdir() if (d / ".aws-skill-metadata").is_file()}
    except OSError:
        return set()


def skills(entries, home, opted, extra, drops, named):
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
    skills_dir = home / ".agents/skills"
    aws = aws_held(skills_dir)
    rows = []
    for (skill, _), source in entries.items():
        skip = gated("skill", skill, skill, opted)
        if skip:
            rows.append(skip)
            continue
        locked = held.get(skill, {}).get("source")
        if source.startswith("aws:"):
            here = skill in aws
        else:
            here = locked == source and (skills_dir / skill / "SKILL.md").is_file()
        if here:
            rows.append(f"  ok      skill {skill}")
            continue
        why = f"; the lock names {shown(str(locked))}" if locked not in (None, source) else ""
        rows.append(f"  MISSING skill {skill} from {source}{why}")
        rows.append(f"skill\t{skill}\t{source}")
    if extra:
        for skill in sorted(held) + sorted(aws - set(held)):
            if skill not in named and skill not in opted:
                line, remove = extra_line("skill", skill, drops)
                rows.append(line)
                if remove:
                    rows.append(f"remove-skill\t{skill}\t{'skills' if skill in held else 'aws'}")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kind", choices=("plugin", "skill"))
    ap.add_argument("--no-extra", action="store_true", help="report nothing held beyond the roster")
    args = ap.parse_args(argv)
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    entries, report = parse(args.kind, lines)
    home = Path(os.environ["HOME"])
    opted = {x.strip() for x in os.environ.get("AR_OPTIONAL", "").splitlines() if x.strip()}
    # A `!` line's name is its first word, as the manifest's drop reads it.
    drops = {x.split()[0] for x in os.environ.get("AR_DROPS", "").splitlines() if x.split()}
    # Every name a roster line gives, a rejected one too: it is DIFFERS, and
    # never EXTRA, so a refused override never removes what it names.
    named = {line.split()[0] for line in lines}
    if args.kind == "plugin":
        rows = plugins(entries, home, opted, not args.no_extra, drops, named)
    else:
        rows = skills(entries, home, opted, not args.no_extra, drops, named)
    print("\n".join(report + rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
