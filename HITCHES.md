# Hitches

Environment and setup problems, how they were diagnosed, and their status - plus a short
entry per completed phase. Newest first.

## 2026-10-06 - Batch: confidence, `rare` mode, scope, German, project-mode UI

Plan `docs/plans/batch-2026-10-06.md`. Verified: eval scripts on the global test index
(`score.py`, new `modes.py`); stdio MCP via the SDK client on a copy of this repo + German
notes (confidence lines, `rare` lookups, scoped `overview`/`related`, cross-lingual find);
web UI in Chrome with `serve` as *reader* while an agent session held the indexer lock
(project name, Sources page project mode, polling picked up a new file without reload, map
folder filter); IndexerLock across two processes; CI steps in a fresh venv. Not verified:
the Windows `msvcrt` lock branch, the GitHub workflow on GitHub (not pushed), `npm ci` from
scratch.
- **Ruff 0.16 changed its default rule set** (28 findings on unchanged code). Rules are now
  pinned in `pyproject.toml` (line length 120).
- **Nested git worktree indexed twice**: `.claude/worktrees/next-steps/` (left by an earlier
  Claude Code session) was scanned as a full duplicate of the code. Not fixed yet - see
  NEXT_STEPS.
- **Single-word queries score low on similarity** ("debounce" 0.35): an exact rare-term match
  lifts the confidence label one level; jumping straight to `high` mislabelled
  "lasagne recipe" (one rare word in a category list).
- Eval v2 "terse" questions are 5-8 keywords; one/two-word queries were unmeasured - checked
  by hand instead.

## 2026-10-06 - Per-project indexes

Verified: `quickstart` on a sample project (code/docs/emails/design subfolders); stdio MCP via
the MCP SDK client - email/brand/token lookups, a file created mid-session found 7 s later,
`add /etc` refused, a second concurrent session ran as reader with fresh data; `serve
--project` (one root, outside paths refused, UI 200). Hermes itself not installed here.
- **watchdog per-directory watches exhausted inotify *instances*** (5 of 6 roots fell back to
  polling after 69 dirs): watchdog's Linux observer opens one inotify instance per schedule()
  call; the default limit is 128 per user and other programs already used 62. Replaced by a
  single-instance ctypes inotify binding.
- The inotify test failed with EMFILE while the old global service still held instances -
  the same root cause, confirmed.

## 2026-10-06 - File watcher and email ingest

Verified live (isolated instance): new file searchable ~5 s after saving, edits replace old
content, new subfolders get watched, deletions removed, writes inside node_modules trigger
nothing. `.msg` extraction checked on two real Outlook files (not committed - third-party
samples). Hitches:
- **inotify limits vs recursive watching**: ~/Documents has 37,411 directories; watching
  recursively would use most of the 65,536 watches. Watch only indexed directories instead.
- **Config booleans from env vars**: `bool("false")` is True - settings now parse
  true/false/1/0/yes/no.
- **An orphaned second `serve` process** (from an earlier restart) kept its job worker on the
  same database - found and stopped. Always stop the service by the PID owning the port.

## 2026-10-06 - Corpus expansion and eval v2

- **Browser profile on the Desktop** (`Old Firefox Data`: key4.db, logins.json, cookies,
  history) - would have been indexed as JSON/text. Scanner now skips any folder holding
  Firefox/Chromium profile markers.
- **CSV/JSON data files dominated topics** - now a `data` kind: one section with columns/
  structure and a few sample rows. Force rescan (`POST /api/roots/{id}/rescan?force=1`)
  reprocesses unchanged files after extractor changes.
