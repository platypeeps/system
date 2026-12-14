#!/usr/bin/env python3
"""Write the --mcp-config file for a prompt job's JOB_MCP_SERVERS (sd:14045).

usage: mcp_servers.py JOB CLAUDE_JSON OUT SERVERS RULES

An allowlisted job (one with JOB_ALLOWED_TOOLS, RULES here) may load the
MCP servers SERVERS names, each with an `mcp__<server>` or
`mcp__<server>__<tool>` rule. Each server's definition comes from
CLAUDE_JSON's top-level mcpServers. OUT gets exactly those servers, mode
0600, through a temp file and a rename. Any other name refuses the run
with one line naming the job and the server, and OUT is left alone.
"""

import json
import os
import re
import sys

NAME = re.compile(r"[A-Za-z0-9_-]+\Z")


def allowed(server, rules):
    """An exact rule for the server: `mcp__a` never admits `alpha`."""
    return any(rule == f"mcp__{server}" or rule.startswith(f"mcp__{server}__") for rule in rules)


def definitions(path):
    try:
        with open(path, encoding="utf-8") as handle:
            found = json.load(handle).get("mcpServers", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return found if isinstance(found, dict) else {}


def choose(servers, rules, defined):
    """({server: definition}, None), or (None, (server, why))."""
    chosen = {}
    for server in servers:
        if not NAME.match(server):
            return None, (server, "is not a server name")
        if not rules:
            return None, (server, "is named, but the job sets no JOB_ALLOWED_TOOLS")
        if not allowed(server, rules):
            return None, (server, "has no mcp__<server> rule in JOB_ALLOWED_TOOLS")
        if not isinstance(defined.get(server), dict):
            return None, (server, "has no definition in ~/.claude.json mcpServers")
        chosen[server] = defined[server]
    return chosen, None


def write(path, config):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    # A tmp left by a failed run keeps its mode under O_CREAT; set it before any secret goes in.
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(config, handle)
    os.replace(tmp, path)


def main(argv):
    if len(argv) != 5:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    job, claude_json, out, servers, rules = argv
    # Rules split as cron-jobs.sh splits them for --tools; an mcp rule
    # holds no space.
    chosen, refused = choose(servers.split(), rules.replace(",", " ").split(), definitions(claude_json))
    if refused:
        server, why = refused
        named = json.dumps(server, ensure_ascii=False)
        print(f"ERROR: job {job}: JOB_MCP_SERVERS server {named} {why}", file=sys.stderr)
        return 1
    try:
        write(out, {"mcpServers": chosen})
    except OSError as error:
        # One line, as a refusal: the run stops before claude starts.
        named = " ".join(json.dumps(server, ensure_ascii=False) for server in chosen)
        print(f"ERROR: job {job}: JOB_MCP_SERVERS server {named}: cannot write {out}: {error.strerror}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
