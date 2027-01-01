# local-adversarial-gate

The hostile second-reader pass, shared. One prompt core, one lens per document type,
one wrapper — for the two repos that each built this separately and then had to keep
two copies of the same careful prose in sync by hand.

## Why it is here

The writing pack ran a Codex hostile read from `pack.py review adversarial`, against
`templates/adversarial-review.md`. `local-research-kit` ran one through the Codex
plugin, with the framing spelled out in `CONVENTIONS.md` and again in `reviewcheck.py`.
(That kit left this repo on 2026-09-03; it is `sd-research-repo` and `bin/sd-research-kit`
in `platypeeps/sd-workflow` now, and reads its framing from here.)
Different invocation, different scope, same idea — and the part that matters most was
duplicated: that the gate produces *hypotheses* rather than findings, that it sees the
repo and not the cited sources, that an honestly empty axis beats a manufactured
finding. Three copies of that, with nothing keeping them in agreement.

The stance and the output contract are `core.md` now, written once. What genuinely
differs between a blog draft and a research brief is a lens.

## Use

```sh
adversarial-gate lenses                        # what is available
adversarial-gate render --lens writing-draft \
    --set DRAFT_PATH=content/2026/x/index.md \
    --set RESEARCH_PATH=content/2026/x/research.md
adversarial-gate run --lens research-brief --repo . --out adversarial.md --timeout 900
adversarial-gate run --lens repo --set REPO_NAME=x --repo . --out review.md \
    --model gpt-6-astra --effort high          # effort: codex's model_reasoning_effort
adversarial-gate deep --lens deep --set REPO_NAME=x --set AGENTS=8 --repo . --out deep.md \
    --model opus --effort max --timeout 5400    # headless claude, read-only tools
adversarial-gate rank --in adversarial.md     # order an existing result (see below)
adversarial-gate test -v                      # the unittest suite under tests/
```

`render` composes `core.md` + `lenses/<name>.md` to stdout, substituting `{KEY}` for each
`--set KEY=VALUE`. `run` pipes that to `codex exec` in a read-only sandbox, and ends
it at `--timeout` seconds (default 1800) with **exit 124**, `timeout`(1)'s own status:
macOS ships no `timeout`(1), so the bound is `perl`, which every Mac has, doing what
it does -- `codex` runs in a process group of its own and the whole group is killed
at the bound, TERM then KILL, so the sandbox and the reviewer under the launcher go
with it and nothing keeps the pipe open. `--out` must name a file; an empty or absent
one is refused before `codex` is reached. `test` runs the suite in `tests/`, against a
fake `codex` on a private PATH, so no test reaches the real CLI; the `tools` leg of
`tests/ci-native.sh` runs it under `make check`.

**`render` is the one most callers want.** A caller that already owns its invocation
should compose through `render` and keep its own `codex` call: the writing pack does,
because the draft-digest stamping and confidence-tag counting wrapped around that call
are its own business and do not belong here. `run` exists for the scripted path a caller
does not otherwise have.

`--lens` also takes a path, so a repo with a document type of its own can keep its lens
in its own checkout and still get the shared core.

`--model` is codex's `-m`, and `--effort` its `-c model_reasoning_effort=LEVEL`; without
them codex uses its own configuration. `--effort` takes one lowercase word (`low`, `medium`,
`high`): the value lands in a TOML override, where a quote or an `=` would be another one.
`run` reads no config of its own. The dashboard's Adversarial review action (sd:5064,
the pack's `dashboard/sd_dashboard/adversarial.py`) reads its model and effort from
the workflow database settings `adversarial.model` and `adversarial.effort`, edited on the
dashboard's Settings page (sd:5109), and falls back to `gpt-6-astra` and `high`.
The dashboard lenses ask for `Recommendation:`, `Evidence:` and `Repo:` lines under each
hypothesis: the action lists them in a brief and asks each as a review question, which the
operator approves into a task or rejects.

## Deep review

