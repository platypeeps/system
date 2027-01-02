# local-mirror-sync

Scheduled rsync mirroring of configured directory and file pairs in archive
mode. Directory destinations become **exact copies** of their sources, so
extra destination files are deleted (`rsync -rlptgo -W --delete`: archive mode without sockets, fifos or devices, whole files), unless the job sets
`MIRROR_SYNC_ADDITIVE` (see the repos list below). File sources are copied by
basename into existing destination directories.
Every rsync runs with `--timeout=1800`: a pair that moves no data for 30
minutes, as on a stalled share, counts as a share that does not answer
when rsync prints only its timeout lines; any other error fails it; set
`MIRROR_SYNC_IO_TIMEOUT` to change the seconds. A job that sets
`MIRROR_SYNC_PAIR_BOUND` (seconds; unset by default) also ends each
rsync at that wall bound: one stuck in a write to a hung share, which
`--timeout` never ended, counts as a share that does not answer when it
printed only timeout lines (sd:8629). The bound ends a pair still moving
data too, so only a list that always copies quickly sets it. Before a pair under
`/Volumes/<name>` syncs, a probe creates one file in its destination within
`MIRROR_SYNC_PROBE_TIMEOUT` seconds (default 60); a stale smbfs mount fails
it by the bound and the pair is skipped; a probe that fails at once fails
the pair. A pass whose only failures are such shares exits
75, which the sd-db backup jobs log as a warning, not a failure (sd:8549).

## Usage

```sh
./mirror-sync.sh list   # show configured pairs
./mirror-sync.sh plan   # dry run: what would copy / be DELETED
./mirror-sync.sh sync   # mirror everything (what the cron job runs)
```

Pairs live in `mirrors.conf` (`source|destination`, one per line, `#`
comments). The pair lists are local, gitignored files; copy the committed
`mirrors.conf.example`, `mirrors-repos.conf.example`,
and `mirrors-nas.conf.example` and set your own paths. Directory sources mirror their contents. File sources require an
existing destination directory. Run `plan` before the first `sync`.

A pair may carry an optional **third field**: comma-separated rsync exclude
patterns that apply to that pair alone.

```
/Users/example/repos|/Volumes/.../repos|node_modules/,target/,__pycache__/
```

The patterns are written to a file rather than passed on the command line, so
the shell never word-splits or glob-expands one. `--delete-excluded` is always
on, so an excluded path is never copied and is removed from the destination if
an earlier run put it there.

