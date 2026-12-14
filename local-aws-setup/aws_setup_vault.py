"""Agent keys in 1Password, read by the AWS CLI through credential_process
(sd:13913; sd:13896 decision 4, ruling #128728).

`keys` and `rotate` store a new key pair as one 1Password item, the JSON a
credential_process prints, titled `<name>-<key id>` so a rotation never
overwrites the item the profile reads. The secrets registry line `<name>`
points at it; `local-secrets/secrets.sh get <name>` is the profile's
credential_process, so st_secret reads it with a terminal's app sign-in or
the read-only service account. Moving the registry line, one rename, is
the switch; putting the old line back is the rollback.

No secret goes on an argument list: the item goes to `op` on stdin, and
op's stderr is never shown, as it may quote the template.
"""

from __future__ import annotations

import configparser
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import system_tools_config as stc  # noqa: E402

SECRETS_SH = HERE.parent / "local-secrets" / "secrets.sh"
OP_TIMEOUT = 120
# The registry's rotate-by: secrets.sh doctor reports OVERDUE after it.
ROTATE_DAYS = 90
STATIC = ("aws_access_key_id", "aws_secret_access_key", "aws_session_token")
#: The header pattern of the parser botocore reads the file with.
SECTCRE = configparser.RawConfigParser.SECTCRE


class Failed(Exception):
    """A vault step failed; the message names no secret."""


def name(account_name: str, agent_user: str) -> str:
    """`aws-<account>-<user>-key`, the <system>-<target>-<purpose> name."""
    return re.sub(r"[^a-z0-9.-]+", "-", "aws-%s-%s-key" % (account_name, agent_user.lower())).strip("-.")


def vault() -> str:
    return stc.shared("SECRETS_OP_VAULT", dict(os.environ)) or "system-tools"


def registry() -> Path:
    """The registry file itself: a rename replaces a link, not its target."""
    return (stc.root(dict(os.environ)) / "secrets" / "secrets.list").resolve()


def secrets_sh(root: Path = HERE.parent) -> Path:
    """The secrets.sh a credential_process may name: one that outlives
    this run (review of sd:13913). In a linked worktree, whose `.git` is a
    file, that is the main checkout's; a worktree is removed after its
    branch lands, and the profile would break with it. Raises Failed when
    the main checkout has none or the `.git` file does not read."""
    dotgit = root / ".git"
    if not dotgit.is_file():
        return root / "local-secrets" / "secrets.sh"
    try:
        line = dotgit.read_text(encoding="utf-8").strip()
        gitdir = (root / line.split("gitdir:", 1)[1].strip()).resolve()
        common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, IndexError) as error:
        raise Failed("%s does not read as a worktree's .git file: %s" % (dotgit, error)) from None
    found = common.parent / "local-secrets" / "secrets.sh"
    if common.name != ".git" or not found.is_file():
        raise Failed("%s is a linked worktree and its main checkout has no %s; run this "
                     "from the main checkout, so the profile does not name a path the "
                     "worktree takes with it" % (root, found))
    return found


def process_command(secret: str, root: Path = HERE.parent) -> str:
    return "%s get %s" % (shlex.quote(str(secrets_sh(root))), secret)


def payload(key_id: str, secret: str) -> str:
    return json.dumps({"Version": 1, "AccessKeyId": key_id, "SecretAccessKey": secret})


