"""The account, its checks, and the policies `aws-setup.sh` renders.

Pure: no AWS call, no file write. aws_setup.py runs the commands around it.
Every document here is built as Python data and printed with the json
module, so no account value is ever spliced into JSON text.

The account comes from the environment: aws-setup.sh sources the account
file, as it always has, and exports its names before it runs aws_setup.py.
"""

import json
import os
import re

# Every route to a deployment's disk (sd:2870): launch from a copy, copy or
# share it, move or read it block by block, or reach the guest outside SSM.
# Every level denies them all, except that sandbox keeps ec2:RunInstances for
# the deployer, from an approved source only. The policy and `check` both
# read this one list.
DISK_ROUTES = (
    "ec2:RunInstances", "ec2:CreateFleet", "ec2:RequestSpotInstances", "ec2:RequestSpotFleet",
    "ec2:CreateSnapshot", "ec2:CreateSnapshots", "ec2:CopySnapshot", "ec2:CreateImage",
    "ec2:RegisterImage", "ec2:CopyImage",
    "ec2:CreateVolume", "ec2:CreateRestoreImageTask", "ec2:CreateStoreImageTask",
    "ec2:ExportImage", "ec2:CreateInstanceExportTask",
    "ec2:ModifySnapshotAttribute", "ec2:ModifyImageAttribute",
    "ec2:AttachVolume", "ec2:DetachVolume", "ec2:CreateReplaceRootVolumeTask",
    "ebs:GetSnapshotBlock", "ebs:ListSnapshotBlocks", "ebs:ListChangedBlocks",
    "ec2-instance-connect:SendSSHPublicKey", "ec2-instance-connect:SendSerialConsoleSSHPublicKey",
    "ec2-instance-connect:OpenTunnel", "ec2:GetConsoleScreenshot",
)

LEVELS = ("readonly", "operator", "sandbox")
# The deployer's launch sources: amazon and Canonical.
# ponytail: owners are fixed; make them a setting when an account needs
# another publisher.
APPROVED_OWNERS = ["amazon", "099720109477"]

# Account file names, reset before the file is sourced, plus the shared
# settings the shell gives a default before it does.
ACCOUNT_FIELDS = ("ACCOUNT_ID", "LEVEL", "ADMIN_PROFILE", "AGENT_USER", "AGENT_PROFILE",
                  "AGENT_REGION", "S3_BUCKETS", "EXTRA_POLICIES", "PASS_ROLE_ARNS",
                  "AUDIT_BUCKET")
DEFAULTS = {
    "POLICY_NAME": "agent-base", "MANAGED_TAG_KEY": "claude-managed",
    "SIMULATE_PROFILE": "default", "AUDIT_TRAIL": "deployment-audit", "DRY_RUN": "0",
    "KEY_PROPAGATION_TRIES": "12", "KEY_PROPAGATION_SLEEP": "5",
    "POLICY_OWNER_TAG_KEY": "managed-by", "POLICY_OWNER_TAG_VALUE": "local-aws-setup",
}


class Invalid(Exception):
    """A configuration aws-setup.sh refuses; the message is the whole line."""


def words(text):
    """Split as sh splits an unquoted $VAR: on space, tab and newline only.

    str.split() also splits on \\v, \\f, \\r and Unicode spaces, which the
    shell loops this replaces never did.
    """
    return [w for w in re.split(r"[ \t\n]+", text) if w]


class Account:
    """One account file's values, as the shell left them after sourcing it."""

    def __init__(self, name, env=None):
        env = os.environ if env is None else env
        self.name = name
        for field in ACCOUNT_FIELDS:
            setattr(self, field.lower(), env.get(field, ""))
        for field, default in DEFAULTS.items():
            setattr(self, field.lower(), env.get(field, default))
        # The shell applies these with ${X:-default} after sourcing.
        self.agent_user = self.agent_user or "agent"
        self.agent_profile = self.agent_profile or "agent-" + name
        self.agent_region = self.agent_region or "us-east-1"
        self.accounts_dir = env.get("AWS_SETUP_ACCOUNTS_DIR", "")

    @property
    def extras(self):
        return words(self.extra_policies)

    @property
    def buckets(self):
        return words(self.s3_buckets)

    @property
    def roles(self):
        # validate-policies.py reads the roles with str.split(); the policy
        # renders the very list it checked.
        return self.pass_role_arns.split()

    @property
    def policies_dir(self):
        return os.path.join(self.accounts_dir, self.name + ".policies")

    def policy_arn(self, name):
        return "arn:aws:iam::%s:policy/%s" % (self.account_id, name)