- **12 of 31 PDFs have no text layer** (scans) - indexed as empty; OCR deferred.
- **`claude -p` limit message "You've hit your session limit · resets 1am"** wasn't matched by
  the retry logic (looked for "usage limit") - retries burned out. Pattern broadened; first
  wait goes to 01:15 local (user's instruction), later ones to the stated reset or +1 h.
- **Blind question phrasing didn't make questions hard**: 347/440 were still "easy" for
  BM25 - needs keep distinctive content words. Added lexical-avoidance hardening.
- **Scorer crashed: `lance error: Not found ... build_3.lance/data/...`** - a build was deleted
  from the UI while a separate long-running scoring process was reading it. LanceDB
  connections keep the table version they opened. Rerun against the current builds; eval
  scripts should snapshot the build list at start and skip builds that disappear.
- **Generated style mix off target**: only 5% terse queries (asked 20%); questions are long
  and compound. Reported per style; terse slice is small.

## 2026-10-05 - Phases A-C built (service core, relations/hypergraph, builds)

Service, MCP, CLI and web UI implemented (plan `docs/plans/web-ui.md`). Verification log
below and in `.docs-and-benchmarks/process/log.md`.

Hitches:
- **Queries stalled up to ~4 s during ingest** - Ollama has one embedding slot; ingest sent
  64-section batches. Default `embed_batch` lowered to 16 (≈0.4 s worst-case wait).
- **LanceDB index 4x its data size** - every append creates a table version; `optimize()`
  keeps them. Now `optimize(cleanup_older_than=30s)`; files replaced by the compaction
  itself are removed on the *next* maintenance run (build 2 still 53 MB until then).
- **Map was one blob of overlapping hulls** - generic topics spanning 46 files pulled
  everything together. Fixes: LinLog layout, coherence/√order pull, capped size bonus in
  topic ranking, hub-and-spoke for spread-out topics, full-width page.
- **Topic labels like "e-05" / "displaystyle"** (CSV numbers, LaTeX debris in Wikipedia
  extracts) - tokens with digits and LaTeX words filtered.
- **Agent misread computed "linked" as manual links** in a real Claude Code run - renamed
  to "strong"/"weak"; manual links get their own heading.
- **Browser kept the old bundle** after navigating to the same hash URL - reload needed
  (index.html is no-cache; SPA state isn't).
- **`pkill -f "semantic-map serve"` killed the calling shell** (pattern matched its own
  command line) - stop the service by the PID owning port 7341 instead.
- **SQLite `executescript` inside an explicit transaction** - `cannot commit - no
  transaction is active` at startup: executescript commits on its own. Fixed (run schema
  outside `tx()`).
- **mcp SDK 2.x API changes** - `FastMCP` is now `mcp.server.mcpserver.MCPServer`;
  client results use `structured_content` (snake case). Adapted.
- **MCP tool output as pretty JSON wasted agent tokens** - `find`/`read`/`related` now
  return compact text (one line per hit with section ids).
- **`semantic-map doctor` mis-parsed `ollama ps`** (size column contains a space) - split
  on 2+ spaces.
- **k-means++ seeding was O(k²)** - incremental nearest-centre distances.

## 2026-10-05 - Embedding benchmark

Results: `.docs-and-benchmarks/benchmarks/embedding/RESULTS.md` (private). Hitches:
- **nomic + transformers 5**: `NomicBertModel ... get_extended_attention_mask` - its HF
  remote code needs transformers 4.x; sentence-transformers 6 requires transformers 5.
  Pinned sentence-transformers<6 + transformers 4.57.6 in the benchmark venv only.
- **sentence-transformers CUDA OOM** on 8 GB: batches pad to their longest input
  (sections up to 1.8k tokens). Separate processes didn't help; capping max_seq_length to
  1024 did.
- **Ollama `keep_alive: 0` via /api/generate didn't always unload embedding models** -
  GPU-memory figures for later Ollama runs include the previous model. Open.
- **Wikipedia API 429s** - honour `Retry-After`; 5 seed titles didn't exist (renamed).
- **First Ollama qwen3 run looked 4x slower** - warm-up after load; re-measured.

## 2026-10-05 - Repository created

Fresh repo (MIT, Python 3.12, src layout). Design brief copied to `docs/project-scope.md`;
the earlier prototype (`~/Documents/hypergraph-second-brain`) is reference only, no code
carried over. No `uv` on PATH - using a project `.venv` for now.
