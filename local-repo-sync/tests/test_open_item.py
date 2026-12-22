"""open_item.py: a LOCAL branch of an open item is kept, not listed (sd:15468).

Every case is NEW: written before open_item.py existed and seen to fail
with its import. A fake `sd` answers `builds get` and `task show` from a
JSON file; nothing reads the workflow database.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
import open_item  # noqa: E402

#: A fake `sd`: FAKE_SD_ROWS holds {"builds": {id: row}, "items": {id: row}};
#: a missing build answers as the pack does, any other miss exits 1.
FAKE_SD = r'''#!PYTHON
import json, os, sys
rows = json.load(open(os.environ["FAKE_SD_ROWS"]))
args = [a for a in sys.argv[1:] if a != "--json"]
if rows.get("down"):
    print("sd: the sd hub at hub.example.test:8769 is unreachable: timed out", file=sys.stderr); sys.exit(1)
if args[:2] == ["builds", "get"]:
    row = rows["builds"].get(args[2])
    if row is None:
        print(f"sd: no build {args[2]}", file=sys.stderr); sys.exit(1)
    print(json.dumps(row))
elif args[:2] == ["task", "show"]:
    row = rows["items"].get(args[2])
    if row is None:
        print(f"sd: no item {args[2]}", file=sys.stderr); sys.exit(1)
    print(json.dumps({"item": row, "notes": [], "revision": "r"}))
else:
    print("fake sd: " + " ".join(args), file=sys.stderr); sys.exit(2)
'''


def fake_sd(folder, rows):
    sd = pathlib.Path(folder) / "sd"
    sd.write_text(FAKE_SD.replace("PYTHON", sys.executable))
    sd.chmod(0o755)
    (pathlib.Path(folder) / "rows.json").write_text(json.dumps(rows))
    os.environ["FAKE_SD_ROWS"] = str(pathlib.Path(folder) / "rows.json")
    return str(sd)


class OpenItemTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.checkout = self.tmp / "repos/owner/proj"
        self.checkout.mkdir(parents=True)
        home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.tmp)
        self.addCleanup(os.environ.__setitem__, "HOME", home)
        self.addCleanup(os.environ.pop, "FAKE_SD_ROWS", None)

    def item(self, n, status, repo="~/repos/owner/proj"):
        return {"id": n, "status": status, "repo": repo}

    def run_main(self, rows, kind, n):
        sd = fake_sd(self.tmp, rows)
        done = subprocess.run([sys.executable, str(FOLDER / "open_item.py"), sd, str(self.checkout), kind, n],
                              capture_output=True, text=True, timeout=60,
                              env=dict(os.environ, HOME=str(self.tmp)))
        return done.returncode, done.stdout.strip()

    def test_a_build_branch_of_an_open_item_is_kept(self):
        # sd:15412 #151387: build/sd-4429 is sd:13311's, blocked on review.
        rows = {"builds": {"4429": {"id": 4429, "item": 13311, "status": "done"}},
                "items": {"13311": self.item(13311, "blocked")}}
        self.assertEqual(self.run_main(rows, "build", "4429"), (0, "sd:13311 blocked"))

    def test_a_build_number_with_no_row_names_its_item(self):
        # build/sd-14620-pr2: no build 14620; item 14620 is the work.
        rows = {"builds": {}, "items": {"14620": self.item(14620, "in_progress")}}
        self.assertEqual(self.run_main(rows, "build", "14620"), (0, "sd:14620 in_progress"))

    def test_a_done_item_or_another_repos_is_listed(self):
        rows = {"builds": {}, "items": {"7": self.item(7, "done"),
                                        "8": self.item(8, "blocked", "~/repos/owner/other")}}
        self.assertEqual(self.run_main(rows, "item", "7"), (1, ""))
        self.assertEqual(self.run_main(rows, "item", "8"), (1, ""))

    def test_an_absolute_or_real_path_repo_key_matches(self):
        link = self.tmp / "link"
        link.symlink_to(self.checkout)
        rows = {"builds": {}, "items": {"9": self.item(9, "ready", str(self.checkout))}}
        sd = fake_sd(self.tmp, rows)
        self.assertEqual(open_item.open_item(sd, str(link), "item", 9), "sd:9 ready")

    def test_a_number_that_is_no_item_is_an_answer(self):
        # Review: `fix/notes-99999` exited 2 and stopped every later ask.
        rows = {"builds": {}, "items": {}}
        self.assertEqual(self.run_main(rows, "item", "99999"), (1, ""))
        self.assertEqual(self.run_main(rows, "item", "0"), (1, ""))

    def test_an_unreachable_hub_or_odd_answer_is_unanswered(self):
        self.assertEqual(self.run_main({"down": True}, "build", "4429")[0], 2)
        rows = {"builds": {"5": {"id": 5, "item": "13311"}}, "items": {}}
        self.assertEqual(self.run_main(rows, "build", "5")[0], 2)
        rows = {"builds": {}, "items": {"6": {"id": 6, "status": ["blocked"], "repo": "~/repos/owner/proj"}}}
        self.assertEqual(self.run_main(rows, "item", "6")[0], 2)
        # A status the pack adds later is no open one.
        rows = {"builds": {}, "items": {"6": self.item(6, "archived")}}
        self.assertEqual(self.run_main(rows, "item", "6"), (1, ""))

    def test_bad_arguments_exit_2(self):
        for kind, n in (("branch", "5"), ("item", "x5"), ("item", "\u00b2")):
            self.assertEqual(self.run_main({}, kind, n)[0], 2, (kind, n))


if __name__ == "__main__":
    unittest.main()
