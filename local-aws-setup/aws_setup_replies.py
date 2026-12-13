"""Checks of what the aws CLI answered, before `aws-setup.sh` acts on it.

Pure functions over the reply text. Each takes the raw text, checks its type
and shape first, and answers with a reason to refuse, or None. A reason is
one line: a value from the reply is JSON-quoted, so markup and newlines in
it stay on that line.
"""

import json
import re

REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]{1,2}")
SPACE = " \t\n\v\f\r"


def _load(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def aws_error_is(code, operation, text):
    """True when an AWS CLI error is exactly service error `code` of
    `operation`: the CLI's own line must come first, so a refusal whose
    message quotes the code (a trail named after it, say) does not match.
    A newer CLI puts "aws: [ERROR]: " before that line.
    """
    trimmed = text.lstrip(SPACE)
    if trimmed.startswith("aws: [ERROR]: "):
        trimmed = trimmed[len("aws: [ERROR]: "):]
    return trimmed.startswith("An error occurred (%s) when calling the %s operation"
                              % (code, operation))


def trail_unlike_ours(text, bucket, arn):
    """What an existing trail (get-trail's Trail object) lacks of the one
    `audit` creates."""
    trail = _load(text)
    if not isinstance(trail, dict) or not isinstance(trail.get("S3BucketName"), str):
        return "could not be read: get-trail gave no trail object"
    if trail["S3BucketName"] != bucket:
        return "writes to %s, not %s" % (json.dumps(trail["S3BucketName"])[1:-1][:200], bucket)
    # `is True`: a missing flag or a string is not the property.
    checks = (
        # The bucket policy names this ARN as aws:SourceArn; a trail homed in
        # another region or account has another one, and its writes are denied.
        (trail.get("TrailARN") == arn, "is not %s (homed in another region or account)" % arn),
        (trail.get("IsMultiRegionTrail") is True, "is not a multi-region trail"),
        (trail.get("LogFileValidationEnabled") is True, "has log file validation off"),
        # The bucket policy allows AWSLogs/<account>/ only.
        (not trail.get("S3KeyPrefix"), "writes under a key prefix the bucket policy does not allow"),
        (trail.get("IsOrganizationTrail") in (None, False), "is an organization trail"),
    )
    for holds, why in checks:
        if not holds:
            return why
    return None


def records_ssm_writes(text, arn):
    """True when get-event-selectors output records SSM's management write
    events for trail `arn`: a basic selector with IncludeManagementEvents
    true, ReadWriteType All or WriteOnly, not excluding ssm. Advanced
    selectors are refused rather than interpreted."""
    doc = _load(text)
    selectors = doc.get("EventSelectors") if isinstance(doc, dict) else None
    if not isinstance(selectors, list) or doc.get("AdvancedEventSelectors"):
        return False
    # The answer names its trail; selectors of any other say nothing of ours.
    if doc.get("TrailARN") != arn:
        return False

    def records(item):
        excluded = item.get("ExcludeManagementEventSources") or []
        return (item.get("IncludeManagementEvents") is True
                and item.get("ReadWriteType") in ("All", "WriteOnly")
                and isinstance(excluded, list) and "ssm.amazonaws.com" not in excluded)
    return any(isinstance(i, dict) and records(i) for i in selectors)


def expiring_lifecycle(text):
    """The first enabled lifecycle rule that deletes objects. Any filter
    counts: the bucket holds only the trail. A status other than Disabled
    counts as enabled."""
    doc = _load(text)
    rules = doc.get("Rules") if isinstance(doc, dict) else None
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        return "has lifecycle rules that could not be read"
    for rule in rules:
        if rule.get("Status") == "Disabled":
            continue
        for key in ("Expiration", "NoncurrentVersionExpiration"):
            if key in rule:
                name = json.dumps(str(rule.get("ID", "")))[:80]
                return "has lifecycle rule %s with %s, which deletes trail objects" % (name, key)
    return None


def trail_cannot_deliver(text):
    """Why get-trail-status output shows a trail that cannot deliver. A trail
    is fit when IsLogging is true and neither delivery error is a non-empty
    string."""
    doc = _load(text)
    if not isinstance(doc, dict):
        return "gave a status that could not be read"
    if doc.get("IsLogging") is not True:
        return "is not logging"
    for key in ("LatestDeliveryError", "LatestDigestDeliveryError"):
        error = doc.get(key, "")
        if error is None:
            continue
        if not isinstance(error, str):
            return "gave a %s that is not text" % key
        if error:
            return "reports %s %s" % (key, json.dumps(error)[:200])
    return None


def enabled_regions(text, home):
    """The enabled regions (describe-regions names), sorted, each once; None
    unless they are a list of region names with `home` among them. The
    pattern keeps anything else out of the calls that ask each region."""
    names = _load(text)
    if (not isinstance(names, list)
            or not all(isinstance(n, str) and REGION.fullmatch(n) for n in names)
            or home not in names):
        return None
    return sorted(set(names))


def other_trail_writes(text, bucket, arn):
    """Another trail that writes to the audit bucket (describe-trails)."""
    doc = _load(text)
    trails = doc.get("trailList") if isinstance(doc, dict) else None
    if not isinstance(trails, list) or not all(isinstance(t, dict) for t in trails):
        return "could not be checked: describe-trails gave no trail list"
    for t in trails:
        if t.get("S3BucketName") == bucket and t.get("TrailARN") != arn:
            name = json.dumps(str(t.get("TrailARN") or t.get("Name") or ""))[:200]
            return "already receives trail %s" % name
    return None


def policy_not_ours(text, wanted):
    """Why an existing bucket policy (get-bucket-policy's answer) is not the
    document `wanted` that `audit` writes."""
    held = _load(text)
    policy = held.get("Policy") if isinstance(held, dict) else None
    held = _load(policy) if isinstance(policy, str) else None
    if held is None:
        return "has a policy that could not be read"
    if held != wanted:
        return ("has a policy audit did not write; it may let another writer in, "
                "a trail in another account, say, that the new policy would cut off")
    return None


def oldest_to_prune(text, keep):
    """The oldest non-default version to delete before a new one, or None.

    `text` is list-policy-versions' non-default VersionIds as text output.
    IAM keeps at most `keep` versions; a new default needs one free slot.
    Words that are not v<digits> are no version.
    """
    versions = [int(w[1:]) for w in text.split() if re.fullmatch(r"v[0-9]+", w, re.ASCII)]
    if len(text.split()) < keep - 1 or not versions:
        return None
    return "v%d" % min(versions)
