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
- A cache, and a dashboard Health row (pack work).
- Deleting `env.sh.bak-*` copies: that waits for the operator's confirm.

## Failure table

The import's write step (slice 2) is the one state move.

| Step | State moved | Failure | Recovery | Test |
| --- | --- | --- | --- | --- |
| 1 dry run | nothing | a config file unreadable | named; run again | import lists names only |
| 1b scope | nothing | a named tool's .env has a reader that does not resolve refs | KEPT: stop before any write; only named tools move | slice 2: raw reader refused; unnamed tool stays |
| 2 store item | 1Password item created | op fails or times out; the item list fails; the item exists but does not read, or twice | no file changed; no create unless the list shows no item | slice 2: fake op fails; failed lookup; unreadable item; duplicate |
| 3 read back | nothing | item does not read back equal, or holds another value | stop before step 4; file unchanged | slice 2: mismatch leaves file; another value stops |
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
