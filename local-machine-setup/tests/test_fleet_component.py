"""A component installs fleet-wide from the repository (sd:8607).

Setting up local-fseventsd on one machine took four artifacts that live in
that machine's own config folder, so none of them could be authored for the
other two machines from there, and no session reaches a satellite. Three of
the four now come out of the repository, through the refresh every satellite
already answers:

* the envs stage installs a tool's committed `.env.example` when no
  per-machine template names it, and only when that example holds no
  placeholder value -- an installed placeholder is a value the tool acts on;
* the cron stage installs `local-cron-jobs/examples/<job>.job` when no
  cron-jobs folder holds a copy, and a copy there keeps winning;
* the cron stage reads the repository's own `examples/profiles/common.cron`
  beside this machine's roster, and capture keeps those names out of the
  machine's profile.

Each case runs machine-setup.sh from a copy of the tracked repository under a
temporary root, with a logging stub for cron-jobs.sh, so no case touches
launchd, the operator's config folder or the checkout.
"""

import pathlib
import plistlib
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import profile_commit
from tests import fixture_config

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parent
ROOT = FOLDER.parent
HOST = "fixturehost"
# The subject profile-autocapture commits with, so a reworded one fails here.
CAPTURED = profile_commit.MESSAGE

# The repository folders these cases read: the script itself, lib/, the
# folders the envs stage seeds (ENVS) and the job examples the cron stage
# seeds from.
COPIED = ("local-machine-setup", "lib", "local-cron-jobs",
          "local-fseventsd", "local-notify", "local-statusline", "local-telemetry")

# The job the repository's examples/profiles/common.cron names, so every
# machine installs it; and one it does not, for the seeding cases alone.
FLEET_JOB = "fseventsd-hourly"
OTHER_JOB = "volume-probe-hourly"

# `dirs` is asked of a copy of the real script beside the stub: the
# folder lookup is cron-jobs.sh's own (sd:10797). Every other call logs.
CRON_JOBS_STUB = r"""#!/bin/sh
[ "$1" != dirs ] || exec sh "$(dirname "$0")/cron-jobs-real.sh" dirs
printf '%s\n' "$*" >> "$CRON_LOG"
exit 0
"""
REAL_CRON_JOBS = pathlib.Path(__file__).resolve().parents[2] / "local-cron-jobs/cron-jobs.sh"

# Nothing is loaded, so a job with a current plist still reads UNLOADED;
# every call is logged.
LAUNCHCTL_STUB = r"""#!/bin/sh
printf '%s\n' "$*" >> "$LAUNCHCTL_LOG"
exit 1
"""


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def tracked_copy(target):
    """The tracked files of COPIED, copied under `target`.

    No git-ignored file comes along: run from the checkout, live_env read an
    ignored local-notify/.env there (sd:6394), and a .env beside a tool would
    hide the very fallback these cases exercise.
    """
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *COPIED],
                           capture_output=True, text=True, check=True,
                           env=fixture_config.git_env()).stdout
    for name in filter(None, names.split("\0")):
        if "/tests/" in name:
            continue
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dst)
    return target


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.root = tracked_copy(self.base / "repo")
        self.script = self.root / "local-machine-setup/machine-setup.sh"
        self.examples = self.root / "local-cron-jobs/examples"
        self.config = fixture_config.copy_config(self.base)
        self.profiles = self.config / "machine-setup/profiles"
        self.jobs = self.config / "cron-jobs/jobs"
        self.home = self.base / "home"
        self.agents = self.home / "Library/LaunchAgents"
        self.agents.mkdir(parents=True)
        self.state = self.home / ".config/machine-setup"
        self.state.mkdir(parents=True)
        (self.state / "profile").write_text("personal\n")
        self.cron_log = self.base / "cron.log"
        self.cron_log.touch()
        self.launchctl_log = self.base / "launchctl.log"
        self.launchctl_log.touch()
        self.stubs = self.base / "stubs"
        write_exec(self.stubs / "launchctl", LAUNCHCTL_STUB)
        write_exec(self.stubs / "git", "#!/bin/sh\nexit 1\n")
        # doctor and capture read iTerm2's prefs and every app's bundle id
        # with `defaults`, and Spotlight's list through `sudo`. The real ones
        # read this Mac whatever HOME says (sd:2331): every key unset, no
        # ticket.
        for name in ("defaults", "sudo"):
            write_exec(self.stubs / name, "#!/bin/sh\nexit 1\n")
        # The cron stage's installer, so no case reaches launchd; the job
        # examples beside it stay the repository's own.
        write_exec(self.root / "local-cron-jobs/cron-jobs.sh", CRON_JOBS_STUB)
        shutil.copy(REAL_CRON_JOBS, self.root / "local-cron-jobs/cron-jobs-real.sh")
        fixture_config.seal(self, self.stubs)

    def run_script(self, *args, **extra):
        env = {
            "HOME": str(self.home),
            "MACHINE_SETUP_STATE": str(self.state),
            "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            **fixture_config.env(self.config),
            "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
            "CRON_JOBS_HOST": HOST,
            "CRON_LOG": str(self.cron_log),
            "LAUNCHCTL_LOG": str(self.launchctl_log),
            **extra,
        }
        return subprocess.run([str(self.script), *args], env=env, capture_output=True,
                              text=True, cwd=self.tmp.name, stdin=subprocess.DEVNULL,
                              timeout=180)

    def cron_calls(self):
        return self.cron_log.read_text().splitlines()

    def install_plist(self, job):
        """A plist in the shape local-cron-jobs' write_plist renders."""
        path = self.agents / f"{fixture_config.LABEL_PREFIX}.cron.{job}.plist"
        path.write_bytes(plistlib.dumps({
            "Label": f"{fixture_config.LABEL_PREFIX}.cron.{job}",
            "ProgramArguments": ["/opt/example/libexec/job-launch", "/bin/bash",
                                 "/opt/example/local-cron-jobs/cron-jobs.sh", "exec", job],
            "RunAtLoad": False,
        }))
        return path

    def break_job_listing(self):
        """Make the job file listing fail, as a cron-jobs.sh that cannot answer does."""
        (self.root / "local-cron-jobs/cron-jobs-real.sh").write_text("exit 1\n")


