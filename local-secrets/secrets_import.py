"""`secrets.sh import [--write]`: plaintext secrets in config files.

The dry run lists each one by file, line and name, with the secret name it
gets; `--write` moves the values of the tool .env files into 1Password and
rewrites their lines as `VAR=@secret:<name>` (sd:11641). Design and failure
table: docs/work/archive/2026-11/2026-11-30-secrets-one-reader/design.md.

No value is printed, and none goes on an argument list: `op` takes it on
stdin. Naming (ruling on sd:11641, sd:13896): `<tool>-<var>`, and a var
inside a `case` branch takes the branch label, `<tool>-<label>-<var>`;
env.sh takes the system from the var, `<system>-<label>-<purpose>`. A name still
holding two values stops the write before anything moves; equal values
share one secret, the first place's name, among the lines that move.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import system_tools_config as stc  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secrets_cache  # noqa: E402

# An access suffix (_RO, _RW, _ADMIN) ends a secret's name too (sd:13896).
SECRET_VAR = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|_KEY|_PAT|CREDENTIALS?)(_RO|_RW|_ADMIN)?$")
ASSIGN = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
# A value whose shell reading is its text: single quotes, double quotes
# with nothing that expands or escapes, or plain safe characters.
LITERAL = re.compile(r"""^(?:'([^']*)'|"([^"$`\\]*)"|([A-Za-z0-9_./:@+,%=-]+))(\s+#.*|\s*)$""")
# A later assignment on the same line: `A=1 B_TOKEN=x`, `A=1; B_TOKEN=x`.
LATER = re.compile(r"[\s;&|]+(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
#: A line `import --write shell` rewrote: `VAR="${__st_s_<name>-<missing>}"`,
#: <missing> the old `$__st_miss` mark, sd:13900's `${__st_u_VAR=}`, or
#: today's new_form.
SWITCHED = re.compile(r'^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)="\$\{(__st_s_[A-Za-z0-9_]+)-'
                      r'(\$__st_miss|\$\{__st_u_[A-Za-z0-9_]+=\}'
                      r'|\$\{__st_z##\*\[!\$\(\(__st_u_[A-Za-z0-9_]+=1\)\)\]\})\}"(\s+#.*|\s*)$')
CASE = re.compile(r"^\s*case\s.*\sin\s*$")
LABEL = re.compile(r"^\s*\(?([^()\s]+)\)\s*$")
ESAC = re.compile(r"^\s*esac\s*(;.*)?$")
OP_TIMEOUT = 120
# Tools whose .env a reader takes as text, so a reference would reach it
# unresolved (review of sd:11641). `--write` refuses them by name; one moves
# once its reader resolves through st_secret. Unknown readers elsewhere are
# why `--write` moves only the tools the operator names.
RAW_READERS = {
    "kev": "jev.sh sources it raw for KEV_API_KEY (local-jev/jev.sh)",
    "notify": "machine-setup reads it with read_env_file; the pack's read_env",
}


class Entry:
    def __init__(self, path, number, var, value, own, prefix, tail, in_scope):
        self.path, self.number, self.var, self.value = path, number, var, value
        self.own, self.prefix, self.tail, self.in_scope = own, prefix, tail, in_scope
        self.cached = None  # a switched line: the cache variable it reads
        self.secret = own
        self.moves = False
        self.kept = None  # why its file cannot be rewritten, or None

    @property
    def place(self):
        return f"{self.path}:{self.number}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9.-]+", "-", text.lower().replace("*", "default")).strip("-.")


def shell_env(env) -> Path:
    return Path(env.get("HOME") or os.path.expanduser("~")) / ".config/shell/env.sh"


def files(env: dict[str, str]) -> list[tuple[Path, str, bool]]:
    """Each config file as (path, tool, in scope), tool .env files first.
    In scope: `<config>/<tool>/.env`, neither it nor its folder a symlink."""
    root = stc.root(env)
    found: list[tuple[Path, str, bool]] = []
    for path in sorted(set(root.glob("*.env")) | set(root.glob("*/*.env"))):
        if not path.is_file():
            continue
        rel = path.relative_to(root).parts
        tool = rel[0] if len(rel) == 2 else re.sub(r"\.env$", "", rel[0])
        scope = (len(rel) == 2 and rel[1] == ".env" and not path.is_symlink()
                 and not path.parent.is_symlink())
        found.append((path, tool, scope))
    shell = shell_env(env).parent
    for path in [shell / "env.sh", *sorted(shell.glob("env.sh.bak-*"))]:
        if path.is_file():
            found.append((path, "shell", False))
    return sorted(found, key=lambda f: not f[2])


