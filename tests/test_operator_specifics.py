"""The public repo assumes no one operator (sd:11268).

Example jobs and lists name placeholder disks, not this operator's USB disk,
model library or pond. `git grep` over tracked files outside `docs/work`
and this file fails naming each hit. Stdlib and git only, so it runs in the
`tests/ci-native.sh` preflight before the venv;
`python3 tests/test_operator_specifics.py` from the root is the invocation.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()
# Case-insensitive; the pond name only as a whole word.
PATTERN = re.compile(r"/volumes/local\b|3dprinter|\bkoi\b", re.I)


class OperatorSpecifics(unittest.TestCase):
    def test_no_tracked_file_names_the_operator_disks_or_hobbies(self):
        result = subprocess.run(
            ["git", "grep", "-n", "-I", "-i", "-E", r"/volumes/local|3dprinter|koi",
             "--", ".", ":!docs/work", f":!{SELF}"],
            cwd=ROOT, capture_output=True, text=True)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        hits = [line for line in result.stdout.splitlines()
                if PATTERN.search(line.split(":", 2)[-1])]
        self.assertEqual([], hits)


if __name__ == "__main__":
    unittest.main()