class EnvFromRepoExample(Case):
    """The envs stage's last fallback: the repository's own .env.example."""

    def live(self, folder):
        return self.config / folder / ".env"

    def template(self, scope, folder):
        path = self.config / f"machine-setup/envs/{scope}/{folder}.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_a_tool_with_no_template_is_installed_from_the_repo_example(self):
        result = self.run_script("update", "envs", "--apply")
        out = result.stdout
        live = self.live("fseventsd")
        self.assertIn(f"  MISSING {live}", out, out + result.stderr)
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(live.read_text(),
                         (self.root / "local-fseventsd/.env.example").read_text())
        self.assertEqual(stat.S_IMODE(live.stat().st_mode), 0o600)
        self.assertTrue((self.state / "installed/envs_local-fseventsd.sha").exists(), out)

    def test_a_profile_template_still_wins_over_the_repo_example(self):
        self.template("personal", "local-fseventsd").write_text("FSEVENTSD_RSS_MB=512\n")
        result = self.run_script("update", "envs", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.live("fseventsd").read_text(), "FSEVENTSD_RSS_MB=512\n")

    def test_a_profile_template_sets_where_telemetry_sends(self):
        """sd:12809: a satellite's template puts its collector in external mode toward the hub."""
        body = "GENAI_TRACES_MODE=external\nGENAI_TRACES_OTLP_ENDPOINT=https://hub.example.test:4339\n"
        self.template("personal", "local-telemetry").write_text(body)
        result = self.run_script("update", "envs", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.live("telemetry").read_text(), body)
        self.assertEqual(stat.S_IMODE(self.live("telemetry").stat().st_mode), 0o600)

    def test_an_example_of_comments_alone_installs_nothing(self):
        """sd:12809: local-telemetry's example sets no value; installed, its
        telemetry/.env would hide genai-traces/.env, an opt-out included."""
        old = self.config / "genai-traces" / ".env"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("GENAI_TRACES_MODE=off\n")
        result = self.run_script("update", "envs", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.live("telemetry").exists(), result.stdout)
        self.assertIn("local-telemetry/.env no template for personal", result.stdout)

    def test_a_common_template_still_wins_over_the_repo_example(self):
        self.template("common", "local-fseventsd").write_text("FSEVENTSD_RSS_MB=256\n")
        result = self.run_script("update", "envs", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.live("fseventsd").read_text(), "FSEVENTSD_RSS_MB=256\n")

    def test_an_example_holding_a_placeholder_installs_nothing(self):
        """local-notify's NTFY_TOPIC=change-me would post this machine's
        notifications to the public ntfy.sh topic `change-me`, and
        local-statusline's labels name example.test accounts. Neither is a
        safe default, so both keep asking for a per-machine template."""
        result = self.run_script("update", "envs", "--apply")
        out = result.stdout
        self.assertIn("  --      local-notify/.env no template for personal", out,
                      out + result.stderr)
        self.assertIn("  --      local-statusline/.env no template for personal", out)
        self.assertFalse(self.live("notify").exists(), out)
        self.assertFalse(self.live("statusline").exists(), out)

    def test_a_placeholder_in_the_example_is_not_installed_by_any_name(self):
        """The rule is the example's content, not a list of folder names: an
        example that gains a placeholder stops being installed."""
        (self.root / "local-fseventsd/.env.example").write_text(
            "FSEVENTSD_RSS_MB=4096\nFSEVENTSD_STATE=change-me\n")
        result = self.run_script("update", "envs", "--apply")
        out = result.stdout
        self.assertIn("  --      local-fseventsd/.env no template for personal", out,
                      out + result.stderr)
        self.assertFalse(self.live("fseventsd").exists(), out)

    def test_a_commented_line_in_the_example_is_no_placeholder(self):
        """sd:8609 review: a documented optional line is not a value the
        tool acts on, and env_template_diff skips a commented key too. Read
        as one, it turned the fleet install off and said "no template"."""
        example = self.root / "local-fseventsd/.env.example"
        example.write_text("FSEVENTSD_RSS_MB=4096\n"
                           "# Optional, off by default:\n"
                           "#FSEVENTSD_STATE=change-me\n")
        result = self.run_script("update", "envs", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(self.live("fseventsd").read_text(), example.read_text(), out)

    def test_a_rejected_example_names_the_value_it_rejected(self):
        """"no template for <profile>" names the wrong cause when a template
        is there and was refused, so the line says which value refused it."""
        (self.root / "local-fseventsd/.env.example").write_text(
            "FSEVENTSD_RSS_MB=4096\nFSEVENTSD_STATE=change-me\n")
        out = self.run_script("update", "envs", "--apply").stdout
        self.assertIn("  --      local-fseventsd/.env no template for personal, and "
                      "local-fseventsd/.env.example is not one: placeholder value(s) for "
                      "FSEVENTSD_STATE", out)
        self.assertFalse(self.live("fseventsd").exists(), out)

    def test_doctor_lists_a_folder_whose_example_was_rejected(self):
        """The `--` line is no drift word, so the one thing that still says a
        machine has no .env is doctor's own envs listing."""
        (self.root / "local-fseventsd/.env.example").write_text(
            "FSEVENTSD_RSS_MB=4096\nFSEVENTSD_STATE=change-me\n")
        self.run_script("update", "envs", "--apply")
        out = self.run_script("doctor").stdout
        self.assertRegex(out, r"folders without a filled \.env[^\n]*\n(    [^\n]*\n)*?"
                              r"    --      local-fseventsd/\.env  \(copy ")

    def test_a_tool_with_no_example_and_no_template_installs_nothing(self):
        (self.root / "local-fseventsd/.env.example").unlink()
        result = self.run_script("update", "envs", "--apply")
        out = result.stdout
        self.assertIn("  --      local-fseventsd/.env no template for personal", out,
                      out + result.stderr)
        self.assertFalse(self.live("fseventsd").exists(), out)

    def test_doctor_still_warns_about_a_placeholder_a_live_env_holds(self):
        """The placeholder rule has one reader list; doctor's own check keeps
        reporting a value that got into a live .env another way."""
        live = self.live("fseventsd")
        live.parent.mkdir(parents=True)
        live.write_text("FSEVENTSD_RSS_MB=change-me\n")
        out = self.run_script("doctor").stdout
        self.assertIn("    WARN    local-fseventsd/.env — 1 of 1 value(s) still placeholder", out)


class CronJobFromRepoExample(Case):
    """The cron stage seeds a job file from local-cron-jobs/examples."""

    def setUp(self):
        super().setUp()
        # OTHER_JOB is in no repository roster, so these cases exercise the
        # seeding alone; the profile names it.
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n")

    def seeded(self, job=OTHER_JOB):
        return self.jobs / f"{job}.job"

    def test_a_roster_job_with_no_file_is_seeded_from_the_repo_example(self):
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  MISSING {self.seeded()}", out, out + result.stderr)
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(self.seeded().read_text(),
                         (self.examples / f"{OTHER_JOB}.job").read_text())
        self.assertIn(f"install {OTHER_JOB}", self.cron_calls())

    def test_a_hub_profile_installs_the_needs_sweep_with_no_profile_line(self):
        """sd:10411: no hub profile named needs-sweep-nightly, so the hub ran
        no sweep. The fixture profile names sd-dashboard: a plain hub."""
        job = "needs-sweep-nightly"
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn(f"install {job}", self.cron_calls(), out)
        self.assertEqual(self.seeded(job).read_text(),
                         (self.examples / f"{job}.job").read_text())

    def test_a_hub_profile_installs_the_skill_review_with_no_profile_line(self):
        """system sd:13408: the weekly watched-repo review runs on the hub
        with no profile line, as the needs sweep does."""
        job = "skill-intake-weekly"
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn(f"install {job}", self.cron_calls(), out)
        self.assertEqual(self.seeded(job).read_text(),
                         (self.examples / f"{job}.job").read_text())

    def test_a_hub_profile_installs_the_nas_bulk_copy_with_no_profile_line(self):
        """Review (sd:10899): the bulk NAS copy left sd-db-backup for its
        own job, which no hub profile names. A plain hub seeds and
        installs it, as it does the needs sweep."""
        job = "mirror-sync-nas"
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn(f"install {job}", self.cron_calls(), out)
        self.assertEqual(self.seeded(job).read_text(),
                         (self.examples / f"{job}.job").read_text())

    def test_a_hub_profile_seeds_the_preview_copy_with_no_profile_line(self):
        """sd:16406: runner-backup-nightly runs only the steps this record
        names, and no profile names the preview's refresh."""
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("sd-preview-copy", self.wanted().read_text().splitlines())
        self.assertTrue(self.seeded("sd-preview-copy").is_file())

    def test_a_hub_profile_that_drops_the_needs_sweep_installs_none(self):
        """Lane review: a `!name` line opts out of it, as of a fleet job."""
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n!needs-sweep-nightly\n")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn("install needs-sweep-nightly", self.cron_calls(), out)
        self.assertFalse(self.seeded("needs-sweep-nightly").exists(), out)

    def test_a_dropped_needs_sweep_already_installed_is_drift_to_report(self):
        """Review round 2: an opt-out after the seed leaves the job, as for any
        job with a job file (sd:7335); the stage names it and the remedy."""
        job = "needs-sweep-nightly"
        self.run_script("update", "cron", "--apply")
        self.install_plist(job)
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n!{job}\n")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {job} — has a job file", out, out + result.stderr)
        self.assertIn(f"cron-jobs.sh uninstall {job}", out)

    def test_doctor_checks_the_hub_seeded_needs_sweep_is_loaded(self):
        """sd:10427: the cron stage installs it on a plain hub, so doctor
        checks it too; it read the profile and the repo roster alone."""
        out = self.run_script("doctor").stdout
        self.assertIn(f"  WARN    not loaded: {fixture_config.LABEL_PREFIX}"
                      ".cron.needs-sweep-nightly", out)

    def test_doctor_skips_a_dropped_needs_sweep(self):
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n!needs-sweep-nightly\n")
        out = self.run_script("doctor").stdout
        self.assertNotIn("needs-sweep-nightly", out)

    def test_candidates_counts_the_hub_seeded_needs_sweep_as_listed(self):
        """sd:10427: a `.` mark asked for a profile line the stage does
        not need."""
        write_exec(self.root / "local-cron-jobs/cron-jobs.sh",
                   "#!/bin/sh\n[ \"$1\" = list ] || exit 0\n"
                   "printf 'JOB SCHEDULE\\nneeds-sweep-nightly x\\n'\n")
        out = self.run_script("candidates", "cron").stdout
        self.assertIn("  + needs-sweep-nightly", out, out)

    def test_capture_leaves_the_hub_seeded_needs_sweep_out(self):
        """sd:10427: a captured line outlives a later `!` line, since the
        profile's own entries are not dropped by it."""
        job = "needs-sweep-nightly"
        self.jobs.mkdir(parents=True)
        (self.jobs / f"{job}.job").write_text('JOB_SCHEDULE="0 3 * * *"\n')
        (self.jobs / "own-job.job").write_text('JOB_SCHEDULE="0 4 * * *"\n')
        for name in (job, "own-job"):
            self.install_plist(name)
        # The agent roster is refused, as no agent is installed here; the
        # cron roster is written all the same.
        result = self.run_script("capture", "--apply")
        self.assertNotIn("personal.cron —", result.stdout, result.stderr)
        cron = (self.profiles / "personal.cron").read_text()
        self.assertIn("own-job", cron)
        self.assertNotIn(job, cron)

    def test_capture_on_a_promoted_standby_keeps_its_own_role_lines(self):
        """Review: a satellite's profile names build-dispatch, its own tick;
        while it holds the role, capture dropped that line, so the
        hand-back left its dispatcher stopped."""
        (self.profiles / "personal.agent").write_text("# a standby: no sd agent\n")
        (self.profiles / "personal.cron").write_text("build-dispatch\n")
        pack = self.base / "pack"
        write_exec(pack / "bin/sd", "#!/bin/sh\necho 'fence: holder: standby'\n")
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        db.touch()
        self.jobs.mkdir(parents=True)
        # own-job keeps the roster from being empty, which capture refuses.
        for job in ("build-dispatch", "sd-db-backup", "own-job"):
            (self.jobs / f"{job}.job").write_text('JOB_SCHEDULE="0 3 * * *"\n')
            self.install_plist(job)
        result = self.run_script("capture", "--apply", SD_PACK_ROOT=str(pack))
        cron = (self.profiles / "personal.cron").read_text()
        self.assertIn("own-job", cron, result.stdout + result.stderr)
        self.assertIn("build-dispatch", cron, result.stdout + result.stderr)
        self.assertNotIn("sd-db-backup", cron)

    def test_a_profile_dropping_its_last_job_still_sweeps(self):
        """sd:10427: the stage returned at "no jobs in this profile" before
        the sweep, so an installed job with no file stayed unreported."""
        (self.profiles / "personal.cron").write_text(
            "".join(f"!{j}\n" for j in (FLEET_JOB, "machine-health-hourly", "secrets-cache-daily",
                                        "needs-sweep-nightly", "mirror-sync-nas", "sd-preview-copy",
                                        "skill-intake-weekly", "runner-backup-nightly")))
        self.install_plist("gone-job")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn("  no jobs in this profile", out)
        self.assertIn("  EXTRA   gone-job", out, out)
        self.assertIn("uninstall gone-job", self.cron_calls())

    def test_an_unreadable_fence_sweeps_no_hub_job(self):
        """Review: on a promoted standby with an empty roster, a fence
        that cannot be read read as "not the holder", and the sweep
        uninstalled the hub's backup job."""
        (self.profiles / "personal.agent").write_text("# a standby: no sd agent\n")
        (self.profiles / "personal.satellite").write_text("hub.example.test\n")
        (self.profiles / "personal.cron").write_text(
            "".join(f"!{j}\n" for j in (FLEET_JOB, "machine-health-hourly", "secrets-cache-daily",
                                        "needs-sweep-nightly")))
        pack = self.base / "pack"
        write_exec(pack / "bin/sd", "#!/bin/sh\nexit 1\n")
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        db.touch()
        self.jobs.mkdir(parents=True)
        (self.jobs / "sd-db-backup.job").write_text('JOB_SCHEDULE="0 3 * * *"\n')
        self.install_plist("sd-db-backup")
        result = self.run_script("update", "cron", "--apply",
                                 SD_PACK_ROOT=str(pack))
        out = result.stdout
        self.assertIn("  MISSING hub fence", out, out + result.stderr)
        self.assertNotIn("uninstall sd-db-backup", self.cron_calls(), out)

    def wanted(self):
        return self.home / ".local/state/cron-jobs/wanted"

    def test_the_stage_records_the_jobs_it_wants_here(self):
        """Review of sd:13704: a runner runs the steps this machine runs.
        The stage's own list says which: the profile's, the fleet's and a
        plain hub's seeded role jobs, less each `!` line; not the plists."""
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n!mirror-sync-nas\n")
        result = self.run_script("update", "cron")
        self.assertFalse(self.wanted().exists(), "a dry run writes no record")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        jobs = self.wanted().read_text().splitlines()
        self.assertEqual(len(jobs), len(set(jobs)), jobs)
        for job in (OTHER_JOB, FLEET_JOB, "needs-sweep-nightly", "runner-backup-nightly"):
            self.assertIn(job, jobs)
        self.assertNotIn("mirror-sync-nas", jobs)
        self.assertEqual([p.name for p in self.wanted().parent.iterdir() if "wanted" in p.name],
                         ["wanted"], "no part file is left")

    def test_a_listed_step_brings_its_runner(self):
        """Review of sd:13704: a profile written before the runners were
        scheduled lists health-check-nightly and repo-sync-nightly but
        not runner-maintenance-nightly. Their jobs went manual, so the
        update left neither one running."""
        (self.profiles / "personal.cron").write_text(
            "health-check-nightly\nrepo-sync-nightly\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("install runner-maintenance-nightly", self.cron_calls(), result.stdout)
        self.assertIn("runner-maintenance-nightly", self.wanted().read_text().splitlines())

    def test_a_step_copy_with_its_own_calendar_reads_differs_on_its_runner(self):
        """Lane review of sd:13704: an edited sd-db-backup.job keeps its
        own 05:05 calendar, so runner-backup-nightly runs none of its
        steps. The stage names that mixed state, a DIFFERS line, and the
        file to set manual; a stock copy reads no such line."""
        (self.profiles / "personal.cron").write_text("sd-db-backup\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("DIFFERS runner-backup-nightly", result.stdout)
        copy = self.jobs / "sd-db-backup.job"
        copy.write_text('JOB_SCHEDULE="5 5 * * *"\nJOB_COMMAND="true --keep 14"\n')
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"  DIFFERS runner-backup-nightly — sd-db-backup keeps its own calendar "
                      f"(5 5 * * *) in {copy}", result.stdout, result.stdout + result.stderr)

    def test_an_unread_step_calendar_reads_unknown_on_its_runner(self):
        """A failed read is no clean bill: the stage says it cannot tell."""
        (self.profiles / "personal.cron").write_text("sd-db-backup\n")
        (self.root / "local-cron-jobs/sd_steps.py").write_text("import sys\nsys.exit(3)\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("  UNKNOWN runner-backup-nightly — cannot read its steps' calendars",
                      result.stdout)
        self.assertNotIn("DIFFERS runner-backup-nightly", result.stdout)

    def test_a_dropped_runner_stays_dropped(self):
        (self.profiles / "personal.cron").write_text(
            "health-check-nightly\n!runner-maintenance-nightly\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("install runner-maintenance-nightly", self.cron_calls(), result.stdout)

    def test_a_satellite_records_no_hub_only_job(self):
        (self.profiles / "personal.satellite").write_text("hub.example.test\n")
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\nsd-db-backup\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertIn("  SKIP    sd-db-backup — hub only", result.stdout, result.stdout + result.stderr)
        jobs = self.wanted().read_text().splitlines()
        self.assertIn(OTHER_JOB, jobs)
        self.assertNotIn("sd-db-backup", jobs)

    def test_an_unreadable_fence_keeps_the_last_record(self):
        """A fence that cannot be read reads as "not the holder": a record
        written then would drop the role's backup steps, and the runner
        would skip them. The stage leaves the last record as it is."""
        (self.profiles / "personal.agent").write_text("# a standby: no sd agent\n")
        (self.profiles / "personal.satellite").write_text("hub.example.test\n")
        pack = self.base / "pack"
        write_exec(pack / "bin/sd", "#!/bin/sh\nexit 1\n")
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        db.touch()
        self.wanted().parent.mkdir(parents=True, exist_ok=True)
        self.wanted().write_text("sd-db-backup\noffsite-verify\n")
        result = self.run_script("update", "cron", "--apply", SD_PACK_ROOT=str(pack))
        self.assertIn("  MISSING hub fence", result.stdout, result.stdout + result.stderr)
        self.assertEqual(self.wanted().read_text(), "sd-db-backup\noffsite-verify\n")

    def test_an_unreadable_fence_keeps_a_listed_build_dispatch(self):
        """sd:10774: on a standby whose profile lists build-dispatch, an
        unread fence read as "not the holder", and the pack guard
        uninstalled the role's dispatcher until the next run."""
        (self.profiles / "personal.agent").write_text("# a standby: no sd agent\n")
        (self.profiles / "personal.satellite").write_text("hub.example.test\n")
        (self.profiles / "personal.cron").write_text("build-dispatch\nown-job\n")
        pack = self.base / "pack"
        write_exec(pack / "bin/sd", "#!/bin/sh\nexit 1\n")
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        db.touch()
        self.jobs.mkdir(parents=True)
        for job in ("build-dispatch", "sd-db-backup", "own-job"):
            (self.jobs / f"{job}.job").write_text('JOB_SCHEDULE="0 3 * * *"\n')
            self.install_plist(job)
        result = self.run_script("update", "cron", "--apply",
                                 SD_PACK_ROOT=str(pack))
        out = result.stdout
        self.assertIn("  MISSING hub fence", out, out + result.stderr)
        calls = self.cron_calls()
        self.assertNotIn("uninstall build-dispatch", calls, out)
        self.assertNotIn("uninstall sd-db-backup", calls, out)

    def test_a_satellite_profile_gets_no_needs_sweep(self):
        (self.profiles / "personal.satellite").write_text("hub.example.test\n")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn("install needs-sweep-nightly", self.cron_calls(), out)

    def test_a_copy_in_the_config_folder_keeps_winning(self):
        self.jobs.mkdir(parents=True)
        own = 'JOB_SCHEDULE="7 4 * * *"\n# this machine\n'
        self.seeded().write_text(own)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(self.seeded().read_text(), own)
        self.assertNotIn(f"  MISSING {self.seeded()}", out)

    def test_a_copy_in_this_hosts_folder_keeps_winning(self):
        (self.jobs / HOST).mkdir(parents=True)
        own = 'JOB_SCHEDULE="9 4 * * *"\n'
        (self.jobs / HOST / f"{OTHER_JOB}.job").write_text(own)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual((self.jobs / HOST / f"{OTHER_JOB}.job").read_text(), own)
        self.assertFalse(self.seeded().exists(), out)

    def test_a_roster_job_the_examples_do_not_hold_is_reported_as_before(self):
        (self.profiles / "personal.cron").write_text("no-such-job\n")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn("  MISSING no-such-job — no plist installed", out, out + result.stderr)
        self.assertFalse((self.jobs / "no-such-job.job").exists(), out)
        self.assertIn("install no-such-job", self.cron_calls())

    def test_a_job_file_list_that_cannot_be_read_seeds_nothing(self):
        """A failed listing is no answer: it must not read as "no copy here"
        and overwrite a job file this machine holds."""
        self.jobs.mkdir(parents=True)
        own = 'JOB_SCHEDULE="7 4 * * *"\n'
        self.seeded().write_text(own)
        self.break_job_listing()
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn("  MISSING job file list", out, out + result.stderr)
        self.assertEqual(self.seeded().read_text(), own)

    def test_a_dry_run_seeds_no_job_file(self):
        result = self.run_script("update", "cron")
        out = result.stdout
        self.assertIn(f"  MISSING {self.seeded()}", out, out + result.stderr)
        self.assertIn("[dry-run]", out)
        self.assertFalse(self.seeded().exists(), out)
        self.assertEqual(self.cron_calls(), [])

    def test_a_seed_that_cannot_be_written_is_reported_and_installs_nothing(self):
        self.jobs.parent.mkdir(parents=True)
        self.jobs.mkdir()
        self.jobs.chmod(0o500)
        self.addCleanup(self.jobs.chmod, 0o700)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn("  FAILED  ", out, out + result.stderr)
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertFalse(self.seeded().exists(), out)
        self.assertNotIn(f"install {OTHER_JOB}", self.cron_calls())


REAL_GIT = shutil.which("git")


RUNNER_STEPS = {
    "runner-backup-nightly": ["sd-db-backup", "sd-preview-copy", "mirror-sync-nas", "offsite-verify"],
    "runner-maintenance-nightly": ["repo-sync-nightly", "machine-setup-update-nightly",
                                   "maintenance-nightly", "health-check-nightly"],
}


class CronRunnerWaitsForEditedStep(Case):
    """Lead review of sd:13704: the steps' examples went manual and a
    runner took their calendars. An edited step copy keeps its own
    calendar, the untouched ones migrated, and the runner's hold left
    every migrated step running nowhere. While a step copy keeps its own
    calendar, the stage migrates none of the runner's steps and installs
    no runner: each step keeps its calendar, as before the runners."""

    def setUp(self):
        super().setUp()
        # Each step's example was a calendared job, then went manual; the
        # runners came with it. Its copy here is that older example.
        self.git("init", "-q")
        self.olds = {}
        for steps in RUNNER_STEPS.values():
            for minute, step in enumerate(steps):
                example = self.examples / f"{step}.job"
                current = example.read_text()
                self.assertIn('JOB_SCHEDULE="manual"\n', current, step)
                self.olds[step] = (current, current.replace(
                    'JOB_SCHEDULE="manual"\n', f'JOB_SCHEDULE="{minute} 4 * * *"\n'))
                example.write_text(self.olds[step][1])
        self.git("add", "-A")
        self.git("commit", "-qm", "calendared steps")
        for step, (current, _) in self.olds.items():
            (self.examples / f"{step}.job").write_text(current)
        self.git("commit", "-qam", "manual steps, scheduled runners")
        write_exec(self.stubs / "git",
                   "#!/bin/sh\nGIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 "
                   f"exec '{REAL_GIT}' \"$@\"\n")
        self.jobs.mkdir(parents=True)
        # launchd holds a label once an install loaded it, but not a job
        # named in FAIL_BOOTSTRAP: its bootstrap failed (sd:13920).
        write_exec(self.root / "local-cron-jobs/cron-jobs.sh", CRON_JOBS_STUB.replace(
            "exit 0\n",
            '[ "$1" != install ] || [ "$2" = "${FAIL_BOOTSTRAP:-}" ] || : > "$CRON_LOG.loaded.$2"\n'
            "exit 0\n"))
        write_exec(self.stubs / "launchctl",
                   '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$LAUNCHCTL_LOG"\n'
                   '[ "$1" = print ] && [ -e "$CRON_LOG.loaded.${2##*.cron.}" ] || exit 1\n')

    def git(self, *args):
        subprocess.run([REAL_GIT, "-C", str(self.root), "-c", "user.name=t",
                        "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false",
                        *args], env=fixture_config.git_env(), check=True)

    def stage(self, runner, edited=None, **extra):
        """Every step of the runner as an untouched older copy, one edited
        (its calendar moved) when `edited` names it; the runner installed."""
        steps = RUNNER_STEPS[runner]
        (self.profiles / "personal.cron").write_text("".join(f"{s}\n" for s in steps))
        for step in steps:
            text = self.olds[step][1]
            if step == edited:
                text = text.replace(" 4 * * *", " 5 * * *")
            (self.jobs / f"{step}.job").write_text(text)
            self.install_plist(step)
        self.install_plist(runner)
        result = self.run_script("update", "cron", "--apply", **extra)
        if not extra:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_an_edited_step_holds_the_migration_and_the_runner(self):
        for runner, steps in RUNNER_STEPS.items():
            for edited in (steps[0], steps[-1]):
                with self.subTest(runner=runner, edited=edited):
                    self.cron_log.write_text("")
                    out = self.stage(runner, edited)
                    for step in steps:
                        copy = (self.jobs / f"{step}.job").read_text()
                        self.assertNotIn('JOB_SCHEDULE="manual"', copy, step + "\n" + out)
                        self.assertNotIn(f"STALE   {self.jobs / step}.job", out)
                    calls = self.cron_calls()
                    self.assertNotIn(f"install {runner}", calls, out)
                    self.assertIn(f"uninstall {runner}", calls, out)
                    self.assertIn(f"  DIFFERS {runner} — {edited} keeps its own calendar ", out)
                    self.assertIn(f"in {self.jobs / edited}.job; the runner waits for it", out)

    def base_cal(self, step):
        return re.search(r'^# BASE_SCHEDULE="([^"]+)"$', self.olds[step][0], re.M).group(1)

    def apply(self, runner, copies, profile="", runner_copy=None):
        """Step copies as given (None: no file), the runner installed and,
        with `runner_copy`, a config copy of the runner; the stage applied."""
        steps = RUNNER_STEPS[runner]
        (self.profiles / "personal.cron").write_text("".join(f"{s}\n" for s in steps) + profile)
        for step in steps:
            path = self.jobs / f"{step}.job"
            if path.exists():
                path.unlink()
            if copies.get(step) is not None:
                path.write_text(copies[step])
            self.install_plist(step)
        if runner_copy is not None:
            (self.jobs / f"{runner}.job").write_text(runner_copy)
        self.install_plist(runner)
        self.cron_log.write_text("")
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def assert_base_back(self, step, why, out):
        copy = (self.jobs / f"{step}.job").read_text()
        self.assertIn(f'JOB_SCHEDULE="{self.base_cal(step)}"\n', copy, out)
        self.assertNotIn('JOB_SCHEDULE="manual"', copy, out)
        self.assertIn(f"  DIFFERS {step} — {why}; its base calendar ({self.base_cal(step)}) "
                      f"is back in {self.jobs / step}.job", out)
        self.assertIn(f"install {step}", self.cron_calls(), out)

    def test_a_held_runner_gives_a_manual_step_its_base_calendar(self):
        """Lead review of sd:13704: a step copy already manual (the current
        example) beside an edited sibling ran nowhere: the runner waits."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                copies = {s: self.olds[s][1] for s in steps}
                copies[steps[0]] = self.olds[steps[0]][1].replace(" 4 * * *", " 5 * * *")
                copies[steps[-1]] = self.olds[steps[-1]][0]
                out = self.apply(runner, copies)
                self.assert_base_back(steps[-1], f"{runner} waits for a step's own calendar", out)

    def test_a_restored_base_calendar_does_not_hold_the_runner_later(self):
        """sd:14017: a base calendar written back into an untouched copy
        read as an operator edit, so the runner stayed held after the
        operator set the edited sibling manual."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                copies = {s: self.olds[s][1] for s in steps}
                copies[steps[0]] = self.olds[steps[0]][1].replace(" 4 * * *", " 5 * * *")
                copies[steps[-1]] = self.olds[steps[-1]][0]
                out = self.apply(runner, copies)
                self.assert_base_back(steps[-1], f"{runner} waits for a step's own calendar", out)
                first = self.jobs / f"{steps[0]}.job"
                first.write_text(re.sub(r'^JOB_SCHEDULE=.*$', 'JOB_SCHEDULE="manual"',
                                        first.read_text(), flags=re.M))
                self.cron_log.write_text("")
                result = self.run_script("update", "cron", "--apply")
                out = result.stdout
                self.assertEqual(result.returncode, 0, out + result.stderr)
                self.assertNotIn(f"  DIFFERS {runner} — ", out)
                self.assertIn('JOB_SCHEDULE="manual"',
                              (self.jobs / f"{steps[-1]}.job").read_text(), out)

    def test_an_edited_restored_calendar_stays(self):
        """Review of sd:14017: a restored copy whose calendar the operator
        then changed read as untouched (its schedule read back as
        manual), and the example replaced the operator's calendar."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                copies = {s: self.olds[s][1] for s in steps}
                copies[steps[0]] = self.olds[steps[0]][1].replace(" 4 * * *", " 5 * * *")
                copies[steps[-1]] = self.olds[steps[-1]][0]
                out = self.apply(runner, copies)
                self.assert_base_back(steps[-1], f"{runner} waits for a step's own calendar", out)
                last = self.jobs / f"{steps[-1]}.job"
                mine = re.sub(r'^JOB_SCHEDULE=.*$', 'JOB_SCHEDULE="7 7 * * *"',
                              last.read_text(), flags=re.M)
                last.write_text(mine)
                first = self.jobs / f"{steps[0]}.job"
                first.write_text(re.sub(r'^JOB_SCHEDULE=.*$', 'JOB_SCHEDULE="manual"',
                                        first.read_text(), flags=re.M))
                result = self.run_script("update", "cron", "--apply")
                out = result.stdout
                self.assertEqual(result.returncode, 0, out + result.stderr)
                self.assertEqual(last.read_text(), mine, out)
                self.assertIn(f"  DIFFERS {runner} — {steps[-1]} keeps its own calendar ", out)

    def test_a_held_runner_gives_a_seeded_step_its_base_calendar(self):
        """Lead review of sd:13704: a held runner, and a step with no file
        seeded from the manual example: it ran nowhere."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                copies = {s: self.olds[s][1] for s in steps}
                copies[steps[0]] = self.olds[steps[0]][1].replace(" 4 * * *", " 5 * * *")
                copies[steps[-1]] = None
                out = self.apply(runner, copies)
                self.assert_base_back(steps[-1], f"{runner} waits for a step's own calendar", out)

    def test_a_manual_runner_copy_gives_its_steps_their_base_calendars(self):
        """Lead review of sd:13704: an edited runner copy kept manual while
        its untouched steps migrated to manual: none of them ran."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                mine = re.sub(r'^JOB_SCHEDULE=.*$', 'JOB_SCHEDULE="manual"',
                              (self.examples / f"{runner}.job").read_text(), flags=re.M)
                out = self.apply(runner, {s: self.olds[s][1] for s in steps},
                                 runner_copy=mine + "JOB_TIMEOUT=9h\n")
                for step in steps:
                    self.assert_base_back(step, f"{runner} is manual in {self.jobs / runner}.job",
                                          out)

    def test_an_opted_out_runner_gives_its_steps_their_base_calendars(self):
        """Lead review of sd:13704: `!runner-…` dropped the runner, and the
        steps the profile still lists migrated to manual: none ran."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                out = self.apply(runner, {s: self.olds[s][1] for s in steps},
                                 profile=f"!{runner}\n")
                for step in steps:
                    self.assert_base_back(step, f"{runner} is not one of this machine's jobs", out)

    def test_a_dropped_runner_with_a_job_file_stays_and_says_what_to_check(self):
        """sd:13877 ruling: the stage never uninstalls a runner a
        `!runner-…` line drops; its line says it runs nothing beside a
        calendared step, and what to check before an uninstall by hand."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                out = self.apply(runner, {s: self.olds[s][1] for s in steps},
                                 profile=f"!{runner}\n",
                                 runner_copy=(self.examples / f"{runner}.job").read_text())
                self.assertIn(
                    f"  DIFFERS {runner} — dropped by its ! line in personal.cron; left installed: "
                    "it runs nothing while a step has its own calendar. Uninstall it with "
                    f"local-cron-jobs/cron-jobs.sh uninstall {runner} only after an applied "
                    "update with no line above that says FAILED, UNKNOWN or 'runs nowhere' for "
                    "its steps; to keep it, remove the ! line\n", out)
                self.assertNotIn(f"DIFFERS {runner} — has a job file", out)
                self.assertNotIn("uninstall ", self.cron_calls(), out)

    def test_a_runner_taken_back_runs_its_steps_again(self):
        """sd:13877: with the `!runner-…` line gone, the next update wants
        the runner and turns the calendars it had restored manual."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                out = self.apply(runner, {s: self.olds[s][1] for s in steps},
                                 profile=f"!{runner}\n",
                                 runner_copy=(self.examples / f"{runner}.job").read_text())
                for step in steps:
                    self.assert_base_back(step, f"{runner} is not one of this machine's jobs", out)
                (self.profiles / "personal.cron").write_text("".join(f"{s}\n" for s in steps))
                result = self.run_script("update", "cron", "--apply")
                out = result.stdout
                self.assertEqual(result.returncode, 0, out + result.stderr)
                self.assertNotIn(f"DIFFERS {runner}", out)
                wanted = (self.home / ".local/state/cron-jobs/wanted").read_text().split()
                self.assertIn(runner, wanted, out)
                for step in steps:
                    self.assertEqual((self.jobs / f"{step}.job").read_text(),
                                     self.olds[step][0], step + "\n" + out)

    def test_a_restored_calendar_is_not_rewritten_on_the_next_run(self):
        """Class partial restore, over time: a restored copy read as an
        untouched older example, so each later run replaced it with the
        manual example and restored it again: a backup, a reinstall and
        a DIFFERS line every night."""
        for runner, steps in RUNNER_STEPS.items():
            manual = re.sub(r'^JOB_SCHEDULE=.*$', 'JOB_SCHEDULE="manual"',
                            (self.examples / f"{runner}.job").read_text(), flags=re.M)
            for kind, kw in (("dropped", {"profile": f"!{runner}\n"}),
                             ("manual copy", {"runner_copy": manual + "JOB_TIMEOUT=9h\n"})):
                with self.subTest(runner=runner, kind=kind):
                    (self.jobs / f"{runner}.job").unlink(missing_ok=True)
                    self.apply(runner, {s: self.olds[s][1] for s in steps}, **kw)
                    before = {s: (self.jobs / f"{s}.job").read_text() for s in steps}
                    result = self.run_script("update", "cron", "--apply")
                    out = result.stdout
                    self.assertEqual(result.returncode, 0, out + result.stderr)
                    self.assertNotIn("base calendar (", out)
                    for step in steps:
                        self.assertNotIn(f"STALE   {self.jobs / step}.job", out)
                        self.assertEqual((self.jobs / f"{step}.job").read_text(), before[step])

    def test_a_restored_copy_still_takes_a_fix_to_its_example(self):
        """sd:14220: a restored copy was never compared again while no
        runner ran its step, so a fix to the example reached it never."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                kw = {"profile": f"!{runner}\n"}
                self.apply(runner, {s: self.olds[s][1] for s in steps}, **kw)
                step = steps[0]
                copy = self.jobs / f"{step}.job"
                example = self.examples / f"{step}.job"
                example.write_text(example.read_text() + "JOB_TIMEOUT=9h\n")
                self.git("commit", "-qam", f"fix {step}")
                self.cron_log.write_text("")
                result = self.run_script("update", "cron", "--apply")
                out = result.stdout
                self.assertEqual(result.returncode, 0, out + result.stderr)
                self.assertIn("JOB_TIMEOUT=9h\n", copy.read_text(), out)
                # The install is the plist check's, once: the stub's
                # verify passes, so none here (sd:14220 lane review).
                self.assertIn(f'JOB_SCHEDULE="{self.base_cal(step)}"\n', copy.read_text(), out)
                self.assertIn(f"  DIFFERS {step} — {runner} is not one of this machine's "
                              f"jobs; its base calendar ({self.base_cal(step)}) is back", out)
                # Once: the next run finds nothing to change.
                before = copy.read_text()
                out = self.run_script("update", "cron", "--apply").stdout
                self.assertEqual(copy.read_text(), before)
                self.assertNotIn("base calendar (", out)

    def test_a_failed_calendar_bootstrap_keeps_the_last_calendar(self):
        """sd:14220 lane review: each path that wrote the manual example
        into a copy no runner runs installed it, then put the base
        calendar back and installed again. A bootstrap that failed twice
        on that second install kept the accepted manual plist: the step
        ran nowhere, with no alert. One install now carries the
        calendar, so a failed one keeps the last working plist."""
        # install renders the copy's JOB_SCHEDULE; a calendared one fails
        # its bootstrap, and launchd keeps the plist it accepted last.
        write_exec(self.root / "local-cron-jobs/cron-jobs.sh", CRON_JOBS_STUB.replace(
            "exit 0\n",
            'case "$1" in install|verify) ;; *) exit 0 ;; esac\n'
            's=$(grep "^JOB_SCHEDULE=" "$JOBS_DIR/$2.job" | tail -n 1)\n'
            'if [ "$1" = verify ]; then\n'
            '  [ "$s" = "$(cat "$CRON_LOG.accepted.$2" 2>/dev/null)" ]; exit\n'
            'fi\n'
            'printf "%s\\n" "$s" >> "$CRON_LOG.installs.$2"\n'
            'case "$s" in *manual*) ;; *) exit 1 ;; esac\n'
            'printf "%s\\n" "$s" > "$CRON_LOG.accepted.$2"\n'
            ': > "$CRON_LOG.loaded.$2"\n'))
        runner, steps = "runner-backup-nightly", RUNNER_STEPS["runner-backup-nightly"]
        step = steps[0]
        copy = self.jobs / f"{step}.job"
        example = self.examples / f"{step}.job"
        restored = self.olds[step][0].replace(
            'JOB_SCHEDULE="manual"\n', f'JOB_SCHEDULE="{self.base_cal(step)}"\n')
        restored += f'# restored by machine-setup while its runner waits: ' \
                    f'JOB_SCHEDULE="{self.base_cal(step)}"\n'
        held = {steps[1]: self.olds[steps[1]][1].replace(" 4 * * *", " 5 * * *")}
        cases = {
            # A restored copy whose example took a fix.
            "restored": (f"!{runner}\n", {step: restored}, True),
            # An untouched copy of the calendared example, refreshed.
            "older": (f"!{runner}\n", {step: self.olds[step][1]}, False),
            # No copy: seeded from the manual example.
            "seeded": (f"!{runner}\n", {}, False),
            # No copy, and the runner waits for an edited sibling.
            "held": ("", held, False),
        }
        for name, (profile, copies, fix) in cases.items():
            with self.subTest(path=name):
                example.write_text(self.olds[step][0])
                if fix:
                    example.write_text(self.olds[step][0] + "JOB_TIMEOUT=9h\n")
                self.git("commit", "-qam", f"{name}: {step}", "--allow-empty")
                for f in self.cron_log.parent.glob(f"{self.cron_log.name}.*"):
                    f.unlink()
                (self.profiles / "personal.cron").write_text(
                    "".join(f"{s}\n" for s in steps) + profile)
                for s in steps:
                    (self.jobs / f"{s}.job").unlink(missing_ok=True)
                    if s in copies:
                        (self.jobs / f"{s}.job").write_text(copies[s])
                    self.install_plist(s)
                self.install_plist(runner)
                self.cron_log.write_text("")
                # The working plist launchd holds: a calendar.
                last = pathlib.Path(f"{self.cron_log}.accepted.{step}")
                last.write_text('JOB_SCHEDULE="1 2 * * *"\n')
                pathlib.Path(f"{self.cron_log}.loaded.{step}").touch()
                result = self.run_script("update", "cron", "--apply",
                                         JOBS_DIR=str(self.jobs))
                out = result.stdout + result.stderr
                self.assertIn(f'JOB_SCHEDULE="{self.base_cal(step)}"\n',
                              copy.read_text(), out)
                installs = pathlib.Path(
                    f"{self.cron_log}.installs.{step}").read_text().splitlines()
                self.assertEqual(installs, [f'JOB_SCHEDULE="{self.base_cal(step)}"'], out)
                self.assertNotIn("manual", last.read_text(), out)
                self.assertIn(f"  DIFFERS {step} — ", out)
                self.assertIn(f"its base calendar ({self.base_cal(step)}) is back in {copy}", out)
                if fix:
                    self.assertIn("JOB_TIMEOUT=9h\n", copy.read_text(), out)

    def test_doctor_reads_a_held_runner_as_held_not_unloaded(self):
        """sd:14017: the cron stage leaves a held runner uninstalled on
        purpose; doctor read it as WARN not loaded."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                copies = {s: self.olds[s][1] for s in steps}
                copies[steps[0]] = self.olds[steps[0]][1].replace(" 4 * * *", " 5 * * *")
                self.apply(runner, copies)
                out = self.run_script("doctor").stdout
                label = f"{fixture_config.LABEL_PREFIX}.cron.{runner}"
                self.assertNotIn(f"  WARN    not loaded: {label}\n", out)
                self.assertIn(f"  SKIP    {label} — held: a step keeps its own calendar", out)

    def test_an_unread_step_is_left_as_it_is(self):
        """Lead review of sd:13704: a step file that does not load read as
        manual: an opted-out runner's step got a base calendar written
        into it, and a runner beside it was not held. Unknown leaves the
        runner and every step of it as they are, with an UNKNOWN line."""
        broken = 'JOB_SCHEDULE="manual"\n(\n'
        for runner, steps in RUNNER_STEPS.items():
            for profile in ("", f"!{runner}\n"):
                with self.subTest(runner=runner, profile=profile):
                    copies = {s: self.olds[s][1] for s in steps}
                    copies[steps[-1]] = broken
                    out = self.apply(runner, copies, profile=profile)
                    self.assertEqual((self.jobs / f"{steps[-1]}.job").read_text(), broken, out)
                    self.assertNotIn(f"  DIFFERS {steps[-1]} — {runner}", out)
                    self.assertIn(f"  UNKNOWN {steps[-1]} — ", out)
                    if not profile:
                        self.assertNotIn("base calendar", out)
                        self.assertIn(f"  UNKNOWN {runner} — ", out)
                        for step in steps[:-1]:
                            self.assertEqual((self.jobs / f"{step}.job").read_text(),
                                             self.olds[step][1], out)
                        self.assertNotIn(f"uninstall {runner}", self.cron_calls(), out)

    def test_a_dry_run_before_the_runner_is_seeded_rewrites_nothing(self):
        """Lead review of sd:13704: in a dry run, the runner's file is not
        seeded yet; the post-condition read it as manual and reported
        every step's base calendar as restored."""
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                (self.profiles / "personal.cron").write_text("".join(f"{s}\n" for s in steps))
                for step in steps:
                    (self.jobs / f"{step}.job").write_text(self.olds[step][0])
                (self.jobs / f"{runner}.job").unlink(missing_ok=True)
                result = self.run_script("update", "cron")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("base calendar", result.stdout)
                self.assertIn(f"  UNKNOWN {steps[0]} — ", result.stdout)
                for step in steps:
                    self.assertEqual((self.jobs / f"{step}.job").read_text(), self.olds[step][0])

    def test_a_runner_launchd_did_not_load_leaves_its_steps_their_calendars(self):
        # sd:13920: the steps went manual, then the runner's bootstrap
        # failed, and no step ran that night. They wait for it to load.
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                self.cron_log.write_text("")
                out = self.stage(runner, FAIL_BOOTSTRAP=runner)
                self.assertIn(f"  FAILED  {runner} — launchd has not loaded it", out)
                for step in steps:
                    copy = (self.jobs / f"{step}.job").read_text()
                    self.assertEqual(copy, self.olds[step][1], step + "\n" + out)
                # Loaded on the next update, the steps migrate.
                out = self.stage(runner)
                for step in steps:
                    self.assertEqual((self.jobs / f"{step}.job").read_text(),
                                     self.olds[step][0], step + "\n" + out)

    def test_untouched_steps_migrate_together_and_install_the_runner(self):
        for runner, steps in RUNNER_STEPS.items():
            with self.subTest(runner=runner):
                self.cron_log.write_text("")
                out = self.stage(runner)
                for step in steps:
                    self.assertEqual((self.jobs / f"{step}.job").read_text(),
                                     self.olds[step][0], step + "\n" + out)
                self.assertNotIn(f"DIFFERS {runner}", out)
                self.assertNotIn("base calendar", out)
                self.assertNotIn(f"uninstall {runner}", self.cron_calls(), out)


