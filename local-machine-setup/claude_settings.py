"""The Claude Code and opencode settings baseline every machine carries (the tooling stage).

`claude_settings.py missing SETTINGS` prints one line per baseline entry the
file lacks; `claude_settings.py merge SETTINGS` adds those entries in place.
`opencode-missing` and `opencode-merge` do the same for opencode.json.
Only missing entries are added: an entry the operator set, to any value, is
left alone. The stage backs the file up first.

`local-missing FILE` and `local-merge FILE` do the same for the shared keys of
a repo's CLAUDE.local.md block (the repos stage, sd:3030). Here the source
wins: a shared key with another value is rewritten. The repo's other keys, its
comments and every line outside the block stay as they are.

`codex-missing FILE ENDPOINT PROTOCOL` and `codex-merge` hold the [otel] table of
codex's config.toml at the hub's exporter (sd:6944); the source wins, the rest stays.

`codex-hub-missing FILE HUB_JSON` and `codex-hub-merge` hold codex's sd-hub
permissions profile, which lets the sandbox reach only the IP hub.json's
`address` names (sd:10754); the source wins, the rest stays.

`pref-missing FILE KEY VALUE` and `pref-merge FILE KEY VALUE` hold one
top-level KEY of an app's JSON settings at a JSON VALUE (the macos stage
turns self-update off with them, sd:3062). Unlike the baseline, a KEY set to
another value is changed. A file with comments keeps them: the KEY goes in
as text after the opening brace, and one already there is left for a hand.

`hud-missing FILE` and `hud-merge FILE` hold the claude-hud display options
in HUD_PINS; every other option stays as the operator set it.
"""

import json
import os
import re
import shlex
import shutil
import sys
import tempfile

try:
    import tomllib
except ImportError:  # /usr/bin's 3.9: a codex merge is refused, not written by the scan alone
    tomllib = None

#: Claude Code's file tools may not read these (was the pack's fleet stamp, sd:3010).
SECRET_READ_DENY = [
    "Read(//**/.env)",
    "Read(//**/.env.local)",
    "Read(//**/.env.*.local)",
    "Read(//**/.env.development)",
    "Read(//**/.env.staging)",
    "Read(//**/.env.production)",
    "Read(//**/secrets/**)",
    "Read(//**/*.key)",
    "Read(//**/*-key.pem)",
    "Read(//**/*.p12)",
    "Read(//**/*.pfx)",
    "Read(//**/id_rsa)",
    "Read(//**/id_ecdsa)",
    "Read(//**/id_ed25519)",
    "Read(//**/.netrc)",
    "Read(//**/.pypirc)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/credentials)",
    "Read(~/.config/gh/hosts.yml)",
]
#: Work is tracked in sd, not GitHub issues or claude-mem work state.
#: mcp__github__issue_write is not here: a user deny beats any project allow, so the pack's
#: sd-issue-guard gates it per repo instead (sd:4810: a github_issues-on repo closes its issues).
TOOL_DENY = [
    "Bash(gh issue create:*)",
    "Bash(gh issue transfer:*)",
    "Bash(gh api *repos/*/issues --method POST*)",
    "Bash(gh api *repos/*/issues -X POST*)",
    "mcp__github__sub_issue_write",
    "mcp__plugin_claude-mem_mcp-search__work_state_write",
    "mcp__plugin_claude-mem_mcp-search__work_state_read",
]
#: Sessions may push the private config repo's main, and nothing else: auto mode
#: refused it and the operator pushed by hand (operator 2026-12-13, sd:14038).
#: The rtk form too, as rtk's hook rewrites the line. Built from HOME, as
#: settings.json expands no `~`.
CONFIG_PUSH = f"git -C {os.path.join(os.path.expanduser('~'), '.config', 'system')} push origin HEAD:main"
TOOL_ALLOW = [f"Bash({CONFIG_PUSH})", f"Bash(rtk {CONFIG_PUSH})"]
SESSION_START = "sd today 2>/dev/null | head -40"
#: Agents do not write in the system and pack checkouts (sd:6001). The test keeps a
#: moved or deleted checkout from blocking every call: python3 on a missing file exits 2,
#: which Claude Code reads as a deny.
GUARD_PATH = shlex.quote(os.path.join(os.path.dirname(os.path.abspath(__file__)), "checkout_guard.py"))
GUARD = f"test ! -f {GUARD_PATH} || python3 {GUARD_PATH}"
GUARD_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit"
#: Agents never write to the AAIF and upstream protocol namespaces (sd:13952); the
#: guard and its list moved here from ~/.claude/hooks, whose entry reads STALE.
AAIF_PATH = shlex.quote(os.path.join(os.path.dirname(os.path.abspath(__file__)), "aaif_guard.py"))
AAIF = f"test ! -f {AAIF_PATH} || python3 {AAIF_PATH}"
AAIF_MATCHER = ("mcp__github__.*|mcp__workspace-mcp__.*|mcp__claude_ai_Google_Drive__.*|"
                "mcp__claude_ai_Gmail__.*|mcp__gmail__.*|Bash")
