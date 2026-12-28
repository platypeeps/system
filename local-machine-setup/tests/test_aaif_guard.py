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
from unittest import mock

from tests.test_profile_prefs import Case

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
        self.reason = ""
        if not result.stdout.strip():
            return "allow"
        out = json.loads(result.stdout)["hookSpecificOutput"]
        self.reason = out["permissionDecisionReason"]
        return out["permissionDecision"]

    def bash(self, command, cwd=None):
        return self.run_guard("Bash", {"command": command}, cwd)

    def table(self, rows, cwd=None):
        for command, want in rows:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd=cwd or self.own), want)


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
                    "\x00", "aaif/x", "https://github.com/", "repos/", "cd", "..", " ", "--",
                    ">", "2>&1", "<<", "&>", "\\\n", "$X", "${", "}", "{", "!", "xargs",
                    "timeout", "orgs/", "{owner}", "-b", "if", "then", "<<-", "EOF",
                    "'EOF'", "\tEOF", "-lc", "-o", "--org", "secret", "env", "-u"]
        rng = random.Random(13952)
        commands = ["", " ", "\n" * 5, "(" * 500 + "git push", "git push " + "a" * 100000,
                    "git", "gh", "curl", "git -C", "gh api", "cd", "eval", "sh -c",
                    "git push origin\x00x", "git -C a\x00b push", "gh pr create",
                    "command " * 3000 + "git push", "sh -c 'eval " * 300 + "git push",
                     "cat <<", "cat <<EOF\n" + "$(" * 300, "cat <<'E\n" + "x\n" * 1000,
                     "cat <<-E\n\t\tE\n" * 300 + "git push"]
        commands += ["".join(rng.choice(alphabet) + rng.choice(["", " "]) for _ in range(40))
                     for _ in range(300)]
        for command in commands:
            with self.subTest(command=command[:80]):
                result = aaif_guard.parse_bash(command, str(self.base), {"aaif"})
                self.assertIsInstance(result, aaif_guard.Shell)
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


