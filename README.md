# semantic-map

A semantic index of **one project folder** for LLM agents. Point it at a project (code,
docs, notes, PDFs, client emails, design tokens, organised in subfolders or not) and an agent
(Hermes, Claude Code, OpenClaw, any MCP client) can find the few relevant files or sections
for its task **without reading everything**. The index stays current while the agent works.

It returns **pointers and short snippets, not generated answers**: the agent is the
reasoner, semantic-map is its map. Everything runs locally (Ollama, or any
OpenAI-compatible embeddings endpoint). Nothing outside the project folder is indexed.

## How it works

- **Per project.** The index lives in `<project>/.semantic-map/` (git-ignored through its own
  `.gitignore`; your project's `.gitignore` is untouched) and covers that folder and its
  subfolders only. Delete the folder to remove the index.
- **Agents start it themselves.** The agent's MCP config runs `semantic-map mcp --project PATH`
  (stdio). That process indexes the project, **watches it** (files the agent or you create,
  edit, move or delete are re-indexed within seconds) and answers the agent's lookups.
  Several sessions on one project are fine: one indexes, the others read.
- **What it finds.** Search by meaning (and exact words for names/identifiers), files related
  to a file with the reason (shared terms, closest section pair, shared topics), and an
  overview of the topics that span the project's files.

## Quick start

Requirements: Python 3.11+ and [Ollama](https://ollama.com) running locally.

```bash
git clone <this repo> ~/semantic-map && cd ~/semantic-map
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/semantic-map quickstart /path/to/your/project
```

`quickstart` checks Ollama (pulls the `embeddinggemma` embedding model if missing), indexes
the project with all its subfolders, and prints ready-to-paste configs for your agent.

## Agent quick start

### Hermes Agent

1. Index the project once (optional - the agent's server would also do it on first start):
   `semantic-map quickstart /path/to/project`
2. Add to `~/.hermes/config.yaml` (use the absolute path `quickstart` prints for the command):
   ```yaml
   mcp_servers:
     project_map:
       command: "/home/you/semantic-map/.venv/bin/semantic-map"
       args: ["mcp", "--project", "/path/to/project"]
       tools:
         include: [find, read, related, overview, status]   # read-only; drop to allow add/link
   ```
   Hermes exposes the tools as `mcp_project_map_find`, `mcp_project_map_read`, ...
   One entry per project; give each a different name.
3. Tell the agent to use it. Hermes loads `AGENTS.md` (or `.hermes.md`) from its working
   directory into the system prompt. Add to the project's file:
   ```markdown
   ## Context lookup
   This project is indexed by semantic-map (tools `mcp_project_map_*`). Before opening files,
   call `mcp_project_map_find` to locate the relevant files and sections, then
   `mcp_project_map_read` for just those. Use `mcp_project_map_related` on a file to find
   connected notes, emails or design docs. For exact names (functions, files, error strings)
   pass mode="hybrid". To search one category only, pass scope="<project>/<subfolder>".
   ```

### Claude Code

Inside the project: `claude mcp add semantic-map -- /home/you/semantic-map/.venv/bin/semantic-map mcp --project "$PWD"`
(or `semantic-map quickstart --register-claude`).

### Any other MCP client

Configure a stdio server with the command `semantic-map mcp --project /path/to/project`.
For clients that only speak HTTP: `semantic-map serve --project /path/to/project` serves MCP at
`http://127.0.0.1:<port>/mcp` (port printed on start).

### Tools

| Tool | What it returns |
|---|---|
| `find(query, k, mode, scope)` | ranked files with section ids, line ranges and short snippets. `mode`: `rare` (default: meaning + exact matches for rare words and identifiers), `semantic`, `hybrid`, `keyword`; a first line warns when nothing looks relevant; `scope` limits to a subfolder |
| `read(section_id)` / `read(path, start_line, end_line)` | just that text |
| `related(path or source_id)` | files related by meaning, with reasons and manual links |
| `overview()` | topic clusters and topics spanning several files |
| `status()` | index size, indexing progress |
| `add(path)`, `link(a, b, note)`, `unlink(id)` | rescan / record a manual link (paths outside the project are refused) |

## Commands

All take `--project PATH` (default: the current directory).

```bash
semantic-map quickstart [PATH]      # check setup, index, print agent configs
semantic-map mcp                    # stdio MCP server (what agents run)
semantic-map serve                  # web UI + HTTP API + MCP over HTTP (search, map, sources, ...)
semantic-map index                  # re-index now (normally the watcher does this)
semantic-map find "question" [--mode hybrid] [--scope SUBFOLDER]
semantic-map read SECTION_ID
semantic-map status | doctor
```

The web UI needs the frontend built once in a source checkout:
`cd web && npm install && npm run build`.

## What gets indexed

Markdown, text, code (most languages), PDFs with a text layer, Jupyter notebooks (cells, not
outputs), emails (`.eml`, Outlook `.msg`: subject, sender, recipients, date, attachment names
and body), and data files (CSV/JSONL/large JSON - indexed as a short description: columns,
structure, samples). Images and binary design files (`.ase`, `.fig`, ...) are not indexed;
text-based design tokens (CSS/SCSS/JSON) are. Skipped: `.gitignore`d files, build/vendor
folders, binaries, likely secrets (`.env`, keys, credentials) and browser profiles.
Originals are never modified.

## Configuration

User-level preferences in `~/.config/semantic-map/config.toml` (or `$SEMANTIC_MAP_CONFIG`),
per-project overrides in `<project>/.semantic-map/config.toml`; every key can also be set as
an environment variable `SEMANTIC_MAP_<KEY>`:

```toml
embed_backend = "ollama"          # or "openai" for any OpenAI-compatible /v1/embeddings
embed_model = "embeddinggemma"    # measured best; "nomic-embed-text" is 2x faster
embed_dims = 0                    # 0 = full; fewer dims for Matryoshka-trained models
ollama_url = "http://127.0.0.1:11434"
watch = true                      # re-index automatically when files change
port = 7341                       # `serve` (next free port is used if taken)
```

`serve` binds to 127.0.0.1 only. `--global` on any command uses a user-level shared index
(`~/.local/share/semantic-map`) instead of a project - used by the benchmark and eval tooling.

## Development

```bash
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
cd web && npm install && npm run dev     # UI dev server, proxies /api to :7341
npm run build                            # builds into src/semantic_map/web_dist
```

Design notes: [`docs/project-scope.md`](docs/project-scope.md),
[`docs/decisions.md`](docs/decisions.md), plans in [`docs/plans/`](docs/plans/), open work in
[`NEXT_STEPS.md`](NEXT_STEPS.md).

## License

MIT - see [LICENSE](LICENSE).
