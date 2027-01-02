# system — repo guide for coding agents

Small scripts and wrappers that run local infrastructure on macOS workstations.
Every top-level folder is one independent tool with a `README.md`. There is no repository-wide build.
One operator runs these tools on their own machines; the repository is public so others can read and reuse them.
`README.md` covers setup and configuration for a human reader; this file holds the rules for changing the code.
Codex and opencode read this file; `CLAUDE.md` is the one line `@AGENTS.md`, so Claude Code reads it too (sd:11325).

This file holds rules. Record incidents and findings in sd notes, not here.
Area rules load from `.claude/rules/` when you touch matching files (index at the end).

## Terms

- **Operator**: the person who runs these tools on their machines; their values never enter this repository.
- **Config folder**: the per-machine folder outside the checkout that holds private values (convention 3).
- **Command pack**: the public repository `platypeeps/sd-workflow`; it ships the `sd` workflow commands (`sd`, `sd-ship`, `sd-docs-lint`).
- **Workflow database**: the SQLite store behind `sd`, built by the command pack's `sd_db` library; a work item in it is written `sd:<n>`.
- **Jev**: an optional hosted model from TypeSafe, wrapped by `local-jev`; see the Jev section.

## This repository is public

- Never commit personal values: names, email addresses, hostnames, IP addresses, account ids, private repository names.
- Put them in the config folder (convention 3), and commit a `.env.example` or `<name>.conf.example` with `change-me` values.
- Use `example.test` names and TEST-NET addresses (`192.0.2.x`, `198.51.100.x`, `203.0.113.x`) in tests and docs.
- Run `local-scan-for-secrets/scan-for-secrets.sh scan` from the root before a commit that adds configuration.
- machine-setup's `repos` stage installs the leak guard's pre-push and commit-msg hooks in every public managed clone; elsewhere run `sh local-leak-guard/leak-guard.sh install`.
  - It reads `<config>/privacy-patterns`, one ERE per line; never commit that file or its contents.
  - Test with synthetic patterns; no suite may need the real ones.

## Tests and CI

- The local gate (`repo.ci=local`) runs `make check`.
- `make check` runs `tests/check.sh`: the preflight and every leg of `tests/ci-native.sh`, plus `tests/run-macos-only.sh` suites on a Mac.
- Run one suite as `make test SUITE=<name>`, never against the live pack: it uses the gate's pin; hand runs passed what the gate failed (sd:3534).
- A test that needs macOS goes in a suite named in `tests/macos-only-suites.txt`, never behind a skip; Linux cannot run it.
- Do not count suites in prose; the `run_suite` lines in `tests/ci-native.sh` are the enumeration, and prose counts go stale.
- Write tests as Python `unittest`, wired into a `run_suite` line or `tests/macos-only-suites.txt`; never skip one.
  `tests/ci-native.sh` fails an unwired folder, a skip or a missing summary; `tests/check.sh` fails a real `launchctl` call.
- A prompt line added or reworded to change what agents do lands with an `agent-prompt.sh behaviour` report that beats the installed prompt, in its item and its PR's Test plan; renames, deletions and corrected facts are exempt (sd:16884). Why: one draft line changed no recommendation in 9 replies.

## Structure

- The library `sd_db` and its entrypoint `bin/sd db` live in the command pack, not here; callers run `$SD_PACK_ROOT/bin/sd db` (default `~/repos/platypeeps/sd-workflow`).
- One hub holds the workflow database; a satellite reaches it over the tailnet; setup and refusals: `local-machine-setup/REFERENCE.md`.
  - A satellite runs no hub-only agent: `SD_HUB_ONLY_AGENTS` in `local-machine-setup/machine-setup.sh` is the one list.
  - A verb that needs a lock or a directory beside the database refuses with `HubOnly` off the hub; do not add a remote path for it.
  - The hub's system and pack checkouts sit on a detached HEAD on purpose: pinned, moved only by the lane or `repo-sync.sh refresh` (sd:3097); never switch them to a branch or report it as a fault.
  - Agents write only in worktrees: `local-machine-setup/checkout_guard.py`, a PreToolUse hook, refuses writes in those checkouts but git-ignored paths (sd:6001).
- The workflow dashboard is the pack's, at `$SD_PACK_ROOT/dashboard/` (pack sd:5987); read its `RUNTIME.md` before changing the service.
  - A change to what a Help page section describes (Machines, The repositories, Hub and satellites, Load and capacity) updates that section in the pack's `dashboard/sd_dashboard/v2/help.md`, or files a pack item for it: Help is the operator's map (operator 2026-11-30).
