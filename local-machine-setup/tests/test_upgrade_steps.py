"""A brew or mas step that hangs names itself and ends at its bound (sd:2660).

On some nights macOS stops answering permission checks for launchd jobs, and
a brew call then hangs. upgrade-report captures the sweep's output for its
mail, so the job log said nothing until the job's two-hour limit killed it.

The script runs from a copy of this folder under a temporary root, beside a
copy of lib/ and a stub notify.sh that only logs, so no mail leaves. `brew`
and `mas` are stubs on PATH.
"""

import json
import os
import pathlib
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unittest

from tests import fixture_config
from tests.fixture_config import STALL, STALL_BOUND
from tests import plist_tools
from tests.test_brew_stage import CODESIGN_STUB, SERVED_STUB, SUDO_N_STUB

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
LIB = FOLDER.parent / "lib"

# One formula is outdated, so upgrade-report runs the sweep. With BREW_HANG
# set, `brew upgrade` never finishes; with BREW_QUIET, nothing is outdated.
# BREW_GREEDY_CASK names a cask with `auto_updates true`: brew lists it as
# outdated only when asked with --greedy; with BREW_CASKS_DONE, an
# `upgrade --cask --greedy` clears it (sd:7058 names the casks it upgrades). STUB_PINNED names an outdated
# formula pinned by hand, which machine-setup no longer reads (sd:6433).
# BREW_OUTDATED renames the outdated formula; BREW_UPGRADES_ALL makes
# `brew upgrade` clear it; BREW_CLEANUP_FAIL fails `brew cleanup`.
# CLAUDE_LINK and CLAUDE_NEW: `brew upgrade --cask --greedy` relinks the
# claude cask's binary to its new Caskroom path (sd:4738).
# BREW_FAIL names one call, its arguments as logged, that exits 1. BREW_SUDO
# names one call that prints what sudo prints with no terminal and exits 1
# (sd:5046); with STUB_SUDO_HANG it then stalls. MAS_SUDO is mas's. A stall
# ends its bound at once (fixture_config.STALL); with BREW_WAIT, `brew
# upgrade` waits for a signal instead. BREW_SLOW names one call that answers
# 4 s late, past the 2 s bound these cases had: a loaded machine (sd:6253).
# BREW_PKG names a cask whose installer calls sudo (sd:6312): upgrading it
# needs SUDO_ASKPASS to print STUB_PASSWORD, or it refuses as sudo does with
# no terminal. Each upgrade call made with SUDO_ASKPASS set is logged in
# $BREW_LOG.askpass; an upgraded BREW_PKG leaves the outdated list.
# BREW_INFO is what `brew info --json=v2 --installed --cask` prints.
# BREW_BUILD_FAIL names one call that prints BREW_BUILD_TEXT on stderr and
# exits 1, as a formula whose build fails does (sd:7056).
# BREW_FORMULAE is what `brew list --formula` prints, space-separated.
# BREW_TWIN names an installed formula with a cask of the same name: a
# `brew tab` with no --formula takes the cask, which is not installed.
SUDO_REFUSED = r"""
if [ "$*" = "$STUB_SUDO" ]; then
  echo "sudo: a terminal is required to read the password; either use the -S option to read from standard input or configure an askpass helper" >&2
  echo "sudo: a password is required" >&2
  [ -z "$STUB_SUDO_HANG" ] || stall
  exit 1
fi
"""

BREW_STUB = "#!/bin/sh\n" + STALL + r"""echo "$*" >> "$BREW_LOG"
[ "$*" != "$BREW_SLOW" ] || sleep 4
[ "$*" != "$BREW_FAIL" ] || exit 1
[ "$*" != "$BREW_BUILD_FAIL" ] || { printf '%s\n' "$BREW_BUILD_TEXT" >&2; exit 1; }
""" + SUDO_REFUSED.replace("STUB_SUDO\"", "BREW_SUDO\"") + r"""
case "$*" in
  "upgrade --cask"*) [ -z "$SUDO_ASKPASS" ] || echo "$*" >> "$BREW_LOG.askpass" ;;
esac
case "$*" in
  "upgrade --cask --greedy"|"upgrade --cask --greedy $BREW_PKG")
    if [ -n "$BREW_PKG" ] && [ ! -e "$BREW_LOG.pkg" ]; then
      if [ -n "$SUDO_ASKPASS" ] && [ "$("$SUDO_ASKPASS" "Password:")" = "$STUB_PASSWORD" ]; then
        : > "$BREW_LOG.pkg"
      else
        echo "sudo: a terminal is required to read the password; either use the -S option to read from standard input or configure an askpass helper" >&2
        echo "sudo: a password is required" >&2
        exit 1
      fi
    fi ;;
esac
case "$*" in
  "outdated --formula --quiet") [ -n "$BREW_QUIET" ] || [ -e "$BREW_LOG.upgraded" ] || echo "${BREW_OUTDATED:-example-formula}"
                                [ -z "$STUB_PINNED" ] || echo "$STUB_PINNED" ;;
  "list --pinned") [ -z "$STUB_PINNED" ] || echo "$STUB_PINNED" ;;
  "outdated --cask --greedy --quiet") [ -z "$BREW_GREEDY_CASK" ] || [ -e "$BREW_LOG.casks" ] || echo "$BREW_GREEDY_CASK"
                                     [ -z "$BREW_PKG" ] || [ -e "$BREW_LOG.pkg" ] || echo "$BREW_PKG" ;;
  "upgrade --cask --greedy"*) [ -z "$CLAUDE_NEW" ] || ln -sf "$CLAUDE_NEW" "$CLAUDE_LINK"
                              [ -z "$BREW_CASKS_DONE" ] || : > "$BREW_LOG.casks" ;;
  --cellar) [ -z "$BREW_CELLAR" ] || echo "$BREW_CELLAR" ;;
  --prefix) echo "${BREW_PREFIX:-/opt/homebrew}" ;;
  "tab --formula "*) ;;
  "tab "*" $BREW_TWIN") echo "Warning: Treating $BREW_TWIN as a cask." >&2
                      echo "Error: $BREW_TWIN is not installed." >&2; exit 1 ;;
  "list --formula") [ -z "$BREW_FORMULAE" ] || printf '%s\n' $BREW_FORMULAE ;;
  "info --json=v2 --installed --cask") if [ -n "$BREW_INFO" ]; then echo "$BREW_INFO"; else echo '{"casks": []}'; fi ;;
  "cleanup --prune=all") echo "cleanup $HOMEBREW_NO_CLEANUP_FORMULAE" >> "$BREW_LOG.keep"
                         [ -z "$BREW_CLEANUP_FAIL" ] || exit 1 ;;
  "upgrade --formula") echo "upgrade $HOMEBREW_NO_CLEANUP_FORMULAE" >> "$BREW_LOG.keep"
           echo "$HOMEBREW_NO_INSTALL_CLEANUP" >> "$BREW_LOG.install-cleanup"
           [ -z "$BREW_STARTED" ] || : > "$BREW_STARTED"
           [ -z "$BREW_UPGRADES_ALL" ] || : > "$BREW_LOG.upgraded"
           [ -z "$BREW_NEW_PYTHON" ] || mkdir -p "$BREW_NEW_PYTHON"
           [ -z "$BREW_NEW_MOSH" ] || ln -sfn "$BREW_NEW_MOSH" "$BREW_PREFIX/opt/mosh"
           [ -z "$BREW_WAIT" ] || exec sleep 60
           [ -z "$BREW_HANG" ] || stall ;;
esac
exit 0
"""

# The process list the pgrep and ps stubs read, at $PROCS: one `<pid>
# <executable path>` line per process, as `ps -ww -o comm=` gives it on macOS
# (sd:7330). `pgrep -x NAME` gives the listed pids whose executable is
# named NAME, and only those; any other pgrep or ps call is the real one.
# A process the case has not reaped yet is a zombie, and counts as ended.
ALIVE = r"""alive() {
  st=$(/bin/ps -o stat= -p "$1" 2>/dev/null) || return 1
  case $st in Z*) return 1 ;; esac
}
"""
PGREP_STUB = "#!/bin/sh\n" + ALIVE + r"""if [ "$1" = -x ] && [ $# -eq 2 ]; then
  rc=1
  while read -r pid path; do
    [ "${path##*/}" = "$2" ] && alive "$pid" && { echo "$pid"; rc=0; }
  done < "$PROCS"
  exit $rc
fi
exec /usr/bin/pgrep "$@"
"""
PS_STUB = "#!/bin/sh\n" + ALIVE + r"""if [ $# -eq 5 ] && [ "$1 $2 $3 $4" = "-ww -o comm= -p" ]; then
  while read -r pid path; do
    [ "$pid" = "$5" ] && alive "$pid" && { echo "$path"; exit 0; }
  done < "$PROCS"
  exit 1
fi
exec /bin/ps "$@"
"""
# `plutil -extract KEY raw -o - FILE` as macOS answers it: a boolean as
# true or false, and exit 1 for a key the file does not hold.
PLUTIL_STUB = r"""#!/bin/sh
[ $# -eq 6 ] && [ "$1 $3 $4 $5" = "-extract raw -o -" ] || exit 2
exec python3 -c 'import plistlib, sys
try:
    v = plistlib.load(open(sys.argv[2], "rb"))[sys.argv[1]]
except Exception:
    sys.exit(1)
print(str(v).lower() if isinstance(v, bool) else v)' "$2" "$6"
"""

# MAS_OUTDATED is what `mas outdated` prints, MAS_OUTDATED_AFTER what it
# prints once an upgrade ran, `none` for nothing. With MAS_APP_EXE, each
# upgrade logs in $MAS_LOG.app whether that executable ran (sd:7330). MAS_BUILD_FAIL names one call that prints
# MAS_BUILD_TEXT on stderr and exits 1 (sd:7071); MAS_HANG one that stalls.
MAS_STUB = "#!/bin/sh\n" + STALL + ALIVE + r"""echo "$*" >> "$MAS_LOG"
[ "$*" != "$MAS_FAIL" ] || exit 1
[ "$*" != "$MAS_HANG" ] || stall
[ "$*" != "$MAS_BUILD_FAIL" ] || { printf '%s\n' "$MAS_BUILD_TEXT" >&2; exit 1; }
""" + SUDO_REFUSED.replace("STUB_SUDO\"", "MAS_SUDO\"") + r"""
case "$*" in
  upgrade*) : > "$MAS_LOG.upgraded"
            if [ -n "$MAS_APP_EXE" ]; then
              state=quit
              while read -r pid path; do
                [ "$path" = "$MAS_APP_EXE" ] && alive "$pid" && state=running
              done < "$PROCS"
              echo $state >> "$MAS_LOG.app"
            fi ;;
  outdated) if [ -n "$MAS_OUTDATED_AFTER" ] && [ -e "$MAS_LOG.upgraded" ]; then
              [ "$MAS_OUTDATED_AFTER" = none ] || echo "$MAS_OUTDATED_AFTER"
            elif [ -n "$MAS_OUTDATED" ]; then echo "$MAS_OUTDATED"; fi ;;
esac
exit 0
"""

# The mapped files of every process, as `lsof -d txt -Fpgn` gives them: none
# of this Mac's. LSOF_FILE holds another list; LSOF_FAIL gives no answer.
LSOF_STUB = r"""#!/bin/sh
[ -z "$LSOF_FAIL" ] || exit 1
if [ -n "$LSOF_FILE" ]; then cat "$LSOF_FILE"; else printf 'p1\ng1\nftxt\nn/sbin/launchd\n'; fi
"""

# launchd with the two sd services, each `<label>.pid` in $LAUNCHD. A
# kickstart is logged there and the service's old processes leave LSOF_FILE,
# as a service restarted onto the new keg does; LAUNCHCTL_FAIL refuses it.
LAUNCHCTL_STUB = r"""#!/bin/sh
for label; do :; done
label=${label##*/}
[ -e "$LAUNCHD/$label.pid" ] || exit 113
case "$1" in
  print) [ -z "$LAUNCHCTL_PRINT_RC" ] || exit "$LAUNCHCTL_PRINT_RC"
         printf '%s = {\n\tstate = running\n\tpid = %s\n}\n' "$label" "$(cat "$LAUNCHD/$label.pid")" ;;
  kickstart) echo "$*" >> "$LAUNCHD/log"
             [ -z "$LAUNCHCTL_FAIL" ] || exit 1
             awk -v g="g$(cat "$LAUNCHD/$label.pid")" '/^p/ { p = $0; next } /^g/ { on = ($0 != g); if (on) print p }
               on { print }' "$LSOF_FILE" > "$LSOF_FILE.new"
             mv "$LSOF_FILE.new" "$LSOF_FILE" ;;
esac
"""

