"""The weekly tool updates of machine-setup.sh upgrade-report (sd:16256).

MCP servers in ~/.local/mcp-servers, kev, llama.cpp and prism: each new copy
is proven before it replaces the one in use; kev, which has one checkout,
goes back to its old commit instead. A tool this machine lacks says nothing.
Each other tool prints `<tool>: <what happened>`, or `FAILED <tool>: <why>`,
which makes the exit code 1; the next tool still runs. Nothing is pushed.

All it makes goes into a box, the folder `.<name>.tool-updates` beside the copy
in use, which carries its mark; it deletes nothing outside a marked folder.
swap() keeps the old copy there until the new one is proven in its place, so the
next run's recover() undoes a run that died half way.

An MCP server may keep state inside its copy, and a benchmark writes into
llama.cpp's build/bin, so a copy of these that was ever in use is not deleted
there: the old one, and a new one that failed in its place, move to
`.<name>.old-copy`. Each run, with a new release or not, deletes a copy there
that was set aside more than 14 days ago by the date in its folder's name, and
with it any state inside. The report names a copy, and its last day, when it is
set aside, and names it again when it is deleted. A copy whose name has no date
stays.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import system_tools_config  # noqa: E402

RELEASE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
#: Oldest first; initialize asks for the last.
#: shortcut: 2026-07-28 has no initialize, so a server that speaks only that stays; ask server/discover then.
PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
JSON_TYPES = ("array", "boolean", "integer", "null", "number", "object", "string")
BOX, KEPT, MARK = ".tool-updates", ".old-copy", "made-by-tool-updates"
MCP_SERVERS = ".local/mcp-servers"
KEEP_DAYS = 14
MAX_LOAD = 24
KEV_WAIT, KEV_POLL = 300, 5
#: The commit kev ran before an update that no run has proven yet.
KEV_BEFORE = "refs/kev/before"
PRISM_BRANCH = "refs/heads/local/patches"
#: perl replaces the shell, so a TERM to the child ends the command's group.
BOUNDED = ('. "$1/lib/bounded.sh"; . "$1/lib/github_https.sh"; st_github_https; limit=$2; shift 2; '
           'exec perl -e "$ST_BOUNDED" "$limit" "$ST_BOUNDED_DEFAULT_GRACE" "$@"')


class Failed(Exception):
    """The one-line reason; `output` is what the failed command printed."""

    def __init__(self, why: str, output: str = "") -> None:
        super().__init__(" ".join(why.split())[:300])
        self.output = output


def bounded(seconds: int, *cmd: object) -> list[str]:
    return ["sh", "-c", BOUNDED, "sh", str(ROOT), str(seconds), *map(str, cmd)]


def run(seconds: int, *cmd: object, cwd: Path | None = None) -> str:
    done = subprocess.run(bounded(seconds, *cmd), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace")
    if done.returncode:
        output = done.stderr + done.stdout
        lines = [line for line in output.splitlines() if line.strip()] or ["no output"]
        said = next((line for line in lines if re.search(r"error|fatal|fail|timed out", line, re.I)), lines[-1])
        shown = " ".join([Path(str(cmd[0])).name, *map(str, cmd[1:])])[:120]
        raise Failed(f"`{shown}` exited {done.returncode}: {said}", output)
    return done.stdout


def git(repo: Path, *args: str) -> str:
    return run(300, "git", "-C", repo, *args).strip()


def ref(repo: Path, name: str) -> str:
    """The commit the ref NAME holds, or "" when there is none."""
    return git(repo, "for-each-ref", "--format=%(objectname)", name)


def setting(tool: str, name: str, default: str) -> Path:
    # Not read_env: it would fetch the tool's secrets too.
    saved = system_tools_config.read_env_file(system_tools_config.config_dir(tool) / ".env", dict(os.environ))
    return Path(system_tools_config.setting(name, saved) or Path.home() / default)


def identity(path: Path) -> str:
    """What a rename keeps, and a copy put in PATH's place does not have."""
    seen = path.lstat()
    return f"{seen.st_ino} {seen.st_mtime_ns}"