`deep` takes `run`'s words and its bound, and pipes the prompt to headless `claude -p` in the
checkout instead of `codex exec` (sd:5100). claude prints its answer on stdout, which lands in
`--out`. It is read-only by its argv: `--tools` and `--allowedTools` name only `DEEP_TOOLS`
(Read, Grep, Glob and Agent, whose sub-agents get the same set), `--permission-mode dontAsk`
denies anything else, `--disallowedTools` keeps the file tools off the secret files
`ST_SECRET_DENIES` in `lib/config.sh` lists, `--restricted` ignores user and project settings, and
`--strict-mcp-config` loads no MCP server. `tests/test_deep.py` fails a tool outside that
read-only list. `CLAUDE_BIN` names the binary, else `claude` on PATH, else `~/.local/bin/claude`;
`~/.config/shell/env.sh`, when present, is sourced in claude's own shell for its token, by
`st_shell_env` in `lib/config.sh`, which maps `CUSTOM_CLAUDE_CODE_OAUTH_TOKEN` to
`CLAUDE_CODE_OAUTH_TOKEN`.

`lenses/deep.md` has the lead read the rules, split the tree into at most `{AGENTS}` areas, start
one sub-agent per area on correctness, secrets, simplification, test gaps and document drift, and
then verify each `path:line` itself, refuting what does not hold. Each surviving finding carries
`Recommendation:`, `Fix:`, `Size:` and `Evidence:` lines. After the findings come `## Patterns` (one mistake
in several places), `## Missing` (what such a project needs and lacks) and `## Fix first` (impact against
effort, and up to 10 low-hanging fixes); `lenses/repo.md` asks for the same three. The repo row's Deep review runs it one
run per repository, and files it like the codex reviews: a brief and one question per finding.
Its settings are workflow-database setting rows, not `.env` keys (sd:5109): `adversarial.deep.model`
(`opus`), `adversarial.deep.effort` (`max`), `adversarial.deep.bound_minutes` (90) and
`adversarial.deep.agents` (8). The repo row's Deep review settings shows and sets them.

## Contents

