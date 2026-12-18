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
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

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
HELM_READS = {"list", "ls", "status", "get", "history", "hist"}
HELM_VALUE = {
    "-n", "--namespace", "--kube-context", "--kubeconfig", "--kube-apiserver", "--kube-token",
    "--kube-as-user", "--kube-as-group", "--kube-ca-file", "--kube-tls-server-name",
    "--registry-config", "--repository-cache", "--repository-config", "--burst-limit",
    "--qps", "-o", "--output", "--revision", "--max", "-f", "--filter", "--values", "--set",
    "--set-string", "--set-file", "--set-json", "--version", "--timeout", "--description",
    "--repo", "--username", "--password", "--ca-file", "--cert-file", "--key-file", "-l",
    "--selector", "--time-format", "--offset"}
READ_METHODS = {"GET", "HEAD"}
CURL_CONFIG = {"-K", "--config"}  # a file that may set a method or a body
CURL_VALUE = walker.CURL_DATA | CURL_CONFIG | {
    "-X", "--request", "-H", "--header", "-o", "--output", "-u", "--user", "--url", "-x",
    "--proxy", "-A", "--user-agent", "-e", "--referer", "-b", "--cookie", "-c",
    "--cookie-jar", "-m", "--max-time", "--connect-timeout", "-w", "--write-out", "-r",
    "--range", "-E", "--cert", "--cacert", "--key", "--resolve", "--connect-to", "--retry"}
WGET_WRITE = walker.WGET_DATA | {"-e", "--execute"}  # `-e method=POST`
DEFAULT_PORTS = {"http": 80, "https": 443}
# Database clients: host flags, port flags, host and port variables, default port.
DATABASES = {
    "psql": ({"-h", "--host"}, {"-p", "--port"}, ("PGHOST", "PGPORT"), 5432),
    "mysql": ({"-h", "--host"}, {"-P", "--port"}, ("MYSQL_HOST", "MYSQL_TCP_PORT"), 3306),
    "mongosh": ({"--host"}, {"--port"}, (None, None), 27017),
    "mongo": ({"--host"}, {"--port"}, (None, None), 27017),
    "redis-cli": ({"-h"}, {"-p"}, (None, None), 6379),
}
DB_VALUE = {"-U", "--username", "-d", "--dbname", "-c", "--command", "-f", "--file",
            "-u", "--user", "-e", "--execute", "-a", "--uri", "-D", "--database", "-n"}
CONNINFO = re.compile(r"\b(host|port)\s*=\s*([^\s'\"]+)")
HOST_PORT = re.compile(r"([\w.-]+):(\d+)(?:/.*)?", re.DOTALL)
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
    return host in ("", "localhost", "::1", "0.0.0.0") or host.startswith("127.") \
        or host.endswith(".localhost")


