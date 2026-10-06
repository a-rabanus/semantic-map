# Plan - service + web UI (milestones 1, 2 and 5 merged)

Status: **built and verified 2026-10-05** - React + Vite, sigma.js, phases A→B→C.

### Verification (2026-10-05, real service, snap Chromium via claude-in-chrome)
- A: folder added through the UI folder picker; live job progress over SSE; 682 files /
  8,891 sections ingested (Wikipedia corpus, Obsidian vault, ~/Documents/Projects, this
  repo); search results with headings, line ranges, channels; rescan skips unchanged files;
  `.env` skipped as secret. MCP: SDK client and a headless Claude Code session
  (`claude -p --mcp-config`, find → related → overview) answered correctly.
- B: related files with reasons (shared terms, closest section pair, shared topics);
  manual link/unlink (API); hypergraph map in three views - topic hulls (compact topics) /
  hub-and-spoke (spread-out topics), bipartite, pairwise; topic isolation panel.
- C: second build (nomic) created and indexed from the UI, both builds evaluated, comparison
  table, activate/delete controls present (activation not exercised to keep the default).
- Not verified: OpenAI-compatible backend (no server running), systemd unit install,
  phone-width layout, cancel button on a running job.

The user asked for the web UI from `project-scope.md` §3.8 right after the embedding
benchmark. Every UI page needs backend pieces that don't exist yet, so this plan builds
them in thin vertical slices: each phase ends with something visible and verified in the
browser (claude-in-chrome, snap Chromium).

## What the UI must do (from scope §3.8)

| Page | Features | Backend it needs |
|---|---|---|
| **Sources** | list sources (path, type, size, sections, status); add file/folder via a **folder browser on the service machine**; delete; re-scan a root | roots, sources, blob store, ingest, ignore/secret rules |
| **Jobs** | background job progress (files done/total, current file, errors), live | job queue + progress events (SSE) |
| **Search** | the same `find` an agent gets: ranked files/sections, snippet, location, score, which channel matched | FTS5 + vectors + RRF |
| **File detail** | sections with locations; **related files with reasons** (best section pair, shared terms, score); manual links with notes; link/unlink | `related` computed at query time; manual links table |
| **Similarity map** | graph of files linked by meaning; colour by folder/topic; click → file detail; filter by score | file vectors, top-k + margin over baseline, map snapshot per build |
| **Builds** | list; create (embedding model, dims, section size, link params); **compare table** (recall@5, file@5, ingest time, index size); make active | builds table, per-build LanceDB table, eval runner |

## Phases

**A - service core** (milestone 1): config, SQLite (WAL) + FTS5, blob store, roots +
scan with ignore/secret rules, markdown/text splitters, embedder interface (Ollama +
OpenAI-compatible), LanceDB vectors, job queue, `find`/`read`, Starlette app with HTTP
API + MCP at `/mcp`, CLI. UI shell: Sources, Jobs, Search pages.
*Verify*: ingest the Wikipedia corpus + notes from the UI, watch progress, search;
same search from Claude Code over MCP.

**B - relations**: file vectors (mean of section vectors, hub-aware), `related` with
reasons, manual links, map snapshot. UI: File detail + Similarity map.
*Verify*: related lists make sense on the Wikipedia topics; map renders ~600 files.

**C - builds**: builds table, create/re-index into a new LanceDB table, eval runner
wired to `eval/questions`, comparison table, make active. UI: Builds page.
*Verify*: two builds (e.g. nomic vs qwen3-0.6b) compared in the UI.

## Technical approach

- **API**: JSON under `/api/*`; progress via Server-Sent Events (`/api/events`) - one
  stream, no polling.
- **Frontend**: React + TypeScript + Vite in `web/`, built into `src/semantic_map/web_dist/`
  and shipped inside the Python wheel, so users never need Node. `index.html` served with
  `Cache-Control: no-cache`, hashed assets as immutable.
- **Graph**: sigma.js + graphology (WebGL; stays fast with thousands of nodes, which
  tens of GB of sources will produce). Cytoscape.js is the alternative (richer layouts,
  slower beyond a few thousand nodes).
- **Folder browser**: `/api/fs?path=` lists directories on the service machine; the
  service binds to `127.0.0.1` only, since this exposes the filesystem.
- **Port**: 7341.

## Hypergraph view (added after user input)

Topics are hyperedges (n-ary), not pairwise edges. Following XGI's techniques
(`barycenter_spring_layout`, convex hulls, bipartite drawing): the layout adds a phantom
node per topic linked to its members (ForceAtlas2, LinLog mode; member pull = coherence×6/√order,
pairwise links weighted ×0.3). Compact topics are drawn as padded convex hulls on a canvas
overlay; topics whose members are spread out (mean distance > 6% of the viewport diagonal)
as hub-and-spoke from their barycenter, since a hull would cover the map. Measured: topic
members end up ~4x closer than random file sets (median spread ratio 0.23).
