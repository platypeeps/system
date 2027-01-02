"""The repos stage registers this checkout as the `sys` sd plugin (sd:7352).

local-cswap's sync reads `sys.cswap_account` through `sd config get`, which
refuses a prefix no plugin registered. Registration lives in each machine's
own config, so a fresh hub or satellite failed every sync until someone ran
`sd plugin add` there by hand. The repos stage runs on every machine and adds
the main checkout when `sd plugin list` lacks it.

The pack's `bin/sd` is a stub that answers `plugin list` from a rows file and
appends to it on `plugin add`; `bin/sd db` fails, so the stage's other steps
skip.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests import fixture_config
from tests import test_claude_settings as base

MANIFEST = base.FOLDER.parent / "sd-plugin.json"

# `plugin list` prints $SD_ROWS, or exits $SD_LIST_RC when it is set;
# `plugin add <path>` appends `<prefix>  <path>`, the prefix read from the
# path's manifest. Every call is logged.
SD = r"""#!/bin/sh
[ "$1" != db ] || exit 1
printf '%s\n' "$*" >> "$SD_LOG"
case "$1 $2" in
  "plugin list")
    [ -z "${SD_LIST_RC:-}" ] || exit "$SD_LIST_RC"
    cat "$SD_ROWS"
    ;;
  "plugin add")
    p=$(sed -n 's/^ *"prefix": *"\([a-z0-9-]*\)".*/\1/p' "$3/sd-plugin.json")
    printf '%s  %s  config: x\n' "$p" "$3" >> "$SD_ROWS"
    echo "registered $p from $3"
    ;;
  *) exit 9 ;;