def op(args: list[str], stdin_text: str | None = None) -> tuple[int, str]:
    try:
        done = subprocess.run(["op", *args], input=stdin_text, capture_output=True, text=True,
                              stdin=None if stdin_text is not None else subprocess.DEVNULL,
                              timeout=OP_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        return 127, ""
    return done.returncode, done.stdout


def title_of(ref: str) -> str:
    """The item title in `op://<vault>/<title>/credential`, or ""."""
    parts = ref.split("/")
    return parts[3] if ref.startswith("op://") and len(parts) == 5 else ""


def store(secret: str, key_id: str, secret_key: str) -> str:
    """Create the item for this key and read it back; its ref."""
    title = "%s-%s" % (secret, key_id.lower())
    where = vault()
    value = payload(key_id, secret_key)
    item = {"title": title, "category": "API_CREDENTIAL",
            "fields": [{"id": "credential", "type": "CONCEALED", "label": "credential", "value": value}]}
    ref = "op://%s/%s/credential" % (where, title)
    try:
        status, _ = op(["item", "create", "--vault", where, "--format", "json", "-"], json.dumps(item))
        if status != 0:
            raise Failed("op could not create item %s in vault %s (exit %d)" % (title, where, status))
        status, held = op(["read", "--no-newline", ref])
    except (SystemExit, KeyboardInterrupt):
        # An interrupt inside op's create or read-back: the item may exist
        # for a key the caller deletes next (sd:14051).
        if not drop(ref):
            sys.stderr.write("aws-setup.sh: could not delete the 1Password item %s; if it "
                             "exists, delete it by hand\n" % title)
        raise
    if status != 0 or held != value:
        if drop(ref):
            raise Failed("item %s did not read back as stored; it was deleted" % title)
        raise Failed("item %s did not read back as stored and could not be deleted; "
                     "delete it by hand" % title)
    return ref


def drop(ref: str) -> bool:
    """Delete the item `ref` names; False when op could not."""
    title = title_of(ref)
    return bool(title) and op(["item", "delete", title, "--vault", ref.split("/")[2]])[0] == 0


def lines() -> list[str]:
    path = registry()
    return path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []


def current(secret: str) -> str | None:
    """The registry line for `secret`, or None."""
    for line in lines():
        if line.split()[:1] == [secret]:
            return line
    return None


def point(secret: str, line: str | None) -> None:
    """Make `line` the registry line for `secret` (None: no line), through
    a temp file and a rename, so a kill leaves the old file or the new."""
    path = registry()
    kept = [x for x in lines() if x.split()[:1] != [secret]]
    if line is not None:
        if kept and not kept[-1].endswith("\n"):
            kept[-1] += "\n"
        kept.append(line if line.endswith("\n") else line + "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() and line is not None:
        kept.insert(0, "# name ref used-by scope rotate-by\n")
    tmp = path.with_name(path.name + ".aws-setup-tmp")
    tmp.write_text("".join(kept), encoding="utf-8")
    if path.exists():
        os.chmod(tmp, path.stat().st_mode & 0o7777)
    os.replace(tmp, path)


def new_line(secret: str, ref: str) -> str:
    rotate_by = datetime.date.today() + datetime.timedelta(days=ROTATE_DAYS)
    return "%s %s aws-setup - %s\n" % (secret, ref, rotate_by.isoformat())


def held_key_id(secret: str) -> str:
    """The AccessKeyId the profile's credential_process reads, or ""."""
    try:
        done = subprocess.run(["/bin/sh", str(SECRETS_SH), "get", secret], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=OP_TIMEOUT, check=False)
        found = json.loads(done.stdout).get("AccessKeyId") if done.returncode == 0 else ""
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError):
        return ""
    return found if isinstance(found, str) else ""


def credentials_file() -> Path:
    """The file itself: a rename replaces a link, not its target."""
    return Path(os.environ.get("AWS_SHARED_CREDENTIALS_FILE") or Path.home() / ".aws" / "credentials").resolve()


def strip_static(profile: str, fields: tuple[str, ...] = STATIC, add: str = "") -> None:
    """Take the static key lines of [profile] out of the credentials file:
    the CLI reads them before credential_process, an empty one too. Other
    lines and profiles stay as they are; a temp file and a rename. `add`
    goes in under the [profile] header, a new one at the end if none:
    put_static's way to write a value off the argument list."""
    path = credentials_file()
    if not path.is_file() and not add:
        return
    # Read as botocore's RawConfigParser reads it (review of sd:13913):
    # a line starting `#` or `;` is a comment; a header is SECTCRE's match,
    # `[` up to the last `]`, so `[backup] # note` names `backup`; `=` or
    # `:` separates, an option name in any case is the same option; a
    # deeper-indented line goes on the value above, and goes with it.
    section, out, skipping, indent = None, [], False, 0
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        lead = len(line) - len(line.lstrip())
        if skipping and (not stripped or lead > indent):
            continue
        skipping = False
        header = SECTCRE.match(stripped)
        if not stripped or stripped[0] in "#;":
            pass
        elif header:
            section = header.group("header")
            if section == profile and add:
                out += [line if line.endswith("\n") else line + "\n", add]
                add = ""
                continue
        elif section == profile and re.split(r"[=:]", stripped, maxsplit=1)[0].strip().lower() in fields:
            skipping, indent = True, lead
            continue
        out.append(line)
    if add:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out += ["[%s]\n" % profile, add]
    tmp = path.with_name(path.name + ".aws-setup-tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("".join(out))
    os.replace(tmp, path)


def put_static(profile: str, field: str, value: str) -> None:
    """Set `field` of [profile] in the credentials file; the value goes on
    no argument list, as `aws configure set` would put it (sd:14051)."""
    if "\n" in value or "\r" in value:
        raise ValueError("a %s holds a line break" % field)
    strip_static(profile, (field,), "%s = %s\n" % (field, value))
