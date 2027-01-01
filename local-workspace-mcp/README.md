# local-workspace-mcp

Health probe and weekly update for the host `google_workspace_mcp` server. The server is not in
this repo: it runs from `~/repos/ai/google_workspace_mcp` under the
`$SYSTEM_TOOLS_LABEL_PREFIX.google-workspace-mcp` LaunchAgent on
`127.0.0.1:8083` (prefix default `local.system-tools`; `WORKSPACE_MCP_LABEL`
overrides the whole label). This folder
watches it and keeps it on the newest upstream release.

## Why

The server can stop answering (`curl` 000; its `service.err.log` holds
`RuntimeError: No response returned.` from the session middleware) while its
process stays alive. `KeepAlive` restarts only a process that exits, so
nothing restarts it, and every client loses Gmail and Drive until a hand
`launchctl kickstart -k`. The server needs
about 90s to answer after a restart.

## Usage

```sh
./workspace-mcp.sh status   # 0 healthy, 3 nothing to check, 1 up and broken
./workspace-mcp.sh watch    # status; on 1, restart once and notify if still down
./workspace-mcp.sh update   # merge the newest upstream release, verify, roll back on failure
./workspace-mcp.sh test -v  # unittest suite against stub launchctl, curl, notify
```

`status` POSTs one MCP `initialize` and wants HTTP 200 with an
`mcp-session-id` header. It then sends `notifications/initialized` on that
session, as every MCP client must, and closes the session with `DELETE`, so
repeated probes leave no sessions behind. All three calls share one 10s
deadline (`WORKSPACE_MCP_TIMEOUT`). The close is never skipped: past the
deadline it still gets 3s (`WORKSPACE_MCP_CLOSE_TIMEOUT`), because a slow
server is exactly the one a skipped close leaks into, one session per probe.
The probe ends within 13s, inside `local-health-check`'s 30s bound. A close
that fails (a curl error, or HTTP other than 2xx or 405) is broken, since each
probe would leave a session behind. `watch` reports a failed close but never
restarts for it: the server is alive. It answers 3 when the LaunchAgent is not loaded, so a
machine without the server stays silent, and so
does the window where `local-maintenance` boots the agent out for a uv prune.
`local-health-check` sweeps it. `status` never restarts anything.

`watch` is what the `workspace-mcp-watch` cron job runs every 10 minutes. On a
1 it keeps probing for up to 90s first: a server launchd is still starting
needs about that long, and a restart then would reset its startup and drop
every live session. An answer in that window ends the run with no restart.
When the whole window fails but the agent's process is younger than 300s
(`WORKSPACE_MCP_STARTUP`), the run exits 1 without a restart: it is still
starting, and under heavy load that took minutes on 2026-09-28. A later run
restarts it if it stays down. Only an older agent gets `launchctl kickstart -k` once and
poll `status` for up to 150s. When the agent is booted out during either
wait, the run ends with exit 0 and neither restarts nor notifies. When
the server still does not answer, the first run of the outage notifies through
`local-notify` with `-c local,ntfy -p high`, and the job exits 1. Email is not
among the channels: `notify.sh` sends mail through this same server. The
notifier runs under a 30s bound (`WORKSPACE_MCP_NOTIFY_TIMEOUT`, `st_bounded` in
`lib/bounded.sh`), so no stalled channel holds the job. A stalled notifier and
its children are killed, and the next run tries again. Later runs
of the same outage restart again without a second notice; the cron wrapper
still reports each exit 1. A healthy probe clears the marker, so the next
outage notifies again. The marker lives in `~/.local/state/workspace-mcp/`.

## Update

The weekly `machine-setup.sh upgrade-report` runs `update` (sd:16253):

1. Fetch the tags of `origin` and pick the newest `vX.Y.Z` tag. Prereleases do
   not count, and neither does `main`, which is untested between releases.
2. Merge it into the checkout's current branch as one commit. On a conflict it
   names the files and changes nothing; resolve that merge by hand, and the
   next run syncs, restarts and checks it. `update` by hand does so at once.
3. Run `uv sync --frozen`, restart the agent through the checkout's
   `scripts/launchd/restart.sh`, and wait for `status` 0,
   for at most 150 s on the clock, probes included.
4. When a part of step 3 fails, go back to the commit before, sync, restart,
   and exit 1 naming the reason. The next week tries again.

It refuses a dirty checkout, a detached HEAD and a release that would replace an
ignored local file, skips a machine whose agent is
not loaded, never pushes, and never changes upstream code. `restart.sh` gives
the server 30 s to listen, so a very slow start counts as a failed release. The
report leaves out `restart.sh`'s output, which quotes the server's log; read
`logs/service.err.log` in the checkout.

The ref `refs/workspace-mcp/pending` in the checkout names a merge no run has
proven yet. An interrupted run leaves it, and the next run first proves that
merge or rolls it back. A commit made on top since is never rolled back.
`refs/workspace-mcp/served` names the commit last proven to serve; each sync
drops it first, so a commit that failed to deploy leaves none proven. When the
branch is elsewhere, after a merge or commit by hand or on a machine's first
run, the run syncs, restarts and checks that commit before it looks for a
release.

`help` lists the environment overrides (URL, label, timeout, close timeout,
startup age, wait, poll, state directory, notifier).

## Install

Install the cron job on the machine that runs the server: the hub, and the
work satellite, whose profile names the agent and this job (sd:11919).

A second machine runs its own server: the same checkout and agent, its
OAuth client (the client id and secret in the server's `service.env`)
copied by hand from the hub once, and each Google account logged in on
that machine. Copy no `credentials/<address>.json` between machines
(sd:11933).

```sh
../local-cron-jobs/cron-jobs.sh install workspace-mcp-watch
```
