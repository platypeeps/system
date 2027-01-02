# local-repo-sync

Clone-or-pull the whole repo fleet in one sweep. Symlinked as `repo-sync` in `~/bin/common` (replaced the old `resync` script there).

## Usage

```sh
./repo-sync.sh list       # resolved profile, root, list source and repo list
./repo-sync.sh sync       # clone what is missing, fast-forward what is not
./repo-sync.sh check      # read-only: what is missing or on another origin
./repo-sync.sh reconcile  # join unlisted checkouts to the database; report the rest
./repo-sync.sh hygiene    # report stale worktrees, dead locks, landed branches
./repo-sync.sh hygiene --apply  # act on the safe classes, list the rest
./repo-sync.sh nightly    # reconcile + sync + hygiene --apply, reporting (cron)
./repo-sync.sh refresh    # move every pinned checkout to origin's default branch
./repo-sync.sh follow     # satellite: move system and pack to the hub's pins
./repo-sync.sh test       # regression suite (tests/), run by make check
repo-sync                 # symlink in ~/bin/common, works from anywhere
```

`sync` exits 1 if any repo failed, but only *after* trying all the others, and
prints the failures as a summary at the end.

The list is the workflow database's: the `repo` rows whose `clone_profiles`
hold this machine's profile (sd:3983). Each run reads it once, with
`sd db repo list --clones <profile>` from the pack at `SD_PACK_ROOT`, and every
step of the run uses that copy. Every `sd-db` call gets `SD_REPO_ROOT` set to the
root the run resolved, since the pack writes each line relative to it. Each
answer also goes to a snapshot, `~/.local/state/system/repo-sync/clones.<profile>`,
whose first line names the root; a run under another root does not read it.
A failed read is unknown,
never an empty list: when the database does not answer (no hub, a hub that
refuses this build until `follow`, an empty answer, or a line that is not
`<subdir> <owner/repo>`), the run reads the snapshot, else the conf files
below, else refuses and names both remedies. Each fallback prints a line on
stderr, and `nightly` reports it.

`reconcile` compares that list with the checkouts on disk, and writes one
thing: a GitHub checkout with no row joins the database (`sd db repo add`,
then `sd db repo clones PATH +<profile>`), so a repo cloned by hand still
joins the list. It writes only when the database gave the list. It reports
the rest: a checkout whose row does not list the profile (the operator may
have cleared it), and a listed checkout that is gone. No run removes a
profile, so no outage or empty disk can look like a deletion. **Deleting a
checkout no longer stops its sync**: the next `sync` clones it again. To stop
cloning a repo on a profile, run `sd db repo clones PATH -<profile>`. A
profile names a kind of machine, so clearing it stops the repo on every
machine of that profile. Checkouts without a GitHub origin are listed as
unmanaged and left alone. Matching is by directory name, so a repo renamed
upstream keeps its existing entry.

A list line clones to `$ROOT/<subdir>/<repo>`, so it can only describe a
checkout whose directory is named after its repo. A checkout in a
differently named directory is reported as `MISMATCH` and left alone rather
than added — adding it looped, because the entry reconcile wrote could never
match the checkout that prompted it, and the clone `sync` then made from that
entry kept the removal probe passing. Rename the directory or the repo to
bring it under management.

A linked worktree placed under the root is not a checkout. `reconcile` lists
it as `WORKTREE <dir> (of <parent>)` and leaves it alone; `hygiene`
reaches it through its parent's worktree registrations.

## Pinned checkouts

A checkout on a detached HEAD is pinned (sd:3097). The hub runs system and
the command pack from pinned checkouts, so they change only when the
operator refreshes them, not under work in other repositories.

```sh
git -C ~/repos/system switch --detach        # pin at the current commit
./repo-sync.sh refresh                       # move every pinned conf checkout
./repo-sync.sh refresh ~/repos/system        # move one checkout
git -C ~/repos/system switch main            # unpin; sync pulls it again
```

`sync` and `nightly` fetch a pinned checkout and never pull it. They list it
as `pinned at <sha>`, with `, N behind origin/<default>` when origin moved
on. A pinned checkout is not a failure, and nightly mails nothing about it.

`refresh` moves each pinned checkout to `origin/<default>`, still detached,
and prints the old and new sha. It refuses a checkout with uncommitted
changes or a submodule, never overwrites an ignored file that origin now
tracks (the switch fails and nothing moves), and leaves a checkout on a
branch alone. In the command pack (it has
`bin/sd_install.py`) it then runs `make setup`. It moves the system
checkout first, whatever the conf or argument order (sd:3218); it knows
that checkout by `local-repo-sync/repo-sync.sh`. It exits 1 when any
checkout failed. When a `make setup` fails, it also runs `brew doctor`
and names any unlinked brew python with its `brew link` fix (sd:4864); it
relinks nothing itself, `local-brew-doctor` does.

After each move, and in `follow` for a checkout already at the hub's pin,
`refresh` and `follow` make every tracked file in the checkout read-only (`pin_lock.py`, sd:13541), so an edit by any agent, not
only Claude Code, fails at the OS. Folders stay writable: tools write
git-ignored files beside tracked ones, and git replaces a read-only file
on the next move. A symlink is never followed. A lock that fails leaves the
move standing and the run exits 1; `follow` moves nothing back for it. The
next move locks again, or run `python3 pin_lock.py <checkout>`. A new
untracked file still lands; `checkout_guard.py` refuses that for Claude.

