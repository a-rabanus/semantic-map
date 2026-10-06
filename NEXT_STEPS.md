# Next steps (handover for a fresh session)

Written 2026-10-06; updated after the batch "confidence, rare mode, scope, German, project-mode UI" (plan `docs/plans/batch-2026-10-06.md`). Read `CLAUDE.md`, then `docs/decisions.md` (newest decisions win over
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
- **Defaults (measured):** `embeddinggemma` via Ollama, `rare` search mode (semantic + exact
  matches for rare words/identifiers), `find` reports a confidence label. Evidence:
  `docs/decisions.md` (2026-10-05 benchmark, 2026-10-06 eval v2 and search modes).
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
- [x] **Language-aware text processing** (2026-10-06, minimal): Unicode words, English +
      German stopwords. Measured: no German stemmer needed for the default mode (decisions).
      Open: stemming for `hybrid`/`keyword` on German text if users rely on those modes;
      more stopword languages on demand.
- [x] **Per-project maps** - done by making every index per project (2026-10-06).
- [x] **Category-level views inside a project**: `scope` on `overview`, `related`, map and
      hypergraph API, Map page folder filter (2026-10-06).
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

## 1. Eval: finish v2

- [ ] **Eval LLM without Claude spend** (user, 2026-10-06): question generation and judging
      should run on a local model (Ollama, e.g. `qwen3.5:9b` - kappa 0.65 vs Claude) or on a
      cloud model the user configures in the web UI (OpenAI-compatible endpoint + key), not
      on `claude -p`. Replace `scripts/eval_v2/claude_cli.py` by a pluggable client; then the
      slices below can be generated.

- [ ] **Human questions**: the user enters 30-50 on the web UI page "Eval questions"
      (stored in `.docs-and-benchmarks/eval/v2/human.jsonl`). Then re-run
      `scripts/eval_v2/score.py .docs-and-benchmarks/eval/v2` - they appear as stratum `human`.
- [~] **Identifier-lookup slice**: a synthetic one exists (`scripts/eval_v2/modes.py`: names
      defined in code, no LLM) and decided `rare` as default. Still open: real, judged
      identifier/error-string questions (needs the eval LLM above).
- [ ] **Terse queries**: only 5% of v2 is terse (asked 20%); generate a terse-only batch.
- [x] Scripts: `--project`, builds deleted mid-run are skipped (2026-10-06).
- [ ] Incremental judging of sections a new system retrieves that were never pooled
      (`rare` has judged@10 0.95) - needs the eval LLM above.
- [ ] Optional: put Wikipedia-only questions + judgments in the repo as a public benchmark
      (CC BY-SA; regenerate pools against the public corpus only).

## 2. Search quality

- [x] **"No good match" signal**: `confidence` high/low/none on `find` (2026-10-06).
      Open: more unanswerable questions (n=14) and real one/two-word queries to tighten the
      thresholds; thresholds for more models (`score.py --calibrate`).
- [x] **Rare-term keyword channel**: mode `rare`, now the default (2026-10-06).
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
- [x] CI: pytest + ruff + `npm run build` (`.github/workflows/ci.yml`; not yet run on GitHub).

## Project-mode follow-ups

- [x] Windows: `msvcrt.locking` branch in the indexer lock (written, untested on Windows).
- [x] Web UI in project mode: Rescan / Full re-index instead of the folder picker, project
      name in the sidebar, indexer/watcher state, polling when `serve` is a reader.
- [x] `--project` for `scripts/eval_v2/`.
- [ ] Skip nested git worktrees (a folder whose `.git` is a file, e.g. `.claude/worktrees/*`):
      they duplicate the project's code in the index. Decide how to treat submodules.
- [ ] Agent smoke test with a real Hermes install (not installed on the author's machine; the
      stdio server was verified with the MCP SDK client, incl. two concurrent sessions).
- [ ] Optional `semantic-map init` writing an `AGENTS.md` snippet into the project.

## Watcher follow-ups

- [ ] Rescans walk the whole root (cheap: ~1 s per 1-2k files, unchanged files skipped by
      size/mtime). For very large roots, ingest just the changed paths (with gitignore checks
      for single files) and rescan the root only for directory events.
- [x] Surface watcher state in the UI (Sources page).
- [ ] `.msg` dates come from transport headers; messages without them get no date (parse the
      binary property stream for PR_CLIENT_SUBMIT_TIME).

## Not yet verified

OpenAI-compatible embedding backend (no server tested), systemd unit install, phone-width
layout, cancelling a running job from the UI, activating builds while an ingest runs.
