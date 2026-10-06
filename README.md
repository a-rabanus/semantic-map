# semantic-map

A local service that links your files to each other **by meaning** - notes, research,
documents, agent chat sessions and codebases - so an LLM agent (Claude Code, Hermes,
OpenClaw, any MCP client) can find the few relevant files or sections for a task
without reading everything.

It returns **pointers and short snippets, not generated answers**: the agent is the
reasoner, semantic-map is its map and index. Everything runs locally (Ollama, or any
OpenAI-compatible embeddings endpoint).

## What it does

- **Ingest** folders: files are split along their structure (markdown headings, paragraphs,
  top-level code blocks) with exact line ranges. `.gitignore`, build/vendor folders,
  binaries and likely secrets (`.env`, keys, credentials) are skipped. Unchanged files are
  skipped by hash on rescan; originals are never modified.
- **Search** (`find`): keyword (SQLite FTS5/BM25) and semantic (embeddings) results fused.
- **Relate** (`related`): files similar in meaning, each with a reason - the closest
  section pair and distinctive shared terms - measured against this corpus's own
  baseline so generic files don't link to everything. Manual links with notes.
- **Overview / map**: topic clusters and a similarity graph of all files.
- **Builds**: index the same sources with different embedding models or dimensions,
  compare retrieval quality on your own questions, and pick the active one.

## Quick start

Requirements: Python 3.11+, [Ollama](https://ollama.com) running locally, and (for the
web UI, when installing from source) Node.js 20+.

```bash
git clone <this repo> semantic-map && cd semantic-map
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/semantic-map quickstart ~/notes            # or omit the folder to be asked
```

`quickstart` checks Ollama and pulls the embedding model if needed (`embeddinggemma`),
builds the web UI, starts the service in the background, indexes the folder **and all its
subfolders**, and prints how to connect agents. Add `--register-claude` to register the MCP
server with Claude Code in one go. More folders: `semantic-map add PATH` or the web UI's
folder picker (Sources page).

### Use it from agents (MCP)

The service speaks MCP over streamable HTTP at `http://127.0.0.1:7341/mcp`:

```bash
claude mcp add --transport http semantic-map http://127.0.0.1:7341/mcp   # Claude Code
```

Any MCP client that supports streamable HTTP can use the same URL.

| Tool | What it returns |
|---|---|
| `find(query, k, mode, scope)` | ranked files with section ids, line ranges and short snippets. `mode`: `semantic` (default), `hybrid` for exact names/identifiers, `keyword`; `scope` limits to a folder |
| `read(section_id)` / `read(path, start_line, end_line)` | just that text |
| `related(path or source_id)` | files related by meaning, with reasons (shared terms, closest section pair, shared topics) and manual links |
| `overview()` | topic clusters and topics spanning several files |
| `add(path)`, `link(a, b, note)`, `unlink(id)`, `status()` | management |

### Everyday commands

```bash
semantic-map serve                    # run the service in the foreground
semantic-map add PATH [--wait]        # index another folder or file
semantic-map find "question" [--mode hybrid] [-k 8]
semantic-map read SECTION_ID
semantic-map status | doctor
```

To run it permanently, see `contrib/semantic-map.service` (systemd user unit).

### What gets indexed

Markdown, text, code (most languages), PDFs with a text layer, Jupyter notebooks (cells, not
outputs), and data files (CSV/JSONL/large JSON - indexed as a short description: columns,
structure, samples). Skipped: `.gitignore`d files, build/vendor folders, binaries, likely
secrets (`.env`, keys, credentials), and browser profiles. Originals are never modified.

## Configuration

`~/.config/semantic-map/config.toml` (or `$SEMANTIC_MAP_CONFIG`); every key can also be set
as an environment variable `SEMANTIC_MAP_<KEY>`:

```toml
port = 7341
embed_backend = "ollama"          # or "openai" for any OpenAI-compatible /v1/embeddings
embed_model = "embeddinggemma"     # measured best; "nomic-embed-text" is 2x faster
embed_dims = 0                    # 0 = full; fewer dims for Matryoshka-trained models
ollama_url = "http://127.0.0.1:11434"
data_dir = "~/.local/share/semantic-map"
eval_questions = ""               # JSON lines {question, path, start, end} for build comparison
```

The service binds to 127.0.0.1 only: its folder browser can list your filesystem.

## Development

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
cd web && npm install && npm run dev     # UI dev server, proxies /api to :7341
npm run build                            # builds into src/semantic_map/web_dist
```

Design notes: [`docs/project-scope.md`](docs/project-scope.md),
[`docs/decisions.md`](docs/decisions.md), plans in [`docs/plans/`](docs/plans/).

## License

MIT - see [LICENSE](LICENSE).
