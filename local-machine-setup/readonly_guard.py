#!/usr/bin/env python3
"""PreToolUse guard: agent commands against read-only targets only read (sd:14690).

The targets come from `<config>/machine-setup/readonly-targets.json` alone:
kube context names or globs (`kube_contexts`), host globs (`hosts`), local
ports (`ports`) and AWS CLI profile names or globs (`aws_profiles`,
sd:15961); `readonly-targets.json.example` beside this file shows the
shape. A machine without the file is not guarded.

A Bash command is walked with aaif_guard's shell lexer and walker, so
wrappers (`rtk proxy`, `timeout`, `env`, `sh -c`) and command substitutions
are read the same way. On a read-only target:

- kubectl runs only its read verbs, and never reads a secret;
- helm runs only list, status, get and history;
- curl, wget and httpie send only GET or HEAD, with no body;
- psql, mysql, mongosh and redis-cli do not run;
- aws runs only an operation whose name says it reads (`describe-`, `list-`,
  `get-`, `head-`, `batch-get-`, `lookup-`, `search-`, `wait`, `help` and
  `AWS_SERVICE_READS`), and none whose name says it prints a secret
  (`AWS_SECRET`) or that decrypts an ssm parameter.

A shape the parser does not model must not read as another target, so the
guard fails closed on text:

1. A line that runs a database client is refused when its text (or a PG* or
   MYSQL* variable) names a listed host or port anywhere, when the client's
   default port is listed, when it names a service or option file, or when
   the shell computes part of it. The guard parses no client option.
2. A line that runs curl, wget or httpie and names a listed host or port
   anywhere is refused on any write sign in its text (`write_sign`).
3. kubectl and helm are judged on every target they may reach: a literal
   context, the kubeconfig the run reads, the inherited one after a bare
   `KUBECONFIG=` assignment, and each kubeconfig a `KUBECONFIG=` word names.
   A target the guard cannot resolve is refused while a context is listed.
4. A runner (xargs, find, parallel, watch) has its inner command walked, its
   placeholders computed; an interpreter (python -c, node -e, source) that
   names a guarded program is refused. An array expansion, or text the guard
   cannot read, beside a guarded program is refused when the line also names
   a listed host or port, or kubectl, helm or aws.
5. aws options are matched as the CLI matches them: a prefix of one option
   the guard knows is that option, and a prefix of two before the operation
   is an operation the guard cannot place. aws is judged on every profile
   its line names with `--profile` (a short form adds its profile and
   hides no other, as the operation may own that option), else on
   AWS_PROFILE, AWS_DEFAULT_PROFILE or `default`, as the aws process sees
   them and not as the shell holds them: a bare assignment is exported or
   not, and a subshell's ends with it. The run's own prefix
   (`AWS_PROFILE=x aws`), a plain export that opens the line, and the
   inherited value of a name the line leaves alone are certain. Past
   those, every value the line gives the name is a candidate beside the
   inherited one and the next name's, and a mention that gives it no value
   (`unset`, `read`, `$AWS_PROFILE`) or a sourced file leaves the profile
   untold. A read passes on every profile, so only another operation
   needs the profile: an untold or computed one, an operation the guard
   cannot place, or a line it cannot read is refused while a profile is
   listed. The word `aws` counts only where a profile is listed, and only
   as a word of its own (`local-aws-setup` is none).

MCP tools, codex and opencode are not guarded.

A refusal is no denial: it asks the operator (permissionDecision "ask"),
who sees the command and decides each one (sd:14740). One approval covers
the whole command, so the one ask holds every refusal and names every
listed target the command may reach: a refusal that resolves its target
names it, and one that cannot tell lists every target of its kind. A
pattern lists many targets, so a name the command shows stands beside its
pattern; a name from the environment is never printed.

Exit 0 with no output = allow.
"""

import fnmatch
import ipaddress
import itertools
import json
import os
import re
import socket
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import aaif_guard as walker  # the one shell lexer and walker
from aaif_guard import is_dynamic, options
import system_tools_config  # on sys.path through aaif_guard

KEYS = ("kube_contexts", "hosts", "ports", "aws_profiles")
OK = "Ask the operator's explicit OK for this one action."
OVERLAY = "readonly-targets.json"
# A command that may reach a target: the gate before any parsing.
GUARDED = re.compile(r"\b(kubectl|helm|curl|wget|https?|xhs?|psql|mysql|mongosh|mongo|redis-cli)\b")
KUBE = re.compile(r"\b(kubectl|helm)\b")
# The program's own name: `local-aws-setup`, `~/.aws` and `arn:aws:` run nothing.
AWS = re.compile(r"(?<![\w.:-])aws(?![\w./:-])")
# aws operations that read, by the CLI's naming, and more per service. Left
# out on purpose: `logs start-query` and athena bill a scan, `s3 cp` may upload.
AWS_READ = re.compile(r"(?:describe|list|get|head|batch-get|lookup|search)-.+|wait|help")
AWS_SERVICE_READS = {"s3": {"ls"}, "logs": {"tail", "filter-log-events"},
                     "dynamodb": {"scan", "query"}, "sso": {"login", "logout"}}
# A read that prints a secret, by its name: get-secret-value, get-login-password,
# get-session-token, get-role-credentials, get-api-keys, export-credentials.
AWS_SECRET = re.compile(r"secret-value|password|credential|token|api-key|access-details")
# aws options before the operation: those that take a value, and those that take none.
AWS_VALUE = {"--region", "--output", "--endpoint-url", "--query", "--ca-bundle", "--color",
             "--cli-read-timeout", "--cli-connect-timeout", "--cli-binary-format"}
# The names aws takes its profile from, in the CLI's order, and what starts
# it without the session's environment.
AWS_NAMES = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")
AWS_ENV_RESET = re.compile(r"\benv\s+-|\bsudo\b")
# With no option, these hand their environment to aws as it is; any other word may change it.
AWS_KEEPS_ENV = re.compile(r"builtin|command|env|exec|nice|nohup|proxy|rtk|time|timeout|[\d.]+[smhd]?")
AWS_FLAGS = {"--debug", "--no-verify-ssl", "--no-paginate", "--no-sign-request",
             "--no-cli-pager", "--cli-auto-prompt", "--no-cli-auto-prompt", "--version"}
