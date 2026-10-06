# Next steps (handover for a fresh session)

Written 2026-10-06; updated after the switch to per-project indexes, the file watcher and email ingest. Read `CLAUDE.md`, then `docs/decisions.md` (newest decisions win over
`docs/project-scope.md`), then this file.

## Where things stand

- **Per-project by design (2026-10-06):** an index covers one project folder and lives in
  `<project>/.semantic-map/`. Agents run `semantic-map mcp --project PATH` (stdio); the first
  process per project holds `indexer.lock` and runs ingest + the watcher, others read and
  take over when it exits. Paths outside the project are refused. `--global` keeps the old
  shared index for the benchmark/eval tooling.
- **Working:** stdio MCP server, plus `serve` (Starlette) with HTTP API, MCP at `/mcp`, web UI
  (React/Vite: Search, Map, Sources, Builds, Eval questions, Jobs), CLI incl. `quickstart`.
  Ingest of markdown/text/code/PDF/notebooks/emails (.eml/.msg)/data files, with a file
  watcher that re-indexes changes automatically; SQLite (WAL) + FTS5 + LanceDB;
  builds (embedding configurations) with evaluation; relations: related files with reasons,
  topic hyperedges, hypergraph map (hulls / hub-and-spoke / bipartite / pairwise).
- **Defaults (measured):** `embeddinggemma` via Ollama, `semantic` search mode. Evidence:
  `docs/decisions.md` (2026-10-05 benchmark, 2026-10-06 eval v2).
- **On the author's machine:** the old *global* test index (~/Documents, ~/Desktop, the
  Wikipedia corpus; ~1,830 files) is kept in `~/.local/share/semantic-map` as a test dataset
  for the eval scripts (they call `load_settings()` without a project); its service is
  stopped and nothing uses it by default. Active build there: `embeddinggemma:latest-pathctx`.
  Private benchmark data, corpora, eval sets and logs live in the git-ignored
  `.docs-and-benchmarks/` (see its README and `process/log.md`).
- **Running the service while developing:** `semantic-map serve` (or `quickstart`). To stop a
  background instance, kill the PID listening on the port
  (`ss -ltnp 'sport = :7341'`) - `pkill -f "semantic-map serve"` also kills the calling shell.

## 0. Any-topic flexibility (how the map is built, and what to change)

**How the map is made today - no topic is built in.** Nothing in the code knows about AI,
computing or any domain. Every structure is derived from whatever is indexed:
sections → embeddings (embeddinggemma, multilingual) → *related files* = nearest neighbours
above a corpus-relative baseline (p97 of random pairs, so it adapts to any corpus) → *topics*
= k-means over section vectors (k ≈ √sections) whose tight members span ≥ 2 files → *labels*
= the most distinctive words of each topic's sections (c-TF-IDF) → *map* = files + topic
hyperedges laid out by ForceAtlas2. A cooking blog, a law practice or a codebase get their own
topics the same way. The author's test map *looked* like "AI / unconventional computing" because the
Wikipedia test corpus (523 of 1,827 files) was part of that global test index. With
per-project indexes, a project's map only ever reflects that project.

What still ties it to *English* and to *one big index*:
- [ ] **Language-aware text processing.** Keyword search uses the English Porter stemmer
      (`db.py`), topic labels and shared terms an English stopword list and an ASCII-only
      word pattern (`relate.py`: `[a-zA-Z]...` splits "Präsentation"). Make the word pattern
      Unicode (`\w`), detect each section's language (cheap: stopword ratios or `lingua`),
      keep stopword lists per language (start with English + German), and use FTS5's
      `unicode61 remove_diacritics 2` without Porter for non-English text (or a trigram
      index). Embedding search is already multilingual.
- [x] **Per-project maps** - done by making every index per project (2026-10-06).
- [ ] **Category-level views inside a project**: add `scope` (subfolder) to `overview`,
      `related` and the map API, so an agent can ask for the topics of `emails/` or `design/`.
- [ ] **Adaptive topic granularity.** k ≈ √sections suits ~10k sections; small projects get
      too few topics, huge corpora too many. Use a graph-based method (Leiden on the kNN
      graph, or HDBSCAN) with a resolution chosen by a quality score, and a 2-level hierarchy
      (broad themes → sub-topics); folder structure can seed the top level.
- [ ] **Better labels for unfamiliar domains.** Word-based labels work in any domain but read
      like keyword lists. Optional: one local-LLM call per topic ("name this topic in 2-5
      words" from its central sections); cache by topic membership.
- [ ] **Re-validate defaults per domain.** Model choice, search mode and thresholds were
      measured on Wikipedia + the author's notes/code. The eval pipeline is domain-agnostic
      (`scripts/eval_v2/` samples from whatever is indexed): run it - plus a few human
      questions - on a new kind of collection before trusting the defaults there.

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

## Project-mode follow-ups

- [ ] Windows: the indexer lock uses `fcntl.flock` (Linux/macOS); add `msvcrt.locking`.
- [ ] Web UI in project mode: the Sources page still offers a folder picker (adding paths
      outside the project is refused with 403) - replace with "Rescan project"; show the
      project name in the header; live job events reach the UI only when `serve` is the
      indexer process (a stdio agent session may hold the lock) - poll as a fallback.
- [ ] Builds/Eval pages work per project but the eval tooling (`scripts/eval_v2/`) reads the
      global index - add `--project` to those scripts.
- [ ] Agent smoke test with a real Hermes install (not installed on the author's machine; the
      stdio server was verified with the MCP SDK client, incl. two concurrent sessions).
- [ ] Optional `semantic-map init` writing an `AGENTS.md` snippet into the project.

## Watcher follow-ups

- [ ] Rescans walk the whole root (cheap: ~1 s per 1-2k files, unchanged files skipped by
      size/mtime). For very large roots, ingest just the changed paths (with gitignore checks
      for single files) and rescan the root only for directory events.
- [ ] Surface watcher state in the UI (Sources page: watched dirs, polling fallback).
- [ ] `.msg` dates come from transport headers; messages without them get no date (parse the
      binary property stream for PR_CLIENT_SUBMIT_TIME).

## Not yet verified

OpenAI-compatible embedding backend (no server tested), systemd unit install, phone-width
layout, cancelling a running job from the UI, activating builds while an ingest runs.
