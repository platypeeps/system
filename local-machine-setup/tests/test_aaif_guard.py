"""aaif_guard.py keeps writes off the protected upstream namespaces (sd:13952).

A push is judged by the owner of the remote it goes to, matched exactly,
not by a checkout path that happens to name a protected org.
"""

import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest

GUARD = pathlib.Path(__file__).resolve().parent.parent / "aaif_guard.py"
DRIVE_ID = "1ExampleDriveId_example-test"


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.config = self.base / "config"
        (self.config / "machine-setup").mkdir(parents=True)
        # A checkout whose path names the org; its remote is the operator's own.
        self.own = self.checkout("repos/aaif/aaif-research",
                                 origin="https://github.com/operator/aaif-research.git")

    def checkout(self, rel, **remotes):
        path = self.base / rel
        path.mkdir(parents=True)
        git("init", "-q", cwd=path)
        for name, url in remotes.items():
            git("remote", "add", name, url, cwd=path)
        return path

    def run_guard(self, tool, args, cwd=None, raw=None):
        payload = raw if raw is not None else json.dumps(
            {"tool_name": tool, "tool_input": args, "cwd": str(cwd or self.base)})
        env = dict(os.environ, SYSTEM_TOOLS_CONFIG=str(self.config))
        result = subprocess.run([sys.executable, str(GUARD)], input=payload, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return "allow"
        return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]

    def bash(self, command, cwd=None):
        return self.run_guard("Bash", {"command": command}, cwd)


