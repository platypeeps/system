"""The brew stage: taps, formulae and casks, and no pins (sd:7059).

No python is pinned. sd:6463 pinned the one sd-serve runs: each upgrade is
a new Python.app, which the application firewall blocked, so sd-serve
admitted no satellite. The operator ruled no pins on any machine; the
stage allows a blocked Python.app again instead, through the repair
drop-in's sudo -n. Any pin an older stage made (python@*, opencode, codex)
is removed (sd:6433).

sd-serve may run its own uv python instead (sd:6492): the sd stage installs it
outside Homebrew, and its plist's PATH starts with it.

The script runs from a copy of this folder under a temporary root; `brew` is
a stub that logs each install and pin in a file, `python3` a stub that
reports $PY_PREFIX as its install path, and the firewall tool a stub that prints $FW_LIST.
"""

import os
import pathlib
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tests import fixture_config
from tests.fixture_config import STALL, STALL_BOUND

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"

# $PYTHONS are installed (three by default), plus $FORMULAE. `pin`,
# `install` and a bare `upgrade` record into $PINS; `list --pinned` reads it, and `unpin` logs
# into $PINS.unpin and drops the pin.
# `info --json=v2 --formula NAMES` reports each NAME installed as INSTALLED
# when $ALIASES holds NAME=INSTALLED, installed with a build option when
# $OPTIONS names it, else not installed; INFO_RC fails it, and INFO_JSON
# replaces its answer.
# $LEAVES is what `leaves --installed-on-request` prints. With
# INSTALLS_STICK, `list --formula` also lists each formula installed.
# As brew does, `uses --installed rust` prints the dependents installed
# kegs record ($RUST_USERS), and with --include-build the ones formulae
# declare instead ($RUST_DECLARED_USERS $RUST_BUILD_USERS), not the kegs'.
# USES_RC fails both, USES_BUILD_RC the second.
# INSTALL_RC fails an install after logging it, UNINSTALL_RC an uninstall; with INFO_RC_AFTER_INSTALL,
# brew info fails once an install was tried.
# `install --dry-run --formula NAME` would install NAME and $DEPS, or fails with
# DRY_RC; `info --formula NAMES` heads each `(bottled)` unless $UNBOTTLED
# names it (sd:7103); it would also upgrade $DEPS_UPGRADE.
# DRY_BROKEN names a dependent the dry run would reinstall from source for
# broken linkage.
# `linkage --test` prints $LINKAGE and exits LINKAGE_RC.
# With $CALLS, each call is logged there with its auto-update and dependents
# check switches, and an
# install sleeps INSTALL_SLEEP seconds, then logs `done`.
BREW_STUB = "#!/bin/sh\n" + STALL + r"""[ -z "$CALLS" ] || echo "$* auto=${HOMEBREW_NO_AUTO_UPDATE:-on} deps=${HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK:-on}" >> "$CALLS"
[ -z "$CLEANUP_LOG" ] || echo "$1 $HOMEBREW_NO_INSTALL_CLEANUP" >> "$CLEANUP_LOG"
case "$*" in
  "list --formula") [ -z "$LIST_HANG" ] || stall
                    [ -z "$LIST_RC" ] || exit "$LIST_RC"
                    printf '%s\n' ${PYTHONS-python@3.12 python@3.14 python@3.15} $FORMULAE
                    [ -z "$INSTALLS_STICK" ] || sed -n 's/^install --formula //p' "$PINS" 2>/dev/null ;;
  "list --cask"|leaves|tap) : ;;
  "leaves --installed-on-request") printf '%s\n' $LEAVES ;;
  "info --json=v2 --formula "*)
    [ -z "$INFO_RC" ] || exit "$INFO_RC"
    [ -z "$INFO_RC_AFTER_INSTALL" ] || ! grep -q '^install --formula ' "$PINS" 2>/dev/null || exit "$INFO_RC_AFTER_INSTALL"
    [ -z "$INFO_JSON" ] || { echo "$INFO_JSON"; exit 0; }
    shift 3
    sep=""
    printf '{"formulae": ['
    for n; do
      to=""
      for a in $ALIASES; do [ "${a%%=*}" != "$n" ] || to=${a#*=}; done
      if [ -n "$to" ]; then
        printf '%s{"name": "%s", "full_name": "%s", "installed": [{"version": "1", "used_options": []}]}' "$sep" "$to" "$to"
      elif case " $OPTIONS " in *" $n "*) true ;; *) false ;; esac; then
        printf '%s{"name": "%s", "full_name": "%s", "installed": [{"version": "1", "used_options": ["--with-example"]}]}' "$sep" "${n##*/}" "$n"
      else
        printf '%s{"name": "%s", "full_name": "%s", "installed": []}' "$sep" "${n##*/}" "$n"
      fi
      sep=", "
    done
    printf ']}\n' ;;
  "list --pinned") [ -z "$PINNED_RC" ] || exit "$PINNED_RC"
                   sed -n 's/^pin //p' "$PINS" 2>/dev/null ;;
  "pin "*) [ -z "$PIN_RC" ] || exit "$PIN_RC"
          echo "$*" >> "$PINS" ;;
  "install --dry-run --formula "*)
    [ -z "$DRY_RC" ] || exit "$DRY_RC"
    printf '==> Would install 1 formula:\n%s 1.0\n' "$4"
    [ -z "$DEPS" ] || printf '==> Would install dependencies for %s:\n' "$4"
    for d in $DEPS; do printf '%s    1.0\n' "$d"; done
    [ -z "$DEPS_UPGRADE" ] || printf '==> Would upgrade 1 dependency:\n%s 1.0 -> 2.0\n' "$DEPS_UPGRADE"
    [ -z "$DRY_BROKEN" ] || printf '==> Reinstalling 1 dependent with broken linkage from source:\n%s\n' "$DRY_BROKEN" ;;
  "info --formula "*)
    shift 2
    for n; do
      case " $UNBOTTLED " in
        *" $n "*) printf '==> %s: stable 1.0\nNot installed\n' "$n" ;;
        *) printf '==> %s: stable 1.0 (bottled)\nNot installed\n==> Dependencies\n' "$n" ;;
      esac
    done ;;
  "linkage --test") printf '%b' "$LINKAGE"; exit "${LINKAGE_RC:-0}" ;;
  "install --cask "*|"upgrade --formula") echo "$*" >> "$PINS" ;;
  "uses --installed rust") [ -z "$USES_RC" ] || exit "$USES_RC"
                          printf '%s\n' $RUST_USERS ;;
  "uses --installed --include-build rust") [ -z "$USES_RC" ] || exit "$USES_RC"
                                          [ -z "$USES_BUILD_RC" ] || exit "$USES_BUILD_RC"
                                          printf '%s\n' $RUST_DECLARED_USERS $RUST_BUILD_USERS ;;
  "unlink "*) echo "$*" >> "$PINS" ;;
  "uninstall "*) echo "$*" >> "$PINS"
                 [ -z "$UNINSTALL_RC" ] || exit "$UNINSTALL_RC" ;;
  "install "*) echo "$*" >> "$PINS"
               [ -z "$INSTALL_SLEEP" ] || { sleep "$INSTALL_SLEEP"; echo "done $*" >> "$CALLS"; }
               [ -z "$INSTALL_RC" ] || exit "$INSTALL_RC" ;;
  "unpin "*) echo "$*" >> "$PINS.unpin"
             grep -vx "pin ${2}" "$PINS" > "$PINS.new" || :
             mv "$PINS.new" "$PINS" ;;
  --prefix) [ -z "$PREFIX_RC" ] || exit "$PREFIX_RC"
            echo "${BREW_PREFIX:-/usr/local}" ;;
esac
exit 0
"""

EXIT_1_STUB = "#!/bin/sh\nexit 1\n"

# The firewall tool: --listapps prints $FW_LIST, --getglobalstate $FW_STATE
# (enabled by default); FW_RC fails both.
FIREWALL_STUB = r"""#!/bin/sh
[ -z "$FW_RC" ] || exit "$FW_RC"
[ -z "$FW_LOG" ] || echo "$*" >> "$FW_LOG"
case "$1" in
  --listapps) printf '%b' "$FW_LIST" ;;
  --getglobalstate) echo "${FW_STATE:-Firewall is enabled. (State = 1)}" ;;
esac
exit 0
"""

# The install path the stubbed python3 reports by default, and its app.
PY_PREFIX = "/opt/homebrew/opt/python@3.15/Frameworks/Python.framework/Versions/3.15"
PYTHON_APP = PY_PREFIX + "/Resources/Python.app"

# Asked for sys.base_prefix, python3 prints $PY_PREFIX; every other call is
# the real interpreter's, as other stages run python3.
PYTHON3_STUB = f"""#!/bin/sh
if [ "$*" = "-c import sys; print(sys.base_prefix)" ]; then
  echo "${{PY_PREFIX:-{PY_PREFIX}}}"
  exit 0
fi
exec {sys.executable} "$@"
"""

# sd-serve's uv python, as the sd stage installs it (sd:6492): a plain
# executable, which the firewall lists by its real path.
UV_PREFIX = "{home}/.local/share/sd-serve/python/cpython-3.15.2-macos-aarch64-none"
UV_EXE = UV_PREFIX + "/bin/python3.15"
# Asked for its install path or its executable's real path, python3 prints
# $SERVED_PREFIX or $SERVED_EXE; every other call is the real interpreter's.
SERVED_STUB = f"""#!/bin/sh
case "$*" in
  "-c import sys; print(sys.base_prefix)") echo "$SERVED_PREFIX"; exit 0 ;;
  "-c import os, sys; print(os.path.realpath(sys.executable))") echo "$SERVED_EXE"; exit 0 ;;
esac
exec {sys.executable} "$@"
"""

# uv: `python install` puts a python under UV_PYTHON_INSTALL_DIR and a
# python3 in UV_PYTHON_BIN_DIR that prints that python's real path, as the
# stage asks it. Each call, with the two directories, is logged in $UV_LOG.
UV_STUB = r"""#!/bin/sh
echo "$* install=$UV_PYTHON_INSTALL_DIR bin=$UV_PYTHON_BIN_DIR" >> "$UV_LOG"
exe="$UV_PYTHON_INSTALL_DIR/cpython-3.15.2-macos-aarch64-none/bin/python3.15"
mkdir -p "$UV_PYTHON_BIN_DIR" "${exe%/*}"
printf '#!/bin/sh\n' > "$exe"
printf '#!/bin/sh\necho "%s"\n' "$exe" > "$UV_PYTHON_BIN_DIR/python3"
chmod +x "$exe" "$UV_PYTHON_BIN_DIR/python3"
"""