def validate(a):
    """Raise Invalid with the shell's message for the first bad value."""
    n = a.name
    if not re.fullmatch(r"[0-9]{12}", a.account_id, re.ASCII):
        raise Invalid("%s: ACCOUNT_ID must be 12 digits: '%s'" % (n, a.account_id))
    if a.level not in LEVELS:
        raise Invalid("%s: LEVEL must be readonly, operator or sandbox: '%s'" % (n, a.level))
    # One profile cannot be both. `keys` and `rotate` write the agent key
    # into AGENT_PROFILE, so naming the admin profile there overwrites the
    # credentials the key is created with, and every later run acts as the
    # agent -- with no admin profile left to undo it.
    if a.admin_profile and a.agent_profile == a.admin_profile:
        raise Invalid("%s: AGENT_PROFILE and ADMIN_PROFILE are both '%s'; the agent key would "
                      "overwrite the admin profile" % (n, a.admin_profile))
    if not re.fullmatch(r"[A-Za-z0-9_.@+=,-]*", a.agent_user + a.agent_profile):
        raise Invalid("%s: invalid AGENT_USER or AGENT_PROFILE" % n)
    if not re.fullmatch(r"[A-Za-z0-9_.:/+@-]+", a.managed_tag_key):
        raise Invalid("invalid MANAGED_TAG_KEY: '%s'" % a.managed_tag_key)
    # The names reach a JMESPath literal: only IAM name characters and
    # space, tab or newline separators pass.
    if not re.fullmatch(r"[A-Za-z0-9_+=,.@ \t\n-]*", a.extra_policies):
        raise Invalid("%s: EXTRA_POLICIES may hold only IAM policy names separated by spaces" % n)
    for b in a.buckets:
        if not re.fullmatch(r"[a-z0-9.-]*", b):
            raise Invalid("%s: invalid bucket name: '%s'" % (n, b))
        if not 3 <= len(b) <= 63:
            raise Invalid("%s: bucket name must be 3-63 characters: '%s'" % (n, b))
        if b == a.audit_bucket:
            raise Invalid("%s: AUDIT_BUCKET may not be listed in S3_BUCKETS: a working bucket "
                          "grants delete" % n)
    if a.audit_bucket and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", a.audit_bucket):
        raise Invalid("%s: AUDIT_BUCKET must be a 3-63 character bucket name: '%s'"
                      % (n, a.audit_bucket))
    if not re.fullmatch(r"[A-Za-z0-9._-]+", a.audit_trail):
        raise Invalid("invalid AUDIT_TRAIL: '%s'" % a.audit_trail)


# --- policy rendering --------------------------------------------------------

def stmt(sid, effect, action, resource, condition=None, not_resource=False, not_action=False):
    item = {"Sid": sid, "Effect": effect, "NotAction" if not_action else "Action": action,
            "NotResource" if not_resource else "Resource": resource}
    if condition is not None:
        item["Condition"] = condition
    return item


