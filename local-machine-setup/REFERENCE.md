# local-machine-setup reference

The detail behind [README.md](README.md): every verb, profile kind and stage.

## Verbs

- `doctor` checks CLT, brew, docker, fnm, keys, loaded agents, unfilled
  `.env` files, the firewall, useLS, credential folder modes, the shell, the
  rtk hook and iTerm2. With an sd agent in the profile it also checks the
  database, the dashboard route and its HTTPS answer, and the pack's
  `lib/sd_db` and its schema. No `sqlite3` on PATH, Funnel on the
  dashboard's :8443 origin, :8443 held by another route, or a service config
  naming another database is a FAIL. Where `~/.claude/settings.json` wires
  `aaif_guard.py`, one write to a protected Drive ID goes through the guard:
  an overlay that names none, or a guard that allows it, is a FAIL (sd:16242).
  A serving clone (what PATH and the hooks run) at another commit than the
  pack checkout is a WARN, once the checkout has not moved for an hour.
- `doctor sd` runs those sd checks alone.
- `doctor gate` is the nightly gate run: `make check` here, then in the pack,
  in the gate queue. It writes the verdict `hub-ready` reads.
- `upgrade --apply` runs brew update and upgrade (casks `--greedy`, Claude
  Code among them, Chrome and Slack not), `brew cleanup`, one
  `mas upgrade <id>` per outdated app (600 s each) and `rustup update stable`
  (sd:7199, sd:7230). Unattended (stdin not a terminal, as under cron), each
  brew, mas, curl and remote git call of every verb is logged as it starts and
  stopped at its bound: 60-1800 s, 6 h for a step that may build from source,
  or `MACHINE_SETUP_STEP_TIMEOUT` seconds. From a terminal it is not bounded,
  so a sudo prompt can still be answered. Xcode waits for the next run while
  a gate or a build runs (`lib/reclaim.py idle`, sd:14358).
- `upgrade-report` runs the upgrade and the report summary (cron: weekly).
- `decommission` retires a machine: a dirty-repo scan, job and agent removal
  with `--apply` (it asks you to type "decommission" first), and a manual
  sign-off list.
- `promote --apply` makes this satellite the sd hub once the hub is dead: see
  "Hub failover".

## The weekly upgrade

**The weekly `upgrade-report` owns every package and app upgrade** (sd:3062).
It also runs the `ai-apps.sh capture` the retired ai-apps-nightly job ran, and
prints its diff. The `macos` stage turns self-update off in every cask that
updates itself, where the app documents a switch. Both machines then move once a
week, and grants are re-granted in one sitting. The report names a new Claude
Code Caskroom binary (the `claude-code@latest` cask, sd:4738) or python Cellar
path, the two known grant droppers. It runs no grants probe: the job starts
under `job-launch`, whose grant reaches each child, so a probe measures nothing
there (sd:16223). The dashboard names a lost grant on the first vault tile.
Leftovers print an `SD_REPORT_ATTENTION:` line, so the run's report reaches
Reports and Today; nothing is mailed or pushed (sd:3454).
It also moves the workspace server to its newest upstream release with
`workspace-mcp.sh update`, one bounded step (sd:16253). The report names the old
and new version; a conflict or a rolled-back release needs attention
(`local-workspace-mcp/README.md`).
Then `tool_updates.py`, one bounded step, updates four more kinds of tool
(sd:16256). It skips a tool the machine lacks, names old and new versions,
keeps the old copy when the new one fails, and pushes nothing. It stages in a
marked folder `.<name>.tool-updates` beside the copy in use and deletes nothing
outside its marked folders. It refuses one without its mark, and a tool whose old
copy does not run, as there is nothing to compare the new one with:

