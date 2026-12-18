#!/usr/bin/env python3
"""PreToolUse guard: agent commands against read-only targets only read (sd:14690).

The targets come from `<config>/machine-setup/readonly-targets.json` alone:
kube context names or globs (`kube_contexts`), host globs (`hosts`) and local
ports (`ports`); `readonly-targets.json.example` beside this file shows the
shape. A machine without the file is not guarded.

A Bash command is walked with aaif_guard's shell lexer and walker, so
wrappers (`rtk proxy`, `timeout`, `env`, `sh -c`, `xargs`) and command
substitutions are read the same way. On a read-only target:

- kubectl runs only its read verbs, and never reads a secret;
- helm runs only list, status, get and history;
- curl, wget and httpie send only GET or HEAD, with no body;
- psql, mysql, mongosh and redis-cli do not run.

kubectl and helm fail closed: while the file lists a context, a run whose
target the guard cannot resolve (an unreadable kubeconfig, a computed
context) is refused. A command part the walker cannot read is refused when it
names kubectl or helm, or names a listed host or port beside an HTTP or
database client. MCP tools, codex and opencode are not guarded.

Exit 0 with no output = allow.
"""

import fnmatch
import ipaddress
import json
import os
import re
import socket
import sys
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import aaif_guard as walker  # the one shell lexer and walker
from aaif_guard import deny, is_dynamic, options
import system_tools_config  # on sys.path through aaif_guard

KEYS = ("kube_contexts", "hosts", "ports")
OVERLAY = "readonly-targets.json"
# A command that may reach a target: the gate before any parsing.
GUARDED = re.compile(r"\b(kubectl|helm|curl|wget|https?|xhs?|psql|mysql|mongosh|mongo|redis-cli)\b")
KUBE = re.compile(r"\b(kubectl|helm)\b")
CLIENT = re.compile(r"\b(curl|wget|https?|xhs?|psql|mysql|mongosh|mongo|redis-cli)\b")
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
# Database clients: host flags, port flags, host and port variables, default
# port, the flags whose value is a connection string, and whether a positional
# word is one (`psql CONNINFO`, `mongosh URI`; never `mysql DB`, `redis-cli CMD`).
DATABASES = {
    "psql": ({"-h", "--host"}, {"-p", "--port"}, ("PGHOST", "PGPORT"), 5432,
             {"-d", "--dbname"}, True),
    "mysql": ({"-h", "--host"}, {"-P", "--port"}, ("MYSQL_HOST", "MYSQL_TCP_PORT"), 3306,
              set(), False),
    "mongosh": ({"--host"}, {"--port"}, (None, None), 27017, set(), True),
    "mongo": ({"--host"}, {"--port"}, (None, None), 27017, set(), True),
    "redis-cli": ({"-h"}, {"-p"}, (None, None), 6379, {"-u"}, False),
}
DB_FILES = {"--defaults-file", "--defaults-extra-file", "--login-path"}  # mysql
DB_VALUE = {"-U", "--username", "-d", "--dbname", "-c", "--command", "-f", "--file",
            "-u", "--user", "-e", "--execute", "-a", "--uri", "-D", "--database",
            "-n"} | DB_FILES
# mongosh and mongo options that take a value, so the value is no target.
MONGO_VALUE = {"--eval", "--authenticationDatabase", "--authenticationMechanism", "--password"}
DB_HOST_KEYS = {"host", "hostaddr"}
# Why a client is refused; fixed text, as a message never quotes the command.
UNREADABLE = "a URL the guard cannot read"
DB_COMPUTED = "reaches a host or port the shell computes"
DB_UNREAD = "names a connection string the guard cannot read"
DB_FILE = "reads its target from an option or service file, which the guard cannot read"
# One host of a list: `[v6]`, `[v6]:port`, `host:port` or `host`.
HOST_PORT = re.compile(r"(\[[^\]]*\]|[^:\[\]]*)(?::(\d*))?")
KUBECONFIG_CAP = 1 << 22
CURRENT = re.compile(r"^current-context:[ \t]*(.*?)[ \t]*$", re.MULTILINE)


def validate(data):
    """The three lists of the overlay; ValueError for any other shape."""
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
        deny(f"readonly_guard: cannot read {path} ({error}): refusing commands that "
             "may reach a read-only target until it is fixed.")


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