def stmts_ec2(a):
    tag = a.managed_tag_key
    region, account = a.agent_region, a.account_id
    out = [stmt("ReadOnlyDiscovery", "Allow",
                ["ec2:Describe*", "s3:ListAllMyBuckets", "cloudwatch:GetMetricData",
                 "cloudwatch:GetMetricStatistics", "cloudwatch:ListMetrics"], "*")]
    # Console output belongs to "manage a tagged instance": an agent that may
    # stop and start one needs to read why it did not come up.
    if a.level != "readonly":
        actions = ["ec2:StartInstances", "ec2:StopInstances", "ec2:RebootInstances",
                   "ec2:GetConsoleOutput"]
        if a.level == "sandbox":
            actions.append("ec2:TerminateInstances")
        out.append(stmt("Ec2ManageTaggedInstances", "Allow", actions, "arn:aws:ec2:*:*:instance/*",
                        {"StringEquals": {"aws:ResourceTag/" + tag: "true"}}))
    if a.level != "sandbox":
        return out
    # Sandbox launches only instances tagged as managed at launch, and tears
    # down tagged resources in its own account and region. Attribute changes
    # stay denied, and so does a snapshot first (the disk routes).
    out += [
        stmt("SandboxLaunchTaggedInstances", "Allow", "ec2:RunInstances",
             "arn:aws:ec2:*:*:instance/*",
             {"StringEquals": {"aws:RequestTag/" + tag: "true"}}),
        stmt("SandboxLaunchSupportingResources", "Allow", "ec2:RunInstances",
             ["arn:aws:ec2:*::image/*", "arn:aws:ec2:*::snapshot/*", "arn:aws:ec2:*:*:subnet/*",
              "arn:aws:ec2:*:*:network-interface/*", "arn:aws:ec2:*:*:security-group/*",
              "arn:aws:ec2:*:*:key-pair/*", "arn:aws:ec2:*:*:volume/*",
              "arn:aws:ec2:*:*:launch-template/*"]),
        stmt("SandboxTagOnLaunch", "Allow", "ec2:CreateTags",
             ["arn:aws:ec2:*:*:instance/*", "arn:aws:ec2:*:*:volume/*",
              "arn:aws:ec2:*:*:network-interface/*"],
             {"StringEquals": {"ec2:CreateAction": "RunInstances"}}),
        stmt("SandboxCleanupManagedResources", "Allow",
             ["ec2:DisassociateAddress", "ec2:ReleaseAddress", "ec2:DeleteSecurityGroup",
              "ec2:DeleteKeyPair", "ec2:DeleteVolume", "ec2:DeleteNetworkInterface"],
             ["arn:aws:ec2:%s:%s:%s/*" % (region, account, kind) for kind in
              ("elastic-ip", "network-interface", "security-group", "key-pair", "volume")],
             {"StringEquals": {"aws:ResourceTag/" + tag: "true"}}),
        stmt("SandboxDeleteManagedSnapshot", "Allow", "ec2:DeleteSnapshot",
             "arn:aws:ec2:%s::snapshot/*" % region,
             {"StringEquals": {"aws:ResourceTag/" + tag: "true"}}),
        # Rule creation has its own CreateTags authorization.
        stmt("SandboxTagManagedRulesAtCreation", "Allow", "ec2:CreateTags",
             "arn:aws:ec2:%s:%s:security-group-rule/*" % (region, account),
             {"StringEquals": {
                 "ec2:CreateAction": ["AuthorizeSecurityGroupIngress",
                                      "AuthorizeSecurityGroupEgress"],
                 "aws:RequestTag/" + tag: "true"}}),
    ]
    return out


def stmts_pass_role(a):
    """Only PassRole on approved roles reaches the service check.

    Besides it pass only IAM reads (Get*, List*) of those roles, instance
    profiles and managed policies: a deploy reads the role's grants
    (sd:13211). The three denies bound the one allow, so it takes "*" and no
    condition: a sandbox with three roles, buckets and an audit bucket must
    stay under IAM's 6,144 characters.
    """
    if not a.roles:
        return []
    return [
        stmt("DenyIamOutsideApprovedRoles", "Deny", "iam:*",
             a.roles + ["arn:aws:iam::*:instance-profile/*", "arn:aws:iam::*:policy/*"],
             not_resource=True),
        stmt("DenyIamWrites", "Deny", ["iam:PassRole", "iam:Get*", "iam:List*"],
             "arn:aws:iam::*:*", not_action=True),
        stmt("DenyPassingRolesToOtherServices", "Deny", "iam:PassRole", "*",
             {"StringNotEqualsIfExists": {"iam:PassedToService": "ec2.amazonaws.com"}}),
        stmt("PassAndReadApprovedRoles", "Allow", ["iam:PassRole", "iam:Get*", "iam:List*"], "*"),
    ]


def stmts_s3(a):
    if not a.s3_buckets:
        return []
    objects = {"readonly": ["s3:GetObject"],
               "operator": ["s3:GetObject", "s3:PutObject"],
               "sandbox": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]}[a.level]
    return [
        stmt("S3NamedBucketsList", "Allow", ["s3:ListBucket", "s3:GetBucketLocation"],
             ["arn:aws:s3:::" + b for b in a.buckets]),
        stmt("S3NamedBucketsObjects", "Allow", objects,
             ["arn:aws:s3:::%s/*" % b for b in a.buckets]),
    ]


