"""Unit tests for the claude target's machine section (sd:14787)."""

import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "machine_section", Path(__file__).resolve().parent.parent / "machine_section.py")
assert SPEC and SPEC.loader
ms = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ms)

BLOCK = ms.BEGIN + b"\nrules\n" + ms.END


class State(unittest.TestCase):
    def test_each_state(self):
        here = BLOCK + b"\n\n# Machine\n\nrule\n"
        cases = [
            (BLOCK + b"\n", None, None, "none"),
            (b"", None, None, "none"),
            (here, None, None, "unsaved"),
            (here, b"# Machine\n\nrule", None, "current"),
            (here.replace(b"\n", b"\r\n"), b"# Machine\r\n\r\nrule\r\n", None, "current"),
            (BLOCK + b"\n", b"# Machine\n", None, "stale"),
            (b"", b"# Machine\n", None, "stale"),
            (BLOCK + b"\n", b"# Machine\n", ms.digest(b"# Machine"), "edited"),
            (here, b"other\n", ms.digest(b"# Machine\n\nrule"), "stale"),
            (here, b"other\n", None, "edited"),
            (here, b"other\n", ms.digest(b"before"), "edited"),
            (BLOCK + "\n\n# Mäschine ✓\n".encode(), "# Mäschine ✓".encode(), None, "current"),
        ]
        for content, host, record, want in cases:
            with self.subTest(content=content[-30:], host=host, want=want):
                self.assertEqual(want, ms.state(content, host, record))

    def test_bad_markers_are_refused(self):
        for content in (BLOCK + b"\n" + ms.END + b"\n", ms.BEGIN + BLOCK + b"\nx\n",
                        ms.END + b"\n" + ms.BEGIN + b"\nx\n", ms.END + b"\nx\n"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                ms.state(content, b"x", None)

    def test_place_keeps_the_block_and_replaces_the_text_below(self):
        above = b"# Above\n\n" + BLOCK
        self.assertEqual(above + b"\n\nnew\n", ms.place(above + b"\n\nold\n", b"\n\nnew"))
        self.assertEqual(above + b"\n", ms.place(above + b"\n\nold\n", b"\n"))
        self.assertEqual(above + b"\n\n" + b"x" * 100000 + b"\n", ms.place(above, b"x" * 100000))


if __name__ == "__main__":
    unittest.main()