AWS_KNOWN = AWS_VALUE | AWS_FLAGS | {"--profile"}
# ssm options that decrypt a parameter, or name a file that may ask for it.
AWS_DECRYPTS = ("--with-decryption", "--cli-input-json", "--cli-input-yaml")
# A word the shell computes: the walker keeps one word per variable and the last value the line gave it, so what
# aws gets is untold. `$?` and its like hold a number.
AWS_COMPUTED = re.compile(r"\$[\w{('\"@*]")
# A brace outside quotes makes words too (`live_braces`).
AWS_BRACES = re.compile(r"\{[^{}]*(?:,|\.\.)")
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
# An aws run whose service and operation the line spells: only an option's value before them may be computed, as one
# word in double quotes.
AWS_PLAIN = re.compile(
    r"aws(?:\s+(?:--version|help)|(?:\s+(?:(?:%s)(?:=|\s+)(?:\"[^\"]*\"|'[^']*'|[^\s\"'$`;&|()]+)|%s))*"
    r"\s+([a-z][\w-]*)\s+([a-z][\w-]*))[\"']?(?=[\s;&|)`]|$)"
    % ("|".join(sorted(AWS_VALUE | {"--profile"})), "|".join(sorted(AWS_FLAGS))))
CLIENT = re.compile(r"\b(curl|wget|https?|xhs?|psql|mysql|mongosh|mongo|redis-cli)\b")
HTTP = re.compile(r"\b(curl|wget|https?|xhs?)\b")
# Database clients and the port each reaches by default.
DATABASES = {"psql": 5432, "mysql": 3306, "mongosh": 27017, "mongo": 27017, "redis-cli": 6379}
DATABASE = re.compile(r"\b(psql|mysql|mongosh|mongo|redis-cli)\b")
# A target a database client reads from a service or option file.
DB_INDIRECT = re.compile(r"service(?:file)?\s*=|PGSERVICE|--defaults(?:-extra)?-file|--login-path",
                         re.IGNORECASE)
# The text rule's HTTP write signs; METHOD captures the method -X or --request names.
METHOD = re.compile(r"(?:(?<![^\s'\"])-[A-WYZa-z]*X|--request)[\s='\"]*(\w*)")
WRITE_SIGNS = (
    ("a body or upload option",
     re.compile(r"(?<![^\s'\"])-[A-WYZa-z]*[dFT]|--(?:data|form|upload-file|json|post-|body-)")),
    ("a --method option", re.compile(r"--method")),
    ("an array or ${...} expansion", re.compile(r"\$\{|\$[@*]|\w=\(")))
# An array expansion, which may hide any option: `"${a[@]}"`, `"$@"`.
ARRAY = re.compile(r"\$\{\w+\[[@*]\]\}|\$[@*]|\$\{[@*]\}")
# A runner's placeholder for the words it adds: `{}`, `{1}`, `{.}`.
PLACEHOLDER = re.compile(r"\{[^{}\s]*\}")
RUNNER_ARG = "${__readonly_guard_arg}"  # unset, so the walker reads it as computed
# Programs that run code from a string or from their input.
CODE = re.compile(r"python[\d.]*|node|perl|ruby|osascript|deno|bun|php")
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)

KUBE_READS = {"get", "describe", "logs", "top", "explain", "api-resources", "api-versions",
              "version", "cluster-info", "events"}
KUBE_SUB_READS = {"auth": {"can-i", "whoami"},
                  "config": {"view", "get-contexts", "current-context"}}
# kubectl flags that take a value, global and per verb.
KUBE_VALUE = {
    "-n", "--namespace", "--context", "--kubeconfig", "-s", "--server", "--cluster", "--user",
    "--token", "--as", "--as-group", "--as-uid", "--certificate-authority",
    "--client-certificate", "--client-key", "--request-timeout", "--tls-server-name",
    "--cache-dir", "--log-file", "--profile", "--profile-output", "-o", "--output", "-l",
    "--selector", "--field-selector", "--sort-by", "--template", "-f", "--filename", "-k",
    "--kustomize", "-c", "--container", "--since", "--since-time", "--tail", "--chunk-size",
    "--raw", "--subresource", "-L", "--label-columns", "--limit-bytes",
    "--max-log-requests", "--pod-running-timeout", "-v", "--v", "--vmodule", "--username",
    "--password"}
SECRET = {"secret", "secrets"}
# Flags that print a kubeconfig's credentials unredacted.
KUBE_RAW = {"--raw", "--flatten"}
HELM_READS = {"list", "ls", "status", "get", "history", "hist"}
# `helm get` parts that render no Secret manifest; all, manifest and hooks do.
HELM_GET_READS = {"values", "notes", "metadata"}
# Other programs that change the kubeconfig, and a word that marks the change
# (None: any argument does).
KUBE_SETTERS = {"kubectx": None, "aws": "update-kubeconfig", "gcloud": "get-credentials",
                "az": "get-credentials", "doctl": "kubeconfig", "kind": "export",
                "minikube": None, "k3d": None, "eksctl": None}
# A write to a file named after it, in one simple command.
FILE_WRITE = r"(?:>|\b(?:tee|cp|mv|ln|install|rsync|ditto|sed|perl|dd|truncate|rm|unlink)\b)[^;&|\n]*"
HELM_VALUE = {
    "-n", "--namespace", "--kube-context", "--kubeconfig", "--kube-apiserver", "--kube-token",
    "--kube-as-user", "--kube-as-group", "--kube-ca-file", "--kube-tls-server-name",
    "--registry-config", "--repository-cache", "--repository-config", "--burst-limit",
    "--qps", "-o", "--output", "--revision", "--max", "-f", "--filter", "--values", "--set",
    "--set-string", "--set-file", "--set-json", "--version", "--timeout", "--description",
    "--repo", "--username", "--password", "--ca-file", "--cert-file", "--key-file", "-l",
    "--selector", "--time-format", "--offset"}
READ_METHODS = {"GET", "HEAD"}
CURL_CONFIG = {"-K", "--config"}  # a file that may set a method, body or URL
CURL_PROXY = {"-x", "--proxy", "--preproxy"}
CURL_VALUE = walker.CURL_DATA | CURL_CONFIG | {
    "-X", "--request", "-H", "--header", "-o", "--output", "-u", "--user", "--url", "-x",
    "--proxy", "-A", "--user-agent", "-e", "--referer", "-b", "--cookie", "-c",
    "--cookie-jar", "-m", "--max-time", "--connect-timeout", "-w", "--write-out", "-r",
    "--range", "-E", "--cert", "--cacert", "--key", "--resolve", "--connect-to", "--retry",
    "--preproxy"}
