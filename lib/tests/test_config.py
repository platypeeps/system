"""The shared config location: lib/config.sh and lib/system_tools_config.py agree.

Some checks read the pinned pack (`SD_ACCEPTANCE_PACK`, else `.ci/pack`):
run them with `make test SUITE=lib`, which fetches the pin.
"""

import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

LIB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LIB))

import system_tools_config as stc  # noqa: E402


def traced(script, env):
    """Run script under `/bin/sh -x` after sourcing lib/config.sh."""
    return subprocess.run(["/bin/sh", "-x", "-c", f'. "{LIB}/config.sh"; {script}'],
                          env=env, capture_output=True, text=True, check=False)


def shell(script, env):
    return subprocess.run(["/bin/sh", "-c", f'. "{LIB}/config.sh"; {script}'],
                          env=env, capture_output=True, text=True, check=False)


class Location(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def env(self, **extra):
        return {"PATH": os.environ["PATH"], "HOME": str(self.home), **extra}

    def test_default_is_under_home_config(self):
        env = self.env()
        want = self.home / ".config/system/notify"
        self.assertEqual(stc.config_dir("notify", env), want)
        self.assertEqual(shell("st_config_dir notify", env).stdout.strip(), str(want))

    def test_xdg_config_home_moves_it(self):
        env = self.env(XDG_CONFIG_HOME=str(self.home / "xdg"))
        want = self.home / "xdg/system/repo-sync"
        self.assertEqual(stc.config_dir("repo-sync", env), want)
        self.assertEqual(shell("st_config_dir repo-sync", env).stdout.strip(), str(want))

    def test_system_tools_config_wins(self):
        env = self.env(XDG_CONFIG_HOME=str(self.home / "xdg"), SYSTEM_TOOLS_CONFIG=str(self.home / "c"))
        self.assertEqual(stc.config_dir("weekly-digest", env), self.home / "c/weekly-digest")
        self.assertEqual(shell("st_config_dir weekly-digest", env).stdout.strip(), str(self.home / "c/weekly-digest"))

    def test_state_dir_is_the_xdg_state_folder_not_the_config_folder(self):
        # sd:3990. Run state sat in <config>/<tool>/, where values belong.
        self.assertEqual(shell("st_state_dir mirror-sync", self.env()).stdout.strip(),
                         str(self.home / ".local/state/system/mirror-sync"))
        env = self.env(XDG_STATE_HOME=str(self.home / "xs"), SYSTEM_TOOLS_CONFIG=str(self.home / "c"))
        self.assertEqual(shell("st_state_dir mirror-sync", env).stdout.strip(), str(self.home / "xs/system/mirror-sync"))

    def test_config_file_sits_in_the_tool_dir_except_privacy_patterns(self):
        env = self.env(SYSTEM_TOOLS_CONFIG=str(self.home / "c"))
        self.assertEqual(shell("st_config_file notify notify.conf", env).stdout.strip(),
                         str(self.home / "c/notify/notify.conf"))
        self.assertEqual(shell("st_config_file leak-guard privacy-patterns", env).stdout.strip(),
                         str(self.home / "c/privacy-patterns"))


class NotConfiguredHere(unittest.TestCase):
    """st_not_here: a machine that keeps a config root says, by a missing
    tool folder, that it does not run the tool (sd:11883)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "c"
        self.env = {"PATH": os.environ["PATH"], "HOME": tmp.name, "SYSTEM_TOOLS_CONFIG": str(self.root)}

    def answer(self, tool="tool"):
        return shell(f'st_not_here "{tool}"', self.env).returncode

    def test_no_config_root_is_not_an_answer(self):
        self.assertEqual(self.answer(), 1)

    def test_a_root_without_the_tool_folder_is_not_here(self):
        self.root.mkdir()
        self.assertEqual(self.answer(), 0)

    def test_a_tool_folder_is_here_and_a_file_of_that_name_is_not(self):
        (self.root / "tool").mkdir(parents=True)
        self.assertEqual(self.answer(), 1)
        (self.root / "other").write_text("")
        self.assertEqual(self.answer("other"), 0)

    def test_a_root_that_is_a_link_to_a_folder_counts(self):
        (self.root.parent / "real").mkdir()
        self.root.symlink_to(self.root.parent / "real")
        self.assertEqual(self.answer(), 0)


class LabelPrefix(unittest.TestCase):
    """The launchd label prefix default lives in one place per language (sd:3574)."""

    def test_default_and_override_agree_in_shell_and_python(self):
        for extra, want in (({}, "local.system-tools"), ({"SYSTEM_TOOLS_LABEL_PREFIX": "example.test"}, "example.test")):
            env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", **extra}
            self.assertEqual(shell("st_label_prefix", env).stdout.strip(), want)
            self.assertEqual(stc.label_prefix(env), want)

    def test_no_tracked_script_repeats_the_default(self):
        done = subprocess.run(
            ["git", "grep", "-nE", r"SYSTEM_TOOLS_LABEL_PREFIX(:-|\",[[:space:]]*)\"?local\.system-tools", "--",
             "*.sh", "*.py", ":(exclude)tests", ":(exclude)*/tests/*"],
            cwd=LIB.parent, capture_output=True, text=True)
        hits = sorted({line.split(":")[0] for line in done.stdout.splitlines()})
        # The dashboard, which kept the one literal, is the pack's since pack sd:5987.
        self.assertEqual(hits, [])


class SharedValues(unittest.TestCase):
    """SYSTEM_TOOLS_LABEL_PREFIX and OBSIDIAN_VAULT live once, in <config>/shared.env (sd:3990)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.conf = self.home / "c"
        (self.conf / "notify").mkdir(parents=True)
        self.shared = self.conf / "shared.env"
        self.shared.write_text('SYSTEM_TOOLS_LABEL_PREFIX="org.example"\nOBSIDIAN_VAULT="$HOME/My Vault"\n')
        self.envv = {"PATH": os.environ["PATH"], "HOME": str(self.home), "SYSTEM_TOOLS_CONFIG": str(self.conf)}

    def test_both_languages_read_the_prefix_and_the_vault_from_the_file(self):
        self.assertEqual(shell("st_label_prefix", self.envv).stdout.strip(), "org.example")
        self.assertEqual(stc.label_prefix(self.envv), "org.example")
        want = f"{self.home}/My Vault"
        self.assertEqual(shell("st_shared OBSIDIAN_VAULT", self.envv).stdout.strip(), want)
        self.assertEqual(stc.shared("OBSIDIAN_VAULT", self.envv), want)

    def test_an_exported_value_wins_over_the_file_an_empty_one_too(self):
        env = dict(self.envv, SYSTEM_TOOLS_LABEL_PREFIX="other.example", OBSIDIAN_VAULT="")
        self.assertEqual(shell("st_label_prefix", env).stdout.strip(), "other.example")
        self.assertEqual(stc.label_prefix(env), "other.example")
        self.assertEqual(shell("st_shared OBSIDIAN_VAULT", env).stdout, "\n")
        self.assertEqual(stc.shared("OBSIDIAN_VAULT", env), "")

    def test_a_tool_env_file_still_overrides_the_shared_one(self):
        # Older state: a tool .env that still sets the prefix keeps winning.
        (self.conf / "notify/.env").write_text("SYSTEM_TOOLS_LABEL_PREFIX=old.example\n")
        done = shell("st_source_env notify; st_label_prefix", self.envv)
        self.assertEqual(done.stdout.strip(), "old.example")

    def test_without_the_file_the_defaults_hold(self):
        self.shared.unlink()
        self.assertEqual(shell("st_label_prefix", self.envv).stdout.strip(), "local.system-tools")
        self.assertEqual(stc.label_prefix(self.envv), "local.system-tools")
        # sd:11269: no vault is assumed; an unset one reads empty, and its
        # reader skips.
        self.assertEqual(shell("st_shared OBSIDIAN_VAULT", self.envv).stdout, "")
        self.assertEqual(stc.shared("OBSIDIAN_VAULT", self.envv), "")
        self.assertNotEqual(shell("command -v st_obsidian_vault", self.envv).returncode, 0)
        self.assertFalse(hasattr(stc, "obsidian_vault"))

    def test_a_file_that_does_not_source_is_named_not_taken_for_empty(self):
        self.shared.write_text('OBSIDIAN_VAULT="unterminated\n')
        done = shell("st_shared OBSIDIAN_VAULT", self.envv)
        self.assertEqual(done.stdout.strip(), "")
        self.assertIn(str(self.shared), done.stderr)

    def test_config_file_maps_shared_env_to_the_root(self):
        self.assertEqual(shell("st_config_file config-check shared.env", self.envv).stdout.strip(),
                         str(self.shared))

    def test_the_file_does_not_leak_other_names_into_the_caller(self):
        self.shared.write_text("OTHER=1\nOBSIDIAN_VAULT=/v\n")
        done = shell('st_shared OBSIDIAN_VAULT >/dev/null; printf "%s" "${OTHER-unset}"', self.envv)
        self.assertEqual(done.stdout, "unset")


class Profiles(unittest.TestCase):
    """st_profiles: the machine profiles are the config's, not a list here (sd:11270)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = Path(self.tmp.name) / "c"
        self.dir = self.conf / "machine-setup/profiles"
        self.dir.mkdir(parents=True)
        for name in ("common.brew", "alpha.brew", "alpha.cron", "beta.repos-alone",
                     "bad name.brew", "noext"):
            (self.dir / name).write_text("")
        self.env = {"PATH": os.environ["PATH"], "HOME": self.tmp.name,
                    "SYSTEM_TOOLS_CONFIG": str(self.conf)}

    def test_the_names_are_the_profile_files_but_common(self):
        self.assertEqual(shell("st_profiles", self.env).stdout, "alpha\nbeta\n")

    def test_the_profile_dir_and_the_named_list_override(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        (other / "gamma.brew").write_text("")
        env = dict(self.env, MACHINE_SETUP_PROFILE_DIR=str(other))
        self.assertEqual(shell("st_profiles", env).stdout, "gamma\n")
        env = dict(self.env, MACHINE_SETUP_PROFILES="delta  epsilon")
        self.assertEqual(shell("st_profiles", env).stdout, "delta\nepsilon\n")

    def test_the_list_machine_setup_env_declares_counts(self):
        """Lane review of sd:11270: README documents MACHINE_SETUP_PROFILES
        in machine-setup.env, and a standalone caller (repo-sync, ai-apps)
        never sources that file. The file's list counts there too; an
        exported list still wins."""
        (self.conf / "machine-setup/machine-setup.env").write_text(
            'MACHINE_SETUP_PROFILES="personal work"\nOTHER=1\n')
        self.assertEqual(shell("st_profiles", self.env).stdout, "personal\nwork\n")
        env = dict(self.env, MACHINE_SETUP_PROFILES="delta")
        self.assertEqual(shell("st_profiles", env).stdout, "delta\n")
        done = shell('st_profiles >/dev/null; echo "${OTHER-unset}"', self.env)
        self.assertEqual(done.stdout, "unset\n")

    def test_a_machine_setup_env_that_does_not_source_falls_back(self):
        (self.conf / "machine-setup/machine-setup.env").write_text("if then\n")
        done = shell("st_profiles", self.env)
        self.assertEqual((done.returncode, done.stdout), (0, "alpha\nbeta\n"))
        self.assertIn("does not source", done.stderr)

    def test_no_profile_folder_lists_none(self):
        env = dict(self.env, SYSTEM_TOOLS_CONFIG=str(Path(self.tmp.name) / "missing"))
        done = shell("st_profiles", env)
        self.assertEqual((done.returncode, done.stdout), (0, ""))


class EnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = Path(self.tmp.name) / "c"
        (self.conf / "notify").mkdir(parents=True)
        (self.conf / "notify/.env").write_text(
            "# comment\n\nexport A=1\nB='two words'\nC=\"3\"\nnot a line\n")
        self.envv = {"PATH": os.environ["PATH"], "HOME": self.tmp.name, "SYSTEM_TOOLS_CONFIG": str(self.conf)}

    def test_python_reads_it(self):
        self.assertEqual(stc.read_env("notify", self.envv), {"A": "1", "B": "two words", "C": "3"})

    def test_python_expands_home_as_sourcing_does(self):
        # sd:1868: agent-meter read `$HOME/...` verbatim and missed its ledger.
        (self.conf / "home").mkdir(parents=True)
        (self.conf / "home/.env").write_text(
            "D=$HOME/d\nB=${HOME}/b\nT=~/t\nQ=\"$HOME/q\"\nS='$HOME/s'\nM=a$HOMEX\n")
        home = self.envv["HOME"]
        done = shell('st_source_env home; sh -c \'printf "%s|%s|%s|%s|%s" "$D" "$B" "$T" "$Q" "$S"\'', self.envv)
        self.assertEqual(done.stdout, f"{home}/d|{home}/b|{home}/t|{home}/q|$HOME/s")
        expected = {"D": f"{home}/d", "B": f"{home}/b", "T": f"{home}/t", "Q": f"{home}/q",
                    "S": "$HOME/s", "M": "a$HOMEX"}
        self.assertEqual(stc.read_env("home", self.envv), expected)
        sys.path.insert(0, str(SD_DB))
        self.addCleanup(sys.path.remove, str(SD_DB))
        from sd_db import config as twin
        self.assertEqual(twin.read_env("home", self.envv), expected)

    def test_python_keeps_an_unquoted_path_with_spaces(self):
        # sd:10423 review: `.` refuses such a line, but a Python-only
        # reader (agent-meter's ledger) read it whole before; a word
        # break must not cut it. Only a blank before `#` ends it.
        (self.conf / "meter").mkdir(parents=True)
        (self.conf / "meter/.env").write_text(
            "AGENT_METER_FILE=$HOME/my ledger/meter.jsonl\n"
            "N=two  words\nT=a b\t\nL= /lead\n")
        home = self.envv["HOME"]
        self.assertEqual(stc.read_env("meter", self.envv, sourced=False),
                         {"AGENT_METER_FILE": f"{home}/my ledger/meter.jsonl",
                          "N": "two  words", "T": "a b", "L": "/lead"})

    def test_a_refusal_names_only_an_assigned_variable(self):
        # Review class: the refusal named text the parser had not
        # established as an assignment's variable. A word inside a
        # quoted argument, a continuation line of an open quote and a
        # name sh would not assign never reach the message.
        (self.conf / "bad").mkdir(parents=True)
        env = self.conf / "bad/.env"
        for text, read in ((": 'abc& privateToken=hidden'", {}),
                           ("X=1; : 'abc& privateToken=hidden'", {"X": "1"}),
                           ("X=1 && : 'abc& privateToken=hidden'", {"X": "1"}),
                           (": \"${U:=http://example.test/?a=1&b=2}\"", {}),
                           ("echo hi; X=1", {"X": "1"}),
                           ("echo a | cat\nX=1", {"X": "1"})):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                self.assertEqual(stc.read_env("bad", self.envv), read)
        for text, line, name in (
                (": abc& privateToken=hidden", 1, ""),
                ("2>/dev/null AGENT_METER_FILE=/tmp/meter.jsonl", 1, ""),
                ("true >/dev/null; AGENT_METER_FILE=/tmp/meter.jsonl", 1, ""),
                ("[ -n \"$X\" ] || X=1", 1, ""),
                ("m\u00efni=a|privateToken", 1, ""),
                ("A=\"first\nprivateToken=a|b\"\nB=1", 1, "A: "),
                ("echo \"first\nprivateToken=a|b\"\nB=1", 1, ""),
                ("B=1\nit's privateToken", 2, "")):
            with self.subTest(text=text):
                env.write_text(text + "\n", encoding="utf-8")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.read_env("bad", self.envv)
                message = str(caught.exception)
                self.assertTrue(message.startswith(f"{env}:{line}: {name}an un"), message)
                for private in ("privateToken", "abc", "hidden", "first", "ni"):
                    self.assertNotIn(private, message.replace(str(env), ""))

    def test_a_command_substitution_is_one_word(self):
        # sd:10773: a `;` inside `$(...)` or backticks ended the
        # statement, so the next word read as a variable: it took a
        # value and a refusal named it. The substitution is one word;
        # a refusal names the variable it assigns.
        (self.conf / "sub").mkdir(parents=True)
        env = self.conf / "sub/.env"
        for text in ("A=$(x; privateToken=y|z)",
                     "A=`x; privateToken=y|z`",
                     "A=$(echo ')'; privateToken=y|z)",
                     "A=\"$(echo \")\"; privateToken=y|z)\"",
                     "A=$( (x); privateToken=y|z)",
                     "A=$(x; privateToken=y",
                     # Review: a comment hides its `)`, quote and
                     # operator from sh; text after it is no statement.
                     "A=$(x #) ; privateToken=y|z",
                     "A=$(x #it's) ; privateToken=y|z",
                     "A=$(x;#a|b) ; privateToken=y|z",
                     "A=$( (x #)) ; privateToken=y|z",
                     # Review class: every shape where the first `)`
                     # the scanner met was not the one sh closes at.
                     "A=$( (x)#) ; privateToken=y|z",
                     "A=$(echo ${x%)}; privateToken=y|z)",
                     "A=$(echo \"${x:-\")\"}\"; privateToken=y|z)",
                     "A=\"$(echo ${x%\")\"}; privateToken=y|z)\"",
                     "A=$(echo \"$(echo \")\")\"; privateToken=y|z)",
                     "A=$(echo \"`echo \")\"`\"; privateToken=y|z)",
                     "A=$(echo $'\\''; privateToken=y|z #')",
                     "A=$(case x in x) : ; privateToken=y|z ;; esac)",
                     "A=$(echo `echo \\)`; privateToken=y|z)",
                     # dash stops at the open quote; bash reads on.
                     "A=`echo '`; privateToken=y #'`"):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.read_env("sub", self.envv)
                message = str(caught.exception).replace(str(env), "")
                self.assertRegex(message, "^:1: A: an? ")
                for private in ("privateToken", "echo", "esac"):
                    self.assertNotIn(private, message)
        for text, read in (("A=$(x; B=y)", {"A": "$(x; B=y)"}),
                           ("A=`x; B=y`; C=1", {"A": "`x; B=y`", "C": "1"}),
                           ("A=\"$(x; B=y)\"", {"A": "$(x; B=y)"}),
                           ("A=$(a && b); C=1", {"A": "$(a && b)", "C": "1"}),
                           ("A=$(echo $#); C=1", {"A": "$(echo $#)", "C": "1"}),
                           ("A=$(echo a#b); C=1", {"A": "$(echo a#b)", "C": "1"}),
                           ("A=$(echo \"$(echo \")\")\"); C=1",
                            {"A": "$(echo \"$(echo \")\")\")", "C": "1"}),
                           ("A=$(grep 'a|b' \"$HOME/x\"); C=1",
                            {"A": "$(grep 'a|b' \"$HOME/x\")", "C": "1"}),
                           ("A=`grep 'a|b' x`; C=1", {"A": "`grep 'a|b' x`", "C": "1"})):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                self.assertEqual(stc.read_env("sub", self.envv), read)
                done = shell(f'. "{env}" 2>/dev/null; printf %s "$C"', self.envv)
                self.assertEqual(done.stdout, read.get("C", ""))
        env.write_text("A=$(x; B=y) && C=1\n")
        with self.assertRaises(stc.EnvFileError) as caught:
            stc.read_env("sub", self.envv)
        self.assertIn(f"{env}:1: C: ", str(caught.exception))

    def test_a_substitution_ends_where_sh_ends_it_or_refuses(self):
        # Review class: the scanner chose a substitution's end by its
        # own partial grammar. Over built bodies, nested and holding a
        # `)` in each place sh allows one, the line reads as sh reads
        # it (A whole, C set, nothing from inside) or refuses naming A.
        safe = ("a", "')'", "'a;b|c)'", '")"', "\\)", '"a\\")"', "a#b", "$#",
                "; ( : a ) ; :", "&& : b", "; b=1 :", "`: \\)`", "`: ')'`",
                "\"`: ')'`\"")
        hazards = ("${x%)}", '"${x:-)}"', "$')'", "; case x in x) : ;; esac",
                   "#)", "; : #')'")

        def body(rnd, depth):
            parts, unread = [":"], False
            for _ in range(rnd.randint(1, 4)):
                pick = rnd.random()
                if depth and pick < 0.3:
                    inner, inner_unread = body(rnd, depth - 1)
                    parts.append(rnd.choice(('$(%s)', '"$(%s)"', '"x$(%s))"')) % inner)
                    unread = unread or inner_unread
                elif pick < 0.45:
                    parts.append(rnd.choice(hazards))
                    unread = True
                else:
                    parts.append(rnd.choice(safe))
            return " ".join(parts), unread

        (self.conf / "sub").mkdir(parents=True)
        env = self.conf / "sub/.env"
        rnd = random.Random(10773)
        read = refused = 0
        for _ in range(300):
            inner, unread = body(rnd, 3)
            value = rnd.choice(('$(%s; privateToken=1)', '"$(%s; privateToken=1)"')) % inner
            text = f"A={value} ; C=1"
            env.write_text(text + "\n")
            with self.subTest(text=text):
                if unread:
                    refused += 1
                    with self.assertRaises(stc.EnvFileError) as caught:
                        stc.read_env("sub", self.envv)
                    message = str(caught.exception).replace(str(env), "")
                    self.assertRegex(message, "^:1: A: a command substitution holding")
                    self.assertNotIn("privateToken", message)
                    continue
                read += 1
                self.assertEqual(stc.read_env("sub", self.envv),
                                 {"A": value.strip('"'), "C": "1"})
                done = shell(f'. "{env}" 2>/dev/null; printf %s "$C$privateToken"', self.envv)
                self.assertEqual(done.stdout, "1")
        self.assertGreater(min(read, refused), 50)

    def test_a_python_only_reader_never_takes_a_shorter_value(self):
        # Review class: where the shell reading and the reading from
        # before sd:10423 differ, a file no shell sources (agent-meter's)
        # refuses by name; `sourced=False` asks for that.
        (self.conf / "meter").mkdir(parents=True)
        env = self.conf / "meter/.env"
        for text in ("AGENT_METER_FILE=/tmp/Release #1/meter.jsonl",
                     "AGENT_METER_FILE=/tmp/Release; archive/meter.jsonl",
                     "AGENT_METER_FILE=/tmp/Release;",
                     "AGENT_METER_FILE=/tmp/Release && X=1",
                     "AGENT_METER_FILE=/tmp/Release # note",
                     "AGENT_METER_FILE=/tmp/Re'lea'se",
                     "AGENT_METER_FILE=/tmp/Re\\ lease",
                     'AGENT_METER_FILE="/tmp/Release" # note',
                     'AGENT_METER_FILE="/tmp/Re\\"lease"',
                     "AGENT_METER_FILE=  # nothing",
                     "AGENT_METER_FILE=~;",
                     "X=1; AGENT_METER_FILE=/tmp/Release"):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.read_env("meter", self.envv, sourced=False)
                self.assertRegex(str(caught.exception), rf"^{re.escape(str(env))}:1: (AGENT_METER_FILE|X): ")
        home = self.envv["HOME"]
        env.write_text("A=$HOME/x\nB='two words'\nC=\"$HOME/q\"\nD=~/t\n"
                       "E=\nexport F=1\nG=a b\nH=a#b\n")
        self.assertEqual(stc.read_env("meter", self.envv, sourced=False),
                         {"A": f"{home}/x", "B": "two words", "C": f"{home}/q",
                          "D": f"{home}/t", "E": "", "F": "1", "G": "a b", "H": "a#b"})

    def test_a_multi_word_value_reads_as_before_or_refuses(self):
        # Review: `.` assigns nothing from an unquoted multi-word value,
        # so only Python reads it; it must read as it did before
        # sd:10423, whole, or refuse by name, never a shorter path.
        (self.conf / "meter").mkdir(parents=True)
        env = self.conf / "meter/.env"
        for text in ("AGENT_METER_FILE=$HOME/my ledger #2/meter.jsonl",
                     "AGENT_METER_FILE=$HOME/my ledger;2/meter.jsonl",
                     "AGENT_METER_FILE=$HOME/my ledger && b/meter.jsonl",
                     'AGENT_METER_FILE=$HOME/my "led" ger/meter.jsonl',
                     "AGENT_METER_FILE=$HOME/my led\\ger/meter.jsonl",
                     "AGENT_METER_FILE=$HOME/my ledger # note"):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.read_env("meter", self.envv, sourced=False)
                self.assertIn(f"{env}:1: AGENT_METER_FILE:", str(caught.exception))
        env.write_text("A=$HOME/my ledger/meter.jsonl\nB=  x  y  \nC=x y\t\n")
        home = self.envv["HOME"]
        self.assertEqual(stc.read_env("meter", self.envv, sourced=False),
                         {"A": f"{home}/my ledger/meter.jsonl", "B": "x  y", "C": "x y"})

    def test_python_keeps_what_sourcing_does_not_assign(self):
        # `.` leaves these unset (a syntax error, a second word), so
        # a Python-only reader keeps the text whole, as before
        # sd:10423; a multi-word one with a `;` refuses (see above),
        # and in a sourced file a second word refuses too.
        (self.conf / "odd").mkdir(parents=True)
        (self.conf / "odd/.env").write_text("G=a(b)\nW=x y\n")
        self.assertEqual(stc.read_env("odd", self.envv, sourced=False),
                         {"G": "a(b)", "W": "x y"})
        with self.assertRaises(stc.EnvFileError) as caught:
            stc.read_env("odd", self.envv)
        self.assertIn(":2: W: ", str(caught.exception))

    def test_python_refuses_a_redirection_pipe_or_background(self):
        # sd:10423 lead ruling: a misread sends agent-meter to the
        # default ledger, so an unquoted < > | & or a skipped || branch
        # refuses the line by file, line and name instead of guessing.
        (self.conf / "bad").mkdir(parents=True)
        env = self.conf / "bad/.env"
        cases = [
            ("AGENT_METER_FILE=/tmp/meter.jsonl 2>/dev/null", "AGENT_METER_FILE"),
            ("X=1 >/dev/null; AGENT_METER_FILE=/tmp/meter.jsonl", "X"),
            ("X=1 || AGENT_METER_FILE=/tmp/meter.jsonl", "X"),
            ("U=http://example.test/?a=1&b=2", "U"),
            ("P=a|b", "P"),
            ("I=a<b", "I"),
            ("X=1 && Y=2 &", "Y"),
        ]
        for text, name in cases:
            with self.subTest(text=text):
                env.write_text("# head\n" + text + "\n")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.read_env("bad", self.envv)
                self.assertIn(f"{env}:2: {name}:", str(caught.exception))
                self.assertIsInstance(caught.exception, ValueError)
        env.write_text("Q='a|b>c&d'\nR=\"x<y\"\nS=a\\&b\nT=1 && V=2\n")
        self.assertEqual(stc.read_env("bad", self.envv),
                         {"Q": "a|b>c&d", "R": "x<y", "S": "a&b", "T": "1", "V": "2"})

    def test_an_assignment_sourcing_skips_refuses(self):
        # Review: `.` skips these assignments, so a Python reader that
        # took them pointed cron_job_dirs at another host's folder and
        # machine setup swept this host's jobs. Each refuses instead;
        # the lines `.` does assign still read, checked against sh.
        (self.conf / "cron-jobs").mkdir(parents=True)
        env = self.conf / "cron-jobs/.env"
        refused = [
            ('[ -n "$H" ] && CRON_JOBS_HOST=other', "CRON_JOBS_HOST: "),
            ("X=$(false) && CRON_JOBS_HOST=other", "CRON_JOBS_HOST: "),
            ("false &&\nCRON_JOBS_HOST=other", ""),
            ("false && # note\nCRON_JOBS_HOST=other", ""),
            ("CRON_JOBS_HOST=other true", "CRON_JOBS_HOST: "),
            ("CRON_JOBS_HOST=oth\\\ner", "CRON_JOBS_HOST: "),
        ]
        for text, name in refused:
            with self.subTest(text=text):
                env.write_text("# head\n" + text + "\n")
                with self.assertRaises(stc.EnvFileError) as caught:
                    stc.cron_job_dirs(self.envv)
                self.assertIn(f"{env}:2: {name}", str(caught.exception))
        for text in ("X=1 && CRON_JOBS_HOST=other", "false; CRON_JOBS_HOST=other"):
            with self.subTest(text=text):
                env.write_text(text + "\n")
                done = shell(f'. "{env}"; printf %s "$CRON_JOBS_HOST"', self.envv)
                self.assertEqual(done.stdout, "other")
                self.assertEqual(stc.read_env("cron-jobs", self.envv)["CRON_JOBS_HOST"], "other")

    def test_python_absent_is_empty(self):
        self.assertEqual(stc.read_env("nothing", self.envv), {})

    def test_shell_sources_and_exports_it(self):
        done = shell('st_source_env notify; sh -c \'printf "%s|%s|%s" "$A" "$B" "$C"\'', self.envv)
        self.assertEqual(done.stdout, "1|two words|3")

    def test_an_exported_value_wins_over_the_file(self):
        # sd:3553. One rule for every caller: `VAR=x tool start` overrides the
        # file. The file fills only the names that are unset; an exported empty
        # value wins too, as it switches a setting off (local-kev).
        env = dict(self.envv, A="from-shell", C="")
        done = shell('st_source_env notify; sh -c \'printf "%s|%s|%s" "$A" "$B" "$C"\'', env)
        self.assertEqual(done.stdout, "from-shell|two words|")

    def test_an_exported_value_wins_wherever_the_file_assigns_it(self):
        # sd:3553 review: jev and notify kept their own snapshots, which also
        # covered a second assignment on one line and a `${X:=...}` default.
        # The loader alone must too, now that they lean on it.
        (self.conf / "notify/.env").write_text('export A=1 B=2\n: "${C:=file}"\n')
        env = dict(self.envv, B="from-shell", C="")
        done = shell('st_source_env notify; sh -c \'printf "%s|%s|%s" "$A" "$B" "$C"\'', env)
        self.assertEqual(done.stdout, "1|from-shell|")

    def test_a_script_default_that_is_not_exported_loses_to_the_file(self):
        # sd:3553 review. Only the environment is the operator's override. A
        # default the script assigned itself before it loads the file must
        # not beat the file.
        done = shell('A=default; B=also; st_source_env notify; sh -c \'printf "%s|%s" "$A" "$B"\'', self.envv)
        self.assertEqual(done.stdout, "1|two words")

    def test_a_script_default_that_keeps_the_exported_value_still_loses_to_it(self):
        done = shell('A="${A:-default}"; st_source_env notify; printf "%s" "$A"', dict(self.envv, A="from-shell"))
        self.assertEqual(done.stdout, "from-shell")

    def test_an_exported_value_is_restored_exported(self):
        done = shell('st_source_env notify; sh -c \'printf "%s" "$A"\'', dict(self.envv, A="from-shell"))
        self.assertEqual(done.stdout, "from-shell")

    def test_an_exported_value_with_odd_characters_survives(self):
        odd = "a b'c\"d$E`f\\g\nh"
        done = shell('st_source_env notify; printf %s "$B"', dict(self.envv, B=odd))
        self.assertEqual(done.stdout, odd)

    def test_sourcing_leaves_no_helper_variables_behind(self):
        done = shell('st_source_env notify; set | grep -c "^_st_" || true', dict(self.envv, A="x"))
        self.assertEqual(done.stdout.strip(), "0")

    def test_xtrace_never_prints_a_value_the_file_or_the_shell_holds(self):
        # sd:13781: under `sh -x` the dot traced every assignment of the
        # file, and the restore of an exported value traced that one.
        # Both must stay out of the trace. A loaded value is a plain
        # variable after the load, so xtrace stays off, and says so.
        (self.conf / "notify/.env").write_text(
            "TOKEN=file-secret.example.test\nexport KEPT=file-kept.example.test\n")
        script = ('st_source_env notify; case $- in *x*) echo "x=on" ;; *) echo "x=off" ;; esac; '
                  'printf "%s|%s" "$TOKEN" "$KEPT"')
        env = dict(self.envv, KEPT="shell-secret.example.test")
        done = traced(script, env)
        self.assertEqual(done.stdout, "x=off\nfile-secret.example.test|shell-secret.example.test",
                         done.stderr)
        self.assertNotIn("file-secret.example.test", done.stderr)
        self.assertNotIn("file-kept.example.test", done.stderr)
        self.assertNotIn("shell-secret.example.test", done.stderr)
        self.assertIn("config.sh: xtrace off:", done.stderr)

    def test_xtrace_honors_a_set_plus_x_in_the_file(self):
        # Lane review of sd:13781: the file turned tracing off itself; a
        # restore after the dot turned it back on, and the next command
        # that used the token printed it (notify.sh's bearer header).
        (self.conf / "notify/.env").write_text("set +x\nNTFY_TOKEN=file-token.example.test\n")
        done = traced('st_source_env notify; : "Bearer $NTFY_TOKEN"', self.envv)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("file-token.example.test", done.stderr)

    def test_xtrace_stays_off_after_a_literal_value_loaded(self):
        # The same class without the file's help: a literal token in the
        # file is traced by any later command that expands it.
        (self.conf / "notify/.env").write_text("NTFY_TOKEN=file-token.example.test\n")
        done = traced('st_source_env notify; : "Bearer $NTFY_TOKEN"', self.envv)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("file-token.example.test", done.stderr)

    def test_xtrace_comes_back_when_no_file_loaded(self):
        done = traced('st_source_env nothing; case $- in *x*) echo on ;; *) echo off ;; esac',
                      self.envv)
        self.assertEqual(done.stdout, "on\n", done.stderr)
        self.assertNotIn("xtrace off", done.stderr)

    def test_xtrace_stays_off_after_a_sourcing_when_the_caller_had_it_off(self):
        done = shell('st_source_env notify; case $- in *x*) echo on ;; *) echo off ;; esac', self.envv)
        self.assertEqual(done.stdout, "off\n")

    def test_a_named_file_in_the_tool_folder_keeps_the_rule(self):
        # sd:3964: machine-setup reads <config>/machine-setup/machine-setup.env.
        (self.conf / "notify/other.env").write_text("A=other\nB=other\n")
        done = shell('st_source_env notify other.env; sh -c \'printf "%s|%s" "$A" "$B"\'', dict(self.envv, B=""))
        self.assertEqual(done.stdout, "other|")

    def test_no_tracked_script_loads_its_env_file_its_own_way(self):
        # sd:3553 class pass. st_source_env is the one loader; a hand-rolled
        # snapshot (ENV_X="${X:-}") let an exported empty value lose, and a
        # bare `. "$..._ENV_FILE"` let the file win.
        def files(pattern):
            done = subprocess.run(
                ["git", "grep", "-nE", pattern, "--", "*.sh", ":(exclude)tests", ":(exclude)*/tests/*"],
                cwd=LIB.parent, capture_output=True, text=True)
            # A subshell that reads one value changes nothing in its caller.
            hits = [line for line in done.stdout.splitlines()
                    if not line.split(":", 2)[2].lstrip().startswith("(")]
            return {line.split(":")[0] for line in hits}, done.stdout

        snapshots, out = files(r'^[^#]*ENV_[A-Z_]+="\$\{[A-Z_]+:-\}"')
        self.assertEqual(set(), snapshots, out)
        sourced, out = files(r'^[^#]*(^|[;&|[:space:]])\. "?\$[^ ]*(ENV_FILE|\.env)\b')
        allowed = {
            # Third-party tools' own files, outside the config root (CLAUDE.md deviations).
            "local-gito/gito.sh", "local-prism/prism.sh",
        }
        self.assertLessEqual(sourced, allowed, out)

    def test_shell_absent_is_fine(self):
        self.assertEqual(shell("st_source_env nothing; echo ok", self.envv).stdout.strip(), "ok")

    def test_missing_names_the_path_and_the_example(self):
        done = shell("st_missing NTFY_TOPIC notify .env", self.envv)
        self.assertIn("NTFY_TOPIC is not set", done.stderr)
        self.assertIn(f"copy local-notify/.env.example to {self.conf}/notify/.env", done.stderr)
        msg = stc.missing("NTFY_TOPIC", "notify", ".env", environ=self.envv)
        self.assertIn(f"copy local-notify/.env.example to {self.conf}/notify/.env", msg)

    def test_mezmo_folder_keeps_its_name(self):
        done = shell("st_missing MEZMO_KEY mezmo-pipeline .env mezmo-pipeline", self.envv)
        self.assertIn(f"copy mezmo-pipeline/.env.example to {self.conf}/mezmo-pipeline/.env", done.stderr)


#: The `sd_db` twin lives in the command pack's `lib/` (the pinned `.ci/pack`).
SD_DB = Path(os.environ.get("SD_ACCEPTANCE_PACK") or Path(__file__).resolve().parents[2] / ".ci/pack") / "lib"


class CronJobDirs(unittest.TestCase):
    """cron_job_dirs here, its sd_db twin and cron-jobs.sh resolve the same folders."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = Path(self.tmp.name) / "c"
        self.jobs = self.conf / "cron-jobs/jobs"
        self.jobs.mkdir(parents=True)
        sys.path.insert(0, str(SD_DB))
        self.addCleanup(sys.path.remove, str(SD_DB))
        from sd_db import config as twin
        self.twin = twin

    def cases(self):
        base = {"PATH": os.environ["PATH"], "HOME": self.tmp.name, "SYSTEM_TOOLS_CONFIG": str(self.conf)}
        return [{**base, "CRON_JOBS_HOST": "Mini"},
                {**base, "CRON_JOBS_HOST": "mini", "CRON_JOBS_EXTRA_DIRS": "/a::/b"},
                base]

    def test_host_folder_sits_between_the_extra_dirs_and_the_shared_one(self):
        env = self.cases()[1]
        self.assertEqual(stc.cron_job_dirs(env), [Path("/a"), Path("/b"), self.jobs / "mini", self.jobs])

    def test_the_twin_agrees(self):
        for env in self.cases():
            self.assertEqual(stc.cron_job_dirs(env), self.twin.cron_job_dirs(env), env)

    def test_the_default_host_matches_hostname_s(self):
        with mock.patch("socket.gethostname", return_value="Satellite-One.example.test"):
            self.assertEqual(stc.cron_job_dirs(self.cases()[2])[0], self.jobs / "satellite-one")

    def test_env_file_supplies_the_host_and_an_exported_value_wins(self):
        (self.conf / "cron-jobs/.env").write_text('CRON_JOBS_HOST="mini"\n')
        env = self.cases()[2]
        self.assertEqual(stc.cron_job_dirs(env)[0], self.jobs / "mini")
        self.assertEqual(self.twin.cron_job_dirs(env)[0], self.jobs / "mini")
        self.assertEqual(stc.cron_job_dirs({**env, "CRON_JOBS_HOST": "studio"})[0], self.jobs / "studio")

    #: .env lines and the CRON_JOBS_HOST `.` leaves; pack sd:10424's
    #: dashboard reader takes the same cases (sd:10423).
    HOST_LINES = [
        ("CRON_JOBS_HOST=mini # this machine", "mini"),
        ("CRON_JOBS_HOST=mini\t# tab", "mini"),
        ('CRON_JOBS_HOST="mini" # quoted', "mini"),
        ("CRON_JOBS_HOST='mini' # single", "mini"),
        ('CRON_JOBS_HOST="mini # kept"', "mini # kept"),
        ("CRON_JOBS_HOST=mini#kept", "mini#kept"),
        ("CRON_JOBS_HOST=mi'ni'\"x\"", "minix"),
        ("CRON_JOBS_HOST=mini\\ two", "mini two"),
        ('CRON_JOBS_HOST="m\\"i"', 'm"i'),
        ("export CRON_JOBS_HOST=mini  # export", "mini"),
        ("CRON_JOBS_HOST=  # nothing", ""),
        ("CRON_JOBS_HOST=mïni # non-ASCII", "mïni"),
        # Operators `.` honours and assigns across (review round 3).
        ("CRON_JOBS_HOST=mini;", "mini"),
        ("CRON_JOBS_HOST=mini ; X=1", "mini"),
        ("CRON_JOBS_HOST=mini;# note", "mini"),
        ("X=1; CRON_JOBS_HOST=mini", "mini"),
        ("X=1;export CRON_JOBS_HOST=mini; Y=2", "mini"),
        ("X=1 && CRON_JOBS_HOST=mini", "mini"),
        ("CRON_JOBS_HOST=mini&&X=1", "mini"),
        # `||`, `<` and `>` refuse instead: see EnvFile (lead ruling).
        ('CRON_JOBS_HOST="mini;x&&y>z"', "mini;x&&y>z"),
        ("CRON_JOBS_HOST='mini;x'", "mini;x"),
        ("CRON_JOBS_HOST=mini\\;x", "mini;x"),
        ("CRON_JOBS_HOST=mini; CRON_JOBS_HOST=later", "later"),
    ]

    def test_an_inline_comment_ends_the_value_as_sourcing_does(self):
        base = self.cases()[2]
        for line, expected in self.HOST_LINES:
            with self.subTest(line=line):
                (self.conf / "cron-jobs/.env").write_text(line + "\n", encoding="utf-8")
                done = shell('st_source_env cron-jobs; printf "%s" "$CRON_JOBS_HOST"', base)
                self.assertEqual(done.stdout, expected, "the fixture disagrees with sh")
                self.assertEqual(stc.read_env("cron-jobs", base)["CRON_JOBS_HOST"], expected)
                if expected:
                    self.assertEqual(stc.cron_job_dirs(base)[0], self.jobs / expected.lower())

    def test_an_exported_empty_value_beats_the_file(self):
        # sd:3964: cron-jobs.sh keeps an exported empty value (st_source_env),
        # so the file's host and extra folder must not come back here. The
        # pack twin still lets the file win until its own fix lands.
        (self.conf / "cron-jobs/.env").write_text('CRON_JOBS_HOST="mini"\nCRON_JOBS_EXTRA_DIRS=/a\n')
        env = {**self.cases()[2], "CRON_JOBS_HOST": "", "CRON_JOBS_EXTRA_DIRS": ""}
        with mock.patch("socket.gethostname", return_value="Satellite-One.example.test"):
            self.assertEqual(stc.cron_job_dirs(env), [self.jobs / "satellite-one", self.jobs])


class ShellEnv(unittest.TestCase):
    """st_shell_env: env.sh for a headless claude, its CUSTOM_ token mapped (sd:5791)."""

    #: What a child process sees, never the value itself: `same`, `other` or `unset`.
    SEEN = ('case "${CLAUDE_CODE_OAUTH_TOKEN-unset}" in unset) echo unset ;; "$WANT") echo same ;; '
            '*) echo other ;; esac')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def env_sh(self, text):
        (self.home / ".config/shell").mkdir(parents=True, exist_ok=True)
        (self.home / ".config/shell/env.sh").write_text(text)

    def seen(self, want, **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "WANT": want, **extra}
        return shell(f"st_shell_env; echo rc=$?; sh -c '{self.SEEN}'", env)

    def test_the_custom_token_becomes_claude_code_oauth_token(self):
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\necho noise\n")
        result = self.seen("tok-custom")
        self.assertEqual(result.stdout, "rc=0\nsame\n", result.stderr)
        self.assertEqual(result.stderr, "")

    def test_a_token_already_set_wins(self):
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        self.assertEqual(self.seen("tok-own", CLAUDE_CODE_OAUTH_TOKEN="tok-own").stdout, "rc=0\nsame\n")
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\nexport CLAUDE_CODE_OAUTH_TOKEN=tok-file\n")
        self.assertEqual(self.seen("tok-file").stdout, "rc=0\nsame\n")

    def test_an_empty_token_takes_the_custom_one(self):
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        self.assertEqual(self.seen("tok-custom", CLAUDE_CODE_OAUTH_TOKEN="").stdout, "rc=0\nsame\n")

    def test_no_custom_token_exports_nothing(self):
        self.env_sh("export OTHER=1\n")
        self.assertEqual(self.seen("").stdout, "rc=0\nunset\n")
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=\n")
        self.assertEqual(self.seen("").stdout, "rc=0\nunset\n")

    def test_no_env_sh_still_maps_an_exported_custom_token(self):
        self.assertEqual(self.seen("tok-x", CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="tok-x").stdout, "rc=0\nsame\n")
        self.assertEqual(self.seen("").stdout, "rc=0\nunset\n")

    def test_it_runs_under_set_e(self):
        self.env_sh("export OTHER=1\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        self.assertEqual(shell("set -e; st_shell_env; echo after", env).stdout, "after\n")

    def test_a_syntax_error_in_env_sh_is_named_and_skipped(self):
        # sd:9652: a half-written env.sh ended the cron run inside the dot,
        # so the FAILED line went nowhere. It must be skipped and named.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\nif then fi (\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        result = shell("set -e; st_shell_env; echo after rc=$?", env)
        self.assertEqual(result.stdout, "after rc=0\n")
        self.assertIn(".config/shell/env.sh", result.stderr)
        self.assertNotIn("tok-custom", result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)

    def test_a_save_between_the_check_and_the_read_cannot_end_the_shell(self):
        # sd:9652 review: the check and the dot read env.sh apart, so a
        # save in between handed the dot a broken file. A fake sh runs
        # the real check, then rewrites env.sh as an in-place save does.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "sh"
        fake.write_text('#!/bin/sh\n/bin/sh "$@"; rc=$?\n'
                        'printf "if then fi (\\n" > "$HOME/.config/shell/env.sh"\n'
                        'exit $rc\n')
        fake.chmod(0o755)
        env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(self.home)}
        result = shell('set -e; st_shell_env; echo "after $CLAUDE_CODE_OAUTH_TOKEN"', env)
        self.assertEqual(result.stdout, "after tok-custom\n", result.stderr)

    def test_a_return_in_env_sh_ends_only_env_sh(self):
        # sd:9652 review: under eval, a `return` in env.sh returned from
        # st_shell_env itself and skipped the mapping, the cleanup and
        # the xtrace restore. A load-once guard returns early too.
        script = ('set -x; st_shell_env; set +x; echo "tok=$CLAUDE_CODE_OAUTH_TOKEN"; '
                  'echo "text=${_st_text-unset}"; echo "path=${_st_shenv-unset}"')
        cases = (
            ("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\nreturn 0\necho never\n", {}),
            ('[ -n "${__SHELL_ENV_LOADED:-}" ] && return\n'
             "export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-other\n",
             {"__SHELL_ENV_LOADED": "1", "CUSTOM_CLAUDE_CODE_OAUTH_TOKEN": "tok-custom"}),
        )
        for text, extra in cases:
            self.env_sh(text)
            env = {"PATH": os.environ["PATH"], "HOME": str(self.home), **extra}
            result = shell(f"{script}; echo rc=$?", env)
            self.assertEqual(result.stdout,
                             "tok=tok-custom\ntext=unset\npath=unset\nrc=0\n", result.stderr)
            # xtrace stays off after a load (sd:13891): the caller's
            # `set +x` is not traced, and the note says why.
            self.assertNotIn("+ set +x", result.stderr.splitlines())
            self.assertIn("config.sh: xtrace off:", result.stderr)
            self.assertNotIn("never", result.stdout)

    def test_a_failing_line_in_env_sh_cannot_end_a_set_e_caller(self):
        # sd:9652 review: a failing command or a false last test in
        # env.sh ended a `set -e` cron runner with nothing said; so did
        # an unset name under `set -u`. The caller's flags come back.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\nfalse\n"
                    'echo "$ST_TEST_UNSET_NAME"\n'
                    '[ -d "$HOME/missing" ] && export PATH="$HOME/missing:$PATH"\n')
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        result = shell('set -eu; st_shell_env; echo "after $CLAUDE_CODE_OAUTH_TOKEN $-"', env)
        self.assertRegex(result.stdout, r"^after tok-custom \S*e\S*\n$", result.stderr)
        self.assertIn("u", result.stdout.split()[-1])

    def test_env_sh_finds_its_own_folder_through_bash_source(self):
        # sd:9652 review: under eval, BASH_SOURCE named the loader, so
        # env.sh could not dot a file beside itself. bash sets it; dash
        # has none, so this runs under bash.
        self.env_sh('. "${BASH_SOURCE%/*}/extra.sh"\n')
        (self.home / ".config/shell/extra.sh").write_text(
            "export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        result = subprocess.run(
            ["bash", "-c", f'. "{LIB}/config.sh"; set -e; st_shell_env; '
                           'echo "after $CLAUDE_CODE_OAUTH_TOKEN"; ls -A "$HOME/.config/shell"'],
            env=env, capture_output=True, text=True, check=False)
        # The private copy is gone after the read.
        self.assertEqual(result.stdout, "after tok-custom\nenv.sh\nextra.sh\n", result.stderr)

    def test_an_env_sh_that_cannot_be_copied_is_named_and_skipped(self):
        # sd:9652 review: a failed copy left an empty copy that passed
        # sh -n, so the run went on with no settings and no word why.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        path = self.home / ".config/shell/env.sh"
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        result = shell('set -e; st_shell_env; echo "after ${CLAUDE_CODE_OAUTH_TOKEN-unset}"', env)
        self.assertEqual(result.stdout, "after unset\n", result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(".config/shell/env.sh", result.stderr)
        self.assertEqual(sorted(os.listdir(path.parent)), ["env.sh"])

    def test_a_read_only_folder_still_loads_env_sh_from_a_copy(self):
        # sd:9652 review: a readable env.sh in a read-only folder loaded
        # before the copy step; skipping it lost every export. The copy
        # goes to TMPDIR instead, so a save after the check (a fake sh
        # runs the real check, then rewrites env.sh) still cannot reach
        # the shell, and no copy is left behind.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        folder = self.home / ".config/shell"
        tmp = self.home / "tmp"
        tmp.mkdir()
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "sh"
        fake.write_text('#!/bin/sh\n/bin/sh "$@"; rc=$?\n'
                        'printf "if then fi (\\n" > "$HOME/.config/shell/env.sh"\n'
                        'exit $rc\n')
        fake.chmod(0o755)
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(self.home),
               "TMPDIR": str(tmp)}
        result = shell('set -e; st_shell_env; echo "after ${CLAUDE_CODE_OAUTH_TOKEN-unset}"', env)
        self.assertEqual(result.stdout, "after tok-custom\n", result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(os.listdir(tmp), [])

    def test_xtrace_never_prints_a_value(self):
        # sd:9652: a caller's set -x, or one env.sh turns on, must not
        # trace the token. After a load xtrace stays off (sd:13891).
        for text in ("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n",
                     "set -x\nexport CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n"):
            self.env_sh(text)
            env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
            result = shell('set -x; st_shell_env; case $- in *x*) echo on ;; esac', env)
            self.assertNotIn("tok-custom", result.stderr)
            self.assertEqual(result.stdout, "")
            result = shell('st_shell_env; case $- in *x*) echo on ;; esac', env)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("tok-custom", result.stderr)

    def test_a_caller_set_x_traces_no_token_after_the_load(self):
        # sd:13891: the restore after the dot turned xtrace back on, so
        # the next command that expanded the token printed it.
        self.env_sh("CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-secret\nexport CUSTOM_CLAUDE_CODE_OAUTH_TOKEN\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "WANT": "tok-secret"}
        result = shell("set -x; st_shell_env; case $- in *x*) echo on ;; *) echo off ;; esac; "
                       f": \"Bearer $CLAUDE_CODE_OAUTH_TOKEN\"; sh -c '{self.SEEN}'", env)
        self.assertNotIn("tok-secret", result.stderr)
        self.assertEqual(result.stdout, "off\nsame\n", result.stderr)
        self.assertIn("config.sh: xtrace off:", result.stderr)

    def test_a_caller_set_x_comes_back_when_no_env_sh_loaded(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        result = shell("set -x; st_shell_env; case $- in *x*) echo on ;; esac", env)
        self.assertEqual(result.stdout, "on\n", result.stderr)
        self.assertNotIn("xtrace off", result.stderr)
        # A file that fails the check loads nothing: xtrace comes back.
        self.env_sh("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\nif then fi (\n")
        result = shell("set -x; st_shell_env; case $- in *x*) echo on ;; esac", env)
        self.assertEqual(result.stdout, "on\n", result.stderr)


#: `<environ>.get(X) or <file values>.get(X)`, the same name on both sides: an
#: exported empty value is falsy, so the file wins where the shell keeps it.
HAND_ROLLED = re.compile(r'\.get\(\s*("[A-Za-z_]\w*"|[A-Za-z_]\w*)(?=[\s,)])[^()]*\)\s*or\s*'
                         r'(?!(?:os\.)?environ\b)[\w.]+(?:\([^()]*\))?\.get\(\s*\1(?=[\s,)])')


# Fakes for the secret reader (sd:11312). `op read [--no-newline] op://v/i/f`
# prints FAKE_OP/<v>/<i>/<f>; `security find-generic-password -s S -w` prints
# FAKE_KC/<S with / as _>, exit 44 (errSecItemNotFound) when absent. Each
# call is logged by name, with sa=1 when OP_SERVICE_ACCOUNT_TOKEN is set;
# no value is ever logged.
FAKE_OP = r"""#!/bin/sh
[ "$1" = read ] || exit 64
shift
[ "$1" = --no-newline ] && shift
echo "op read $1 sa=${OP_SERVICE_ACCOUNT_TOKEN:+1}" >> "$FAKE_LOG"
path="$FAKE_OP/${1#op://}"
[ -f "$path" ] || { echo '[ERROR] no such item' >&2; exit 1; }
cat "$path"
"""
FAKE_SECURITY = r"""#!/bin/sh
[ "$1" = find-generic-password ] || exit 64
service=
while [ $# -gt 0 ]; do
  case "$1" in -s) service=$2; shift ;; esac
  shift
done
echo "security $service" >> "$FAKE_LOG"
file="$FAKE_KC/$(printf '%s' "$service" | tr / _)"
[ -f "$file" ] || exit 44
cat "$file"
"""


class Secrets(unittest.TestCase):
    """`VAR=@secret:<name>` in a tool's .env resolves through one reader
    (sd:11312): 1Password by default, the Keychain per name."""

    VALUE = "s3cr3t-value-for-tests"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.conf = root / "c"
        (self.conf / "secrets").mkdir(parents=True)
        (self.conf / "tool").mkdir()
        bin_ = root / "bin"
        bin_.mkdir()
        for name, text in (("op", FAKE_OP), ("security", FAKE_SECURITY)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.op = root / "op"
        self.kc = root / "kc"
        self.kc.mkdir()
        self.log = root / "log"
        self.log.touch()
        self.envv = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(root),
                     "SYSTEM_TOOLS_CONFIG": str(self.conf), "FAKE_OP": str(self.op),
                     "FAKE_KC": str(self.kc), "FAKE_LOG": str(self.log),
                     "OP_SERVICE_ACCOUNT_TOKEN": "sa-token"}

    def registry(self, text):
        (self.conf / "secrets/secrets.list").write_text(text)

    def store_op(self, ref, value):
        path = self.op / ref.removeprefix("op://")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n")

    def dotenv(self, text):
        (self.conf / "tool/.env").write_text(text)

    def test_a_reference_resolves_through_1password_by_default(self):
        self.store_op("op://system-tools/example-token/credential", self.VALUE)
        self.dotenv("TOKEN=@secret:example-token\nPLAIN=1\n")
        done = shell('st_source_env tool && printf "%s|%s" "$TOKEN" "$PLAIN"', self.envv)
        self.assertEqual((done.returncode, done.stdout), (0, f"{self.VALUE}|1"), done.stderr)
        self.assertEqual(stc.read_env("tool", self.envv), {"TOKEN": self.VALUE, "PLAIN": "1"})

    def test_the_registry_names_the_item_and_may_pick_the_keychain(self):
        self.registry("# name ref used-by scope rotate-by\n"
                      "op-token op://vault/item/field tool personal -\n"
                      "kc-token keychain:system-tools/kc-token tool work 2099-01-01\n")
        self.store_op("op://vault/item/field", "from-op")
        (self.kc / "system-tools_kc-token").write_text("from-kc")
        self.dotenv("A=@secret:op-token\nB=@secret:kc-token\n")
        done = shell('st_source_env tool && printf "%s|%s" "$A" "$B"', self.envv)
        self.assertEqual(done.stdout, "from-op|from-kc", done.stderr)
        self.assertEqual(shell("st_secret kc-token", self.envv).stdout, "from-kc")

    def test_the_backend_setting_moves_unlisted_names_to_the_keychain(self):
        (self.conf / "shared.env").write_text("SECRETS_BACKEND=keychain\n")
        (self.kc / "system-tools_example-token").write_text(self.VALUE)
        self.dotenv("TOKEN=@secret:example-token\n")
        self.assertEqual(stc.read_env("tool", self.envv), {"TOKEN": self.VALUE})

    def test_a_missing_item_fails_naming_the_variable_and_both_remedies(self):
        self.dotenv("TOKEN=@secret:example-token\n")
        done = shell('st_source_env tool; echo "rc=$? token=${TOKEN-unset}"', self.envv)
        self.assertIn("rc=1 token=unset", done.stdout)
        self.assertIn("TOKEN", done.stderr)
        self.assertIn("Export TOKEN", done.stderr)
        self.assertIn("op://system-tools/example-token/credential", done.stderr)
        self.assertIn(str(self.conf / "secrets/secrets.list"), done.stderr)
        with self.assertRaises(stc.SecretError) as caught:
            stc.read_env("tool", self.envv)
        self.assertIn("Export TOKEN", str(caught.exception))

    def test_an_exported_value_still_wins(self):
        self.dotenv("TOKEN=@secret:example-token\n")
        done = shell('st_source_env tool && printf "%s" "$TOKEN"', {**self.envv, "TOKEN": "mine"})
        self.assertEqual(done.stdout, "mine")
        self.assertEqual(self.log.read_text(), "")

    def test_python_lets_an_exported_value_win_before_any_read(self):
        # Review: read_env resolved a saved ref before the export was
        # looked at, so an export could not stand in for a missing item.
        self.dotenv("TOKEN=@secret:example-token\nEMPTY=@secret:other-token\n")
        env = {**self.envv, "TOKEN": "mine", "EMPTY": ""}
        self.assertEqual(stc.read_env("tool", env), {"TOKEN": "mine", "EMPTY": ""})
        self.assertEqual(self.log.read_text(), "")
        saved = stc.read_env("tool", env)
        self.assertEqual([stc.setting(n, saved, env) for n in ("TOKEN", "EMPTY")], ["mine", ""])

    def test_no_value_or_service_token_reaches_a_callers_trace(self):
        # Review: st_secret ran its reads with the caller's xtrace on, so
        # `sh -x` printed the value and the service account token.
        self.store_op("op://system-tools/example-token/credential", self.VALUE)
        self.registry("kc-token keychain:system-tools/kc-token tool work -\n")
        (self.kc / "system-tools_kc-token").write_text("kc-value-for-tests")
        (self.kc / "system-tools_op-service-account").write_text("sa-from-keychain")
        env = {k: v for k, v in self.envv.items() if k != "OP_SERVICE_ACCOUNT_TOKEN"}
        script = (f'. "{LIB}/config.sh"; set -x; st_secret example-token >/dev/null; '
                  'st_secret kc-token >/dev/null; st_secret gone-token >/dev/null; echo traced')
        done = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL)
        self.assertIn("echo traced", done.stderr)  # the caller's trace came back
        for text in (self.VALUE, "kc-value-for-tests", "sa-from-keychain"):
            self.assertNotIn(text, done.stderr)
        self.assertIn("op read op://system-tools/example-token/credential sa=1", self.log.read_text())
        entry = LIB.parent / "local-secrets/secrets.sh"
        done = subprocess.run(["/bin/sh", "-x", str(entry), "get", "example-token"], env=env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout, self.VALUE)
        for text in (self.VALUE, "sa-from-keychain"):
            self.assertNotIn(text, done.stderr)

    def test_a_name_that_is_no_name_is_refused(self):
        for name in ("../x", "a b", "", "a\nb", "ünï"):
            with self.subTest(name=name):
                done = shell('st_secret "$N"', {**self.envv, "N": name})
                self.assertEqual(done.returncode, 2)
                self.assertEqual(self.log.read_text(), "")

    def test_an_unattended_read_takes_the_service_account_from_the_keychain(self):
        self.store_op("op://system-tools/example-token/credential", self.VALUE)
        env = {k: v for k, v in self.envv.items() if k != "OP_SERVICE_ACCOUNT_TOKEN"}
        done = subprocess.run(["/bin/sh", "-c", f'. "{LIB}/config.sh"; st_secret example-token'],
                              env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 1)
        self.assertIn("system-tools/op-service-account", done.stderr)
        self.assertNotIn("op read", self.log.read_text())
        (self.kc / "system-tools_op-service-account").write_text("sa-token")
        done = subprocess.run(["/bin/sh", "-c", f'. "{LIB}/config.sh"; st_secret example-token'],
                              env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.stdout, self.VALUE, done.stderr)
        self.assertIn("op read op://system-tools/example-token/credential sa=1", self.log.read_text())

    def test_no_value_reaches_a_trace(self):
        self.store_op("op://system-tools/example-token/credential", self.VALUE)
        self.dotenv("TOKEN=@secret:example-token\n")
        done = shell("set -x; st_source_env tool; set +x", self.envv)
        self.assertNotIn(self.VALUE, done.stderr)


class PythonReaders(unittest.TestCase):
    """The Python readers keep st_source_env's rule (sd:3964)."""

    def test_an_exported_value_wins_an_empty_one_too(self):
        saved = {"A": "file", "B": "file"}
        env = {"A": "", "C": "shell"}
        self.assertEqual([stc.setting(name, saved, env) for name in "ABCD"], ["", "file", "shell", None])

    def test_no_tracked_python_reader_lets_the_file_win(self):
        files = subprocess.run(["git", "ls-files", "-z", "*.py", ":(exclude)tests", ":(exclude)*/tests/*"],
                               cwd=LIB.parent, capture_output=True, text=True, check=True).stdout.split("\0")
        hits = []
        for name in filter(None, files):
            text = (LIB.parent / name).read_text(encoding="utf-8", errors="replace")
            hits += [f"{name}:{text.count(chr(10), 0, m.start()) + 1}: {m.group(0)}" for m in HAND_ROLLED.finditer(text)]
        self.assertEqual(hits, [], "read the value with system_tools_config.setting")

    def test_the_guard_sees_each_shape_it_names(self):
        for line in ('env.get("X") or saved.get("X")', "environ.get(name) or saved.get(name) or ''",
                     'os.environ.get("X")\n    or system_tools_config.read_env(TOOL).get("X")'):
            self.assertRegex(line, HAND_ROLLED)
        for line in ('env.get("X") or env.get("Y")', 'environ.get("X") or os.environ.get("X")'):
            self.assertNotRegex(line, HAND_ROLLED)


if __name__ == "__main__":
    unittest.main()
