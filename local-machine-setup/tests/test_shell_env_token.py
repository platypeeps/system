"""The tooling stage keeps env.sh's per-account claude token block (sd:9905).

Headless claude reads CUSTOM_CLAUDE_CODE_OAUTH_TOKEN from env.sh. The old
one-line export read one Keychain item for every account; the block reads the
item of the account cswap made active, the plain item its fallback. The stage
turns the old line into the block between marker comments, once, and changes
no other line. A block written by hand is left alone; one that reads by
email alone is drift, and the stage prints the block to paste. A line with a
value of its own is named by number only and never touched.
"""

from tests import test_claude_settings as base

OLD = ('export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="$(security find-generic-password '
       '-s claude-code-oauth-token -w 2>/dev/null)"\n')
BEFORE = "# keys\nexport OTHER_KEY=change-me\n"
AFTER = "export LAST_KEY=change-me\n"
START = "# >>> machine-setup: claude token per cswap account (sd:9905)"
END = "# <<< machine-setup: claude token per cswap account"


class TokenBlock(base.SyntheticHome):
    def setUp(self):
        super().setUp()
        self.env_sh = self.home / ".config/shell/env.sh"
        self.env_sh.parent.mkdir(parents=True)

    def write(self, text):
        self.env_sh.write_text(text)
        self.env_sh.chmod(0o600)

    def test_a_dry_run_names_the_old_line_and_writes_nothing(self):
        self.write(BEFORE + OLD + AFTER)
        out = self.run_tooling()
        self.assertIn("DIFFERS ~/.config/shell/env.sh line 3", out)
        self.assertEqual(self.env_sh.read_text(), BEFORE + OLD + AFTER)

    def test_apply_turns_the_old_line_into_the_block_once(self):
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        text = self.env_sh.read_text()
        self.assertTrue(text.startswith(BEFORE + START + "\n"), text)
        self.assertTrue(text.endswith(END + "\n" + AFTER), text)
        self.assertNotIn(OLD, text)
        self.assertIn('"claude-code-oauth-token-$_cc_acct"', text)
        self.assertIn("-s claude-code-oauth-token -w", text)
        self.assertEqual(oct(self.env_sh.stat().st_mode & 0o777), "0o600")
        out = self.run_tooling("--apply")
        self.assertIn("ok      ~/.config/shell/env.sh reads the claude token per account", out)
        self.assertEqual(self.env_sh.read_text(), text)

    def test_the_block_sources_and_exports_the_active_accounts_key(self):
        import subprocess
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        (self.home / ".claude.json").write_text(
            '{"oauthAccount": {"emailAddress": "a@example.test", "organizationUuid": "org-a"}}')
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n[ "$3 $5" = "claude-code-oauth-token-a@example.test org-a" ] && echo tok-a && exit 0\n'
                        '[ "$3" = claude-code-oauth-token ] && echo tok-plain && exit 0\nexit 44\n')
        run = subprocess.run(["/bin/sh", "-c", f'. "{self.env_sh}"; echo "$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                             env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.stdout, "tok-a\n", run.stderr)
        (self.home / ".claude.json").write_text(
            '{"oauthAccount": {"emailAddress": "b@example.test", "organizationUuid": "org-b"}}')
        run = subprocess.run(["/bin/sh", "-c", f'. "{self.env_sh}"; echo "$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                             env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.stdout, "tok-plain\n", run.stderr)

    def test_the_block_falls_back_under_set_e_with_no_account(self):
        import subprocess
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n[ "$3" = claude-code-oauth-token ] && echo tok-plain && exit 0\nexit 44\n')
        for claude_json in (None, '{"other": 1}'):
            if claude_json is not None:
                (self.home / ".claude.json").write_text(claude_json)
            for shell in ("/bin/sh", "/bin/bash"):
                run = subprocess.run([shell, "-e", "-c",
                                      f'. "{self.env_sh}"; echo "$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                                     env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                                     capture_output=True, text=True, check=False)
                self.assertEqual((run.returncode, run.stdout), (0, "tok-plain\n"),
                                 f"{shell} {claude_json}: {run.stderr}")

    def test_a_hand_written_email_only_block_is_named_and_untouched(self):
        hub = ('_cc_acct="$(/usr/bin/plutil -extract oauthAccount.emailAddress raw -o - '
               '"$HOME/.claude.json" 2>/dev/null)"\n'
               'export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="$( { [ -n "$_cc_acct" ] && security '
               'find-generic-password -s "claude-code-oauth-token-$_cc_acct" -w 2>/dev/null; } '
               '|| security find-generic-password -s claude-code-oauth-token -w 2>/dev/null)"\n'
               'unset _cc_acct\n')
        self.write(BEFORE + hub + AFTER)
        out = self.run_tooling("--apply")
        # By email alone, cswap's org-keyed items are shadowed by an older
        # same-name item (sd:9940): drift, with the block to paste.
        self.assertIn("DIFFERS ~/.config/shell/env.sh line 4 reads the claude token by email alone", out)
        self.assertIn(START, out)
        self.assertIn('-a "$_cc_org" -w', out)
        self.assertNotIn("reads the claude token per account", out)
        self.assertEqual(self.env_sh.read_text(), BEFORE + hub + AFTER)
        # The marker comment alone does not make an email-only read ok.
        self.write(BEFORE + START + "\n" + hub + END + "\n" + AFTER)
        out = self.run_tooling("--apply")
        self.assertIn("DIFFERS ~/.config/shell/env.sh line 5 reads the claude token by email alone", out)
        self.assertNotIn("reads the claude token per account", out)
        org = hub.replace('-s "claude-code-oauth-token-$_cc_acct" -w',
                          '-s "claude-code-oauth-token-$_cc_acct" -a "$_cc_org" -w')
        self.write(BEFORE + org + AFTER)
        out = self.run_tooling("--apply")
        self.assertIn("ok      ~/.config/shell/env.sh reads the claude token per account", out)
        self.assertEqual(self.env_sh.read_text(), BEFORE + org + AFTER)

    def test_a_line_with_its_own_value_is_named_by_number_and_kept(self):
        own = "export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-literal-value\n"
        self.write(BEFORE + own + AFTER)
        out = self.run_tooling("--apply")
        self.assertIn("WARN    ~/.config/shell/env.sh line 3", out)
        self.assertNotIn("tok-literal-value", out)
        self.assertEqual(self.env_sh.read_text(), BEFORE + own + AFTER)

    def test_a_failed_splice_keeps_env_sh_whole(self):
        # The splice fails after writing part of the temp file.
        base.write_exec(self.stubs / "awk",
                        '#!/bin/sh\n[ -z "$CTW_OLD" ] || { echo partial; exit 1; }\n'
                        'exec /usr/bin/awk "$@"\n')
        self.write(BEFORE + OLD + AFTER)
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_block_write", str(failed.exception))
        self.assertEqual(self.env_sh.read_text(), BEFORE + OLD + AFTER)
        self.assertEqual(sorted(p.name for p in self.env_sh.parent.iterdir()), ["env.sh"])

    def test_an_edit_after_the_check_replaces_the_old_line_by_text(self):
        # sd:13077: a line saved above the old export after the stage read
        # its number; the write finds the export again by its text.
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        target.write_text(BEFORE + OLD + AFTER)
        self.env_sh.symlink_to(target)
        base.write_exec(self.stubs / "readlink",
                        f'#!/bin/sh\n{{ echo "export EARLY=change-me"; cat "{target}"; }} > "{target}.new"\n'
                        f'mv "{target}.new" "{target}"\nexec /usr/bin/readlink "$@"\n')
        self.run_tooling("--apply")
        after = target.read_text()
        self.assertTrue(after.startswith("export EARLY=change-me\n" + BEFORE + START + "\n"), after)
        self.assertTrue(after.endswith(END + "\n" + AFTER), after)
        self.assertNotIn(OLD, after)

    def test_an_edit_before_the_rename_wins_and_the_next_run_migrates(self):
        base.write_exec(self.stubs / "awk",
                        '#!/bin/sh\n[ -z "$CTW_OLD" ] || echo "export LATE=change-me" >> "$HOME/.config/shell/env.sh"\n'
                        'exec /usr/bin/awk "$@"\n')
        self.write(BEFORE + OLD + AFTER)
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_block_write", str(failed.exception))
        self.assertEqual(self.env_sh.read_text(), BEFORE + OLD + AFTER + "export LATE=change-me\n")
        self.assertEqual(sorted(p.name for p in self.env_sh.parent.iterdir()), ["env.sh"])
        (self.stubs / "awk").unlink()
        self.run_tooling("--apply")
        after = self.env_sh.read_text()
        self.assertNotIn(OLD, after)
        self.assertTrue(after.endswith(END + "\n" + AFTER + "export LATE=change-me\n"), after)

    def test_a_nul_byte_saved_after_the_check_is_kept(self):
        # awk drops a line's bytes from a NUL on: such a file is refused,
        # never rewritten short (sd:13077 review).
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        target.write_text(BEFORE + OLD + AFTER)
        self.env_sh.symlink_to(target)
        base.write_exec(self.stubs / "readlink",
                        f'#!/bin/sh\n{{ printf "a\\000b\\n"; cat "{target}"; }} > "{target}.new"\n'
                        f'mv "{target}.new" "{target}"\nexec /usr/bin/readlink "$@"\n')
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_block_write", str(failed.exception))
        self.assertEqual(target.read_bytes(), b"a\0b\n" + (BEFORE + OLD + AFTER).encode())
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["env.sh"])

    def test_a_second_old_export_saved_after_the_check_is_refused(self):
        # Two copies of the old export: which one the check meant is unknown.
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        target.write_text(BEFORE + OLD + AFTER)
        self.env_sh.symlink_to(target)
        base.write_exec(self.stubs / "readlink",
                        f'#!/bin/sh\n{{ cat "{target}"; printf "%s" \'{OLD}\'; }} > "{target}.new"\n'
                        f'mv "{target}.new" "{target}"\nexec /usr/bin/readlink "$@"\n')
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_block_write", str(failed.exception))
        self.assertEqual(target.read_text(), BEFORE + OLD + AFTER + OLD)

    def test_the_old_line_first_in_env_sh_is_migrated(self):
        self.write(OLD + AFTER)
        self.run_tooling("--apply")
        text = self.env_sh.read_text()
        self.assertTrue(text.startswith(START + "\n"), text)
        self.assertTrue(text.endswith(END + "\n" + AFTER), text)
        self.assertNotIn(OLD, text)

    def test_a_symlinked_env_sh_is_migrated_in_its_target(self):
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        target.write_text(BEFORE + OLD + AFTER)
        target.chmod(0o600)
        self.env_sh.symlink_to("../../dotfiles/env.sh")
        self.run_tooling("--apply")
        self.assertTrue(self.env_sh.is_symlink())
        text = target.read_text()
        self.assertIn(START, text)
        self.assertNotIn(OLD, text)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["env.sh"])

    def test_the_block_loads_the_item_of_the_email_and_organization(self):
        # Two accounts with one email in two organizations hold two items,
        # told apart by the account field; each loads its own.
        import subprocess
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n'
                        'case "$*" in\n'
                        '  "find-generic-password -s claude-code-oauth-token-a@example.test -a org-1 -w") echo tok-1 ;;\n'
                        '  "find-generic-password -s claude-code-oauth-token-a@example.test -a org-2 -w") echo tok-2 ;;\n'
                        '  "find-generic-password -s claude-code-oauth-token-a@example.test -w") echo tok-first ;;\n'
                        '  "find-generic-password -s claude-code-oauth-token -w") echo tok-plain ;;\n'
                        '  *) exit 44 ;;\n'
                        'esac\n')
        for org, want in (("org-1", "tok-1"), ("org-2", "tok-2"), ("org-3", "tok-plain")):
            (self.home / ".claude.json").write_text(
                '{"oauthAccount": {"emailAddress": "a@example.test", "organizationUuid": "%s"}}' % org)
            run = subprocess.run(["/bin/sh", "-e", "-c", f'. "{self.env_sh}"; echo "$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                                 env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                                 capture_output=True, text=True, check=False)
            self.assertEqual((run.returncode, run.stdout), (0, want + "\n"), f"{org}: {run.stderr}")

    def test_a_traced_shell_sourcing_the_block_prints_no_key(self):
        # The Bash profile and zsh source env.sh directly, past
        # st_shell_env: the block itself turns xtrace off and back on.
        import shutil
        import subprocess
        import sys
        # zsh is the macOS login shell; a Linux runner may lack it.
        zsh = shutil.which("zsh")
        if sys.platform == "darwin":
            self.assertIsNotNone(zsh, "macOS ships zsh")
        shells = ["/bin/bash", "/bin/sh"] + ([zsh] if zsh else [])
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n[ "$5" = org-a ] && echo synthetic-key && exit 0\n'
                        '[ "$3" = claude-code-oauth-token ] && echo synthetic-plain && exit 0\nexit 44\n')
        accounts = (
            ('{"oauthAccount": {"emailAddress": "a@example.test", "organizationUuid": "org-a"}}',
             "synthetic-key"),
            ('{"other": 1}', "synthetic-plain"))
        for claude_json, want in accounts:
            (self.home / ".claude.json").write_text(claude_json)
            for shell in shells:
                run = subprocess.run(
                    [shell, "-x", "-c",
                     f'. "{self.env_sh}"; t=$-; set +x; '
                     'case $t in *x*) t=on;; *) t=off;; esac; '
                     'echo "$t $CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                    env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                    capture_output=True, text=True, check=False)
                self.assertEqual(run.stdout, f"on {want}\n", f"{shell}: {run.stderr}")
                self.assertNotIn("synthetic", run.stderr, f"{shell} traced the key")

    def test_the_block_reads_email_and_organization_from_one_snapshot(self):
        # cswap may swap ~/.claude.json between two reads; a mixed pair
        # names no item and falls back to the plain key. A FIFO serves
        # account A to the first open and account B to any second one.
        import os
        import subprocess
        import threading
        self.write(BEFORE + OLD + AFTER)
        self.run_tooling("--apply")
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n'
                        'case "$*" in\n'
                        '  "find-generic-password -s claude-code-oauth-token-a@example.test -a org-a -w") echo tok-a ;;\n'
                        '  "find-generic-password -s claude-code-oauth-token-b@example.test -a org-b -w") echo tok-b ;;\n'
                        '  "find-generic-password -s claude-code-oauth-token -w") echo tok-plain ;;\n'
                        '  *) exit 44 ;;\n'
                        'esac\n')
        # A slow cat holds the FIFO open past A's close, as a loaded
        # machine does; the writer must still give it A alone.
        base.write_exec(security / "cat",
                        '#!/bin/sh\n[ $# -eq 1 ] || exec /bin/cat "$@"\n'
                        'exec 3<"$1"; sleep 0.3; exec /bin/cat <&3\n')
        fifo = self.home / ".claude.json"
        os.mkfifo(fifo)
        done = threading.Event()

        def serve():
            # A second open must be a new reader: B waits until the first
            # reader is gone (ENXIO), or B lands in A's read and the pair
            # is no JSON (sd:9652 gate flake under load).
            reader_gone = True
            for who in ("a", "b"):
                while not done.is_set():
                    try:
                        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                    except OSError:
                        reader_gone = True
                        done.wait(0.01)
                        continue
                    if reader_gone:
                        break
                    os.close(fd)
                    done.wait(0.01)
                else:
                    return
                reader_gone = False
                os.set_blocking(fd, True)
                os.write(fd, ('{"oauthAccount": {"emailAddress": "%s@example.test", '
                              '"organizationUuid": "org-%s"}}' % (who, who)).encode())
                os.close(fd)

        writer = threading.Thread(target=serve, daemon=True)
        writer.start()
        try:
            run = subprocess.run(["/bin/sh", "-e", "-c", f'. "{self.env_sh}"; echo "$CUSTOM_CLAUDE_CODE_OAUTH_TOKEN"'],
                                 env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                                 capture_output=True, text=True, check=False, timeout=30)
        finally:
            done.set()
            writer.join(5)
        self.assertEqual((run.returncode, run.stdout), (0, "tok-a\n"), run.stderr)


def secrets_wrap(body):
    """env.sh as `secrets.sh import --write shell` leaves it: its load
    block first and its cleanup last, around every other line (sd:13063)."""
    import importlib
    import pathlib
    import sys
    folder = str(pathlib.Path(__file__).resolve().parents[2] / "local-secrets")
    sys.path.insert(0, folder)
    try:
        si = importlib.import_module("secrets_import")
    finally:
        sys.path.remove(folder)
    return si.SHELL_HEAD + body + si.SHELL_FOOT


# The block as machine-setup wrote it before sd:13063: it shared __st_x
# with the secrets load block it sits inside, and unset it.
OLD_BLOCK = START + """
case $- in *x*) __st_x=1; set +x;; esac
export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="$(security find-generic-password -s claude-code-oauth-token -w 2>/dev/null)"
[ -n "${__st_x-}" ] && set -x; unset __st_x
""" + END + "\n"


class TokenBlockInsideSecrets(base.SyntheticHome):
    """The block sits inside the secrets load block; neither may clobber
    the other's xtrace flag (sd:13063)."""

    def setUp(self):
        super().setUp()
        self.env_sh = self.home / ".config/shell/env.sh"
        self.env_sh.parent.mkdir(parents=True)

    def source(self, flag):
        import subprocess
        security = self.stubs / "security-fake"
        base.write_exec(security / "security",
                        '#!/bin/sh\n[ "$3" = claude-code-oauth-token ] && echo synthetic-key && exit 0\nexit 44\n')
        out = {}
        for shell in ("/bin/sh", "/bin/bash"):
            out[shell] = subprocess.run(
                [shell, flag, "-c", f'. "{self.env_sh}"; t=$-; set +x; echo "$t"'],
                env={"HOME": str(self.home), "PATH": f"{security}:/usr/bin:/bin"},
                capture_output=True, text=True, check=False)
        return out

    def assert_sources_clean(self):
        for shell, run in self.source("-u").items():
            self.assertEqual((run.returncode, run.stderr), (0, ""), shell)
        for shell, run in self.source("-x").items():
            self.assertEqual(run.returncode, 0, f"{shell}: {run.stderr}")
            self.assertIn("x", run.stdout, f"{shell}: xtrace not restored")
            self.assertNotIn("synthetic-key", run.stderr, f"{shell} traced the key")

    def test_the_new_block_sources_under_set_u(self):
        self.env_sh.write_text(secrets_wrap(BEFORE + OLD + AFTER))
        self.run_tooling("--apply")
        self.assertIn(START, self.env_sh.read_text())
        self.assert_sources_clean()

    def test_an_old_block_is_rewritten_once(self):
        self.env_sh.write_text(secrets_wrap(BEFORE + OLD_BLOCK + AFTER))
        first = self.env_sh.read_text().split("\n").index(START) + 1
        out = self.run_tooling()
        self.assertIn(f"DIFFERS ~/.config/shell/env.sh lines {first + 1} and {first + 3} "
                      "hold the old claude token block's flag", out)
        self.assertIn("__st_x=1; set +x", self.env_sh.read_text())
        self.run_tooling("--apply")
        text = self.env_sh.read_text()
        self.assertEqual(text.count(START), 1, text)
        self.assertNotIn("__st_x=1; set +x", text)
        self.assertIn(BEFORE + START, text)
        self.assertIn(END + "\n" + AFTER, text)
        self.assert_sources_clean()
        out = self.run_tooling("--apply")
        self.assertIn("ok      ~/.config/shell/env.sh reads the claude token per account", out)
        self.assertEqual(self.env_sh.read_text(), text)

    def test_an_old_line_outside_one_block_is_named_and_kept(self):
        loose = "case $- in *x*) __st_x=1; set +x;; esac\n"
        for text in (secrets_wrap(BEFORE + loose + AFTER),
                     secrets_wrap(BEFORE + OLD_BLOCK + OLD_BLOCK + AFTER)):
            self.env_sh.write_text(text)
            out = self.run_tooling("--apply")
            self.assertIn("sets __st_x outside one machine-setup block", out)
            self.assertEqual(self.env_sh.read_text(), text)

    def test_an_old_block_keeps_the_operators_own_lines(self):
        # Only the two flag lines move: a line the operator added inside
        # the markers, or an edited read, stays as it is.
        mine = "export OPERATOR_OWN=change-me  # added by hand\n"
        old = OLD_BLOCK.replace(END, mine + END).replace("2>/dev/null)", "2>/dev/null || :)")
        self.env_sh.write_text(secrets_wrap(BEFORE + old + AFTER))
        before = self.env_sh.read_text().split("\n")
        self.run_tooling("--apply")
        after = self.env_sh.read_text().split("\n")
        changed = [(a, b) for a, b in zip(before, after) if a != b]
        self.assertEqual(len(before), len(after))
        self.assertEqual(changed, [
            ("case $- in *x*) __st_x=1; set +x;; esac",
             "_cc_x=; case $- in *x*) _cc_x=1; set +x;; esac"),
            ('[ -n "${__st_x-}" ] && set -x; unset __st_x',
             '[ -z "$_cc_x" ] || set -x; unset _cc_x')])
        self.assert_sources_clean()

    def test_an_old_block_without_its_closing_line_is_named_and_kept(self):
        old = OLD_BLOCK.replace('[ -n "${__st_x-}" ] && set -x; unset __st_x\n', "")
        text = secrets_wrap(BEFORE + old + AFTER)
        self.env_sh.write_text(text)
        out = self.run_tooling("--apply")
        self.assertIn("sets __st_x outside one machine-setup block", out)
        self.assertEqual(self.env_sh.read_text(), text)

    def test_a_failed_flag_rewrite_keeps_env_sh_whole(self):
        base.write_exec(self.stubs / "awk",
                        '#!/bin/sh\n[ -z "$CTF_OPEN" ] || exit 1\nexec /usr/bin/awk "$@"\n')
        text = secrets_wrap(BEFORE + OLD_BLOCK + AFTER)
        self.env_sh.write_text(text)
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_flag_write", str(failed.exception))
        self.assertEqual(self.env_sh.read_text(), text)
        self.assertEqual(sorted(p.name for p in self.env_sh.parent.iterdir()), ["env.sh"])

    # The write acts on the bytes it checked, in the file it checked.

    def test_a_backslash_in_the_path_reads_no_other_file(self):
        # awk -v would read `\t` in a path as a tab: another file.
        real = self.home / "dot\\tfiles"
        decoy = self.home / "dot\tfiles"
        text = secrets_wrap(BEFORE + OLD_BLOCK + AFTER)
        for folder, body in ((real, text), (decoy, "export DECOY=change-me\n")):
            folder.mkdir()
            (folder / "env.sh").write_text(body)
        self.env_sh.symlink_to(real / "env.sh")
        self.run_tooling("--apply")
        self.assertEqual((decoy / "env.sh").read_text(), "export DECOY=change-me\n")
        self.assertEqual((real / "env.sh").read_text(),
                         text.replace("case $- in *x*) __st_x=1; set +x;; esac",
                                      "_cc_x=; case $- in *x*) _cc_x=1; set +x;; esac")
                         .replace('[ -n "${__st_x-}" ] && set -x; unset __st_x',
                                  '[ -z "$_cc_x" ] || set -x; unset _cc_x'))
        self.assert_sources_clean()

    def test_an_edit_after_the_check_moves_no_other_line(self):
        # A line saved above the block after the stage found it: the
        # flag lines are found again in the bytes that are written.
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        text = secrets_wrap(BEFORE + OLD_BLOCK + AFTER)
        target.write_text(text)
        self.env_sh.symlink_to(target)
        base.write_exec(self.stubs / "readlink",
                        f'#!/bin/sh\n{{ echo "export EARLY=change-me"; cat "{target}"; }} > "{target}.new"\n'
                        f'mv "{target}.new" "{target}"\nexec /usr/bin/readlink "$@"\n')
        self.run_tooling("--apply")
        after = target.read_text()
        self.assertTrue(after.startswith("export EARLY=change-me\n"), after)
        self.assertEqual(after.count(START + "\n"), 1, after)
        self.assertIn("\n_cc_x=; case $- in *x*) _cc_x=1; set +x;; esac\nexport CUSTOM_CLAUDE", after)
        self.assertNotIn("__st_x=1; set +x", after)
        self.assertEqual(len(after.split("\n")), len(text.split("\n")) + 1)

    def test_a_nul_byte_saved_after_the_check_is_kept(self):
        # awk drops a line's bytes from a NUL on: such a file is refused,
        # never rewritten short (sd:13126).
        target = self.home / "dotfiles/env.sh"
        target.parent.mkdir()
        text = secrets_wrap(BEFORE + OLD_BLOCK + AFTER)
        target.write_text(text)
        self.env_sh.symlink_to(target)
        base.write_exec(self.stubs / "readlink",
                        f'#!/bin/sh\n{{ printf "a\\000b\\n"; cat "{target}"; }} > "{target}.new"\n'
                        f'mv "{target}.new" "{target}"\nexec /usr/bin/readlink "$@"\n')
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_flag_write", str(failed.exception))
        self.assertEqual(target.read_bytes(), b"a\0b\n" + text.encode())
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["env.sh"])

    def test_an_edit_before_the_rename_wins_and_the_next_run_migrates(self):
        base.write_exec(self.stubs / "awk",
                        '#!/bin/sh\n[ -z "$CTF_OPEN" ] || echo "export LATE=change-me" >> "$HOME/.config/shell/env.sh"\n'
                        'exec /usr/bin/awk "$@"\n')
        text = secrets_wrap(BEFORE + OLD_BLOCK + AFTER)
        self.env_sh.write_text(text)
        with self.assertRaises(AssertionError) as failed:   # the run exits 1
            self.run_tooling("--apply")
        self.assertIn("FAILED  claude_token_flag_write", str(failed.exception))
        self.assertEqual(self.env_sh.read_text(), text + "export LATE=change-me\n")
        self.assertEqual(sorted(p.name for p in self.env_sh.parent.iterdir()), ["env.sh"])
        (self.stubs / "awk").unlink()
        self.run_tooling("--apply")
        after = self.env_sh.read_text()
        self.assertNotIn("__st_x=1; set +x", after)
        self.assertTrue(after.endswith("export LATE=change-me\n"), after)

    def test_a_file_with_no_last_newline_keeps_its_last_byte(self):
        self.env_sh.write_text(BEFORE + OLD_BLOCK + "export LAST_KEY=change-me")
        self.run_tooling("--apply")
        after = self.env_sh.read_text()
        self.assertNotIn("__st_x=1; set +x", after)
        self.assertTrue(after.endswith(END + "\nexport LAST_KEY=change-me"), after)
