"""rebase_landed.py: the exact rules behind hygiene's rebase-merge proof
(sd:14702). `test_hygiene.py` runs it through `repo-sync.sh hygiene` on real
repositories; these cases pin its parser and its line rules alone.

Every case is NEW: written with the helper, after `git apply -R` matched a
reverted edit in another section (sd:14702 review round 2).
"""

import pathlib
import sys
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
import rebase_landed  # noqa: E402
from rebase_landed import Marks, Section  # noqa: E402

A, B = b"a" * 40, b"b" * 40


class Parse(unittest.TestCase):
    def test_commits_split_on_headers_and_drop_index_lines(self):
        out = (b"commit " + A + b" " + B + b"\n\ndiff --git a/f b/f\nindex 1..2 100644\n"
               b"--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\ncommit " + B + b" \n")
        first, second = rebase_landed.commits(out)
        self.assertEqual((A, [B]), (first.sha, first.parents))
        self.assertEqual([b"diff --git a/f b/f", b"--- a/f", b"+++ b/f", b"@@ -1 +1 @@", b"-x", b"+y"],
                         first.lines)
        self.assertEqual((B, [], []), tuple(second))

    def test_a_patch_line_that_looks_like_a_header_stays_a_patch_line(self):
        out = b"commit " + A + b"\n\ndiff --git a/f b/f\n@@ -0,0 +1 @@\n+commit " + B + b"\n+index 1\n"
        (only,) = rebase_landed.commits(out)
        self.assertEqual([b"+commit " + B, b"+index 1"], only.lines[-2:])

    def test_output_that_starts_without_a_commit_is_refused(self):
        with self.assertRaises(ValueError):
            rebase_landed.commits(b"diff --git a/f b/f\n")

    def test_sections_read_hunks_modes_and_files_without_hunks(self):
        files = rebase_landed.sections([
            b"diff --git a/f b/f", b"@@ -2 +2,3 @@ name", b"-x", b"+@@ -9 +9 @@", b"@@ -7,0 +10 @@",
            b"diff --git a/run b/run", b"old mode 100755", b"new mode 100644",
            b"diff --git a/bin b/bin", b"GIT binary patch", b"literal 3", b""])
        self.assertEqual(Section(False, [(2, 1, 2, 3), (7, 0, 10, 1)]), files[b"diff --git a/f b/f"])
        self.assertEqual(Section(True, []), files[b"diff --git a/run b/run"])
        self.assertEqual(Section(False, []), files[b"diff --git a/bin b/bin"])

    def test_a_hunk_header_it_cannot_read_is_refused(self):
        # Extreme and malformed counts: each parses to its number or raises,
        # and a raise ends the proof (exit 1), never a match.
        big = str(10 ** 30).encode()
        files = rebase_landed.sections([b"diff --git a/f b/f", b"@@ -" + big + b",0 +0,0 @@"])
        self.assertEqual([(10 ** 30, 0, 0, 0)], files[b"diff --git a/f b/f"].hunks)
        for bad in (b"@@ -1,x +1 @@", b"@@ -1 @@", b"@@ --1 +1 @@", b"@@ -1.5 +1 @@", b"@@ -1 +1e3 @@",
                    b"@@ - +1 @@", b"@@ -\xd9\xa1 +1 @@"):
            with self.subTest(header=bad), self.assertRaises(ValueError):
                rebase_landed.sections([b"diff --git a/f b/f", bad])
        with self.assertRaises(ValueError):
            rebase_landed.sections([b"@@ -1 +1 @@"])
        with self.assertRaises(ValueError):
            rebase_landed.sections([b"diff --git a/f b/f", b"diff --git a/f b/f"])

    def test_a_usage_error_or_a_failed_git_exits_1(self):
        self.assertEqual(1, rebase_landed.main(["rebase_landed.py"]))
        missing = str(FOLDER / "no-such-repository")
        self.assertEqual(1, rebase_landed.main(["rebase_landed.py", missing, "a", "b", "c"]))