#: One line --write may rewrite or leave beside a rewrite: blank, a comment,
#: a `case "$VAR" in`, `label)`, `;;` or `esac` line,
#: or `[export ]VAR=` a single-quoted string, a double-quoted string with
#: only `$VAR`/`${VAR}` expansions, or bare safe characters and those
#: expansions; an optional trailing comment. Anything else can join lines
#: or hide an assignment inside another value (sd:11641 rounds 4-8).
_EXPAND = r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})"
_VALUE = (r"(?:'[^'\r]*'"
          r'|"(?:[^"$`\\\r]|' + _EXPAND + r')*"'
          r"|(?:[A-Za-z0-9_./:@+,%=~-]|" + _EXPAND + r")*)"
          r"(?:[ \t]+#[^\r]*)?[ \t]*")
PLAIN = re.compile(
    r"[ \t]*(?:#[^\r]*)?"
    r'|[ \t]*case[ \t]+"?' + _EXPAND + r'"?[ \t]+in[ \t]*'
    r"|[ \t]*\(?[A-Za-z0-9_.*|-]+\)[ \t]*|[ \t]*;;[ \t]*|[ \t]*esac[ \t]*"
    r"|[ \t]*(?:export[ \t]+)?[A-Za-z_][A-Za-z0-9_]*=" + _VALUE)
#: PLAIN's assignment alone: the one statement a physical line is, so
#: the shell runs it as that assignment or not at all (sd:14051).
PLAIN_SET = re.compile(r"([ \t]*(?:export[ \t]+)?)([A-Za-z_][A-Za-z0-9_]*)=(" + _VALUE + ")")
#: One test guarding PLAIN_SET on its line, `[ ... ] || NAME=""` or
#: `test ... && NAME=x` (sd:14092): the assignment runs only when the list
#: reaches it, and so does its mark. Quotes must pair and no `$(`, backtick,
#: `;`, `|`, `&` or redirect may hide another statement in the test.
_WORD = (r"(?:[^]'\"`\\\r;&|()<>$]|'[^'\r]*'|\"(?:[^\"`\\\r$]|" + _EXPAND + r")*\"|"
         + _EXPAND + ")*")
GUARDED = re.compile(r"([ \t]*(?:\[[ \t]" + _WORD + r"\]|test[ \t]" + _WORD + r")[ \t]*(?:&&|\|\|)[ \t]*)"
                     + PLAIN_SET.pattern)
HEREDOC = re.compile(r"""(?<!<)<<(?!<)-?[ \t]*["']?([A-Za-z_][A-Za-z0-9_]*)""")


def not_plain(text: str) -> str | None:
    """Why `text` is not all PLAIN lines, or None. --write rewrites physical
    lines, so a file it cannot read line by line is kept whole. An allow
    list, not a deny list: four review rounds each found a new construct
    that joins lines. A false match keeps a file; it never rewrites one."""
    for number, line in enumerate(text.split("\n"), 1):
        if not PLAIN.fullmatch(line):
            return f"line {number}: not a one-line assignment --write can read"
    return None


def reused(entries: list[Entry], text: str) -> str | None:
    """A secret another line expands: sourcing expands `$VAR` before
    references resolve, so that line would take the reference text
    (sd:11641 round 9)."""
    for e in entries:
        if re.search(r"\$\{?" + re.escape(e.var) + r"(?![A-Za-z0-9_])", text):
            return f"{e.var} is used as ${e.var} in this file"
    return None


def parse(path: Path, tool: str, in_scope: bool, text: str, out) -> list[Entry]:
    entries = []
    depth, label = 0, None
    for number, line in enumerate(text.split("\n"), 1):
        if CASE.match(line):
            depth += 1
            continue
        if ESAC.match(line):
            depth, label = max(depth - 1, 0), None
            continue
        if depth and LABEL.match(line):
            label = slug(LABEL.match(line).group(1))
            continue
        if line.strip() == ";;":
            label = None
            continue
        switched = SWITCHED.match(line) if tool == "shell" else None
        if switched:
            # A line an earlier --write shell rewrote: it moves again when
            # it still reads the old mark (__st_miss) or a shell-* name
            # (sd:13896 B3), its value read from the store (sd:13900).
            prefix, var, cached, form, tail = switched.groups()
            own = secret_name(tool, label, var)
            legacy = cached.startswith("__st_s_shell_") and secrets_cache.var(own) != cached
            # sd:13900's form stays: its marker works with today's foot,
            # and moving it again would read every name back (sd:14051).
            if form not in (new_form(var), f"${{__st_u_{var}=}}") or legacy:
                e = Entry(path, number, var, None, own, prefix, tail, in_scope)
                e.cached = cached
                entries.append(e)
            continue
        match = ASSIGN.match(line)
        # The dry run names a secret a later assignment on the line holds,
        # which ASSIGN alone missed (sd:11502); --write keeps such a file
        # whole (not_plain).
        if not line.lstrip().startswith("#"):
            for later in LATER.finditer(match.group(3) if match else line):
                if SECRET_VAR.search(later.group(1)):
                    print(f"{path}:{number} {later.group(1)} skipped: not the first"
                          " assignment on its line", file=out)
        if not match or not SECRET_VAR.search(match.group(2)):
            continue
        prefix, var, raw = match.groups()
        if raw.lstrip("'\"")[:1] in ("$", "`") or raw.startswith("@secret:"):
            continue  # computed, or already a reference: not plaintext
        literal = LITERAL.match(raw)
        if not literal:
            if raw.strip() and not raw.strip().startswith("#"):
                print(f"{path}:{number} {var} skipped: not a literal value", file=out)
            continue
        value = next(g for g in literal.groups()[:3] if g is not None)
        if value in ("", "change-me") or value.startswith("@secret:"):
            continue
        if var.startswith("OP_"):
            # A 1Password credential (a service account token may write
            # another vault) never goes into the runtime vault the read-only
            # account reads (sd:11683 round 6).
            continue
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            print(f"{path}:{number} {var} skipped: not UTF-8", file=out)
            continue
        own = secret_name(tool, label, var)
        entries.append(Entry(path, number, var, value, own, prefix, literal.group(4), in_scope))
    return entries