| File | What it is |
|---|---|
| `core.md` | The stance, the four-part finding format, the confidence tags, and the caveats. Shared by every lens. |
| `lenses/writing-draft.md` | Blog/article drafts with a `research.md` behind them. Takes `{DRAFT_PATH}` and `{RESEARCH_PATH}`, and reads the repository's `profile/guardrails.md` when it has one. |
| `lenses/research-brief.md` | Research briefs: load-bearing claims, numbers, the unstated assumption. |
| `lenses/task.md` | A work item before it is built: the problem, the done condition, scope, conflicts with the rules. Takes `{INPUT_PATH}` (the item's text) and `{DESIGN_PATH}` (its design document, or `none`). |
| `lenses/brief.md` | A routine brief a reader acts on: the action it drives, dates, attribution, omissions. Takes `{INPUT_PATH}`. |
| `lenses/repo.md` | A whole checkout: documents the code contradicts, rules it breaks, failure handling, tests. Takes `{REPO_NAME}`. |
| `lenses/deep.md` | A whole checkout, in depth, for `deep`: the lead fans out up to `{AGENTS}` read-only sub-agents, then verifies, deduplicates and ranks. Takes `{REPO_NAME}` and `{AGENTS}`. |
| `lenses/source.md` | One research ledger row and the claims citing it, against the source as the dashboard fetched it: misreads, overclaims, missing caveats, the grade, stale or moved pages. Takes `{INPUT_PATH}`. |
| `lenses/change.md` | A branch against its base plus its pull-request body: claims, failure paths, steps, older state, guards, tests. Takes `{INPUT_PATH}`, `{BASE}` and `{HEAD}`. |
| `adversarial-gate.sh` | Entrypoint — `render`, `run`, `deep`, `rank`, `lenses`, `test`. |
| `rank.py` | The optional Jev ordering: parse the findings, ask one question each, reorder and label. Never removes one. |
| `tests/test_deep.py` | `deep` against a fake claude: the tool list holds no write tool, the lens reaches claude in the checkout, the bound kills its tree. |
| `tests/test_run.py` | The `run` regression suite (sd:790): the bound fires, an empty or missing `--out` is refused. |
| `tests/test_rank.py` | The ordering contract, against a stub `jev`: on unless switched off, degrades to today's output, and the same set of findings either way. |

## Order the findings by a Jev judgment

The reviewer ranks its own findings by severity. `rank` asks a second, narrower
question per finding — *is this a real defect in the document under review, as
opposed to a stylistic preference or a restatement of what the document already
says?* — and uses the answer to order them, so the reader meets the strongest
objection first. Each finding gets a visible label with its probability, and the
result gets a note at the top saying what the order means.

**It never drops, hides or filters a finding.** Ordering and a label, nothing
else. The whole value of a hostile read is that it says the unwelcome thing, and
a confidence filter that quietly removes one defeats it — the low-scored finding
is the one to read last, not the one to skip. The set of findings in the file
after `rank` runs is the set that was in it before, and
`test_the_set_of_findings_is_identical_with_and_without_jev` is what holds that.
Only a run of findings sitting back to back is reordered, so a finding cannot be
carried out from under the prose that introduces it.

### It is on unless you switch it off

Jev is experimental, and CLAUDE.md's rule is that nothing may depend on it. So
this is additive, and it subtracts only: one call decides it.

```sh
jev enabled JEV_ADVERSARIAL_GATE   # 0: keyed, switched on, and this stage is on
export JEV_ADVERSARIAL_GATE=0      # today's output, byte for byte
```

**Unset means on.** `0`, `off`, `false`, `no` and `disabled` switch this stage
off, in any case; every other value leaves it on, the `1` this used to require
included. It only ever subtracts: `jev enabled` reads the fleet switch and the
key first, so this variable can take the stage out and can never put it back in
on a machine that cannot answer.

`run` calls `rank` on its own output under exactly that condition and no other.
`rank --in FILE` is the same thing on a result you already have, and it reads
the same switch: an explicit verb does not override it.

Every failure — the stage switched off, Jev off or unkeyed, no `jev.sh` beside this folder, a
request that fails, a response that does not cover every finding, an output this
cannot parse, as one where the end of a code block is unclear — leaves the file exactly as the reviewer wrote it and says why on
stderr. It is never silent and never fatal: **`run`'s exit code does not change**,
because ordering is a courtesy and the reviewer's result is the thing that matters.
A file that was ordered once is not ordered again.

The sibling entrypoint is reached by path — `<repo root>/local-jev/jev.sh`,
resolved from this script's own real directory — and not by `jev` being on
`PATH`. This script is invoked through the `~/bin/common/adversarial-gate`
symlink, and through the symlink sibling files are missing. `ADVERSARIAL_GATE_JEV`
overrides the path; the suite drives a stub across it, so no test reaches the
network.

### What leaves the machine

Every Jev call leaves the machine, and this tool reads documents that may be
unpublished drafts. What is sent is **the text of each finding, truncated to
1500 characters, and nothing else** — as one `ask` request, so N findings cost
one round trip rather than N. A finding quotes a line of the document under
review, because `core.md` requires it to, so that line goes with it. The
document itself is never sent, and neither is the repository, the path, or
anything the reviewer did not write into a finding.

**Reviewing a confidential draft? Set `JEV_ADVERSARIAL_GATE=0` before the
run.** The finding text carries quoted spans of the draft out to a third party,
and no ordering is worth that. Doing nothing sends it: the stage is on unless
that variable says otherwise, so keeping a draft off the wire is an action you
take, not one you omit. `jev off` and an unkeyed machine stop it too.

**Ledger subject and run (sd:2953).** `rank`'s `jev ask` passes `--subject adversarial-gate:<16 hex>`: the first 16 hex of the sha256 of the result file's bytes as the reviewer wrote them, before ordering. CRLF line ends count. The success line names it. An outcome recomputes it from that unranked file with `shasum -a 256 FILE | cut -c1-16`. `adversarial-gate.sh` exports `JEV_RUN=adversarial-gate-<UTC yyyymmddThhmmss>-<4 hex>` once per run, unless the run that started it set one.

## What this does not do

It does not decide whether a claim is true. It reads the repository, not the sources the
repository cites, so a citation-strength finding from it is a question addressed to a
human, not an answer. Whoever calls it is responsible for saying so wherever the output
lands — `sd writing adversarial` stamps that sentence into the head of every `adversarial.md` it writes.

It is also not a gate by itself: nothing here blocks a publish. The calling repo decides
what an unresolved finding means. In the writing pack it blocks `review -> ready`; in the
research repos it is a line in the document's Status section.
