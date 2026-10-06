# Milestone 1 - skeleton: ingest, hybrid search, read

Status: **draft - awaiting approval**

Goal: a running background service that ingests plain-text and markdown files from
registered folders, and lets an MCP client `find` sections and `read` them - with a
measured baseline for retrieval quality and ingest speed.

## Step 0 - embedding throughput benchmark (decides the runtime)

`scripts/bench_embed.py`: embed a fixed corpus (~2-5 MB of real notes/markdown, split to
~400-token sections) and report tokens/s, sections/s, peak VRAM, and output dimension.

| Runtime | Model |
|---|---|
| Ollama `/api/embed`, batched, explicit `num_ctx` | `nomic-embed-text` |
| Ollama | `qwen3-embedding:0.6b` (needs a pull, ~640 MB) |
| sentence-transformers on CUDA (needs torch, ~2-3 GB) | `nomic-ai/nomic-embed-text-v1.5` |

Also check: Ollama's silent truncation of long inputs, that both runtimes give
near-identical vectors for nomic (so the choice is purely about speed), and quality at
768 vs 512 vs 256 dims on the eval set from step 6.

Outcome recorded in `docs/decisions.md`: default runtime, section size, vector dims.

## Step 1 - config and layout

- `semantic_map/config.py`: TOML config at `$XDG_CONFIG_HOME/semantic-map/config.toml`,
  data at `$XDG_DATA_HOME/semantic-map/`; every value overridable by env var.
- Defaults: Ollama at `http://127.0.0.1:11434`, embed model from step 0.

## Step 2 - store

- SQLite (WAL) schema: `roots` (registered folders + ignore rules), `sources` (path,
  content hash, type, size, mtime, blob ref, status), `sections` (source, ordinal,
  location: line range + heading path, text, token count), `jobs`, `builds`.
- FTS5 virtual table over section text (+ heading path, file name).
- Content-addressed blob store (sha256, files never modified or deleted by the system).
- LanceDB: one table per build - `section_id`, vector; ANN index created once a table
  passes a size threshold (brute force below it).

## Step 3 - ingest

- Register a root; scan with ignore rules: `.gitignore` (via `pathspec`), built-in
  excludes (`.git`, `node_modules`, `.venv`, build dirs, binaries), and secret patterns
  (`.env*`, `*.pem`, `id_rsa*`, `*credentials*`, ...).
- Skip unchanged files by (mtime, size) then hash. Removed files are marked removed.
- Splitters: markdown by heading (keep heading path + line range; merge tiny sections,
  split oversized ones by paragraph); plain text by paragraph groups to a target size.
- Contextual text for embedding: `search_document: <file name> > <heading path>\n<text>`.
- Background job queue (one worker, resumable after restart), embeds in batches, writes
  in short transactions so searches never block.

## Step 4 - search

- `find(query, k)`: FTS5 top-N + vector top-N (`search_query:` prefix), fused with
  reciprocal rank fusion; group by file; return location, short snippet, score, and
  which channel(s) matched.
- `read(section_id | path:start-end)`: just that text.

## Step 5 - service, MCP, CLI

- One Starlette process: HTTP API under `/api`, MCP (official SDK, streamable HTTP) at
  `/mcp`. MCP tools: `find`, `read`, `add`, `status`.
- CLI `semantic-map` (HTTP client of the service): `serve`, `add <path>`, `find`, `read`,
  `status`, `doctor` (Ollama reachable, model present, GPU in use, embed dim probe).
- systemd **user** unit file in `contrib/`, documented, not auto-installed.

## Step 6 - evaluation baseline

- `eval/questions.yaml`: ~20 questions over the user's real notes, each with expected
  file(s)/section(s). Kept out of the repo if the notes are private (path configurable).
- `semantic-map eval`: recall@5 and MRR for keyword-only, vector-only and hybrid;
  ingest time per MB.

## Out of scope for milestone 1

Links / `related`, file cards, `overview`/clusters, code parsing, chat adapters, PDFs,
web UI, builds UI (a build is just a config + its LanceDB table for now).

## Verification

Service running as a user process; a real notes folder ingested; Claude Code connected
via `claude mcp add --transport http semantic-map http://127.0.0.1:<port>/mcp` and used
to `find` + `read`; eval numbers recorded in `HITCHES.md`.

## Open decisions

1. Which notes folder to use for the benchmark corpus and the eval questions?
2. OK to install torch + sentence-transformers into the project `.venv` (~2-3 GB) for
   the benchmark only?
3. OK to `ollama pull qwen3-embedding:0.6b`?
4. Service port (proposal: `7341`).
