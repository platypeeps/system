"""The public repo assumes no one operator (sd:11268, sd:11272).

Each rule below is a shape one operator's value takes: their bulk disk,
time zone, voice id, machine profiles, opt-in vendor, a person's handle.
Every tracked line outside `docs/work` (dated records) that matches one
fails naming its path, line and rule, unless the rule's allowed map names
the path with a reason a reader can check; a key ending in `/` covers a
folder. Every allowed entry must still match, so the maps only shrink.

The operator's own names (people, hosts, accounts) are not listed: a
tracked list would publish them. The leak guard reads those from
`<config>/privacy-patterns`; this file holds generic shapes only.

Stdlib and git only, so it runs in the `tests/ci-native.sh` preflight
before the venv; `python3 tests/test_operator_specifics.py` from the root
is the invocation.
"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_product_name import ROOT, text_of, tracked

SELF = "tests/test_operator_specifics.py"
RECORDS = "docs/work/"
DATED = "dated records: they report what happened then and assume nothing"

#: name -> (pattern, {path or folder/: reason})
RULES = {
    "disk or hobby": (
        # The pond name only as a whole word.
        re.compile(r"/volumes/local\b|3dprinter|\bkoi\b", re.I),
        {},
    ),
    "time zone": (
        re.compile(r"\bAmerica/[A-Z][A-Za-z_]+"),
        {"local-aws-setup/tests/test_audit.py": "pins TZ so a printed local time is exact"},
    ),
    "zone label": (
        re.compile(r"\b(?:MDT|MST)\b"),
        {
            "docs/experiments/": DATED,
            "local-agent-prompt/tests/test_agent_prompt.py":
                "spells the words shared.md must not hold",
            "local-aws-setup/tests/test_audit.py": "asserts the label its pinned TZ prints",
            "local-cron-jobs/examples/nas-full-copy.job":
                "a measured run's times, the reason for its timeout",
            "local-jev/jev_experiment.py": "names a dated, sealed experiment window",
            "local-mirror-sync/tests/test_mirror_sync.py": "regression notes on dated runs",
        },
    ),
    "voice id": (
        re.compile(r"voice[^\n]{0,40}\b[0-9a-f]{32}\b", re.I),
        {},
    ),
    "profile list": (
        # personal and work are the generic fixture profiles; a line that
        # names the third machine beside either is this operator's fleet,
        # however it is joined: "and", a file suffix, quotes (sd:11917).
        re.compile(r"^(?=.*\bterra\b)(?=.*\b(?:personal|work)\b)", re.I),
        {
            "local-machine-setup/tests/test_hub_and_satellite.py":
                "a fixture's two satellite profiles, declared in its own config",
            "local-repo-sync/tests/test_hygiene.py": "a fixture's refused profile spellings",
            "local-repo-sync/tests/test_repo_sync.py":
                "a fixture's profiles; repo-sync.sh still names the standalone one",
        },
    ),
    "opt-in vendor": (
        # StrongDM serves one profile; its helper ships as an opt-in
        # per-profile dotfile example (sd:11269).
        re.compile(r"StrongDM|sdm-login"),
        {
            "local-machine-setup/examples/dotfiles/": "the opt-in per-profile extras",
            "local-machine-setup/REFERENCE.md": "documents the opt-in helper",
            "local-machine-setup/machine-setup.sh": "names the opt-in helper as an example",
            "local-machine-setup/tests/test_sdm_login.py": "tests the opt-in helper",
            "mezmo-jenkins/": "the work helper reaches Jenkins through it",
            "tests/test_help_forms.py": "lists the opt-in helper's help form",
        },
    ),
    "person handle": (
        # Generic shapes of a person's handle: a Slack user mention and a
        # review or merge credited to a GitHub login.
        re.compile(r"<@U[A-Z0-9]{6,}>|\b(?:approved|reviewed|merged) by @[A-Za-z0-9-]+"),
        {},
    ),
}


def covers(key, path):
    return path.startswith(key) if key.endswith("/") else path == key


def hits(root, paths, honour_allowed=True):
    """(rule, path, line number, line) for each tracked line that matches a rule."""
    found = []
    for path in paths:
        if path == SELF or path.startswith(RECORDS):
            continue
        text = text_of(root, path)
        if text is None:
            continue
        lines = text.splitlines()
        for name, (pattern, allowed) in RULES.items():
            if honour_allowed and any(covers(k, path) for k in allowed):
                continue
            for number, line in enumerate(lines, 1):
                if pattern.search(line):
                    found.append((name, path, number, line.strip()))
    return found


def report(found):
    return "\n  ".join(f"{p}:{n}: [{r}] {line[:160]}" for r, p, n, line in found)


class OperatorSpecifics(unittest.TestCase):
    def test_no_tracked_file_assumes_the_operator(self):
        found = hits(ROOT, tracked())
        if found:
            self.fail(
                "these assume one operator's setup; move the value to the config "
                "folder, say it generically, or add an allowed entry with its "
                f"reason ({SELF}):\n  " + report(found))

    def test_every_allowed_entry_has_a_reason_and_is_still_needed(self):
        found = hits(ROOT, tracked(), honour_allowed=False)
        for name, (_, allowed) in RULES.items():
            for key, reason in allowed.items():
                with self.subTest(rule=name, key=key):
                    self.assertTrue(reason.strip(), f"{key}: an entry needs its reason")
                    self.assertTrue(
                        any(r == name and covers(key, p) for r, p, _, _ in found),
                        f"{key}: no longer matches [{name}]; delete the entry")


class TheScan(unittest.TestCase):
    def scan(self, files):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            for rel, body in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(body, encoding="utf-8")
            return [(r, p, n) for r, p, n, _ in hits(root, sorted(files))]

    def test_a_planted_bulk_disk_fails_with_file_and_line(self):
        found = self.scan({"local-x/x.sh": "#!/bin/sh\nDEST=/Volumes/local/repo-storage\n"})
        self.assertEqual([("disk or hobby", "local-x/x.sh", 2)], found)

    def test_each_shape_is_caught(self):
        found = self.scan({"local-x/README.md": "\n".join([
            "TZ=America/Denver",
            "at 09:00 MST",
            "voice id 0123456789abcdef0123456789abcdef",
            "for p in personal work terra",
            "log in with sdm-login",
            "ping <@U01ABCDEF>",
            "approved by @someone",
        ])})
        self.assertEqual(
            [("time zone", 1), ("zone label", 2), ("voice id", 3), ("profile list", 4),
             ("opt-in vendor", 5), ("person handle", 6), ("person handle", 7)],
            [(r, n) for r, _, n in found])

    def test_recorded_spellings_of_the_profile_list_are_caught(self):
        # sd:11917: spellings the operator's own files used, a word or a
        # file suffix apart.
        lines = [
            "the list was personal, work and terra",
            "a profile with this file (`work.satellite`, `terra.satellite`)",
            "for name in (\"work.brew\", \"terra.brew\")",
            "Terra or Work",
        ]
        found = self.scan({"local-x/README.md": "\n".join(lines)})
        self.assertEqual([("profile list", n) for n in range(1, 5)],
                         [(r, n) for r, _, n in found])

    def test_generic_text_passes(self):
        self.assertEqual([], self.scan({"local-x/README.md": "\n".join([
            "/Volumes/localdisk and /Volumes/<disk>",
            "TZ=UTC; MSTR and MDTX are not labels",
            "a sha256 0123456789abcdef0123456789abcdef with no word nearby",
            "profiles personal and work",
            "terraform plan",
            "approved by the operator",
        ])}))

    def test_an_allowed_path_and_a_dated_record_are_skipped(self):
        self.assertEqual([], self.scan({
            "docs/work/2026-01-01-x/design.md": "/Volumes/local at 09:00 MDT\n",
            "mezmo-jenkins/README.md": "through StrongDM\n",
        }))


if __name__ == "__main__":
    unittest.main()
