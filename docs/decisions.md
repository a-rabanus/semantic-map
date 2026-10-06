# Decisions

Decisions made after `project-scope.md` was written. They take precedence over the brief
where the two differ. Newest first.

## 2026-10-06 - Non-English text: no stemmer (measured)

- Measured on German: FTS5 `unicode61` already folds diacritics by default ("Gebaude" finds
  "Gebäude"); `remove_diacritics 2` changed nothing, so the tokenizer stays. Porter misses
  German inflection (9 of 20 lookups such as "Rechnungen" -> "Rechnung", "Kunden" -> "Kunde"),
  but embeddinggemma ranks the right note first for 13 of 14 inflected/cross-lingual queries,
  and in the default `rare` mode an inflected word absent from the text is not "rare", so it
  falls back to semantic. Only `hybrid`/`keyword` modes are affected - no German stemmer
  (snowballstemmer) for now.
- Word features (topic labels, shared terms, keyword-query stopwords) use a Unicode word
  pattern and English + German stopwords merged (`lang.py`); no per-section language detection
  is needed for that.

## 2026-10-06 - Default search mode `rare`; "nothing relevant" signal

Measured with `scripts/eval_v2/modes.py` on the global test index (build
embeddinggemma-pathctx): eval v2 (646 judged questions) plus a synthetic identifier slice -
150 names defined in indexed code, queried as `name` and as "where is `name` implemented?",
the defining section counting as the answer (no LLM needed).

| succ@5 | eval v2 all | eval v2 hard | identifier terse | identifier sentence |
|---|---|---|---|---|
| semantic | 0.929 | 0.836 | 0.753 | 0.727 |
| hybrid | 0.850 | 0.393 | 0.960 | 0.947 |
| auto (old) | 0.896 | 0.643 | 0.960 | 0.933 |
| **rare** | **0.932** | **0.829** | **0.953** | **0.947** |

- **`rare` is the default** (user decision): semantic ranking fused (RRF) with a keyword
  ranking over only the query's rare terms - plain words in <= max(3, 0.04% of sections),
  identifier-shaped tokens (snake_case, camelCase, dotted, digits) in <= max(20, 0.2%).
  Looser limits for plain words (0.1-1% of sections) cost 2-15 points on paraphrases.
  `auto` is an alias for `rare`. Caveat: nDCG@10 0.757 vs semantic 0.787 on eval v2, partly
  because 5% of what `rare` retrieves was never judged (counted as 0); the identifier slice is
  synthetic.
- **Confidence label** on `find` (`high` / `low` / `none`) from the best raw cosine
  similarity, per model: embeddinggemma none < 0.38, high >= 0.48 (nomic 0.62 / 0.70). At
  0.38: 11 of 14 unanswerable and 2 of 646 answerable questions are flagged `none`.
  Answerable questions in the `low` band still had an answer in the top 5 ~85% of the time,
  so `low` means "check", not "absent". A rare-term exact match lifts the label one level
  (`none` -> `low` -> `high`): identifier questions score low on similarity ("debounce"
  0.35, "where is resolve_project implemented?" 0.48), but a single rare word can also match
  an unrelated list ("lasagne recipe" -> a file of object categories). `score.py --calibrate`
  stores per-build thresholds; unmeasured models and truncated vectors get no label.

## 2026-10-06 - One index per project (supersedes the single global index)

The user's intent: the tool serves an agent working in one project directory - it must not
look into other folders of the machine (the ~/Documents/~/Desktop index was only test data).
- **Index location**: `<project>/.semantic-map/` with its own `.gitignore` (`*`). Settings:
  defaults < user config (models) < `<project>/.semantic-map/config.toml` < env vars.
- **Agent access**: stdio MCP - the agent's config runs `semantic-map mcp --project PATH`; no
  ports to manage. `serve --project` gives humans the web UI and HTTP MCP.
- **Multiple processes per project**: `indexer.lock` (flock) - the holder runs jobs + watcher,
  others are readers and retry the lock every 10 s. Shared state crosses processes through
  SQLite (`meta.data_version`, queued jobs polled by the indexer) and LanceDB
  (`read_consistency_interval=1s`).
- **Containment**: `add` and the API refuse paths outside the project; home and `/` are
  rejected as projects.
- The global index stays available with `--global` for the benchmark/eval tooling.

## 2026-10-06 - Automatic re-indexing and email

- **Watch indexed folders** (watchdog/inotify), on by default (`watch = false` disables).
  Only directories the scanner indexes are watched, non-recursively - a recursive watch on
  ~/Documents would need ~37k inotify watches (limit 65,536) vs ~2.6k indexed directories.
  Linux uses a small ctypes inotify binding with ONE instance (watchdog opens one inotify
  instance per watch; the default limit is 128 per user); macOS/Windows use watchdog with a
  recursive watch per root.
  Changes mark the root dirty; after 3 s quiet (max 30 s) a normal rescan runs (hash/mtime
  skip makes it cheap, and gitignore/secret rules apply unchanged). Startup does a catch-up
  rescan per root; roots that can't be watched fall back to polling every 10 min.
  Rescans that change nothing don't invalidate caches.
- **Email**: `.eml` via the standard library; Outlook `.msg` via `olefile` (BSD) reading MAPI
  property streams - not `extract-msg` (GPL, unsuitable for an MIT project). Indexed text =
  header block + body; every section's heading carries subject | sender | date.

## 2026-10-06 - Eval v2 outcomes

646 answerable questions (Claude-generated from needs, blind phrasing, lexical hardening;
pooled; graded 0-2 by Claude, cross-checked with qwen3.5:9b: weighted kappa 0.65). Method:
`docs/plans/eval-v2.md`.

