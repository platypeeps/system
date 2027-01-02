"""Tests for the hub's plugin step of `repo-sync.sh follow` (sd:15527).

Every hub pass brings each registered plugin checkout to its upstream with
`sd plugin update`. The `sd` here is the gate's pinned pack, reading a
registry in the fixture's home, so the cases hold the real verb's contract.
Each case is NEW: written before the step and seen to fail without it, but
for the PIN cases, which hold that the step leaves a checkout alone.
"""

import http.server
import json
import pathlib
import sys
import threading
import unittest

FOLDER = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(FOLDER), str(FOLDER / "tests")]
import plugin_update  # noqa: E402
from test_follow import FollowFixture  # noqa: E402
from test_refresh_migrate import source_pack  # noqa: E402

ATTENTION = "SD_REPORT_ATTENTION"
#: The plugin interface the pinned pack serves, as this repository's own plugin names it: the pack refuses another.
INTERFACE = json.loads((FOLDER.parent / "sd-plugin.json").read_text())["interface"]


def manifest(prefix, **more):
    return json.dumps({"prefix": prefix, "interface": INTERFACE, **more})


class PluginFixture(FollowFixture):
    def __init__(self):
        super().__init__()
        sd = self.sd_pack / "bin" / "sd"
        sd.rename(self.sd_pack / "bin" / "sd-stub")
        sd.write_text('#!/bin/sh\n[ "$1" != plugin ] || { [ -z "${SD_BROKEN:-}" ] || { echo "sd: broken" >&2; exit 1; }\n'
                      f'  exec "{source_pack()}/bin/sd" "$@"; }}\nexec "$(dirname "$0")/sd-stub" "$@"\n')
        sd.chmod(0o755)
        # bin/sd runs `env python3`; this run's interpreter is new enough.
        (self.bin / "python3").symlink_to(sys.executable)
        self.config = self.tmp / "home" / ".config"
        self.record = self.tmp / "state" / "system" / "repo-sync" / "plugin-failures.json"

    def register(self, *roots):
        path = self.config / "sd-ai-command-pack" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        held = json.loads(path.read_text())["plugins"] if path.exists() else []
        path.write_text(json.dumps({"plugins": held + [str(pathlib.Path(r).resolve()) for r in roots]}))

    def plugin(self, name, **files):
        """A registered plugin's checkout, on main at its origin."""
        repo = self.repo(f"p/{name}")
        self.commit(repo, "sd-plugin.json", manifest(name), "manifest")
        self.git(repo, "push", "-q", "origin", "main")
        self.register(repo)
        return repo

    def follow(self, expect=0, **env):
        result = self.run("follow", expect=expect, extra_env={"XDG_CONFIG_HOME": str(self.config), **env})
        return result.stdout + result.stderr


class Dashboard(http.server.BaseHTTPRequestHandler):
    """The pack's Settings as the step meets it: a page that opens a session, the
    loaded commits, and the restart, which a request without that session or
    its origin does not reach (dashboard/sd_dashboard/server.py, sd:15418)."""

    TOKEN = "a" * 64

    def log_message(self, *args):
        pass

    def send(self, status, body, **headers):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def trusted(self):
        return self.headers["Cookie"] == "sd_session=s.1" and self.headers["Host"] == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if self.path == "/settings":
            return self.send(200, f'<head><meta name="sd-csrf" content="{self.TOKEN}"></head>'.encode(),
                             Set_Cookie="sd_session=s.1; Path=/; HttpOnly")
        if not self.trusted():
            return self.send(403, {"error": "Reload the page"})
        return self.send(200, self.server.document())

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if not self.trusted() or self.headers["X-SD-CSRF"] != self.TOKEN or self.path != "/api/settings/restart" or (
                self.headers["Origin"] != f"http://127.0.0.1:{self.server.server_port}"):
            return self.send(403, {"error": "Open the dashboard again before saving."})
        self.server.asked += 1
        if self.server.refuses:
            return self.send(409, {"error": self.server.refuses})
        self.server.start()
        return self.send(202, {"restarting": True})