Every check and fetch runs first, while the services still serve: a
refused checkout, a failed fetch or a kill in that phase moves nothing and
stops nothing (sd:3535). When it then moves system or the pack, refresh
stops `sd-serve` and the dashboard (`<prefix>.sd-serve` and `<prefix>.sd-dashboard`, the prefix from
`SYSTEM_TOOLS_LABEL_PREFIX`) with `launchctl bootout` (sd:3279). Each imports
`sd_db` lazily from those checkouts, so a running one would load new modules
into an old process. After each bootout it waits up to 10 s until
`launchctl print` says the service is gone; `bootout` can return first.
A bootout that fails or does not unload, or a `print` that fails other
than with 113 ("could not find service"), moves nothing, starts the ones
it stopped and exits 1. After the moves, failed or not, it bootstraps each
stopped one again, `sd-serve` first, but only when the database's
`user_version` equals the pack's `lib/sd_db` `SCHEMA_VERSION`. A listed
one still loaded is the old process, so it is booted out first. Its line
leaves the list only once `launchctl print` shows the new load. Otherwise
they stay stopped and refresh exits 1, so no `hub-pin` goes out: migrate,
then refresh again. A database above the library needs a newer pack on
origin, or an older backup restored by a pack at that backup's schema,
since no migrate goes down. `~/.local/state/repo-sync/refresh-stopped` lists each
one stopped and not started yet, so a refresh after a kill or a failed
start starts them. This is steps 1 and 5 of D2 in the pack's design for
moving `sd_db` into the pack (sd:2997).

Refresh also migrates the database (D2, sd:3345). It reads the database's
`user_version` (`REPO_SYNC_SD_DB`) and the `SCHEMA_VERSION` of the `lib/sd_db`
the pack moves to at every refresh, never the checkout movement. When the
database is below, and before anything moves, it runs the pack's
`bin/sd db backup --no-row-prune` into a fresh folder under
`~/.local/state/repo-sync/refresh-backups/`, where a finished refresh keeps
the newest three folders and removes the rest (sd:4022). Then it writes the
rollback point,
`~/.local/state/repo-sync/refresh-intent`: the system and pack shas, the
version and the backup. A failed backup or record write moves nothing and
starts the services again. A database above that `SCHEMA_VERSION`, such as one
restored from a newer backup, is refused before the backup: nothing moves, and
refresh names the pack or backup that would match it (sd:3535).

After the moves, with the database still at the record's version, the moved
pack takes a second backup into the same folder, and the record names it
(sd:3507). The services are stopped and the lanes drained, but cron reports
and `sd` calls still write with the old library until the pack moves; the new
one refuses to write an older schema, so this backup holds those writes. Above
the record's version, a migrate a kill cut short, the record keeps its own
backup and the second one only serves the migrate. A failed second backup or
record write runs no migrate and recovers as below.
Then it runs `bin/sd db migrate` with `SD_DB_BACKUP_ROOT` set to the backups'
folder, the root where the pack's migrate looks for a verified snapshot. Each migration commits on its own,
so a failure can leave earlier ones applied. Then refresh moves the pack back
to the record's sha. When the database reads above the record's version, it
restores the backup with that pack's `bin/sd db restore`: the target's library
would migrate the restored copy through the migration that just failed. Then it
moves system back and runs `make setup`, deletes the record, starts the
services and exits 1 with no `hub-pin`. A restore leaves its record
unresolved, and the runner dispatches nothing until `sd restore resume`.

A rerun reuses a record left and changes only its backup line, so recovery
lands at the first run's pair and version. It reads the record, the version and the
checkouts, and migrates forward or recovers again. An unreadable record, a
missing backup or one at another version, or a recovery step that fails keeps
the record and the services stopped, pushes no `hub-pin` and exits 1: put the
database and checkouts right by hand, then delete the record. Refresh deletes
the record just before it starts the services, since a backup stops being a
rollback point once a service writes. Before `hub-pin` it reads the version
again; behind the pack's, it pushes nothing.

`refresh` drains the lanes before it moves anything (sd:3099). First it
takes `refresh.lock` in the lane root and waits while another refresh or
follow holds it (sd:3999): a manual refresh and a lane's post-merge refresh
once each held part of the lanes and waited for the rest until the bound.
The second waits rather than skips, since the first may have fetched before
the merge the second is for. POSIX sh
cannot hold a flock, so `refresh_drain.py`, a stdlib helper beside the
script, holds every lane's `runner.lock` under the lane root. The root is
`SD_LANE_ROOT`, else the `sd.lane_root` setting, else
`$XDG_STATE_HOME/sd/lanes` (default `~/.local/state/sd/lanes`), as the
pack's lanes read it. While a lock is held, that lane's `lane run` exits at
once and its queued entries stay pending. A running lane keeps its lock until
its run ends, so refresh waits for it. A lane whose runner never ran has no
lock yet. The helper makes and holds one for every folder under the lane
root, every repository in the registry (`sd db repo list`) and every
checkout in the conf, since a lane is named after its checkout's folder. A
registry it cannot read refuses with nothing moved. Each pass tries every
lock first and keeps the ones it gets, then waits for the busy ones, so
`lane run --hosted` cannot lead the drain from lane to lane (sd:3265). With
every lock held, the helper reads the holders `sd gate status --json` lists
and waits until each of them has ended. A waiter, or a gate admitted later,
does not count: no lane gates without its runner lock, so it is no lane's.
Waiting for an idle gate starved a busy satellite for hours. A pass that
takes a new lock reads the holders again. Then it runs the refresh steps as its child and
releases the locks when it exits. TERM, INT or HUP sent to the helper alone
does not end it early: it waits for the child, which is in its process
group. Ctrl-C reaches both. The child inherits the lock descriptors, so a
`kill -9` of the helper leaves the locks held until the child's last step
ends. No step leaves a process behind to hold them: services restart through
launchd, which passes no descriptor on, and the child's git runs with
`gc.autoDetach`, `maintenance.autoDetach` and `core.fsmonitor` set to
`false`.

