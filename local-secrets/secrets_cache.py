"""`secrets.sh cache`: the shell's secrets, filled from the store (sd:11683).

`env.sh` is sourced by every shell and LaunchAgent, so it cannot pay an
`op read` a name. `fill` reads every `used-by shell` name in one `op
inject` call and writes the lines `env.sh` evals, encrypted, to one 0600
file; the key sits in the Keychain item `system-tools/shell-cache`.
`security -i` drops a command line over about 4 KB, too short for the
lines themselves (measured on sd:11683). Design and failure table:
docs/work/archive/2026-11/2026-11-30-secrets-one-reader/design.md, slice 4.

No value is printed and none goes on an argument list: the template op
reads holds references, the key goes to `security -i` and `openssl` on
stdin or a pipe, the lines to `openssl` on stdin.
"""

from __future__ import annotations

import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import system_tools_config as stc  # noqa: E402

ITEM = "system-tools/shell-cache"
OP_TIMEOUT = 120
TOOL_TIMEOUT = 30
STALE = 2 * 86400
SKEW = 300
#: The cipher both ends use; env.sh's load line repeats it.
CIPHER = ["enc", "-aes-256-cbc", "-pbkdf2", "-iter", "10000", "-md", "sha256"]
#: The first line of every fill; the load evals only text that starts so.
MARK = "__st_ok=1\n"


def cache_file(env) -> Path:
    """Under HOME alone, never XDG_STATE_HOME: a shell start, the import's
    terminal and the cron refill may each see another one, and env.sh
    names this path (review of sd:11683)."""
    return Path(env.get("HOME") or os.path.expanduser("~")) / ".local/state/system/secrets/shell-cache.enc"


def var(name: str) -> str:
    """The shell variable a secret name is cached in."""
    return "__st_s_" + re.sub(r"[.-]", "_", name)


def shell_names(env) -> list[tuple[str, str]]:
    """(name, ref) of each registry line whose used-by names `shell`."""
    registry = stc.root(env) / "secrets" / "secrets.list"
    if not registry.is_file():
        return []
    found, seen = [], set()
    for line in registry.read_text().splitlines():
        cols = line.split()
        if not cols or cols[0].startswith("#") or cols[0] in seen:
            continue
        if "shell" in (cols[2] if len(cols) > 2 else "").split(","):
            seen.add(cols[0])
            found.append((cols[0], cols[1] if len(cols) > 1 else "-"))
    return found


_PARAM = re.compile(r"\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?-)(?P<default>[^}]*))?\}"
                    r"|\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*)")


def _expand(word: str, env) -> str:
    """$NAME, ${NAME}, ${NAME:-default} and ${NAME-default}, as sh does
    for a dot line's path; a leading ~/ is HOME."""
    def one(m: re.Match) -> str:
        value = env.get(m["braced"] or m["bare"])
        if m["op"] and (value is None or (m["op"] == ":-" and not value)):
            return _expand(m["default"], env)
        return value or ""
    if word.startswith("~/"):
        word = "$HOME" + word[1:]
    return _PARAM.sub(one, word)


def _sourced(text: str, env, root: Path) -> list[tuple[Path, str]]:
    """The files a dot or `source` line of TEXT names inside the config
    root, each with its path as written. A path that runs a command, or
    that lands outside the root, is not followed: only the config root
    holds shared env files."""
    found = []
    for line in text.splitlines():
        # punctuation_chars: `; && ||` split off a quoted path.
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:
            continue
        for i, word in enumerate(words[:-1]):
            # A command word only: first on the line, or after a
            # separator or a keyword that starts a command.
            before = words[i - 1] if i else ";"
            if word not in (".", "source") or before not in (";", "then", "do", "else", "&&", "||", "!"):
                continue
            raw = words[i + 1]
            if "$(" in raw or "`" in raw:
                continue
            path = Path(os.path.normpath(_expand(raw, env)))
            if path.is_absolute() and (path == root or root in path.parents):
                found.append((path, raw))
    return found