def conninfo(text):
    """The (keyword, value) pairs of a libpq connection string, as libpq reads it.

    A value ends at white space, or is single-quoted; a backslash escapes the
    next character in both. ValueError for a string libpq refuses.
    """
    pairs, i, n = [], 0, len(text)
    while True:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            return pairs
        start = i
        while i < n and text[i] != "=" and not text[i].isspace():
            i += 1
        key = text[start:i]
        while i < n and text[i].isspace():
            i += 1
        if i >= n or text[i] != "=" or not key:
            raise ValueError("a keyword with no value")
        i += 1
        while i < n and text[i].isspace():
            i += 1
        quoted, value = i < n and text[i] == "'", []
        i += quoted
        while i < n and (text[i] != "'" if quoted else not text[i].isspace()):
            if text[i] == "\\" and i + 1 < n:
                i += 1
            value.append(text[i])
            i += 1
        if quoted and i >= n:
            raise ValueError("an open quote")
        i += quoted
        pairs.append((key.lower(), "".join(value)))


class Walk(walker.Shell):
    """aaif_guard's walker, reading the programs that reach a target.

    `protected` holds the overlay's lists; a refusal lands in `refused`.
    """

    def __init__(self, cwd, env, protected):
        super().__init__(cwd, env, protected)
        self.kube_runs = 0  # kubectl and helm runs that reach a cluster
        self.switch = None  # a part that changes the kubeconfig they read
        self.kubeconfigs = set()  # the kubeconfig files the guard read

    def nested(self, command, env):
        inner = super().nested(command, env)
        self.kube_runs += inner.kube_runs
        self.switch = self.switch or inner.switch
        self.kubeconfigs |= inner.kubeconfigs
        return inner

    def handlers(self):
        found = {"kubectl": self.kubectl, "helm": self.helm, "curl": self.curl,
                 "wget": self.wget, "http": self.httpie, "https": self.httpie,
                 "xh": self.httpie, "xhs": self.httpie}
        for name in DATABASES:
            found[name] = lambda args, env, name=name: self.database(name, args, env)
        for name in KUBE_SETTERS:
            found[name] = lambda args, env, name=name: self.kube_setter(name, args)
        return found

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
        return bool(CODE.fullmatch(head) and GUARDED.search(bare))

    def simple(self, words):
        head = next((os.path.basename(w) for w in words if not ASSIGN.fullmatch(w)), "")
        if self.fed and (head in walker.SHELLS or CODE.fullmatch(head)):
            self.unknown = True  # it runs code it reads from a pipe or a here-document
        super().simple(words)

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
                            "credentials of read-only targets")
                return
        elif verb == "config":
            self.switch = self.switch or f"kubectl config {self.shown(sub)}"
            # A rename or redefinition would let another name reach a listed cluster.
            if sub != "use-context" and any(is_dynamic(w) or self.listed(w) for w in words[2:]):
                self.refuse(f"`kubectl config {self.shown(sub)}` would change a read-only "
                            "context")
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

        None for another target. The label is the overlay's pattern or port,
        never text of the command. A target the guard cannot resolve is
        refused while the overlay lists a context.
        """
        def last(names):
            value = next((v for n, v in reversed(flags) if n in names), None)
            return value if value is None or value or is_dynamic(value) else None

        server = last(server_flags)
        if server is not None:
            if is_dynamic(server):
                return self.unresolved(tool, "its API server is computed")
            label = self.url_target(server)
            if label:
                return label
        elif last(cluster_flags) is not None:
            return self.unresolved(tool, "--cluster names no context")
        context = last(context_flags)
        if context is None and context_env and env.get(context_env):
            context = env[context_env]
        why = None
        if context is None:
            context, why = self.current_context(last({"--kubeconfig"}), env)
        if context is None or is_dynamic(context):
            return self.unresolved(tool, why or "its context is computed")
        return self.listed(context)

    def listed(self, context):
        """The overlay pattern CONTEXT matches, None for no match."""
        return next((p for p in self.protected["kube_contexts"]
                     if fnmatch.fnmatchcase(context, p)), None)

    def unresolved(self, tool, why):
        if self.protected["kube_contexts"]:
            self.refuse(f"the guard cannot tell which cluster `{tool}` reaches ({why}); "
                        "name a --context")
        return None

    def current_context(self, flag, env):
        """(context, None) from the kubeconfig kubectl reads, or (None, why)."""
        if flag is not None:
            paths = [flag]
        elif env.get("KUBECONFIG"):
            paths = [p for p in env["KUBECONFIG"].split(os.pathsep) if p]
        else:
            paths = ["~/.kube/config"]
        # The split pieces carry no marker: the whole value is checked.
        if any(is_dynamic(p) for p in paths) or is_dynamic(env.get("KUBECONFIG")):
            return None, "its kubeconfig is computed"
        home = env.get("HOME") or os.path.expanduser("~")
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
            name = context_in(raw.decode("utf-8", "replace"))
            if name:
                return name, None
        return None, "no current-context is set"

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

    # --- HTTP clients ---------------------------------------------------------
    def curl(self, args, env):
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
        flags, words = options(args, walker.WGET_VALUE, set("OoaeUPtTwiB"))
        names = {name for name, _ in flags}
        methods = [v for n, v in flags if n == "--method"]
        if names & WGET_WRITE or any(is_dynamic(m) or m.upper() not in READ_METHODS
                                     for m in methods):
            listed = names & {"-i", "--input-file"}
            self.http_write("wget", words + ([walker.word("-i", True)] if listed else []),
                            self.proxies(env), names & WGET_CONFIG)

    def httpie(self, args, env):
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
                        "guard cannot read")
        for route in routes:
            target = self.route_target(route)
            if target:
                self.refuse(f"`{tool}` would route a write to a read-only target "
                            f"({target})")
        for url in urls:
            if is_dynamic(url):
                self.refuse(f"`{tool}` writes to a URL the shell computes")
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
            return "a route the shell computes"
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

        The label is the overlay's pattern or port, never text of the command.
        HOST is read as a client reads it: percent-decoded, width-folded,
        lower-cased, without brackets or a root dot.
        """
        host = unicodedata.normalize("NFKC", unquote(str(host))).replace("。", ".")
        host = host.lower().strip("[]").rstrip(".")
        for pattern in self.protected["hosts"]:
            if host and fnmatch.fnmatchcase(host, pattern):
                return pattern
        if loopback(host) and self.protected["ports"]:
            if port in self.protected["ports"]:
                return f"local port {port}"
            if port is None:
                return "a local port"
        return None

    # --- database clients -------------------------------------------------------
    def database(self, tool, args, env):
        if not (self.protected["hosts"] or self.protected["ports"]):
            return
        host_flags, port_flags, (host_env, port_env), default, conn_flags, positional = \
            DATABASES[tool]
        mongo = tool.startswith("mongo")
        flags, words = options(args, host_flags | port_flags | conn_flags | DB_VALUE
                               | (MONGO_VALUE if mongo else set()))
        # `hosts` and `weak` hold (host, its own port or None); `ports` the shared ones.
        found = {"hosts": [], "weak": [], "ports": [], "why": None}
        for name, value in flags:
            if name in host_flags:
                self.db_hosts(value, found, replica=mongo)
            elif name in port_flags:
                self.db_ports(value, found)
            elif name in conn_flags:
                self.db_conn(tool, value, found)
            elif name in DB_FILES:
                found["why"] = found["why"] or DB_FILE
        # Every word is judged, as the value of an option this table lacks is a
        # word too and would hide the URI after it; a script file is no target.
        if mongo:
            words = [w for w in words if is_dynamic(w) or not w.endswith((".js", ".mongodb"))]
        for token in words if positional else ():
            self.db_conn(tool, token, found)
        if tool == "psql":
            if env.get("PGSERVICE") or env.get("PGSERVICEFILE"):
                found["why"] = found["why"] or DB_FILE
            if env.get("PGHOSTADDR"):
                self.db_hosts(env["PGHOSTADDR"], found)
        if not found["hosts"] and host_env and env.get(host_env):
            self.db_hosts(env[host_env], found)
        if not found["ports"] and port_env and env.get(port_env):
            self.db_ports(env[port_env], found)
        if found["why"]:
            self.refuse(f"`{tool}` {found['why']}")
            return
        # A host with no port of its own takes the shared ports, else the client's
        # default; with no certain host, the client reaches this machine.
        shared = [int(p) for p in found["ports"] if p.isdigit()] or [default]
        pairs = found["hosts"] + found["weak"] + ([] if found["hosts"] else [("", None)])
        hit = next((t for host, port in pairs for p in ([int(port)] if port else shared)
                    if (t := self.host_target(host, p))), None)
        if hit:
            self.refuse(f"`{tool}` would connect to a read-only target ({hit})")

    # Each reader below tests the marker on the whole word before it splits or
    # parses it: a piece of a computed word carries no marker.
    @staticmethod
    def db_hosts(value, found, replica=False, key="hosts"):
        """Hosts of a list: `a,b`, `a:1,[::1]:2`, or a replica set `rs0/a:1,b:2`.

        Each lands in FOUND[KEY] with its own port, or None for none.
        """
        if is_dynamic(value):
            found["why"] = found["why"] or DB_COMPUTED
            return
        text = str(value).rpartition("/")[2] if replica else str(value)
        for item in (part.strip() for part in text.split(",")):
            match = HOST_PORT.fullmatch(item)
            if item.count(":") > 1 and not item.startswith("["):
                host, port = item, None  # a bare IPv6 address
            elif not match:
                found["why"] = found["why"] or DB_UNREAD
                continue
            else:
                host, port = match.groups()
            if host or port:
                found[key].append((host, port or None))

    @staticmethod
    def db_ports(value, found):
        if is_dynamic(value):
            found["why"] = found["why"] or DB_COMPUTED
        else:
            found["ports"] += [part.strip() for part in str(value).split(",")]

    def db_conn(self, tool, token, found, nested=False):
        """A connection string: a URI, a libpq conninfo, or mongosh's HOST[:PORT][/DB]."""
        if is_dynamic(token):
            found["why"] = found["why"] or DB_COMPUTED
        elif SCHEME.match(token):
            try:
                parts = urlsplit(token)
            except ValueError:
                found["why"] = found["why"] or DB_UNREAD
                return
            self.db_hosts(unquote(parts.netloc.rpartition("@")[2]), found)
            for key, values in parse_qs(parts.query, keep_blank_values=True).items():
                for value in values:
                    self.db_pair(tool, key, value, found, True)
        elif tool == "psql":
            if "=" not in token:
                return  # a database name
            try:
                pairs = conninfo(token)
            except ValueError:
                found["why"] = found["why"] or DB_UNREAD
                return
            for key, value in pairs:
                self.db_pair(tool, key, value, found, nested)
        else:
            host = token.partition("/")[0]
            if re.fullmatch(r"[^:]+:\d+", host):
                self.db_hosts(host, found)
            elif "/" in token or ":" in host or "." in host:  # else a database name
                # It may be the value of an option this table lacks: judged as a
                # host, but it does not stand for the local default target.
                self.db_hosts(host, found, key="weak")

    def db_pair(self, tool, key, value, found, nested):
        key = key.lower()
        if key in DB_HOST_KEYS:
            self.db_hosts(value, found)
        elif key == "port":
            self.db_ports(value, found)
        elif key in ("service", "servicefile"):
            found["why"] = found["why"] or DB_FILE
        elif key == "dbname" and not nested and (SCHEME.match(value) or "=" in value):
            self.db_conn(tool, value, found, True)  # libpq expands it once


