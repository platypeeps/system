# local-leak-guard

Git hooks that refuse a commit, and a push, that adds a line matching a
private pattern: a hostname, an email address, a home path, an account id.
The commit-msg hook stops the leak before the commit exists, in the main
checkout and every linked worktree; the pre-push hook is the backstop for a
commit made with `--no-verify` or before the hook was installed.
It exists because this repository is public and its tools run on private
machines.

## Patterns

The patterns live outside the checkout, in `<config>/privacy-patterns`.
`<config>` is `SYSTEM_TOOLS_CONFIG`, default `~/.config/system`. The file
holds one extended regular expression per line, as `grep -E -f` reads them.
Blank lines and `#` comments are ignored. `LEAK_GUARD_PATTERNS` names another
file.

```sh
cp local-leak-guard/privacy-patterns.example ~/.config/system/privacy-patterns
chmod 600 ~/.config/system/privacy-patterns   # then fill it in
```

Never commit the pattern file. It lists exactly what must stay out.

Without the file, the guard prints a warning and lets the push through.

## Usage

```sh
sh local-leak-guard/leak-guard.sh install          # pre-push and commit-msg hooks
sh local-leak-guard/leak-guard.sh check            # commits no remote has yet
sh local-leak-guard/leak-guard.sh check --range origin/main..HEAD
sh local-leak-guard/leak-guard.sh remove
printf '%s\n' "$text" | sh local-leak-guard/leak-guard.sh scan   # one text on stdin
```

`scan` checks text that is not a commit, such as an issue the dashboard is about
to file (sd:5103). It prints the number of each matching line, never the line.

The commit hook reads every message line it cannot prove git drops. A
`--cleanup` flag beats `commit.cleanup` and no hook sees it, so the hook
goes by what git wrote into the message file:

- Not edited (`git commit -m` or `-F`; git gives the hook
  `GIT_EDITOR=:`): every line is checked, a `#` Markdown heading too.
- Edited, and git's template says comment lines "will be ignored": they
  are skipped, so an untracked file's name in the status comments is not
  refused. Without that template line (another cleanup mode, another
  language, a deleted line) comment lines are checked. Only the last
  such line counts: git writes its template below the text, and an
  amended or `-F` message can carry an old one. Under `commit -v`
  they are skipped only while the template keeps git's shape: comment
  lines down to the cut line, and the diff after it.
- Edited, from git's own cut line on: every line is skipped, as
  `commit -v` and `scissors` cut there. git's cut line carries its
  comment string and two fixed explanation lines below it. A cut line
  with another prefix, or without them, or above git's template line,
  cuts nothing; no line is skipped for looking like diff text.

Every marker the hook goes by is text an editor can type, so a line
it skips may be one git keeps. When it passes a commit, it removes
each skipped line that matches a pattern from the message file and
says how many; git cleans the message after the hook and can only
drop more. It touches no other line, so a forged template or cut
line costs no text git keeps and leaks none.

A file's path is checked even when its change has no text (binary,
empty, mode only); a deleted file's path is not. Diff settings (`diff.noprefix`, `diff.relative` and
the like) do not change what either hook reads.

`install` writes both hooks into `git rev-parse --git-path hooks`, so it
honours `core.hooksPath`, and linked worktrees share them. A relative
`core.hooksPath` resolves in each worktree's own root, so a hook file
there misses linked worktrees. Then `install` writes no file: it
registers git's config hooks `hook.leak-guard-pre-push` and
`hook.leak-guard-commit-msg` in the repository's config, which run in
every worktree, after the clone moves too, beside the other tool's
hooks. It then deletes its own hook files from that folder in every
worktree; with the path no longer relative, `install` writes the files
and removes the config hooks. It deletes only a file or config
section that is exactly what it writes: one someone edited stays,
and `install` or `remove` says so and exits 2. A git that runs no config hooks fails
that install. Another tool's `commit-msg` hook, such as the
command pack's link, stays as it is, so that tool's installer still
finds it; the guard registers `hook.leak-guard-commit-msg` beside it.
It keeps another tool's `pre-push` hook, writes the other, and exits 2.
A link at a hook path is another tool's, whatever it points at:
`install` and `remove` never write, delete or `chmod` through one. It skips `commit-msg`
while the main checkout's guard lacks the `commit-hook` verb: that hook
would refuse every commit. The hooks name the
main checkout's script, even when `install` runs from a linked worktree: a
worktree's path breaks every commit and push once it is removed.

## Installed by machine-setup

`local-machine-setup`'s `repos` stage runs `install` in every public managed
repository checked out on the machine, so a new machine or a new clone needs
no manual step. Private repositories stay without the hook.

- The managed list is the pack's `sd-db repo list --managed`.
- A repository is public when GitHub serves its refs to an unauthenticated
  request (`200`); `401` or `404` is private. No credential is sent.
- A failed list, a remote not on GitHub, no answer or any other answer is a
  `SKIP` line: setup goes on and the next run asks again.
- `status` reports each hook a public repository lacks as `MISSING`, and a
  `pre-push` hook another tool wrote as `DIFFERS`, for the operator to
  review; the other hook still installs. Beside another tool's
  `commit-msg` hook, the guard's config hook reads `ok`. Both count as
  drift. Only the exact executable hooks `install` writes read `ok`: a hook
  that merely names the guard may not run it.
- A hook with this tool's marker that differs from that, or is not
  executable, is `STALE` and rewritten.

## What it checks

At commit time: the staged diff's added lines and paths, and the message. A
merge checks only the lines new against every parent, such as a conflict
resolution: each side's lines were checked or published already.

For each commit a push adds:

- every added line of the diff;
- the path of every file the commit adds or changes;
- the commit message.

A line added in one commit and removed in the next is still refused: both
commits reach the remote. Author and committer fields are not checked.

A hit names the commit, the kind of line and the file. It never prints the
matching text, and it withholds a path that itself matches.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | clean, or no pattern file |
| `1` | the commit, a pushed commit, or the scanned text matches a pattern |
| `2` | usage or git error |
| `3` | `scan` only: no pattern file, so the text is not known clean |

## CI

CI cannot run the guard against real patterns: they are not in the
repository. `leak-guard.sh test` runs the suite against synthetic patterns in
temporary repositories.