# rustup logs each call to RUSTUP_LOG and exits RUSTUP_RC (sd:7230).
RUSTUP_STUB = r"""#!/bin/sh
echo "$*" >> "$RUSTUP_LOG"
exit "${RUSTUP_RC:-0}"
"""

# One block per call, each ended by a "--" line. NOTIFY_FAIL fails every send.
NOTIFY_STUB = r"""#!/bin/sh
printf '%s\n' "$@" -- >> "$NOTIFY_LOG"
[ -z "$NOTIFY_FAIL" ]
"""

# The vault-grant probe. GRANTS_OUT is what it prints, GRANTS_RC its exit.
DASHBOARD_STUB = r"""#!/bin/sh
[ "$1" = grants ] || exit 2
echo "grants" >> "$BREW_LOG"
printf '%s\n' "${GRANTS_OUT:-DASHBOARD_PYTHON python3: ok, lists the vault}"
exit "${GRANTS_RC:-0}"
"""

# The AI-app inventory capture. AI_APPS_OUT is what it prints, AI_APPS_RC its
# exit; each call is logged into brew's log, so one list holds the order.
AI_APPS_STUB = r"""#!/bin/sh
echo "ai-apps $*" >> "$BREW_LOG"
printf '%s\n' "${AI_APPS_OUT:-  none}"
exit "${AI_APPS_RC:-0}"
"""

# The workspace server's update. WORKSPACE_OUT is what it prints, WORKSPACE_RC
# its exit; each call is logged into brew's log too.
WORKSPACE_STUB = r"""#!/bin/sh
echo "workspace-mcp $*" >> "$BREW_LOG"
printf '%s\n' "${WORKSPACE_OUT-workspace-mcp: up to date at v1.0.0}"
exit "${WORKSPACE_RC:-0}"
"""

# The weekly tool updates (sd:16256). TOOLS_OUT is what they print, TOOLS_RC
# their exit; each run is logged into brew's log too.
TOOLS_STUB = r"""import os, sys
with open(os.environ["BREW_LOG"], "a") as log:
    print("tool updates", file=log)
sys.stdout.write(os.environ.get("TOOLS_OUT", ""))
sys.exit(int(os.environ.get("TOOLS_RC", "0")))
"""

# `security` with the askpass item when STUB_KEYCHAIN holds its password;
# without it, exit 44 (no item), or SECURITY_RC. `-w` prints the password.
SECURITY_STUB = r"""#!/bin/sh
echo "$*" >> "$SECURITY_LOG"
[ -z "$SECURITY_RC" ] || exit "$SECURITY_RC"
[ -n "$STUB_KEYCHAIN" ] || exit 44
case " $* " in *" -w "*) echo "$STUB_KEYCHAIN" ;; esac
exit 0
"""

# `sudo -A COMMAND...` runs COMMAND as root once SUDO_ASKPASS prints
# STUB_PASSWORD; as root, mas calls no sudo of its own, so MAS_SUDO is
# cleared. Each call is logged in $MAS_LOG.sudo; any other call refuses as
# sudo does with no terminal.
SUDO_STUB = r"""#!/bin/sh
echo "$*" >> "$MAS_LOG.sudo"
if [ "$1" = -A ] && [ -n "$SUDO_ASKPASS" ] && [ "$("$SUDO_ASKPASS" "Password:")" = "$STUB_PASSWORD" ]; then
  shift
  MAS_SUDO= exec "$@"
fi
echo "sudo: a terminal is required to read the password; either use the -S option to read from standard input or configure an askpass helper" >&2
echo "sudo: a password is required" >&2
exit 1
"""

REFUSED = ("SD_DASHBOARD_PYTHON /opt/homebrew/bin/python3: cannot read /vault — macOS is asking for "
           "Documents access and nothing under launchd can answer the prompt. Grant Full Disk "
           "Access to /opt/homebrew/bin/python3 in System Settings > Privacy & Security, then "
           "restart the agent.")

OMLX_LINE = "Error: An exception occurred within a child process: SystemExit: exit"
OMLX_TEXT = "==> Upgrading omlx\nError: An exception occurred within a child process:\n  SystemExit: exit\n"
SUDO_TEXT = ("sudo: a terminal is required to read the password; either use the -S option to read from "
             "standard input or configure an askpass helper\nsudo: a password is required\n"
             "Error: Failure while executing; `/usr/bin/sudo -E -- /bin/rm -f` exited with 1.\n")

STEP = r"\[step \d\d:\d\d:\d\d\] {} \(bound {}s\)"