class ShellGrammar(TargetResolution):
    """Review round 3: the parser approximated shell and client grammar.

    The class: where the approximation was wrong or gave up, the decision
    ignored what the parser already knew. One lexer now models the shell;
    an unreadable part adds the text rule and never drops a found owner.
    """

    test_extreme_input_never_crashes_the_parser = None
    test_gh_positional_urls_and_repo_names_are_targets = None
    test_an_inferred_post_is_a_write = None
    test_equals_and_clustered_flags_name_the_method_and_repo = None
    test_git_global_flags_and_push_options_reach_the_remote = None
    test_every_push_url_of_a_remote_is_judged = None
    test_env_and_wrappers_do_not_hide_the_target = None
    test_comments_and_newlines_split_like_the_shell = None
    test_github_tools_match_target_fields_exactly = None
    test_mail_domains_match_on_a_host_boundary = None

    def tools(self, rows):
        for tool, args, want in rows:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.run_guard(tool, args), want)

    def test_an_unreadable_part_keeps_the_owners_already_found(self):
        self.table([
            ('git push upstream main && echo "$(gh pr view)"', "deny"),
            ("git push upstream main; some-tool gh", "deny"),
            ("git push upstream main && gh api graphql -f query=q", "deny"),
            ('git push origin main && echo "$(gh pr view)"', "allow"),
        ], cwd=self.fork)

    def test_a_write_behind_another_command_is_still_parsed(self):
        self.table([
            ("timeout 60 git push upstream main", "deny"),
            ("timeout 60 git push origin main", "allow"),
            ("echo upstream | xargs git push", "deny"),
            ("if git push upstream main; then echo ok; fi", "deny"),
            ("! git push upstream", "deny"),
            ("{ git push upstream; }", "deny"),
            ("if git push origin main; then echo ok; fi", "allow"),
        ], cwd=self.fork)

    def test_a_url_in_a_body_or_title_is_not_a_target(self):
        self.table([
            ('gh issue comment 3 -b "https://github.com/aaif/x/pull/1 is related"', "allow"),
            ("gh issue comment 3 --body https://github.com/aaif/x/pull/1", "allow"),
            ('gh pr create -t "https://github.com/aaif/x" -b "b"', "allow"),
            ("gh release create v1 --notes https://github.com/aaif/x/pull/1", "allow"),
            ("gh api repos/operator/x/issues -f body=https://github.com/aaif/x/pull/1", "allow"),
            ("gh pr comment https://github.com/aaif/x/pull/1 -b ok", "deny"),
        ])
        own = {"owner": "operator", "repo": "x"}
        self.tools([
            ("mcp__github__create_pull_request_with_copilot",
             dict(own, problem_statement="https://github.com/aaif/x/issues/1 describes it"), "allow"),
            ("mcp__github__update_issue", dict(own, notes="https://github.com/aaif/x see"), "allow"),
            ("mcp__github__update_issue", dict(own, url="https://github.com/aaif/x/issues/1"), "deny"),
        ])

    def test_redirections_are_not_arguments(self):
        self.table([
            ("git push >/dev/null 2>&1", "deny"),
            ("git push 2>&1 | tail -3", "deny"),
            ("git push &>/dev/null", "deny"),
            ("git push > /tmp/log", "deny"),
            ("git push origin main 2>/dev/null", "deny"),
            ("git push >>log 2>&1 </dev/null", "deny"),
            ("gh pr create --fill >out.txt 2>&1", "deny"),
        ], cwd=self.theirs)
        self.table([
            ("git push >/dev/null 2>&1", "allow"),
            ("git push origin main 2>&1 | tee log", "allow"),
            ("gh pr create --fill >out.txt 2>&1", "allow"),
        ])

    def test_continuations_and_quoted_operators_lex_like_the_shell(self):
        self.table([
            ("git \\\npush", "deny"),
            ("git push \\\n  origin main", "deny"),
            ("gh pr \\\n create --fill", "deny"),
            ('git commit -m "a \\\n b" && git push', "deny"),
            ('git commit -m "(" && git push', "deny"),
            ('echo ";" && git push', "deny"),
            ("echo '|' ')' && git push", "deny"),
        ], cwd=self.theirs)
        self.table([
            ("curl \\\n -X POST https://api.github.com/repos/aaif/x/issues", "deny"),
            ('gh pr comment 1 -b "&&" -R aaif/x', "deny"),
            ('gh pr comment 1 -b ";" --repo aaif/x', "deny"),
            ("git push \\\n origin main", "allow"),
        ])

    def test_flags_before_the_verb_do_not_hide_it(self):
        self.table([
            ("gh pr -R aaif/x comment 1 -b hi", "deny"),
            ("gh -R aaif/x pr comment 1 -b hi", "deny"),
            ("gh pr --repo=aaif/x merge 1", "deny"),
            ("gh pr -R operator/x comment 1 -b hi", "allow"),
            ("gh pr -R aaif/x view 1", "allow"),
        ])
        self.table([("git --attr-source HEAD push", "deny"),
                    ("gh pr --fill create", "deny")], cwd=self.theirs)

    def test_api_urls_name_the_owner_after_orgs_and_users(self):
        self.table([
            ("gh api https://api.github.com/orgs/aaif/teams -X POST", "deny"),
            ("gh api orgs/aaif/teams -f name=t", "deny"),
            ("gh api /users/aaif/x -X PUT", "deny"),
            ("curl -X POST https://api.github.com/orgs/aaif/repos", "deny"),
            ("curl -X POST https://github.com/orgs/aaif/invitations", "deny"),
            ("gh pr comment 'https://github.com/aaif/x/pull/1?notification=1' -b x", "deny"),
            ("gh api orgs/operator/teams -f name=t", "allow"),
            ("gh api https://api.github.com/orgs/operator/repos -X POST", "allow"),
            ("gh api user/repos -f name=x", "allow"),
            ("gh api repos/{owner}/{repo}/issues -f title=t", "allow"),
        ])
        self.table([("gh api repos/{owner}/{repo}/issues -f title=t", "deny"),
                    ("gh api repos/:owner/:repo/issues -f title=t", "deny")], cwd=self.theirs)
        # A path by id names no owner: unread, so the text rule decides.
        by_id = "curl -X POST https://api.github.com/repositories/1/issues"
        self.table([(by_id, "allow"),
                    (f"cd {self.own} && {by_id}", "deny"),
                    ("gh api repositories/1/issues -f title=t -f body=aaif/x", "deny")])
        self.tools([
            ("mcp__github__update_issue", {"url": "https://api.github.com/orgs/aaif/teams"}, "deny"),
            ("mcp__github__update_issue", {"url": "https://github.com/orgs/aaif/projects/1"}, "deny"),
            ("mcp__github__update_issue", {"url": "https://github.com/orgs/operator/projects/1"},
             "allow"),
        ])

    def test_a_target_the_shell_computes_is_expanded_or_refused(self):
        self.table([
            ("R=upstream; git push $R main", "deny"),
            ('R=origin; git push "$R" main', "allow"),
            ("git push $UNSET_REMOTE_VAR", "deny"),
            ('cd "$UNSET_DIR_VAR" && git push', "deny"),
            ("git push $(echo upstream)", "deny"),
            ("git push `echo upstream`", "deny"),
            ('gh pr create -R "$UNSET_REPO_VAR" --fill', "deny"),
            ('git push origin "$UNSET_BRANCH_VAR"', "allow"),
            ("git push origin '$x'", "allow"),
            ('cd "$PWD" && git push origin', "allow"),
            ('curl -X POST "$UNSET_URL_VAR"', "allow"),
        ], cwd=self.fork)

    def test_a_domain_or_drive_id_counts_only_where_the_write_goes(self):
        (self.config / "machine-setup/aaif-protected.json").write_text(
            json.dumps({"drive_ids": [DRIVE_ID]}))
        send = "mcp__workspace-mcp__send_gmail_message"
        self.tools([
            (send, {"to": "operator@example.test", "subject": "notes on lists.aaif.io",
                    "body": "x@aaif.io wrote"}, "allow"),
            (send, {"to": "a@example.test", "cc": ["x@lists.aaif.io"]}, "deny"),
            (send, {"thread_id": "1", "body": "x@aaif.io"}, "deny"),
        ])
        self.table([
            ('git commit -m "from lists.aaif.io" && git push origin main', "allow"),
            (f'git commit -m "{DRIVE_ID}" && git push origin main', "allow"),
            ("curl -X POST https://lists.aaif.io/x -d a", "deny"),
            (f"curl -X PUT https://example.test/{DRIVE_ID}", "deny"),
        ])

    def test_a_flag_value_is_not_the_repository(self):
        """Ruled blockers 1 and 2: a computed --head, and release notes that are a URL."""
        self.table([
            ('gh pr create -R operator/x --head "$(git branch --show-current)" --fill', "allow"),
            ('gh pr create --head "$UNSET_BRANCH_VAR" --base main --fill', "allow"),
            ('gh pr edit 3 --add-label "$UNSET_LABEL_VAR"', "allow"),
            ("gh release create v1 -R operator/x -n 'https://github.com/aaif/x'", "allow"),
            ("gh pr comment 1 -R operator/x --body 'https://github.com/aaif/x/pull/1'", "allow"),
            ('gh pr comment "$UNSET_URL_VAR" -b hi', "deny"),
            ('gh pr create -R "$UNSET_REPO_VAR" --head main', "deny"),
            ("gh pr merge --squash https://github.com/aaif/x/pull/1", "deny"),
        ])
        self.table([('gh pr create --head "$UNSET_BRANCH_VAR" --fill', "deny")], cwd=self.theirs)

    def test_a_boolean_flag_takes_no_value(self):
        """Ruled blockers 1 and 2 of round 4: only a flag the verb's table
        names takes the next word; a boolean flag or `--` leaves a computed
        target a target."""
        self.table([
            ('gh pr comment --edit-last "$UNSET_URL_VAR" -b hi', "deny"),
            ('gh pr comment -- "$UNSET_URL_VAR"', "deny"),
            ('gh issue close -- "$UNSET_URL_VAR"', "deny"),
            ('gh pr merge --squash "$UNSET_URL_VAR"', "deny"),
            ('gh pr merge --squash "$(echo https://github.com/aaif/x/pull/1)"', "deny"),
            ('gh pr merge -R operator/x --squash "$(cat pr-url.txt)"', "deny"),
            ('gh pr merge -m "$UNSET_URL_VAR"', "deny"),
            ('gh repo delete --yes "$UNSET_REPO_VAR"', "deny"),
            ('gh pr create --head "$(git branch --show-current)" --fill', "allow"),
            ('gh pr create -H "$UNSET_BRANCH_VAR" -m "$UNSET_MILESTONE"', "allow"),
            ('gh issue close 2 --duplicate-of "$UNSET_URL_VAR"', "allow"),
            ('gh pr comment 1 -F - --edit-last', "allow"),
        ])
        # The same class in a wrapper: a flag's value is not the command.
        url = "https://github.com/aaif/x/pull/1"
        self.table([
            (f"nice -n 5 gh pr merge {url}", "deny"),
            (f"sudo -u operator gh pr merge {url}", "deny"),
            (f"env -u GH_REPO gh pr merge {url}", "deny"),
            (f"timeout -s KILL 5 gh pr merge {url}", "deny"),
            (f"timeout -k 5 10 gh pr merge {url}", "deny"),
            (f"timeout -- 5 gh pr merge {url}", "deny"),
        ])

    def test_a_curl_body_that_cites_a_list_domain_is_prose(self):
        """Ruled blocker 3: the domain counts in the URL a curl write goes to."""
        (self.config / "machine-setup/aaif-protected.json").write_text(
            json.dumps({"drive_ids": [DRIVE_ID]}))
        self.table([
            ("curl -X POST https://example.test/notes -d 'See https://aaif.io/'", "allow"),
            ("curl -H 'Referer: https://aaif.io/' -d a https://example.test/notes", "allow"),
            ("curl -d a https://lists.aaif.io/post", "deny"),
            ("curl -d a --url https://lists.aaif.io/post", "deny"),
            (f"curl -X POST https://example.test/api -d '{{\"id\": \"{DRIVE_ID}\"}}'", "deny"),
        ])


