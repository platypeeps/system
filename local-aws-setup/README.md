# local-aws-setup

Scoped AWS access for coding agents (Claude Code) across several accounts.
Each account gets an agent IAM user (`agent`) with a rendered base policy.
Its name defaults to `agent-base`; the account may override it with `POLICY_NAME`.
Private `EXTRA_POLICIES` documents reproduce additional provisioning and service permissions during initial setup.
Dangerous actions are explicitly denied at every level, so they stay denied even if a
broader policy is attached later.

## Two layers

| Layer | What it does | Is it a security boundary? |
|---|---|---|
| IAM policy (`aws-setup.sh`) | Decides what the credentials can do at all | **Yes** |
| Claude Code permissions (`~/.claude/settings.json`) | Decides which `aws` commands run without prompting | No — pattern rules are easy to sidestep; convenience and guardrails only |

## Accounts

Each account is a file outside the checkout,
`<config>/aws-setup/accounts/<name>.env`; `<name>` is what every command
takes. `<config>` is `$SYSTEM_TOOLS_CONFIG` (default `~/.config/system`);
`AWS_SETUP_ACCOUNTS_DIR` names another folder. Start from
`accounts/example.env.example`. Shared settings go in `<config>/aws-setup/.env`
(start from `.env.example`).

```sh
./aws-setup.sh accounts     # list what is configured
```

| Variable | Meaning |
|---|---|
| `ACCOUNT_ID` | 12-digit account id |
| `LEVEL` | `readonly`, `operator` or `sandbox` |
| `ADMIN_PROFILE` | your admin login for that account; `apply` refuses if it is a different account. Needed by `apply`, `keys`, `rotate` and `check`; a file that only names an account may leave it out |
| `AGENT_USER` | agent IAM user (default `agent`) |
| `AGENT_PROFILE` | CLI profile reading the agent key from 1Password (default `agent-<name>`) |
| `AGENT_REGION` | region for that profile (default `us-east-1`) |
| `S3_BUCKETS` | space-separated bucket names |
| `POLICY_NAME` | managed policy name in this account; overrides the shared `POLICY_NAME` in `<config>/aws-setup/.env` (default `agent-base`) |
| `EXTRA_POLICIES` | space-separated supplemental managed policy names; default empty |
| `PASS_ROLE_ARNS` | exact same-account instance role ARNs; sandbox only, passed to EC2 only; default empty |
| `AUDIT_BUCKET` | bucket for the CloudTrail trail and SSM command output; every level denies cleaning it; default empty |

A typical setup: `dev` (operator, profile `agent-dev`) and `sandbox`
(sandbox, profile `agent-sandbox`). The account files are the source of
truth; `./aws-setup.sh accounts` lists them.

## Levels

| | readonly | operator | sandbox |
|---|---|---|---|
| Describe/list EC2, list buckets, CloudWatch metrics | yes | yes | yes |
| Start/stop/reboot instances tagged `claude-managed=true`, and read their console output | — | yes | yes |
| Launch instances | denied | denied | only tagged `claude-managed=true` at launch |
| Terminate instances | denied | denied | tagged only |
| Disassociate/release Elastic IPs; delete security groups, key pairs, volumes, network interfaces, snapshots | denied | denied | tagged only, configured account/region |
| Listed buckets | get | get, put | get, put, delete |
| Start, stop, reboot, terminate, or read console output without `claude-managed=true` | denied | denied | denied |
| Change the `claude-managed` tag on existing resources | denied | denied | denied |
| IAM administration, role assumption, Organizations, account settings, CloudTrail tampering including its event selectors, changing an instance attribute, bucket deletion/policy/ACL/public access block, KMS key deletion | denied | denied | denied |
| Create, copy or share snapshots and images; create, attach or detach volumes; EBS direct reads; console screenshots; EC2 Instance Connect; spot and fleet launches; launch from an image or snapshot that `amazon` or Canonical (`099720109477`) does not own | denied | denied | denied |