class CronJobRefreshFromExample(Case):
    """sd:11520: a seeded copy was never refreshed, so a fix to an
    example's JOB_COMMAND reached no machine that held a copy. A copy git
    knows as an older version of the example is refreshed; an edited one
    stays, and a JOB_COMMAND it no longer shares is DIFFERS with the fix."""

    OLD_COMMAND = 'JOB_COMMAND="sh \\"$ROOT/../local-volume-probe/old.sh\\" status"\n'

    def setUp(self):
        super().setUp()
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n")
        self.example = self.examples / f"{OTHER_JOB}.job"
        self.current = self.example.read_text()
        self.old = "".join(self.OLD_COMMAND if line.startswith("JOB_COMMAND=") else line
                           for line in self.current.splitlines(keepends=True))
        self.assertNotEqual(self.old, self.current)
        # The temporary repository holds the old example, then the current
        # one, as the checkout's history does after an example changes.
        self.git("init", "-q")
        self.example.write_text(self.old)
        self.git("add", "-A")
        self.git("commit", "-qm", "old")
        self.example.write_text(self.current)
        self.git("commit", "-qam", "new")
        # The real git, isolated from the operator's config, for the stage.
        write_exec(self.stubs / "git",
                   "#!/bin/sh\nGIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 "
                   f"exec '{REAL_GIT}' \"$@\"\n")
        self.jobs.mkdir(parents=True)
        self.copy = self.jobs / f"{OTHER_JOB}.job"
        self.install_plist(OTHER_JOB)

    def git(self, *args):
        subprocess.run([REAL_GIT, "-C", str(self.root), "-c", "user.name=t",
                        "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false",
                        *args], env=fixture_config.git_env(), check=True)

    def backups(self):
        return list((self.config / "machine-setup/backups").rglob(f"{OTHER_JOB}.job.*"))

    def multiline(self, body):
        """The example with a JOB_COMMAND whose body spans lines, as
        shadow-sync-hourly's did when 91563e78 fixed one of them."""
        command = f"JOB_COMMAND='\n  sd shadow sync --strict\n  {body}\n'\n"
        return "".join(command if line.startswith("JOB_COMMAND=") else line
                       for line in self.current.splitlines(keepends=True))

    def commit_multiline(self):
        """Commits an older and a current multiline example; returns both.
        Only the second body line differs, so the JOB_COMMAND= line agrees."""
        old, new = self.multiline("retries=1"), self.multiline("retries=4")
        self.example.write_text(old)
        self.git("commit", "-qam", "multiline old")
        self.example.write_text(new)
        self.git("commit", "-qam", "multiline new")
        return old, new

    def test_a_schedule_edited_copy_of_an_older_multiline_command_is_differs(self):
        """sd:11978: only JOB_COMMAND= lines were compared, so a fix to a
        later line of the command reached no copy whose schedule was
        edited."""
        old, _ = self.commit_multiline()
        edited = old.replace('JOB_SCHEDULE="5 * * * *"', 'JOB_SCHEDULE="9 * * * *"')
        self.assertNotEqual(edited, old)
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — edited here", out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), edited)

    def test_a_schedule_edited_copy_of_the_current_multiline_command_is_quiet(self):
        _, new = self.commit_multiline()
        edited = new.replace('JOB_SCHEDULE="5 * * * *"', 'JOB_SCHEDULE="9 * * * *"')
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertNotIn(str(self.copy), out, out + result.stderr)

    def test_a_hand_adapted_multiline_line_stays_quiet(self):
        old, _ = self.commit_multiline()
        edited = old.replace("retries=1", "retries=7 # mine")
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertNotIn(str(self.copy), out, out + result.stderr)

    def test_a_local_timeout_edit_does_not_hide_an_old_command(self):
        """Review of sd:11978: a line of the copy's own (a JOB_TIMEOUT
        set here) ended the check before it reached the old command."""
        edited = self.old + "JOB_TIMEOUT=60\n"
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — edited here", out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), edited)

    def test_an_own_line_before_an_old_multiline_line_does_not_hide_it(self):
        old, _ = self.commit_multiline()
        edited = old.replace("  sd shadow sync --strict\n",
                             "  env X=1 sd shadow sync --strict\n")
        self.assertNotEqual(edited, old)
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — edited here", out, out + result.stderr)

    def test_git_that_cannot_answer_reads_a_multiline_body_differs(self):
        old, _ = self.commit_multiline()
        write_exec(self.stubs / "git", "#!/bin/sh\nexit 1\n")
        self.copy.write_text(old)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — git cannot tell", out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), old)

    def test_an_untouched_older_copy_is_refreshed_from_the_example(self):
        self.copy.write_text(self.old)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  STALE   {self.copy} — an untouched copy", out, out + result.stderr)
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(self.copy.read_text(), self.current)
        self.assertEqual(len(self.backups()), 1, out)

    def config_git(self, *args):
        return subprocess.run([REAL_GIT, "-C", str(self.config), *args], env=fixture_config.git_env(),
                              check=True, capture_output=True, text=True).stdout

    def dirty(self):
        """The changes git sees but the jobs this stage seeds, which stay
        untracked (sd:11815)."""
        return self.config_git("status", "--porcelain", "--untracked-files=no")

    def config_repository(self, text):
        """The config folder as a clone whose one job copy holds `text`,
        committed and pushed; returns the pushed commit."""
        remote = self.base / "config.git"
        self.copy.write_text(text)
        (self.config / "machine-setup/.gitignore").write_text("backups/\n")
        subprocess.run([REAL_GIT, "init", "-q", "--bare", "-b", "main", str(remote)],
                       env=fixture_config.git_env(), check=True)
        self.config_git("init", "-q", "-b", "main")
        for name, value in (("user.name", "operator"), ("user.email", "operator@example.test"),
                            ("commit.gpgsign", "false")):
            self.config_git("config", name, value)
        self.config_git("remote", "add", "origin", str(remote))
        self.config_git("add", "-A")
        self.config_git("commit", "-qm", "config")
        self.config_git("push", "-qu", "origin", "main")
        return self.config_git("rev-parse", "HEAD").strip()

    def config_commit(self, files, message="config"):
        """One commit of `files`, path to text; None removes the path."""
        for path, text in files.items():
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
            self.config_git("add", "-A", "--", str(path))
        self.config_git("commit", "-q", "--allow-empty", "-m", message)

    def root_lines(self):
        """What the repos stage says of the config root, applied or not."""
        out = ""
        for flags in ((), ("--apply",)):
            result = self.run_script("update", "repos", *flags)
            out += result.stdout + result.stderr
        return [line for line in out.splitlines() if "config root" in line]

    def test_a_replaced_copy_is_committed_alone_and_is_no_drift(self):
        """sd:16025: the replaced copy stayed uncommitted, and the same run
        named it as config of the operator's at risk."""
        pushed = self.config_repository(self.old)
        name = str(self.copy.relative_to(self.config))
        result = self.run_script("update", "cron", "--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.copy.read_text(), self.current)
        self.assertEqual(self.dirty(), "", result.stdout)
        self.assertEqual(self.config_git("log", "--format=%P", "--name-only", f"{pushed}..HEAD").split(),
                         [pushed, name])
        self.assertEqual(self.config_git("rev-parse", "origin/main").strip(), pushed, "it pushes nothing")
        lines = self.root_lines()
        self.assertEqual(len(lines), 2, lines)
        for line in lines:
            self.assertIn("1 unpushed commit(s) of replaced job copies or captured rosters alone", line)
            self.assertNotIn("DIFFERS", line)
        # The next run finds nothing to do.
        head = self.config_git("rev-parse", "HEAD")
        self.run_script("update", "cron", "--apply")
        self.assertEqual(self.config_git("rev-parse", "HEAD"), head)
        # A commit of the operator's beside it is at risk as before.
        (self.config / "mine.txt").write_text("mine\n")
        self.config_git("add", "mine.txt")
        self.config_git("commit", "-qm", "mine")
        for line in self.root_lines():
            self.assertIn("DIFFERS", line)
            self.assertIn("2 unpushed commit(s); push them", line)

    def test_only_a_commit_that_replaces_an_older_example_is_no_drift(self):
        """Review of sd:16025: the final bytes alone hid a job the operator
        placed on a host, a choice no example holds."""
        base = self.config_repository(self.old)
        host = self.jobs / "host-1" / self.copy.name
        host.parent.mkdir()
        edited = self.old + "# edited by the operator\n"
        for name, before, after, quiet in (
                ("added to a host", {}, {host: self.current}, False),
                ("added to every machine", {self.copy: None}, {self.copy: self.current}, False),
                ("removed", {}, {self.copy: None}, False),
                ("moved to a host", {}, {self.copy: None, host: self.old}, False),
                ("edited, then back", {}, [{self.copy: edited}, {self.copy: self.current}], False),
                ("an edited one given up", {self.copy: edited}, {self.copy: self.current}, False),
                ("replaced, here and on a host", {host: self.old},
                 [{self.copy: self.current}, {host: self.current}], True)):
            with self.subTest(name):
                self.config_git("reset", "-q", "--hard", base)
                self.config_commit(before)
                self.config_git("push", "-qf", "origin", "main")
                for step in after if isinstance(after, list) else [after]:
                    self.config_commit(step)
                line = self.root_lines()[0]
                self.assertEqual("of replaced job copies or captured rosters alone" in line, quiet, line)
                self.assertEqual("DIFFERS" in line, not quiet, line)
        self.config_git("reset", "-q", "--hard", base)
        self.config_git("push", "-qf", "origin", "main")
        self.copy.write_text(self.current)
        self.copy.chmod(0o755)
        self.config_git("commit", "-qam", "mode")
        self.assertIn("DIFFERS", self.root_lines()[0])

    def test_only_the_capture_jobs_own_commit_is_no_drift(self):
        """sd:16050: profile-autocapture commits a roster and pushes nothing,
        and that commit alone read as drift until someone pushed it."""
        base = self.config_repository(self.old)
        roster = self.profiles / "personal.cron"
        added = {roster: f"{OTHER_JOB}\nadded-by-hand\n"}
        new = {self.profiles / "personal.cask": "added-by-hand\n"}
        mine = {self.config / "mine.txt": "mine\n"}
        for name, commits, quiet in (
                ("one capture", [(added, CAPTURED)], True),
                ("a capture of a new roster", [(new, CAPTURED)], True),
                ("a capture and a replaced copy", [(added, CAPTURED), ({self.copy: self.current}, "config")], True),
                ("a capture, then one by hand", [(added, CAPTURED), (mine, "config")], False),
                ("one by hand, then a capture", [(mine, "config"), (added, CAPTURED)], False),
                ("a roster by hand", [(added, "config")], False),
                ("a longer subject", [(added, f"{CAPTURED} and more")], False),
                ("the subject in the body", [(added, f"config\n\n{CAPTURED}")], False),
                ("another file too", [({**added, **mine}, CAPTURED)], False),
                ("a common file", [({self.profiles / "common.brew": "added\n"}, CAPTURED)], False),
                ("a file in a folder", [({self.profiles / "personal.d/x": "added\n"}, CAPTURED)], False),
                ("a roster removed", [({roster: None}, CAPTURED)], False)):
            with self.subTest(name):
                self.config_git("reset", "-q", "--hard", base)
                for files, message in commits:
                    self.config_commit(files, message)
                lines = self.root_lines()
                self.assertEqual(len(lines), 2, lines)
                for line in lines:
                    self.assertIn(f"{len(commits)} unpushed commit(s)", line)
                    self.assertEqual("captured rosters alone" in line, quiet, line)
                    self.assertEqual("DIFFERS" in line, not quiet, line)

        self.config_git("reset", "-q", "--hard", base)
        roster.chmod(0o755)
        self.config_git("commit", "-qam", CAPTURED)
        self.assertIn("DIFFERS", self.root_lines()[0])

    def test_status_counts_no_drift_for_a_captured_roster(self):
        self.config_repository(self.old)

        def drift():
            out = self.run_script("status").stdout
            return int(re.search(r"(?m)^drift +: (\d+) item", out)[1])

        before = drift()
        self.config_commit({self.profiles / "personal.cask": "added-by-hand\n"}, CAPTURED)
        self.assertEqual(drift(), before)
        self.config_commit({self.config / "mine.txt": "mine\n"})
        self.assertEqual(drift(), before + 1)

    def test_a_replaced_copy_behind_the_remote_is_differs(self):
        """A root both ahead and behind takes no pull, so it is no quiet line."""
        pushed = self.config_repository(self.old)
        self.run_script("update", "cron", "--apply")
        other = self.config_git("commit-tree", "-p", pushed, "-m", "elsewhere", f"{pushed}^{{tree}}").strip()
        self.config_git("push", "-q", "origin", f"{other}:main")
        self.config_git("update-ref", "refs/remotes/origin/main", pushed)
        lines = self.root_lines()
        self.assertIn("DIFFERS", lines[-1], lines)

    def test_a_staged_change_of_the_operators_stays_out_of_the_commit(self):
        pushed = self.config_repository(self.old)
        (self.config / "mine.txt").write_text("mine\n")
        self.config_git("add", "mine.txt")
        self.run_script("update", "cron", "--apply")
        self.assertEqual(self.config_git("diff", "--name-only", pushed, "HEAD").split(),
                         [str(self.copy.relative_to(self.config))])
        self.assertEqual(self.dirty(), "A  mine.txt\n")

    def test_only_an_older_example_under_the_copy_is_committed_over(self):
        """An edited copy is neither replaced nor committed; one the operator
        put back to an old example, uncommitted, is replaced and stays theirs
        to commit; and one a stopped run left replaced is committed."""
        edited = self.old.replace('JOB_SCHEDULE="5 * * * *"', 'JOB_SCHEDULE="9 * * * *"')
        name = str(self.copy.relative_to(self.config))
        for held, disk, after, commits, status in (
                (edited, edited, edited, 0, ""),
                (self.old, edited, edited, 0, f" M {name}\n"),
                (edited, self.old, self.current, 0, f" M {name}\n"),
                (self.old, self.current, self.current, 1, "")):
            with self.subTest(held=held == self.old, disk=disk == self.old):
                shutil.rmtree(self.config / ".git", ignore_errors=True)
                shutil.rmtree(self.base / "config.git", ignore_errors=True)
                pushed = self.config_repository(held)
                self.copy.write_text(disk)
                out = self.run_script("update", "cron", "--apply").stdout
                self.assertEqual(self.copy.read_text(), after, out)
                self.assertEqual(self.dirty(), status, out)
                self.assertEqual(self.config_git("rev-list", "--count", f"{pushed}..HEAD").strip(), str(commits), out)

    def test_a_commit_git_refuses_is_a_failure_and_is_retried(self):
        self.config_repository(self.old)
        hook = self.config / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        write_exec(hook, "#!/bin/sh\nexit 1\n")
        result = self.run_script("update", "cron", "--apply")
        self.assertIn("  FAILED  git -C", result.stdout)
        self.assertNotEqual(self.dirty(), "")
        hook.unlink()
        self.run_script("update", "cron", "--apply")
        self.assertEqual(self.dirty(), "")

    def test_a_dry_run_reports_the_older_copy_and_writes_nothing(self):
        self.copy.write_text(self.old)
        result = self.run_script("update", "cron")
        out = result.stdout
        self.assertIn(f"  STALE   {self.copy} — an untouched copy", out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), self.old)
        self.assertEqual(self.backups(), [])

    def test_a_copy_equal_to_the_example_reads_ok(self):
        self.copy.write_text(self.current)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertNotIn(str(self.copy), out, out + result.stderr)
        self.assertEqual(self.backups(), [])

    def test_an_edited_copy_with_the_old_command_stays_and_is_differs(self):
        edited = self.old.replace('JOB_SCHEDULE="5 * * * *"', 'JOB_SCHEDULE="9 * * * *"')
        self.assertNotEqual(edited, self.old)
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — edited here", out, out + result.stderr)
        self.assertIn(f"install -m 644 {self.example} {self.copy}", out)
        self.assertEqual(self.copy.read_text(), edited)

    def test_an_edited_schedule_with_the_current_command_stays_quiet(self):
        edited = self.current.replace('JOB_SCHEDULE="5 * * * *"', 'JOB_SCHEDULE="9 * * * *"')
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertNotIn(str(self.copy), out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), edited)

    def test_a_hand_adapted_command_stays_quiet(self):
        """Most copies write a path out or add an env prefix by hand: a
        command line no version of the example held is a local edit, and
        reading each as drift would turn every nightly update red."""
        own = 'JOB_COMMAND="env X=1 sh /opt/example/volume-probe.sh status"\n'
        edited = "".join(own if line.startswith("JOB_COMMAND=") else line
                         for line in self.old.splitlines(keepends=True))
        self.copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertNotIn(str(self.copy), out, out + result.stderr)
        self.assertEqual(self.copy.read_text(), edited)

    def test_git_that_cannot_answer_writes_nothing_and_is_differs(self):
        """A failed git read is no answer: neither "older copy" nor "edit"."""
        write_exec(self.stubs / "git", "#!/bin/sh\nexit 1\n")
        self.copy.write_text(self.old)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {self.copy} — git cannot tell", out, out + result.stderr)
        self.assertIn(f"install -m 644 {self.example} {self.copy}", out)
        self.assertEqual(self.copy.read_text(), self.old)

    def test_a_copy_in_an_extra_dir_is_never_written(self):
        """CRON_JOBS_EXTRA_DIRS folders belong to other checkouts."""
        extra = self.base / "extra"
        extra.mkdir()
        (extra / f"{OTHER_JOB}.job").write_text(self.old)
        result = self.run_script("update", "cron", "--apply",
                                 CRON_JOBS_EXTRA_DIRS=str(extra))
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn("STALE", out)
        self.assertEqual((extra / f"{OTHER_JOB}.job").read_text(), self.old)

    RENAMED, RENAMED_FROM = "shadow-sync-hourly", "shadow-sync-nightly"
    OLD_SCHEDULE = 'JOB_SCHEDULE="20 2,8-19 * * *"'

    def renamed_example(self):
        """sd:13815 renamed an example, so its older versions are in
        git under the old name. Commits one there, then the rename with
        the current text; returns the old text and the config copy's
        path, which the rename steps gave the new name by hand."""
        (self.profiles / "personal.cron").write_text(f"{self.RENAMED}\n")
        new = f"local-cron-jobs/examples/{self.RENAMED}.job"
        was = f"local-cron-jobs/examples/{self.RENAMED_FROM}.job"
        self.renamed_current = (self.root / new).read_text()
        old = "".join('JOB_COMMAND="sd shadow sync --strict"\n' if line.startswith("JOB_COMMAND=")
                      else line for line in self.renamed_current.splitlines(keepends=True))
        old = old.replace('JOB_SCHEDULE="20 * * * *"', self.OLD_SCHEDULE)
        self.assertIn(self.OLD_SCHEDULE, old)
        self.git("mv", new, was)
        (self.root / was).write_text(old)
        self.git("commit", "-qam", "the example under its old name")
        self.git("mv", was, new)
        (self.root / new).write_text(self.renamed_current)
        self.git("commit", "-qam", "the rename")
        self.install_plist(self.RENAMED)
        return old, self.jobs / f"{self.RENAMED}.job"

    def test_an_untouched_copy_of_a_renamed_example_is_refreshed(self):
        """Lane review of sd:13815: git was asked for the example's
        history under its new name alone, so an untouched copy of the
        old shadow-sync-nightly.job, renamed as the steps say, read as a
        local edit and kept its old schedule and command."""
        old, copy = self.renamed_example()
        copy.write_text(old)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  STALE   {copy} — an untouched copy", out, out + result.stderr)
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertEqual(copy.read_text(), self.renamed_current)

    def test_an_edited_copy_of_a_renamed_example_is_differs(self):
        """The same lookup's second half: the lines the example dropped
        were read under the new name alone, so an edited copy that still
        held the old command read ok."""
        old, copy = self.renamed_example()
        edited = old.replace(self.OLD_SCHEDULE, 'JOB_SCHEDULE="50 * * * *"')
        copy.write_text(edited)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn(f"  DIFFERS {copy} — edited here", out, out + result.stderr)
        self.assertEqual(copy.read_text(), edited)