- Each `~/.local/mcp-servers/<name>` with a `package.json` or a `.venv`: the
  newest release goes into a fresh copy, started as `~/.claude.json` or
  `~/.codex/config.toml` starts it. It replaces the old one only when it speaks
  no older released protocol version, no tool name is gone and each input
  schema has the shape of one (no keyword's value is judged). A server neither
  file names is reported, not updated; a folder with other files is refused,
  and so is a `.venv` with an extra, a package added by hand or one from
  outside the registry: update that one by hand. The old copy moves to
  `~/.local/mcp-servers/.<name>.old-copy/`: state a server kept inside
  `node_modules` or `.venv` is only there. A new copy that fails once in use
  moves there too, as it may hold state. The report names the copy's path, its
  last day and how many copies that folder holds. Each weekly run, with a new
  release or not, deletes a copy set aside more than 14 days ago, with any state
  in it, and names it. The date is the one in the copy's folder name; a copy
  with no date there stays. To keep one, move it out of that folder.
- kev: `kev.sh install`, `agent-install` and `status` 0, else back to the old
  commit. A kev that does not run is left alone; a broken one with no newer
  commit to install is reported as failed.
- llama.cpp: a niced build with 6 jobs in that folder, when the checkout's
  commit is not the one `llama-server --version` names. Its `bin/` replaces
  `build/bin` once it names that commit and every device. Files there that the
  new build did not make stay, as after a build in place. The old `bin/`, and
  a new one that fails once in use, move to `build/.bin.old-copy/`, as an MCP
  server's do, and go after the same 14 days. It waits a week while load5 is
  above 24 or `llama-server` runs.
- prism: the newest upstream `vX.Y.Z` tag merged into `local/patches`, tested
  and built in a temporary worktree. A conflict or a failed test changes neither
  branch nor binary; after a conflict merged by hand, the next run builds it.
  Anything but a regular file that names a prism version is refused.

A step that fails because sudo has no terminal (a cask with a pkg installer,
`mas upgrade`) is deferred, not failed: the report names each leftover as a
command to run in a terminal, such as `brew upgrade --cask example-cask` (sd:5046).
After the cask upgrade the sweep runs the brew stage's quarantine check on `claude`,
each file in the `codex` cask's `bin/` and the `antigravity-cli` cask's binary: a quarantined binary under launchd
waits on a Gatekeeper prompt no one can answer with the screen locked (sd:4787, sd:7095, sd:16347).
On a profile with the `tailscale-app` cask the sweep then checks that the app is
connected and runs one bounded `tailscale up` when it is not; an app that stays
down fails the step `tailscale-app` (sd:15242).
The sweep's `brew upgrade --formula` leaves casks to the cask steps, which
hold the askpass and the skip list (sd:8101).
Before `brew upgrade` the sweep removes each pin the brew stage would
(`DIFFERS <formula> pinned`, then `brew unpin`): it can run before the
nightly `update --apply`, and a stale python pin fails `brew upgrade` (sd:6448).
Only this sweep builds a formula from source (sd:7103): the brew stage installs a
missing formula only when it and each formula its install adds pour from a bottle
here, and names one that would build as `DIFFERS <formula> needs a source build`,
which status turns into an attention line, not a failed nightly. The sweep then
installs each profile formula still missing. That step and `brew upgrade` each
have a 6 h bound: twice one `brew install node` on an Intel Mac with no bottles
(3 h). The weekly job's `JOB_TIMEOUT` must exceed the bounds it can hit.
The brew stage installs with brew's dependents check off, so an install
can upgrade a library under a dependent that still links the old one. After
an install it runs `brew linkage --test` and fails, naming each formula
with a `Broken dependencies` or `Missing libraries` entry, a library dyld
cannot find, and the `brew reinstall` that fixes it (sd:10895). Its other
labels, such as undeclared dependencies, load and pass; an `Error:` or a
run with no keg heading is no answer and fails.
No brew install or upgrade here removes an old keg (`HOMEBREW_NO_INSTALL_CLEANUP`):
a process that runs from a removed `python@X.Y` keg fails its next lazy stdlib
import (sd:14143). After the upgrade, and in a quiet week too, the sweep restarts
the `sd-dashboard` and `sd-serve` jobs that still run from a replaced python keg.
`brew cleanup` then skips each python formula with an old keg in use
(`KEEP python@X.Y`), and a later cleanup removes that keg once nothing runs from
it. When `lsof` gives no answer, no cleanup runs and the sweep fails. The nightly
`local-maintenance` and `local-brew-doctor` cleanups ask the same guard,
`lib/brew_python.sh`, which also turns off brew's autoremove: it took a python
that only a uv tool ran on (sd:16326).
When `rustup` is on PATH, the sweep runs `rustup update stable --no-self-update`
under a 600 s bound: brew upgrades rustup itself, and nothing else moved the
stable toolchain (sd:7230). No outdated list tracks it, so a quiet week runs
this step too.
The sweep also moves each unpinned `.release` entry to its latest tag, and the
report lists those under `upgraded (release)`; a tag it cannot read is
`outdated (release): unknown`, not current.

## Configuration detail

The config folder can be a git checkout of its own. `capture` then refuses to
write from a checkout behind its upstream. A file it changes that git does not
hold as it is (no checkout, untracked, or edited) keeps a dated copy.
`profile-autocapture.sh` commits only the roster files its capture added to
(sd:13556); see below.

Every copy machine-setup keeps before an overwrite goes to
`<config>/machine-setup/backups/<host>/<name>.<stamp>`, `<host>` being the
lower-cased `hostname -s`. `update --apply` moves a stamped copy
(`.bak-<digits>`, `.pre-<why>-YYYY-MM-DD`) left elsewhere under `<config>/`
there (sd:16221), under a name that holds its folder (`notify_.env.bak-1`), and
removes copies older than 30 days. A file git tracks stays, or one under a
`.git` when git cannot tell, and so do a name with no stamp at its
end (`hooks.pre-commit.yaml`, `.env.pre-rename`: remove such a copy by hand),
a name with a newline, a command in a dotfiles `.local/bin/`, and a folder or a link. `status` prints the count per host.

LaunchAgent labels start with `$SYSTEM_TOOLS_LABEL_PREFIX` (default
`local.system-tools`). A template in `launchagents/` may use `@LABEL@`,
`@HOME@` and `@ROOT@` (this checkout's root); the `agents` stage replaces them
when it installs the plist, and `capture` compares against the rendered form.

### The config folder as a clone

The whole config folder can be a clone of a private repository, so every
edit has git history. Secrets stay out of it: the repository's
`.gitignore` names them, and a backup job keeps them. Set
`MACHINE_SETUP_CONFIG_REMOTE` in `machine-setup.env` to its URL.

- A new machine clones it by hand first, since the profiles live there:
  `git clone <remote> ~/.config/system`.
- On a machine whose folder is no clone yet, `update repos --apply` joins
  it: it keeps every file on disk, writes the files only the remote holds,
  and leaves what differs uncommitted. `status` prints `MISSING` until then.
- `status` prints `DIFFERS` for uncommitted or unpushed config; commit
  and push it there. A host's own jobs go in `cron-jobs/jobs/<host>/`.
- `--apply` commits a job copy it replaces, that file alone, and pushes
  nothing (sd:16025); `profile-autocapture.sh` commits this profile's
  rosters the same way (sd:16050). Such unpushed commits alone are a `--`
  line, no drift, until the root is also behind `origin/main`.
- A file that holds `origin/main`'s bytes and exec bit is `STALE`, not
  `DIFFERS`. When nothing else is uncommitted, `--apply` stages it and
  fast-forwards, so the file stays in place, mode and xattrs too
  (sd:11815).
- When `--apply` leaves the root behind `origin/main`, for local work it
  keeps, a `DIFFERS` line counts the commits it did not pull; a satellite
  refresh shows that as its result (sd:16843).
- `repo-sync` never lists the clone: it reads only the checkout root.
- Public `examples/` folders stay templates; the clone holds what is
  installed.

## Profile kinds

Plain lists, one per line, `#` comments and blank lines ignored, the same
format as `local-repo-sync`.

### `.tap`

Homebrew taps, applied before formulae resolve.

### `.brew`

Formulae.

### `.cask`

Casks.

### `.mas`

Mac App Store apps, as `<id> <name>`.

### `.macos`

`defaults` settings, as `<domain> <key> <type> <value>`.

### `.app`

Standalone apps (informational — nothing installs these).

### `.service`

`local-*` folders whose docker service should be running; a line `<folder> install` instead names a tool that installs rather than runs a container (`local-trellis install`): the `services` stage reads its `status` and `--apply` runs its `install`.

### `.cron`

`local-cron-jobs` job names to install; this host's own jobs need no entry.

### `.optional`

Opt-in tools, one name per line: `jev` (the `bin` stage links it) and `claude-mem` (the `tooling` stage turns its work state off). A machine whose profile names neither installs neither (sd:11296). Where `jev` is not named and Jev's kill switch does not read off, the `bin` stage and a satellite's `satellite` stage run `jev off`, so a machine that opts in later runs `jev on` once (sd:11294).

### `.spotlight`

Spotlight privacy exclusions: absolute paths, a leading `~` is the account's home.

### `.satellite`

The sd hub this machine reaches, as `host` or `host:port` (default 8769); one line, on a satellite only. One machine runs each profile: `personal` is the hub, and a profile with this file (`<profile>.satellite`) is a satellite; the hub's own is refused.

### `.node`

Node majors the `tooling` stage installs with fnm and `doctor` checks; with no `.node` file at all, 18, 20 and 24. One line may add `link` (`26 link`): `~/.local/bin/node`, `npm` and `npx` then link to fnm's newest installed node of that major, where launchd and cron jobs find it. `link` is meant for those jobs: an interactive shell wants `fnm env` before `~/.local/bin` on PATH, or the link wins over `fnm use`.

### `.release`

Tools from an upstream GitHub release archive, as `<bins> <owner/repo> <asset> [<tag>]`. `<bins>` is a comma list of the executables to take (`uv,uvx`), the first naming the entry; `<asset>` is a `.tar.gz`, `.tgz` or `.zip` name, or a bare executable's when `<bins>` names one bin, where `{version}` is the tag without a leading `v` and `{tag}` the tag; a `<tag>` pins the entry. The `release` stage installs the bins into `~/.local/bin` and records the tag, owner/repo and asset; `upgrade` moves each unpinned entry to its latest tag. A published `<asset>.sha256` must match. List `.release` entries per profile, not in `common.release`: an asset name carries the architecture, and projects spell it differently (`aarch64`, `arm64`). Two lines of one name, such as common's and the profile's without a `!name`, or two lines that take one bin, are a failure, and neither installs nor upgrades until one goes.

### `.unity`

Unity editor modules Homebrew has no cask for, as `<receipt> <installer>` (`MacStandaloneSupportIL2CPP Mac-IL2CPP`). The `brew` stage reads the `unity` cask's version and changeset; a module is `ok` when the receipt `com.unity3d.<receipt>-<version>` and every file it lists are there, else `MISSING`, and `--apply` downloads `UnitySetup-<installer>-Support-for-Editor-<version>.pkg` from Unity, checks its Developer ID Installer signature is Unity's, and installs it with `sudo installer`; a run with no terminal reads sudo's password through `sudo-askpass.sh`, as the upgrade sweep does. After the weekly upgrade moves the cask, the next run installs the new version's modules.

### `.npm`

Global npm CLIs the `tooling` stage installs with `npm install -g`, as `pkg` or `pkg@version`; the npm is Homebrew's, of the first `node` or `node@<major>` formula in the brew manifest, run with that keg's `bin` first on PATH so `npm`'s `env node` finds the same keg's node, so the CLIs land in `$(brew --prefix)/bin` whichever fnm node a shell uses. An npm 11 skips a package's install scripts unless `--allow-scripts` names them, and the stage passes none (`@google/gemini-cli` runs without its `@github/keytar` and `node-pty` scripts). `capture` does not write it.

### `.plugin`

Claude Code plugins, as `<plugin>@<marketplace> <marketplace source>` (`example-plugin@example-market example-owner/example-market`). The `tooling` stage counts a plugin `ok` when `~/.claude/plugins/cache/<marketplace>/<plugin>/` holds a version folder and `~/.claude/plugins/installed_plugins.json` records it at user scope (with no such file, the cache alone; a record that does not read is `DIFFERS` and nothing installs or uninstalls), else `MISSING`; `--apply` adds the marketplace unless `~/.claude/plugins/marketplaces/<marketplace>` exists, then runs `claude plugin install -s user`. A third word `local:<checkout>` installs the plugin at local scope in that checkout instead: the checkout is an absolute path or one under `~/`, printable ASCII without `.`, `..` or `//` parts (else the line is `DIFFERS`); the line is `ok` when the record holds it at local scope with that `projectPath` (the path or its resolved form), `SKIP` when the checkout is not there, and `--apply` runs `claude plugin install -s local` in the checkout. Lines for several checkouts, and one without the word, install side by side (sd:14804). `claude-hud@claude-hud` is on every machine's roster without a line. A plugin held that no line names, a rejected line included, is `EXTRA` (`claude-hud` is always named, `claude-mem` where `.optional` names it), a report only unless a `!<plugin>@<marketplace>` line in `<profile>.plugin` names it: then the line says `--apply removes it` and `--apply` runs `claude plugin uninstall -s user` (sd:14742); with no `common.plugin` and no `<profile>.plugin`, nothing is `EXTRA`. A roster file may be a symlink to another profile's file, so two machines read one list. Versions and updates are the weekly skills update job's. `capture` does not write it (sd:14732).

### `.skill`

Global agent skills, as `<skill> <source>` (`example-skill example-owner/example-repo`); the name comes first, so `!<skill>` drops one. A skill is `ok` when `~/.agents/.skill-lock.json` names it with that source and `~/.agents/skills/<skill>/SKILL.md` exists, else `MISSING`; `--apply` runs `npx -y skills@1.11.0 add <source> -g -y -s <skill>`, the pin the weekly skills update job holds, and `SKIP`s the install where no `npx` is on PATH. The source `aws:<profile>` names an AWS Agent Toolkit skill: `ok` when `~/.agents/skills/<skill>/.aws-skill-metadata` exists, else `MISSING`; `--apply` runs `aws agent-toolkit add-skill --skill-name <skill>` with `AWS_PROFILE=<profile>`, and a refusal (a profile that cannot sign in) is `FAILED` with `MISSING` carrying the CLI's last line; a line naming the profile `default` or `admin-*` is `DIFFERS` and installs nothing (sd:14742). A skill in the lock, or a folder with `.aws-skill-metadata`, that no line names (a rejected line names it too; `claude-mem` where `.optional` names it is never `EXTRA`) is `EXTRA`, a report only unless a `!<skill>` line in `<profile>.skill` names it: then `--apply` runs `npx -y skills@1.11.0 remove -g -y <skill>` for a lock skill, `aws agent-toolkit remove-skill` for an AWS one. Any other skill folder (the pack's, a person's own) is never removed. With no roster file, nothing is `EXTRA`. A lock that does not parse is `DIFFERS` and installs nothing. `capture` does not write it (sd:14732).

For both kinds a malformed line is one `DIFFERS` line and installs nothing; so are two lines that give one name, or one marketplace, two sources. A failed marketplace add skips the install of every plugin of that marketplace, each `SKIP`; an opt-in tool, `jev` or `claude-mem` by plugin or skill name, is `SKIP` and installs only where `.optional` names it (sd:11296); the sample files hold their sample lines as comments, since the README's bootstrap copies `examples/`; every failure prints `FAILED`, the entry stays `MISSING`, the stage goes on, and the next run retries. Nothing is uninstalled.

### `.sdconfig`

Per-machine pack settings, one `key value` line each (`sd.bundle_max 5`); the `tooling` stage reads each with `sd config get` and runs `sd config set` for one that is unset or differs (sd:9142). The profile's line for a key wins over common's; a profile's `!key` line drops common's and leaves the machine's value alone. An `unset <key>` line runs `sd config unset` for the key on that machine (sd:9218); only this machine's own `sd.*` keys, the pack's `sd_lib.CORE_CONFIG` less `FLEET_KEYS`, since a fleet or plugin key is one row for every machine. A key a file both sets and unsets, a malformed `unset` line, a key another writer owns, or a failed read FAILS and writes nothing for that key. A setting no file names any more stays.

### `.mailto`

Bundle id of the app that answers mailto: links, one line; the profile's wins over `common.mailto`, and a profile `!id` line drops common's; with neither, `com.google.Chrome`.

## Stages

### `brew`

Taps, formulae and casks; it pins nothing (sd:7059). Each upgrade of the `python@X.Y` sd-serve runs is a new `Python.app`, which the application firewall blocked, so sd-serve admitted no satellite (sd:6463): where sd-serve is installed, one the firewall does not allow (blocked, or not listed, as after an upgrade) reads `DIFFERS firewall does not allow <path>`, `status` counts it, and `--apply` (here and in `upgrade`) adds and allows a brew `Python.app` through the repair drop-in's `sudo -n`; any other path is left for the operator (System Settings > Network > Firewall > Options). Any other pin the old stage made (`python@*`, `opencode`, `codex`) reads `DIFFERS <formula> pinned`, `--apply` runs `brew unpin`, and `status` counts it, until every machine shows none; the `claude-code@latest` cask's `claude` loses `com.apple.quarantine` only when `codesign` verifies it, `spctl` calls it notarized and its team is `Q6L2SF6YDW`, else the stage fails naming the check (sd:4787); each file in the `bin/` of the `codex` cask version that `codex` links into gets the same checks with team `2DC432GLL2` (sd:7095); with `rustup` installed, the `rust` formula reads `EXTRA formula rust shadows rustup's cargo and rustc` and `--apply` uninstalls it: its `cargo` shadowed the rustup proxies, so `rust-toolchain.toml` went unread (sd:9058); when an installed formula needs rust (omlx), the line reads `DIFFERS ... <formula> needs it, unlink` and `--apply` runs `brew unlink rust` instead, as brew refuses that uninstall (sd:10274).

### `release`

The `.release` tools: an entry is `ok` when each bin is in `~/.local/bin` (`MACHINE_SETUP_RELEASE_BIN`) and its tag, owner/repo and asset are recorded under the state folder's `release/`, `MISSING` when not, `DIFFERS` when the recorded tag is not the pinned one or the line names another owner/repo or asset; a record that holds the tag alone reinstalls once. `--apply` downloads the archive, checks its `.sha256` when the release publishes one, takes exactly one executable file per bin, moves every bin into place, then writes the record; a failed step installs nothing new and records nothing. Runs right after `brew`, so later stages find what it installs.

Delegates to: `curl`, `tar`, `unzip`.

### `appstore`

Mac App Store apps. An app that `mas list` shows under another id with the same name, such as a beta under id 0, counts as installed, and `capture` keeps its profile entry. A failed `mas install` prints `FAILED` and the run goes on.

Delegates to: `mas`.

### `bin`

Symlink CLI tools onto PATH.

Delegates to: `local-bin-links`.

### `dotfiles`

Install `.zshrc`, `.bash_aliases`, `.gitconfig`, `.gitignore_global`, `.ssh/config`, `.config/gh/config.yml`, `.prism/.env`, `.gito/.env`, `.aws/config`, `.vale.ini`, `.config/ponytail/config.json`, `.local/bin/sdm-login` from `dotfiles/<profile>/`, falling back to `dotfiles/common/`.

### `envs`

Install the `.env` of each folder listed in `ENVS` into `$SYSTEM_TOOLS_CONFIG/<tool>/.env` from `envs/<profile>/<folder>.env`, falling back to `envs/common/` and then to the repository's own `<folder>/.env.example`, always 0600. Templates hold non-secret defaults only. The repository example installs only when it holds no placeholder value, by the pattern doctor reports placeholders with: a placeholder in a live `.env` is a value the tool acts on, so a folder whose example still needs filling in, such as `local-notify`, keeps reading `no template for <profile>` until a template names it, and that line names the values that refused the example (sd:8607, sd:8609). Only an assignment counts, never a commented line: a documented optional `#KEY=change-me` is no value the tool acts on, and `env_template_diff` reads a commented key as absent too. That line is no drift word, so doctor's `folders without a filled .env` listing is what says the machine has none.

### `prompts`

Shared agent system prompt into each tool's global instructions.

Delegates to: `local-agent-prompt`.

### `repos`

Clone a missing checkout or fix an origin `repo-sync check` reports (`repo-sync-nightly` pulls the fleet); write the shared `CLAUDE.local.md` keys (`SHARED_LOCAL_KEYS` in `claude_settings.py`) into each auto repo's `SD-AI-COMMAND-PACK:LOCAL` block, keeping the repo's own keys (a file git does not ignore is reported, not written); install `local-leak-guard`'s pre-push and commit-msg hooks in each public managed repo checked out here (a hook another tool wrote is reported, not replaced); register the main checkout as the `sys` sd plugin, and the pack's sibling `sd-plugins/research` as the `research` one when that checkout is here (another root under either prefix is reported, not replaced); join the config folder to `MACHINE_SETUP_CONFIG_REMOTE` and report uncommitted or unpushed config (see "The config folder as a clone").

Delegates to: `local-repo-sync`, the pack's `bin/sd`, `local-leak-guard`.

### `tmpdisk`

With `MACHINE_SETUP_TMPDISK_MB` set in `machine-setup.env`, a RAM disk of that many MiB at `/Volumes/sd-tmp` for the gate's and test runs' temp folders, with FSEvents logging (`.fseventsd/no_log`) and Spotlight (`.metadata_never_index`) off (sd:7092). Size it for every gate slot at once, about 2 GiB a slot plus room for test runs: one gate tree held 1.9 GB, and 4096 MiB filled under 4 gates with `ENOSPC` (sd:10695); the example sets 16384. It writes both markers, mounts the volume again so they take effect, and only then writes `.tmpdisk-ready`, the file a consumer waits for. No root: `hdiutil attach -nomount ram://N` and `diskutil erasevolume APFS`; APFS, since HFS+ keeps whole-second mtimes that hide changes from tests (sd:7594). It takes a lock in the state folder before it reads any disk, dry runs too; a lock whose pid is gone is cleared, and one with no pid is left for the operator. It detaches only the device it attached in the same run, after that run's erase failed, or the disk it found at the mount point to make it again: a RAM disk keeps every page ever written, so when its helper holds more than half the disk beyond what its files use (15.5 GB resident for 1.4 GB used on the hub, sd:10992), the stage reports it as routine maintenance, an `ok` line naming the reclaim (sd:13477), asks `lib/reclaim.py idle` first: while a gate holds or waits for a slot, a compiler runs, or either cannot be read, it is a `SKIP` with no wait and no report, and the next run tries again (sd:14456); else it takes `.tmpdisk-ready` away so new consumers keep `$TMPDIR`, waits 5 s (a TERM, INT or HUP then gives the mark back), takes the root's write bits so no consumer that read the old mark can make a folder, looks again, and makes the disk again; an entry a process holds (`lsof`), such as a test run's, is a `SKIP` naming the holders; an entry no process holds, or a detach that exits 16, with a `--` line before it naming each holding process, its handle count and the folders it holds, read with `lsof` at once since those folders may be gone by a later look (the attention text stays the same each night so the report folds the nights, sd:13712), gets its write bits and mark back for the next run, keeps its `sd.tmp_disk` key, and reports `DIFFERS` and an `SD_REPORT_ATTENTION: sd-tmp reclaim on <host>:` line, which opens the job's report on Today, with the run's exit left alone, since a nonzero nightly exit pages the operator as data at risk: only a failed reclaim is drift. The nightly update and the satellite refresh are the runs that reclaim; and a run stopped after the root closed is opened by the next run's remount. Any unmounted RAM disk, such as one a stopped run left, is named with `hdiutil detach <device>` and left alone; while one of the configured size exists, it makes no second disk and reports `DIFFERS`. A folder or file image at the mount point, or a disk of another size, is `DIFFERS` and left alone. A RAM disk there whose APFS volume `hdiutil info` does not list is `DIFFERS` too, its file system unknown (sd:7645); `--apply` removes its `.tmpdisk-ready` and leaves it for the operator to detach. A reboot drops the disk: the example agent `local.system-tools.tmpdisk` makes it again at login. While the stage is on it sets the pack's per-machine `sd.tmp_disk` to the mount point, the path the gate reads (pack sd:11263), when the run accepts the disk, and unsets it otherwise (another size, unknown file system, not a RAM disk, unreadable state, a failed step other than a busy reclaim): an old disk may still hold its ready mark; a size that is no number unsets it too, and with the stage off it unsets the key only when the key names this mount point; a profile's `sd.tmp_disk` line is refused as the stage's (sd:11637).

Delegates to: `hdiutil`, `diskutil`.

### `cron`

Install launch agents: the profile's `.cron` jobs, the jobs this repository's own `examples/profiles/common.cron` names (read live, so a job every machine runs is a line in the repository rather than one added by hand to each machine's `common.cron`; a `!<job>` line in `<profile>.cron` drops one, and `capture` keeps those names out of `<profile>.cron`, sd:8607), plus every job in this host's own folder (`cron-jobs/jobs/<host>/`). A `CRON_JOBS_EXTRA_DIRS` job is installed only when the profile names it. Any other job that `local-cron-jobs` installed is `EXTRA` and is uninstalled when it has no job file; one whose job file is still in a folder `cron-jobs.sh` reads is `DIFFERS` and stays, so a lost profile line reaches the nightly report's attention line instead of stopping the job (sd:7335). A hub-only job on a satellite is `EXTRA` and is uninstalled even with a job file. An agent under `<prefix>.cron.` that `local-cron-jobs` did not install is `FOREIGN` and stays in place, even when the profile names it; one whose plist cannot be read is `UNKNOWN` and stays too. The stage knows its own plists by their label and their `cron-jobs.sh exec <job>` command, which every installed job carries. A wanted job that no folder `cron-jobs.sh` reads holds a file for is `MISSING` and, when `local-cron-jobs/examples/<job>.job` exists, `--apply` installs that example into `cron-jobs/jobs/` once. That file is no config to commit: while it is untracked, byte for byte its example, and absent from `origin/main`, the repos stage does not count it as `DIFFERS` and still pulls the config root; nothing commits, pushes, moves or removes it, and once `origin/main` holds the same file the pull goes past it (sd:11815); a copy already in one of those folders keeps winning, since a machine may hold a changed schedule, and a name the examples do not hold is reported as before (sd:8607). A copy in the config folder's `cron-jobs/jobs/` (or its host folder) that git knows as an older version of its example is `STALE`, and `--apply` replaces it with the example, backup kept; an edited copy stays, and is `DIFFERS` with the `install -m 644` line that takes the example only when it still holds a line an older example held, multiline command bodies included, comments and `JOB_SCHEDULE` aside, so a changed schedule alone reads ok (sd:11978). When git cannot answer, nothing is written and the same `DIFFERS` rule applies; a `CRON_JOBS_EXTRA_DIRS` copy is never written (sd:11520). When the host folder cannot be read, the stage prints `MISSING host job list`, and when any jobs folder cannot be read, `MISSING job file list`; either way it uninstalls no job and seeds no job file.

Delegates to: `local-cron-jobs`.

### `sd`

The workflow database (`bin/sd db init`) and the dashboard's private `tailscale serve` route on 8443 to 127.0.0.1:8767, on a profile whose `.agent` lists `<prefix>.sd-dashboard`. Runs before `agents`, because the dashboard opens the database at startup. A :8443 that already serves something else is `DIFFERS` and left alone, and so is a `~/.config/sd/dashboard.json` naming a `database` other than `~/.local/share/sd/sd.db`. On the hub, a profile without `<prefix>.sd-serve` or a config folder without its template is `MISSING`, and a `~/.config/sd/hub.json` is `EXTRA` and stays. Where sd-serve runs, sd-serve's own python is `MISSING` until `--apply` installs it with `uv python install 3.15` into `~/.local/share/sd-serve/python`, its links in `uv-bin`, where sd-serve does not look (sd:6492). `--apply` links its binary as `bin/python3`, first on sd-serve's PATH, only once the application firewall lists that binary as allowed, even while it is off, since the `system` stage turns it on; until then it reads `DIFFERS sd-serve python <path> is not allowed in the firewall` and sd-serve stays on brew's python3, as an allow needs sudo. It is never upgraded here.

Delegates to: the pack's `bin/sd db`, `tailscale`.

### `satellite`

On a profile with a `.satellite`: writes `~/.config/sd/hub.json`, checks that the pack's `lib/sd_db`, which every caller runs, is the hub's build (`DIFFERS` names both values; `local-repo-sync/repo-sync.sh follow` moves the pack to the hub's pin, sd:3279), and installs the hub's `providers.yaml`. It passes the hub's tailnet IP (`tailscale ip -4`) as `--address`, and where codex is installed it holds the `sd-hub` permissions profile in `~/.codex/config.toml`: the sandbox's SOCKS5 proxy allows only the IP `hub.json` names, with no local binding (Codex checks the host, not the port; sd:10754). A local `sd.db` is `EXTRA` and stops the stage; a hub that does not answer is `SKIP`. On a satellite (a `.satellite` or a `hub.json`, and no hub agent in the profile), each hub-only job in `SD_HUB_ONLY_AGENTS` that is installed or loaded is `EXTRA` and stays. A satellite that holds the hub role (see "Hub failover") is `SKIP`. Where the profile's `.optional` does not name `jev` and Jev's kill switch does not read off, it is `DIFFERS` and `--apply` runs `jev off` (sd:11294). Installs no LaunchAgent.

Delegates to: `sd_db.satellite` from `$SD_PACK_ROOT/lib` under `SD_DB_PYTHON` (default: the pack's virtualenv).

### `bulkmove`

With `MACHINE_SETUP_BULK_NAS` set, on a satellite whose `~/repo-storage` (`MACHINE_SETUP_BULK_LOCAL`) still exists, moves it once to `repo-storage` on that share (sd:8242). When `sd.bulk_storage_root` already names the share folder, jobs write there, so it skips the copies and the switch but takes every guard below; a root that does not read refuses. Otherwise it quiesces instead of naming writers: it refuses while the share is unmounted, while the local and share folders are one folder or nest (compared by real path), while the lane root is inside the folder, or while the database shows an open build, draft or lane run of this host; it names each NAS file the copy replaces, copies while the jobs run, then takes and holds the cron lock of this host's loaded `build-dispatch`, `lane-run` and `night-build` jobs, so a slot that fires skips; a lock a run holds refuses and the run goes on, since no job is booted out. It checks for open runs again, copies what changed, and refuses while a checksum `rsync` dry run lists a file or `sd.bulk_storage_root` does not read back as the share folder. Only then it removes the folder, through one guard: the share check, the overlap check, the lane-root check and the open-run check again, an `rsync --ignore-existing` copy that never replaces a newer NAS file, and a checksum dry run that must list no file the NAS lacks. The locks end with the stage's shell, however it exits: no child the stage starts holds them. A satellite holding the hub role is `SKIP`. Each copy is bounded by `MACHINE_SETUP_BULK_COPY_SECS` (6 h); rsync resumes, so a rerun finishes a stopped copy. Once the folder is gone it reports `ok`.

Delegates to: `launchctl print`, `mount`, `perl`, `rsync`, the pack's `bin/sd` and `lib/sd_db`.

### `agents`

Install captured LaunchAgent plists, rendering `@LABEL@`, `@HOME@` and `@ROOT@`. While `~/.config/sd/hub.json` exists, each hub-only label in `SD_HUB_ONLY_AGENTS` is `SKIP`. The pack's `dashboard.sh install` owns `<prefix>.sd-dashboard`'s plist once it exists, so its bytes are never `DIFFERS` and `--force` leaves them; only whether launchd runs it is checked.

### `services`

Start docker services; for a `<folder> install` line, print the folder's `status` lines (each carries its drift word) and, on exit 3 or 1, run its `install`; any other exit is `FAILED` and installs nothing. Docker plays no part in those lines, and `doctor` and `candidates` read docker lines alone.

Delegates to: each `local-*/<name>.sh start`, or `status` and `install`.

### `macos`

Turn self-update off in installed apps that hold a TCC grant, set the screen saver idle time to 0 and App Store auto-update off on every profile (no manifest line; the App Store write needs sudo), then apply `defaults` settings.

Delegates to: `python3`.

### `tooling`

The `~/.config/shell/env.sh` block that reads the headless claude key of the account cswap made active (an old one-line export is `DIFFERS` and `--apply` turns it into the block; a line with its own value is a `WARN` by line number, sd:9905; a hand-written read by email alone, with no `-a`, is `DIFFERS` with the block printed to paste, sd:9940), herdr's agent integrations where herdr is installed (`herdr integration install` for claude and codex where their CLI is, and a reinstall of any installed one not `current`, as `MISSING` or `DIFFERS`; sd:11173), fnm node versions, each exact pin a managed checkout's `.node-version` names (`MISSING node 26.13.1 (fnm, pinned by <repo>/.node-version)`, and a `doctor` `WARN`; sd:10878), rtk hooks and rtk's `[hooks] suppress_hook_warning = true`, since rtk reads the guarded hook as missing (set in rtk's config, never by `rtk init -g`; sd:13212), a missing `claude` as `MISSING` naming the `claude-code@latest` cask (sd:4738), the plugins and skills of `.plugin` and `.skill`, the Claude Code HUD (claude-hud plugin, `local-statusline` as `statusLine`, a seeded display config when none exists, and in any config the speed readout off and the effort level on as `DIFFERS`, sd:13970), the `claude_settings.py` baseline merged into `~/.claude/settings.json` (with `checkout_guard.py`, the PreToolUse hook that refuses agent writes in the system and pack checkouts, sd:6001; and `aaif_guard.py`, which refuses writes to the AAIF and upstream protocol namespaces of `aaif-protected.json` plus the Drive IDs of `<config>/machine-setup/aaif-protected.json`, judging a push by its remote's owner, with the old `~/.claude/hooks` entry `STALE` and removed, sd:13952; and `readonly_guard.py`, which keeps Bash commands against the read-only targets of `<config>/machine-setup/readonly-targets.json` to reads, asking the operator before any other, sd:14690, sd:14740; a `CLAUDE_CODE_SHELL=/bin/bash` an older baseline wrote is removed as `STALE`, sd:6466; a bare `rtk hook claude` is guarded to skip rtk where `SD_BUILD_RUN` is set, so headless builders run without it, sd:9714; on the hub, the OTel env block that exports metrics and logs to `telemetry.sh endpoint`, prompts and tool details off, kept at the source's values, sd:6944) and its secret-read denies into opencode's `opencode.json` (adds missing entries only, after a backup), claude-mem's `CLAUDE_MEM_WORK_STATE_ENABLED` held at `"false"` where `~/.claude-mem/settings.json` exists (sd:5995), codex's `[otel]` table on the hub, at the same endpoint (sd:6944), the mailto handler, the global npm CLIs, the pack settings; node versions, the handler, the CLIs and the settings come from `.node`, `.mailto`, `.npm` and `.sdconfig`.

Delegates to: `fnm`, `npm`, `rtk`, `claude`, `opencode`, `duti`.

### `system`

UseLS, sudo grace period, firewall + stealth (needs sudo once), 700 on the credential dirs, `soft=yes` and `kloglevel=1` under `[default]` in `/etc/nsmb.conf` so a dead NAS SMB session cannot hang shutdown (adds missing keys after a dated backup, keeps every other line, a key set another way is `DIFFERS`; applies at the next mount, sd:4843), Spotlight privacy exclusions from `<profile>.spotlight`.

Delegates to: `plutil`, `PlistBuddy`, `launchctl`.

### `obsidian`

Report vault plugins vs `<profile>.obsidian` (report-only).

Delegates to: `python3`.

### `iterm2`

Point iTerm2 at the synced prefs folder in `<profile>.iterm2`.

## Stage notes

Most stages delegate to tools that already existed. This folder is mostly an
ordering and profile layer over them, not a reimplementation.

A remediation that fails prints `FAILED` and the run goes on to the next item
and stage. The run ends with the list of failures and exits 1. A failed step
skips the rest of its item: a failed backup skips the overwrite, a failed copy
skips the record and the launchd restart. `decommission` removes a plist only
once launchd holds no job under its label. With no usable profile it cannot
name the launch agents: it prints `FAILED`, still prints the sign-off list and
exits 1.

An option the script does not know (`--fail-on-drft`) stops the run with
`unknown option`, so a typo cannot turn a check into a no-op.

### Obsidian plugins

The vault gitignores `.obsidian/` (it holds the Local REST API TLS private
key), so installed community plugins do not travel with the vault.
`<profile>.obsidian` lists the expected plugin folder names; the `obsidian`
stage compares that against `$OBSIDIAN_VAULT/.obsidian/plugins` (unset skips
the stage) and reports `MISSING` and `extra` — it never
installs or removes, because community plugins are managed inside Obsidian
(Settings → Community plugins). The listing runs through PATH `python3`
(`MACHINE_SETUP_PYTHON` overrides) — Homebrew's, which holds Full Disk Access
on this machine where the plain shell does not. Not `/usr/bin/python3`: that
pin looked upgrade-proof, but macOS ignores user FDA grants for Xcode's
python under launchd (verified 2026-08-29 — bundle, inner binary, toggle,
TCC reset; all fail). The cost of Homebrew is that an upgrade moves the
Cellar path and silently drops the grant; the stage then reports
`SKIP vault not found or unreadable` and the fix is one FDA re-grant.

### iTerm2

iTerm2 keeps every setting — profiles, keymaps, colors — in one nested plist,
so per-key `defaults write` gets you nothing. iTerm2's own answer is a custom
prefs folder: point it at a synced directory and the whole plist travels with
the machine. `<profile>.iterm2` holds that single path; it is profile-scoped
because the Drive mount differs per machine, and `capture` refreshes it.

The stage writes only `PrefsCustomFolder` and `LoadPrefsFromCustomFolder`, and
refuses to write either unless the folder **already contains**
`com.googlecode.iterm2.plist` — repointing iTerm2 at an empty folder makes it
write fresh defaults there, and the synced settings are what get lost. On a new
machine that means waiting for Drive to sync before running the stage.

**Quit iTerm2 before `--apply`.** A running instance rewrites its plist on
quit and would overwrite both keys. The stage prints that reminder whenever it
is about to change something.

### Spotlight privacy exclusions

`<profile>.spotlight` lists the paths Spotlight must not index, one per line.
A leading `~` means this account's home, so the file serves any user name.
The `system` stage compares it with the live list and prints `ok`, `MISSING`
or `EXTRA` per path, so `status` counts the drift.

The live list is the `Exclusions` array in
`/System/Volumes/Data/.Spotlight-V100/VolumeConfiguration.plist`. System
Settings > Spotlight > Search Privacy edits the same list. Apple ships no CLI
for it, so the stage reads and edits the plist directly:

- Reading needs sudo. Without `--apply` the stage uses `sudo -n` and never
  prompts, so the nightly `status` run cannot hang on a password.
- Root also needs Full Disk Access for the calling terminal. Without it, sudo
  gets "Operation not permitted".
- When the read fails, the stage prints one `DEFER` line with the cause and
  the remedy, and the run goes on. `DEFER` is not a drift word, so a
  `status` run without a sudo ticket counts no Spotlight drift.
- `--apply` adds each missing path with `PlistBuddy`, then restarts mds once
  (`launchctl kickstart -k system/com.apple.metadata.mds`). mds reads the list
  at start, so an edit without the restart waits for the next boot. The stage
  then reads the list again and reports a path that is still absent.
- The stage never removes a path. A path the profile does not list is `EXTRA`;
  `capture` writes it into the profile, or you remove it in System Settings.
- A path with a quote or a backslash stays `MISSING` with a `SKIP` line:
  PlistBuddy parses its command string and mangles those characters. Add it
  in System Settings instead.
- The stage compares paths as written. `/tmp/x` does not match
  `/private/tmp/x`; write the form the live list holds.

`capture` writes the live list into `<profile>.spotlight`, with paths under
`$HOME` written as `~/...`. It leaves out entries `common.spotlight` holds.
`capture --additive` skips it: reading the list needs sudo, which the
unattended run does not have.
`MACHINE_SETUP_SPOTLIGHT_PLIST` points the stage at another plist. It exists
for the tests only.

### Dotfiles and tool configs

Dotfiles are **profile-scoped**, the same way every manifest is:
`dotfiles/<profile>/` wins, `dotfiles/common/` is the fallback for files that
are genuinely identical on every machine — `.gitignore_global`, for example.
`capture` writes into
`<profile>/`, and if the captured file turns out
to match `common/` byte for byte it drops the profile copy instead of leaving a
duplicate to go stale.

The directory used to be flat, which made `capture` a cross-machine hazard: one
machine's 158-line `.zshrc` would have overwritten another's 31-line one, and
nothing in the output would have said so.

`DOTFILES` also carries `~/.prism/.env` and `~/.gito/.env`, the provider
configuration for the two code-review wrappers (`local-prism`, `local-gito`).
They are `.env` files by name only: every key is a `${VAR}` reference into
`~/.config/shell/env.sh`, never a literal, so a new machine gets the model and
endpoint choices while the credentials stay in the one place they belong.

Two things had to give way for that:

- `capture_dotfiles`' credential scan counted `OPENAI_API_KEY=` as a hit
  regardless of the value. It now requires the value to start with something
  other than `$`, so an indirection passes and a literal is still refused.
  Verified both ways before the files were captured.
- A `.env` ignore rule in the config checkout, if it has one, shadows the
  captured copies silently. Re-include `dotfiles/**/.env` there.

`DOTFILES_PRIVATE` (`.prism/.env`, `.gito/.env`, `.ssh/config`, `.zshenv`,
`.aws/config`) installs 0600 instead of taking `cp`'s default mode — not
because they hold secrets, but because they sit where a secret would, and
`~/.gito/.env` was found world-readable once already.

`~/.aws/config` is in `dotfiles/common/`, profiles only. It is the one dotfile
a tool writes into: `aws login --profile <name>` adds a `login_session = <arn>`
line under the profile it signed in, naming the account and user the browser
picked. `dotfile_session_re` names those lines, and the stage compares,
records and captures the file without them, then carries them back under
their own sections when it overwrites. Without that, every login read as
DIFFERS and `--force` signed the machine out of every profile.
`~/.aws/credentials` is never tracked; a new machine signs in with
`aws login` and gets agent-profile keys by hand.

`~/.local/bin/sdm-login` signs StrongDM's `sdm` in when `sdm status` exits 9
(signed out), then prints `sdm status`; any other failure signs nothing in.
Only a profile with a copy gets it: start one from
`examples/dotfiles/work/.local/bin/sdm-login`. It reads the email from
`SDM_EMAIL`, exported or in `machine-setup.env` (`change-me` in the
example). A file under `.local/bin/` installs 0755 whatever mode its copy kept.

Where `sdm status` answers, the `tooling` stage adds to the `ports` of
`readonly-targets.json` on each `update` (`sdm_ports.py`) the local port
of every StrongDM resource whose name holds `prod` as a whole word (split
on `.`, `-`, `_`). Only `ports` changes, written atomically, and no port
is dropped: one sdm does not list may be listed by hand.
Signed out, no sdm, another exit or no prod row keeps the file as is, so
a bad read never shrinks the guard (sd:14800).

A file whose content matches but whose mode is not the one it installs
with (0600 or 0755) reads `DIFFERS … mode is not <mode>`, and `--apply`
sets the mode.

### Launch agents

`capture` copies this machine's own LaunchAgent plists (`<prefix>.*`, plus any
label glob in `MACHINE_SETUP_AGENT_GLOBS` and any installed label `<profile>.agent`
already names, excluding `<prefix>.cron.*` which `local-cron-jobs` owns) into `launchagents/` and lists their labels in
`<profile>.agent`; the `agents` stage installs and `launchctl bootstrap`s them
on a new machine. `<prefix>` is `$SYSTEM_TOOLS_LABEL_PREFIX`, default
`local.system-tools`. Each plist passes the same credential scan as dotfiles
before capture — one with a credential-shaped value is refused. A captured
plist embeds absolute paths; replace the home and checkout paths with `@HOME@`
and `@ROOT@` by hand so it transplants between machines, and the stage renders
them back.

A label that carries the machine's user name once hid a machine's agents from
a narrower glob, so `candidates agent` reported `0 on this machine` while two
were running. One `owned_agent_plists` helper now answers for both `capture`
and `candidates`, so they cannot drift apart.

No agent starts herdr: the first herdr client starts the server from a terminal, whose Full Disk Access then covers every session, across herdr upgrades (sd:6466).
A server launchd starts, as brew services' `homebrew.mxcl.herdr` does, is charged to herdr, whose grant each upgrade drops; the `agents` stage reports a loaded one as `DIFFERS`.
It never stops herdr itself; `brew services stop herdr` ends every herdr session, so the operator runs it.

### The sd hub and its satellites

One machine runs each profile.
`personal` is the sd hub: it holds the workflow database and serves it.
A profile with a `.satellite` file is a satellite of that hub.
The pack's `lib/sd_db` holds the server, its refusals and `hub.json` (`serve.py`, `hub.py`).

On the hub, `local.system-tools.sd-serve` runs the pack's `bin/sd db serve`, the tailnet listener on port 8769.
It starts as `/bin/bash -c '"$0" db serve; exit $?' <pack>/bin/sd`, so macOS charges its file access to Apple's bash, not to Homebrew python, whose grant each upgrade drops (sd:6427).
It admits only the untagged nodes of the node's owner, by `tailscale whois`, and carries no token.

1. Copy `examples/launchagents/local.system-tools.sd-serve.plist` to the config folder's `launchagents/`.
2. List `local.system-tools.sd-serve` in `personal.agent`.
3. Run `machine-setup.sh update agents --apply`. The agent loads in the operator's `gui/<uid>` domain.

- The plist names `@HOME@/repos/platypeeps/sd-workflow/bin/sd`; move the pack checkout, and edit and reload the plist.
- The plist sets `PATH`, because launchd's own `PATH` does not find `tailscale`.
  It starts with `~/.local/share/sd-serve/python/bin`, sd-serve's own python, which no brew upgrade moves (sd:6492); the sd stage puts it there only once the firewall allows it.
  A new one needs a firewall allow for its binary: the brew stage reports one it does not allow as `DIFFERS firewall does not allow <path>`.
- The server never creates a database. Under the wrong home it exits and names the path; `KeepAlive` retries every 30 seconds.
- The `sd` stage reports the label or the template `MISSING`, and a `~/.config/sd/hub.json` on the hub `EXTRA`.

On a satellite, put the hub's name in `<profile>.satellite`, then run `machine-setup.sh update satellite --apply`.
The stage writes `~/.config/sd/hub.json`, checks the pack's `sd_db` build against the hub's, and installs the hub's `providers.yaml`.
The satellite runs none of the hub's agents and jobs; `SD_HUB_ONLY_AGENTS` in `machine-setup.sh` lists them.
`build-dispatch` is not one: a satellite that hosts a lane runs its own, for its own lanes (sd:7932).

### Hub failover

When the hub dies, `machine-setup.sh promote` makes a satellite the hub (sd:4012).
The design in short (sd:3256): when the hub dies, every satellite stops,
since each sd verb needs the hub's database. Promotion joins parts that
already exist: it restores the newest verified snapshot it can reach, installs
the hub role's agents and jobs, and takes the hub's tailnet name. The recovery
point is set by where the snapshots are: hourly ones on the NAS give about an
hour; the restore itself takes about 10 seconds. A fence (`sd-db fence`) keeps
a returning old hub from writing, and each step leaves a marker so a stopped
run goes on from there.

The hub role is a state, not a profile.
A satellite holds it while it has no `hub.json`, has a local `sd.db`, and the pack's `sd-db fence` reads `holder`.
While it holds the role, the `sd`, `cron` and `agents` stages add the hub's agents and jobs (`SD_HUB_ONLY_AGENTS`, less the iCloud mirror and the NAS bulk copy `mirror-sync-nas`, which copy the hub's own folders, and `sd-preview-copy`, which refreshes the hub's preview dashboard, plus `build-dispatch`) on top of its own profile.
A plist comes from the config folder's `launchagents/`, else from `examples/launchagents/`; job files come from the satellite's own `cron-jobs/jobs/`.
The role is the sd services and backups and the builder jobs `night-build` and `build-dispatch` (sd:5986).
The `google-workspace-mcp` agent and its `workspace-mcp-watch` job are not in it: the work satellite runs them from its own profile, so the role neither adds nor stops them (sd:11919).
The hub's other host jobs, such as mail intake, briefs, home prep and HOA, do not move: they pause until the hub returns.

Get the standby ready, once:

1. On the hub, run `sd config set sd.hub_name <hub MagicDNS name>`: the name in every satellite's `hub.json`.
2. On the standby, write its own hub-role job files: `sd-db-backup`, `sd-db-backup-hourly` and `offsite-verify`.
   Write no `shadow-sync-hourly` of its own: the shared hourly job, with its lock retries, runs once the role is held; `hub-ready` reads `NOT-READY` for a host copy.
   Promotion needs that shared file. If the config folder's `cron-jobs/jobs/` lacks `shadow-sync-hourly.job`, first rename a `shadow-sync-nightly.job` there, which predates sd:13815, with `git -C <config> mv`, and change the hub profile's line to match; only with neither name there, copy `local-cron-jobs/examples/shadow-sync-hourly.job` in and `git -C <config> add` it.
   With both names there, remove the old file with `git -C <config> rm` and change its profile line to `shadow-sync-hourly`, unless the profile names that already: a rename would overwrite the new file, both would run the sync twice each hour, and a hub with no `shadow-sync-hourly` profile line runs no sync, as no role list seeds it there. `hub-ready` reads `NOT-READY` for the old name in any folder and names the step. Then commit the file and the profile line in one config commit and push it, on the machine that made the change: left uncommitted, the clone reads `DIFFERS` and the repos stage pulls no later config there (sd:14605), and unpushed, the standby never gets the file. Until that commit, an update that installs `shadow-sync-hourly` uninstalls a plist under the old name first (an `EXTRA` line), and installs nothing while that plist does not stop: the two never run together.
   The hourly job sets `SD_DB_BACKUP_HOURLY_DESTINATION` to a folder on this machine; the nightly job sets `SD_DB_BACKUP_DESTINATION` the same way.
   Both keep their NAS copy, one folder to one folder, run additive (`MIRROR_SYNC_ADDITIVE=1`), as the hub's are: the hourly job copies its own folder to the NAS's `sd-backups-hourly` with no pair list, and `mirrors-nas.conf` pairs the nightly `sd-backups` folder with the NAS's `sd-backups`; without the nightly copy, offsite-verify fails the promoted hub's nightly check after 36 h.
   Never pair a parent folder with the NAS share: a pass with `--delete` trims the share to the source and deletes its other folders. `hub-ready` reads `NOT-READY` for a NAS pair whose destination holds a folder its source lacks.
   Write the rest of the role's job files too: `night-build`, `needs-sweep-nightly` and `build-dispatch`.
   `runner-backup-nightly` runs `sd-db-backup`, `sd-preview-copy`, `mirror-sync-nas` and `offsite-verify` in order, manual since sd:13704; the role seeds it from its example, and it skips a step the cron stage does not want here, as `sd-preview-copy` and `mirror-sync-nas` on a standby: the stage records its wanted jobs in `~/.local/state/cron-jobs/wanted`, and with no record the runner runs every step that has a job file.
   Copy no login or secret from the hub: the logins wait for a promotion, and `hub-ready` does not test them.
   The work satellite's own workspace-mcp is no hub login: its profile runs it with both Google accounts, logged in there (sd:11933).
3. Set `OFFSITE_VERIFY_ROOT` in `<config>/mirror-sync/.env`: promote restores from its `sd-backups-hourly` and `sd-backups` folders.
4. Copy `local-cron-jobs/examples/doctor-gate-nightly.job` into the job folder of each machine that runs `lane-run`; it runs nightly.
   A copy named `doctor-gate-weekly.job` predates sd:13704: rename it and its profile line, never copy beside it, or the gate runs twice; `hub-ready` reads the old name's stamp until then.
   Until its record holds a pass under 26 hours old, that machine's `make check` runs every suite, not the change's scope.
   It runs `machine-setup.sh doctor gate`, which keeps the newest pass or failure in `~/.local/state/machine-setup/doctor-gate-last`.
   A slot timeout or a killed run writes nothing there.
5. Run `machine-setup.sh promote` (a dry run) or `status`, and read the `hub-ready` block.
   Each line reads `ok`, `--` (cannot be read now) or `NOT-READY`; it is not counted as drift.
   On a satellite with none of `sd-db-backup`, `sd-db-backup-hourly`, `offsite-verify` and `shadow-sync-hourly` (or its old name) outside the shared `cron-jobs/jobs/` (its host folder and any `CRON_JOBS_EXTRA_DIRS`), and no `SD_DB_BACKUP_HOURLY_DESTINATION` of its own (a default the shared job file falls back to is not one, sd:16208), `status` prints one `not a standby` line and checks nothing; `promote` still checks it all.
   - The gate line reads `ok` only for a pass under 8 days old; a failure, an older pass or no record is `NOT-READY`.
     A later try with no verdict adds "last try timed out" or "last try did not finish".
   - In `status`, the backup age line dates the newest dated folder that holds a manifest and a database (`sd.db` or `sd.db.zst`), by its name and its manifest's time.
     It checks nothing else, so a network share answers in seconds (sd:16205); a copy without its database is passed over (sd:16255).
     A compressed snapshot reads as old as the start of its UTC day.
   - In `promote`, the backup age line dates the snapshot `restore --newest` would restore: the newest that passes its checks, hashes included.
     The pack's `sd_db.backup.newest_restorable` picks it; a pack without it reads `--`, so update the pack.
     It reads `ok` while that snapshot's checkpoint is under 24 hours old.
     Older, it is `NOT-READY` while the hub answers, and `--` while the hub is down, since that snapshot is the best there is.
     A snapshot newer than this pack's schema is `NOT-READY` either way: `restore --newest` stops there, so update the pack.
     Its checks stop at 180 seconds and then read `--`.

Promote, once the hub is dead:

Stop the old hub first: power it off, or unload its `sd-serve` and lane agents.
If you cannot reach it, remove it in the Tailscale admin console.
This is the second guard: an old hub cut from the control plane already refuses, since its fence reads `unknown` (sd:4044).

1. Run `machine-setup.sh promote --apply` on the standby. Add `--from DIR` for another root, such as the hub's USB disk.
   One readable root with a snapshot is enough: a NAS root it cannot read reads `--`, and the report names it, since a newer snapshot there is not in the restore.
   With the NAS down, name both of the USB disk's roots, the nightly and the hourly one: the hourly root holds today's names, which the seed keeps the next hourly run from taking.
   It refuses while the hub answers, or while a `hub-ready` line reads `NOT-READY`.
2. It holds the lanes, moves `hub.json` to `hub.json.promoted-<UTC stamp>`, and runs `sd-db restore --newest` over the roots.
   It copies the restored snapshot into the hourly root, so the next hourly run does not reuse a name the NAS already holds.
3. It refuses while the restored database has no `sd.hub_name`: run `sd config set sd.hub_name <name>`, then run promote again.
4. If the dead node still holds the hub's tailnet name, it stops and prints the one console step.
   Stop that machine as above, rename or remove it in the Tailscale admin console, then run promote again.
5. It renames this node, installs the hub role, opens one session on its own `sd-serve` by the hub's name, and prints the loss report.
   If a NAS root still cannot be listed, the hub serves but the promotion pauses: the NAS copies refuse until `promote --apply` runs again with the NAS back.
   That rerun stays paused while an hourly snapshot taken here has a name the NAS holds for another snapshot; it names the folder to move aside.
6. Read the report. Enqueue each NULL-host repository's open pull requests again, then run `sd restore resume`.
7. Log in to each account its `accounts` block names, by hand on the standby: the work and personal Google accounts in workspace-mcp and Notion (sd:11928).
   Slack is not one: the work satellite keeps its own login (sd:12227); the block still names it, as this hub takes the Slack requests of a satellite with no login.
   The block repeats on every run until the marker goes.

A run that stops leaves `~/.local/state/sd/promote-intent`, which names the next step; `promote --apply` goes on from there.
`status` names the marker in its `hub-ready` block.

Rehearse it, on the standby:

- Run `machine-setup.sh promote --drill`. It runs promote's steps 1, 5, 6 and 9 against a throwaway home, `~/.local/state/sd/promote-drill`: the preflight, the restore of the newest snapshot, and one session on a loopback server.
  It prints each step's seconds, the total and the `accounts` block a promotion would need, and deletes the home, pass or fail. `hub.json`, launchd and Tailscale stay as they are.
- A drill killed before its cleanup leaves the home; `status` names it in its `hub-ready` block, and the next drill or `promote --undo` deletes it if it holds the drill's marker, `.sd-promote-drill`.
- `local-cron-jobs/examples/promote-drill-monthly.job` runs it on the 1st; a miss files a failure report.

Hand the role back to a personal machine:

1. On the standby, run `machine-setup.sh promote --undo --apply`.
   It holds the lanes, stops the hub role, writes the hand-back snapshot to the NAS hourly root, puts `hub.json` back and gives up the hub's tailnet name.
   From then on every `sd` command on the standby refuses, since `hub.json` sits beside the database: no write lands in records it will delete.
   It stops there, because the new hub does not serve the snapshot yet, and prints the next step.
2. On the repaired or new hub, make it a satellite (below), then run `promote --apply`: the hand-back snapshot is the newest in the NAS hourly root.
   Its hub profile stays as it is: the fence, not the profile, says it holds the role, and it installs the role's agents and jobs from its own lists.
3. On the standby, run `promote --undo --apply` again. It deletes nothing until the local fence reads `elsewhere`, a session on the hub's name answers, and that hub's newest restore names the hand-back snapshot and holds its checkpoint.
4. It then deletes the database files in `~/.local/share/sd/` and the snapshot folders `sd-db backup` wrote (they hold its `backup-manifest.json`) in the hub-role backup roots under `$HOME`, then each root left empty. It keeps anything else and lists it. It runs `update satellite --apply` and checks the stage's dry run.
5. Sign out of each account its report's `accounts` block names. The hand-back ends without them, so do it then:
   delete each Google account's `<address>.json` in `~/.google_workspace_mcp/credentials`, and clear Notion's authentication in Claude Code's `/mcp`.
   Keep a Google login this machine's own workspace-mcp used before the promotion: deleting it breaks that server (sd:11919).

A run that stops leaves `~/.local/state/sd/promote-undo`, which names the next step; `status` names it in its `hub-ready` block.
If the snapshot fails, the hub role starts again and nothing is deleted.

Make an old hub a satellite, so it can take the role back or rejoin:

1. Copy `~/.config/sd/hub.json` from any satellite. From then on every `sd` command there refuses (`HubConflict`), so nothing writes the stale database.
2. Move its `~/.local/share/sd/sd.db` to `sd.db.demoted-<date>`. It holds the writes after the last snapshot; copy any item or note back by hand.
   Until it takes the role back, the sd stage reads `DIFFERS ... demoted` and builds no database.
   To rejoin for good, give it a satellite profile: take the `SD_HUB_ONLY_AGENTS` labels out of `<profile>.agent` and `<profile>.cron`, add `<profile>.satellite`, then run `machine-setup.sh update --apply`.

Keep this order (sd:5986). Cut between the two steps, the machine writes nothing, and the sd stage names step 2.
In the old order, a cut after the move left neither file, and a nightly `update` built a fresh database that wrote.

Until then, the fence keeps a returning old hub from writing: its NAS copies and its `hub-pin` push refuse, and so does every local write through the pack's `sd_db` once the fence reads `elsewhere`.

### Drift alerts

`status` runs every stage in `STAGES` but `brew`, which has a block of its
own, and folds each one's divergence into a single count. It forces dry-run mode around those
stages, so `status --apply` stays read-only no matter what.

It used to run six of them, and the eight it skipped were exactly the ones
nothing else watched: for weeks all nine cron plists were stale and drift
reported 0. `repos` was the last one left out, for want of a read-only verb —
`list` printed the configured fleet without touching disk and `sync` clones.
`repo-sync check` was added for this, so every comparing stage is now in.

A stage reports divergence four ways: `DIFFERS`, `MISSING`, `STALE`, `ABSENT`,
a `defaults write` it would have made, or an `extra` line. A would-be action
alone does not count — `[dry-run] mas install <id>` looked like a note rather
than a finding, which is why every stage now names what is missing before
offering to fix it. `tests/test_status_drift.py` fails a `[dry-run]` line with
no drift word on it or above it. `status` checks taps, formulae and casks
in a brew block of its own.

`status --fail-on-drift` exits 1 when anything drifted. A cron job that runs
it as its last step, after `update --apply`, turns drift the update could not
fix into a failure report that Today shows; `local-cron-jobs/examples/` ships
no such job, so write one in the config folder. A clean machine stays silent.
In-place drift, a `DIFFERS` line such as a dotfile edited here, waits for a
person to pick a side, so it does not fail the run: it prints one
`SD_REPORT_ATTENTION: drift on <host>: <line>` line per finding, and the run
exits 0 when that is all the drift there is (sd:5064).

### Additive capture, unattended

`capture` is a **mirror**: it rebuilds each roster from live machine state and
`write_manifest` ends with `mv "$wm_new" "$wm_target"`, so an entry that is no
longer on this machine is written away. That is right for a human running it —
uninstalling a cask on purpose should propagate — and wrong for anything
unattended, because "this machine no longer has it" and "the roster should no
longer have it" are the same observation to `capture` and different facts to
everybody else. A laptop that has not run `mas` since a reinstall would quietly
delete eighteen App Store entries from every other machine's profile.

`capture --additive` makes the two cases different. It writes a roster entry
that appeared and **refuses to write one away**: a removal is named on stdout,
the manifest is left alone, and the run exits `3`. A cron job that leaves
`<profile>.cron` because this host's job folder, the config folder's
`common.cron` or the repository's now declares it is no removal: a rebuild
still installs it, so the roster is written without it (sd:15939). The
declaring file must be committed as it is on disk and that committed file must
name the job, or a rebuild from `HEAD` would lose it: until then the entry is
held, and its line names the file and what is wrong with it. Both are read
again before the commit. A config folder in no checkout has no `HEAD`, so there
the file on disk has to name the job. A job in none of those is held. It also skips the stages that
copy file *content* — dotfiles, macOS defaults, iTerm2, and the launch-agent
plist copy — where "additive" has no meaning; a file is replaced or it is not.
So additive mode is rosters only, by construction. It skips the Spotlight
list too, a roster that only sudo can read.

That is what makes an unattended write defensible. `profile-autocapture.sh`
wraps it:

    sh profile-autocapture.sh

It runs `capture --apply --additive` against the profile directory
(`$SYSTEM_TOOLS_CONFIG/machine-setup/profiles` by default) and exits with
capture's code. When the config folder is a git checkout, `profile_commit.py`
then commits the roster files that capture changed (sd:13556). It stages those
files alone, never `git add -A`. It skips a file edited before the run, a file
that lost an entry `HEAD` had, by the same rule, and the whole commit when the
index already holds staged changes or a merge is open. It pushes nothing. A
failed commit exits `1`. A roster write the job does not commit, for any of those reasons,
a failed commit or a failed capture, it undoes: back to `HEAD`'s copy, or
removed when new. Left in place, the next run would read it as a person's
edit and never commit that roster again. A run that cannot list the edits
made before it captures nothing and exits `1`.

The job commits or undoes a file only when capture wrote it this run, it
was clean before, and it still holds the bytes capture wrote: capture
names each roster it writes, with the git blob hash and the names other
files declare, in the file `MACHINE_SETUP_CAPTURE_LOG` names (sd:13554). A file someone saves or edits
while capture runs is never committed, restored or removed.

Capture's exit `3` means a removal was held. The roster keeps the entry,
so nothing is lost: the job prints one
`SD_REPORT_ATTENTION: held removal on <host>: <manifest>: <entries>` line
per held manifest and exits `0`. An entry disappearing from a machine is
either a deliberate uninstall worth one `capture --apply` by hand, or a
machine that has broken; either way a person rules on it from Reports. The
same held set prints the same line each night, so it stays one open report;
a changed set opens a new one. Each new set used to fail the nightly
(sd:13949). A held exit whose output names no manifest still exits `3`.

### Unattended sudo

A cask whose installer calls sudo, and a repair command that needs root,
stop an unattended run: it has no terminal for the password. Two steps fix
that. The operator does both by hand on **each machine**: the hub, each
satellite and each setup-only machine. machine-setup writes neither: it
never touches `/etc` or the Keychain.

1. The askpass item. Store the admin password in the login Keychain:

       security add-generic-password -a "$(id -un)" -s machine-setup-sudo \
         -T /usr/bin/security -w

   It asks for the password twice. The weekly `upgrade-report` then
   upgrades the casks that need sudo, and only when no terminal is
   attached. `brew info --json=v2 --installed --cask` names them: a pkg
   installer or a pkgutil uninstall, such as `zoom`, a kext, any uninstall
   `delete`, which brew always runs under sudo, such as `sdm`'s socket
   (sd:8101), or a file put or an `rmdir` outside the brew prefix, `$HOME`
   and `/Applications`, such as `docker-desktop`'s `/usr/local/bin` links
   (sd:6927) and `dropbox`'s helper folder (sd:7248). A cask the rule
   misses, such as an app bundle another updater left owned by root,
   goes in the optional `MACHINE_SETUP_SUDO_CASKS` in
   `machine-setup.env`, which adds to that set. It sets
   `SUDO_ASKPASS` to `sudo-askpass.sh`, which prints the item's
   password to sudo. Each App Store upgrade needs root too, so it runs
   as `sudo -A mas upgrade <id>` with the same askpass. Without the item,
   the cask or app stays a "needs sudo" finding, as before.
2. The repair drop-in. Write `machine-setup-repairs.sudoers.example`
   with this machine's admin account for `change-me` and its brew prefix
   for `HOMEBREW_PREFIX` (`/opt/homebrew`, or `/usr/local` on an Intel
   Mac), then check it and install it:

       sed -e "s/change-me/$(id -un)/" -e "s|HOMEBREW_PREFIX|$(brew --prefix)|" \
         machine-setup-repairs.sudoers.example > /tmp/machine-setup-repairs
       sudo visudo -cf /tmp/machine-setup-repairs
       sudo install -m 440 -o root -g wheel /tmp/machine-setup-repairs \
         /etc/sudoers.d/machine-setup-repairs

   Each line allows one command with its exact arguments
   (`launchctl kickstart -k system/<label>` for each brew tailscale
   label, `pfctl -sr`, the App Store `AutoUpdate` write) and nothing
   else.
   The three `socketfilterfw` lines take any mosh version in the Cellar:
   each mosh upgrade is a new unsigned `mosh-server`, which the firewall
   drops. The brew stage, and the upgrade sweep after it moves mosh
   (sd:14144), sign it ad hoc and add its rule again under `--apply`
   (sd:6538). Reinstall the drop-in to pick them up.
   On a Mac whose managed profile holds the firewall, `socketfilterfw`
   refuses each change, and the run counts no failed step (sd:16171).
   macOS still takes the rule from its own prompt, so after each mosh
   upgrade the run prints two `MANAGED` steps until the firewall lists the
   new path (sd:16196): connect once with mosh from another machine, then
   click Allow on the upgraded Mac's screen or through a screen share.
   Until the click the mosh client hangs; SSH still works.
   For sd-serve's python the `MANAGED` line names the path IT must allow.

`doctor` checks both on each machine. A missing item or drop-in is a
`WARN` that prints the whole command to paste, not a failure: the three
steps above on one line, with `$(id -un)` and `$(brew --prefix)` left for
the shell it is pasted into. So is a drop-in without both password-free
`/bin/launchctl kickstart -k` lines, `system/sh.brew.tailscale` and
`system/homebrew.mxcl.tailscale`: the brew stage restarts a stale
tailscaled through launchd, never a root brew (sd:13549). So is a
drop-in with no password-free `/usr/bin/pkill -TERM -x fseventsd`, the
TERM that `local-fseventsd` sends (sd:8598): one installed before that
line. Until a drop-in has the kickstart line, the brew stage restarts
through its old `brew services restart tailscale` line and prints a
`WARN` to reinstall it; doctor warns on that line until both are there.
Doctor reads the listing with `sudo -n`; it never prompts.

A step that needs sudo and gets none is deferred, not failed: the run
prints `DEFER   needs sudo: <command>` and repeats every one at the end
under `Run these, then re-run:`. Each line there is a command to paste,
never a description of the step (sd:8609); the `MISSING` or `DIFFERS`
line above it carries the why. One exception: a Spotlight read that
could not run defers its remedy, which can be a Full Disk Access grant
with no command at all. Each line also stands on its own: the
`/etc/nsmb.conf` step and the two sudoers drop-ins carry their file's
content inside the command, so a line pasted days later reads nothing a
run left behind in a temporary folder.

## Profiles and candidates

- `profiles` lists the supported profile names and marks the one recorded on
  this machine.
- `candidates [kind]` covers what no package manager answers: there is no
  package manager to ask what services, cron jobs or launch agents a machine
  *could* run, so each is discovered instead. `+` means the profile already
  lists it, `.` means it is available and unlisted. Read-only in every kind —
  `--apply` changes nothing, because which of these to run is a decision.

  | Kind | Discovered from | Filed by |
  | --- | --- | --- |
  | `service` | `local-*/` folders whose entrypoint has a `start)` arm that mentions docker | hand-editing `<profile>.service` |
  | `cron` | `local-cron-jobs/cron-jobs.sh list` | hand-editing `<profile>.cron` |
  | `agent` | `~/Library/LaunchAgents/<prefix>.*` and `MACHINE_SETUP_AGENT_GLOBS` (minus `<prefix>.cron.*`) | `capture --apply` |

  The `service` listing also prints each folder's published host ports and
  flags two kinds of trouble. `CLASH` is theory — two candidates want the same
  port, so at most one may be listed in a profile. `BUSY` is fact — something
  on this machine is already listening, so the container will fail to bind
  (a running service is not listed for a port its own container publishes),
  and the holder is often nothing in this repo (OpenWhispr and Miyo each
  bundle a qdrant; other projects run postgres containers). Listeners come
  from one `lsof` scan for the whole table, and each port reads `LISTEN`,
  `CLEAR` or `UNKNOWN`: a missing `lsof`, or one that reports an error, clears
  no port. lsof shows only this user's sockets, so `netstat` is read too: a
  port it lists as listening that lsof did not name (root's launchd and
  tailscaled hold several) is `UNKNOWN`, and without a readable macOS
  `netstat` no port is `CLEAR`. Ports are read
  from `docker run -p` flags, compose `ports:` lists, and the defaults of
  `${..._PORT:-N}` overrides, with an exported override winning so `BUSY`
  reflects what would really be bound. Both the folder
  list and the port list are read from the files on every run rather than kept
  as tables in the script — a hand-maintained copy is what goes stale when a
  service is added. Container names that differ from the folder suffix
  (`local-milvus` → `zilliz`) come from `container_for()`, the same mapping the
  `services` stage uses. A service with several containers
  (`local-telemetry`) counts as running only while all of them are up.
  The same `docker ps` also prints a `DOCKER` line (`read: N running`, or
  `unknown:` with a fixed reason) and one tab-separated `CONTAINER` line per
  running container: name, image, status, compose project, working
  directory and mounts. The dashboard's Health > Containers reads them
  (sd:5840).

## macOS settings

The `macos` stage applies `defaults` writes. Only keys **listed in a manifest**
are ever touched or captured — whole-domain exports rot across macOS releases
and some domains (Safari, AddressBook) are TCC-blocked and read back empty, so
curating the key list by hand is the only honest version. `capture` refreshes
the values of listed keys and never invents new ones. Changes need the
affected app restarted; after a real write the stage prints the `killall` line.

The stage also turns self-update off in every installed cask with
`auto_updates true` whose app documents a switch, whatever the profile says
(sd:3062). The weekly `upgrade-report` runs `brew upgrade --cask --greedy`, so
brew is the one updater. Both machines change together, and the macOS privacy
(TCC) grants an update drops are re-granted in one sitting. Sparkle apps get
`SUEnableAutomaticChecks` and `SUAutomaticallyUpdate` false in their defaults
domain. Claude desktop gets `disableAutoUpdates` true. VS Code gets `update.mode`
`none`, Zed `auto_update` false, and Docker Desktop `AutoDownloadUpdates` false,
each in its own settings file after a backup. A JSON file with comments keeps
them; a key it already sets with comments around it is `DIFFERS` and left for
a hand. The rows, and the casks left on for want of a documented switch, are in
`self_update_rows` in `stages/macos.sh`; an app that is not installed is
skipped. Updater agents are never deleted to stop an app.

Google Chrome and Slack are the exception (sd:7058): their own updaters stay on
and brew no longer upgrades them. Both are root-owned in `/Applications`, which
the operator keeps, so brew's upgrade needs sudo for them. The `--greedy` sweep
names the outdated casks without them, and the askpass sweep and the outdated
report leave them out. `BREW_SKIPPED_CASKS` in `machine-setup.sh` is the one
list.

A formula or cask whose build fails is named with its first `Error:` line in
the report, as `build failure`; only a sudo refusal reads `needs sudo` (sd:7056).

## Standalone applications

`capture` records what is in `/Applications` with **no App Store receipt and
no Homebrew management** in `<profile>.app`, so a new machine at least gets a
list. Classification is authoritative, not name-guessing: MAS receipts, the
installed casks' artifact lists, pkg-based casks by token, `com.apple.*` and
Google Drive shortcut bundles excluded. To hand one to Homebrew, run
`brew install --cask --adopt <token>`: it adopts the install in place.
`MACHINE_SETUP_APPLICATIONS_DIR` points the scan at another folder. It exists
for the tests only.

## Tailscale

The brew stage installs the tailscale formula, but nothing starts its
daemon: it must run as root. On a new machine, run:

```sh
sudo brew services start tailscale
sudo tailscale up --ssh --accept-routes --advertise-exit-node
```

Never the App Store app or the tailscale-app cask: sandboxed GUI builds
refuse to run the SSH server. Then, in the admin console, approve the
advertised `0.0.0.0/0` and `::/0` routes, and add an `ssh` block to the
ACL, or every Tailscale SSH connection is refused. The sd stage prints
both commands while tailscale is not running.

## Secrets

The ~40 live API keys (`OPENAI_API_KEY`, `GITHUB_PERSONAL_ACCESS_TOKEN`,
`HF_TOKEN`, …) live in **`~/.config/shell/env.sh`**, mode 600, and are
**never captured**. Committing that file would publish all of them.
`~/.bash_profile` sources it and is denylisted too, for the same reason.

They used to sit inline in `~/.bash_profile`, which only login shells read.
launchd starts jobs from launchd, so every cron job ran with `PATH` and `HOME`
and nothing else, and any MCP server authenticating by `${VAR}` resolved empty
inside it — proven with a LaunchAgent probe: all four credential-bearing
servers reported `EMPTY` before the split and `SET` after.
`local-cron-jobs/cron-jobs.sh` sources the same file, so the two worlds cannot
drift.

A headless builder's shell, one with `SD_BUILD_RUN` set, does not load it: the
`shell` stage guards the command that sources `env.sh` in `~/.bash_profile`, and
the `dotfiles` stage does so in `~/.zshenv`, after a backup (sd:15150). `env.sh`
itself stays as it is, because the dispatcher needs it. The captured `.zshenv`
may stay unguarded: the stage installs and compares it in its guarded form, and
`capture` forks no shared copy for the guard alone.

`shell-env.example` tracks the variable **names** (values `change-me`), so a
new machine gets the list without the secrets. This folder ships a generic
list; `doctor` reads `$SYSTEM_TOOLS_CONFIG/machine-setup/shell-env.example`
instead when it exists, so the operator's own list stays private. `doctor` reports the file's
presence and mode, and which names in the example this machine has not set.

**An empty value is fine and doctor stays quiet about it.** The names are
deliberately the same on every machine so the file diffs cleanly, so a machine
with no business holding a given credential keeps the name with nothing after
the `=`. That is a statement, not an unfinished edit: it needs no value, no
entry here, and no removal. The only thing `doctor` asks you to write down is a
name carrying a **real value** that `shell-env.example` does not list — the one
case where a rebuild would come up short.

Every captured dotfile is re-scanned for credential shapes immediately before
it is copied. A file that matches is refused with a count, so a key pasted into
`.zshrc` next year cannot reach the repo through `capture`.

The scan matches four shapes: keyword assignments (`API_KEY=…`), high-entropy
assignment values, **colon-shaped secret keys** (`"github_personal_access_token":
"…"`), and **known provider token prefixes** anywhere on the line (`ghp_`,
`github_pat_`, `xoxb-`, `sk-`, `AKIA`, `AIza`, `glpat-`). The last two were
added after the first two were found to be blind to JSON and YAML: they all
require an `=`, so a live `ghp_` token sitting in a JSON config scored zero.
`~/.config/zed/settings.json` is exactly that case and is why it is **not** in
the captured list — Zed stores an MCP token inline, so the scan refuses it.

Per-service secrets keep the repo's pattern: a committed `.env.example` in the
folder, and the filled `.env` in `$SYSTEM_TOOLS_CONFIG/<tool>/`. This script
does not manage them — `doctor` lists which folders still lack a filled `.env`
on this machine, and
`local-scan-for-secrets` handles auditing and rotation.

## Gotchas

- `dotfiles` **never overwrites** an existing file. If the machine and the repo
  disagree it prints `DIFFERS` and stops; decide which is right, then `capture`.
  A file this machine holds and no profile does reports `not captured for
  <profile> yet`: `capture` there fills it in. One neither holds prints nothing.
- `prompts` **never overwrites** a managed block that was edited in place: it
  reports `DIFFERS` and skips, so a `/memory` edit to `~/.claude/CLAUDE.md`
  survives a provisioning run. Keep the edit with `agent-prompt.sh capture
  --apply`, or discard it with `refresh --force`.
- `.service` is not auto-captured. Which services a machine *should* run is a
  decision, not an observation — edit `<profile>.service` by hand.
  `candidates service` lists what there is to choose from.
- `candidates` reports a service as `stopped` whenever no container by the
  expected name is up. That is a statement about this machine right now, not
  about whether the profile is satisfied — `update services` is what starts
  the missing ones.
- `status` compares against `brew list --formula`, not `brew leaves`: a manifest
  entry can be installed as another formula's dependency (`ripgrep` is here) and
  `leaves` omits those, which reported them as missing when they were present.
  Extras are compared against `leaves --installed-on-request`, since the full
  list would name every transitive dependency and plain `leaves` names a
  build-only one; `capture` reads the same list (sd:5049).
- Tap-qualified entries (`openclaw/tap/goplaces`) are listed by their bare name;
  both the install check and the drift report normalize before comparing.
- `capture` writes only what `common` does not already provide, so profile files
  stay small and the baseline stays in one place.
- **A copied file that differs is judged, not guessed at.** `dotfiles`, `envs`
  and `agents` copy a file into place, and `cmp` alone cannot say which side
  moved — so every one of them used to assume the machine had, and printed
  "review, then `capture`". That is backwards after a pull: #160 rewrote a
  comment in `.zshrc` and #161 added an alias to `.bash_aliases`, and capturing
  either would have written this machine's older text back over them.
  `machine-setup` now records the hash of what it installed, under
  `$MACHINE_SETUP_STATE/installed/`, and reads three states out of it:

  | marker | meaning | `update --apply` |
  |---|---|---|
  | `STALE` | machine still matches the record — the repo moved | refreshes it, keeping a dated copy in `backups/<host>/` |
  | `DIFFERS` | machine no longer matches the record — edited here | leaves it; `capture --apply` to keep the edit, `--force` to discard it |
  | `DIFFERS` (no record) | nothing recorded says which moved | leaves it, and says so rather than guessing; `--force` overwrites it, keeping a dated copy in `backups/<host>/` (`dotfiles` and `agents`) |

  A record is written whenever the file is installed **and** whenever the two
  already agree under `--apply`, so an existing machine seeds itself instead of
  sitting at "no record" forever. Dry runs never write state.

  `envs` is the exception that proves the rule: a live `.env` holds credentials
  the committed template omits, so it is never overwritten. The hash recorded
  there is the **template's**, `STALE` means the template gained or changed a
  key, and `--apply` appends only the keys the live file lacks — a key it
  already has keeps its value.
- `capture --apply` **refuses from a checkout behind its upstream**, listing the
  commits it is missing. It fetches first (the local `origin/main` ref is as
  stale as the checkout holding it; an unreachable remote says so and falls back
  to the ref on disk). `capture` is the only verb that writes tracked files from
  machine state, and it rewrites manifests wholesale — the commits a stale
  checkout has not seen are often the ones that changed those very files, which
  is how #141 and #142 happened. `--stale-ok` writes anyway; a dry run only
  warns.
- `capture` regenerates each manifest, but carries the **leading comment block**
  across: everything above the first entry survives, the generated header is
  reprinted. A profile's `.cron` file may hold no entries at all, only a note
  about common cron jobs that machine does not want, and a capture used to
  erase it. Comments *between* entries are still lost; once the
  entry list is regenerated there is nothing to anchor them to. Notes no machine
  can invalidate belong in `common.<kind>`, which `capture` never writes.
- App Store apps are matched on numeric id, never name: names carry spaces and
  the version column changes on every update. `capture` strips that column so
  routine app updates do not produce diff noise.
- `.mas` entries can be enormous — Xcode alone is multiple GB. `common.mas` is
  empty by design; put App Store apps in the profile that actually wants them.
- `mas` is in `common.brew`, since the `appstore` stage cannot run without it.
  The stage reports `mas MISSING` and continues rather than failing the run.
- Shell functions share globals. A stage must not use `want` or `s` as a local:
  those are `do_stages`' filter and loop variables, and clobbering `want` made
  running one stage alone execute every later stage too.
- Under `set -e`, a comment-only profile file made `grep -v` exit 1 and abort
  a piped profile loop — everything after the
  empty file was silently mislabeled unassigned. All profile reads go through
  `profile_entries()`, which ends in `|| :`.
- BSD sed has no `\|` alternation; the GNU-ism silently matches nothing.