- **Default search mode: `semantic`** (was `auto`). succ@5 0.93 vs auto 0.90 vs hybrid 0.85
  (paired CI excludes 0); on the 140 hard (paraphrase) questions 0.84 vs 0.64 vs 0.37.
  `hybrid`/`keyword` stay available for exact names; the eval under-represents those
  (identifiers were masked), so an identifier-lookup slice is a next step.
- **embeddinggemma confirmed** over nomic (-19 points succ@5, -46 on hard).
- **Folder-path context in embeddings: no measurable effect** (+0.5 points, CI includes 0).
  Kept available as a build option; the user activated it.
- **"No good match" is detectable**: top-1 similarity 0.32 (unanswerable) vs 0.57
  (answerable), AUROC 0.99 on 14 verified-unanswerable questions - basis for a future
  "nothing relevant" signal to agents.

## 2026-10-05 - Embedding benchmark outcomes

Measured on this machine (RTX 4060) over 6.4k sections of Wikipedia + notes + code; 150
generated questions. Details: the benchmark scripts in `scripts/`.

- **Default embedding model: `embeddinggemma`** via Ollama (768 dims). Most accurate on
  paraphrased questions (80-93% vs nomic 53%), 18k tokens/s (~4 h per GB of text).
  `nomic-embed-text` stays the fast option (36-41k tokens/s, 2x), weaker on paraphrases.
  `qwen3-embedding:0.6b` is as accurate as embeddinggemma at overall recall but 3x slower
  through Ollama; `qwen3-embedding:4b` (2.4k tokens/s) is too slow for large corpora.
- **No torch/sentence-transformers dependency**: no speed gain for nomic; nomic's HF
  remote code breaks with transformers 5; batches pad to the longest input and run out of
  memory on 8 GB with long code sections. Ollama processes one sequence at a time.
- **Dimensions**: 512 loses nothing for embeddinggemma/nomic; int8 loses nothing. Use them
  when the corpus grows (not needed yet).
- **Search mode `auto` (default)**: keyword+semantic fusion helps exact-term queries but
  halves recall on paraphrases; no weighting/depth/re-rank variant fixed that. So: hybrid
  for identifier-like or 1-2 word queries, semantic for natural-language questions.
- **Relations use mean-centred vectors** and a link threshold at the p97 of random-pair
  similarities: raw cosine baselines range 0.19-0.58 across models; centred, all ~0.
- **Topics as hyperedges**: sections are clustered (k ≈ √sections); a topic whose tight
  members span ≥ 2 files is a hyperedge over those files, with a coherence score. Drives
  `overview`, shared-topic reasons in `related`, and the hull view of the map (XGI-style
  barycenter layout with phantom hyperedge nodes).
- CPU-only machines embed at ~400 tokens/s (nomic): document that GPU-less users should
  index selectively.

## 2026-10-05 - Web UI

- Web UI comes right after the embedding benchmark, built together with the service it
  needs (plan: `docs/plans/web-ui.md`, phases A→B→C, each verified in the browser).
- React + TypeScript + Vite; built assets ship inside the Python package (no Node for users).
- Similarity map with sigma.js + graphology (WebGL).
- Service binds to 127.0.0.1 only (the folder browser exposes the filesystem); port 7341.

## 2026-10-05 - Stack, scale and formats

- **Repo**: `~/Documents/semantic-map`, MIT licence, Python (3.11+, developed on 3.12).
  Written to be usable by anyone: config file + XDG paths, no hard-coded machine paths
  or model names, permissive dependencies only.
- **Scale target**: today a few notes, eventually tens of GB on disk (notes, research,
  PDFs, codebases) - estimated 1-10 GB of actual text, i.e. up to ~millions of sections.
  Consequences:
  - vectors live on disk with an approximate-nearest-neighbour index, not in RAM;
    reduced dimensions (Matryoshka truncation) and int8/PQ compression are expected;
  - ingest is a resumable, prioritised background queue with ignore rules;
  - LLM enrichment (file cards, function summaries) is optional, budgeted and lazy -
    the index must be fully usable without it.
- **Storage**: SQLite (WAL) is the source of truth - sources, sections, cards, links,
  jobs, and FTS5 keyword search. LanceDB (embedded) holds vectors, one table per build;
  it is derived data and can always be rebuilt from SQLite.
- **Search**: hybrid - FTS5 keyword + vector, fused by rank (reciprocal rank fusion).
- **Similarity hygiene**: mean-centre embeddings and use hub-aware scoring (e.g. CSLS)
  before tuning top-k / margin thresholds.
- **Related items** are computed at query time; only manual and structural (code) links
  are stored.
- **Model backends**: one interface, two implementations from the start - Ollama and any
  OpenAI-compatible endpoint. Embedding runtime chosen by benchmark (milestone 1, step 0).
- **PDFs**: text-layer PDFs via `pypdfium2` (permissive). Not PyMuPDF (AGPL). OCR deferred.
- **Agent chat sessions**: one internal message schema (OpenAI-style: session, turn id,
  parent id, role, content, tool calls, timestamp) with small adapters per source:
  OpenClaw session JSONL (tree via `id`/`parentId`), Hermes Agent (`~/.hermes/state.db`
  read-only, or its JSONL exports / ShareGPT trajectories), Claude Code JSONL, generic
  OpenAI/ShareGPT JSONL. Section = user turn + agent response; tool calls collapsed to
  one-line pointers; tool output not embedded.
- **Secrets**: never indexed by default (`.env`, keys, credentials, gitignored files).
- **First code language**: Python.
