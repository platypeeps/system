# local-secrets

One reader for every secret a tool uses, one list of them, and its checks
(sd:11312). Design: `docs/work/2026-11-30-secrets-one-reader/design.md`.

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
`op` alone. Store it once, from a terminal:

```sh
security add-generic-password -s system-tools/op-service-account -a "$(id -un)" -w
```

Scope that service account to the one vault the registry names.

## Usage

```sh
./secrets.sh get <name>   # the value, to stdout only
./secrets.sh doctor       # DUPLICATE, MISSING, OVERDUE, UNREGISTERED, UNUSED
./secrets.sh status       # one line; exit 0, 3 or 1
./secrets.sh import       # dry run: plaintext secrets by file, line and name
./secrets.sh import --write  # move them into 1Password; leave references
./secrets.sh test -v      # this folder's suite
```

`doctor` reads each name through `st_secret`: one `op read` per name, about
a second each with the app or a service account.

`import` reads `<config>`'s `.env` files and `~/.config/shell/env.sh` (its
`.bak-` copies too) and prints each plaintext secret by place and name, the
secret name it would get, a value held in two places, and a name holding
two values (`COLLISION`). It never prints a value and writes nothing.

`import --write` moves the values of `<config>/<tool>/.env` files alone:

1. It stops before any write on a `COLLISION`.
2. It stores each value in 1Password (`SECRETS_OP_VAULT`, default
   `system-tools`), on `op`'s stdin, never as an argument, and reads it
   back; an item that holds another value stops it.
3. It adds a registry line, `name op://... <tools> <scope> -`.
4. It rewrites each line as `VAR=@secret:<name>`, through a temp file and
   a rename.

A name is `<tool>-<var>`; a var inside a `case` branch takes the label,
`<tool>-<label>-<var>`. Equal values share one secret, the first place's
name. `env.sh`, `shared.env`, other `*.env` files and a symlinked `.env`
stay as they are. A rerun is safe: a reference is no plaintext, and a
stored item reads back equal. Run `./secrets.sh doctor` after.
