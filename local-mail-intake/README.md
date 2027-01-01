# local-mail-intake

Notice what arrived in shared mail aliases, and say who owes a reply.

It was built for two distribution aliases of a volunteer board. Every board
member gets every message, so the mailbox is
a firehose and the signal in it is "something changed since yesterday", not
"here is your inbox". This module reports that delta.

## Usage

```sh
./mail-intake.sh peek     # say what a fetch would find, change nothing
./mail-intake.sh fetch    # search both aliases, append arrivals, advance state
./mail-intake.sh report   # print undelivered arrivals
./mail-intake.sh stamp    # mark arrivals delivered, --through TIMESTAMP or Nh (hours ago)
./mail-intake.sh status   # config, server reachability, undelivered count
./mail-intake.sh test     # the unittest suite
```

Verbs, exit codes, state layout and the append-only log are deliberately
identical to `local-drive-intake`. Read that README for the reasoning; only the
differences are written down here.

**0** something changed, **3** nothing to do, **1** a real error. A quiet day
must be 3 and not 1.

## It never sends, replies, files or labels

The rule it was built under is that reading Gmail is allowed and any external
change needs the owner first. This module calls exactly two Gmail tools:
`search_gmail_messages` and `get_gmail_messages_content_batch`.

That is asserted by a test rather than by inspection, because a helpful edit
adding one draft call would otherwise pass every other test. `TestNeverSends`
greps the module source and fails if `send_gmail_message`,
`draft_gmail_message`, `modify_gmail_message_labels` or `manage_gmail_filter`
appears in it at all.

## Headers, not bodies

The batch call is made with `"format": "metadata"`, so the server returns
From, To, Cc, Subject and Date and never the message body. The same test that
guards against sending also fails if `"format": "full"` appears anywhere.

Two reasons, and the second is the one that matters. Subject lines and
addresses are enough to answer "who wrote last"; pulling bodies would put
private correspondence through a module that writes CSV to disk, and keeping
that out is the point.

## It is a command job, not an agent job

`workspace-mcp` speaks JSON-RPC over HTTP at `127.0.0.1:8083`, so a shell
script can reach Gmail with `curl` and no model in the loop. The handshake is
`initialize`, keep the `mcp-session-id` header, `notifications/initialized`,
then `tools/call`. `Accept: application/json, text/event-stream` is required
or the server answers 406.

This is not a detail. On 2026-09-19 the Claude CLI OAuth session expired and
**13 cron jobs failed in one morning** — every one of them a `JOB_PROMPT` job.
The 21 `JOB_COMMAND` jobs were untouched. The daily fetch job reads mail through
this path, so it keeps working through an outage that stops the agent jobs.

## How it decides what is new

Gmail is searched once per run with a single query, `newer_than:{window}d`
across `to:`, `from:` and `cc:` for both aliases, paged until exhausted or
until 20 pages of 25 messages. A search that stops at that limit is partial: the
run records the threads it saw, leaves every other row as it was, prints
`error: partial search` and exits 1. `fetch --pages 40` reads the rest; a job
that needs it daily takes the flag, or the conf a shorter `window`. A partial
first run records no baseline, as each missing thread would later read as new.

Messages are grouped by thread and only the newest message in each thread is
kept. That newest message id is compared against
`~/.local/share/mail-intake/threads.csv`.

A thread whose newest message has not changed is not reported, however much
older traffic it holds. **The first run is a baseline**: it records the threads
and reports nothing.

Measured against the real mailboxes on 2026-09-19: **104 messages in 40
threads over a 21-day window, 9.5 s**.

## A batch fetch gets rate-limited, and a dropped message is a false alarm

The server turns one `get_gmail_messages_content_batch` into that many
concurrent Gmail calls, and Gmail answers the overflow with
`HttpError 429 ... Too many concurrent requests for user.` It puts the failure
in the reply where the headers would have gone, as
`⚠️ Message <id>: <HttpError 429 ...>`, and still says "Retrieved 25 messages".

At a batch of 25 that cost **eight to fifteen of 104 messages per run, a
different set each time**. The symptom was a thread count that flapped between
39 and 40 across identical runs.

The consequence is worse than a missing line. A thread whose newest message was
throttled away looks absent, and absent used to mean deleted from the state
file, so the next run reported that thread as newly arrived. A digest that
invents arrivals is worse than one that misses them.

Four changes, because one was not enough:

- **The batch is 10, not 25.** Measured: three consecutive runs at 10 returned
  104 messages and 0 throttled ids, every time.
- **Throttled ids are collected and retried**, in smaller batches, backing off
  2 s and doubling, up to four attempts.
- **State is merged, never replaced.** A thread this run did not see keeps its
  row. Absence is not evidence that a thread is gone, and the only cost of
  keeping a stale row is one line of CSV.
