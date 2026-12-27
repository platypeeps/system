# local-machine-setup

Provision and maintain several machines from a named profile. Answers three
questions: *set up a new machine*, *bring this machine up to date*, and *push a
change I made on this machine back into its profile*.

This page is the guide. [REFERENCE.md](REFERENCE.md) holds every verb, profile
kind and stage in detail, plus the sd hub, hub failover, drift alerts,
unattended sudo and secrets.

## Before you start

- macOS with the Command Line Tools and Homebrew.
- The sd command pack (`platypeeps/sd-workflow`) for the `sd`, `satellite`
  and `repos` stages and for the tests; see the repository README.
- A config folder with your profiles (below).

## Usage

```sh
./machine-setup.sh setup laptop        # provision a new machine (DRY RUN)
./machine-setup.sh setup laptop --apply
./machine-setup.sh update              # re-run stages for the recorded profile
./machine-setup.sh update brew --apply # one stage only
./machine-setup.sh capture --apply     # machine state -> profile
./machine-setup.sh status              # drift: profile wants vs machine has
./machine-setup.sh candidates              # what this machine COULD run, unlisted
./machine-setup.sh candidates service      # one kind: service, cron or agent
./machine-setup.sh profiles            # list the supported profile names
./machine-setup.sh doctor [sd|gate]    # sanity checks (REFERENCE.md, Verbs)
./machine-setup.sh test                # unittest suite in tests/
./machine-setup.sh upgrade --apply     # brew, mas and rustup upgrades
./machine-setup.sh upgrade-report      # upgrade + report summary (cron: weekly)
./machine-setup.sh decommission        # retire this machine
./machine-setup.sh promote --apply     # make this satellite the sd hub
```

**Everything is a dry run without `--apply`.** That is the default on purpose:
this script installs packages, loads launch agents and starts containers, so an
unfamiliar machine should be inspected before it is touched.

The chosen profile is recorded in `~/.config/machine-setup/profile`, so `update`
and `capture` need no argument after the first `setup`.

The weekly `upgrade-report` owns every package and app upgrade (sd:3062); see
REFERENCE.md, "The weekly upgrade".

## Configuration

Nothing machine-specific is committed here. The profiles, dotfiles, `.env`
templates and LaunchAgent templates live in the operator's config folder:

```
$SYSTEM_TOOLS_CONFIG/machine-setup/     # default ~/.config/system/machine-setup
  profiles/        common.<kind> and <profile>.<kind> manifests
  dotfiles/        common/ and <profile>/ trees, copied into $HOME
  envs/            common/ and <profile>/ <folder>.env templates
  launchagents/    <label>.plist templates
  machine-setup.env    optional, sourced first
  shell-env.example    optional, doctor's list of shell variable names
  decommission.txt   optional, appended to that verb
  readonly-targets.json   optional, targets agents may only read
```

`SYSTEM_TOOLS_CONFIG` defaults to `${XDG_CONFIG_HOME:-~/.config}/system`.
`MACHINE_SETUP_PROFILE_DIR`, `MACHINE_SETUP_DOTFILE_DIR`,
`MACHINE_SETUP_ENV_DIR` and `MACHINE_SETUP_AGENT_DIR` override one folder each.
A verb that needs the profiles and finds no profile directory exits 1, naming
the path it looked in.

Start from the shipped examples:

```sh
mkdir -p ~/.config/system/machine-setup
cp -R local-machine-setup/examples/. ~/.config/system/machine-setup/
```

`machine-setup.env.example` lists the optional settings:
`MACHINE_SETUP_SSH_KEYS`, `MACHINE_SETUP_AGENT_GLOBS`,
`MACHINE_SETUP_PLACEHOLDER_EXPECTED` and `MACHINE_SETUP_PROFILES`. Copy it to
`machine-setup.env` in the config folder. An exported value wins over the
file, an empty one too, as for every tool's `.env`. The obsidian stage reads
`OBSIDIAN_VAULT`, and every tool `SYSTEM_TOOLS_LABEL_PREFIX`, from
`<config>/shared.env`.

### Read-only targets