AAIF_OLD = re.compile(r"\s*\S*/\.claude/hooks/aaif-readonly-guard\.py\s*")
#: Agent commands against the read-only targets of <config>/machine-setup/
#: readonly-targets.json only read (fleet sd:14666, sd:14690).
READONLY_PATH = shlex.quote(os.path.join(os.path.dirname(os.path.abspath(__file__)), "readonly_guard.py"))
READONLY = f"test ! -f {READONLY_PATH} || python3 {READONLY_PATH}"
#: rtk rewrites a Bash line after auto mode reviewed it; the classifier then gives no
#: verdict and the denial ends a headless build (sd:9714). The pack sets SD_BUILD_RUN in
#: every builder (pack sd:9715), so builders run without rtk. `rtk init -g` writes the bare
#: form; the baseline guards it in place and adds none where rtk is not wired.
#: Any rtk by path or spacing is bare too (sd:9749); a path holds no shell
#: operator, so a compound hook is not one.
RTK_BARE = re.compile(r"\s*(?:[\w.~/-]*/)?rtk\s+hook\s+claude\s*")
RTK_GUARD = '[ -n "$SD_BUILD_RUN" ] || '
#: Claude Code updates in the weekly upgrade only (sd:3033); this stops its background updater.
#: A session's uvx MCP proxy holds its uv cache's lock while the session lives, and
#: nothing signals it (sd:9460), so sessions get their own cache: the nightly prune frees
#: the main one, and the login prune cleans this one (sd:9848). An absolute path, as
#: settings.json expands no `~`; maintenance.sh's UV_PRUNE_SESSION_CACHE names the same.
#: cswap switches the account under open sessions; without the dialog key Claude Code stops
#: each one, builders too, to ask which account to use (operator 2026-12-15, sd:14315).
ENV = {"DISABLE_AUTOUPDATER": "1",
       "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG": "1",
       "UV_CACHE_DIR": os.path.join(os.path.expanduser("~"), ".cache", "uv-claude")}
#: The hub's sessions export metrics, logs and spans to genai-traces (sd:6944, sd:12284); the stage passes
#: `--otel ENDPOINT PROTOCOL HOST` on the hub only. The source wins here: a key with another
#: value is rewritten, so the endpoint follows genai-traces and prompts stay out of the logs.
#: cron-jobs.sh adds sd.job to OTEL_RESOURCE_ATTRIBUTES through --settings: this env beats
#: the process environment.
def otel_env(endpoint, protocol, host):
    return {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_METRICS_EXPORTER": "otlp",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_TRACES_EXPORTER": "otlp",
        "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
        "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
        "OTEL_EXPORTER_OTLP_PROTOCOL": protocol,
        "OTEL_RESOURCE_ATTRIBUTES": f"service.namespace=sd-workflow,host.name={host}",
        "OTEL_LOG_USER_PROMPTS": "0",
        "OTEL_LOG_TOOL_DETAILS": "0",
        "OTEL_LOG_TOOL_CONTENT": "0",
    }


#: The keys otel_env owns: `--otel-off` (GENAI_TRACES_MODE=off, sd:12651) takes each
#: out, so a machine turned off stops exporting instead of keeping an old endpoint.
OTEL_KEYS = tuple(otel_env("", "", ""))


#: The same paths for opencode's read permission, whose `*` also matches `/`.
OPENCODE_READ_DENY = ["*" + rule[5:-1].removeprefix("//**/").removeprefix("~/").replace("**", "*").lstrip("*")
                      for rule in SECRET_READ_DENY]
#: The CLAUDE.local.md block keys every auto repo shares (sd:3030); other keys stay per repo.
#: A value holds no quote or backslash, so it is written double-quoted as is.
SHARED_LOCAL_KEYS = {
    # Scope sentences, operator 2026-11-26: reviews kept blocking on odd setups.
    "threat-model": "One operator on their own machines. Out of scope: a hostile local user, "
                    "a hostile program on PATH, and two concurrent runs of one manual command. "
                    "Flag defects that hurt that operator. Personal use: a finding blocks only "
                    "when it breaks the operator's real setup or a normal path (a config they "
                    "have, a common error, data loss, a leaked secret); unusual configurations, "
                    "rare timing, odd environments and hypothetical setups are advisory, except "
                    "that data loss or a leaked secret always blocks. A public "
                    "site also blocks defects that real visitors, payments or the internet reach; "
                    "its rare edge cases, exotic clients and hypothetical infrastructure stay advisory.",
}
LOCAL_START = "<!-- SD-AI-COMMAND-PACK:LOCAL:START -->"
LOCAL_END = "<!-- SD-AI-COMMAND-PACK:LOCAL:END -->"
LOCAL_KEY = re.compile(r"^([A-Za-z0-9_.-]+):[ \t]*(.*?)[ \t]*$")
STRING = r'("(?:\\.|[^"\\])*")'
COMMENT = re.compile(STRING + r"|//[^\n]*|/\*.*?\*/", re.S)
TRAILING_COMMA = re.compile(STRING + r"|,(\s*[}\]])")
#: Each alternative matches one way only, so a run of `//` with no brace fails at once
#: (CodeQL alerts 38 and 39). Not possessive: machine-setup runs this under /usr/bin's 3.9.
#: A `{` inside a leading `//` comment is no longer taken as the opening brace.
OPENING_BRACE = re.compile(r"\A((?:\s|//[^\n]*(?=\n|\Z)|/\*(?:[^*]|\*(?!/))*\*/)*)\{", re.S)


