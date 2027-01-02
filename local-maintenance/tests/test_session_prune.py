"""The AI session log prune's failure reaches the report (sd:16718).

Its exit was lost in a pipe to sed, so a prune that failed, or that could
not read a folder, left the same report as a night with nothing to prune.
"""

import shutil

from tests.test_report import FOLDER, Harness, _stub

KEY = "SD_REPORT_ATTENTION: maintenance on fixturehost: AI session logs: prune failed"


class SessionPruneTest(Harness):
    def pruner(self, body):
        _stub(self.tmp / "local-scan-for-secrets" / "scan-for-secrets.sh", body)

    def test_a_failed_pruner_is_a_finding_in_both_modes(self):
        self.pruner('echo "== prune"\necho "  could not delete a.jsonl: busy" >&2\nexit 1\n')
        for verb in ("check", "run"):
            with self.subTest(verb=verb):
                run = self.maintenance("# nothing to check\n", verb)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn("- AI session logs: prune failed (exit 1): could not delete a.jsonl: busy", run.stdout)
                self.assertNotIn("all checks clean", run.stdout)
        self.assertEqual(self.attention(run), [KEY])

    def test_a_prune_that_failed_in_part_reports_both_halves(self):
        self.pruner('echo "  pruned 2 file(s), 8K"\necho "  could not delete a.jsonl: busy" >&2\nexit 1\n')
        run = self.maintenance("# nothing to check\n")
        self.assertIn("- AI session logs: pruned 2 file(s), 8K", run.stdout)
        self.assertEqual(self.attention(run), [KEY])

    def test_a_clean_prune_is_no_finding(self):
        self.pruner('echo "  nothing past retention"\n')
        for verb in ("check", "run"):
            run = self.maintenance("# nothing to check\n", verb)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertNotIn("AI session logs", run.stdout)

    def test_an_unreadable_session_folder_reaches_the_report(self):
        shutil.copytree(FOLDER.parent / "local-scan-for-secrets", self.tmp / "local-scan-for-secrets",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        # The real script: its scratch roots are this fixture's, not the machine's (sd:16827).
        self.env["S4S_SCRATCH_ROOTS"] = str(self.tmp / "scratch")
        # The name holds a credential, which neither the log nor the report shows.
        token = "ghp_" + "Zq7" * 12
        shut = self.tmp / "home/.codex/sessions" / token
        shut.mkdir(parents=True)
        shut.chmod(0)
        self.addCleanup(shut.chmod, 0o755)
        for verb in ("check", "run"):
            with self.subTest(verb=verb):
                run = self.maintenance("# nothing to check\n", verb)
                self.assertIn("- AI session logs: prune failed (exit 1): could not read all of .codex/sessions: "
                              "Permission denied\n", run.stdout)
                self.assertNotIn(token, run.stdout + run.stderr)