def secret_name(tool: str, label: str | None, var: str) -> str:
    """`<system>-<target>-<purpose>[-<access>]` (sd:13896): a tool's .env
    names its tool the system, `<tool>[-<label>]-<var>`; env.sh, which
    holds every system's keys, takes the system from the variable's first
    word, `EXAMPLE_SERVICE_KEY_RO` under `alpha-dev)` reading
    `example-alpha-dev-service-key-ro`. A case label is the target."""
    system, _, purpose = var.strip("_").partition("_")
    if tool != "shell" or not purpose:
        system, purpose = tool, var
    return slug("-".join(part for part in (system, label, purpose) if part))


def plan(env, out, tools: list[str] | None = None):
    """(entries, collisions, unreadable, texts) over every config file.

    One name stands for one value: collisions and shared names are worked
    out over the lines that move alone (`e.moves`: a tool .env that has no
    raw reader and, for `--write`, is named). A line that stays lends no
    name and hides no collision, so with no collision each name has one
    value and each value one name."""
    entries, unreadable, texts = [], [], {}
    for path, tool, in_scope in files(env):
        try:
            data = path.read_bytes()
        except OSError as err:
            print(f"UNREADABLE {path}: {err.strerror}", file=out)
            unreadable.append(path)
            continue
        texts[path] = data
        text = data.decode("utf-8", "surrogateescape")
        found = parse(path, tool, in_scope, text, out)
        reason = (not_plain(text) or reused(found, text)) if in_scope and found else None
        for e in found:
            e.kept = reason
        entries += found
    if tools == ["shell"]:
        unreadable += resolve_switched(entries, env, out)
    values: dict[str, set] = {}
    places: dict[str, list] = {}
    for e in entries:
        if e.value is None:
            continue  # a switched line the dry run names; it moves on --write shell
        tool = e.path.parent.name
        e.moves = (e.in_scope and tool not in RAW_READERS and not e.kept
                   and (tools is None or tool in tools))
        if tools == ["shell"]:
            # env.sh alone, never its copies; the switch's env -i check,
            # not a line parser, proves its rewrite (slice 4).
            e.moves = e.path == shell_env(env)
        if e.moves:
            values.setdefault(e.own, set()).add(e.value)
            places.setdefault(e.own, []).append(e.place)
    collisions = {name: places[name] for name, seen in values.items() if len(seen) > 1}
    first_name: dict[str, str] = {}
    for e in entries:
        if e.moves:
            e.secret = first_name.setdefault(e.value, e.own)
    return entries, collisions, unreadable, texts


def resolve_switched(entries, env, out) -> list[str]:
    """Each switched line's value, read through st_secret under the
    registry name its cache variable stands for, as a job reads it. A
    line whose name is not in the registry or does not read stops the
    write: its places are returned."""
    names = {secrets_cache.var(name): name for name, _ in secrets_cache.shell_names(env)}
    stops = []
    for e in entries:
        # Only env.sh moves; an env.sh.bak-* copy may name an item the
        # operator deleted since (review of sd:13900).
        if e.cached is None or e.path != shell_env(env):
            continue
        old = names.get(e.cached)
        e.value = read_as_job(old, env) if old else None
        if not e.value:
            print(f"UNREADABLE {e.place} {e.var}: {old or e.cached} does not read through"
                  " the registry; nothing written", file=out)
            e.value = None
            stops.append(e.place)
    return stops