def names_target(text, targets):
    """A listed host or port named anywhere in TEXT: the rule for unread parts."""
    for token in re.findall(r"[\w.-]+", text.lower()):
        token = token.rstrip(".")
        if token.isdigit() and int(token) in targets["ports"]:
            return token
        if any(fnmatch.fnmatchcase(token, p) for p in targets["hosts"]):
            return token
    return None


def walk(command, cwd, targets):
    # The command rides along for `shown`; nested walkers share the dict.
    shell = Walk(cwd, os.environ, dict(targets, command=command))
    try:
        return shell.run(command)
    except (RecursionError, walker.Unknown):
        shell.unknown = True
    except Exception as error:  # a shape the walker trips on: fail closed
        shell.refuse(f"the guard failed to read this command ({type(error).__name__})")
    return shell


def main():
    try:
        payload = json.load(sys.stdin)
        args = payload.get("tool_input") or {}
        command = args.get("command")
    except (ValueError, AttributeError):
        sys.exit(0)
    if payload.get("tool_name") != "Bash" or not isinstance(command, str) \
            or not GUARDED.search(command):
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
                         "it, so the guard cannot tell the cluster; run them apart")
    if shell.refused:
        deny(f"Blocked: {shell.refused}. Targets in {where} are read-only for agents; "
             "hand a change there to the operator.")
    if shell.unknown:
        if targets["kube_contexts"] and KUBE.search(command):
            deny("Blocked: the guard cannot read this command fully, and it runs kubectl "
                 f"or helm while {where} lists read-only contexts. Write it as one plain "
                 "kubectl or helm command.")
        named = names_target(command, targets) if CLIENT.search(command) else None
        if named:
            deny(f"Blocked: the guard cannot read this command fully, and it names the "
                 f"read-only target `{named}` beside an HTTP or database client. Write it "
                 "as one plain command.")
    sys.exit(0)


if __name__ == "__main__":
    main()