A gate started by hand (`sd-ship prepare`, `sd-check`) while the refresh
steps run is not excluded: no `sd gate` verb holds every slot. Run no gate
by hand during a refresh.

`follow` holds the refresh lock and every runner lock the same way, but does
not wait on the gate (sd:4046). A lane's gate runs under its runner lock,
which follow holds, so the gates left are ones started by hand, and the
merge gates again under its lane's lock. Waiting them out left each satellite
in `BuildMismatch` for 15 to 35 minutes after every hub migration.

The wait is bounded at 45 minutes in total, for the refresh lock, the lane
locks and the gate together, not 45 minutes each. `REPO_SYNC_DRAIN_WAIT` overrides it in
seconds (default 2700); `make post-merge` sets 60, under the lane's 600-second cap on
the target (sd:5799). It also sets `REPO_SYNC_LANES_ONLY=1`, which makes refresh wait on the
lane locks alone, as follow does: a gate run by hand outlasted that cap, and the hub kept
the old commit. Any value but 1 or unset refuses. `make post-merge` also sets
`REPO_SYNC_DEFER_BUSY=1`: past the bound, refresh writes
`<state>/repo-sync/refresh-deferred`, moves nothing and exits 0, so a busy
unrelated lane fails no merge (sd:13508). On the hub, the `repo-sync-follow`
job's `follow` then runs one refresh of system and the pack, waiting 60 s on
the lanes, or up to 45 minutes once the marker is over 2 h old (sd:16263: no
lane starts an entry while a refresh waits, so short waits come first), in batch mode with an https retry for an empty ssh agent. In
any refresh, a system that does not switch holds the pack, and a pack that
does not switch puts system back, so the hub never serves a split pair. Any
refresh of both that exits 0 deletes the marker; a failed one, a failed
service start included, leaves it for the next run, with the cron runner's
data-safe line unless a refresh intent record is left. After a refresh that
passed, follow runs `agent-prompt.sh refresh --apply` and `dashboard.sh
health --wait 30`, as post-merge does; a failure there reports once and is
not retried. A marker over 6 h old gets one attention line. Design:
`docs/work/2026-12-12-deferred-post-merge-refresh/design.md`. It prints what it waits on
when the wait starts and once a minute after that. Past the bound, refresh
refuses with nothing moved and names the busy lane or the gate. When `sd`
itself fails, as a broken pack would make it, the refusal prints the manual
move: `git -C <checkout> switch --detach origin/main`, then `make setup` in
the pack.

### Plugin checkouts on the hub

On the hub, each `follow` run first brings every registered plugin checkout
(`sd plugin list`) to its upstream (sd:15527), so a merged plugin change
arrives within about five minutes. `plugin_update.py` fetches each one and
runs `sd plugin update` on one that is behind: that fast-forwards it,
validates the manifest and goes back on a bad one. It never touches system
or the pack, which the hub pin moves. A satellite follows the hub's commits
instead ("Plugin checkouts on a satellite" below).

- A current checkout prints nothing.
- One that is dirty, on another branch, detached or locked by git keeps its
  state and prints one `skipped:` line. Nothing resets, stashes or switches it.
- A failure prints one `SD_REPORT_ATTENTION` line per upstream commit and a
  plain line on later runs, which try again. The other checkouts still move.
  `~/.local/state/system/repo-sync/plugin-failures.json` holds what was
  named; delete it to be told again.
- An update stopped halfway leaves the journal of `sd plugin update`; the
  next run finishes it or goes back.
- The dashboard loads a plugin's manifest and Python at its start. Each run
  compares the commit it loaded with the checkout; when either kind of file
  differs, it asks for the restart of Settings > Plugins (sd:15529). A text
  change restarts nothing. A restart loads every registered checkout as it
  is, so none is asked for, with one plain line, while any of them has
  uncommitted files, or commits origin's default branch lacks that the
  dashboard does not serve yet. Restart in Settings to serve those. The
  dashboard checks
  first that a new start works; when it does not, the old process keeps
  serving and one `SD_REPORT_ATTENTION` line per commit says why.
- A restart ends the page sessions, so an open page needs a reload.
- A dashboard that is down gets one plain line: it loads the checkouts when it
  starts. With no `~/.config/sd/dashboard.json` nothing is asked.

### Plugin checkouts on a satellite

The `hub-pin` tag also names the plugin commits the hub serves (sd:16206):
one `plugin=<sha>` line per registered checkout whose HEAD origin's default
branch holds. The tag is public, so no line names a plugin; a satellite tells
which commit is whose by which checkout holds it. The hub writes the lines
each time a refresh publishes the pin, so a plugin merge reaches satellites
with the next move of system or the pack.

A satellite's `follow` fetches each registered checkout that is not at one of
those commits, and fast-forwards it with `git merge --ff-only`. It never moves
one past the hub, and it stays on its branch. `sync` and `nightly` fetch such a
checkout and never pull it. When the plugins cannot be listed, they pull no
checkout that tracks a `sd-plugin.json`, and the run fails.

- One that is dirty, detached, on another branch or locked, that holds commits
  the pin lacks, or that the pin does not name, prints one `skipped:` line and
  stays as it is.