Console output is part of managing an instance: an agent that may stop and
start one needs to read why it did not come up. It returns whatever the guest
printed at boot, so treat a boot log as readable by the agent.

The restricted rows use explicit `Deny` statements, not gaps in an `Allow`.
The difference only shows when a second policy is attached: a conditional
`Allow` says nothing about what another policy grants, and an explicit `Deny`
beats every `Allow` anywhere. That is why the untagged-instance denies render
at `readonly` too, where nothing is allowed for them to contradict.

The base policy implicitly denies unlisted actions. Supplemental policies can add grants. Print the base document with
`./aws-setup.sh render <name>`. Suggested mapping: `sandbox` for sandbox
accounts, `operator` for dev, `readonly` for staging, prod and anything
shared.

## Supplemental policies and teardown

List every additional attached policy in `EXTRA_POLICIES` before initial setup.
Store each identity policy document at `<accounts>/<name>.policies/<policy-name>.json`.
Agent and deployer are separate IAM users, each with its own account file for the same account.

### Agent and deployer

The template `accounts/provisioning-policy.json.example` runs commands as root on deployment instances (`AWS-RunShellScript`).
Never attach it to a user whose key an agent, an MCP server or an evaluated session holds.
A shell on a simulator deployment reads its ground truth, and in-instance checks cannot see the call (sd:2851).
Give the template to an operator-only deployer user instead:

```sh
# sandbox-deployer.env: the same ACCOUNT_ID and ADMIN_PROFILE as sandbox.env
LEVEL=sandbox
AGENT_USER=deployer
AGENT_PROFILE=deployer-sandbox
POLICY_NAME=deployer-base   # its own name: a shared one overwrites the agent's base policy
EXTRA_POLICIES="deployment-provisioning"
PASS_ROLE_ARNS="arn:aws:iam::123456789012:role/example-instance"
```

Copy the template to `sandbox-deployer.policies/deployment-provisioning.json`.
Create the `deployer` user as in step 2 of "Adding an account", then run `apply` and `keys` for `sandbox-deployer`.
Set the deployment wrapper's `AWS_PROFILE` to `deployer-sandbox`; keep that profile out of agent and MCP settings.

The agent's `sandbox.env` sets `LEVEL=operator` and `EXTRA_POLICIES="agent-ssm-deny"`.
Copy `accounts/agent-ssm-deny.json.example` to `sandbox.policies/agent-ssm-deny.json`.
It denies every SSM command and session to the agent, whatever else is attached later.
The agent runs at `operator`: below `sandbox` it cannot launch at all.
Every level denies each other route to a deployment's disk (sd:2870): snapshots, images, volume copies or moves,
EBS block reads, snapshot or image sharing, console screenshots and Instance Connect. `check` probes each one.
The deployer launches from a public Canonical image and needs none of them.
A launch source must be owned by `amazon` or Canonical, so an untagged private backup is denied too.

The template allows `AWS-RunShellScript` for commands.
Its instance statement sets `ssm:SessionDocumentAccessCheck`, so a session without a document cannot fall back to a shell.
`validate-policies.py` refuses a supplemental policy that grants the interactive `SSM-SessionManagerRunShell` document.
It catches a grant by name, by wildcard, and as the default document of an unchecked instance session.

#### Tunnels

The template denies tunnels (sd:10317).
IAM cannot pin the port a tunnel forwards, so a tunnel reaches SSH and runs commands no output log records.
Its deny covers `AWS-StartPortForwardingSession*` and `AWS-StartSSHSession` in every region, and outranks a grant attached later.
The agent's `agent-ssm-deny` already denies every session.
`validate-policies.py` refuses a supplemental policy that allows `ssm:StartSession` on a tunnel document, by name or by wildcard.
So `render`, `simulate` and `apply` refuse a copy of the old template, whose `ForwardApprovedPorts` statement allowed one, before any AWS call.
The simulator's `deploy` stages its archive through S3 and needs no tunnel; its `ssh` and `tunnel` commands fail at `StartSession`.