esac
"""


class PluginStage(base.SyntheticHome):
    def setUp(self):
        super().setUp()
        (self.repo / "sd-plugin.json").write_text(MANIFEST.read_text())
        self.pack = self.home / "pack"
        base.write_exec(self.pack / "bin/sd", SD)
        self.rows = self.home / "sd-rows"
        self.rows.write_text("hoa  /srv/example.test/hoa  config: google_account\n")
        self.log = self.home / "sd.log"
        self.list_rc = ""

    def env(self):
        return {"HOME": str(self.home), "PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
                "LANG": "en_US.UTF-8", "MACHINE_SETUP_STATE": str(self.state),
                **fixture_config.env(self.config_root),
                "SYSTEM_TOOLS_LABEL_PREFIX": fixture_config.LABEL_PREFIX,
                "SD_PACK_ROOT": str(self.pack) + getattr(self, "pack_suffix", ""), "SD_LOG": str(self.log),
                "SD_ROWS": str(self.rows), "SD_LIST_RC": self.list_rc}

    def run_verb(self, *args, script=None):
        script = script or self.folder / "machine-setup.sh"
        result = subprocess.run([str(script), *args], env=self.env(), capture_output=True,
                                text=True, cwd=self.cwd, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def run_repos(self, *flags, script=None):
        return self.run_verb("update", "repos", *flags, script=script)

    def adds(self):
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return [c for c in calls if c.startswith("plugin add")]


class SysPlugin(PluginStage):
    def test_a_dry_run_names_the_missing_plugin_and_adds_nothing(self):
        out = self.run_repos()

        self.assertIn(f"MISSING sys sd plugin: {self.repo} is not registered", out)
        self.assertIn(f"[dry-run] {self.pack}/bin/sd plugin add {self.repo}", out)
        self.assertEqual(self.adds(), [])

    def test_apply_registers_the_checkout_once_and_a_second_run_is_ok(self):
        out = self.run_repos("--apply")

        self.assertIn("MISSING sys sd plugin", out)
        self.assertEqual(self.adds(), [f"plugin add {self.repo}"])

        again = self.run_repos("--apply")

        self.assertIn(f"ok      sys sd plugin from {self.repo}", again)
        self.assertNotIn("MISSING", again)
        self.assertEqual(len(self.adds()), 1)

    def test_a_registration_through_a_symlink_is_ok(self):
        # sd stores the resolved path; ROOT may be the unresolved one.
        real = pathlib.Path(os.path.realpath(self.repo))
        self.rows.write_text(f"sys  {real}  config: cswap_account\n")

        out = self.run_repos("--apply")

        self.assertIn("ok      sys sd plugin", out)
        self.assertEqual(self.adds(), [])

    def test_sys_from_another_checkout_is_differs_and_left_alone(self):
        self.rows.write_text("sys  /srv/example.test/old-system  config: cswap_account\n")

        out = self.run_repos("--apply")

        self.assertIn(f"DIFFERS sys sd plugin is registered from /srv/example.test/old-system, not {self.repo}",
                      out)
        self.assertNotIn("MISSING sys sd plugin", out)
        self.assertEqual(self.adds(), [])

    def test_this_checkout_read_as_another_prefix_is_differs(self):
        self.rows.write_text(f"?  {self.repo}  UNREADABLE: no sd-plugin.json\n")

        out = self.run_repos("--apply")

        self.assertIn(f"DIFFERS sys sd plugin: sd plugin list reads {self.repo} as '?'", out)
        self.assertEqual(self.adds(), [])

    def test_a_failed_list_is_unknown_not_missing(self):
        self.list_rc = "4"

        out = self.run_repos("--apply")

        self.assertIn("SKIP    sys sd plugin: sd plugin list failed (exit 4)", out)
        self.assertNotIn("MISSING sys sd plugin", out)
        self.assertEqual(self.adds(), [])

    def test_a_failed_add_is_reported_as_a_failure(self):
        base.write_exec(self.pack / "bin/sd", SD.replace('"plugin add")', '"plugin add")\n    exit 5'))

        result = subprocess.run([str(self.folder / "machine-setup.sh"), "update", "repos", "--apply"],
                                env=self.env(), capture_output=True, text=True, cwd=self.cwd,
                                stdin=subprocess.DEVNULL, timeout=120)

        self.assertIn(f"FAILED  {self.pack}/bin/sd plugin add {self.repo} (exit 5)", result.stdout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_a_checkout_without_the_manifest_skips(self):
        (self.repo / "sd-plugin.json").unlink()

        out = self.run_repos("--apply")

        self.assertIn(f"SKIP    sys sd plugin: {self.repo} has no sd-plugin.json", out)
        self.assertEqual(self.log.exists(), False)

    def test_a_linked_worktree_registers_the_main_checkout(self):
        # A worktree's path dies with the worktree (sd:3390).
        git = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", **fixture_config.GIT_ISOLATION,
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}
        tree = self.repo.parent / "tree"
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixture"],
                    ["worktree", "add", "-q", str(tree)]):
            subprocess.run(["git", "-C", str(self.repo), *cmd], check=True, env=git,
                           capture_output=True, stdin=subprocess.DEVNULL)

        self.run_repos("--apply", script=tree / "local-machine-setup/machine-setup.sh")

        self.assertEqual(self.adds(), [f"plugin add {os.path.realpath(self.repo)}"])

    def test_status_counts_the_missing_plugin_and_not_once_it_is_added(self):
        # status runs every stage; these answer "cannot read" the same way
        # before and after, so only the repos stage moves the count.
        for name in ("sudo", "launchctl", "defaults", "mas"):
            base.write_exec(self.stubs / name, "#!/bin/sh\nexit 1\n")
        before = self.run_verb("status")
        self.run_repos("--apply")
        after = self.run_verb("status")

        drift_before = int(before.split("drift   : ")[1].split()[0])
        drift_after = int(after.split("drift   : ")[1].split()[0])
        self.assertIn("MISSING sys sd plugin", before)
        self.assertIn("ok      sys sd plugin", after)
        self.assertEqual(drift_before - drift_after, 1, before + after)


class ResearchPlugin(PluginStage):
    """The pack's sibling sd-plugins/research registers too (sd:15434).

    sd-research-kit is that plugin's manifest bin: a machine that never
    added the plugin never links it, and research renders go stale.
    """

    def setUp(self):
        super().setUp()
        self.research = self.home / "sd-plugins/research"
        self.research.mkdir(parents=True)
        (self.research / "sd-plugin.json").write_text('{\n  "prefix": "research",\n  "bin": []\n}\n')
        real = os.path.realpath(self.repo)
        self.rows.write_text(f"sys  {real}  config: cswap_account\n")

    def test_the_missing_research_plugin_is_added_once(self):
        out = self.run_repos("--apply")

        self.assertIn(f"MISSING research sd plugin: {self.research} is not registered", out)
        self.assertIn("ok      sys sd plugin", out)
        self.assertEqual(self.adds(), [f"plugin add {self.research}"])

        again = self.run_repos("--apply")

        self.assertIn(f"ok      research sd plugin from {self.research}", again)
        self.assertEqual(len(self.adds()), 1)

    def test_no_sibling_checkout_skips_and_adds_nothing(self):
        (self.research / "sd-plugin.json").unlink()
        self.research.rmdir()

        out = self.run_repos("--apply")

        self.assertIn(f"SKIP    research sd plugin: {self.research} has no sd-plugin.json", out)
        self.assertNotIn("MISSING", out)
        self.assertEqual(self.adds(), [])

    def test_research_from_another_root_is_differs_and_left_alone(self):
        with self.rows.open("a") as rows:
            rows.write("research  /srv/example.test/old-plugins/research  config: x\n")

        out = self.run_repos("--apply")

        self.assertIn("DIFFERS research sd plugin is registered from "
                      f"/srv/example.test/old-plugins/research, not {self.research}", out)
        self.assertEqual(self.adds(), [])

    def test_a_pack_root_with_a_trailing_slash_finds_the_sibling(self):
        self.pack_suffix = "/"

        self.run_repos("--apply")

        self.assertEqual(self.adds(), [f"plugin add {self.research}"])


class SkillsPlugin(PluginStage):
    """The pack's sibling sd-plugins/skills registers too (sd:16850).

    The pack finds `sd skill` and `sd skill-adopt` only through it: a
    machine that never added the plugin refuses both.
    """

    def setUp(self):
        super().setUp()
        self.skills = self.home / "sd-plugins/skills"
        self.skills.mkdir(parents=True)
        (self.skills / "sd-plugin.json").write_text('{\n  "prefix": "skills"\n}\n')
        self.rows.write_text(f"sys  {os.path.realpath(self.repo)}  config: cswap_account\n")

    def test_the_missing_skills_plugin_is_added_once(self):
        out = self.run_repos("--apply")

        self.assertIn(f"MISSING skills sd plugin: {self.skills} is not registered", out)
        self.assertEqual(self.adds(), [f"plugin add {self.skills}"])

        again = self.run_repos("--apply")

        self.assertIn(f"ok      skills sd plugin from {self.skills}", again)
        self.assertEqual(len(self.adds()), 1)

    def test_no_sibling_checkout_skips_and_adds_nothing(self):
        (self.skills / "sd-plugin.json").unlink()
        self.skills.rmdir()

        out = self.run_repos("--apply")

        self.assertIn(f"SKIP    skills sd plugin: {self.skills} has no sd-plugin.json", out)
        self.assertNotIn("MISSING", out)
        self.assertEqual(self.adds(), [])


PACK = pathlib.Path(os.environ.get("SD_ACCEPTANCE_PACK") or pathlib.Path(__file__).resolve().parents[2] / ".ci/pack")


# A routine prompt as the vault holds them: its own `## ` headings, one
# indented, a fenced one, non-ASCII text and no final newline.
PROMPT = "Do the weekly sweep — żółć.\n\n## Steps\n\n1. Read.\n\n   ## Indented\n\n```\n## fenced\n```\n\n## Report\nOne line"

# Runs under the pack's lib: argv is the pack, the plugin list, a database
# path and the prompt. Prints the body after the add and after the edit.
ROUND_TRIP = r"""import json, sys
sys.path.insert(0, sys.argv[1] + "/lib")
import sd_db
from sd_db import records
from sd_db.migrate import initialise
rules = records.rules_for("routine", home=sys.argv[3], entries=json.loads(sys.argv[2]))
# The CLI's default path, so `sd store` verbs read the same row.
database = sys.argv[3] + "/.local/share/sd/sd.db"
initialise(database, home=sys.argv[3])
connection = sd_db.connect(database, home=sys.argv[3])
row = records.add_row(connection, rules, title="example-routine", who="test",
                      fields={"model": "example-model"}, body=sys.argv[4])