def env_sh_text(env) -> tuple[str, list[str]]:
    """env.sh's text and that of each file it sources from the config
    root, followed in turn (sd:14449); and a problem line for each such
    file that does not read, naming the path as written: the expanded
    path may hold a secret's value. A missing or unreadable env.sh
    reads none."""
    home = Path(env.get("HOME") or os.path.expanduser("~"))
    root = Path(os.path.normpath(stc.root(env)))
    texts, problems_, seen = [], [], set()
    todo = [(home / ".config/shell/env.sh", "")]
    while todo:
        path, raw = todo.pop(0)
        if path in seen:
            continue
        seen.add(path)
        try:
            text = path.read_text(errors="replace")
        except OSError:
            if texts:
                problems_.append(f"MISSING {raw}: env.sh sources it and it does not read")
            continue
        texts.append(text)
        todo.extend(_sourced(text, env, root))
    return "\n".join(texts), problems_


def read_here(env) -> set[str]:
    """The cache variables this machine's env.sh, and the files it sources
    from the config root, read. The registry is shared, so another
    machine's shell name is not this cache's to hold (sd:11834)."""
    text, _ = env_sh_text(env)
    return set(re.findall(r"\$\{(__st_s_[A-Za-z0-9_]+)(?![A-Za-z0-9_])", text))


def ref_for(name: str, ref: str, env) -> str:
    """st_secret's rule (lib/config.sh): `-` takes SECRETS_BACKEND."""
    if ref not in ("", "-"):
        return ref
    if (stc.shared("SECRETS_BACKEND", env) or "onepassword") == "keychain":
        return f"keychain:system-tools/{name}"
    return f"op://{stc.shared('SECRETS_OP_VAULT', env) or 'system-tools'}/{name}/credential"


def run(argv, env, data: bytes | None = None, timeout=TOOL_TIMEOUT, **kw):
    """argv's (rc, stdout); rc None when it did not run or timed out."""
    try:
        done = subprocess.run(argv, env=env, input=data, capture_output=True,
                              timeout=timeout, check=False,
                              **({} if data is not None or "stdin" in kw else {"stdin": subprocess.DEVNULL}), **kw)
    except (OSError, subprocess.TimeoutExpired):
        return None, b""
    return done.returncode, done.stdout