An existing deployer moves in this order:

1. Attach the new template to a disposable deployer, deploy once, and record that receipt.
2. Replace the deployer's copy with the new template: delete `ForwardApprovedPorts` and add `DenyTunnelSessions`.
3. Run `apply`, then `check`, for the live deployer.

Replace every `{{...}}` placeholder in the template before rendering or applying it:

| Placeholder | Private deployment input |
|---|---|
| `ACCOUNT_ID`, `REGION`, `AGENT_USER` | Values from the deployer's account configuration |
| `VPC_ID` | Existing VPC where the deployment creates security groups |
| `OWNER`, `PROJECT`, `PURPOSE`, `MANAGED_BY` | Exact resource-tag values sent by the deployment |
| `DEPLOYMENT_KEY_PREFIX` | Key-name prefix used by the deployment, without the trailing hyphen |
| `LEGACY_KEY_PREFIX` | Existing approved key-name prefix; remove its two statements when no legacy grant is needed |

The template covers security groups, key import, Elastic IPs, SSM commands, and the tunnel deny.
It also grants `pricing:GetProducts`, a read with no spend, so the deployment can show its hourly cost.
The base policy supplies instance launch, rule tagging, teardown, and the optional exact-role grant.
Set `LEVEL=sandbox`, configure `EXTRA_POLICIES`, and audit the instance role before setting `PASS_ROLE_ARNS`.
Create the VPC, role, and instance profile with an administrator first; this tool grants no IAM provisioning permission.
Review SSM document permissions and ownership tags for the intended deployment before applying the template.
The fresh template requires `claude-managed=true` when creating security groups, key pairs, and Elastic IPs, alongside its ownership tags.
It also requires that tag for security-group rule changes, SSM instance access, and Elastic IP association.

Copy the existing default-version document exactly when adopting current permissions.
Keep account IDs, resource ARNs, and SSM scopes in private account configuration.
Do not broaden those grants when moving them into configuration.
Literal adoption preserves legacy grants; it does not apply the fresh template's stricter managed-tag conditions.
An adopted document that grants the interactive shell fails validation; remove that grant first.
Audit adopted SSM and address-association grants separately. The base policy denies untagged access only for its listed lifecycle actions.

```sh
./aws-setup.sh render sandbox-deployer deployment-provisioning
./aws-setup.sh simulate sandbox-deployer
DRY_RUN=1 ./aws-setup.sh apply sandbox-deployer
./aws-setup.sh apply sandbox-deployer
./aws-setup.sh check sandbox-deployer
```

`render <account>` prints the base policy; the optional policy name selects a configured supplemental document.
`simulate` evaluates all configured documents together; `check` evaluates the attached principal policies.
These checks test the base permission boundaries, including teardown. Add service-specific expectations when supplemental behavior changes.

Every supplemental document must contain valid identity-policy JSON within IAM's 6,144 non-whitespace character limit.
Policy names must be valid IAM names, unique, and different from `POLICY_NAME`.
Missing or invalid documents fail before AWS calls.
`apply` checks ownership of every existing configured policy before its first IAM write.
It refuses unconfigured attachments, group membership, and inline policies. It never adopts or detaches them automatically.

Before adopting an existing policy, inspect its default document and every attached user, group, and role.
Changing its default version affects all consumers, including automation.
Then deliberately add `managed-by=local-aws-setup` with the admin profile, as shown below for the base policy.
The same ownership requirement applies to supplemental policies.

Sandbox teardown permits cleanup only in the configured region; account-bearing resources use the configured account.
AWS snapshot ARNs omit the account field, so the managed tag alone constrains deleting a snapshot.
Elastic IP disassociation checks both the Elastic IP and its network interface; tag both during provisioning.
Apply the managed tag during resource creation. Existing resources require deliberate tagging by an administrator.
The creation exception covers `RunInstances`, `CreateSecurityGroup`, `ImportKeyPair`, `AllocateAddress`, `AuthorizeSecurityGroupIngress`, and `AuthorizeSecurityGroupEgress`.
It grants no standalone permission to retag existing resources.