added = records.get_row(connection, kind="routine", title="example-routine")
records.edit_row(connection, row["id"], rules, revision=added["revision"], who="test",
                 body=sys.argv[4] + "\n\n## Added\n")
edited = records.get_row(connection, kind="routine", title="example-routine")
print(json.dumps([added["body"], edited["body"], added["stage"], added["status"]]))
"""


class RoutineKind(unittest.TestCase):
    """pack sd:11253 keeps routines as `sys.routine` rows (sd:11477).

    Registers this checkout's manifest with the pack at SD_PACK_ROOT (the
    gate's pin) in a scratch config, so every validator the pack runs at
    `plugin add` reads the real file.

    The prompt is the row's whole body. The pack's `sd store add` and
    `set` write a body only through `## ` sections and refuse section text
    with a `## ` line, so no manifest lets them carry a prompt. A routine
    is made and edited through `sd_db.records`, which stores a body as
    given; the kind declares no sections so no verb splits one.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.env = {"HOME": self.home, "XDG_CONFIG_HOME": self.home, "PATH": "/usr/bin:/bin",
                    "LANG": "en_US.UTF-8", "OBSIDIAN_VAULT": self.home}
        self.added = self.sd("plugin", "add", str(MANIFEST.parent))
        self.listing = self.sd("plugin", "list", "--json").stdout

    def sd(self, *args, code=0):
        result = subprocess.run([sys.executable, "-I", str(PACK / "bin/sd"), *args], env=self.env,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_the_pack_registers_the_routine_kind(self):
        sys_row = next(row for row in json.loads(self.listing) if row["prefix"] == "sys")
        self.assertEqual(sys_row.get("kinds"), ["routine"], self.listing)
        self.assertTrue(sys_row["description"], "sd plugin list prints No description")
        self.assertNotIn("sections", sys_row["rules"]["routine"], self.listing)
        self.assertEqual(sys_row["store"], {"driver": "db"}, self.listing)
        self.assertEqual(sys_row["workflow"]["routine"]["status"],
                         {"active": "done", "paused": "done"})

    def test_the_manifest_names_the_interface_the_pack_is_at(self):
        # The pack warns on an older interface it still serves, then drops
        # it; a drop refuses `sys.cswap_account` on every machine.
        self.assertNotIn("interface", self.added.stderr)

    def test_the_pack_reads_the_name_and_the_ntfy_channel(self):
        # pack sd:15772: Settings lists the plugin by `name`, and the pack
        # hands each operator message to `channels`. A pin that knows
        # neither key answers with `manifestError`.
        sys_row = next(row for row in json.loads(self.listing) if row["prefix"] == "sys")
        self.assertNotIn("manifestError", sys_row, self.listing)
        self.assertEqual(sys_row.get("name"), "Machines", self.listing)
        self.assertEqual(sys_row.get("channels"),
                         [{"id": "ntfy", "label": "A push to the phone through ntfy",
                           "send": ["notify", "-t", "{title}", "-c", "ntfy", "--", "{body}"]}], self.listing)

    def test_a_prompt_with_its_own_headings_is_stored_and_edited_unchanged(self):
        result = subprocess.run([sys.executable, "-I", "-c", ROUND_TRIP, str(PACK), self.listing,
                                 self.home, PROMPT], env=self.env, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        added, edited, stage, status = json.loads(result.stdout)
        self.assertEqual(added, PROMPT)
        self.assertEqual(edited, PROMPT + "\n\n## Added\n")
        self.assertEqual((stage, status), ("active", "done"))

    def test_the_readme_names_how_a_routine_is_made(self):
        # `sd store add` cannot make one: the reader must not be sent there.
        text = " ".join((MANIFEST.parent / "local-cron-jobs/README.md").read_text().split())
        self.assertIn("`sd store add` cannot make a routine", text)
        self.assertIn("`sd_db.records`", text)
        # Operator ruling: the CLI path comes from the pack, not a template.
        self.assertIn("whole-body input in pack sd:11253", text)

    def test_every_section_verb_refuses_and_leaves_the_prompt(self):
        # Class: store verbs that assume `## ` sections. With none declared,
        # each refuses by name; none may cut or rewrite the stored prompt.
        result = subprocess.run([sys.executable, "-I", "-c", ROUND_TRIP, str(PACK), self.listing,
                                 self.home, PROMPT], env=self.env, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        before = self.sd("store", "get", "sys.routine", "example-routine").stdout
        for verb in (("set", "--section", "Steps=x"), ("set-section", "--section", "Steps=x"),
                     ("get", "--section", "Steps")):
            refused = self.sd("store", verb[0], "sys.routine", "example-routine", *verb[1:],
                              code=1)
            self.assertRegex(refused.stderr, "declares no section", verb)
        self.assertEqual(self.sd("store", "get", "sys.routine", "example-routine").stdout, before)
        self.assertIn("## Steps", before)

    def test_store_add_refuses_by_name_and_writes_nothing(self):
        result = self.sd("store", "add", "sys.routine", "example-routine", code=1)
        self.assertIn("declares no `sections.template`", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local/share/sd/sd.db")))
