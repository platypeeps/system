#!/bin/sh
# Scoped AWS access for coding agents, one IAM user per account. Each account
# is a file in <config>/aws-setup/accounts/ naming its id, admin profile, agent profile and access
# level (readonly, operator, sandbox); the level decides the policy rendered
# for that account's agent user. The IAM policy simulator checks every policy
# before it is applied and again against the user it was attached to.
# Usage: aws-setup.sh accounts | render|simulate|apply|keys|rotate|revoke-old|check|audit <account>
#        aws-setup.sh events <account> [hours]
#
# This file only finds and sources the account file; aws_setup.py does the
# work (aws_setup_policy.py renders and checks, aws_setup_replies.py reads
# the aws CLI's answers). `help` prints the full help.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"
PY="${PYTHON:-python3}"
# Run the suite before any setting below is set and exported: an exported
# AWS_SETUP_ACCOUNTS_DIR would override every test's own config folder.
if [ "${1:-}" = test ]; then
  shift
  exec "$PY" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
fi
# Account files and shared settings are private, so they live outside the
# checkout: <config>/aws-setup/accounts/<name>.env and <config>/aws-setup/.env.
# AWS_SETUP_ACCOUNTS_DIR names another accounts folder.
AWS_SETUP_ACCOUNTS_DIR="${AWS_SETUP_ACCOUNTS_DIR:-$(st_config_dir aws-setup)/accounts}"
st_source_env aws-setup

# Defaults before an account file is sourced, so the file may override them
# (POLICY_NAME above all). aws_setup.py reads every name below from its
# environment.
POLICY_NAME="${POLICY_NAME:-agent-base}"
MANAGED_TAG_KEY="${MANAGED_TAG_KEY:-claude-managed}"
SIMULATE_PROFILE="${SIMULATE_PROFILE:-default}"
# The trail `audit` keeps; one per AWS account, shared by its account files.
AUDIT_TRAIL="${AUDIT_TRAIL:-deployment-audit}"
DRY_RUN="${DRY_RUN:-0}"
# A new access key can take a while to become usable. Overridable so a suite
# watching a probe give up does not sleep a real minute to see it.
KEY_PROPAGATION_TRIES="${KEY_PROPAGATION_TRIES:-12}"
KEY_PROPAGATION_SLEEP="${KEY_PROPAGATION_SLEEP:-5}"
# Written on the managed policy when this tool creates it, and demanded again
# before a later run replaces that policy's default version.
POLICY_OWNER_TAG_KEY="${POLICY_OWNER_TAG_KEY:-managed-by}"
POLICY_OWNER_TAG_VALUE="${POLICY_OWNER_TAG_VALUE:-local-aws-setup}"
export AWS_SETUP_ACCOUNTS_DIR POLICY_NAME MANAGED_TAG_KEY SIMULATE_PROFILE AUDIT_TRAIL \
  DRY_RUN KEY_PROPAGATION_TRIES KEY_PROPAGATION_SLEEP POLICY_OWNER_TAG_KEY POLICY_OWNER_TAG_VALUE

usage() {
  echo "usage: $(basename "$0") accounts | test | render|simulate|apply|keys|rotate|revoke-old|check|audit <account> | events <account> [hours]" >&2
}

# printf, not echo: sh's echo turns a quoted "\n" into a real line break.
die() {
  printf 'aws-setup.sh: %s\n' "$*" >&2
  exit 1
}

# Source one account file, as the account format has always been read, and
# export what it set. aws_setup.py validates every value before any call.
load_account() {
  ACCOUNT=$1
  case "$ACCOUNT" in
    ""|*[!a-z0-9-]*) die "account name must be lowercase letters, digits or dashes: '$ACCOUNT'" ;;
  esac
  file="$AWS_SETUP_ACCOUNTS_DIR/$ACCOUNT.env"
  [ -f "$file" ] || die "no account file $file (copy local-aws-setup/accounts/example.env.example to $file)"
  ACCOUNT_ID="" LEVEL="" ADMIN_PROFILE="" AGENT_USER="" AGENT_PROFILE=""
  AGENT_REGION="" S3_BUCKETS="" EXTRA_POLICIES="" PASS_ROLE_ARNS="" AUDIT_BUCKET=""
  # shellcheck disable=SC1090
  . "$file"
  export ACCOUNT_ID LEVEL ADMIN_PROFILE AGENT_USER AGENT_PROFILE AGENT_REGION S3_BUCKETS \
    EXTRA_POLICIES PASS_ROLE_ARNS AUDIT_BUCKET
}

cmd_accounts() {
  found=0
  for f in "$AWS_SETUP_ACCOUNTS_DIR"/*.env; do
    [ -f "$f" ] || continue
    found=1
    (name=$(basename "$f" .env)
     load_account "$name"
     "$PY" "$DIR/aws_setup.py" line "$name")
  done
  [ "$found" = 1 ] || echo "no accounts yet; copy local-aws-setup/accounts/example.env.example to $AWS_SETUP_ACCOUNTS_DIR/<name>.env"
}

case "${1:-}" in
  accounts) cmd_accounts ;;
  render|simulate|apply|keys|rotate|revoke-old|check|audit|events)
    [ -n "${2:-}" ] || { echo "usage: $(basename "$0") $1 <account>" >&2; exit 1; }
    load_account "$2"
    # exec: a signal reaches the process holding the probe's secret file.
    # events takes [hours], 24 when absent; an empty one is refused.
    if [ "$1" = events ]; then
      exec "$PY" "$DIR/aws_setup.py" events "$2" "${3-24}"
    fi
    exec "$PY" "$DIR/aws_setup.py" "$1" "$2" ${3:+"$3"} ;;
  -h|--help|help) exec "$PY" "$DIR/aws_setup.py" help ;;
  *)
    usage
    exit 1
    ;;
esac
