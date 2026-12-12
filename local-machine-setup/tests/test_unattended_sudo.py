"""Unattended sudo on every managed machine (sd:6312).

The weekly upgrade reads the admin password from a login-Keychain item
through sudo-askpass.sh, for the casks that need sudo (sd:6927); the
upgrade cases are in test_upgrade_steps. A tracked sudoers example names the
known repair commands. The operator creates the item and installs the
drop-in on each machine; doctor says on each machine whether both are there.

`security` is a stub here: no case reads a real Keychain. The drop-in's
firewall lines follow this machine's brew prefix (sd:6475): /opt/homebrew
on Apple silicon, /usr/local on Intel. Tailscale restarts through launchd,
not a root brew (sd:13549). `sudo` and `brew` are stubs too.
"""

import pathlib
import re
import subprocess
import tempfile
import unittest

from tests import fixture_config
from tests.test_profile_prefs import Case, write_exec

FOLDER = pathlib.Path(__file__).resolve().parent.parent
ASKPASS = FOLDER / "sudo-askpass.sh"
SUDOERS = FOLDER / "machine-setup-repairs.sudoers.example"

# `security` with the item when STUB_KEYCHAIN is set, exit 44 without it, or
# SECURITY_RC. `-w` prints the password.
SECURITY_STUB = r"""#!/bin/sh
echo "security $*" >> "$CALL_LOG"
[ -z "$SECURITY_RC" ] || exit "$SECURITY_RC"
[ -n "$STUB_KEYCHAIN" ] || exit 44
case " $* " in *" -w "*) echo "$STUB_KEYCHAIN" ;; esac
exit 0
"""

# `sudo -n -l` prints SUDO_LIST, sudo's listing of this user's rules, or exits
# SUDO_RC; `brew --prefix` prints BREW_PREFIX. Every other call fails.
SUDO_STUB = r"""#!/bin/sh
echo "sudo $*" >> "$CALL_LOG"
[ "$*" = "-n -l" ] || exit 1
[ -z "$SUDO_RC" ] || exit "$SUDO_RC"
printf '%s\n' "User example may run the following commands on example:" "$SUDO_LIST"
"""
BREW_STUB = r"""#!/bin/sh
echo "brew $*" >> "$CALL_LOG"
[ "$*" = --prefix ] && [ -n "$BREW_PREFIX" ] && echo "$BREW_PREFIX"
"""
RESTART = "services restart tailscale"
#: The restarts the brew stage runs, one per brew label (sd:13549).
KICKS = [f"/bin/launchctl kickstart -k system/{label}"
         for label in ("sh.brew.tailscale", "homebrew.mxcl.tailscale")]
KICK_RULES = "".join(f"    (root) NOPASSWD: {k}\n" for k in KICKS)
#: The TERM local-fseventsd sends through sudo (sd:8579).
TERM = "/usr/bin/pkill -TERM -x fseventsd"


