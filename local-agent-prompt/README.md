# local-agent-prompt

One shared system prompt, distributed into every coding agent's **global**
instructions file. Source of truth is `prompt/shared.md` in this folder.

Linked onto `PATH` as `agent-prompt` by `local-bin-links`, so it runs from
anywhere; the examples below use the in-folder form.

```sh
./agent-prompt.sh status              # is the block present and current, per target
./agent-prompt.sh refresh --apply     # write it everywhere
./agent-prompt.sh diff                # what each target's block differs by
./agent-prompt.sh capture --apply     # pull an in-place edit back into the repo
./agent-prompt.sh targets             # resolved paths
./agent-prompt.sh behaviour FILE      # does this checkout's prompt beat the installed one
```

Dry run without `--apply`, like everything else in this repo.

## Shared defaults

The shared block includes STE-Concise writing rules and the Archify diagram preference.
These rules apply to both Claude and Codex, plus the other configured targets.
The block defines the writing rules directly; it requires no separate output-style file.
Archify remains optional when unavailable, and simple relationships need no diagram.
The GitHub rule prefers MCP for public and private repositories.
Use `gh` for missing equivalents or an unavailable MCP connection.

## Claude-only rules and the size cap

`prompt/claude-only.md` holds rules only Claude Code can follow (its tools, agents and lane roles).
The claude target's block holds `shared.md`, one blank line, then `claude-only.md`; other targets get `shared.md` alone.
`capture` refuses a block whose Claude part changed: edit `claude-only.md` instead.
Antigravity cut a long file without a word, so each target file stays at or under 16384 bytes; `~/.claude/CLAUDE.md` gets 24576, as Claude Code cuts none, and codex 32768, the most it reads.
`status` measures each file whole, the block and the hand-written text outside it, and reports one over its cap as `DIFFERS`: trim `local.md` or the machine section.
`tests/test_instruction_caps.py` holds `shared.md` and `claude-only.md` under their `FILE_LIMITS`, which leave `MACHINE_ROOM` (claude) and `OTHER_ROOM` (the rest) for the markers, overlay and machine section.

## Local overlay

`shared.md` holds rules any operator can use; it names no person, account or machine.
Put your own rules in `<config>/agent-prompt/local.md` (`<config>` is `SYSTEM_TOOLS_CONFIG`).
When that file exists, the block holds `shared.md`, one blank line, a marker line, then `local.md`.
Edit the overlay there, not in a target: `capture` refuses a block whose overlay part changed.
`capture` cuts the block at the marker, so text from a removed or emptied `local.md` never reaches `shared.md`.
The state folder records that a block carries an overlay: `capture` refuses a block whose marker line is gone or edited, and one that holds `local.md`'s text with no marker.
`refresh --apply --force` rewrites such a block and saves the one it replaced as `<label>.replaced-<time>.md` in the state folder; then edit again.
`capture` also refuses a block nobody edited since `refresh` wrote it (it holds only an older `shared.md`), and any added line that `local.md` holds.
It takes a block only while `shared.md` is the file `refresh` wrote it from, and refuses any line the overlay held, by a hash the state folder keeps: so a block from before an upgrade, or from a `local.md` since removed, puts no old line back.

## Machine section

Each machine's own rules live in `<config>/agent-prompt/<host>.md`, `<host>` being the lower-cased `hostname -s`.
`refresh` writes that file below the block in `~/.claude/CLAUDE.md` alone, replacing the text there; other targets keep their own text.
So the section is versioned in the config folder, and a reinstall gets it back (sd:14787).
`capture claude --apply` copies the text below the block into the host file when that file is missing or the text was edited in place.
`status` reports text with no host file, or edited in place, as `DIFFERS`, and a moved host file as `STALE`.
`refresh` keeps an edited section and exits 2; `--force` replaces it and saves the old text in the state folder.
A host named `local`, or one with other than `a-z`, `0-9`, `_` and `-`, gets no section.

## Verification

Run these checks from the repository root:

```sh
sh -n local-agent-prompt/agent-prompt.sh
sh local-agent-prompt/agent-prompt.sh test -v
sd-docs-lint
```

The component tests use a copied source and isolated home.
They check every discovered target, byte preservation, dry-run behavior, and conflict refusal.
The native CI tools leg runs the component suite.
Run `./agent-prompt.sh refresh` from this folder to preview actual target changes without writing them.
Back up the listed targets and hash records before an approved `refresh --apply`.
After applying, run `./agent-prompt.sh status` and confirm each expected target reports `ok`.
Do not use `--force` to resolve a conflict without separate approval.

## Behaviour check

`behaviour FILE [--target TOOL --model NAME] [--max-runs N]` tests whether a prompt change changes what an agent does.
Run it from the checkout whose prompt you changed.
Each prompt in FILE is answered once per arm: `installed` is the target file as it is (`~/.claude/CLAUDE.md` without `--target`), `candidate` is the same file with the block this checkout would write.
`behaviour/design-best-first.json` is the first eval file.

