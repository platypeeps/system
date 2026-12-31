# local-cswap — one Claude account on every machine

Remote Control sees only the sessions of the active Claude account.
When machines rotate their accounts on their own, they drift apart, and the hub stops seeing the satellites.
`cswap.sh sync` keeps every machine on the account the hub picks (sd:7323).

## How it works

A local-cron-jobs job (`local-cron-jobs/examples/cswap-sync.job`) runs `cswap.sh sync` every 5 minutes on every machine (sd:13542).
Every minute filed about 4,200 run reports a day (sd:13658); an installed copy keeps its schedule until `cron-jobs.sh install cswap-sync` reinstalls it from an updated job file.
The machine's role decides what sync does:

- **The hub** is the machine whose `sd-db fence` reads `holder` (exit 0).
  It runs one `cswap auto --once --strategy best` tick, which stays on an account until it nears a limit and then takes the one with the most room (sd:16609).
  Then it publishes the active account's `organizationUuid` as the workflow database setting `sys.cswap_account`.
  It writes the row only when the value changes.
- **Every other machine** reads `sys.cswap_account`, finds its own account with that `organizationUuid` in `cswap list --json`, and runs `cswap switch <n>` only when that account is not active.
  Account numbers differ between machines; the id does not.

A promoted satellite reads `holder`, so it leads by itself after a failover.
A fence that fails or prints anything else follows: an unknown answer must not make a second leader.

Sync switches nothing and exits 1 when the hub cannot be read, the row is unset or is no UUID, or no single account here has that id.
It then prints `SD_REPORT_ATTENTION: data safe, one step failed: cswap sync <step>`, so Today lists the failure and nothing pushes to the phone.
A hub that refuses this machine's `sd_db` build is not yet such a failure: the hub moved its pins, and `repo-sync.sh follow` catches up within its 5-minute job and 600 s bound.
Sync then prints a `skipped:` line, switches nothing and exits 0; it counts these runs in `build-refusals` and fails from the 6th in a row, 30 minutes (system sd:7407).
A hub this machine cannot reach (`HubUnreachable`, or Tailscale cannot name this node) counts the same way: a tailnet drop of a minute or two opened a report on each satellite (sd:7650).
So do a read its 60 s bound ends and a hub whose `tailscale whois` fails: a busy hub answered the next minute, after 145 reports in 30 days (sd:11359).
It reads the row with the pack's `SD_FOLLOWED` marker set, so `sd` starts no follow of its own that the 60 s bound would cut part way.
Each `cswap`, `sd` and `sd-db` call runs under `lib/bounded.sh`.
The files a sync writes (`build-refusals`, `rc-*`) sit in `~/.local/state/system/cswap/`. A sync moves what an older checkout left in `state/` there, and skips its run while a sync of that older code holds the lock.

Claude Code stops an open session after a switch to ask which account to use; machine-setup's `tooling` stage turns that off with `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` in `~/.claude/settings.json` (sd:14315).
The session then goes on under the new account, which receives its earlier messages. The stage leaves a value already set there as it is.