class Doctor(Case):
    def run_doctor(self, keychain="", sudoers=False, prefix="/usr/local",
               rule=f"{KICK_RULES}    (root) NOPASSWD: {TERM}", **extra):
        write_exec(self.stubs / "security-stub", SECURITY_STUB)
        write_exec(self.stubs / "sudo", SUDO_STUB)
        write_exec(self.stubs / "brew", BREW_STUB)
        extra = {"BREW_PREFIX": prefix, "SUDO_LIST": rule, "SUDO_RC": "", **extra}
        drop_in = self.base / "sudoers.d/machine-setup-repairs"
        if sudoers:
            drop_in.parent.mkdir(exist_ok=True)
            drop_in.write_text("# installed\n")
        return self.run_script("doctor", fnm_have="18 20 24", STUB_KEYCHAIN=keychain,
                               MACHINE_SETUP_SECURITY=str(self.stubs / "security-stub"),
                               MACHINE_SETUP_REPAIRS_SUDOERS=str(drop_in), **extra)

    def doctor(self, *args, **kw):
        return self.run_doctor(*args, **kw).stdout

    def test_both_present_are_ok(self):
        out = self.doctor(keychain="example-password", sudoers=True)
        self.assertIn("  ok      Keychain item machine-setup-sudo (sudo askpass)", out)
        self.assertIn("  ok      repair sudoers drop-in ", out)
        self.assertNotIn("example-password", out)
        self.assertNotIn(" -w", self.call_log.read_text())

    def test_a_drop_in_with_only_the_brew_restart_is_a_finding(self):
        """sd:13549: the restart is a launchd kickstart now; a drop-in
        installed before it allows only the root brew, so the repair asks
        for a password, and its brew line is one to drop."""
        out = self.doctor(keychain="example-password", sudoers=True,
                          rule=f"    (root) NOPASSWD: /usr/local/bin/brew {RESTART}\n"
                               f"    (root) NOPASSWD: {TERM}")
        self.assertRegex(out, r"  WARN    repair sudoers drop-in \S+machine-setup-repairs does not "
                              rf"allow {KICKS[0]}, {KICKS[1]} without a password — add its lines "
                              r"from \S+machine-setup-repairs\.sudoers\.example: "
                              r"sudo visudo -f \S+machine-setup-repairs\n")
        self.assertRegex(out, r"  WARN    repair sudoers drop-in \S+ allows brew services restart "
                              r"tailscale, a root brew the restart takes only while no kickstart "
                              r"line is there — drop that line once both are: sudo visudo")
        self.assertNotRegex(out, r"  ok      repair sudoers drop-in \S+machine-setup-repairs\n")

    def test_each_kickstart_line_is_needed(self):
        for kick in KICKS:
            with self.subTest(kick=kick):
                out = self.doctor(keychain="example-password", sudoers=True,
                                  rule=f"    (root) NOPASSWD: {kick}\n    (root) NOPASSWD: {TERM}")
                other = [k for k in KICKS if k != kick][0]
                self.assertIn(f"does not allow {other} without a password", out)
                self.assertNotIn("does not allow /bin/launchctl kickstart -k system/sh.brew.tailscale, ", out)

    def test_the_kickstart_check_needs_no_brew(self):
        out = self.doctor(keychain="example-password", sudoers=True, prefix="")
        self.assertRegex(out, r"  ok      repair sudoers drop-in \S+machine-setup-repairs\n")
        self.assertNotIn("brew --prefix", out)

    def test_the_restart_line_is_dead_with_the_tailscale_app_cask(self):
        """sd:6554, sd:6475: the app's daemon is no brew service, so the
        drop-in's restart line repairs nothing there."""
        (self.profiles / "personal.cask").write_text("tailscale-app\n")
        out = self.doctor(keychain="example-password", sudoers=True)
        self.assertIn(f" allows {KICKS[0]}, {KICKS[1]}, dead with the tailscale-app "
                      "cask — drop that line", out)
        out = self.doctor(keychain="example-password", sudoers=True,
                          rule=f"    (root) NOPASSWD: /sbin/pfctl -sr\n    (root) NOPASSWD: {TERM}")
        self.assertIn("  ok      repair sudoers drop-in ", out)
        self.assertNotIn("does not allow", out)

    def test_a_drop_in_without_the_fseventsd_term_is_a_finding(self):
        """sd:8598: a drop-in installed before sd:8579 has no TERM line, so
        local-fseventsd's repair asks for a password; doctor said ok."""
        out = self.doctor(keychain="example-password", sudoers=True,
                          rule=KICK_RULES)
        self.assertRegex(out, r"  WARN    repair sudoers drop-in \S+machine-setup-repairs does not "
                              rf"allow {TERM} without a password — add its line from "
                              r"\S+machine-setup-repairs\.sudoers\.example: "
                              r"sudo visudo -f \S+machine-setup-repairs\n")
        self.assertIn("  ok      repair sudoers drop-in ", out)

    def test_the_fseventsd_term_present_is_ok(self):
        out = self.doctor(keychain="example-password", sudoers=True)
        self.assertRegex(out, rf"  ok      repair sudoers drop-in \S+ allows {TERM}\n")
        self.assertNotIn("does not allow", out)

    def test_a_term_rule_that_wants_a_password_is_a_finding(self):
        # The listing names the command either way; only NOPASSWD lets an
        # unattended repair run it.
        for rule in (f"    (root) {TERM}", f"    (root) NOPASSWD: {TERM} -v",
                     "    (root) NOPASSWD: /usr/bin/pkill -TERM -x fseventsdx"):
            with self.subTest(rule=rule):
                out = self.doctor(keychain="example-password", sudoers=True,
                                  rule=f"{KICK_RULES}{rule}")
                self.assertIn(f"does not allow {TERM} without a password", out)

    def test_the_term_check_needs_no_brew_and_never_prompts(self):
        # The TERM line names no brew path; every sudo call is -n.
        out = self.doctor(keychain="example-password", sudoers=True, prefix="")
        self.assertRegex(out, rf"  ok      repair sudoers drop-in \S+ allows {TERM}\n")
        sudo_calls = [line for line in self.call_log.read_text().splitlines() if line.startswith("sudo ")]
        self.assertTrue(sudo_calls)
        for call in sudo_calls:
            self.assertTrue(call.startswith("sudo -n "), call)

    def test_doctor_checks_the_command_local_fseventsd_sends(self):
        """The check and the sender name one command: a drifted copy would
        pass doctor while the repair asks for a password."""
        sender = (FOLDER.parent / "local-fseventsd" / "fseventsd.sh").read_text()
        self.assertIn(f'\nTERM_COMMAND="{TERM}"\n', sender)
        self.assertIn(f'\n  ds_term="{TERM}"\n', (FOLDER / "machine-setup.sh").read_text())

    def test_an_unread_listing_says_unknown_for_the_term_too(self):
        out = self.doctor(keychain="example-password", sudoers=True, SUDO_RC="1")
        self.assertRegex(out, r"  WARN    repair sudoers drop-in \S+ unknown: sudo -n -l exited 1\n")
        self.assertNotIn(f"allows {TERM}", out)
        self.assertNotIn("does not allow", out)

    def test_an_unread_sudo_listing_is_unknown_not_ok(self):
        out = self.doctor(keychain="example-password", sudoers=True, SUDO_RC="1")
        self.assertRegex(out, r"  WARN    repair sudoers drop-in \S+ unknown: sudo -n -l exited 1\n")

    def test_each_missing_one_is_a_finding_naming_the_step(self):
        """A missing item or drop-in is a WARN, not a FAIL: the operator's
        step on this machine, spelled out."""
        out = self.doctor()
        self.assertIn("  WARN    no Keychain item machine-setup-sudo — run in a terminal: "
                      'security add-generic-password -a "$(id -un)" -s machine-setup-sudo '
                      "-T /usr/bin/security -w", out)
        self.assertRegex(out, r"  WARN    no repair sudoers drop-in at \S+machine-setup-repairs — "
                              r"run in a terminal: sed ")
        self.assertNotIn("FAIL    no Keychain", out)

    def test_the_missing_drop_in_names_the_command_to_paste(self):
        """sd:8607: the line is the step, so it carries the whole command,
        not a pointer to the README. It names this machine's drop-in path
        and the tracked example, and leaves $(id -un) and $(brew --prefix)
        for the shell the operator pastes it into."""
        drop_in = self.base / "sudoers.d/machine-setup-repairs"
        example = self.folder / "machine-setup-repairs.sudoers.example"
        out = self.doctor()
        self.assertIn(
            f"  WARN    no repair sudoers drop-in at {drop_in} — run in a terminal: "
            'sed -e "s/change-me/$(id -un)/" -e "s|HOMEBREW_PREFIX|$(brew --prefix)|" '
            f"{example} > /tmp/machine-setup-repairs"
            " && sudo visudo -cf /tmp/machine-setup-repairs"
            f" && sudo install -m 440 -o root -g wheel /tmp/machine-setup-repairs {drop_in}",
            out)
        self.assertTrue(example.is_file(), f"the line names {example}, which is not a file")
        self.assertTrue(SUDOERS.is_file(), f"{SUDOERS} is the tracked example it copies")
        self.assertNotIn("(README: Unattended sudo)", out)

    def test_doctor_asks_for_no_cask_list(self):
        """sd:6927: the casks that need sudo come from brew info, so the
        hand list is optional and doctor says nothing about it."""
        for casks in ("", "change-me", "zoom"):
            with self.subTest(casks=casks):
                result = self.run_doctor(keychain="example-password", MACHINE_SETUP_SUDO_CASKS=casks)
                self.assertIn("  ok      Keychain item machine-setup-sudo (sudo askpass)", result.stdout)
                self.assertNotIn("MACHINE_SETUP_SUDO_CASKS", result.stdout)

    def test_a_keychain_that_does_not_answer_is_unknown_not_missing(self):
        out = self.doctor(SECURITY_RC="51")
        self.assertIn("  WARN    Keychain item machine-setup-sudo unknown: security exited 51", out)
        self.assertNotIn("no Keychain item", out)