class RulingRound4(ShellGrammar):
    """Lead ruling, round 4: the write's own target decides.

    gh writes to the repository `gh repo set-default` chose, not to every
    remote; a command substitution is one opaque word, so the flags and
    targets after it still reach the check, and its own command is read.
    """

    test_an_unreadable_part_keeps_the_owners_already_found = None
    test_a_write_behind_another_command_is_still_parsed = None
    test_a_url_in_a_body_or_title_is_not_a_target = None
    test_redirections_are_not_arguments = None
    test_continuations_and_quoted_operators_lex_like_the_shell = None
    test_flags_before_the_verb_do_not_hide_it = None
    test_api_urls_name_the_owner_after_orgs_and_users = None
    test_a_target_the_shell_computes_is_expanded_or_refused = None
    test_a_domain_or_drive_id_counts_only_where_the_write_goes = None
    test_a_flag_value_is_not_the_repository = None
    test_a_boolean_flag_takes_no_value = None
    test_a_curl_body_that_cites_a_list_domain_is_prose = None

    def test_gh_writes_to_the_default_repository_only(self):
        git("config", "remote.origin.gh-resolved", "base", cwd=self.fork)
        self.table([
            ("gh pr create --fill", "allow"),
            ("gh api repos/{owner}/{repo}/issues -f title=t", "allow"),
            ("gh pr create --fill -R modelcontextprotocol/spec", "deny"),
            ("git push upstream main", "deny"),
        ], cwd=self.fork)
        git("config", "--unset", "remote.origin.gh-resolved", cwd=self.fork)
        git("config", "remote.upstream.gh-resolved", "base", cwd=self.fork)
        self.table([
            ("gh pr create --fill", "deny"),
            ("gh api repos/{owner}/{repo}/issues -f title=t", "deny"),
        ], cwd=self.fork)
        # An older gh stored OWNER/REPO instead of `base`.
        git("config", "remote.upstream.gh-resolved", "operator/spec", cwd=self.fork)
        self.table([("gh pr create --fill", "allow")], cwd=self.fork)

    def test_no_default_repository_keeps_every_remote(self):
        self.table([("gh pr create --fill", "deny")], cwd=self.fork)

    def test_a_command_substitution_keeps_the_words_after_it(self):
        self.table([
            ("gh pr create --head $(git branch --show-current) -R aaif/x --fill",
             "deny"),
            ("gh pr comment 1 -b $(cat note.md) -R aaif/x", "deny"),
            ("gh pr comment 1 -b `cat note.md` -R aaif/x", "deny"),
            ("curl -d $(cat body.json) https://api.github.com/repos/aaif/x/issues",
             "deny"),
            ("git push -o $(echo ci.skip) https://github.com/aaif/x.git main", "deny"),
            ('gh pr comment 1 -b "$(cat "a b")" -R aaif/x', "deny"),
            ("gh pr create --head $(git branch --show-current) --fill", "allow"),
            ("gh pr comment 1 -b `cat note.md` -R operator/x", "allow"),
        ])

    def test_the_command_inside_a_substitution_is_read(self):
        self.table([
            ("echo $(gh pr merge 1 -R aaif/x)", "deny"),
            ("gh pr comment 1 -b $(gh pr merge 2 -R aaif/x) -R operator/x", "deny"),
            ("echo `git push https://github.com/aaif/x.git main`", "deny"),
            ("cat > $(gh pr merge 1 -R aaif/x)", "deny"),
            # Round 6 ruling: a substitution naming a protected owner fails closed.
            ("echo $(gh pr view 1 -R aaif/x)", "deny"),
            ("echo $(gh pr view 1 -R operator/x)", "allow"),
            ("gh pr comment 1 -b $(echo $((1 + 2))) -R operator/x", "allow"),
        ])

    def test_an_open_substitution_falls_back_to_the_text_rule(self):
        self.table([
            ("gh pr comment 1 -b $(cat x -R aaif/x", "deny"),
            ("gh pr comment 1 -b `cat x -R operator/x", "allow"),
        ])