- **A recorded message is replaced only by a newer one** (sd:16693). A fetch
  that lost a thread's newest message still saw its older ones, saved one of
  them, and the next full fetch reported the newest again. The check runs under
  the state lock, so a slow fetch cannot undo a faster one either. Newer is
  Gmail's message id, which grows with the time Gmail got the message, and
  never the `Date` header: that is the sender's clock.

If ids are still throttled after the retries, the run says so and carries on.
A transient rate limit must not exit non-zero: the same alarm-fatigue rule that
governs quiet days governs this.

## `waiting_on` is a coarse signal, and the number says so

A thread is marked `you` when its newest message is not from a `me` address, and `them`
when it is. That is the whole rule.

Measured on the live backlog: **37 of 40 threads came back `you`**. Most of
those are not obligations. A vendor's mowing confirmation and a broadcast
notice both land as "waiting on you" because nobody on the `me` list answered them, and
neither wants an answer.

The label is honest inside a daily delta, which is the only place the digest
uses it: a message arrived today, addressed to a watched alias, and you did not
write it. As a standing worklist it would be wrong, so nothing presents it as
one. Fixing it properly needs the body text and an intent judgement, which is
an agent's job and not this module's.

## Config

The conf is private: it names real addresses. It lives outside the checkout, at
`<config>/mail-intake/mail-intake.conf`. `<config>` is `$SYSTEM_TOOLS_CONFIG`,
default `~/.config/system`. Start from `mail-intake.conf.example`.
`MAIL_INTAKE_CONFIG` names another file.

Pipe-separated, same reason as `drive-intake.conf`.

```
account|<gmail address the MCP server is authorised for>
me     |<an address that counts as you writing>    (repeatable)
alias  |<label>|<alias address>                    (repeatable)
window |<days back to search>
```

`me` is repeatable because a reply can leave from more than one address, and
every one of them has to read as "you answered" or the thread bounces back
into the digest the day after you clear it.

## Environment

| Variable | Default |
|---|---|
| `MAIL_INTAKE_CONFIG` | `<config>/mail-intake/mail-intake.conf` |
| `MAIL_INTAKE_STATE` | `~/.local/share/mail-intake` |
| `WORKSPACE_MCP_URL` | `http://127.0.0.1:8083/mcp` |

## Where it fits

It is an instance of the file-intake convention,
`docs/conventions/file-intake.md` at this repository's root: walk the source
against a state file, route by ordered rules, one digest line per arrival,
act only on approval. It differs in its source, a Gmail query keyed on
thread, and it reads headers only.

The dashboard's Today is the one mail surface (sd:4651). A daily job runs
`fetch` so Today has fresh state: copy
`local-cron-jobs/examples/mail-intake-daily.job` to
`<config>/cron-jobs/jobs/` on the machine that runs the workspace MCP server,
then `cron-jobs.sh install mail-intake-daily`. The job turns `fetch`'s quiet-day
3 into 0, because cron-jobs counts any other non-zero code as a failure.

After the fetch the job runs `stamp --through 48h`: it marks delivered every
row older than Today's 48-hour window (hoa sd:14647). The morning digest
dropped its mail section (sd:4878), and with it the only caller of `stamp`, so
the undelivered count grew until this job took the stamp over. `report` now
lists what arrived in about the last two days and has not aged out.

Its plan lives in that private repository. The plan assumed Gmail had no shell
path and scoped this as an agent job; the `curl` handshake above disproved
that. Nothing it finds leaves the digest without the owner.

It is also the email channel's inbound half; `local-notify` is the outbound
half (sd:4191). A repo names the alias labels it owns in its channels
(`sd db repo channels PATH email=LABEL,LABEL`, or the dashboard's repo
settings), and the dashboard's Today shows each thread that waits on you under
that repo: the newest arrival of each thread, from the last 48 hours. Today
reads `threads.csv` and `mail-arrivals.csv` and nothing else; it never fetches,
or stamps. A missing state folder, a file it cannot read, a label
this conf does not define, or a last fetch over 36 hours old shows as "mail not
read" under the repo, never as no mail.

### A quiet day is 3, including when the log does not exist yet

`report` and `stamp` used to exit **1** whenever `mail-arrivals.csv` was absent, printing
"run fetch first". That is right only before the first fetch. After a baseline,
an absent log means nothing has changed since — a quiet day, which this
module's own contract says must be 3.

The state file is what separates the two. With `threads.csv` present, a fetch has
run, so an absent arrivals log reports "nothing undelivered" and exits 3. With
neither file, the advice to run a fetch is still correct and still exits 1.

Found 2026-09-19: every `report` on this machine had been failing since the
baseline run, telling the caller to run the command it had just run.