def op_inject(template: str, signed) -> tuple[int | None, bytes, str]:
    """`op inject`'s (rc, stdout, why): why is op's last stderr line, made
    printable and cut short, or how it did not run. op's errors name a
    ref or an item, never a value (sd:14032)."""
    try:
        done = subprocess.run(["op", "inject"], env=signed, input=template.encode(),
                              capture_output=True, timeout=OP_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return None, b"", "timed out"
    except OSError as exc:
        return None, b"", f"did not run ({exc.strerror})"
    err = [ln for ln in done.stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
    why = "".join(c if c.isprintable() else "?" for c in (err[-1].strip() if err else ""))[:300]
    return done.returncode, done.stdout, f"exited {done.returncode}" + (f": {why}" if why else "")


def op_template(names, refs, cut: str) -> str:
    """A random boundary line before each value: op inject puts the raw
    value in place, newlines and all."""
    return "".join(f"{cut} {n}\n{{{{ {refs[n]} }}}}\n" for n in names) + f"{cut} end\n"


def op_env(env):
    """op's environment: as st_secret signs in. A terminal or an exported
    token as is; else the Keychain service account token, to op alone."""
    if env.get("OP_SERVICE_ACCOUNT_TOKEN") or sys.stdin.isatty():
        return env
    rc, token = run(["security", "find-generic-password", "-s", "system-tools/op-service-account", "-w"], env)
    token = token.decode("utf-8", "replace").strip()
    return {**env, "OP_SERVICE_ACCOUNT_TOKEN": token} if rc == 0 and token else None


def read_all(names, env, out) -> dict[str, bytes] | None:
    """Every value, or None naming what failed: one `op inject` for the
    op:// refs, a Keychain read for each keychain: ref."""
    values: dict[str, bytes] = {}
    refs = {name: ref_for(name, ref, env) for name, ref in names}
    ops = [n for n, r in refs.items() if r.startswith("op://")]
    for name, ref in refs.items():
        if name in ops:
            continue
        if not ref.startswith("keychain:") or len(ref) == len("keychain:"):
            print(f"CACHE {name}: ref {ref} is no op:// or keychain:<service>; nothing written", file=out)
            return None
        rc, value = run(["security", "find-generic-password", "-s", ref[len("keychain:"):], "-w"], env)
        if rc != 0 or not value.endswith(b"\n"):
            print(f"CACHE {name}: {ref} did not read; nothing written", file=out)
            return None
        values[name] = value[:-1]
    if ops:
        signed = op_env(env)
        if signed is None:
            print("CACHE: no terminal, no OP_SERVICE_ACCOUNT_TOKEN and no Keychain item"
                  " system-tools/op-service-account; nothing written", file=out)
            return None
        cut = secrets.token_hex(16)
        rc, text, why = op_inject(op_template(ops, refs, cut), signed)
        if rc != 0:
            print(f"CACHE: op inject {why}; nothing written", file=out)
            if rc is not None:
                # One name's failure fails the batch: ask for each alone,
                # so the report names the ref op refuses (sd:14033).
                for name in ops:
                    one, _, alone = op_inject(op_template([name], refs, cut), signed)
                    if one != 0:
                        print(f"CACHE {name}: {refs[name]} does not read: op inject {alone}", file=out)
            return None
        parts = text.split(f"{cut} ".encode())
        got = {}
        for part in parts[1:-1]:
            name, _, value = part.partition(b"\n")
            got[name.decode("utf-8", "replace")] = value[:-1] if value.endswith(b"\n") else None
        if parts[:1] != [b""] or parts[-1:] != [b"end\n"] or list(got) != ops or None in got.values():
            short = [n for n in ops if got.get(n) is None]
            print(f"CACHE: op returned {len(got)} of {len(ops)} names"
                  f"{' (lacks ' + ' '.join(short) + ')' if short else ''}; nothing written", file=out)
            return None
        values.update(got)
    return values


def quote(value: bytes) -> bytes:
    return b"'" + value.replace(b"'", b"'\\''") + b"'"


def lines(values: dict[str, bytes], now: int) -> bytes:
    body = [MARK.encode(), f"__st_stamp={now}\n".encode()]
    body += [var(n).encode() + b"=" + quote(v) + b"\n" for n, v in values.items()]
    names = " ".join(["__st_ok", "__st_stamp", *(var(n) for n in values)])
    return b"".join(body) + f"__st_names='{names}'\n".encode()


def key(env, out, create: bool) -> bytes | None:
    """The key from the Keychain item; created once, through `security -i`
    on stdin, when `create` and there is none. It never changes after: a
    new one would orphan the file until the next fill."""
    rc, value = run(["security", "find-generic-password", "-s", ITEM, "-w"], env)
    if rc == 0 and value.strip():
        return value.strip()
    if not create:
        return None
    user = env.get("USER") or env.get("LOGNAME") or "operator"
    new = secrets.token_hex(32)
    rc, _ = run(["security", "-i"], env, f"add-generic-password -a {user} -s {ITEM} -w {new}\n".encode())
    rc2, value = run(["security", "find-generic-password", "-s", ITEM, "-w"], env)
    if rc != 0 or rc2 != 0 or value.strip() != new.encode():
        print(f"CACHE: the Keychain item {ITEM} was not stored; nothing written", file=out)
        return None
    return value.strip()


def crypt(data: bytes, secret: bytes, env, decrypt: bool) -> bytes | None:
    """openssl with the key on a pipe (`-pass fd:N`), the data on stdin."""
    rfd, wfd = os.pipe()
    try:
        os.write(wfd, secret + b"\n")
        os.close(wfd)
        wfd = -1
        rc, text = run(["openssl", *CIPHER, *(["-d"] if decrypt else []), "-pass", f"fd:{rfd}"],
                       env, data, pass_fds=(rfd,))
    finally:
        os.close(rfd)
        if wfd >= 0:
            os.close(wfd)
    return text if rc == 0 else None


def replace(path: Path, data: bytes) -> None:
    """A 0600 temp file, then a rename: a kill leaves the old file or the new."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        # A leftover tmp keeps its mode under O_CREAT; make it private before the data goes in.
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def fill(env, out) -> int:
    names = shell_names(env)
    if not names:
        print("cache: no registry name is used by shell; nothing to cache", file=out)
        return 0
    for name, _ in names:
        # The name becomes code env.sh evals: st_secret's rule, no more.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            print(f"CACHE: {name!r} is no secret name (letters, digits, . _ -); nothing written", file=out)
            return 1
    clash: dict[str, list[str]] = {}
    for name, _ in names:
        clash.setdefault(var(name), []).append(name)
    for names_ in clash.values():
        if len(names_) > 1:
            print(f"CACHE: {' and '.join(names_)} share one shell variable; nothing written", file=out)
            return 1
    values = read_all(names, env, out)
    if values is None:
        return 1
    for name, value in values.items():
        if b"\0" in value:
            print(f"CACHE {name}: holds a NUL byte, which no shell variable can; nothing written", file=out)
            return 1
    secret = key(env, out, create=True)
    if secret is None:
        return 1
    data = lines(values, int(time.time()))
    sealed = crypt(data, secret, env, decrypt=False)
    if sealed is None or crypt(sealed, secret, env, decrypt=True) != data:
        print("CACHE: openssl did not seal the lines; nothing written", file=out)
        return 1
    replace(cache_file(env), sealed)
    print(f"cache: {len(values)} name(s) to {cache_file(env)}", file=out)
    return 0


def problems(env, now: float | None = None) -> list[str]:
    """What status and doctor report: no cache, an unreadable one, a stale
    one, or a `used-by shell` name it lacks. Never a value. Only names
    this machine's env.sh reads count."""
    wanted = read_here(env)
    names = [(n, r) for n, r in shell_names(env) if var(n) in wanted]
    if not names:
        return []
    path = cache_file(env)
    if not path.is_file():
        return [f"CACHE   missing: no {path}; run secrets.sh cache"]
    secret = key(env, sys.stdout, create=False)
    text = crypt(path.read_bytes(), secret, env, decrypt=True) if secret else None
    if text is None or not text.startswith(MARK.encode()):
        return [f"CACHE   unreadable: {path} does not open with Keychain item {ITEM}; run secrets.sh cache"]
    # Shell words, as env.sh's eval reads them: a line inside a quoted
    # multiline value is part of that value, not metadata (sd:11697).
    try:
        words = shlex.split(text.decode("latin-1"))
    except ValueError:
        return [f"CACHE   unreadable: {path} does not parse as shell assignments; run secrets.sh cache"]
    found = {n.encode(): v.encode("latin-1") for n, _, v in (w.partition("=") for w in words)}
    report = []
    stamp = found.get(b"__st_stamp", b"")
    stamp = stamp if stamp.isdigit() else b""
    age = (time.time() if now is None else now) - int(stamp or 0)
    if not stamp or age > STALE:
        report.append(f"CACHE   stale: filled {int(age // 86400)} day(s) ago; run secrets.sh cache")
    elif age < -SKEW:
        report.append("CACHE   stale: its stamp is in the future; run secrets.sh cache")
    for name, _ in names:
        if var(name).encode() not in found:
            report.append(f"CACHE   lacks {name}; run secrets.sh cache")
    return report


def main(argv, env=None) -> int:
    env = dict(os.environ if env is None else env)
    if argv == ["fill"]:
        return fill(env, sys.stdout)
    if argv == ["here"]:
        # doctor's list: each cache variable read here, and a line on
        # stderr for each sourced file that did not read.
        _, missing = env_sh_text(env)
        for name in sorted(read_here(env)):
            print(name)
        for line in missing:
            print(line, file=sys.stderr)
        return 1 if missing else 0
    if argv == ["check"]:
        found = problems(env)
        for line in found:
            print(line)
        return 1 if found else 0
    print("usage: secrets_cache.py fill|check|here", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