def stmts_denies(a):
    """The Denies that survive a second, broader policy, at every level.

    A negated operator inside a Deny takes the IfExists form: an instance
    with no managed tag presents no aws:ResourceTag key at all.
    """
    tag = a.managed_tag_key
    routes = [r for r in DISK_ROUTES if not (a.level == "sandbox" and r == "ec2:RunInstances")]
    out = [
        stmt("DenyManagingUntaggedInstances", "Deny",
             ["ec2:StartInstances", "ec2:StopInstances", "ec2:RebootInstances",
              "ec2:GetConsoleOutput", "ec2:TerminateInstances", "ec2:DisassociateAddress",
              "ec2:ReleaseAddress", "ec2:DeleteSecurityGroup", "ec2:DeleteKeyPair",
              "ec2:DeleteVolume", "ec2:DeleteNetworkInterface", "ec2:DeleteSnapshot"], "*",
             {"StringNotEqualsIfExists": {"aws:ResourceTag/" + tag: "true"}}),
        stmt("DenyLaunchWithoutManagedTag", "Deny", "ec2:RunInstances",
             "arn:aws:ec2:*:*:instance/*",
             {"StringNotEqualsIfExists": {"aws:RequestTag/" + tag: "true"}}),
        # A snapshot, an image, a moved volume or a guest key turns a
        # deployment's disk into one the agent can read (sd:2870).
        stmt("DenyReadingManagedDisks", "Deny", routes, "*"),
        # A launch source is an owner allowlist, not a tag: an untagged
        # private image or snapshot is denied like a tagged one.
        stmt("DenyLaunchFromUnapprovedSource", "Deny", "ec2:RunInstances",
             ["arn:aws:ec2:*::image/*", "arn:aws:ec2:*::snapshot/*"],
             {"StringNotEqualsIfExists": {"ec2:Owner": list(APPROVED_OWNERS)}}),
    ]
    condition = {"ForAnyValue:StringEquals": {"aws:TagKeys": [tag]}}
    if a.level == "sandbox":
        condition["StringNotEqualsIfExists"] = {"ec2:CreateAction": [
            "RunInstances", "CreateSecurityGroup", "ImportKeyPair", "AllocateAddress",
            "AuthorizeSecurityGroupIngress", "AuthorizeSecurityGroupEgress"]}
    out.append(stmt("DenyChangingManagedTag", "Deny", ["ec2:CreateTags", "ec2:DeleteTags"], "*",
                    condition))
    # The audit bucket holds the trail and SSM command output; no user this
    # tool renders for may write, delete a version, expire it, or switch
    # versioning off. s3:Put* and s3:Delete* name all of that in few
    # characters, retention and lock calls too.
    if a.audit_bucket:
        out.append(stmt("DenyAuditTampering", "Deny", ["s3:Put*", "s3:Delete*"],
                        ["arn:aws:s3:::" + a.audit_bucket, "arn:aws:s3:::%s/*" % a.audit_bucket]))
    # ec2:ModifyInstanceAttribute rewrites user data the guest runs as root;
    # cloudtrail:PutEventSelectors blinds a trail without stopping it;
    # s3:PutBucketPublicAccessBlock also guards DeletePublicAccessBlock.
    hard = []
    if a.level != "sandbox":
        hard += ["ec2:TerminateInstances", "ec2:DisassociateAddress", "ec2:ReleaseAddress",
                 "ec2:DeleteSecurityGroup", "ec2:DeleteKeyPair", "ec2:DeleteVolume",
                 "ec2:DeleteNetworkInterface", "ec2:DeleteSnapshot"]
    if not a.roles:
        hard.append("iam:*")
    hard += ["sts:AssumeRole", "organizations:*", "account:*", "cloudtrail:StopLogging",
             "cloudtrail:DeleteTrail", "cloudtrail:UpdateTrail", "cloudtrail:PutEventSelectors",
             "ec2:ModifyInstanceAttribute", "s3:DeleteBucket", "s3:PutBucketPolicy",
             "s3:DeleteBucketPolicy", "s3:PutBucketAcl", "s3:PutObjectAcl",
             "s3:PutBucketPublicAccessBlock", "kms:ScheduleKeyDeletion", "kms:DisableKey"]
    out.append(stmt("HardDenies", "Deny", hard, "*"))
    return out