- `local-*` folders run local services or tools; `network-testing` is iperf3/ping tooling.
- The `mezmo-*` helpers moved to their own repository (sd:11400); no tracked file here names that product.
  - `tests/test_product_name.py` enforces it in the `make check` preflight; its `ALLOWED` entries carry their reasons.
- `lib/` holds the shared config resolver (`lib/config.sh` for shell, `lib/system_tools_config.py` for Python), `lib/bounded.sh`, the bounded step for unattended jobs (`st_bounded`, `st_step`), and `lib/claude_quarantine.sh`, the claude, codex and antigravity-cli casks' verify-then-clear.
  - Keep it lean: Python tools use the stdlib per tool; move a helper (timeouts, flock, atomic writes) to `lib/` once three modules duplicate it.
  - Code a cron job runs calls brew, mas, softwareupdate and remote git only through `st_step`, and curl with `--max-time`; `lib/tests/test_bounded.py` fails a bare call (sd:3536).

## Conventions — keep these when adding or changing anything

1. **One entrypoint per runnable folder**, named after the folder minus `local-`/`mezmo-` (`local-redis/redis.sh`).
   - An unprefixed folder keeps its full name (`network-testing/network-testing.sh`).
   - Multi-action tools take subcommands (`start|stop|update` for docker services); do not add `run-X.sh`/`stop-X.sh`.
   - No-arg invocation prints usage to stderr and exits 1.
   - Every script answers `-h|--help|help` with its subcommands and options, and exits 0.
2. **POSIX sh** (`#!/bin/sh`, `set -e`); resolve the folder with `DIR="$(cd "$(dirname "$0")" && pwd)"`, never a hardcoded path.
   - A script that `local-bin-links` links must walk `$0` to its real path first (`while [ -L "$SELF" ]` loop, with a comment); through the symlink, sibling files are missing.
   - Keep a new shell script at or under 150 lines, a thin entrypoint or wrapper; write logic that touches JSON, locks, retries or state in Python with fast unit tests (sd:13526).
   - Longer scripts are grandfathered in `LONG_SHELL` of `tests/test_instruction_caps.py`; move logic you touch there into a sibling Python module, not a rewrite.
3. **Secrets and personal values never go into tracked files.** They live in the config folder, outside the checkout.
   - The root is `SYSTEM_TOOLS_CONFIG`, default `${XDG_CONFIG_HOME:-$HOME/.config}/system`.
   - Each tool reads `<root>/<tool>/`; `<tool>` is the folder minus `local-`, and a `mezmo-*` folder keeps its full name.
   - Resolve it with `lib/config.sh` (`st_config_dir`, `st_source_env`, `st_missing`) or `lib/system_tools_config.py`; do not repeat the rule.
   - Commit `<folder>/.env.example` or `<file>.example` with `change-me` values.
   - Source `.env` only if it exists, then check the needed variables; a missing `.env` is fine when the values are exported.
   - An exported value wins over the file, an empty one too; `st_source_env` keeps that rule, so keep no snapshot of your own.
   - On a missing variable, fail with its name and both remedies: export it, or copy the `.example` to the config path.
   - Keep the root `.gitignore` lines for in-folder config files as a safety net.
   - `<root>/shared.env` holds the values several tools share (`SYSTEM_TOOLS_LABEL_PREFIX`, `OBSIDIAN_VAULT`); read them with `st_shared`/`st_label_prefix` or `shared()`/`label_prefix()`, and copy them into no tool's `.env`.
   - Cron jobs are config too: `local-cron-jobs` reads `<root>/cron-jobs/jobs/`; `local-cron-jobs/examples/` is a catalogue only.
   - A job for one machine goes in `<root>/cron-jobs/jobs/<host>/`, `<host>` being the lower-cased `hostname -s`.
4. **Active data and logs live under HOME, not the checkout**: `~/.local/share/system/<tool>/` for data, `~/.local/state/system/<tool>/` for logs and records (sd:13544).
   - Move a checkout folder's files there with `lib/runtime_move.py`, only under a HOME that holds the checkout (`st_run_state` in `lib/config.sh` answers which); a tracked folder stays a real folder with its `.gitkeep`. Why: a link there stops an older pin's checkout.
   - Frozen Docker wrappers keep their gitignored data folders, kept by `.gitkeep`: `KEPT` in `local-health-check/checkout_state.py` is the one list. Why: idle, and a move buys nothing.
   - The nightly health check reports any other git-ignored file in a tool folder, build caches apart (sd:16244).