def is_folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def discard(path: Path) -> None:
    if is_folder(path):
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def recover(live: Path, keep: bool = False) -> None:
    """Put back the copy an unproven swap() set aside, and drop LIVE's box.

    With KEEP the unproven copy is set aside too: it was in use, so it may hold state.
    """
    box = live.with_name(f".{live.name}{BOX}")
    if not os.path.lexists(box):
        return
    if box.is_symlink() or not (box / MARK).is_file():
        try:
            box.rmdir()  # empty: a run that ended before it left its mark
        except OSError:
            raise Failed(f"{box} is not this updater's; move it away") from None
        return
    old = box / "old"
    if os.path.lexists(old):
        if os.path.lexists(live):
            # A file written into the copy in use moves its mtime, so only the inode, first, tells.
            known = slice(1 if keep else 2)
            if identity(live).split()[known] != (box / "placed").read_text().split()[known]:
                raise Failed(f"{live} is not the copy an unproven update put there; the old copy is {old}")
            try:
                aside = set_aside(live) if keep else box / "new"
            except Failed as why:
                raise Failed(f"{why}; until then the old copy is in {box.name}/old") from None
            live.rename(aside)
            if keep:
                print(f"{live}: the unproven copy that was in use is now {aside}{until(aside)}", flush=True)
        old.rename(live)
    # The mark goes last: without it the next run would refuse what is left.
    for entry in box.iterdir():
        if entry.name != MARK:
            discard(entry)
    (box / MARK).unlink()
    box.rmdir()


@contextlib.contextmanager
def staged(live: Path, keep: bool = False) -> Iterator[Path]:
    """A new box beside LIVE; recover() ends it, swapped or not."""
    box = live.with_name(f".{live.name}{BOX}")
    box.mkdir()
    try:
        (box / MARK).touch()
        yield box
    finally:
        recover(live, keep)


def set_aside(live: Path) -> Path:
    """A new empty folder for a copy of LIVE, in the marked one beside LIVE."""
    kept = live.with_name(f".{live.name}{KEPT}")
    if os.path.lexists(kept) and not (is_folder(kept) and ((kept / MARK).is_file() or not any(kept.iterdir()))):
        raise Failed(f"{kept} is not this updater's; move it away")
    kept.mkdir(exist_ok=True)
    (kept / MARK).touch()
    return Path(tempfile.mkdtemp(prefix=time.strftime("%Y-%m-%d-"), dir=kept))


def swap(live: Path, box: Path, check: Callable[[], object], keep: bool = False) -> Path:
    """Move BOX's new copy to LIVE; until CHECK passes, recover() undoes it.

    Returns where the old copy is: set aside with KEEP, else in BOX, which goes.
    """
    if keep:
        set_aside(live).rmdir()  # a refusal comes here, before anything moved
    (box / "placed").write_text(identity(box / "new"))
    live.rename(box / "old")
    (box / "new").rename(live)
    check()
    aside = set_aside(live) if keep else box / "done"
    # Renamed first: recover() must never put back a half-deleted copy.
    (box / "old").rename(aside)
    return aside