FILE is JSON: `model`, and `prompts`, at least five distinct ones, each an object with `prompt`.
Score it in one of two ways; a file with both is refused.

- Patterns: each prompt has `must` and `must_not`, lists of regular expressions (case ignored, `^` and `$` match at each line). The arm that passes more checks is better on that prompt.
- Judge: a top-level `criterion` question, and an optional `judge_model` (default `model`). The judge sees both answers and replies A, B or SAME, then sees them swapped. Only two orders that name the same arm count; else the prompt is `same`. Any other reply is an error.

The candidate beats the installed prompt when a one-sided sign test over the better and worse prompts gives p <= 0.05; `same` prompts are left out.
Five better and none worse is the least that passes.

Each answer and each judge reply is one paid model run.
Without `--max-runs` the verb makes none: it prints how many are missing and exits 1.
It also asks nothing when more are missing than `--max-runs` allows.
Replies are kept in `~/.local/state/system/agent-prompt/behaviour/` (under `XDG_STATE_HOME` when set), one file each, and a kept one is never asked again.
They can hold your private rules: do not commit them.
After a failed run the finished replies stay; run it again to ask for the rest.

Exit codes: 0 beats, 2 not shown to beat, 3 nothing to compare, 1 an error or missing replies.

The runs use `--safe-mode`, which leaves out the text session hooks add.
To test with that text, copy `behaviour-extra.example` to `<config>/agent-prompt/behaviour-extra`, keep it executable, and print the text there; both arms get it.

Limits: the global prompt only, with no project CLAUDE.md or AGENTS.md.
Claude gets the prompt as appended system text, not as the memory file a session loads.

### Other targets

`--target codex|gemini|copilot|opencode` tests that tool's file instead, with the tool's own CLI.
It needs `--model`, a name that CLI takes: `model` in FILE names a Claude model. opencode's is `provider/model`.
`--model` picks the model that answers. The judge is always Claude, so `model` or `judge_model` in FILE still names it.
Replies are kept per tool, so the same model under two tools is asked twice.

Each run gets a config home of its own with the arm as the tool's instructions file, and no tools, hooks, MCP servers or skills.
The sign-in is the one the tool already has; a tool that is not signed in fails with its own message, and nothing is scored.

| Tool | Sign-in the run uses | Limit |
| --- | --- | --- |
| codex | a link to `auth.json` | a sign-in kept in the keychain is not found; its tool to ask the user stays, and no one answers it |
| gemini | links to `oauth_creds.json`, `google_accounts.json` and `.env`, and the `security` and `privacy` settings | `settings.json` must be JSON without comments |
| copilot | a link to `config.json`; the token stays in the keychain | reports no token counts |
| opencode | its own data folder | keeps each run there as an archived session; a provider set up in `opencode.json` is not found |

`behaviour-extra` is for Claude alone: no other tool gets its text.

## Targets