class RulingRound6(RulingRound4):
    """Lead ruling, round 6: a shape the parser does not model fails closed.

    A here-document, a wrapper or timeout option, or a substitution denies
    when a protected owner or mail domain appears anywhere in the command,
    and the message names the shape. gh reads `--org` on secret and
    variable writes; `bash -lc` is `bash -c`.
    """

    test_gh_writes_to_the_default_repository_only = None
    test_no_default_repository_keeps_every_remote = None
    test_a_command_substitution_keeps_the_words_after_it = None
    test_the_command_inside_a_substitution_is_read = None
    test_an_open_substitution_falls_back_to_the_text_rule = None

    def test_1_a_here_document_body_is_skipped_and_fails_closed(self):
        self.table([
            ("git push upstream main; cat <<'EOF'\nIt's ready.\nEOF", "deny"),
            ("git push upstream main <<-EOF\n\tIt's ready.\n\tEOF\necho ok",
             "deny"),
            ("cat <<EOF\n$(git push upstream main)\nEOF", "deny"),
            ("cat <<'EOF'\n$(git push upstream main)\nEOF\ngit push origin",
             "allow"),
            ("gh pr comment 1 -R operator/x -F - <<'EOF'\nIt's ready.\nEOF",
             "allow"),
        ], cwd=self.fork)
        body = ("gh issue comment 1 -R operator/x --body-file - <<'EOF'\n"
                "`gh pr comment 1 -R aaif/x`\nEOF")
        self.assertEqual(self.bash(body), "deny")
        self.assertIn("here-document", self.reason)

    def test_2_a_wrapper_option_fails_closed_on_a_protected_name(self):
        self.table([
            ("env -u FOO GIT_DIR=/srv/aaif/x/.git git push", "deny"),
            ("timeout -s KILL 5 GIT_DIR=/srv/aaif/x/.git git push", "deny"),
            ("nice -n 5 git push origin main", "allow"),
            ("timeout -s KILL 5 git push origin main", "allow"),
        ])
        self.assertEqual(self.bash("env -u FOO GIT_DIR=/srv/aaif/x/.git git push"),
                         "deny")
        self.assertIn("wrapper", self.reason)

    def test_2_a_substitution_fails_closed_on_a_protected_name(self):
        self.assertEqual(self.bash(
            "git push $(echo origin) main # see lists.aaif.io"), "deny")
        self.assertIn("substitution", self.reason)

    def test_3_gh_secret_and_variable_writes_read_the_org(self):
        self.table([
            ("gh secret set MY_SECRET -o aaif -b val", "deny"),
            ("gh secret delete MY_SECRET --org aaif", "deny"),
            ("gh variable set MY_VAR -o aaif -b val", "deny"),
            ("gh variable delete MY_VAR --org=aaif", "deny"),
            ("gh secret set MY_SECRET -o operator -b val", "allow"),
        ])

    def test_4_combined_shell_flags_ending_in_c_are_c(self):
        self.table([("bash -lc 'git push'", "deny"), ("sh -ec 'git push'", "deny")],
                   cwd=self.theirs)
        self.table([("bash -lc 'git push'", "allow")], cwd=self.fork)


