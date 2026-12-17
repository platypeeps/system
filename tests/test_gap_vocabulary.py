"""The system's protection gap ids are the pack's, read from the pinned pack (sd:1372).

The pack owns the gap vocabulary: `sd-status` emits the ids, and the
pack's `sd_workflow_files` module (`sd_lib` before pack 9e9fb21a4)
accepts them as `ACKNOWLEDGEABLE_GAPS`. `GAP_IDS` in the
pack's `lib/sd_db/protection.py`, which the nightly collector writes, restates
them. Nothing held them together, so an id added on one side only failed
nothing. The dashboard's `GAPS` columns, checked here too until pack sd:5987
moved the dashboard to the pack, are the pack's to check.

The pack side is enumerated, not restated: the test reads the pack copy that
`tests/check.sh` fetches into `.ci/pack` at the SHA in `.sd-pack-rev`, or the
one `SD_ACCEPTANCE_PACK` names. A missing or off-pin copy fails loudly; a skip
would fail the check anyway, and it would hide the one comparison this exists
for. `unprotected` is the system's status column, not a gap cell, as the pack's
half of this binding (its `GapVocabularyTests`, landed in pack PR #1305)
also reads it.

Stdlib only, read with `ast` so nothing is imported: this runs in the
`tests/ci-native.sh` preflight, before the virtualenv exists.
`python3 tests/test_gap_vocabulary.py` from the repository root runs it once
`.ci/pack` holds the pin, which any `make test SUITE=<name>` fetches.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
#: The gap the system reports as a status, never as a column of its own.
STATUS_GAP = "unprotected"


def assigned(path: pathlib.Path, name: str) -> object:
    """The literal a module assigns to `name` at its top level."""
    for node in ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name
                                                for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path} assigns no {name} at its top level")


def pinned_pack() -> pathlib.Path:
    """The pack copy at the pin, or an AssertionError that says how to get one."""
    pin = (ROOT / ".sd-pack-rev").read_text(encoding="utf-8").strip()
    pack = pathlib.Path(os.environ.get("SD_ACCEPTANCE_PACK") or ROOT / ".ci" / "pack")
    remedy = ("run `make test SUITE=<any suite>` or `make check`, which fetch the pack at the pin into .ci/pack "
              "and run this in the preflight, or set SD_ACCEPTANCE_PACK")
    try:
        head = (pack / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    except OSError as error:
        raise AssertionError(f"no pinned pack copy at {pack} ({error.strerror}): {remedy}") from None
    if head != pin:
        raise AssertionError(f"{pack} is at {head}, not the pin {pin} in .sd-pack-rev: {remedy}")
    return pack


#: Where the pack assigns ACKNOWLEDGEABLE_GAPS, newest layout first:
#: sd_workflow_files since pack 9e9fb21a4 (sd:14556), sd_lib in
#: lib/sd_pack since pack sd:11310, sd_lib in bin/ before.
GAP_MODULES = ("lib/sd_pack/sd_workflow_files.py", "lib/sd_pack/sd_lib.py", "bin/sd_lib.py")


def sd_lib(pack: pathlib.Path) -> pathlib.Path:
    """The pack module that assigns ACKNOWLEDGEABLE_GAPS at its top level."""
    found = [pack / where for where in GAP_MODULES if (pack / where).is_file()]
    if not found:
        raise AssertionError(f"{pack} holds no sd_lib.py in lib/sd_pack or bin")
    for path in found:
        try:
            assigned(path, "ACKNOWLEDGEABLE_GAPS")
        except AssertionError:
            continue
        return path
    raise AssertionError(f"{pack} assigns no ACKNOWLEDGEABLE_GAPS in {', '.join(GAP_MODULES)}")


class GapVocabulary(unittest.TestCase):
    def one_side_only(self, ours: set[str], where: str) -> None:
        pack = set(assigned(sd_lib(pinned_pack()), "ACKNOWLEDGEABLE_GAPS")) - {STATUS_GAP}
        self.assertEqual((sorted(pack - ours), sorted(ours - pack)), ([], []),
                         f"(pack only, {where} only) gap ids: the pack's ACKNOWLEDGEABLE_GAPS owns them")

    def test_the_collector_s_gap_ids_are_the_pack_s(self) -> None:
        self.one_side_only(set(assigned(pinned_pack() / "lib" / "sd_db" / "protection.py", "GAP_IDS")), "sd_db.protection.GAP_IDS")


class SdLibPath(unittest.TestCase):
    def test_a_pack_with_sd_lib_in_lib_sd_pack_only_is_read_there(self) -> None:
        """sd:13828: pack sd:11310 moves sd_lib to lib/sd_pack; bin/ has none."""
        with tempfile.TemporaryDirectory() as tmp:
            pack = pathlib.Path(tmp)
            (pack / "bin").mkdir()
            for where, name, value in (("lib/sd_pack/sd_lib.py", "ACKNOWLEDGEABLE_GAPS", ("example", STATUS_GAP)),
                                       ("lib/sd_db/protection.py", "GAP_IDS", ("example",))):
                (pack / where).parent.mkdir(parents=True, exist_ok=True)
                (pack / where).write_text(f"{name} = {value!r}\n", encoding="utf-8")
            result = unittest.TestResult()
            with mock.patch(f"{__name__}.pinned_pack", return_value=pack):
                GapVocabulary("test_the_collector_s_gap_ids_are_the_pack_s").run(result)
            self.assertEqual(([], []), (result.errors, result.failures))

    def test_a_pack_whose_gaps_moved_to_sd_workflow_files_is_read_there(self) -> None:
        """sd:14556: pack 9e9fb21a4 moves ACKNOWLEDGEABLE_GAPS out of sd_lib;
        sd_lib only imports it from sd_workflow_files."""
        with tempfile.TemporaryDirectory() as tmp:
            pack = pathlib.Path(tmp)
            for where, text in (("lib/sd_pack/sd_lib.py", "from sd_workflow_files import ACKNOWLEDGEABLE_GAPS\n"),
                                ("lib/sd_pack/sd_workflow_files.py",
                                 f"ACKNOWLEDGEABLE_GAPS = {('example', STATUS_GAP)!r}\n"),
                                ("lib/sd_db/protection.py", "GAP_IDS = ('example',)\n")):
                (pack / where).parent.mkdir(parents=True, exist_ok=True)
                (pack / where).write_text(text, encoding="utf-8")
            result = unittest.TestResult()
            with mock.patch(f"{__name__}.pinned_pack", return_value=pack):
                GapVocabulary("test_the_collector_s_gap_ids_are_the_pack_s").run(result)
            self.assertEqual(([], []), (result.errors, result.failures))

    def test_a_pack_with_no_sd_lib_fails_naming_both_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(AssertionError) as caught:
            sd_lib(pathlib.Path(tmp))
        self.assertIn("lib/sd_pack or bin", str(caught.exception))


class PinnedPack(unittest.TestCase):
    def test_a_missing_copy_fails_naming_the_one_suite_command(self) -> None:
        # A4 F12, sd:3555: a hand run without .ci/pack fails rather than read
        # the live pack (sd:3534); the message names the command that fetches the pin.
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"SD_ACCEPTANCE_PACK": empty}):
            with self.assertRaises(AssertionError) as caught:
                pinned_pack()
        self.assertIn("make test SUITE=", str(caught.exception))


#: A test module that reads the pack from SD_PACK_ROOT, or from the home
#: checkout when it is unset, tests the operator's live pack on a hand run.
LIVE_PACK = re.compile(r"""environ\.get\(\s*["']SD_PACK_ROOT["']|Path\.home\(\)\s*/\s*["']repos/""")


class NoLivePack(unittest.TestCase):
    def test_no_test_module_falls_back_to_the_live_pack(self) -> None:
        # sd:11317: a test takes SD_ACCEPTANCE_PACK, else <repo>/.ci/pack.
        files = subprocess.run(["git", "ls-files", "-z", "--", "tests/*.py", "*/tests/*.py"],
                               cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
        hits = [f"{name}:{number}" for name in files
                if name and "/fixtures/" not in name and name != "tests/test_gap_vocabulary.py"
                for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1)
                if LIVE_PACK.search(line)]
        self.assertEqual(hits, [], "use os.environ.get('SD_ACCEPTANCE_PACK') or <repo>/.ci/pack")


#: A `<tool>.sh` case arm for the `test` subcommand.
TEST_ARM = re.compile(r"^\s*test\)", re.MULTILINE)


class HandRunsTakeThePin(unittest.TestCase):
    """sd:11317: a hand run of a suite that reads the pinned pack fetches it.

    `<tool>.sh test` with SD_ACCEPTANCE_PACK unset hands off to `make test
    SUITE=<tool>`, which fetches `.ci/pack` at the pin; a folder with no
    such entrypoint names that command in its docstring instead. The gate
    always sets SD_ACCEPTANCE_PACK, so the handoff never recurses."""

    def readers(self) -> dict[pathlib.Path, list[pathlib.Path]]:
        files = subprocess.run(["git", "ls-files", "-z", "--", "*/tests/*.py"],
                               cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
        found: dict[pathlib.Path, list[pathlib.Path]] = {}
        for name in files:
            if name and not name.startswith("tests/") \
                    and "SD_ACCEPTANCE_PACK" in (ROOT / name).read_text(encoding="utf-8"):
                found.setdefault(ROOT / name.split("/", 1)[0], []).append(ROOT / name)
        return found

    def test_every_suite_that_reads_the_pin_routes_a_hand_run_to_make_test(self) -> None:
        suites = (ROOT / "tests" / "ci-native.sh").read_text(encoding="utf-8")
        readers = self.readers()
        self.assertIn(ROOT / "local-home-prep", readers)
        for folder, modules in sorted(readers.items()):
            suite = folder.name.removeprefix("local-")
            entry = folder / f"{suite}.sh"
            with self.subTest(folder=folder.name):
                self.assertRegex(suites, rf"(?m)^\s*run_suite {re.escape(suite)}(-[1-9])? ")
                if entry.is_file() and TEST_ARM.search(entry.read_text(encoding="utf-8")):
                    self.assertEqual(self.hand_run(entry), ["-C", str(ROOT), "test", f"SUITE={suite}"])
                    # make test runs the whole suite: an option it would
                    # drop (a filter, -f) is refused, not silently lost.
                    refused = self.hand_run(entry, "-k", "one case", rc=2)
                    self.assertEqual(refused[0], [])
                    self.assertIn(f"make test SUITE={suite}", refused[1])
                    # It names no variable to set by hand: a retry with
                    # SD_ACCEPTANCE_PACK alone is not the gate's run.
                    self.assertNotIn("SD_ACCEPTANCE_PACK", refused[1])
                    self.pack_set_run_reads_only_the_pin(entry)
                else:
                    for module in modules:
                        self.assertIn("make test SUITE=", ast.get_docstring(
                            ast.parse(module.read_text(encoding="utf-8"))) or "", module)

    def test_a_test_script_override_runs_unittest_against_the_fetched_pin(self) -> None:
        """A *_TEST_SCRIPT override aims a suite at old code; make test runs
        under `env -i` and would drop it, so the suite would pass against
        the current script. With one set, the hand run fetches the pin
        (`make pack`) and runs unittest itself, keeping the override and
        every argument. Each override a suite reads is tried on its own
        entrypoint; a suite that reads none tries an example name."""
        named: set[str] = set()
        for folder in sorted(self.readers()):
            suite = folder.name.removeprefix("local-")
            entry = folder / f"{suite}.sh"
            if not (entry.is_file() and TEST_ARM.search(entry.read_text(encoding="utf-8"))):
                continue
            own = sorted({name for module in (folder / "tests").glob("*.py")
                          for name in re.findall(r"""["']([A-Z0-9_]+_TEST_SCRIPT)["']""",
                                                 module.read_text(encoding="utf-8"))})
            named.update(own)
            for name in own or ["EXAMPLE_TEST_SCRIPT"]:
                with self.subTest(folder=folder.name, override=name):
                    make, seen = self.override_run(entry, name)
                    self.assertEqual(make, ["-C", str(ROOT), "pack"])
                    self.assertEqual(seen[:2], [str(ROOT / ".ci/pack"), "/old/script.sh"])
                    self.assertEqual(seen[-2:], ["-k", "one case"])
        # local-health-check left this list with sd:13552: its one test that read the pinned pack built the
        # Jev metering ledger, and went with the Jev glue.
        self.assertLessEqual({"REPO_SYNC_TEST_SCRIPT", "CRON_JOBS_TEST_SCRIPT",
                              "PROFILE_AUTOCAPTURE_TEST_SCRIPT"}, named)

    def override_run(self, entry: pathlib.Path, name: str) -> tuple[list[str], list[str]]:
        """`<entry> test -k 'one case'` with `name` set and the pack unset:
        the words make got, and what python saw (the pack, the override,
        then its arguments)."""
        with tempfile.TemporaryDirectory() as tmp:
            stubs, log, seen = pathlib.Path(tmp) / "bin", pathlib.Path(tmp) / "make.args", pathlib.Path(tmp) / "seen"
            stubs.mkdir()
            for stub, body in (("make", f'printf "%s\\n" "$@" > "{log}"\n'),
                               ("python3", f'printf "%s\\n" "$SD_ACCEPTANCE_PACK" "${name}" "$@" > "{seen}"\n')):
                (stubs / stub).write_text(f"#!/bin/sh\n{body}exit 0\n", encoding="utf-8")
                (stubs / stub).chmod(0o755)
            env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": tmp, "PYTHON": str(stubs / "python3"),
                   "SYSTEM_TOOLS_CONFIG": f"{tmp}/config", name: "/old/script.sh"}
            run = subprocess.run(["sh", str(entry), "test", "-k", "one case"], env=env, cwd=tmp,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            make = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
            if len(make) > 1:
                make[1] = str(pathlib.Path(make[1]).resolve())
            ran = seen.read_text(encoding="utf-8").splitlines() if seen.is_file() else []
            if ran and ran[0]:
                ran[0] = str(pathlib.Path(ran[0]).resolve())
            return make, ran

    def test_a_documented_test_route_fetches_the_pin(self) -> None:
        """A README or test docstring in a folder whose suite reads the pin
        names a route that fetches it: the tool's `test` verb or `make test
        SUITE=`. A bare `python3 -m unittest` or `python3 tests/x.py` reads
        a `.ci/pack` a fresh worktree does not have yet."""
        direct = re.compile(r"-m unittest|\bpython3?(\.\d+)? +\S*tests/\S+\.py")
        found = []
        for folder, modules in sorted(self.readers().items()):
            texts = [(module, ast.get_docstring(ast.parse(module.read_text(encoding="utf-8"))) or "")
                     for module in modules]
            if (folder / "README.md").is_file():
                texts.append((folder / "README.md", (folder / "README.md").read_text(encoding="utf-8")))
            found += [f"{path.relative_to(ROOT)}: {line.strip()}" for path, text in texts
                      for line in text.splitlines() if direct.search(line)]
        self.assertEqual(found, [], "name `make test SUITE=<suite>` or the tool's `test` verb")

    def pack_set_run_reads_only_the_pin(self, entry: pathlib.Path) -> None:
        """SD_ACCEPTANCE_PACK set by hand, SD_PACK_ROOT and PYTHONPATH still
        naming a live pack: the suite and its children get the pin on both."""
        with tempfile.TemporaryDirectory() as tmp:
            stubs, seen = pathlib.Path(tmp) / "bin", pathlib.Path(tmp) / "seen"
            stubs.mkdir()
            (stubs / "python3").write_text(
                f'#!/bin/sh\nprintf "%s\\n" "$SD_PACK_ROOT" "$PYTHONPATH" > "{seen}"\n', encoding="utf-8")
            (stubs / "python3").chmod(0o755)
            pin, live = f"{tmp}/pin", f"{tmp}/live"
            env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": tmp, "PYTHON": str(stubs / "python3"),
                   "SYSTEM_TOOLS_CONFIG": f"{tmp}/config", "SD_ACCEPTANCE_PACK": pin,
                   "SD_PACK_ROOT": live, "PYTHONPATH": f"{live}/lib"}
            run = subprocess.run(["sh", str(entry), "test", "-k", "one case"], env=env, cwd=tmp,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(seen.read_text(encoding="utf-8").splitlines(), [pin, f"{pin}/lib:{live}/lib"])

    def hand_run(self, entry: pathlib.Path, *args: str, rc: int = 0):
        """The arguments `make` got from `<entry> test -v`, the pack unset;
        with `args` instead of -v, those arguments (none if make never ran)
        and stderr, the run having exited `rc`."""
        with tempfile.TemporaryDirectory() as tmp:
            stubs, log = pathlib.Path(tmp) / "bin", pathlib.Path(tmp) / "make.args"
            stubs.mkdir()
            # make records its words; python only says it ran, so a suite
            # that did not hand off fails fast here instead of running.
            for name, body in (("make", f'printf "%s\\n" "$@" > "{log}"\n'),
                               ("python3", 'echo "ran python3 $*" >&2\n')):
                (stubs / name).write_text(f"#!/bin/sh\n{body}exit 0\n", encoding="utf-8")
                (stubs / name).chmod(0o755)
            env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": tmp, "PYTHON": str(stubs / "python3"),
                   "SYSTEM_TOOLS_CONFIG": str(pathlib.Path(tmp) / "config")}
            run = subprocess.run(["sh", str(entry), "test", *(args or ["-v"])], env=env, cwd=tmp,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, rc, run.stderr)
            if args:
                return (log.read_text(encoding="utf-8").splitlines() if log.is_file() else []), run.stderr
            if not log.is_file():
                self.fail(f"{entry.name} test ran without make: {run.stderr.strip()}")
            words = log.read_text(encoding="utf-8").splitlines()
        if len(words) > 1:
            words[1] = str(pathlib.Path(words[1]).resolve())
        return words


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1)