class Guard(Base):
    # --- the false positive -------------------------------------------------
    def test_a_path_naming_the_org_does_not_block_a_push_to_another_owner(self):
        self.assertEqual(self.bash(f"cd {self.own} && git push origin main"), "allow")
        self.assertEqual(self.bash(f"git -C {self.own} push"), "allow")
        self.assertEqual(self.bash("git push -u origin HEAD", cwd=self.own), "allow")
        self.assertEqual(self.bash("cd repos/aaif/aaif-research; git push"), "allow")

    def test_a_push_to_a_protected_owner_is_blocked(self):
        theirs = self.checkout("work/x", origin="git@github.com:aaif/project-proposals.git")
        self.assertEqual(self.bash(f"cd {theirs} && git push"), "deny")
        self.assertEqual(self.bash("git push origin main", cwd=theirs), "deny")
        self.assertEqual(self.bash(f"git -C {theirs} push origin main"), "deny")

    def test_the_named_remote_is_the_one_judged(self):
        fork = self.checkout("work/fork", origin="https://github.com/operator/spec.git",
                             upstream="https://github.com/modelcontextprotocol/spec.git")
        self.assertEqual(self.bash("git push origin main", cwd=fork), "allow")
        self.assertEqual(self.bash("git push upstream main", cwd=fork), "deny")

    def test_owners_match_exactly(self):
        near = self.checkout("work/near", origin="https://github.com/aaif-fork/x.git")
        self.assertEqual(self.bash("git push", cwd=near), "allow")
        goose = self.checkout("work/goose", origin="https://github.com/AAIF-Goose/x")
        self.assertEqual(self.bash("git push", cwd=goose), "deny")

    def test_a_remote_off_github_is_judged_by_its_owner_segment(self):
        alias = self.checkout("work/alias", origin="work-host:aaif/x.git")
        self.assertEqual(self.bash("git push", cwd=alias), "deny")
        mine = self.checkout("work/mine", origin="ssh://git.example.test/operator/aaif.git")
        self.assertEqual(self.bash("git push", cwd=mine), "allow")

    def test_a_url_argument_is_judged_by_its_owner(self):
        self.assertEqual(self.bash("git push https://github.com/aaif/x.git main", cwd=self.own), "deny")
        self.assertEqual(self.bash("git push https://github.com/operator/x.git main"), "allow")

    def test_a_branch_named_after_the_org_is_not_a_target(self):
        self.assertEqual(self.bash("git push origin aaif/feature", cwd=self.own), "allow")

    def test_an_unreadable_remote_falls_back_to_the_text_rule(self):
        self.assertEqual(self.bash("git push", cwd=self.base / "missing/aaif/x"), "allow")
        self.assertEqual(self.bash("git push https://example.test/repos/aaif/x"), "deny")
        self.assertEqual(self.bash(f"sh -c 'cd {self.own}/../../aaif/y && git push'"), "deny")

    # --- gh and curl --------------------------------------------------------
    def test_gh_targets_the_checkout_remotes_or_its_repo_flag(self):
        self.assertEqual(self.bash("gh pr create --fill", cwd=self.own), "allow")
        self.assertEqual(self.bash("gh pr create -R aaif/x --fill", cwd=self.own), "deny")
        self.assertEqual(self.bash("gh issue comment 3 --repo=a2aproject/x -b hi"), "deny")
        self.assertEqual(self.bash("gh pr merge 3 -R ghe.example.test/aaif/x"), "deny")
        self.assertEqual(self.bash("gh pr merge 3 -R operator/aaif", cwd=self.own), "allow")
        fork = self.checkout("work/fork2", origin="https://github.com/operator/spec.git",
                             upstream="https://github.com/modelcontextprotocol/spec.git")
        self.assertEqual(self.bash("gh pr create --fill", cwd=fork), "deny")

    def test_gh_api_and_curl_writes_name_the_owner_in_the_endpoint(self):
        self.assertEqual(self.bash("gh api repos/aaif/x/issues -X POST -f title=t"), "deny")
        self.assertEqual(self.bash("gh api repos/operator/aaif/issues -X POST"), "allow")
        self.assertEqual(self.bash(
            "curl -X POST https://api.github.com/repos/aaif/x/issues"), "deny")
        self.assertEqual(self.bash("curl -X POST https://example.test/aaif/hook"), "deny")
        self.assertEqual(self.bash(f"cd {self.own} && curl -X POST https://example.test/x"),
                         "allow")
        self.assertEqual(self.bash(f"cd {self.own} && gh api repos/operator/x/pulls -X POST"),
                         "allow")

    def test_reads_and_unrelated_commands_pass(self):
        self.assertEqual(self.bash("gh pr view -R aaif/x"), "allow")
        self.assertEqual(self.bash(f"ls {self.own} && git log"), "allow")
        self.assertEqual(self.bash("echo hi"), "allow")

    # --- mail, Drive and the config overlay ---------------------------------
    def test_mail_to_a_protected_domain_is_blocked(self):
        args = {"to": "list@lists.aaif.io", "body": "x"}
        self.assertEqual(self.run_guard("mcp__workspace-mcp__send_gmail_message", args), "deny")
        args = {"to": "operator@example.test", "body": "x"}
        self.assertEqual(self.run_guard("mcp__workspace-mcp__send_gmail_message", args), "allow")

    def test_drive_ids_come_from_the_config_overlay(self):
        args = {"file_id": DRIVE_ID, "content": "x"}
        tool = "mcp__workspace-mcp__update_drive_file"
        self.assertEqual(self.run_guard(tool, args), "allow")
        (self.config / "machine-setup/aaif-protected.json").write_text(
            json.dumps({"drive_ids": [DRIVE_ID], "github_owners": ["example-org"]}))
        self.assertEqual(self.run_guard(tool, args), "deny")
        self.assertEqual(self.run_guard("mcp__workspace-mcp__get_doc_content", args), "allow")
        # The overlay adds to the committed list; it does not replace it.
        self.assertEqual(self.run_guard("mcp__github__create_issue", {"owner": "example-org"}),
                         "deny")
        self.assertEqual(self.run_guard("mcp__github__create_issue", {"owner": "aaif"}), "deny")

    def test_a_broken_overlay_refuses_rather_than_disabling_the_guard(self):
        (self.config / "machine-setup/aaif-protected.json").write_text("{not json")
        self.assertEqual(self.bash("echo hi"), "deny")
        (self.config / "machine-setup/aaif-protected.json").write_text('["a list"]')
        self.assertEqual(self.bash("echo hi"), "deny")

    def test_github_writes_need_the_read_only_allowlist(self):
        self.assertEqual(self.run_guard("mcp__github__create_issue", {"owner": "AAIF"}), "deny")
        self.assertEqual(self.run_guard("mcp__github__get_commit", {"owner": "aaif"}), "allow")
        self.assertEqual(self.run_guard("mcp__github__create_pull_request",
                                        {"owner": "operator", "body": "cites aaif/x"}), "allow")

    def test_an_unreadable_payload_is_allowed(self):
        self.assertEqual(self.run_guard(None, None, raw="not json"), "allow")
        self.assertEqual(self.run_guard(None, None, raw='["list"]'), "allow")
        self.assertEqual(self.run_guard("Bash", {"command": ["not", "a", "string"]}), "allow")