def hook_commands(settings, event):
    groups = settings.get("hooks", {}).get(event, [])
    return [hook.get("command") for group in groups for hook in group.get("hooks", [])]


def missing(settings, otel=None, off=False):
    deny = settings.get("permissions", {}).get("deny", [])
    gaps = [f"permissions.deny {rule}" for rule in SECRET_READ_DENY + TOOL_DENY if rule not in deny]
    allow = settings.get("permissions", {}).get("allow", [])
    gaps += [f"permissions.allow {rule}" for rule in TOOL_ALLOW if rule not in allow]
    gaps += [f"attribution.{key}" for key in ("commit", "pr") if key not in settings.get("attribution", {})]
    if "includeCoAuthoredBy" not in settings:
        gaps.append("includeCoAuthoredBy")
    gaps += [f"env.{key}" for key in ENV if key not in settings.get("env", {})]
    gaps += [("env." if key not in settings.get("env", {}) else "STALE env.") + f"{key}={value}"
             for key, value in (otel or {}).items() if settings.get("env", {}).get(key) != value]
    if off:
        gaps += [f"STALE env.{key} (telemetry off)" for key in OTEL_KEYS if key in settings.get("env", {})]
    if SESSION_START not in hook_commands(settings, "SessionStart"):
        gaps.append(f"hooks.SessionStart {SESSION_START}")
    for command in (GUARD, AAIF, READONLY):
        if command not in hook_commands(settings, "PreToolUse"):
            gaps.append(f"hooks.PreToolUse {command}")
    gaps += [f"STALE hooks.PreToolUse {command.strip()} (moved to {AAIF_PATH})"
             for command in hook_commands(settings, "PreToolUse")
             if isinstance(command, str) and AAIF_OLD.fullmatch(command)]
    gaps += [f"STALE hooks.PreToolUse {command.strip()} (unguarded)"
             for command in hook_commands(settings, "PreToolUse")
             if isinstance(command, str) and RTK_BARE.fullmatch(command)]
    return gaps


def merge(settings, otel=None, off=False):
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    deny += [rule for rule in SECRET_READ_DENY + TOOL_DENY if rule not in deny]
    allow = settings["permissions"].setdefault("allow", [])
    allow += [rule for rule in TOOL_ALLOW if rule not in allow]
    attribution = settings.setdefault("attribution", {})
    attribution.setdefault("commit", "")
    attribution.setdefault("pr", "")
    settings.setdefault("includeCoAuthoredBy", False)
    env = settings.setdefault("env", {})
    for key, value in ENV.items():
        env.setdefault(key, value)
    env.update(otel or {})
    for key in OTEL_KEYS if off else ():
        env.pop(key, None)
    if SESSION_START not in hook_commands(settings, "SessionStart"):
        hook = {"hooks": [{"type": "command", "command": SESSION_START}]}
        settings.setdefault("hooks", {}).setdefault("SessionStart", []).append(hook)
    for command, matcher in ((GUARD, GUARD_MATCHER), (AAIF, AAIF_MATCHER), (READONLY, "Bash")):
        if command not in hook_commands(settings, "PreToolUse"):
            hook = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
            settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append(hook)
    groups = settings["hooks"]["PreToolUse"]
    for group in list(groups):
        kept = [hook for hook in group.get("hooks", [])
                if not (isinstance(hook.get("command"), str) and AAIF_OLD.fullmatch(hook["command"]))]
        if len(kept) < len(group.get("hooks", [])):
            group["hooks"] = kept
            if not kept:
                groups.remove(group)
    for group in settings.get("hooks", {}).get("PreToolUse", []):
        for hook in group.get("hooks", []):
            command = hook.get("command")
            if isinstance(command, str) and RTK_BARE.fullmatch(command):
                hook["command"] = RTK_GUARD + command.strip()
    return settings


