---
title: Secrets have one store, one reader, and .env files hold references
created: 2026-11-30
item: sd:11312
---

# Design — secrets-one-reader

## Problem

Secrets live in many places at once. `~/.config/shell/env.sh` exports
plaintext tokens into every shell, and its `env.sh.bak-*` copies keep them.
About 25 tool `.env` files under the config root hold more plaintext, some
of it duplicated. Keychain reads are ad hoc: the Claude OAuth block in
`env.sh`, `local-cswap/cswap.sh`, the sudo askpass, the pack's runner. The
1Password vault Backups holds copies for restore only. Workarounds pile up:
`CUSTOM_CLAUDE_CODE_OAUTH_TOKEN`, cron jobs that source `env.sh`, an MCP
restart on each token change.

## Approach

Operator ruling (2026-11-30, on sd:11312): 1Password is the runtime store,
behind a small backend switch, so another store can plug in later.

1. **One reader.** `st_secret <name> [var]` in `lib/config.sh`. Python's
   `system_tools_config.secret()` runs the same function, so there is one
   reader, not two. The pack mirrors it in `sd_db.config` (a pack item).
2. **References, not values.** A `.env` line reads `VAR=@secret:<name>`.
   `st_source_env` and `read_env` resolve it after the file loads. An
   exported value still wins. A reference that does not resolve unsets the
   variable, names it and both remedies, and makes the loader return 1.
3. **Backends.** `onepassword` (`op read`, default) and `keychain`
   (`security find-generic-password`). `SECRETS_BACKEND` in `shared.env`
   picks the default; a registry ref picks per name (`op://...` or
   `keychain:<service>`). Tests use fake `op` and `security` on PATH, not
   a fake backend in the code.
4. **Unattended reads.** A launchd job cannot answer an unlock prompt. With
   no terminal and no `OP_SERVICE_ACCOUNT_TOKEN`, the reader takes a
   1Password service account token, scoped to one vault, from the Keychain
   item `system-tools/op-service-account`. That token is the only secret
   the Keychain must hold. It goes to `op`'s environment alone.
5. **Registry.** `<config>/secrets/secrets.list`, names only:
   `name ref used-by scope rotate-by`. `secrets.sh doctor` reports
   DUPLICATE, MISSING, OVERDUE, UNREGISTERED (exit 1) and UNUSED (a
   warning). `status` gives exit codes 0, 3 and 1 for `local-health-check`.
6. **Import.** A dry run lists each plaintext secret by file, line and name,
   with the secret name it would get and any value held twice; it prints no
   value. The write step (slice 2) runs only on the operator's OK.
7. **Restore.** 1Password is the source, so a new machine signs in and runs
   `secrets.sh doctor`: every registry name must resolve.

Cost: no cache. One `op read` per reference per tool start, about a second
with the app or a service account. A job with three references pays about
three seconds a run.