| Tool | File | Source |
| --- | --- | --- |
| Claude Code | `~/.claude/CLAUDE.md` | — |
| Codex | `~/.codex/AGENTS.md` | — |
| Gemini CLI | `~/.gemini/GEMINI.md` | — |
| Antigravity | `~/.gemini/GEMINI.md` | [antigravity.google/docs/rules-workflows](https://antigravity.google/docs/rules-workflows/) |
| Copilot CLI | `~/.copilot/copilot-instructions.md` | [docs.github.com](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions) |
| OpenCode | `~/.config/opencode/AGENTS.md` | — |

**Six tools, five files.** Antigravity reads the same `~/.gemini/GEMINI.md` as
the Gemini CLI, so it has no target of its own — listing it twice would write
one file twice and double-count its drift.

Copilot CLI is the one that is *not* `AGENTS.md`: it reads
`~/.copilot/copilot-instructions.md` (plus `~/.copilot/instructions/**/*.instructions.md`),
and per GitHub's docs `AGENTS.md` is repository-level only, never global.
`COPILOT_HOME` moves that directory if it is ever set, and the target list
honors it.

## Tools that are not installed

A target whose tool is absent is reported `SKIP` and never written — otherwise
a machine ends up with config directories for tools it does not have.

Presence is decided three ways, because no single one is enough:

1. the CLI is on `PATH`;
2. **Antigravity is a GUI app with no CLI**, and it reads the gemini target —
   so `gemini` missing from `PATH` does not make `~/.gemini/GEMINI.md` moot.
   This machine is exactly that case: no `gemini` binary, `Antigravity.app`
   installed;
3. the config directory already exists, covering a tool installed outside
   `PATH`.

Checking only (1) would quietly stop feeding a tool that is very much present.

## The managed block

Content is written between markers:

```
<!-- shared-prompt:start -->
...
<!-- shared-prompt:end -->
```

The marker style matches what these files already use — `~/.codex/AGENTS.md`
carries a `codebase-memory-mcp:start` block, `~/.config/opencode/AGENTS.md` a
`caveman-begin` one.

**Everything outside the markers is preserved byte for byte.** That is the
whole point: these are not files this repo owns. `~/.codex/AGENTS.md` holds 9KB
of hand-written prompt that has nothing to do with the shared block, and a
refresh must leave every byte of it alone. Without markers, the block is
appended; with them, only the region between them is replaced.

## Editing

Edit `prompt/shared.md`, then `refresh --apply`.

If you edit a prompt in place instead — Claude Code's `/memory` writes
`~/.claude/CLAUDE.md` directly — `status` reports `DIFFERS` and
`capture --apply` pulls it back. `capture` refuses a target with no markers
rather than guessing which part of the file is the shared part.

**`refresh` never overwrites a block that was edited in place.** It reports
`DIFFERS`, leaves that target and its hash record alone, writes every other
target, and exits 2, the same way the `dotfiles` stage in
`local-machine-setup` leaves a file the machine and repo disagree on.
Discarding the edit takes `refresh --force`. This matters because the
`prompts` stage calls `refresh --apply` on every `machine-setup update --apply`,
and without the guard a routine provisioning run would silently delete a
`/memory` edit made ten minutes earlier.
An edit holds back its own target only: when it held back every target, a
moved `shared.md` left the rest `STALE`, and the nightly failed (sd:7845).
Refresh checks every target first and reports all known conflicts.
An `UNKNOWN` target or a read failure exits 1 before any target or hash
record is written.
Each target is checked again before its write.
This is not a transaction across targets.
A concurrent change or later write failure can still leave earlier targets updated.
Run `refresh` first; resolve each refusal before applying changes.

It now knows which side moved. Comparing the installed block against
`shared.md` alone cannot tell an edited target from a moved source, and the
tool used to guess — `status` called the condition `STALE` ("differs from
shared.md") while `refresh` called the identical condition `DIFFERS` ("edited
in place"). One of the two was always wrong, and editing `shared.md` meant
forcing every target.

Each write records the SHA256 of the exact managed bytes, including markers, in
`$AGENT_PROMPT_STATE` (default `~/.config/agent-prompt/<target>.sha`).

Managed CRLF and LF bytes are different; comparison does not normalize them.
Unmanaged content can contain non-UTF-8 bytes.
Read failures or invalid marker pairs stop processing; they do not record empty-content hashes.

| state | means | refresh |
|-------|-------|---------|
| `STALE` | target matches what was written; `shared.md` moved | writes it, no `--force` |
| `DIFFERS` | target no longer matches what was written — edited in place | left alone, others written; exit 2 |
| `UNKNOWN` | differs, and nothing was recorded | refused; exit 1 |

`UNKNOWN` is what a machine provisioned before the hash existed reports once.
The first `refresh --apply` records a hash for every target, including the ones
already `current` — without that an in-sync machine would never take the write
path, hold no hash at all, and answer `UNKNOWN` on the first ordinary source
edit. `capture --apply` records one too, so a target is not asked to `--force`
its own content back.

## Duplicate sections

`status` also reports a heading that appears **both** inside the block and
outside it. That means the target carries a stale hand-written copy of a
section the block now owns, and the refresh cannot remove it — that content
sits outside the markers, so it is not ours to delete.

`~/.gemini/GEMINI.md` was the first real case: it held an older, drifted copy
of the RTK section claiming "up to 90%" where the shared prompt says "60-90%",
and pointing readers at a `CLAUDE.md` that does not exist for Gemini. It also
carried two things the shared prompt lacked — the Installation Verification
block and the `reachingforthejack/rtk` name-collision warning.

Resolving it is the pattern to follow: **check what the outside copy has that
the block does not, fold that into `prompt/shared.md`, then delete the copy.**
Deleting first would have lost both of those. The file is now block-only.

## Claude rule files

`shared.md` holds the user-level rules, so every machine and every agent gets them.
A file in `~/.claude/rules/` is a second copy that reaches only the machine it sits on.
`status` reports each `~/.claude/rules/*.md` as `DIFFERS`, so the machine-setup drift count sees it.
Fold anything the file has that `shared.md` lacks into `shared.md`, then delete the file.
Personal lines for one machine go in its machine section (below).

## RTK is inlined, not imported

`~/.claude/CLAUDE.md` used to start with `@RTK.md`, importing
`~/.claude/RTK.md`. That import syntax is Claude Code's alone — no other tool
here resolves it — so `prompt/shared.md` carries the RTK section inline
instead. `~/.claude/RTK.md` has been deleted: its content is in the block, and
nothing in live config referenced the file (the only remaining hits were
session transcripts and `file-history/` snapshots).

The section used to end by pointing at `~/.claude/docs/rtk-troubleshooting.md`.
That file does not exist on this machine, `~/.claude/docs/` does not exist
either, and it has never been in this repo — so the block was writing a
dangling pointer into all five targets. The rule now is the one this repo can
keep true: **the shared prompt names only files this repo installs.** The
troubleshooting line was replaced with the `rtk proxy` bisect it would have
told you to run, which needs no file at all.

## machine-setup

The `prompts` stage in `local-machine-setup` runs `status` on a dry run and
`refresh --apply` for real, so a new machine gets the prompt everywhere without
a separate step.
