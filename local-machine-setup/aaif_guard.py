#!/usr/bin/env python3
"""PreToolUse guard: never write to namespaces that are not ours (sd:13952).

The protected namespaces are `aaif-protected.json` beside this file (the
GitHub owners and mail domains, all public), plus the optional overlay
`<config>/machine-setup/aaif-protected.json`, whose lists add to them: the
Drive file and folder IDs live there, outside this public repository.

GitHub tools are deny-by-default for writes: a tool touching a protected owner
is blocked unless it is on the read-only allowlist, so a new write tool is
blocked rather than permitted. Reads are never blocked.

A Bash push (a git alias followed to its command, `git send-pack`, a
`git-<name>` program that names a push), `gh` write or
`curl`, `wget` or httpie write is judged by the owner it goes to,
matched exactly: a checkout path that names the org is not a target. One
lexer models the shell (quotes, continuations, comments, redirections); a
part it cannot read adds the text rule and never drops an owner already
found, and a git or gh write whose target the shell computes is refused.
The command `git rebase -x`, `git bisect run` or `git submodule foreach`
runs is read like any other; `git send-email` is judged by the mail
domains of every recipient it reads (sd:14401).
A shape it does not model fully (a here-document, a wrapper or timeout
option, a command substitution) fails closed when the command names a
protected owner or mail domain anywhere.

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
# Any git command counts: an alias may push without the word (sd:13975).
BASH_WRITE = re.compile(r"\b(git|gh|curl|wget|https?|xhs?)\b")

# A write inside a word the parser does not read into (`"$(gh pr merge 1)"`).
HIDDEN_WRITE = re.compile(r"\bgit\b[^;|&]*\b(push|send-pack|send-email)\b|\b(curl|wget|xhs?)\s|\bhttps?\s+[A-Z]+\s"
                          r"|\bgh\s+(api|pr|issue|release|repo|label|secret|variable"
                          r"|workflow|run|ruleset|cache)\b")

# Shell shapes the parser does not model fully, found in the raw text.
UNMODELED = (("a here-document", re.compile(r"(?<!<)<<(?!<)")),
             ("a command substitution", re.compile(r"\$\(|`")))

# gh command groups that name a repository, and the verbs in them that only read.
GH_GROUPS = {"pr", "issue", "release", "repo", "label", "secret", "variable",
             "workflow", "run", "ruleset", "cache"}
GH_READS = {"view", "list", "status", "diff", "checks", "clone", "download", "watch",
            "checkout", "get", "check", "fork", "set-default"}

# Flags whose next token (or the rest of a short cluster) is their value.
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                    "--config-env", "--super-prefix", "--attr-source"}
GIT_PUSH_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
# The git programs known to push, with their value flags. `subtree` and `lfs`
# push only as `git <name> push`; the others always do (sd:14151).
GIT_PUSHERS = {
    "push": GIT_PUSH_VALUE,
    "send-pack": {"--receive-pack", "--exec", "--remote", "--push-option"},
    "http-push": set(),
    "remote-http": set(),
    "remote-https": set(),
    "subtree": {"-P", "--prefix", "-m", "--message", "-b", "--branch", "--annotate", "--onto"},
    "lfs": set(),
}
GIT_PUSH_VERBS = {"subtree", "lfs"}
# git builtins that run a command they are given (sd:14401): each runs at
# the top of the work tree but `submodule foreach`, which runs in each
# submodule, a directory the guard does not resolve.
GIT_RUNNERS = {"submodule": "foreach", "bisect": "run", "rebase": None}
REBASE_VALUE = {"-x", "--exec", "-s", "--strategy", "-X", "--strategy-option", "--onto"}
# `git send-email` and `git format-patch` options that take a value, so the
# value is no patch file or revision.
SEND_EMAIL_VALUE = {
    "--from", "--to", "--cc", "--bcc", "--subject", "--reply-to", "--in-reply-to",
    "--compose-encoding", "--8bit-encoding", "--transfer-encoding",
    "--envelope-sender", "--sendmail-cmd", "--smtp-server", "--smtp-server-option",
    "--smtp-server-port", "--smtp-user", "--smtp-pass", "--smtp-encryption",
    "--smtp-ssl-cert-path", "--smtp-ssl-client-cert", "--smtp-ssl-client-key",
    "--smtp-domain", "--smtp-auth", "--smtp-debug", "--imap-sent-folder",
    "--batch-size", "--relogin-delay", "--identity", "--to-cmd", "--cc-cmd",
    "--header-cmd", "--suppress-cc", "--confirm", "-o", "--output-directory",
    "-v", "--reroll-count", "--subject-prefix", "--base", "--signature",
    "--signature-file", "--suffix", "--start-number", "--add-header",
    "--interdiff", "--range-diff", "--creation-factor", "--filename-max-length",
    "--cover-from-description"}
# A recipient a program computes, by flag or by config key.
SEND_EMAIL_CMD = {"--to-cmd", "--cc-cmd", "--header-cmd"}
SEND_EMAIL_CMD_KEY = re.compile(r"(?m)^sendemail\.(?:\S+\.)?(?:tocmd|cccmd|headercmd) ")
# A patch file is read up to this size; a larger one is refused.
PATCH_CAP = 1 << 24
# Commands that run the program their arguments name: `xargs git-push`.
RUNNERS = {"xargs", "find", "parallel", "watch", "caffeinate", "stdbuf"}
# gh flags that take prose in every command that has them: their value is no target.
GH_VALUE = {"-R", "--repo", "-b", "--body", "-t", "--title", "-F", "--body-file",
            "-n", "--notes", "--notes-file", "--subject", "--description"}
# Value flags per write verb, from each verb's `--help` (gh 2.106). A flag
# missing here is boolean: it takes no word, so a computed word after it
# stays a target and refuses (fails closed).
GH_VERB_VALUE = {
    "pr create": "-a --assignee --attach -B --base -H --head -l --label -m --milestone"
                 " -p --project --recover -r --reviewer -T --template",
    "pr close": "-c --comment",
    "pr comment": "--attach",
    "pr edit": "--add-assignee --add-label --add-project --add-reviewer --attach"
               " -B --base -m --milestone --remove-assignee --remove-label"
               " --remove-project --remove-reviewer",
    "pr lock": "-r --reason",
    "pr merge": "-A --author-email",
    "pr reopen": "-c --comment",
    "issue create": "-a --assignee --attach --blocked-by --blocking -l --label"
                    " -m --milestone --parent -p --project --recover -T --template --type",
    "issue close": "-c --comment --duplicate-of -r --reason",
    "issue comment": "--attach",
    "issue develop": "-b --base --branch-repo --name --worktree",
    "issue edit": "--add-assignee --add-blocked-by --add-blocking --add-label"
                  " --add-project --add-sub-issue --attach -m --milestone --parent"
                  " --remove-assignee --remove-blocked-by --remove-blocking"
                  " --remove-label --remove-project --remove-sub-issue --type",
    "issue lock": "-r --reason",
    "issue reopen": "-c --comment",
    "release create": "--discussion-category --notes-start-tag --target",
    "release edit": "--discussion-category --tag --target",
    "repo create": "-d -g --gitignore -l --license -r --remote -s --source --team"
                   " -p --template",
    "repo edit": "--add-topic --default-branch -d --remove-topic"
                 " --squash-merge-commit-message --visibility",
    "repo sync": "--branch -s --source",
    "label create": "-c --color -d",
    "label edit": "-c --color -d --name",
    "secret delete": "-a --app -e --env -o --org",
    "secret set": "-a --app -e --env --env-file -f -o --org -r --repos -v --visibility",
    "variable delete": "-e --env -o --org",
    "variable set": "-e --env --env-file -f -o --org -r --repos -v --visibility",
    "workflow run": "-r --ref",
    "run rerun": "-j --job",
    "cache delete": "-r --ref",
}
GH_API_SHORT = set("XfFHpqtR")
CURL_SHORT = set("XdFTHoeuAbcCEKmrwxyYzQ")
GH_API_VALUE = {"-X", "--method", "--field", "--raw-field", "--input", "--header",
                "--jq", "--template", "--hostname", "--preview", "--cache"}
API_FIELDS = {"-f", "-F", "--field", "--raw-field", "--input"}
CURL_DATA = {"-d", "-F", "-T", "--data", "--data-ascii", "--data-binary", "--data-raw",
             "--data-urlencode", "--json", "--form", "--form-string", "--upload-file"}
# git builtins: git ignores an alias of one, so none is looked up. A builtin
# missing here is looked up, and an alias of it is followed (fails closed).
GIT_BUILTINS = set("""add am apply bisect blame branch cat-file checkout cherry-pick
    clean clone commit config describe diff fetch for-each-ref format-patch gc grep
    help init log ls-files ls-remote ls-tree merge merge-base mv notes pull rebase
    reflog remote reset restore rev-list rev-parse revert rm shortlog show show-ref
    stash status submodule switch symbolic-ref tag update-ref var version
    worktree""".split())
WGET_VALUE = {"-O", "--output-document", "-o", "--output-file", "-a", "--append-output",
              "-e", "--execute", "-U", "--user-agent", "-P", "--directory-prefix",
              "-t", "--tries", "-T", "--timeout", "-w", "--wait", "-i", "--input-file",
              "-B", "--base", "--header", "--method", "--body-data", "--body-file",
              "--post-data", "--post-file", "--user", "--password"}
WGET_DATA = {"--post-data", "--post-file", "--body-data", "--body-file"}
HTTPIE_VALUE = {"-a", "--auth", "-A", "--auth-type", "-o", "--output", "--session",
                "--session-read-only", "--verify", "--cert", "--cert-key",
                "--cert-key-pass", "--proxy", "--timeout", "--max-redirects", "-s",
                "--style", "--pretty", "-p", "--print", "--format-options",
                "--default-scheme", "--boundary", "--response-charset",
                "--response-mime", "--ssl", "--ciphers", "--max-headers", "--raw"}
# The separator an httpie request item starts with; `==` and `:` add a query
# parameter or header, every other one a body.
HTTPIE_ITEM = re.compile(r"(?:\\.|[^\\:=@])*(:=@|=@|:=|==|=|@|:)")
# Words before a command that run it unchanged.
WRAPPERS = {"command", "exec", "nohup", "time", "sudo", "nice", "builtin", "env", "rtk",
            "if", "then", "else", "elif", "do", "while", "until", "!", "{"}
# Wrapper options that take a value, so the value is not the command (sd:14025).
WRAPPER_VALUE = {
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "time": {"-f", "--format", "-o", "--output"},
    "exec": {"-a"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "sudo": {"-u", "--user", "-g", "--group", "-C", "--close-from", "-D", "--chdir",
             "-h", "--host", "-p", "--prompt", "-r", "--role", "-t", "--type",
             "-U", "--other-user", "-T", "--command-timeout"},
}
# The wrapper options that run the command in another directory.
WRAPPER_CHDIR = {"env": {"-C", "--chdir"}, "sudo": {"-D", "--chdir"}}
# Mail arguments that name a thread, message or draft: its recipients come from it.
MAIL_REF = re.compile(r"thread|draft|message_?id|in_?reply_?to|references")
SHELLS = {"sh", "bash", "zsh", "dash"}

# A GitHub host and the path after it: github.com/<owner>/..., git@github.com:<owner>/...,
# api.github.com/repos/<owner>/..., github.com/orgs/<org>/...
GITHUB_HOST = re.compile(r"((?:[\w-]+\.)*)github\.com(?::\d+)?[:/]+([^\s?#]*)", re.IGNORECASE)
# A token that is itself a GitHub URL, not prose that cites one.
GITHUB_URL = re.compile(r"(?:[a-z+]+://)?(?:[\w.-]+@)?(?:[\w-]+\.)*github\.com[:/]\S*",
                        re.IGNORECASE)
OWNER_REPO = re.compile(r"[\w.-]+/[\w.-]+")
# REST paths whose second segment is the owner, and those that name no namespace.
API_OWNED = {"repos", "orgs", "users"}
API_UNOWNED = {"user", "gists", "notifications", "markdown", "rate_limit", "search",
               "meta", "emojis", "octocat", "zen", "events", "feeds"}
MAIL_TO = {"to", "cc", "bcc", "recipient", "recipients"}
VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
GIT_TIMEOUT = 5


class Unknown(Exception):
    """The guard cannot tell where a write goes: the text rule decides."""


class Word(str):
    """A shell word; `dynamic` when the shell computes part of it (`$x`, `$(...)`).

    `bare` is its text without its command substitutions, which are read apart.
    """

    dynamic = False
    bare = None


class Op(str):
    """A shell operator: `;`, `&&`, `|`, `(` or `)`."""


class Sub(str):
    """The command inside a `$(...)` or backtick substitution."""


class Feed(str):
    """An input redirection (`<`, `<<`, `<<<`): the command reads a body from it."""


def word(text, dynamic=False):
    made = Word(text)
    made.dynamic = bool(dynamic)
    return made


def is_dynamic(value):
    return getattr(value, "dynamic", False)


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


def api_owner(path):
    """The owner a REST path names, None for a path with no namespace.

    Unknown for one that names it by id or not at all (`repositories/1`, `graphql`).
    """
    parts = [p for p in path.split("?")[0].split("#")[0].split("/") if p]
    if parts[:2] == ["api", "v3"]:
        parts = parts[2:]
    if len(parts) > 1 and parts[0] in API_OWNED:
        return parts[1].lower()
    if parts and parts[0] in API_UNOWNED:
        return None
    raise Unknown


def url_owner(text):
    """The owner a GitHub URL in TEXT names, else None; Unknown for an API path by id."""
    match = GITHUB_HOST.search(text)
    if not match:
        return None
    host, path = match.group(1).lower(), match.group(2)
    if host.startswith(("api.", "uploads.")) or path.startswith("api/v3/"):
        return api_owner(path)
    parts = [p for p in path.split("/") if p]
    if len(parts) > 1 and parts[0] in ("orgs", "users", "organizations"):
        parts = parts[1:]
    return parts[0].removesuffix(".git").lower() if parts else None


def token_owner(token):
    """The owner a token names when the whole token is a GitHub URL."""
    return url_owner(token) if GITHUB_URL.fullmatch(token) else None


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


def named_anywhere(text, owners):
    """A protected owner named anywhere in TEXT as a whole name (`/aaif/`, not `aaif-x`)."""
    low = text.lower()
    return next((o for o in sorted(owners)
                 if re.search(r"(?<![\w.-])%s(?![\w-])" % re.escape(o), low)), None)


def domain_hit(text, domains):
    """A protected mail domain or one of its subdomains, on a host boundary."""
    low = text.lower()
    return next((d for d in domains
                 if re.search(r"(?<![\w-])%s(?![\w-]|\.[\w-])" % re.escape(d), low)), None)


def mail_headers(text):
    """The header and trailer lines of a patch (`Cc:`, `Signed-off-by:`) and
    their folded continuations: where `git send-email` finds recipients.
    Diff lines start with `+`, `-` or a space, so they are left out."""
    kept, inside = [], False
    for line in text.splitlines():
        inside = bool(re.match(r"[A-Za-z][\w-]*:", line)) or (inside and line[:1] in (" ", "\t"))
        if inside:
            kept.append(line)
    return "\n".join(kept)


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

    def owners(self, name, push=True):
        """Owners of every push URL of remote NAME, or of every remote for None.

        PUSH=False reads the fetch URLs instead: gh's base repository.
        """
        names = [name] if name else (self.out("remote") or "").split()
        if not names:
            raise Unknown
        owners = set()
        for remote in names:
            found = self.out("remote", "get-url", *(["--push"] if push else []), "--all", remote)
            if found is None:
                if name and re.search(r"[/:]", name) and not name.startswith("-"):
                    return {remote_owner(name)}  # a URL or path, not a remote name
                raise Unknown
            owners |= {remote_owner(url) for url in found.splitlines()}
        return owners

    def gh_owners(self):
        """Owners gh writes to: the repository `gh repo set-default` chose,
        else every remote's fetch URLs (gh picks one we cannot predict, and
        acts on the repository it fetches from, not where git pushes)."""
        chosen = self.out("config", "--get-regexp", r"^remote\..*\.gh-resolved$")
        for line in (chosen or "").splitlines():
            key, _, value = line.partition(" ")
            if value == "base":
                return self.owners(key[len("remote."):-len(".gh-resolved")], push=False)
            if "/" in value:
                return {repo_owner(value)}  # an older gh stored OWNER/REPO
        return self.owners(None, push=False)


def substitution_end(command, i):
    """The index past the `$(...)` or backtick substitution at I; Unknown if open."""
    n = len(command)
    if command[i] == "`":
        j = i + 1
        while j < n:
            if command[j] == "`":
                return j + 1
            j += 2 if command[j] == "\\" else 1
        raise Unknown
    depth, quote, j = 0, None, i + 1
    while j < n:
        ch = command[j]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == "\\":
            j += 1
        elif quote:
            quote = None if ch == '"' else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and command[j - 1] in " \t\n;&|()<>":
            # A comment hides its quotes and parens to the end of the line.
            while j + 1 < n and command[j + 1] != "\n":
                j += 1
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if not depth:
                return j + 1
        j += 1
    raise Unknown


def here_document(command, i, docs):
    """Past the `<<WORD` or `<<-WORD` at I; adds (delimiter, tabs, quoted) to DOCS."""
    i += 2
    tabs = command.startswith("-", i)
    i += tabs
    while i < len(command) and command[i] in " \t":
        i += 1
    start = i
    while i < len(command) and command[i] not in " \t\n;&|<>()":
        if command[i] in "'\"":
            end = command.find(command[i], i + 1)
            if end < 0:
                raise Unknown
            i = end
        i += 1
    raw = command[start:i]
    if not raw:
        raise Unknown
    docs.append((re.sub(r"[\\'\"]", "", raw), tabs, bool(re.search(r"[\\'\"]", raw))))
    return i


def document_body(command, i, delimiter, tabs):
    """(index past the delimiter line, body) of a here-document starting at I."""
    lines = []
    while i < len(command):
        end = command.find("\n", i)
        end = len(command) if end < 0 else end
        line = command[i:end]
        i = end + 1
        if (line.lstrip("\t") if tabs else line) == delimiter:
            break
        lines.append(line)
    return i, "\n".join(lines)


def substitutions(text):
    """The commands of the `$(...)` and backtick substitutions in TEXT, as Subs."""
    found, k = [], 0
    while k < len(text):
        if text[k] == "\\":
            k += 2
        elif text[k] == "`" or text.startswith("$(", k):
            end = substitution_end(text, k)
            found.append(Sub(text[k + 1:end - 1] if text[k] == "`" else text[k + 2:end - 1]))
            k = end
        else:
            k += 1
    return found


def lex(command):
    """The command as shell Words and Ops; Unknown for an open quote.

    Models what the walk needs of the shell: quotes and escapes, a
    backslash-newline that joins lines, a `#` comment at the start of a word,
    operators, and redirections, which are dropped with their target. A quoted
    operator is a Word, never an Op. A command substitution is part of one
    computed word; its command follows that word as a Sub, read on its own.
    """
    tokens, buf, state = [], [], {"has": False, "dyn": False, "skip": False, "subs": [],
                              "docs": []}
    quote, i, n = None, 0, len(command)

    def flush():
        if state["has"] and not state["skip"]:
            made = word("".join(buf), state["dyn"])
            if state["subs"]:
                made.bare = made
                for raw, _ in state["subs"]:
                    made.bare = made.bare.replace(raw, "", 1)
            tokens.append(made)
        if state["has"]:
            state["skip"] = False
        tokens.extend(Sub(body) for _, body in state["subs"])  # a target's too
        state["subs"].clear()
        buf.clear()
        state["has"] = state["dyn"] = False

    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        if quote != "'" and (ch == "`" or (ch == "$" and nxt == "(")):
            end = substitution_end(command, i)
            body = command[i + 1:end - 1] if ch == "`" else command[i + 2:end - 1]
            buf.append(command[i:end])
            state["subs"].append((command[i:end], body))
            state["has"] = state["dyn"] = True
            i = end
        elif quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
        elif quote == '"':
            if ch == "\\" and nxt and nxt in '$`"\\\n':
                if nxt != "\n":
                    buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                quote = None
            else:
                state["dyn"] = state["dyn"] or ch in "$`"
                buf.append(ch)
            i += 1
        elif ch == "\\":
            if nxt and nxt != "\n":
                buf.append(nxt)
                state["has"] = True
            i += 2
        elif ch in "'\"":
            quote, state["has"] = ch, True
            i += 1
        elif ch in " \t\r":
            flush()
            i += 1
        elif ch == "#" and not state["has"]:
            while i < n and command[i] != "\n":
                i += 1
        elif ch in "<>" and nxt == "(":
            # A process substitution: one computed word (a /dev/fd path), its
            # command read apart, like `$(...)`.
            end = substitution_end(command, i)
            buf.append(command[i:end])
            state["subs"].append((command[i:end], command[i + 2:end - 1]))
            state["has"] = state["dyn"] = True
            i = end
        elif ch in "<>" or (ch == "&" and nxt == ">"):
            if state["has"] and "".join(buf).isdigit():
                buf.clear()  # the file descriptor of `2>`
                state["has"] = False
            flush()
            if ch == "<":
                tokens.append(Feed(ch))
            if command.startswith("<<", i) and not command.startswith("<<<", i):
                i = here_document(command, i, state["docs"])
                continue
            i += 1 if ch == "&" else 0
            while i < n and command[i] in "<>":
                i += 1
            if i < n and command[i] in "&|":
                i += 1
            state["skip"] = True  # the next word is the redirection's target
        elif ch in ";&|\n":
            flush()
            j = i
            while j < n and command[j] in ";&|\n":
                j += 1
                if command[j - 1] == "\n" and state["docs"]:
                    break  # the line ends: its here-documents follow
            tokens.append(Op(command[i:j]))
            state["skip"] = False
            i = j
            if command[j - 1] == "\n":
                for delimiter, tabs, quoted in state["docs"]:
                    i, body = document_body(command, i, delimiter, tabs)
                    if not quoted:  # the shell expands an unquoted body
                        tokens.extend(substitutions(body))
                state["docs"].clear()
        elif ch in "()":
            flush()
            tokens.append(Op(ch))
            state["skip"] = False
            i += 1
        else:
            state["dyn"] = state["dyn"] or ch == "$"
            buf.append(ch)
            state["has"] = True
            i += 1
    if quote:
        raise Unknown
    flush()
    return tokens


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
            value = word(value, is_dynamic(token))
            if not eq and name in value_flags and i < len(tokens):
                value, i = tokens[i], i + 1
            flags.append((name, value))
        elif token.startswith("-") and len(token) > 1:
            for j, letter in enumerate(token[1:], 1):
                name = "-" + letter
                if name in value_flags or letter in short_values:
                    value = word(token[j + 1:].removeprefix("="), is_dynamic(token))
                    if not value and i < len(tokens):
                        value, i = tokens[i], i + 1
                    flags.append((name, value))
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
    """Walks a command's simple commands and collects where its writes go.

    `owners` are the owners found; `unknown` says a part could not be read, so
    the text rule applies too; `refused` names a git or gh write whose target
    the shell computes; `urls` are where a curl write goes and `sent` all it sends.
    """

    def __init__(self, cwd, env, protected):
        self.cwd, self.env, self.protected = cwd, dict(env), protected
        self.owners, self.writes, self.sent, self.urls = set(), 0, [], []
        self.unknown, self.refused, self.cwd_dynamic = False, None, False
        self.shapes = set()  # shapes this parser does not model fully
        self.fed = False  # the simple command reads a pipe or a redirection
        self.mail = []  # what `git send-email` may address: its recipients' text
        self.aliases = ()  # git aliases being expanded, so a loop ends

    def run(self, command):
        try:
            tokens = lex(command)
        except Unknown:
            self.unknown = True
            return self
        stack, words, fed = [], [], False
        for token in tokens + [Op(";")]:
            if isinstance(token, Sub):
                self.nested(token, self.env)
                continue
            if isinstance(token, Feed):
                fed = True
                continue
            if not isinstance(token, Op):
                words.append(token)
                continue
            if words:
                self.fed = fed
                try:
                    self.simple(words)
                except Unknown:
                    self.unknown = True
            words, fed = [], "|" in token and "||" not in token
            if token == "(":
                stack.append((self.cwd, self.cwd_dynamic))
            elif token == ")" and stack:
                self.cwd, self.cwd_dynamic = stack.pop()
        return self

    def expand(self, token, env):
        """TOKEN with `$NAME` and `${NAME}` read from the tracked env."""
        if not is_dynamic(token):
            return token
        left = [False]

        def value(match):
            name = match.group(1) or match.group(2)
            found = self.cwd if name == "PWD" and not self.cwd_dynamic else env.get(name)
            if found is None or is_dynamic(found):
                left[0] = True
                return match.group(0)
            return found

        text = VARIABLE.sub(value, token)
        return word(text, left[0] or bool(re.search(r"[$`]", VARIABLE.sub("", token))))

    def chdir(self, cwd, target, dynamic=False):
        """(directory, dynamic) after moving from CWD, computed if DYNAMIC, to TARGET.

        A move to no existing directory fails, and the shell stays where it
        was: `cd x; git push` pushes from there, so the directory is unknown.
        """
        if is_dynamic(target) or target == "-":
            return cwd, True
        path = os.path.expanduser(target)
        if dynamic and not os.path.isabs(path):
            return cwd, True
        moved = os.path.normpath(os.path.join(cwd, path))
        return moved, not os.path.isdir(moved)

    def refuse(self, what):
        self.refused = self.refused or what

    def simple(self, words):
        bare = " ".join(w if getattr(w, "bare", None) is None else w.bare for w in words)
        env = dict(self.env)
        words = [self.expand(w, env) for w in words]
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0], re.DOTALL):
            first = words.pop(0)
            key, _, value = first.partition("=")
            env[key] = word(value, is_dynamic(first))
        if not words:
            self.env = env  # `A=B` alone sets it for what follows
            return
        head = os.path.basename(words[0])
        if head == "export":
            for item in words[1:]:
                key, eq, value = item.partition("=")
                if eq:
                    self.env[key] = word(value, is_dynamic(item))
            return
        if head in WRAPPERS or head == "timeout":
            self.wrapped(head, words, env)
            return
        if head in ("cd", "pushd"):
            target = words[1] if len(words) > 1 else "~"
            self.cwd, self.cwd_dynamic = self.chdir(self.cwd, target, self.cwd_dynamic)
            return
        at_c = next((k for k, w in enumerate(words[1:], 1)
                     if re.fullmatch(r"-[A-Za-z]*c", w)), None)  # -c, -lc, -ec
        if head in SHELLS and at_c is not None:
            inner = words[at_c + 1:at_c + 2]
            if not inner or is_dynamic(inner[0]):
                raise Unknown
            self.nested(inner[0], env)
            return
        if head == "eval":
            if any(is_dynamic(w) for w in words[1:]):
                raise Unknown
            self.nested(" ".join(words[1:]), env)
            return
        handlers = self.handlers()
        if head in handlers:
            handlers[head](words[1:], env)
            return
        if head.startswith("git-") and "git" in handlers:
            self.git_dashed(head, words[1:], env)
            return
        # Another command runs it (`timeout 60 git push`, `xargs gh ...`): read the
        # write it carries, and let the text rule look at the whole command too.
        dashed = {f"git-{name}" for name in (*GIT_PUSHERS, "send-email")} \
            if head in RUNNERS and "git" in handlers else ()
        at = next((k for k, w in enumerate(words)
                   if os.path.basename(w) in handlers or os.path.basename(w) in dashed), None)
        if at is not None:
            before, name = self.writes, os.path.basename(words[at])
            rest = words[at + 1:] + ([word("$stdin", True)] if head == "xargs" else [])
            try:
                if name in handlers:
                    handlers[name](rest, env)
                else:
                    self.git_dashed(name, rest, env)
            finally:
                self.unknown = self.unknown or self.writes > before
        elif self.hidden(head, bare):
            raise Unknown  # a write inside a string this parser does not read

    def handlers(self):
        """The programs this walker reads, by name; a subclass names its own."""
        return {"git": self.git, "gh": self.gh, "curl": self.curl, "wget": self.wget,
                "http": self.httpie, "https": self.httpie, "xh": self.httpie,
                "xhs": self.httpie}

    def hidden(self, head, bare):
        """A write inside a string of HEAD's words that this walker does not read."""
        return bool(HIDDEN_WRITE.search(bare))

    def wrapped(self, head, words, env):
        """The command a wrapper (`env`, `sudo`, `timeout 60`) runs, past its options."""
        rest = words[2:] if words[:2] == ["rtk", "proxy"] else words[1:]
        values, target = WRAPPER_VALUE.get(head, set()), None
        while rest:
            first = rest[0]
            if head == "env" and not first.startswith("-") and "=" in first:
                rest.pop(0)
                key, _, value = first.partition("=")
                env[key] = word(value, is_dynamic(first))
                continue
            if not first.startswith("-"):
                break
            rest.pop(0)
            if first == "--":
                break
            self.shapes.add("a wrapper or timeout option")
            name, value = first, None
            if first.startswith("--"):
                name, eq, given = first.partition("=")
                value = word(given, is_dynamic(first)) if eq else None
            else:
                for j, letter in enumerate(first[1:], 1):
                    if "-" + letter in values:
                        name, value = "-" + letter, word(first[j + 1:], is_dynamic(first))
                        break
            if name in values and not value:
                value = rest.pop(0) if rest else word("")
            if name in ("-S", "--split-string") and head == "env":
                self.refuse("a command `env -S` splits")
                return
            if name in WRAPPER_CHDIR.get(head, ()):
                target = value
        if head == "timeout":
            rest = rest[1:]  # past the duration
        if not rest:
            return
        saved = self.env, self.cwd, self.cwd_dynamic
        self.env = env
        if target is not None:
            self.cwd, self.cwd_dynamic = self.chdir(self.cwd, target, self.cwd_dynamic)
        try:
            self.simple(rest)
        finally:
            self.env, self.cwd, self.cwd_dynamic = saved

    def nested(self, command, env):
        inner = type(self)(self.cwd, env, self.protected)
        inner.cwd_dynamic, inner.aliases = self.cwd_dynamic, self.aliases
        inner.run(command)
        self.owners |= inner.owners
        self.writes += inner.writes
        self.sent += inner.sent
        self.urls += inner.urls
        self.mail += inner.mail
        self.unknown = self.unknown or inner.unknown
        self.refuse(inner.refused)
        self.shapes |= inner.shapes
        return inner  # a subclass merges its own state

    def git(self, args, env, seen=None):
        flags, i = [], 0
        while i < len(args) and args[i].startswith("-"):
            name, eq, value = args[i].partition("=")
            value = word(value, is_dynamic(args[i]))
            i += 1
            if name in GIT_GLOBAL_VALUE and not eq:
                if i >= len(args):
                    raise Unknown
                value, i = args[i], i + 1
            flags.append((name, value))
        if i >= len(args):
            return
        if args[i] in GIT_BUILTINS:
            if args[i] in GIT_RUNNERS:
                self.git_runs(args[i], args[i + 1:], *self.git_repo(flags, env))
            return
        if is_dynamic(args[i]):
            raise Unknown  # the subcommand itself is computed
        repo, dynamic = self.git_repo(flags, env)
        name, rest = args[i], args[i + 1:]
        if name == "send-email":
            self.git_send_email(rest, repo, dynamic)
            return  # git's own program, which no alias replaces
        if name in GIT_PUSHERS:
            self.git_push(name, rest, repo, dynamic)
            if name not in GIT_PUSH_VERBS:
                return  # git's own program, which no alias replaces
        if not self.git_alias(args, i, repo, dynamic, env, seen) and name not in GIT_PUSHERS:
            self.git_push(name, rest, repo, dynamic)

    def git_dashed(self, head, rest, env):
        """`git-<name>`: the program itself, so no alias applies."""
        name = head.removeprefix("git-")
        if name in GIT_RUNNERS:
            self.git_runs(name, rest, *self.git_repo([], env))
        elif name == "send-email":
            self.git_send_email(rest, *self.git_repo([], env))
        elif name not in GIT_BUILTINS:
            self.git_push(name, rest, *self.git_repo([], env))

    def git_runs(self, name, rest, repo, dynamic):
        """Read the command `git rebase -x`, `git bisect run` or `git submodule
        foreach` runs, as git runs it (sd:14401)."""
        verb = GIT_RUNNERS[name]
        if verb is None:  # rebase: each -x or --exec value
            commands = [v for f, v in options(rest, REBASE_VALUE)[0] if f in ("-x", "--exec")]
        else:
            at = next((k for k, w in enumerate(rest) if not w.startswith("-")), None)
            if at is None or rest[at] != verb:
                return
            words = rest[at + 1:]
            while words and words[0].startswith("-") and name == "submodule":
                words = words[1:]  # --recursive, --quiet
            if len(words) > 1:  # git quotes the words it is given
                words = [word(" ".join(w if is_dynamic(w) else shlex.quote(w) for w in words),
                              any(is_dynamic(w) for w in words))]
            commands = words
        for command in commands:
            # A computed part may hold the write: read what is literal, and
            # let the text rule look at the whole command too.
            self.unknown = self.unknown or is_dynamic(command)
            self.run_for_git(command, repo, dynamic or name == "submodule")

    def run_for_git(self, command, repo, cwd_dynamic, aliases=None):
        """Read COMMAND as git runs it: at the top of the work tree, with its
        -c values handed on in the environment."""
        params = " ".join("'%s'" % c.replace("'", "'\\''") for c in repo.configs)
        inner = dict(repo.env)
        if params:
            inner["GIT_CONFIG_PARAMETERS"] = " ".join(
                p for p in (inner.get("GIT_CONFIG_PARAMETERS"), params) if p)
        saved = self.cwd, self.cwd_dynamic, self.aliases
        self.cwd = repo.out("rev-parse", "--show-toplevel") or repo.cwd
        self.cwd_dynamic = cwd_dynamic
        self.aliases = self.aliases if aliases is None else aliases
        try:
            self.nested(command, inner)
        finally:
            self.cwd, self.cwd_dynamic, self.aliases = saved

    def git_send_email(self, rest, repo, dynamic):
        """Collect the text of every address `git send-email` may send to
        (sd:14401): its arguments, its sendemail config and aliases file, and
        the header and trailer lines of the patches it sends, from files or
        from the revisions it formats. What the guard cannot read is refused."""
        self.writes += 1
        if dynamic or any(is_dynamic(w) for w in rest):
            self.refuse("a git send-email whose recipients the shell computes")
            return
        flags, words = options(rest, SEND_EMAIL_VALUE)
        config = repo.out("config", "--get-regexp", r"^(sendemail|mailmap)\.") or ""
        if any(f in SEND_EMAIL_CMD for f, _ in flags) or SEND_EMAIL_CMD_KEY.search(config):
            self.refuse("a git send-email whose recipients a command computes")
            return
        self.mail += [" ".join(rest), config]
        files = [value for key, _, value in (line.partition(" ") for line in config.splitlines())
                 if key.endswith(".aliasesfile") or key == "mailmap.file"]
        files.append(Path(repo.out("rev-parse", "--show-toplevel") or repo.cwd, ".mailmap"))
        for name in files:
            self.mail.append(self.read_text(repo, name, headers=False) or "")
        revs = []
        for name in words:
            path = Path(repo.cwd, os.path.expanduser(name))
            try:
                found = sorted(p for p in path.iterdir() if p.is_file()) if path.is_dir() \
                    else [path] if path.is_file() else None
            except OSError:
                self.refuse("a git send-email patch folder the guard cannot read")
                return
            if found is None:
                revs.append(name)
            for patch in found or ():
                text = self.read_text(repo, patch)
                if text is None:
                    self.refuse("a git send-email patch the guard cannot read")
                    return
                self.mail.append(text)
        counts = [w for w in rest if re.fullmatch(r"-\d+", w)]
        if revs or counts:
            out = repo.out("format-patch", "--stdout", *counts, "--end-of-options", *revs)
            if out is None:
                self.refuse("a git send-email whose patches the guard cannot format")
                return
            self.mail.append(mail_headers(out))

    @staticmethod
    def read_text(repo, name, headers=True):
        """The text of file NAME under REPO's directory, its header and trailer
        lines alone when HEADERS; None when it is unreadable or too large."""
        path = Path(repo.cwd, os.path.expanduser(str(name)))
        try:
            if not path.is_file():  # a FIFO would block the guard
                return None
            with open(path, "rb") as f:
                data = f.read(PATCH_CAP + 1)
        except OSError:
            return None
        if len(data) > PATCH_CAP:
            return None
        text = data.decode("utf-8", "replace")
        return mail_headers(text) if headers else text

    def git_push(self, name, rest, repo, dynamic):
        """Judge `git NAME REST` by where it pushes, when it is a push (sd:14151).

        A program this guard does not know counts as one when its name holds
        `push` or its first word is `push`: the remotes and URLs it names are
        judged, or every remote when it names none.
        """
        flags, words = options(rest, GIT_PUSHERS.get(name, ()))
        if name in GIT_PUSH_VERBS or (name not in GIT_PUSHERS and "push" not in name):
            if name in GIT_PUSH_VERBS and words and is_dynamic(words[0]):
                raise Unknown  # the verb is computed
            if words[:1] != ["push"]:
                return
            words = words[1:]
        if name in ("remote-http", "remote-https"):
            words = words[1:] or words  # the remote's name, then its URL
        if name not in GIT_PUSHERS:
            self.writes += 1
            if any(is_dynamic(w) for w in words):
                self.refuse("a push whose remote the shell computes")
                return
            remotes = [] if dynamic else (repo.out("remote") or "").split()
            named = [w for w in words if w in remotes or GITHUB_URL.fullmatch(w)]
            for target in named or [None]:
                self.push_target(target, repo, dynamic)
            return
        if not words and name not in GIT_PUSH_VERBS | {"push"}:
            return  # a usage error: these need a destination
        self.writes += 1
        named = [value for flag, value in flags if flag == "--repo"]
        target = named[-1] if named else (words[0] if words else None)
        if target is not None and is_dynamic(target):
            self.refuse("a push whose remote the shell computes")
            return
        self.push_target(target or (None if dynamic else repo.push_remote()), repo, dynamic)

    def push_target(self, target, repo, dynamic):
        """Add the owners of a literal push TARGET, or of every remote for None."""
        if target and token_owner(target):
            self.owners.add(token_owner(target))
        elif dynamic:
            self.refuse("a push from a directory the shell computes")
        else:
            self.owners |= repo.owners(target)

    def git_repo(self, flags, env):
        """(Git, dynamic): where git runs, with its -c values and env; DYNAMIC
        when the shell computes any of them."""
        # The directory's own flag apart: a literal -C must not clear a
        # computed -c or --git-dir before it.
        cwd, cwd_dynamic, dynamic, configs = self.cwd, self.cwd_dynamic, False, []
        for name, value in flags:
            if name == "-C":
                cwd, cwd_dynamic = self.chdir(cwd, value, cwd_dynamic)
            elif name == "-c":
                configs.append(value)
                dynamic = dynamic or is_dynamic(value)
            elif name in ("--git-dir", "--work-tree"):
                key = "GIT_DIR" if name == "--git-dir" else "GIT_WORK_TREE"
                env = dict(env, **{key: os.path.join(cwd, os.path.expanduser(value))})
                dynamic = dynamic or is_dynamic(value)
            elif name == "--config-env":
                raise Unknown
        dynamic = dynamic or cwd_dynamic or any(
            is_dynamic(env.get(k)) for k in ("GIT_DIR", "GIT_WORK_TREE"))
        return Git(cwd, env, configs), dynamic

    def git_alias(self, args, i, repo, dynamic, env, seen):
        """Follow `git <alias>` to the command git runs for it (sd:13975);
        False when there is no such alias."""
        name, seen = args[i], self.aliases if seen is None else seen
        if name in seen:
            return True  # git refuses a recursive alias
        if dynamic:
            self.refuse("a git command whose alias the shell computes")
            return True
        value = repo.out("config", "--get", f"alias.{name}")
        if not value:
            return False  # a git-<name> program
        rest = args[i + 1:]
        if not value.startswith("!"):
            try:
                expansion = [word(w) for w in shlex.split(value)]
            except ValueError:
                raise Unknown from None
            self.git(args[:i] + expansion + rest, env, (*seen, name))
            return True
        # A shell alias: git runs it with the arguments after it, at the top
        # of the work tree, and hands its -c values on in the environment.
        command = value[1:] + "".join(
            " " + (w if is_dynamic(w) else shlex.quote(w)) for w in rest)
        self.run_for_git(command, repo, False, (*seen, name))
        return True

    def checkout_owners(self, env):
        """Owners gh falls back to: GH_REPO, else the checkout's default repo."""
        named = env.get("GH_REPO")
        if named and is_dynamic(named):
            self.refuse("a gh write whose GH_REPO the shell computes")
            return set()
        if named:
            return {repo_owner(named)}
        if self.cwd_dynamic:
            self.refuse("a gh write from a directory the shell computes")
            return set()
        return Git(self.cwd, env).gh_owners()

    def gh(self, args, env):
        flags, words = options(args, GH_VALUE)
        if not words:
            return
        if words[0] == "api":
            self.gh_api(args[args.index("api") + 1:], env)
            return
        if is_dynamic(words[0]) or (len(words) > 1 and is_dynamic(words[1])):
            raise Unknown  # the group or verb is computed
        if words[0] not in GH_GROUPS or len(words) < 2 or words[1] in GH_READS:
            return
        self.writes += 1
        # Only the verb's value flags take the next word; every other flag is
        # boolean and `--` ends the flags, so a computed target stays a target.
        verb = GH_VERB_VALUE.get(f"{words[0]} {words[1]}", "").split()
        flags, words = options(args, GH_VALUE | set(verb))
        repos = [v for name, v in flags if name in ("-R", "--repo") and v]
        if words[0] in ("secret", "variable"):  # an organization's own
            repos += [v for name, v in flags if name in ("-o", "--org") and v]
        targets = words[2:]
        if any(is_dynamic(v) for v in repos + targets):
            self.refuse("a gh write whose repository the shell computes")
            return
        if words[0] == "repo":
            repos += [w for w in targets if OWNER_REPO.fullmatch(w)]
        repos += [w for w in targets if GITHUB_URL.fullmatch(w)]
        for named in repos:
            self.owners.add(repo_owner(named))
        if not repos:
            self.owners |= self.checkout_owners(env)

    def gh_api(self, args, env):
        flags, words = options(args, GH_API_VALUE, GH_API_SHORT)
        if method(flags, API_FIELDS, ()) == "GET":
            return
        self.writes += 1
        endpoint = words[0] if words else ""
        if is_dynamic(endpoint):
            self.refuse("a gh api write whose endpoint the shell computes")
        elif re.search(r"\{owner\}|(?<![\w:]):owner\b", endpoint):
            self.owners |= self.checkout_owners(env)  # gh fills it from the checkout
        elif GITHUB_URL.fullmatch(endpoint):
            self.owners.add(url_owner(endpoint))
        else:
            self.owners.add(api_owner(endpoint))

    def curl(self, args, env):
        flags, words = options(args, CURL_DATA | {"-X", "--request", "-H", "--header",
                                                  "-o", "--output", "-u", "--user", "--url"},
                               CURL_SHORT)
        if method(flags, CURL_DATA, ("-G", "--get")) == "GET":
            return
        self.http_write(args, words + [value for name, value in flags if name == "--url"])

    def wget(self, args, env):
        flags, words = options(args, WGET_VALUE, set("OoaeUPtTwiB"))
        if method(flags, WGET_DATA, ()) == "GET":
            return
        if any(name in ("-i", "--input-file") for name, _ in flags):
            self.unknown = True  # the URLs are in a file
        self.http_write(args, words)

    def httpie(self, args, env):
        """httpie and xh: `http [flags] [METHOD] URL [items]`."""
        flags, words = options(args, HTTPIE_VALUE, set("aAosp"))
        if not words:
            return
        named = None
        if len(words) > 1 and re.fullmatch(r"[A-Za-z]+", words[0]):
            named, words = words[0].upper(), words[1:]
        url, items = words[0], words[1:]
        body = self.fed or any(name == "--raw" for name, _ in flags) or any(
            is_dynamic(item) or not (m := HTTPIE_ITEM.match(item))
            or m.group(1) not in ("==", ":") for item in items)
        if (named or ("POST" if body else "GET")) == "GET":
            return
        self.http_write(args, [url])

    def http_write(self, args, urls):
        """A write to URLS: their owners, and all ARGS as what it sends."""
        self.writes += 1
        self.sent += args  # a body may name a Drive object
        for token in urls:
            self.urls.append(token)
            if is_dynamic(token):
                self.unknown = True
                continue
            self.owners |= text_owners(token, self.protected)
            try:
                self.owners.add(url_owner(token))
            except Unknown:
                self.unknown = True