def local_lines(text):
    """The block's lines as (index of START, index of END, lines); no block is (None, None, lines)."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == LOCAL_START]
    ends = [i for i, line in enumerate(lines) if line.strip() == LOCAL_END]
    if not starts and not ends:
        return None, None, lines
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        raise ValueError("the SD-AI-COMMAND-PACK:LOCAL markers are not one ordered pair")
    return starts[0], ends[0], lines


def local_value(raw):
    if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def local_gaps(text):
    """`MISSING key` or `STALE key` for each shared key the block lacks or holds another value for."""
    start, end, lines = local_lines(text)
    have = {}
    for line in lines[start + 1:end] if start is not None else []:
        match = LOCAL_KEY.match(line.rstrip("\r\n"))
        if match:
            have[match.group(1)] = local_value(match.group(2))
    return [("MISSING " if key not in have else "STALE ") + key
            for key, value in sorted(SHARED_LOCAL_KEYS.items()) if have.get(key) != value]


def local_merge(text):
    start, end, lines = local_lines(text)
    shared = {key: f'{key}: "{value}"\n' for key, value in sorted(SHARED_LOCAL_KEYS.items())}
    if start is None:
        block = [LOCAL_START + "\n", *shared.values(), LOCAL_END + "\n"]
        separator = [] if not text or text.endswith("\n\n") else ["\n"] if text.endswith("\n") else ["\n\n"]
        return text + "".join(separator + block)
    body, written = [], set()
    for line in lines[start + 1:end]:
        match = LOCAL_KEY.match(line.rstrip("\r\n"))
        key = match.group(1) if match else None
        if key in written:
            continue
        if key in shared:
            written.add(key)
            line = shared.pop(key)
        body.append(line)
    return "".join(lines[:start + 1] + body + list(shared.values()) + lines[end:])


def load_jsonc(text):
    """opencode.json allows comments and trailing commas; strings keep theirs."""
    text = COMMENT.sub(lambda m: m.group(1) or "", text)
    return json.loads(TRAILING_COMMA.sub(lambda m: m.group(1) or m.group(2), text))


def opencode_missing(config):
    if "permission" in config:
        read = config["permission"].get("read") if isinstance(config["permission"], dict) else None
        if isinstance(read, dict) and all(read.get(p) == "deny" for p in OPENCODE_READ_DENY):
            return []
        return ["has its own permission block; add the read denies by hand"]
    return [f"permission.read {pattern}" for pattern in OPENCODE_READ_DENY]


def opencode_merge(text):
    """Insert the block as text after the opening brace, so comments stay."""
    block = json.dumps({"read": dict.fromkeys(OPENCODE_READ_DENY, "deny")}, indent=2).replace("\n", "\n  ")
    merged = OPENING_BRACE.sub(lambda m: m.group(1) + '{\n  "permission": ' + block + ",", text, count=1)
    if opencode_missing(load_jsonc(merged)):
        sys.exit("claude_settings.py: the merged opencode.json does not carry the read denies")
    return merged


def codex_otel(endpoint, protocol):
    """The [otel] table codex exports its logs, traces and metrics with (sd:6944, sd:12652).

    grpc, or OTLP/HTTP's binary to each signal's own path, as Claude Code's three signals go."""
    def exporter(path):
        if protocol == "grpc":
            return f'{{ otlp-grpc = {{ endpoint = "{endpoint}" }} }}'
        return f'{{ otlp-http = {{ endpoint = "{endpoint}/v1/{path}", protocol = "binary" }} }}'
    return (f'[otel]\nenvironment = "sd-workflow"\nexporter = {exporter("logs")}\n'
            f'trace_exporter = {exporter("traces")}\nmetrics_exporter = {exporter("metrics")}\n'
            'log_user_prompt = false\n')


#: A table header line, and one in the otel hierarchy: [otel], [otel.exporter.otlp-grpc],
#: [[otel.x]], with the key bare, "quoted" or 'quoted' and spaces around the dots.
#: A key is bare, "basic" or 'literal'; a quoted one may hold `,`, `=` or brackets, so
#: [projects."/a,b"] is a header and `[1, 2],` an array line.
OTEL_KEY = r"""(?:otel|"otel"|'otel')"""
TOML_KEY = r"""(?:[A-Za-z0-9_-]+|"(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
TOML_DOTTED = TOML_KEY + r"(?:\s*\.\s*" + TOML_KEY + r")*"
TOML_HEADER = re.compile(
    r"\s*(?:\[\s*" + TOML_DOTTED + r"\s*\]|\[\[\s*" + TOML_DOTTED + r"\s*\]\])\s*(?:#.*)?$")
OTEL_HEADER = re.compile(r"\s*\[\[?\s*" + OTEL_KEY + r"\s*[.\]]")
#: otel set at the root by a dotted key or an inline table: no table to replace.
OTEL_ROOT_KEY = re.compile(r"\s*" + OTEL_KEY + r"\s*[.=]")


def codex_split(text):
    """(rest, otel, at): the lines outside and inside every otel table, and where the first began.

    The child tables go with [otel]: one left beside the inline exporter made the file
    invalid.
    """
    rest, otel, inside, at = [], [], False, None
    for line in text.splitlines(keepends=True):
        if TOML_HEADER.match(line):
            inside = bool(OTEL_HEADER.match(line))
            if inside and at is None:
                at = len(rest)
        (otel if inside else rest).append(line)
    return rest, otel, at


def codex_unsupported(text):
    """Why the line scan cannot rewrite this file safely, or ''.

    ponytail: a line scan, not a TOML parser; what it cannot read it reports for a
    hand edit instead. The merge it writes must pass tomllib, so /usr/bin's 3.9 refuses.
    """
    lines = text.splitlines()
    root = next((i for i, line in enumerate(lines) if TOML_HEADER.match(line)), len(lines))
    if any(OTEL_ROOT_KEY.match(line) for line in lines[:root]):
        return "sets otel by a root key"
    if '"""' in text or "'''" in text:
        return "has a multi-line string"
    return ""