class Walk(walker.Shell):
    """aaif_guard's walker, reading the programs that reach a target.

    `protected` holds the overlay's lists; a refusal lands in `refused`.
    """

    def handlers(self):
        found = {"kubectl": self.kubectl, "helm": self.helm, "curl": self.curl,
                 "wget": self.wget, "http": self.httpie, "https": self.httpie,
                 "xh": self.httpie, "xhs": self.httpie}
        for name in DATABASES:
            found[name] = lambda args, env, name=name: self.database(name, args, env)
        return found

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
        target = self.kube_target("kubectl", flags, env, {"--context"}, {"-s", "--server"},
                                  None, {"--cluster"})
        if target is None:
            return
        verb, sub = words[0], (words[1] if len(words) > 1 else "")
        if is_dynamic(verb) or is_dynamic(sub) or not (
                verb in KUBE_READS or sub in KUBE_SUB_READS.get(verb, ())):
            self.refuse(f"`kubectl {verb}` would change the read-only target `{target}`")
        elif verb in ("get", "describe") and self.secret(flags, words[1:]):
            self.refuse(f"`kubectl {verb}` may read a secret on the read-only target "
                        f"`{target}`")

    def helm(self, args, env):
        flags, words = options(args, HELM_VALUE)
        if not words:
            return
        target = self.kube_target("helm", flags, env, {"--kube-context"},
                                  {"--kube-apiserver"}, "HELM_KUBECONTEXT", set())
        if target is not None and (is_dynamic(words[0]) or words[0] not in HELM_READS):
            self.refuse(f"`helm {words[0]}` would change the read-only target `{target}`")

    def kube_target(self, tool, flags, env, context_flags, server_flags, context_env,
                    cluster_flags):
        """The read-only target a kubectl or helm run reaches, None for another.

        A target it cannot resolve is refused while the overlay lists a context.
        """
        def last(names):
            value = next((v for n, v in reversed(flags) if n in names), None)
            return value if value is None or value or is_dynamic(value) else None

        server = last(server_flags)
        if server is not None:
            if is_dynamic(server):
                return self.unresolved(tool, "its API server is computed")
            if self.url_target(server):
                return server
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
        hit = any(fnmatch.fnmatchcase(context, p) for p in self.protected["kube_contexts"])
        return context if hit else None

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
        if any(is_dynamic(p) for p in paths) or is_dynamic(env.get("KUBECONFIG")):
            return None, "its kubeconfig is computed"
        home = env.get("HOME") or os.path.expanduser("~")
        for path in paths:
            if path == "~" or path.startswith("~/"):
                path = os.path.join(home, path[2:])
            if not os.path.isabs(path):
                if self.cwd_dynamic:
                    return None, f"{path} is relative to an unknown directory"
                path = os.path.join(self.cwd, path)
            try:
                with open(path, "rb") as handle:
                    raw = handle.read(KUBECONFIG_CAP + 1)
            except OSError as error:
                return None, f"cannot read {path}: {error.strerror or error}"
            if len(raw) > KUBECONFIG_CAP:
                return None, f"{path} is over {KUBECONFIG_CAP} bytes"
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
            self.http_write("curl", words + [v for n, v in flags if n == "--url"])

    def wget(self, args, env):
        flags, words = options(args, walker.WGET_VALUE, set("OoaeUPtTwiB"))
        names = {name for name, _ in flags}
        methods = [v for n, v in flags if n == "--method"]
        if names & WGET_WRITE or any(is_dynamic(m) or m.upper() not in READ_METHODS
                                     for m in methods):
            listed = names & {"-i", "--input-file"}
            self.http_write("wget", words + ([walker.word("-i", True)] if listed else []))

    def httpie(self, args, env):
        flags, words = options(args, walker.HTTPIE_VALUE, set("aAosp"))
        if not words:
            return
        named = None
        if len(words) > 1 and re.fullmatch(r"[A-Za-z]+", words[0]):
            named, words = words[0].upper(), words[1:]
        body = self.fed or any(name == "--raw" for name, _ in flags) or any(
            is_dynamic(item) or not (m := walker.HTTPIE_ITEM.match(item))
            or m.group(1) not in ("==", ":") for item in words[1:])
        if body or (named or "GET") not in READ_METHODS:
            self.http_write("http", words[:1])

    def http_write(self, tool, urls):
        for url in urls:
            if is_dynamic(url):
                if self.protected["hosts"] or self.protected["ports"]:
                    self.refuse(f"`{tool}` writes to a URL the shell computes")
                continue
            target = self.url_target(url)
            if target:
                self.refuse(f"`{tool}` would write to the read-only target `{target}`; "
                            "send only GET or HEAD, with no body")

    def url_target(self, text):
        """The read-only target URL TEXT names, None for another."""
        try:
            parts = urlsplit(text if "://" in text else "http://" + text)
            port = parts.port
        except ValueError:
            return text  # unreadable: fail closed
        if port is None:
            port = DEFAULT_PORTS.get(parts.scheme.lower())
        return self.host_target(parts.hostname or "", port)

    def host_target(self, host, port):
        host = str(host).lower().rstrip(".")
        if host and any(fnmatch.fnmatchcase(host, p) for p in self.protected["hosts"]):
            return host
        if port in self.protected["ports"] and loopback(host):
            return f"{host or 'localhost'}:{port}"
        return None

    # --- database clients -------------------------------------------------------
    def database(self, tool, args, env):
        host_flags, port_flags, (host_env, port_env), default = DATABASES[tool]
        flags, words = options(args, host_flags | port_flags | DB_VALUE)
        hosts = [v for n, v in flags if n in host_flags]
        ports = [v for n, v in flags if n in port_flags]
        for token in words + [v for n, v in flags if n in ("-d", "--dbname", "-u", "--uri")]:
            if "://" in token:
                try:
                    parts = urlsplit(token)
                    hosts.append(parts.hostname or "")
                    ports.append(str(parts.port or ""))
                except ValueError:
                    self.refuse(f"`{tool}` names a URI the guard cannot read")
            elif HOST_PORT.fullmatch(token):
                host, port = HOST_PORT.fullmatch(token).groups()
                hosts.append(host)
                ports.append(port)
            for key, value in CONNINFO.findall(token):
                (hosts if key == "host" else ports).append(value)
        if not hosts and host_env and env.get(host_env):
            hosts.append(env[host_env])
        if not ports and port_env and env.get(port_env):
            ports.append(env[port_env])
        if any(is_dynamic(v) for v in hosts + ports):
            self.refuse(f"`{tool}` reaches a host or port the shell computes")
            return
        numbers = [int(p) for p in ports if p.isdigit()] or [default]
        hit = next((t for h in (hosts or [""]) for p in numbers
                    if (t := self.host_target(h, p))), None)
        if hit:
            self.refuse(f"`{tool}` would connect to the read-only target `{hit}`")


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
    shell = Walk(cwd, os.environ, targets)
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