class DeferredCommands(unittest.TestCase):
    """Every deferred line is a command the operator can paste (sd:8609).

    `report_deferred` prints the DEFERRED lines verbatim under "Run these,
    then re-run:", so a line of prose there is a step nobody can take. The
    case enumerates the `sudo_run` call sites from the script, not from a
    list kept here, so a prose line added later fails too.
    """

    # `sudo_run "<shown>" <command...>`, with the shown string on the same
    # line as the call. A call whose shown string is not a literal would
    # read as no call site at all, so the count is checked below.
    CALL = re.compile(r'^\s*sudo_run "((?:[^"\\]|\\.)*)"', re.M)

    def setUp(self):
        self.source = (FOLDER / "machine-setup.sh").read_text()

    def test_every_sudo_run_shows_a_command_not_prose(self):
        sites = [(self.source[:m.start()].count("\n") + 1, m.group(1))
                 for m in self.CALL.finditer(self.source)]
        self.assertGreaterEqual(len(sites), 13, f"found only {len(sites)} sudo_run call sites")
        prose = [f"machine-setup.sh:{line}: {shown}" for line, shown in sites
                 if not shown.startswith("sudo ")]
        self.assertEqual([], prose, "each of these DEFER lines needs a command to paste")

    def test_no_shown_command_trails_an_explanation(self):
        """A trailing "(why)" rides along into the pasted line, so the
        explanation goes on its own line above the call."""
        trailing = [shown for shown in self.CALL.findall(self.source) if shown.rstrip().endswith(")")
                    and "sh -c" not in shown]
        self.assertEqual([], trailing)

    def test_the_sudo_run_count_matches_the_calls_in_the_script(self):
        """Evidence for the enumeration above: a call whose shown string is
        built in a variable would slip past the pattern, and this fails
        when one appears."""
        calls = len(re.findall(r"^\s*sudo_run ", self.source, re.M))
        self.assertEqual(calls, len(self.CALL.findall(self.source)),
                         "a sudo_run call site shows no literal string")

    def test_every_writer_of_the_deferred_list_is_accounted_for(self):
        """sudo_run is not the only writer, so the class is read from the
        code: sweep_step defers the command it ran, and the Spotlight read
        defers its fix, which can be a Full Disk Access grant with no
        command to paste at all. The Unity module defers the brew stage,
        which downloads the pkg again: the one it fetched is gone
        (sd:10302). A fifth writer fails here and gets the same reading."""
        writers = re.findall(r'^\s*DEFERRED="\$DEFERRED(.*)$', self.source, re.M)
        self.assertEqual(["    $shown",
                          "    sh $DIR/machine-setup.sh update brew --apply",
                          "    $SPOTLIGHT_FIX  (Spotlight exclusions)",
                          "    $*"], writers)