def last_day(copy: Path) -> date | None:
    """The last day a COPY that set_aside() named stays; None when its name has no date."""
    dated = re.match(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-", copy.name)
    try:
        return date.fromisoformat(dated[1]) + timedelta(KEEP_DAYS) if dated else None
    except (ValueError, OverflowError):
        return None


def until(aside: Path) -> str:
    return f", which the first run after {last_day(aside)} deletes"


def aside_note(aside: Path) -> str:
    return f"the old copy is {aside}{until(aside)}; copies in {aside.parent.name}: {len([*aside.parent.glob('[0-9]*')])}"


def expire() -> str:
    """Delete each copy that was set aside more than KEEP_DAYS ago, its server gone or not."""
    today, failed = date.today(), []
    for beside in (Path.home() / MCP_SERVERS, llama_repo() / "build"):
        for kept in beside.glob(f".*{KEPT}"):
            if not is_folder(kept) or not (kept / MARK).is_file():
                continue
            for copy in sorted(filter(is_folder, kept.iterdir())):
                last = last_day(copy)
                if last is None or last >= today:
                    continue
                try:
                    shutil.rmtree(copy)
                    print(f"old copies: deleted {copy}, set aside more than {KEEP_DAYS} days ago", flush=True)
                except OSError as why:  # the next run tries again
                    failed.append(f"{copy}: {why.strerror}")
    if failed:
        raise Failed(f"cannot delete {'; '.join(failed)}")
    return ""


# MCP servers

def launch(folder: Path) -> tuple[list[str], dict[str, str]] | None:
    """The command and environment a client starts FOLDER's server with."""
    import tomllib  # python 3.11; a machine with no server needs none

    home = Path.home()
    for path, key, load in ((home / ".claude.json", "mcpServers", json.loads),
                            (home / ".codex/config.toml", "mcp_servers", tomllib.loads)):
        if not path.exists():
            continue
        try:
            entries = load(path.read_text(encoding="utf-8")).get(key, {}).values()
            for entry in entries:
                command = [entry.get("command"), *entry.get("args", [])]
                if any(str(part).startswith(f"{folder}/") for part in command):
                    env = {name: os.path.expandvars(value) for name, value in entry.get("env", {}).items()}
                    return [str(part) for part in command], env
        except (ValueError, AttributeError, TypeError):
            # The parser's own words may quote a secret.
            raise Failed(f"cannot read the servers in {path.name}") from None
    return None


def is_schema(said: object) -> bool:
    """SAID has the shape of a JSON Schema, in each schema it holds too.

    The model's API refuses a whole request for one tool whose schema has not.
    It judges shape only, not each keyword's value (a `minimum` that is text
    passes): the stdlib has no validator, and the proof of a release is that it
    starts, answers initialize and still names each tool.
    """
    if not isinstance(said, dict):
        return isinstance(said, bool)
    kinds, needs = said.get("type", ["object"]), said.get("required", [])
    held = [said[key] for key in ("additionalProperties", "propertyNames", "contains", "not", "if", "then", "else")
            if key in said]
    for key in ("properties", "patternProperties", "dependentSchemas", "$defs", "definitions"):
        if not isinstance(said.get(key, {}), dict):
            return False
        held += said.get(key, {}).values()
    for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
        if not (isinstance(said.get(key, [True]), list) and said.get(key, [True])):
            return False
        held += said.get(key, [])
    items = said.get("items", [])  # a list of schemas until draft 2020-12
    held += items if isinstance(items, list) else [items]
    return (all(kind in JSON_TYPES for kind in (kinds if isinstance(kinds, list) else [kinds])) and kinds != []
            and isinstance(needs, list) and all(isinstance(name, str) for name in needs)
            and isinstance(said.get("enum", []), list) and all(map(is_schema, held)))


def answers(command: list[str], env: dict[str, str], cwd: Path) -> tuple[str, set[str]]:
    """The protocol version and tool names COMMAND's server answers with."""
    def ask(method: str, params: dict[str, Any]) -> dict[str, Any]:
        server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": method, "method": method, "params": params}) + "\n")
        server.stdin.flush()
        for line in server.stdout:
            try:
                said = json.loads(line)
            except ValueError:
                continue
            if isinstance(said, dict) and said.get("id") == method and "method" not in said:
                if not isinstance(said.get("result"), dict):
                    raise Failed(f"the server refused {method}")
                return said["result"]
        raise Failed(f"the server ended before it answered {method}")

    try:
        # Its stderr is dropped: a server may print what its environment holds.
        with subprocess.Popen(bounded(90, *command), cwd=cwd, env={**os.environ, **env}, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                              errors="replace") as server:
            try:
                hello = ask("initialize", {"protocolVersion": PROTOCOLS[-1], "capabilities": {},
                                           "clientInfo": {"name": "tool-updates", "version": "1"}})
                protocol = hello.get("protocolVersion")
                if protocol not in PROTOCOLS:
                    raise Failed("the server names no MCP protocol version this check knows")
                server.stdin.write('{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
                tools: set[str] = set()
                page: dict[str, Any] = {}
                while True:
                    listed = ask("tools/list", page)
                    offered, cursor = listed.get("tools"), listed.get("nextCursor")
                    # A client drops the whole list for one tool that is not so.
                    if not (isinstance(offered, list) and isinstance(cursor, (str, type(None))) and all(
                            isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
                            and isinstance(tool.get("inputSchema"), dict) for tool in offered)):
                        raise Failed("the server's answer is no list of tools")
                    for tool in offered:
                        if tool["inputSchema"].get("type") != "object" or not is_schema(tool["inputSchema"]):
                            raise Failed(f"the input schema of a tool is malformed: {tool['name']}")
                    tools |= {tool["name"] for tool in offered}
                    if cursor is None:
                        return protocol, tools
                    page = {"cursor": cursor}
            finally:
                server.terminate()
    except BrokenPipeError:
        raise Failed("the server ended before it was asked") from None


def npm_moves(folder: Path) -> list[tuple[str, str, str]]:
    """(package, installed, newest release) of each dependency in package.json."""
    moves = []
    for name, spec in json.loads((folder / "package.json").read_text()).get("dependencies", {}).items():
        if not re.fullmatch(r"[\^~]?\d[\w.+-]*", spec):
            raise Failed(f"{name} is no registry release; not updated")
        installed = json.loads((folder / "node_modules" / name / "package.json").read_text())["version"]
        newest = json.loads(run(120, "npm", "view", f"{name}@latest", "version", "--json"))
        if not isinstance(newest, str) or not re.fullmatch(r"\d[\w.+-]*", newest):
            raise Failed(f"npm names no newest version of {name}")
        moves.append((name, installed, newest))
    return moves


def npm_install(folder: Path, new: Path, moves: list[tuple[str, str, str]]) -> None:
    shutil.copy2(folder / "package.json", new)
    run(900, "npm", "install", "--no-audit", "--no-fund", *(f"{name}@{to}" for name, _, to in moves), cwd=new)


def venv_moves(folder: Path) -> list[tuple[str, str, str]]:
    """The same for the one package a .venv is for, which has the folder's name."""
    package = re.sub(r"[-_.]+", "-", folder.name).lower()
    listing = ("uv", "pip", "list", "--format", "json", "--python", folder / ".venv/bin/python")
    installed = {row["name"]: row["version"] for row in json.loads(run(120, *listing))}
    if package not in installed:
        raise Failed(f"its .venv holds no package {package}")
    newest = {row["name"]: row["latest_version"] for row in json.loads(run(120, *listing, "--outdated"))}
    return [(package, installed[package], newest.get(package, installed[package]))]


def venv_packages(python: Path) -> set[str]:
    """The names of the packages PYTHON's .venv holds, each a registry release."""
    names = set()
    for line in run(120, "uv", "pip", "freeze", "--python", python).splitlines():
        name, release, _ = line.partition("==")
        if not release or " " in line:
            # Its name alone: the URL may hold a token.
            raise Failed(f"{Path(line.split(' @ ')[0]).name} is no registry release")
        names.add(name)
    return names


def venv_install(folder: Path, new: Path, moves: list[tuple[str, str, str]]) -> None:
    held = venv_packages(folder / ".venv/bin/python")
    python = re.search(r"^version(?:_info)?\s*=\s*(\d+\.\d+)", (folder / ".venv/pyvenv.cfg").read_text(), re.M)
    if not python:
        raise Failed("its .venv names no python version")
    run(600, "uv", "venv", "--relocatable", "--python", python[1], new / ".venv")
    fresh = new / ".venv/bin/python"
    run(900, "uv", "pip", "install", "--python", fresh, *(f"{name}=={to}" for name, _, to in moves))
    lost = held - venv_packages(fresh) - {"pip"}
    if lost:
        # What the old release needs by itself, the new one may drop; the rest came with an extra or by hand.
        was = new.parent / "was"
        was.write_text("".join(f"{name}=={installed}\n" for name, installed, _ in moves))
        needed = run(300, "uv", "pip", "compile", "-q", "--no-header", "--no-annotate", "--python", fresh, was)
        lost -= {line.partition("==")[0] for line in needed.splitlines()}
    if lost:
        raise Failed(f"a fresh copy would lose {', '.join(sorted(lost))}")


def mcp_server(state: Path, folder: Path) -> str:
    recover(folder, keep=True)
    held = {entry.name for entry in folder.iterdir()} - {".DS_Store"}
    if "package.json" in held:
        find, install, own = npm_moves, npm_install, {"package.json", "package-lock.json", "node_modules"}
    elif ".venv" in held:
        find, install, own = venv_moves, venv_install, {".venv"}
    else:
        return ""
    moves = find(folder)
    if not moves:
        return "its package.json names no dependency; nothing to update"
    if all(installed == newest for _, installed, newest in moves):
        return "up to date at " + ", ".join(installed for _, installed, _ in moves)
    move = ", ".join(f"{installed} -> {newest}" for _, installed, newest in moves)
    if held - own:
        raise Failed(f"{move} not installed: a fresh copy would lose {', '.join(sorted(held - own))}")
    started = launch(folder)
    if not started:
        return f"{move} not installed: neither Claude nor Codex starts it, so nothing can prove it"
    command, env = started
    try:
        before = answers(command, env, state)
    except Failed as why:
        raise Failed(f"{move} not installed: the installed copy gives nothing to compare with: {why}") from None

    def prove(place: Path) -> None:
        moved = [str(place) + part[len(str(folder)):] if part.startswith(f"{folder}/") else part for part in command]
        protocol, tools = answers(moved, env, state)
        if protocol < before[0]:
            raise Failed(f"it speaks protocol {protocol}, older than {before[0]}")
        if before[1] - tools:
            raise Failed(f"these tools are gone: {', '.join(sorted(before[1] - tools))}")

    def loses_nothing(old: Path) -> None:
        made = {entry.name for entry in old.iterdir()} - own - {".DS_Store"}
        if made:
            raise Failed(f"a fresh copy would lose {', '.join(sorted(made))}")

    def prove_in_place() -> None:
        prove(folder)
        # Once more, now that a new file lands in the new copy: one may have come just before the rename.
        loses_nothing(box / "old")

    try:
        with staged(folder, keep=True) as box:
            (box / "new").mkdir()
            install(folder, box / "new", moves)
            prove(box / "new")
            # Read again: the old copy, started above or by a client, may have written its state here.
            loses_nothing(folder)
            aside = swap(folder, box, prove_in_place, keep=True)
    except Failed as why:
        if os.path.lexists(box):  # recover() refused
            raise Failed(f"{move} not proven and not undone: {why}") from None
        raise Failed(f"{move} not installed, the old copy stays: {why}", why.output) from None
    return f"updated {move}; {aside_note(aside)}"


def mcp_folders() -> list[Path]:
    """Each server's folder, one that an interrupted swap() set aside too."""
    root = Path.home() / MCP_SERVERS
    if not root.is_dir():
        return []
    aside = {old.parent.name[1:-len(BOX)] for old in root.glob(f".*{BOX}/old")}
    return [root / name for name in sorted(aside | {
        entry.name for entry in root.iterdir()
        if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".")})]


# kev

def kev_status() -> tuple[int, str]:
    done = subprocess.run(bounded(60, "sh", ROOT / "local-kev/kev.sh", "status"), stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout.strip().removeprefix("kev: ")


def kev_serves(*install: object, cwd: Path) -> None:
    """Run INSTALL, restart the agent on what it left and wait for an answer."""
    run(1800, *install, cwd=cwd)
    run(120, "sh", ROOT / "local-kev/kev.sh", "agent-install")
    for left in range(KEV_WAIT, -1, -KEV_POLL):
        code, said = kev_status()
        if code == 0:
            return
        if left:
            time.sleep(KEV_POLL)
    raise Failed(said)


def kev() -> str:
    code, said = kev_status()
    repo = setting("kev", "KEV_DIR", ".local/share/system/kev")
    if not (repo / ".git").exists():
        return ""
    before = ref(repo, KEV_BEFORE)
    if code == 3 and not before:
        return f"{said}; no update"
    if git(repo, "status", "--porcelain"):
        raise Failed("its checkout has uncommitted changes; no update")
    git(repo, "fetch", "-q")
    ahead, behind = git(repo, "rev-list", "--left-right", "--count", "HEAD...@{upstream}").split()
    if ahead != "0":
        raise Failed("its checkout has commits of its own; no update")
    if not before:
        before = git(repo, "rev-parse", "HEAD")
        if behind == "0":
            if code:
                raise Failed(f"{said}; no newer commit than {before[:9]} to install")
            return f"up to date at {before[:9]}"
        git(repo, "update-ref", KEV_BEFORE, before)
    try:
        kev_serves("sh", ROOT / "local-kev/kev.sh", "install", cwd=repo)
    except Failed as why:
        # KEV_BEFORE stays when this fails too: the next run tries again.
        git(repo, "reset", "-q", "--keep", before)
        try:
            kev_serves("uv", "sync", "--extra", "serve", cwd=repo)
        except Failed as again:
            raise Failed(f"{why}; returned to {before[:9]}, which fails too: {again}", why.output) from None
        git(repo, "update-ref", "-d", KEV_BEFORE)
        raise Failed(f"{why}; rolled back to {before[:9]}, which answers", why.output) from None
    git(repo, "update-ref", "-d", KEV_BEFORE)
    return f"updated {before[:9]} -> {git(repo, 'rev-parse', 'HEAD')[:9]}"


# llama.cpp

def llama_facts(folder: Path) -> tuple[str, set[str]]:
    """The source commit and the devices FOLDER's llama-server names."""
    said = run(60, "sh", "-c", 'exec "$1" --version 2>&1', "sh", folder / "llama-server")
    commit = re.search(r"commit ([0-9a-f]{7,40})\b", said)
    if not commit:
        raise Failed("llama-server --version names no commit")
    devices = run(60, "sh", "-c", 'exec "$1" --list-devices 2>&1', "sh", folder / "llama-server")
    return commit[1], set(re.findall(r"^\s+(\w+): ", devices, re.M))


def keep_rest(old: Path, new: Path) -> None:
    """Copy to NEW what OLD holds and NEW lacks, as a build in place leaves it."""
    for entry in old.iterdir():
        place = new / entry.name
        if not os.path.lexists(place):
            if is_folder(entry):
                shutil.copytree(entry, place, symlinks=True)
            else:
                shutil.copy2(entry, place, follow_symlinks=False)
        elif is_folder(entry) != is_folder(place):
            raise Failed(f"the new build would lose {entry.name}")
        elif is_folder(entry):
            keep_rest(entry, place)


def llama_repo() -> Path:
    return setting("llama-cpp", "LLAMA_DIR", "repos/ai/llama.cpp")


def llama() -> str:
    repo = llama_repo()
    live = repo / "build/bin"
    if not live.parent.is_dir():
        return ""
    recover(live, keep=True)
    if not (live / "llama-server").exists():
        return ""
    head = git(repo, "rev-parse", "HEAD")
    try:
        old, devices = llama_facts(live)
    except Failed as why:
        raise Failed(f"the build in use gives nothing to compare with; run llama-cpp.sh build: {why}") from None
    if head.startswith(old):
        return f"up to date at {old}"
    move = f"{old} -> {head[:9]}"
    load = os.getloadavg()[1]
    if load > MAX_LOAD:
        return f"{move} waits a week: load5 is {load:.1f}, above {MAX_LOAD}"
    if subprocess.run(["pgrep", "-x", "llama-server"], stdout=subprocess.DEVNULL).returncode != 1:
        return f"{move} waits a week: llama-server runs"

    def prove(folder: Path) -> None:
        built, found = llama_facts(folder)
        if not head.startswith(built) or git(repo, "rev-parse", "HEAD") != head:
            raise Failed(f"the source moved during the build, which names {built}")
        if devices - found:
            raise Failed(f"these devices are gone: {', '.join(sorted(devices - found))}")

    try:
        with staged(live, keep=True) as box:
            run(3600, "nice", "-n", "19", "env", f"LLAMA_DIR={repo}", f"LLAMA_BUILD_DIR={box / 'build'}",
                "LLAMA_BUILD_JOBS=6", "sh", ROOT / "local-llama-cpp/llama-cpp.sh", "build")
            (box / "build/bin").rename(box / "new")
            keep_rest(live, box / "new")
            prove(box / "new")
            # What is written there after keep_rest() is only in the copy set aside.
            aside = swap(live, box, lambda: prove(live), keep=True)
    except Failed as why:
        if os.path.lexists(box):  # recover() refused
            raise Failed(f"{move} not proven and not undone: {why}") from None
        raise Failed(f"{move} not installed, the old build stays: {why}", why.output) from None
    return f"updated {move}; {aside_note(aside)}"


# prism

def prism_version(binary: Path) -> str:
    said = re.fullmatch(r"prism version (\S+)", run(60, binary, "version").strip())
    if not said:
        raise Failed(f"{binary.name} names no prism version")
    return said[1]


def prism_merge(repo: Path, before: str, tag: str) -> str:
    """TAG merged into the local branch, as a commit no ref holds yet."""
    if f"branch {PRISM_BRANCH}" in git(repo, "worktree", "list", "--porcelain").splitlines():
        raise Failed("local/patches is checked out, so its files would not follow the merge")
    tree = subprocess.run(["git", "-C", str(repo), "merge-tree", "--write-tree", "--name-only", "--no-messages",
                           before, f"refs/tags/{tag}"], capture_output=True, encoding="utf-8", errors="replace")
    lines = tree.stdout.splitlines()
    if tree.returncode == 1:
        raise Failed(f"it conflicts in {', '.join(lines[1:])}")
    if tree.returncode:
        raise Failed(f"git merge-tree exited {tree.returncode}", tree.stderr)
    return git(repo, "commit-tree", lines[0], "-p", before, "-p", f"refs/tags/{tag}^{{commit}}",
               "-m", f"chore: merge upstream {tag} into local/patches")


def prism() -> str:
    binary = Path(os.environ.get("PRISM_BIN") or Path.home() / "repos/ai/prism/prism")
    repo = binary.parent
    if not (repo / ".git").exists():
        return ""
    recover(binary)
    before = ref(repo, PRISM_BRANCH)
    if not before or not binary.exists():
        return ""
    # The swap deletes what is here, so it must be a prism.
    if binary.is_symlink() or not binary.is_file():
        raise Failed(f"{binary} is no regular file; no update")
    git(repo, "fetch", "-q", "--tags", "upstream")
    tags = [tag for tag in git(repo, "tag").split() if RELEASE.fullmatch(tag)]
    if not tags:
        raise Failed("its checkout has no vX.Y.Z tag")
    tag = max(tags, key=lambda name: [int(part) for part in name[1:].split(".")])
    merged = tag in git(repo, "tag", "--merged", before).split()
    try:
        old = prism_version(binary)
    except Failed as why:
        raise Failed(f"the binary in use gives nothing to compare with; build it by hand: {why}") from None
    # A merge made by hand, or a run that died after it, leaves an old binary.
    if merged and old == tag[1:]:
        return f"up to date at {old}"

    def prove(place: Path) -> None:
        said = prism_version(place)
        if said != tag[1:]:
            raise Failed(f"the new build says version {said}")

    try:
        after = before if merged else prism_merge(repo, before, tag)
        with staged(binary) as box:
            tree, new = box / "tree", box / "new"
            git(repo, "worktree", "add", "-q", "--force", "--detach", str(tree), after)
            try:
                run(1800, "nice", "-n", "19", "go", "test", "-p", "6", "./...", cwd=tree)
                run(900, "nice", "-n", "19", "go", "build", "-p", "6", "-o", new, "./cmd/prism", cwd=tree)
            finally:
                git(repo, "worktree", "remove", "--force", str(tree))
            prove(new)
            git(repo, "update-ref", PRISM_BRANCH, after, before)
            try:
                swap(binary, box, lambda: prove(binary))
            except BaseException:
                git(repo, "update-ref", PRISM_BRANCH, before, after)
                raise
    except Failed as why:
        raise Failed(f"{old} -> {tag[1:]} not installed, branch and binary stay: {why}", why.output) from None
    return f"updated {old} -> {tag[1:]}"


def update_all(state: Path) -> int:
    updates: list[tuple[str, Callable[[], str]]] = [
        ("old copies", expire),
        *((f"mcp {folder.name}", partial(mcp_server, state, folder)) for folder in mcp_folders()),
        ("kev", kev), ("llama.cpp", llama), ("prism", prism)]
    code = 0
    for tool, update in updates:
        try:
            said = update()
            if said:
                print(f"{tool}: {said}", flush=True)
        except Exception as why:  # one tool's surprise must not stop the next
            code = 1
            for line in getattr(why, "output", "").splitlines()[-30:]:
                print(f"  {line}")
            shown = why if isinstance(why, Failed) else Failed(f"{type(why).__name__}: {why}")
            print(f"FAILED {tool}: {shown}", flush=True)
    return code


def main() -> int:
    state = Path.home() / ".local/state/system/machine-setup"
    state.mkdir(parents=True, exist_ok=True)
    lock = os.open(state, os.O_RDONLY)  # no child inherits it
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return update_all(state)
    except BlockingIOError:
        print("FAILED tool updates: another run holds them")
        return 1
    finally:
        os.close(lock)


if __name__ == "__main__":
    sys.exit(main())
