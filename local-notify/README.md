# local-notify

General-purpose notification wrapper: local macOS banner plus ntfy push to the
phone, optional iMessage. Replaces the old `~/bin/common/sendalert.sh` /
`sendalert.osa` pair (iMessage-only, hardcoded phone number).

## Usage

```sh
./notify.sh [-t title] [-k kind] [-F] [-p priority] [-c channels] [-f format] [-b] message...

./notify.sh "build done"                        # banner + phone push
./notify.sh -t Backup -p urgent "disk full"     # urgent push
./notify.sh -c local "quiet, mac only"
./notify.sh -c ntfy,imessage "phone + iMessage"
./notify.sh -b -c ntfy,email "push must land, email is a bonus"
./notify.sh -t "health check: 2 findings" -k status -F -c email "..."
```

## Subject labels (`-k`, `-F`)

`-k` prefixes the **email subject only** — `brief` gives `Brief: <title>`,
`status` gives `Status: <title>`. Briefs are curated content (digests, review
queues, the weekly summary); status is machine state (health, maintenance,
backups, repo-sync, upgrades, the cron watchdog). The point is a mailbox that
sorts, so the ntfy push and the macOS banner keep the bare title: a phone
notification is not a mailbox. Omitting `-k` sends the title unprefixed.

`-F` marks a status mail **Important** in Gmail and adds the `!Followup`
label — for a report of something actually worth opening, not a routine
receipt. `-F` with `-k brief` is rejected rather than ignored: a caller
passing both has its categories confused, and dropping the flag silently
would bury a real alert.

### The inbox half lives in a Gmail filter

`-F` also re-adds `INBOX`, which only makes sense alongside a Gmail filter in
the receiving account:

    from:<EMAIL_FROM address> subject:"Status:"
      -> +Briefs/Status Updates, -INBOX, -SPAM

The filter archives every `Status:` mail on arrival, so routine receipts
(brew-doctor warnings, maintenance findings, upgrade receipts) never reach the
inbox; `-F` puts the ones reporting a real problem back. The split is
deliberately *not* expressed in the filter, because a filter cannot test for
`!Followup` — that label is applied by `notify.sh` after the message has
already been delivered and filtered. Racing it would be unreliable; re-adding
after the fact cannot lose.

Consequence worth remembering: the filter matches on **sender**. Re-authorizing
google_workspace_mcp against a different Google account changes the From
address and silently orphans it: the filter keeps pointing at the old sender
long after the mail stopped coming from there. Briefs are routed by six equivalent subject filters
with the same sensitivity.

The label is resolved **by name at send time** (`FOLLOWUP_LABEL`, default
`!Followup`), not stored as an id. A hardcoded id worked until the mail
turned out to be landing in a different account than the label lived in, and
the call failed `labelId not found` on a label that plainly existed. Labelling
is decoration on a mail that already landed, so every failure past the send —
no message id in the reply, label absent from this mailbox, the modify call
refused — warns on stderr and still exits 0. `IMPORTANT` is a system label
and needs no lookup, so a missing `!Followup` still leaves the mail flagged.

A channel this machine has no credentials for is **skipped**, not failed —
`notify.sh: not configured here, skipped: email`. Only a channel that was
configured and could not deliver counts as a failure. If nothing is configured
at all, notify.sh exits 1 with `no notification channel is configured on this
machine`, `-b` or not: the point of `-b` is that another channel carried the
message, and there nothing did.

`-b` (best effort) exits 0 as long as one requested channel delivered. Without
it a single dead channel fails the whole call: every nightly cron job asked for
`-c email` alone, so when google_workspace_mcp was down they exited 1 and
reported failure even though the ntfy push had landed. The failed channel is
still named on stderr either way, and `-b` still exits 1 when nothing got
through.

Priorities (ntfy): `min|low|default|high|urgent`. Also linked as `notify` in
`~/bin/common` via `local-bin-links`.

## Channels

- `local` — macOS notification banner via `osascript`.
- `ntfy` — POST to `$NTFY_SERVER/$NTFY_TOPIC` (default server `https://ntfy.sh`).
  Subscribe to the topic in the ntfy iPhone app to receive pushes.
  `NTFY_TOKEN` only for protected topics / self-hosted servers.
- `imessage` — Messages.app via AppleScript; needs `IMESSAGE_TO`.
- `email` — **only ever mails `NOTIFY_EMAIL_TO`.** The recipient is pinned
  per machine in `.env`, not an overridable default: every job here reports
  on one person's machine, and a stray `EMAIL_TO` (a copied `.env`, an exported
  var left over from a shell experiment) would quietly redirect machine
  inventories, repo lists and health findings wherever it pointed. An
  `EMAIL_TO` that disagrees fails the channel with rc=1 rather than rc=2, so it
  reads as a misconfiguration to fix and not a channel to skip. An unset
  `NOTIFY_EMAIL_TO` skips the channel (rc=2) and names the variable. `EMAIL_FROM`
  stays free — which Google account does the sending is a separate question.
  Gmail through the local `google_workspace_mcp` HTTP server
  (launchd, port 8083); needs `NOTIFY_EMAIL_TO` and `EMAIL_FROM` (the Google
  account authorized in that server). Title becomes the subject; `-f html`
  sends the body as HTML (the other channels always get the body as-is).
  Style mailed HTML with `style=""` attributes: Gmail strips a `<style>`
  block, and `-f html` warns on one. A report built to the HTML report
  convention (the pack's `dashboard/docs/html-reports.md`) mails this way.
  Used by the nightly report jobs (brew-doctor, repo-sync).
  This is the email channel's outbound half, and its only sender;
  `local-mail-intake` is the inbound half (sd:4191).

Configuration comes from exported variables or `<config>/notify/.env`,
outside the checkout (`<config>` is `$SYSTEM_TOOLS_CONFIG`, default
`~/.config/system`; start from `.env.example`).

## Tests

    python3 tests/test_notify.py -v
    python3 tests/test_email_retry.py -v

`test_email_retry.py` runs real curl against a stub workspace-mcp on a local
port. It checks that a failed session setup is retried in a fresh session and
that a failed send is never repeated. It also covers how
`mcp_reply.py` reads a reply: JSON or an event stream, in any spacing. The
reply decides whether the mail was sent, and labelling never changes that.

Offline and sends nothing: each case copies `notify.sh` into a temp
directory and puts stub `osascript` and `curl` on `PATH`, so a delivery is a
line in a log file.

## Gotchas

- The public `ntfy.sh` server means anyone who knows the topic name can read
  and post to it — treat the topic like a password (hence `.env`).
- First `local` send may prompt for notification permission (Script Editor /
  osascript) in System Settings.
- `imessage` needs Messages.app signed in and automation permission.
- `email` works only on a machine that runs the google_workspace_mcp HTTP
  server on :8083; a machine without it has nothing listening on the port. Email is absent there by design,
  not misconfigured, which is why cron jobs request `-c ntfy,email -b`: ntfy
  carries the alert on every profile and email is a bonus where it exists.
  Set the addresses in `.env` only on the machines that should send mail.
- `email` needs the google_workspace_mcp launch agent running; Mail.app is
  deliberately not used (unconfigured here, and headless osascript
  automation hangs on TCC).