class Askpass(unittest.TestCase):
    def run_askpass(self, *args, keychain="example-password"):
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        stub = tmp / "security"
        write_exec(stub, SECURITY_STUB)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp), "CALL_LOG": str(tmp / "calls.log"),
               "STUB_KEYCHAIN": keychain, "SECURITY_RC": "", "MACHINE_SETUP_SECURITY": str(stub)}
        result = subprocess.run(["sh", str(ASKPASS), *args], env=env, capture_output=True,
                                text=True, stdin=subprocess.DEVNULL, timeout=30)
        calls = (tmp / "calls.log").read_text() if (tmp / "calls.log").exists() else ""
        return result, calls

    def test_the_prompt_gets_the_password_from_the_keychain_item(self):
        result, calls = self.run_askpass("[sudo] password for example:")
        self.assertEqual((result.returncode, result.stdout), (0, "example-password\n"))
        self.assertRegex(calls, r"^security find-generic-password -a \S+ -s machine-setup-sudo -w\n$")

    def test_no_item_prints_nothing_and_fails(self):
        result, _ = self.run_askpass("Password:", keychain="")
        self.assertEqual((result.returncode, result.stdout), (44, ""))

    def test_no_argument_is_usage(self):
        result, calls = self.run_askpass()
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage: sudo-askpass.sh", result.stderr)
        self.assertEqual(calls, "")