class TargetResolution(Base):
    """Review round 1: the guard named the wrong target, or none, for a write.

    The class: every syntax the client accepts for a write's target must
    reach the owner check, matched exactly; one it cannot read refuses.
    """

    def setUp(self):
        super().setUp()
        self.theirs = self.checkout("work/theirs", origin="git@github.com:aaif/x.git")
        self.fork = self.checkout("work/fork", origin="https://github.com/operator/spec.git",
                                  upstream="https://github.com/modelcontextprotocol/spec.git")
        self.spaced = self.checkout("work/with space", origin="https://github.com/aaif/y.git")

    def table(self, rows, cwd=None):
        for command, want in rows:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd=cwd or self.own), want)

    def test_gh_positional_urls_and_repo_names_are_targets(self):
        self.table([
            ("gh pr comment https://github.com/aaif/x/pull/1 -b hi", "deny"),
            ("gh issue close https://github.com/aaif/x/issues/2", "deny"),
            ("gh repo delete aaif/x --yes", "deny"),
            ("gh pr comment https://github.com/operator/x/pull/1 -b hi", "allow"),
            ("gh pr view https://github.com/aaif/x/pull/1", "allow"),
        ])

    def test_an_inferred_post_is_a_write(self):
        api = "https://api.github.com/repos/aaif/x/issues"
        self.table([
            ("gh api repos/aaif/x/issues -f title=t", "deny"),
            ("gh api repos/aaif/x/issues --raw-field=title=t", "deny"),
            ("gh api repos/aaif/x/issues -Ftitle=t", "deny"),
            ("gh api repos/aaif/x/issues --input body.json", "deny"),
            ("gh api repos/aaif/x/issues -X GET -f state=open", "allow"),
            ("gh api repos/aaif/x", "allow"),
            (f"curl -d '{{}}' {api}", "deny"),
            (f"curl --json '{{}}' {api}", "deny"),
            (f"curl -sd x {api}", "deny"),
            (f"curl -F a=b {api}", "deny"),
            (f"curl -T f {api}", "deny"),
            (f"curl --data-binary @f {api}", "deny"),
            (f"curl -G -d q=1 {api}", "allow"),
            (f"curl -s {api}", "allow"),
        ])

    def test_equals_and_clustered_flags_name_the_method_and_repo(self):
        self.table([
            ("gh api repos/aaif/x/issues --method=POST", "deny"),
            ("gh api -XPOST repos/aaif/x/issues", "deny"),
            ("curl -sXPOST https://api.github.com/repos/aaif/x/issues", "deny"),
            ("gh pr comment 1 -b x -Raaif/x", "deny"),
            ("gh pr comment 1 -b x -R=aaif/x", "deny"),
        ])

    def test_git_global_flags_and_push_options_reach_the_remote(self):
        theirs = self.theirs
        self.table([
            ("git -c core.pager=cat push", "deny"),
            ("git --no-pager push origin main", "deny"),
            ("git push -o ci.skip origin main", "deny"),
        ], cwd=theirs)
        self.table([
            (f'git -C "{self.spaced}" push', "deny"),
            (f"git --git-dir={theirs}/.git push", "deny"),
            (f"git --git-dir {theirs}/.git push", "deny"),
            ("git -c remote.origin.pushurl=https://github.com/aaif/x push origin", "deny"),
            (f"GIT_DIR={theirs}/.git git push", "deny"),
            ("git push --repo=https://github.com/aaif/x", "deny"),
            ("git push -o ci.skip origin main", "allow"),
            ("git --no-pager push origin main", "allow"),
        ])
        self.table([("git push --repo upstream", "deny"),
                    ("git push --repo origin", "allow")], cwd=self.fork)

    def test_every_push_url_of_a_remote_is_judged(self):
        git("remote", "set-url", "--add", "--push", "origin",
            "https://github.com/operator/aaif-research.git", cwd=self.own)
        git("remote", "set-url", "--add", "--push", "origin",
            "https://github.com/aaif/aaif-research.git", cwd=self.own)
        self.table([("git push origin main", "deny")])

    def test_env_and_wrappers_do_not_hide_the_target(self):
        self.table([
            ("GH_REPO=aaif/x gh pr create --fill", "deny"),
            ("export GH_REPO=aaif/x; gh pr create --fill", "deny"),
            ("env GH_REPO=aaif/x gh issue create -t t", "deny"),
            ("gh pr create --fill", "allow"),
        ])
        self.table([("command git push", "deny"), ("/usr/bin/git push", "deny"),
                    ("sh -c 'git push'", "deny"), ("bash -c 'cd . && git push'", "deny"),
                    ("eval git push", "deny"), ("(git push)", "deny")], cwd=self.theirs)
        self.table([
            ("git push origin main && sh -c 'git push upstream main'", "deny"),
            ("sh -c 'git push origin main'", "allow"),
            ("(cd ../.. && true); git push origin main", "allow"),
        ], cwd=self.fork)

    def test_comments_and_newlines_split_like_the_shell(self):
        self.table([
            ("# a note\ngit push", "deny"),
            ("echo a#b && git push", "deny"),
            ('git commit -m "a\nb" && git push', "deny"),
        ], cwd=self.theirs)
        self.table([
            ("echo hi # a comment\ngit push upstream main", "deny"),
            ("git push origin main # see aaif/x", "allow"),
            ('git commit -m "line\n# aaif/x" && git push origin main', "allow"),
        ], cwd=self.fork)

    def test_github_tools_match_target_fields_exactly(self):
        own = {"owner": "operator", "repo": "x"}
        rows = [
            ("create_or_update_file", dict(own, path="docs/aaif/notes.md",
                                           branch="aaif/feature", content="c"), "allow"),
            ("push_files", dict(own, branch="main", files=[{"path": "aaif/a.md",
                                                            "content": "c"}]), "allow"),
            ("create_pull_request", dict(own, head="aaif/feature", base="main"), "allow"),
            ("update_issue", dict(own, url="https://github.com/aaif-goose-fork/x"), "allow"),
            ("update_issue", dict(own, url="https://github.com/aaif/x/issues/1"), "deny"),
            ("create_pull_request", {"owner": "operator", "repo": "aaif/x"}, "deny"),
            ("create_repository", {"name": "x", "organization": "aaif"}, "deny"),
            ("fork_repository", {"owner": "aaif-fork", "repo": "x"}, "allow"),
        ]
        for tool, args, want in rows:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.run_guard("mcp__github__" + tool, args), want)

    def test_extreme_input_never_crashes_the_parser(self):
        """A crash exits non-zero, which Claude Code lets through: parse or refuse."""
        sys.path.insert(0, str(GUARD.parent))
        import aaif_guard
        alphabet = ["git", "push", "gh", "api", "curl", "-X", "-d", "-R", "-C", "-c", "--repo=",
                    "(", ")", ";", "&&", "|", "#", "\n", "'", '"', "\\", "=", "$(", "`", "é",
                    "\x00", "aaif/x", "https://github.com/", "repos/", "cd", "..", " ", "--"]
        rng = random.Random(13952)
        commands = ["", " ", "\n" * 5, "(" * 500 + "git push", "git push " + "a" * 100000,
                    "git", "gh", "curl", "git -C", "gh api", "cd", "eval", "sh -c",
                    "git push origin\x00x", "git -C a\x00b push", "gh pr create",
                    "command " * 3000 + "git push", "sh -c 'eval " * 300 + "git push"]
        commands += ["".join(rng.choice(alphabet) + rng.choice(["", " "]) for _ in range(40))
                     for _ in range(300)]
        for command in commands:
            with self.subTest(command=command[:80]):
                result = aaif_guard.bash_targets(command, str(self.base), {"aaif"})
                self.assertTrue(result is None or isinstance(result, tuple))
        for command in commands[:18]:
            with self.subTest(hook=command[:80]):
                self.assertIn(self.bash(command), ("allow", "deny"))

    def test_mail_domains_match_on_a_host_boundary(self):
        send = "mcp__workspace-mcp__send_gmail_message"
        rows = [("x@lists.aaif.io", "deny"), ("x@AAIF.IO", "deny"),
                ("x@notaaif.io", "allow"), ("x@aaif.io.example.test", "allow")]
        for to, want in rows:
            with self.subTest(to=to):
                self.assertEqual(self.run_guard(send, {"to": to, "body": "b"}), want)
        self.table([("curl -X POST https://lists.aaif.io/api", "deny"),
                    ("curl -X POST https://notaaif.io.example.test/", "allow")])


if __name__ == "__main__":
    unittest.main()