class Lines(unittest.TestCase):
    def test_marks_name_what_a_run_wrote(self):
        self.assertIsNone(rebase_landed.marks(Section(True, [])))
        # A pure addition marks its lines; a replacement its lines and the
        # places beside them; a pure deletion the place it left.
        self.assertEqual(Marks([(5, 6)], []), rebase_landed.marks(Section(False, [(4, 0, 5, 2)])))
        self.assertEqual(Marks([(5, 5)], [4, 5]), rebase_landed.marks(Section(False, [(5, 3, 5, 1)])))
        self.assertEqual(Marks([], [4]), rebase_landed.marks(Section(False, [(5, 2, 4, 0)])))

    def test_a_later_change_that_touches_a_mark_ends_the_proof(self):
        span = Marks([(10, 12)], [])
        gap = Marks([], [10])
        both = Marks([(10, 10)], [9, 10])
        for held, hunk in (
                (span, (10, 1, 10, 1)), (span, (12, 1, 12, 0)), (span, (8, 3, 8, 1)), (span, (12, 4, 12, 4)),
                (span, (1, 10 ** 9, 1, 0)),        # the whole file deleted
                (span, (10, 0, 11, 1)), (span, (11, 0, 12, 5)),   # lines inserted inside
                (gap, (10, 0, 11, 2)),             # the deleted lines put back
                (gap, (10, 1, 10, 1)), (gap, (11, 1, 11, 1)), (gap, (9, 2, 9, 0)),
                (both, (9, 0, 10, 1)), (both, (10, 0, 11, 1)), (both, (9, 1, 9, 1)), (both, (11, 1, 11, 1))):
            with self.subTest(held=held, hunk=hunk):
                self.assertIsNone(rebase_landed.step(held, Section(False, [hunk])))

    def test_a_changed_mode_or_a_section_without_hunks_ends_the_proof(self):
        held = Marks([(10, 12)], [])
        self.assertIsNone(rebase_landed.step(held, Section(True, [(1, 1, 1, 1)])))
        self.assertIsNone(rebase_landed.step(held, Section(False, [])))

    def test_a_later_change_elsewhere_only_moves_the_marks(self):
        held = Marks([(10, 12)], [20])
        for hunks, want in (
                ([(9, 1, 9, 1)], Marks([(10, 12)], [20])),      # the line above, replaced
                ([(9, 0, 10, 3)], Marks([(13, 15)], [23])),     # inserted just above
                ([(12, 0, 13, 2)], Marks([(10, 12)], [22])),    # inserted just below the span
                ([(13, 1, 13, 1)], Marks([(10, 12)], [20])),    # the line below, replaced
                ([(1, 4, 1, 0)], Marks([(6, 8)], [16])),        # lines deleted far above
                ([(15, 2, 15, 5), (30, 1, 33, 1)], Marks([(10, 12)], [23])),
                ([(22, 0, 23, 9)], Marks([(10, 12)], [20]))):   # below everything
            with self.subTest(hunks=hunks):
                self.assertEqual(want, rebase_landed.step(held, Section(False, hunks)))

    def test_every_single_line_edit_touches_or_moves_never_both(self):
        # Property: over every one-hunk edit of a 12-line file, a hunk that
        # overlaps the span ends the proof; any other leaves the span's
        # lines where a line-by-line replay puts them.
        span = (5, 7)
        for start in range(0, 13):
            for count in range(0, 4):
                for added in range(0, 4):
                    if count == 0 and added == 0 or start + count > 13 or (count and start == 0):
                        continue
                    hunk = (start, count, start, added)
                    old = list(range(1, 13))
                    cut = start if count == 0 else start - 1
                    new = old[:cut] + [None] * added + old[cut + count:]
                    kept = all(line in new for line in range(span[0], span[1] + 1))
                    whole = kept and new.index(span[1]) - new.index(span[0]) == span[1] - span[0]
                    got = rebase_landed.step(Marks([span], []), Section(False, [hunk]))
                    with self.subTest(hunk=hunk):
                        if whole:
                            self.assertEqual(Marks([(new.index(span[0]) + 1, new.index(span[1]) + 1)], []), got)
                        else:
                            self.assertIsNone(got)


class Run(unittest.TestCase):
    def commit(self, sha, parents, key):
        return rebase_landed.Commit(sha, parents, [key])

    def test_a_run_is_one_parent_each_in_the_branch_order(self):
        c, d = b"c" * 40, b"d" * 40
        on_main = {A: self.commit(A, [B], b"two"), B: self.commit(B, [c], b"one"),
                   c: self.commit(c, [d], b"other")}
        self.assertEqual(c, rebase_landed.run_base(on_main, A, [b"one", b"two"]))
        self.assertIsNone(rebase_landed.run_base(on_main, A, [b"two", b"one"]))
        self.assertIsNone(rebase_landed.run_base(on_main, A, [b"zero", b"one", b"two"]))
        self.assertIsNone(rebase_landed.run_base(on_main, d, [b"one"]))
        merge = {A: self.commit(A, [B, c], b"two")}
        self.assertIsNone(rebase_landed.run_base(merge, A, [b"two"]))
        root = {A: self.commit(A, [], b"two")}
        self.assertIsNone(rebase_landed.run_base(root, A, [b"two"]))


if __name__ == "__main__":
    unittest.main()