5. Docker services use `--rm` and named containers; `update` removes images by ID with `docker images -aq --filter "reference=<repo>"` (Docker 29 moved the ID column).
6. **A `status` subcommand answers with an exit code**: `0` healthy, `3` nothing to check (not configured or not running), `1` up and broken.
   - `local-health-check` runs `status` only for tools that declare it, and reports only `1`, so unconfigured machines stay silent; a `0` whose line starts `<tool>: NOTE: ` is listed as a note.
   - Declare it with one sentence in the tool's `help`, next to its `status` line: "local-health-check reads these codes".
   - The sweep probes each folder's entrypoint `help` output, bounded by `HELP_BOUND`; there is no tool list to edit.
   - Do not list the declaring tools in prose; lists go stale.
   - A status gated on credentials exits 3 first when `st_not_here <tool>` (a config root with no `<tool>/` folder) and nothing local (a start marker, a running container) shows the machine runs it: a shared env.sh exports them on every machine (sd:11883).
7. **launchd labels** use the prefix in `SYSTEM_TOOLS_LABEL_PREFIX` (default `local.system-tools`); never hardcode a personal prefix.

Deliberate deviations: each ends with its reason (`Why:`); conform a tool once that reason goes.

- No-arg runs the action: `local-ha-mcp` serves; `local-agent-meter` records a reading; `local-scan-for-secrets` scans the cwd. Why: MCP clients, installed cron job copies and the operator's shell aliases run the bare command from their own config.
- Bash, not POSIX sh: `local-cswap` and `tests/ci-native.sh`. Why: both need arrays and `pipefail`.
- Compose, not `--rm` and `docker run`: `local-telemetry` and `local-graphiti-mcp`. Why: local-telemetry needs `restart: unless-stopped`; graphiti runs upstream's multi-container stack.
- Config outside `<root>/<tool>/`: `local-gito` sources `~/.gito/.env`; `local-trellis` reads one key from `TRELLIS_ENV_FILE` (the shell's `env.sh`). Why: each reads the file that already holds its value; a copy would be a second store.
- `local-cswap` reads the tracked `cswap-auto.conf`. Why: it holds defaults only, and the environment overrides each.
- `local-cron-jobs` keeps its install state (accepted plists, install locks) in `~/.local/state/cron-jobs/`, not under `system/`. Why: every checkout's install and uninstall share it (sd:9826), and moving live lock and accept files under running jobs risks more than the odd path costs.
- `local-cron-jobs` uses `local`. Why: every `sh` it runs under has it, and its helpers recurse.
- Not a shell entrypoint: `local-agent-meter` runs `agent-meter.py`. Why: it runs under its own runtime; a wrapper adds nothing.
- `status` exits 0 or 3, never 1, so it declares nothing: `local-mock-mcp`, `local-opentelemetry-demo`. Why: each is a test fixture or demo started by hand; the sweep would run `claude` or `kubectl` on every machine for it.
- `status` reports state and exits 0, so it declares nothing: `local-agent-prompt`, `local-ai-apps`, `local-bin-links`. Why: each is a report a person or machine-setup reads, with no service to be broken.

## Planned work lives in `docs/work/`

- A change that moves state in steps gets one `docs/work/<YYYY-MM-DD>-<slug>/design.md` from the pack template `templates/design.md`.
- Check with the command pack's `sd-docs-lint` from the repository root, with no `--work-dir`; an absolute value reads zero references and passes silently.
- Never add `.github/sd-docs-lint.json`; that opt-in sends `docs/work` prose to a third party.

## Nothing may depend on Jev

`local-jev` puts TypeSafe's Jev model on `PATH`. It is experimental, needs an API key, and calls a hosted service.

- Every caller keeps its old mechanism; a machine runs the same without Jev as with it.
- Use one of two shapes; a caller that uses neither is wrong:

      if jev enabled JEV_MY_STAGE; then verdict=$(jev noul ...); else verdict=$(old_way); fi
      verdict=$(jev choice ... --fallback "$(old_way)")

- Use Jev for ordering, routing and triage only; it does not approve, merge, send or delete.
- Pipe nothing sensitive into Jev; every call leaves the machine.
- `tests/test_jev_contract.py` enforces callers and shapes; switch, exit codes and test pins: `.claude/rules/jev.md`.

## Area rules

These files load when you touch matching paths.

| Topic | File |
| --- | --- |
| Services, ports, launchd plists, wrappers | `.claude/rules/services.md` |
| `local-machine-setup` stages that remediate | `.claude/rules/machine-setup.md` |
| What `readonly_guard` and `checkout_guard` must stop | `.claude/rules/shell-guards.md` |
| `local-bin-links` and the research kit | `.claude/rules/bin-links.md` |
| macOS TCC under launchd | `.claude/rules/macos-tcc.md` |
| The 02:xx cron slot needs a scheduled wake | `.claude/rules/cron-wake.md` |
| A fix to an example cron job names its port | `.claude/rules/cron-examples.md` |
| Jev switch, exit codes, test pins | `.claude/rules/jev.md` |