class Sudoers(unittest.TestCase):
    def rendered(self, prefix):
        """The drop-in the README's install step writes on a machine whose
        `brew --prefix` is PREFIX, its rules only (sd:6475)."""
        readme = (FOLDER / "REFERENCE.md").read_text()
        step = re.search(r"^ +(sed .+?\n.+? > )/tmp/machine-setup-repairs$", readme, re.M)
        self.assertIsNotNone(step, "REFERENCE.md: no sed step that writes /tmp/machine-setup-repairs")
        tmp = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        write_exec(tmp / "bin/brew", f'#!/bin/sh\n[ "$*" = --prefix ] && echo {prefix}\n')
        write_exec(tmp / "bin/id", '#!/bin/sh\n[ "$*" = -un ] && echo example\n')
        out = tmp / "drop-in"
        subprocess.run(["sh", "-c", step.group(1) + str(out)], cwd=FOLDER, check=True,
                       env={"PATH": f"{tmp / 'bin'}:/usr/bin:/bin"}, timeout=30)
        return [line for line in out.read_text().splitlines()
                if line.strip() and not line.startswith("#")]

    def test_each_rule_is_nopasswd_for_one_exact_command(self):
        """Exact arguments only: an absolute path, its arguments, no
        wildcard; sudoers then allows those arguments and no others."""
        rules = self.rendered("/opt/homebrew")
        self.assertEqual(len(rules), 10, rules)
        # Every rule that names no version takes the exact-arguments check:
        # the two restarts, pfctl, the AutoUpdate write, and the TERM
        # local-fseventsd sends (sd:8579).
        for rule in rules[:4] + rules[9:]:
            self.assertRegex(rule, r"^example ALL=\(root\) NOPASSWD: /\S+( [^*?\[\]\\,:=]+)+$")
        # launchd restarts tailscaled, under either brew label; root runs
        # no brew (sd:13549).
        self.assertEqual(rules[:2], [f"example ALL=(root) NOPASSWD: {k}" for k in KICKS])
        self.assertNotIn("bin/brew", "\n".join(rules))
        self.assertTrue(rules[2].endswith("NOPASSWD: /sbin/pfctl -sr"), rules[2])
        self.assertTrue(rules[3].endswith("NOPASSWD: /usr/bin/defaults write "
                                          "/Library/Preferences/com.apple.commerce "
                                          "AutoUpdate -bool false"), rules[3])
        # Wildcards only in a version, by the operator's rulings: each mosh
        # upgrade is a new folder (sd:6538); python is no longer pinned, so
        # each python@X.Y is a new Python.app (sd:7059).
        fw = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        exe = "/opt/homebrew/Cellar/mosh/*/bin/mosh-server"
        app = "/opt/homebrew/opt/python@*/Frameworks/Python.framework/Versions/*/Resources/Python.app"
        self.assertEqual(rules[4:7], [f"example ALL=(root) NOPASSWD: {fw} --{verb} {exe}"
                                      for verb in ("remove", "add", "unblockapp")])
        self.assertEqual(rules[7:9], [f"example ALL=(root) NOPASSWD: {fw} --{verb} {app}"
                                      for verb in ("add", "unblockapp")])
        # local-fseventsd TERMs a runaway fseventsd; pkill by name, because a
        # pid argument would need a wildcard here and allow any pid (sd:8579).
        self.assertEqual(rules[9:],
                         ["example ALL=(root) NOPASSWD: /usr/bin/pkill -TERM -x fseventsd"])

    def test_the_brew_rules_follow_the_machines_brew_prefix(self):
        """sd:6475: the example named /opt/homebrew, dead on an Intel Mac,
        where brew is /usr/local."""
        self.assertNotIn("/opt/homebrew", SUDOERS.read_text())
        rules = self.rendered("/usr/local")
        self.assertTrue(rules[4].endswith(" /usr/local/Cellar/mosh/*/bin/mosh-server"), rules[4])


class EveryMachine(unittest.TestCase):
    def test_nothing_ties_it_to_the_hub(self):
        """The operator's ruling: every managed machine, satellites too. No
        part of it reads the hub role or SD_HUB_ONLY_AGENTS."""
        text = (FOLDER / "machine-setup.sh").read_text()
        parts = [ASKPASS.read_text(), SUDOERS.read_text()]
        for name in ("sudo_keychain_item", "askpass_upgrade", "doctor_unattended_sudo"):
            body = re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S)
            self.assertIsNotNone(body, name)
            parts.append(body.group(0))
        self.assertIn("askpass_upgrade\n", text)
        self.assertIn("doctor_unattended_sudo\n", text)
        for part in parts:
            self.assertNotRegex(part, r"(?i)hub|SD_HUB_ONLY_AGENTS|is_satellite")

    def test_the_suite_never_reaches_a_real_keychain(self):
        self.assertIn("security", fixture_config.MACHINE_READERS)
        self.assertEqual(subprocess.run([str(fixture_config.NO_KEYCHAIN)]).returncode, 44)


if __name__ == "__main__":
    unittest.main()


class AppStoreAutoUpdate(Case):
    """sd:6958: the App Store installed updates on its own schedule while
    maintenance-nightly installs them; doctor names the remedy."""

    def test_auto_update_on_or_unset_is_a_warning_and_off_is_quiet(self):
        want = "  WARN    App Store auto-update on — run: machine-setup.sh update macos --apply\n"
        for value in ("1", ""):
            with self.subTest(value=value):
                out = self.run_script("doctor", fnm_have="18 20 24", APPSTORE_AUTOUPDATE=value).stdout
                self.assertIn(want, out)
        out = self.run_script("doctor", fnm_have="18 20 24", APPSTORE_AUTOUPDATE="0").stdout
        self.assertNotIn("App Store auto-update", out)