def codex_gap(text, block):
    """'' when config.toml's otel tables are BLOCK alone; else MISSING, STALE or DIFFERS."""
    why = codex_unsupported(text)
    if why:
        return f"DIFFERS codex config.toml {why}; set [otel] by hand"
    _, otel, at = codex_split(text)
    if at is not None and "".join(otel).rstrip("\n") + "\n" == block:
        return ""
    if tomllib is None:
        return "DIFFERS codex config.toml [otel] needs Python 3.11+ (tomllib) to check the merge; set [otel] by hand"
    return "MISSING [otel]" if at is None else "STALE [otel]"


def codex_merge(text, block):
    """The source wins: every otel table goes, and BLOCK stands where the first was."""
    rest, _, at = codex_split(text)
    at = len(rest) if at is None else at
    before, after = "".join(rest[:at]), "".join(rest[at:])
    separator = "" if not before or before.endswith("\n\n") else "\n" if before.endswith("\n") else "\n\n"
    return before + separator + block + ("\n" + after if after else "")


def codex_off_gap(text):
    """'' when config.toml holds no otel; else STALE, or DIFFERS when the scan cannot cut it."""
    why = codex_unsupported(text)
    _, _, at = codex_split(text)
    if at is None and "root key" not in why:
        return ""
    if why:
        return f"DIFFERS codex config.toml {why}; remove [otel] by hand"
    if tomllib is None:
        return "DIFFERS codex config.toml [otel] needs Python 3.11+ (tomllib) to check the cut; remove it by hand"
    return "STALE [otel]"


def codex_off_merge(text):
    """TEXT without its otel tables; exits unless the rest parses as before."""
    rest, _, _ = codex_split(text)
    cut = "".join(rest)
    old = tomllib.loads(text)
    old.pop("otel", None)
    try:
        holds = tomllib.loads(cut) == old
    except tomllib.TOMLDecodeError:
        holds = False
    if not holds:
        sys.exit("claude_settings.py: config.toml without [otel] does not hold the rest; remove it by hand")
    return cut


def toml_holds(before, text, block):
    """TEXT parses, its otel is BLOCK's and the rest is BEFORE's; False without tomllib."""
    if tomllib is None:
        return False
    try:
        old, new = tomllib.loads(before), tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    if new.pop("otel", None) != tomllib.loads(block)["otel"]:
        return False
    old.pop("otel", None)
    return new == old


#: The Codex permissions profile that lets a satellite's sandbox reach the sd hub and
#: nothing else (sd:10754): its SOCKS5 proxy allows only the IP hub.json's `address`
#: names. Codex 0.171 checks the host, not the port, and refuses the hub's tailnet name
#: as private, so sd dials the IP (pack sd:10979). No local binding: loopback stays shut.
HUB_PROFILE = "sd-hub"


def codex_hub(address):
    """The tables the profile is, for one validated IP."""
    return (f"[features.network_proxy]\nenabled = true\n\n"
            f"[permissions.{HUB_PROFILE}.filesystem]\n"
            '":root" = "read"\n":workspace_roots" = "write"\n":tmpdir" = "write"\n":slash_tmp" = "write"\n\n'
            f"[permissions.{HUB_PROFILE}.network]\nenabled = true\nenable_socks5 = true\n\n"
            f'[permissions.{HUB_PROFILE}.network.domains]\n"{address}" = "allow"\n')


def hub_address(path):
    """(address, why): hub.json's `address` as an IP, or None and the reason."""
    import ipaddress
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None, f"no {path}"
    except (OSError, ValueError) as error:
        return None, f"{path} does not read ({error.__class__.__name__})"
    address = data.get("address") if isinstance(data, dict) else None
    if address is None:
        return None, f"{path} names no address"
    try:
        return str(ipaddress.ip_address(address)), ""
    except (TypeError, ValueError):
        return None, f"{path} address is not an IP"


#: What the profile owns, as key paths: a table or key under one of these goes,
#: whether a header, a key in a parent table or a root dotted key sets it.
HUB_PATHS = (("permissions", HUB_PROFILE), ("features", "network_proxy"),
             ("sandbox_workspace_write", "network_access"), ("default_permissions",))