class Hardening(RulingRound6):
    """sd:14025: a write whose real target the guard misread.

    A cd that fails leaves the shell where it was; a reply or a saved
    draft names its recipients by thread or draft ID; gh acts on the
    fetch URL, not the push URL; a wrapper's valued option is not the
    command; a process substitution is one word, not a subshell.
    """

    test_1_a_here_document_body_is_skipped_and_fails_closed = None
    test_2_a_wrapper_option_fails_closed_on_a_protected_name = None
    test_2_a_substitution_fails_closed_on_a_protected_name = None
    test_3_gh_secret_and_variable_writes_read_the_org = None
    test_4_combined_shell_flags_ending_in_c_are_c = None

    def test_a_cd_that_may_fail_refuses_the_push_after_it(self):
        self.table([
            ("cd /nonexistent/example; git push", "deny"),
            ("cd missing && git push", "deny"),
            ("cd .git/HEAD; git push", "deny"),
            (f"cd {self.own}; git push origin main", "allow"),
        ], cwd=self.theirs)
        self.bash("cd missing; git push", cwd=self.theirs)
        self.assertIn("directory", self.reason)
        # A relative cd from a computed directory stays computed.
        self.table([("cd $X; cd work; git push", "deny")], cwd=self.theirs)

    def test_a_mail_tool_naming_only_a_thread_or_draft_refuses(self):
        self.tools([
            ("mcp__workspace-mcp__send_gmail_message",
             {"thread_id": "18c0example", "body": "x"}, "deny"),
            ("mcp__claude_ai_Gmail__send_draft", {"draft_id": "r-1"}, "deny"),
            ("mcp__claude_ai_Gmail__reply_to_message",
             {"messageId": "m-1", "to": [], "body": "x"}, "deny"),
            ("mcp__workspace-mcp__send_gmail_message",
             {"thread_id": "18c0", "to": "operator@example.test"}, "allow"),
            ("mcp__workspace-mcp__draft_gmail_message",
             {"thread_id": "", "body": "x"}, "allow"),
        ])
        self.run_guard("mcp__claude_ai_Gmail__send_draft", {"draft_id": "r-1"})
        self.assertIn("recipients", self.reason)

    def test_gh_without_a_default_reads_fetch_urls(self):
        mixed = self.checkout("work/mixed", origin="https://github.com/aaif/x.git")
        git("remote", "set-url", "--push", "origin",
            "https://github.com/operator/x.git", cwd=mixed)
        self.table([("gh pr create --fill", "deny"),
                    ("git push origin main", "allow")], cwd=mixed)

    def test_a_wrapper_value_option_is_not_the_command(self):
        self.table([
            ("timeout -s KILL 60 sh -c 'git push'", "deny"),
            ("timeout --signal=KILL -k 5 60 git push", "deny"),
            ("nice -n 5 sh -c 'git push'", "deny"),
            ("sudo -u operator sh -c 'git push'", "deny"),
            ("env -S 'git push'", "deny"),
        ], cwd=self.theirs)
        self.table([
            (f"env -C {self.theirs} git push", "deny"),
            (f"sudo -D {self.theirs} git push", "deny"),
            ("timeout -s KILL 60 sh -c 'git push origin main'", "allow"),
        ], cwd=self.fork)
        self.table([(f"env --chdir={self.fork} git push origin main", "allow")],
                   cwd=self.theirs)

    def test_a_process_substitution_keeps_the_words_after_it(self):
        self.table([
            ("gh pr comment 1 -F <(echo hi) -R aaif/x", "deny"),
            ("curl -X POST -d @<(echo x) https://api.github.com/repos/aaif/x/issues",
             "deny"),
            ("curl -X POST -d @<(echo x) https://api.github.com/repos/operator/x/issues",
             "allow"),
            ("echo >(gh pr merge 1 -R aaif/x)", "deny"),
        ])

    def test_a_comment_inside_a_substitution_ends_at_the_newline(self):
        # The shell's comment hides a quote or paren; the guard must not read
        # it as an open quote and drop the push before it (review round 1).
        self.table([
            ("git push upstream main; cat <(# it's\n)", "deny"),
            ("git push upstream main; echo $(# it's\n)", "deny"),
            ("git push upstream main; cat <(echo hi # it's)\n)", "deny"),
            ("git push origin main; cat <(echo hi # it's)\n)", "allow"),
            ("echo $((16#ff)); git push origin main", "allow"),
        ], cwd=self.fork)

    def test_a_literal_git_dash_c_keeps_earlier_computed_options(self):
        self.table([
            (f'git -c "$X" -C {self.fork} push origin main', "deny"),
            (f"git --git-dir=$X -C {self.fork} push origin main", "deny"),
            ("git -C $X -C sub push origin main", "deny"),
            (f"git -c core.x=1 -C {self.fork} push origin main", "allow"),
        ])


