#!/bin/sh
# General-purpose notification: local macOS banner + ntfy push to phone.
# ntfy settings come from <config>/notify/.env (outside the checkout; <config>
# is $SYSTEM_TOOLS_CONFIG, default ~/.config/system) — see .env.example.
# Replaces the old ~/bin/common/sendalert.sh (iMessage-only, hardcoded number).
set -e

# Resolve symlinks with relative targets against the link's own directory —
# a bare readlink walk breaks for the relative links bin-links installs.
SELF="$0"
while [ -L "$SELF" ]; do
  target="$(readlink "$SELF")"
  case "$target" in
    /*) SELF="$target" ;;
    *)  SELF="$(dirname "$SELF")/$target" ;;
  esac
done
DIR="$(cd "$(dirname "$SELF")" && pwd)"
. "$DIR/../lib/config.sh"
NOTIFY_ENV_FILE="$(st_config_dir notify)/.env"

# <config>/notify/.env provides defaults only — values already in the environment
# win, an empty one too (st_source_env, sd:3553), so `NTFY_TOPIC=other notify.sh ...`
# targets a different topic whatever the file says.
# A `@secret:` value that does not resolve is unset and named on stderr. Only
# a channel that reads it fails, with 1, not 2: an unconfigured channel is
# skipped, a failed read is a failed delivery (sd:11312). The others go on.
st_source_env notify || :

# secret_failed CHANNEL VAR...: true, with a stderr line, when a VAR's
# `@secret:` reference did not resolve (the loader's ST_SECRET_FAILED list).
secret_failed() {
  sf_ch=$1; shift
  for v in "$@"; do
    case " ${ST_SECRET_FAILED:-} " in
      *" $v "*)
        echo "notify.sh: $sf_ch not sent: $v in $NOTIFY_ENV_FILE did not resolve" >&2
        return 0 ;;
    esac
  done
  return 1
}

TITLE="Alert"
PRIORITY="default"
CHANNELS="local,ntfy"
FORMAT="plain"
BEST_EFFORT=0
KIND=""
FOLLOWUP=0
# Looked up by NAME at send time, not stored as an id. The modify API takes
# ids, but an id is per-mailbox: hardcoding one worked until the mail turned
# out to be landing in a different account than the label lived in, and the
# call failed with "labelId not found" on a label that plainly exists. A name
# survives that, and survives the label being rebuilt.
FOLLOWUP_LABEL="${FOLLOWUP_LABEL:-!Followup}"

usage() {
  cat <<'HELPEOF'
usage: notify.sh [-t title] [-k kind] [-p priority] [-c channels] [-f format]
       [-b] [-F] message...

  -t title      notification title (default: Alert)
  -k kind       brief|status — prefixes the EMAIL subject with "Brief: " or
                "Status: " so every scheduled mail sorts under one of two
                headings. Other channels keep the bare title. Omit for a
                one-off notification that is neither.
  -F            this status mail reports something needing action: label it
                !Followup and mark it Important in Gmail. Ignored without a
                message id back from the send, and never fails the send —
                the mail is already delivered by then, and reporting a
                delivery failure over a labelling one is how a job ends up
                exiting 1 with the report sitting in the inbox.
  -p priority   ntfy priority: min|low|default|high|urgent (default: default)
  -c channels   comma list: local,ntfy,imessage,email (default: local,ntfy)
  -b            best effort: succeed if ANY requested channel delivered.
                Without it one dead channel fails the whole call, which is
                why every nightly job exited 1 while its ntfy push landed.
                Failed channels are still named on stderr either way.
  -f format     message body format: plain|html (default: plain).
                Only the email channel renders html; the other channels
                receive the body as-is, so pair -f html with -c email.

channels:
  local         macOS notification banner (osascript)
  ntfy          push to phone via ntfy — needs NTFY_TOPIC, optional
                NTFY_SERVER (default https://ntfy.sh) and NTFY_TOKEN
  imessage      iMessage via Messages.app — needs IMESSAGE_TO
  email         Gmail via the local google_workspace_mcp server — needs
                NOTIFY_EMAIL_TO (the one allowed recipient; EMAIL_TO, if
                set, must equal it) and EMAIL_FROM (the authorized Google
                account);
                WORKSPACE_MCP_URL overrides http://127.0.0.1:8083/mcp.
                Title becomes the subject, the message the body.

configuration: export the variables or copy local-notify/.env.example to
<config>/notify/.env (<config> is $SYSTEM_TOOLS_CONFIG, default ~/.config/system).

HELPEOF
}

case "$1" in -h|--help|help) usage; exit 0;; esac

while getopts "t:k:p:c:f:bF" opt; do
  case "$opt" in
    t) TITLE="$OPTARG" ;;
    k) KIND="$OPTARG" ;;
    F) FOLLOWUP=1 ;;
    p) PRIORITY="$OPTARG" ;;
    c) CHANNELS="$OPTARG" ;;
    f) FORMAT="$OPTARG" ;;
    b) BEST_EFFORT=1 ;;
    *) usage >&2; exit 1 ;;
  esac
done
shift $((OPTIND - 1))

if [ $# -eq 0 ]; then
  usage >&2
  exit 1
fi
MESSAGE="$*"

case "$PRIORITY" in
  min|low|default|high|urgent) ;;
  *) echo "notify.sh: bad priority '$PRIORITY' (min|low|default|high|urgent)" >&2; exit 1 ;;
esac

case "$FORMAT" in
  plain|html) ;;
  *) echo "notify.sh: bad format '$FORMAT' (plain|html)" >&2; exit 1 ;;
esac

# Gmail strips a <style> block, so a mailed report renders unstyled. Warn,
# do not refuse: the mail still carries its text (the HTML report convention,
# the pack's dashboard/docs/html-reports.md).
if [ "$FORMAT" = html ] &&
   printf '%s' "$MESSAGE" | grep -qi '<style'; then
  echo "notify.sh: html body has a <style> block; Gmail strips it," \
    "use style=\"\" attributes" >&2
fi

# SUBJECT is the email-only view of TITLE. Kept separate rather than rewriting
# TITLE so the ntfy push and the macOS banner keep reading the way they always
# have — the prefix exists to sort a mailbox, and a phone notification is not
# a mailbox.
case "$KIND" in
  brief)  SUBJECT="Brief: $TITLE" ;;
  status) SUBJECT="Status: $TITLE" ;;
  "")     SUBJECT="$TITLE" ;;
  *) echo "notify.sh: bad kind '$KIND' (brief|status)" >&2; exit 1 ;;
esac

# -F is about a problem worth opening, which a brief never reports. Rejected
# rather than ignored: a caller that passes both has its categories confused,
# and silently dropping the flag would hide a real alert.
if [ "$FOLLOWUP" = 1 ] && [ "$KIND" = brief ]; then
  echo "notify.sh: -F is for status mail, not briefs" >&2
  exit 1
fi

FAILED=""
DELIVERED=""
SKIPPED=""

send_local() {
  osascript \
    -e 'on run argv' \
    -e 'display notification (item 2 of argv) with title (item 1 of argv)' \
    -e 'end run' \
    "$TITLE" "$MESSAGE"
}

send_ntfy() {
  # A failed secret may be the token, the server or the topic: either way ntfy
  # could post unauthenticated, or to the public default host. It is a failed
  # delivery (1), not an unconfigured channel (2): a strict run must fail.
  secret_failed ntfy NTFY_TOKEN NTFY_SERVER NTFY_TOPIC && return 1
  if [ -z "${NTFY_TOPIC:-}" ]; then
    echo "notify.sh: NTFY_TOPIC not set (export it, or copy local-notify/.env.example to $NOTIFY_ENV_FILE)" >&2
    return 2
  fi
  server="${NTFY_SERVER:-https://ntfy.sh}"
  # --max-time: a server that never answers must not hold the job and the
  # channels after this one (sd:16699).
  # --data-raw, not -d: -d reads a message that starts with @ as the
  # name of a file to post (sd:15947 review).
  if [ -n "${NTFY_TOKEN:-}" ]; then
    curl -fsS -o /dev/null --max-time 20 \
      -H "Authorization: Bearer $NTFY_TOKEN" \
      -H "Title: $TITLE" -H "Priority: $PRIORITY" \
      --data-raw "$MESSAGE" "$server/$NTFY_TOPIC"
  else
    curl -fsS -o /dev/null --max-time 20 \
      -H "Title: $TITLE" -H "Priority: $PRIORITY" \
      --data-raw "$MESSAGE" "$server/$NTFY_TOPIC"
  fi
}

# One MCP session with workspace-mcp: initialize (the session id rides a
# response header), then notifications/initialized. Prints the session id.
# A session the server opened before a step failed is closed here.
mcp_open_session() {
  hdr=$(curl -fsS -X POST "$1" -D - -o /dev/null --max-time 10 \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"notify-sh","version":"1.0"}}}') && irc=0 || irc=$?
  msid=$(printf '%s\n' "$hdr" | tr -d '\r' | awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}')
  if [ -z "$msid" ]; then
    [ "$irc" != 0 ] || echo "notify.sh: workspace-mcp gave no session id" >&2
    return 1
  fi
  [ "$irc" = 0 ] && curl -fsS -X POST "$1" -o /dev/null --max-time 10 \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -H "mcp-session-id: $msid" \
    -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
    || { mcp_close_session "$1" "$msid"; return 1; }
  printf '%s\n' "$msid"
}

# mcp_close_session URL SESSION: best effort and bounded. Its failure says
# nothing about the mail, so it is neither reported nor returned.
mcp_close_session() {
  curl -s -o /dev/null -X DELETE --max-time 3 -H "mcp-session-id: $2" "$1" || :
}

# mcp_call URL SESSION ID PAYLOAD: one tools/call, never repeated. Prints the
# tool's text; fails with the reason on stderr unless the reply to request ID
# reports success. The reply decides, not curl's exit: a stream cut after the
# whole reply still says that the mail went out.
mcp_call() {
  { curl -fsS -X POST "$1" --max-time 30 \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -H "mcp-session-id: $2" \
    -d "$4" || :; } | python3 "$DIR/mcp_reply.py" "$3"
}

# Gmail through the google_workspace_mcp HTTP server already running on this
# machine (launchd, port 8083) — Mail.app is not configured here and headless
# osascript automation hangs on TCC, so the MCP server is the reliable path.
send_email() {
  secret_failed email NOTIFY_EMAIL_TO EMAIL_TO EMAIL_FROM WORKSPACE_MCP_URL && return 1
  # The one address these notifications are allowed to reach. Not a default to
  # be overridden — a rule. Every job in this repo reports on one person's
  # machine, and a stray EMAIL_TO (a copied .env, an exported var left over
  # from a shell experiment) would quietly redirect machine inventories, repo
  # lists and health findings to whatever it happened to hold. EMAIL_FROM stays
  # free: that is which Google account does the sending, a separate question.
  # The pinned address is NOTIFY_EMAIL_TO, set once per machine in .env; to
  # retarget deliberately, change it there.
  if [ -z "${NOTIFY_EMAIL_TO:-}" ]; then
    echo "notify.sh: NOTIFY_EMAIL_TO not set: the one address the email channel may mail (export it, or copy local-notify/.env.example to $NOTIFY_ENV_FILE)" >&2
    return 2
  fi
  EMAIL_TO_ONLY="$NOTIFY_EMAIL_TO"
  if [ -z "${EMAIL_TO:-}" ]; then
    EMAIL_TO="$EMAIL_TO_ONLY"
  elif [ "$EMAIL_TO" != "$EMAIL_TO_ONLY" ]; then
    echo "notify.sh: EMAIL_TO is '$EMAIL_TO'; this repo only mails $EMAIL_TO_ONLY (NOTIFY_EMAIL_TO)" >&2
    # 1, not 2: rc=2 means "no credentials here, skip the channel", which -b
    # forgives and which would let a redirected EMAIL_TO drop mail in silence.
    # A wrong address is a misconfiguration to fix, so it fails the call.
    return 1
  fi
  if [ -z "${EMAIL_FROM:-}" ]; then
    echo "notify.sh: EMAIL_FROM not set (export it, or copy local-notify/.env.example to $NOTIFY_ENV_FILE)" >&2
    return 2
  fi
  url="${WORKSPACE_MCP_URL:-http://127.0.0.1:8083/mcp}"
  # workspace-mcp sometimes accepts initialize and then never answers the
  # notifications/initialized that follows (two lost mails on 2026-09-27). A
  # fresh session a few seconds later works, so the session setup is tried
  # three times. The send below is tried once: it may reach Gmail and still
  # fail here, and a retry would deliver the mail twice.
  tries=0
  while :; do
    tries=$((tries + 1))
    sid=$(mcp_open_session "$url") && break
    [ "$tries" -ge 3 ] && return 1
    echo "notify.sh: workspace-mcp session setup failed (try $tries of 3); retrying" >&2
    sleep "${NOTIFY_MCP_RETRY_WAIT:-3}"
  done
  mail_in_session && mrc=0 || mrc=$?
  mcp_close_session "$url" "$sid"
  return "$mrc"
}

# The send, then the labels, in the session send_email opened and closes.
mail_in_session() {
  payload=$(EMAIL_FROM="$EMAIL_FROM" EMAIL_TO="$EMAIL_TO" SUBJ="$SUBJECT" BODY="$MESSAGE" FMT="$FORMAT" python3 -c '
import json, os
print(json.dumps({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{
  "name":"send_gmail_message",
  "arguments":{"user_google_email":os.environ["EMAIL_FROM"],
               "to":os.environ["EMAIL_TO"],
               "subject":os.environ["SUBJ"],
               "body":os.environ["BODY"],
               "body_format":os.environ["FMT"]}}}))') || return 1
  sent=$(mcp_call "$url" "$sid" 2 "$payload") || return 1

  # Delivered. Everything below is decoration on a mail that already landed,
  # so every failure path here warns and returns 0 — see -F in the usage.
  [ "$FOLLOWUP" = 1 ] || return 0
  # The server reports success as "Email sent! Message ID: <id>"; the id is the
  # only handle on the message, and there is no other way to get it without
  # searching the mailbox for a subject that may not be unique.
  mid=$(printf '%s\n' "$sent" | sed -n 's/.*Email sent! Message ID: \([0-9a-f][0-9a-f]*\).*/\1/p' | head -1)
  if [ -z "$mid" ]; then
    echo "notify.sh: sent, but no message id in the reply — not labelled !Followup" >&2
    return 0
  fi
  # Resolve the label name to an id in whichever mailbox this credential
  # actually opens. Important is a system label and needs no lookup, so a
  # missing !Followup still leaves the mail flagged rather than untouched.
  # INBOX is re-added, not left alone. A Gmail filter archives every Status:
  # mail on arrival so routine receipts never reach the inbox; this call runs
  # after delivery, so putting INBOX back here is what makes -F mail visible.
  # Deliberately not solved in the filter: the filter cannot test for
  # !Followup, because that label is applied by this very call, after the
  # message has already been delivered and filtered. Racing it would be
  # unreliable; re-adding after the fact cannot lose.
  labels='"IMPORTANT", "INBOX"'
  # The whole line, "  • <name> (ID: <id>)": a nested label may end in the same
  # name (sd:16853).
  lid=""
  if [ -n "$FOLLOWUP_LABEL" ]; then
    lid=$(mcp_call "$url" "$sid" 3 "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"list_gmail_labels\",\"arguments\":{\"user_google_email\":\"$EMAIL_FROM\"}}}" \
      | sed -n "s/^ *• $(printf '%s' "$FOLLOWUP_LABEL" | sed 's/[][\.*^$/]/\\&/g') (ID: \(Label_[0-9A-Za-z_]*\))\$/\1/p" | head -1)
  fi
  if [ -n "$lid" ]; then
    labels="\"$lid\", $labels"
  else
    echo "notify.sh: label '$FOLLOWUP_LABEL' not found in this mailbox — marked Important only" >&2
  fi
  mcp_call "$url" "$sid" 4 "{\"jsonrpc\":\"2.0\",\"id\":4,\"method\":\"tools/call\",\"params\":{\"name\":\"modify_gmail_message_labels\",\"arguments\":{\"user_google_email\":\"$EMAIL_FROM\",\"message_id\":\"$mid\",\"add_label_ids\":[$labels]}}}" >/dev/null \
    || echo "notify.sh: sent, but labelling failed" >&2
  return 0
}