KEY_LINE = re.compile(r"\s*(" + TOML_DOTTED + r")\s*=")
HEADER_KEY = re.compile(r"\s*\[\[?\s*(" + TOML_DOTTED + r")")


def toml_path(dotted):
    """The segments of a dotted key, quotes taken off."""
    return tuple(key[1:-1] if key[:1] in "\"'" else key for key in re.findall(TOML_KEY, dotted))


def hub_owned(path):
    return any(path[:len(owned)] == owned for owned in HUB_PATHS)


def hub_wanted(config, address):
    """CONFIG as the profile wants it: its own tables, the default and no network_access."""
    import copy
    want = copy.deepcopy(config)
    block = tomllib.loads(codex_hub(address))
    want["default_permissions"] = HUB_PROFILE
    want.setdefault("permissions", {})[HUB_PROFILE] = block["permissions"][HUB_PROFILE]
    want.setdefault("features", {})["network_proxy"] = block["features"]["network_proxy"]
    if isinstance(want.get("sandbox_workspace_write"), dict):
        want["sandbox_workspace_write"].pop("network_access", None)
    return want


def hub_holds(before, after, address):
    """AFTER is BEFORE with the profile in; an empty [sandbox_workspace_write]
    counts as none, as a header left by its one dropped key or a dropped root
    dotted key leaves the one or the other."""
    want, got = hub_wanted(before, address), dict(after)
    for config in (want, got):
        if config.get("sandbox_workspace_write") == {}:
            del config["sandbox_workspace_write"]
    return want == got


def codex_hub_gap(text, address):
    """'' when config.toml holds the profile for ADDRESS; else MISSING, STALE or DIFFERS."""
    if tomllib is None:
        return "DIFFERS codex config.toml sd-hub profile needs Python 3.11+ (tomllib); set it by hand"
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return "DIFFERS codex config.toml does not parse; sd-hub profile not checked"
    try:
        if hub_holds(config, config, address):
            return ""
    except (AttributeError, TypeError):
        return "DIFFERS codex config.toml holds permissions or features in a shape this cannot merge; set it by hand"
    profiles = config.get("permissions")
    return ("STALE" if isinstance(profiles, dict) and HUB_PROFILE in profiles else "MISSING") \
        + f" codex config.toml {HUB_PROFILE} profile (only {address})"


def codex_hub_merge(text, address):
    """The source wins: the profile's tables go to the end, the default to the root."""
    if '"""' in text or "'''" in text:
        sys.exit("claude_settings.py: config.toml has a multi-line string; set the sd-hub profile by hand")
    kept, table, ours = [], (), False
    for line in text.splitlines(keepends=True):
        if TOML_HEADER.match(line):
            table = toml_path(HEADER_KEY.match(line).group(1))
            ours = hub_owned(table)
        key = KEY_LINE.match(line)
        if ours or (key and hub_owned(table + toml_path(key.group(1)))):
            continue
        kept.append(line)
    first = next((i for i, line in enumerate(kept) if TOML_HEADER.match(line)), len(kept))
    head, tail = "".join(kept[:first]), "".join(kept[first:])
    head = head.rstrip("\n") + "\n" if head.strip() else ""
    head += f'default_permissions = "{HUB_PROFILE}"\n' + ("\n" if tail else "")
    tail = tail.rstrip("\n")
    return head + tail + ("\n\n" if tail else "") + codex_hub(address)


def pref_gap(text, key, value):
    """'' when KEY holds VALUE; else what the file has instead."""
    config = load_jsonc(text) if text.strip() else {}
    if key not in config:
        return "unset"
    if config[key] != value:
        return f"is {json.dumps(config[key])}"
    return ""


def pref_merge(text, key, value):
    try:
        config = json.loads(text) if text.strip() else {}
    except ValueError:
        config = None
    if config is not None:
        config[key] = value
        return json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if key in load_jsonc(text):
        sys.exit(f"claude_settings.py: the file has comments and its own {key}; set it by hand")
    entry = "\n  " + json.dumps(key) + ": " + json.dumps(value) + ","
    return OPENING_BRACE.sub(lambda m: m.group(1) + "{" + entry, text, count=1)


#: rtk warns "No hook installed" unless the Claude hook is its own bare form; the
#: baseline guards it (sd:9714), so the warning is false. The stage turns it off in
#: rtk's config, never by `rtk init -g`, which adds an unguarded hook (sd:13212).
RTK_HOOKS = re.compile(r"\s*\[\s*hooks\s*\]\s*(?:#.*)?$")
RTK_SUPPRESS = re.compile(r"\s*suppress_hook_warning\s*=")
RTK_LINE = "suppress_hook_warning = true\n"