class AliasesAndClients(Base):
    """sd:13975: a git alias and the wget and httpie clients reach no owner check.

    git runs an alias as the command it names, or as a shell command for
    `!`; wget and httpie write with POST and other methods as curl does.
    """

    def setUp(self):
        super().setUp()
        self.theirs = self.checkout("work/theirs", origin="git@github.com:aaif/x.git")
        self.fork = self.checkout("work/fork", origin="https://github.com/operator/spec.git",
                                  upstream="https://github.com/modelcontextprotocol/spec.git")

    def test_a_git_alias_for_push_is_judged_like_push(self):
        for path in (self.theirs, self.own, self.fork):
            git("config", "alias.x", "!git push", cwd=path)
            git("config", "alias.up", "push upstream", cwd=path)
        self.table([
            ("git -c alias.p=push p origin HEAD", "deny"),
            ("git x", "deny"),
            ("git x origin main", "deny"),
            ("git -c alias.q='!sh -c \"git push\"' q", "deny"),
        ], cwd=self.theirs)
        self.table([
            ("git -c alias.p=push p origin HEAD", "allow"),
            ("git x", "allow"),
            ("git -c remote.origin.pushurl=https://github.com/aaif/z.git x", "deny"),
            ("git -c alias.a=b -c alias.b=a a", "allow"),
            ("git -c alias.a='a --x' a", "allow"),
            ("git -c alias.a='!git a' a", "allow"),
            ("grep -rn 'http ' docs/aaif/", "allow"),
            ("git status", "allow"),
        ], cwd=self.own)
        self.table([
            ("git up main", "deny"),
            ("git x upstream main", "deny"),
            ("git x origin main", "allow"),
            ("git -c alias.o='push origin' o main", "allow"),
            (f"git -C {self.theirs} x", "deny"),
            ("git -c alias.p=$X p", "deny"),
        ], cwd=self.fork)

    def test_wget_writes_are_judged_by_their_url(self):
        self.table([
            ("wget --post-data=x https://api.github.com/repos/aaif/x/issues", "deny"),
            ("wget --post-file body.json https://api.github.com/repos/aaif/x/issues",
             "deny"),
            ("wget --method=DELETE https://api.github.com/repos/aaif/x", "deny"),
            ("wget -q -O- --post-data x https://example.test/aaif/hook", "deny"),
            ("wget --post-data=x https://api.github.com/repos/operator/x/issues",
             "allow"),
            ("wget https://github.com/aaif/x/archive/main.zip", "allow"),
        ])

    def test_httpie_writes_are_judged_by_their_url(self):
        self.table([
            ("http POST https://api.github.com/repos/aaif/x/issues title=t", "deny"),
            ("http api.github.com/repos/aaif/x/issues title=t", "deny"),
            ("https PATCH api.github.com/repos/aaif/x state=closed", "deny"),
            ("xh post api.github.com/repos/aaif/x/issues title:=1", "deny"),
            ("http -f example.test/aaif/hook a=b", "deny"),
            ("echo '{}' | http https://api.github.com/repos/aaif/x/issues", "deny"),
            ("http https://api.github.com/repos/aaif/x/issues < body.json", "deny"),
            ("http --raw x https://api.github.com/repos/aaif/x/issues", "deny"),
            ("http POST https://api.github.com/repos/operator/x/issues title=t",
             "allow"),
            ("http https://api.github.com/repos/aaif/x", "allow"),
            ("http GET api.github.com/repos/aaif/x/issues state==open", "allow"),
            ("http api.github.com/repos/aaif/x Accept:application/json", "allow"),
        ])