Terminate the instance, then clean up managed resources.
No level may snapshot a managed disk first: a snapshot is a copy of the deployment the agent could read.
`ec2:ModifyInstanceAttribute` stays explicitly denied. Teardown does not require changing disk deletion settings.
IAM self-management stays denied; an admin applies policy updates before the agent performs teardown.

### Deployment audit trail

A shell on a deployment leaves its record only outside the instance.
Set the same `AUDIT_BUCKET` in every account file of that AWS account, then run `apply` for each.
Every rendered policy then denies writing, deleting versions, expiring or unversioning that bucket.
Use a bucket for nothing else: `audit` rewrites its whole bucket policy.

```sh
DRY_RUN=1 ./aws-setup.sh audit sandbox-deployer
./aws-setup.sh audit sandbox-deployer
```

`audit` creates the bucket if missing, versions it and blocks public access.
It keeps a multi-region trail, `AUDIT_TRAIL` (default `deployment-audit`), with log file validation.
An existing trail of that name must match the one `audit` creates, or `audit` refuses before any write.
It checks the bucket, no key prefix, the home region and account, multi-region, log file validation, and management write events.
It refuses advanced event selectors rather than read them. A rerun finishes a run cut short.
An existing bucket gets its public access block, versioning and policy set again on every run.
It must have no enabled lifecycle rule that expires objects or old versions, or `audit` refuses before any write.
No other trail in any enabled region may write to the bucket: the policy `audit` sets would cut it off, so `audit` refuses before any write.
Its bucket policy must be absent or the one `audit` writes: a trail in another account writes only through that policy, so `audit` refuses any other.
After `start-logging`, `audit` reads the trail status and fails unless it is logging with no log or digest delivery error.
The trail records management events, so `SendCommand`, `StartSession` and `TerminateSession` land there.
One management-event trail per account is free; the bucket costs its storage.

CloudTrail hides `SendCommand` parameters. Command output is not saved yet: the deployment
wrapper starts saving it only when its own item, sd:10253, lands. From then on it passes
`--output-s3-bucket-name <AUDIT_BUCKET> --output-s3-key-prefix ssm-output`.
The instance role, not the deployer, writes that output: grant it `s3:PutObject` on `arn:aws:s3:::<AUDIT_BUCKET>/ssm-output/*`.

### Instance role grants

This tool creates and changes no role; an administrator attaches these grants.
Start from `accounts/instance-role-policy.json.example` and replace each `{{...}}` placeholder:

| Placeholder | Value |
|---|---|
| `AUDIT_BUCKET` | The account file's `AUDIT_BUCKET` |
| `STAGING_BUCKET` | The deployment's `DEPLOY_STAGING_S3_BUCKET` |
| `DEPLOYMENT` | The deployment's name, the folder under `world-simulator-deploy/` |
| `GUARD_TIME` | The guard time the deployment's `deploy` prints with its policy |
| `INSTANCE_ARN` | The ARN of the host that fetches the archive |

The host fetches its staged archive by key with its own role credentials.
So no presigned URL, which anyone holding it may use, sits in SSM command history.
The grant is `s3:GetObject` on that one deployment's folder: no write, delete, list or old version.
It takes only a role session issued after `GUARD_TIME` (`DateGreaterThan` on `aws:TokenIssueTime`), and only from `INSTANCE_ARN` (`ec2:SourceInstanceARN`).
A web server from before the host's metadata guard may hold an older session; the time condition refuses it.
The deploy stages nothing until the role's grant carries both conditions.
So run `deploy` first: it applies the guard and prints the time; then attach the grant and deploy again.
Remove any staging grant without these conditions first: it takes the older sessions too.
Two hosts that share one role each get their own statement, with their own time and ARN.
Give each deployment its own role, so one host cannot read another's archive while it is staged.
A shared role would need `*` for `DEPLOYMENT`, and every host could then read every staged archive.
A bucket encrypted with a customer-managed KMS key also needs `kms:Decrypt` on that key.