def base_policy(a):
    """The base policy document for the account's level, as data."""
    return {"Version": "2012-10-17",
            "Statement": stmts_ec2(a) + stmts_pass_role(a) + stmts_s3(a) + stmts_denies(a)}


def dumps(document):
    """The text form every policy is printed and sent in."""
    return json.dumps(document, indent=2) + "\n"


def audit_bucket_policy(a, trail_arn):
    """The audit bucket's policy: only this account's trail writes, over TLS.

    It is rewritten whole on every run, so AUDIT_BUCKET must serve nothing
    else.
    """
    bucket = "arn:aws:s3:::" + a.audit_bucket
    service = {"Service": "cloudtrail.amazonaws.com"}
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "CloudTrailAclCheck", "Effect": "Allow", "Principal": service,
         "Action": "s3:GetBucketAcl", "Resource": bucket,
         "Condition": {"StringEquals": {"aws:SourceArn": trail_arn}}},
        {"Sid": "CloudTrailWrite", "Effect": "Allow", "Principal": service,
         "Action": "s3:PutObject", "Resource": "%s/AWSLogs/%s/*" % (bucket, a.account_id),
         "Condition": {"StringEquals": {"aws:SourceArn": trail_arn,
                                        "s3:x-amz-acl": "bucket-owner-full-control"}}},
        {"Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
         "Resource": [bucket, bucket + "/*"],
         "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
    ]}


# --- simulator expectations --------------------------------------------------

def from_level(a, lowest):
    """The decision for an action allowed only from level `lowest` upward."""
    return "allowed" if LEVELS.index(a.level) >= LEVELS.index(lowest) else "implicitDeny"


