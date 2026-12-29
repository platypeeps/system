"""brew-doctor.sh run: each brew call is bounded, and a call that did not
answer is not read as an answer (sd:3536).

The script runs from a copy beside a copy of lib/; `brew` is a stub on PATH
that answers from BREW_* variables and counts its `doctor` runs.
"""

import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from datetime import date

FOLDER = pathlib.Path(__file__).resolve().parent.parent
LIB = FOLDER.parent / "lib"

# The first doctor run warns of an unlinked keg in Homebrew's text since
# 2026-12-22 (sd:15567), a blank line before the keg list (sd:10699), and exits
# BREW_FIRST_RC; the second prints BREW_RECHECK and exits BREW_RECHECK_RC. The unlinked keg is
# BREW_UNLINKED, example-keg by default; `list` exits BREW_LIST_RC. `info` exits BREW_INFO_RC, or ends
# itself with a TERM when that is "term"; `info --json=v2` prints BREW_INFO_JSON.
BREW_STUB = r"""#!/bin/sh
case "$1" in
  doctor)
    n=$(cat "$COUNT" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$COUNT"
    if [ "$n" -eq 1 ]; then
      printf 'Warning: Some kegs in your Cellar are not linked.\n%s\n\nRun `brew link` on these:\n  %b\n\n' \
        'Formulae that depend on them may fail to build or run.' \
        "${BREW_UNLINKED:-example-keg}" >&2
      [ -z "$BREW_STALE" ] || printf 'Warning: Broken symlinks were found.\n' >&2
      exit "${BREW_FIRST_RC:-1}"
    fi
    printf '%b' "$BREW_RECHECK" >&2
    exit "${BREW_RECHECK_RC:-0}" ;;
  info) if [ "$2" = --json=v2 ]; then printf '%s' "$BREW_INFO_JSON"; exit 0; fi
        [ "$BREW_INFO_RC" != term ] || kill -TERM $$
        exit "${BREW_INFO_RC:-0}" ;;
  link) echo "link $2" >> "$LINKS" ;;
  cleanup) echo "$* [$HOMEBREW_NO_CLEANUP_FORMULAE]" >> "$LINKS"
           echo "autoremove off: $HOMEBREW_NO_AUTOREMOVE" >> "$LINKS" ;;
  list) echo "list $*" >> "$LINKS"; exit "${BREW_LIST_RC:-1}" ;;
esac
exit 0
"""

# Homebrew's text on an Intel Mac since September 2026, shortened.
INTEL_WARNING = ("Warning: You are using macOS on Intel x86_64.\n"
                 "We do not provide support for this platform.\n\n"
                 "This is a Tier 3 configuration:\n  https://docs.brew.sh/Support-Tiers#tier-3\n\n")

class BrewDoctorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="brew-doctor."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "local-brew-doctor").mkdir()
        shutil.copy(FOLDER / "brew-doctor.sh", self.tmp / "local-brew-doctor")
        shutil.copytree(LIB, self.tmp / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        brew = self.bin / "brew"
        brew.write_text(BREW_STUB)
        brew.chmod(0o755)
        lsof = self.bin / "lsof"
        lsof.write_text('#!/bin/sh\n[ -z "$LSOF_FAIL" ] || exit 1\n'
                        'printf "p1\\ng1\\nn%s\\n" "${PYTHON_LSOF:-/sbin/launchd}"\n')
        lsof.chmod(0o755)
        self.links = self.tmp / "links"
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp),
                    "COUNT": str(self.tmp / "count"), "LINKS": str(self.links)}

    def run_doctor(self, **extra):
        return subprocess.run(["sh", str(self.tmp / "local-brew-doctor" / "brew-doctor.sh"), "run"],
                              capture_output=True, text=True, env={**self.env, **extra},
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_each_brew_call_names_itself_in_the_log_not_the_report(self):
        run = self.run_doctor()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("autofix: brew link example-keg", run.stdout)
        self.assertIn("brew doctor: clean after auto-fixes", run.stdout)
        self.assertRegex(run.stderr, r"\[step [\d:]+\] brew doctor \(bound 600s\)")
        self.assertRegex(run.stderr, r"\[step [\d:]+\] brew link example-keg \(bound 300s\)")
        self.assertNotIn("[step ", run.stdout)

    def test_the_cleanup_keeps_a_python_keg_a_process_runs_from(self):
        """sd:14143: this cleanup too would remove a keg the upgrade kept."""
        old = f"{self.tmp}/brew/Cellar/python@3.15/3.15.2/Python"
        run = self.run_doctor(BREW_STALE="1", PYTHON_LSOF=old)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("cleanup --prune=all [python@3.15]", self.links.read_text().splitlines())
        # sd:16326: no autoremove either.
        self.assertIn("autoremove off: 1", self.links.read_text().splitlines())

    def test_an_unknown_python_user_skips_the_cleanup(self):
        run = self.run_doctor(BREW_STALE="1", LSOF_FAIL="1")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("cleanup", self.links.read_text())
        self.assertNotIn("autofix: brew cleanup", run.stdout)
        self.assertIn("SKIP    brew cleanup: lsof did not say", run.stdout)

    def test_a_recheck_that_fails_without_a_warning_is_not_clean(self):
        """A timed-out re-check printed 'clean after auto-fixes'."""
        run = self.run_doctor(BREW_RECHECK="Error: cannot read the Cellar\n", BREW_RECHECK_RC="124")
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertNotIn("clean", run.stdout)
        self.assertIn("brew doctor re-check FAILED (exit 124)", run.stderr)

    def test_a_doctor_run_cut_off_after_a_warning_fixes_nothing(self):
        """A partial warning before a timeout is no answer to act on."""
        run = self.run_doctor(BREW_FIRST_RC="124")
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("brew doctor FAILED (exit 124)", run.stderr)
        self.assertFalse(self.links.exists())
        pathlib.Path(self.env["COUNT"]).unlink()
        recheck = self.run_doctor(BREW_RECHECK="Warning: partial\n", BREW_RECHECK_RC="124")
        self.assertEqual(recheck.returncode, 1, recheck.stdout + recheck.stderr)
        self.assertIn("brew doctor re-check FAILED (exit 124)", recheck.stderr)

    def test_the_intel_platform_warning_alone_is_clean(self):
        """Homebrew warns every night on an Intel Mac; no fix clears it (sd:4785)."""
        run = self.run_doctor(BREW_RECHECK=INTEL_WARNING, BREW_RECHECK_RC="1")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("brew doctor: clean after auto-fixes", run.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", run.stdout)

    def test_the_intel_platform_warning_leaves_other_warnings_reported(self):
        run = self.run_doctor(BREW_RECHECK=INTEL_WARNING + "Warning: Some taps are not trusted.\n  example/tap\n",
                              BREW_RECHECK_RC="1")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("SD_REPORT_ATTENTION: brew doctor on", run.stdout)
        self.assertIn("Some taps are not trusted.", run.stdout)
        self.assertNotIn("Intel", run.stdout)

    def test_a_keg_whose_info_did_not_answer_is_not_called_an_orphan(self):
        run = self.run_doctor(BREW_INFO_RC="term")
        self.assertIn("skip: brew info example-keg did not answer (exit 143)", run.stdout)
        self.assertNotIn("orphan", run.stdout)
        self.assertFalse(self.links.exists())

    def test_a_deprecation_disabled_months_away_is_not_reported(self):
        """icu4c@78 and node@22 alerted nightly a year before their disable date (sd:6795)."""
        soon = date.today().isoformat()
        info = {"formulae": [{"name": "far-formula", "disabled": False, "disable_date": "2099-01-01"},
                             {"name": "near-formula", "disabled": False, "disable_date": soon},
                             {"name": "gone-formula", "disabled": True, "disable_date": "2099-01-01"}],
                "casks": [{"token": "far-cask", "disabled": False, "disable_date": "2099-01-01"}]}
        recheck = ("Warning: Some installed formulae are deprecated or disabled.\n"
                   "You should find replacements for the following formulae:\n"
                   "  far-formula\n  near-formula\n  gone-formula\n\n"
                   "Warning: Some installed casks are deprecated or disabled.\n"
                   "You should find replacements for the following casks:\n  far-cask\n\n")
        run = self.run_doctor(BREW_RECHECK=recheck, BREW_RECHECK_RC="1", BREW_INFO_JSON=json.dumps(info))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("formulae are deprecated or disabled.: near-formula", run.stdout)
        self.assertIn("formulae are deprecated or disabled.: gone-formula", run.stdout)
        self.assertNotIn("far-formula", run.stdout)
        self.assertNotIn("casks are deprecated", run.stdout)

    def test_only_distant_deprecations_are_clean(self):
        info = {"formulae": [{"name": "far-formula", "disabled": False, "disable_date": "2099-01-01"}], "casks": []}
        recheck = ("Warning: Some installed formulae are deprecated or disabled.\n"
                   "You should find replacements for the following formulae:\n  far-formula\n")
        run = self.run_doctor(BREW_RECHECK=recheck, BREW_RECHECK_RC="1", BREW_INFO_JSON=json.dumps(info))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("brew doctor: clean after auto-fixes", run.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", run.stdout)

    def test_a_deprecation_whose_info_did_not_answer_stays_reported(self):
        recheck = ("Warning: Some installed formulae are deprecated or disabled.\n"
                   "You should find replacements for the following formulae:\n  far-formula\n")
        run = self.run_doctor(BREW_RECHECK=recheck, BREW_RECHECK_RC="1", BREW_INFO_JSON="not json")
        self.assertIn("formulae are deprecated or disabled.: far-formula", run.stdout)

    def test_rust_unlinked_beside_rustup_is_on_purpose(self):
        """machine-setup unlinks a rust omlx needs; the nightly relinked
        and reported it (sd:10334)."""
        run = self.run_doctor(BREW_UNLINKED="rust", BREW_LIST_RC="0")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("brew doctor: clean", run.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", run.stdout)
        self.assertNotIn("link rust", self.links.read_text())

    def test_support_tier_footer_is_no_keg(self):
        """Homebrew ends with a support-tier URL; the lane review saw it
        read as a second keg, so the rust warning stayed (sd:10699)."""
        footer = "\\n\\nThis is a Tier 2 configuration:\\n  https://docs.brew.sh/Support-Tiers#tier-2"
        run = self.run_doctor(BREW_UNLINKED="rust" + footer, BREW_LIST_RC="0")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("brew doctor: clean", run.stdout)
        self.assertNotIn("https", run.stdout)
        self.assertEqual(self.lib_call("st_unlinked_kegs",
                                       "Warning: You have unlinked kegs in your Cellar.\n\n"
                                       "Run `brew link` on these:\n  example-keg\n\n"
                                       "This is a Tier 2 configuration:\n"
                                       "  https://docs.brew.sh/Support-Tiers#tier-2\n"), "example-keg\n")

    def lib_call(self, call, text):
        doctor = self.tmp / "doctor"
        doctor.write_text(text)
        return subprocess.run(["sh", "-c", f'. "{LIB}/brew_unlinked.sh"; {call} "$1"', "sh", str(doctor)],
                              capture_output=True, text=True, timeout=30).stdout

    def drop_keg(self, text):
        return self.lib_call("st_drop_unlinked_keg rust", text)

    def test_dropped_last_warning_takes_the_footer_with_it(self):
        """The footer after a dropped last warning read as the text of the
        warning before it in the report (sd:10734)."""
        other = "Warning: Some other finding.\n  example-path\n\n"
        footer = "This is a Tier 2 configuration:\n  https://docs.brew.sh/Support-Tiers#tier-2\n"
        unlinked = "Warning: You have unlinked kegs in your Cellar.\n\nRun `brew link` on these:\n  rust\n\n"
        self.assertEqual(self.drop_keg(other + unlinked + footer), other)
        kept = "Warning: You have unlinked kegs in your Cellar.\n\nRun `brew link` on these:\n  other-keg\n\n"
        self.assertEqual(self.drop_keg(other + unlinked.replace("  rust\n", "  rust\n  other-keg\n") + footer),
                         other + kept + footer)
        self.assertEqual(self.drop_keg(unlinked + other + footer), other + footer)

    def test_an_older_homebrew_heading_still_lists_and_drops_its_kegs(self):
        """A machine that has not updated prints the heading from before
        2026-12-22 (sd:15567)."""
        old = "Warning: You have unlinked kegs in your Cellar.\n\nRun `brew link` on these:\n  rust\n"
        for text in (old, old.replace("You have unlinked kegs in your Cellar.",
                                      "Some kegs in your Cellar are not linked.")):
            with self.subTest(heading=text.splitlines()[0]):
                self.assertEqual(self.drop_keg(text), "")
                self.assertEqual(self.lib_call("st_unlinked_kegs", text), "rust\n")

    def test_a_dropped_keg_leaves_the_kegs_brew_cannot_link(self):
        """Homebrew lists a keg whose conflict is linked under a second
        heading; dropping the one linkable keg dropped it too (sd:15567)."""
        head = "Warning: Some kegs in your Cellar are not linked.\n\n"
        blocked = ("`brew link` cannot be run on these while their conflicts are linked:\n"
                   "  example-keg (conflicts with other-keg)\n\n")
        self.assertEqual(self.drop_keg(head + "Run `brew link` on these:\n  rust\n" + blocked), head + blocked)
        self.assertEqual(self.drop_keg(head + blocked), head + blocked)
        self.assertEqual(self.lib_call("st_unlinked_kegs", head + blocked), "")

    def test_a_capitalized_keg_or_a_blank_line_ends_no_list(self):
        head = "Warning: Some kegs in your Cellar are not linked.\n\n"
        run = "Run `brew link` on these:\n"
        blocked = ("`brew link` cannot be run on these while their conflicts are linked:\n"
                   "  example-keg (conflicts with other-keg)\n")
        self.assertEqual(self.lib_call("st_unlinked_kegs", head + run + "  Other-Keg\n  rust\n"), "Other-Keg\nrust\n")
        self.assertEqual(self.drop_keg(head + run + "  rust\n  Other-Keg\n"), head + run + "  Other-Keg\n")
        self.assertEqual(self.drop_keg(head + run + "  rust\n\n" + blocked), head + blocked)

    def test_rust_on_purpose_leaves_other_unlinked_kegs_reported(self):
        recheck = ("Warning: Some kegs in your Cellar are not linked.\n"
                   "Run `brew link` on these:\n  rust\n  other-keg\n\n")
        run = self.run_doctor(BREW_UNLINKED="rust\n  other-keg", BREW_LIST_RC="0",
                              BREW_RECHECK=recheck, BREW_RECHECK_RC="1")
        self.assertIn("are not linked.: other-keg", run.stdout)
        self.assertNotIn("not linked.: rust", run.stdout)
        self.assertNotIn("link rust", self.links.read_text())

    def test_rust_unlinked_without_rustup_is_linked(self):
        for rc in ("1", "124"):
            with self.subTest(list_rc=rc):
                pathlib.Path(self.env["COUNT"]).unlink(missing_ok=True)
                self.links.unlink(missing_ok=True)
                run = self.run_doctor(BREW_UNLINKED="rust", BREW_LIST_RC=rc)
                self.assertIn("autofix: brew link rust", run.stdout)


if __name__ == "__main__":
    unittest.main()