Review the calls with the deployer's account file:

```sh
./aws-setup.sh events sandbox-deployer        # last 24 hours
./aws-setup.sh events sandbox-deployer 168    # last week; at most 2160
```

It reads CloudTrail's 90-day event history in every region the account has enabled, as the admin profile.
It reads every event from `ssm.amazonaws.com`, one lookup per region, and skips reads.
It also skips, and counts in its last line, the heartbeat (`UpdateInstanceInformation`) an EC2 instance sends about itself with credentials EC2 delivered to it; CloudTrail marks those, and a session name alone does not count.
Each managed instance sends one about every 5 minutes, so a long window takes longer: event history answers 50 events a page, about 2 pages a second.
The agent's other writes (`PutInventory`, `PutComplianceItems`, `UpdateInstanceAssociationStatus`) are `UNREVIEWED` like any write: a person holding the instance's credentials makes the same calls. So is a heartbeat from a managed node outside EC2, and a refused heartbeat, with its error code.
It prints one row per call, with its region, in local time.
`UNEXPECTED` marks a call by anyone but `AGENT_USER`.
`UNLOGGED` marks a command whose output skips `ssm-output/` in `AUDIT_BUCKET`, the one prefix the instance role may write.
It also marks one with no object under `ssm-output/<command id>/<instance id>/` for each instance it names; a folder marker (a key ending in `/`) or a key outside that prefix does not count.
A command sent to tag targets, or to both ids and targets, is always `UNLOGGED`: the event does not name whose output to look for.
A command still running, or one that printed nothing, shows as `UNLOGGED` too; review it by hand.
CloudTrail delivers an event up to 15 minutes late, so a clean review does not cover the last 15 minutes.
It also reads the other calls that run a document on an instance, or change what an existing association, automation or window task runs or reaches:

- associations: `CreateAssociation`, `CreateAssociationBatch`, `UpdateAssociation`, `StartAssociationsOnce`
- automations: `StartAutomationExecution`, `SendAutomationSignal`, `StartChangeRequestExecution`
- maintenance windows: `UpdateMaintenanceWindow` (its schedule and enabled switch), `RegisterTargetWithMaintenanceWindow`, `UpdateMaintenanceWindowTarget`, `RegisterTaskWithMaintenanceWindow`, `UpdateMaintenanceWindowTask`
- documents: `UpdateDocument`, `UpdateDocumentDefaultVersion`

Each is `UNLOGGED`, by anyone, a refused call too: the deployer may not use them, and no saved output shows what they ran.
A row prints identifiers only (an instance, a target tag, an association, a window, a document name), never a document's parameters.
`UNREVIEWED` marks any other SSM write, by any name, such as `PutParameter` or `DeleteAssociation`: no rule reviews it, so review it by hand.
It does not show a run that a schedule fires: an association or window set up before the reviewed hours runs with no call of its own.
It does not show a change outside SSM that widens a target, such as tagging an instance into a tag target.
Each of the three flags exits 1. `TUNNEL` marks a port-forwarding session: CloudTrail shows who and when, no log shows what ran inside.

### Deploying with an existing instance role

Enable `PASS_ROLE_ARNS` only after auditing the instance role's current permissions, EC2 trust, and existing consumers.
Use exact role ARNs from the configured account. Wildcards, duplicate roles, and lower access levels are rejected.
This permits `iam:PassRole` only for those roles and only to `ec2.amazonaws.com`.
Other roles, other services, IAM administration, and role assumption remain explicitly denied.
It also grants IAM reads (`iam:Get*`, `iam:List*`) on those roles, instance profiles and managed policies, and no other IAM resource.
A deploy reads the profile, the role's policies and their default versions to check the role's staging grant (sd:13211).
Without those reads it fetches the archive through a presigned URL.
The agent can run code with the passed role's permissions. Do not pass a role with broader privileges than intended.
An existing `AmazonSSMManagedInstanceCore` attachment includes parameter reads across resources; review that scope before permitting role passage.
No role is created or changed by this setting. Leave it empty to preserve the complete IAM deny.
AWS describes these controls in its [PassRole guide](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_passrole.html).