class PushHelpers(AliasesAndClients):
    """sd:14151: `git send-pack`, git's other push programs and the dashed
    `git-<name>` form reached no owner check."""

    def test_send_pack_and_http_push_are_judged_by_their_url(self):
        self.table([
            ("git send-pack git@github.com:aaif/x.git main", "deny"),
            ("git send-pack --force --receive-pack=rp git@github.com:aaif/x.git", "deny"),
            ("git send-pack --remote mine git@github.com:aaif/x.git main", "deny"),
            ("git send-pack --exec rp work:aaif/x.git main", "deny"),
            ("git http-push --all https://github.com/aaif/x.git", "deny"),
            ("git remote-https origin https://github.com/aaif/x.git", "deny"),
            ("git send-pack $URL main", "deny"),
            ("git -c alias.s=send-pack s git@github.com:aaif/x.git", "deny"),
            ("echo main | xargs git-send-pack git@github.com:aaif/x.git", "deny"),
            ("git send-pack git@github.com:operator/x.git HEAD:refs/heads/aaif/topic",
             "allow"),
            ("git http-push https://github.com/operator/x.git main", "allow"),
        ], cwd=self.own)
        self.table([
            ("git send-pack git@github.com:operator/x.git main", "allow"),
            ("git send-pack -h", "allow"),
            ("git fetch-pack git@github.com:aaif/x.git main", "allow"),
        ], cwd=self.theirs)

    def test_a_helper_that_pushes_is_judged_by_its_remote(self):
        self.table([
            ("git subtree push --prefix lib upstream main", "deny"),
            ("git subtree -P push push upstream main", "deny"),
            ("git lfs push --all upstream", "deny"),
            ("git pushall", "deny"),  # it may push to any remote
            ("git pushall upstream", "deny"),
            ("git other push", "deny"),
            ("git pushall $R", "deny"),
            ("git -c alias.subtree='push upstream' subtree", "deny"),
            ("git subtree push --prefix lib origin main", "allow"),
            ("git subtree pull --prefix lib upstream push", "allow"),
            ("git subtree split -P lib -b push", "allow"),
            ("git lfs push origin main", "allow"),
            ("git lfs pull upstream", "allow"),
            ("git pushall origin", "allow"),
            ("git -c alias.pushf='push --force' pushf origin", "allow"),
            ("git other upstream", "allow"),
        ], cwd=self.fork)

    def test_the_dashed_form_is_the_same_command(self):
        self.table([
            ("git-push", "deny"),
            ("git-push origin main", "deny"),
            ('"$(git --exec-path)/git-push" origin main', "deny"),
            ("/usr/libexec/git-core/git-push origin main", "deny"),
            ("git-lfs push origin", "deny"),
            ("git-subtree push -P lib origin main", "deny"),
            ("cd $X && git-push origin", "deny"),
            ("git-push git@github.com:operator/x.git main", "allow"),
            ("git-status", "allow"),
            ("git-stash push", "allow"),
            ("cat docs/git-push-notes.md", "allow"),
            ("man git-push", "allow"),
            ("cd $X && git-cliff --latest", "allow"),
        ], cwd=self.theirs)
        self.table([
            ("git-push", "allow"),
            ("git-push origin main", "allow"),
            ("git-lfs push origin", "allow"),
        ], cwd=self.own)


class CommandRunners(Base):
    """sd:14401: `git submodule foreach`, `git rebase -x` and `git bisect
    run` run a command that may push, and `git send-email` sends mail."""

    def setUp(self):
        # The fixture's git and the guard's git read no operator config: a
        # hook, a signing key or a global sendemail.cc would fail or flip a
        # case (review of sd:14401).
        patcher = mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                  GIT_CONFIG_NOSYSTEM="1")
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.theirs = self.checkout("work/theirs", origin="git@github.com:aaif/x.git")
        self.fork = self.checkout("work/fork", origin="https://github.com/operator/spec.git",
                                  upstream="https://github.com/modelcontextprotocol/spec.git")

    def test_a_push_inside_a_command_git_runs_is_judged(self):
        self.table([
            ("git submodule foreach 'git push upstream main'", "deny"),
            ("git submodule foreach --recursive git push", "deny"),
            ("git submodule foreach -q 'cd sub && git push'", "deny"),
            ("git rebase -x 'git push upstream HEAD' main", "deny"),
            ("git rebase --exec='git push upstream' main", "deny"),
            ("git rebase -ix 'git push upstream' main", "deny"),
            ("git rebase --onto x -x 'sh -c \"git push upstream\"' main", "deny"),
            ("git bisect run git push upstream", "deny"),
            ("git bisect run sh -c 'git push upstream main'", "deny"),
            ("git submodule foreach git status", "allow"),
            ("git submodule foreach 'echo $name'", "allow"),
            ("git submodule update --init", "allow"),
            ("git rebase -x 'git push origin HEAD' main", "allow"),
            ("git rebase -Xours -x 'make test' main", "allow"),
            ("git rebase --exec 'make test' main", "allow"),
            ("git rebase -i main", "allow"),
            ("git bisect run git push origin", "allow"),
            ("git bisect run make test", "allow"),
            ("git bisect start HEAD HEAD~3", "allow"),
        ], cwd=self.fork)
        self.table([
            ("git rebase -x 'git push' main", "deny"),
            ("git bisect run git push", "deny"),
            (f"git -C {self.own} rebase -x 'git push' main", "allow"),
        ], cwd=self.theirs)

    def write(self, name, text):
        path = self.own / name
        path.write_text(text)
        return path

    def test_send_email_is_judged_by_every_recipient_it_reads(self):
        # A protected address in a diff line is content, not a recipient.
        clean = "From: a <a@example.test>\nSubject: [PATCH] x\n\n--- a/x\n+wg@lists.aaif.io\n"
        self.write("clean.patch", clean)
        self.write("cc.patch", clean.replace("\n\n", "\nCc: wg@lists.aaif.io\n\n", 1))
        (self.own / "series").mkdir()
        self.write("series/0001.patch", clean.replace("\n\n", "\nCc: x@lfx.dev\n\n", 1))
        commit = ["-c", "user.name=operator", "-c", "user.email=operator@example.test"]
        git(*commit, "commit", "-q", "--allow-empty", "-m", "base", cwd=self.own)
        git(*commit, "commit", "-q", "--allow-empty", "-m",
            "x\n\nSigned-off-by: wg <wg@lists.aaif.io>", cwd=self.own)
        self.write("aliases", "alias wg wg@lists.aaif.io\n")
        self.table([
            ("git send-email --to=wg@lists.aaif.io clean.patch", "deny"),
            ("git send-email --to a@example.test --cc wg@lists.aaif.io clean.patch", "deny"),
            ("git send-email --to a@example.test cc.patch", "deny"),
            ("git send-email --to a@example.test series", "deny"),
            ("git send-email --to a@example.test -1", "deny"),
            ("git send-email --to a@example.test HEAD~1", "deny"),
            ("git -c sendemail.cc=wg@lists.aaif.io send-email clean.patch", "deny"),
            ("git -c sendemail.aliasesfile=aliases send-email --to wg clean.patch", "deny"),
            ("git send-email --to-cmd ./who clean.patch", "deny"),
            ("git -c sendemail.cccmd=./who send-email --to a@example.test clean.patch",
             "deny"),
            ("git send-email --to $TO clean.patch", "deny"),
            ("git send-email --to a@example.test missing.patch", "deny"),
            ("git-send-email --to wg@lists.aaif.io clean.patch", "deny"),
            ("git -c alias.se=send-email se --to wg@lists.aaif.io clean.patch", "deny"),
            ("echo clean.patch | xargs git send-email --to wg@lists.aaif.io", "deny"),
            ("git send-email --to a@example.test clean.patch", "allow"),
            ("git send-email --to a@example.test --subject 'a b' clean.patch", "allow"),
            ("git send-email --to a@example.test -1 HEAD~1", "allow"),
        ], cwd=self.own)
        # A FIFO is never opened (it would block), a binary or non-ASCII patch
        # is read, and a folded Cc line is a recipient.
        os.mkfifo(self.own / "fifo")
        self.write("utf.patch", "From: é <a@example.test>\nCc: a@example.test,\n"
                                " wg@lists.aaif.io\n\n+é\n")
        (self.own / "bin.patch").write_bytes(b"\xff\xfe\nCc: x@lfx.dev\n")
        self.table([
            ("git -c sendemail.aliasesfile=fifo send-email --to a@example.test clean.patch",
             "allow"),
            ("git send-email --to a@example.test utf.patch", "deny"),
            ("git send-email --to a@example.test bin.patch", "deny"),
        ], cwd=self.own)
        git("config", "sendemail.to", "wg@lists.aaif.io", cwd=self.own)
        self.assertEqual(self.bash("git send-email clean.patch", cwd=self.own), "deny")