send_imessage() {
  secret_failed imessage IMESSAGE_TO && return 1
  if [ -z "${IMESSAGE_TO:-}" ]; then
    echo "notify.sh: IMESSAGE_TO not set (export it, or copy local-notify/.env.example to $NOTIFY_ENV_FILE)" >&2
    return 2
  fi
  osascript \
    -e 'on run {target, msg}' \
    -e 'tell application "Messages"' \
    -e 'set targetService to 1st service whose service type = iMessage' \
    -e 'send msg to buddy target of targetService' \
    -e 'end tell' \
    -e 'end run' \
    "$IMESSAGE_TO" "$TITLE: $MESSAGE"
}

# A channel this machine was never given credentials for is not a failure: on a
# work profile there is no google_workspace_mcp to mail through, and saying
# "failed" put a line in every cron log about a channel that profile will never
# have. Exit 2 from a send_* means not configured; 1 means it tried and could
# not deliver.
dispatch() { # $1 = channel name, $2 = sender function
  # rc captured, not tested via $? in an elif: the status there is the one the
  # if-condition left behind, which is easy to clobber and easy to misread.
  "$2" && rc=0 || rc=$?
  case "$rc" in
    0) DELIVERED="$DELIVERED $1" ;;
    2) SKIPPED="$SKIPPED $1" ;;
    *) FAILED="$FAILED $1" ;;
  esac
}