`readonly_guard.py`, a PreToolUse hook the `tooling` stage wires for
Claude Code's Bash tool, keeps agent commands against the targets in
`readonly-targets.json` to reads; copy
`readonly-targets.json.example` and list kube context names or globs,
host globs, local ports and AWS CLI profile names or globs
(`aws_profiles`). On such a target kubectl runs only its read
verbs and reads no secret, helm runs only list, status, get and history
(`get` of values, notes or metadata), curl, wget and httpie send only GET or HEAD,
through no proxy or route to such a target, and database clients do not
run. While the file lists a context, kubectl or helm with a target the
guard cannot resolve is refused, as is one in a command that also changes
the kubeconfig, and `kubectl config view --raw`. The guard fails closed
on text it does not parse: a line that runs a database client and names a
listed host or port anywhere, or reaches a listed default port, is
refused; so is an HTTP client line that names one beside any write sign
(`-X POST`, `-d`, `--data*`, an array or unquoted expansion, a runner).
Runners (`xargs`, `find -exec`, `parallel`, `watch`) have their inner
command judged; an interpreter (`python -c`, `node -e`, `source`) that
names a guarded program is refused. A refusal asks the operator
(`permissionDecision` `ask`) rather than denying: the operator sees the
command and its target and decides each one (sd:14740); so does a
broken file. One ask holds every refusal on the line and names every
listed target the command may reach; where the guard cannot tell the
target, it lists every listed context, or every listed host and port.
A context or host that a glob lists shows by its own name when the
command holds it; a name from the environment is never printed.
On a listed profile `aws` runs only an operation whose name says it reads
(`describe-`, `list-`, `get-`, `head-`, `batch-get-`, `lookup-`,
`search-`, `wait`, `help`, and `s3 ls`, `logs tail`, `logs
filter-log-events`, `dynamodb scan` and `query`, `sso login` and
`logout`); any other operation asks, and so does a read whose name says
it prints a secret (`get-secret-value`, a password, a token, credentials,
an API key) or an ssm parameter read with `--with-decryption` (sd:15961).
An option counts by any prefix the CLI takes for it (`--with-decr`,
`--prof`).
The profile is each one `--profile` names, else `AWS_PROFILE`,
`AWS_DEFAULT_PROFILE` or `default`; a read passes on every profile. Those
names count as the aws process sees them: the run's own prefix
(`AWS_PROFILE=x aws`), a plain `export` that opens the line and the
session's value are certain; past those, every value the line gives the
name is judged beside the session's, and an `unset`, a sourced file or
another mention without a value asks. On a line that computes a word (`$x`,
`$(...)`, a backtick) only a read passes, with its service and operation
written out; a write asks there on any profile. The
guard does not read a profile a wrapper sets (`aws-vault`), keys in the
environment, or a secret a plain read prints under another name (a
function's environment, user data). Add the key only once this machine's
checkout holds the guard that reads it: an older guard asks on every
guarded command while the file holds a key it does not know.
A machine without the file is not guarded. Not covered: MCP tools,
codex and opencode (no hook), and scripts or Makefiles the command runs.
It catches an agent's mistakes; it is not a security boundary: a
command built to hide its target (a heredoc, process substitution, an
encoded API path) can pass (sd:14690).

The config folder can be a git clone of a private repository: see
REFERENCE.md, "The config folder as a clone".

## Profiles

A profile is any `<name>` with a `<name>.<kind>` file in `profiles/`;
`profiles` lists them. `MACHINE_SETUP_PROFILES` names them explicitly instead.
They layer — `common.<kind>` applies to every machine, `<profile>.<kind>` adds
to it. A profile with only one file is therefore almost exactly `common`.
A `!name` line in `<profile>.<kind>` drops the entry `common.<kind>` lists as
`name`, or as `<tap>/name`; an entry's name is its first word, and a `.release`
entry's is its first bin. `capture` keeps `!` lines. A formula still installed
under one is `extra` in `status`. A plugin or skill a `!` line names is
`EXTRA` too, and `update tooling --apply` removes it.

Each kind is one file, `<name>.<kind>`; REFERENCE.md, "Profile kinds", says
what each line holds.

| Kind | Contents |
| --- | --- |
| `.tap` | Homebrew taps |
| `.brew` | formulae |
| `.cask` | casks |
| `.mas` | Mac App Store apps, as `<id> <name>` |
| `.macos` | `defaults` settings |
| `.app` | standalone apps (informational) |
| `.service` | `local-*` docker services to run, or tools to install |
| `.cron` | `local-cron-jobs` job names |
| `.optional` | opt-in tools: `jev`, `claude-mem` |
| `.spotlight` | Spotlight privacy exclusions |
| `.satellite` | the sd hub this satellite reaches |
| `.node` | node majors for fnm |
| `.release` | tools from GitHub release archives |
| `.unity` | Unity editor modules |
| `.npm` | global npm CLIs |
| `.plugin` | Claude Code plugins, as `<plugin>@<marketplace> <source>` |
| `.skill` | global agent skills, as `<skill> <source>` (`aws:<profile>` for AWS) |
| `.sdconfig` | per-machine pack settings |
| `.mailto` | the app that answers mailto: links |

A new machine's profile is best captured on that machine; guessing it from
another machine would be fiction.

## Stages

Run in order. Pass one as the second argument to run it alone:
`brew`, `release`, `appstore`, `bin`, `dotfiles`, `envs`, `prompts`,
`repos`, `tmpdisk`, `cron`, `sd`, `satellite`, `bulkmove`, `agents`,
`services`, `macos`, `tooling`, `system`, `obsidian`, `iterm2`.

The code of each stage sits in `stages/<stage>.sh`, each larger verb in
`verbs/<verb>.sh`, and shared helpers in `helpers/`; `machine-setup.sh`
holds the globals, sources them in its `MS_PARTS` order, and dispatches.

Most stages delegate to tools that already existed. This folder is mostly an
ordering and profile layer over them, not a reimplementation.

A remediation that fails prints `FAILED` and the run goes on; the run ends
with the list of failures and exits 1. REFERENCE.md, "Stages", says what each
stage checks and fixes.