A switch drops each session's Remote Control link, and `/rc` in a dropped session reconnects it under the new account (sd:9427).
So a sync that switches the account, on the hub or a satellite, writes `rc-pending` before any later step can fail. The mark names the account it was written for. Before a switch, and in a sync without one, a missing mark or one naming no account gains the active account and owes nothing. If a mark cannot be written, the sync sends no `/rc` and exits 1; the next sync finds a mark naming another account than the active one and owes `/rc` again. Only a state folder that stays unwritable from before that first mark through the switch loses the `/rc`; every such sync exits 1.
Once `herdr agent list` answers with a list it can parse, each claude pane it names is owed in `rc-owed`, keyed by herdr session and pane.
A sync reads and writes only its own herdr session's rows (`HERDR_SESSION`, default `sd`), so a pane owed in another session waits for a sync there.
Each herdr session lists its panes once per switch, within a day of it: `rc-listed` names the switch and each session that listed for it, written only under the reconnect lock. A pane keeps its `rc-owed` row for the switch, marked `sent` before the enter and `done` once it went; only the pass that typed a `/rc` sends its enter, and a typing starts only with budget left for that enter's gap. A `/rc` a stopped pass left in a box waits for the operator: no later pass can tell it from one the operator typed; a listing retried for a pane with no session id owes only panes with no row, so a sent pane gets no second `/rc`, and a failed write loses one `/rc` at worst. No sync deletes `rc-pending`; only a switch gives it a new epoch.
One reconnect pass runs at a time on the machine (a lock on `rc-lock`): a sync that finds it held skips the pass, and its owed panes wait for the next sync. A switch and its mark take the same lock: a sync that finds it held does not switch this run, so no pass sends an older mark's `/rc` under the new account; a sync that cannot open the lock switches nothing, writes no mark and exits 1; a `cswap switch` by hand takes no lock.
Every sync then types and enters `/rc` (two `herdr agent send-keys` calls) in each owed pane that is idle or done, whose latest Remote Control banner, as Claude prints it at line start, is `⏺ Remote Control disconnected — `, not `  /remote-control is active · `, and whose input box (the rules around the last `❯` line) holds no typed text and is the last thing on screen, with no dialog below it; dim text there is a prompt suggestion.
Empty means the line is exactly `❯` and its no-break space, plus at most dim text: blanks of any kind, or a control sequence other than colour, read as typed text.
Only a drop banner and box rules in Claude's own colour count: text typed into a draft is plain, so a draft that types a banner or a box is never read as an empty box.
A pane herdr names no session id for gets no keys: at the listing it is not owed yet, and the next sync lists again; an owed pane keeps its row until herdr names its session again. Any other pane gets no keys, as a key can answer a permission dialog or join a half-typed prompt; it stays owed, and the next sync tries again.
An active banner stays owed too: it may be the old account's, printed before the drop.
Right before the keys, a fresh screen read, `herdr agent get` and a last screen read check the pane again: a session that takes the pane during the first read gets no keys, and a draft typed during the get moves the screen, which must read the same twice; from the first read to the end of the send must take at most 5000 ms (`CSWAP_RC_GAP_MS`), or the pane stays owed, as a draft typed during a slow check or a slow delivery would take the `/rc`; the send is bounded by the time left, to the millisecond (herdr takes `--timeout` only with `--wait`), and a send that failed or ran late counts as sent, as it may have landed, so it is not sent twice.
The keys go in two calls, each written at once: `/ r c`, then a screen read that must show exactly `/rc` in the input box, then `enter` (operator ruling on sd:9427): `herdr agent prompt` queued its Enter 300 ms later with no deadline, so a stopped client still delivered it. A box that shows anything else, a draft typed meanwhile or a dialog below, gets no Enter; the `/rc` may sit there, so the pane is not sent again. After the read, `herdr agent get` must still name the owed session, idle or done, a last screen read must match the typed one, `herdr agent get` must name the session again after it, and the switch must still be current, or the Enter does not go: a pane that restarted or turned busy, or a draft typed during the get, would take it. The read, those checks and the Enter fit a gap of their own, from the read on. Only that gap bounds them, not the pass budget: a typing starts only with a gap of budget left, and a budget cut after it would strand the `/rc` in the box.
Known limit: a keystroke or restart between the last herdr lookup and a send can still take the keys; herdr has no check-and-send, so no lookup closes it (operator ruling on sd:9427).
The account sync runs first, then one reconnect pass of at most 60 seconds (`CSWAP_RC_BUDGET`): each herdr call is bounded by what is left of it, and a pane it does not reach stays owed.
A pane leaves the list once sent, gone, running another session, or once its switch is no longer the current one: a newer switch, or a day after it, as an idle Claude prints its drop banner late. Only rows of the current switch take a `/rc`, checked again right before the keys, so a newer switch's listing never sends a pane a second one.
A sync that switches nothing writes no list, so a connected session is never toggled off.
Cron's PATH may lack herdr, so sync also looks in `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin` (`CSWAP_HERDR_DIRS`).
No herdr, or no herdr server answering, prints one `reconnect: skipped:` line and leaves the exit code alone.
Each herdr call runs under `st_step`.
Each herdr call targets the session `local-herdr` starts: `sd`, or `HERDR_SESSION` when set; an inherited `HERDR_SOCKET_PATH` is dropped.

`sys.cswap_account` is declared in the repository's `sd-plugin.json`, so `sd config get|set` reads and writes it as a database row, over the tailnet on a satellite.
The `sys` plugin must be registered on every machine: machine-setup's `repos` stage registers it, and `sd plugin list` names it.

## Usage

```bash
./cswap.sh sync     # what the job runs; safe to run by hand
./cswap.sh status   # same account as the hub?
./cswap.sh keys     # in a terminal: one headless claude key per account
sd config get sys.cswap_account   # the account the hub published
```

`status` exits `0` on the hub's account, `1` on another account or with the hub unreadable, and `3` with nothing to check (no `cswap`, or nothing published yet).
It also prints a `WARN` line for each account with no headless key.

## Headless keys

Headless claude runs (builders, reviews, cron jobs) take their key from `~/.config/shell/env.sh`, which reads the Keychain item of the account cswap made active (service `claude-code-oauth-token-<email>`, account `<organizationUuid>`, so two accounts with one email keep two items), or the plain `claude-code-oauth-token` item when that account has none.
machine-setup's `tooling` stage writes that block into env.sh.
`keys` stores the items: for each account it reads a `claude setup-token` key hidden from the terminal, keeps the first copy of a repeated paste, and stores it only when one API call works and its `anthropic-organization-id` header is that account's `organizationUuid` (a 429 that names it counts: the key works on an account at its usage limit), so a key pasted at the wrong prompt overwrites no other account's item. A setup token names its organization but not its user, so accounts that share an organization get no key from `keys`.
No key reaches an argument list, a file or the output.
That call asks `claude-haiku-4-5` for one token; set `CSWAP_PROBE_MODEL` to another model name when that model retires.

## Changing flags

`cswap-auto.conf` holds the path to `cswap` and the flags for the hub's `cswap auto` tick, such as `--threshold 85`.
Sync adds `--strategy best` after them.
The `:=` form means precedence is **environment > `cswap-auto.conf` > built-in default**.
