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

GH_WRITE = re.compile(
    r"(pr|issue|release|repo|label|secret|workflow|ruleset)\s+"
    r"(create|comment|edit|merge|close|reopen|delete|review|ready|lock|unlock|upload|set|sync)\b")
API_WRITE = re.compile(r"(-X|--method|--request)[=\s]*(POST|PUT|PATCH|DELETE)\b", re.IGNORECASE)

# Bash: writing verbs against GitHub or Google, anywhere in the command.
BASH_WRITE = re.compile(
    r"(gh\s+" + GH_WRITE.pattern + r"|gh\s+api\b[^\n]*(-X|--method)\s*(POST|PUT|PATCH|DELETE)"
    r"|git(\s+-C\s+\S+)*\s+push|curl\b[^\n]*(-X|--request)\s*(POST|PUT|PATCH|DELETE))",
    re.IGNORECASE,
)

# github.com/<owner>/..., git@github.com:<owner>/..., api.github.com/repos/<owner>/...
URL_OWNER = re.compile(
    r"github\.com(?::\d+)?[:/]+(?:repos/)?([A-Za-z0-9][A-Za-z0-9-]*)(?:/|\.git\b|$)", re.IGNORECASE)
GIT_TIMEOUT = 5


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


def remote_owner(url):
    """The owner of a remote URL: GitHub's, else the segment before the repo's name.

    The fallback covers an ssh host alias (`work:<owner>/<repo>`) or a GitHub
    Enterprise host; a local path names its parent folder, which errs on refusing.
    """
    match = re.search(r"[:/]([^/:]+)/[^/:]+?(?:\.git)?/*$", url)
    return url_owner(url) or (match.group(1).lower() if match else url.lower())


def text_owners(text, owners):
    """The text rule: a slash may precede the owner (`repos/aaif/`), but a word
    character, dot or dash rules the match out (`my-aaif/`)."""
    low = text.lower()
    return {o for o in owners if re.search(r"(?<![\w.-])%s/" % re.escape(o), low)}


def git_out(cwd, *args):
    try:
        result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                                text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def push_remote(cwd):
    """The remote a bare `git push` uses: the branch's push remote, else origin."""
    branch = git_out(cwd, "symbolic-ref", "--quiet", "--short", "HEAD")
    for key in ([f"branch.{branch}.pushRemote"] if branch else []) + ["remote.pushDefault"] + (
            [f"branch.{branch}.remote"] if branch else []):
        name = git_out(cwd, "config", "--get", key)
        if name:
            return name
    return "origin"


def remote_owners(cwd, name):
    """Owners of the remote NAME (or of every remote for None); None if unreadable."""
    names = [name] if name else (git_out(cwd, "remote") or "").split()
    owners = set()
    for remote in names:
        url = git_out(cwd, "remote", "get-url", "--push", remote)
        if url is None:
            return None
        owners.add(remote_owner(url))
    return owners if names else None


def segments(command):
    """The command's simple commands as token lists, or None if it will not split."""
    try:
        # A newline ends a command; inside quotes it only splits prose, harmlessly.
        lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    parts, current = [], []
    for token in tokens:
        if token and set(token) <= set(";&|"):
            parts.append(current)
            current = []
        else:
            current.append(token)
    parts.append(current)
    return [p for p in parts if p]


def strip_prefix(tokens):
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
        tokens = tokens[1:]
    if tokens[:2] == ["rtk", "proxy"]:
        tokens = tokens[2:]
    elif tokens[:1] == ["rtk"]:
        tokens = tokens[1:]
    return tokens


def flag_value(tokens, *flags):
    for i, token in enumerate(tokens):
        for flag in flags:
            if token == flag and i + 1 < len(tokens):
                return tokens[i + 1]
            if token.startswith(flag + "=") and flag.startswith("--"):
                return token[len(flag) + 1:]
    return None


def bash_targets(command, cwd, protected):
    """Owners the command's writes go to; None when it cannot tell (use the text rule)."""
    parts = segments(command)
    if parts is None:
        return None
    owners, writes = set(), 0
    for tokens in parts:
        tokens = strip_prefix(tokens)
        if not tokens:
            continue
        head = tokens[0]
        if head == "cd":
            target = os.path.expanduser(tokens[1]) if len(tokens) > 1 else os.path.expanduser("~")
            cwd = os.path.normpath(os.path.join(cwd, target))
        elif head == "git":
            here, rest = cwd, tokens[1:]
            while rest[:1] == ["-C"] and len(rest) > 1:
                here = os.path.normpath(os.path.join(here, os.path.expanduser(rest[1])))
                rest = rest[2:]
            if rest[:1] != ["push"]:
                continue
            writes += 1
            words = [t for t in rest[1:] if not t.startswith("-")]
            if words and url_owner(words[0]):
                owners.add(url_owner(words[0]))
                continue
            found = remote_owners(here, words[0] if words else push_remote(here))
            if found is None:
                return None
            owners |= found
        elif head == "gh":
            text = " ".join(tokens[1:])
            api = tokens[1:2] == ["api"]
            if not (GH_WRITE.match(text) or (api and API_WRITE.search(text))):
                continue
            writes += 1
            repo = flag_value(tokens, "-R", "--repo")
            if api:
                endpoint = next((t for t in tokens[2:] if re.match(r"/?repos/", t)), "")
                match = re.match(r"/?repos/([^/]+)/", endpoint)
                if match:
                    owners.add(match.group(1).lower())
                    continue
                return None
            if repo:
                # OWNER/REPO, HOST/OWNER/REPO or a URL: the owner is next to last.
                parts = repo.rstrip("/").split("/")
                owners.add(url_owner(repo) or parts[-2 if len(parts) > 1 else 0].lower())
                continue
            found = remote_owners(cwd, None)
            if found is None:
                return None
            owners |= found
        elif head == "curl":
            if not API_WRITE.search(" ".join(tokens)):
                continue
            writes += 1
            for token in tokens[1:]:
                owners.add(url_owner(token))
                owners |= text_owners(token, protected)
    if writes == 0 and BASH_WRITE.search(command):
        return None  # a write the split did not see (`sh -c`, `eval`): use the text rule
    return owners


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
        owner = str(args.get("owner", "")).lower()
        targets = {k: v for k, v in args.items() if k not in GITHUB_FREE_TEXT}
        blob = json.dumps(targets).lower()
        hit = owner if owner in owners else next(
            (o for o in owners if ("%s/" % o) in blob or ("github.com/%s" % o) in blob), None)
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
        blob = json.dumps(args).lower()
        hit = next((d for d in domains if d in blob), None)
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
        low = cmd.lower()
        if any(d in low for d in domains) or any(i in cmd for i in drive_ids):
            touches = True
        else:
            cwd = str(payload.get("cwd") or os.getcwd())
            targets = bash_targets(cmd, cwd, owners)
            touches = bool(text_owners(cmd, owners) if targets is None else targets & owners)
        if touches:
            deny("Blocked: this command writes to a protected upstream namespace "
                 "(AAIF or an upstream protocol org). Reads are fine; pushes, PRs, "
                 "comments and API mutations are not.")
        sys.exit(0)

    sys.exit(0)


if __name__ == "__main__":
    main()