WGET_CONFIG = {"-e", "--execute", "--config"}  # `-e method=POST`, a wgetrc
WGET_WRITE = walker.WGET_DATA | WGET_CONFIG
# The variables curl, wget and httpie take a proxy from.
PROXY_ENV = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
# curl --connect-to HOST1:PORT1:HOST2:PORT2 and --resolve [+]HOST:PORT:ADDR[,ADDR].
CONNECT_TO = re.compile(r"(\[[^\]]*\]|[^:]*):(\d*):(\[[^\]]*\]|[^:]*):(\d*)")
RESOLVE = re.compile(r"\+?(\[[^\]]*\]|[^:]*):(\d+|\*):(.*)", re.DOTALL)
DEFAULT_PORTS = {"http": 80, "https": 443}
# A URL starts with a scheme; `://` later in the text is part of a path or query.
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
# URL text a client reads another way than urlsplit: a backslash, a space, a
# control character, or a curl glob (`{a,b}`, `[1-3]`).
URL_ODD = re.compile(r"[\\\s\x00-\x1f{}]|\[[^\]]*-")
UNREADABLE = "a URL the guard cannot read"  # fixed text: a message never quotes the command
ROUTE_COMPUTED, ANY_PORT = "a route the shell computes", "a local port"
CLUSTER_UNTOLD = "a cluster the guard cannot tell"
# Labels that name no one target, and the kind of target each may be: an ask
# whose reason holds one lists every target of that kind (sd:14740).
CONTEXT_UNSHOWN = "a context the command does not show"
HOST_UNSHOWN = "a host the command does not show"
PROFILE_UNSHOWN = "a profile the command does not show"
VAGUE = {UNREADABLE: "net", ROUTE_COMPUTED: "net", ANY_PORT: "net", CLUSTER_UNTOLD: "kube",
         CONTEXT_UNSHOWN: "kube", HOST_UNSHOWN: "net", PROFILE_UNSHOWN: "aws"}
# A context name a kubeconfig may hold and a message may print.
NAME_SAFE = re.compile(r"[\w.@:/+=-]{1,128}")
# One host of a list: `[v6]`, `[v6]:port`, `host:port` or `host`.
HOST_PORT = re.compile(r"(\[[^\]]*\]|[^:\[\]]*)(?::(\d*))?")
KUBECONFIG_CAP = 1 << 22
CURRENT = re.compile(r"^current-context:[ \t]*(.*?)[ \t]*$", re.MULTILINE)


def label(name, patterns, command, unshown, safe=False):
    """NAME beside the overlay PATTERNS that list it; None when none does.

    A glob lists many targets, so an ask names the one reached, not the
    pattern alone. NAME shows only when COMMAND holds it or it is SAFE; one
    the environment supplied becomes UNSHOWN, a vague label.
    """
    if not patterns:
        return None
    listed = ", ".join(patterns)
    if name in patterns:
        return listed
    if not (safe or name.lower() in command.lower()):
        name = unshown
    return f"{name} [listed as {listed}]"