- A failure prints one `SD_REPORT_ATTENTION` line per upstream commit, as on
  the hub, and system and the pack still move.
- A tag with no `plugin=` line, from an older hub, moves no plugin.

### Super-hotfix pin

A super-hotfix runs an item's reviewed fix on the hub before the lane lands
it (pack sd:12912, sd:13045):

```sh
./repo-sync.sh refresh --to <full sha> --item <N>   # pin the pack to the fix
./repo-sync.sh refresh --if-due                     # the hourly return check
```

`--to` refreshes the pack alone, with the usual drain, service stop and
rollback point, then writes `~/.local/state/repo-sync/hotfix-pin`: the
commit, the item, the start and the origin main sha it left. It refuses a
commit the checkout lacks, one whose `lib/sd_db` `.py` or `.sql` files
differ from main's, and a second pin while one is live; a rerun of the live
pin keeps its start. Those files are the sd_db build digest: satellites
stay on main, and a hub on another build refuses each of their calls, and
equal files also keep the schema, whose migrate a return cannot undo.
While the pin is live, every refresh keeps the pack at the fix, and
`hub-pin` names the main it left, so satellites never run unmerged code. A
pack off main that no record names (a failed record write) withholds
`hub-pin` until a refresh returns it.

The first refresh after the item's newest lane entry (`sd-ship lane list`),
its own or a bundle's whose `closes` holds it, reads merged or cancelled, the item's
`fields.hotfix` (`sd task show --json`) reads other than `super` (Off or
hot), origin main holds the commit, or 24 hours pass,
returns the pack to origin main and deletes the record. The 24-hour return
prints one `SD_REPORT_ATTENTION` line naming the commit and its age. A pack
off main with no record (a kill before the record) or a malformed record
also returns, with one such line. A failed return keeps the record, so the
next refresh tries again. `local-cron-jobs/examples/repo-sync-pin-return.job`
runs `--if-due` hourly on the hub; it drains nothing unless a pin is due.

### Satellites follow the hub

A satellite never moves its system and pack checkouts on its own (sd:3100).
After a refresh whose system and pack steps passed, the hub pushes one
annotated tag, `hub-pin`, to the system origin, as `+refs/tags/hub-pin`.
The tag names what the hub serves (sd:3710): a failure in another checkout,
or a service that did not start again, still fails the refresh but does not
withhold it, since system and the pack stay where they are. Nor does a failed
`make setup` after the pack moved: sd-serve runs the checkout's `lib/`, so the
hub serves the new HEAD either way (sd:10986). A refused or failed check,
fetch or move of system or the pack, a stop that failed, or a migrate that is
not settled withholds it. The tag names the pinned
system sha, and its message carries `pack=<sha>`, so one push publishes the
pair (and `plugin=<sha>` lines, "Plugin checkouts on a satellite"). That one tag may move backwards; nothing else is forced. A failed
push, or a pinned system without a pinned pack, exits 1: satellites keep the
old pair until refresh runs again. Before the push, the pack's `sd-db fence`
must exit 0 (sd:4010): a returning old hub, which another machine replaced
as hub, publishes no pins. The workflow database is not involved, so a satellite whose
`sd_db` lags the hub's build still follows. A machine with
`~/.config/sd/hub.json` is a satellite. There, `sync` and `nightly` never pull
system or pack, pinned or on a branch, and `refresh` refuses and names
`follow`.

`follow` fetches the `hub-pin` tag from the system origin, then the pack sha
it names from the pack origin; that sha is on the pack's main, and a fetch
by a reachable sha works. Where a sha differs from HEAD, it drains the lanes
as `refresh` does, then switches the checkout, detached and with
`--no-overwrite-ignore`, to exactly that sha, and runs `make setup` in the
pack. Then, with the lanes still held, it runs the system checkout's
`local-machine-setup/machine-setup.sh update bin --apply` and
`update satellite --apply`, each bounded at 450 s (sd:3168). The satellite
stage writes the hub's `hub.json` and `providers.yaml` and the bin stage
relinks commands, so neither may run under a lane run. It runs no other
stage unless a Refresh satellites request is pending (below): the cron and agents stages can reinstall the follow job's own
LaunchAgent, and launchd would boot out the running follow. Neither stage's
exit says its install worked, so after each `--apply` follow runs the stage's
dry run, within the same bound, and counts the drift words `status` counts.
No drift is no proof, since a `SKIP` is not drift: the dry run must also print
the stage's proof line, `bin-links.sh status`'s last line (`PATH on PATH`) or
the satellite's `ok sd_db ... matches the hub's`, which only a hub that
accepted this build prints. A failed stage, drift in its dry run, a dry run
that cannot answer, or one without its proof line exits 1 and names the
command to run by hand; the move and the marker stay. When the system move
changed a file in `local-agent-prompt/prompt/`, follow then runs that
checkout's `agent-prompt.sh refresh --apply`, bounded at 120 s, with the
lanes still held (sd:3262). A run that finds the marker below refreshes too,
since the run that left it may have moved system and stopped first. The
refresh refuses a `DIFFERS` or `UNKNOWN` target and writes nothing; follow
prints a `!!!` line naming the target and the commands to run by hand, and
still exits 0, since the move stands. A no-op or a
rolled-back follow runs no update. It never moves to origin's default branch. It checks every checkout
first, so a failed fetch, a tag with no `pack=` line or uncommitted changes
refuses with nothing moved. A drain timeout skips with nothing moved and exits
0: the job runs every five minutes, so a busy lane waits for the next run
(sd:5111). It moves system, then pack; when
a move fails, it switches each checkout it moved back to its old sha, pack
first, so the pair is never left split and the next run retries both. Once
the pack is back, and while system is still at the pin, it runs `make
setup` in the pack again at the old sha (sd:3218), so the installed commands and the
venv's pinned requirements match the pack's HEAD again; a package only the
hub's pin added stays in the venv, unused. If that fails too, it prints the
one command to run by hand.

A follow killed during the pack's `make setup` leaves HEAD at the pin, so
HEAD alone does not show it. By operator ruling on sd:3100, `follow` keeps an
intent marker, `${XDG_STATE_HOME:-~/.local/state}/repo-sync/follow-intent`.
It writes the target system and pack shas there, atomically, before it moves
any checkout. It deletes the marker only once `make setup` and the update
are proven at the pin (sd:3168). A rollback leaves it: its `make setup` at the
old sha proves no update. While the marker is left, the next run drains,
finishes the move and runs `make setup` and the update again, even with HEAD
at the pin or with no pack checkout in the conf. With no `hub-pin` tag yet, or with every checkout already there, it
does nothing and drains nothing. On the hub it says so and does nothing. If
the move changed `SCHEMA_VERSION`,
`follow` prints the hub's migrate note. A satellite never migrates: the hub's
refresh migrated the hub's database before it pushed `hub-pin`.

Before it follows, each run fetches origin's default branch of system and the
pack into `refs/remotes/origin/`, each bounded at 120 s, since worktrees are
cut from it (sd:16209). HEAD stays at the hub's pin, and a local `main` stays
where it is. A fetch that fails prints a `!!!` line and one
`SD_REPORT_ATTENTION` line, and follow goes on.

One-time setup per satellite; `follow` itself detaches a checkout that is on
a branch:

```sh
cp local-cron-jobs/examples/repo-sync-follow.job \
  ~/.config/system/cron-jobs/jobs/<satellite host>/
