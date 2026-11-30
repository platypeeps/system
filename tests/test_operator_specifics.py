"""The public repo assumes no one operator (sd:11268).

Example jobs and lists name placeholder disks, not this operator's USB disk,
model library or pond. `git grep` over tracked files outside `docs/work`
fails naming each hit. Stdlib and git only, so it runs in the
`tests/ci-native.sh` preflight before the venv;
`python3 tests/test_operator_specifics.py` from the root is the invocation.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Split so this file does not match itself.
PATTERNS = ["/Volumes/" + "local", "3D" + "Printer", "k" + "oi"]


class OperatorSpecifics(unittest.TestCase):
    def test_no_tracked_file_names_the_operator_disks_or_hobbies(self):
        command = ["git", "grep", "-n", "-i", "-I"]
        for pattern in PATTERNS:
            command += ["-e", pattern]
        command += ["--", ".", ":!docs/work"]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        hits = [line for line in result.stdout.splitlines() if not _word_ok(line)]
        self.assertEqual([], hits)


def _word_ok(line):
    # "koi" only as a word: "koi" inside another word is not the pond.
    text = line.split(":", 2)[-1]
    if re.search(r"/volumes/local|3dprinter", text, re.I):
        return False
    return not re.search(r"\bkoi\b", text, re.I)


if __name__ == "__main__":
    unittest.main()