class OperatorGitConfig(CommandRunners):
    """Review of sd:14401: the fixture commits and the guard's own git calls
    read the operator's global config. A signing key, a hook or a global
    `sendemail.cc` there failed or flipped these cases; each case runs again
    under such a config and must not see it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hooks = pathlib.Path(tmp.name, "hooks")
        hooks.mkdir()
        for name in ("pre-commit", "commit-msg"):
            (hooks / name).write_text("#!/bin/sh\nexit 1\n")
            (hooks / name).chmod(0o755)
        hostile = pathlib.Path(tmp.name, "gitconfig")
        hostile.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n"
                           f"[core]\n\thooksPath = {hooks}\n"
                           "[sendemail]\n\tcc = wg@lists.aaif.io\n"
                           "[format]\n\tcc = wg@lists.aaif.io\n")
        patcher = mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(hostile))
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()


class DoctorSelfTest(Case):
    """sd:16242: with no Drive ID in the overlay the guard allows a write to
    every protected Drive file, and no check said so."""

    def setUp(self):
        super().setUp()
        self.overlay = self.config / "machine-setup/aaif-protected.json"
        self.settings = self.home / ".claude/settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": f"python3 {self.folder}/aaif_guard.py"}]}]}}))

    def doctor(self):
        result = self.run_script("doctor", fnm_have="18 20 24")
        return result.returncode, [line for line in result.stdout.splitlines() if "AAIF" in line]

    def assert_fails(self):
        code, lines = self.doctor()
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("  FAIL    AAIF guard self-test: "), lines)
        self.assertIn(str(self.overlay), lines[0])
        self.assertNotIn(DRIVE_ID, lines[0])

    def test_a_protected_drive_id_passes(self):
        self.overlay.write_text(json.dumps({"drive_ids": [DRIVE_ID]}))
        self.assertEqual(self.doctor()[1], ["  ok      AAIF guard denies a write to a protected Drive ID"])

    def test_an_overlay_that_protects_no_drive_file_fails(self):
        for text in (None, "{}", '{"drive_ids": []}', json.dumps({"drive_ids": DRIVE_ID}), "[]", "{"):
            with self.subTest(overlay=text):
                if text is not None:
                    self.overlay.write_text(text)
                self.assert_fails()

    def test_a_guard_that_allows_the_write_or_refuses_all_fails(self):
        self.overlay.write_text(json.dumps({"drive_ids": [DRIVE_ID]}))
        refuses_all = json.dumps({"hookSpecificOutput": {
            "permissionDecision": "deny", "permissionDecisionReason": "cannot read the list"}})
        for body in ("", "raise SystemExit(1)", f"print({refuses_all!r})"):
            with self.subTest(guard=body):
                (self.folder / "aaif_guard.py").write_text(body + "\n")
                self.assert_fails()

    def test_a_machine_that_wires_no_guard_prints_nothing(self):
        self.settings.write_text("{}")
        self.assertEqual(self.doctor()[1], [])


if __name__ == "__main__":
    unittest.main()
