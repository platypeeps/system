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
from rebase_landed import Section  # noqa: E402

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
    def test_marks_guard_what_a_run_wrote_and_its_context(self):
        self.assertIsNone(rebase_landed.marks(Section(True, [])))
        # Lines 5-6 added, line 5 replaced: each with three lines a side.
        self.assertEqual([(2, 9)], rebase_landed.marks(Section(False, [(4, 0, 5, 2)])))
        self.assertEqual([(2, 8)], rebase_landed.marks(Section(False, [(5, 3, 5, 1)])))
        # Lines deleted after line 4: the three lines each side of the place.
        self.assertEqual([(2, 7)], rebase_landed.marks(Section(False, [(5, 2, 4, 0)])))
        # The mark reaches past the start of the file.
        self.assertEqual([(-2, 5)], rebase_landed.marks(Section(False, [(0, 0, 1, 2)])))

    def test_a_later_change_in_a_mark_ends_the_proof(self):
        held = [(7, 15)]    # lines 10-12 written, three lines a side
        for hunk in (
                (10, 1, 10, 1), (12, 1, 12, 0), (5, 3, 5, 1), (15, 4, 15, 4),
                (7, 1, 7, 1),                      # the first context line
                (1, 10 ** 9, 1, 0),                # the whole file deleted
                (10, 0, 11, 1), (11, 0, 12, 5),    # lines inserted inside
                (9, 0, 10, 1), (12, 0, 13, 1),     # a header put just above, just below
                (7, 0, 8, 1), (14, 0, 15, 1)):     # inserted between two context lines
            with self.subTest(hunk=hunk):
                self.assertIsNone(rebase_landed.step(held, Section(False, [hunk])))

    def test_a_changed_mode_or_a_section_without_hunks_ends_the_proof(self):
        held = [(7, 15)]
        self.assertIsNone(rebase_landed.step(held, Section(True, [(1, 1, 1, 1)])))
        self.assertIsNone(rebase_landed.step(held, Section(False, [])))

    def test_a_later_change_past_the_context_only_moves_the_marks(self):
        held = [(7, 15), (20, 25)]
        for hunks, want in (
                ([(6, 1, 6, 1)], [(7, 15), (20, 25)]),          # the line above, replaced
                ([(6, 0, 7, 3)], [(10, 18), (23, 28)]),         # inserted just above
                ([(15, 0, 16, 2)], [(7, 15), (22, 27)]),        # inserted just below the first
                ([(16, 1, 16, 1)], [(7, 15), (20, 25)]),        # the line below, replaced
                ([(1, 4, 1, 0)], [(3, 11), (16, 21)]),          # lines deleted far above
                ([(17, 2, 17, 5), (30, 1, 33, 1)], [(7, 15), (23, 28)]),
                ([(25, 0, 26, 9)], [(7, 15), (20, 25)])):       # below everything
            with self.subTest(hunks=hunks):
                self.assertEqual(want, rebase_landed.step(held, Section(False, hunks)))

    def test_every_one_hunk_edit_touches_or_moves_never_both(self):
        # Property: over every one-hunk edit of a 16-line file, a hunk that
        # changes a marked line or parts two of them ends the proof; any
        # other leaves the mark where a line-by-line replay puts it.
        first, last = 5, 11
        for start in range(0, 17):
            for count in range(0, 4):
                for added in range(0, 4):
                    if count == 0 and added == 0 or start + count > 17 or (count and start == 0):
                        continue
                    old = list(range(1, 17))
                    cut = start if count == 0 else start - 1
                    new = old[:cut] + [None] * added + old[cut + count:]
                    whole = (all(line in new for line in range(first, last + 1))
                             and new.index(last) - new.index(first) == last - first)
                    got = rebase_landed.step([(first, last)], Section(False, [(start, count, start, added)]))
                    with self.subTest(hunk=(start, count, added)):
                        if whole:
                            self.assertEqual([(new.index(first) + 1, new.index(last) + 1)], got)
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