Sandbox permits managed tags during security-group rule creation in the configured account and region.
The supplemental policy must allow rule creation on both its intended security groups and new rule ARNs.
Tagged rule creation checks ownership request tags on the new rule; the example includes both resource permissions.
Key import policies must match the deployment's configured key-name prefix and ownership request tags.
Test the actual creation request with `DryRun=true`; an allowed EC2 request returns `DryRunOperation` without creating resources.

## Adding an account

Prerequisites: `aws` CLI v2, Python 3, and an admin login for the account.

1. **Log in as admin** under a profile named for the account. `aws login`
   uses your console session, so make sure the browser is signed in to the
   right account. The profile it writes carries no region, and the CLI refuses
   a call without one, so every admin command here passes `--region`:

   ```sh
   aws login --profile admin-sandbox --region us-east-1
   aws sts get-caller-identity --profile admin-sandbox --region us-east-1   # check Account
   ```

2. **Create the agent user** — no console access, no groups, no inline
   policies:

   ```sh
   aws iam create-user --profile admin-sandbox --region us-east-1 --user-name agent \
     --tags Key=purpose,Value=coding-agent
   ```

3. **Write the account file**:

   ```sh
   mkdir -p ~/.config/system/aws-setup/accounts
   cp accounts/example.env.example ~/.config/system/aws-setup/accounts/sandbox.env   # then edit
   ```

4. **Preview and simulate** before touching IAM:

   ```sh
   ./aws-setup.sh render sandbox
   ./aws-setup.sh simulate sandbox           # policy simulator, read-only
   DRY_RUN=1 ./aws-setup.sh apply sandbox    # the IAM calls apply would make
   ```

5. **Apply** — creates or versions `agent-base` and every configured supplemental policy, then attaches each to the user:

   ```sh
   ./aws-setup.sh apply sandbox
   ```

   A policy this tool creates is tagged `managed-by=local-aws-setup`, and
   `apply` refuses to version a policy at that ARN that carries no such tag:
   `agent-base` is a name, not an identity, and replacing the default version
   of somebody else's policy changes every principal holding it. An account
   whose `agent-base` predates the tag is adopted once, deliberately, or
   given another name with `POLICY_NAME` in its account file:

   ```sh
   aws iam tag-policy --profile admin-sandbox --region us-east-1 \
     --policy-arn arn:aws:iam::<account>:policy/agent-base \
     --tags Key=managed-by,Value=local-aws-setup
   ```

6. **Create the access key** — run it yourself, from a terminal: it writes
   1Password, which asks there (sd:13913). The key pair goes into one
   1Password item, `aws-<account>-<user>-key-<key id>` in the vault
   `SECRETS_OP_VAULT` (default `system-tools`), on `op`'s stdin; the secrets
   registry line `aws-<account>-<user>-key` points at it, with a rotate-by
   date 90 days out that `secrets.sh doctor` reports once passed. The profile
   reads it through `credential_process = <checkout>/local-secrets/secrets.sh
   get aws-<account>-<user>-key`, about a second per CLI call, and
   `~/.aws/credentials` holds no agent key. Run from a linked worktree, it
   names the main checkout's copy, since a worktree goes once its branch
   lands; it refuses when that copy is missing. On a second machine, `keys`
   finds the key 1Password already holds and points the profile at it; it
   never makes a second key, which would take the user's last key slot.
   With no registry line here but a key the user already holds, it refuses:
   pull the registry first (`machine-setup` apply). A profile still holding
   a static key gives way to the key the registry names.
   Before it keeps a key, it checks the profile holds no static key and
   runs this credential_process, which reads that key. The secret is never printed and
   never reaches a command line, so it is not readable out of `ps` while the
   command runs. A key that never
   authenticates as the agent user is deleted again rather than stored, and so
   is one the profile refuses to take, so a failed run leaves no live key that
   nothing names. Every call the script makes names its profile on the command
   line, and an explicitly passed `--profile` takes the environment provider
   out of the credential chain, so `AWS_ACCESS_KEY_ID` in the calling shell
   cannot answer for it:

   ```sh
   ./aws-setup.sh keys sandbox
   ```