class DashboardServer(http.server.HTTPServer):
    """`loaded` is each plugin's commit at the last start; `skipped` names one whose pages it did not load."""

    def __init__(self, f, *repos):
        super().__init__(("127.0.0.1", 0), Dashboard)
        self.f, self.repos, self.asked, self.refuses, self.skipped, self.answer = f, repos, 0, "", (), None
        self.start()
        config = f.tmp / "home" / ".config" / "sd" / "dashboard.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"port": self.server_port}))
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def start(self):
        self.loaded = {repo: self.f.head(repo) for repo in self.repos}

    def document(self):
        if self.answer is not None:
            return self.answer
        root = {repo: str(pathlib.Path(repo).resolve()) for repo in self.repos}
        return {"installed": [{"root": root[r], "loaded_head": None if r in self.skipped else self.loaded[r]} for r in self.repos],
                "restart": [{"name": "x", "root": root[r], "change": "updated"} for r in self.repos
                            if self.f.head(r) != self.loaded[r]]}


class PluginUpdateTest(unittest.TestCase):
    def dashboard(self, f, *repos):
        server = DashboardServer(f, *repos)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def fixture(self):
        f = PluginFixture()
        self.addCleanup(f.destroy)
        return f

    def lines(self, out, repo):
        return [line for line in out.splitlines() if str(pathlib.Path(repo).resolve()) in line]

    def assert_skipped(self, f, repo, why):
        before = f.head(repo), f.branch(repo), f.git(repo, "status", "--porcelain")
        out = f.follow()
        said = self.lines(out, repo)
        self.assertEqual(1, len(said), out)
        self.assertIn("skipped", said[0])
        self.assertIn(why, said[0])
        self.assertNotIn(ATTENTION, out)
        self.assertEqual(before, (f.head(repo), f.branch(repo), f.git(repo, "status", "--porcelain")))

    def test_behind_and_clean_moves(self):
        f = self.fixture()
        repo = f.plugin("alpha")
        new = f.advance_origin(repo, "sources.json", "[]\n")

        out = f.follow()

        self.assertEqual((new, "main"), (f.head(repo), f.branch(repo)))
        self.assertEqual(1, len(self.lines(out, repo)), out)
        self.assertNotIn(ATTENTION, out)

    def test_python_or_a_manifest_restarts_the_dashboard_once(self):
        for path, body in (("pages/añadir page.py", "x = 1\n"), ("sd-plugin.json", manifest("alpha", description="new"))):
            with self.subTest(path):
                f = self.fixture()
                repo = f.plugin("alpha")
                board = self.dashboard(f, repo)
                new = f.advance_origin(repo, path, body)

                out = f.follow()

                self.assertEqual((1, new), (board.asked, board.loaded[repo]), out)
                self.assertIn("the dashboard restarts", out)
                self.assertNotIn(ATTENTION, out)
                self.assertNotIn("dashboard", f.follow())
                self.assertEqual(1, board.asked)

    def test_a_text_change_does_not_restart(self):
        """PIN. A plugin's page reads its text on each request."""
        f = self.fixture()
        repo = f.plugin("alpha")
        board = self.dashboard(f, repo)
        new = f.advance_origin(repo, "sources.json", "[]\n")

        out = f.follow()

        self.assertEqual((new, 0), (f.head(repo), board.asked), out)

    def test_a_pass_stopped_before_the_restart_restarts_on_the_next(self):
        """Python, then text: the last update's own output would say no restart."""
        f = self.fixture()
        repo = f.plugin("alpha")
        board = self.dashboard(f, repo)
        f.advance_origin(repo, "page.py", "x = 1\n")
        f.git(repo, "pull", "-q", "--ff-only")
        f.advance_origin(repo, "sources.json", "[]\n")

        f.follow()

        self.assertEqual(1, board.asked)

    def test_a_failed_probe_keeps_serving_and_is_named_once_per_commit(self):
        f = self.fixture()
        repo = f.plugin("alpha")
        board = self.dashboard(f, repo)
        board.refuses = "The new start would fail, so this one keeps serving: sd_db 9.1"
        old, new = f.head(repo), f.advance_origin(repo, "page.py", "x = 1\n")

        first, second = f.follow(), f.follow()

        said = [line for line in first.splitlines() if line.startswith(ATTENTION)]
        self.assertEqual(1, len(said), first)
        for word in (new[:12], str(repo.resolve()), "not served", "sd_db 9.1"):
            self.assertIn(word, said[0])
        self.assertNotIn(ATTENTION, second)
        self.assertIn("sd_db 9.1", second)
        self.assertEqual((2, old), (board.asked, board.loaded[repo]))
        f.advance_origin(repo, "page.py", "x = 2\n")
        self.assertEqual(1, f.follow().count(ATTENTION))
        board.refuses = ""
        self.assertIn("the dashboard restarts", f.follow())

    def test_a_loaded_commit_git_cannot_compare_restarts_once(self):
        """None for a plugin the dashboard skipped, whose change may be its fix; or one the checkout lost."""
        for why in ("skipped", "lost"):
            with self.subTest(why):
                f = self.fixture()
                repo = f.plugin("alpha")
                board = self.dashboard(f, repo)
                if why == "skipped":
                    board.skipped = (repo,)
                else:
                    board.loaded[repo] = "0" * 40
                f.advance_origin(repo, "page.html", "<p>fixed</p>\n")

                f.follow()
                f.follow()

                self.assertEqual(1, board.asked)

    def test_a_side_branch_does_not_restart(self):
        """PIN. Work by hand in the checkout is no update: each commit would drop the open pages."""
        f = self.fixture()
        repo = f.plugin("alpha")
        board = self.dashboard(f, repo)
        f.git(repo, "switch", "-q", "-c", "work")
        f.commit(repo, "page.py", "x = 1\n", "mine")

        f.follow()

        self.assertEqual(0, board.asked)

    def test_code_that_is_not_merged_does_not_restart_until_it_is(self):
        """A restart loads the working tree, so an unpushed commit or an edit would serve unfinished code."""
        for why in ("commits origin's default branch does not have", "uncommitted"):
            with self.subTest(why):
                f = self.fixture()
                repo = f.plugin("alpha")
                board = self.dashboard(f, repo)
                if why == "uncommitted":  # merged Python waits for the restart, beside an edit
                    f.advance_origin(repo, "page.py", "x = 1\n")
                    f.git(repo, "pull", "-q", "--ff-only")
                    (repo / "README").write_text("mine\n")
                else:
                    f.commit(repo, "page.py", "x = 1\n", "mine")

                out = f.follow()

                self.assertEqual(0, board.asked, out)
                self.assertIn(why, self.lines(out, repo)[0])
                self.assertNotIn(ATTENTION, out)
                f.git(repo, *(("checkout", "-q", "README") if why == "uncommitted" else ("push", "-q", "origin", "main")))
                f.follow()
                self.assertEqual(1, board.asked)

    def test_unmerged_code_in_another_checkout_holds_the_restart(self):
        """A restart loads every registered checkout as it is, not only the one that moved."""
        for case, why in (("edit", "uncommitted"), ("commit", "commits origin"), ("branch", "commits origin"),
                          ("diverged", "commits origin")):
            with self.subTest(case):
                f = self.fixture()
                merged, other = f.plugin("alpha"), f.plugin("beta")
                board = self.dashboard(f, merged, other)
                if case == "edit":
                    (other / "page.py").write_text("x = 1\n")
                else:
                    if case == "branch":
                        f.git(other, "switch", "-q", "-c", "work")
                    f.commit(other, "page.py", "x = 1\n", "mine")
                    if case == "diverged":
                        f.advance_origin(other)
                new = f.advance_origin(merged, "page.py", "x = 1\n")

                out = f.follow()

                self.assertEqual((new, 0), (f.head(merged), board.asked), out)
                said = [line for line in out.splitlines() if "does not restart" in line]
                self.assertEqual(1, len(said), out)
                for word in (str(merged.resolve()), f"{other.resolve()} has {why}"):
                    self.assertIn(word, said[0])
                if case == "edit":
                    (other / "page.py").unlink()
                else:
                    f.git(other, *(("switch", "-q", "main") if case == "branch" else ("reset", "-q", "--hard", "origin/main")))
                f.follow()
                self.assertEqual(1, board.asked)

    def test_a_branch_the_dashboard_serves_already_holds_no_restart(self):
        """PIN. The operator restarted onto it by hand, so a restart loads nothing new from it."""
        f = self.fixture()
        merged, other = f.plugin("alpha"), f.plugin("beta")
        f.git(other, "switch", "-q", "-c", "work")
        f.commit(other, "page.py", "x = 1\n", "mine")
        board = self.dashboard(f, merged, other)
        f.advance_origin(merged, "page.py", "x = 1\n")

        f.follow()

        self.assertEqual(1, board.asked)

    def test_a_dashboard_that_is_down_is_a_plain_line(self):
        """It reads the checkouts when it starts, so nothing is lost."""
        f = self.fixture()
        repo = f.plugin("alpha")
        board = self.dashboard(f, repo)
        board.shutdown()
        board.server_close()
        new = f.advance_origin(repo, "page.py", "x = 1\n")

        out = f.follow()

        self.assertEqual(new, f.head(repo))
        self.assertIn("the dashboard is not running", out)
        self.assertNotIn(ATTENTION, out)

    def test_an_answer_of_another_shape_is_named_once(self):
        for answer in ([], {"installed": None, "plugins_reason": "sd: broken"}, {"installed": [3], "restart": []}):
            with self.subTest(answer):
                f = self.fixture()
                board = self.dashboard(f, f.plugin("alpha"))
                board.answer = answer

                self.assertEqual([1, 0], [f.follow().count(ATTENTION) for _ in range(2)])
                self.assertEqual(0, board.asked)

    def test_current_is_silent_dirty_or_not(self):
        """PIN. No line names a checkout with nothing to take."""
        f = self.fixture()
        repo = f.plugin("alpha")
        (repo / "note").write_text("mine\n")

        self.assertEqual([], self.lines(f.follow(), repo))

    def test_dirty_side_branch_detached_and_locked_stay_untouched(self):
        for why in ("uncommitted", "on work", "detached", "index.lock"):
            with self.subTest(why):
                f = self.fixture()
                repo = f.plugin("alpha")
                f.advance_origin(repo)
                if why == "uncommitted":
                    (repo / "README").write_text("mine\n")
                elif why == "on work":  # its upstream is origin/main: sd would move it
                    f.git(repo, "switch", "-q", "-c", "work", "--track", "origin/main")
                elif why == "detached":
                    f.pin(repo)
                else:
                    (repo / ".git" / "index.lock").touch()
                self.assert_skipped(f, repo, why)

    def test_a_bad_manifest_is_named_once_per_commit_and_the_next_still_moves(self):
        f = self.fixture()
        bad, good = f.plugin("alpha"), f.plugin("beta")
        before = f.head(bad)
        broken = f.advance_origin(bad, "sd-plugin.json", "not json\n")
        new = f.advance_origin(good)

        first, second = f.follow(), f.follow()

        self.assertEqual((before, "main"), (f.head(bad), f.branch(bad)))
        self.assertEqual(new, f.head(good))
        said = [line for line in first.splitlines() if line.startswith(ATTENTION)]
        self.assertEqual(1, len(said), first)
        self.assertIn(broken[:12], said[0])
        self.assertIn("is refused", said[0])
        self.assertNotIn(ATTENTION, second)
        self.assertEqual(1, len(self.lines(second, bad)), second)
        f.advance_origin(bad, "sd-plugin.json", "still not json\n")
        self.assertEqual(1, f.follow().count(ATTENTION))

    def test_a_failed_fetch_is_named_once_and_does_not_hide_a_failed_update(self):
        f = self.fixture()
        repo, good = f.plugin("alpha"), f.plugin("beta")
        origin = pathlib.Path(f.bare(repo))
        f.advance_origin(repo, "sd-plugin.json", "not json\n")
        f.git(repo, "fetch", "-q")
        new = f.advance_origin(good)
        origin.rename(f"{origin}.gone")

        first, second = f.follow(), f.follow()

        self.assertEqual(1, first.count(ATTENTION), first)
        self.assertIn("git fetch", first)
        self.assertNotIn(ATTENTION, second)
        self.assertEqual(new, f.head(good))
        pathlib.Path(f"{origin}.gone").rename(origin)
        self.assertEqual(1, f.follow().count(ATTENTION))

    def test_an_unreadable_record_still_names_the_failure_and_is_replaced(self):
        for held in ("not json", "[]", '{"%s": 3}'):
            with self.subTest(held):
                f = self.fixture()
                repo = f.plugin("alpha")
                f.advance_origin(repo, "sd-plugin.json", "not json\n")
                f.record.parent.mkdir(parents=True)
                f.record.write_text(held.replace("%s", str(repo.resolve())))

                self.assertEqual([1, 0], [f.follow().count(ATTENTION) for _ in range(2)])

    def test_unfinished_code_in_system_or_the_pack_holds_the_restart(self):
        """Lane review of sd:15529: neither is updated here, but a restart loads a plugin in it all the same."""
        for name in ("system_repo", "pack_repo"):
            with self.subTest(name):
                f = self.fixture()
                merged, own = f.plugin("alpha"), getattr(f, name)()
                f.commit(own, "sd-plugin.json", manifest("own"), "manifest")
                f.git(own, "push", "-q", "origin", "main")
                f.register(own)
                board = self.dashboard(f, merged, own)
                (own / "sd-plugin.json").write_text(manifest("own", description="mine"))
                f.advance_origin(merged, "page.py", "x = 1\n")

                out = f.follow()

                self.assertEqual(0, board.asked, out)
                self.assertIn(f"{own.resolve()} has uncommitted", out)
                f.git(own, "checkout", "-q", "--", "sd-plugin.json")
                f.follow()
                self.assertEqual(1, board.asked)

    def test_system_and_the_pack_are_never_touched(self):
        """PIN. Both registered, on main and behind: not even fetched."""
        f = self.fixture()
        system, pack = f.system_repo(), f.pack_repo()
        f.register(system, pack)
        before = [f.head(system), f.head(pack)]
        for repo in (system, pack):
            f.commit(repo, "sd-plugin.json", manifest(repo.name), "manifest")
            f.git(repo, "push", "-q", "origin", "main")
            f.git(repo, "reset", "-q", "--keep", "HEAD~1")
            f.advance_origin(repo)

        out = f.follow()

        self.assertEqual(before, [f.head(system), f.head(pack)])
        self.assertEqual([], self.lines(out, system) + self.lines(out, pack))
        self.assertFalse([v for v in f.git_verbs() if " fetch " in f"{v} "])

    def satellite(self, *names):
        """A satellite at the hub's pair, with the plugin checkouts `names`; follow's `pin` names the plugins."""
        f = self.fixture()
        system, pack, plugins = f.system_repo(), f.pack_repo(), [f.plugin(name) for name in names]
        f.pin(system)
        f.pin(pack)
        f.satellite()

        def pin(*shas):
            f.set_hub_pin(system, f.head(system), body="\n".join(
                ["hub-pin", "", f"pack={f.head(pack)}", "", *(f"plugin={sha}" for sha in shas)]))
        return f, pin, plugins

    def test_a_satellite_moves_a_clean_plugin_to_the_pinned_commit(self):
        """sd:16206. To what the hub serves, not to origin's newer main; the branch stays, so a later
        pass, or `sd plugin update` by hand, still moves it. A pass at the pin says nothing and fetches nothing."""
        f, pin, (alpha, beta) = self.satellite("alpha", "beta")
        pinned = [f.advance_origin(alpha), f.advance_origin(beta)]
        later = f.advance_origin(alpha, "later2")
        pin(*pinned)

        out = f.follow()

        self.assertEqual(pinned, [f.head(alpha), f.head(beta)], out)
        self.assertEqual(["main", "main"], [f.branch(alpha), f.branch(beta)])
        self.assertEqual([1, 1], [len(self.lines(out, repo)) for repo in (alpha, beta)], out)
        self.assertNotIn(ATTENTION, out)
        f.git_log.unlink()
        out = f.follow()
        self.assertEqual([], self.lines(out, alpha) + self.lines(out, beta))
        self.assertFalse([v for v in f.git_log.read_text().splitlines() if " fetch " in v and str(alpha.resolve()) in v])
        pin(later, pinned[1])
        f.follow()
        self.assertEqual(later, f.head(alpha))

    def test_a_satellite_moves_plugins_once_when_the_pair_drains(self):
        """sd:16206. The drained child follows again; the plugin step ran before it."""
        f, pin, (alpha,) = self.satellite("alpha")
        system = f.root / "a/system"
        new = f.advance_origin(alpha)
        (alpha / "README").write_text("mine\n")
        f.set_hub_pin(system, f.advance_origin(system), body=f"hub-pin\n\npack={f.head(f.root / 'a/pack')}\nplugin={new}")

        out = f.follow()

        self.assertIn("lanes held", out)
        self.assertEqual(1, len(self.lines(out, alpha)), out)

    def test_a_satellite_leaves_and_names_a_plugin_it_cannot_fast_forward(self):
        for why in ("uncommitted", "holds commits", "ahead", "on work", "detached", "index.lock"):
            with self.subTest(why):
                f, pin, (repo,) = self.satellite("alpha")
                pin(f.advance_origin(repo))
                if why == "uncommitted":
                    (repo / "README").write_text("mine\n")
                elif why == "holds commits":
                    f.commit(repo, "mine", "mine\n", "mine")
                elif why == "ahead":
                    f.advance_origin(repo, "later2")
                    f.git(repo, "pull", "-q", "--ff-only")
                elif why == "on work":
                    f.git(repo, "switch", "-q", "-c", "work", "--track", "origin/main")
                elif why == "detached":
                    f.pin(repo)
                else:
                    (repo / ".git" / "index.lock").touch()
                self.assert_skipped(f, repo, "holds commits" if why == "ahead" else why)

    def test_a_satellite_plugin_the_pin_does_not_name_is_left_and_named(self):
        """A plugin only this machine registers, or a commit no default branch holds."""
        f, pin, (repo, other) = self.satellite("alpha", "beta")
        f.git(repo, "switch", "-q", "-c", "side")
        side = f.commit(repo, "side", "side\n", "side")
        f.git(repo, "push", "-q", "origin", "side")
        f.git(repo, "switch", "-q", "main")
        pin(f.head(other), side)
        self.assert_skipped(f, repo, "the hub's pin names no commit")

    def pinned_and_behind(self):
        """A satellite whose follow put alpha at the pin, with a newer commit on each plugin's origin; beta is its own."""
        f, pin, (alpha, beta) = self.satellite("alpha", "beta")
        at = f.advance_origin(alpha)
        pin(at)
        f.follow()
        self.assertEqual(at, f.head(alpha))
        return f, alpha, beta, at, f.advance_origin(alpha, "later2"), f.advance_origin(beta)

    def sync(self, f, expect=0, **env):
        result = f.run("sync", expect=expect, extra_env={"XDG_CONFIG_HOME": str(f.config), **env})
        return result.stdout + result.stderr

    def test_sync_on_a_satellite_never_pulls_a_plugin_past_the_pin(self):
        """Lane review of sd:16206: the nightly pull passed the pin, and follow never moves one back.
        A plugin the pin does not name is this machine's own, so sync still pulls it."""
        f, alpha, beta, at, later, own = self.pinned_and_behind()

        out = self.sync(f)

        self.assertEqual((at, own), (f.head(alpha), f.head(beta)), out)
        self.assertEqual(later, f.git(alpha, "rev-parse", "origin/main"))
        self.assertIn("1 behind origin/main; not pulled (repo-sync.sh follow moves it)", out)
        # sd:16254: past the pin, follow would name it as holding commits the pin lacks.
        self.assertEqual([], self.lines(f.follow(), alpha))
        self.assertEqual(at, f.head(alpha))

    def test_sync_that_cannot_list_the_plugins_pulls_none_and_fails(self):
        f, alpha, beta, at, _, _ = self.pinned_and_behind()
        before, plain = f.head(beta), f.repo("a/plain")
        new = f.advance_origin(plain)

        out = self.sync(f, expect=1, SD_BROKEN="1")

        self.assertEqual((at, before, new), (f.head(alpha), f.head(beta), f.head(plain)), out)
        self.assertIn("plugin checkouts not listed", out)

    def test_sync_leaves_a_plugin_it_cannot_fetch_to_follow(self):
        f, alpha, _, at, _, _ = self.pinned_and_behind()
        origin = pathlib.Path(f.bare(alpha))
        origin.rename(f"{origin}.gone")

        out = self.sync(f, expect=1)

        self.assertEqual(at, f.head(alpha))
        self.assertIn("(fetch; on main at", out)

    def test_a_satellite_whose_pin_names_no_plugin_does_nothing(self):
        """PIN. A hub before sd:16206 publishes none."""
        f, pin, (repo,) = self.satellite("alpha")
        before = f.head(repo)
        f.advance_origin(repo)
        pin()

        out = f.follow()

        self.assertEqual((before, []), (f.head(repo), self.lines(out, repo)))

    def test_a_pin_with_a_broken_plugin_line_is_named_and_the_pair_moves(self):
        """The tag is another machine's text: a word that is no commit id reaches no git."""
        for word in ("--upload-pack=x", "*", "abc"):
            with self.subTest(word):
                f, _, (repo,) = self.satellite("alpha")
                system, before = f.root / "a/system", f.head(repo)
                new = f.advance_origin(system)
                f.set_hub_pin(system, new, body=f"hub-pin\n\npack={f.head(f.root / 'a/pack')}\nplugin={word}")

                out = f.follow()

                self.assertEqual((new, before), (f.head(system), f.head(repo)), out)
                self.assertEqual(1, out.count(ATTENTION), out)

    def test_a_satellite_plugin_it_cannot_fetch_is_named_once_and_the_pair_moves(self):
        f, _, (repo, other) = self.satellite("alpha", "beta")
        system = f.root / "a/system"
        new, news = f.advance_origin(system), [f.advance_origin(repo), f.advance_origin(other)]
        f.set_hub_pin(system, new, body="\n".join(
            ["hub-pin", "", f"pack={f.head(f.root / 'a/pack')}", *(f"plugin={sha}" for sha in news)]))
        origin = pathlib.Path(f.bare(repo))
        origin.rename(f"{origin}.gone")

        first, second = f.follow(), f.follow()

        self.assertEqual((new, news[1]), (f.head(system), f.head(other)), first)
        self.assertEqual([1, 0], [first.count(ATTENTION), second.count(ATTENTION)], first)
        self.assertIn("git fetch", first)

    def hub(self, *names):
        """A hub whose refresh moves system and the pack; `tag` reads the hub-pin message it published."""
        f = self.fixture()
        system, pack, plugins = f.system_repo(), f.pack_repo(), [f.plugin(name) for name in names]
        for repo in (system, pack):
            f.pin(repo)
            f.advance_origin(repo)

        def refresh(**env):
            return f.run("refresh", extra_env={"XDG_CONFIG_HOME": str(f.config), **env}).stdout
        return f, refresh, plugins, lambda: f.git(f.bare(system), "for-each-ref", "--format=%(contents)", "refs/tags/hub-pin")

    def test_the_hub_pin_names_each_merged_plugin_commit_and_nothing_else(self):
        """The tag is public: it holds commit ids, and no name, folder or address of a plugin."""
        f, refresh, (alpha, beta), tag = self.hub("alpha", "beta")
        merged = f.head(alpha)
        f.commit(beta, "mine", "mine\n", "mine")  # not on origin: no satellite could take it
        f.register(f.tmp / "no-plugin-here")  # the list names it in words

        refresh()

        lines = tag().splitlines()
        self.assertEqual([f"plugin={merged}"], [line for line in lines if line.startswith("plugin=")])
        self.assertEqual([], [line for line in lines if line and not line.startswith(("hub-pin: ", "pack=", "plugin="))])

    def test_a_hub_that_cannot_list_its_plugins_still_publishes_the_pair(self):
        f, refresh, _, tag = self.hub("alpha")

        out = refresh(SD_BROKEN="1")

        self.assertIn("pack=", tag())
        self.assertNotIn("plugin=", tag())
        self.assertIn("hub-pin names no plugin", out)

    def test_two_plugins_in_one_checkout_move_once(self):
        f = self.fixture()
        repo = f.plugin("alpha")
        (repo / "sub").mkdir()
        f.commit(repo, "sub/sd-plugin.json", manifest("sub"), "second")
        f.git(repo, "push", "-q", "origin", "main")
        f.register(repo / "sub")
        new = f.advance_origin(repo)

        out = f.follow()

        self.assertEqual(new, f.head(repo))
        self.assertEqual(1, len(self.lines(out, repo)), out)

    def test_an_update_cut_off_at_its_upstream_is_finished(self):
        """sd was stopped after the checkout moved and before it validated:
        HEAD is at the upstream, and only sd's journal says it is not done."""
        f = self.fixture()
        repo = f.plugin("alpha")
        old = f.head(repo)
        new = f.advance_origin(repo, "sd-plugin.json", "not json\n")
        f.git(repo, "pull", "-q", "--ff-only")
        (repo / ".git" / "sd-plugin-update.json").write_text(json.dumps(
            {"old": old, "branch": "main", "targets": [new], "prefixes": {str(repo.resolve()): "alpha"}}))

        out = f.follow()

        self.assertEqual((old, "main"), (f.head(repo), f.branch(repo)), out)
        self.assertEqual(1, out.count(ATTENTION))

    def test_a_deferred_refresh_runs_too(self):
        f = self.fixture()
        system, pack, repo = f.system_repo(), f.pack_repo(), f.plugin("alpha")
        for hub in (system, pack):
            f.pin(hub)
        marker = f.tmp / "state" / "repo-sync" / "refresh-deferred"
        marker.parent.mkdir(parents=True)
        marker.write_text("deferred\n")
        news = [f.advance_origin(r) for r in (repo, system, pack)]

        f.follow()

        self.assertEqual(news, [f.head(r) for r in (repo, system, pack)])
        self.assertFalse(marker.exists())

    def test_a_list_that_fails_is_named_once(self):
        f = self.fixture()
        first, second = f.follow(SD_BROKEN="1"), f.follow(SD_BROKEN="1")

        self.assertIn("sd: broken", first)
        self.assertEqual([1, 0], [first.count(ATTENTION), second.count(ATTENTION)])

    def test_a_checkout_git_does_not_read_holds_the_restart(self):
        """Not known to be merged, so it is not loaded."""
        f = self.fixture()

        self.assertIn("a state git did not read (git status: fatal: ", plugin_update.unmerged(str(f.tmp), False))

    def test_a_step_past_its_bound_ends_and_says_so(self):
        code, _, why = plugin_update.run(1, "sleep", "30")

        self.assertEqual((124, "timed out after 1s: sleep 30"), (code, why))


if __name__ == "__main__":
    unittest.main()
