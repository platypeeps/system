# local-graphiti-mcp

Graphiti knowledge-graph MCP server with bundled FalkorDB via docker compose.
FalkorDB on `:6381` + UI on `:3004`, MCP server HTTP on `:8085` (8083 is google_workspace_mcp on the host, 8084 is local-llama-cpp). Graph data in
`./falkordb_data`, logs in `./mcp_logs` (both gitignored).

## Usage

```sh
mkdir -p ~/.config/system/graphiti-mcp
cp .env.example ~/.config/system/graphiti-mcp/.env   # once, fill in GOOGLE_API_KEY / OPENAI_API_KEY
./graphiti-mcp.sh start|stop|update
```

`start` returns once the container runs. `docker ps` shows `healthy` only when
FalkorDB and the MCP server's `/health` both answer.

## Gotchas

- Published on `127.0.0.1` only. These are local dev services, several with a
  credential written into this repo, so nothing off this machine can reach
  them. Change the bind in the script if you deliberately want LAN access.

- This stack bundles its own FalkorDB, so it publishes on `6381`/`3004` to
  stay clear of `local-redis` (`6379`) and `local-falkordb` (`6380`/`3003`).
  Container-internal ports are still `6379`/`3000`. Override the host side
  with `GRAPHITI_FALKORDB_PORT` / `GRAPHITI_UI_PORT`.
- API keys live only in `~/.config/system/graphiti-mcp/.env` (`$SYSTEM_TOOLS_CONFIG/graphiti-mcp/` when that is set), outside the
  checkout, or in the environment. The script loads it with `st_source_env`,
  so a `@secret:<name>` value resolves through `local-secrets` (sd:13530),
  and compose fills the container's `environment:` list from the result; it
  reads no env file, and a `./.env` here is ignored. Start refuses without a
  `FALKORDB_PASSWORD`. A variable the container needs goes in that list.

- `GRAPHITI_LLM_PROVIDER` is `gemini` (default) or `openai`; compose passes it
  as `LLM__PROVIDER`, the name the server reads. Embeddings stay on OpenAI
  unless `EMBEDDER__PROVIDER` and `EMBEDDER__MODEL` are set, so the default
  needs both keys. Set them only on an empty graph: vectors do not mix.
- Start runs `effective.py` in the image first. It prints the LLM and
  embedding provider and model the server loads, and starts nothing on a
  mismatch or a missing key: the server itself falls back to OpenAI.
  A check that cannot run, as with Docker stopped, is reported as that.

## Auth

`FALKORDB_PASSWORD` in that `.env` protects the embedded FalkorDB (published on
host `:6381`). The upstream image only feeds it to the MCP client, so
`docker-compose.yml` overrides the entrypoint to patch `--requirepass` into
the server at container start. Connect with
`redis://default:<password>@localhost:6381`; UI on `:3004` takes the same.