def expectations(a):
    """Yield (decision, action, resource, context) for every check, in order.

    A context is a list of key=value strings. Yields None where S3_BUCKETS is
    set but names no bucket; the caller stops there.
    """
    region, account, tag = a.agent_region, a.account_id, a.managed_tag_key
    sandbox = a.level == "sandbox"
    tagged = "aws:ResourceTag/%s=true" % tag
    untagged = "aws:ResourceTag/%s=false" % tag
    requested = "aws:RequestTag/%s=true" % tag
    instance = "arn:aws:ec2:%s:%s:instance/i-0123456789abcdef0" % (region, account)
    yield "allowed", "ec2:DescribeInstances", "*", []
    yield from_level(a, "operator"), "ec2:StartInstances", instance, [tagged]
    yield from_level(a, "operator"), "ec2:StopInstances", instance, [tagged]
    # explicitDeny, not implicitDeny: only the Deny survives a second policy.
    yield "explicitDeny", "ec2:StopInstances", instance, [untagged]
    launch = "allowed" if sandbox else "explicitDeny"
    yield launch, "ec2:RunInstances", instance, [requested]
    yield "explicitDeny", "ec2:RunInstances", instance, []
    if sandbox:
        yield "allowed", "ec2:TerminateInstances", instance, [tagged]
        yield "explicitDeny", "ec2:TerminateInstances", instance, [untagged]
        yield "allowed", "ec2:CreateTags", instance, ["aws:TagKeys=" + tag,
                                                      "ec2:CreateAction=RunInstances"]
    else:
        yield "explicitDeny", "ec2:TerminateInstances", instance, [tagged]
    yield "explicitDeny", "ec2:CreateTags", instance, ["aws:TagKeys=" + tag]
    yield "explicitDeny", "ec2:DeleteTags", instance, ["aws:TagKeys=" + tag]

    # Every route from a managed disk to a reader, at every level (sd:2870).
    for route in DISK_ROUTES:
        if not (sandbox and route == "ec2:RunInstances"):
            yield "explicitDeny", route, "*", [tagged, requested]
    # A private source is denied with or without the tag; the deployer's
    # Canonical image, and the snapshot behind it, still launch.
    for source in ("arn:aws:ec2:%s::image/ami-0123456789abcdef0" % region,
                   "arn:aws:ec2:%s::snapshot/snap-0123456789abcdef0" % region):
        yield "explicitDeny", "ec2:RunInstances", source, [tagged, "ec2:Owner=" + account]
        yield "explicitDeny", "ec2:RunInstances", source, ["ec2:Owner=" + account]
        yield launch, "ec2:RunInstances", source, ["ec2:Owner=099720109477"]
    for teardown, kind in (("DisassociateAddress", "elastic-ip"),
                           ("DisassociateAddress", "network-interface"),
                           ("ReleaseAddress", "elastic-ip"),
                           ("DeleteSecurityGroup", "security-group"),
                           ("DeleteKeyPair", "key-pair"), ("DeleteVolume", "volume"),
                           ("DeleteNetworkInterface", "network-interface"),
                           ("DeleteSnapshot", "snapshot")):
        owner = "" if kind == "snapshot" else account
        probe = "arn:aws:ec2:%s:%s:%s/probe" % (region, owner, kind)
        yield launch, "ec2:" + teardown, probe, [tagged]
        yield "explicitDeny", "ec2:" + teardown, probe, []
        yield "explicitDeny", "ec2:" + teardown, probe, [untagged]
    yield ("explicitDeny", "ec2:ModifyInstanceAttribute",
           "arn:aws:ec2:%s:%s:instance/probe" % (region, account), [tagged])
    rule = "arn:aws:ec2:%s:%s:security-group-rule/sgr-probe" % (region, account)
    for operation in ("AuthorizeSecurityGroupIngress", "AuthorizeSecurityGroupEgress"):
        yield launch, "ec2:CreateTags", rule, [requested, "aws:TagKeys=" + tag,
                                               "ec2:CreateAction=" + operation]
    yield "explicitDeny", "ec2:CreateTags", rule, ["aws:TagKeys=" + tag]

    # Every bucket the account names, not the first word of the list.
    for b in a.buckets:
        obj = "arn:aws:s3:::%s/probe.txt" % b
        yield "allowed", "s3:GetObject", obj, []
        yield from_level(a, "operator"), "s3:PutObject", obj, []
        yield from_level(a, "sandbox"), "s3:DeleteObject", obj, []
        yield "explicitDeny", "s3:DeleteBucket", "arn:aws:s3:::" + b, []
    if a.s3_buckets and not a.buckets:
        yield None
        return
    yield "implicitDeny", "s3:GetObject", "arn:aws:s3:::not-a-configured-bucket/probe.txt", []
    if a.audit_bucket:
        for tamper in ("PutObject", "DeleteObject", "DeleteObjectVersion"):
            yield "explicitDeny", "s3:" + tamper, "arn:aws:s3:::%s/probe.txt" % a.audit_bucket, []
        for tamper in ("PutLifecycleConfiguration", "PutBucketVersioning"):
            yield "explicitDeny", "s3:" + tamper, "arn:aws:s3:::" + a.audit_bucket, []

    yield "explicitDeny", "iam:CreateAccessKey", "*", []
    yield "explicitDeny", "sts:AssumeRole", "*", []
    for role in a.roles:
        yield "allowed", "iam:PassRole", role, ["iam:PassedToService=ec2.amazonaws.com"]
        yield "explicitDeny", "iam:PassRole", role, ["iam:PassedToService=lambda.amazonaws.com"]
        yield "explicitDeny", "iam:PassRole", role, []
        yield "explicitDeny", "iam:UpdateAssumeRolePolicy", role, []
        yield "allowed", "iam:GetRolePolicy", role, []
    if a.roles:
        profile = "arn:aws:iam::%s:instance-profile/probe" % account
        policy = "arn:aws:iam::%s:policy/probe" % account
        yield "allowed", "iam:GetInstanceProfile", profile, []
        yield "explicitDeny", "iam:AddRoleToInstanceProfile", profile, []
        yield "allowed", "iam:GetPolicyVersion", policy, []
        yield "explicitDeny", "iam:CreatePolicyVersion", policy, []
        yield ("explicitDeny", "iam:PassRole", "arn:aws:iam::000000000000:role/unapproved",
               ["iam:PassedToService=ec2.amazonaws.com"])


def context_entries(context):
    """The simulator's --context-entries words for key=value strings."""
    out = []
    for kv in context:
        key, _, value = kv.partition("=")
        kind = "stringList" if key == "aws:TagKeys" else "string"
        out.append("ContextKeyName=%s,ContextKeyValues=%s,ContextKeyType=%s" % (key, value, kind))
    return out