```

The job runs `follow` every five minutes. Its timeout is above the
45-minute drain bound plus the two 450 s stage bounds, the 120 s prompt
refresh and the 1200 s refresh update (below). A copy installed before
sd:5108 keeps 65 minutes; a refresh it stops runs again as attempt 2. A job that chains a
full `machine-setup.sh update --apply` after `follow` (sd:3154) finds the bin
and satellite stages already done.

### Refresh satellites from the dashboard

Management > Deploys has a Refresh satellites control (sd:5108). It writes one
setting row in the hub's workflow database, `refresh.request`, with a new id.
Every satellite answers it on its next `follow` run; nothing runs SSH. The
rows and the verbs that read and write them are `satellite_refresh.py`.

The hub's refresh writes the same request itself when the `hub-pin` it
pushes moved system across a change to `local-machine-setup/` (sd:6949),
so a lane merge there reaches every satellite with no hand-run script. A
satellite that is offline answers on its first `follow` back. A step that
needs sudo runs nothing there and prints its `DEFER needs sudo` line. A
first pin asks nothing; a request the hub's database refuses fails the
refresh and names the dashboard control. The comparison starts at the
system checkout's `refs/repo-sync/apply-base`, the last pin satellites
were asked for; it moves only once the push and the request both pass,
so the next refresh after a failed one asks again.

1. `follow` asks `satellite_refresh.py check` whether the request is
   answered. A request this host's `refresh.result.<host>` row does not name
   as done is pending. The dashboard lists each host whose
   `repo-sync-follow` job reported a run to the workflow database.
2. A pending request drains the lanes even at the hub's pin. With the lanes
   held, `follow` runs as above, then this checkout's
   `machine-setup.sh update --apply`, bounded at 1200 s.
3. `start` writes the row as running before machine-setup; `finish` writes
   the exit, the step (`follow` or `machine-setup`) and the step's last line.
   A failed follow is the result, and machine-setup does not run.
   When local work in the config root stopped its pull, the line starts
   `config not delivered:` and counts the commits this machine lacks; the
   exit stays machine-setup's and the local work stays (sd:16843).

A run stopped between `start` and `finish` leaves the row running. The next
run tries once more as attempt 2; a second stop is written as failed with the
commands to run by hand. A new request runs again. A hub that does not answer
skips the request, as the satellite stage does, and follow exits with its own
status. A hub that refuses this machine's `sd_db` build has often taken a new
one seconds before, so the `repo-sync-follow` job's first such tick prints a
`follow: note:` line and exits 0, unless a move was put back or an earlier
follow is unfinished. It leaves `~/.local/state/system/repo-sync/build-mismatch`;
the next tick in a row exits 1, until a run the hub accepts deletes it
(sd:16575). Any other failed
read or write exits 1 and is named, never read as "nothing pending". The
full update's cron stage cannot boot the running job out: cron-jobs refuses
to reinstall a job while its run holds the lock (sd:3317).

### Run a dashboard tile's actions on this machine

A realm place's Overview tile on the hub can name this machine as its host:
`tile|<realm>|<tile>|<label>|<folder>|<url or ->|<host>` in the hub's
`<config>/project-dashboard/place-tiles.conf` (pack sd:6387). Its buttons then
run nothing on the hub. Each writes a request row,
`place_tiles.request.<host>.<realm>.<tile>.<action>`, which names the tile and
the action, never a command.

Before it follows, each satellite `follow` run asks `satellite_tiles.py
answer`. It reads the rows for the tiles and actions this machine's own
place-tiles.conf names, so copy the tile and act lines here with this
machine's folder. It runs only those act lines, as the dashboard runs a local
one, and writes `place_tiles.result.<...>`: `starting`, then `running` with
its start time, or `refused` with why nothing ran. A later run writes `done`
with the exit and the end of the output once the command ends. The command
runs in its own session, so a server that Start leaves running outlives the
job.

A run stopped after `starting` and before its start is tried once more as
attempt 2, then written as refused; one stopped after its start is adopted,
not run twice. A hub that does not answer is said and skipped; any other
failure is flagged with an `SD_REPORT_ATTENTION` line, and follow goes on. A
satellite with no place-tiles.conf does not ask the hub.

## Hygiene

Agents leave worktrees and branches behind. `hygiene` sweeps each conf
checkout. Without `--apply` it only reports; with `--apply` it acts on the
safe classes:

- prune worktree registrations whose directory is gone;
- clear a lock whose pid is not running, or runs with a different start
  time, then prune it (a lock without a pid is kept);
- prune remote-tracking refs for deleted remote branches
  (`git remote prune`);
- delete a local branch whose content is on the default branch: an
  ancestor, a tree equal to its merge base, or every path it changed
  holding the same content on the default branch (a squash merge, or a
  builder branch inside a wider bundle squash, sd:9241; read from the
  trees, so no merge driver takes part), or a run of default-branch
  commits that replays its patches in order, line numbers and whitespace
  kept, which no later commit touched: no changed or inserted line
  within three lines of what it wrote, no changed mode (a rebase merge,
  sd:14702; `rebase_landed.py` holds the rules, and a run replayed at
  other line numbers proves nothing);
  the branch must also sit unmoved for `REPO_SYNC_HYGIENE_MIN_AGE` seconds
  (default 86400, at most 12 digits, read from its reflog), so a fresh
  branch survives;
- delete, on the same terms, a local branch the pack's
  `sd-ship lane prune --dry-run --json` lists as landed by a merged lane
  head at exactly its tip: a builder branch whose bundle landed by squash
  (pack sd:5700, sd:5701); it is asked once per checkout, only when a
  branch is left unproven, and an older pack or a failed answer proves
  nothing and adds a note;
- remove a worktree that holds such a branch, wherever it sits, when it has
  no uncommitted or untracked files, no ignored files but build output
  directories (`target/`, `node_modules/`, Python caches; a regular file
  of that name still counts; `dist/` is not build output, since some repos
  keep handwritten files there) and what the repository declares its
  runs make (`sd db repo declare <path> generated`, as the gate's `.ci/`;
  a declaration that is no list of plain relative paths, or that another
  row of the same checkout does not share, is not read at all, with a note;
  a machine without the database file asks the hub through `sd`),
  and no process has its cwd or an open file inside it; the build output
  goes with it;
- delete lane logs and scratch under the bulk storage root
  (`sd config get sd.bulk_storage_root`): in each `<root>/<repo>/lane/`, a
  file unmodified for 14 days, then a folder unchanged for 14 days that is
  empty after that. `lane/queue/` and anything a process holds open stay;
  unset or not mounted, nothing is swept.

A branch local on purpose, such as a private patch never meant for
upstream, goes in `<config>/repo-sync/keep-branches`, one
`<owner/name> <branch glob>` line each (`owner/proj local/*`), `#`
comments (a `#` inside a branch name stays). Hygiene neither lists nor
deletes it and prints a `kept branch` note instead (sd:9230). A file it
cannot read, or any line that is not exactly `<owner/name> <glob>` (the glob
uses `*` and `?` only; the repo field none),
keeps every branch that run and fails with its cause, so one typo pauses
branch hygiene for the whole fleet until it is fixed. A rule whose repo
is in no conf keeps nothing; hygiene notes its line (sd:9253).

Every deletion prints the branch and its tip sha with the command that
restores it. Of the branches whose content is not on the default branch,
it lists and never deletes: one whose upstream is gone, one with commits
on no remote, one named for a done sd item
(read from the sd database when present, `REPO_SYNC_SD_DB`; a `build/sd-<n>`
or `build/sd-<n>-<suffix>` branch counts by its lead assignment's item,
only an item of that checkout's repo counts, and a trailing date such as
`-1118` names no item), and a checkout
still behind its upstream. A branch with commits on no remote whose item
is open in that checkout's repo is a `kept branch` note instead: a ruling
keeps an open item's unpushed work (sd:15468). `open_item.py` asks the
pack's `sd`, so a satellite answers too; a `build/sd-<n>` branch counts by
its build's item, or by item `<n>` when no build `<n>` exists. A failed
ask keeps the line, and the run asks no more. It never touches a stash, a remote branch, the
default branch, or a dirty or in-use worktree. All checks are local git
plumbing, except two calls to `origin`: the remote prune, and
`git ls-remote` for the default branch; and the one `sd-ship lane prune`
call, which asks the hub and `origin` itself. When `origin` cannot be read, the
local `origin/<default>` is missing, or it differs from `origin`'s, no landed
branch is deleted that run.

Without `--apply` it exits 1 when it found anything. With `--apply` it exits
1 only when an action failed. It is not a `status` subcommand.

`nightly` is what the `repo-sync-nightly` cron job (local-cron-jobs, 02:45)
runs: reconcile, then sync, then `hygiene --apply`, each printing its output
to the job log. A failed repo, a checkout that did not join, a list read from
the snapshot or the confs, a joined or re-cloned checkout, a checkout present
and not listed, a checkout that needs a rename, or a hygiene report that
listed or failed anything prints `SD_REPORT_ATTENTION:` lines at
the end, one per kind and one per finding: each failed repo, each reconcile
entry and each listed or failed hygiene line, so a night with fewer findings
folds into the open report (pack sd:4658). A checkout's LOCAL and DONE
branch lines share one fixed line, `branches wait to land or go; the report
lists them`: each line holds a branch and its commit, so a new commit or
branch opened a new report (sd:15853). Hygiene's actions (pruned refs and
worktrees, deleted landed branches, old lane files) are routine: the job log
names each one, and they report nothing (sd:4914). The run's report reaches Reports and Today; nothing is mailed
(sd:3454). Since #200 it exits 1 when half or more of
the fleet failed to sync — one unreachable repo is a finding, half the fleet
is an outage. The threshold is not "all": a dead network still lets the odd
repo through, so an equality test would have gone on reporting success. The
run's report is the record of what changed.

## Profiles

The work and personal machines carry different repo lists, so each row in the
database names the profiles that clone it. The conf files are the list's third
source: the bootstrap for a machine that never reached the hub. They are
private and per-machine, so they live outside the checkout in
`<config>/repo-sync/`, where `<config>` is `$SYSTEM_TOOLS_CONFIG` (default
`~/.config/system`). The repository ships a `.example` for each. Copy
the ones your profile reads and list your own repos:

```sh
mkdir -p ~/.config/system/repo-sync
cp repos.common.conf.example ~/.config/system/repo-sync/repos.common.conf
cp repos.personal.conf.example ~/.config/system/repo-sync/repos.personal.conf
```

`REPO_SYNC_CONF_DIR` points the script at another folder.

| File | Contents |
| --- | --- |
| `repos.common.conf` | every profile not flagged repos-alone — for example the `ai` and `platypeeps` groups |
| `repos.personal.conf` | personal machine — for example `platypeeps` |
| `repos.work.conf` | work machine — for example `work` and the toolbox itself |
| `keep-branches` | optional: branches local on purpose, one `<owner/name> <branch glob>` line each; hygiene skips them (see Hygiene) |

`nightly` writes no conf and commits nothing.

To go back to a `repo-sync.sh` from before sd:3983 once the confs are deleted,
copy the snapshot to `repos.<profile>.conf` and write an empty
`repos.common.conf` (personal and work read both).

Format is `<subdir> <owner/repo>`; `#` comments and blank lines are ignored.
`<subdir>` is the folder under the checkout root, so `ai jomjol/AI-on-the-edge-device`
lands in `~/repos/ai/AI-on-the-edge-device`.

An entry repeated across the pair, or within one file, is read once. Spacing
does not matter to that: separators are collapsed before the comparison, so
`a owner/one` and `a   owner/one` are the same entry. The list keeps the order
entries first appear in rather than sorting, so `list` still reads in conf
order. This is deliberate and not merely tidy — `check`, `sync` and `nightly`
iterate that list directly and four totals count it, so a repeated entry used
to mean a repo pulled twice and a fleet count that overstated itself. The
duplicate line stays in the file for as long as its checkout does; it just
no longer does anything, so a hand-edit that repeats an entry is inert rather
than a nightly double-pull.

The profiles are the names in machine-setup's profiles folder
(`<config>/machine-setup/profiles`, one `<name>.<kind>` file or more each);
`MACHINE_SETUP_PROFILES`, exported or in `machine-setup.env`, overrides
the list. A profile with a
`<name>.repos-alone` file there does **not** layer on `repos.common.conf`:
for a machine that carries only the toolbox. Every other pair is common +
profile. A profiles folder with no such flag at all predates it: there the
`terra` profile still stands alone, as it did by name, until any flag exists.

Profile selection follows the profile `machine-setup` recorded in
`~/.config/machine-setup/profile`. Without that file it falls back to the old
condition — `work` if the work root names an existing directory; with
neither, the run refuses. Override with `REPO_SYNC_PROFILE`, and the checkout root with
`REPO_SYNC_ROOT`. The work profile's default root is the work root, else
`~/repos`.

The work root is `REPO_SYNC_WORK_ROOT`, else `SYSTEM_TOOLS_WORK_ROOT`.
`local-ai-apps` reads the same meaning from `AI_APPS_WORK_ROOT`, with the same
`SYSTEM_TOOLS_WORK_ROOT` fallback; set the shared name once to drive both.

Deferring to the recorded profile matters: a default profile once made a
toolbox-only machine clone another machine's whole list.

## Tests

`./repo-sync.sh test` runs the suite in `tests/`, and `make check` runs it
through `tests/ci-native.sh`. It is Python rather than shell for one reason: the
`run_suite` wrapper asserts a unittest summary (`Ran N tests`) and fails on
any skip, and a shell harness produces neither. The tests still work the way
the script does — build a tree of `git init`ed directories with an origin and
no commits, write a conf, run the script, read back what it wrote.

Each case says which kind it is: its docstring opens with `REGRESSION` or
`PIN`. A `REGRESSION` case reproduces a defect that shipped. Three of them
fail against the code from before their fix, which is the only way to know a
regression test tests anything; point the suite at an old copy to see it:

```sh
REPO_SYNC_TEST_SCRIPT=/tmp/old-repo-sync.sh ./repo-sync.sh test
```

With an override set, `test` fetches the pack pin with `make pack` and runs
unittest itself, so the override reaches the suite and unittest options
pass through; without one, it hands off to `make test SUITE=repo-sync`.

A `PIN` case records a decision rather than reproducing a bug — that the
list keeps conf order instead of sorting, that a nightly with nothing to
report stays silent.

`tests/test_hygiene.py` covers `hygiene` and the `WORKTREE` line with a
third kind, `NEW`: each case was written before the feature and seen to
fail against the script without it. Its fixtures have history: a bare
origin beside the root and a clone under it, so the remote prune runs
offline.

`tests/test_pinned.py` covers pinned checkouts in `sync`, `nightly` and
`refresh` with the same fixtures and a `make` stub; its cases are `NEW` too.
`tests/test_refresh_drain.py` covers the drain with a fixture lane root of
real lock files, held from another process, and an `sd` stub.
`tests/test_follow.py` covers the `hub-pin` tag push and `follow` with the same
bare-origin fixtures, one origin shared by a hub and a satellite checkout.
`tests/test_plugin_update.py` covers the plugin checkouts on those fixtures,
with the pinned pack's real `sd plugin` and a stand-in for the dashboard.
`tests/test_satellite_refresh.py` covers Refresh satellites on those fixtures,
with the real `satellite_refresh.py` against a real database at the pinned
pack's schema, opened through `REPO_SYNC_SD_DB`; the hub is never reached.
`tests/test_satellite_tiles.py` covers tile requests the same way, with the
pinned pack's real `place_tiles` running the act lines.
`tests/test_refresh_migrate.py` covers the backup, migrate and recovery
against a real database and the pinned pack's real `bin/sd` and `lib/sd_db`
(`SD_ACCEPTANCE_PACK`, else `.ci/pack`), with fixture migrations after its last.

One case reads the conf files in this folder instead of building a tree:
`ShippedConfTest` enumerates the shipped `repos.*.conf.example` files, plus
any local `repos.*.conf`, and asserts no entry is repeated,
within a file or across the pair a profile reads. It guards the cost of making
the dedupe silent. A repeated line used to announce itself by pulling a repo
twice; now it does nothing at all, so the file can hold a mistake that nothing
would otherwise mention. It enumerates rather than naming the four confs so
that a conf nobody remembered to add is still checked.

`sync` is not covered. It clones over SSH, which CI has no key for and no
network policy to allow, so the suite exercises `reconcile`, `list` and
`nightly` — where every defect this script has had so far actually lived.

No test reaches the network, and the fixture enforces that rather than relying
on there being nothing to clone. `GIT_SSH_COMMAND=false` makes any clone or
pull fail instantly while leaving reconcile and the notification real. That is
not belt-and-braces: aimed at pre-#231 code with `REPO_SYNC_TEST_SCRIPT`, the
`nightly` case reconciles the mismatched checkout into the conf — that being
the bug — and `sync` then clones it for real. Review caught that; before the
fix the suite made an SSH connection every time it was pointed at old code,
and on a machine without network it would have waited for a connect timeout
instead of failing.

Fixtures use a `terra` profile, declared in the fixture's own profiles
folder with a `terra.repos-alone` flag, so it reads a single conf instead of
layering on `repos.common.conf`.

## Gotchas

- Clones over SSH (`git@github.com:`), so the agent needs a key loaded —
  `mac-utils.sh addkey` if it is not.
- After a reboot the agent is empty, and a key with a passphrase stays locked.
  `nightly` and `sync` check GitHub SSH once before the sweep. If no key
  answers, they run `ssh-add --apple-load-keychain` and check again. A key
  still locked is named at the top of the report. Run `mac-utils.sh addkey`
  once so the keychain holds the passphrase (sd:2160).
- With no key, the run fetches GitHub over https instead (sd:7676). Git's
  environment config rewrites `git@github.com:` onto `https://github.com/`
  for that run alone; no remote URL changes. A public repo needs no key
  there; a private one needs git's credential helper or `gh auth login`.
  `follow` tries https after a failed fetch, so a satellite's cron job
  follows the hub's pins with no key in the agent.
  A repo whose fetch or clone then fails for want of a login ends its
  failed line with "no ssh key answered" (sd:7721); a local failure does
  not, and the nightly report's checksum leaves that hint out (sd:7746).
- Pulls are `--ff-only`. A repo with local commits or a dirty tree is reported
  as a failure instead of being silently merged; the old script used a bare
  `git pull` and could leave merge commits behind.
- One exception (sd:3125): a branch other than origin's default, with its own
  commits, whose upstream moved on is work in progress, such as a pull
  request branch. sync lists it under `diverged:` with its ahead and behind
  counts, leaves it alone, and does not count it as failed. A failed fetch
  still fails.
- A checkout on a local branch with no upstream (sd:3744) has nothing to pull.
  sync fetches it, skips the pull, lists it under `kept:`, and does not count
  it as failed. A failed fetch still fails.
- A pull that finds an `index.lock` held by another git process is not a
  failure either (sd:6308). sync lists the checkout under `skipped:` with
  the lock and its age and leaves the lock alone; the next run tries again.
  A lock 24 h old or more is stale: sync fails on it, naming the lock and
  its age, and still leaves it for you to remove by hand.
- A checkout's own `.git/index.lock` 10 minutes old or more, which no git
  process of yours works in (cwd or an open file under the checkout, read
  with `pgrep` and `lsof`), was left by a git that died (sd:6480). sync
  removes it, says so, and pulls again. When the probe fails, the lock
  stays and is reported as above.
- A `refresh` or `follow` switch that an `index.lock` stops names the
  lock, its age and its holder (sd:10796). When `lsof` proves no process
  holds it, it is 10 minutes old or more and it is empty, the switch
  removes it, says so, and switches once more (sd:10847); otherwise the
  lock stays and is named for a hand `rm`.
- The old script also had a commented-out `git log --since=` block writing to a
  `github-commit-audit/output` folder. It was dead and is not carried over.