def parse_bash(command, cwd, protected):
    """The Shell after walking COMMAND; it never raises."""
    shell = Shell(cwd, os.environ, protected)
    try:
        return shell.run(command)
    except RecursionError:  # nested past the stack: the text rule decides
        shell.unknown = True
        return shell


def github_targets(args):
    """Owners a GitHub tool's arguments name as its target, matched exactly.

    `owner` and `organization` are owners; `repo` and its kin may be OWNER/REPO;
    any other value counts only when the whole value is a GitHub URL. Paths,
    branches, heads and prose are never targets.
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
            else:
                try:
                    found.add(token_owner(value))
                except Unknown:
                    pass  # an API URL that names its target by id

    walk(None, args)
    return found


def recipients(args):
    """The values of a mail tool's recipient fields; None when it has none."""
    found, seen = [], [False]

    def walk(key, value):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(k, v)
        elif isinstance(value, list):
            for v in value:
                walk(key, v)
        elif key in MAIL_TO:
            seen[0] = True
            found.append(str(value))

    walk(None, args)
    joined = " ".join(found)
    return joined if seen[0] and joined.strip() else None


def mail_reference(args):
    """The first argument naming a thread, message or draft by a non-empty ID."""
    if isinstance(args, dict):
        for key, value in args.items():
            if MAIL_REF.search(str(key).lower()) and isinstance(value, (str, int)) \
                    and str(value).strip():
                return key
            found = mail_reference(value)
            if found:
                return found
    elif isinstance(args, list):
        return next((k for k in map(mail_reference, args) if k), None)
    return None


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
        hit = next(iter(sorted((github_targets(args) - {None}) & owners)), None)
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
        # The recipients decide; a tool that names none is judged on all it sends.
        to = recipients(args)
        ref = mail_reference(args) if to is None else None
        if ref:
            # A reply or a saved draft goes to the recipients its thread or
            # draft holds, which the guard cannot read (sd:14025).
            deny("Blocked: `%s` names `%s` but no recipients, so the guard cannot "
                 "tell whether it reaches an AAIF list. Name the recipients "
                 "(to, cc, bcc) explicitly." % (tool, ref))
        hit = domain_hit(json.dumps(args) if to is None else to, domains)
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
        shell = parse_bash(cmd, str(payload.get("cwd") or os.getcwd()), owners)
        # Lead ruling, round 6: a shape the parser does not model fully fails
        # closed whenever a protected name appears anywhere in the command.
        shapes = shell.shapes | {name for name, pattern in UNMODELED if pattern.search(cmd)}
        named = named_anywhere(cmd, owners) or domain_hit(cmd, domains)
        if shapes and named:
            deny("Blocked: this command holds %s, which the guard does not read "
                 "fully, and names the protected `%s`. Write it without that "
                 "shape, or run it by hand." % (" and ".join(sorted(shapes)), named))
        if shell.refused:
            deny("Blocked: %s. The guard cannot tell whether it goes to a protected "
                 "upstream namespace; name the remote, repository and directory "
                 "literally." % shell.refused)
        mailed = domain_hit("\n".join(shell.mail), domains)
        if mailed:
            deny("Blocked: this git send-email would send mail involving `%s`. The "
                 "AAIF setup reads the mailing lists and never posts to them." % mailed)
        # What a curl write names; the whole command where a part went unread.
        sent = cmd if shell.unknown else " ".join(shell.sent)
        urls = cmd if shell.unknown else " ".join(shell.urls)
        if (shell.owners & owners or (shell.unknown and text_owners(cmd, owners))
                or domain_hit(urls, domains) or any(i in sent for i in drive_ids)):
            deny("Blocked: this command writes to a protected upstream namespace "
                 "(AAIF or an upstream protocol org). Reads are fine; pushes, PRs, "
                 "comments and API mutations are not.")
        sys.exit(0)

    sys.exit(0)


if __name__ == "__main__":
    main()