def ask(reason):
    """Hand the command to the operator, who sees it and decides (sd:14740)."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


def validate(data):
    """The lists of the overlay, one per key; ValueError for any other shape."""
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    extra = sorted(set(data) - set(KEYS))
    if extra:
        raise ValueError(f"unknown key {extra[0][:40]!r}")
    found = {}
    for key in KEYS:
        values = data.get(key, [])
        if not isinstance(values, list):
            raise ValueError(f"{key} is not a list")
        for value in values:
            if key == "ports":
                good = type(value) is int and 1 <= value <= 65535
            else:
                good = isinstance(value, str) and value and value.strip() == value \
                    and value.isprintable()
            if not good:
                raise ValueError(f"{key} holds {str(value)[:40]!r}")
        found[key] = [v.lower() for v in values] if key == "hosts" else list(values)
    return found


def load_targets():
    """The overlay's lists, None when it is absent; refuses on a broken one."""
    path = system_tools_config.config_dir("machine-setup") / OVERLAY
    try:
        return validate(json.loads(path.read_text()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        # A broken list must not silently turn the guard off.
        ask(f"readonly_guard: cannot read {path} ({error}), so it cannot tell "
            f"whether this command writes to a read-only target. {OK}")


def context_in(text):
    """The current-context a kubeconfig's TEXT (YAML or JSON) sets, None if none."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, dict):
        value = data.get("current-context")
        return value if isinstance(value, str) and value else None
    match = CURRENT.search(text)
    if not match:
        return None
    value = match.group(1)
    if value[:1] in ("'", '"'):
        close = value.find(value[0], 1)
        value = value[1:close] if close > 0 else ""
    else:
        value = re.split(r"\s#", value)[0].strip()
    return value or None


def loopback(host):
    """HOST is this machine: a name, or any form of address a client accepts."""
    if host in ("", "localhost") or host.endswith(".localhost"):
        return True
    try:  # 127.1, 2130706433, 0x7f.0.0.1 and 0177.0.0.1 are all 127.0.0.1
        return socket.inet_aton(host)[0] in (0, 127)
    except (OSError, ValueError):
        pass
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified or mapped.is_loopback \
        or mapped.is_unspecified


def live_braces(line):
    """LINE holds a brace expansion outside its quotes.

    A quote that holds an aws command is a shell's own line, so it stays,
    without its inner single quotes (sd:16002). An escape, a comment or a
    here-document in it may pair those another way: then it stays whole.
    """
    def own(quote):
        quote = quote[0]
        if not AWS.search(quote):
            return ""
        return quote if re.search(r"[\\#<]", quote) else re.sub(
            r"'[^']*'", lambda q: q[0] if AWS.search(q[0]) else "", quote)

    return bool(AWS_BRACES.search(QUOTED.sub(own, line)))


def live_backtick(line):
    """LINE holds a backtick that is no literal in an aws option's value.

    The lexer tells the literal ones, so each other backtick, one in a
    comment, a here-document or another command's words too, counts as live.
    """
    try:
        tokens = walker.lex(line)
    except walker.Unknown:
        return True
    literal, runs, before = 0, False, ""
    for token in tokens:
        if isinstance(token, walker.Op):
            runs = False
        elif runs and not is_dynamic(token) and not AWS.search(token) and (
                re.match(r"--[\w-]+=", token) or re.fullmatch(r"--[\w-]+", before)):
            literal += token.count("`")
        runs = runs or os.path.basename(token) == "aws"
        before = token
    return literal != line.count("`")


def aws_reads(service, operation):
    """The operation reads, by its name; it may still print a secret."""
    return bool(AWS_READ.fullmatch(operation) or operation in AWS_SERVICE_READS.get(service, ()))


def spelled(line):
    """Each aws run on LINE spells its operation (AWS_PLAIN).

    One that ends at a backtick may print nothing, and the next word is then
    the command (`` `aws s3 ls` eval ... ``), which the walker does not
    read. So beside it every run is a read that prints no secret (sd:16002).
    """
    runs = [AWS_PLAIN.match(line, found.start()) for found in AWS.finditer(line)]
    if not all(runs) or not any(line.startswith("`", run.end()) for run in runs):
        return all(runs)
    named = [run.groups() for run in runs if run[1]]
    return all(aws_reads(*pair) and not AWS_SECRET.search(pair[1])
               and not pair[1].startswith("get-parameter") for pair in named)


class Walk(walker.Shell):
    """aaif_guard's walker, reading the programs that reach a target.

    `protected` holds the overlay's lists; a refusal lands in `refused`.
    """

    def __init__(self, cwd, env, protected):
        super().__init__(cwd, env, protected)
        self.kube_runs = 0  # kubectl and helm runs that reach a cluster
        self.switch = None  # a part that changes the kubeconfig they read
        self.kubeconfigs = set()  # the kubeconfig files the guard read
        self.db_runs = set()  # database clients the line runs
        self.http_runs = 0  # curl, wget and httpie runs
        self.inner = False  # a runner or interpreter runs a guarded program
        self.added = False  # ... and may add words the line does not show
        self.refusals = []  # every refusal: one ask must show each write (sd:14740)
        self.aws_prefix = None  # the profile names the simple command being read sets

    def refuse(self, what, reach=""):
        """Record a refusal; REACH names the kinds of target it cannot name."""
        if not what:
            return
        if what not in self.refusals:
            self.refusals.append(what)
        # A vague label in the text counts too; a false match only lists more.
        self.protected["vague"] |= set(reach.split()) | {
            kind for label, kind in VAGUE.items() if label in what}
        super().refuse(what)

    def run(self, command):
        # eval and `sh -c` read their string anew, so what a quote held before may be live
        # there. It stays noted: eval changes the shell the next command runs in.
        # A nested string that runs no aws and sets no variable changes nothing aws gets.
        reaches = command == self.protected["command"] or "=" in command or AWS.search(command)
        if reaches and (live_braces(command) or live_backtick(command)):
            self.protected["aws_live"] = True
        return super().run(command)

    def nested(self, command, env):
        inner = super().nested(command, env)
        for what in inner.refusals:
            self.refuse(what)
        self.kube_runs += inner.kube_runs
        self.switch = self.switch or inner.switch
        self.kubeconfigs |= inner.kubeconfigs
        self.db_runs |= inner.db_runs
        self.http_runs += inner.http_runs
        self.inner = self.inner or inner.inner
        self.added = self.added or inner.added
        return inner

    def handlers(self):
        found = {"kubectl": self.kubectl, "helm": self.helm, "curl": self.curl,
                 "wget": self.wget, "http": self.httpie, "https": self.httpie,
                 "xh": self.httpie, "xhs": self.httpie}
        for name in DATABASES:  # judged on the line's text in main
            found[name] = lambda args, env, name=name: self.db_runs.add(name)
        for name in KUBE_SETTERS:
            found[name] = lambda args, env, name=name: self.kube_setter(name, args)
        found["aws"] = self.aws  # a kubeconfig setter too
        return found

    def guarded(self, text):
        """TEXT names a program the guard reads; aws only where a profile is listed."""
        return bool(GUARDED.search(text) or (self.protected["aws_profiles"] and AWS.search(text)))

    def shown(self, value):
        """VALUE when the command holds it literally, else a placeholder.

        The walker expands variables from the environment; a message must not
        print what they hold.
        """
        text = str(value)
        return text if text and text in self.protected["command"] else "<computed>"

    def kube_setter(self, name, args):
        mark = KUBE_SETTERS[name]
        if args and (mark is None or any(is_dynamic(a) or a == mark for a in args)):
            self.switch = self.switch or name

    def hidden(self, head, bare):
        return False  # interpreters are judged in `simple`

    def simple(self, words):
        # A wrapper (`env NAME=x aws`) hands its command back here: one prefix for both.
        outer, self.aws_prefix = self.aws_prefix is None, self.aws_prefix or {}
        # A nested shell runs inside this call, in the environment its wrapper left.
        wrapped = self.protected["aws_wrapped"]
        told = [os.path.basename(w) for w in words if not ASSIGN.fullmatch(w)]
        before = itertools.takewhile(lambda w: w != "aws", told)
        if not all(map(AWS_KEEPS_ENV.fullmatch, before)):
            self.protected["aws_wrapped"] = True
        try:
            self.simple_command(words)
        finally:
            self.protected["aws_wrapped"] = wrapped
            if outer:
                self.aws_prefix = None

    def simple_command(self, words):
        start = next((k for k, w in enumerate(words) if not ASSIGN.fullmatch(w)), len(words))
        head = os.path.basename(words[start]) if start < len(words) else ""
        for item in words:
            if item.startswith("KUBECONFIG="):
                full = self.expand(item, dict(self.env))
                value = full.partition("=")[2]
                self.protected["kube_words"].append(
                    walker.word(value, is_dynamic(full)) if value else None)
                if not head:  # unexported, unless the variable already was
                    self.protected["loose_kube"] = True
        # Read unexpanded: the walker's environment is the shell's, not a process's.
        at = next((k for k, w in enumerate(words) if os.path.basename(w) == "aws" and not ASSIGN.fullmatch(w)), len(words))
        for k, item in enumerate(words):
            name, eq, value = item.partition("=")
            if eq and name in AWS_NAMES:
                value = walker.word(value, is_dynamic(item))
                self.protected["aws_words"].append((name, value))
                if k < at:
                    self.aws_prefix[name] = value
        told = [w for w in words if not ASSIGN.fullmatch(w)]
        run = list(itertools.dropwhile(lambda w: w != "unset", told))  # behind any zsh modifier
        at = len(told) - len(run)
        setting = told[at - 1:at] == ["config"] and "git" in told[:at]  # `git config unset` (sd:16002)
        if not setting and any(a in AWS_NAMES or not re.fullmatch(r"-[fv]|\w+", a) for a in run[1:]):
            self.protected["aws_untold"] = True  # it may drop a profile, by name or by a pattern
        if head in ("source", "."):
            self.protected["aws_untold"] = True  # the file may export a profile
        guarded = self.guarded(" ".join(words))
        if self.fed and (head in walker.SHELLS or CODE.fullmatch(head)):
            self.unknown = True  # it runs code it reads from a pipe or a here-document
            self.added = self.added or guarded
            self.inner = self.inner or guarded
        if guarded and head in walker.RUNNERS:
            self.inner = self.added = True
            self.runner(head, words, start)
            return
        if CODE.fullmatch(head):  # a script's own file name runs nothing (sd:15500)
            guarded = self.guarded(" ".join(w for w in words if not self.script(w)))
        if guarded and (CODE.fullmatch(head) or head in ("source", ".")):
            self.inner = True
            self.refuse(f"`{head}` runs code that names kubectl, helm, aws, or an HTTP or "
                        "database client, which the guard does not read", "kube net aws")
            return
        if guarded and (head in walker.SHELLS or head == "eval"):
            self.inner = True  # its string is walked; computed, it is refused in main
        super().simple(words)

    def script(self, item):
        """ITEM is a script file that exists, named literally."""
        return bool(re.search(r"\.(?:[cm]?[jt]sx?|py|pl|rb|php)$", item)) and not is_dynamic(item) \
            and not self.cwd_dynamic and os.path.isfile(os.path.join(self.cwd, item))

    def runner(self, head, words, start):
        """Walk the command a runner runs, its placeholders read as computed."""
        # Builtins (`.`, `source`, `eval`) are no program a runner can start.
        inner = set(self.handlers()) | walker.SHELLS | walker.WRAPPERS | walker.RUNNERS \
            | {"timeout"}
        at = next((k for k in range(start + 1, len(words))
                   if os.path.basename(words[k]) in inner
                   or CODE.fullmatch(os.path.basename(words[k]))), None)
        if at is None:
            self.refuse(f"`{head}` runs a guarded program the guard cannot find in its words",
                        "kube net aws")
            return
        replace = "{}" if head in ("find", "parallel") else None
        options = words[start + 1:at]
        for k, item in enumerate(options):
            if head == "xargs" and item in ("-I", "-J") and k + 1 < len(options):
                replace = options[k + 1]
            elif head == "xargs" and item[:2] in ("-I", "-J") and len(item) > 2:
                replace = item[2:]
            elif head == "xargs" and item.startswith("--replace"):
                replace = item.partition("=")[2] or "{}"
            elif head == "xargs" and item.startswith("-i"):
                replace = item[2:] or "{}"
        rest = []
        for item in words[at:]:
            text = PLACEHOLDER.sub(RUNNER_ARG, item)
            text = text.replace(replace, RUNNER_ARG) if replace else text
            rest.append(walker.word(text, is_dynamic(item) or text != item))
        if head in ("xargs", "parallel"):
            rest.append(walker.word(RUNNER_ARG, True))  # the words it reads from input
        self.simple(words[:start] + rest)

    # --- kubectl and helm ---------------------------------------------------
    def kubectl(self, args, env):
        flags, words = options(args, KUBE_VALUE)
        if not words:
            return
        verb, sub = words[0], (words[1] if len(words) > 1 else "")
        names = {name for name, _ in flags}
        if verb == "config" and not is_dynamic(sub) and sub in KUBE_SUB_READS["config"]:
            if names & KUBE_RAW and self.protected["kube_contexts"]:
                self.refuse("`kubectl config view` with --raw or --flatten prints the "
                            "credentials of read-only targets", "kube")
                return
        elif verb == "config":
            self.switch = self.switch or f"kubectl config {self.shown(sub)}"
            # A rename or redefinition would let another name reach a listed cluster.
            if sub != "use-context" and any(is_dynamic(w) or self.listed(w) for w in words[2:]):
                self.refuse(f"`kubectl config {self.shown(sub)}` would change a read-only "
                            "context", "kube")
                return
        else:
            self.kube_runs += 1
        target = self.kube_target("kubectl", flags, env, {"--context"}, {"-s", "--server"},
                                  None, {"--cluster"})
        if target is None:
            return
        if is_dynamic(verb) or is_dynamic(sub) or not (
                verb in KUBE_READS or sub in KUBE_SUB_READS.get(verb, ())):
            self.refuse(f"`kubectl {self.shown(verb)}` would change a read-only target "
                        f"({target})")
        elif verb in ("get", "describe") and self.secret(flags, words[1:]):
            self.refuse(f"`kubectl {verb}` may read a secret on a read-only target "
                        f"({target})")

    def helm(self, args, env):
        flags, words = options(args, HELM_VALUE)
        if not words:
            return
        self.kube_runs += 1
        target = self.kube_target("helm", flags, env, {"--kube-context"},
                                  {"--kube-apiserver"}, "HELM_KUBECONTEXT", set())
        if target is None:
            return
        if is_dynamic(words[0]) or words[0] not in HELM_READS:
            self.refuse(f"`helm {self.shown(words[0])}` would change a read-only target "
                        f"({target})")
        elif words[0] == "get" and (len(words) < 2 or is_dynamic(words[1])
                                    or words[1] not in HELM_GET_READS):
            self.refuse("`helm get` of other than values, notes or metadata may print a "
                        f"secret of a read-only target ({target})")

    def kube_target(self, tool, flags, env, context_flags, server_flags, context_env,
                    cluster_flags):
        """The label of the read-only target a kubectl or helm run reaches.

        None for another target. The label is `label`s: the context, or a port,
        never text the command does not show. An unresolved target is
        refused while the overlay lists a context.
        """
        def last(names):
            value = next((v for n, v in reversed(flags) if n in names), None)
            return value if value is None or value or is_dynamic(value) else None

        server = last(server_flags)
        if server is not None:
            if is_dynamic(server):
                # It may be any listed cluster, host or local port (sd:14740).
                if any(self.protected[k] for k in ("kube_contexts", "hosts", "ports")):
                    self.refuse(f"the guard cannot tell which cluster `{tool}` reaches "
                                "(its API server is computed); write the server out",
                                "kube net")
                return None
            label = self.url_target(server)
            if label:
                return label
        elif last(cluster_flags) is not None:
            return self.unresolved(tool, "--cluster names no context")
        context = last(context_flags)
        if context is None and context_env and env.get(context_env):
            context = env[context_env]
        if context is not None:
            if is_dynamic(context):
                return self.unresolved(tool, "its context is computed")
            return self.listed(context)
        # Every kubeconfig the run may read: the flag's, else the one in its
        # environment, the inherited one after a bare assignment, and each one
        # a KUBECONFIG= word on the line names.
        flag = last({"--kubeconfig"})
        sources = [flag] if flag is not None else [env.get("KUBECONFIG")]
        if flag is None and self.protected["loose_kube"]:
            sources.append(os.environ.get("KUBECONFIG"))
        labels, whys = [], []
        for k, value in enumerate(sources + self.protected["kube_words"]):
            context, why = self.current_context(value, env, single=k == 0 and flag is not None)
            # A kubeconfig's context is no text of the command or the environment.
            found = context and self.listed(context, bool(NAME_SAFE.fullmatch(context)))
            if found:
                labels.append(found)
            elif why:
                whys.append(why)
        if labels:  # every one the run may reach, and a mark for a source left unread
            return ", ".join(dict.fromkeys(labels + [CLUSTER_UNTOLD] * bool(whys)))
        return self.unresolved(tool, whys[0]) if whys else None

    def listed(self, context, safe=False):
        """CONTEXT beside every overlay pattern it matches (`label`); None for no match."""
        return label(context, [p for p in self.protected["kube_contexts"]
                               if fnmatch.fnmatchcase(context, p)],
                     self.protected["command"], CONTEXT_UNSHOWN, safe)

    def unresolved(self, tool, why):
        if self.protected["kube_contexts"]:
            self.refuse(f"the guard cannot tell which cluster `{tool}` reaches ({why}); "
                        "name a --context", "kube")
        return None

    def current_context(self, value, env, single=False):
        """(context, None) from the kubeconfig VALUE names, or (None, why).

        VALUE is a --kubeconfig path when SINGLE, else a KUBECONFIG list;
        empty or None is the default file.
        """
        # The split pieces carry no marker: the whole value is checked.
        if is_dynamic(value):
            return None, "its kubeconfig is computed"
        if single:
            paths = [value]
        else:
            paths = [p for p in (value or "").split(os.pathsep) if p] or ["~/.kube/config"]
        home = env.get("HOME") or os.path.expanduser("~")
        unread = False
        for path in paths:
            name = path if path == "~/.kube/config" else self.shown(path)
            if path == "~" or path.startswith("~/"):
                path = os.path.join(home, path[2:])
            if not os.path.isabs(path):
                if self.cwd_dynamic:
                    return None, f"{name} is relative to an unknown directory"
                path = os.path.join(self.cwd, path)
            self.kubeconfigs.add(path)
            try:
                with open(path, "rb") as handle:
                    raw = handle.read(KUBECONFIG_CAP + 1)
            except OSError as error:
                return None, f"cannot read {name}: {error.strerror or 'error'}"
            if len(raw) > KUBECONFIG_CAP:
                return None, f"{name} is over {KUBECONFIG_CAP} bytes"
            text = raw.decode("utf-8", "replace")
            name = context_in(text)
            if name:
                return name, None
            # Only the empty value kubectl writes is no context: any other form may be one.
            unread = unread or "current-context" in re.sub(r'(?m)^current-context: ""$', "", text)
        if unread or env.get("KUBERNETES_MASTER"):
            return None, "no current-context is set"
        return None, None  # every kubeconfig reads and names no cluster (sd:15500)

    def secret(self, flags, words):
        """A get or describe that may read a Secret."""
        names = {name for name, _ in flags}
        if names & {"-f", "--filename", "-k", "--kustomize"}:
            return True  # the kind is in a file
        if any(is_dynamic(v) or "secret" in v.lower() for n, v in flags if n == "--raw"):
            return True
        for token in words:
            if is_dynamic(token):
                return True
            for part in token.lower().split(","):
                if part.split("/")[0].split(".")[0] in SECRET:
                    return True
        return False

    # --- aws ------------------------------------------------------------------
    def aws(self, args, env):
        self.kube_setter("aws", args)
        listed = self.protected["aws_profiles"]
        if not listed:
            return
        named, short, words, odd, rest = [], [], [], False, list(args)
        while rest:
            token = rest.pop(0)
            name, eq, value = token.partition("=")
            if not token.startswith("-"):
                words.append(token)
                continue
            # The CLI takes a prefix of one option for it (`--prof`, `--reg`).
            meant = {name} & AWS_KNOWN or {o for o in AWS_KNOWN if len(name) > 2 and o.startswith(name)}
            if meant == {"--profile"}:
                value = walker.word(value, is_dynamic(token)) if eq else rest.pop(0) if rest else ""
                (named if name == "--profile" else short).append(value)
            elif len(meant) == 1 and meant <= AWS_VALUE:
                del rest[:not eq]
            elif len(words) < 2 and not (len(meant) == 1 and meant <= AWS_FLAGS):
                odd = True  # it may take the next word, so the operation is another
        line = self.protected["command"]
        # A runner (xargs, find) adds words the line does not show.
        computed = AWS_COMPUTED.search(line) or self.protected["aws_live"] or any(map(is_dynamic, args))
        plain = not computed or spelled(line)
        if plain and len(words) < 2 and not any(map(is_dynamic, words)):
            return  # `aws`, `aws help`, `aws --version`: no operation runs
        service, operation = (words + [""])[:2]
        odd = odd or is_dynamic(service) or is_dynamic(operation)
        secret = AWS_SECRET.search(operation) or (
            service == "ssm" and operation.startswith("get-parameter") and (computed or any(
                is_dynamic(a) or len(a) > 2 and any(
                    o.startswith(a.partition("=")[0]) for o in AWS_DECRYPTS)
                for a in args)))
        if plain and not odd and not secret and aws_reads(service, operation):
            return  # a read passes on every profile
        # A short form may be an option of the operation, so it hides no other profile.
        # The CLI reads an empty value as none, and the last value holds.
        given = [p for p in short + named if p or is_dynamic(p)]
        profiles = given + ([] if named and len(given) == len(short + named) else self.aws_env_profiles())
        if computed or any(map(is_dynamic, profiles)):
            self.refuse("the guard cannot tell which profile and options `aws` gets; write them out, with no "
                        "computed word on the line", "aws")
            return
        found = [label(p, [g for g in listed if fnmatch.fnmatchcase(p, g)],
                       self.protected["command"], PROFILE_UNSHOWN) for p in profiles]
        target = ", ".join(dict.fromkeys(f for f in found if f))
        ran = f"`aws {self.shown(service)} {self.shown(operation)}`"
        if not target:
            return
        if odd:
            self.refuse(f"the guard cannot tell which operation `aws` runs on a read-only "
                        f"profile ({target})")
        elif secret:
            self.refuse(f"{ran} may read a secret on a read-only profile ({target})")
        else:
            self.refuse(f"{ran} is no read the guard knows, on a read-only profile ({target})")

    def aws_env_profiles(self):
        """Every profile the environment may give this aws run (rule 5); a
        computed word stands for one the guard cannot tell."""
        text, found = self.protected["command"], []
        reset = self.protected["aws_wrapped"] or AWS_ENV_RESET.search(text)
        for name in AWS_NAMES:
            if name in self.aws_prefix and not reset:  # the run's own prefix: certain, unless a wrapper drops it
                value = self.aws_prefix[name]
                if value or is_dynamic(value):
                    return found + [value]
                continue  # set empty, which aws reads as not set
            # Named with no value, or set inside a word (`x=AWS_PROFILE=y; env $x`): untold.
            if self.protected["aws_untold"] or re.search(rf"{name}(?!=)|[^\s;&|(]{name}=", text):
                return [walker.word("", True)]
            opened = re.match(rf"\s*export\s+{name}=([\w.@:/+-]+)\s*(?:;|&&|\n)", text)
            if opened and text.count(name) == 1 and not reset:
                return found + [opened.group(1)]
            found += [v for n, v in self.protected["aws_words"] if n == name and (v or is_dynamic(v))]
            inherited = os.environ.get(name)
            if inherited:
                found.append(inherited)
                if not reset and name + "=" not in text:
                    return found
        return found + ["default"]

    # --- HTTP clients ---------------------------------------------------------
    def curl(self, args, env):
        self.http_runs += 1
        flags, words = options(args, CURL_VALUE, walker.CURL_SHORT)
        names = {name for name, _ in flags}
        methods = [v for n, v in flags if n in ("-X", "--request")]
        if names & (walker.CURL_DATA | CURL_CONFIG) or any(
                is_dynamic(m) or m.upper() not in READ_METHODS for m in methods):
            routes = [v for n, v in flags if n in CURL_PROXY] + self.proxies(env)
            for name, value in flags:
                if name in ("--connect-to", "--resolve"):  # no other value is a route
                    routes += self.curl_route(name, value)
            self.http_write("curl", words + [v for n, v in flags if n == "--url"], routes,
                            names & CURL_CONFIG)

    def wget(self, args, env):
        self.http_runs += 1
        flags, words = options(args, walker.WGET_VALUE, set("OoaeUPtTwiB"))
        names = {name for name, _ in flags}
        methods = [v for n, v in flags if n == "--method"]
        if names & WGET_WRITE or any(is_dynamic(m) or m.upper() not in READ_METHODS
                                     for m in methods):
            listed = names & {"-i", "--input-file"}
            self.http_write("wget", words + ([walker.word("-i", True)] if listed else []),
                            self.proxies(env), names & WGET_CONFIG)

    def httpie(self, args, env):
        self.http_runs += 1
        flags, words = options(args, walker.HTTPIE_VALUE, set("aAosp"))
        if not words:
            return
        named = None
        # A computed first word may be the method: judge it and the next as URLs.
        computed = len(words) > 1 and is_dynamic(words[0])
        if len(words) > 1 and re.fullmatch(r"[A-Za-z]+", words[0]):
            named, words = words[0].upper(), words[1:]
        body = self.fed or any(name == "--raw" for name, _ in flags) or any(
            is_dynamic(item) or not (m := walker.HTTPIE_ITEM.match(item))
            or m.group(1) not in ("==", ":") for item in words[1:])
        if computed or body or (named or "GET") not in READ_METHODS:
            # `--proxy http:URL`; a computed value stays whole, with its marker.
            proxies = [v if is_dynamic(v) or not re.match(r"[A-Za-z]+:[^/]", v)
                       else v.partition(":")[2] for n, v in flags if n == "--proxy"]
            self.http_write("http", words[:2] if computed else words[:1],
                            proxies + self.proxies(env))

    @staticmethod
    def proxies(env):
        return [env[name] for name in PROXY_ENV if env.get(name)]

    @staticmethod
    def curl_route(name, value):
        """The HOST:PORT texts a --connect-to or --resolve sends a request to."""
        if is_dynamic(value):
            return [value]
        if name == "--connect-to":
            match = CONNECT_TO.fullmatch(value)
            return [f"{match.group(3)}:{match.group(4)}" if match else UNREADABLE]
        match = RESOLVE.fullmatch(value)
        if not match:
            return [UNREADABLE]
        port = match.group(2).replace("*", "")
        return [f"[{addr.strip().strip('[]')}]:{port}" for addr in match.group(3).split(",")]

    def http_write(self, tool, urls, routes=(), unread=()):
        if not (self.protected["hosts"] or self.protected["ports"]):
            return
        if unread:
            self.refuse(f"`{tool}` reads its target from {sorted(unread)[0]}, which the "
                        "guard cannot read", "net")
        for route in routes:
            target = self.route_target(route)
            if target:
                self.refuse(f"`{tool}` would route a write to a read-only target "
                            f"({target})")
        for url in urls:
            if is_dynamic(url):
                self.refuse(f"`{tool}` writes to a URL the shell computes", "net")
                continue
            target = self.url_target(url)
            if target:
                self.refuse(f"`{tool}` would write to a read-only target ({target}); "
                            "send only GET or HEAD, with no body")

    def url_target(self, text):
        """The label of the read-only target URL TEXT names, None for another."""
        try:
            if URL_ODD.search(text):
                raise ValueError("a client reads it another way")
            parts = urlsplit(text if SCHEME.match(text) else "http://" + text)
            host, port = parts.hostname, parts.port
            if not host:
                raise ValueError("no host")
        except ValueError:
            return UNREADABLE  # fail closed
        if port is None:
            port = DEFAULT_PORTS.get(parts.scheme.lower())
        return self.host_target(host, port)

    def route_target(self, text):
        """The label of the read-only target a proxy or route TEXT names.

        None for another target, and for an empty TEXT (no proxy).
        """
        if is_dynamic(text):
            return ROUTE_COMPUTED
        if not text:
            return None
        if SCHEME.match(text):
            return self.url_target(text)
        match = HOST_PORT.fullmatch(text.partition("/")[0])
        if URL_ODD.search(text) or not match:
            return UNREADABLE
        return self.host_target(match.group(1), int(match.group(2)) if match.group(2) else None)

    def host_target(self, host, port):
        """The label of the read-only target HOST and PORT name, None for another.

        The label is `label`s or a port, never text the command does not show.
        HOST is read as a client reads it: percent-decoded, width-folded,
        lower-cased, without brackets or a root dot.
        """
        host = unicodedata.normalize("NFKC", unquote(str(host))).replace("。", ".")
        host = host.lower().strip("[]").rstrip(".")
        patterns = [p for p in self.protected["hosts"] if host and fnmatch.fnmatchcase(host, p)]
        if patterns:
            return label(host, patterns, self.protected["command"], HOST_UNSHOWN)
        if loopback(host) and self.protected["ports"]:
            if port in self.protected["ports"]:
                return f"local port {port}"
            if port is None:
                return ANY_PORT
        return None

def names_target(text, targets, command=None):
    """Every listed host or port named anywhere in TEXT, as its `label`; or None.

    TEXT is read as written and decoded (percent, width, backslashes); a port
    is any run of digits, a host any name, past a flag's leading `-x`. The
    labels come joined by ", ", so an ask shows each one. A host shows by
    name only when COMMAND (default TEXT) holds it.
    """
    command = text if command is None else command
    plain = unicodedata.normalize("NFKC", unquote(text)).replace("。", ".").replace("\\", "")
    hits = []
    for variant in (text.lower(), plain.lower()):
        for digits in re.findall(r"(?<!\d)0*(\d{1,5})(?!\d)", variant):
            if int(digits) in targets["ports"]:
                hits.append(f"local port {int(digits)}")
        for token in re.findall(r"[\w.-]+", variant):
            # Sorted: a flag glued to its value (`-hNAME`) lists each reading, in one order.
            for name in sorted({token, token.lstrip("-"), token[2:] if token[:1] == "-" else ""}):
                name = name.rstrip(".")
                hits.append(label(name, [p for p in targets["hosts"]
                                         if name and fnmatch.fnmatchcase(name, p)],
                                  command, HOST_UNSHOWN))
    return ", ".join(dict.fromkeys(filter(None, hits))) or None


def unquoted_expansion(text):
    """TEXT expands a variable or command outside quotes, which splits into words."""
    quote, i = None, 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            i += 2
            continue
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
        elif quote is None and (ch == "`" or (ch == "$" and text[i + 1:i + 2] != ""
                                             and (text[i + 1].isalnum() or text[i + 1] in "_{(@*"))):
            return True
        i += 1
    return False


def write_sign(text):
    """The first sign in TEXT that an HTTP client may send other than a bare read."""
    if any(m.upper() not in READ_METHODS for m in METHOD.findall(text)):
        return "a method other than GET or HEAD"
    for name, pattern in WRITE_SIGNS:
        if pattern.search(text):
            return name
    return "an unquoted expansion" if unquoted_expansion(text) else None


def database_reason(command, runs, targets):
    """(why, reach): every way a line that runs the database clients RUNS reaches a
    listed target, and "net" when one of them names no target; (None, "") for none."""
    text = "\n".join([command] + [v for k, v in os.environ.items()
                                  if k.startswith(("PG", "MYSQL")) and "PASS" not in k])
    whys, reach = [], ""
    named = names_target(text, targets, command)
    if named:
        whys.append(f"names the read-only target {named}")
    for port in sorted({DATABASES[r] for r in runs if DATABASES[r] in targets["ports"]}):
        whys.append(f"reaches the read-only local port {port} by default")
    if DB_INDIRECT.search(text):
        whys.append("reads its target from a service or option file, which the guard "
                    "cannot read")
        reach = "net"
    if re.search(r"[$`]", command):
        whys.append("reaches a target the shell computes")
        reach = "net"
    return " and ".join(whys) or None, reach


def walk(command, cwd, targets):
    # The command rides along for `shown`; nested walkers share the dict.
    shell = Walk(cwd, os.environ, dict(targets, command=command, kube_words=[],
                                       loose_kube=False, vague=set(), aws_words=[],
                                       aws_untold=False, aws_wrapped=False,
                                       aws_live=False))
    try:
        return shell.run(command)
    except (RecursionError, walker.Unknown):
        shell.unknown = True
    except Exception as error:  # a shape the walker trips on: fail closed
        shell.refuse(f"the guard failed to read this command ({type(error).__name__})",
                     "kube net")
    return shell


def main():
    try:
        payload = json.load(sys.stdin)
        args = payload.get("tool_input") or {}
        command = args.get("command")
    except (ValueError, AttributeError):
        sys.exit(0)
    if payload.get("tool_name") != "Bash" or not isinstance(command, str) \
            or not (GUARDED.search(command) or AWS.search(command)):
        sys.exit(0)
    targets = load_targets()
    if not targets or not any(targets.values()):
        sys.exit(0)
    shell = walk(command, str(payload.get("cwd") or os.getcwd()), targets)
    where = f"<config>/machine-setup/{OVERLAY}"
    if targets["kube_contexts"] and shell.kube_runs:
        changed = shell.switch or next(("a file write" for path in shell.kubeconfigs if re.search(
            FILE_WRITE + r"(?<![\w.-])" + re.escape(os.path.basename(path)) + r"(?![\w.-])",
            command)), None)
        if changed:
            shell.refuse(f"{changed} changes the kubeconfig before kubectl or helm reads "
                         "it, so the guard cannot tell the cluster; run them apart", "kube")
    if targets["hosts"] or targets["ports"]:
        runs = shell.db_runs | (set(DATABASE.findall(command)) if shell.unknown else set())
        why, reach = database_reason(command, runs, targets) if runs else (None, "")
        if why:
            shell.refuse(f"the line that runs `{'`, `'.join(sorted(runs))}` {why}", reach)
        if shell.http_runs or (shell.unknown and HTTP.search(command)):
            named = names_target(command, targets)
            sign = named and (write_sign(command) or (shell.added and "a runner"))
            if sign:
                shell.refuse(f"an HTTP client beside the read-only target {named} carries "
                             f"{sign}; send a plain GET or HEAD")
    if shell.guarded(command) and ARRAY.search(command) and (
            names_target(command, targets) or KUBE.search(command) or AWS.search(command)):
        shell.refuse("an array expansion may hide what kubectl, helm, aws, or an HTTP or "
                     "database client runs", "kube net aws")
    if shell.unknown and shell.inner and shell.guarded(command) and (
            names_target(command, targets) or KUBE.search(command) or AWS.search(command)):
        shell.refuse("a runner or interpreter runs a guarded program from text the guard "
                     "cannot read", "kube net aws")
    if shell.unknown:
        if targets["aws_profiles"] and AWS.search(command):
            shell.refuse("the guard cannot read this command fully, and it runs aws", "aws")
        if targets["kube_contexts"] and KUBE.search(command):
            shell.refuse("the guard cannot read this command fully, and it runs kubectl "
                         "or helm", "kube")
        named = names_target(command, targets) if CLIENT.search(command) else None
        if named:  # unread text may reach more than it names
            shell.refuse("the guard cannot read this command fully, and it names the "
                         f"read-only target {named} beside an HTTP or database client", "net")
    if not shell.refusals:
        sys.exit(0)
    # One ask shows every reason and every target: the operator approves only
    # what it shows. A reason that cannot tell its target lists each it may be.
    vague = shell.protected["vague"]
    kinds = [("context", targets["kube_contexts"] if "kube" in vague else []),
             ("host or port", (targets["hosts"] + [f"local port {p}" for p in targets["ports"]])
              if "net" in vague else []),
             ("profile", targets["aws_profiles"] if "aws" in vague else [])]
    may = " and ".join(f"any read-only {kind} ({', '.join(names)})"
                       for kind, names in kinds if names)
    ask(f"Read-only target: {'; '.join(shell.refusals)}. "
        + (f"The guard cannot tell every target: this command may reach {may}. " if may else "")
        + f"Targets in {where} are read-only for agents. {OK}")


if __name__ == "__main__":
    main()
