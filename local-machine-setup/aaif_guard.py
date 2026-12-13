#!/usr/bin/env python3
"""PreToolUse guard: never write to namespaces that are not ours (sd:13952).

The protected namespaces are `aaif-protected.json` beside this file (the
GitHub owners and mail domains, all public), plus the optional overlay
`<config>/machine-setup/aaif-protected.json`, whose lists add to them: the
Drive file and folder IDs live there, outside this public repository.

GitHub tools are deny-by-default for writes: a tool touching a protected owner
is blocked unless it is on the read-only allowlist, so a new write tool is
blocked rather than permitted. Reads are never blocked.

A Bash push or `gh` write is judged by the owner of the remote it goes to,
matched exactly: a checkout path that names the org is not a target. A
command the guard cannot take apart falls back to the text rule.

Exit 0 with no output = allow.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import system_tools_config

CONFIG = HERE / "aaif-protected.json"
KEYS = ("github_owners", "drive_ids", "mail_domains")

# GitHub MCP tools that only read. Anything not here counts as a write.
GITHUB_READ_ONLY = {
    "get_file_contents", "get_commit", "list_commits", "list_branches",
    "list_tags", "get_tag", "list_releases", "get_latest_release",
    "get_release_by_tag", "list_issues", "issue_read", "list_issue_types",
    "list_issue_fields", "list_pull_requests", "pull_request_read",
    "list_repository_collaborators", "get_label", "get_teams",
    "get_team_members", "get_me", "get_copilot_job_status",
    "search_repositories", "search_code", "search_issues",
    "search_pull_requests", "search_commits", "search_users",
}

# GitHub MCP arguments that carry prose or file content, never a target.
GITHUB_FREE_TEXT = {
    "body", "title", "commit_message", "commit_title", "message", "content",
    "description", "comment", "text",
}

# Workspace tools that change a Drive object, a Doc/Sheet/Slide, or its sharing.
WORKSPACE_WRITE = re.compile(
    r"(create|update|modify|delete|trash|untrash|copy|share|insert|format|"
    r"batch_update|find_and_replace|import_to|set_drive|manage_drive|"
    r"manage_document_comment|create_version|upload|add_)"
)

# A Bash command that may write to GitHub: the gate before any parsing. It is
# loose on purpose; the parser below decides, and every write it parses must
# pass this gate first.
BASH_WRITE = re.compile(r"\bgit\b[\s\S]*\bpush\b|\bgh\b|\bcurl\b")

# gh command groups that name a repository, and the verbs in them that only read.
GH_GROUPS = {"pr", "issue", "release", "repo", "label", "secret", "variable",
             "workflow", "run", "ruleset", "cache"}
GH_READS = {"view", "list", "status", "diff", "checks", "clone", "download", "watch",
            "checkout", "get", "check", "fork"}

# Flags whose next token (or the rest of a short cluster) is their value.
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                    "--config-env", "--exec-path", "--super-prefix", "--list-cmds"}
GIT_PUSH_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
GH_API_SHORT = set("XfFHpqtR")
CURL_SHORT = set("XdFTHoeuAbcCEKmrwxyYzQ")
GH_API_VALUE = {"-X", "--method", "--field", "--raw-field", "--input", "--header",
                "--jq", "--template", "--hostname", "--preview", "--cache"}
API_FIELDS = {"-f", "-F", "--field", "--raw-field", "--input"}
CURL_DATA = {"-d", "-F", "-T", "--data", "--data-ascii", "--data-binary", "--data-raw",
             "--data-urlencode", "--json", "--form", "--form-string", "--upload-file"}
WRAPPERS = {"command", "exec", "nohup", "time", "sudo", "nice", "builtin"}
SHELLS = {"sh", "bash", "zsh", "dash"}

# github.com/<owner>/..., git@github.com:<owner>/..., api.github.com/repos/<owner>/...
URL_OWNER = re.compile(
    r"github\.com(?::\d+)?[:/]+(?:repos/)?([A-Za-z0-9][A-Za-z0-9-]*)(?:/|\.git\b|$)", re.IGNORECASE)
# A token that is itself a GitHub URL, not prose that cites one.
GITHUB_URL = re.compile(r"(?:[a-z+]+://)?(?:[\w.-]+@)?(?:[\w-]+\.)*github\.com[:/]", re.IGNORECASE)
OWNER_REPO = re.compile(r"[\w.-]+/[\w.-]+")
GIT_TIMEOUT = 5


class Unknown(Exception):
    """The guard cannot tell where a write goes: the text rule decides."""


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


def read_list(path, required):
    """The three lists of one config file; {} for an absent optional file."""
    if not required and not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    lists = {key: data.get(key, []) for key in KEYS}
    for key, value in lists.items():
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise ValueError(f"{key} is not a list of names")
    return lists


def load_config():
    overlay = system_tools_config.config_dir("machine-setup") / "aaif-protected.json"
    merged = {key: set() for key in KEYS}
    for path, required in ((CONFIG, True), (overlay, False)):
        try:
            lists = read_list(path, required)
        except (OSError, ValueError) as error:
            # A missing or broken list must not silently disable the guard.
            deny(f"aaif_guard: cannot read {path} ({error}): refusing until the "
                 "protected-namespace list is restored.")
        for key, value in lists.items():
            merged[key].update(value)
    return merged


def url_owner(text):
    match = URL_OWNER.search(text)
    return match.group(1).lower() if match else None


def token_owner(token):
    """The owner a token names when the token is itself a GitHub URL."""
    return url_owner(token) if GITHUB_URL.match(token) else None


def remote_owner(url):
    """The owner of a remote URL: GitHub's, else the segment before the repo's name.

    The fallback covers an ssh host alias (`work:<owner>/<repo>`) or a GitHub
    Enterprise host; a local path names its parent folder, which errs on refusing.
    """
    match = re.search(r"[:/]([^/:]+)/[^/:]+?(?:\.git)?/*$", url)
    return url_owner(url) or (match.group(1).lower() if match else url.lower())


def repo_owner(repo):
    """OWNER/REPO, HOST/OWNER/REPO or a URL: the owner is next to last."""
    parts = repo.rstrip("/").split("/")
    return url_owner(repo) or parts[-2 if len(parts) > 1 else 0].lower()


def text_owners(text, owners):
    """The text rule: a slash may precede the owner (`repos/aaif/`), but a word
    character, dot or dash rules the match out (`my-aaif/`)."""
    low = text.lower()
    return {o for o in owners if re.search(r"(?<![\w.-])%s/" % re.escape(o), low)}


def domain_hit(text, domains):
    """A protected mail domain or one of its subdomains, on a host boundary."""
    low = text.lower()
    return next((d for d in domains
                 if re.search(r"(?<![\w-])%s(?![\w-]|\.[\w-])" % re.escape(d), low)), None)


class Git:
    """git run where the command would run it: its directory, -c values and env."""

    def __init__(self, cwd, env, configs=()):
        self.cwd, self.env, self.configs = cwd, env, list(configs)

    def out(self, *args):
        cmd = ["git", "-C", str(self.cwd)]
        for value in self.configs:
            cmd += ["-c", value]
        try:
            result = subprocess.run(cmd + list(args), capture_output=True, text=True,
                                    timeout=GIT_TIMEOUT, env=self.env, check=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None  # ValueError: a NUL byte in an argument
        return result.stdout.strip() if result.returncode == 0 else None

    def push_remote(self):
        """The remote a bare `git push` uses: the branch's push remote, else origin."""
        branch = self.out("symbolic-ref", "--quiet", "--short", "HEAD")
        keys = [f"branch.{branch}.pushRemote"] if branch else []
        keys += ["remote.pushDefault"] + ([f"branch.{branch}.remote"] if branch else [])
        for key in keys:
            name = self.out("config", "--get", key)
            if name:
                return name
        return "origin"

    def owners(self, name):
        """Owners of every push URL of remote NAME, or of every remote for None."""
        names = [name] if name else (self.out("remote") or "").split()
        if not names:
            raise Unknown
        owners = set()
        for remote in names:
            urls = self.out("remote", "get-url", "--push", "--all", remote)
            if urls is None:
                if name and ("/" in name or ":" in name):
                    return {remote_owner(name)}  # a URL or path, not a remote name
                raise Unknown
            owners |= {remote_owner(url) for url in urls.splitlines()}
        return owners