Installed as the `mirror-sync-nightly` job in `local-cron-jobs` (03:30,
listed in the machine's cron profile). A failed or refused pair exits 1,
which files a failure report that Today shows.

## The four lists

| List | Destination | Job | Schedule |
|---|---|---|---|
| `mirrors.conf` | iCloud and the backup disk | `mirror-sync-nightly` | 03:30 daily |
| `mirrors-repos.conf` | the backup disk | `repos-mirror` | 04:30 and 16:30 |
| `mirrors-nas.conf` | the NAS, `/Volumes/Offsite` | `mirror-sync-nas` | 05:20 daily |

`sd-db-backup-hourly` (`local-cron-jobs`) snapshots the sd database into
`SD_DB_BACKUP_HOURLY_DESTINATION` at :50 every hour, keeps its newest
24 snapshots, and refuses to write when the backup disk is not mounted. After a
snapshot that succeeded and offsite-verify's preflight, it copies each
local snapshot the NAS folder `Backup/sd-backups-hourly` does not hold
proven whole, newest first, with no pair list (sd:4009, sd:13184). Proven
whole is a dated folder with a marker `.whole/<name>@<run id>`, which the job
writes only after the copy finished; a manifest or a name alone proves nothing.
When the name on the NAS holds another run, or has files but no manifest
to name its run, the job changes neither copy,
copies the rest and fails, until one of the two goes (sd:16743). A
new copy is finished in `.incoming/<name>` and then moved to its name, so a
copy stopped at its bound never adds a partial dated folder (sd:11061). A
dated folder with no marker is completed where it stands and then marked; it
never leaves its name, and a stop leaves it unmarked for the next run.

The job marks a copy only when its file names match its own manifest and
every file matches the manifest's hash, the manifest holds the fields a
restore reads, and a compressed database unpacks to its recorded digest. It
checks the local snapshot the same way before it copies (sd:16821). A marker
says the copy is whole, not that it restores: `offsite-verify` opens the
newest copy and compares its table counts. `sd-db` compresses an older
snapshot, so the next try can find `sd.db` on the NAS and `sd.db.zst` on the
local disk. The job then copies `sd.db.zst`, checks it against the manifest's
hash, replaces the manifest and deletes `sd.db` last, so a stop at any step
keeps a usable copy. It deletes that `sd.db` only when `sd.db.zst` unpacks
to exactly its bytes, and it deletes no other file: a name proves nothing,
nor do a file's first bytes. A link in a snapshot counts as damage, as its
bytes are elsewhere, and the job never replaces a NAS file that has
other bytes: delete it by hand if it is only damaged. It replaces the manifest
only with one that says the same of the run, the database's form apart. Any other file the manifest does not name
stays, and the job fails without a marker, as it does for a folder that
holds files and no manifest. That includes a partial `.sd.db.<random>` file,
which rsync leaves only when it is killed outright or the share drops;
delete it by hand, and the next run marks the copy. The job skips a
snapshot named 7 days back or more, which the NAS prune deletes. That
`sd.db` apart, the
job deletes nothing in `.incoming`, and its share steps outside mirror-sync
run under `MIRROR_SYNC_PROBE_TIMEOUT`, exiting 75 when the share hangs. That
copy is the 1-hour recovery point a failover restores from; the nightly copy
below is the 24-hour one. After the
copy, the same job runs `sd-db backup --prune-only` over the NAS folder: it
deletes copies whose checkpoint is more than 7 days old and that still match
their manifests (sd:4011). With `--prune-unmanifested` it also deletes a dated
folder with no manifest, a copy stopped partway, once its name is more than 14
days old (sd:4917). It needs a pack with both flags. A machine that
moves the local root with `SD_DB_BACKUP_HOURLY_DESTINATION`, such as a promoted
satellite, still copies and prunes, from that root.

The backup disk is a disk plugged into this Mac. A copy there
does not survive theft, fire or a dead Mac. `mirrors-repos.conf` replaced
two lists on 2026-09-23: `mirrors-weekly.conf`, and `mirrors-offsite.conf`,
which copied the repo fleet to the NAS over SMB at about 80 minutes per no-op
pass.

**`mirrors-nas.conf` is the off-machine copy.** The `mirror-sync-nas`
job copies the backup disk's `Backup` folder to the NAS share's `Backup` folder
(`SD_DB_BACKUP_NAS_FOLDER`) once a day, after offsite-verify's preflight,
each pair under a 3000 s wall bound. That folder holds the nightly
`sd-db-backup` snapshot, in `sd-backups/`, which this list leaves out:
`sd-db-backup` copies it itself, right after the snapshot and only if
the snapshot succeeded, from a pair it names (`MIRROR_SYNC_PAIRS`), so
no copy reads a half-written snapshot (sd:9070). The bulk copy ran in
`sd-db-backup` too until a slow share held that job to its 2 h limit
and failed a night whose snapshot was safe on the NAS (sd:10899). It runs additive, like
`repos-mirror`: the NAS folder already holds `sd-backups/` history, which
an exact mirror would delete. It keeps no overwrite store: a file the pass
overwrites on the NAS is gone (operator decision, 2026-09-26). The only thing this
folder checks on the NAS is that snapshot (see `offsite-verify.py` below).
A machine that moves the snapshot root with `SD_DB_BACKUP_DESTINATION`, such
as a promoted satellite, still copies, as the hourly job does (sd:4048): the
pair list names that root and the NAS's `sd-backups` folder, one folder to
one folder: its parent can hold folders the NAS share lacks, and the share
folders it lacks, which a pass with `--delete` would delete (sd:4683). An empty
`SD_DB_BACKUP_NAS_FOLDER` takes the snapshot only, for a one-off.
The pair's third field, `runner-journal/*.lock`, keeps the snapshot's
runner journal locks off the NAS: rsync's open of one failed the copy on
2026-10-24 (sd:6048). The hourly pair copies them, because the NAS prune
deletes an hourly copy only when its file names match its manifest.

**A detached drive fails loudly.** It looks like a missing destination
parent, which the safety rails already refuse, so the pass exits 1 and raises
the failure notification instead of mirroring nothing in silence.

**The repos list is a backup, not an exact mirror.** An exact mirror
copies a destructive edit as faithfully as a useful one: `git reset --hard`
deletes the work, the next pass deletes the copy, and the pass reports
success -- which is the loss sd:1107 records, reproduced with the backup
working perfectly. So `repos-mirror` sets `MIRROR_SYNC_ADDITIVE`, which
drops `--delete` and `--delete-excluded`, and `MIRROR_SYNC_BACKUP_ROOT`, which
moves whatever a pass is about to overwrite into
`Backup Local/replaced/<run>/` first. Neither a deletion nor an overwrite can
take the last copy with it. The cost is a destination that keeps what the
source dropped. The age prune below covers only the replaced store; the
destination itself is never pruned, so remove a tree that no longer belongs
there by hand. `mirrors.conf` keeps its exact semantics; only this list is
additive.

**The replaced store is pruned by age.** With `MIRROR_SYNC_BACKUP_ROOT` set,
each `sync` deletes a run folder under it once the folder is older than
`MIRROR_SYNC_BACKUP_KEEP_DAYS` days (default 14), and logs
`pruned replaced run: <path>`; `plan` logs `would prune` and deletes nothing.
The age comes from the folder name, which is the run's timestamp
(`2026-09-26T043000`), not from its mtime. Only a direct child of the root
with exactly that shape, and naming a real date and time, is a candidate:
another name (`kept-folders`, below), an impossible stamp such as `2020-99-99T999999`, a symlink, and
the current run are never touched.

**The backup root must be disjoint from every source and destination.** A
root that is not absolute or resolves to `/` stops the pass before any pair
runs. So does a root that equals a source or destination, lies inside one, or
encloses one; the check covers both sides of every pair. Inside a source, the
pair copies the store into its own mirror. Inside a destination, rsync would
already use it as `--backup-dir`. Enclosing either, the prune would delete one
named like a run as if it were one. Every path is compared as a physical path
(`cd -P`, `pwd -P`): a text prefix is not containment, and
`/a/./data/replaced` or `/a/alias/replaced`, with `alias` a link to `data`,
names a folder inside `/a/data` without starting with it. Links are followed
to the end, not only links to directories: a source `/a/current` that links to
the file `/a/backups/2020-01-01T000000/work.txt` is judged by that file, so a
root `/a/backups` is refused. A chain of links, a relative link, and a dangling
link are followed the same way.

Overlap is then decided by filesystem identity (device and inode, from
`stat`), never by path text. The root lies inside a side when the side's
identity is among the identities of the root and its existing ancestors; it
encloses a side in the reverse case. Text cannot tell two spellings of one
folder apart: a case-folding volume (APFS by default) takes `/Backups` for
`/backups`, and a firmlink gives `/private/var` a second physical spelling
under `/System/Volumes/Data`, which `pwd -P` keeps as typed. A part that does
not exist yet is judged by its deepest existing folder plus its names, folded
to lower case, so the check errs toward refusing on a case-sensitive volume.
A source or destination that resolves to `/` encloses every root. A path
cannot be resolved when it has a `.` or `..` in a part that does not exist yet
(`file/..` included), runs through more than 40 links, such as a link loop, or
has an identity `stat` cannot read. A root, source or destination that cannot be
resolved stops the pass too, and nothing is deleted. The
prune walks the root only when the root as written, trailing slashes aside, is
already its physical path. A root that is a link (`link/` included), passes
through a link, or has a `.` component is skipped with a `not pruning` note;
the backup still runs and the pass still succeeds. Write the physical path.
`KEEP_DAYS` is decimal, so `08` is eight days; a value that is not a whole
number stops the pass before any pair runs.

`stat` and `date` differ between BSD (macOS) and GNU, and each reads the
other's flags as something else: GNU `stat -f` means file-system mode, and
GNU `date -r` reads a reference file. So the pass probes once which flavour
answers, on a fixed input, and then passes only that flavour's flags. With
neither flavour, an identity cannot be read and the pass stops; with no usable
`date`, the prune is skipped with a `not pruning` note and the pass fails.

openrsync -- the rsync this machine has, reporting "rsync version 2.6.9
compatible" -- cannot do delete-with-backup at all, failing with
`mk_backup_dir: File exists`. Additive avoids that path rather than working
around it.

## Proving the database snapshot on the NAS (`offsite-verify.py`)

```sh
# sd_db comes from the pack's lib/ (SD_PACK_ROOT, default
# ~/repos/platypeeps/sd-workflow), whatever python3 runs this (sd:3279)
python3 ./offsite-verify.py
python3 ./offsite-verify.py --root DIR   # against another share or a fixture
```

A file-exists check proves nothing, so this does not run one. It **runs the
restore**: it copies the newest `sd-db-backup` snapshot directory off the share
and calls `sd_db.backup.restore()` -- the whole verb `sd-db restore` runs --
against a throwaway home. That is safe from a cron job because the snapshot is
copied first, so nothing writes to the share; `home` is a temporary directory,
so the restored database, configuration and journals land there and the live
store is never touched; and `control_gate` is a file lock under that same
throwaway home, not a service control.

It does this twice: for the newest nightly snapshot in `sd-backups/`, which
may be 36 hours old, and for the newest hourly copy in `sd-backups-hourly/`,
which may be 3 hours old, counted from the end of a nas-full-copy run that
held the share while it went stale (sd:14470): the hourly copy skips while
that run writes. The age is the time of the run's checkpoint row in the
copied database, not the file's time on the share, which a copy or a touch
renews (sd:16744). A copy with no such row has an unknown age and fails, and
so does one dated more than an hour ahead. A missing hourly folder fails the run, as a missing
nightly one does. Schedule the run away from :50, when the hourly copy is
writing its newest directory.

The pack's restore gives its copy a fixed deadline. A restore that times
out is retried twice, two minutes apart, before it fails: on 2026-10-30 the
06:00 load tripped it on a sound snapshot (sd:6829). Any other refusal fails
at once.

Running the whole verb matters because its parts do not add up to it. The
database validator alone passes a snapshot whose runner journal holds a
`.partial` file, which restore refuses with "interrupted journal write requires
reconciliation", and no hash of unchanged bytes can notice that: unchanged
bytes are not the same claim as usable recovery evidence. Alongside the full
restore it still compares the validator's per-table counts against
`backup-manifest.json` and re-hashes every companion file the manifest names,
because those say *what* came back, not only that something did. Every
check runs, every failure is printed, and any failure exits 1. An interpreter
that cannot import sd_db is reported as a failure, never as a pass.

Both comparisons run in both directions, because the manifest is held to what
`sd-db-backup` writes. The writer counts every table the snapshot holds, so a
table the restored copy has and the manifest does not count fails, and so
does one the manifest counts and the copy lacks. The writer inventories every
file and directory under the snapshot except the manifest, so a file the
manifest does not name fails, and so does a manifest that does not hash
`sd.db`. A manifest that is valid JSON but not an object, a row count that is
not a nonnegative integer, and an entry that is neither a SHA256 nor `null`
are each a named failure, not a traceback. Finder's `.DS_Store` and `._*`
files are ignored: the writer never records them and restore never reads them.
So are the runner journal's locks, `runner-journal/*.lock`, listed or not
and readable or not (sd:6048): they are empty files restore makes again, and
the nightly pair keeps them off the NAS.

Containment says the backups are under the root; it cannot say the root left
the machine. A `Backup` linked at local storage resolves to a real directory
and passes every other check, while the copies it certifies would die with the
Mac. A different filesystem does not say it either: an attached USB disk is one
too, and it is lost in the fire, theft or spilled drink this copy exists to
survive. Only the mount table says which machine serves the bytes, so the run
reads it: the root's mount has to be a network filesystem, and its device has
to name the share the job expects, which `--expected-share` holds
(for example `192.0.2.10/Offsite`). Its default comes from
`OFFSITE_VERIFY_EXPECTED_SHARE`, exported or set in this folder's gitignored
`.env` (copy `.env.example`); unset, the run fails and names the variable.
`OFFSITE_VERIFY_ROOT` names the root, the share's `Backup` folder; like the
expected share it is a local value with no built-in default, and unset, the run fails and names it.
`--root` overrides it.
The device is split into its server and share and both are
compared whole: `//user@192.0.2.100/Offsite` contains the expected
address and `Offsite-old` starts with the expected share, and each of
them is a different disk. A second NAS mounted at the same path is refused for the same
reason a local disk is: it is not where the backups were written.
`--allow-local-root` turns the whole preflight off for the test fixture, which
is a local directory by construction; the cron job never passes it.

`--preflight-only` runs those root checks and stops, and `sd-db-backup` calls
it before it copies anything to the NAS, on the default root. A snapshot written onto local storage has
already put the backup where the fire takes it, and finding that out at the
next verify run is a night late. One preflight answers for the writer and the
verifier, so they cannot drift into disagreeing about what off-machine means.
The preflight also asks the pack's `sd-db fence` (sd:4010), and refuses unless
it exits 0: only the machine that holds the hub role writes the hub's backups,
so a returning old hub copies nothing beside the promoted hub's.
It refuses too while `~/.local/state/sd/promote-intent` exists: a promotion
that could not list the NAS has not held today's names there, so it waits
for `machine-setup.sh promote --apply` to run again (sd:4012).

The writer also names the directory it is about to write into, with
`--destination`: `Backup` for the NAS copy. The root being the share says
nothing about where that points, and a link there sends the night's writes to
local storage while the root check passes and every later check follows the
same link and agrees. A directory that is not there yet is judged by the nearest parent
that is, which is what the writer will create it in.

The snapshot is asked the same question before any of it is read: a
`sd-backups` directory, a dated snapshot or an `sd.db` linked back at this
machine restores, validates and hashes exactly like a real backup, and losing
the Mac would destroy the snapshots the run certified as being off it. The
manifest's companion names are contained inside the snapshot for the same
reason: the manifest is only as trustworthy as the snapshot holding it, and an
absolute name or a `..` would have the check hash a file elsewhere and report
it as present in the backup.

`sd-db-backup` names a snapshot for its day, with an unpadded `.N` suffix when
a day has more than one. The newest is therefore chosen by date and then by
that suffix **as a number**: sorted as text, `2026-09-21.9` would win over
`2026-09-21.10` and the verifier would restore the ninth run of the day while
calling it the newest.

## The backup scripts and the local check (sd:13528)

The backup jobs call tracked scripts here, not inline shell:

- `sd-backup-publish.sh nightly|hourly SNAPSHOT_ROOT NAS_FOLDER` copies
  sd-db snapshots to the NAS, each whole or not at all, for
  `sd-db-backup.job` and `sd-db-backup-hourly.job`.
  `nightly` compares run ids for each dated name the NAS holds. When the copy
  there holds another run, or files and no run id, it changes neither copy,
  copies the rest and exits 1, each night until one of the two goes
  (sd:16820). `sd-db` compresses an older snapshot after the NAS has its
  `sd.db`, so the root copy leaves such a name out. Last, `nightly` settles
  it with the hourly job's steps and its rule for `sd.db` (sd:16890). A NAS
  copy that holds both forms and has no local snapshot is settled by its own
  manifest. A copy it cannot settle keeps its files, and the run exits 1 and
  names it each night. Settling goes newest first and starts no copy after
  1200 s; the next night goes on. A copy with one form is not hashed.
- `system-config-backup.sh run` writes the config folder tarball for
  `system-config-backup.job`. It takes the folder the tools read
  (`SYSTEM_TOOLS_CONFIG`, else the XDG default), holds it as `system/`, and
  fails when the folder is missing (sd:16745).

`backup-verify.py run` checks each target in
`<config>/mirror-sync/backup-verify.conf` (format in
`backup-verify.conf.example`): the newest copy exists, is inside its
age bound, is not dated ahead of the clock, and reads. A `.tar.gz` or
`.tgz` must be a whole tar with members, and a `system-config-*` one must
hold a file under `system/` (sd:16746). It exits 0 when
all pass, 1 when one fails, 3 with nothing configured. The example job
is `backup-verify-daily.job`.

## Evicted iCloud files and files that vanish mid-pass

An iCloud Drive destination evicts files it keeps only in the cloud. openrsync
reads a file it replaces, and on an evicted one that read fails with
"Resource deadlock avoided"; the pair then aborts at that file. `-W` does not
prevent it (sd:1947). On that error `sync` lists, by dry run, the files the
pair is about to update, asks `brctl download` for the evicted ones among
them and waits for them. The downloads and the wait share one bound per
pair, `MIRROR_SYNC_MATERIALIZE_WAIT` seconds in total (default 300). It logs
each downloaded file and runs the pair once more. Nothing is deleted. A file
still evicted after the wait is named on stderr and left as it is: the retry
excludes it, without `--delete-excluded`, so the rest of the pair is copied.
The pass then prints one `SD_REPORT_ATTENTION` line per such destination,
which Reports shows, and the next pass asks for the file again (sd:10898).
The dry run lists a
non-ASCII name with octal escapes (`\#342\#200\#224` for an em dash);
`sync` decodes them before it looks for the file (sd:3404).

A live source loses files while a pass reads it: a cron attempt file, a git
ref that a fetch prunes. GNU rsync exits 24 for that; openrsync exits 23 and
prints `<path>: open (2) in <cwd>: No such file or directory`. A pair whose
only errors are those lines counts as mirrored, with a note on stderr. Any
other error line still fails it.

Under launchd an open can fail with `open (2) in <cwd>: Interrupted system
call` on a file that is there: a stalled permission check (pack sd:2660). A
NAS pass lost one runner-journal lock that way, and its backup job read as
failed (sd:6030). A pair whose only errors are those lines runs once more and
logs `--- retrying after an interrupted open`; a second failure fails it.

With `MIRROR_SYNC_BACKUP_ROOT` set, openrsync dies when a destination symlink
has become a regular file: it moves the link into the backup directory, then
fails a second backup of it with `backup_file: ... No such file or directory`
and `unexpected end of file`. A pair whose only errors are those lines runs
once more into `<destination>.relinked` and logs `--- retrying after a
replaced link`; the link stays in the first backup directory (sd:12450).

An additive pass keeps what the source dropped, so rsync cannot replace a
full destination folder once its source path became a symlink or a file: it
prints `<path>: unlinkat: Directory not empty`, copies the rest and exits 23.
With `MIRROR_SYNC_BACKUP_ROOT` set, `blocked_folders.py` renames each folder
rsync named to `<root>/kept-folders/<destination basename>/<run>/<path>`, and
the pair runs once more into `<destination>.unblocked` (sd:14149). The folder
also holds what the source dropped before, perhaps its last copy, so the age
prune never takes it; delete it by hand, as in the destination. It moves only a
real folder inside the destination whose source path is no folder. A root on
another disk than the destination, or no root, leaves the pair failed: the
folder may hold the last copy of something, so nothing deletes it.

## Known limits

These overlap and prune checks do not cover the cases below. Each line names
what a fix would need.

- A second path into a source or destination BELOW the root (a bind mount or
  a directory hard link) is invisible to the ancestor chain; a fix needs a
  walk of the root's subtree comparing identities.
- A part that does not exist yet is compared by text, folded to lower case in
  ASCII only; non-ASCII case and NFC/NFD forms that one volume treats as one
  name can differ. A fix needs Unicode case folding and normalization.
- A path can change between the check and rsync or the prune (a link swapped
  in). A fix needs deletes relative to a held directory descriptor.

## The source is never written to

rsync copies `source/ -> destination/` and `--delete` / `--delete-excluded`
act on the **destination only**. The sole rsync flags that would ever modify
a source are `--remove-source-files` / `--delete-source-files`, and
`mirror-sync.sh` refuses to run if either ever appears in `RSYNC_FLAGS`.

Verified empirically, not just inferred: a controlled pair (source with two
files, destination holding an extra file) was synced and the source came back
byte-, mtime- and size-identical while the destination's extra file was
removed.

## The whole-disk NAS copy (`nas-full-copy.sh`)

`nas-full-copy.sh run` copies `NAS_COPY_SRC` to `NAS_COPY_DST` between 23:00
and 05:00 with `rsync -lt` and no `--delete`; the `nas-full-copy` cron job
runs it. It lists the source's names in byte order and copies them in chunks
of 50,000 with `--files-from`; a cursor in the state folder keeps the last
chunk copied, so a pass spans nights. One `rsync -r` from the top looked up
every name on the share, about 14 h for 2.29M names, and each night stopped
near the same 30% of the tree (sd:7088). It stops rsync at 05:00 and the
next night goes on from the cursor, refuses (exit 1) when either volume is
not mounted or the source cannot be listed, and files one brief
(`sd reports brief add`, shown on the dashboard's Today) when a run completes
a pass after an incomplete one; the next run starts a new pass at the top.
A failed rsync is retried up to 3 times, 5 minutes apart, while more than 300 s
of window remain and both volumes are still mounted, each attempt with its own
`.log` and `.err`; a passing SMB stall no longer ends the night (sd:2268).
A retry goes on at the chunk that failed. A file that vanishes between the
listing and its chunk, as Google Drive files do, does not fail the chunk:
rsync exit 24, or exit 23 when every error line names a file in the chunk
that is gone from the source, moves the cursor and logs the names in the
`.err` (sd:7321). Any other error fails the chunk as before.
A file rsync would overwrite on the share moves first to
`<NAS_COPY_DST>/.versions/<run date>/<attempt>/`, under its own relative
path, so the earlier version of a changed vault attachment stays
restorable; each run removes the date folders there older than
`NAS_COPY_KEEP_VERSION_DAYS` (default 30, at most 3650) (sd:10993), under
the same kind of time bound as rsync. An empty folder the share refuses to
remove is renamed, then removed; a folder that still holds a file stays and
is reported (sd:16897). The run refuses when the source has
its own `.versions`, or when the share's `.versions` lacks the
`.nas-full-copy-versions` marker the first run writes: either would put
mirrored data where the prune deletes. The listing also leaves a source
`.versions`, in any case, out of the copy. An empty unmarked `.versions` is
a first run stopped before its marker, and the next run takes it. When the
share does not answer the marker check in time, the run fails without
copying: rsync would make an unmarked folder. Restore a file by copying it
back from its folder.
`NAS_COPY_EXCLUDE` names folders, relative to the source and comma-separated,
that the copy leaves out, such as regenerable output rsync timed out on
(sd:8932). Set the two volumes in
`<config>/mirror-sync/.env` (see `.env.example`). The last run's outcome, the
cursor and the lock sit in
`${XDG_STATE_HOME:-~/.local/state}/system/mirror-sync/nas-full-copy/`, not in
the config folder, which holds values only (sd:3990).

## Safety rails

Per pair, the source must exist and be non-empty. Directory destination
parents must exist. File destinations must already be directories. Source
and destination paths must differ and must not nest. Nesting is checked twice:
by path text, and by identity (device and inode) in the same way as the
backup root, so a link into the other side does not hide it. A refused pair
counts as a failure and never touches the destination.

Finder metadata (`.DS_Store`, `._*` AppleDouble, `Icon\r`) is excluded
from copying and scrubbed from destinations via --delete-excluded.

`.tmp.drivedownload` is excluded for the same reason. It is Google
Drive's download staging directory: it appears and vanishes as Drive
syncs, and holds transient symlinks into `.shortcut-targets-by-id`
whose numeric names are regenerated each time. Unexcluded it churns
every run — copied when Drive happens to be mid-sync, deleted when not.
Excluded, it is never copied and any existing copy is removed from the
destination; the source's own copy is untouched.
