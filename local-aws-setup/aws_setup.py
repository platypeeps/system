"""The commands behind `aws-setup.sh`: render, simulate, apply, keys, rotate,
revoke-old, check, audit and events, one account at a time.

aws-setup.sh sources the account file and exports its names, then runs
`aws_setup.py <command> <account> [arg]`; see Account in aws_setup_policy.py.
Every aws call is bounded by CALL_TIMEOUT. A refusal prints one
`aws-setup.sh: ` line on stderr and exits 1; a mutating call that fails
exits with the aws CLI's own status, as the shell's `set -e` did.
"""

import datetime
import fnmatch
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import aws_setup_policy as policy
import aws_setup_vault as vault
import aws_setup_replies as replies

HERE = pathlib.Path(__file__).resolve().parent
CALL_TIMEOUT = 300
# The events review asks every enabled region in turn; each of its calls is
# bounded by its own timeout, this bounds the whole.
REVIEW_TIMEOUT = 3600
# IAM keeps at most five versions of a managed policy.
MAX_POLICY_VERSIONS = 5

HELP = """\
usage: aws-setup.sh accounts | test
       aws-setup.sh render|simulate|apply|keys|rotate|revoke-old|check|audit <account>
       aws-setup.sh events <account> [hours]

  accounts  list the account files in ./accounts.
  test      run the unittest suite in ./tests (extra args go to unittest).
  render    print base policy JSON, or render <account> <extra-policy-name>.
  simulate  run the IAM policy simulator against the rendered policy before
            anything is applied (read-only; runs as SIMULATE_PROFILE).
  apply     confirm ADMIN_PROFILE is really ACCOUNT_ID, then create or version
            POLICY_NAME and every EXTRA_POLICIES policy and attach them to
            AGENT_USER. Existing policies must carry this tool's ownership tag.
            The user must already exist. DRY_RUN=1 prints the mutating calls.
  keys      create an access key for AGENT_USER, store it in 1Password as
            the registry name aws-<account>-<user>-key, and point
            AGENT_PROFILE's credential_process at local-secrets'
            `secrets.sh get`; ~/.aws/credentials holds no agent key.
            Refuses a profile holding a static key unless the registry
            names a stored one, and runs only from a terminal. When 1Password already holds the account's key (a
            second machine), it points the profile at that key and makes
            none. The secret is never printed and never reaches a
            command line; a key that never answers is deleted again. Not
            dry-runnable: it always creates a real key, so DRY_RUN=1 is
            refused rather than ignored.
  rotate    create a new key, prove it answers as AGENT_USER, store it as
            keys does, and point the profile at it. The old key and its
            item stay live for machines that have not pulled the registry
            line; the profile goes back to the old key if it does not take
            the new one; a static key moves to 1Password. A static key that
            another machine's rotate replaced gives way to the stored key,
            and no key is made. Refuses without a terminal. Not
            dry-runnable either.
  revoke-old
            once every machine pulled the registry line and ran keys or
            rotate after it, revoke each key of
            AGENT_USER but the one this machine reads and the one the
            registry names, with its 1Password item. Refuses a key newer
            than every key it keeps (pull the registry first), and refuses
            without a terminal and under DRY_RUN=1.
  check     confirm AGENT_PROFILE is AGENT_USER in ACCOUNT_ID, then simulate the
            level's allowed and denied actions against the user's attached
            policies. Exits 1 on any mismatch.
  audit     as ADMIN_PROFILE, keep AUDIT_BUCKET (versioned, private) and
            the multi-region CloudTrail trail AUDIT_TRAIL writing to it, and
            start the trail. Safe to rerun; refuses, before any write, an
            existing trail that differs from the one it creates (bucket,
            key prefix, home region, multi-region, log file validation,
            management write events). DRY_RUN=1 prints the writes.
  events    review SSM SendCommand, StartSession, ResumeSession,
            TerminateSession, and the association, automation, change
            request, maintenance window and document version calls the
            README lists (each of these is UNLOGGED), of the last
            [hours] (default 24, at most 2160) in every enabled region,
            as ADMIN_PROFILE. Run it with the deployer's account file.
            Flags UNEXPECTED (a principal other than AGENT_USER),
            UNLOGGED (output outside AUDIT_BUCKET/ssm-output/, or not
            found there) and UNREVIEWED (any other SSM write; reads and
            an EC2 instance's own heartbeats are skipped), and exits 1 on
            any; TUNNEL marks a port-forwarding session, whose
            content no log records.

Levels:
  readonly  describe/list/metrics; get on listed buckets.
  operator  readonly + start/stop/reboot and read the console output of
            instances tagged MANAGED_TAG_KEY=true; put on listed buckets.
            The level for an evaluated agent beside a deployer user.
  sandbox   operator + launch instances tagged at launch, terminate tagged
            instances; clean up tagged resources in the configured
            account/region; delete on listed buckets.
  All levels deny IAM administration, role assumption, CloudTrail tampering including its
  event selectors, changing an instance attribute, bucket policy/ACL and
  public access block changes, KMS key deletion, changing the managed tag,
  and acting on an instance that does not carry it. They also deny every
  route to a disk: snapshots, images, volume moves, EBS direct reads, EC2
  Instance Connect, and a launch from an image or snapshot that amazon or
  Canonical does not own. Below sandbox they deny every launch.

Account file <config>/aws-setup/accounts/<name>.env, where <config> is
$SYSTEM_TOOLS_CONFIG (default ~/.config/system); AWS_SETUP_ACCOUNTS_DIR
names another folder. Start from local-aws-setup/accounts/example.env.example:
  ACCOUNT_ID     12-digit account id                         (required)
  LEVEL          readonly | operator | sandbox               (required)
  ADMIN_PROFILE  profile with IAM admin rights in the account (required by
                 apply, keys, rotate and check)
  AGENT_USER     IAM user the agent runs as                  (default: agent)
  AGENT_PROFILE  CLI profile reading its key                 (default: agent-<name>)
  AGENT_REGION   region written to AGENT_PROFILE             (default: us-east-1)
  S3_BUCKETS     space-separated bucket names                (default: none)
  POLICY_NAME    managed policy name in this account; overrides the shared
                 setting below, e.g. where another agent-base already exists
  EXTRA_POLICIES space-separated managed policy names         (default: none)
                 JSON in <accounts>/<name>.policies/<policy-name>.json
  PASS_ROLE_ARNS exact same-account role ARNs passed only to EC2 (default: none)
                 sandbox only; audit role privileges and consumers before use
  AUDIT_BUCKET   bucket for the CloudTrail trail and SSM command output
                 (default: none); every level denies cleaning it

Shared settings (environment, or <config>/aws-setup/.env — see .env.example):
  POLICY_NAME       managed policy name            (default: agent-base;
                    an account file may set its own)
  MANAGED_TAG_KEY   tag marking agent-managed EC2  (default: claude-managed)
  SIMULATE_PROFILE  profile used by simulate       (default: default)
  AUDIT_TRAIL       trail name audit keeps         (default: deployment-audit)
"""