def report(entries, collisions, out):
    first: dict[str, str] = {}
    for e in sorted(entries, key=lambda e: not e.moves):
        if e.cached is not None and e.value is None:
            print(f"{e.place} {e.var} -> {e.secret}  (switched: --write shell renames it"
                  f" from {e.cached})", file=out)
            continue
        note = f"  (same value as {first[e.value]})" if e.value in first else ""
        first.setdefault(e.value, e.place)
        only = "" if e.in_scope or e.moves else "  (listed only: --write shell moves env.sh)"
        tool = e.path.parent.name
        if e.in_scope and tool in RAW_READERS:
            only = f"  (kept: {RAW_READERS[tool]})"
        elif e.kept:
            only = f"  (kept: {e.kept})"
        elif e.in_scope and not e.moves:
            only = "  (stays: tool not named)"
        print(f"{e.place} {e.var} -> {e.secret}{note}{only}", file=out)
    for name, where in collisions.items():
        print(f"COLLISION {name}: two values at {' '.join(where)}; --write stops", file=out)


def op_titles(vault: str, env) -> list[str] | None:
    """Every item title in `vault`, or None when op cannot say: a failed
    lookup is no proof an item is absent, so it never leads to a create."""
    try:
        done = subprocess.run(["op", "item", "list", "--vault", vault, "--format", "json"],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=OP_TIMEOUT, check=False)
        items = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    # Every entry an object with a text title, or the listing proves
    # nothing: a skipped or crashing entry could hide the item (sd:11652).
    if not isinstance(items, list) or not all(
            isinstance(i, dict) and isinstance(i.get("title"), str) for i in items):
        return None
    return [i["title"] for i in items]