def rtk_gap(text):
    """'' when rtk's config sets [hooks] suppress_hook_warning = true; else MISSING, STALE or DIFFERS."""
    if tomllib is None:
        return "DIFFERS rtk config needs Python 3.11+ (tomllib); set it by hand"
    try:
        hooks = tomllib.loads(text).get("hooks", {})
    except tomllib.TOMLDecodeError as error:
        return f"DIFFERS rtk config does not parse ({error}); set it by hand"
    if not isinstance(hooks, dict):
        return "DIFFERS rtk config's hooks is not a table; set it by hand"
    if "suppress_hook_warning" not in hooks:
        return "MISSING"
    return "" if hooks["suppress_hook_warning"] is True else "STALE"


def rtk_merge(text):
    """TEXT with suppress_hook_warning = true in [hooks]; exits unless nothing else changed."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    inside, header, done = False, None, False
    for i, line in enumerate(lines):
        if TOML_HEADER.match(line):
            inside = bool(RTK_HOOKS.match(line))
            header = i if inside and header is None else header
        elif inside and RTK_SUPPRESS.match(line):
            lines[i], done = RTK_LINE, True
            break
    if not done and header is not None:
        lines.insert(header + 1, RTK_LINE)
    merged = "".join(lines)
    if not done and header is None:
        merged += ("\n" if merged else "") + "[hooks]\n" + RTK_LINE
    try:
        old, new = tomllib.loads(text), tomllib.loads(merged)
        old.setdefault("hooks", {})["suppress_hook_warning"] = True
        holds = old == new
    except (tomllib.TOMLDecodeError, AttributeError, TypeError):
        holds = False
    if not holds:
        sys.exit("claude_settings.py: rtk's config would change beyond [hooks] suppress_hook_warning; set it by hand")
    return merged


#: claude-hud display options held on every profile, with the DIFFERS words for
#: a config that misses each: the speed readout off (sd:6069), the model's
#: effort level on (sd:13970). The plugin reads an absent option as off.
HUD_PINS = (("showSpeed", False, "showSpeed on"), ("showEffortLevel", True, "showEffortLevel off"))


def hud_display(text):
    """The config and its display object; ValueError unless both are objects."""
    config = json.loads(text)
    display = config.get("display", {}) if isinstance(config, dict) else None
    if not isinstance(display, dict):
        raise ValueError("not a JSON object with a display object")
    return config, display


def hud_gaps(display):
    return [words for key, value, words in HUD_PINS if display.get(key, False) is not value]


def main(argv):
    if argv[:1] in (["hud-missing"], ["hud-merge"]):
        verb, path = argv
        # The real file: a write through a symlink would replace the link.
        path = os.path.realpath(path)
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            config, display = hud_display(text)
        except (OSError, ValueError) as error:
            sys.exit(f"claude_settings.py: {path}: {error}")
        gaps = hud_gaps(display)
        if verb == "hud-missing":
            for gap in gaps:
                print(gap)
        elif gaps:
            for key, value, words in HUD_PINS:
                if words in gaps:
                    display[key] = value
            config["display"] = display
            write(path, json.dumps(config, indent=2, ensure_ascii=False) + "\n", text)
        return
    if argv[:1] in (["rtk-missing"], ["rtk-merge"]):
        verb, path = argv
        # The real file: a write through a symlink would replace the link.
        path = os.path.realpath(path)
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        gap = rtk_gap(text)
        if verb == "rtk-missing":
            print(gap)
        elif gap.startswith("DIFFERS"):
            sys.exit(f"claude_settings.py: {gap}")
        elif gap:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write(path, rtk_merge(text), text)
        return
    if argv[:1] in (["pref-missing"], ["pref-merge"]):
        verb, path, key, value = argv
        value = json.loads(value)
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = ""
        if verb == "pref-missing":
            print(pref_gap(text, key, value))
            return
        if pref_gap(text, key, value):
            merged = pref_merge(text, key, value)
            if pref_gap(merged, key, value):
                sys.exit(f"claude_settings.py: the merged {path} does not hold {key}")
            write(path, merged, text)
        return
    if argv[:1] in (["codex-missing"], ["codex-merge"]) and argv[2:] == ["--off"]:
        verb, path = argv[:2]
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        gap = codex_off_gap(text)
        if verb == "codex-missing":
            print(gap)
        elif gap.startswith("DIFFERS"):
            sys.exit(f"claude_settings.py: {gap}")
        elif gap:
            write(path, codex_off_merge(text), text)
        return
    if argv[:1] in (["codex-missing"], ["codex-merge"]):
        verb, path, endpoint, protocol = argv
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        block = codex_otel(endpoint, protocol)
        gap = codex_gap(text, block)
        if verb == "codex-missing":
            print(gap)
        elif gap.startswith("DIFFERS"):
            sys.exit(f"claude_settings.py: {gap}")
        elif gap:
            merged = codex_merge(text, block)
            if codex_gap(merged, block) or not toml_holds(text, merged, block):
                sys.exit("claude_settings.py: the merged config.toml does not hold [otel]; set it by hand")
            write(path, merged, text)
        return
    if argv[:1] in (["codex-hub-missing"], ["codex-hub-merge"]):
        verb, path, hub_json = argv
        address, why = hub_address(hub_json)
        if address is None:
            if verb == "codex-hub-merge":
                sys.exit(f"claude_settings.py: {why}")
            print(f"SKIP {why}")
            return
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        gap = codex_hub_gap(text, address)
        if verb == "codex-hub-missing":
            print(gap)
        elif gap.startswith("DIFFERS"):
            sys.exit(f"claude_settings.py: {gap}")
        elif gap:
            merged = codex_hub_merge(text, address)
            try:
                holds = hub_holds(tomllib.loads(text), tomllib.loads(merged), address)
            except tomllib.TOMLDecodeError:
                holds = False
            if not holds:
                sys.exit("claude_settings.py: the merged config.toml does not hold only the sd-hub profile; set it by hand")
            write(path, merged, text)
        return
    verb, path, *extra = argv
    if verb.startswith("local-"):
        try:
            text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            gaps = local_gaps(text)
        except (OSError, ValueError) as error:
            sys.exit(f"claude_settings.py: {path}: {error}")
        if verb == "local-missing":
            for gap in gaps:
                print(gap)
        elif gaps:
            write(path, local_merge(text), text)
        return
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if verb.startswith("opencode-"):
        gaps = opencode_missing(load_jsonc(text))
        if verb == "opencode-missing":
            for gap in gaps:
                print(gap)
        elif gaps and gaps[0].startswith("permission.read"):
            write(path, opencode_merge(text), text)
        return
    settings = json.loads(text)
    otel = otel_env(*extra[1:]) if extra[:1] == ["--otel"] and len(extra) == 4 else None
    off = extra == ["--otel-off"]
    if extra and otel is None and not off:
        sys.exit("usage: claude_settings.py missing|merge FILE [--otel ENDPOINT PROTOCOL HOST | --otel-off]")
    if verb == "missing":
        for gap in missing(settings, otel, off):
            print(gap)
    elif verb == "merge" and missing(settings, otel, off):
        write(path, json.dumps(merge(settings, otel, off), indent=2, ensure_ascii=False) + "\n", text)
    elif verb != "merge":
        sys.exit("usage: claude_settings.py missing|merge|opencode-missing|opencode-merge|local-missing|local-merge FILE"
                 f" | pref-missing|pref-merge FILE KEY VALUE (got {verb})")


def write(path, text, before):
    """Replace PATH with TEXT if it still holds BEFORE, the text the merge
    read ("" for no file), as a compare-and-swap no save can slip past
    (review of sd:13949). The file is renamed aside first, so the bytes
    compared are the bytes displaced; TEXT goes in with a link, which fails
    when a save made a new file meanwhile. On a change or an unreadable
    aside file the operator's file stays: put back, or kept aside and named.
    The temporary and the aside file have names of their own, so no file
    beside PATH is overwritten (review of sd:13970). PATH is missing for
    the moment between the rename and the link."""
    directory = os.path.dirname(path) or "."
    prefix = "." + os.path.basename(path) + "."
    fd, temporary = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            shutil.copymode(path, temporary)
        except FileNotFoundError:
            # A new file gets the mode open() gives, not mkstemp's 0600.
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(temporary, 0o666 & ~mask)
        fd, aside = tempfile.mkstemp(prefix=prefix, suffix=".displaced", dir=directory)
        os.close(fd)
        try:
            os.rename(path, aside)
        except FileNotFoundError:
            os.unlink(aside)
            aside = None
        if not holds(aside, before):
            put_back(aside, path)
        try:
            os.link(temporary, path)
        except FileExistsError:
            put_back(aside, path)
        except OSError as error:
            put_back(aside, path, f"not written: {error}")
        if not holds(aside, before):
            sys.exit(f"claude_settings.py: {path} took a write while it was merged; that write is in {aside}")
        if aside is not None:
            os.unlink(aside)
    finally:
        os.unlink(temporary)


def holds(path, before):
    """True when PATH (None: no file) reads as BEFORE; an unreadable file
    does not."""
    if path is None:
        return before == ""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read() == before
    except (OSError, ValueError):
        return False


def put_back(aside, path, reason="changed while it was merged; left as it is"):
    """Return the displaced file ASIDE to PATH, keep it aside when a save
    made a new PATH meanwhile, and stop: the merge is not written."""
    why = f"claude_settings.py: {path} {reason}"
    if aside is None:
        sys.exit(why)
    try:
        os.link(aside, path)
    except FileExistsError:
        sys.exit(f"{why}, and the file it replaced is in {aside}")
    except OSError:
        # No hard links here: a rename puts it back unless a save came first.
        if os.path.lexists(path):
            sys.exit(f"{why}, and the file it replaced is in {aside}")
        os.rename(aside, path)
        sys.exit(why)
    os.unlink(aside)
    sys.exit(why)


if __name__ == "__main__":
    main(sys.argv[1:])