class Die(Exception):
    """Refuse: the message becomes one `aws-setup.sh: ` line, exit 1."""


def warn(message):
    sys.stderr.write("aws-setup.sh: %s\n" % message)
    sys.stderr.flush()


def run(argv, stdout=subprocess.PIPE, stderr=None, stdin_text=None, env=None,
        timeout=CALL_TIMEOUT):
    """Run one command, bounded. Returns (status, stdout without its
    trailing newlines), as a shell command substitution reads it. stderr
    passes through unless the caller silences or captures it.
    """
    sys.stdout.flush()
    try:
        done = subprocess.run(argv, stdout=stdout, stderr=stderr, env=env, timeout=timeout,
                              input=stdin_text, encoding="utf-8", errors="replace",
                              stdin=None if stdin_text is not None else subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        warn("%s gave no answer in %d seconds" % (" ".join(argv[:1] + [
            a for a in argv[1:] if not a.startswith("-")][:3]), timeout))
        return 124, ""
    except OSError as error:
        warn("%s: %s" % (argv[0], error.strerror))
        return 127 if isinstance(error, FileNotFoundError) else 126, ""
    return done.returncode, (done.stdout or "").rstrip("\n")


def must(status):
    """A step the shell ran bare under `set -e`: a failure ends the run with
    the command's own status."""
    if status != 0:
        raise SystemExit(status)


class Setup:
    """One account's commands."""

    def __init__(self, account):
        self.a = account

    # --- calls ---------------------------------------------------------------

    def aws(self, profile, region, *args, **kw):
        return run(["aws", "--profile", profile, "--region", region, *args], **kw)

    # `aws login` profiles carry no region, and the CLI refuses calls without
    # one, so every admin call passes one. An explicit --profile removes the
    # environment provider from the credential chain, so the profile alone
    # decides which principal answers.
    def admin(self, *args, **kw):
        return self.aws(self.a.admin_profile, self.a.agent_region, *args, **kw)

    def admin_mutate(self, *args, **kw):
        """A mutating admin call: printed on stderr instead under DRY_RUN=1."""
        if self.a.dry_run == "1":
            warn_line = "DRY_RUN: aws --profile %s --region %s%s" % (
                self.a.admin_profile, self.a.agent_region, "".join(" " + x for x in args))
            sys.stderr.write(warn_line + "\n")
            return 0, ""
        return self.admin(*args, **kw)

    def configure_get(self, field):
        status, out = run(["aws", "configure", "get", field, "--profile", self.a.agent_profile],
                          stderr=subprocess.DEVNULL)
        return status, out

    # --- guards --------------------------------------------------------------

    def require_admin_profile(self):
        if not self.a.admin_profile:
            raise Die("%s: ADMIN_PROFILE is required" % self.a.name)

    def require_aws(self):
        if shutil.which("aws") is None:
            raise Die("aws CLI not found (brew install awscli)")

    def require_admin_account(self):
        """Refuse to touch an account through a profile that belongs to
        another one. The profile must be listed by its exact name."""
        a = self.a
        _, listed = run(["aws", "configure", "list-profiles"])
        if a.admin_profile not in listed.split("\n"):
            raise Die("ADMIN_PROFILE '%s' does not exist yet; create it with: aws login --profile %s"
                      % (a.admin_profile, a.admin_profile))
        status, got = self.admin("sts", "get-caller-identity", "--query", "Account",
                                 "--output", "text")
        if status != 0:
            raise Die("ADMIN_PROFILE '%s' has no valid session (try: aws login --profile %s)"
                      % (a.admin_profile, a.admin_profile))
        if got != a.account_id:
            raise Die("ADMIN_PROFILE '%s' is account %s, but '%s' is %s"
                      % (a.admin_profile, got, a.name, a.account_id))

    def refuse_dry_run(self, command):
        # keys and rotate have no printing path: they create and store a real
        # access key whatever DRY_RUN says.
        if self.a.dry_run == "1":
            raise Die("%s cannot be dry-run: it changes a real access key. "
                      "Unset DRY_RUN to run it." % command)

    def agent_user_arn(self):
        """The agent user's real ARN, path and all, asked of IAM each time:
        an ARN rebuilt from the account id is right only at the root path."""
        a = self.a
        status, arn = self.admin("iam", "get-user", "--user-name", a.agent_user,
                                 "--query", "User.Arn", "--output", "text",
                                 stderr=subprocess.DEVNULL)
        if status != 0 or not fnmatch.fnmatchcase(arn, "arn:aws:iam::*:user/*"):
            raise Die("IAM user '%s' not found in %s; create it: aws iam create-user --profile %s "
                      "--user-name %s" % (a.agent_user, a.account_id, a.admin_profile, a.agent_user))
        return arn

    def require_agent_user(self):
        """The agent user carries exactly what this tool attaches: no groups,
        no inline policies, no unconfigured managed policy."""
        a = self.a
        allowed = [a.policy_arn(a.policy_name)] + [a.policy_arn(p) for p in a.extras]
        attachment_filter = " && ".join("PolicyArn!='%s'" % arn for arn in allowed)
        self.agent_user_arn()
        extra = ""
        for call, query, what, label in (
                ("list-groups-for-user", "Groups[].GroupName", "the groups", "groups"),
                ("list-user-policies", "PolicyNames", "the inline policies", "inline policies"),
                ("list-attached-user-policies",
                 "AttachedPolicies[?%s].PolicyName" % attachment_filter,
                 "the attached policies", "other managed policies")):
            status, found = self.admin("iam", call, "--user-name", a.agent_user,
                                       "--query", query, "--output", "text")
            if status != 0:
                raise Die("could not list %s of '%s' in %s" % (what, a.agent_user, a.account_id))
            if found not in ("", "None"):
                extra += " %s (%s)" % (label, found)
        if extra:
            raise Die("IAM user '%s' in %s carries unconfigured permissions beyond %s %s:%s; "
                      "detach them, or what this renders is not what the agent can do"
                      % (a.agent_user, a.account_id, a.policy_name, a.extra_policies, extra))

    def require_policy_is_ours(self, arn):
        """The name is not an identity: refuse to version a policy this tool
        did not create, by its ownership tag's exact value."""
        a = self.a
        status, value = self.admin("iam", "list-policy-tags", "--policy-arn", arn, "--query",
                                   "Tags[?Key=='%s'].Value" % a.policy_owner_tag_key,
                                   "--output", "text")
        if status != 0:
            raise Die("could not read the tags of %s" % arn)
        if value != a.policy_owner_tag_value:
            raise Die("%s exists but carries no %s=%s tag, so this tool did not create it; adopt it "
                      "deliberately with: aws iam tag-policy --profile %s --policy-arn %s --tags "
                      "Key=%s,Value=%s" % (arn, a.policy_owner_tag_key, a.policy_owner_tag_value,
                                           a.admin_profile, arn, a.policy_owner_tag_key,
                                           a.policy_owner_tag_value))

    # --- policies ------------------------------------------------------------

    def extra_text(self, name):
        with open(os.path.join(self.a.policies_dir, name + ".json"), encoding="utf-8",
                  errors="surrogateescape", newline="") as handle:
            return handle.read()

    def named_policy(self, selected):
        """The text of the base policy or a configured supplemental one."""
        a = self.a
        selected = selected or a.policy_name
        if selected == a.policy_name:
            return policy.dumps(policy.base_policy(a))
        if selected in a.extras:
            return self.extra_text(selected)
        raise Die("%s: policy '%s' is not configured" % (a.name, selected))

    def validate_document(self, path):
        status, _ = run([sys.executable, str(HERE / "validate-policies.py"), "--document", path],
                        stdout=None)
        return status == 0

    def apply(self):
        a = self.a
        self.require_admin_profile()
        self.require_aws()
        # A dry run prints the calls it would make and needs no session.
        if a.dry_run != "1":
            self.require_admin_account()
            self.require_agent_user()
        names = [a.policy_name] + a.extras
        with tempfile.TemporaryDirectory() as folder:
            exists = set()
            # Check every ownership guard before the first create, version,
            # or attach.
            for name in names:
                path = os.path.join(folder, name + ".json")
                with open(path, "w", encoding="utf-8", errors="surrogateescape",
                          newline="") as handle:
                    handle.write(self.named_policy(name))
                if not self.validate_document(path):
                    raise Die("%s: invalid rendered policy %s" % (a.name, name))
                arn = a.policy_arn(name)
                status, _ = self.admin("iam", "get-policy", "--policy-arn", arn,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if status == 0:
                    self.require_policy_is_ours(arn)
                    exists.add(name)
            for name in names:
                arn = a.policy_arn(name)
                document = "file://" + os.path.join(folder, name + ".json")
                if name in exists:
                    self.prune_policy_versions(arn)
                    must(self.admin_mutate("iam", "create-policy-version", "--policy-arn", arn,
                                           "--policy-document", document, "--set-as-default",
                                           stdout=subprocess.DEVNULL)[0])
                    print("updated %s (new default version, level %s)" % (arn, a.level))
                else:
                    must(self.admin_mutate(
                        "iam", "create-policy", "--policy-name", name, "--description",
                        "Scoped %s access for coding agents (local-aws-setup)" % a.level,
                        "--policy-document", document, "--tags",
                        "Key=%s,Value=%s" % (a.policy_owner_tag_key, a.policy_owner_tag_value),
                        stdout=subprocess.DEVNULL)[0])
                    print("created %s (level %s)" % (arn, a.level))
                must(self.admin_mutate("iam", "attach-user-policy", "--user-name", a.agent_user,
                                       "--policy-arn", arn, stdout=None)[0])
                print("attached %s to %s in %s" % (name, a.agent_user, a.name))

    def prune_policy_versions(self, arn):
        status, versions = self.admin("iam", "list-policy-versions", "--policy-arn", arn,
                                      "--query", "Versions[?IsDefaultVersion==`false`].VersionId",
                                      "--output", "text")
        must(status)
        oldest = replies.oldest_to_prune(versions, MAX_POLICY_VERSIONS)
        if oldest:
            must(self.admin_mutate("iam", "delete-policy-version", "--policy-arn", arn,
                                   "--version-id", oldest, stdout=None)[0])

    # --- keys ----------------------------------------------------------------

    def propagation(self):
        """KEY_PROPAGATION_TRIES and _SLEEP, checked before any key exists."""
        a = self.a
        tries, pause = a.key_propagation_tries, a.key_propagation_sleep
        if not tries.isascii() or not tries.isdigit() or len(tries) > 4:
            raise Die("KEY_PROPAGATION_TRIES must be a whole number: '%s'" % tries)
        try:
            seconds = float(pause)
        except ValueError:
            seconds = -1.0
        if not 0 <= seconds <= 3600:
            raise Die("KEY_PROPAGATION_SLEEP must be a number of seconds from 0 to 3600: '%s'"
                      % pause)
        self.tries, self.pause = int(tries), seconds

    def probe_identity(self, key_id, secret):
        """The ARN a key pair really answers as, or "". The pair goes into a
        0600 credentials file of its own under a private directory, removed
        however this process leaves (the signal handlers raise), so a key is
        proved before AGENT_PROFILE is touched."""
        folder = tempfile.mkdtemp()
        try:
            path = os.path.join(folder, "credentials")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("[probe]\naws_access_key_id = %s\naws_secret_access_key = %s\n"
                             % (key_id, secret))
            env = dict(os.environ, AWS_SHARED_CREDENTIALS_FILE=path,
                       AWS_CONFIG_FILE=os.path.join(folder, "config"))
            status, arn = self.aws("probe", self.a.agent_region, "sts", "get-caller-identity",
                                   "--query", "Arn", "--output", "text",
                                   stderr=subprocess.DEVNULL, env=env)
            return arn if status == 0 else ""
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def wait_for_key(self, want, key_id, secret):
        """Wait until a new key answers as `want`. A key that answers as
        somebody else is the failure this catches, not propagation delay,
        so it does not wait. Neither side may be empty."""
        if not want:
            return False
        tries = 0
        while True:
            got = self.probe_identity(key_id, secret)
            if got and got == want:
                return True
            if got:
                sys.stderr.write("aws-setup.sh: the new key answers as '%s', not '%s'\n"
                                 % (got, want))
                return False
            tries += 1
            if tries >= self.tries:
                return False
            time.sleep(self.pause)

    def write_profile(self, key_id, secret, token=""):
        """Write a key pair into AGENT_PROFILE with the secret on stdin: the
        wizard reads all four answers from the pipe, so the secret is in no
        process's arguments. The empty fourth answer keeps the output format.
        A session token, which the wizard does not ask for, goes into the
        credentials file directly (sd:14051)."""
        status, _ = run(["aws", "configure", "--profile", self.a.agent_profile],
                        stdout=subprocess.DEVNULL,
                        stdin_text="%s\n%s\n%s\n\n" % (key_id, secret, self.a.agent_region))
        if status != 0:
            return False
        try:
            if token:
                vault.put_static(self.a.agent_profile, "aws_session_token", token)
        except (OSError, ValueError):
            return False
        return True

    def discard_key(self, key_id):
        """Delete a key that must not stay live, saying so if it cannot."""
        status, _ = self.admin("iam", "delete-access-key", "--user-name", self.a.agent_user,
                               "--access-key-id", key_id, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        if status != 0:
            sys.stderr.write("aws-setup.sh: could not delete the unusable key %s; delete it by "
                             "hand\n" % key_id)

    def secret_name(self):
        return vault.name(self.a.name, self.a.agent_user)

    def require_stable_path(self):
        """keys and rotate write the secrets.sh path into the profile: one
        a removed worktree takes with it is refused before any key is made
        (review of sd:13913)."""
        try:
            vault.secrets_sh()
        except vault.Failed as error:
            raise Die(error) from None

    def require_terminal(self, command):
        """keys and rotate write 1Password, which asks on a terminal; a job
        has only the read-only service account (ruling #128728)."""
        if not sys.stdin.isatty():
            raise Die("%s writes 1Password: run it from a terminal" % command)

    def held(self):
        """(key id, secret, session token) the profile holds now: a static
        key with its secret and token, else the key its credential_process
        reads with no secret, else empty strings. An empty field is no key.
        The token is kept so a restore puts every field back (sd:14051)."""
        status, key_id = self.configure_get("aws_access_key_id")
        if status == 0 and key_id:
            status, secret = self.configure_get("aws_secret_access_key")
            got, token = self.configure_get("aws_session_token")
            return key_id, secret if status == 0 else "", token if got == 0 else ""
        # The registry and 1Password are shared by every machine, so the key
        # they hold is the account's whatever this machine's profile says: a
        # second machine never makes a key of its own (review of sd:13913).
        return vault.held_key_id(self.secret_name()), "", ""

    def profile_uses(self, secret, key_id):
        """Does the CLI read `key_id` for AGENT_PROFILE? No static key, which
        it reads before credential_process; this tool's credential_process,
        which reads `key_id`; and an answer as the agent user. The ARN alone
        proves nothing: the old key answers as the agent too."""
        a = self.a
        status, static = self.configure_get("aws_access_key_id")
        if status == 0 and static:
            warn("profile %s still holds the static key %s, which the CLI reads first"
                 % (a.agent_profile, static))
            return False
        status, process = self.configure_get("credential_process")
        if status != 0 or process != vault.process_command(secret):
            warn("profile %s does not run %s" % (a.agent_profile, vault.process_command(secret)))
            return False
        return vault.held_key_id(secret) == key_id and self.profile_is_agent()

    def use_vault(self, secret):
        """Point AGENT_PROFILE at the vault: credential_process and region,
        then no static key, which the CLI would read first. False when a
        step failed."""
        a = self.a
        try:
            command = vault.process_command(secret)
        except vault.Failed as error:
            warn(error)
            return False
        for field, value in (("credential_process", command),
                             ("region", a.agent_region)):
            if run(["aws", "configure", "set", field, value, "--profile", a.agent_profile],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)[0] != 0:
                return False
        try:
            vault.strip_static(a.agent_profile)
        except OSError as error:
            warn("could not take the static key out of %s: %s" % (vault.credentials_file(), error.strerror))
            return False
        return True

    def unstore(self, secret, previous, ref):
        """Put the registry line back as it was and delete the new item.
        False when the registry may still name the item: then the item and
        its key stay, as the profile reads them (sd:14051)."""
        try:
            vault.point(secret, previous)
        except OSError as error:
            # A write that failed may have left the old file in place.
            try:
                back = vault.current(secret) == previous
            except OSError:
                back = False
            if not back:
                warn("could not put the registry line for %s back: %s; the new key and its "
                     "1Password item %s were kept, as the registry names them; fix %s by hand"
                     % (secret, error.strerror, ref, vault.registry()))
                return False
        if not vault.drop(ref):
            warn("could not delete the 1Password item %s; delete it by hand" % ref)
        return True

    def store_new_key(self):
        """Create a key, prove it answers as AGENT_USER, store it in
        1Password, point the registry line and AGENT_PROFILE at it, and
        read it back through the profile's reader. Returns (key id, its
        item ref, the registry line before). A key that never answers, or
        that a later step does not take, is deleted again and the registry
        line put back before this raises Die, so a failed run leaves no
        live orphan key."""
        a = self.a
        # Resolve the identity first: a key that cannot be proved has
        # already been made by the time a later lookup fails.
        try:
            want = self.agent_user_arn()
        except Die as error:
            warn(error)
            want = ""
        if not want:
            raise Die("could not read the ARN of '%s' in %s" % (a.agent_user, a.account_id))
        # Read before the key exists: a registry that does not read after
        # create-access-key left a live key with no stored secret (sd:14051).
        name = self.secret_name()
        try:
            previous = vault.current(name)
        except OSError as error:
            raise Die("could not read the registry %s: %s; no key was made"
                      % (vault.registry(), error.strerror)) from None
        status, out = self.admin("iam", "create-access-key", "--user-name", a.agent_user,
                                 "--query", "AccessKey.[AccessKeyId,SecretAccessKey]",
                                 "--output", "text")
        if status != 0:
            # Never send the reader to revoke-old here: the other key may be
            # one another machine still reads (sd:14747).
            try:
                held = "it holds " + self.dated(self.live_keys())
            except Die as error:
                held = str(error)
            raise Die("could not create an access key for %s (a user holds at most two; "
                      "%s); revoke-old deletes every key but the one this machine reads, "
                      "so delete one only once no machine reads it" % (a.agent_user, held))
        # Key id and secret are whitespace-free.
        fields = out.split()
        if len(fields) < 2:
            raise Die("create-access-key returned no usable key for %s" % a.agent_user)
        key_id, secret = fields[0], fields[1]
        del out, fields
        # Any exit before the registry line is written deletes the key and
        # any item made for it: a Die, and an interrupt at 1Password's
        # approval prompt too, which no vault.Failed catches (review of
        # sd:13913). An orphan key would block the next keys and fill the
        # user's second key slot.
        ref, published, kept = None, False, False
        try:
            if not self.wait_for_key(want, key_id, secret):
                raise Die("new key %s never answered as %s in %s; it was deleted and %s was "
                          "left alone" % (key_id, a.agent_user, a.account_id, a.agent_profile))
            try:
                ref = vault.store(name, key_id, secret)
            except vault.Failed as error:
                raise Die("%s; key %s was deleted and %s was left alone"
                          % (error, key_id, a.agent_profile)) from error
            # A write that failed may still have moved the line: the
            # rollback below reads the registry again to tell.
            published = True
            try:
                vault.point(name, vault.new_line(name, ref))
            except OSError as error:
                raise Die("could not write the registry line for %s: %s"
                          % (name, error.strerror)) from error
            secret = None
            if not self.use_vault(name):
                raise Die("could not point profile %s at 1Password" % a.agent_profile)
            # The key was proved from a file of its own, which says nothing
            # about the profile: a static key, a role_arn or a source_profile
            # there can break it, or answer with another key, while the raw
            # key works.
            if not self.profile_uses(name, key_id):
                raise Die("profile %s did not authenticate as %s with %s"
                          % (a.agent_profile, a.agent_user, key_id))
            kept = True
        except BaseException as error:
            secret = None
            # An interrupt while the profile is verified unwinds as a Die
            # does: registry line back, item and key gone (review of
            # sd:13913); the caller puts the profile back. A registry that
            # did not go back still names the item: then the item and key
            # stay, and the error says so (sd:14051).
            if published:
                kept = not self.unstore(name, previous, ref)
            elif ref is not None and not vault.drop(ref):
                warn("could not delete the 1Password item %s; delete it by hand" % ref)
            if not kept:
                self.discard_key(key_id)
            if published and isinstance(error, Die):
                raise Die("%s; key %s was %s" % (error, key_id, "kept, as the registry still "
                                                 "names it" if kept else "deleted")) from error
            raise
        return key_id, ref, previous

    def live_keys(self):
        """{key id: CreateDate} of the agent user's keys. Raises Die when
        IAM does not answer or a date does not read: an unread list is no
        empty one."""
        a = self.a
        status, out = self.admin("iam", "list-access-keys", "--user-name", a.agent_user,
                                 "--query", "AccessKeyMetadata[].[AccessKeyId,CreateDate]",
                                 "--output", "text")
        rows = [line.split() for line in out.splitlines() if line.strip()]
        try:
            if status != 0 or any(len(row) != 2 for row in rows):
                raise ValueError
            return {row[0]: datetime.datetime.fromisoformat(row[1]) for row in rows}
        except ValueError:
            raise Die("could not list the access keys of %s; nothing was changed"
                      % a.agent_user) from None

    @staticmethod
    def dated(keys):
        """'KEY (created DATE), ...' for a live_keys() map, oldest first."""
        return ", ".join("%s (created %s)" % (key, keys[key].isoformat())
                         for key in sorted(keys, key=keys.get))

    def adopt_stored(self, old_id="", old_secret="", old_token=""):
        """Point AGENT_PROFILE at the key the registry line names: another
        machine stored it, or rotated past the static key this profile
        holds (review of sd:13913). Returns that key id, or "" when no line
        names one. A profile that does not take it gets its static key
        back before this raises Die."""
        a = self.a
        name = self.secret_name()
        if vault.current(name) is None:
            return ""
        stored = vault.held_key_id(name)
        if not stored:
            raise Die("the registry line %s in %s does not read; fix or remove it first; "
                      "no key was made" % (name, vault.registry()))
        if not (self.use_vault(name) and self.profile_uses(name, stored)):
            repair = (self.restore_old_profile(old_id, old_secret, old_token) if old_id
                      else "it was left alone")
            raise Die("profile %s could not read key %s from 1Password; %s"
                      % (a.agent_profile, stored, repair))
        return stored

    def revoke_old(self):
        """Revoke each key of AGENT_USER but the one this machine reads and
        the one its registry line names, with its 1Password item, once the
        operator says yes to the list. Run it once every machine pulled the
        registry line rotate wrote: rotate leaves the replaced key live for
        them (review of sd:13913)."""
        a = self.a
        self.require_admin_profile()
        self.require_aws()
        self.refuse_dry_run("revoke-old")
        self.require_terminal("revoke-old")
        self.require_admin_account()
        held = self.held()[0]
        if not held:
            raise Die("profile '%s' reads no key here; nothing was revoked" % a.agent_profile)
        keep = {held, vault.held_key_id(self.secret_name()) or held}
        live = self.live_keys()
        if not keep & set(live):
            raise Die("IAM lists none of %s for %s; nothing was revoked"
                      % (" ".join(sorted(keep)), a.agent_user))
        old = [key for key in live if key not in keep]
        # A key newer than every key kept is one this machine's registry has
        # not caught up with, and others may read it: never revoke it
        # (ruling on sd:13913).
        newest = max(live[key] for key in keep if key in live)
        newer = [key for key in old if live[key] > newest]
        if newer:
            raise Die("key %s is newer than every key this machine keeps (%s): pull the "
                      "registry first (machine-setup apply); nothing was revoked"
                      % (" ".join(newer), " ".join(sorted(keep))))
        if not old:
            print("nothing to revoke: %s holds only %s" % (a.agent_user, " ".join(sorted(keep))))
            return
        # Pulling the registry is not enough: a machine still on its static
        # key reads the old key until it runs keys or rotate (review of
        # sd:13913).
        print("every machine must have run 'keys %s' or 'rotate %s' after pulling the "
              "registry: one still on its static key uses the old key until then"
              % (a.name, a.name))
        # Another machine may still read a key listed here: delete only on a
        # yes typed for this list (sd:14747).
        print("revoke-old deletes %s" % self.dated({key: live[key] for key in old}))
        sys.stdout.write("revoke these keys and their 1Password items? [y/N] ")
        sys.stdout.flush()
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            print("nothing was revoked")
            return
        for key in old:
            must(self.admin("iam", "delete-access-key", "--user-name", a.agent_user,
                            "--access-key-id", key, stdout=None)[0])
            ref = "op://%s/%s-%s/credential" % (vault.vault(), self.secret_name(), key.lower())
            if not vault.drop(ref):
                warn("could not delete the 1Password item %s; if it exists, delete it by hand"
                     % vault.title_of(ref))
            print("revoked %s" % key)

    def profile_is_agent(self):
        """Does AGENT_PROFILE itself answer as the agent user? Both sides are
        checked for emptiness rather than trusted to be there."""
        try:
            want = self.agent_user_arn()
        except Die as error:
            warn(error)
            return False
        status, got = self.aws(self.a.agent_profile, self.a.agent_region, "sts",
                               "get-caller-identity", "--query", "Arn", "--output", "text",
                               stderr=subprocess.DEVNULL)
        return status == 0 and got != "" and got == want

    def keys(self):
        a = self.a
        self.require_admin_profile()
        self.require_aws()
        self.refuse_dry_run("keys")
        self.require_terminal("keys")
        self.require_stable_path()
        self.propagation()
        status, static = self.configure_get("aws_access_key_id")
        name = self.secret_name()
        if status == 0 and static and vault.current(name) is None:
            raise Die("profile '%s' already has a key; use 'rotate %s' to replace it"
                      % (a.agent_profile, a.name))
        self.require_admin_account()
        # Another machine stored the account's key: read it, never make a
        # second one, which takes the user's last key slot and strands the
        # first live once the registry moves; a static key here gives way
        # to it (review of sd:13913).
        stored = self.adopt_stored(*self.held()) if static else self.adopt_stored()
        if stored:
            print("key %s is already in 1Password (%s); profile %s reads it through "
                  "credential_process" % (stored, name, a.agent_profile))
            return
        # No registry line, yet the user may hold a key another machine made
        # and this one has not pulled: a second key strands it (review of
        # sd:13913).
        held = list(self.live_keys())
        if held:
            raise Die("%s already holds key %s, which no registry line here names: pull the "
                      "registry (machine-setup apply) and run 'keys %s' again, or 'rotate %s' "
                      "where a profile holds it; no key was made"
                      % (a.agent_user, " ".join(held), a.name, a.name))
        key_id, _, _ = self.store_new_key()
        print("stored key %s in 1Password (%s); profile %s reads it through credential_process"
              % (key_id, name, a.agent_profile))

    def restore_old_profile(self, old_id, old_secret, old_token=""):
        """Put AGENT_PROFILE back to the key it held; say what happened. A
        key in 1Password is back once its registry line is."""
        if self.held()[0] == old_id:
            return "the profile still holds it"
        if old_secret and self.write_profile(old_id, old_secret, old_token):
            return "the profile was put back"
        return "write %s back into %s by hand" % (old_id, self.a.agent_profile)

    def rotate(self):
        a = self.a
        self.require_admin_profile()
        self.require_aws()
        self.refuse_dry_run("rotate")
        self.require_terminal("rotate")
        self.require_stable_path()
        self.propagation()
        # Kept so the profile can be put back exactly as it was: a static
        # key with its secret, or a 1Password one by its registry line.
        old_id, old_secret, old_token = self.held()
        if not old_id:
            raise Die("profile '%s' has no key; use 'keys %s' first" % (a.agent_profile, a.name))
        self.require_admin_account()
        # A static key here that another machine's rotate replaced: take the
        # stored key, make none (review of sd:13913).
        if old_secret:
            stored = vault.held_key_id(self.secret_name())
            if stored and stored != old_id:
                self.adopt_stored(old_id, old_secret, old_token)
                print("profile %s held %s; it now reads %s from 1Password, which another "
                      "machine's rotate made; %s stays active until 'revoke-old %s'"
                      % (a.agent_profile, old_id, stored, old_id, a.name))
                return
        # The old key stays live until the new one has answered; a store that
        # failed part-way may have moved the profile, so roll back then too.
        try:
            new_id, _, _ = self.store_new_key()
        except Die as error:
            warn(error)
            repair = self.restore_old_profile(old_id, old_secret, old_token)
            raise Die("could not store a new key for %s; %s is still active and %s"
                      % (a.agent_user, old_id, repair)) from error
        except (SystemExit, KeyboardInterrupt):
            # Interrupted: the profile goes back as for a Die, then the
            # interrupt goes on (review of sd:13913).
            warn("interrupted; %s is still active and %s"
                 % (old_id, self.restore_old_profile(old_id, old_secret, old_token)))
            raise
        del old_secret, old_token
        # Another machine's registry checkout still names the old item until
        # it pulls: the old key and its item stay live until revoke-old
        # (review of sd:13913).
        print("rotated %s -> %s; %s stays active: once every machine pulled the new "
              "registry line, run 'revoke-old %s'" % (old_id, new_id, old_id, a.name))

    # --- simulator -----------------------------------------------------------

    def run_expectations(self, profile, principal=None):
        """Simulate every expectation: the rendered policies, or with
        `principal` the policies attached to that ARN."""
        a = self.a
        documents = []
        if principal is None:
            # Passed inline: file:// makes the CLI parse the JSON as the list
            # itself, which the API rejects as "invalid content".
            documents = [self.extra_text(p).rstrip("\n") for p in reversed(a.extras)]
            documents.append(policy.dumps(policy.base_policy(a)).rstrip("\n"))
        failures = 0
        for item in policy.expectations(a):
            if item is None:
                raise Die("%s: S3_BUCKETS is set but names no bucket to check: '%s'"
                          % (a.name, a.s3_buckets))
            want, action, resource, context = item
            label = "%s %s%s" % (action, resource, " [%s]" % " ".join(context) if context else "")
            args = ["--action-names", action, "--resource-arns", resource,
                    "--query", "EvaluationResults[0].EvalDecision", "--output", "text"]
            if context:
                args += ["--context-entries"] + policy.context_entries(context)
            if principal is None:
                head = ["iam", "simulate-custom-policy", "--policy-input-list"] + documents
            else:
                head = ["iam", "simulate-principal-policy", "--policy-source-arn", principal]
            status, got = self.aws(profile, a.agent_region, *head, *args)
            must(status)
            if got == want:
                print("PASS %s %s" % (want, label))
            else:
                print("FAIL want %s, got %s: %s" % (want, got, label))
                failures += 1
        if failures:
            raise Die("%d expectation(s) failed for %s (%s)" % (failures, a.name, a.level))
        print("all expectations met for %s (%s)" % (a.name, a.level))

    def simulate(self):
        a = self.a
        self.require_aws()
        status, _ = self.aws(a.simulate_profile, a.agent_region, "sts", "get-caller-identity",
                             stdout=subprocess.DEVNULL)
        if status != 0:
            raise Die("SIMULATE_PROFILE '%s' has no valid session (try: aws login --profile %s)"
                      % (a.simulate_profile, a.simulate_profile))
        self.run_expectations(a.simulate_profile)

    def check(self):
        a = self.a
        self.require_admin_profile()
        self.require_aws()
        status, who = self.aws(a.agent_profile, a.agent_region, "sts", "get-caller-identity",
                               "--query", "Arn", "--output", "text")
        if status != 0:
            raise Die("profile '%s' cannot authenticate; run 'keys %s' first"
                      % (a.agent_profile, a.name))
        self.require_admin_account()
        want = self.agent_user_arn()
        if who != want:
            raise Die("profile '%s' is %s, expected %s" % (a.agent_profile, who, want))
        print("PASS profile %s is %s" % (a.agent_profile, who))
        self.require_agent_user()
        self.run_expectations(a.admin_profile, principal=who)

    # --- audit trail ---------------------------------------------------------

    def audit(self):
        """Each step is a create-if-missing or a put that sets the same value
        again, so a run cut short anywhere is finished by running it again.
        Every read and every refusal comes before the first write."""
        a = self.a
        self.require_admin_profile()
        if not a.audit_bucket:
            raise Die("%s: AUDIT_BUCKET is not set; name the audit bucket in the account file"
                      % a.name)
        self.require_aws()
        if a.dry_run != "1":
            self.require_admin_account()
        bucket, trail = a.audit_bucket, a.audit_trail
        trail_arn = "arn:aws:cloudtrail:%s:%s:trail/%s" % (a.agent_region, a.account_id, trail)
        bucket_policy = policy.audit_bucket_policy(a, trail_arn)
        both = subprocess.STDOUT
        owner = ("--expected-bucket-owner", a.account_id)
        # --expected-bucket-owner: a bucket of that name in another account
        # answers 403, never 404, and is never written.
        status, found = self.admin("s3api", "head-bucket", "--bucket", bucket, *owner,
                                   stderr=both)
        bucket_missing = status != 0
        if not bucket_missing:
            print("bucket %s exists in %s" % (bucket, a.account_id))
            # A lifecycle rule set before would still expire the trail's
            # objects and their old versions.
            status, rules = self.admin("s3api", "get-bucket-lifecycle-configuration", "--bucket",
                                       bucket, *owner, "--output", "json", stderr=both)
            if status == 0:
                why = replies.expiring_lifecycle(rules)
                if why:
                    raise Die("bucket %s %s; remove the expiry by hand" % (bucket, why))
            elif not replies.aws_error_is("NoSuchLifecycleConfiguration",
                                          "GetBucketLifecycleConfiguration", rules):
                raise Die("could not read the lifecycle rules of bucket %s: %s" % (bucket, rules))
        elif not replies.aws_error_is("404", "HeadBucket", found):
            raise Die("cannot use bucket %s: %s" % (bucket, found))
        status, current = self.admin("cloudtrail", "get-trail", "--name", trail, "--query",
                                     "Trail", "--output", "json", stderr=both)
        trail_missing = status != 0
        if not trail_missing:
            why = replies.trail_unlike_ours(current, bucket, trail_arn)
            if why:
                raise Die("trail %s %s; rename AUDIT_TRAIL or change the trail by hand"
                          % (trail, why))
            status, selectors = self.admin("cloudtrail", "get-event-selectors", "--trail-name",
                                           trail, "--output", "json")
            if status != 0:
                raise Die("could not read the event selectors of trail %s" % trail)
            if not replies.records_ssm_writes(selectors, trail_arn):
                raise Die("trail %s does not record management write events from SSM, or its "
                          "event selectors answer names another trail; give it a basic selector "
                          "with IncludeManagementEvents=true and ReadWriteType All or WriteOnly"
                          % trail)
            print("trail %s matches what audit creates: %s, multi-region, validated, "
                  "management writes" % (trail, bucket))
        elif not replies.aws_error_is("TrailNotFoundException", "GetTrail", current):
            raise Die("could not read trail %s: %s" % (trail, current))
        # The bucket policy lets only this trail write, so another trail
        # writing here would stop delivering. A region lists only its own
        # trails and the multi-region ones, so ask each.
        status, listed = self.admin("ec2", "describe-regions", "--query", "Regions[].RegionName",
                                    "--output", "json", stderr=both)
        if status != 0:
            raise Die("could not list the enabled regions of %s: %s" % (a.account_id, listed))
        regions = replies.enabled_regions(listed, a.agent_region)
        if regions is None:
            raise Die("could not list the enabled regions of %s: describe-regions gave no region "
                      "list with %s in it" % (a.account_id, a.agent_region))
        for region in regions:
            status, trails = self.aws(a.admin_profile, region, "cloudtrail", "describe-trails",
                                      "--output", "json", stderr=both)
            if status != 0:
                raise Die("could not list the trails of %s in %s: %s"
                          % (a.account_id, region, trails))
            why = replies.other_trail_writes(trails, bucket, trail_arn)
            if why:
                raise Die("bucket %s %s (seen in %s); the new policy would cut it off, so stop or "
                          "move it by hand" % (bucket, why, region))
        # describe-trails sees this account's trails only; another account's
        # trail can write here only through the bucket policy, so a policy
        # audit did not write is refused rather than replaced.
        if not bucket_missing:
            status, held = self.admin("s3api", "get-bucket-policy", "--bucket", bucket, *owner,
                                      "--output", "json", stderr=both)
            if status == 0:
                why = replies.policy_not_ours(held, bucket_policy)
                if why:
                    raise Die("bucket %s %s; merge or remove it by hand" % (bucket, why))
            elif not replies.aws_error_is("NoSuchBucketPolicy", "GetBucketPolicy", held):
                raise Die("could not read the policy of bucket %s: %s" % (bucket, held))
        if bucket_missing:
            location = ()
            if a.agent_region != "us-east-1":
                location = ("--create-bucket-configuration", "LocationConstraint=" + a.agent_region)
            if self.admin_mutate("s3api", "create-bucket", "--bucket", bucket, *location,
                                 stdout=subprocess.DEVNULL)[0] != 0:
                raise Die("could not create bucket %s" % bucket)
            print("created bucket %s" % bucket)
        for args, why in (
                (("s3api", "put-public-access-block", "--bucket", bucket,
                  "--public-access-block-configuration",
                  "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,"
                  "RestrictPublicBuckets=true"), "could not block public access to %s" % bucket),
                (("s3api", "put-bucket-versioning", "--bucket", bucket,
                  "--versioning-configuration", "Status=Enabled"),
                 "could not enable versioning on %s" % bucket),
                (("s3api", "put-bucket-policy", "--bucket", bucket, "--policy",
                  policy.dumps(bucket_policy).rstrip("\n")),
                 "could not set the policy of %s" % bucket)):
            if self.admin_mutate(*args, stdout=None)[0] != 0:
                raise Die(why)
        if trail_missing:
            # A new trail's default selector records every management event.
            if self.admin_mutate("cloudtrail", "create-trail", "--name", trail, "--s3-bucket-name",
                                 bucket, "--is-multi-region-trail", "--enable-log-file-validation",
                                 stdout=subprocess.DEVNULL)[0] != 0:
                raise Die("could not create trail %s" % trail)
            print("created trail %s" % trail)
        if self.admin_mutate("cloudtrail", "start-logging", "--name", trail, stdout=None)[0] != 0:
            raise Die("could not start trail %s" % trail)
        # A started trail can still fail every write; only the status shows
        # it. A dry run started nothing.
        if a.dry_run != "1":
            status, state = self.admin("cloudtrail", "get-trail-status", "--name", trail,
                                       "--output", "json", stderr=both)
            if status != 0:
                raise Die("could not read the status of trail %s: %s" % (trail, state))
            why = replies.trail_cannot_deliver(state)
            if why:
                raise Die("trail %s %s; fix its bucket or policy and run audit again"
                          % (trail, why))
        print("trail %s is logging to %s" % (trail, bucket))

    def events(self, hours):
        a = self.a
        # Digits only and at most four of them: 2160 hours is CloudTrail's
        # 90-day history.
        if not (hours.isascii() and hours.isdigit() and len(hours) <= 4
                and 1 <= int(hours) <= 2160):
            raise Die("hours must be a whole number from 1 to 2160: '%s'" % hours)
        self.require_admin_profile()
        self.require_aws()
        self.require_admin_account()
        status, _ = run([sys.executable, str(HERE / "review-events.py"),
                         "--profile", a.admin_profile, "--region", a.agent_region,
                         "--account", a.account_id, "--user", a.agent_user,
                         "--bucket", a.audit_bucket, "--hours", hours],
                        stdout=None, timeout=REVIEW_TIMEOUT)
        raise SystemExit(status)


def load(name):
    """The account aws-setup.sh exported, validated with its supplemental
    documents before any AWS call."""
    account = policy.Account(name)
    try:
        policy.validate(account)
    except policy.Invalid as error:
        raise Die(str(error)) from error
    status, _ = run([sys.executable, str(HERE / "validate-policies.py"), account.policies_dir,
                     account.policy_name, account.extra_policies, account.account_id,
                     account.level, account.pass_role_arns], stdout=None)
    if status != 0:
        raise Die("%s: invalid supplemental policy configuration" % name)
    return account


def interrupted(signum, _frame):
    # Raise, so every `finally` runs: the probe's secret file above all.
    raise SystemExit(128 + signum)


def main(argv):
    sys.stdout.reconfigure(line_buffering=True)
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, interrupted)
    command = argv[0] if argv else ""
    if command == "help":
        sys.stdout.write(HELP)
        return 0
    if len(argv) < 2:
        sys.stderr.write("usage: aws_setup.py help | <command> <account> [arg]\n")
        return 1
    try:
        account = load(argv[1])
        setup = Setup(account)
        if command == "line":
            print("%-12s %s  %-9s profile=%s user=%s" % (account.name, account.account_id,
                                                        account.level, account.agent_profile,
                                                        account.agent_user))
        elif command == "render":
            text = setup.named_policy(argv[2] if len(argv) > 2 else "")
            sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))
        elif command == "events":
            setup.events(argv[2] if len(argv) > 2 else "24")
        elif command in ("simulate", "apply", "keys", "rotate", "revoke-old", "check", "audit"):
            getattr(setup, command.replace("-", "_"))()
        else:
            sys.stderr.write("aws_setup.py: unknown command '%s'\n" % command)
            return 1
    except Die as error:
        warn(error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
