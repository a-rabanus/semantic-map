# Next steps (handover for a fresh session)

Written 2026-10-06. Read `CLAUDE.md`, then `docs/decisions.md` (newest decisions win over
`docs/project-scope.md`), then this file.

## Where things stand

- **Working:** local service (Starlette) with HTTP API, MCP at `/mcp` (streamable HTTP), web UI
  (React/Vite: Search, Map, Sources, Builds, Eval questions, Jobs), CLI incl. `quickstart`.
  Ingest of markdown/text/code/PDF/notebooks/data files; SQLite (WAL) + FTS5 + LanceDB;
  builds (embedding configurations) with evaluation; relations: related files with reasons,
  topic hyperedges, hypergraph map (hulls / hub-and-spoke / bipartite / pairwise).
- **Defaults (measured):** `embeddinggemma` via Ollama, `semantic` search mode. Evidence:
  `docs/decisions.md` (2026-10-05 benchmark, 2026-10-06 eval v2).
- **On the author's machine:** service data in `~/.local/share/semantic-map`, config in
  `~/.config/semantic-map/config.toml`; ~1,800 files indexed; active build is
  `embeddinggemma:latest-pathctx` (folder-path context; equal to the default in eval v2).
  Private benchmark data, corpora, eval sets and logs live in the git-ignored
  `.docs-and-benchmarks/` (see its README and `process/log.md`).
- **Running the service while developing:** `semantic-map serve` (or `quickstart`). To stop a
  background instance, kill the PID listening on the port
  (`ss -ltnp 'sport = :7341'`) - `pkill -f "semantic-map serve"` also kills the calling shell.

## 1. Eval: finish v2 (small, do first)

- [ ] **Human questions**: the user enters 30-50 on the web UI page "Eval questions"
      (stored in `.docs-and-benchmarks/eval/v2/human.jsonl`). Then re-run
      `scripts/eval_v2/score.py .docs-and-benchmarks/eval/v2` - they appear as stratum `human`.
- [ ] **Identifier-lookup slice**: questions that name a function/file/error string (eval v2
      masked identifiers, so it under-measures `hybrid`/`keyword`). Then decide whether `auto`
      should exist (it lost to `semantic` by 3 points overall, 20 on hard questions) or be
      replaced by a rare-term keyword channel (below).
- [ ] **Terse queries**: only 5% of v2 is terse (asked 20%); generate a terse-only batch.
- [ ] **Scripts robustness**: snapshot the build list at start and skip builds deleted
      mid-run (a UI deletion crashed `score.py`); incremental judging of sections a new
      system retrieves that were never pooled (report `judged@10` < 1.0 until then).
- [ ] Optional: put Wikipedia-only questions + judgments in the repo as a public benchmark
      (CC BY-SA; regenerate pools against the public corpus only).

## 2. Search quality

- [ ] **"No good match" signal**: top-1 similarity separates unanswerable from answerable
      questions (0.32 vs 0.57, AUROC 0.99, n=14). Calibrate a per-build threshold from the eval
      and add `confidence` / "nothing relevant found" to `find` output for agents.
- [ ] **Rare-term keyword channel**: send only high-IDF query terms to FTS5 so paraphrases get
      no keyword distractors; evaluate against `semantic` and `hybrid`.
- [ ] **Reranker experiment**: Qwen3-Reranker-0.6B or bge-reranker-v2-m3 over the top 30 via a
      llama.cpp server in reranking mode (Ollama has no rerank endpoint); measure on eval v2
      (+ latency; target < 1 s).

## 3. Topics and map

- [ ] Merge duplicate topics (member Jaccard >= 0.6 or close centroids).
- [ ] Try Leiden on the section kNN graph or HDBSCAN instead of k-means (natural sizes,
      noise left unassigned); compare coherence and the map compactness ratio (now 0.23).
- [ ] Stable topic ids persisted in SQLite (assign new sections to existing topics, recluster
      on a schedule) so the map doesn't reshuffle; optional one LLM call per topic for labels.
- [ ] Map at scale: topics as nodes with drill-down (semantic zoom) beyond ~5k files.

## 4. Performance and scale (tens of GB)

- [ ] Relation index rebuild in a background thread (first request after a change waits ~4 s).
- [ ] Persist file-level vectors in LanceDB; ANN for `related`; mini-batch k-means for
      topics - the relation index currently holds all vectors in RAM.
- [ ] Periodic maintenance job (LanceDB compaction + old-version cleanup; files replaced by a
      compaction are only removed on the next run).
- [ ] Section-level dedupe by content hash (boilerplate, copied repos); priority ingest
      (small/recent files first).
- [ ] Stable section ids (hash of path + heading path + position) so agents' cached ids and
      eval anchors survive edits.

## 5. Inputs

- [ ] **Code via tree-sitter** (Python first): function/class sections, imports/calls/defines
      links, token-based section sizing (code is ~2x tokens per char), optional one-line
      function summaries for "similar functionality".
- [ ] **Agent chat sessions**: adapters for OpenClaw JSONL (tree via `id`/`parentId`), Hermes
      (`~/.hermes/state.db`, read-only), Claude Code JSONL, generic OpenAI/ShareGPT JSONL
      (design in `docs/decisions.md`, 2026-10-05).
- [ ] OCR for scanned PDFs (12 in the author's corpus have no text layer) - deferred.

## 6. Packaging and distribution

- [ ] Ship the built web UI inside the wheel (hatch build hook running `npm run build`, or a
      release workflow) so `pip install` users don't need Node.
- [ ] stdio MCP shim (`semantic-map mcp-stdio`, proxying to the HTTP service) for clients
      without streamable HTTP support.
- [ ] `semantic-map install-service` to write and enable the systemd user unit.
- [ ] CI: pytest + ruff + `npm run build` on push.

## Not yet verified

OpenAI-compatible embedding backend (no server tested), systemd unit install, phone-width
layout, cancelling a running job from the UI, activating builds while an ingest runs.
