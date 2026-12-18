"""`aws-setup.sh`, against a fake `aws` on a private PATH -- never an account.

Two halves, because the script has two jobs and they fail differently.

The rendered policy is checked as JSON, not as text: every case here parses
the document and asks about statements, so a reordering or a reformat changes
nothing and a missing Deny changes everything. The claims are the ones a
conditional Allow cannot make on its own. An Allow carrying a tag condition
already leaves an untagged instance outside it, so the untagged Deny looks
redundant -- until a second policy grants `ec2:*` and the conditional Allow
turns out to have said nothing about that. That is what these assert: the
Denies render at every level, including `readonly`, where nothing is allowed
for them to contradict.

The command paths are checked by watching the calls. `keys` and `rotate`
handle a secret and a live credential, and what matters about them is not
their output but what left the machine and in which order: whether the secret
was ever an argument, and whether the old key outlived the new one's first
successful call.

The fake never sleeps and nothing here reaches the network. KEY_PROPAGATION_*
are read from the environment so a probe that gives up does so at once.
"""

import configparser
import json
import os
import pathlib
import pty
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parent
# The secrets.sh the suite's credential_process runs: this checkout's,
# wherever it sits, so a run from a linked worktree tests its own copy.
PINNED_SECRETS_SH = HERE.parent.parent / "local-secrets" / "secrets.sh"
SCRIPT = HERE.parent / "aws-setup.sh"
README = HERE.parent / "README.md"
FAKE = HERE / "fake_aws.py"

ACCOUNT_ID = "123456789012"
AGENT_ARN = "arn:aws:iam::%s:user/agent" % ACCOUNT_ID
ADMIN_ARN = "arn:aws:iam::%s:user/admin" % ACCOUNT_ID
OTHER_ARN = "arn:aws:iam::999988887777:user/someone-else"
OLD_KEY = "AKIAOLDKEY"
NEW_KEY = "AKIANEWKEY"
NEW_SECRET = "s3cret-that-must-not-be-an-argument"

# Every route to a deployment's disk (sd:2870), in the script's order. Every
# level denies them, except that sandbox keeps ec2:RunInstances for the deployer.
DISK_ROUTES = (
    "ec2:RunInstances", "ec2:CreateFleet", "ec2:RequestSpotInstances", "ec2:RequestSpotFleet",
    "ec2:CreateSnapshot", "ec2:CreateSnapshots", "ec2:CopySnapshot", "ec2:CreateImage", "ec2:RegisterImage", "ec2:CopyImage",
    "ec2:CreateVolume", "ec2:CreateRestoreImageTask", "ec2:CreateStoreImageTask", "ec2:ExportImage", "ec2:CreateInstanceExportTask",
    "ec2:ModifySnapshotAttribute", "ec2:ModifyImageAttribute",
    "ec2:AttachVolume", "ec2:DetachVolume", "ec2:CreateReplaceRootVolumeTask",
    "ebs:GetSnapshotBlock", "ebs:ListSnapshotBlocks", "ebs:ListChangedBlocks",
    "ec2-instance-connect:SendSSHPublicKey", "ec2-instance-connect:SendSerialConsoleSSHPublicKey",
    "ec2-instance-connect:OpenTunnel", "ec2:GetConsoleScreenshot",
)


def disk_routes(level):
    """The routes a level denies outright."""
    return [r for r in DISK_ROUTES if not (level == "sandbox" and r == "ec2:RunInstances")]


def render(level, buckets="", tag_key="claude-managed", pass_roles=""):
    """The policy document for a level, parsed."""
    with tempfile.TemporaryDirectory() as home:
        root = pathlib.Path(home)
        accounts = root / "config" / "aws-setup" / "accounts"
        accounts.mkdir(parents=True)
        (accounts / "x.env").write_text(
            "ACCOUNT_ID=%s\nLEVEL=%s\nADMIN_PROFILE=admin-x\n"
            "AGENT_PROFILE=agent-x\nS3_BUCKETS='%s'\nPASS_ROLE_ARNS='%s'\n" % (ACCOUNT_ID, level, buckets, pass_roles)
        )
        done = subprocess.run(
            ["/bin/sh", str(SCRIPT), "render", "x"],
            capture_output=True, text=True,
            env={**os.environ, "MANAGED_TAG_KEY": tag_key,
                 "SYSTEM_TOOLS_CONFIG": str(root / "config")},
        )
        if done.returncode != 0:
            raise AssertionError("render failed: " + done.stderr)
        return json.loads(done.stdout)


def statement(document, sid):
    for item in document["Statement"]:
        if item.get("Sid") == sid:
            return item
    return None


def actions_of(item):
    action = item["Action"]
    return [action] if isinstance(action, str) else action


# A stand-in for 1Password's `op`: `read op://v/t/f` prints <FAKE_OP>/v/t/f,
# `item create --vault V ... -` stores the template on stdin there, and
# `item delete T --vault V` removes it. Each argv goes to op-argv.log.
FAKE_OP = """#!%s
import json, os, shutil, signal, sys, time
root = os.environ["FAKE_OP"]
with open(os.path.join(os.path.dirname(root), "op-argv.log"), "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
# Ctrl-C at the approval prompt: the terminal sends SIGINT to the caller.
if os.environ.get("FAKE_OP_INTERRUPT") == " ".join(args[:2]):
    os.kill(os.getppid(), signal.SIGINT)
    time.sleep(5)
    sys.exit(130)
# A comma-separated list of the calls that fail.
if {args[0], " ".join(args[:2])} & set(os.environ.get("FAKE_OP_FAIL", "").split(",")) - {""}:
    sys.exit(1)
if args[:1] == ["read"]:
    path = os.path.join(root, [a for a in args[1:] if a != "--no-newline"][0][len("op://"):])
    if not os.path.isfile(path):
        sys.exit(1)
    sys.stdout.write(open(path).read())
    sys.exit(0)
if args[:2] == ["item", "create"] and args[-1] == "-":
    item = json.loads(sys.stdin.read())
    value = [f["value"] for f in item["fields"] if f["id"] == "credential"][0]
    path = os.path.join(root, args[args.index("--vault") + 1], item["title"], "credential")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(value)
    print("{}")
    sys.exit(0)
if args[:2] == ["item", "delete"]:
    folder = os.path.join(root, args[args.index("--vault") + 1], args[2])
    if not os.path.isdir(folder):
        sys.exit(1)
    shutil.rmtree(folder)
    sys.exit(0)
sys.exit(64)
""" % sys.executable
STATIC = ("aws_access_key_id", "aws_secret_access_key", "aws_session_token")


class Sandbox:
    """The script with a fake `aws` and `op`, an account file in its own
    config directory, and a log. keys and rotate run under a terminal,
    as they must (sd:13913)."""

    def __init__(self, level="operator", buckets="", **account):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.config = self.dir / "config"
        self.accounts = self.config / "aws-setup" / "accounts"
        self.accounts.mkdir(parents=True)
        fields = {
            "ACCOUNT_ID": ACCOUNT_ID,
            "LEVEL": level,
            "ADMIN_PROFILE": "admin-x",
            "AGENT_PROFILE": "agent-x",
            "AGENT_REGION": "eu-west-1",
            "S3_BUCKETS": buckets,
        }
        fields.update(account)
        (self.accounts / "x.env").write_text(
            "".join("%s='%s'\n" % pair for pair in fields.items())
        )
        binaries = self.dir / "bin"
        binaries.mkdir()
        shim = binaries / "aws"
        shim.write_text('#!/bin/sh\nexec %s %s "$@"\n' % (sys.executable, FAKE))
        shim.chmod(0o755)
        (binaries / "op").write_text(FAKE_OP)
        (binaries / "op").chmod(0o755)
        self.op = self.dir / "op"
        self.log = self.dir / "calls.jsonl"
        self.state_path = self.dir / "state.json"
        self.scenario_path = self.dir / "scenario.json"
        self.state = {"profiles": {}, "created": [], "deleted": []}
        self.scenario = {"identities": {}, "rules": [], "new_key": [NEW_KEY, NEW_SECRET]}

    def profile(self, name, **values):
        """A profile; its static key fields go to $HOME/.aws/credentials."""
        static = {k: v for k, v in values.items() if k in STATIC}
        self.state["profiles"][name] = {k: v for k, v in values.items() if k not in STATIC}
        if static:
            ini = configparser.RawConfigParser()
            ini.read(self.credentials)
            ini[name] = static
            self.credentials.parent.mkdir(exist_ok=True)
            with self.credentials.open("w") as handle:
                ini.write(handle)
        return self

    def python(self, name="python-pinned", patch=""):
        """A python for aws-setup.sh whose secrets.sh is PINNED_SECRETS_SH,
        so the suite never depends on where its checkout sits; `patch` is
        more Python run before the script."""
        wrapper = self.dir / name
        wrapper.write_text(
            "#!%s\nimport pathlib, runpy, sys\nsys.path.insert(0, %r)\nimport aws_setup_vault\n"
            "aws_setup_vault.secrets_sh = lambda root=None: pathlib.Path(%r)\n%s"
            "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
            % (sys.executable, str(HERE.parent), str(PINNED_SECRETS_SH), patch))
        wrapper.chmod(0o755)
        return wrapper

    def strip_misses(self):
        """A python for aws-setup.sh whose strip_static changes nothing: a
        static key line the strip cannot see, whatever form it takes."""
        return self.python("python-strip-misses",
                           "aws_setup_vault.strip_static = lambda profile: None\n")

    @property
    def credentials(self):
        return self.dir / ".aws" / "credentials"

    def static(self, name):
        """The static key fields $HOME/.aws/credentials holds for a profile."""
        ini = configparser.RawConfigParser()
        ini.read(self.credentials)
        return dict(ini[name]) if ini.has_section(name) else {}

    def vault_item(self, title, vault="system-tools"):
        path = self.op / vault / title / "credential"
        return path.read_text() if path.is_file() else None

    def registry(self):
        path = self.config / "secrets" / "secrets.list"
        return path.read_text() if path.is_file() else ""

    def user_arn(self, arn):
        self.scenario["user_arn"] = arn
        return self

    def identity(self, key_id, arn):
        self.scenario["identities"][key_id] = arn
        return self

    def partial_write(self, failing=True):
        self.scenario["configure_fails_after_credentials"] = failing
        return self

    def refuse(self, *match, **answer):
        self.scenario.setdefault("refusals", []).append({"match": list(match), **answer})
        return self

    def rule(self, *match, **answer):
        self.scenario["rules"].append({"match": list(match), **answer})
        return self

    def hang(self, *match):
        """Block the fake on this exact call until the script is killed."""
        self.scenario["hang"] = list(match)
        return self

    def start(self, *args, **environment):
        """Launch the script without waiting, so a test can signal it."""
        self.state_path.write_text(json.dumps(self.state))
        self.scenario_path.write_text(json.dumps(self.scenario))
        return subprocess.Popen(
            ["/bin/sh", str(SCRIPT), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            # Its own session, so a test can signal the whole group the way a
            # terminal does. The probe runs in a command substitution, which
            # is a separate process: a signal sent to the script alone reaches
            # the shell that is waiting, never the one holding the secret.
            start_new_session=True,
            stdin=self.terminal(),
            env={
                "PATH": "%s:%s" % (self.dir / "bin", os.environ["PATH"]),
                "HOME": str(self.dir),
                "SYSTEM_TOOLS_CONFIG": str(self.config),
                "FAKE_AWS_LOG": str(self.log),
                "FAKE_AWS_STATE": str(self.state_path),
                "FAKE_AWS_SCENARIO": str(self.scenario_path),
                "KEY_PROPAGATION_TRIES": "2",
                "KEY_PROPAGATION_SLEEP": "0",
                "FAKE_OP": str(self.op),
                "OP_SERVICE_ACCOUNT_TOKEN": "sa",
                "PYTHON": str(self.python()),
                **environment,
            },
        )

    def terminal(self):
        """A pty follower for a started script; both ends close at cleanup."""
        leader, follower = pty.openpty()
        self.fds = getattr(self, "fds", []) + [leader, follower]
        return follower

    def run(self, *args, tty=True, answer="", **environment):
        """answer is typed on the terminal before the script reads it."""
        self.state_path.write_text(json.dumps(self.state))
        self.scenario_path.write_text(json.dumps(self.scenario))
        leader, follower = pty.openpty() if tty else (None, None)
        try:
            if answer:
                os.write(leader, answer.encode())
            done = subprocess.run(
                ["/bin/sh", str(SCRIPT), *args],
                capture_output=True, text=True,
                stdin=follower if tty else subprocess.DEVNULL,
                env={
                    "PATH": "%s:%s" % (self.dir / "bin", os.environ["PATH"]),
                    "HOME": str(self.dir),
                    "SYSTEM_TOOLS_CONFIG": str(self.config),
                    "FAKE_AWS_LOG": str(self.log),
                    "FAKE_AWS_STATE": str(self.state_path),
                    "FAKE_AWS_SCENARIO": str(self.scenario_path),
                    "KEY_PROPAGATION_TRIES": "2",
                    "KEY_PROPAGATION_SLEEP": "0",
                    "FAKE_OP": str(self.op),
                    "OP_SERVICE_ACCOUNT_TOKEN": "sa",
                    "PYTHON": str(self.python()),
                    **environment,
                },
            )
        finally:
            for fd in (leader, follower):
                if fd is not None:
                    os.close(fd)
        self.state = json.loads(self.state_path.read_text())
        return done

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line]

    def cleanup(self):
        for fd in getattr(self, "fds", []):
            os.close(fd)
        shutil.rmtree(self.dir, ignore_errors=True)