OLDIFS=$IFS; IFS=','
for ch in $CHANNELS; do
  IFS=$OLDIFS
  case "$ch" in
    local)    dispatch local    send_local ;;
    ntfy)     dispatch ntfy     send_ntfy ;;
    imessage) dispatch imessage send_imessage ;;
    email)    dispatch email    send_email ;;
    *) echo "notify.sh: unknown channel '$ch' (local|ntfy|imessage|email)" >&2; FAILED="$FAILED $ch" ;;
  esac
done
IFS=$OLDIFS

[ -n "$SKIPPED" ] && echo "notify.sh: not configured here, skipped:$SKIPPED" >&2

# Nothing delivered and nothing even tried: this machine cannot reach its owner
# at all. Always an error, -b or not — the whole point of -b is that ANOTHER
# channel carried the message, and here none did.
if [ -z "$DELIVERED" ] && [ -z "$FAILED" ]; then
  echo "notify.sh: no notification channel is configured on this machine" >&2
  exit 1
fi

if [ -n "$FAILED" ]; then
  echo "notify.sh: failed channels:$FAILED" >&2
  # -b treats the alert as delivered as long as one channel carried it. The
  # caller still sees which channel died on stderr; it just is not told the
  # notification failed when the user's phone already buzzed.
  if [ "$BEST_EFFORT" = 1 ] && [ -n "$DELIVERED" ]; then
    echo "notify.sh: delivered via:$DELIVERED (best effort)" >&2
    exit 0
  fi
  exit 1
fi
