# local-agent-meter

Records one agent-usage reading every four hours as `meter` cost rows in the sd
database: per provider its usage (claude from `cswap list --json`, codex from
`codex app-server`), one row per provider per window. Two live readings feed the
dashboard's Usage view and Health page; see "Live readings".

The JSONL ledger the record job also appended is retired (sd:13554), and with it
the `accounts` report, the `rtk gain` reading, `--out`, `--no-db` and
`AGENT_METER_FILE`. An old ledger file stays where it was; nothing writes it.

## The meter rows

Since sd:234 each reading is one `meter` cost row per provider per window in the
sd database (`~/.local/share/sd/sd.db`), through `sd_db.sample`. A `meter` row
carries the window and the percentage and no money; the pack's Metrics screen and
`local-telemetry push` read them. The rows go in one transaction. The cron log's
line says how many landed (`sd_db N rows`, with `refused`, `stale` and `seen`
counts), else `sd_db ERR`; one `agent-meter: error <key>: <text>` line follows per
failure: `sd_db` when the library could not be imported or the database could not
be opened, `sd_db.<provider>.<window>` when one sample was refused, `cswap` and
`usage.<provider>` for a reading that failed. A row is stamped with its reading's
`read_at`; a reading already stored under that time is counted as `seen` and not
written again. The rows are the reading's only record: a run whose store took
none of the reading's windows (`error sd_db`, or every window refused) exits 1.

## What a reading holds

Each provider's reading (`--providers`, default `claude,codex`) has the shape the
live rows have (below). Claude's window is the active cswap account's seven days.
Codex's come live from `codex app-server`
(`account/rateLimits/read`, the account's `codex` bucket), read at the run's time;
`CODEX_BIN` names the binary, else `PATH` and Homebrew. With no binary or no answer
in 20 s, they are the `rate_limits` of the newest `token_count` event in
`$CODEX_HOME/sessions` (default `~/.codex`), with that event's time as `read_at`, and
the live failure in `live_error` (sd:9655). Only the limits are copied: the event's
session text is not. `agy`'s come from `agy usage` (`AGY_BIN`, else `PATH` and
Homebrew), its `Gemini Models` lines only: `weekly` and `five_hour`, used being
100 less the remaining share; a 1970 reset means unused and gives no reset; a
failed read is `unknown` (sd:12532). The `meter` rows come from these windows. A window whose
reset is past is dropped from the reading and counted in its `stale`, on every
path.

cswap gives no five-hour number, so no `claude` 300-minute row is written after
sd:9256. A `meter` row has no `removed` status: the last codexbar-era row stays in
the table, and the Usage screen's month read stops showing it when the month turns.

The cswap accounts a reading reads keep only their slot `number`, `active`, the
seven-day `pct`, `resetsAt` and `expectedPct`, the `scoped` per-model pcts by name,
`status`, `fetchedAt`, and `alias` when `cswap alias` gave the slot a short
lower-case name (sd:7322, sd:9860); the email, organization name and UUID never
reach a row or the log. A missing or failing cswap is an `error cswap` line,
without cswap's output, and the exit stays 0. `CSWAP_BIN` names the binary, as in
`local-cswap/cswap-auto.conf`; else PATH, then `~/.local/bin`. There are no
per-account `meter` rows: `sd_db.sample` refuses a provider its registry does not
name.

## Run

    ./agent-meter.py record                # write the rows of one reading
    make -C .. test SUITE=agent-meter      # the tests, against the pinned pack

