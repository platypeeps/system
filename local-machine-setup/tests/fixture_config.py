"""The configuration the suite runs against.

machine-setup.sh reads its profiles, dotfiles, .env templates and LaunchAgent
templates from $SYSTEM_TOOLS_CONFIG/machine-setup, outside the repository. The
suite never reads the operator's copy: every case points SYSTEM_TOOLS_CONFIG at
this folder's fixtures, or at a temporary copy when the case writes.

Nor does it read the operator's Mac: env() points the apps scan at no folder,
the sudoers drop-ins and uv at no file, nsmb.conf at a fixture and `security`
at a stub with no item, and seal() fails a case that reaches a real `defaults`,
`sudo`, `launchctl` or `security`.
"""

import os
import pathlib
import re
import shutil
import stat

HERE = pathlib.Path(__file__).resolve().parent
# Standing in for $SYSTEM_TOOLS_CONFIG; machine-setup.sh reads CONFIG / "machine-setup".
CONFIG = HERE / "fixtures" / "config"
MACHINE_SETUP = CONFIG / "machine-setup"
PROFILES = MACHINE_SETUP / "profiles"
DOTFILES = MACHINE_SETUP / "dotfiles"
AGENTS = MACHINE_SETUP / "launchagents"
LABEL_PREFIX = "local.system-tools"
# Names no folder, so the apps scan finds no application on any machine.
NO_APPLICATIONS = HERE / "fixtures" / "no-applications"
# Names no file in a folder that does not exist, so the system stage never
# sees this Mac's drop-in (sd:3307) and a stray write has nowhere to land.
NO_SUDOERS = HERE / "fixtures" / "no-sudoers.d" / "machine-setup-spotlight-read"
# The repair sudoers drop-in doctor looks for (sd:6312): no file, as above.
NO_REPAIRS_SUDOERS = HERE / "fixtures" / "no-sudoers.d" / "machine-setup-repairs"
# Stands in for `security`: it answers that the login Keychain holds no
# item, so no case reads this Mac's Keychain (sd:6312).
NO_KEYCHAIN = HERE / "fixtures" / "security-no-item"
# Names no file, so the sd stage finds no uv and no case downloads
# sd-serve's python (sd:6492); test_brew_stage stubs it.
NO_UV = HERE / "fixtures" / "no-uv"
# Names no folder, so the brew stage finds no tailscale service plist and
# never probes or restarts this Mac's tailscaled; test_brew_stage sets its own.
NO_LAUNCHDAEMONS = HERE / "fixtures" / "no-launchdaemons"
# Already as the system stage wants it, so no case reads this Mac's
# /etc/nsmb.conf or adds a drift line for it; test_nsmb_conf sets its own.
NSMB_CONF = HERE / "fixtures" / "nsmb.conf"
# Commands that read this machine whatever $HOME says: `defaults` asks
# cfprefsd, which answers for the login user, `sudo` reads as root,
# `launchctl` answers for the login user's launchd, and `security` reads the
# login Keychain.
MACHINE_READERS = ("defaults", "sudo", "launchctl", "security")
# `lsof` as the upgrade sweep asks it which processes run a brew python
# (sd:14143): launchd alone, so no case reads this Mac's processes or
# restarts a service for them. Any other lsof call is the real one.
LSOF = """#!/bin/sh
[ "$*" = "-nP -d txt -Fpgn" ] || PATH=/usr/bin:/usr/sbin exec lsof "$@"
printf 'p1\\ng1\\nftxt\\nn/sbin/launchd\\n'
"""
# A stub's stall, as the shell function `stall`. No clock tells a stall from
# a loaded machine (sd:6157, sd:6253), so a case waits on the stall itself:
# under the bound (lib/bounded.sh's perl) the stub sends the bound its alarm,
# and the step times out at once through the bound's own path; anywhere else
# it hangs, and the case's own timeout fails the run. So a case sets the
# bound to STALL_BOUND, which no step that answers comes near.
STALL = ('stall() {\n'
         '  case "$(ps -o args= -p "$PPID")" in "perl -e use strict; use POSIX ();"*) kill -s ALRM "$PPID" ;; esac\n'
         '  exec sleep 120\n'
         '}\n')
STALL_BOUND = 30


def copy_cron_jobs(repo):
    """The real local-cron-jobs/cron-jobs.sh in a copied repo: machine-setup
    asks it for the job folders (sd:10797); it needs only the repo's lib/."""
    target = pathlib.Path(repo) / "local-cron-jobs"
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE.parents[1] / "local-cron-jobs" / "cron-jobs.sh", target / "cron-jobs.sh")


def copy_config(base):
    """A writable copy of the fixture config under `base`; returns its root."""
    target = pathlib.Path(base) / "config"
    shutil.copytree(CONFIG, target)
    return target


def copy_capture_config(base):
    """`copy_config` for a case that runs capture: no agent roster.

    The fixture `personal.agent` names agents a test HOME never installs, and
    capture refuses to write a roster empty (sd:3106), so a capture case keeps
    a roster only when it writes one. The file stays, as a comment, so the
    profile still exists when a case deletes its other files.
    """
    target = copy_config(base)
    (target / "machine-setup/profiles/personal.agent").write_text("# no agents in a capture case\n")
    return target