7. **Verify** — the profile is the right user in the right account, and the
   simulator agrees with the level's allow/deny table against the policies
   really attached. Exits 1 on any mismatch:

   ```sh
   ./aws-setup.sh check sandbox
   ```

8. **Tag instances** the agent may manage (as admin):

   ```sh
   aws ec2 create-tags --profile admin-sandbox --region us-east-1 \
     --resources i-0123456789abcdef0 \
     --tags Key=claude-managed,Value=true
   ```

## Claude Code

### Why a profile must be set

Without `AWS_PROFILE` or `--profile`, the AWS CLI falls back to the `default`
profile — here an `AWSReservedSSO_AdministratorAccess` login to dev. Any
`aws` command Claude runs unqualified would then run **as admin** for as long
as that session is valid, and none of the policies above would apply. Setting
`AWS_PROFILE` in Claude Code's settings affects only the commands Claude runs;
your own terminal keeps using `default`.

### Settings

This is what `~/.claude/settings.json` holds (merge into existing lists):

```json
"env": { "AWS_PROFILE": "agent-sandbox" },
"permissions": {
  "allow": [
    "Bash(aws sts get-caller-identity:*)",
    "Bash(aws ec2 describe-*:*)",
    "Bash(aws s3 ls:*)",
    "Bash(aws s3api list-*:*)",
    "Bash(aws cloudwatch get-metric-*:*)"
  ],
  "ask": [
    "Bash(aws ec2 start-instances:*)",
    "Bash(aws ec2 stop-instances:*)",
    "Bash(aws ec2 reboot-instances:*)",
    "Bash(aws ec2 run-instances:*)",
    "Bash(aws ec2 terminate-instances:*)",
    "Bash(aws s3 cp:*)",
    "Bash(aws s3 sync:*)",
    "Bash(aws s3 rm:*)"
  ],
  "deny": [
    "Bash(aws configure:*)",
    "Bash(aws iam:*)",
    "Bash(aws * --profile default*)",
    "Bash(aws * --profile admin-*)",
    "Bash(aws * --profile deployer-*)",
    "Bash(* AWS_PROFILE=default*)",
    "Bash(* AWS_PROFILE=admin-*)",
    "Bash(* AWS_PROFILE=deployer-*)",
    "Read(~/.aws/credentials)",
    "Bash(*secrets.sh get*)"
  ]
}
```

- **Default is sandbox**, so a command that forgets to name an account lands
  where mistakes are cheapest. Use another account explicitly:
  `--profile agent-dev` for dev. An explicit `--profile` beats the default.
- **The deny rules block the admin and deployer profiles** (`default`, `admin-*`, `deployer-*`) whether
  chosen by flag or by environment variable, plus `aws configure`, all
  `aws iam` calls, reading the credentials file, and `secrets.sh get`,
  which prints the key a profile's credential_process reads.
- **Put `--profile` last** (`aws ec2 describe-instances --profile agent-dev`).
  The allow/ask rules match from the start of the command, so a leading
  `--profile` stops them matching.
- **Per project**: a repo's `.claude/settings.json` can set a different
  `AWS_PROFILE` (for example `agent-dev` in a dev-focused repo); it overrides
  the global one.
- **Side effect**: with `aws iam:*` denied, Claude cannot run IAM reads such as
  `get-user` directly. `./aws-setup.sh check` is unaffected — the script calls
  `aws` itself.