A probe store somewhere harmless: `--db` opens an existing database and never
creates one, and the sample reads `providers.yaml` beside it for each provider's
bill, so make both first (`sd_db` is the pack's `lib/`):

    mkdir -p /tmp/probe && cp ~/.local/share/sd/providers.yaml /tmp/probe/
    PYTHONPATH=~/repos/platypeeps/sd-workflow/lib python3 -c \
        "from sd_db.migrate import initialise; initialise('/tmp/probe/sd.db')"
    ./agent-meter.py record --db /tmp/probe/sd.db

The rows need `sd_db`, which the script loads from the command pack checkout's `lib/`
(`SD_PACK_ROOT`, default `~/repos/platypeeps/sd-workflow`) ahead of any copy
the interpreter has installed (sd:3279). With no `lib/sd_db` there, the run prints
the missing import as `error sd_db` and exits 1.

The tests are `tests/test_*.py`, the `agent-meter` `run_suite` line of `tests/ci-native.sh`.

## Live readings

    ./agent-meter.py usage                 # one row per 'usage providers' line
    ./agent-meter.py services              # one row per 'status services' line

Each reads a Settings list, a workflow database setting row, and writes one
`heartbeat` state row per entry in one transaction; the newest row per key is the
answer and the retention job keeps one per key. A database that never held the row
gets the starting list written once, so Settings shows what the job reads; a cleared
row reads nothing. The starting lists assume no one's accounts (sd:11269): `usage`
starts with `claude` and `codex`, and `services` with Claude, OpenAI, Google Cloud
and GitHub; add each other provider's line to the Settings row. A key the list no longer names, or every key of a cleared row, gets
one row with status `removed`, once; a reader skips a removed key. A refused line is
an `SD_REPORT_ATTENTION` line and the rest still run; a store that does not open exits 1.

- `usage` (sd:9256): setting `dashboard.usage_providers`, one provider per line, `#`
  comments; a line may add `cap=N`, N a positive decimal in the spend's unit: the
  spend's limit when the provider's answer has none (Baseten's budget has no read API). Or `fixed=N`, a flat monthly fee in usd (Nabu Casa, VoiceDub): the row is that `spend` (`source` `fixed`, `fixed` true) and no API call (sd:9719). A malformed value is refused and the row reads without it. Row `usage:<provider>`: `status` (`ok`, `unknown`, `no-source`, `removed`), `source`,
  `read_at`, `windows` (name, used percent, minutes, reset), `balance` and `spend`
  (amount and unit; `resets_at`, the cycle end: the next UTC month start for a
  month, OpenWhispr's period end; `limit`, OpenRouter's key limit when it resets monthly, its BYOK use then in the amount when the key counts it, else the cap; an OpenWhispr period that ended is `unknown`), `accounts` for claude, `error` when unknown. Keys come from the
  environment by name (`usage_sources.py` names each); no key, answer body or
  account field reaches a row. A failed read is `unknown`, never 0; a provider with
  no usage API is `no-source`.
  `github` (the month's bill after discounts, and its Actions minutes in `minutes`,
  so free-plan use shows; null when one quantity is not a count) and
  `copilot` read `GH_TOKEN`, which
  needs the `user` scope. `copilot` holds the month's AI credits, in `credits`, and
  their cost; a plan still on premium requests reads `requests` instead.
  `anthropic-api` (the month's API
  cost from the Admin API cost report) reads `ANTHROPIC_ADMIN_KEY` (sd:9594).
  `langsmith` (the month's billing units) reads `LANGSMITH_ADMIN_KEY`;
  `LANGSMITH_API_KEY` stays for tracing (sd:9872).
  `twilio` (the month's spend and the prepaid balance, sd:9718) reads an API key
  (`TWILIO_ACCOUNT_SID`, `TWILIO_API_KEY`, `TWILIO_API_SECRET`) from the env file
  that `TWILIO_ENV_FILE` names, exported or in this tool's `.env`; no file reads
  `unknown`, "not configured".
  `resend` reads the calendar month's emails against the plan from `GET /usage`
  (`RESEND_API_KEY`, a full-access key); `socket` is `no-source`: its one usage
  endpoint is the API token's hourly quota, not the plan's (sd:9719).
  `runpod` reads the balance and the UTC month's spend, both in usd, with
  `RUNPOD_API_KEY`, which needs the `billing:read` scope (sd:16411).
  `huggingface` has no quota API: pass a ZeroGPU quota error,
  `agent-meter.py usage --huggingface-error "<text>"`, and its row holds the
  seconds left (`balance`, unit `seconds`) and `read_at`, `source` `error`.
  A live run leaves that row standing until the next one; a text with no
  `(<n>s requested vs. <n>s left)` writes nothing and exits 1 (sd:9586).
- `services` (sd:9259): setting `dashboard.status_services`, one
  `<name> <kind> <url> [provider[,provider]]` line each; kinds `statuspage`
  (summary.json), `slack` (slack-status.com v2.0.0), `google-incidents`
  (incidents.json) and `http` (the page answers). Row `service-status:<name>`:
  `status` (`ok`, `degraded`, `outage`, `unknown`, `removed`), `indicator`, open `incidents`
  (title, url, impact, start), non-operational `components`, `providers`, `read_at`
  and `error`. A failed read is `unknown`, never `ok`.
  A `statuspage` line may end in `groups=<g>[,<g>]` (each named group's
  row and its components, each named single component, plus ungrouped
  ones; a name is lower-cased, each run of other characters one `-`,
  trimmed: `Denver, United States - (DEN)` is
  `denver-united-states-den`, `CDN/Cache` is `cdn-cache`, sd:11438; a
  name two components share reads `unknown`) and
  `stale=<days>` (1 to 365; drop a none, minor or maintenance
  incident in `monitoring` with no update for longer; one still
  investigating or identified, a major or critical one, or one with
  no `updated_at`, stays; alone it keeps the page's `status`);
  with `groups=`,
  `status` is the worst kept component or incident (sd:9722). An incident
  is dropped only when every component it names is listed outside the
  groups. Cloudflare keeps its core products in a group of their own:
  name `cloudflare-sites-and-services` with the region, or name only
  the products and sites you use (`turnstile`). A page whose
  indicator is worse than every component and incident it lists reads
  `unknown`: nothing proves the cause is outside the filter. A kept
  outage still reads `outage` on a critical page. Maintenance explains
  only a maintenance indicator, never a minor one.
  A list still equal to the earlier default moves to the new one on the
  next run. An edited list stays as it is: add
  `groups=north-america,cloudflare-sites-and-services stale=3` to its
  `cloudflare` line in Settings.

Run them on the hub only: the rows go to the hub's database.

## Schedule

Installed through the job framework, not a hand-written plist:

    ../local-cron-jobs/cron-jobs.sh install agent-meter
    ../local-cron-jobs/cron-jobs.sh status agent-meter

Copy `../local-cron-jobs/examples/agent-meter.job` into `<config>/cron-jobs/jobs/`
first. It sets `0 */4 * * *` and runs the script under the pack's `.venv/bin/python`;
the script finds `sd_db` in the pack's `lib/`, not in that interpreter. After a change
to the job file, `cron-jobs.sh verify agent-meter` says STALE until
`cron-jobs.sh install agent-meter` rewrites the plist. The framework adds failure notification and `logs/failures.log`.
Keep this job as the one schedule for the collector.

The live readings have their own jobs, `agent-usage.job` (every 15 minutes) and
`service-status.job` (every 5 minutes); copy and install them the same way.

## Failure behavior

A meter that fails is an `error` line in the cron log and the run still exits 0: a
provider's failed read must not page anyone at 04:00. A store that took none of a
reading's windows exits 1, so the job framework reports the lost reading. A
partial write, a reading stored before, or no reading at all exits 0.