# The application firewall: --listapps prints each app an --unblockapp
# allowed, kept in $FW_LOG.apps; every other call is logged in $FW_LOG.
# FW_FAIL refuses that call; FW_READ_FAIL refuses --listapps; with
# FW_NO_EFFECT an --unblockapp succeeds and allows nothing. FW_MANAGED is
# the exit code of a write a managed profile refuses, 0 or not (sd:16171).
FW_STUB = r"""#!/bin/sh
if [ "$1" = --listapps ]; then
  [ -z "$FW_READ_FAIL" ] || exit 1
  [ ! -f "$FW_LOG.apps" ] || cat "$FW_LOG.apps"
  exit 0
fi
echo "$*" >> "$FW_LOG"
[ "$1" != "$FW_FAIL" ] || exit 1
[ -z "$FW_MANAGED" ] || { echo "Firewall settings cannot be modified from command line on managed Mac computers."; exit "$FW_MANAGED"; }
[ "$1" != --unblockapp ] || [ -n "$FW_NO_EFFECT" ] \
  || printf '1 : %s \n             (Allow incoming connections)\n' "$2" >> "$FW_LOG.apps"
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class UpgradeStepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.tmp_path = base
        repo = base / "repo"
        self.folder = repo / "local-machine-setup"
        shutil.copytree(FOLDER, self.folder, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copytree(LIB, repo / "lib", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        write_exec(repo / "local-notify/notify.sh", NOTIFY_STUB)
        # The dashboard is the pack's (pack sd:5987), at SD_PACK_ROOT's default.
        write_exec(base / "home/repos/platypeeps/sd-workflow/dashboard/dashboard.sh", DASHBOARD_STUB)
        write_exec(repo / "local-ai-apps/ai-apps.sh", AI_APPS_STUB)
        write_exec(repo / "local-workspace-mcp/workspace-mcp.sh", WORKSPACE_STUB)
        (self.folder / "tool_updates.py").write_text(TOOLS_STUB)
        self.home = base / "home"
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        self.brew_log = base / "brew.log"
        self.mas_log = base / "mas.log"
        self.notify_log = base / "notify.log"
        self.stubs = base / "stubs"
        write_exec(self.stubs / "brew", BREW_STUB)
        write_exec(self.stubs / "mas", MAS_STUB)
        write_exec(self.stubs / "lsof", LSOF_STUB)
        # No build of this Mac defers Xcode here; BUILD_RC=0 is one (sd:14358).
        write_exec(self.stubs / "pgrep", '#!/bin/sh\nexit "${BUILD_RC:-1}"\n')
        fixture_config.seal(self, self.stubs)
        self.cask_move = {}

    def env(self, **extra):
        return {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(),
            "BREW_LOG": str(self.brew_log),
            "MAS_LOG": str(self.mas_log),
            "NOTIFY_LOG": str(self.notify_log),
            "ST_BOUNDED_GRACE": "1",
            **self.cask_move,
            **extra,
        }

    def run_verb(self, *args, **extra):
        return subprocess.run([str(self.folder / "machine-setup.sh"), *args],
                              env=self.env(**extra), capture_output=True, text=True,
                              cwd=self.tmp.name, stdin=subprocess.DEVNULL, timeout=90)

    def sends(self):
        """Each notify call's arguments, one list per call."""
        if not self.notify_log.exists():
            return []
        calls, call = [], []
        for line in self.notify_log.read_text().splitlines():
            if line == "--":
                calls.append(call)
                call = []
            else:
                call.append(line)
        return calls

    def attention(self, result):
        """The SD_REPORT_ATTENTION reasons the run printed for its report (sd:3454)."""
        return [line.split(": ", 1)[1] for line in result.stdout.splitlines()
                if line.startswith("SD_REPORT_ATTENTION: ")]

    def findings(self, result):
        """Each attention line's finding: one line per finding, each `upgrade on <host>: ` (sd:4664)."""
        lines = self.attention(result)
        for line in lines:
            self.assertRegex(line, r"^upgrade on \S+: \S")
        return [line.split(": ", 1)[1] for line in lines]

    def claude_moves_to(self, old, new):
        """The claude-code@latest cask: `claude` on PATH links into the Caskroom
        version folder OLD, and `brew upgrade --cask --greedy` relinks it to NEW
        (sd:4738)."""
        caskroom = self.tmp_path / "Caskroom/claude-code@latest"
        for version in (old, new):
            write_exec(caskroom / version / "claude", "#!/bin/sh\nexit 0\n")
        link = self.stubs / "claude"
        link.symlink_to(caskroom / old / "claude")
        self.cask_move = {"CLAUDE_LINK": str(link), "CLAUDE_NEW": str(caskroom / new / "claude")}
        return caskroom

    def brew_calls(self):
        return self.brew_log.read_text().splitlines() if self.brew_log.exists() else []

    def test_a_hung_step_is_logged_stopped_and_the_sweep_goes_on(self):
        result = self.run_verb("upgrade", "--apply",
                               MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND), BREW_HANG="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(result.stderr, STEP.format("brew upgrade --formula", STALL_BOUND))
        self.assertIn(f"timed out after {STALL_BOUND}s: brew upgrade", result.stderr)
        self.assertEqual(self.brew_calls(),
                         ["update", "list --pinned", "upgrade --formula", "outdated --cask --greedy --quiet",
                          "cleanup --prune=all"])
        self.assertEqual(self.mas_log.read_text(), "outdated\n")
        self.assertIn("failed steps: brew upgrade", result.stdout)

    def test_a_slow_step_that_answers_is_no_stall(self):
        """A loaded machine slows a step that answers: only the hung step
        fails, never one cut off at the bound (sd:6253)."""
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND),
                               BREW_HANG="1", BREW_SLOW="update")

        self.assertIn("failed steps: brew upgrade\n", result.stdout)
        self.assertNotIn("brew update exited", result.stderr)

    def test_the_sweep_runs_no_native_claude_update(self):
        """sd:4738: Claude Code is the claude-code@latest cask, which
        `brew upgrade --cask --greedy` moves; a native install left behind is
        not updated by the sweep."""
        write_exec(self.home / ".local/bin/claude", f'#!/bin/sh\necho "claude $*" >> {self.brew_log}\n')
        result = self.run_verb("upgrade", "--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.brew_calls(),
                         ["update", "list --pinned", "upgrade --formula", "outdated --cask --greedy --quiet",
                          "cleanup --prune=all"])
        self.assertNotIn("claude update", result.stderr)

    def test_a_quiet_week_runs_no_native_claude_update(self):
        """sd:4738: upgrade-report returns before the sweep when nothing is
        outdated, and runs no update of its own."""
        write_exec(self.home / ".local/bin/claude", f'#!/bin/sh\necho "claude $*" >> {self.brew_log}\n')
        result = self.run_verb("upgrade-report", BREW_QUIET="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing outdated", result.stdout)
        self.assertEqual(self.brew_calls().count("claude update"), 0, self.brew_calls())
        self.assertFalse(self.notify_log.exists())

    def test_each_step_has_its_own_default_bound(self):
        result = self.run_verb("upgrade", "--apply", BREW_GREEDY_CASK="example-cask",
                               MAS_OUTDATED="497799835 Example App (1.0 -> 1.1)")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for command, bound in (("brew update", 600), ("brew upgrade --formula", 21600),
                               ("brew upgrade --cask --greedy example-cask", 1800),
                               ("brew cleanup --prune=all", 600), ("mas outdated", 300),
                               ("mas upgrade 497799835", 600)):
            self.assertRegex(result.stderr, STEP.format(re.escape(command), bound))

    def test_a_self_updating_cask_is_outdated_and_upgraded(self):
        """sd:3062: casks with `auto_updates true` move in the weekly run too,
        so the outdated lists and the quiet-week check ask with --greedy."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", BREW_GREEDY_CASK="example-cask")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("nothing outdated", result.stdout)
        self.assertIn("outdated --cask --greedy --quiet", self.brew_calls())
        self.assertIn("upgrade --cask --greedy example-cask", self.brew_calls())
        self.assertNotIn("outdated --cask --quiet", self.brew_calls())

    def test_the_report_names_a_hung_step_and_needs_attention(self):
        result = self.run_verb("upgrade-report", MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND), BREW_HANG="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # stderr is the job log; the sweep's own output goes into the report.
        self.assertRegex(result.stderr, STEP.format("brew upgrade --formula", STALL_BOUND))
        self.assertIn(f"timed out after {STALL_BOUND}s: brew upgrade", result.stdout)
        found = self.findings(result)
        self.assertTrue(any(f.startswith("still outdated (") for f in found), found)
        self.assertEqual([f for f in found if not f.startswith("still outdated (")], [found[-1]])
        self.assertRegex(found[-1], r"^upgrade sweep failed \[\d+\]$")
        self.assertEqual(self.sends(), [])

    def test_the_report_carries_the_grants_result(self):
        """sd:3062: the weekly report says whether the vault grants held."""
        cellar = pathlib.Path(self.tmp.name) / "Cellar"
        (cellar / "python@3.14/3.14.0").mkdir(parents=True)
        result = self.run_verb("upgrade-report", BREW_CELLAR=str(cellar),
                               BREW_NEW_PYTHON=str(cellar / "python@3.14/3.14.1"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sends(), [])
        self.assertIn("TCC grants (dashboard.sh grants, exit 0)", result.stdout)
        self.assertIn("DASHBOARD_PYTHON python3: ok, lists the vault", result.stdout)
        self.assertIn(f"new python Cellar path: {cellar}/python@3.14/3.14.1", result.stdout)

    def test_a_missing_grant_names_what_to_regrant_and_needs_attention(self):
        """sd:3062: the report names the binary and the permission, and
        sd:3454 sends it to Reports and Today instead of a push; the job
        still exits 0."""
        caskroom = self.claude_moves_to("1.0.0", "1.0.1")
        result = self.run_verb("upgrade-report", GRANTS_OUT=REFUSED, GRANTS_RC="1", NOTIFY_FAIL="1",
                               BREW_GREEDY_CASK="claude-code@latest", BREW_CASKS_DONE="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sends(), [])
        self.assertIn("  Full Disk Access: /opt/homebrew/bin/python3", result.stdout)
        self.assertIn(f"Claude Code: {caskroom / '1.0.0/claude'} -> {caskroom / '1.0.1/claude'}", result.stdout)
        self.assertIn("TCC grants (dashboard.sh grants, exit 1)", result.stdout)
        self.assertEqual(self.findings(result), ["still outdated (formula): example-formula",
                                                 "TCC re-grant needed: Full Disk Access: /opt/homebrew/bin/python3"])

    def test_a_satellite_skips_the_grants_probe(self):
        """sd:8248: a satellite runs no dashboard and has no vault, so the
        probe could never pass there."""
        hub = self.home / ".config/sd/hub.json"
        hub.parent.mkdir(parents=True)
        hub.write_text('{"host": "hub.example.test"}\n')
        result = self.run_verb("upgrade-report", BREW_QUIET="1", GRANTS_OUT=REFUSED, GRANTS_RC="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("grants", self.brew_calls())
        self.assertIn("TCC grants: skipped: satellite runs no dashboard", result.stdout)
        self.assertEqual(self.attention(result), [])

    def test_a_quiet_week_with_a_missing_grant_needs_attention_and_exits_0(self):
        """The grants probe runs in a quiet week too."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", GRANTS_OUT=REFUSED, GRANTS_RC="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing outdated", result.stdout)
        self.assertEqual(self.sends(), [])
        self.assertIn("  Full Disk Access: /opt/homebrew/bin/python3", result.stdout)
        self.assertEqual(len(self.attention(result)), 1, result.stdout)

    def test_a_grant_still_to_redo_after_the_update_night_keeps_the_reason(self):
        """sd:4182: the upgrade that dropped the grant shows only on its own
        night; the grant still to redo the next night is the same finding.
        The cask moves in the sweep, and the stub's upgrade clears the
        outdated list, so the next night is quiet (sd:4738)."""
        caskroom = self.claude_moves_to("1.0.0", "1.0.1")
        update_night = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", GRANTS_OUT=REFUSED, GRANTS_RC="1",
                                    BREW_GREEDY_CASK="claude-code@latest", BREW_CASKS_DONE="1")
        next_night = self.run_verb("upgrade-report", GRANTS_OUT=REFUSED, GRANTS_RC="1")
        self.assertIn(f"Claude Code: {caskroom / '1.0.0/claude'} -> {caskroom / '1.0.1/claude'}", update_night.stdout)
        self.assertNotIn(f"-> {caskroom / '1.0.1/claude'}", next_night.stdout)
        self.assertIn("nothing outdated", next_night.stdout)
        self.assertEqual(self.findings(update_night), ["TCC re-grant needed: Full Disk Access: /opt/homebrew/bin/python3"])
        self.assertEqual(self.attention(next_night), self.attention(update_night))

    def test_another_grant_to_redo_gives_another_reason(self):
        """sd:4182 review round 1, class pass: each producer's checksum must
        read inputs that exist and move with their content at the same
        count. One grant to redo for another binary is another finding."""
        python = self.run_verb("upgrade-report", BREW_QUIET="1", GRANTS_OUT=REFUSED, GRANTS_RC="1")
        node = self.run_verb("upgrade-report", BREW_QUIET="1", GRANTS_RC="1",
                             GRANTS_OUT=REFUSED.replace("/opt/homebrew/bin/python3", "/opt/homebrew/bin/node"))
        for run in (python, node):
            self.assertNotIn("No such file", run.stderr)
            [finding] = self.findings(run)
            self.assertRegex(finding, r"^TCC re-grant needed: Full Disk Access: /opt/homebrew/bin/\S+$")
        self.assertNotEqual(self.attention(node), self.attention(python))

    def test_a_failed_sweep_step_needs_attention_with_nothing_left(self):
        """Review of sd:3537: a failed `brew cleanup` with every package
        upgraded exited 0 and asked nothing."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_CLEANUP_FAIL="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("upgrade sweep exited nonzero", result.stdout)
        [finding] = self.findings(result)
        self.assertRegex(finding, r"^upgrade sweep failed \[\d+\]$")

    def test_profile_formulae_are_marked_on_request_before_cleanup(self):
        """sd:8247: brew cleanup also autoremoves, and took a profile
        formula whose tab said it came in as a dependency. The sweep marks
        each installed profile formula first, and no other formula."""
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_PROFILE="work",
                               BREW_FORMULAE="jq example-dep")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.brew_calls()
        self.assertEqual([c for c in calls if c.startswith("tab ")], ["tab --formula --installed-on-request jq"])
        self.assertLess(calls.index("tab --formula --installed-on-request jq"), calls.index("cleanup --prune=all"))

    def test_a_cask_of_the_same_name_does_not_fail_the_mark(self):
        """REGRESSION (sd:16170). Homebrew gained a cask named as an
        installed formula; the untyped mark took the cask, failed, and the
        sweep skipped its cleanup."""
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_PROFILE="work",
                               BREW_FORMULAE="jq", BREW_TWIN="jq")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("cleanup --prune=all", self.brew_calls())

    def test_a_failed_mark_skips_the_cleanup(self):
        """sd:8247: autoremove must not take a formula the sweep did not mark."""
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_PROFILE="work",
                               BREW_FORMULAE="jq", BREW_FAIL="tab --formula --installed-on-request jq")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("cleanup --prune=all", self.brew_calls())
        self.assertIn("failed steps: brew tab", result.stdout)

    def test_brew_cleans_up_no_tailscale(self):
        """sd:8241: `sudo brew services start tailscale` leaves root-owned
        files in its keg, and cleanup failed on them every week. The
        upgrade cleans up too. The operator's own list is kept."""
        result = self.run_verb("upgrade", "--apply", HOMEBREW_NO_CLEANUP_FORMULAE="example-formula")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        keep = self.brew_log.with_name(self.brew_log.name + ".keep").read_text().splitlines()
        self.assertEqual(keep, ["upgrade example-formula,tailscale", "cleanup example-formula,tailscale"])
        self.assertIn("SKIP    brew cleanup of tailscale", result.stdout)

    def test_a_clean_sweep_needs_no_attention(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.attention(result), [])

    def test_the_reason_follows_the_findings_not_the_day(self):
        """sd:4182: the ingest folds a run into the open report with its reason.
        The same failed step on two nights gives one reason, so one open
        report; another failed step gives another (sd:3537: a checksum of
        "upgrade sweep failed" made a failed cleanup and a failed mas
        upgrade one report)."""
        write_exec(self.stubs / "date", '#!/bin/sh\n[ -n "$FAKE_DAY" ] && [ "$1" = "+%Y-%m-%d" ] && '
                                        '{ echo "$FAKE_DAY"; exit 0; }\nexec /bin/date "$@"\n')
        upgraded = self.brew_log.with_name(self.brew_log.name + ".upgraded")
        first = self.attention(self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_CLEANUP_FAIL="1",
                                             FAKE_DAY="2026-10-12"))
        upgraded.unlink()
        again = self.attention(self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_CLEANUP_FAIL="1",
                                             FAKE_DAY="2026-10-13"))
        upgraded.unlink()
        other = self.attention(self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", MAS_FAIL="upgrade 111",
                                             MAS_OUTDATED="111 Alpha (1.0 -> 1.1)", FAKE_DAY="2026-10-13"))
        self.assertRegex(" ".join(first), r"^upgrade on \S+: upgrade sweep failed \[\d+\]$")
        self.assertEqual(again, first)
        [failed] = [line for line in other if "upgrade sweep failed" in line]
        self.assertRegex(failed, r"^upgrade on \S+: upgrade sweep failed \[\d+\]$")
        self.assertNotEqual(other, first)

    def test_a_formula_and_a_cask_of_one_name_are_two_findings(self):
        """sd:4182 review: the lists went into the checksum unlabelled, so a
        formula and a cask of one name gave one reason."""
        formula = self.attention(self.run_verb("upgrade-report", BREW_OUTDATED="example-tool"))
        cask = self.attention(self.run_verb("upgrade-report", BREW_QUIET="1", BREW_GREEDY_CASK="example-tool"))
        self.assertRegex(" ".join(formula), r"^upgrade on \S+: still outdated \(formula\): example-tool$")
        self.assertRegex(" ".join(cask), r"^upgrade on \S+: still outdated \(cask\): example-tool$")
        self.assertNotEqual(formula, cask)
        # sd:4664: one line per package, so one of them upgraded leaves a subset (pack sd:4658 folds it).
        both = self.attention(self.run_verb("upgrade-report", BREW_OUTDATED="example-tool", BREW_GREEDY_CASK="example-tool"))
        self.assertEqual(sorted(both), sorted(formula + cask))

    def test_an_inconclusive_probe_is_reported_and_needs_no_attention(self):
        """Exit 3 is not a missing grant: the report says so and asks nothing."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1",
                               GRANTS_OUT="inconclusive: /bin/ls lists the vault too", GRANTS_RC="3")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("inconclusive: /bin/ls lists the vault too", result.stdout)
        self.assertEqual(self.attention(result), [])

    def test_the_inventory_capture_runs_after_the_upgrades_and_before_the_grants(self):
        """sd:3062: the weekly run takes over the retired ai-apps-nightly, and
        its mail carries the capture's diff."""
        result = self.run_verb("upgrade-report", AI_APPS_OUT="  + claude-code|skill|example")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.brew_calls()
        self.assertLess(calls.index("cleanup --prune=all"), calls.index("ai-apps capture"))
        self.assertLess(calls.index("ai-apps capture"), calls.index("grants"))
        self.assertIn("ai-apps inventory:", result.stdout)
        self.assertIn("+ claude-code|skill|example", result.stdout)

    def test_a_failed_capture_needs_attention_and_the_grants_still_run(self):
        result = self.run_verb("upgrade-report", AI_APPS_OUT="opencode.json does not parse", AI_APPS_RC="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("grants", self.brew_calls())
        self.assertRegex(self.findings(result)[-1], r"^inventory capture failed \[\d+\]$")
        self.assertIn("ai-apps inventory capture FAILED (exit 1)", result.stdout)

    def test_a_quiet_week_captures_and_a_failed_capture_fails_the_job(self):
        """A quiet week prints no summary, so the exit reports a failed capture."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", AI_APPS_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("ai-apps capture", self.brew_calls())
        self.assertIn("grants", self.brew_calls())
        self.assertIn("ai-apps inventory capture FAILED (exit 1)", result.stdout)

    def test_the_report_names_the_workspace_servers_old_and_new_version(self):
        """sd:16253: one bounded step of every weekly run, a quiet one too."""
        moved = "workspace-mcp: updated v1.0.0 -> v1.1.0 (abc -> def)"
        for quiet in ("", "1"):
            with self.subTest(quiet=quiet):
                self.brew_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade-report", BREW_QUIET=quiet, BREW_UPGRADES_ALL="1", WORKSPACE_OUT=moved)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.brew_calls().count("workspace-mcp update"), 1, self.brew_calls())
                self.assertIn(f"\nworkspace-mcp update (exit 0):\n  {moved}\n", result.stdout)
                self.assertRegex(result.stderr, r"workspace-mcp\.sh update \(bound 3600s\)")
                self.assertEqual(self.attention(result), [])

    def test_a_failed_workspace_update_needs_attention_and_the_grants_still_run(self):
        said = "  conflict: main.py\nworkspace-mcp: v1.1.0 conflicts with local in 1 file(s)"
        for quiet, code in (("", 0), ("1", 1)):
            with self.subTest(quiet=quiet):
                self.brew_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade-report", BREW_QUIET=quiet, BREW_UPGRADES_ALL="1",
                                       WORKSPACE_OUT=said, WORKSPACE_RC="1")

                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn("grants", self.brew_calls())
                self.assertIn("    conflict: main.py\n", result.stdout)
                self.assertEqual(self.findings(result), ["workspace-mcp update failed (exit 1): "
                                                         "v1.1.0 conflicts with local in 1 file(s)"])

    def test_a_workspace_update_that_dies_unexplained_still_needs_attention(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", WORKSPACE_OUT="Traceback", WORKSPACE_RC="1")

        self.assertEqual(self.findings(result), ["workspace-mcp update failed (exit 1): no reason given"])

    def test_the_weekly_tool_updates_run_once_and_name_each_version(self):
        """sd:16256: one bounded step of every weekly run, a quiet one too."""
        for quiet in ("", "1"):
            with self.subTest(quiet=quiet):
                self.brew_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade-report", BREW_QUIET=quiet, BREW_UPGRADES_ALL="1",
                                       TOOLS_OUT="kev: updated abc -> def\n")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.brew_calls().count("tool updates"), 1, self.brew_calls())
                self.assertIn("\nweekly tool updates (exit 0):\n  kev: updated abc -> def\n", result.stdout)
                self.assertRegex(result.stderr, r"tool_updates\.py \(bound 14400s\)")
                self.assertEqual(self.attention(result), [])

    def test_a_machine_with_no_weekly_tool_has_no_section_for_them(self):
        self.assertNotIn("weekly tool updates", self.run_verb("upgrade-report", BREW_QUIET="1").stdout)

    def test_each_failed_tool_update_needs_attention_and_the_grants_still_run(self):
        said = "  --- FAIL: TestReview\nFAILED prism: 1 -> 2 not installed\nkev: up to date\nFAILED kev: says 1\n"
        named = ["weekly update failed: prism: 1 -> 2 not installed", "weekly update failed: kev: says 1"]
        for quiet, code in (("", 0), ("1", 1)):
            for out, rc, findings in ((said, "1", named),
                                      ("Traceback\n", "1", ["weekly tool updates ended early (exit 1)"]),
                                      (said, "124", [*named, "weekly tool updates ended early (exit 124)"])):
                with self.subTest(quiet=quiet, rc=rc, out=out):
                    self.setUp()  # the brew stub remembers an upgrade
                    result = self.run_verb("upgrade-report", BREW_QUIET=quiet, BREW_UPGRADES_ALL="1",
                                           TOOLS_OUT=out, TOOLS_RC=rc)

                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertIn("grants", self.brew_calls())
                    self.assertEqual(self.findings(result), findings)

    def test_a_hand_pinned_formula_is_left_over_not_held(self):
        """sd:6433: machine-setup keeps no pins, so the sweep runs one bare
        `brew upgrade`; a pin made by hand that no older brew stage made is
        brew's to skip, and the report lists it as still outdated."""
        result = self.run_verb("upgrade-report", STUB_PINNED="example-pinned")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("unpin example-pinned", self.brew_calls())
        self.assertIn("upgrade --formula", self.brew_calls())
        self.assertNotIn("held (pinned)", result.stdout)
        self.assertIn("still outdated (formula) — held back or failed:\n  example-formula\n  example-pinned",
                      result.stdout)

    def test_the_sweep_unpins_an_older_stage_pin_before_brew_upgrade(self):
        """sd:6448: a python pin an older brew stage made fails a bare `brew
        upgrade` on a dependent that needs a newer python. The weekly upgrade
        ran before the nightly `update --apply` removed it (sd:6433)."""
        for verb in ("upgrade", "upgrade-report"):
            with self.subTest(verb=verb):
                self.brew_log.unlink(missing_ok=True)
                args = (verb, "--apply") if verb == "upgrade" else (verb,)
                result = self.run_verb(*args, STUB_PINNED="python@3.14")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                calls = self.brew_calls()
                self.assertIn("unpin python@3.14", calls)
                self.assertLess(calls.index("unpin python@3.14"), calls.index("upgrade --formula"))
                self.assertIn("  DIFFERS python@3.14 pinned\n", result.stdout)

    def test_a_dry_run_names_the_unpin_and_makes_none(self):
        result = self.run_verb("upgrade", STUB_PINNED="python@3.14")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  [dry-run] brew unpin python@3.14\n", result.stdout)
        self.assertNotIn("unpin python@3.14", self.brew_calls())

    def test_a_pin_list_or_unpin_that_fails_is_a_failed_step_not_none(self):
        """A pin list brew did not give is unknown (sd:3536); the sweep goes
        on and names the step."""
        for fail, step in (("list --pinned", "brew pin list"),
                           ("unpin python@3.14", "brew unpin python@3.14")):
            with self.subTest(fail=fail):
                self.brew_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade", "--apply", STUB_PINNED="python@3.14", BREW_FAIL=fail)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("upgrade --formula", self.brew_calls())
                self.assertRegex(result.stdout, rf"  failed steps: (.*, )?{step}(,|\n)")

    def test_an_outdated_list_that_did_not_answer_is_not_a_quiet_week(self):
        """sd:3536: a failed mas outdated read as nothing outdated."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", MAS_FAIL="outdated")

        self.assertNotIn("nothing outdated", result.stdout)
        self.assertIn("outdated (mas): unknown, the list did not answer", result.stdout)
        self.assertTrue(any("outdated list failed (mas)" in line for line in self.attention(result)),
                        self.attention(result))

    def test_a_term_mid_step_exits_without_writing_into_the_removed_temp_dir(self):
        """The job's limit ends the run; the TERM trap used to remove the
        temporary folder and return, and the run then read and wrote into it."""
        started = pathlib.Path(self.tmp.name) / "brew-started"
        # A group of its own, as cron-jobs' run_bounded gives a job: its limit
        # sends TERM to the whole group.
        process = subprocess.Popen(
            [str(self.folder / "machine-setup.sh"), "upgrade-report"],
            env=self.env(BREW_WAIT="1", BREW_STARTED=str(started)), cwd=self.tmp.name,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and os.killpg(process.pid, signal.SIGKILL))
        deadline = time.monotonic() + 20
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(started.exists(), "brew upgrade never started")

        os.killpg(process.pid, signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 143, stdout + stderr)
        self.assertNotIn("No such file or directory", stdout + stderr)
        self.assertFalse(self.notify_log.exists(), "a killed run mailed a report")

    def test_a_cask_that_needs_sudo_is_an_action_not_a_failed_sweep(self):
        """sd:5046: an unattended run has no terminal for sudo, so a cask with
        a pkg installer fails `brew upgrade --cask --greedy`. The report asks
        the operator to run the cask's upgrade in a terminal."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_GREEDY_CASK="example-cask",
                               BREW_SUDO="upgrade --cask --greedy example-cask")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("upgrade sweep exited nonzero", result.stdout)
        self.assertIn("needs sudo (cask) — run in a terminal:\n  brew upgrade --cask example-cask\n", result.stdout)
        self.assertEqual(self.findings(result), ["needs sudo, run in a terminal: brew upgrade --cask example-cask"])

    def askpass_run(self, casks, keychain="example-password", **extra):
        """upgrade-report with example-pkg outdated, its installer calling
        sudo; CASKS is the allowlist, KEYCHAIN the item's password or None."""
        self.security_log = self.tmp_path / "security.log"
        write_exec(self.stubs / "security-stub", SECURITY_STUB)
        return self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_PKG="example-pkg",
                             STUB_PASSWORD="example-password", STUB_KEYCHAIN=keychain or "",
                             MACHINE_SETUP_SUDO_CASKS=casks,
                             MACHINE_SETUP_SECURITY=str(self.stubs / "security-stub"),
                             SECURITY_LOG=str(self.security_log), **extra)

    def askpass_calls(self):
        log = pathlib.Path(f"{self.brew_log}.askpass")
        return log.read_text().splitlines() if log.exists() else []

    def test_an_allowed_cask_upgrades_with_the_keychain_password(self):
        """sd:6312: a cask on the allowlist upgrades unattended through
        SUDO_ASKPASS, which reads the login-Keychain item; the probe reads
        the item's attributes, never its password, and nothing is left
        for the greedy sweep after it."""
        result = self.askpass_run("other-cask example-pkg")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.askpass_calls(), ["upgrade --cask --greedy example-pkg"])
        self.assertNotIn("upgrade --cask --greedy", self.brew_calls())
        self.assertIn("upgraded (cask):\n  example-pkg\n", result.stdout)
        self.assertEqual(self.findings(result), [])
        probe, read = self.security_log.read_text().splitlines()
        self.assertNotIn("-w", probe.split())
        self.assertEqual(read.split()[-1], "-w")
        self.assertIn("-s machine-setup-sudo", read)
        self.assertNotIn("example-password", result.stdout + result.stderr)

    def test_without_the_keychain_item_or_the_allowlist_sudo_stays_a_finding(self):
        """sd:6312: no item, a probe that fails, or a cask off the allowlist
        keeps today's needs-sudo finding, and no askpass runs."""
        for casks, keychain, extra in (("example-pkg", None, {}),
                                       ("example-pkg", "example-password", {"SECURITY_RC": "1"}),
                                       ("other-cask", "example-password", {}),
                                       ("", "example-password", {})):
            with self.subTest(casks=casks, keychain=keychain, extra=extra):
                for log in (self.brew_log, pathlib.Path(f"{self.brew_log}.askpass")):
                    log.unlink(missing_ok=True)
                result = self.askpass_run(casks, keychain, **extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.askpass_calls(), [])
                self.assertEqual(self.findings(result),
                                 ["needs sudo, run in a terminal: brew upgrade --cask example-pkg"])
                if self.security_log.exists():
                    self.assertNotIn("-w", self.security_log.read_text().split())

    def test_the_casks_that_need_sudo_come_from_brew_info(self):
        """sd:6927: with no hand list, the askpass upgrade takes the casks
        whose artifacts hold a pkg installer or a pkgutil uninstall, or put
        a file outside a folder this user writes (/usr/local/bin on Apple
        silicon); an app in /Applications or a binary in the brew prefix
        needs no sudo. MACHINE_SETUP_SUDO_CASKS adds to the derived set."""
        info = json.dumps({"casks": [
            {"token": "example-pkg", "artifacts": [{"pkg": ["Example.pkg"]}]},
            {"token": "example-pkgutil", "artifacts": [
                {"uninstall": [{"pkgutil": "com.example.pkg", "quit": "com.example"}]},
                {"app": ["Util.app"], "target": "/Applications/Util.app"}]},
            {"token": "example-root", "artifacts": [
                {"app": ["Root.app"], "target": "/Applications/Root.app"},
                {"binary": ["/Applications/Root.app/bin/root", {"target": "/usr/local/bin/root"}],
                 "target": "/usr/local/bin/root"}]},
            {"token": "example-app", "artifacts": [
                {"app": ["Plain.app"], "target": "/Applications/Plain.app"},
                {"binary": ["/Applications/Plain.app/bin/plain"], "target": "/opt/homebrew/bin/plain"},
                {"zap": [{"trash": "/Library/Example"}]}]},
            {"token": "example-extra", "artifacts": [{"app": ["Extra.app"], "target": "/Applications/Extra.app"}]},
        ]})
        outdated = "example-root\nexample-app\nexample-pkgutil\nexample-extra"
        for casks, want in (("", ["example-root", "example-pkgutil", "example-pkg"]),
                            ("change-me", ["example-root", "example-pkgutil", "example-pkg"]),
                            ("example-extra", ["example-root", "example-pkgutil", "example-extra", "example-pkg"])):
            with self.subTest(casks=casks):
                pathlib.Path(f"{self.brew_log}.askpass").unlink(missing_ok=True)
                self.brew_log.unlink(missing_ok=True)
                result = self.askpass_run(casks, BREW_INFO=info, BREW_GREEDY_CASK=outdated)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                [call] = self.askpass_calls()
                self.assertEqual(call, "upgrade --cask --greedy " + " ".join(want))

    def test_an_uninstall_that_deletes_outside_home_or_unloads_a_kext_needs_sudo(self):
        """sd:7248: dropbox's uninstall deletes /Library/DropboxHelperTools
        and unloads a kext, so its upgrade calls sudo; the rule read only
        pkg, pkgutil and artifact targets. sd:8101: brew runs every uninstall
        delete under sudo, wherever the path is, as sdm's socket inside its
        own app in /Applications. An rmdir under $HOME or a zap needs none."""
        info = json.dumps({"casks": [
            {"token": "example-delete", "artifacts": [
                {"uninstall": [{"quit": "com.example", "delete": ["/Library/ExampleHelperTools"]}]},
                {"app": ["Delete.app"], "target": "/Applications/Delete.app"}]},
            {"token": "example-rmdir", "artifacts": [{"uninstall": [{"rmdir": "/Library/Example"}]}]},
            {"token": "example-kext", "artifacts": [{"uninstall": [{"kext": "com.example.kext"}]}]},
            {"token": "example-home", "artifacts": [
                {"uninstall": [{"rmdir": "~/Example"}]},
                {"zap": [{"trash": "/Library/Example", "rmdir": "/Library/Example"}]}]},
            {"token": "example-socket", "artifacts": [
                {"uninstall": [{"delete": "/Applications/Socket.app/Contents/Resources/socket"}]},
                {"app": ["Socket.app"], "target": "/Applications/Socket.app"}]},
        ]})
        outdated = "example-home\nexample-kext\nexample-rmdir\nexample-delete\nexample-socket"
        result = self.askpass_run("", BREW_INFO=info, BREW_GREEDY_CASK=outdated)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [call] = self.askpass_calls()
        self.assertEqual(call, "upgrade --cask --greedy example-kext example-rmdir example-delete example-socket")

    def test_an_app_store_upgrade_that_needs_sudo_names_each_app(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", MAS_SUDO="upgrade 497799835",
                               MAS_OUTDATED="497799835 Example App (1.0 -> 1.1)")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.mas_log.read_text().splitlines().count("upgrade 497799835"), 1)
        self.assertEqual(self.findings(result),
                         ["needs sudo, run in a terminal: mas upgrade 497799835  # Example App (1.0 -> 1.1)"])

    def xcode_run(self, gates=None, verb="upgrade", **extra):
        """VERB with Xcode and another app outdated; GATES is what `sd gate
        status --json` runs, None for a machine with no command pack."""
        self.mas_log.unlink(missing_ok=True)
        if gates is not None:
            write_exec(self.tmp_path / "pack/bin/sd",
                       f'#!/bin/sh\n[ "$*" = "gate status --json" ] || exit 64\n{gates}\n')
            extra["SD_PACK_ROOT"] = str(self.tmp_path / "pack")
        result = self.run_verb(verb, "--apply", **extra,
                               MAS_OUTDATED="497799835  Xcode  (27.1 -> 27.2)\n4977998351  Other  (1 -> 2)")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.mas_log.read_text().splitlines()
        return result, [call for call in calls if call.startswith("upgrade")]

    def test_a_gate_or_a_build_defers_xcode_alone(self):
        """sd:14358: `mas upgrade` swapped Xcode under a gate or a build. A
        state that cannot be read defers it too."""
        unread = "the gate status could not be read"
        for gates, extra, why in (
                ("""echo '{"holders": [{"label": "tree"}], "waiters": []}'""", {}, "a gate runs or waits (tree)"),
                ("""echo '{"holders": [], "waiters": [{"label": "tree"}]}'""", {}, "a gate runs or waits (tree)"),
                ("exit 1", {}, unread), ("echo '[]'", {}, unread), ("exit 0", {}, unread),
                (None, {"BUILD_RC": "0"}, "a build runs"),
                (None, {"BUILD_RC": "3"}, "the process list could not be read")):
            with self.subTest(gates=gates, extra=extra):
                result, upgrades = self.xcode_run(gates, **extra)
                self.assertEqual(upgrades, ["upgrade 4977998351"])
                self.assertIn(f"  SKIP    mas upgrade 497799835 (Xcode): {why}; the next run tries again\n",
                              result.stdout)

    def test_an_idle_machine_upgrades_xcode(self):
        for gates in (None, """echo '{"holders": [], "waiters": []}'"""):
            with self.subTest(gates=gates):
                result, upgrades = self.xcode_run(gates)
                self.assertEqual(upgrades, ["upgrade 497799835", "upgrade 4977998351"])
                self.assertNotIn("SKIP    mas upgrade", result.stdout)

    def test_a_deferred_xcode_stays_in_the_report(self):
        result, _ = self.xcode_run(verb="upgrade-report", BUILD_RC="0")
        self.assertIn("still outdated (mas): 497799835 Xcode (27.1 -> 27.2)", self.findings(result))

    def mas_askpass_run(self, keychain="example-password", **extra):
        """upgrade-report with one App Store app outdated, whose upgrade
        calls sudo; KEYCHAIN is the item's password or None."""
        self.security_log = self.tmp_path / "security.log"
        write_exec(self.stubs / "security-stub", SECURITY_STUB)
        write_exec(self.stubs / "sudo", SUDO_STUB)
        return self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", MAS_SUDO="upgrade 497799835",
                             MAS_OUTDATED="497799835 Example App (1.0 -> 1.1)", MAS_OUTDATED_AFTER="none",
                             STUB_PASSWORD="example-password", STUB_KEYCHAIN=keychain or "",
                             MACHINE_SETUP_SECURITY=str(self.stubs / "security-stub"),
                             SECURITY_LOG=str(self.security_log), **extra)

    def sudo_calls(self):
        log = pathlib.Path(f"{self.mas_log}.sudo")
        return log.read_text().splitlines() if log.exists() else []

    def test_an_app_store_app_upgrades_with_the_keychain_password(self):
        """sd:7248: mas upgrades need root, and an unattended run left each
        one a needs-sudo finding. With the Keychain item, each app runs as
        `sudo -A mas upgrade <id>` through sudo-askpass.sh."""
        result = self.mas_askpass_run()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sudo_calls(), [f"-A {self.stubs / 'mas'} upgrade 497799835"])
        self.assertIn("upgraded (mas):\n  497799835 Example App (1.0 -> 1.1)\n", result.stdout)
        self.assertEqual(self.findings(result), [])
        self.assertNotIn("example-password", result.stdout + result.stderr)

    def test_without_the_keychain_item_an_app_store_app_stays_a_finding(self):
        """sd:7248: no item, or a probe that fails, keeps today's line, and
        no sudo runs."""
        for keychain, extra in ((None, {}), ("example-password", {"SECURITY_RC": "1"})):
            with self.subTest(keychain=keychain, extra=extra):
                for log in (self.mas_log, pathlib.Path(f"{self.mas_log}.sudo"),
                            pathlib.Path(f"{self.mas_log}.upgraded")):
                    log.unlink(missing_ok=True)
                result = self.mas_askpass_run(keychain, **extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.sudo_calls(), [])
                self.assertEqual(self.findings(result),
                                 ["needs sudo, run in a terminal: mas upgrade 497799835  # Example App (1.0 -> 1.1)"])

    def test_the_weekly_sweep_upgrades_each_app_store_app_by_id(self):
        """sd:7199: one `mas upgrade` for every app held all of them behind
        one stuck download. Each app is its own bounded call, by the id in
        the first field; a line with no id would make `mas upgrade` take
        every app at once, so it is skipped."""
        result = self.run_verb("upgrade", "--apply",
                               MAS_OUTDATED="  111  Alpha     (1.0 -> 1.1)\n 222  Be  (2.0 -> 2.1)\nNo Id (1 -> 2)")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.mas_log.read_text().splitlines(), ["outdated", "upgrade 111", "upgrade 222"])

    def running_app(self, ignores_term=False, quit_ids="111"):
        """Alpha, App Store id 111, in a folder for /Applications, and a
        process of its executable (sd:7330). QUIT_IDS is MAS_QUIT_APP_IDS,
        the ids the operator lets the sweep quit. Spotlight's id for a
        bundle is its Contents/adamid file; `open` logs each call. Returns
        the run's extra variables."""
        apps = self.tmp_path / "Applications"
        self.bundle = apps / "Alpha.app"
        self.exe = self.bundle / "Contents/MacOS/Alpha"
        write_exec(self.exe, "#!/bin/sh\nexit 0\n")
        (self.bundle / "Contents/adamid").write_text("111")
        # A menu-bar app, as PeakHour is: the list decides all the same.
        (self.bundle / "Contents/Info.plist").write_bytes(
            plistlib.dumps({"CFBundleExecutable": "Alpha", "LSUIElement": True}))
        write_exec(self.stubs / "mdls", '#!/bin/sh\n[ "$1 $2 $3" = "-raw -name kMDItemAppStoreAdamID" ] || exit 2\n'
                   'cat "$4/Contents/adamid" 2>/dev/null || printf "(null)"\n')
        self.procs = self.tmp_path / "procs"
        self.procs.write_text("")
        write_exec(self.stubs / "pgrep", PGREP_STUB)
        write_exec(self.stubs / "ps", PS_STUB)
        write_exec(self.stubs / "plutil", PLUTIL_STUB)
        self.opened = self.tmp_path / "open.log"
        write_exec(self.stubs / "open", f'#!/bin/sh\necho "$*" >> "{self.opened}"\n')
        self.app = self.start_process(ignores_term)
        return {"MACHINE_SETUP_APPLICATIONS_DIR": str(apps), "MAS_APP_EXE": str(self.exe),
                "PROCS": str(self.procs), "MAS_OUTDATED": "111 Alpha (1.0 -> 1.1)",
                "MAS_QUIT_APP_IDS": quit_ids}

    def start_process(self, ignores_term=False, path=None, listed=True):
        """A process whose arguments name PATH, the app's executable by
        default; LISTED puts it in the process list with that path. It
        says ready once its TERM handling is set."""
        path = str(path or self.exe)
        script = '$SIG{TERM} = "IGNORE" if $ARGV[1]; $| = 1; print "ready\\n"; sleep 120'
        proc = subprocess.Popen(["perl", "-e", script, path, "1" if ignores_term else ""],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        self.assertEqual(proc.stdout.readline(), "ready\n")
        with self.procs.open("a") as procs:
            procs.write(f"{proc.pid} {path if listed else '/usr/bin/perl'}\n")
        return proc

    def app_at_upgrade(self):
        log = pathlib.Path(f"{self.mas_log}.app")
        return log.read_text().splitlines() if log.exists() else []

    def opens(self):
        return self.opened.read_text().splitlines() if self.opened.exists() else []

    def test_a_running_app_quits_before_its_upgrade_and_opens_after(self):
        result = self.run_verb("upgrade", "--apply", **self.running_app())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.app.wait(timeout=5), -signal.SIGTERM)
        self.assertEqual(self.app_at_upgrade(), ["quit"])
        self.assertEqual(self.opens(), [f"-g {self.bundle}"])

    def test_a_failed_upgrade_still_opens_the_app(self):
        result = self.run_verb("upgrade", "--apply", MAS_FAIL="upgrade 111", **self.running_app())

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: mas upgrade 111\n", result.stdout)
        self.assertEqual(self.opens(), [f"-g {self.bundle}"])

    def test_an_app_that_does_not_quit_is_skipped_and_named(self):
        result = self.run_verb("upgrade", "--apply", ST_MAS_QUIT_WAIT="1",
                               **self.running_app(ignores_term=True))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("upgrade 111", self.mas_log.read_text().splitlines())
        self.assertIsNone(self.app.poll(), "the app is never KILLed")
        self.assertIn("  FAILED  Alpha did not quit within 1 s; mas upgrade 111 skipped\n", result.stdout)
        self.assertIn("failed steps: mas upgrade 111 (Alpha did not quit)\n", result.stdout)

    def test_a_running_app_not_in_the_list_is_left_alone(self):
        """sd:7330: a TERM can lose unsaved state, so an app whose id the
        operator did not list in MAS_QUIT_APP_IDS gets no signal and no
        upgrade; an empty list quits nothing."""
        for quit_ids in ("222 1110", ""):
            with self.subTest(quit_ids=quit_ids):
                self.mas_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade", "--apply", **self.running_app(quit_ids=quit_ids))

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIsNone(self.app.poll(), "the app got no signal")
                self.assertNotIn("upgrade 111", self.mas_log.read_text().splitlines())
                self.assertEqual(self.opens(), [])
                self.assertIn("  FAILED  Alpha is running; quit it and the next run upgrades it\n",
                              result.stdout)
                self.assertIn("failed steps: mas upgrade 111 (Alpha is running)\n", result.stdout)
                self.app.kill()
                self.app.wait()

    def test_an_entry_that_is_no_id_is_reported_and_runs_nothing(self):
        """sd:7330: an entry that is not a number fails the sweep and
        reaches no command; the ids beside it still count."""
        result = self.run_verb("upgrade", "--apply", **self.running_app(quit_ids="x1 * 111"))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.app.wait(timeout=5), -signal.SIGTERM)
        self.assertIn("  FAILED  MAS_QUIT_APP_IDS in shared.env: not an App Store id: x1\n"
                      "  FAILED  MAS_QUIT_APP_IDS in shared.env: not an App Store id: *\n", result.stdout)
        self.assertIn("failed steps: MAS_QUIT_APP_IDS\n", result.stdout)

    def test_a_look_alike_process_gets_no_signal(self):
        """sd:7330: only the bundle's own executable, by its full path, is
        the app: not a process whose arguments name that path, and not
        one of the same name in a copy of the bundle elsewhere."""
        extra = self.running_app()
        self.app.kill()
        self.app.wait()
        mentions = self.start_process(listed=False)
        backup = self.start_process(path=f"/Volumes/Backup{self.exe}")
        result = self.run_verb("upgrade", "--apply", **extra)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(mentions.poll(), "a process that names the path got a signal")
        self.assertIsNone(backup.poll(), "a copy elsewhere got a signal")
        self.assertEqual(self.app_at_upgrade(), ["quit"])
        self.assertEqual(self.opens(), [])

    def test_a_dry_run_leaves_a_running_app_alone(self):
        result = self.run_verb("upgrade", **self.running_app())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(self.app.poll())
        self.assertEqual(self.opens(), [])

    def test_a_stuck_app_store_download_costs_only_its_own_app(self):
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND),
                               MAS_HANG="upgrade 111",
                               MAS_OUTDATED="111 Alpha (1.0 -> 1.1)\n222 Beta (2.0 -> 2.1)")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"timed out after {STALL_BOUND}s: mas upgrade 111", result.stderr)
        self.assertIn("upgrade 222", self.mas_log.read_text().splitlines())
        self.assertIn("failed steps: mas upgrade 111\n", result.stdout)

    def test_an_outdated_list_that_fails_in_the_sweep_is_a_failed_step(self):
        """sd:3536: a list mas did not give is unknown, not nothing to do."""
        result = self.run_verb("upgrade", "--apply", MAS_FAIL="outdated")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: mas outdated\n", result.stdout)
        self.assertEqual(self.mas_log.read_text().splitlines(), ["outdated"])

    def test_mas_column_padding_is_no_part_of_an_app_store_key(self):
        """sd:7199: mas pads its columns to the longest name listed, so the
        left-over line of an app that stayed pending changed when another
        app left the list: it read as upgraded and as a new finding."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1",
                               MAS_OUTDATED="111  Alpha       (1.0 -> 1.1)\n222  Long Name  (2.0 -> 2.1)",
                               MAS_OUTDATED_AFTER="111  Alpha  (1.0 -> 1.1)")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.findings(result), ["still outdated (mas): 111 Alpha (1.0 -> 1.1)"])
        self.assertIn("upgraded (mas):\n  222 Long Name (2.0 -> 2.1)\n", result.stdout)
        self.assertNotIn("upgraded (mas):\n  111", result.stdout)

    def test_a_sweep_that_needs_sudo_defers_the_step_and_exits_0(self):
        result = self.run_verb("upgrade", "--apply", BREW_GREEDY_CASK="example-cask",
                               BREW_SUDO="upgrade --cask --greedy example-cask",
                               MAS_OUTDATED="497799835 Example App (1.0 -> 1.1)")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  DEFER   needs sudo: brew upgrade --cask --greedy example-cask", result.stdout)
        self.assertIn("deferred — 1 action(s) still need sudo. Run these, then re-run:\n"
                      "    brew upgrade --cask --greedy example-cask\n"
                      "    machine-setup.sh upgrade --apply\n", result.stdout)
        self.assertNotIn("failed steps", result.stdout)
        # The step's own output still reaches the report.
        self.assertIn("sudo: a password is required", result.stdout + result.stderr)
        self.assertIn("upgrade 497799835", self.mas_log.read_text().splitlines(), "the steps after it still run")

    def test_a_failure_beside_a_refused_sudo_still_fails_the_sweep(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_GREEDY_CASK="example-cask",
                               BREW_SUDO="upgrade --cask --greedy example-cask", BREW_CLEANUP_FAIL="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        found = self.findings(result)
        self.assertEqual(found[0], "needs sudo, run in a terminal: brew upgrade --cask example-cask")
        self.assertRegex(found[1], r"^upgrade sweep failed \[\d+\]$")
        self.assertEqual(len(found), 2, found)

    def test_a_cask_step_that_fails_without_sudo_is_a_failed_sweep(self):
        """sd:5046: only sudo's own refusal is an action; any other failure of
        the same step stays a failed sweep with its leftovers."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_GREEDY_CASK="example-cask",
                               BREW_FAIL="upgrade --cask --greedy example-cask")

        found = self.findings(result)
        self.assertEqual(found[0], "still outdated (cask): example-cask")
        self.assertRegex(found[1], r"^upgrade sweep failed \[\d+\]$")
        self.assertNotIn("DEFER", result.stdout)

    def test_a_step_that_hangs_after_a_refused_sudo_is_a_failure(self):
        """A step stopped at its bound is unknown, not a deferral."""
        result = self.run_verb("upgrade", "--apply", MACHINE_SETUP_STEP_TIMEOUT=str(STALL_BOUND),
                               BREW_SUDO="upgrade --formula", STUB_SUDO_HANG="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: brew upgrade", result.stdout)
        self.assertNotIn("DEFER", result.stdout)

    def test_a_build_failure_is_not_a_sudo_deferral(self):
        """sd:7056: a formula whose build fails is a failure with its error
        line, not a command for the operator's terminal."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_BUILD_FAIL="upgrade --formula",
                               BREW_BUILD_TEXT=OMLX_TEXT)

        self.assertNotIn("needs sudo", result.stdout)
        self.assertNotIn("DEFER", result.stdout)
        found = self.findings(result)
        self.assertEqual(found[0], f"build failure (formula): example-formula: {OMLX_LINE}")
        self.assertEqual(len(found), 2, found)
        self.assertIn(f"build failure (formula) — {OMLX_LINE}:\n  example-formula\n", result.stdout)

    def test_a_build_failure_beside_a_refused_sudo_is_not_a_sudo_deferral(self):
        """sd:7056: `brew upgrade` also upgrades casks, so one run can hold a
        sudo refusal and a failed build. The formula left over is not a
        sudo command."""
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_BUILD_FAIL="upgrade --formula",
                               BREW_BUILD_TEXT=SUDO_TEXT + OMLX_TEXT)

        self.assertNotIn("needs sudo, run in a terminal: brew upgrade example-formula", result.stdout)
        self.assertEqual(self.findings(result)[0], f"build failure (formula): example-formula: {OMLX_LINE}")

    def test_an_app_store_or_cask_error_is_not_a_formula_build_failure(self):
        """sd:7071: the kind was read from the command after the step's
        name, which still began with its bound, so every error was a
        formula's and named the formula left over."""
        mas_line = "Error: Example App: download failed"
        for kind, env in (("mas", {"MAS_BUILD_FAIL": "upgrade 497799835", "MAS_BUILD_TEXT": mas_line,
                                   "MAS_OUTDATED": "497799835 Example App (1.0 -> 1.1)"}),
                          ("cask", {"BREW_GREEDY_CASK": "example-cask", "BREW_BUILD_TEXT": mas_line,
                                    "BREW_BUILD_FAIL": "upgrade --cask --greedy example-cask"})):
            with self.subTest(kind=kind):
                self.brew_log.unlink(missing_ok=True)
                result = self.run_verb("upgrade-report", **env)

                found = self.findings(result)
                self.assertIn("still outdated (formula): example-formula", found, result.stdout)
                self.assertNotIn("build failure (formula)", result.stdout)
                self.assertIn(f"build failure ({kind}) — {mas_line}:\n", result.stdout)

    def test_a_refused_sudo_in_a_formula_upgrade_still_needs_sudo(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_BUILD_FAIL="upgrade --formula",
                               BREW_BUILD_TEXT=SUDO_TEXT)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("needs sudo (formula) — run in a terminal:\n  brew upgrade example-formula\n", result.stdout)
        self.assertEqual(self.findings(result), ["needs sudo, run in a terminal: brew upgrade example-formula"])

    def test_the_upgrade_plan_leaves_chrome_and_slack_to_their_own_updaters(self):
        """sd:7058: the two casks stay root-owned, so brew's upgrade needs
        sudo for them; their own updaters move them. Other self-updating
        casks still upgrade."""
        result = self.run_verb("upgrade", BREW_GREEDY_CASK="google-chrome\nexample-cask\nslack")

        self.assertIn("  [dry-run] brew upgrade --cask --greedy example-cask\n", result.stdout)
        self.assertNotIn("google-chrome", result.stdout)
        self.assertNotIn("slack", result.stdout)

    def test_a_week_with_only_chrome_and_slack_outdated_is_quiet(self):
        result = self.run_verb("upgrade-report", BREW_QUIET="1", BREW_GREEDY_CASK="google-chrome\nslack")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing outdated", result.stdout)
        self.assertEqual([c for c in self.brew_calls() if c.startswith("upgrade")], [])

    def test_the_report_leaves_chrome_and_slack_out_of_the_cask_leftovers(self):
        result = self.run_verb("upgrade-report", BREW_UPGRADES_ALL="1", BREW_SUDO="upgrade --cask --greedy example-cask",
                               BREW_GREEDY_CASK="google-chrome\nexample-cask\nslack")

        self.assertEqual(self.findings(result), ["needs sudo, run in a terminal: brew upgrade --cask example-cask"])
        self.assertIn("upgrade --cask --greedy example-cask", self.brew_calls())

    def test_the_askpass_sweep_leaves_chrome_and_slack_out(self):
        result = self.askpass_run("google-chrome slack", BREW_GREEDY_CASK="google-chrome\nslack")

        self.assertEqual(self.askpass_calls(), [], result.stdout + result.stderr)

    def test_a_dry_run_runs_no_step(self):
        result = self.run_verb("upgrade", BREW_GREEDY_CASK="example-cask")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  [dry-run] brew upgrade --cask --greedy example-cask", result.stdout)
        # The pin list and the outdated casks are reads, bounded as reads
        # are: the dry run names what it would unpin (sd:6448) and upgrade
        # (sd:7058), and the App Store apps it would upgrade by id (sd:7199).
        # Nothing else runs.
        self.assertEqual(self.brew_calls(), ["list --pinned", "outdated --cask --greedy --quiet"])
        self.assertEqual(self.mas_log.read_text().splitlines(), ["outdated"])
        self.assertEqual(re.findall(r"\[step [^]]+\] (.+?) \(bound", result.stdout + result.stderr),
                         ["brew list --pinned", "lsof -nP -d txt -Fpgn", "brew outdated --cask --greedy --quiet",
                          "mas outdated"])


    def rustup_calls(self):
        log = self.tmp_path / "rustup.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_the_sweep_updates_stable_rust_with_no_self_update(self):
        """sd:7230: rust comes from rustup alone, and nothing else moved its
        stable toolchain; brew upgrades rustup itself."""
        write_exec(self.stubs / "rustup", RUSTUP_STUB)
        result = self.run_verb("upgrade", "--apply", RUSTUP_LOG=str(self.tmp_path / "rustup.log"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.rustup_calls(), ["update stable --no-self-update"])
        self.assertRegex(result.stderr, STEP.format(re.escape("rustup update stable --no-self-update"), 600))

    def test_a_failed_rustup_update_is_a_failed_step_and_the_sweep_goes_on(self):
        write_exec(self.stubs / "rustup", RUSTUP_STUB)
        result = self.run_verb("upgrade", "--apply", RUSTUP_LOG=str(self.tmp_path / "rustup.log"),
                               RUSTUP_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: rustup update stable\n", result.stdout)
        self.assertIn("  afterwards: machine-setup.sh status", result.stdout)

    def test_no_rustup_means_no_rustup_call(self):
        result = self.run_verb("upgrade", "--apply", RUSTUP_LOG=str(self.tmp_path / "rustup.log"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.rustup_calls(), [])
        self.assertNotIn("rustup", result.stdout + result.stderr)

    def test_a_quiet_week_still_updates_stable_rust(self):
        """Rust is in no outdated list, so upgrade-report must not skip it
        when brew, the App Store and .release are all current."""
        write_exec(self.stubs / "rustup", RUSTUP_STUB)
        result = self.run_verb("upgrade-report", BREW_QUIET="1", RUSTUP_LOG=str(self.tmp_path / "rustup.log"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing outdated", result.stdout)
        self.assertEqual(self.rustup_calls(), ["update stable --no-self-update"])
        self.assertEqual(self.attention(result), [])

    def test_a_failed_rustup_update_in_a_quiet_week_needs_attention(self):
        write_exec(self.stubs / "rustup", RUSTUP_STUB)
        result = self.run_verb("upgrade-report", BREW_QUIET="1", RUSTUP_LOG=str(self.tmp_path / "rustup.log"),
                               RUSTUP_RC="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(self.findings(result)[0], r"^upgrade sweep failed \[\d+\]$")

    def test_a_quiet_week_with_no_rustup_makes_no_call(self):
        result = self.run_verb("upgrade-report", BREW_QUIET="1", RUSTUP_LOG=str(self.tmp_path / "rustup.log"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.rustup_calls(), [])

    def test_a_dry_run_makes_no_rustup_call(self):
        write_exec(self.stubs / "rustup", RUSTUP_STUB)
        result = self.run_verb("upgrade", RUSTUP_LOG=str(self.tmp_path / "rustup.log"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  [dry-run] rustup update stable --no-self-update", result.stdout)
        self.assertEqual(self.rustup_calls(), [])

    def mosh_upgrade(self, formulae="mosh"):
        """A profile with FORMULAE and a signed, allowed mosh-server 1.4.0_43;
        BREW_NEW_MOSH makes `brew upgrade` move the opt link to the unsigned
        1.4.0_44. The firewall lists what it allowed (FW_STUB). Returns both
        servers and the case's environment."""
        config = fixture_config.copy_config(self.tmp_path / "mosh-config")
        (config / "machine-setup/profiles/personal.brew").write_text(formulae + "\n")
        prefix = (self.tmp_path / "brew").resolve()
        old, new = (prefix / f"Cellar/mosh/{v}/bin/mosh-server" for v in ("1.4.0_43", "1.4.0_44"))
        for exe in (old, new):
            write_exec(exe, "#!/bin/sh\n")
        (old.parent / "mosh-server.signed").touch()
        (prefix / "opt").mkdir()
        (prefix / "opt/mosh").symlink_to(old.parent.parent)
        write_exec(self.stubs / "codesign", CODESIGN_STUB)
        write_exec(self.stubs / "sudo", SUDO_N_STUB)
        write_exec(self.stubs / "socketfilterfw", FW_STUB)
        (self.tmp_path / "fw.log.apps").write_text(f"1 : {old} \n             (Allow incoming connections)\n")
        return old, new, {
            "SYSTEM_TOOLS_CONFIG": str(config), "MACHINE_SETUP_PROFILE": "personal",
            "BREW_PREFIX": str(prefix), "BREW_FORMULAE": formulae,
            "SIGN_LOG": str(self.tmp_path / "sign.log"), "FW_LOG": str(self.tmp_path / "fw.log")}

    def logged(self, name):
        log = self.tmp_path / name
        return log.read_text().splitlines() if log.exists() else []

    def test_an_upgrade_that_moves_mosh_signs_and_allows_the_new_server(self):
        """REGRESSION (sd:14144). The weekly sweep moved mosh, and the new
        unsigned mosh-server stayed blocked until the next nightly stage."""
        _, new, env = self.mosh_upgrade()

        result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent), **env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.logged("sign.log"), [f"-s - -f {new}"])
        self.assertEqual(self.logged("fw.log"),
                         [f"--remove {new}", f"--add {new}", f"--unblockapp {new}"])

    def test_an_upgrade_without_mosh_signs_and_allows_nothing(self):
        for name, formulae in (("mosh did not move", "mosh"), ("no mosh in the profile", "jq")):
            with self.subTest(name):
                shutil.rmtree(self.tmp_path / "brew", ignore_errors=True)
                shutil.rmtree(self.tmp_path / "mosh-config", ignore_errors=True)
                (self.tmp_path / "mosh-config").mkdir()
                _, new, env = self.mosh_upgrade(formulae)
                moved = {} if formulae == "mosh" else {"BREW_NEW_MOSH": str(new.parent.parent)}
                result = self.run_verb("upgrade", "--apply", **moved, **env)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.logged("sign.log") + self.logged("fw.log"), [])

    def test_a_mosh_server_the_sweep_cannot_allow_is_a_failed_step(self):
        """sd:14144: a refused rule leaves mosh blocked, so the sweep must
        not report a clean upgrade."""
        _, new, env = self.mosh_upgrade()

        result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent),
                               FW_FAIL="--add", **env)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: mosh firewall\n", result.stdout)
        self.assertEqual(self.logged("fw.log"), [f"--remove {new}", f"--add {new}"])

    def test_a_mosh_rule_the_firewall_did_not_apply_is_a_failed_step(self):
        """REGRESSION (sd:13879 ruling #138723). The firewall took each
        write and still listed only the old server; the sweep read no rule
        back and reported the new mosh-server repaired."""
        _, new, env = self.mosh_upgrade()

        result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent),
                               FW_NO_EFFECT="1", **env)

        self.assertEqual(self.logged("fw.log"),
                         [f"--remove {new}", f"--add {new}", f"--unblockapp {new}"])
        self.assertIn(f"  FAILED  the firewall still does not allow {new}\n", result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: mosh firewall\n", result.stdout)

    def assert_managed(self, result, *lines):
        """LINES alone name the managed firewall and what a person must do."""
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([line for line in result.stdout.splitlines() if "MANAGED" in line],
                         [f"  MANAGED {line}" for line in lines])
        self.assertNotIn("FAILED", result.stdout)

    def test_a_managed_firewall_is_reported_not_a_failed_mosh_step(self):
        """REGRESSION (sd:16171). A managed profile refused each write, so
        the sweep failed on each mosh upgrade. sd:16196: macOS takes the
        rule from a click on its own prompt, so the run prints those steps
        until the firewall lists the new server."""
        write_exec(self.stubs / "hostname", "#!/bin/sh\necho fixturehost\n")
        write_exec(self.stubs / "id", '#!/bin/sh\n[ "$*" = -un ] && echo operator || exec /usr/bin/id "$@"\n')
        for code in ("0", "1"):
            with self.subTest(exit=code):
                for left in ("brew", "mosh-config"):
                    shutil.rmtree(self.tmp_path / left, ignore_errors=True)
                (self.tmp_path / "mosh-config").mkdir()
                (self.tmp_path / "fw.log").unlink(missing_ok=True)
                _, new, env = self.mosh_upgrade()

                result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent),
                                       FW_MANAGED=code, **env)

                self.assert_managed(
                    result,
                    f"a managed profile holds the firewall; to allow {new}:",
                    "1. from another machine, connect once: "
                    f"mosh --server={env['BREW_PREFIX']}/bin/mosh-server operator@fixturehost",
                    "2. on this Mac's screen, or a screen share, click Allow when macOS asks about "
                    "mosh-server; until then the client says 'Nothing received from server on UDP port'")
                self.assertNotIn("ask IT", result.stdout)
                self.assertEqual(self.logged("fw.log"), [f"--remove {new}"])

                with (self.tmp_path / "fw.log.apps").open("a") as apps:
                    apps.write(f"2 : {new} \n             (Allow incoming connections)\n")
                clicked = self.run_verb("upgrade", "--apply", FW_MANAGED=code, **env)

                self.assert_managed(clicked)
                self.assertIn(f"  ok      firewall allows {new}\n", clicked.stdout)
                self.assertEqual(self.logged("fw.log"), [f"--remove {new}"])

    def test_a_managed_firewall_leaves_sd_serve_running_and_fails_no_step(self):
        """REGRESSION (sd:16171). The same refusal for sd-serve's python:
        no restart onto it (sd:13879), and no failed step."""
        for verb, extra in self.SWEEPS:
            with self.subTest(verb=verb[0]):
                for left in ("brew", "launchd", "served"):
                    shutil.rmtree(self.tmp_path / left, ignore_errors=True)
                shutil.rmtree(self.home / "Library/LaunchAgents", ignore_errors=True)
                (self.tmp_path / "fw.log").unlink(missing_ok=True)

                result = self.run_verb(*verb, FW_MANAGED="0", **extra, **self.serve_on_old_keg())

                self.assert_managed(result, "a managed profile holds the firewall; ask IT to allow "
                                            f"incoming connections for {self.serve_app}")
                self.assertEqual(self.logged("fw.log"), [f"--add {self.serve_app}"])
                self.assertEqual(self.logged("launchd/log"), [self.kickstart])
                self.assertIn(f"{fixture_config.LABEL_PREFIX}.sd-serve not restarted", result.stdout)

    def test_a_mosh_server_the_sweep_cannot_sign_is_a_failed_step(self):
        """sd:14144 class pass: no rule is written for an unsigned file,
        which the firewall would drop all the same."""
        _, new, env = self.mosh_upgrade()
        write_exec(self.stubs / "codesign", "#!/bin/sh\nexit 1\n")

        result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent), **env)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: mosh firewall\n", result.stdout)
        self.assertEqual(self.logged("fw.log"), [])

    def test_a_silent_brew_prefix_is_a_failed_step_not_an_allowed_mosh(self):
        """sd:14144 class pass: the sweep skipped the check and passed."""
        _, new, env = self.mosh_upgrade()

        result = self.run_verb("upgrade", "--apply", BREW_NEW_MOSH=str(new.parent.parent),
                               BREW_FAIL="--prefix", **env)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"failed steps: .*mosh firewall")

    def python_upgrade(self, *others, serve="3.15.3"):
        """python@3.15 moved from 3.15.2 to 3.15.3 while the dashboard's
        python (a child in its group, 500) and sd-serve's (600, on SERVE)
        run; OTHERS are more process groups on the old keg."""
        prefix = (self.tmp_path / "brew").resolve()
        (prefix / "opt").mkdir(parents=True)
        (prefix / "opt/python@3.15").symlink_to("../Cellar/python@3.15/3.15.3")
        files = self.tmp_path / "lsof.out"
        files.write_text("".join(
            f"p{group + 1}\ng{group}\nftxt\nn{prefix}/Cellar/python@3.15/{version}/Python\n"
            for group, version in [(500, "3.15.2"), (600, serve), *((g, "3.15.2") for g in others)]))
        launchd = self.tmp_path / "launchd"
        launchd.mkdir()
        for name, pid in (("sd-dashboard", 500), ("sd-serve", 600)):
            (launchd / f"{fixture_config.LABEL_PREFIX}.{name}.pid").write_text(str(pid))
        write_exec(self.stubs / "launchctl", LAUNCHCTL_STUB)
        self.kickstart = f"kickstart -k gui/{os.getuid()}/{fixture_config.LABEL_PREFIX}.sd-dashboard"
        return {"LSOF_FILE": str(files), "LAUNCHD": str(launchd)}

    def serve_on_old_keg(self, framework=True, broken=False):
        """sd-serve on the replaced keg too, its plist's PATH at a python3
        the firewall does not list: brew's Python.app, which the sweep
        allows through sudo -n, or a uv python, whose allow stays the
        operator's (sd:6492). Returns the case's environment."""
        env = self.python_upgrade(700, serve="3.15.2")  # 700: lsof is never empty
        self.serve_kick = self.kickstart.replace("sd-dashboard", "sd-serve")
        served = self.tmp_path / "served"
        write_exec(served / "python3", "#!/bin/sh\nexit 1\n" if broken else SERVED_STUB)
        agents = self.home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        (agents / f"{fixture_config.LABEL_PREFIX}.sd-serve.plist").write_bytes(plistlib.dumps(
            {"Label": "x", "EnvironmentVariables": {"PATH": f"{served}:/usr/bin:/bin"}}))
        env.update(plist_tools.install(self.stubs))
        write_exec(self.stubs / "sudo", SUDO_N_STUB)
        write_exec(self.stubs / "socketfilterfw", FW_STUB)
        if framework:
            prefix = f"{self.tmp_path.resolve()}/brew/Cellar/python@3.15/3.15.3/Frameworks/Python.framework/Versions/3.15"
            self.serve_app = prefix + "/Resources/Python.app"
            env.update(SERVED_PREFIX=prefix, SERVED_EXE=prefix + "/bin/python3.15")
        else:
            env.update(SERVED_PREFIX="/uv/cpython-3.15.3", SERVED_EXE="/uv/cpython-3.15.3/bin/python3.15")
        return {**env, "FW_LOG": str(self.tmp_path / "fw.log")}

    def test_an_upgrade_restarts_sd_serve_once_the_firewall_allows_its_python(self):
        result = self.run_verb("upgrade", "--apply", **self.serve_on_old_keg())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [f"--add {self.serve_app}", f"--unblockapp {self.serve_app}"])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart, self.serve_kick])

    def test_a_refused_firewall_repair_leaves_sd_serve_running(self):
        """REGRESSION (sd:13879 review, note #136384). The sweep restarted
        sd-serve onto a python the firewall had refused to allow, so it
        refused every satellite. It stays on the old keg, reported, and
        the dashboard restarts on its own."""
        result = self.run_verb("upgrade", "--apply", FW_FAIL="--add", **self.serve_on_old_keg())

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [f"--add {self.serve_app}"])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertIn(f"{fixture_config.LABEL_PREFIX}.sd-serve not restarted", result.stdout)
        self.assertRegex(result.stdout, r"failed steps: python firewall, .*python services")

    def test_a_skipped_firewall_repair_leaves_sd_serve_running(self):
        """sd:13879 class pass: a uv python's allow is the operator's, so the
        sweep repairs nothing and must restart nothing onto it."""
        result = self.run_verb("upgrade", "--apply", **self.serve_on_old_keg(framework=False))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertIn("failed steps: python services\n", result.stdout)

    def test_a_quiet_week_allows_the_python_before_it_restarts_sd_serve(self):
        """sd:13879 class pass: the quiet week ran no firewall repair at all."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", **self.serve_on_old_keg())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [f"--add {self.serve_app}", f"--unblockapp {self.serve_app}"])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart, self.serve_kick])

    def test_a_quiet_week_with_a_refused_repair_leaves_sd_serve_running(self):
        result = self.run_verb("upgrade-report", BREW_QUIET="1", FW_FAIL="--add", **self.serve_on_old_keg())

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [f"--add {self.serve_app}"])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])

    def test_a_failed_python_probe_leaves_sd_serve_running(self):
        """REGRESSION (sd:13879 ruling #136487). sd-serve's new python3
        did not start, the probe printed nothing, and the sweep took that
        as an allowed python and restarted sd-serve onto it."""
        result = self.run_verb("upgrade", "--apply", **self.serve_on_old_keg(broken=True))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertIn(f"{fixture_config.LABEL_PREFIX}.sd-serve not restarted", result.stdout)
        self.assertRegex(result.stdout, r"failed steps: python firewall, .*python services")

    def test_a_quiet_week_with_a_failed_python_probe_leaves_sd_serve_running(self):
        result = self.run_verb("upgrade-report", BREW_QUIET="1", **self.serve_on_old_keg(broken=True))

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.logged("fw.log"), [])
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertIn(f"{fixture_config.LABEL_PREFIX}.sd-serve not restarted", result.stdout)

    # The two sweeps that restart sd-serve: upgrade.sh's cmd_upgrade and
    # its quiet week (sd:13879 ruling #137010).
    SWEEPS = ((("upgrade", "--apply"), {}), (("upgrade-report",), {"BREW_QUIET": "1"}))

    def assert_sd_serve_stays(self, case, why):
        """Each sweep leaves sd-serve on the old keg, says WHY, and fails;
        the dashboard still restarts. CASE gives each sweep's environment."""
        for verb, extra in self.SWEEPS:
            with self.subTest(verb=verb[0]):
                for left in ("brew", "launchd", "served"):
                    shutil.rmtree(self.tmp_path / left, ignore_errors=True)
                shutil.rmtree(self.home / "Library/LaunchAgents", ignore_errors=True)
                for log in ("fw.log", "fw.log.apps"):
                    (self.tmp_path / log).unlink(missing_ok=True)
                env = case()
                result = self.run_verb(*verb, **extra, **env)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, out)
                self.assertEqual(self.logged("launchd/log"), [self.kickstart], out)
                self.assertIn(f"{fixture_config.LABEL_PREFIX}.sd-serve not restarted", out)
                self.assertIn(why, out)

    def test_a_plist_with_no_path_restarts_no_sd_serve(self):
        """REGRESSION (sd:13879 ruling #137010). plutil found no PATH in
        sd-serve's plist, the probe ran the caller's python3, which the
        firewall allowed, and the sweep restarted sd-serve onto a python
        launchd does not run."""
        def case():
            env = self.serve_on_old_keg()
            write_exec(self.stubs / "python3", SERVED_STUB)  # the caller's
            (self.tmp_path / "fw.log.apps").write_text(
                f"1 : {self.serve_app} \n             (Allow incoming connections)\n")
            plist = self.home / f"Library/LaunchAgents/{fixture_config.LABEL_PREFIX}.sd-serve.plist"
            plist.write_bytes(plistlib.dumps({"Label": "x"}))
            return env
        self.assert_sd_serve_stays(case, "its plist names no PATH")

    def test_a_plist_with_an_empty_path_restarts_no_sd_serve(self):
        def case():
            env = self.serve_on_old_keg()
            write_exec(self.stubs / "python3", SERVED_STUB)
            (self.tmp_path / "fw.log.apps").write_text(
                f"1 : {self.serve_app} \n             (Allow incoming connections)\n")
            plist = self.home / f"Library/LaunchAgents/{fixture_config.LABEL_PREFIX}.sd-serve.plist"
            plist.write_bytes(plistlib.dumps({"Label": "x", "EnvironmentVariables": {"PATH": ""}}))
            return env
        self.assert_sd_serve_stays(case, "its plist names no PATH")

    def test_an_unreadable_plist_restarts_no_sd_serve(self):
        """REGRESSION (sd:14420). plutil could not read sd-serve's plist,
        though it names a PATH; the probe ran the caller's python3, which
        the firewall allowed, and the sweep restarted sd-serve onto it."""
        def case():
            env = self.serve_on_old_keg()
            write_exec(self.stubs / "python3", SERVED_STUB)  # the caller's
            write_exec(self.stubs / "plutil", "#!/bin/sh\nexit 1\n")
            (self.tmp_path / "fw.log.apps").write_text(
                f"1 : {self.serve_app} \n             (Allow incoming connections)\n")
            return env
        self.assert_sd_serve_stays(case, "its plist names no PATH")

    def test_a_missing_plist_restarts_no_loaded_sd_serve(self):
        """REGRESSION (sd:13879 ruling #137010): with no plist the firewall
        check returned at once and counted as an allowed python."""
        def case():
            env = self.serve_on_old_keg()
            (self.home / f"Library/LaunchAgents/{fixture_config.LABEL_PREFIX}.sd-serve.plist").unlink()
            return env
        self.assert_sd_serve_stays(case, "no plist")

    def test_an_unreadable_firewall_restarts_no_sd_serve(self):
        """REGRESSION (sd:13879 ruling #137010): a firewall that could not
        list its apps, or is not there, counted as one to allow into, and
        the allow as proof."""
        def case():
            return {**self.serve_on_old_keg(), "FW_READ_FAIL": "1"}
        self.assert_sd_serve_stays(case, "firewall did not list its apps")

    def test_an_allow_the_firewall_does_not_show_restarts_no_sd_serve(self):
        """REGRESSION (sd:13879 ruling #137010): sudo -n exited 0, yet the
        firewall did not list the python as allowed."""
        def case():
            return {**self.serve_on_old_keg(), "FW_NO_EFFECT": "1"}
        self.assert_sd_serve_stays(case, "still does not allow")

    def test_an_upgrade_keeps_the_python_keg_in_use_and_restarts_its_service(self):
        """REGRESSION (sd:14143). brew removed the keg the dashboard, the lane
        runner and a review ran from, and their next lazy stdlib import
        failed. The upgrade removes no keg, the service on the old one
        restarts, and the cleanup keeps it for the process that is left."""
        env = self.python_upgrade(700)

        result = self.run_verb("upgrade", "--apply", **env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertIn("KEEP    python@3.15: processes still run from its old keg", result.stdout)
        self.assertEqual(self.logged("brew.log.keep"), ["upgrade tailscale", "cleanup tailscale,python@3.15"])
        self.assertEqual(self.logged("brew.log.install-cleanup"), ["1"])

        # A later run, with that process gone, lets brew remove the keg.
        (self.tmp_path / "brew.log.keep").unlink()
        lines = pathlib.Path(env["LSOF_FILE"]).read_text()
        pathlib.Path(env["LSOF_FILE"]).write_text(lines.split("p701\n")[0])
        later = self.run_verb("upgrade", "--apply", **env)
        self.assertEqual(later.returncode, 0, later.stdout + later.stderr)
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])
        self.assertEqual(self.logged("brew.log.keep"), ["upgrade tailscale", "cleanup tailscale"])

    def test_a_service_restart_that_fails_is_a_failed_step_and_keeps_the_keg(self):
        env = self.python_upgrade()

        result = self.run_verb("upgrade", "--apply", LAUNCHCTL_FAIL="1", **env)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed steps: python services\n", result.stdout)
        self.assertEqual(self.logged("brew.log.keep")[-1], "cleanup tailscale,python@3.15")

    def test_a_launchd_that_does_not_answer_is_a_failed_step_not_no_service(self):
        for code, status in (("5", 1), ("113", 0)):  # 113: no such service
            with self.subTest(code):
                for name in ("brew", "launchd"):
                    shutil.rmtree(self.tmp_path / name, ignore_errors=True)
                result = self.run_verb("upgrade", "--apply", LAUNCHCTL_PRINT_RC=code, **self.python_upgrade())
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertEqual("failed steps: python services\n" in result.stdout, status == 1)

    def test_a_quiet_week_restarts_a_service_still_on_the_old_keg(self):
        """A restart that failed, or an upgrade by hand, leaves the service
        on the old keg with nothing outdated."""
        result = self.run_verb("upgrade-report", BREW_QUIET="1", **self.python_upgrade())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing outdated", result.stdout)
        self.assertEqual(self.logged("launchd/log"), [self.kickstart])

    def test_unknown_python_users_skip_the_cleanup_and_fail_the_sweep(self):
        result = self.run_verb("upgrade", "--apply", LSOF_FAIL="1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("cleanup --prune=all", self.brew_calls())
        self.assertIn("failed steps: python services, brew cleanup\n", result.stdout)

    def test_a_dry_run_names_the_restart_and_makes_none(self):
        result = self.run_verb("upgrade", **self.python_upgrade())

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"[dry-run] launchctl {self.kickstart}", result.stdout)
        self.assertEqual(self.logged("launchd/log"), [])


if __name__ == "__main__":
    unittest.main()