def op_read(ref: str, env) -> str | None:
    try:
        done = subprocess.run(["op", "read", "--no-newline", ref], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=OP_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def op_create(vault: str, name: str, value: str, env) -> str:
    """Store `value` as item `name`'s credential; "" on success, else why.
    The value goes to `op` on stdin in a JSON template, never as an argument.
    op's stderr is never shown: it may quote the template, the value in it
    escaped past any redaction."""
    item = {"title": name, "category": "API_CREDENTIAL",
            "fields": [{"id": "credential", "type": "CONCEALED", "label": "credential", "value": value}]}
    try:
        done = subprocess.run(["op", "item", "create", "--vault", vault, "--format", "json", "-"],
                              env=env, input=json.dumps(item), capture_output=True, text=True,
                              timeout=OP_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return f"op timed out after {OP_TIMEOUT} s"
    except OSError as err:
        return f"op did not run: {err.strerror}"
    return "" if done.returncode == 0 else f"op exited {done.returncode}"


def register(registry: Path, line: str) -> None:
    """Append one registry line in one write; the header comes with the file."""
    registry.parent.mkdir(parents=True, exist_ok=True)
    text = registry.read_text() if registry.is_file() else "# name ref used-by scope rotate-by\n"
    lead = "" if registry.is_file() else text
    if text and not text.endswith("\n"):
        lead = "\n"
    with registry.open("a") as out:
        out.write(lead + line + "\n")


def rewrite(path: Path, before: bytes, entries: list[Entry]) -> bool:
    """Rewrite the lines of `entries` as references. False when the file
    changed since it was read."""
    lines = before.decode("utf-8", "surrogateescape").split("\n")
    for e in entries:
        lines[e.number - 1] = f"{e.prefix}{e.var}=@secret:{e.secret}{e.tail}"
    return replace(path, before, "\n".join(lines).encode("utf-8", "surrogateescape"))


def replace(path: Path, before: bytes, data: bytes, verify=None) -> bool:
    """Put `data` in place of `before`: a temp file, then a rename, so a
    kill leaves the old file or the new one. False when the file changed
    since it was read. `verify(tmp)` may veto the rename by raising
    Refused; the file then stays."""
    if path.read_bytes() != before:
        return False
    # A fixed name: a rerun after a kill truncates and replaces the leftover.
    tmp = path.with_name(path.name + ".import-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        # A leftover tmp keeps its mode under O_CREAT; make it private before the data goes in.
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        if verify:
            verify(tmp)
        # Again just before the rename: an edit saved while the temp file
        # was written wins. A save inside the last microseconds can still
        # race; no rename-based writer closes that without the editor's
        # cooperation (sd:11641 round 7).
        if path.read_bytes() != before:
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


class Refused(Exception):
    """The switch's check found the new env.sh unequal; the message names
    variables, never values."""


#: What `import --write shell` puts around env.sh (slice 4): load the
#: cache `secrets.sh cache` fills, with xtrace off so no value reaches a
#: trace; an absent or unreadable cache loads nothing and prints nothing.
#: A name the cache lacks sets the marker `__st_u_<VAR>`, and the foot
#: unsets each marked variable: unset, never empty and never a stand-in
#: value (sd:13900), so a switched target selector keeps no other target's key.
_LOAD = """\
case $- in *v*) __st_vb=1 ;; *) __st_vb= ;; esac
set +v
case $- in *x*) __st_x=1 ;; *) __st_x= ;; esac
set +x
__st_c="$HOME/.local/state/system/secrets/shell-cache.enc"
%(miss)sif [ -r "$__st_c" ] && __st_t=$(security find-generic-password -s %(item)s -w 2>/dev/null |
    openssl %(cipher)s -d -pass stdin -in "$__st_c" 2>/dev/null); then
    case "$__st_t" in "__st_ok=1"*) eval "$__st_t" ;; esac
fi
"""
_PARAMS = {"item": secrets_cache.ITEM, "cipher": " ".join(secrets_cache.CIPHER)}
SHELL_HEAD = """\
# Secrets come from the cache `secrets.sh cache` fills (local-secrets,
# sd:11683); a missing cache leaves them unset. Xtrace and verbose stay
# off here: verbose would echo the eval's input, the whole cache.
""" + _LOAD % dict(_PARAMS, miss="__st_z=x\n")
#: The marker is the last word on the name: 1 from a switched line whose
#: name the cache lacks, 0 from any other line that sets it (sd:14051),
#: through an arithmetic assignment `${__st_z##*[!...]}` expands to "".
#: The foot unsets a name whose last word was not 0 and whose value is
#: empty: a later cached line, or a plain line that ran, keeps its value;
#: a plain line in a branch not taken does not.
SHELL_FOOT = """\
for __st_v in $(set | sed -n 's/^__st_u_\\([A-Za-z_][A-Za-z0-9_]*\\)=.*/\\1/p'); do
    eval "[ \\"\\$__st_u_$__st_v\\" = 0 ] || [ -n \\"\\${$__st_v-}\\" ]" || unset "$__st_v"
    unset "__st_u_$__st_v"
done
eval "unset __st_v __st_t __st_c __st_z __st_names ${__st_names:-}"
[ -z "$__st_x" ] || set -x
[ -z "$__st_vb" ] || set -v
unset __st_x __st_vb
"""
#: The blocks of sd:13900, before sd:14051: the foot unset every marked
#: name, one a later line had set again too; a rerun replaces them.
PREV_HEAD = """\
# Secrets come from the cache `secrets.sh cache` fills (local-secrets,
# sd:11683); a missing cache leaves them unset. Xtrace and verbose stay
# off here: verbose would echo the eval's input, the whole cache.
""" + _LOAD % dict(_PARAMS, miss="")
PREV_FOOT = """\
for __st_v in $(set | sed -n 's/^__st_u_\\([A-Za-z_][A-Za-z0-9_]*\\)=.*/\\1/p'); do
    unset "$__st_v" "__st_u_$__st_v"
done
eval "unset __st_v __st_t __st_c __st_names ${__st_names:-}"
[ -z "$__st_x" ] || set -x
[ -z "$__st_vb" ] || set -v
unset __st_x __st_vb
"""
#: The blocks before sd:13900, which marked a missing name with a value;
#: a rerun replaces them and every line that read the mark.
LEGACY_HEAD = """\
# Secrets come from the cache `secrets.sh cache` fills (local-secrets,
# sd:11683); a missing cache leaves them unset. Xtrace and verbose stay
# off here: verbose would echo the eval's input, the whole cache.
""" + _LOAD % dict(_PARAMS, miss="__st_miss=__st_missing_cached_secret\n")
LEGACY_FOOT = """\
for __st_v in $(env | sed -n "s/^\\([A-Za-z_][A-Za-z0-9_]*\\)=.*$__st_miss.*/\\1/p"); do unset "$__st_v"; done
eval "unset __st_v __st_miss __st_t __st_c __st_names ${__st_names:-}"
[ -z "$__st_x" ] || set -x
[ -z "$__st_vb" ] || set -v
unset __st_x __st_vb
"""


def new_form(var: str) -> str:
    """What a switched line reads when the cache lacks its name: "", and
    its marker set to 1."""
    return f"${{__st_z##*[!$((__st_u_{var}=1))]}}"


def plain_form(var: str) -> str:
    """What a plain line that sets a switched name puts first in its value:
    "", and the name's marker set to 0."""
    return f'"${{__st_z##*[!$((__st_u_{var}=0))]}}"'


def mark_plain(line: str, names: set[str]) -> str:
    """`line` with plain_form first in its value when the whole line is
    one assignment of a switched name (PLAIN_SET). An allow list: a mark
    on text the shell does not run as that assignment (a command's
    argument, `NAME=x cmd`, a quoted string) would clear the marker with
    no value set, and export a missing secret empty. A line it does not
    read stays unmarked: an empty value it sets is then unset. One test
    may guard the assignment (GUARDED)."""
    found = PLAIN_SET.fullmatch(line)
    guard = ""
    if not found:
        found = GUARDED.fullmatch(line)
        if not found:
            return line
        guard = found.group(1)
    prefix, name, rest = found.groups()[-3:]
    if name not in names:
        return line
    return f"{guard}{prefix}{name}={plain_form(name)}{rest}"


#: sd:13900's slot, which reads the marker's value: beside a marked plain
#: line it would export that 0, so every rewrite turns it into new_form.
OLD_SLOT = re.compile(r"-\$\{__st_u_([A-Za-z0-9_]+)=\}\}\"")


def remark(lines: list[str]) -> list[str]:
    """Every line in today's marker protocol: each switched line with
    new_form, each plain assignment of a switched name marked. A line a
    backslash continues from, and a here-document's body, stay as they
    are: neither is a statement of its own.
    ponytail: a multi-line quoted string is read line by line, as ASSIGN
    reads it; track quotes if an env.sh ever holds one."""
    names = {m.group(2) for m in map(SWITCHED.match, lines) if m}
    out, heredoc, continued = [], None, False
    for line in lines:
        if heredoc is not None:
            if line.strip() == heredoc:
                heredoc = None
        elif SWITCHED.match(line):
            line = OLD_SLOT.sub(lambda m: f"-{new_form(m.group(1))}}}\"", line)
        else:
            if not continued:
                line = mark_plain(line, names)
            opened = HEREDOC.search(line)
            heredoc = opened.group(1) if opened else None
        continued = line.endswith("\\")
        out.append(line)
    return out


SHELL_SKIP = {"_"}


def switched(data: bytes) -> bool:
    """An env.sh an earlier `import --write shell` ended with its foot."""
    return any(foot.encode() in data for foot in (SHELL_FOOT, PREV_FOOT))


def shell_text(before: bytes, entries: list[Entry]) -> bytes:
    """env.sh with each moving line reading its cached name. A name the
    cache lacks leaves the variable unset, never empty: an empty export
    would win over a tool's .env."""
    lines = before.decode("utf-8", "surrogateescape").split("\n")
    # Only the value word changes, so every line keeps its shell shape (a
    # continued line, a case branch the switch's check does not run). A
    # name the cache lacks sets the marker __st_u_<VAR>, and the foot
    # unsets each marked variable; a branch empty on purpose stays empty.
    # A line that copies a missing secret (B="x-$A") reads it empty: no
    # value marks it any more (sd:13900).
    # A plain line that sets a switched name sets its marker to 0 as it
    # runs, so the foot keeps what the last line that ran set (sd:14051).
    for e in entries:
        lines[e.number - 1] = f'{e.prefix}{e.var}="${{{secrets_cache.var(e.secret)}-{new_form(e.var)}}}"{e.tail}'
    lines = remark(lines)
    head = [lines.pop(0)] if lines and lines[0].startswith("#!") else []
    # A rerun over a switched file: one load block and one cleanup, the
    # cleanup last, so a line appended after it still reads the cache.
    body = "\n".join(lines)
    for block in (SHELL_HEAD, SHELL_FOOT, PREV_HEAD, PREV_FOOT, LEGACY_HEAD, LEGACY_FOOT):
        body = body.replace(block, "", 1)
    text = "\n".join(head + [SHELL_HEAD + body]) + ("" if body.endswith("\n") else "\n") + SHELL_FOOT
    return text.encode("utf-8", "surrogateescape")


def exported(shell: list[str], path: Path, env) -> dict[bytes, bytes] | None:
    """The environment `path` exports, sourced in a clean shell."""
    # What a shell start under launchd has; an XDG_* of the import's
    # terminal would hide a path only that terminal sees.
    clean = {k: env[k] for k in ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR") if env.get(k)}
    try:
        done = subprocess.run([*shell, "-c", '. "$1" >/dev/null 2>&1 </dev/null; exec env -0', "sh", str(path)],
                              env=clean, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return dict(item.partition(b"=")[::2] for item in done.stdout.split(b"\0") if item)


def shells(env) -> list[list[str]]:
    """sh, and zsh with no startup files (~/.zshenv sources env.sh itself)."""
    zsh = shutil.which("zsh", path=env.get("PATH"))
    return [["sh"]] + ([[zsh, "-f"]] if zsh else [])


def same_exports(old: Path, env, fixed: frozenset[str] = frozenset(), kept: list[str] | None = None):
    """The verify step of the switch: old and new export the same. One
    difference is the fix itself (sd:14051): a name in `fixed` the old
    file left unset and the new one exports, as a later line set it and
    the old foot unset it all the same. `kept` gets those names."""
    def check(new: Path) -> None:
        for shell in shells(env):
            a, b = exported(shell, old, env), exported(shell, new, env)
            if a is None or b is None:
                raise Refused(f"{Path(shell[0]).name} could not source {old if a is None else 'the new file'}")
            differ = sorted(k.decode("utf-8", "replace") for k in set(a) | set(b)
                            if a.get(k) != b.get(k) and k.decode("utf-8", "replace") not in SHELL_SKIP)
            now_kept = [k for k in differ if k in fixed and k.encode() not in a]
            if kept is not None:
                kept.extend(now_kept)
            differ = [k for k in differ if k not in now_kept]
            if differ:
                raise Refused(f"under {Path(shell[0]).name} these differ: {' '.join(differ)}")
    return check


def switch(path: Path, before: bytes, entries: list[Entry], env, out) -> int:
    """Step 5: fill the cache, then put the new env.sh in place only when
    it exports what the old one does."""
    if secrets_cache.fill(env, out) != 0:
        print(f"SWITCH {path}: the cache did not fill; not rewritten", file=out)
        return 1
    after = shell_text(before, entries)
    # Only a file sd:13900's foot ends can differ this way, or a name
    # whose guarded line this run marks first (sd:14092).
    old_text, new_text = (t.decode("utf-8", "surrogateescape") for t in (before, after))
    fixed = frozenset(m.group(2) for m in map(SWITCHED.match, new_text.split("\n")) if m)
    if PREV_FOOT not in old_text:
        fixed = frozenset(n for n in fixed if new_text.count(plain_form(n)) > old_text.count(plain_form(n)))
    kept: list[str] = []
    try:
        done = replace(path, before, after, same_exports(path, env, fixed, kept))
    except Refused as why:
        print(f"SWITCH {path}: {why}; not rewritten", file=out)
        return 1
    if not done:
        print(f"CHANGED {path}: edited while import ran; not rewritten, rerun", file=out)
        return 1
    if kept:
        print(f"NOTE {path}: {' '.join(sorted(set(kept)))} now keep(s) what a later line sets;"
              " the old foot unset it", file=out)
    print(f"rewrote {path}: {len(entries)} line(s) read the cache", file=out)
    return 0


def reader_can_sign_in(env) -> bool:
    """A terminal (the signed-in 1Password app) or an exported service
    token: the sign-ins this run's own op calls and st_secret's read-back
    share. Checked before any create (sd:11641 rounds 6, 9). The Keychain
    item is not one: this run's op calls never get it, and its account
    only reads."""
    return bool(env.get("OP_SERVICE_ACCOUNT_TOKEN")) or sys.stdin.isatty()


def read_as_job(name: str, env) -> str | None:
    """`name` through st_secret with no terminal and no exported token: the
    Keychain service account path a launchd job takes; None when it fails."""
    job = {k: v for k, v in env.items() if k != "OP_SERVICE_ACCOUNT_TOKEN"}
    done = subprocess.run(
        ["/bin/sh", "-c", '. "$1"; st_secret "$2"', "sh",
         str(Path(stc.__file__).resolve().parent / "config.sh"), name],
        env=job, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else None


def unattended_can_read(env) -> bool:
    """The Keychain item st_secret signs a job with no terminal in with
    (lib/config.sh). Without it a moved key reads only from a terminal
    (sd:11641 round 10). `security` without -w prints no token."""
    return subprocess.run(["security", "find-generic-password", "-s",
                           "system-tools/op-service-account"], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True).returncode == 0


def write(env, out, tools: list[str]) -> int:
    entries, collisions, unreadable, texts = plan(env, out, tools)
    report(entries, collisions, out)
    kept = [t for t in tools if t in RAW_READERS]
    for tool in kept:
        print(f"KEPT {tool}: {RAW_READERS[tool]}; a reference would reach it unresolved", file=out)
    opaque = {e.path: e.kept for e in entries if e.kept and e.path.parent.name in tools}
    for path, reason in opaque.items():
        print(f"KEPT {path}: {reason}; --write rewrites only one statement per line", file=out)
        kept.append(path)
    moving = [e for e in entries if e.moves]
    # A switched env.sh with nothing to move still takes today's head,
    # foot and marks (sd:14092).
    shell = shell_env(env)
    upgrade = (tools == ["shell"] and not moving and shell in texts and switched(texts[shell])
               and shell_text(texts[shell], []) != texts[shell])
    if tools == ["shell"] and (moving or upgrade):
        path = moving[0].path if moving else shell
        # A rename replaces the link, not the file it names: that file
        # would keep its plaintext (review of sd:11683).
        if path.is_symlink() or path.stat().st_nlink > 1:
            print(f"KEPT {path}: a symlink or a hard link; import a plain file", file=out)
            kept.append(path)
    if kept or collisions or unreadable:
        print("import: stopped before any write; fix the lines above and rerun", file=out)
        return 1
    if moving and not reader_can_sign_in(env):
        print("import: --write needs a terminal or an exported"
              " OP_SERVICE_ACCOUNT_TOKEN that can create items; the Keychain"
              " item system-tools/op-service-account only reads; nothing written",
              file=out)
        return 1
    if moving and not unattended_can_read(env):
        print("import: no Keychain item system-tools/op-service-account, so a"
              " job with no terminal could not read a moved key; store it"
              " (local-secrets/README.md) and rerun; nothing written", file=out)
        return 1
    vault = stc.shared("SECRETS_OP_VAULT", env) or "system-tools"
    registry = stc.root(env) / "secrets" / "secrets.list"
    registered = set()
    if registry.is_file():
        registered = {ln.split()[0] for ln in registry.read_text().splitlines()
                      if ln.strip() and not ln.lstrip().startswith("#")}
    groups: dict[str, list[Entry]] = {}
    for e in moving:
        groups.setdefault(e.secret, []).append(e)
    # The plan gives one value a name; checked here, not assumed: every
    # line of a group is rewritten to the one name stored below.
    for name, group in groups.items():
        if len({e.value for e in group}) != 1:
            print(f"COLLISION {name}: two values at {' '.join(e.place for e in group)};"
                  " nothing written", file=out)
            return 1
    titles = op_titles(vault, env) if groups else []
    if titles is None:
        print(f"LOOKUP {vault}: op item list failed; nothing created, no file changed", file=out)
        return 1
    # Every existing item is checked before any is created, and every
    # problem is listed: stopping at the first hid the rest, one per rerun
    # (sd:11826).
    lowered = [t.lower() for t in titles]
    stops = 0
    for name, group in groups.items():
        ref = f"op://{vault}/{name}/credential"
        # 1Password finds an item by title in any case; so does this count.
        count = lowered.count(name.lower())
        if count > 1:
            print(f"DUPLICATE {name}: {count} items in {vault}; keep one and rerun", file=out)
            stops += 1
        elif count == 1:
            held = op_read(ref, env)
            if held is None:
                print(f"UNREADABLE {name}: {ref} exists but does not read; nothing created", file=out)
                stops += 1
            elif held != group[0].value:
                print(f"EXISTS {name}: {ref} holds another value; rename the item or the line", file=out)
                stops += 1
    if stops:
        print(f"import: {stops} item(s) above stop it; nothing created, no file changed", file=out)
        return 1
    # Steps 2 to 4 for every secret before step 5 touches a file.
    for name, group in groups.items():
        value = group[0].value
        ref = f"op://{vault}/{name}/credential"
        if name.lower() not in lowered:
            why = op_create(vault, name, value, env)
            if why:
                print(f"FAILED {name}: {why}; no file changed", file=out)
                return 1
            held = op_read(ref, env)
            if held is None:
                print(f"UNREADABLE {name}: created {ref}, but it does not read back;"
                      " no file changed; rerun once it reads", file=out)
                return 1
            if held != value:
                print(f"MISMATCH {name}: created {ref}, but it does not read back equal;"
                      " no file changed", file=out)
                return 1
            print(f"stored  {name}", file=out)
        else:
            print(f"exists  {name}: already stored", file=out)
        if name not in registered:
            users = sorted({e.path.parent.name for e in group})
            scope = "work" if any(t.startswith("mezmo-") for t in users + [name]) else "personal"
            register(registry, f"{name} {ref} {','.join(users)} {scope} -")
            registered.add(name)
            print(f"registered {name}", file=out)
        # The line will read through st_secret and the registry, which may
        # name another item than the one checked above; read it as a launchd
        # job will, with no terminal and only the Keychain token, so a key no
        # job can read never replaces its plaintext (sd:11641 round 11).
        resolved = read_as_job(name, env)
        if resolved != value:
            print(f"RESOLVES {name}: @secret:{name} does not read back as this value through"
                  f" the registry ({registry}); no file changed", file=out)
            return 1
    rc = 0
    by_file: dict[Path, list[Entry]] = {}
    for e in moving:
        by_file.setdefault(e.path, []).append(e)
    if tools == ["shell"]:
        for path, group in by_file.items():  # env.sh only, checked above
            rc = switch(path, texts[path], group, env, out)
        if upgrade:
            rc = switch(shell, texts[shell], [], env, out)
        print(f"import: {len(moving) if rc == 0 else 0} plaintext value(s) moved;"
              " run secrets.sh doctor", file=out)
        return rc
    moved = 0
    for path, group in by_file.items():
        if rewrite(path, texts[path], group):
            print(f"rewrote {path}: {len(group)} line(s)", file=out)
            moved += len(group)
        else:
            print(f"CHANGED {path}: edited while import ran; not rewritten, rerun", file=out)
            rc = 1
    print(f"import: {moved} plaintext value(s) moved; run secrets.sh doctor", file=out)
    return rc


def main(argv: list[str], env: dict[str, str] | None = None) -> int:
    env = dict(os.environ if env is None else env)
    out = sys.stdout
    if argv[:1] == ["--write"] and "shell" in argv[1:] and len(argv) > 2:
        print("usage: secrets.sh import --write shell, alone", file=sys.stderr)
        return 2
    if argv[:1] == ["--write"] and len(argv) > 1 and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", a) for a in argv[1:]):
        return write(env, out, argv[1:])
    if argv:
        print("usage: secrets.sh import [--write <tool>...]", file=sys.stderr)
        return 2
    entries, collisions, _, _ = plan(env, out)
    report(entries, collisions, out)
    print(f"import (dry run): {len(entries)} plaintext value(s); nothing written", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