def strip_comments(command):
    """The command with shell comments dropped and unquoted newlines as `;`.

    A `#` starts a comment only at the start of a word, outside quotes; a
    newline inside quotes stays prose.
    """
    out, quote, i = [], None, 0
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(command):
                out.append(command[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == "\\" and i + 1 < len(command):
            out.append(command[i:i + 2])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (not out or out[-1][-1:] in " \t\n;&|()"):
            while i < len(command) and command[i] != "\n":
                i += 1
            continue
        elif ch == "\n":
            ch = ";"
        out.append(ch)
        i += 1
    return "".join(out)


def tokenize(command):
    """Shell words and operators (`;`, `&&`, `|`, `(`, `)`); Unknown if it will not split."""
    lexer = shlex.shlex(strip_comments(command), posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError as error:
        raise Unknown from error


def options(tokens, value_flags, short_values=frozenset()):
    """(flag, value) pairs and positional words of an argument list.

    Takes `--flag=value`, `--flag value`, `-f value`, `-fvalue`, `-f=value`
    and a cluster of short flags (`-sXPOST`).
    """
    flags, words, i = [], [], 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token == "--":
            words += tokens[i:]
            break
        if token.startswith("--"):
            name, eq, value = token.partition("=")
            if not eq and name in value_flags and i < len(tokens):
                value, i = tokens[i], i + 1
            flags.append((name, value))
        elif token.startswith("-") and len(token) > 1:
            for j, letter in enumerate(token[1:], 1):
                name = "-" + letter
                if name in value_flags or letter in short_values:
                    value = token[j + 1:]
                    if not value and i < len(tokens):
                        value, i = tokens[i], i + 1
                    flags.append((name, value.removeprefix("=")))
                    break
                flags.append((name, ""))
        else:
            words.append(token)
    return flags, words


def method(flags, data_flags, get_flags):
    """The HTTP method: the one named, else POST when a body is sent."""
    named = [value.upper() for name, value in flags if name in ("-X", "--method", "--request")]
    if named:
        return named[-1]
    if any(name in get_flags for name, _ in flags):
        return "GET"
    return "POST" if any(name in data_flags for name, _ in flags) else "GET"


class Shell:
    """Walks a command's simple commands and collects the owners its writes go to."""

    def __init__(self, cwd, env, protected):
        self.cwd, self.env, self.protected = cwd, dict(env), protected
        self.owners, self.writes = set(), 0

    def run(self, command):
        tokens = tokenize(command)
        stack, words = [], []
        for token in tokens + [";"]:
            if token and set(token) <= set(";&|()"):
                if words:
                    self.simple(words)
                words = []
                if "(" in token:
                    stack.append(self.cwd)
                if ")" in token and stack:
                    self.cwd = stack.pop()
            else:
                words.append(token)
        return self.owners

    def simple(self, words):
        env = dict(self.env)
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            key, _, value = words.pop(0).partition("=")
            env[key] = value
        if not words:
            self.env = env  # `A=B` alone sets it for what follows
            return
        head = os.path.basename(words[0])
        if head == "export":
            for word in words[1:]:
                key, eq, value = word.partition("=")
                if eq:
                    self.env[key] = value
            return
        if head in WRAPPERS or head == "env" or words[:2] == ["rtk", "proxy"] or head == "rtk":
            rest = words[2:] if words[:2] == ["rtk", "proxy"] else words[1:]
            while rest and (rest[0].startswith("-") or (head == "env" and "=" in rest[0])):
                key, eq, value = rest.pop(0).partition("=")
                if eq and not key.startswith("-"):
                    env[key] = value
            saved, self.env = self.env, env
            try:
                if rest:
                    self.simple(rest)
            finally:
                self.env = saved
            return
        if head in ("cd", "pushd"):
            target = os.path.expanduser(words[1]) if len(words) > 1 else os.path.expanduser("~")
            self.cwd = os.path.normpath(os.path.join(self.cwd, target))
            return
        if head in SHELLS and "-c" in words:
            inner = words[words.index("-c") + 1:words.index("-c") + 2]
            if not inner:
                raise Unknown
            self.nested(inner[0], env)
            return
        if head == "eval":
            self.nested(" ".join(words[1:]), env)
            return
        handler = {"git": self.git, "gh": self.gh, "curl": self.curl}.get(head)
        if handler:
            handler(words[1:], env)
        elif BASH_WRITE.search(" ".join(words)):
            raise Unknown  # a write this parser cannot see into (xargs, $(...), a script)

    def nested(self, command, env):
        inner = Shell(self.cwd, env, self.protected)
        self.owners |= inner.run(command)
        self.writes += inner.writes

    def git(self, args, env):
        flags, i = [], 0
        while i < len(args) and args[i].startswith("-"):
            name, eq, value = args[i].partition("=")
            i += 1
            if name in GIT_GLOBAL_VALUE and not eq:
                if i >= len(args):
                    raise Unknown
                value, i = args[i], i + 1
            flags.append((name, value))
        if args[i:i + 1] != ["push"]:
            return
        self.writes += 1
        cwd, configs = self.cwd, []
        for name, value in flags:
            if name == "-C":
                cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
            elif name == "-c":
                configs.append(value)
            elif name == "--git-dir":
                env = dict(env, GIT_DIR=os.path.join(cwd, os.path.expanduser(value)))
            elif name == "--work-tree":
                env = dict(env, GIT_WORK_TREE=os.path.join(cwd, os.path.expanduser(value)))
            elif name == "--config-env":
                raise Unknown
        repo = Git(cwd, env, configs)
        pushed, words = options(args[i + 1:], GIT_PUSH_VALUE)
        named = [value for name, value in pushed if name == "--repo"]
        target = named[-1] if named else (words[0] if words else None)
        if target and token_owner(target):
            self.owners.add(token_owner(target))
        else:
            self.owners |= repo.owners(target or repo.push_remote())

    def gh(self, args, env):
        if not args:
            return
        if args[0] == "api":
            flags, words = options(args[1:], GH_API_VALUE, GH_API_SHORT)
            if method(flags, API_FIELDS, ()) == "GET":
                return
            self.writes += 1
            endpoint = next((w for w in words if re.match(r"/?repos/", w) or token_owner(w)), "")
            match = re.match(r"/?repos/([^/]+)/", endpoint)
            if match:
                self.owners.add(match.group(1).lower())
            elif token_owner(endpoint):
                self.owners.add(token_owner(endpoint))
            else:
                raise Unknown  # graphql or another endpoint naming no repository
            return
        if args[0] not in GH_GROUPS:
            if args[0].startswith("-"):
                raise Unknown
            return
        if len(args) < 2 or args[1].startswith("-") or args[1] in GH_READS:
            return
        self.writes += 1
        flags, words = options(args[2:], {"-R", "--repo"})
        found = {repo_owner(v) for name, v in flags if name in ("-R", "--repo") and v}
        found |= {token_owner(w) for w in words if token_owner(w)}
        if args[0] == "repo":
            found |= {repo_owner(w) for w in words if OWNER_REPO.fullmatch(w)}
        if not found and env.get("GH_REPO"):
            found.add(repo_owner(env["GH_REPO"]))
        if not found:
            found = Git(self.cwd, env).owners(None)
        self.owners |= found

    def curl(self, args, env):
        flags, words = options(args, CURL_DATA | {"-X", "--request", "-H", "--header",
                                                  "-o", "--output", "-u", "--user", "--url"},
                               CURL_SHORT)
        if method(flags, CURL_DATA, ("-G", "--get")) == "GET":
            return
        self.writes += 1
        for token in words + [value for name, value in flags if name == "--url"]:
            self.owners.add(url_owner(token))
            self.owners |= text_owners(token, self.protected)


def bash_targets(command, cwd, protected):
    """(owners, writes) of the command; None when it cannot tell (use the text rule)."""
    shell = Shell(cwd, os.environ, protected)
    try:
        return shell.run(command), shell.writes
    except (Unknown, RecursionError):  # nested past the stack: the text rule decides
        return None


def github_targets(args):
    """Owners a GitHub tool's arguments name as its target, matched exactly.

    `owner` and `organization` are owners; `repo` and its kin may be OWNER/REPO;
    any other value counts only when it is itself a GitHub URL. Paths, branches,
    heads and prose are never targets.
    """
    found = set()

    def walk(key, value):
        if key in GITHUB_FREE_TEXT:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk(k, v)
        elif isinstance(value, list):
            for v in value:
                walk(key, v)
        elif isinstance(value, str):
            if key in ("owner", "organization", "org"):
                found.add(value.lower())
            elif key in ("repo", "repository", "full_name", "repo_full_name") and "/" in value:
                found.add(repo_owner(value))
            elif token_owner(value):
                found.add(token_owner(value))

    walk(None, args)
    return found


def main():
    try:
        payload = json.load(sys.stdin)
        tool = str(payload.get("tool_name") or "")
        args = payload.get("tool_input") or {}
        if not isinstance(args, dict):
            raise ValueError
    except (ValueError, AttributeError):
        sys.exit(0)

    cfg = load_config()
    owners = {o.lower() for o in cfg["github_owners"]}
    drive_ids = cfg["drive_ids"]
    domains = [d.lower() for d in cfg["mail_domains"]]

    # --- GitHub -----------------------------------------------------------
    if tool.startswith("mcp__github__"):
        action = tool[len("mcp__github__"):]
        hit = next(iter(sorted(github_targets(args) & owners)), None)
        if hit and action not in GITHUB_READ_ONLY:
            deny("Blocked: `%s` would write to `%s`, a protected upstream namespace "
                 "(local-machine-setup/aaif-protected.json). The AAIF setup is "
                 "read-only against every source but the operator's own Notion pages. "
                 "Report the finding instead of filing it upstream." % (tool, hit))
        sys.exit(0)

    # --- Mail: never post to an AAIF list or reply to AAIF senders ---------
    # Checked before the Drive branch: the Gmail send tools share its prefix.
    if tool.startswith(("mcp__workspace-mcp__send", "mcp__workspace-mcp__reply",
                        "mcp__workspace-mcp__draft", "mcp__claude_ai_Gmail__send",
                        "mcp__claude_ai_Gmail__reply", "mcp__claude_ai_Gmail__forward",
                        "mcp__claude_ai_Gmail__create_draft", "mcp__gmail__send")):
        hit = domain_hit(json.dumps(args), domains)
        if hit:
            deny("Blocked: `%s` would send mail involving `%s`. The AAIF setup reads "
                 "the mailing lists and never posts to them." % (tool, hit))
        sys.exit(0)

    # --- Google Drive / Docs / Sheets / Slides ----------------------------
    if tool.startswith(("mcp__workspace-mcp__", "mcp__claude_ai_Google_Drive__")):
        action = tool.split("__")[-1]
        blob = json.dumps(args)
        hit = next((i for i in drive_ids if i in blob), None)
        if hit and WORKSPACE_WRITE.search(action):
            deny("Blocked: `%s` would modify AAIF Drive object `%s`, which belongs to "
                 "the working group. The running-notes docs, the WG folder and the "
                 "taxonomy sheet are read-only sources." % (tool, hit))
        sys.exit(0)

    # --- Bash -------------------------------------------------------------
    if tool == "Bash":
        cmd = str(args.get("command", ""))
        if not BASH_WRITE.search(cmd):
            sys.exit(0)
        cwd = str(payload.get("cwd") or os.getcwd())
        parsed = bash_targets(cmd, cwd, owners)
        if parsed is None:
            touches = bool(text_owners(cmd, owners))
        else:
            touches = bool(parsed[0] & owners)
        # A write that names a protected mail domain or Drive object.
        if parsed is None or parsed[1]:
            touches = touches or bool(domain_hit(cmd, domains)) or any(i in cmd for i in drive_ids)
        if touches:
            deny("Blocked: this command writes to a protected upstream namespace "
                 "(AAIF or an upstream protocol org). Reads are fine; pushes, PRs, "
                 "comments and API mutations are not.")
        sys.exit(0)

    sys.exit(0)


if __name__ == "__main__":
    main()