class PolicyCase(unittest.TestCase):
    """What the rendered document denies, asked of the JSON."""

    def test_hard_denies_name_modify_instance_attribute(self):
        # It rewrites an instance's user data, which the guest runs as root on
        # its next boot: "may stop this instance" becomes "may run code on it".
        for level in ("readonly", "operator", "sandbox"):
            with self.subTest(level=level):
                denied = actions_of(statement(render(level), "HardDenies"))
                self.assertIn("ec2:ModifyInstanceAttribute", denied)

    def test_hard_denies_hold_the_public_access_block_with_one_action(self):
        # s3:PutBucketPublicAccessBlock is the permission AWS checks for both
        # PutPublicAccessBlock and DeletePublicAccessBlock, so it denies
        # setting and deleting the block alike. There is no
        # s3:DeleteBucketPublicAccessBlock IAM action: naming one renders a
        # document that Access Analyzer reports as INVALID_ACTION.
        denied = actions_of(statement(render("sandbox"), "HardDenies"))
        self.assertIn("s3:PutBucketPublicAccessBlock", denied)
        self.assertNotIn("s3:DeleteBucketPublicAccessBlock", denied)

    def test_every_rendered_action_is_a_well_formed_iam_action(self):
        # An API operation name is not an IAM action name, and a document that
        # confuses the two denies nothing while looking as though it does.
        # Both shapes are checked: the grammar, and the services this script
        # is allowed to speak about at all.
        grammar = re.compile(r"[a-z0-9-]+:[A-Za-z0-9*]+")
        services = {"account", "cloudtrail", "cloudwatch", "ebs", "ec2",
                    "ec2-instance-connect", "iam", "kms", "organizations",
                    "s3", "sts"}
        for level in ("readonly", "operator", "sandbox"):
            for buckets in ("", "claude-managed-bucket"):
                document = render(level, buckets=buckets)
                for item in document["Statement"]:
                    for action in actions_of(item):
                        with self.subTest(level=level, action=action):
                            self.assertTrue(grammar.fullmatch(action), action)
                            self.assertIn(action.split(":")[0], services)

    def test_hard_denies_name_put_event_selectors(self):
        # Stops a trail recording a class of events without stopping the trail,
        # which the three CloudTrail entries beside it do not cover.
        denied = actions_of(statement(render("operator"), "HardDenies"))
        self.assertIn("cloudtrail:PutEventSelectors", denied)

    def test_managing_an_untagged_instance_is_denied_at_every_level(self):
        for level in ("readonly", "operator", "sandbox"):
            with self.subTest(level=level):
                deny = statement(render(level), "DenyManagingUntaggedInstances")
                self.assertIsNotNone(deny, "no untagged Deny at level " + level)
                self.assertEqual(deny["Effect"], "Deny")
                for action in ("ec2:StartInstances", "ec2:StopInstances",
                               "ec2:RebootInstances", "ec2:GetConsoleOutput",
                               "ec2:TerminateInstances"):
                    self.assertIn(action, actions_of(deny))
                self.assertEqual(
                    deny["Condition"],
                    {"StringNotEqualsIfExists": {"aws:ResourceTag/claude-managed": "true"}},
                )

    def test_launching_without_the_managed_tag_is_denied_at_every_level(self):
        for level in ("readonly", "operator", "sandbox"):
            with self.subTest(level=level):
                deny = statement(render(level), "DenyLaunchWithoutManagedTag")
                self.assertIsNotNone(deny, "no launch Deny at level " + level)
                self.assertEqual(deny["Effect"], "Deny")
                self.assertEqual(actions_of(deny), ["ec2:RunInstances"])
                self.assertEqual(
                    deny["Condition"],
                    {"StringNotEqualsIfExists": {"aws:RequestTag/claude-managed": "true"}},
                )

    def test_every_deny_condition_uses_the_if_exists_form(self):
        # A Deny with a negated operator has to hold when the key is missing,
        # which is the untagged case itself. Enumerated from the document so a
        # Deny added later cannot quietly use the plain form.
        for level in ("readonly", "operator", "sandbox"):
            for item in render(level)["Statement"]:
                if item["Effect"] != "Deny":
                    continue
                for operator in item.get("Condition", {}):
                    if "Not" not in operator:
                        continue
                    with self.subTest(level=level, sid=item["Sid"], operator=operator):
                        self.assertTrue(operator.endswith("IfExists"), operator)

    def test_the_tag_on_launch_exception_survives_a_missing_create_action(self):
        deny = statement(render("sandbox"), "DenyChangingManagedTag")
        self.assertIn("StringNotEqualsIfExists", deny["Condition"])
        self.assertEqual(
            deny["Condition"]["StringNotEqualsIfExists"],
            {"ec2:CreateAction": ["RunInstances", "CreateSecurityGroup", "ImportKeyPair", "AllocateAddress", "AuthorizeSecurityGroupIngress", "AuthorizeSecurityGroupEgress"]},
        )

    def test_the_managed_tag_key_reaches_every_statement_that_names_it(self):
        document = render("sandbox", tag_key="team-owned")
        text = json.dumps(document)
        self.assertNotIn("claude-managed", text)
        self.assertIn("aws:ResourceTag/team-owned", text)
        self.assertIn("aws:RequestTag/team-owned", text)

    def test_the_document_is_valid_json_at_every_level(self):
        for level in ("readonly", "operator", "sandbox"):
            with self.subTest(level=level):
                document = render(level, buckets="one two")
                self.assertEqual(document["Version"], "2012-10-17")
                self.assertTrue(document["Statement"])


class DocumentationCase(unittest.TestCase):
    """What the levels claim, against what they grant."""

    def test_console_output_is_named_where_the_level_is_described(self):
        # The operator level grants it, and both descriptions of that level
        # used to stop at start/stop/reboot.
        granted = actions_of(statement(render("operator"), "Ec2ManageTaggedInstances"))
        self.assertIn("ec2:GetConsoleOutput", granted)
        help_text = subprocess.run(
            ["/bin/sh", str(SCRIPT), "--help"], capture_output=True, text=True,
        ).stdout
        self.assertIn("console output", help_text)
        self.assertIn("console output", README.read_text())

    def test_every_admin_command_in_the_readme_names_a_region(self):
        # An `aws login` profile carries no region and the CLI refuses a call
        # without one, so a documented admin command with no --region fails
        # as written (sd:1364). Continuation lines join first.
        text = README.read_text().replace("\\\n", " ")
        commands = [line.strip() for line in text.splitlines()
                    if re.match(r"\s*aws \S+ \S+.*--profile admin-", line)]
        self.assertTrue(commands, "the README shows no admin command")
        for command in commands:
            self.assertIn("--region", command, command)


    def test_a_per_account_policy_name_is_documented(self):
        # An account file may name its own policy, for an account whose
        # agent-base belongs to someone else; the help, README and example
        # used to show POLICY_NAME as a shared setting only.
        help_text = subprocess.run(
            ["/bin/sh", str(SCRIPT), "--help"], capture_output=True, text=True,
        ).stdout
        account_block = help_text.split("Account file", 1)[1].split("Shared settings", 1)[0]
        self.assertIn("POLICY_NAME", account_block)
        self.assertIn("| `POLICY_NAME` |", README.read_text())
        example = HERE.parent / "accounts" / "example.env.example"
        self.assertIn("#POLICY_NAME=", example.read_text())