# As CRON_JOBS_STUB, but one job's uninstall is refused, as cron-jobs.sh
# refuses it while a run holds the job's lock.
CRON_JOBS_REFUSES = CRON_JOBS_STUB.replace(
    "exit 0\n", '[ "$*" != "uninstall $REFUSED" ] || exit 1\nexit 0\n')


class CronJobOldName(Case):
    """Review of sd:13815: a promoted standby held the role's sync under
    its old name, shadow-sync-nightly. An ordinary update then seeded
    and installed shadow-sync-hourly and kept the old one as a DIFFERS
    line, so both ran at :20. Only promote's step 8 stopped the old
    name. The cron stage stops it first, whoever asks for the update."""

    OLD, NEW = "shadow-sync-nightly", "shadow-sync-hourly"

    def setUp(self):
        super().setUp()
        self.hub_agents = (self.profiles / "personal.agent").read_text()
        # A promoted standby: no sd agent in its profile, the database
        # here and a fence that reads holder, so the role adds NEW. The
        # shared folder and launchd hold OLD, from before the rename.
        (self.profiles / "personal.agent").write_text("# a standby: no sd agent\n")
        self.pack = self.base / "pack"
        write_exec(self.pack / "bin/sd", "#!/bin/sh\necho 'fence: holder: standby'\n")
        db = self.home / ".local/share/sd/sd.db"
        db.parent.mkdir(parents=True)
        db.touch()
        self.jobs.mkdir(parents=True)
        (self.jobs / f"{self.OLD}.job").write_text((self.examples / f"{self.NEW}.job").read_text())
        self.install_plist(self.OLD)

    def update(self, *args, **extra):
        return self.run_script("update", "cron", *args, SD_PACK_ROOT=str(self.pack), **extra)

    def calls(self):
        """The installs and uninstalls of either name, in order."""
        return [c for c in self.cron_calls()
                if c in {f"{verb} {job}" for verb in ("install", "uninstall")
                         for job in (self.OLD, self.NEW)}]

    def test_the_old_name_stops_before_the_new_one_is_installed(self):
        dry = self.update()
        self.assertIn(f"  EXTRA   {self.OLD} — the old name of {self.NEW}", dry.stdout,
                      dry.stdout + dry.stderr)
        self.assertEqual(self.calls(), [], "a dry run stops and installs nothing")
        result = self.update("--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn(f"  EXTRA   {self.OLD} — the old name of {self.NEW}", out, out + result.stderr)
        self.assertEqual(self.calls(), [f"uninstall {self.OLD}", f"install {self.NEW}"], out)
        # The stub leaves the plist, so the sweep meets it again: its
        # line would tell the reader to add the old name to the profile.
        self.assertNotIn(f"DIFFERS {self.OLD}", out)

    def test_an_old_name_that_does_not_stop_leaves_the_new_one_out(self):
        """A run holds the old job's lock, so its uninstall is refused:
        installed then, the new name would run beside it."""
        write_exec(self.root / "local-cron-jobs/cron-jobs.sh", CRON_JOBS_REFUSES)
        result = self.update("--apply", REFUSED=self.OLD)
        out = result.stdout
        self.assertIn(f"  FAILED  {self.OLD} — cron-jobs.sh uninstall {self.OLD} did not finish; "
                      f"{self.NEW} is not installed this run", out, out + result.stderr)
        self.assertEqual(self.calls(), [f"uninstall {self.OLD}"], out)
        self.assertFalse((self.jobs / f"{self.NEW}.job").exists(), "no job file is seeded for it")
        self.assertNotIn(f"DIFFERS {self.OLD}", out)

    def test_a_job_file_list_that_cannot_be_read_keeps_the_old_name(self):
        """sd:14604: with the listing failed no job file is seeded, so
        the old name, uninstalled first, left no sync running at all."""
        self.break_job_listing()
        result = self.update("--apply")
        out = result.stdout
        self.assertIn("  MISSING job file list", out, out + result.stderr)
        self.assertIn(f"  EXTRA   {self.OLD} — the old name of {self.NEW}; left installed",
                      out)
        self.assertEqual(self.calls(), [], out)

    def test_a_line_for_the_old_name_beside_the_new_one_installs_the_new_alone(self):
        """A profile line, or a host copy, still asks for the old name:
        installed again each run, it ran beside the role's new one."""
        (self.profiles / "personal.cron").write_text(f"{self.OLD}\n")
        result = self.update("--apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [f"uninstall {self.OLD}", f"install {self.NEW}"],
                         result.stdout)
        wanted = (self.home / ".local/state/cron-jobs/wanted").read_text().splitlines()
        self.assertIn(self.NEW, wanted)
        self.assertNotIn(self.OLD, wanted)

    def test_a_hub_whose_profile_names_the_old_name_alone_keeps_it(self):
        """Until its profile line changes, a plain hub wants no new name:
        the old one is its only sync and stays."""
        (self.profiles / "personal.agent").write_text(self.hub_agents)
        (self.profiles / "personal.cron").write_text(f"{self.OLD}\n")
        result = self.update("--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn(f"EXTRA   {self.OLD}", out)
        self.assertEqual([c for c in self.calls() if c != f"install {self.OLD}"], [], out)


class RepoCommonCron(Case):
    """The repository's examples/profiles/common.cron is a roster, not only
    a sample: the cron stage reads it beside this machine's own."""

    def test_a_repo_job_no_profile_names_is_installed(self):
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertIn(f"  MISSING {self.jobs}/{FLEET_JOB}.job", out, out + result.stderr)
        self.assertIn(f"  MISSING {FLEET_JOB} — no plist installed", out)
        self.assertIn(f"install {FLEET_JOB}", self.cron_calls())

    def test_a_bang_line_in_this_machines_profile_drops_a_repo_job(self):
        (self.profiles / "personal.cron").write_text(f"!{FLEET_JOB}\n")
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn(FLEET_JOB, out)
        # Other jobs the roster names still install (sd:9855).
        self.assertNotIn(f"install {FLEET_JOB}", self.cron_calls())

    def test_a_repo_job_already_installed_is_not_swept(self):
        self.jobs.mkdir(parents=True)
        (self.jobs / f"{FLEET_JOB}.job").write_text('JOB_SCHEDULE="25 * * * *"\n')
        self.install_plist(FLEET_JOB)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        self.assertNotIn("EXTRA", out)
        self.assertNotIn(f"uninstall {FLEET_JOB}", self.cron_calls())

    def test_a_roster_that_cannot_be_read_sweeps_nothing(self):
        """A failed read is no answer. Read as "the repository names no
        fleet job", it drops that job from the wanted list and the sweep
        uninstalls its plist as an orphan (sd:8616)."""
        self.jobs.mkdir(parents=True)
        (self.jobs / f"{FLEET_JOB}.job").write_text('JOB_SCHEDULE="25 * * * *"\n')
        self.install_plist(FLEET_JOB)
        roster = self.root / "local-machine-setup/examples/profiles/common.cron"
        roster.chmod(0o000)
        self.addCleanup(roster.chmod, 0o644)
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout
        self.assertIn("  MISSING repo fleet job list", out, out + result.stderr)
        self.assertNotIn("EXTRA", out)
        self.assertNotIn(f"uninstall {FLEET_JOB}", self.cron_calls())

    def test_doctor_checks_a_repo_job_is_loaded(self):
        out = self.run_script("doctor").stdout
        self.assertIn(f"  WARN    not loaded: {fixture_config.LABEL_PREFIX}.cron.{FLEET_JOB}", out)

    def test_capture_leaves_a_repo_job_out_of_this_machines_profile(self):
        """A profile that named it would hold a line every machine's own
        file already holds, and capture rewrites that file wholesale."""
        self.jobs.mkdir(parents=True)
        (self.jobs / f"{FLEET_JOB}.job").write_text('JOB_SCHEDULE="25 * * * *"\n')
        (self.jobs / "own-job.job").write_text('JOB_SCHEDULE="0 4 * * *"\n')
        (self.profiles / "personal.agent").write_text("# no agents in a capture case\n")
        for job in (FLEET_JOB, "own-job"):
            self.install_plist(job)
        result = self.run_script("capture", "--apply")
        out = result.stdout
        self.assertEqual(result.returncode, 0, out + result.stderr)
        cron = (self.profiles / "personal.cron").read_text()
        self.assertIn("own-job", cron)
        self.assertNotIn(FLEET_JOB, cron)


class MachineHealthJob(unittest.TestCase):
    """sd:9855: every machine stores its disk and services for Health
    hourly, so the repo roster names the job and the example runs it."""

    def test_every_machine_records_its_health_each_hour(self):
        roster = (FOLDER / "examples/profiles/common.cron").read_text().split("\n")
        self.assertIn("machine-health-hourly", roster)
        path = ROOT / "local-cron-jobs/examples/machine-health-hourly.job"
        self.assertRegex(path.read_text(), r'(?m)^JOB_SCHEDULE="[0-5]?[0-9] \* \* \* \*"$')
        # --record names the job's interval; a reading older is stale. The
        # command runs against a recording `sd`, as `bash -c` runs it, so a
        # reworded command still passes and a changed argument does not.
        with tempfile.TemporaryDirectory() as tmp:
            sd = pathlib.Path(tmp, "a pack/bin/sd")
            sd.parent.mkdir(parents=True)
            sd.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$SD_ARGS"\n')
            sd.chmod(0o755)
            args = pathlib.Path(tmp, "args")
            command = subprocess.run(["sh", "-c", '. "$1"; printf %s "$JOB_COMMAND"', "sh", str(path)],
                                     capture_output=True, text=True, check=True).stdout
            env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "SD_ARGS": str(args),
                   "SD_PACK_ROOT": str(sd.parents[1])}
            result = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(args.read_text().splitlines(), ["services", "list", "--record", "3600"])


if __name__ == "__main__":
    unittest.main()


class SeededJobIsNotPublished(Case):
    """sd:11815, review rounds 2 and 3: a seed pushed from one machine
    met an untracked copy on the next and stopped its pulls. The cron
    stage writes the job file and nothing in the config root's git."""

    def setUp(self):
        super().setUp()
        (self.profiles / "personal.cron").write_text(f"{OTHER_JOB}\n")
        self.remote = self.base / "config.git"
        self.cfg_git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=None)
        self.cfg_git("init", "-q", "-b", "main")
        self.cfg_git("add", "-A")
        self.cfg_git("commit", "-qm", "config")
        self.cfg_git("remote", "add", "origin", str(self.remote))
        self.cfg_git("push", "-q", "-u", "origin", "main")
        write_exec(self.stubs / "git",
                   "#!/bin/sh\nGIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 "
                   f"exec '{REAL_GIT}' \"$@\"\n")
        self.seeded = self.jobs / f"{OTHER_JOB}.job"
        self.rel = f"cron-jobs/jobs/{OTHER_JOB}.job"

    def cfg_git(self, *args, cwd=True):
        prefix = [REAL_GIT, "-C", str(self.config)] if cwd else [REAL_GIT]
        identity = {"GIT_AUTHOR_NAME": "operator", "GIT_AUTHOR_EMAIL": "operator@example.test",
                    "GIT_COMMITTER_NAME": "operator", "GIT_COMMITTER_EMAIL": "operator@example.test"}
        return subprocess.run([*prefix, "-c", "commit.gpgsign=false", *args],
                              env={**fixture_config.git_env(), **identity},
                              check=True, capture_output=True, text=True).stdout

    def remote_head(self):
        return subprocess.run([REAL_GIT, "--git-dir", str(self.remote), "rev-parse", "main"],
                              capture_output=True, text=True, check=True).stdout

    def test_the_seed_stays_untracked_and_nothing_is_pushed(self):
        (self.config / "staged.txt").write_text("staged\n")
        self.cfg_git("add", "staged.txt")
        head, remote = self.cfg_git("rev-parse", "HEAD"), self.remote_head()
        result = self.run_script("update", "cron", "--apply")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertTrue(self.seeded.is_file())
        self.assertNotIn("SEEDED", out)
        self.assertEqual(self.cfg_git("rev-parse", "HEAD"), head)
        self.assertEqual(self.remote_head(), remote)
        status = self.cfg_git("status", "--porcelain", "-uall")
        self.assertIn(f"?? {self.rel}\n", status)
        self.assertIn("A  staged.txt\n", status)
