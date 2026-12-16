"""Tests for the super-hotfix pin: `repo-sync.sh refresh --to <sha> --item N`
moves the hub's pack to a reviewed commit before the lane lands it, writes
a pin record, and a later refresh returns the pack to origin main when the
item's lane entry merges or is cancelled, main holds the commit, or 24 h
pass (sd:13045, pack sd:12912, design 2026-12-06-lane-hotfix).

Every case is NEW: written before `--to` existed and seen to fail against
the script without it, where `--to` was read as a path and refused.
"""

import json
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_follow import FollowFixture  # noqa: E402

# The pack's `sd-ship lane list` (SD_PACK_ROOT): prints LANE_LIST's file,
# JSON with no flag, or fails with LANE_RC; logs each call to LANE_LOG. It
# refuses `--json` with exit 2, as the gate's pinned pack does: that flag
# came later (pack sd:11541).
SD_SHIP_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$LANE_LOG"
case " $* " in *" --json "*) echo "sd-ship: unrecognized arguments: --json" >&2; exit 2 ;; esac
[ -z "${LANE_RC:-}" ] || { echo "sd-ship: lane busy" >&2; exit "$LANE_RC"; }
[ -z "${LANE_LIST:-}" ] || cat "$LANE_LIST"
"""

# The pack's `sd task show N --json` (SD_PACK_ROOT): prints MARK_FILE,
# or fails with MARK_RC; with neither set it fails, as an absent pack
# `sd` would. Logs each call to LANE_LOG.
# `sd db` goes to the Fixture's database stub, kept beside it as db-stub.
SD_STUB = """#!/bin/sh
[ "$1" != db ] || exec "$(dirname "$0")/db-stub" "$@"
printf 'sd %s\\n' "$*" >> "$LANE_LOG"
[ -z "${MARK_RC:-}" ] || { echo "sd: database locked" >&2; exit "$MARK_RC"; }
[ -n "${MARK_FILE:-}" ] || exit 1
cat "$MARK_FILE"
"""

ITEM = "4242"


class PinFixture(FollowFixture):
    def __init__(self):
        super().__init__()
        ship = self.sd_pack / "bin" / "sd-ship"
        ship.write_text(SD_SHIP_STUB)
        ship.chmod(0o755)
        self.lane_log = self.tmp / "lane.log"
        self.lane_file = self.tmp / "lane.json"
        sd = self.sd_pack / "bin" / "sd"
        sd.rename(sd.with_name("db-stub"))
        sd.write_text(SD_STUB)
        sd.chmod(0o755)
        self.mark_file = self.tmp / "mark.json"

    def run(self, *args, expect=0, extra_env=None):
        env = {"LANE_LOG": str(self.lane_log), "LANE_LIST": str(self.lane_file),
               "MARK_FILE": str(self.mark_file),
               **(extra_env or {})}
        return super().run(*args, expect=expect, extra_env=env)

    @property
    def record(self):
        return self.tmp / "state" / "repo-sync" / "hotfix-pin"

    def fields(self):
        return dict(line.split("=", 1) for line in self.record.read_text().splitlines())

    def lane(self, *entries, closes=()):
        """One entry per (item, status), in enqueue order; `closes` names
        the bundle members each entry lands besides its item."""
        self.lane_file.write_text(json.dumps({"ok": True, "entries": [
            {"item": item, "status": status, "enqueue_seq": seq,
             "closes": list(closes)}
            for seq, (item, status) in enumerate(entries, 1)]}))

    def mark(self, hotfix, item=ITEM, as_text=True):
        """The item as `sd task show --json` prints it: fields is a JSON
        string, as the pack prints it, or an object; None drops hotfix."""
        fields = {} if hotfix is None else {"hotfix": hotfix}
        self.mark_file.write_text(json.dumps({"item": {
            "id": int(item), "fields": json.dumps(fields) if as_text else fields}}))

    def fix_commit(self, pack, path="fix", content="fix\n"):
        """A reviewed fix on a local branch, not on origin; the pack stays
        pinned where it was."""
        before = self.head(pack)
        self.git(pack, "switch", "-q", "-c", f"fix-{path.replace('/', '-')}")
        (pack / path).parent.mkdir(parents=True, exist_ok=True)
        sha = self.commit(pack, path, content, f"fix {path}")
        self.git(pack, "switch", "-q", "--detach", before)
        return sha

    def leave_record(self, commit, main, started, item=ITEM):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        self.record.write_text(f"commit={commit}\nitem={item}\nstarted={started}\nmain={main}\n")


def attention(result):
    return [line for line in result.stdout.splitlines() if line.startswith("SD_REPORT_ATTENTION")]


class HotfixPinTest(unittest.TestCase):
    def setUp(self):
        self.f = PinFixture()
        self.addCleanup(self.f.destroy)
        self.system, self.pack = self.f.system_repo(), self.f.pack_repo()
        for repo in (self.system, self.pack):
            self.f.pin(repo)
        self.main = self.f.head(self.pack)
        self.fix = self.f.fix_commit(self.pack)

    def pin(self, expect=0):
        return self.f.run("refresh", "--to", self.fix, "--item", ITEM, expect=expect)

    def test_to_moves_the_pack_and_writes_the_record(self):
        before = int(time.time())
        result = self.pin()
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertEqual("", self.f.branch(self.pack))
        got = self.f.fields()
        self.assertEqual((self.fix, ITEM, self.main), (got["commit"], got["item"], got["main"]))
        self.assertLessEqual(before, int(got["started"]))
        self.assertIn(f"hotfix pin: sd:{ITEM} at {self.fix}", result.stdout)

    def test_hub_pin_names_the_main_the_pin_left(self):
        """Satellites follow main, which origin holds, not the unmerged fix."""
        self.pin()
        self.assertEqual((self.f.head(self.system), self.main), self.f.hub_pin(self.system))

    def test_a_plain_refresh_keeps_a_live_pin(self):
        self.pin()
        self.f.advance_origin(self.pack)
        self.f.lane((int(ITEM), "pending"))
        result = self.f.run("refresh", expect=0)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertTrue(self.f.record.exists())
        self.assertIn("stays at", result.stdout)

    def test_a_rerun_of_the_same_pin_keeps_its_start(self):
        """A retried pin must not restart the 24 h clock."""
        self.f.leave_record(self.fix, self.main, int(time.time()) - 3600)
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        started = self.f.fields()["started"]
        self.pin()
        self.assertEqual(started, self.f.fields()["started"])

    def test_a_merged_entry_returns_to_main_and_deletes_the_record(self):
        self.pin()
        new = self.f.advance_origin(self.pack)
        self.f.lane((int(ITEM), "failed"), (int(ITEM), "merged"))
        result = self.f.run("refresh", expect=0)
        self.assertEqual(new, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertEqual([], attention(result))

    def test_a_cancelled_entry_returns_to_main(self):
        self.pin()
        new = self.f.advance_origin(self.pack)
        self.f.lane((int(ITEM), "cancelled"), (7, "merged"))
        self.f.run("refresh", expect=0)
        self.assertEqual(new, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())

    def test_only_the_newest_entry_counts(self):
        self.pin()
        self.f.lane((int(ITEM), "cancelled"), (int(ITEM), "pending"))
        self.f.run("refresh", expect=0)
        self.assertEqual(self.fix, self.f.head(self.pack))

    def test_a_lane_that_does_not_answer_keeps_the_pin(self):
        self.pin()
        self.f.lane_file.write_text("not json")
        self.f.run("refresh", expect=0)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.f.run("refresh", expect=0, extra_env={"LANE_RC": "1"})
        self.assertEqual(self.fix, self.f.head(self.pack))

    def test_an_item_no_longer_super_returns_to_main(self):
        """Off, or a step down to hot, in Details, Queue or the CLI asks
        the next refresh to return the hub to main (sd:13099)."""
        for hotfix, as_text in (("hot", True), (None, True), ("hot", False)):
            with self.subTest(hotfix=hotfix, as_text=as_text):
                self.f.git(self.pack, "switch", "-q", "--detach", self.main)
                self.pin()
                self.f.lane((int(ITEM), "pending"))
                self.f.mark(hotfix, as_text=as_text)
                result = self.f.run("refresh", expect=0)
                self.assertEqual(self.main, self.f.head(self.pack))
                self.assertFalse(self.f.record.exists())
                self.assertIn(f"sd:{ITEM} is no longer marked super", result.stdout)
                self.assertEqual([], attention(result))

    def test_an_item_still_super_keeps_the_pin(self):
        self.pin()
        self.f.lane((int(ITEM), "pending"))
        self.f.mark("super")
        result = self.f.run("refresh", expect=0)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertIn(f"task show {ITEM} --json", self.f.lane_log.read_text())
        self.assertIn("stays at", result.stdout)

    def test_an_unreadable_mark_keeps_the_pin(self):
        """A failing sd, a broken reply or another item's reply is no Off."""
        self.pin()
        self.f.lane((int(ITEM), "pending"))
        self.f.mark("hot")
        self.f.run("refresh", expect=0, extra_env={"MARK_RC": "3"})
        self.assertEqual(self.fix, self.f.head(self.pack))
        for reply in ("not json", '{"item": []}', '{"item": {"id": 1, "fields": "{}"}}',
                      '{"item": {"id": 4242, "fields": "[1]"}}',
                      '{"item": {"id": 4242, "fields": "{\\"hotfix\\": 7}"}}'):
            with self.subTest(reply=reply):
                self.f.mark_file.write_text(reply)
                self.f.run("refresh", expect=0)
                self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertTrue(self.f.record.exists())

    def test_a_record_kept_after_the_return_is_deleted_once(self):
        """Killed between the move to main and the delete: main holds the
        commit, so the next refresh deletes it, with no attention line."""
        self.f.git(self.pack, "push", "-q", "origin", f"{self.fix}:refs/heads/main")
        self.f.git(self.pack, "fetch", "-q", "origin")
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        self.f.leave_record(self.fix, self.main, int(time.time()))
        result = self.f.run("refresh", expect=0)
        self.assertFalse(self.f.record.exists())
        self.assertEqual([], attention(result))
        self.assertIn("returns to main", result.stdout)

    def test_a_pin_aged_25_h_returns_with_one_attention_row(self):
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        self.f.leave_record(self.fix, self.main, int(time.time()) - 25 * 3600)
        first = self.f.run("refresh", expect=0)
        second = self.f.run("refresh", expect=0)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        rows = attention(first)
        self.assertEqual(1, len(rows), first.stdout)
        self.assertIn(self.fix, rows[0])
        self.assertIn("after 25 h", rows[0])
        self.assertEqual([], attention(second))

    def test_a_start_ahead_of_the_clock_returns(self):
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        self.f.leave_record(self.fix, self.main, int(time.time()) + 3 * 3600)
        result = self.f.run("refresh", expect=0)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertIn("ahead of this clock", result.stdout)

    def test_a_pin_with_no_record_returns_and_flags_it(self):
        """Killed after the move, before the record: back to main, one row."""
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        result = self.f.run("refresh", expect=0)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertEqual(1, len(attention(result)), result.stdout)

    def test_a_malformed_record_returns_and_goes(self):
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        self.f.leave_record(self.fix, self.main, "9" * 30)
        result = self.f.run("refresh", expect=0)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertEqual(1, len(attention(result)), result.stdout)

    def test_a_second_pin_is_refused(self):
        self.pin()
        other = self.f.fix_commit(self.pack, "other")
        result = self.f.run("refresh", "--to", other, "--item", "43", expect=1)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertEqual(self.fix, self.f.fields()["commit"])
        self.assertIn("is live", result.stdout)

    def test_a_commit_at_another_schema_is_refused(self):
        bump = self.f.fix_commit(self.pack, "lib/sd_db/schema.py", "SCHEMA_VERSION = 9\n")
        result = self.f.run("refresh", "--to", bump, "--item", ITEM, expect=1)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertIn("sd_db build", result.stdout)

    def test_an_unknown_commit_is_refused(self):
        self.f.run("refresh", "--to", "a" * 40, "--item", ITEM, expect=1)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())

    def test_a_failed_move_writes_no_record(self):
        self.f.wrap_git("before", f"*switch*{self.fix}*", "exit 1")
        self.pin(expect=1)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())

    def test_a_failed_return_keeps_the_record(self):
        self.pin()
        new = self.f.advance_origin(self.pack)
        self.f.lane((int(ITEM), "merged"))
        self.f.wrap_git("before", "*switch*origin/main*", "exit 1")
        self.f.run("refresh", expect=1)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertTrue(self.f.record.exists())
        self.f.wrap_git("before", "never-matches", ":")
        self.f.run("refresh", expect=0)
        self.assertEqual(new, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())

    def test_a_bundle_member_returns_when_its_lead_entry_is_cancelled(self):
        """The pin's item rides a bundle whose lead item names the entry."""
        self.pin()
        new = self.f.advance_origin(self.pack)
        self.f.lane((7, "cancelled"), closes=(8, int(ITEM)))
        self.f.run("refresh", expect=0)
        self.assertEqual(new, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())

    def test_a_bundle_member_is_not_matched_by_a_longer_number(self):
        self.pin()
        self.f.lane((7, "merged"), closes=(int(ITEM + "1"),))
        self.f.run("refresh", expect=0)
        self.assertEqual(self.fix, self.f.head(self.pack))

    def test_a_lane_that_fails_is_named_not_read_as_no_entry(self):
        self.pin()
        result = self.f.run("refresh", expect=0, extra_env={"LANE_RC": "3"})
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertIn("lane did not answer", result.stdout)

    def test_a_commit_that_changes_the_sd_db_build_is_refused(self):
        """Satellites follow the main the pin left; a different sd_db build
        on the hub refuses every satellite call, whatever the schema."""
        code = self.f.fix_commit(self.pack, "lib/sd_db/workflow.py", "X = 1\n")
        result = self.f.run("refresh", "--to", code, "--item", ITEM, expect=1)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertIn("sd_db build", result.stdout)

    def test_a_commit_that_changes_only_sd_db_prose_is_pinned(self):
        """The build digest covers .py and .sql alone."""
        prose = self.f.fix_commit(self.pack, "lib/sd_db/README.md", "notes\n")
        self.f.run("refresh", "--to", prose, "--item", ITEM, expect=0)
        self.assertEqual(prose, self.f.head(self.pack))

    def test_a_failed_record_write_publishes_no_unmerged_commit(self):
        """No record names the fix, so hub-pin is withheld, not the fix."""
        before = self.f.hub_pin(self.system)
        tmp = self.f.record.parent / "hotfix-pin.tmp"
        tmp.mkdir(parents=True)
        result = self.f.run("refresh", "--to", self.fix, "--item", ITEM, expect=1)
        self.assertEqual(self.fix, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertEqual(before, self.f.hub_pin(self.system))
        self.assertIn("hub-pin not published", result.stdout)

    def test_a_record_naming_another_commit_publishes_no_unmerged_head(self):
        """A record for one commit never vouches for another HEAD."""
        self.pin()
        other = self.f.fix_commit(self.pack, "other")
        self.f.git(self.pack, "switch", "-q", "--detach", other)
        before = self.f.hub_pin(self.system)
        result = self.f.run("refresh", str(self.system), expect=1)
        self.assertEqual(before, self.f.hub_pin(self.system))
        self.assertIn("hub-pin not published", result.stdout)

    def test_bad_arguments_exit_2(self):
        for args in (["--to", "abc", "--item", ITEM], ["--to", self.fix],
                     ["--item", ITEM], ["--to", self.fix, "--item", "0"],
                     ["--to", self.fix, "--item", "1" * 12],
                     ["--to", self.fix.upper(), "--item", ITEM],
                     ["--to", self.fix, "--item", ITEM, str(self.pack)],
                     ["--if-due", str(self.pack)], ["--bogus"]):
            with self.subTest(args=args):
                self.f.run("refresh", *args, expect=2)
        self.assertEqual(self.main, self.f.head(self.pack))

    def test_if_due_with_no_record_drains_nothing(self):
        result = self.f.run("refresh", "--if-due", expect=0)
        self.assertIn("nothing to do", result.stdout)
        self.assertEqual([], self.f.gate_calls())

    def test_if_due_with_a_live_pin_drains_nothing(self):
        self.pin()
        self.f.sd_log.unlink(missing_ok=True)
        self.f.lane((int(ITEM), "pending"))
        result = self.f.run("refresh", "--if-due", expect=0)
        self.assertIn("stays", result.stdout)
        self.assertEqual([], self.f.gate_calls())
        self.assertEqual(self.fix, self.f.head(self.pack))

    def test_if_due_returns_a_due_pin(self):
        self.f.git(self.pack, "switch", "-q", "--detach", self.fix)
        self.f.leave_record(self.fix, self.main, int(time.time()) - 25 * 3600)
        result = self.f.run("refresh", "--if-due", expect=0)
        self.assertEqual(self.main, self.f.head(self.pack))
        self.assertFalse(self.f.record.exists())
        self.assertEqual(1, len(attention(result)), result.stdout)

    def test_help_names_to_and_if_due(self):
        out = self.f.run("help").stdout
        self.assertIn("refresh --to <sha> --item <N>", out)
        self.assertIn("refresh --if-due", out)


if __name__ == "__main__":
    unittest.main()