### These rules are guardrails, not a boundary

Pattern rules are easy to sidestep: a script, a subshell or an unusual
argument order is not matched. The real protection against admin use is not
having a valid admin session while Claude works. `aws login` sessions expire on
their own; to end one early after admin work:

```sh
aws logout --profile default
```

### After changing the settings

1. **Restart Claude Code** — env changes do not reach a running session.
2. **Check the default profile**: ask Claude to run
   `aws sts get-caller-identity`. Expect
   `arn:aws:iam::123456789012:user/agent`; anything else means
   `AWS_PROFILE` is not in effect.
3. **Check the block**: ask Claude to run
   `aws iam list-users --profile default`. It must be refused by the deny rule.
   If it runs, the rules are not matching — the likely cause is the `rtk` hook
   rewriting `aws ...` to `rtk aws ...` before the permission check, in which
   case add `rtk aws ...` versions of the rules.

## Maintenance

- **Rotate keys** — IAM user keys never expire on their own:

  ```sh
  ./aws-setup.sh rotate dev
  ```

  Run it from a terminal. It creates the new key and proves it answers as
  the agent user from a credentials file of its own, then stores it in a new
  1Password item, moves the registry line to it, and points the profile at
  it; the old key stays live until the profile answers as the agent with the
  new one. On a failure the registry line goes back, the new item and key are
  deleted, and a static key the profile held is written back. On success the
  old key and its item stay live: each machine keeps its own registry
  checkout, and one that has not pulled the new line still reads the old
  item. A profile that still holds a static key in `~/.aws/credentials`
  moves to 1Password at its next rotate; on a machine whose static key
  another machine's rotate replaced, `rotate` and `keys` point the profile
  at the stored key and make none. Each account's key is separate, so
  rotate each.

  Once every machine pulled the registry line and then ran `keys` or
  `rotate` (a machine still on its static key uses the old key until it
  does), revoke the replaced key:

  ```sh
  ./aws-setup.sh revoke-old dev
  ```

  It revokes each key of the agent user but the one this machine reads and
  the one the registry names, and deletes its 1Password item. It lists
  each key it would delete with its create date and asks (y/N, default
  no) first; a no deletes nothing. It refuses,
  revoking nothing, a key newer than every key it keeps: this machine's
  registry is behind, so pull it first. A user holds at most two keys, so
  the next `rotate` fails, naming both keys with their dates, until one
  is gone. Running `revoke-old` before a machine did both breaks that
  machine until it does.

  `keys`, `rotate` and `revoke-old` are the commands `DRY_RUN=1` cannot
  preview: they have no printing path, so they refuse a dry run rather than
  change a real key under one.
- **Change a policy** by editing the account file (level, buckets) or the
  `stmt_*` functions, then `simulate` and `apply` again. `apply` prunes the
  oldest non-default version at IAM's five-version limit.
- **Add a service** as its own statement function with specific actions, and
  a matching `expect` line so `simulate` and `check` cover it.
- **Audit** with CloudTrail in each account:
  `userIdentity.userName = agent`; for deployments, `events` (see "Deployment audit trail").

## Why a user per account

A single hub user assuming a role in each account would mean one key and
short-lived credentials, but it breaks when an account's organization blocks
principals from outside it. A user per account always works; the cost is one
long-lived key per account, which is what `rotate` is for, and why every
level denies IAM administration (the agent cannot mint itself more keys).

## CLI or MCP server?

The CLI plus these policies is the primary route. An MCP server uses the same
credentials, so it adds no security; the IAM policy is the boundary either
way.

- `aws-api-mcp-server` exposes roughly one generic `call_aws` tool, so Claude
  Code permissions cannot tell `describe` from `stop-instances`. Skip it
  unless you want its server-enforced read-only mode for unattended runs.
- Per-service servers earn their place for specific jobs: the AWS
  documentation server (no credentials, no risk) and the CloudWatch server
  for log-heavy debugging. Run them with the account's agent profile.