Rejected: the macOS Keychain as the one store (the item's first draft). It
needs no unlock under launchd, but it is per machine, so each machine would
need its own copy and a restore step; the service account gives launchd
reads without that.

## Non-goals

- Rewriting the Claude OAuth block in `env.sh`, the cswap Keychain reads or
  the sudo askpass. They move to `st_secret` one at a time, after slice 2.
- A dashboard Health row (pack work).
- Deleting `env.sh.bak-*` copies: that waits for the operator's confirm.

## Failure table

The import's write step (slice 2) is the one state move.

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| 1 dry run | nothing | a config file unreadable | named; run again | import lists names only |
| 1b scope | nothing | a named tool's .env has a reader that does not resolve refs | KEPT: stop before any write; only named tools move | slice 2: raw reader refused; unnamed tool stays |
| 2 store item | 1Password item created | op fails or times out; the item list fails or holds an entry with no text title; the item exists but does not read, or twice | no file changed; no create unless the list shows no item | slice 2: fake op fails; failed lookup; malformed list entry; unreadable item; duplicate |
| 3 read back | nothing | item does not read back (UNREADABLE), reads back unequal (MISMATCH), or holds another value | stop before step 4; file unchanged; a rerun finds the created item and reads it | slice 2: mismatch leaves file; failed read after create; another value stops |
| 4 registry line | secrets.list gains the name | killed after step 4; the registry names another item | doctor reports UNUSED (a warning); rerun rewrites; RESOLVES stops when st_secret reads another value | slice 2: kill before rename; registry ref to another item |
| 5 rewrite line | .env line -> @secret ref, temp file then rename | killed mid-write, or file edited since the plan | rename is atomic: old or new file, never half; an edited file is named, not rewritten | slice 2: kill between write and rename; file changed after plan |
| rerun | none new | a line already a ref | skipped: refs are not plaintext | slice 2: a rerun moves nothing |
| plan | nothing | a name holds two values, among the lines that move; a name shared from a line that stays | stop before step 2, naming it; names and collisions come from moving lines alone, so one name has one value | slice 2: collision stops before any write; a name never stands for two values; every reference reads back as its line's value |

Slice 2 writes the registry line before the file, not after: a kill
between them then leaves a warning, not a failure, and the rerun has
nothing to recover (sd:11641). Steps 2 to 4 run for every secret before
step 5 touches a file. Only `<config>/<tool>/.env` files move; `env.sh`,
its copies, `shared.env` and a symlinked file stay as they are.

A value never goes to an argument list: slice 2 passes it to `op` on stdin.
No `op` diagnostic is printed: it may quote the template and the value.

## Slices

1. This change: the reader, references in both loaders, the registry,
   `doctor`, `status`, the dry-run `import`. Nothing moves; a machine with
   no `@secret:` line runs as before.
2. The import's write step, on the operator's OK, with the failure table's
   tests; then the callers above move to `st_secret`.
3. Pack: `sd_db.config.read_env` resolves references through the same
   function.
4. The shell reads a cache filled from 1Password (sd:11683), below.

## Slice 4: the shell reads a Keychain-keyed cache (sd:11683)

Operator ruling (2026-12-01, on sd:11683): `env.sh` takes its secrets
from a Keychain cache that 1Password fills, not from plaintext.
`~/.zshenv` and LaunchAgents source `env.sh` in every process, so a read
must cost what a shell start costs today (50 ms): `op read` is about 1 s
a name and `env.sh` exports 69 secrets; one `security` lookup is 9 ms.

Builder finding (sd:11683 question): `security -i` drops a command line
over about 3.9 KB (measured on a temp keychain), and `env.sh`'s 62 literal
secrets need more. `-w` with no value prompts on the terminal, and an
argument list is ruled out. So the lines go to a file encrypted with a key
the Keychain item holds; the ruling's gain, no plaintext at rest, stays.

1. **Store.** `import --write shell` stores `env.sh`'s literal secret
   values and registers them (`used-by shell`), as slice 2 does for a
   tool, then runs steps 2 and 5. Names are the dry run's
   `shell-...` names, a case branch's label included.
2. **Fill.** `secrets.sh cache` reads every `used-by shell` name in one
   `op inject` call (a template of references, a random boundary line
   before each) and writes one `__st_s_<name>='<value>'` line a name,
   single-quote escaped, plus a mark and a stamp line, encrypted with
   `openssl enc` (AES-256-CBC, PBKDF2) to the 0600 file
   `~/.local/state/system/secrets/shell-cache.enc`, temp then rename;
   never `XDG_STATE_HOME`, which a shell start may not see.
   The key is the Keychain item `system-tools/shell-cache`, created once
   through `security -i` on stdin and never changed; `openssl` takes it on
   a pipe. A failed or partial read writes nothing and exits 1; the old
   file stays.
3. **Load.** `env.sh` opens with a block that turns xtrace off, pipes
   the key to `openssl -d`, and evals the result only when `openssl`
   succeeds and it starts with the mark. Only a secret line's value word
   changes, to `"${__st_s_<name>-$__st_miss}"`, so each line keeps its
   shell shape (a continued line, a case branch the switch's check does
   not run). It ends by unsetting every exported variable holding the mark, a
   name the cache lacks or a copy of one (an empty export wins over a
   tool's `.env`; an empty export on purpose stays), then every `__st_`
   name, and restoring xtrace and verbose, both off while it loads:
   verbose would echo the eval's input, the whole cache. An `OP_*` variable never moves: a service account token may
   write another vault, and the runtime account reads this one. A missing file, a locked Keychain or a wrong key
   prints nothing. Case branches keep their labels and pick their own
   names.
4. **Refresh.** A daily `local-cron-jobs` example runs `cache`; the
   repository's `common.cron` names it, so every machine installs it. `status`
   and `doctor` report a missing or unreadable cache, one older than two
   days or stamped in the future, or a `used-by shell` name it lacks.
5. **Switch.** After a good fill, the import writes the new `env.sh`
   (literal values replaced by cached names) to a temp file, then sources
   the old and the new file in clean `env -i` shells (`sh`, and `zsh -f`
   when present: `~/.zshenv` would source the old file in both) with the
   cache present, and compares the exported environments: any
   difference, in any variable, stops it with the file unchanged and
   names the variables, never their values. Only an equal result renames
   it into place; a file changed since the plan is refused. This check,
   not a line parser, proves the rewrite: `env.sh` has case blocks, a
   command substitution and a loop. `env.sh.bak-*` copies are deleted
   only on the operator's confirm, after the switch.

Kept as is: the Claude OAuth block, the Codex unset block, and
non-secret exports. Accepted: any process running as the operator can read
the Keychain item and so the cache; the gain is no plaintext at rest, in
copies or backups.

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| 1 store | items and registry lines | as slice 2 steps 2 to 4 | as slice 2; `env.sh` never written | a fill that fails after the store leaves env.sh byte-equal |
| 2 fill: read | nothing | op fails, times out, or returns fewer names | no write, exit 1, old file stays | fake op fails; one name short |
| 2 fill: write | key item made once; cache file replaced | security fails; killed mid-write | no file write without a key read back; temp then rename | fake security add fails; old file kept |
| 2 fill: value | nothing | a value holds a quote, newline or `$` | escaped so the eval sets it byte-equal | property test over quote, newline, `$`, backslash, empty, in sh and zsh |
| 3 load | shell variables | file missing, Keychain locked, wrong key | silent; variables unset, not empty; status reports | no cache, locked, garbage file: VAR unset, no output; `set -x` prints no value |
| 4 stale | nothing | a value rotated, cache not refreshed | daily job; status reports age over two days and missing names | stamp three days old reports; name missing reports |
| 5 switch | env.sh rewritten | new file exports differ from old (a joined line, a case branch, a missed name) | stop, file unchanged, names the variables | a continued line stops; a case branch stays equal |
| 5 switch | env.sh rewritten | killed mid-write; file edited since plan | temp then rename; edited file refused | kill before rename; changed file refused |

## Acceptance criteria

- [ ] `st_source_env` resolves `@secret:` refs through fake `op` and
      `security`; `lib/tests/test_config.py` `Secrets` passes.
- [ ] A missing item fails naming the variable and both remedies.
- [ ] `secrets.sh doctor` exits 1 on a duplicated name.
- [ ] `secrets.sh import` output holds no value.

## Risks

- A tool started from a terminal with the 1Password app locked waits for
  the unlock prompt. Accepted: the operator is there.
- `op read` has no timeout of its own, so a hung read holds a tool's start;
  an unattended job ends at its cron `JOB_TIMEOUT`. Revisit with a bound
  if one hangs.
- `doctor` reads every secret on each health check. Accepted at one second
  a name; revisit if the registry passes 30 names.
- The import's name heuristic (`*TOKEN`, `*_KEY`, `*SECRET`, ...) misses a
  secret with another name. Accepted: the operator reads the dry run.