# codesign: `-dv FILE` fails, as for an unsigned file, until `-s - -f FILE`
# signs it; each signing is logged in $SIGN_LOG.
CODESIGN_STUB = r"""#!/bin/sh
case "$1" in
  -dv) [ -e "$2.signed" ] || { echo "$2: code object is not signed at all" >&2; exit 1; } ;;
  -s) echo "$*" >> "$SIGN_LOG"; touch "$4.signed" ;;
esac
exit 0
"""

# sudo -n CMD runs CMD, as the repair drop-in allows it (sd:6312).
SUDO_N_STUB = """#!/bin/sh
[ "$1" = -n ] || exit 1
shift
exec "$@"
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class BrewStageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        repo = base / "repo"
        self.folder = repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.config_root = fixture_config.copy_config(base)
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.pins = base / "pins"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "brew", BREW_STUB)
        write_exec(self.stubs / "python3", PYTHON3_STUB)
        write_exec(self.stubs / "socketfilterfw", FIREWALL_STUB)
        for name in ("defaults", "sudo", "launchctl", "mas"):
            write_exec(self.stubs / name, EXIT_1_STUB)
        fixture_config.seal(self, self.stubs)

    def run_verb(self, *args, formulae="", stdin=subprocess.DEVNULL, **extra):
        env = {
            "FORMULAE": formulae,
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config_root),
            "PINS": str(self.pins),
            **extra,
        }
        return subprocess.run([str(self.folder / "machine-setup.sh"), *args], env=env,
                              capture_output=True, text=True, cwd=self.tmp.name,
                              stdin=stdin, timeout=120)

    def pin_calls(self):
        text = self.pins.read_text() if self.pins.exists() else ""
        return [line for line in text.splitlines() if line.startswith("pin ")]

    def test_the_script_keeps_no_pin_list(self):
        """sd:6433: the pinned python is read from PATH python3, not a list."""
        script = fixture_config.source_text()

        self.assertNotIn("BREW_PINNED", script)

    def test_the_serving_python_is_unpinned_not_pinned(self):
        """sd:7059: the operator ruled no pins; sd:6463's pin goes too."""
        self.pins.write_text("pin python@3.15\n")

        result = self.run_verb("update", "brew", "--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DIFFERS python@3.15 pinned", result.stdout)
        self.assertNotIn("not pinned", result.stdout)
        self.assertEqual(self.pin_calls(), [])
        self.assertEqual(self.unpin_calls(), ["unpin python@3.15"])

    def test_the_upgrade_sweep_pins_nothing_before_brew_upgrade(self):
        """sd:7059: the sweep pinned the serving python before `brew upgrade`."""
        self.run_verb("upgrade", "--apply")

        self.assertEqual(self.pins.read_text().splitlines(), ["upgrade --formula"])

    def test_a_blocked_brew_python_app_is_allowed_again_under_apply(self):
        """sd:7059: an upgrade makes a new Python.app, which the firewall
        blocked (sd:6463); the stage adds it again through sudo -n."""
        fw_log = self.stubs.parent / "fw.log"
        blocked = {"FW_LIST": f"1 : {PYTHON_APP} \\n             (Block incoming connections)\\n",
                   "FW_LOG": str(fw_log)}
        self.serve_from_brew()

        dry = self.run_verb("update", "brew", **blocked)
        self.assertIn("[dry-run] sudo -n ", dry.stdout)
        self.assertFalse([l for l in fw_log.read_text().splitlines() if l != "--listapps"])

        write_exec(self.stubs / "sudo", SUDO_N_STUB)
        unlisted = {"FW_LIST": "", "FW_LOG": str(fw_log)}
        for verb, listing in ((("update", "brew", "--apply"), blocked), (("upgrade", "--apply"), blocked),
                              (("update", "brew", "--apply"), unlisted)):
            with self.subTest(verb=verb, listed=bool(listing["FW_LIST"])):
                fw_log.unlink(missing_ok=True)
                result = self.run_verb(*verb, **listing)
                self.assertEqual([l for l in fw_log.read_text().splitlines() if l != "--listapps"],
                                 [f"--add {PYTHON_APP}", f"--unblockapp {PYTHON_APP}"], result.stdout)

    def test_a_managed_firewall_fails_no_nightly_stage(self):
        """sd:16171: the nightly stage runs the same rule; the refusal, exit
        1 here, must not enter its failed list."""
        write_exec(self.stubs / "sudo", """#!/bin/sh
echo "Firewall settings cannot be modified from command line on managed Mac computers." >&2
exit 1
""")
        self.serve_from_brew()

        result = self.run_verb("update", "brew", "--apply", FW_LIST="")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  MANAGED a managed profile holds the firewall; ask IT to allow incoming "
                      f"connections for {PYTHON_APP}\n", result.stdout)

    def test_a_refused_firewall_allow_fails_the_upgrade_sweep(self):
        """sd:7059 review: a refused sudo -n printed FAILED, yet the sweep
        exited 0, though sd-serve stays blocked."""
        blocked = {"FW_LIST": f"1 : {PYTHON_APP} \\n             (Block incoming connections)\\n",
                   "FW_LOG": str(self.stubs.parent / "fw.log")}
        write_exec(self.stubs / "sudo", "#!/bin/sh\nexit 1\n")
        self.serve_from_brew()

        result = self.run_verb("upgrade", "--apply", **blocked)

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("python firewall", result.stdout + result.stderr)

    def uninstalls(self):
        text = self.pins.read_text() if self.pins.exists() else ""
        return [line for line in text.splitlines() if line.startswith("uninstall ")]

    def test_the_rust_formula_goes_when_rustup_is_installed(self):
        """sd:9058: Homebrew rust's cargo in $BREW_PREFIX/bin shadowed the
        rustup proxies, so cargo ignored rust-toolchain.toml and a gate ran
        the wrong clippy. Rust comes from rustup alone (sd:7230)."""
        dry = self.run_verb("update", "brew", formulae="rustup rust")
        self.assertIn("EXTRA   formula rust shadows rustup's cargo and rustc", dry.stdout)
        self.assertEqual(self.uninstalls(), [])
        self.run_verb("update", "brew", "--apply", formulae="rustup rust")
        self.assertEqual(self.uninstalls(), ["uninstall rust"])

    def test_the_rust_formula_stays_without_rustup(self):
        result = self.run_verb("update", "brew", "--apply", formulae="rust")
        self.assertNotIn("shadows rustup", result.stdout)
        self.assertEqual(self.uninstalls(), [])

    def test_a_failed_rust_uninstall_is_a_failed_step(self):
        result = self.run_verb("update", "brew", "--apply", formulae="rustup rust",
                               UNINSTALL_RC="1")
        self.assertIn("FAILED  brew uninstall rust (exit 1)", result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def rust_prefix(self, linked):
        prefix = pathlib.Path(self.tmp.name) / "brew"
        marker = prefix / "var/homebrew/linked"
        marker.mkdir(parents=True, exist_ok=True)
        if linked:
            (marker / "rust").symlink_to("../../../Cellar/rust/1.100.0")
        return str(prefix)

    def rust_calls(self):
        text = self.pins.read_text() if self.pins.exists() else ""
        return [line for line in text.splitlines()
                if line.startswith(("uninstall ", "unlink "))]

    def test_a_rust_another_formula_needs_is_unlinked_not_uninstalled(self):
        """sd:10274: omlx needs rust, so `brew uninstall rust` refused and
        every run exited 1. Unlinked, rust's cargo leaves $BREW_PREFIX/bin
        and the keg stays for its dependents."""
        env = {"RUST_USERS": "omlx", "BREW_PREFIX": self.rust_prefix(linked=True)}
        dry = self.run_verb("update", "brew", formulae="rustup rust omlx", **env)
        self.assertIn("DIFFERS formula rust shadows rustup's cargo and rustc; omlx needs it, unlink", dry.stdout)
        self.assertEqual(self.rust_calls(), [])
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust omlx", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.rust_calls(), ["unlink rust"])

    def test_a_rust_a_formula_needs_to_build_is_unlinked_too(self):
        """sd:10274 review: omlx needs rust to build, and `brew uses
        --installed rust` lists runtime dependents only, so the stage
        still ran the uninstall brew refuses."""
        env = {"RUST_BUILD_USERS": "omlx", "BREW_PREFIX": self.rust_prefix(linked=True)}
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust omlx", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.rust_calls(), ["unlink rust"])

    def test_a_dependent_in_both_lists_is_named_once(self):
        """sd:10274 class pass: the dependents are the union of the two
        lists brew keeps, kegs' records and formulae's declarations."""
        env = {"RUST_USERS": "omlx", "RUST_DECLARED_USERS": "omlx", "RUST_BUILD_USERS": "example",
               "BREW_PREFIX": self.rust_prefix(linked=True)}
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust omlx", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("rustc; example omlx needs it, unlink", done.stdout)
        self.assertEqual(self.rust_calls(), ["unlink rust"])

    def test_rust_stays_when_only_the_declared_list_fails(self):
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust", USES_BUILD_RC="1",
                             BREW_PREFIX=self.rust_prefix(linked=True))
        self.assertIn("brew could not list the formulae that need rust", done.stdout + done.stderr)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.rust_calls(), [])

    def test_an_unlinked_rust_another_formula_needs_is_left_alone(self):
        env = {"RUST_USERS": "omlx", "BREW_PREFIX": self.rust_prefix(linked=False)}
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust omlx", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok      formula rust unlinked; omlx needs it", done.stdout)
        self.assertNotIn("shadows rustup", done.stdout)
        self.assertEqual(self.rust_calls(), [])

    def test_rust_stays_when_brew_cannot_list_its_dependents(self):
        done = self.run_verb("update", "brew", "--apply", formulae="rustup rust", USES_RC="1",
                             BREW_PREFIX=self.rust_prefix(linked=True))
        self.assertIn("brew could not list the formulae that need rust", done.stdout + done.stderr)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.rust_calls(), [])

    def tailscale_profile(self, brew="", cask="tailscale-app\n"):
        profiles = self.config_root / "machine-setup/profiles"
        (profiles / "personal.brew").write_text(brew)
        (profiles / "personal.cask").write_text(cask)
        link = self.home / ".local/bin/tailscale"
        app = self.stubs.parent / "Applications"
        return link, app, {"MACHINE_SETUP_APPLICATIONS_DIR": str(app),
                           "MACHINE_SETUP_LAUNCHDAEMONS_DIR": str(self.home / "LaunchDaemons")}

    def tailscale_daemon(self, daemon, client="1.104.7-tabc", takes=True, after=None, service="running",
                         args=(), socket="/var/run/tailscaled.socket", listing=""):
        prefix = self.home / "brewprefix"
        write_exec(prefix / "opt/tailscale/bin/tailscaled", "#!/bin/sh\n")
        daemons = self.home / "LaunchDaemons"
        daemons.mkdir(exist_ok=True)
        (daemons / "sh.brew.tailscale.plist").write_text(
            f"<string>{prefix}/opt/tailscale/bin/tailscaled</string>\n")
        running = self.home / "tailscaled.version"
        running.write_text(daemon)
        # The keg CLI answers the service's daemon only on its socket;
        # without it, it answers the app's (already new) daemon.
        write_exec(prefix / "opt/tailscale/bin/tailscale",
                   f'#!/bin/sh\ncase "$1" in --socket={socket}) d=$(cat "'
                   f'{running}") ;; *) d="{client}" ;; esac\n'
                   # A daemon that is down answers nothing: the CLI fails.
                   '[ -n "$d" ] || exit 1\n'
                   # `status` logs each call and exits 0, as the real one
                   # does while its backend starts: BackendState is
                   # Starting until call $STATUS_UP (sd:9348).
                   f'[ "$2" = status ] && {{ echo x >> "{self.home}/status.log"; b=Starting; '
                   f'[ "$(grep -c x "{self.home}/status.log")" -lt "${{STATUS_UP:-1}}" ] || b=Running; '
                   'printf \'{"Version": "1.104.7", "BackendState": "%s"}\\n\' "$b"; exit 0; }\n'
                   # The shape of a real 1.104.7 `version --daemon`.
                   f'printf "Client: 1.104.7\\n  tailscale commit: cbc74fe48ef1b1649f69a4d9a602319427e25102\\n'
                   f'  long version: {client}\\n  go version: go1.27.4\\nDaemon: %s\\n" "$d"\n')
        brew = (self.stubs / "brew").read_text()
        (self.stubs / "brew").write_text(brew.replace(
            "#!/bin/sh\n", f'#!/bin/sh\n[ "$1" = --prefix ] && {{ echo "{prefix}"; exit 0; }}\n', 1))
        write_exec(self.stubs / "tailscale",
                   '#!/bin/sh\nprintf "Client: 1.104.7\\n  long version: 1.104.7-tabc\\n'
                   f'Daemon: {daemon}\\n"\n')
        # launchd's view of the service: `print system/<label>` as the real
        # one prints it, running the keg's daemon; "stopped" and "other"
        # change one line, and "unloaded" exits 113 as launchctl does.
        program = f"{prefix}/opt/tailscale/bin/tailscaled" if service != "other" else "/usr/local/bin/tailscaled"
        state = "not running" if service == "stopped" else "running"
        print_ok = "" if service != "unloaded" else "exit 113\n"
        # The arguments block as a real print shows it (one per line, two
        # tabs), the program first, then `args`.
        arguments = "".join(f"\\t\\t{a}\\n" for a in (program, *args))
        write_exec(self.stubs / "launchctl",
                   '#!/bin/sh\n[ "$1 $2" = "print system/sh.brew.tailscale" ] || exit 1\n' + print_ok
                   + f'printf "system/sh.brew.tailscale = {{\\n\\tstate = {state}\\n\\n'
                   f'\\tprogram = {program}\\n\\targuments = {{\\n{arguments}\\t}}\\n'
                   f'\\tpid = 9197\\n}}\\n"\n')
        sudo_log = self.home / "sudo.log"
        after = client if after is None else after
        # `sudo -n -l` prints LISTING, the drop-in's rules; either restart
        # takes.
        restart = (f'case "$*" in *"/bin/launchctl kickstart -k system/sh.brew.tailscale"*'
                   f'|*"/bin/brew services restart tailscale"*) printf %s "{after}" > "{running}" ;; esac\n')
        write_exec(self.stubs / "sudo", f'#!/bin/sh\necho "$*" >> "{sudo_log}"\n'
                   f'if [ "$*" = "-n -l" ]; then printf "%s\\n" "{listing}"; exit 0; fi\n'
                   + (restart if takes else ""))
        return sudo_log

    def test_a_restart_that_does_not_take_fails(self):
        # sd:9245 lane review: a restart that left the old daemon repeated
        # every night in silence.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef", takes=False)
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("FAILED  tailscaled still runs 1.104.5-tdef after the restart, not 1.104.7-tabc",
                      result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_a_daemon_that_gives_no_answer_after_the_restart_fails(self):
        # sd:9245 lane review: an empty probe matched an empty version and
        # read as a restart that took.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef", after="")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertNotIn("restarted on", result.stdout)
        self.assertIn("FAILED  tailscaled still runs an unknown version after the restart",
                      result.stdout)

    def test_the_fixture_env_hides_this_mac_s_launch_daemons(self):
        # sd:9282 round 1: a case without tailscale_profile read the real
        # /Library/LaunchDaemons, and could restart this Mac's tailscaled.
        folder = pathlib.Path(fixture_config.env()["MACHINE_SETUP_LAUNCHDAEMONS_DIR"])
        self.assertFalse(folder.exists(), folder)

    # sd:9282 round 1, class: a failure printed while the run stays green.
    def test_a_daemon_that_gives_no_answer_fails_the_run(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("  FAILED  tailscaled version unknown: tailscale version --daemon gave no answer (exit 1)\n",
                      result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_silent_daemon_fails_the_upgrade_sweep(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("")
        result = self.run_verb("upgrade", "--apply", **env)
        self.assertRegex(result.stdout, r"failed steps: (.*, )?tailscaled(,|\n)")

    def test_a_backend_never_up_after_the_restart_warns(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef")
        result = self.run_verb("update", "brew", "--apply", STATUS_UP="99", **env)
        self.assertIn("ok      tailscaled restarted on 1.104.7-tabc", result.stdout)
        self.assertIn("  WARN    tailscaled backend not running 10 s after the restart;", result.stdout)
        self.assertNotIn("FAILED  tailscaled", result.stdout)

    def test_a_restart_that_leaves_no_daemon_names_the_binary(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef", after="")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("FAILED  tailscaled still runs an unknown version after the restart, not 1.104.7-tabc (exit 1)",
                      result.stdout)

    def test_the_upgrade_sweep_reads_the_machine_profile(self):
        # sd:9245 lane review: the sweep read the manifest before it loaded
        # the profile, so a machine profile's tailscale was never checked.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        self.run_verb("upgrade", "--apply", **env)
        self.assertIn("-n /bin/launchctl kickstart -k system/sh.brew.tailscale",
                      sudo_log.read_text() if sudo_log.exists() else "")

    def test_a_plist_naming_another_daemon_binary_is_not_brew_s(self):
        # sd:9245 lane review: a substring match took tailscaled-old.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        plist = self.home / "LaunchDaemons/sh.brew.tailscale.plist"
        plist.write_text(plist.read_text().replace("tailscaled<", "tailscaled-old<"))
        self.run_verb("update", "brew", "--apply", **env)
        self.assertNotIn("kickstart", sudo_log.read_text() if sudo_log.exists() else "")

    def drift(self, result):
        line = [l for l in result.stdout.splitlines() if l.startswith("drift   : ")]
        self.assertEqual(len(line), 1, result.stdout + result.stderr)
        return int(line[0].split()[2])

    def test_status_counts_a_daemon_that_gives_no_answer(self):
        # sd:9282: a daemon that did not answer printed WARN, no drift
        # word, and status never ran the check at all.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.7-tabc")
        clean = self.run_verb("status", **env)
        self.tailscale_daemon("")
        silent = self.run_verb("status", **env)
        self.assertIn("FAILED  tailscaled version unknown", silent.stdout)
        self.assertEqual(self.drift(silent), self.drift(clean) + 1, silent.stdout)
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_status_counts_a_daemon_older_than_its_binary(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.7-tabc")
        clean = self.run_verb("status", "--apply", **env)
        self.tailscale_daemon("1.104.5-tdef")
        stale = self.run_verb("status", "--apply", **env)
        self.assertIn("DIFFERS tailscaled runs 1.104.5-tdef", stale.stdout)
        self.assertEqual(self.drift(stale), self.drift(clean) + 1, stale.stdout)
        # status --apply stays read-only.
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_restart_waits_for_the_backend(self):
        # sd:9282: the daemon answers its version before its backend runs;
        # the sd stage's `tailscale status` then failed and its serve
        # check said SKIP.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef")
        result = self.run_verb("update", "brew", "--apply", STATUS_UP="3", **env)
        self.assertIn("ok      tailscaled restarted on 1.104.7-tabc", result.stdout)
        status_log = self.home / "status.log"
        self.assertEqual(len(status_log.read_text().splitlines()) if status_log.exists() else 0, 3)

    def test_a_quiet_upgrade_report_restarts_a_stale_daemon(self):
        # sd:9282: with nothing outdated the report skipped the sweep, and
        # with it the tailscaled check.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        write_exec(self.stubs / "mas", "#!/bin/sh\nexit 0\n")
        result = self.run_verb("upgrade-report", formulae="tailscale", **env)
        self.assertIn("nothing outdated", result.stdout)
        self.assertIn("DIFFERS tailscaled runs 1.104.5-tdef", result.stdout)
        self.assertIn("-n /bin/launchctl kickstart -k system/sh.brew.tailscale", sudo_log.read_text() if sudo_log.exists() else "")

    def tailscale_app(self, state, up_rc=0, after="Running", hang=""):
        """The app cask's CLI: `status --json` prints the state (none: it
        fails), and `up` moves it to AFTER. With HANG, `up`, or `status`
        until Running, stalls. Returns the env and the calls."""
        _, app, env = self.tailscale_profile()
        cli, calls = app / "Tailscale.app/Contents/MacOS/Tailscale", self.home / "app-calls"
        held = self.home / "app-state"
        held.write_text(state)
        write_exec(cli, f'#!/bin/sh\n{STALL}echo "$*" >> "{calls}"\n'
                   f'[ "$1" != "{hang}" ] || [ "$1 $(cat "{held}")" = "status Running" ] || stall\n'
                   f'if [ "$1" = up ]; then printf %s "{after}" > "{held}"; exit {up_rc}; fi\n'
                   f's=$(cat "{held}"); [ -n "$s" ] || exit 1\n'
                   'printf \'{\\n  "BackendState": "%s"\\n}\\n\' "$s"\n')
        return env, lambda: calls.read_text().splitlines() if calls.exists() else []

    def test_the_sweep_reconnects_the_tailscale_app(self):
        # sd:15242: the weekly upgrade of the cask left the app Stopped, or
        # hung, and the machine offline.
        for state in ("Stopped", ""):
            with self.subTest(state=state):
                env, calls = self.tailscale_app(state)
                (self.home / "app-calls").unlink(missing_ok=True)
                result = self.run_verb("upgrade", "--apply", **env)
                self.assertIn("  DIFFERS tailscale-app is not connected\n", result.stdout)
                self.assertIn("  ok      tailscale-app connected\n", result.stdout)
                self.assertEqual(calls(), ["status --json", "up", "status --json"])

    def test_the_sweep_leaves_a_connected_tailscale_app_alone(self):
        env, calls = self.tailscale_app("Running")
        result = self.run_verb("upgrade", "--apply", **env)
        self.assertIn("  ok      tailscale-app connected\n", result.stdout)
        self.assertEqual(calls(), ["status --json"])

    def test_a_tailscale_app_that_stays_down_fails_the_sweep(self):
        # `up` that fails, and one that exits 0 with the app still down.
        for up_rc in (1, 0):
            with self.subTest(up_rc=up_rc):
                env, _ = self.tailscale_app("Stopped", up_rc=up_rc, after="Stopped")
                result = self.run_verb("upgrade", "--apply", **env)
                self.assertRegex(result.stdout, r"failed steps: (.*, )?tailscale-app(,|\n)")
                self.assertNotEqual(result.returncode, 0)

    def test_a_hung_tailscale_app_ends_at_its_bound_from_a_terminal(self):
        # sd:15242 review: bound_step sets no bound on a terminal, and a
        # hung app CLI then held an upgrade run by hand for good.
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        for hang, want in (("status", "  ok      tailscale-app connected\n"),
                           ("up", "Tailscale up (exit 124)\n")):
            with self.subTest(hang=hang):
                env, calls = self.tailscale_app("Stopped", hang=hang)
                (self.home / "app-calls").unlink(missing_ok=True)
                result = self.run_verb("upgrade", "--apply", stdin=slave, **env)
                self.assertIn(want, result.stdout)
                self.assertEqual(calls()[:2], ["status --json", "up"])

    def test_a_dry_run_sweep_brings_no_tailscale_app_up(self):
        env, calls = self.tailscale_app("Stopped")
        result = self.run_verb("upgrade", **env)
        self.assertIn("Tailscale.app/Contents/MacOS/Tailscale up\n", result.stdout)
        self.assertEqual(calls(), ["status --json"])

    def test_the_brew_stage_cleans_up_no_tailscale(self):
        # sd:9282: the stage's sudo brew services restart leaves root-owned
        # files in the keg (sd:8241), and its installs clean up too.
        keep = self.stubs.parent / "keep.log"
        brew = (self.stubs / "brew").read_text()
        (self.stubs / "brew").write_text(brew.replace(
            "#!/bin/sh\n", f'#!/bin/sh\necho "$* keep=$HOMEBREW_NO_CLEANUP_FORMULAE" >> "{keep}"\n', 1))
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("example-formula\n")
        self.run_verb("update", "brew", "--apply", HOMEBREW_NO_CLEANUP_FORMULAE="example-other")
        installs = [l for l in keep.read_text().splitlines() if l.startswith("install --formula example-formula")]
        self.assertEqual(installs, ["install --formula example-formula keep=example-other,tailscale"])

    # sd:9348: round 2 advisories of sd:9282.
    def test_the_real_version_shape_parses(self):
        # Pinned from a real 1.104.7 `tailscale version --daemon`: the
        # long version indented under Client, the daemon's inline.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.7-tcbc74fe48", client="1.104.7-tcbc74fe48")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("  ok      tailscaled 1.104.7-tcbc74fe48 matches its binary\n", result.stdout)
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_failed_brew_prefix_skips_aloud(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef")
        brew = (self.stubs / "brew").read_text()
        (self.stubs / "brew").write_text(brew.replace(
            "#!/bin/sh\n", '#!/bin/sh\n[ "$1" = --prefix ] && exit 1\n', 1))
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("  SKIP    tailscaled check: brew --prefix gave no answer\n", result.stdout)

    def test_a_plist_naming_the_cellar_path_skips_aloud(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        plist = self.home / "LaunchDaemons/sh.brew.tailscale.plist"
        plist.write_text(f"<string>{self.home}/brewprefix/Cellar/tailscale/1.104.7/bin/tailscaled</string>\n")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn(f"  SKIP    tailscaled check: {plist} runs no {self.home}/brewprefix/opt/tailscale/bin/tailscaled\n",
                      result.stdout)
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_restart_that_takes_7_s_is_no_failure(self):
        # sd:9348: the version check after a restart failed at 5 s while
        # the backend wait gave the daemon longer and only warned.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef", takes=False)
        running = self.home / "tailscaled.version"
        write_exec(self.stubs / "sudo", '#!/bin/sh\ncase "$*" in *"/bin/launchctl kickstart -k system/sh.brew.tailscale"*) '
                   f'(sleep 7; printf %s 1.104.7-tabc > "{running}") >/dev/null 2>&1 & ;; esac\n')
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("ok      tailscaled restarted on 1.104.7-tabc", result.stdout)
        self.assertNotIn("FAILED  tailscaled", result.stdout)

    def test_a_service_launchd_does_not_run_is_never_checked(self):
        # sd:9282 lead review: the plist on disk was read as the service.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        for service, line in (("unloaded", "launchd holds no system/sh.brew.tailscale"),
                              ("stopped", "system/sh.brew.tailscale is not running"),
                              ("other", "system/sh.brew.tailscale is not running")):
            sudo_log = self.tailscale_daemon("1.104.5-tdef", service=service)
            result = self.run_verb("update", "brew", "--apply", **env)
            self.assertIn(f"SKIP    tailscaled check: {line}", result.stdout, service)
            self.assertNotIn("DIFFERS tailscaled", result.stdout, service)
            self.assertNotIn("kickstart", sudo_log.read_text() if sudo_log.exists() else "", service)

    def test_the_plist_launchd_runs_is_the_service(self):
        # Lead re-review: with both brew plists naming the keg, a stale
        # sh.brew one that launchd does not hold hid the live mxcl one.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        for live in ("sh.brew.tailscale", "homebrew.mxcl.tailscale"):
            sudo_log = self.tailscale_daemon("1.104.5-tdef")
            sudo_log.unlink(missing_ok=True)
            daemons = self.home / "LaunchDaemons"
            (daemons / "homebrew.mxcl.tailscale.plist").write_text(
                (daemons / "sh.brew.tailscale.plist").read_text())
            launchctl = (self.stubs / "launchctl").read_text()
            (self.stubs / "launchctl").write_text(launchctl.replace(
                '[ "$1 $2" = "print system/sh.brew.tailscale" ] || exit 1',
                f'[ "$1 $2" = "print system/{live}" ] || exit 113'))
            result = self.run_verb("update", "brew", "--apply", **env)
            self.assertIn("DIFFERS tailscaled runs 1.104.5-tdef", result.stdout, live)
            self.assertIn(f"-n /bin/launchctl kickstart -k system/{live}", sudo_log.read_text(), live)

    def test_a_restart_that_takes_says_so(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        self.tailscale_daemon("1.104.5-tdef")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("ok      tailscaled restarted on 1.104.7-tabc", result.stdout)

    def test_a_daemon_brew_does_not_run_is_never_restarted(self):
        # sd:9245 lane review: another tailscaled can own the socket.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        (self.home / "LaunchDaemons/sh.brew.tailscale.plist").write_text("<string>/usr/local/bin/tailscaled</string>\n")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertNotIn("tailscaled runs", result.stdout)
        self.assertNotIn("kickstart", sudo_log.read_text() if sudo_log.exists() else "")

    def test_the_probe_asks_the_socket_the_service_was_started_with(self):
        # sd:9282 lane review: the default socket can be another
        # daemon's. Each form Go's flag package takes names the socket.
        for args in (["--socket=/var/run/other.socket"], ["-socket", "/var/run/other.socket"],
                     ["-socket=/var/run/other.socket"], ["--port=41641", "--socket", "/var/run/other.socket"]):
            with self.subTest(args=args):
                _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
                sudo_log = self.tailscale_daemon("1.104.5-tdef", args=args, socket="/var/run/other.socket")
                result = self.run_verb("update", "brew", **env)
                self.assertIn("DIFFERS tailscaled runs 1.104.5-tdef, its binary is 1.104.7-tabc", result.stdout)
                self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_socket_the_service_names_unreadably_is_skipped(self):
        for args in (["--socket="], ["--socket"]):
            with self.subTest(args=args):
                _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
                sudo_log = self.tailscale_daemon("1.104.5-tdef", args=args)
                result = self.run_verb("update", "brew", "--apply", **env)
                self.assertIn("SKIP    tailscaled check: system/sh.brew.tailscale names a socket this cannot read",
                              result.stdout)
                self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())

    def test_a_daemon_older_than_its_binary_is_restarted(self):
        """sd:9245: brew upgraded tailscale under a running tailscaled,
        which kept 1.104.5 against a 1.104.7 binary and dropped its
        control link."""
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        dry = self.run_verb("update", "brew", **env)
        self.assertIn("DIFFERS tailscaled runs 1.104.5-tdef, its binary is 1.104.7-tabc", dry.stdout)
        self.assertFalse(sudo_log.exists() and "kickstart" in sudo_log.read_text())
        self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("-n /bin/launchctl kickstart -k system/sh.brew.tailscale", sudo_log.read_text())
        # sd:13549: brew runs as root no more; launchd restarts the daemon.
        self.assertNotIn("bin/brew", sudo_log.read_text())

    # sd:13549 review: a drop-in installed before the kickstart lines
    # allows only the brew restart; the restart must not stop working
    # when the checkout updates before the drop-in does.
    def restarts(self, listing):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef", listing=listing)
        sudo_log.unlink(missing_ok=True)
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("ok      tailscaled restarted on 1.104.7-tabc", result.stdout)
        return [l for l in sudo_log.read_text().splitlines() if l != "-n -l"], result.stdout

    def test_an_old_drop_in_still_restarts_through_brew(self):
        brew = f"{self.home}/brewprefix/bin/brew"
        ran, out = self.restarts(f"    (root) NOPASSWD: {brew} services restart tailscale")
        self.assertEqual(ran, [f"-n {brew} services restart tailscale"])
        self.assertIn("  WARN    tailscaled restarted through the drop-in's old brew line; "
                      "reinstall it from machine-setup-repairs.sudoers.example\n", out)

    def test_a_new_drop_in_restarts_through_launchd(self):
        brew = f"{self.home}/brewprefix/bin/brew"
        kick = "/bin/launchctl kickstart -k system/sh.brew.tailscale"
        for listing in (f"    (root) NOPASSWD: {kick}",
                        f"    (root) NOPASSWD: {brew} services restart tailscale\n"
                        f"    (root) NOPASSWD: {kick}",
                        ""):
            with self.subTest(listing=listing):
                ran, out = self.restarts(listing)
                self.assertEqual(ran, [f"-n {kick}"])
                self.assertNotIn("old brew line", out)

    def test_a_brew_line_that_wants_a_password_is_no_fallback(self):
        brew = f"{self.home}/brewprefix/bin/brew"
        ran, _ = self.restarts(f"    (root) {brew} services restart tailscale")
        self.assertEqual(ran, ["-n /bin/launchctl kickstart -k system/sh.brew.tailscale"])

    def test_a_daemon_that_matches_is_left_alone(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.7-tabc")
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("ok      tailscaled 1.104.7-tabc matches its binary", result.stdout)
        self.assertNotIn("kickstart", sudo_log.read_text() if sudo_log.exists() else "")

    def test_the_formula_cli_probes_the_daemon_not_the_one_on_path(self):
        # sd:9245 lane review: an old CLI first on PATH matched the old
        # daemon and hid the upgrade.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef", client="1.104.7-tabc")
        write_exec(self.stubs / "tailscale",
                   '#!/bin/sh\nprintf "Client: 1.104.5\\n  long version: 1.104.5-tdef\\n'
                   'Daemon: 1.104.5-tdef\\n"\n')
        self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("-n /bin/launchctl kickstart -k system/sh.brew.tailscale", sudo_log.read_text())

    def test_a_new_build_of_the_same_version_is_restarted(self):
        # sd:9245 review: the short version hid a swapped binary.
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.7-told")
        self.run_verb("update", "brew", "--apply", **env)
        self.assertIn("-n /bin/launchctl kickstart -k system/sh.brew.tailscale", sudo_log.read_text())

    def test_a_tailscale_that_is_not_the_brew_formula_is_left_alone(self):
        _, _, env = self.tailscale_profile(brew="tailscale\n", cask="")
        sudo_log = self.tailscale_daemon("1.104.5-tdef")
        for f in (self.home / "brewprefix/opt/tailscale/bin").iterdir():
            f.unlink()
        result = self.run_verb("update", "brew", "--apply", **env)
        self.assertNotIn("tailscaled runs", result.stdout)
        self.assertNotIn("kickstart", sudo_log.read_text() if sudo_log.exists() else "")

    def test_the_tailscale_app_cask_gets_a_cli_wrapper(self):
        """sd:6554: the cask ships no CLI; sd-db and repo-sync.sh call
        `tailscale` from PATH. sd:6583: through a symlink the app dies, so
        it is a user-owned wrapper that execs the app's full path."""
        link, app, env = self.tailscale_profile()
        target = str(app / "Tailscale.app/Contents/MacOS/Tailscale")
        exec_line = f'exec "{target}" "$@"'
        sudo_log = self.home / "sudo.log"
        write_exec(self.stubs / "sudo", f'#!/bin/sh\necho "$*" >> "{sudo_log}"\nexit 1\n')

        dry = self.run_verb("update", "brew", **env)
        self.assertIn(f"MISSING tailscale CLI wrapper {link}: {exec_line}", dry.stdout)
        self.assertFalse(link.exists() or link.is_symlink())
        self.run_verb("update", "brew", "--apply", **env)

        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(), f"#!/bin/sh\n{exec_line}\n")
        self.assertTrue(os.access(link, os.X_OK))
        self.assertEqual(link.stat().st_uid, os.getuid())
        self.assertNotIn("tailscale", sudo_log.read_text() if sudo_log.exists() else "")
        again = self.run_verb("update", "brew", **env)
        self.assertIn(f"ok      tailscale CLI wrapper {link}", again.stdout)

    def test_the_old_symlink_is_replaced_by_the_wrapper(self):
        """sd:6583: #547 left a symlink that kills the app; the write must
        not go through it into the app binary."""
        link, app, env = self.tailscale_profile()
        target = app / "Tailscale.app/Contents/MacOS/Tailscale"
        target.parent.mkdir(parents=True)
        target.write_text("app\n")
        link.parent.mkdir(parents=True)
        link.symlink_to(target)

        dry = self.run_verb("update", "brew", **env)
        self.assertIn(f"STALE   tailscale CLI link {link}", dry.stdout)
        self.run_verb("update", "brew", "--apply", **env)

        self.assertFalse(link.is_symlink())
        self.assertIn(f'exec "{target}" "$@"', link.read_text())
        self.assertEqual(target.read_text(), "app\n")

    def test_a_foreign_tailscale_file_is_reported_not_replaced(self):
        link, _, env = self.tailscale_profile()
        link.parent.mkdir(parents=True)
        link.write_text("mine\n")

        result = self.run_verb("update", "brew", "--apply", **env)

        self.assertIn(f"DIFFERS {link} is not a wrapper for ", result.stdout)
        self.assertEqual(link.read_text(), "mine\n")

    def test_the_formula_retires_the_cli_wrapper(self):
        """sd:6554: the formula's own CLI replaces the wrapper."""
        link, app, env = self.tailscale_profile(brew="tailscale\n", cask="")
        link.parent.mkdir(parents=True)
        link.write_text(f'#!/bin/sh\nexec "{app}/Tailscale.app/Contents/MacOS/Tailscale" "$@"\n')

        dry = self.run_verb("update", "brew", **env)
        self.assertIn(f"EXTRA   tailscale CLI wrapper {link}", dry.stdout)
        self.run_verb("update", "brew", "--apply", formulae="tailscale", **env)

        self.assertFalse(link.exists())

    def test_a_modified_wrapper_is_the_operator_s_and_kept(self):
        """Review: a wrapper with the exec line plus the operator's own
        lines is not ours; dropping the cask must not delete it."""
        link, app, env = self.tailscale_profile(brew="tailscale\n", cask="")
        exec_line = f'exec "{app}/Tailscale.app/Contents/MacOS/Tailscale" "$@"'
        mine = f"#!/bin/sh\necho start >> /tmp/ts.log\n{exec_line}\n"
        link.parent.mkdir(parents=True)
        link.write_text(mine)

        gone = self.run_verb("update", "brew", "--apply", formulae="tailscale", **env)
        self.assertNotIn("EXTRA   tailscale CLI wrapper", gone.stdout)
        self.assertEqual(link.read_text(), mine)
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("")
        (self.config_root / "machine-setup/profiles/personal.cask").write_text("tailscale-app\n")
        kept = self.run_verb("update", "brew", "--apply", **env)
        self.assertIn(f"DIFFERS {link} is not a wrapper for ", kept.stdout)
        self.assertEqual(link.read_text(), mine)

    def test_no_tailscale_in_the_profile_leaves_no_wrapper_line(self):
        _, _, env = self.tailscale_profile(cask="")

        self.assertNotIn("tailscale CLI", self.run_verb("update", "brew", **env).stdout)

    def test_a_firewall_block_on_the_serving_python_is_reported(self):
        """sd:6463: status reports it; the stage fixes it only under --apply.
        sd:7059 review: an unlisted one, as after an upgrade, too; none
        where sd-serve is not installed."""
        blocked = {"FW_LIST": f"1 : {PYTHON_APP} \\n             (Block incoming connections)\\n"}
        allowed = {"FW_LIST": f"1 : {PYTHON_APP} \\n             (Allow incoming connections)\\n"}
        self.assertNotIn("not allowed", self.run_verb("status", **blocked).stdout)
        self.serve_from_brew()

        for listing in (blocked, {"FW_LIST": ""}):
            with self.subTest(listed=bool(listing["FW_LIST"])):
                stage = self.run_verb("update", "brew", **listing)
                self.assertIn(f"DIFFERS firewall does not allow {PYTHON_APP}", stage.stdout)
                status = self.run_verb("status", **listing)
                self.assertIn(f"  not allowed: {PYTHON_APP}", status.stdout)
        self.assertNotIn("not allowed", self.run_verb("status", **allowed).stdout)

    def test_an_unreadable_plist_leaves_the_serving_python_unknown(self):
        """REGRESSION (sd:14419). plutil could not read sd-serve's plist,
        and serve_python3 ran the caller's python3: the firewall allowed
        that one, so the stage passed and status counted no drift."""
        allowed = {"FW_LIST": f"1 : {PYTHON_APP} \\n             (Allow incoming connections)\\n"}
        self.serve_from_brew()
        write_exec(self.stubs / "plutil", "#!/bin/sh\nexit 1\n")

        stage = self.run_verb("update", "brew", "--apply", **allowed)
        self.assertIn("FAILED  sd-serve's python unknown", stage.stdout)
        self.assertNotEqual(stage.returncode, 0, stage.stdout + stage.stderr)
        status = self.run_verb("status", **allowed)
        self.assertIn("not allowed: unknown", status.stdout)

    def mosh_server(self):
        """mosh in the profile, installed under a brew prefix in the
        temporary root as brew links it: opt/mosh names its Cellar folder."""
        profiles = self.config_root / "machine-setup/profiles"
        (profiles / "personal.brew").write_text("mosh\n")
        prefix = self.stubs.parent / "brew"
        exe = prefix / "Cellar/mosh/1.4.0_43/bin/mosh-server"
        write_exec(exe, "#!/bin/sh\n")
        exe.chmod(0o555)
        (prefix / "opt").mkdir()
        (prefix / "opt/mosh").symlink_to(prefix / "Cellar/mosh/1.4.0_43")
        exe = exe.resolve()  # as the stage names it: /var is /private/var
        write_exec(self.stubs / "codesign", CODESIGN_STUB)
        self.sign_log = self.stubs.parent / "sign.log"
        self.fw_log = self.stubs.parent / "fw.log"
        return exe, {"BREW_PREFIX": str(prefix), "FORMULAE": "mosh",
                     "SIGN_LOG": str(self.sign_log), "FW_LOG": str(self.fw_log)}

    def test_an_unsigned_mosh_server_is_signed_and_allowed(self):
        """sd:6538: each mosh upgrade is a new unsigned mosh-server, which
        the firewall drops even when listed as allowed: it matches a rule
        only on a signature. The stage reports it and, under --apply, signs
        it ad hoc and adds it again through the repair drop-in's sudo -n."""
        exe, env = self.mosh_server()
        allowed = {"FW_LIST": f"1 : {exe} \\n             (Allow incoming connections)\\n"}

        dry = self.run_verb("update", "brew", **env, **allowed)
        self.assertIn(f"DIFFERS firewall drops {exe}: unsigned", dry.stdout)
        self.assertIn(f"[dry-run] codesign -s - -f {exe}", dry.stdout)
        self.assertFalse(self.sign_log.exists())
        status = self.run_verb("status", **env, **allowed)
        self.assertIn(f"DIFFERS firewall drops {exe}", status.stdout)

        write_exec(self.stubs / "sudo", SUDO_N_STUB)
        self.fw_log.unlink(missing_ok=True)
        fixed = self.run_verb("update", "brew", "--apply", **env, **allowed)
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertEqual(self.sign_log.read_text(), f"-s - -f {exe}\n")
        self.assertEqual([l for l in self.fw_log.read_text().splitlines() if l != "--listapps"],
                         [f"--remove {exe}", f"--add {exe}", f"--unblockapp {exe}"])
        self.assertTrue(exe.stat().st_mode & stat.S_IWUSR)

        again = self.run_verb("update", "brew", **env, **allowed)
        self.assertIn(f"ok      firewall allows {exe}", again.stdout)
        self.assertNotIn("DIFFERS firewall", again.stdout)

    def test_a_signed_mosh_server_the_firewall_blocks_is_allowed_again(self):
        """sd:6538: a signed mosh-server absent from the list, or blocked."""
        exe, env = self.mosh_server()
        (exe.parent / "mosh-server.signed").touch()
        blocked = {"FW_LIST": f"1 : {exe} \\n             (Block incoming connections)\\n"}
        for listing in ({"FW_LIST": ""}, blocked):
            stage = self.run_verb("update", "brew", **env, **listing)
            self.assertIn(f"DIFFERS firewall drops {exe}: not allowed", stage.stdout)

    def test_each_failed_firewall_check_fails_the_brew_stage(self):
        """sd:13879 ruling #137148: python_firewall and mosh_firewall
        printed FAILED and returned 1, but the stage ran them `|| :`
        without note_failure, so `update brew --apply` exited 0. One case
        per exit path that returns 1 without a run_ok to note it."""
        blocked = f"1 : {PYTHON_APP} \\n             (Block incoming connections)\\n"
        cases = {
            "the plist names no PATH": ("no-path", {}, "its plist names no PATH"),
            "python3 gives no answer": ("dead-python", {}, "python3 did not answer"),
            "the firewall lists no apps": ("brew", {"FW_RC": "1"}, "did not list its apps"),
            "the allow does not take": ("brew", {"FW_LIST": blocked}, "still does not allow"),
            "brew --prefix gives no answer": ("mosh", {"PREFIX_RC": "1"}, "brew --prefix gave no answer"),
            "the firewall lists no apps for mosh": ("mosh", {"FW_RC": "1"}, "did not list its apps"),
        }
        for name, (setup, env, said) in cases.items():
            with self.subTest(name):
                self.setUp()
                write_exec(self.stubs / "sudo", SUDO_N_STUB)
                extra = {}
                if setup == "mosh":
                    exe, extra = self.mosh_server()
                    (exe.parent / "mosh-server.signed").touch()
                elif setup in ("no-path", "dead-python"):
                    dead = self.stubs.parent / "dead"
                    write_exec(dead / "python3", EXIT_1_STUB)
                    agents = self.home / "Library/LaunchAgents"
                    agents.mkdir(parents=True)
                    env_path = {"EnvironmentVariables": {"PATH": f"{dead}:/usr/bin:/bin"}}
                    (agents / f"{fixture_config.LABEL_PREFIX}.sd-serve.plist").write_bytes(
                        plistlib.dumps({"Label": "x", **(env_path if setup == "dead-python" else {})}))
                else:
                    self.serve_from_brew()
                result = self.run_verb("update", "brew", "--apply", **{**extra, **env})
                self.assertIn(said, result.stdout)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("firewall", result.stdout.split("failed —")[-1])

    def test_no_mosh_in_the_profile_checks_nothing(self):
        """sd:6538: a machine without mosh probes no mosh-server."""
        exe, env = self.mosh_server()
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("")
        stage = self.run_verb("update", "brew", **env, FW_LIST="")
        self.assertNotIn("mosh-server", stage.stdout)

    def serve_from_brew(self):
        """sd-serve installed with its PATH at the stub brew python3."""
        agents = self.home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        (agents / f"{fixture_config.LABEL_PREFIX}.sd-serve.plist").write_bytes(plistlib.dumps(
            {"Label": "x", "EnvironmentVariables": {"PATH": f"{self.stubs}:/usr/bin:/bin"}}))

    def serve_from_uv(self):
        """sd-serve installed with its PATH starting at its uv python."""
        served = self.home / ".local/share/sd-serve/python/bin"
        write_exec(served / "python3", SERVED_STUB)
        agents = self.home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        (agents / f"{fixture_config.LABEL_PREFIX}.sd-serve.plist").write_bytes(plistlib.dumps(
            {"Label": "x", "EnvironmentVariables": {"PATH": f"{served}:{self.stubs}:/usr/bin:/bin"}}))
        prefix = UV_PREFIX.format(home=self.home)
        return {"SERVED_PREFIX": prefix, "SERVED_EXE": UV_EXE.format(home=self.home)}

    def test_a_uv_serving_python_pins_nothing_and_unpins_the_brew_one(self):
        """sd:6492: brew owns no uv python, so the stage pins nothing, and
        the pin sd:6463 left on python@3.15 reads stale and goes."""
        served = self.serve_from_uv()
        self.pins.write_text("pin python@3.15\n")

        result = self.run_verb("update", "brew", "--apply", **served)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("not pinned", result.stdout)
        self.assertIn("DIFFERS python@3.15 pinned", result.stdout)
        self.assertEqual(self.pin_calls(), [])
        self.assertEqual(self.unpin_calls(), ["unpin python@3.15"])
        status = self.run_verb("status", **served)
        self.assertNotIn("unpinned:", status.stdout)
        self.assertNotIn("pinned  :", status.stdout)

    def test_a_firewall_block_on_a_uv_serving_python_names_its_binary(self):
        """sd:6492: a uv python is a plain executable, which the firewall
        lists by its real path; it has no Python.app."""
        served = self.serve_from_uv()
        exe = served["SERVED_EXE"]
        blocked = {"FW_LIST": f"1 : {exe} \\n             (Block incoming connections)\\n"}
        allowed = {"FW_LIST": f"1 : {exe} \\n             (Allow incoming connections)\\n"}

        stage = self.run_verb("update", "brew", **served, **blocked)
        self.assertIn(f"DIFFERS firewall does not allow {exe};", stage.stdout)
        self.assertNotIn("Python.app", stage.stdout)
        status = self.run_verb("status", **served, **blocked)
        self.assertIn(f"  not allowed: {exe}", status.stdout)
        self.assertNotIn("not allowed", self.run_verb("status", **served, **allowed).stdout)

    def sd_stage(self, *flags, **extra):
        self.uv_log = self.stubs.parent / "uv.log"
        write_exec(self.stubs / "uv-stub", UV_STUB)
        return self.run_verb("update", "sd", *flags, MACHINE_SETUP_UV=str(self.stubs / "uv-stub"),
                             UV_LOG=str(self.uv_log), **extra)

    def uv_calls(self):
        return self.uv_log.read_text().splitlines() if self.uv_log.exists() else []

    def test_the_sd_stage_installs_sd_serves_python_once(self):
        """sd:6492: uv installs it beside the folder the sd-serve plist's PATH
        starts with, before the agents stage loads sd-serve."""
        where = self.home / ".local/share/sd-serve/python"

        dry = self.sd_stage()
        self.assertIn(f"  MISSING sd-serve python 3.15 at {where} — sd-serve runs brew's python3 "
                      "until it is there", dry.stdout)
        self.assertIn("python install 3.15 --default", dry.stdout)
        self.assertEqual(self.uv_calls(), [])

        self.sd_stage("--apply")
        self.assertEqual(self.uv_calls(),
                         [f"python install 3.15 --default install={where} bin={where}/uv-bin"])
        self.sd_stage("--apply")
        self.assertEqual(len(self.uv_calls()), 1)

        template = fixture_config.render(fixture_config.AGENTS / f"{fixture_config.LABEL_PREFIX}.sd-serve.plist",
                                         "x", self.home, FOLDER.parent)
        example = fixture_config.render(FOLDER / f"examples/launchagents/{fixture_config.LABEL_PREFIX}.sd-serve.plist",
                                        "x", self.home, FOLDER.parent)
        for text in (template, example):
            path = plistlib.loads(text.encode())["EnvironmentVariables"]["PATH"]
            self.assertEqual(path.split(":")[0], f"{where}/bin")

    def test_sd_serve_stays_on_brew_python_until_the_firewall_allows_the_new_one(self):
        """sd:6492 review: an unattended run installed the uv python where
        sd-serve's PATH finds it, and sd-serve restarted under a binary the
        firewall had not allowed, so it admitted no satellite. The PATH
        folder gets its python3 only once the firewall allows that binary;
        an entry that blocks it, no entry, or a probe that fails, is no."""
        where = self.home / ".local/share/sd-serve/python"
        exe = f"{where}/cpython-3.15.2-macos-aarch64-none/bin/python3.15"
        for fw in ({"FW_LIST": ""},
                   {"FW_LIST": f"1 : {exe} \\n             (Block incoming connections)\\n"},
                   {"FW_LIST": f"1 : {exe}t \\n             (Allow incoming connections)\\n"},
                   {"FW_RC": "1"},
                   # Off now, but the system stage turns it on (review round 2).
                   {"FW_STATE": "Firewall is disabled. (State = 0)", "FW_LIST": ""}):
            with self.subTest(fw=fw):
                result = self.sd_stage("--apply", **fw)

                self.assertIn(f"  DIFFERS sd-serve python {exe} is not allowed in the firewall — "
                              "sd-serve stays on brew's python3; allow it in System Settings > Network > "
                              "Firewall > Options, then: machine-setup.sh update sd --apply", result.stdout)
                self.assertFalse(pathlib.Path(f"{where}/bin/python3").exists(follow_symlinks=False))

    def test_an_allowed_python_goes_on_sd_serves_path(self):
        where = self.home / ".local/share/sd-serve/python"
        exe = f"{where}/cpython-3.15.2-macos-aarch64-none/bin/python3.15"
        allow = f"1 : {exe} \\n             (Allow incoming connections)\\n"
        for fw in ({"FW_LIST": allow},
                   {"FW_LIST": allow, "FW_STATE": "Firewall is disabled. (State = 0)"}):
            with self.subTest(fw=fw):
                shutil.rmtree(where / "bin", ignore_errors=True)
                self.sd_stage(**fw)
                self.assertFalse((where / "bin/python3").exists())

                result = self.sd_stage("--apply", **fw)

                self.assertIn(f"  MISSING sd-serve python on its PATH, {where}/bin/python3 — "
                              f"the firewall allows {exe}", result.stdout)
                self.assertEqual(str((where / "bin/python3").readlink()), exe)
                self.assertIn(f"  ok      sd-serve python {where}/bin/python3",
                              self.sd_stage(**fw).stdout)
        self.assertEqual(len(self.uv_calls()), 1)

    def test_the_sd_stage_without_uv_says_so_and_installs_nothing(self):
        result = self.run_verb("update", "sd", "--apply")

        self.assertIn("  --      no uv to install it (the brew stage installs uv)", result.stdout)
        self.assertNotIn("python install", result.stdout)

    def unpin_calls(self):
        log = pathlib.Path(f"{self.pins}.unpin")
        return log.read_text().splitlines() if log.exists() else []

    def test_a_pin_the_old_stage_made_is_unpinned_under_apply(self):
        """sd:6433 review: a machine the old stage ran on keeps an older
        python pinned, and a bare `brew upgrade` fails on a dependent that
        needs a newer one. A pin made by hand on another formula stays; the
        serving python's goes too (sd:7059)."""
        self.pins.write_text("pin python@3.12\npin python@3.15\npin opencode\npin jq\n")
        dry = self.run_verb("update", "brew", formulae="opencode jq")

        self.assertIn("DIFFERS python@3.12 pinned", dry.stdout)
        self.assertIn("DIFFERS opencode pinned", dry.stdout)
        self.assertIn("DIFFERS python@3.15 pinned", dry.stdout)
        self.assertNotIn("jq pinned", dry.stdout)
        self.assertEqual(self.unpin_calls(), [])

        result = self.run_verb("update", "brew", "--apply", formulae="opencode jq")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.unpin_calls(), ["unpin python@3.12", "unpin python@3.15", "unpin opencode"])
        again = self.run_verb("update", "brew", formulae="opencode jq")
        self.assertNotIn("pinned", again.stdout)

    def test_status_counts_a_pin_the_old_stage_made_as_drift(self):
        self.pins.write_text("pin python@3.15\n")
        pinned = self.run_verb("status")
        self.pins.write_text("")
        clean = self.run_verb("status")

        self.assertIn("  pinned  : python@3.15", pinned.stdout)
        self.assertNotIn("pinned  :", clean.stdout)
        drift = [int(r.stdout.split("drift   : ")[1].split()[0]) for r in (pinned, clean)]
        self.assertEqual(drift[0] - drift[1], 1)

    def test_a_pin_list_brew_cannot_give_unpins_nothing(self):
        """sd:3536: a failed list is unknown, not "nothing pinned"."""
        result = self.run_verb("update", "brew", "--apply", PINNED_RC="1")

        self.assertIn("FAILED  brew stage: brew could not list its pins; none unpinned", result.stdout)
        self.assertEqual(self.unpin_calls(), [])
        status = self.run_verb("status", PINNED_RC="1")
        self.assertIn("pinned  : unknown (brew could not list its pins)", status.stdout)

    def alias_profile(self):
        """The profile names python, an alias of the installed python@3.15."""
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("python\n")
        return {"ALIASES": "python=python@3.15"}

    def test_a_formula_named_by_its_alias_is_installed(self):
        """sd:7093: `brew list` prints python@3.15, so the profile's python
        read as missing and was installed again every night."""
        env = self.alias_profile()

        result = self.run_verb("update", "brew", "--apply", **env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  ok      python (python@3.15)\n", result.stdout)
        self.assertNotIn("MISSING python", result.stdout)
        self.assertNotIn("install python", self.pins.read_text() if self.pins.exists() else "")

    def test_status_counts_an_aliased_formula_neither_missing_nor_extra(self):
        """sd:7093: status read python as missing and python@3.15, a leaf
        installed on request, as extra."""
        env = self.alias_profile()

        result = self.run_verb("status", LEAVES="python@3.15", **env)

        block = result.stdout.split("brew formulae\n", 1)[1].split("casks\n", 1)[0]
        self.assertEqual(block, "  ok      in sync\n", result.stdout)

    def test_a_formula_brew_info_cannot_resolve_is_unknown_not_installed(self):
        """A failed probe is no "no" (sd:3536): nothing is installed, and the
        run fails naming it."""
        env = self.alias_profile()

        result = self.run_verb("update", "brew", "--apply", INFO_RC="1", **env)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  brew stage: brew could not tell whether python is installed or pours from "
                      "a bottle; not installed", result.stdout)
        self.assertNotIn("install python", self.pins.read_text() if self.pins.exists() else "")
        status = self.run_verb("status", INFO_RC="1", **env)
        self.assertIn("  unknown : python\n", status.stdout)

    def missing_formula(self):
        """The profile names example-formula, which is not installed."""
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("example-formula\n")

    def installs(self):
        text = self.pins.read_text() if self.pins.exists() else ""
        return [line for line in text.splitlines() if line.startswith("install ")]

    def test_a_missing_formula_that_pours_from_bottles_is_installed(self):
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", DEPS="example-dep")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  MISSING example-formula\n", result.stdout)
        self.assertEqual(self.installs(), ["install --formula example-formula"])

    def test_an_install_removes_no_old_keg(self):
        """sd:14143: an install can upgrade python as a dependency, and brew
        then removed the keg running services use."""
        log = self.stubs.parent / "cleanup.log"
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("example-formula\n")
        self.run_verb("update", "brew", "--apply", CLEANUP_LOG=str(log))
        installs = [line for line in log.read_text().splitlines() if line.startswith("install")]
        self.assertTrue(installs)
        self.assertEqual(set(installs), {"install 1"})

    def test_a_dependent_an_install_left_unloadable_fails_the_stage(self):
        """sd:10895: an install upgraded simdjson with the dependents check
        off, and node, linked to the old library, aborted in dyld."""
        self.missing_formula()
        linkage = ("==> Checking example-dep linkage\n==> Checking node linkage\nMissing libraries:\n"
                   "  /opt/homebrew/opt/simdjson/lib/libsimdjson.37.dylib\n")

        result = self.run_verb("update", "brew", "--apply", LINKAGE=linkage, LINKAGE_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("  missing /opt/homebrew/opt/simdjson/lib/libsimdjson.37.dylib\n", result.stdout)
        self.assertIn("FAILED  brew stage: node cannot load a library a dependency upgrade moved; "
                      "run: brew reinstall node (exit 1)", result.stdout)

    def test_a_dependency_s_removed_library_fails_the_stage(self):
        """sd:10895 review: brew files simdjson's removed library under
        `Broken dependencies` (linkage_checker.rb dylib_to_dep), not
        `Missing libraries`; read as no answer, it hid the formula."""
        self.missing_formula()
        linkage = ("==> Checking example-dep linkage\nUndeclared dependencies with linkage:\n  example-lib\n"
                   "==> Checking node linkage\nBroken dependencies:\n"
                   "  /opt/homebrew/opt/simdjson/lib/libsimdjson.37.dylib (simdjson)\n"
                   "Unwanted system libraries:\n  /usr/lib/libexample.dylib\n")

        result = self.run_verb("update", "brew", "--apply", LINKAGE=linkage, LINKAGE_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("  missing /opt/homebrew/opt/simdjson/lib/libsimdjson.37.dylib (simdjson)\n", result.stdout)
        self.assertNotIn("missing example-lib", result.stdout)
        self.assertNotIn("missing /usr/lib/libexample.dylib", result.stdout)
        self.assertIn("FAILED  brew stage: node cannot load a library a dependency upgrade moved; "
                      "run: brew reinstall node (exit 1)", result.stdout)
        self.assertNotIn("gave no answer", result.stdout)

    def test_linkage_findings_that_load_pass_the_stage(self):
        """sd:10895 review: --test exits 1 on any label, undeclared and
        indirect dependencies too; those load, so no failure."""
        self.missing_formula()
        linkage = ("==> Checking example-dep linkage\nUndeclared dependencies with linkage:\n  example-lib\n"
                   "==> Checking node linkage\nIndirect dependencies with linkage:\n  example-other\n")

        result = self.run_verb("update", "brew", "--apply", LINKAGE=linkage, LINKAGE_RC="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  ok      every formula loads its libraries\n", result.stdout)

    def test_a_linkage_check_that_errors_is_no_answer(self):
        """Exit 1 from an error, not from findings, checked nothing."""
        self.missing_formula()
        linkage = "==> Checking example-dep linkage\nError: example failure\n"

        result = self.run_verb("update", "brew", "--apply", LINKAGE=linkage, LINKAGE_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  brew stage: brew linkage --test gave no answer after an install; "
                      "dependents unchecked (exit 1)", result.stdout)

    def test_a_linkage_check_with_no_answer_fails_the_stage(self):
        """A failed probe is no "all loads" (sd:3536)."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", LINKAGE_RC="2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  brew stage: brew linkage --test gave no answer after an install; "
                      "dependents unchecked (exit 2)", result.stdout)

    def test_the_linkage_check_runs_only_after_an_install(self):
        """Every keg's scan costs time; only an install with the
        dependents check off moves a library under a dependent."""
        self.missing_formula()
        calls = str(self.stubs.parent / "calls")

        installed = self.run_verb("update", "brew", "--apply", CALLS=calls)
        self.assertIn("  ok      every formula loads its libraries\n", installed.stdout)
        self.assertEqual([c for c in self.calls() if c.startswith("linkage")], ["linkage --test auto=1 deps=1"])

        (self.stubs.parent / "calls").unlink()
        self.run_verb("update", "brew", CALLS=calls)
        self.assertEqual([c for c in self.calls() if c.startswith("linkage")], [])

    def test_a_formula_to_build_from_source_waits_for_the_upgrade(self):
        """sd:7103: an Intel Mac has no bottles, and one `brew install node`
        built llvm, rust and node for 3 h; the nightly stage's 1800 s bound
        killed it. By ruling only the weekly upgrade builds from source."""
        self.missing_formula()
        for unbottled in ("example-formula", "example-dep"):
            with self.subTest(unbottled=unbottled):
                self.pins.unlink(missing_ok=True)
                result = self.run_verb("update", "brew", "--apply", DEPS="example-dep", UNBOTTLED=unbottled)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("  DIFFERS example-formula needs a source build; the weekly upgrade installs it\n",
                              result.stdout)
                self.assertEqual(self.installs(), [])

    def test_a_bottle_brew_cannot_tell_installs_nothing_and_fails(self):
        """A failed probe is no "no" (sd:3536), and no "yes"."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", DRY_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  brew stage: brew could not tell whether example-formula is installed or "
                      "pours from a bottle; not installed", result.stdout)
        self.assertEqual(self.installs(), [])

    def test_status_reports_a_source_build_as_attention_not_missing(self):
        """sd:7103: the formula waits for the weekly run by ruling, so the
        nightly status names it for attention and does not fail on it."""
        self.missing_formula()

        result = self.run_verb("status", "--fail-on-drift", UNBOTTLED="example-formula")

        block = result.stdout.split("brew formulae\n", 1)[1].split("casks\n", 1)[0]
        self.assertEqual(block, "  DIFFERS example-formula needs a source build; the weekly upgrade installs it\n",
                         result.stdout)
        self.assertRegex(result.stdout, r"SD_REPORT_ATTENTION: drift on \S+: DIFFERS example-formula needs a "
                                        r"source build; the weekly upgrade installs it\n")

    def test_the_upgrade_installs_a_missing_formula_with_the_long_bound(self):
        """sd:7103: the weekly sweep builds what the brew stage left, bounded
        at 6 h, twice the 3 h measured on an Intel Mac."""
        self.missing_formula()

        result = self.run_verb("upgrade", "--apply", UNBOTTLED="example-formula")

        self.assertEqual(self.installs(), ["install --formula example-formula"], result.stdout + result.stderr)
        for command in ("brew upgrade --formula", "brew install --formula example-formula"):
            self.assertRegex(result.stderr, r"\[step \d\d:\d\d:\d\d\] " + command + r" \(bound 21600s\)")

    def test_a_week_with_only_a_missing_formula_is_no_quiet_week(self):
        """sd:7103: upgrade-report skipped the sweep when nothing was
        outdated, so a formula the brew stage left to it never got built."""
        self.missing_formula()
        write_exec(self.stubs / "mas", "#!/bin/sh\nexit 0\n")

        result = self.run_verb("upgrade-report", UNBOTTLED="example-formula", INSTALLS_STICK="1")

        self.assertNotIn("nothing outdated", result.stdout)
        self.assertEqual(self.installs(), ["install --formula example-formula"], result.stdout + result.stderr)
        self.assertIn("\ninstalled (formula):\n  example-formula\n", result.stdout)
        self.assertNotIn("still missing", result.stdout)

    def test_a_failed_install_brew_cannot_recheck_is_not_reported_installed(self):
        """sd:7132: the snapshot after the sweep failed, so it was empty, and
        the report listed the formula whose install failed as installed."""
        self.missing_formula()
        write_exec(self.stubs / "mas", "#!/bin/sh\nexit 0\n")

        result = self.run_verb("upgrade-report", INSTALL_RC="1", INFO_RC_AFTER_INSTALL="1")

        self.assertEqual(self.installs(), ["install --formula example-formula"], result.stdout + result.stderr)
        self.assertNotIn("installed (formula)", result.stdout)
        self.assertIn("\nmissing (formula): unknown, the list did not answer\n", result.stdout)
        self.assertIn("outdated list failed (missing)", result.stdout)

    def calls(self):
        path = self.stubs.parent / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_the_install_reads_the_homebrew_state_its_bottle_check_read(self):
        """sd:7103 review: the check ran with auto-update off and the install
        with it on, so the install could refresh to a version the check
        never saw, with no bottle, and build it in the nightly run."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", CALLS=str(self.stubs.parent / "calls"))

        self.assertEqual(self.installs(), ["install --formula example-formula"], result.stdout + result.stderr)
        formula = [c for c in self.calls() if "example-formula" in c and not c.startswith("info --json")]
        self.assertEqual(formula, ["install --dry-run --formula example-formula auto=1 deps=1",
                                   "info --formula example-formula auto=1 deps=1",
                                   "install --formula example-formula auto=1 deps=1"])

    def test_each_formula_is_checked_after_the_install_before_it(self):
        """sd:7103 review: the checks ran in a pipeline beside the installs,
        so a check could read the state before an install that was still
        running."""
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("example-a\nexample-b\n")

        self.run_verb("update", "brew", "--apply", CALLS=str(self.stubs.parent / "calls"), INSTALL_SLEEP="2")

        calls = [c.rsplit(" auto=", 1)[0] for c in self.calls()]
        done = calls.index("done install --formula example-a")
        self.assertEqual([c for c in calls[:done] if "example-b" in c], [], calls)
        self.assertIn("install --formula example-b", calls[done:])

    def test_a_dependent_to_rebuild_for_broken_linkage_defers_the_formula(self):
        """Lead review of sd:7103: after an install brew rebuilds a dependent
        with broken linkage from source, bottle or not; the dry run's
        heading for it was read as the end of the plan."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", DRY_BROKEN="example-dependent")

        self.assertIn("  DIFFERS example-formula needs a source build; the weekly upgrade installs it\n",
                      result.stdout)
        self.assertEqual(self.installs(), [])

    def test_the_weekly_install_keeps_the_dependents_check(self):
        """The weekly sweep may build, so it still rebuilds broken dependents
        and refreshes Homebrew first."""
        self.missing_formula()

        result = self.run_verb("upgrade", "--apply", CALLS=str(self.stubs.parent / "calls"))

        self.assertIn("install --formula example-formula auto=on deps=on", self.calls(), result.stdout + result.stderr)

    def test_a_dependency_upgrade_that_needs_a_build_defers_the_formula(self):
        """An install also upgrades an outdated dependency; one with no bottle
        builds, so the formula waits for the weekly run."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", DEPS_UPGRADE="example-old", UNBOTTLED="example-old")

        self.assertIn("  DIFFERS example-formula needs a source build; the weekly upgrade installs it\n",
                      result.stdout)
        self.assertEqual(self.installs(), [])

    def test_a_dependency_installed_with_options_defers_the_formula(self):
        """Lead review of sd:7103: brew builds a dependency from source when
        its installed keg was built with options, which an upgrade keeps
        (formula_installer.rb install_bottle_for?), though brew info marks
        it `(bottled)`."""
        self.missing_formula()

        result = self.run_verb("update", "brew", "--apply", DEPS_UPGRADE="example-old", OPTIONS="example-old")

        self.assertIn("  DIFFERS example-formula needs a source build; the weekly upgrade installs it\n",
                      result.stdout)
        self.assertEqual(self.installs(), [])

    def test_a_malformed_formula_record_is_unknown_not_missing(self):
        """Lead review of sd:7103: a null record, or an installed one with no
        full_name, exited 1, read as "not installed", and installed it."""
        self.missing_formula()
        records = ('{"formulae": [null]}',
                   '{"formulae": [{"name": "example-formula", "installed": [{"version": "1"}]}]}',
                   '{"formulae": [{"full_name": "example-formula", "installed": null}]}')
        for record in records:
            with self.subTest(record=record):
                self.pins.unlink(missing_ok=True)
                result = self.run_verb("update", "brew", "--apply", INFO_JSON=record)

                self.assertIn("FAILED  brew stage: brew could not tell whether example-formula is installed "
                              "or pours from a bottle; not installed", result.stdout)
                self.assertEqual(self.installs(), [])

    def test_a_list_brew_cannot_give_changes_nothing(self):
        """sd:3536: read as empty, a failed list installed every formula again."""
        (self.config_root / "machine-setup/profiles/personal.brew").write_text("jq\n")
        result = self.run_verb("update", "brew", "--apply", LIST_RC="1")

        self.assertIn("FAILED  brew stage: brew could not list what is installed; nothing changed",
                      result.stdout)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(self.pins.exists(), self.pins.read_text() if self.pins.exists() else "")

    def test_a_brew_call_that_hangs_ends_at_its_bound_and_names_itself(self):
        """sd:3536: an unattended brew stage bounds each brew call."""
        result = self.run_verb("update", "brew", "--apply", LIST_HANG="1",
                               MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND))

        self.assertRegex(result.stderr, rf"\[step [\d:]+\] brew list --formula \(bound {STALL_BOUND}s\)")
        self.assertRegex(result.stderr, r"\[step [\d:]+\] brew list --formula exited 124")
        self.assertFalse(self.pins.exists(), self.pins.read_text() if self.pins.exists() else "")


if __name__ == "__main__":
    unittest.main()
