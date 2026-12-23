# local-secrets

One reader for every secret a tool uses, one list of them, and its checks
(sd:11312). Design: `docs/work/archive/2026-11/2026-11-30-secrets-one-reader/design.md`.

A tool's `.env` holds a reference, not a value:

```sh
NTFY_TOKEN=@secret:notify-ntfy-token
```

`st_source_env` (`lib/config.sh`) and `read_env` (`lib/system_tools_config.py`)
resolve it through `st_secret`, the one reader. A value that is exported
still wins, as for any `.env` value. A reference that does not resolve
fails, naming the variable and both remedies: export it, or store the item
and list it in the registry.

A reference keeps the three rules a plain value has:

- An exported value wins, an empty one too, in the shell and in Python;
  its reference is then never read.
- No value reaches a trace: `st_secret` turns `set -x` off for the read,
  the service account token included, and puts it back.
- `config-check.sh` reports a reference that does not resolve as
  `secret did not resolve: <VAR>` and the tool as broken.

References resolve in a tool's `<config>/<tool>/.env` only. `shared.env`
and a file a tool reads by another path (`read_env_file`) keep the text
as it is, so put no reference there.

## Where a secret lives

1Password is the store by default; the macOS login Keychain is the other
backend.

- `<config>/secrets/secrets.list` maps a name to its item, one
  `name ref used-by scope rotate-by` line each; copy
  `secrets.list.example`. Names only: never a value.
- A ref is `op://<vault>/<item>/<field>`, `keychain:<service>`, or `-`.
- `-`, or a name with no line, takes `SECRETS_BACKEND` from
  `<config>/shared.env`: `onepassword` (default) reads
  `op://<SECRETS_OP_VAULT, default system-tools>/<name>/credential`;
  `keychain` reads service `system-tools/<name>`.

A launchd job cannot answer the 1Password app's unlock prompt. With no
terminal and no `OP_SERVICE_ACCOUNT_TOKEN`, `st_secret` reads that token
from the Keychain item `system-tools/op-service-account` and passes it to
`op` alone. Store it once, from a terminal: copy the token from
1Password, then run

```sh
{ printf 'add-generic-password -U -a %s -s system-tools/op-service-account -w ' "$(id -un)"
  pbpaste; echo; } | security -i
pbcopy </dev/null
```

The `-w` prompt of `security add-generic-password` keeps 128
characters and a token is longer; `security -i` reads it on stdin, so it
never reaches an argument list. `pbpaste` writes it to the pipe itself:
no shell expands it, so a shell's trace never prints it. `doctor` and `status` run `op whoami`
under the stored token and report `TOKEN` when `op` rejects it.

Scope that service account to the one vault the registry names.

## Usage

```sh
./secrets.sh get <name>   # the value, to stdout only
./secrets.sh doctor       # TOKEN, DUPLICATE, MISSING, UNRESOLVED, OVERDUE, BAD, UNREGISTERED, UNUSED
./secrets.sh status       # one line, the first problem's kind in it; exit 0, 3 or 1
./secrets.sh import       # dry run: plaintext secrets by file, line and name
./secrets.sh import --write <tool>...  # move them; leave references
./secrets.sh import --write shell      # move env.sh's; it reads the cache
./secrets.sh cache        # refill the shell's cache from the store
./secrets.sh test -v      # this folder's suite
```

`local-bin-links` links the script onto `PATH` as `secrets`, with no
`.sh`: run `secrets doctor` from any folder (sd:14538).

`doctor` reads each name through `st_secret`: one `op read` per name, about
a second each with the app or a service account.

The registry is shared and the Keychain is per machine. So a Keychain item
that does not resolve is `UNRESOLVED`, a warning that names the item, when
no config file or `env.sh` here names the secret; `status` mentions it and
exits 0. A reader outside those files still fails without the item. The
secret stays `MISSING` when one of those files names it, or when its
`used-by` lists `shell`: `cache` reads every shell name.

`import` reads `<config>`'s `.env` files and `~/.config/shell/env.sh` (its
`.bak-` copies too) and prints each plaintext secret by place and name, the
secret name it would get, a value held in two places, and a name holding
two values (`COLLISION`). It never prints a value and writes nothing.

