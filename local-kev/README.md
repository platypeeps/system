# local-kev

Run Kev on this Mac: a small open-weights model with the same System One API
as TypeSafe's hosted model.

Kev is Jared Palmer's open reproduction. It answers typed questions about a
state (`noul`, `choice`, `score`) with probabilities, as its hosted peer does.
`local-jev` sends every call here by default (`JEV_LOCAL_ONLY=1`,
sd:13552). Kev itself is not part of this
repository: `install` clones it to `~/.local/share/system/kev`, outside
this checkout. This folder holds the wrapper and the LaunchAgent.

## Usage

```sh
./kev.sh install          # clone or fast-forward Kev, then uv sync --extra serve
./kev.sh serve            # run the server in the foreground
./kev.sh agent-install    # run it as a LaunchAgent, started at login
./kev.sh agent-uninstall  # stop and remove the LaunchAgent
./kev.sh status           # 0 healthy, 3 not installed or not running, 1 broken
./kev.sh test
```

The server listens on `127.0.0.1:8009` only. The first `serve` downloads the
checkpoint into the Hugging Face cache. On a machine
with `/Volumes/models/huggingface` the cache goes there; otherwise it is the
library default, `~/.cache/huggingface`.

One request by hand:

```sh
curl -s http://127.0.0.1:8009/v1/systemone -H 'Content-Type: application/json' -d '{
  "model": "kev-latest",
  "state": "The deploy failed twice tonight.",
  "questions": {"q": {"type": "noul", "instructions": "Does this need a human?"}}
}'
```

The answer carries `latency_ms`, the server's own time for the request.

## Configuration

Every value is optional. Copy `.env.example` to `<config>/kev/.env` (`<config>`
is `$SYSTEM_TOOLS_CONFIG`, default `~/.config/system`); an exported value wins
over the file, an empty one too: `KEV_API_KEY=` switches auth off, and
`HF_HOME=` leaves Hugging Face its own default cache.

| Variable | Default | Meaning |
| --- | --- | --- |
| `KEV_MODEL` | `jaredpalmer/kev-4b@v1.0` | The checkpoint: a Hub id, optionally `@revision`, or a run directory |
| `KEV_PORT` | `8009` | The loopback port |
| `KEV_DIR` | `~/.local/share/system/kev` (sd:13544) | The checkout `install` makes and `serve` runs |
| `KEV_REPO_URL` | Kev's GitHub repository | Where `install` clones from |
| `KEV_API_KEY` | unset | A bearer token the server then requires |
| `HF_HOME` | see above | The Hugging Face cache |
| `SYSTEM_TOOLS_LABEL_PREFIX` | `local.system-tools` | The LaunchAgent label is `<prefix>.kev`; set it once in `<config>/shared.env` |

Kev pins Python 3.13 in its own `.python-version`; `uv` fetches it.
`serve` runs the venv's python that `install` built, not `uv run`: no uv
process runs beside the server, so the nightly uv prune leaves it alone.
The server runs on MLX, so it needs Apple Silicon.

## The LaunchAgent

`agent-install` renders `kev.plist.template` into
`~/Library/LaunchAgents/<prefix>.kev.plist` and starts it with `RunAtLoad` and
`KeepAlive`. A crash restarts it after at most 60 seconds (`ThrottleInterval`).
Its output goes to `kev.log` and `kev.err.log` in `~/.local/state/system/kev`.
The checkout lives in `~/.local/share/system/kev` (sd:13544). With `KEV_DIR`
unset, the first `kev.sh` run moves a checkout still in this folder there,
in one rename, and leaves a link: the venv's editable install names the old
path. Run `kev.sh install` to rebuild the venv on the new path. The files
in `logs/` move one by one; `logs/` stays a real folder with its tracked
`.gitkeep`, so an older pin checks out over it. A HOME that does not hold
this checkout, such as a test runner's, moves nothing.
The agent runs `kev.sh serve`, so a change to `.env` takes effect at the next
restart: `agent-install` again.

## Label review

Label a Kev label file on the dashboard's Decide page, Scoring tab, not in the review app under `kev/tools/review`.
File it as a batch, label it with the digits, then export Kev's `reviews.jsonl` shape:

```sh
sd-db review file --kev labels.jsonl --batch aura-names --blind
sd-db review export <item> --out reviews.jsonl --format reviews
```

The last option of every question is `(drop)`.
In an open batch, Details marks the proposed label; its digit accepts it.
A blind batch shows no proposal, so every label is a relabel.

## Status

`status` asks `GET /v1/models`. A card whose `run` is `KEV_MODEL` is healthy (0).
No checkout, or nothing listening, is nothing to check (3), so a machine that
never installed Kev stays silent in `local-health-check`. A port that answers
something else, an error, or no answer within 5 seconds is broken (1). So is
another model: Kev loads a fallback run when the one it was given is missing.

## Tests

`./kev.sh test` runs the suite in `tests/` with `launchctl`, `uv` and `git`
stubbed on `PATH` and a loopback stub for `/v1/models`. Nothing reaches
launchd or the network. `make check` runs it in the tools leg.