def env(config=CONFIG):
    """The variables that point machine-setup.sh at `config`."""
    return {"SYSTEM_TOOLS_CONFIG": str(config),
            "MACHINE_SETUP_APPLICATIONS_DIR": str(NO_APPLICATIONS),
            "MACHINE_SETUP_LAUNCHDAEMONS_DIR": str(NO_LAUNCHDAEMONS),
            "MACHINE_SETUP_SPOTLIGHT_SUDOERS": str(NO_SUDOERS),
            "MACHINE_SETUP_NSMB_CONF": str(NSMB_CONF),
            "MACHINE_SETUP_REPAIRS_SUDOERS": str(NO_REPAIRS_SUDOERS),
            "MACHINE_SETUP_SECURITY": str(NO_KEYCHAIN),
            "MACHINE_SETUP_UV": str(NO_UV)}


def seal(case, stubs):
    """Fail `case` if machine-setup.sh reaches a real machine reader.

    Each MACHINE_READERS name the case has not stubbed in `stubs` gets a stub
    that records the call and exits 1. A cleanup fails the case with every
    recorded call. A stub the case writes, before or after, wins.
    LSOF is written the same way.
    """
    stubs = pathlib.Path(stubs)
    lsof = stubs / "lsof"
    if not lsof.exists():
        lsof.write_text(LSOF)
        lsof.chmod(0o755)
    log = stubs / "unstubbed.log"
    for name in MACHINE_READERS:
        path = stubs / name
        if path.exists():
            continue
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 1\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def check():
        calls = log.read_text() if log.exists() else ""
        case.assertEqual(calls, "", "machine-setup.sh reached a machine reader "
                         "the case did not stub; it must not read this Mac")
    case.addCleanup(check)


def render(template, label, home, root, pack=None):
    """A LaunchAgent template as the agents stage installs it; `pack` defaults as `SD_PACK_ROOT` does."""
    text = pathlib.Path(template).read_text()
    return (text.replace("@HOME@", str(home))
                .replace("@LABEL@", label)
                .replace("@ROOT@", str(root))
                .replace("@PACK@", str(pack or f"{home}/repos/platypeeps/sd-workflow")))


#: No global or system git config, and no XDG git ignore or attributes:
#: git reads `$XDG_CONFIG_HOME/git/ignore` and `attributes` (else
#: `~/.config/git/`) with no config file at all (system sd:7991). The
#: command-scope `core.*File=/dev/null` pair overrides those defaults
#: and leaves HOME and XDG_CONFIG_HOME alone for the code under test.
GIT_ISOLATION = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "core.excludesFile", "GIT_CONFIG_VALUE_0": os.devnull,
    "GIT_CONFIG_KEY_1": "core.attributesFile", "GIT_CONFIG_VALUE_1": os.devnull,
}


def git_env():
    """The environment for a fixture's own git call (system sd:7972).

    The caller's environment less every GIT_* variable, plus GIT_ISOLATION:
    the operator's core.hooksPath, signing, identity, ignore or attributes
    cannot fail, hang, run a hook or hide a file in a fixture repository.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**env, **GIT_ISOLATION}


def dispatch_pack(folder, *, new):
    """A pack checkout for the build-dispatch guard (pack sd:7933).

    A git repository at `folder` with two commits; the second stands in
    for the host-scoping commit. HEAD is that commit when `new`, else the
    one before it. Returns the env the guard reads: SD_PACK_ROOT and
    SD_DISPATCH_PACK_MIN.
    """
    import subprocess  # noqa: PLC0415
    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    real = shutil.which("git")

    def git(*args):
        return subprocess.run([real, "-C", str(folder), "-c", "user.name=fixture",
                               "-c", "user.email=fixture@example.test", *args],
                              check=True, capture_output=True, text=True, env=git_env(),
                              stdin=subprocess.DEVNULL).stdout.strip()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "before host scoping")
    git("commit", "-q", "--allow-empty", "-m", "host scoping")
    scoped = git("rev-parse", "HEAD")
    if not new:
        git("checkout", "-q", "--detach", "HEAD~1")
    return {"SD_PACK_ROOT": str(folder), "SD_DISPATCH_PACK_MIN": scoped}


def real_git(stubs):
    """A `git` in `stubs` that runs the machine's git, over a failing stub."""
    path = pathlib.Path(stubs) / "git"
    path.write_text(f'#!/bin/sh\nexec "{shutil.which("git")}" "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def source_text(folder=HERE.parent):
    """machine-setup's whole shell source: the entrypoint, then each file
    its MS_PARTS line sources, in that order (sd:13792). A test that reads
    the code, not runs it, reads this."""
    entry = (folder / "machine-setup.sh").read_text()
    parts = re.search(r'^MS_PARTS="([^"]*)"', entry, re.M).group(1).split()
    return "".join([entry, *((folder / f"{p}.sh").read_text() for p in parts)])


def source_files(folder=HERE.parent):
    """The entrypoint and its sourced files, in source order."""
    entry = folder / "machine-setup.sh"
    parts = re.search(r'^MS_PARTS="([^"]*)"', entry.read_text(), re.M).group(1).split()
    return [entry, *(folder / f"{p}.sh" for p in parts)]
