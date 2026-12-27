"""doctor's brew doctor lines: what is dropped, and what is named (sd:4943).

Homebrew warns on every Intel Mac since September 2026, and no fix clears
it; local-brew-doctor drops it already (sd:4785), through the same filter in
lib/brew_unlinked.sh. Names a tap shares with core, and a rust unlinked
beside rustup, are meant to be so and drop too; each warning left gets its
own line (sd:16074). `brew` is a stub on PATH that prints $BREW_DOCTOR for
`brew doctor` and exits $BREW_DOCTOR_RC; it lists rustup when $RUSTUP is 1.
"""

import unittest

from tests.test_profile_prefs import Case, write_exec

BREW_STUB = r"""#!/bin/sh
echo "brew $*" >> "$CALL_LOG"
[ "$*" = "list --formula rustup" ] && [ "$RUSTUP" = 1 ] && exit 0
[ "$1" = doctor ] || exit 1
printf '%s' "$BREW_DOCTOR"
exit "$BREW_DOCTOR_RC"
"""

# Homebrew's text on an Intel Mac since September 2026, shortened.
INTEL_WARNING = ("Warning: You are using macOS on Intel x86_64.\n"
                 "We do not provide support for this platform.\n\n"
                 "This is a Tier 3 configuration:\n  https://docs.brew.sh/Support-Tiers#tier-3\n\n")

# Homebrew 7's text for names a tap shares with core.
SAME_NAME = ("Warning: The following casks have the same name as core casks:\n  example/tap/one\n\n"
             "Some of these can be resolved with:\n  brew untap example/tap\n\n"
             "Warning: The following formulae have the same name as core formulae:\n  example/tap/two\n\n"
             "Their taps are in use, so you must use these full names throughout Homebrew.\n\n")
UNLINKED = ("Warning: Some kegs in your Cellar are not linked.\n"
            "Formulae that depend on them will fail to build or run.\n\n"
            "Run `brew link` on these:\n  rust\n")


class BrewDoctorLine(Case):
    def doctor(self, output, rc, rustup="1"):
        write_exec(self.stubs / "brew", BREW_STUB)
        return self.run_script("doctor", fnm_have="18 20 24", BREW_DOCTOR=output, BREW_DOCTOR_RC=str(rc),
                               RUSTUP=rustup).stdout

    def test_the_intel_platform_warning_alone_is_clean(self):
        out = self.doctor(INTEL_WARNING, 1)
        self.assertIn("  ok      brew doctor clean", out)
        self.assertNotIn("WARN    brew doctor", out)

    def test_shared_names_and_a_rust_beside_rustup_are_clean(self):
        out = self.doctor(INTEL_WARNING + SAME_NAME + UNLINKED, 1)
        self.assertIn("  ok      brew doctor clean", out)
        self.assertNotIn("WARN    brew doctor", out)

    def test_an_unlinked_rust_without_rustup_still_warns(self):
        out = self.doctor(SAME_NAME + UNLINKED, 1, rustup="0")
        self.assertIn("  WARN    brew doctor: Some kegs in your Cellar are not linked: rust — run: brew doctor\n", out)

    def test_another_unlinked_keg_still_warns_and_is_named(self):
        out = self.doctor(SAME_NAME + UNLINKED + "  other-keg\n\n"
                          "`brew link` cannot be run on these while their conflicts are linked:\n"
                          "  third (conflicts with fourth)\n", 1)
        self.assertIn("  WARN    brew doctor: Some kegs in your Cellar are not linked: "
                      "other-keg, third (conflicts with fourth) — run: brew doctor\n", out)
        self.assertNotIn("same name", out)

    def test_dropping_rust_hides_no_other_keg(self):
        """A capitalized keg, or a blank line before the second list, ended
        the first list, and the warning dropped with rust."""
        blocked = ("`brew link` cannot be run on these while their conflicts are linked:\n"
                   "  third (conflicts with fourth)\n")
        for rest, name in (("  Other-Keg\n", "Other-Keg"), ("\n" + blocked, "third (conflicts with fourth)")):
            with self.subTest(name=name):
                out = self.doctor(UNLINKED + rest, 1)
                self.assertIn(f"  WARN    brew doctor: Some kegs in your Cellar are not linked: {name} — run", out)
                self.assertNotIn("brew doctor clean", out)

    def test_each_warning_left_gets_a_line_with_its_first_names(self):
        paths = "".join(f"  /opt/example/{n}\n" for n in range(7))
        out = self.doctor("Warning: Some installed formulae are deprecated or disabled.\n"
                          "You should find replacements for the following formulae:\n\n  example@1\n\n"
                          "Warning: Broken symlinks were found. Remove them with `brew cleanup`:\n" + paths
                          + "\nThis is a Tier 2 configuration:\n  https://docs.brew.sh/Support-Tiers#tier-2\n", 1)
        self.assertEqual([line for line in out.splitlines() if "WARN    brew doctor" in line], [
            "  WARN    brew doctor: Some installed formulae are deprecated or disabled: example@1 — run: brew doctor",
            "  WARN    brew doctor: Broken symlinks were found. Remove them with `brew cleanup`: "
            + ", ".join(f"/opt/example/{n}" for n in range(5)) + ", ... — run: brew doctor"])

    def test_a_warning_with_no_text_is_not_clean(self):
        out = self.doctor("Warning: \n  example\n", 1)
        self.assertIn("  WARN    brew doctor: unnamed warning: example — run: brew doctor\n", out)

    def test_another_warning_beside_it_still_warns(self):
        out = self.doctor(INTEL_WARNING + "Warning: Some taps are not trusted.\n  example/tap\n", 1)
        self.assertIn("  WARN    brew doctor: Some taps are not trusted: example/tap — run: brew doctor\n", out)

    def test_a_doctor_that_did_not_answer_still_warns(self):
        """A timeout is no answer, even after the platform warning."""
        out = self.doctor(INTEL_WARNING, 124)
        self.assertIn("  WARN    brew doctor failed (exit 124) — run: brew doctor\n", out)


if __name__ == "__main__":
    unittest.main()