class CommandCase(unittest.TestCase):
    """What the commands do, watched call by call."""

    def sandbox(self, **kwargs):
        box = Sandbox(**kwargs)
        self.addCleanup(box.cleanup)
        return box

    def ready(self, **kwargs):
        """A box where the admin profile works and the agent user is clean."""
        box = self.sandbox(**kwargs)
        box.profile("admin-x", aws_access_key_id="AKIAADMIN")
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.user_arn(AGENT_ARN)
        return box

    def test_agent_profile_may_not_be_the_admin_profile(self):
        # The agent key is written into AGENT_PROFILE; naming the admin
        # profile there would overwrite the credentials that created it.
        box = self.sandbox(AGENT_PROFILE="admin-x")
        done = box.run("render", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("would overwrite the admin profile", done.stderr)

    def test_a_mapping_only_account_lists_and_renders(self):
        # A file kept only to name an account (sd:2472) has no admin profile;
        # listing and rendering never use one.
        box = self.sandbox(ADMIN_PROFILE="")
        done = box.run("accounts")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(ACCOUNT_ID, done.stdout)
        done = box.run("render", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.calls(), [])

    def test_the_admin_commands_still_require_the_admin_profile(self):
        for command in ("apply", "keys", "rotate", "check"):
            with self.subTest(command=command):
                box = self.sandbox(ADMIN_PROFILE="")
                done = box.run(command, "x")
                self.assertEqual(done.returncode, 1)
                self.assertIn("x: ADMIN_PROFILE is required", done.stderr)
                self.assertEqual(box.calls(), [])

    def test_a_dry_run_prints_the_region_it_would_pass(self):
        box = self.ready()
        box.rule("iam", "get-policy", exit=255)
        done = box.run("apply", "x", DRY_RUN="1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--region eu-west-1", done.stderr)
        self.assertIn("DRY_RUN: aws --profile admin-x --region eu-west-1", done.stderr)

    def test_the_admin_profile_probe_reads_every_listed_profile(self):
        # grep -q stops at its first match and closes the pipe while aws is
        # still writing the list; aws then prints a BrokenPipeError on stderr
        # (sd:2878). The list must outgrow the pipe buffer to show it.
        box = self.ready()
        for n in range(60000):
            box.profile("zz-profile-%04d" % n)
        done = box.run("apply", "x")
        self.assertTrue(any(c["rest"][:2] == ["configure", "list-profiles"] for c in box.calls()))
        self.assertNotIn("Broken pipe", done.stderr)
        self.assertNotIn("BrokenPipeError", done.stderr)

    def test_an_account_policy_name_overrides_the_shared_one(self):
        box = self.ready(POLICY_NAME="account-policy")
        (box.config / "aws-setup" / ".env").write_text("POLICY_NAME=shared-policy\n")
        box.rule("iam", "get-policy", exit=255)
        done = box.run("apply", "x", DRY_RUN="1")
        self.assertEqual(done.returncode, 0, done.stderr)
        named = " ".join(" ".join(c["rest"]) for c in box.calls()) + done.stderr
        self.assertIn("policy/account-policy", named)
        self.assertIn("--policy-name account-policy", done.stderr)
        self.assertNotIn("shared-policy", named)

    def test_a_dry_run_previews_the_branch_it_would_really_take(self):
        # get-policy is read-only, so a dry run asks it. Skipping it printed a
        # create for every dry run, including accounts that hold the policy.
        box = self.ready()
        box.rule("iam", "get-policy", exit=0)
        box.rule("list-policy-tags", stdout="local-aws-setup")
        done = box.run("apply", "x", DRY_RUN="1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("create-policy-version", done.stderr)
        self.assertNotIn("DRY_RUN: aws --profile admin-x --region eu-west-1 iam create-policy ",
                         done.stderr)

    def test_apply_refuses_a_policy_it_did_not_create(self):
        box = self.ready()
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.rule("iam", "get-policy", exit=0)
        box.rule("list-policy-tags", stdout="")
        done = box.run("apply", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("carries no managed-by=local-aws-setup tag", done.stderr)
        self.assertFalse([c for c in box.calls() if "create-policy-version" in c["rest"]])

    def test_a_policy_this_tool_creates_carries_its_tag(self):
        box = self.ready()
        box.rule("iam", "get-policy", exit=255)
        done = box.run("apply", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        created = [c for c in box.calls() if c["rest"][:2] == ["iam", "create-policy"]]
        self.assertEqual(len(created), 1)
        self.assertIn("Key=managed-by,Value=local-aws-setup", created[0]["rest"])

    def test_a_widened_agent_user_is_refused(self):
        for call, noise in (("list-groups-for-user", "admins"),
                            ("list-user-policies", "extra-inline"),
                            ("list-attached-user-policies", "AdministratorAccess")):
            with self.subTest(call=call):
                box = self.ready()
                box.rule("iam", "get-policy", exit=255)
                box.rule(call, stdout=noise)
                done = box.run("apply", "x")
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(noise, done.stderr)
                self.assertIn("carries unconfigured permissions beyond agent-base", done.stderr)

    # sd:13913 (sd:13896 decision 4): the agent key lives in 1Password, and
    # the profile reads it through credential_process.
    def assert_in_vault(self, box, key_id, secret):
        title = "aws-x-agent-key-%s" % key_id.lower()
        self.assertEqual(json.loads(box.vault_item(title)),
                         {"Version": 1, "AccessKeyId": key_id, "SecretAccessKey": secret})
        self.assertRegex(box.registry(), r"(?m)^aws-x-agent-key op://system-tools/%s/credential "
                                         r"aws-setup - \d{4}-\d{2}-\d{2}$" % title)
        self.assertEqual(box.registry().count("aws-x-agent-key "), 1)
        process = box.state["profiles"]["agent-x"]["credential_process"]
        self.assertTrue(process.endswith("local-secrets/secrets.sh get aws-x-agent-key"), process)
        self.assertEqual(box.static("agent-x"), {})

    def test_keys_stores_the_key_in_1password_behind_credential_process(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, NEW_KEY, NEW_SECRET)
        self.assertEqual(box.state["profiles"]["agent-x"]["region"], "eu-west-1")
        self.assertNotIn("aws_secret_access_key", box.credentials.read_text() if box.credentials.exists() else "")
        self.assertNotIn(NEW_SECRET, (box.dir / "op-argv.log").read_text())
        for call in box.calls():
            self.assertNotIn(NEW_SECRET, " ".join(call["argv"]))
            self.assertNotIn(NEW_SECRET, call["stdin"] or "")
        self.assertEqual(box.state["deleted"], [])

    def test_rotate_moves_a_static_key_out_of_the_credentials_file(self):
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, NEW_KEY, NEW_SECRET)
        self.assertNotIn("old-secret", box.credentials.read_text())
        self.assertIn("[admin-x]", box.credentials.read_text(), "another profile's lines stay")
        self.assertEqual(box.state["deleted"], [], "the old key stays live until the next rotate")

    def test_rotate_in_1password_replaces_the_item(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        box.scenario["new_key"] = ["AKIASECOND", "second-secret"]
        box.identity("AKIASECOND", AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, "AKIASECOND", "second-secret")
        self.assertIn(NEW_KEY, box.vault_item("aws-x-agent-key-akianewkey"),
                      "the old item stays until the next rotate")
        self.assertEqual(box.state["deleted"], [])
        self.assertIn("rotated %s -> AKIASECOND" % NEW_KEY, done.stdout)

    # Review of sd:13913: every machine keeps its own registry checkout, so
    # one that has not pulled the new line still reads the old item. Rotate
    # never revokes; revoke-old does, once the operator says every machine
    # pulled, and never the key this machine reads.
    def rotated_once(self, box):
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        box.scenario["new_key"] = ["AKIASECOND", "second-secret"]
        box.identity("AKIASECOND", AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def test_rotate_keeps_the_old_key_live_for_other_machines(self):
        box = self.ready()
        done = self.rotated_once(box)
        self.assertEqual(box.state["deleted"], [])
        self.assertIn(NEW_KEY, box.vault_item("aws-x-agent-key-akianewkey"))
        self.assertIn("%s stays active" % NEW_KEY, done.stdout)
        self.assertIn("revoke-old x", done.stdout)

    def test_revoke_old_revokes_every_key_but_the_one_this_machine_reads(self):
        box = self.ready()
        self.rotated_once(box)
        done = box.run("revoke-old", "x", answer="y\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertIsNone(box.vault_item("aws-x-agent-key-akianewkey"))
        self.assert_in_vault(box, "AKIASECOND", "second-secret")
        self.assertIn("revoked %s" % NEW_KEY, done.stdout)
        # Review of sd:13913: a machine still on its static key uses the
        # old key until it runs keys or rotate; say so before revoking.
        self.assertIn("every machine must have run 'keys x' or 'rotate x' after pulling "
                      "the registry", done.stdout)
        self.assertLess(done.stdout.index("every machine must"), done.stdout.index("revoked"))

    def test_revoke_old_asks_and_a_no_deletes_nothing(self):
        # sd:14747: another machine may still read the old key; revoke-old
        # names each key with its create date and deletes only on a yes.
        for answer in ("n\n", "\n", "yes please\n", "<y>\n"):
            with self.subTest(answer=answer):
                box = self.ready()
                self.rotated_once(box)
                done = box.run("revoke-old", "x", answer=answer)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("%s (created 2026-01-01" % NEW_KEY, done.stdout)
                self.assertIn("[y/N]", done.stdout)
                self.assertIn("nothing was revoked", done.stdout)
                self.assertEqual(box.state["deleted"], [])
                self.assertIn(NEW_KEY, box.vault_item("aws-x-agent-key-akianewkey"))

    def test_revoke_old_never_revokes_the_key_this_machine_reads(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        done = box.run("revoke-old", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.state["deleted"], [])
        self.assertIn("nothing to revoke", done.stdout)

    def test_revoke_old_on_a_machine_behind_never_revokes_the_newer_key(self):
        # Ruling on sd:13913: a machine whose registry is behind keeps the
        # old key; the key others now read is newer and must stay.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        behind = box.registry()
        self.rotate_to(box, "AKIASECOND")
        (box.config / "secrets" / "secrets.list").write_text(behind)
        done = box.run("revoke-old", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("AKIASECOND", done.stderr)
        self.assertIn("pull the registry", done.stderr)
        self.assertEqual(box.state["deleted"], [])

    def rotate_to(self, box, key_id):
        box.scenario["new_key"] = [key_id, key_id.lower() + "-secret"]
        box.identity(key_id, AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_revoke_old_refuses_without_a_terminal_or_under_a_dry_run(self):
        box = self.ready()
        self.rotated_once(box)
        self.assertEqual(box.run("revoke-old", "x", tty=False).returncode, 1)
        self.assertEqual(box.run("revoke-old", "x", DRY_RUN="1").returncode, 1)
        self.assertEqual(box.state["deleted"], [])

    def test_rotate_at_the_key_limit_names_the_live_keys(self):
        # sd:14747: the error lists the keys with their dates and warns
        # what revoke-old deletes; it no longer sends the reader there.
        box = self.ready()
        self.rotated_once(box)
        box.scenario["new_key"] = ["AKIATHIRD", "third-secret"]
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("%s (created 2026-01-01" % NEW_KEY, done.stderr)
        self.assertIn("AKIASECOND (created 2026-01-02", done.stderr)
        self.assertIn("revoke-old deletes every key but the one this machine reads",
                      done.stderr)
        self.assertNotIn("frees one", done.stderr)
        self.assertEqual(box.state["deleted"], [])
        self.assertEqual(box.run("revoke-old", "x", answer="y\n").returncode, 0)
        box.identity("AKIATHIRD", AGENT_ARN)
        again = box.run("rotate", "x")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assert_in_vault(box, "AKIATHIRD", "third-secret")

    def static_machine_behind(self, box):
        """Two machines held the static OLD_KEY; the first rotated it into
        1Password. This one pulled the registry but still holds OLD_KEY."""
        box.scenario["keys"] = [OLD_KEY]
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("rotate", "x").returncode, 0)
        box.state["profiles"]["agent-x"].pop("credential_process")
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")

    def test_rotate_on_a_static_machine_adopts_the_newer_stored_key(self):
        box = self.ready()
        self.static_machine_behind(box)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, NEW_KEY, NEW_SECRET)
        self.assertEqual(box.state["created"], [NEW_KEY])
        self.assertEqual(box.state["deleted"], [])
        self.assertIn("now reads %s" % NEW_KEY, done.stdout)

    def test_keys_on_a_static_machine_adopts_the_newer_stored_key(self):
        box = self.ready()
        self.static_machine_behind(box)
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, NEW_KEY, NEW_SECRET)
        self.assertEqual(box.state["created"], [NEW_KEY])
        self.assertIn("already in 1Password", done.stdout)

    def test_an_adoption_the_profile_does_not_take_puts_the_static_key_back(self):
        box = self.ready()
        self.static_machine_behind(box)
        box.scenario["process_refused"] = True
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret"})
        self.assertEqual(box.state["created"], [NEW_KEY])

    def test_keys_refuses_when_the_user_holds_a_key_no_registry_line_names(self):
        box = self.ready()
        self.second_machine(box)
        (box.config / "secrets" / "secrets.list").unlink()
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("already holds", done.stderr)
        self.assertEqual(box.state["created"], [NEW_KEY])

    def test_keys_and_rotate_refuse_without_a_terminal(self):
        # Ruling #128728: rotation runs from a terminal, where 1Password
        # can ask; a job has only the read-only service account.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        for command in ("keys", "rotate"):
            with self.subTest(command=command):
                done = box.run(command, "x", tty=False)
                self.assertEqual(done.returncode, 1)
                self.assertIn("terminal", done.stderr)
                self.assertEqual(box.state["created"], [])

    def test_keys_again_makes_no_second_key(self):
        # A rerun reads the key 1Password holds; it never takes the user's
        # second key slot (review of sd:13913).
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        again = box.run("keys", "x")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already in 1Password", again.stdout)
        self.assertEqual(box.state["created"], [NEW_KEY])

    def test_a_failed_store_in_1password_deletes_the_key_and_leaves_the_profile(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("keys", "x", FAKE_OP_FAIL="item create")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertNotIn("aws-x-agent-key ", box.registry())
        self.assertNotIn("credential_process", box.state["profiles"].get("agent-x", {}))

    def test_ctrl_c_at_the_1password_prompt_deletes_the_new_key(self):
        # Review of sd:13913: an interrupt is no vault.Failed; the key IAM
        # made stayed live with no registry line, blocking the next keys.
        for command in ("keys", "rotate"):
            with self.subTest(command=command):
                box = self.ready()
                self.addCleanup(box.cleanup)
                if command == "rotate":
                    box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
                    box.identity(OLD_KEY, AGENT_ARN)
                box.identity(NEW_KEY, AGENT_ARN)
                done = box.run(command, "x", FAKE_OP_INTERRUPT="item create")
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(box.state["deleted"], [NEW_KEY], done.stderr)
                self.assertNotIn("aws-x-agent-key ", box.registry())

    def test_ctrl_c_at_the_read_back_deletes_the_new_item(self):
        # sd:14051: an interrupt inside op's read-back left the item for a
        # key that was deleted.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("keys", "x", FAKE_OP_INTERRUPT="read --no-newline")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(box.state["deleted"], [NEW_KEY], done.stderr)
        self.assertIsNone(box.vault_item("aws-x-agent-key-akianewkey"), done.stderr)
        self.assertNotIn("aws-x-agent-key ", box.registry())

    def test_a_failed_read_back_whose_delete_fails_says_so(self):
        # sd:14051: the error said the item was deleted when op could not.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("keys", "x", FAKE_OP_FAIL="read,item delete")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("it was deleted", done.stderr)
        self.assertIn("delete it by hand", done.stderr)
        self.assertIsNotNone(box.vault_item("aws-x-agent-key-akianewkey"))
        self.assertEqual(box.state["deleted"], [NEW_KEY])

    def test_an_unreadable_registry_makes_no_key(self):
        # sd:14051: the registry was read after create-access-key, so a
        # PermissionError there left a live key with no stored secret.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        registry = box.config / "secrets" / "secrets.list"
        registry.parent.mkdir(parents=True)
        registry.write_text("# name ref used-by scope rotate-by\n")
        registry.chmod(0)
        self.addCleanup(registry.chmod, 0o600)
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.state["created"], [], done.stderr)
        self.assertIn(str(registry.resolve()), done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_a_failed_registry_rollback_keeps_the_key_and_item(self):
        # sd:14051: the cleanup deleted the key and item the registry still
        # named when putting the old line back failed.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        box.scenario["process_refused"] = True
        second_point_fails = box.python("python-rollback-fails", (
            "_point, _calls = aws_setup_vault.point, []\n"
            "def point(secret, line):\n"
            "    _calls.append(line)\n"
            "    if len(_calls) > 1:\n"
            "        raise PermissionError(13, 'Permission denied')\n"
            "    return _point(secret, line)\n"
            "aws_setup_vault.point = point\n"))
        done = box.run("keys", "x", PYTHON=str(second_point_fails))
        self.assertEqual(done.returncode, 1)
        self.assertIn("aws-x-agent-key op://system-tools/aws-x-agent-key-akianewkey/",
                      box.registry(), done.stderr)
        self.assertIsNotNone(box.vault_item("aws-x-agent-key-akianewkey"))
        self.assertEqual(box.state["deleted"], [], done.stderr)
        self.assertIn("kept", done.stderr)

    def test_a_failed_rotation_puts_a_session_token_back(self):
        # sd:14051: the snapshot kept only the key pair, so the restore
        # dropped aws_session_token.
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret",
                    aws_session_token="old-token")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        box.scenario["process_refused"] = True
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret",
                          "aws_session_token": "old-token"}, done.stderr)

    def test_ctrl_c_while_the_profile_is_verified_puts_everything_back(self):
        # Review of sd:13913: an interrupt after the registry switched left
        # the unverified key published and the static key gone.
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        box.scenario["interrupt"] = {"match": ["sts", "get-caller-identity"], "profile": "agent-x"}
        done = box.run("rotate", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("aws-x-agent-key ", box.registry(), done.stderr)
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret"})
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertIsNone(box.vault_item("aws-x-agent-key-akianewkey"))

    def test_a_rotation_the_profile_does_not_take_puts_the_old_key_back(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        before = box.registry()
        box.scenario["new_key"] = ["AKIASECOND", "second-secret"]
        box.identity("AKIASECOND", AGENT_ARN)
        box.scenario["process_refused"] = True
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn(NEW_KEY, done.stderr)
        self.assertEqual(box.registry(), before)
        self.assertIsNotNone(box.vault_item("aws-x-agent-key-akianewkey"))
        self.assertIsNone(box.vault_item("aws-x-agent-key-akiasecond"))
        self.assertEqual(box.state["deleted"], ["AKIASECOND"])

    # Review of sd:13913, class 1: a check that the profile reads the new
    # key through a proxy (the registry, the user's ARN) and not through
    # what the CLI uses. A static key left in the credentials file answers
    # as the agent too, so the old key was revoked while still in use.
    def test_a_static_key_written_with_a_colon_or_capitals_is_taken_out(self):
        for line in ("aws_access_key_id: %s" % OLD_KEY, "AWS_ACCESS_KEY_ID = %s" % OLD_KEY):
            with self.subTest(line=line):
                box = self.ready()
                self.addCleanup(box.cleanup)
                box.identity(OLD_KEY, AGENT_ARN)
                box.identity(NEW_KEY, AGENT_ARN)
                box.profile("agent-x", aws_secret_access_key="old-secret")
                box.credentials.write_text(box.credentials.read_text().replace(
                    "[agent-x]\n", "[agent-x]\n%s\n" % line))
                done = box.run("rotate", "x")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(box.static("agent-x"), {})
                self.assertIn("[admin-x]", box.credentials.read_text())
                self.assertEqual(box.state["deleted"], [], "the old key stays live")

    def test_rotate_never_revokes_a_static_key_the_profile_still_reads(self):
        # Whatever the strip misses, the old key goes only once the profile
        # holds no static key and its credential_process reads the new one.
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("rotate", "x", PYTHON=str(box.strip_misses()))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn(OLD_KEY, box.state["deleted"])
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret"})
        self.assertNotIn("aws-x-agent-key ", box.registry())

    def test_keys_never_keeps_a_new_key_a_static_one_shadows(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        box.profile("agent-x", aws_session_token="stale")
        done = box.run("keys", "x", PYTHON=str(box.strip_misses()))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertNotIn("aws-x-agent-key ", box.registry())

    # Class 2: a step that decides from this machine's profile alone while
    # the registry and 1Password are shared. A second machine's `keys`
    # made a second IAM key (the user's last slot), repointed the registry
    # and stranded the first live.
    def second_machine(self, box):
        """The first machine ran keys; this one has the shared registry and
        vault but no agent profile yet."""
        box.identity(NEW_KEY, AGENT_ARN)
        self.assertEqual(box.run("keys", "x").returncode, 0)
        box.state["profiles"].pop("agent-x")
        box.scenario["new_key"] = ["AKIASECOND", "second-secret"]
        box.identity("AKIASECOND", AGENT_ARN)

    def test_keys_on_a_second_machine_reads_the_stored_key(self):
        box = self.ready()
        self.second_machine(box)
        before = box.registry()
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.state["created"], [NEW_KEY])
        self.assertEqual(box.registry(), before)
        self.assertIn("already in 1Password", done.stdout)
        self.assertTrue(box.state["profiles"]["agent-x"]["credential_process"].endswith(
            "secrets.sh get aws-x-agent-key"))

    def test_keys_refuses_a_registry_line_that_does_not_read(self):
        box = self.ready()
        self.second_machine(box)
        shutil.rmtree(box.op / "system-tools" / "aws-x-agent-key-akianewkey")
        before = box.registry()
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not read", done.stderr)
        self.assertEqual(box.state["created"], [NEW_KEY])
        self.assertEqual(box.registry(), before)

    def test_rotate_on_a_second_machine_replaces_the_stored_key(self):
        box = self.ready()
        self.second_machine(box)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_in_vault(box, "AKIASECOND", "second-secret")
        self.assertEqual(box.state["deleted"], [])

    def test_keys_refuses_a_dry_run(self):
        # It has no printing path: it creates a real key whatever DRY_RUN says.
        box = self.ready()
        done = box.run("keys", "x", DRY_RUN="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot be dry-run", done.stderr)
        self.assertEqual(box.state["created"], [])

    def test_keys_deletes_the_key_when_the_profile_does_not_authenticate(self):
        # The key answers from a credentials file of its own, so the store is
        # happy. The profile's reader is refused, so the profile is not
        # usable. Reporting the key as stored would name a credential nothing
        # can use, and would leave a live key no profile references.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        box.scenario["process_refused"] = True
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("did not authenticate", done.stderr)
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertNotIn("aws-x-agent-key ", box.registry())
        self.assertIsNone(box.vault_item("aws-x-agent-key-akianewkey"))
    def test_rotate_refuses_a_dry_run(self):
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old")
        done = box.run("rotate", "x", DRY_RUN="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot be dry-run", done.stderr)
        self.assertEqual(box.state["deleted"], [])

    def test_the_secret_never_reaches_a_command_line(self):
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        for call in box.calls():
            self.assertNotIn(NEW_SECRET, " ".join(call["argv"]), call["rest"][:2])
            self.assertNotIn(NEW_SECRET, call["stdin"] or "", call["rest"][:2])
        self.assertNotIn(NEW_SECRET, done.stdout + done.stderr)
        self.assertNotIn(NEW_SECRET, (box.dir / "op-argv.log").read_text())
        self.assertIn(NEW_SECRET, box.vault_item("aws-x-agent-key-akianewkey"))
    def test_a_key_that_answers_as_somebody_else_is_never_stored(self):
        box = self.ready()
        box.identity(NEW_KEY, OTHER_ARN)
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("answers as '%s'" % OTHER_ARN, done.stderr)
        self.assertNotIn("agent-x", box.state["profiles"])
        self.assertEqual(box.state["deleted"], [NEW_KEY])

    def test_a_key_that_never_answers_is_deleted_again(self):
        box = self.ready()
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("never answered", done.stderr)
        self.assertNotIn("agent-x", box.state["profiles"])
        self.assertEqual(box.state["deleted"], [NEW_KEY])

    def test_a_user_under_a_path_is_not_mistaken_for_somebody_else(self):
        # An IAM user carries a path, so a user created under one answers as
        # `user/automation/agent`. An ARN rebuilt from the account id and
        # the user name would not match it, and the key just created for that
        # user would be deleted as another identity's.
        pathed = "arn:aws:iam::%s:user/automation/agent" % ACCOUNT_ID
        box = self.ready()
        box.user_arn(pathed)
        box.identity(NEW_KEY, pathed)
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.state["deleted"], [])
        self.assertIn(NEW_KEY, box.vault_item("aws-x-agent-key-akianewkey"))

    def test_a_key_is_not_created_when_the_user_cannot_be_read(self):
        # Both sides of the identity comparison would be empty if the lookup
        # failed after the key was made -- and empty equals empty, so an
        # unauthenticated key would have been stored and reported as working.
        box = self.ready()
        box.user_arn("")
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.state["created"], [])
        self.assertEqual(box.state["deleted"], [])
        self.assertNotIn("agent-x", box.state["profiles"])

    def test_a_key_that_cannot_be_written_into_the_profile_is_deleted(self):
        # A failed write must not leave the key it had just created live,
        # nor a registry line naming it.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        process = "%s get aws-x-agent-key" % shlex.quote(str(PINNED_SECRETS_SH))
        box.refuse("configure", "set", "credential_process", process,
                   stderr="cannot write the config file")
        done = box.run("keys", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.state["created"], [NEW_KEY])
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertNotIn("aws-x-agent-key ", box.registry())
        self.assertIsNone(box.vault_item("aws-x-agent-key-akianewkey"))
    def test_a_failed_keys_leaves_nothing_the_next_keys_refuses_on(self):
        # A failed run left a profile naming a key that no longer exists,
        # and every later `keys` refused in its name. The registry line is
        # what the profile reads, so a failure takes it back out.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        box.scenario["process_refused"] = True
        self.assertEqual(box.run("keys", "x").returncode, 1)
        box.scenario["process_refused"] = False
        box.scenario["new_key"] = ["AKIASECOND", "second-secret"]
        box.identity("AKIASECOND", AGENT_ARN)
        again = box.run("keys", "x")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("AKIASECOND", box.vault_item("aws-x-agent-key-akiasecond"))
    def test_an_interrupted_probe_leaves_no_secret_on_disk(self):
        # The probe writes the new secret into a temporary file of its own.
        # Without a trap, a Ctrl-C or a SIGTERM between that write and the
        # `rm -rf` left the secret on disk, which is the single thing the
        # private file exists to avoid. The directory is read from the call
        # log rather than from TMPDIR: macOS `mktemp` resolves its own
        # per-user temporary directory and ignores that variable.
        box = self.ready()
        box.identity(NEW_KEY, AGENT_ARN)
        box.hang("sts", "get-caller-identity")

        process = box.start("keys", "x")
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 30
        written = None
        while time.monotonic() < deadline:
            for call in box.calls():
                if call.get("env_credentials_file"):
                    written = pathlib.Path(call["env_credentials_file"])
                    break
            if written is not None and written.exists():
                break
            time.sleep(0.05)
        else:
            self.fail("the probe never wrote its credentials file")
        self.assertIn(NEW_SECRET, written.read_text())

        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        process.wait(timeout=30)
        # The probe runs in a command substitution, so the shell holding the
        # directory is not the one `wait` returns for. Give its trap a moment
        # to run rather than reading the filesystem a microsecond too early.
        gone = time.monotonic() + 30
        while written.parent.exists() and time.monotonic() < gone:
            time.sleep(0.05)

        self.assertFalse(written.parent.exists(),
                         "the probe directory outlived the shell that made it")

    def test_rotate_keeps_the_old_key_when_the_profile_cannot_be_written(self):
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        process = "%s get aws-x-agent-key" % shlex.quote(str(HERE.parent.parent / "local-secrets/secrets.sh"))
        box.refuse("configure", "set", "credential_process", process,
                   stderr="cannot write the config file")
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn(OLD_KEY, done.stderr)
        self.assertNotIn(OLD_KEY, box.state["deleted"])
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret"})
    def test_rotate_keeps_the_old_key_when_the_new_one_never_answers(self):
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(box.state["deleted"], [NEW_KEY])
        self.assertNotIn(OLD_KEY, box.state["deleted"])
        self.assertEqual(box.static("agent-x"),
                         {"aws_access_key_id": OLD_KEY, "aws_secret_access_key": "old-secret"})

    def test_rotate_never_deletes_the_key_it_replaces(self):
        # Another machine may still read the old key; the next rotate
        # revokes it (review of sd:13913).
        box = self.ready()
        box.profile("agent-x", aws_access_key_id=OLD_KEY, aws_secret_access_key="old-secret")
        box.identity(OLD_KEY, AGENT_ARN)
        box.identity(NEW_KEY, AGENT_ARN)
        done = box.run("rotate", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(box.state["deleted"], [])
        self.assertIn(NEW_KEY, box.vault_item("aws-x-agent-key-akianewkey"))
        self.assertFalse([c for c in box.calls() if c["rest"][:2] == ["iam", "delete-access-key"]])

    def test_simulate_passes_a_region_to_every_call_it_makes(self):
        # IAM is global, but the CLI refuses a call without a region and an
        # `aws login` profile carries none.
        box = self.sandbox()
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.rule("simulate-custom-policy", stdout="allowed")
        box.run("simulate", "x")
        made = [c for c in box.calls() if c["rest"][:2] != ["configure"]]
        self.assertTrue(made)
        for call in made:
            self.assertEqual(call["region"], "eu-west-1", call["rest"][:2])
        simulated = [c for c in box.calls() if "simulate-custom-policy" in c["rest"]]
        self.assertTrue(simulated)
        identity = [c for c in box.calls() if c["rest"][:2] == ["sts", "get-caller-identity"]]
        self.assertTrue(identity)

    def test_every_configured_bucket_is_simulated(self):
        # Taking the first word of S3_BUCKETS left the rest of a multi-bucket
        # account unchecked and reported it as passing.
        box = self.sandbox(buckets="alpha beta gamma")
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.rule("simulate-custom-policy", stdout="allowed")
        box.run("simulate", "x")
        resources = []
        for call in box.calls():
            if "--resource-arns" in call["rest"]:
                resources.append(call["rest"][call["rest"].index("--resource-arns") + 1])
        for bucket in ("alpha", "beta", "gamma"):
            self.assertIn("arn:aws:s3:::%s/probe.txt" % bucket, resources)
            self.assertIn("arn:aws:s3:::%s" % bucket, resources)

    def test_a_bucket_list_of_only_separators_is_a_failure_not_a_pass(self):
        box = self.sandbox(buckets="   ")
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.rule("simulate-custom-policy", stdout="allowed")
        done = box.run("simulate", "x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("names no bucket to check", done.stderr)

    def test_the_check_fails_when_a_disk_read_path_reopens(self):
        # A simulator that allows everything stands for a policy that lost
        # the deny: every route to a managed disk must then fail (sd:2870).
        for level in ("readonly", "operator", "sandbox"):
            with self.subTest(level=level):
                box = self.sandbox(level=level)
                box.profile("default", aws_access_key_id="AKIAADMIN")
                box.identity("AKIAADMIN", ADMIN_ARN)
                box.rule("simulate-custom-policy", stdout="allowed")
                done = box.run("simulate", "x")
                self.assertEqual(done.returncode, 1)
                for action in disk_routes(level):
                    self.assertIn("FAIL want explicitDeny, got allowed: %s * " % action, done.stdout)
                for kind in ("snapshot", "image"):
                    for context in ("aws:ResourceTag/claude-managed=true ec2:Owner=%s" % ACCOUNT_ID, "ec2:Owner=%s" % ACCOUNT_ID):
                        self.assertRegex(done.stdout, r"FAIL want explicitDeny, got allowed: ec2:RunInstances "
                                                      r"arn:aws:ec2:eu-west-1::%s/\S+ \[%s\]\n" % (kind, context))

    def test_the_check_tells_a_private_image_from_an_approved_one(self):
        # A simulator that answers by owner, as the policy should: the private
        # untagged image is denied, and the Canonical one launches at sandbox.
        box = self.sandbox(level="sandbox")
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.identity("AKIAADMIN", ADMIN_ARN)
        box.rule("simulate-custom-policy", "ContextKeyValues=%s," % ACCOUNT_ID, stdout="explicitDeny")
        box.rule("simulate-custom-policy", stdout="allowed")
        done = box.run("simulate", "x")
        image = "ec2:RunInstances arn:aws:ec2:eu-west-1::image/ami-0123456789abcdef0"
        self.assertIn("PASS explicitDeny %s [ec2:Owner=%s]\n" % (image, ACCOUNT_ID), done.stdout)
        self.assertIn("PASS allowed %s [ec2:Owner=099720109477]\n" % image, done.stdout)



class ConfigLocation(unittest.TestCase):
    """Account files and shared settings live in <config>/aws-setup/."""

    def test_no_accounts_names_the_config_folder_and_the_example(self):
        with tempfile.TemporaryDirectory() as home:
            config = pathlib.Path(home) / "config"
            done = subprocess.run(
                ["/bin/sh", str(SCRIPT), "accounts"], capture_output=True, text=True,
                env={"PATH": os.environ["PATH"], "HOME": home,
                     "SYSTEM_TOOLS_CONFIG": str(config)})
            want = config / "aws-setup" / "accounts"
            self.assertIn("copy local-aws-setup/accounts/example.env.example to %s/<name>.env" % want,
                          done.stdout + done.stderr)

    def test_the_accounts_dir_override_and_the_shared_env_are_read(self):
        with tempfile.TemporaryDirectory() as home:
            root = pathlib.Path(home)
            config = root / "config"
            (config / "aws-setup").mkdir(parents=True)
            (config / "aws-setup" / ".env").write_text("MANAGED_TAG_KEY=from-config-env\n")
            accounts = root / "elsewhere"
            accounts.mkdir()
            (accounts / "x.env").write_text(
                "ACCOUNT_ID=%s\nLEVEL=operator\nADMIN_PROFILE=admin-x\n" % ACCOUNT_ID)
            done = subprocess.run(
                ["/bin/sh", str(SCRIPT), "render", "x"], capture_output=True, text=True,
                env={"PATH": os.environ["PATH"], "HOME": home,
                     "SYSTEM_TOOLS_CONFIG": str(config),
                     "AWS_SETUP_ACCOUNTS_DIR": str(accounts)})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("from-config-env", done.stdout)


class LifecycleCase(unittest.TestCase):
    def decision(self, document, action, resource, context, broad=False):
        # Small independent evaluator for the renderer's supported conditions.
        from fnmatch import fnmatchcase
        allowed = broad
        for item in document["Statement"]:
            resources = item.get("Resource", item.get("NotResource"))
            if isinstance(resources, str):
                resources = [resources]
            action_patterns = item.get("Action", item.get("NotAction"))
            if isinstance(action_patterns, str):
                action_patterns = [action_patterns]
            matches_action = any(fnmatchcase(action, pattern) for pattern in action_patterns)
            if "NotAction" in item:
                matches_action = not matches_action
            if not matches_action:
                continue
            matches_resource = any(fnmatchcase(resource, pattern) for pattern in resources)
            if "NotResource" in item:
                matches_resource = not matches_resource
            if not matches_resource:
                continue
            matches = True
            for operator, entries in item.get("Condition", {}).items():
                for key, expected in entries.items():
                    expected = expected if isinstance(expected, list) else [expected]
                    actual = context.get(key)
                    if operator == "StringEquals":
                        matches &= actual in expected
                    elif operator == "StringNotEqualsIfExists":
                        matches &= actual not in expected
                    elif operator == "ForAnyValue:StringEquals":
                        matches &= any(value in expected for value in (actual or []))
                    elif operator == "BoolIfExists":
                        matches &= actual is None or actual in expected
                    elif operator == "DateGreaterThan":
                        # IAM: an absent key never matches; any listed floor may.
                        when = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00"))
                        matches &= actual is not None and any(when(actual) > when(floor) for floor in expected)
                    else:
                        self.fail("unsupported condition " + operator)
            if matches:
                if item["Effect"] == "Deny":
                    return "explicitDeny"
                allowed = True
        return "allowed" if allowed else "implicitDeny"

    def test_cleanup_requires_tags_and_sandbox_even_with_broad_extra(self):
        cases = {"DisassociateAddress": ["elastic-ip", "network-interface"],
                 "ReleaseAddress": ["elastic-ip"], "DeleteSecurityGroup": ["security-group"],
                 "DeleteKeyPair": ["key-pair"], "DeleteVolume": ["volume"],
                 "DeleteNetworkInterface": ["network-interface"], "DeleteSnapshot": ["snapshot"]}
        for level in ("readonly", "operator", "sandbox"):
            policy = render(level)
            for action, kinds in cases.items():
                for kind in kinds:
                    account = "" if kind == "snapshot" else ACCOUNT_ID
                    resource = f"arn:aws:ec2:us-east-1:{account}:{kind}/probe"
                    with self.subTest(level=level, action=action, kind=kind):
                        for tag in (None, "false"):
                            context = {} if tag is None else {"aws:ResourceTag/claude-managed": tag}
                            self.assertEqual(self.decision(policy, "ec2:" + action, resource, context, broad=True), "explicitDeny")
                        context = {"aws:ResourceTag/claude-managed": "true"}
                        expected = "allowed" if level == "sandbox" else "explicitDeny"
                        self.assertEqual(self.decision(policy, "ec2:" + action, resource, context, broad=True), expected)
                        self.assertEqual(self.decision(policy, "ec2:" + action, resource, context), expected)

    def test_cleanup_stays_in_the_configured_account(self):
        policy = render("sandbox")
        volume = "arn:aws:ec2:us-east-1:999988887777:volume/probe"
        self.assertEqual(self.decision(policy, "ec2:DeleteVolume", volume, {"aws:ResourceTag/claude-managed": "true"}), "implicitDeny")

    def test_snapshot_tags_cannot_change(self):
        policy = render("sandbox")
        resource = "arn:aws:ec2:us-east-1::snapshot/probe"
        context = {"aws:TagKeys": ["claude-managed"], "aws:RequestTag/claude-managed": "true"}
        for action in ("ec2:CreateTags", "ec2:DeleteTags"):
            self.assertEqual(self.decision(policy, action, resource, context, broad=True), "explicitDeny")
        for operation in ("CreateSnapshot", "CreateVolume"):
            context["ec2:CreateAction"] = operation
            self.assertEqual(self.decision(policy, "ec2:CreateTags", resource, context, broad=True), "explicitDeny")

    def test_no_level_reaches_a_managed_disk(self):
        # A snapshot, image, volume or guest key turns a deployment's disk
        # into something the agent can read (sd:2870). Every level denies
        # each route in one statement, so the levels cannot drift apart, and
        # a missing Allow says nothing once a broader policy is attached.
        tagged = {"aws:ResourceTag/claude-managed": "true",
                  "aws:RequestTag/claude-managed": "true"}
        for level in ("readonly", "operator", "sandbox"):
            policy = render(level)
            self.assertEqual(actions_of(statement(policy, "DenyReadingManagedDisks")), disk_routes(level))
            self.assertEqual([a for a in DISK_ROUTES if a in actions_of(statement(policy, "HardDenies"))], [])
            for action in disk_routes(level):
                for resource in ("arn:aws:ec2:us-east-1::snapshot/probe", "arn:aws:ec2:us-east-1:%s:volume/probe" % ACCOUNT_ID):
                    with self.subTest(level=level, action=action, resource=resource):
                        self.assertEqual(self.decision(policy, action, resource, tagged, broad=True), "explicitDeny")

    def test_launch_sources_are_an_owner_allowlist(self):
        # A tag names only the disks someone remembered to tag: an untagged
        # private backup image or snapshot must not launch either (sd:2870).
        private = {"ec2:Owner": ACCOUNT_ID}
        for level in ("readonly", "operator", "sandbox"):
            policy = render(level)
            for kind in ("snapshot/snap-probe", "image/ami-probe"):
                resource = "arn:aws:ec2:us-east-1::" + kind
                for context in ({**private, "aws:ResourceTag/claude-managed": "true"}, private, {}):
                    with self.subTest(level=level, kind=kind, context=context):
                        self.assertEqual(self.decision(policy, "ec2:RunInstances", resource, context, broad=True), "explicitDeny")
                for owner in ("amazon", "099720109477"):
                    with self.subTest(level=level, kind=kind, owner=owner):
                        self.assertEqual(self.decision(policy, "ec2:RunInstances", resource, {"ec2:Owner": owner}),
                                         "allowed" if level == "sandbox" else "explicitDeny")

    def test_rendered_policies_fit_managed_policy_limit(self):
        for level in ("readonly", "operator", "sandbox"):
            self.assertLessEqual(len(json.dumps(render(level), separators=(",", ":"))), 6144)


class ExtraPolicyCase(unittest.TestCase):
    sandbox = CommandCase.sandbox
    ready = CommandCase.ready
    def extra(self, box, name="provision", document=None):
        folder = box.accounts / "x.policies"
        folder.mkdir(exist_ok=True)
        document = document or {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "ssm:DescribeInstanceInformation", "Resource": "*"}]}
        (folder / (name + ".json")).write_text(json.dumps(document))
        return document

    def test_extras_render_and_apply_with_base(self):
        box = self.ready(EXTRA_POLICIES="provision")
        document = self.extra(box)
        done = box.run("render", "x", "provision")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), document)
        box.rule("get-policy", exit=255)
        done = box.run("apply", "x")
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = box.calls()
        attached = [c for c in calls if "attach-user-policy" in c["rest"]]
        self.assertEqual({c["rest"][-1] for c in attached}, {f"arn:aws:iam::{ACCOUNT_ID}:policy/{name}" for name in ("agent-base", "provision")})
        query = next(c["argv"] for c in calls if "list-attached-user-policies" in c["rest"])
        query = query[query.index("--query") + 1]
        self.assertIn("policy/agent-base'", query)
        self.assertIn("policy/provision'", query)

    def test_fresh_provisioning_example_renders_complete_scoped_setup(self):
        values = {"ACCOUNT_ID": ACCOUNT_ID, "REGION": "eu-west-1", "VPC_ID": "vpc-example",
                  "OWNER": "example-owner", "PROJECT": "example-project", "PURPOSE": "example-purpose",
                  "MANAGED_BY": "example-deployer", "DEPLOYMENT_KEY_PREFIX": "example-deployment",
                  "LEGACY_KEY_PREFIX": "example-legacy", "AGENT_USER": "agent"}
        raw = (HERE.parent / "accounts" / "provisioning-policy.json.example").read_text()
        self.assertEqual(set(re.findall(r"{{([A-Z_]+)}}", raw)), set(values))
        for name, value in values.items():
            raw = raw.replace("{{" + name + "}}", value)
        role = f"arn:aws:iam::{ACCOUNT_ID}:role/example-instance"
        box = self.ready(level="sandbox", EXTRA_POLICIES="provision", PASS_ROLE_ARNS=role)
        extra = self.extra(box, document=json.loads(raw))
        rendered = box.run("render", "x", "provision")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        self.assertEqual(json.loads(rendered.stdout), extra)
        base = box.run("render", "x")
        self.assertEqual(base.returncode, 0, base.stderr)
        policy = json.loads(base.stdout)
        policy["Statement"].extend(extra["Statement"])
        decision = LifecycleCase.decision
        prefix = f"arn:aws:ec2:eu-west-1:{ACCOUNT_ID}:"
        tags = {"Owner": values["OWNER"], "Project": values["PROJECT"], "Purpose": values["PURPOSE"],
                "ManagedBy": values["MANAGED_BY"], "claude-managed": "true"}
        request = {"aws:RequestTag/" + key: value for key, value in tags.items()}
        resource = {"aws:ResourceTag/" + key: value for key, value in tags.items()}
        for action, arn, context in [
            ("ec2:ImportKeyPair", prefix + "key-pair/example-deployment-123", request),
            ("ec2:ImportKeyPair", prefix + "key-pair/example-legacy-123", request),
            ("ec2:CreateSecurityGroup", prefix + "vpc/vpc-example", {}),
            ("ec2:CreateSecurityGroup", prefix + "security-group/probe", request),
            ("ec2:AuthorizeSecurityGroupIngress", prefix + "security-group/probe", resource),
            ("ec2:AuthorizeSecurityGroupIngress", prefix + "security-group-rule/probe", request),
            ("ec2:AuthorizeSecurityGroupEgress", prefix + "security-group-rule/probe", request),
            ("ec2:AllocateAddress", prefix + "elastic-ip/probe", request),
            ("ec2:AssociateAddress", prefix + "network-interface/probe", resource),
            ("ssm:SendCommand", prefix + "instance/probe", resource),
            ("ssm:SendCommand", "arn:aws:ssm:eu-west-1::document/AWS-RunShellScript", {}),
            ("ssm:StartSession", prefix + "instance/probe", {**resource, "ssm:SessionDocumentAccessCheck": "true"}),
            ("iam:PassRole", role, {"iam:PassedToService": "ec2.amazonaws.com"}),
            ("ec2:DeleteSecurityGroup", prefix + "security-group/probe", resource),
            # The deployment's hourly cost estimate reads the Pricing API: read-only, no spend (sd:5356).
            ("pricing:GetProducts", "*", {}),
        ]:
            with self.subTest(action=action, arn=arn):
                self.assertEqual(decision(self, policy, action, arn, context), "allowed")
        for action, kinds in (("ssm:SendCommand", ("instance",)),
                              ("ssm:StartSession", ("instance",)),
                              ("ec2:AuthorizeSecurityGroupIngress", ("security-group",)),
                              ("ec2:RevokeSecurityGroupIngress", ("security-group",)),
                              ("ec2:AuthorizeSecurityGroupEgress", ("security-group",)),
                              ("ec2:RevokeSecurityGroupEgress", ("security-group",)),
                              ("ec2:AssociateAddress", ("instance", "elastic-ip", "network-interface"))):
            for kind in kinds:
                for managed in (None, "false"):
                    context = dict(resource)
                    if managed is None:
                        del context["aws:ResourceTag/claude-managed"]
                    else:
                        context["aws:ResourceTag/claude-managed"] = managed
                    with self.subTest(action=action, kind=kind, managed=managed):
                        self.assertEqual(decision(self, policy, action, prefix + kind + "/probe", context), "implicitDeny")
        for operation, kind in (("AllocateAddress", "elastic-ip/probe"),
                                ("CreateSecurityGroup", "security-group/probe"),
                                ("ImportKeyPair", "key-pair/example-legacy-probe")):
            for action in ("ec2:" + operation, "ec2:CreateTags"):
                for managed in (None, "false"):
                    context = {**request, "ec2:CreateAction": operation}
                    if managed is None:
                        del context["aws:RequestTag/claude-managed"]
                    else:
                        context["aws:RequestTag/claude-managed"] = managed
                    with self.subTest(action=action, kind=kind, managed=managed):
                        self.assertEqual(decision(self, policy, action, prefix + kind, context), "implicitDeny")
        key = prefix + "key-pair/example-deployment-123"
        for tag in request:
            missing = dict(request)
            del missing[tag]
            self.assertEqual(decision(self, policy, "ec2:ImportKeyPair", key, missing), "implicitDeny")
            for action in ("ec2:AuthorizeSecurityGroupIngress", "ec2:AuthorizeSecurityGroupEgress"):
                self.assertEqual(decision(self, policy, action, prefix + "security-group-rule/probe", missing), "implicitDeny")
        self.assertEqual(decision(self, policy, "ec2:ImportKeyPair", key.replace("example-deployment", "unrelated"), request), "implicitDeny")
        self.assertEqual(decision(self, policy, "ec2:DeleteSecurityGroup", prefix + "security-group/probe", {}), "explicitDeny")
        # Commands and tunnels only: no interactive shell, and no shell document for commands (sd:2851).
        for action, document in (("ssm:StartSession", "AWS-RunShellScript"),
                                 ("ssm:StartSession", "SSM-SessionManagerRunShell"),
                                 ("ssm:SendCommand", "AWS-StartPortForwardingSession"),
                                 ("ssm:SendCommand", "SSM-SessionManagerRunShell")):
            for owner in ("", ACCOUNT_ID):
                arn = f"arn:aws:ssm:eu-west-1:{owner}:document/{document}"
                with self.subTest(action=action, arn=arn):
                    self.assertEqual(decision(self, policy, action, arn, {}), "implicitDeny")
        self.assertEqual(decision(self, policy, "ssm:StartSession", prefix + "instance/probe",
                                  {**resource, "ssm:SessionDocumentAccessCheck": "false"}), "implicitDeny")
        # No tunnel: IAM cannot pin the forwarded port, so a tunnel reaches
        # SSH and runs commands no output log records (sd:10317). The deny
        # outranks any grant attached beside this policy later.
        for document in ("AWS-StartPortForwardingSession", "AWS-StartPortForwardingSessionToRemoteHost",
                         "AWS-StartSSHSession"):
            for region, owner in (("eu-west-1", ""), ("us-east-1", ""), ("eu-west-1", ACCOUNT_ID)):
                arn = f"arn:aws:ssm:{region}:{owner}:document/{document}"
                with self.subTest(document=arn):
                    self.assertEqual(decision(self, policy, "ssm:StartSession", arn, {}, broad=True),
                                     "explicitDeny")
        # Commands still run: deploy needs only SendCommand.
        self.assertEqual(decision(self, policy, "ssm:SendCommand",
                                  "arn:aws:ssm:eu-west-1::document/AWS-RunShellScript", {}), "allowed")

    def test_instance_role_example_reads_only_its_own_staged_archive(self):
        # The host fetches its archive by key with its own credentials, so
        # no presigned URL sits in SSM command history (sd:10983).
        # The staging read also takes only sessions issued after the metadata
        # guard, and only this instance's: the conditions the MWS deploy
        # checks for before it stages (sd:11166).
        instance = "arn:aws:ec2:eu-west-1:111122223333:instance/i-0123456789abcdef0"
        values = {"STAGING_BUCKET": "example-staging", "DEPLOYMENT": "example-one",
                  "AUDIT_BUCKET": "example-audit", "GUARD_TIME": "2026-01-02T03:04:05Z",
                  "INSTANCE_ARN": instance}
        raw = (HERE.parent / "accounts" / "instance-role-policy.json.example").read_text()
        self.assertEqual(set(re.findall(r"{{([A-Z_]+)}}", raw)), set(values))
        for name, value in values.items():
            raw = raw.replace("{{" + name + "}}", value)
        policy = json.loads(raw)
        decision = LifecycleCase.decision
        own = "arn:aws:s3:::example-staging/world-simulator-deploy/example-one/"
        for action, arn, want in [
            ("s3:GetObject", own + "0123456789abcdef0123456789abcdef.tar.gz", "allowed"),
            ("s3:PutObject", "arn:aws:s3:::example-audit/ssm-output/cmd/i-probe/stdout", "allowed"),
            # Another deployment's archive, a sibling name, the bucket root.
            ("s3:GetObject", "arn:aws:s3:::example-staging/world-simulator-deploy/example-two/a.tar.gz", "implicitDeny"),
            ("s3:GetObject", "arn:aws:s3:::example-staging/world-simulator-deploy/example-one-x/a.tar.gz", "implicitDeny"),
            ("s3:GetObject", "arn:aws:s3:::example-staging/other/a.tar.gz", "implicitDeny"),
            ("s3:GetObject", "arn:aws:s3:::example-audit/ssm-output/cmd/i-probe/stdout", "implicitDeny"),
            # Read only: the deployer stages and deletes; the host never writes there.
            ("s3:PutObject", own + "a.tar.gz", "implicitDeny"),
            ("s3:DeleteObject", own + "a.tar.gz", "implicitDeny"),
            ("s3:GetObjectVersion", own + "a.tar.gz", "implicitDeny"),
            ("s3:ListBucket", "arn:aws:s3:::example-staging", "implicitDeny"),
        ]:
            context = {"aws:TokenIssueTime": "2026-01-02T03:04:06Z", "ec2:SourceInstanceARN": instance}
            with self.subTest(action=action, arn=arn):
                self.assertEqual(decision(self, policy, action, arn, context), want)
        archive = own + "a.tar.gz"
        other = "arn:aws:ec2:eu-west-1:111122223333:instance/i-0fedcba9876543210"
        for issued, source, want in [
            ("2026-01-02T03:04:06Z", instance, "allowed"),
            # A session from the guard's own second or before it: a Caddy
            # from before the guard may hold one.
            ("2026-01-02T03:04:05Z", instance, "implicitDeny"),
            ("2026-01-02T03:04:04Z", instance, "implicitDeny"),
            (None, instance, "implicitDeny"),
            # Another instance sharing the profile, or no instance at all.
            ("2026-01-02T03:04:06Z", other, "implicitDeny"),
            ("2026-01-02T03:04:06Z", None, "implicitDeny"),
        ]:
            context = {key: value for key, value in
                       {"aws:TokenIssueTime": issued, "ec2:SourceInstanceARN": source}.items() if value}
            with self.subTest(issued=issued, source=source):
                self.assertEqual(decision(self, policy, "s3:GetObject", archive, context), want)
        # The shape the MWS deploy accepts: a DateGreaterThan floor, not
        # DateGreaterThanEquals, and a StringEquals naming one instance.
        read = [item for item in policy["Statement"] if item["Sid"] == "ReadOwnStagedDeployArchive"]
        self.assertEqual(read[0]["Condition"], {
            "DateGreaterThan": {"aws:TokenIssueTime": values["GUARD_TIME"]},
            "StringEquals": {"ec2:SourceInstanceARN": instance}})

    def test_agent_ssm_deny_example_overrides_deployment_grants(self):
        # The agent user holds this beside anything else attached; the deployer never does (sd:2851).
        deny = json.loads((HERE.parent / "accounts" / "agent-ssm-deny.json.example").read_text())
        grants = json.loads((HERE.parent / "accounts" / "provisioning-policy.json.example").read_text())
        box = self.ready(EXTRA_POLICIES="agent-ssm-deny")
        self.extra(box, name="agent-ssm-deny", document=deny)
        done = box.run("render", "x", "agent-ssm-deny")
        self.assertEqual(done.returncode, 0, done.stderr)
        policy = {"Statement": grants["Statement"] + deny["Statement"]}
        prefix = "arn:aws:ec2:{{REGION}}:{{ACCOUNT_ID}}:"
        tags = {"aws:ResourceTag/" + key: value for key, value in
                {"Owner": "{{OWNER}}", "Project": "{{PROJECT}}", "Purpose": "{{PURPOSE}}", "claude-managed": "true"}.items()}
        for action in ("ssm:SendCommand", "ssm:StartSession"):
            for arn in (prefix + "instance/i-probe", "arn:aws:ssm:{{REGION}}::document/AWS-RunShellScript",
                        "arn:aws:ssm:{{REGION}}::document/AWS-StartPortForwardingSession"):
                with self.subTest(action=action, arn=arn):
                    self.assertEqual(LifecycleCase.decision(self, policy, action, arn, tags, broad=True), "explicitDeny")

    def test_interactive_shell_grant_never_calls_aws(self):
        instance = f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:instance/*"
        checked = {"BoolIfExists": {"ssm:SessionDocumentAccessCheck": "true"}}
        for statement in (
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:us-east-1::document/SSM-SessionManagerRunShell"},
            {"Action": ["ssm:SendCommand", "ssm:StartSession"], "Resource": f"arn:aws:ssm:us-east-1:{ACCOUNT_ID}:document/SSM-SessionManagerRunShell"},
            {"Action": "ssm:startsession", "Resource": "arn:aws:ssm:*:*:document/SSM-*"},
            {"Action": "ssm:*", "Resource": "*"},
            {"NotAction": "ec2:*", "Resource": "*"},
            {"Action": "ssm:StartSession", "NotResource": "arn:aws:ssm:us-east-1::document/AWS-StartPortForwardingSession"},
            {"Action": "ssm:StartSession", "Resource": instance},
            {"Action": "ssm:StartSession", "Resource": f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:instance/i-0123456789abcdef0"},
            {"Action": "ssm:StartSession", "Resource": f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:instance/i-abc*"},
            {"Action": "ssm:StartSession", "Resource": f"arn:aws:ssm:us-east-1:{ACCOUNT_ID}:managed-instance/*"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:*:*:*"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:us-east-1:*", "Condition": checked},
            {"Action": "ssm:StartSession", "Resource": f"arn:aws:ssm:us-east-1:{ACCOUNT_ID}:*", "Condition": checked},
            {"Action": "ssm:StartSession", "Resource": f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:inst*/i-ab*"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:*:us-east-1:*:*/*"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:us-east-1:%s:document/${aws:PrincipalTag/Doc, 'SSM-SessionManagerRunShell'}" % ACCOUNT_ID},
            {"Action": "ssm:StartSession", "NotResource": "arn:aws:ssm:us-east-1::document/SSM-SessionManagerRunShell", "Condition": checked},
            {"Action": "ssm:StartSession", "NotResource": f"arn:aws:ssm:us-east-1:{ACCOUNT_ID}:document/SSM-SessionManagerRunShell", "Condition": checked},
            {"Action": "ssm:StartSession", "Resource": instance, "Condition": {"BoolIfExists": {"ssm:SessionDocumentAccessCheck": "false"}}},
        ):
            with self.subTest(statement=statement):
                box = self.ready(EXTRA_POLICIES="provision")
                self.extra(box, document={"Version": "2012-10-17", "Statement": [{"Effect": "Allow", **statement}]})
                done = box.run("apply", "x")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("interactive SSM shell", done.stderr)
                self.assertEqual(box.calls(), [])
        for statement in (
            {"Action": "ssm:StartSession", "Resource": instance, "Condition": checked},
            {"Action": "ssm:SendCommand", "Resource": [instance, "arn:aws:ssm:us-east-1::document/AWS-RunShellScript"]},
            {"Action": "*", "Resource": "arn:aws:s3:::example-bucket/*"},
        ):
            with self.subTest(statement=statement):
                box = self.ready(EXTRA_POLICIES="provision")
                self.extra(box, document={"Version": "2012-10-17", "Statement": [{"Effect": "Allow", **statement}]})
                done = box.run("render", "x", "provision")
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_tunnel_grant_never_calls_aws(self):
        # A deployer's copy of the old template keeps ForwardApprovedPorts;
        # apply must refuse it, not keep the tunnel open (sd:10317).
        instance = f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:instance/*"
        checked = {"BoolIfExists": {"ssm:SessionDocumentAccessCheck": "true"}}
        for statement in (
            {"Sid": "ForwardApprovedPorts", "Action": "ssm:StartSession",
             "Resource": "arn:aws:ssm:us-east-1::document/AWS-StartPortForwardingSession"},
            {"Action": "ssm:startsession", "Resource": f"arn:aws:ssm:us-east-1:{ACCOUNT_ID}:document/AWS-StartPortForwardingSession"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:*::document/AWS-StartPortForwardingSessionToRemoteHost"},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:us-east-1::document/AWS-StartSSHSession"},
            {"Action": "ssm:Start*", "Resource": "arn:aws:ssm:us-east-1::document/AWS-StartPort*"},
            {"Action": "ssm:StartSession", "Resource": [instance, "arn:aws:ssm:us-east-1::document/*"], "Condition": checked},
            {"Action": "ssm:StartSession", "Resource": "arn:aws:ssm:us-east-1::document/${aws:PrincipalTag/Doc}"},
        ):
            with self.subTest(statement=statement):
                box = self.ready(EXTRA_POLICIES="provision")
                self.extra(box, document={"Version": "2012-10-17", "Statement": [{"Effect": "Allow", **statement}]})
                done = box.run("apply", "x")
                self.assertNotEqual(done.returncode, 0)
                # A wildcard that also opens the shell fails on that rule first.
                self.assertRegex(done.stderr, "SSM tunnel|interactive SSM shell")
                self.assertEqual(box.calls(), [])
        # A deny of the same documents is what the template carries.
        box = self.ready(EXTRA_POLICIES="provision")
        self.extra(box, document={"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": "ssm:StartSession", "Resource": instance, "Condition": checked},
            {"Effect": "Deny", "Action": "ssm:StartSession",
             "Resource": "arn:aws:ssm:*:*:document/AWS-StartPortForwardingSession*"}]})
        done = box.run("render", "x", "provision")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_all_ownership_checks_precede_every_write(self):
        box = self.ready(EXTRA_POLICIES="provision")
        self.extra(box)
        box.rule("list-policy-tags", "policy/agent-base", stdout="local-aws-setup")
        box.rule("list-policy-tags", "policy/provision", stdout="")
        done = box.run("apply", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("carries no managed-by", done.stderr)
        self.assertFalse([c for c in box.calls() if any(verb in c["rest"] for verb in ("create-policy", "create-policy-version", "delete-policy-version", "attach-user-policy"))])

    def test_invalid_configuration_never_calls_aws(self):
        for names, raw in (("missing", None), ("provision provision", "{}"), ("agent-base", "{}"), ("../escape", "{}"), ("provision", "not json"), ("provision", '{"Version":"2012-10-17","Statement":[]}'), ("provision", "x" * 6145)):
            with self.subTest(names=names, raw=raw and raw[:30]):
                box = self.ready(EXTRA_POLICIES=names)
                self.extra(box)
                if raw is not None:
                    (box.accounts / "x.policies" / "provision.json").write_text(raw)
                done = box.run("apply", "x")
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(box.calls(), [])

    def test_names_python_splits_but_the_shell_does_not_never_call_aws(self):
        # Python's split() also splits on \v, \f and \r; the shell does not, so
        # the validator and the loops would read different names.
        for separator in ("\v", "\f", "\r"):
            with self.subTest(separator=repr(separator)):
                box = self.ready(EXTRA_POLICIES="provision%sother" % separator)
                self.extra(box)
                self.extra(box, name="other")
                done = box.run("apply", "x")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("EXTRA_POLICIES may hold only", done.stderr)
                self.assertEqual(box.calls(), [])

    def test_a_quote_or_backslash_in_a_name_never_calls_aws(self):
        # The names reach unquoted loops and a JMESPath literal (sd:2848).
        # Each value sits in single quotes in the account file: '\'' is one quote.
        for name in ("it'\\''s", "a\\b"):
            with self.subTest(name=name):
                box = self.ready(EXTRA_POLICIES="provision " + name)
                self.extra(box)
                done = box.run("apply", "x")
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("EXTRA_POLICIES may hold only IAM policy names", done.stderr)
                self.assertEqual(box.calls(), [])

    def test_a_simulator_call_too_long_for_argv_fails_instead_of_passing(self):
        # Whitespace does not count toward IAM's limit, so a valid document can
        # outgrow ARG_MAX. The exec then fails as a whole; no subset reaches AWS.
        box = self.ready(EXTRA_POLICIES="provision")
        document = json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "ssm:DescribeInstanceInformation", "Resource": "*"}]})
        self.extra(box)
        (box.accounts / "x.policies" / "provision.json").write_text(document[:-1] + " " * (4 << 20) + "}")
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.rule("simulate-custom-policy", stdout="allowed")
        done = box.run("simulate", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Argument list too long", done.stderr)
        self.assertNotIn("PASS", done.stdout)
        calls = [c["rest"][:2] for c in box.calls()]
        # The document passed validation: the session check ran after it.
        self.assertEqual(calls, [["sts", "get-caller-identity"]])

    def test_unconfigured_attachment_rejected_even_with_configured_extra(self):
        box = self.ready(EXTRA_POLICIES="provision")
        self.extra(box)
        box.rule("list-attached-user-policies", stdout="AdministratorAccess")
        done = box.run("apply", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("AdministratorAccess", done.stderr)
        self.assertFalse([c for c in box.calls() if "get-policy" in c["rest"]])

    def test_invalid_second_document_fails_before_any_aws_call(self):
        box = self.ready(EXTRA_POLICIES="provision broken")
        self.extra(box)
        self.extra(box, name="broken", document={"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": "*", "Action": "ssm:*", "Resource": "*"}]})
        done = box.run("apply", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Principal is forbidden", done.stderr)
        self.assertEqual(box.calls(), [])

    def test_custom_simulator_receives_all_documents(self):
        box = self.ready(EXTRA_POLICIES="provision")
        document = self.extra(box)
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.rule("simulate-custom-policy", stdout="allowed")
        box.run("simulate", "x")
        calls = [c for c in box.calls() if "simulate-custom-policy" in c["rest"]]
        self.assertTrue(calls)
        for call in calls:
            args = call["rest"]
            documents = args[args.index("--policy-input-list") + 1:args.index("--action-names")]
            self.assertEqual(len(documents), 2)
            self.assertIn(document, [json.loads(item) for item in documents])
        actions = [c["rest"][c["rest"].index("--action-names") + 1] for c in calls]
        self.assertIn("ec2:CreateSnapshot", actions)
        self.assertIn("ec2:DisassociateAddress", actions)


class RoleAndRuleCase(unittest.TestCase):
    decision = LifecycleCase.decision
    sandbox = CommandCase.sandbox
    ready = CommandCase.ready
    role = f"arn:aws:iam::{ACCOUNT_ID}:role/application/ssm-instance"

    def test_pass_role_is_opt_in_and_exact(self):
        policy = render("sandbox", pass_roles=self.role)
        context = {"iam:PassedToService": "ec2.amazonaws.com"}
        self.assertEqual(self.decision(policy, "iam:PassRole", self.role, context), "allowed")
        for resource in (self.role + "-other", self.role.replace(ACCOUNT_ID, "999988887777")):
            self.assertEqual(self.decision(policy, "iam:PassRole", resource, context, broad=True), "explicitDeny")
        for context in ({}, {"iam:PassedToService": "lambda.amazonaws.com"}):
            self.assertEqual(self.decision(policy, "iam:PassRole", self.role, context, broad=True), "explicitDeny")
        self.assertEqual(self.decision(render("sandbox"), "iam:PassRole", self.role,
                                      {"iam:PassedToService": "ec2.amazonaws.com"}, broad=True), "explicitDeny")

    def test_iam_administration_and_assumption_stay_explicitly_denied(self):
        policy = render("sandbox", pass_roles=self.role)
        for action in ("iam:CreateAccessKey", "iam:CreateRole", "iam:AttachRolePolicy", "iam:PutRolePolicy",
                       "iam:UpdateAssumeRolePolicy", "iam:PassRole", "iam:CreatePolicyVersion", "sts:AssumeRole"):
            self.assertEqual(self.decision(policy, action, self.role, {}, broad=True), "explicitDeny", action)
            if action != "iam:PassRole":
                for resource in (self.role, "*"):
                    self.assertEqual(self.decision(policy, action, resource,
                                                  {"iam:PassedToService": "ec2.amazonaws.com"}, broad=True), "explicitDeny", action)

    def test_deployer_reads_the_approved_role_grants(self):
        # world-simulator's deploy reads the instance role's grants before it
        # stages by key; without these reads it fell back to a presigned URL
        # that sits in SSM command history (sd:13211).
        policy = render("sandbox", pass_roles=self.role)
        profile = f"arn:aws:iam::{ACCOUNT_ID}:instance-profile/application/ssm-instance"
        own = f"arn:aws:iam::{ACCOUNT_ID}:policy/example-staging"
        managed = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
        for action, resource in (("iam:GetInstanceProfile", profile),
                                 ("iam:ListRolePolicies", self.role),
                                 ("iam:GetRolePolicy", self.role),
                                 ("iam:ListAttachedRolePolicies", self.role),
                                 ("iam:GetPolicy", own), ("iam:GetPolicyVersion", own),
                                 ("iam:GetPolicy", managed), ("iam:GetPolicyVersion", managed)):
            self.assertEqual(self.decision(policy, action, resource, {}), "allowed", action)
            for level in ("readonly", "operator", "sandbox"):
                self.assertEqual(self.decision(render(level), action, resource, {}, broad=True),
                                 "explicitDeny", (level, action))
        for action, resource in (("iam:AddRoleToInstanceProfile", profile),
                                 ("iam:RemoveRoleFromInstanceProfile", profile),
                                 ("iam:CreateInstanceProfile", profile),
                                 ("iam:CreatePolicyVersion", own),
                                 ("iam:SetDefaultPolicyVersion", own),
                                 ("iam:DeletePolicy", own),
                                 ("iam:PutRolePolicy", self.role),
                                 ("iam:GetRolePolicy", self.role + "-other"),
                                 ("iam:GetUser", f"arn:aws:iam::{ACCOUNT_ID}:user/agent")):
            self.assertEqual(self.decision(policy, action, resource, {}, broad=True), "explicitDeny",
                             (action, resource))

    def test_invalid_role_config_fails_before_aws_calls(self):
        for level, roles in (("readonly", self.role), ("operator", self.role),
                             ("sandbox", self.role + "*"), ("sandbox", self.role + "?"),
                             ("sandbox", self.role.replace(ACCOUNT_ID, "999988887777")),
                             ("sandbox", self.role + " " + self.role)):
            with self.subTest(level=level, roles=roles):
                box = self.ready(level=level, PASS_ROLE_ARNS=roles)
                done = box.run("apply", "x")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("PASS_ROLE_ARNS", done.stderr)
                self.assertEqual(box.calls(), [])

    def test_security_rule_managed_tags_only_at_creation(self):
        resource = f"arn:aws:ec2:us-east-1:{ACCOUNT_ID}:security-group-rule/sgr-probe"
        policy = render("sandbox")
        for operation in ("AuthorizeSecurityGroupIngress", "AuthorizeSecurityGroupEgress"):
            context = {"ec2:CreateAction": operation, "aws:RequestTag/claude-managed": "true", "aws:TagKeys": ["claude-managed"]}
            self.assertEqual(self.decision(policy, "ec2:CreateTags", resource, context), "allowed")
            for value in (None, "false"):
                probe = dict(context)
                if value is None:
                    del probe["aws:RequestTag/claude-managed"]
                else:
                    probe["aws:RequestTag/claude-managed"] = value
                self.assertNotEqual(self.decision(policy, "ec2:CreateTags", resource, probe), "allowed")
            for wrong in (resource.replace("us-east-1", "eu-west-1"), resource.replace(ACCOUNT_ID, "999988887777")):
                self.assertNotEqual(self.decision(policy, "ec2:CreateTags", wrong, context), "allowed")
            for level in ("readonly", "operator"):
                self.assertEqual(self.decision(render(level), "ec2:CreateTags", resource, context, broad=True), "explicitDeny")
        self.assertEqual(self.decision(policy, "ec2:CreateTags", resource,
                                      {"aws:TagKeys": ["claude-managed"]}, broad=True), "explicitDeny")

    def test_simulator_checks_approved_role_and_denial_boundaries(self):
        box = self.ready(level="sandbox", PASS_ROLE_ARNS=self.role)
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.rule("simulate-custom-policy", stdout="allowed")
        box.run("simulate", "x")
        calls = [c for c in box.calls() if "simulate-custom-policy" in c["rest"]]
        approved = [c for c in calls if "iam:PassRole" in c["rest"] and self.role in c["rest"]]
        self.assertEqual(len(approved), 3)
        self.assertTrue(any("ContextKeyValues=ec2.amazonaws.com" in " ".join(c["rest"]) for c in approved))
        self.assertTrue(any("ContextKeyValues=lambda.amazonaws.com" in " ".join(c["rest"]) for c in approved))
        self.assertTrue(any("arn:aws:iam::000000000000:role/unapproved" in c["rest"] for c in calls))
        self.assertLessEqual(len(json.dumps(render("sandbox", pass_roles=self.role), separators=(",", ":"))), 6144)


    def test_every_simulated_action_has_one_service_prefix(self):
        # expect() assigns the global `action`, and the teardown loop used the
        # same name: its second and third probe asked for ec2:ec2:<Action>,
        # which the simulator answers implicitDeny (16 false FAILs, sd:2851).
        box = self.ready(level="sandbox", PASS_ROLE_ARNS=self.role)
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.rule("simulate-custom-policy", stdout="allowed")
        box.run("simulate", "x")
        names = [c["rest"][c["rest"].index("--action-names") + 1] for c in box.calls()
                 if "--action-names" in c["rest"]]
        self.assertTrue(names)
        malformed = sorted({n for n in names if not re.fullmatch(r"[a-z0-9-]+:[A-Za-z0-9*]+", n)})
        self.assertEqual(malformed, [])
        teardown = [n for n in names if n == "ec2:DeleteKeyPair"]
        self.assertEqual(len(teardown), 3)

    def test_check_proves_every_disk_route_denied_below_sandbox(self):
        # The live check, not only the render, has to show the routes closed:
        # it is what the owner reads before lifting the evaluation rule.
        box = self.ready(level="operator")
        box.profile("default", aws_access_key_id="AKIAADMIN")
        box.rule("simulate-custom-policy", stdout="explicitDeny")
        done = box.run("simulate", "x")
        for action in DISK_ROUTES:
            self.assertIn("PASS explicitDeny " + action + " ", done.stdout)


class StableSecretsShCase(unittest.TestCase):
    """credential_process names a secrets.sh that outlives the run: never
    one inside a linked worktree (review of sd:13913)."""

    def setUp(self):
        sys.path.insert(0, str(HERE.parent))
        self.addCleanup(sys.path.remove, str(HERE.parent))
        import aws_setup_vault
        self.vault = aws_setup_vault
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.main = pathlib.Path(tmp.name).resolve() / "main"
        self.tree = pathlib.Path(tmp.name).resolve() / "wt"
        gitdir = self.main / ".git" / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n")
        (self.main / "local-secrets").mkdir()
        (self.main / "local-secrets" / "secrets.sh").write_text("")
        (self.tree / "local-secrets").mkdir(parents=True)
        (self.tree / ".git").write_text("gitdir: %s\n" % gitdir)

    def test_a_linked_worktree_names_the_main_checkout(self):
        command = self.vault.process_command("n", self.tree)
        self.assertEqual(command, "%s get n" % shlex.quote(str(self.main / "local-secrets/secrets.sh")))

    def test_the_main_checkout_names_its_own(self):
        self.assertEqual(self.vault.secrets_sh(self.main), self.main / "local-secrets/secrets.sh")

    def test_a_worktree_whose_main_checkout_has_none_is_refused(self):
        (self.main / "local-secrets" / "secrets.sh").unlink()
        with self.assertRaises(self.vault.Failed):
            self.vault.process_command("n", self.tree)


class StripStaticCase(unittest.TestCase):
    """strip_static reads sections as botocore's RawConfigParser does and
    takes out only the rotated profile's static key (review of sd:13913)."""

    FILES = (
        "[agent-x]\naws_access_key_id = AKIAOLDKEY\naws_secret_access_key = s\n"
        "[backup] # backup login\naws_access_key_id = AKIABACKUP\naws_secret_access_key = b\n",
        "[agent-x]\naws_access_key_id = AKIAOLDKEY\n"
        "[backup] ; note\naws_access_key_id = AKIABACKUP\n",
        "[agent-x]\naws_access_key_id = AKIAOLDKEY\n"
        "[backup]]\naws_access_key_id = AKIABACKUP\n",
        "[agent-x]\naws_access_key_id = AKIAOLDKEY\n  continued\n"
        "# [agent-x]\n[backup]\naws_access_key_id = AKIABACKUP\n",
        "[backup]\naws_access_key_id = AKIABACKUP\n"
        "[agent-x] # the agent\naws_access_key_id: AKIAOLDKEY\nregion = eu-west-1\n",
    )

    def setUp(self):
        sys.path.insert(0, str(HERE.parent))
        self.addCleanup(sys.path.remove, str(HERE.parent))
        import aws_setup_vault
        self.vault = aws_setup_vault
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def parse(text):
        parser = configparser.RawConfigParser()
        parser.read_string(text)
        return {name: dict(parser[name]) for name in parser.sections()}

    def test_only_the_agent_profile_loses_its_static_key(self):
        path = pathlib.Path(self.tmp.name) / "credentials"
        for text in self.FILES:
            with self.subTest(text=text):
                path.write_text(text)
                before = self.parse(text)
                with unittest.mock.patch.dict(os.environ, {"AWS_SHARED_CREDENTIALS_FILE": str(path)}):
                    self.vault.strip_static("agent-x")
                after = self.parse(path.read_text())
                want = {name: dict(options) for name, options in before.items()}
                want["agent-x"] = {k: v for k, v in want["agent-x"].items()
                                   if k not in self.vault.STATIC}
                self.assertEqual(after, want)


if __name__ == "__main__":
    unittest.main()