`import --write <tool>...` moves the values of the named tools'
`<config>/<tool>/.env` files alone. Name a tool only when every reader of
its `.env` resolves references (`st_source_env`, `read_env`):

1. It refuses a tool whose `.env` a known reader takes as text (`KEPT`,
   `RAW_READERS` in `secrets_import.py`), and stops on a `COLLISION`,
   before any write. It keeps a file whole (`KEPT`) unless every line is
   blank, a comment, a plain `case` line or a one-line assignment
   (`PLAIN`), and when another line expands a moving `$VAR`. Run it from
   a terminal or with an exported `OP_SERVICE_ACCOUNT_TOKEN` that can
   create items; the Keychain service account only reads, but it must
   be stored: a job with no terminal reads the moved keys through it.
2. It lists the vault's items once; a failed list stops it. It stores
   each new value in 1Password (`SECRETS_OP_VAULT`, default
   `system-tools`), on `op`'s stdin, never as an argument, and reads it
   back. An item that holds another value, does not read, or exists
   twice stops it; it never creates a second item.
3. It adds a registry line, `name op://... <tools> <scope> -`, then reads
   the name through `st_secret`: the reference must give the same value.
4. It rewrites each line as `VAR=@secret:<name>`, through a temp file and
   a rename.

It never prints `op`'s diagnostics: they may quote the value.

A name is `<system>-<target>-<purpose>[-<access>]` (sd:13896). A tool's
`.env` names its tool the system, `<tool>-<var>`; a var inside a `case`
branch takes the label as the target, `<tool>-<label>-<var>`. `env.sh`
holds every system's keys, so its system is the variable's first word:
`EXAMPLE_SERVICE_KEY_RO` under `alpha-dev)` is `example-alpha-dev-service-key-ro`. Equal values share one secret, the first place's
name, among the lines one run moves: a tool that stays lends no name. One
name stands for one value; the run checks it and stops otherwise. `env.sh`, `shared.env`, other `*.env` files and a symlinked `.env`
stay as they are. A rerun is safe: a reference is no plaintext, and a
stored item reads back equal. Run `./secrets.sh doctor` after.

## The shell's cache

`~/.config/shell/env.sh` runs in every shell and LaunchAgent, so it cannot
pay an `op read` a name (sd:11683). Run once, from a terminal:

```sh
./secrets.sh import --write shell
```

It stores `env.sh`'s literal secrets as `import --write` does for a tool
(registry `used-by` is `shell`), runs `cache`, then writes a new `env.sh`
whose lines read the cache. It renames that file into place only when it
exports the same variables, with the same values, as the old one in clean
`sh` and `zsh -f` shells; else it names the variables that differ and
leaves `env.sh` as it was. `env.sh.bak-*` copies stay until you delete them.

`cache` reads every `used-by shell` name in one `op inject` call and
writes the lines `env.sh` loads, encrypted (`openssl enc`, AES-256), to
`~/.local/state/system/secrets/shell-cache.enc` (never `XDG_STATE_HOME`:
a shell start may not see it), mode 0600. The key is
the Keychain item `system-tools/shell-cache`, made once through
`security -i` on stdin; `security -i` drops a line over about 4 KB, too
short for the lines themselves. A failed or short read writes nothing.
The job `local-cron-jobs/examples/secrets-cache-daily.job` runs it
daily on every machine: `local-machine-setup/examples/profiles/common.cron`
names it, so the cron stage installs it; `doctor` reports a cache that is missing, unreadable, over two
days old, or lacks a `used-by shell` name that this machine's `env.sh`
reads; another machine's shell names in the shared registry do not count.

A missing cache or a locked Keychain loads nothing and prints nothing:
the variables stay unset, never empty and never a stand-in value; a line
that copies one (`B="x-$A"`) reads it empty. A key is always set from
the cache, so a shell that switches its target selector keeps no other
target's key, even one its caller exported.

Names from before the convention (`shell-<label>-<var>`) still read;
`doctor` warns `LEGACY` for each one nothing on this machine reads. On
each machine, `import --write shell` moves env.sh to the new names: it
stores each value again under its new name, reading it through the old
one, and rewrites the lines. Delete an old item and its registry line
only once every machine ran it and every machine's `doctor` lists it
`LEGACY`: one machine cannot see what another reads. Any process running as you can
read the Keychain item; the gain is no plaintext at rest or in backups.
