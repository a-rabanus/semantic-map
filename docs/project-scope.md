# Project scope: a local semantic map of your files, for LLM agents

This document is the starting brief for a **clean-slate rebuild**. It captures what we want
to build, what was decided and why, the evidence behind those decisions, and the lessons
from a first prototype - so a new session can start fresh without inheriting that
prototype's code or complexity. Written 2026-10-05.

---

## 1. The goal

Build a **local service that links files to each other by meaning**, so an LLM agent
(Claude Code, Hermes agents, any MCP client) can find the few relevant files or sections
for a task **without reading everything** - fewer tokens, faster, better-targeted work.

Concretely, you dump in heterogeneous material - chat logs, video transcripts, blog posts,
notes, documents, and **codebases** - and the system:

1. splits each file into meaningful sections,
2. finds **semantic similarities** between files and sections - not exact keyword or
   name matches,
3. stores those as **links with a score and a reason** ("both cover retry logic; closest
   sections `client.py:40-72` and `chat-2026-09.md` turn 12"),
4. exposes this through tools that return **pointers and short snippets, not essays**, so
   an agent can decide what to open before spending tokens on it.

For codebases specifically: help a model **know where to look** - which file handles X,
which functions have **similar functionality** (even when written differently), what calls
or imports what.

**Explicitly not the goal:** a question-answering engine that generates answers from a
knowledge graph. The agent using the tools is the reasoner; this system is its map and
index.

## 2. Constraints (decided)

- **Local only.** Models run on the user's own machine through Ollama. API providers
  (OpenAI, Anthropic, ...) are **deferred** - don't design them in yet, but don't make them
  impossible either: keep model calls behind one small interface.
- **Text only, for now.** Inputs are text, or things that are already text: chat exports,
  transcripts (as text), markdown, code, plain-text documents. Images, audio/video
  processing and scanned PDFs are **deferred**.
- **Single user, single machine.** One background service that owns all storage; every
  client (agents, CLI, web UI) talks to it.
- **Hardware:** NVIDIA RTX 4060 (8 GB VRAM), 15 GB RAM, 12 CPU threads, Linux (Ubuntu).
  Ollama 0.32 runs as a system service at `http://127.0.0.1:11434`.
- **Models currently pulled:** `qwen3.5:9b` (chat, vision, thinking-capable, 262k max
  context), `gemma4:e2b` (chat, vision, audio, 128k), `qwen2.5-coder:7b`,
  `nomic-embed-text` (embeddings, 768 dimensions, 2048-token context).

## 3. How we plan to build it

### 3.1 Embeddings first; LLMs as optional enrichment

**Semantic linking is done with embeddings**, not with LLM fact extraction. Embeddings are
fast, cheap, deterministic, incremental (a new file is compared against what exists, with
no rebuild), and **cannot invent content**. LLM calls are used sparingly, where they clearly
add value:

- **one call per file** to write a short "file card" (see 3.3),
- **one short call per code function** to summarize what it does (see 3.4),
- optionally, labelling *why* two items are linked.

LLM-extracted knowledge graphs or hypergraphs (entities plus n-ary facts) are **not** in the
core pipeline - see section 5 for why. They can return later as an optional layer if
measurement shows they help.

### 3.2 Sections, not fixed-size chunks

Split each file along its natural structure, and keep a precise location for every section
so an agent can open exactly that range:

| Input | Section unit | Location kept |
|---|---|---|
| Code | function / class / method (syntax-tree parse, e.g. tree-sitter) | `file:start-end` lines, symbol name |
| Chat logs | conversation thread, or groups of consecutive turns | thread / turn range, timestamps |
| Transcripts | time segments (or speaker turns) | timestamps |
| Markdown, blog posts, docs | heading sections | heading path, line range |
| Plain text | paragraphs grouped to a target size | line range |

### 3.3 What gets stored

- **Sources**: every ingested file, with a content-addressed copy of the original (never
  modified or deleted by the system), a content hash (so unchanged files are skipped
  cheaply on re-ingest), type, and original path.
- **Sections**: text, location, and an embedding.
- **File cards**: two or three lines saying what the file is, plus key topics - generated
  once per file, and embedded too. **Cards are what an agent reads first.**
- **Links**: section-to-section and file-to-file, each with a similarity score, a type
  (`semantic`, and for code `imports` / `calls` / `defines`), and evidence (which sections
  matched).
- **Manual links** made by the user, with a note - kept separate from computed links.

### 3.4 Codebase specifics

- **Structural links come exactly and for free from the syntax tree**: imports, calls,
  definitions. No model needed.
- **"Similar functionality"**: embed a **one-line LLM summary of each function** rather
  than (or alongside) its raw code. Two functions doing the same thing in different styles
  get similar summaries but dissimilar code. Whether a code-specific embedding model beats
  `nomic-embed-text` is an open question to test (section 7).

### 3.5 Linking rules

- **Relative, not absolute, similarity.** With `nomic-embed-text`, even unrelated texts
  score around 0.55 cosine similarity (see 4.3), so a fixed cutoff like 0.5 links
  everything. Link each item to its **top-k nearest neighbours above a margin over the
  baseline**, and tune k and the margin by measurement.
- Roll section links up to file links (e.g. best matching section pair, or how many strong
  section pairs).
- Watch for "hub" items that are close to everything (boilerplate, licences, generic
  intros) and down-weight them.

### 3.6 Agent tools (MCP)

Return **pointers + short snippets**, never long generated text:

- `find(query)` - ranked sections and files: card, location, short snippet, score.
- `related(file | section | symbol)` - linked items, each with the reason it's linked.
- `read(section)` - just that section's text (or a line range), not the whole file.
- `overview()` - a compact map: clusters or topics, and which files belong to each.
- Plus management: `add(path)`, `remove(source)`, `link(a, b, note)`, `unlink(a, b)`.

Serve MCP over **streamable HTTP** from the one background service (one URL every client
points at), not as a stdio subprocess per client.

### 3.7 Pipeline configurations ("builds") and comparison

A **build** is one pipeline configuration - embedding model, splitting strategy, card
model, link parameters - with its own index over the **shared** sources. Builds let you
compare configurations on identical input. One build is **active**: the one agent tools use
by default.

Compare builds on what actually matters:

- **Retrieval quality**: a small set of questions over your own files, each with the files
  or sections that *should* be found; measure whether they appear in the top 5 (recall@5).
- **Token cost**: tokens an agent spends to reach the right file, with versus without the
  tools.
- **Ingest cost**: time per file, and model calls per file.

### 3.8 Web UI

For a human to manage and inspect the map:

- add files or folders (with a folder browser on the service's machine), with background
  job progress,
- list sources; delete; manual link and unlink,
- a **similarity map** (a graph of files linked by meaning) and per-file "related" lists
  with reasons,
- builds: create, compare (table), make active.

## 4. Evidence behind these decisions

### 4.1 LLM extraction is slow and can invent facts

With HyperGraphRAG (section 6) on five one-sentence test notes:

| Pipeline | Facts extracted | Grounded* | LLM time |
|---|---|---|---|
| qwen3.5:9b, 4k context (Ollama default) | 37 | 19% | (not measured) |
| qwen3.5:9b, 16k context | 19 | 73% | ~213 s |
| gemma4:e2b, 16k context | 6 | 100% | ~82 s (incl. retries) |

\* share of a fact's entities whose names actually appear in the source text.

- At the 4k default, the model produced **32 "facts" from one sentence about Mount
  Everest** - all world knowledge ("an area of approximately 369 square kilometers"), none
  in the text.
- Even fixed, a 9B model spends **~40 s per tiny note**. A codebase of thousands of
  sections would take hours to days.
- Small models are also **nondeterministic**: gemma4:e2b extracted nothing from one note,
  then succeeded on a retry.

### 4.2 Exact-name linking misses obvious relations

The prototype linked two files only when the LLM extracted an entity with **exactly the
same name** from both. A note about the Great Barrier Reef and one about the Pacific Ocean
got no link, because they share no entity names. "Franklin" and "Rosalind Franklin" were
different entities.

### 4.3 Embeddings capture the right structure, cheaply

`nomic-embed-text` (with its `search_document:` prefix) on the same five notes, cosine
similarity:

| | DNA (Franklin) | DNA (Watson/Crick) | Reef | Pacific | Everest |
|---|---|---|---|---|---|
| **DNA (Franklin)** | – | **0.85** | 0.56 | 0.61 | 0.55 |
| **Reef** | 0.56 | 0.56 | – | **0.73** | 0.66 |
| **Pacific** | 0.61 | 0.58 | **0.73** | – | **0.74** |

The related pairs stand out clearly, but the baseline for unrelated text is about 0.55 -
hence relative linking (3.5). All five embeddings took under a second.

### 4.4 Hardware fit (measured with `ollama ps`)

- qwen3.5:9b: 100% GPU at a 4k context; about 85% GPU / 15% CPU at 8k-16k (slower).
- gemma4:e2b: 100% GPU even at 16k.
- Only one chat model fits in VRAM at a time. Ollama swaps between models, so batch work
  by stage (e.g. all embeddings, then all cards) rather than alternating models per file.

## 5. What we tried, and why we're restarting

The first prototype lives at `~/Documents/hypergraph-second-brain` (git history: 3 commits
on `master`, latest `c91fdf9`). It was built around **HyperGraphRAG** - an LLM extracts entities and n-ary
"hyperedges" (facts) from 1200-token chunks, and documents link through shared entities.
It grew: a background service, MCP tools, delete and manual links, a React web UI with a
hypergraph view, and per-model "builds".

We're restarting because:

- **The core mechanism doesn't match the goal.** Linking depended on slow, error-prone LLM
  extraction plus exact name matches, when the goal is semantic linking for navigation.
- **Complexity piled up around the wrong core**: workarounds inside a vendored research
  library, LLM-generated answers nobody needs (the agent is the reasoner), and a
  fact-level hypergraph view that is interesting but doesn't serve "which files should I
  read".

**Reuse ideas, not code.** The old repo is reference material only. Worth looking at:

- service shape: one Starlette process serving MCP (streamable HTTP at `/mcp`), a small
  HTTP API and the built web UI; a systemd **user** unit; a background job queue for
  ingestion; the CLI as an HTTP client of the service,
- the content-addressed blob store and content-hash skip-on-reingest,
- the per-configuration "builds" idea and a comparison table,
- the web UI's folder browser and job progress pattern.

## 6. Reference material

All in `~/Documents/hypergraph-second-brain/hypergraph-context-publications/`
(git-ignored there, has its own nested `.git`):

- **HyperGraphRAG** - paper (arXiv 2503.21322) and its full repo clone. LLM-built hypergraph
  of n-ary facts for retrieval-augmented generation. Useful background on n-ary relations;
  **not** the planned core (see 4.1).
- **Patents** (scanned PDFs - no text layer, read them as images):
  - US12222987B1 (IBM) - *Performing a search using a hypergraph*: hyperedges carry a
    **coherence score**; search returns sets of coherently related entities. Relevant
    idea: scored links.
  - US10915577B2 (Adobe) - *Constructing enterprise-specific knowledge graphs*: map
    extracted relations to a known vocabulary, **cluster the unmatched ones**. Relevant
    idea: clustering, typed links.
  - US12387112B2 / US20210103827A1 (IBM, one family) - *Ontology-based data storage for
    distributed knowledge bases*. Relevant idea: a schema or ontology for link types.
  - US11294958B2 (Kyndryl) - *Managing a distributed knowledge graph*: check out a local
    subgraph, edit it, reintegrate. Relevant idea: agents writing back safely.
  - US11226945B2 (Georgetown) - *Distributed hypergraph* knowledge overlay with attributes
    as state vectors.
  - US20250259041A1 (QOMPLX) - *AI agent decision platform with deontic reasoning*;
    spatio-temporal knowledge graphs. Relevant idea: time-aware links.

## 7. Open questions (decide early - they shape the design)

1. **Scale**: how many files, and how large? This decides whether a flat-file vector index
   is enough or an embedded vector database is needed.
2. **First code languages** to parse (decides which syntax-tree grammars to add).
3. **Embedding model(s)**: `nomic-embed-text` for prose; is a code-specific embedding
   model worth it for code? Decide by measurement (recall@5), using builds.
4. **Chat and transcript formats** to support first (exports from which tools?).
5. **Keep any LLM fact extraction?** Current recommendation: no, not in the core - revisit
   once retrieval is measured.
6. **New repository location and name** - recommended: a fresh folder and repo, with the
   old repo kept as read-only reference.

## 8. Suggested first milestones

1. **Skeleton**: background service (HTTP API + MCP over streamable HTTP) and the CLI;
   sources with a blob store and content-hash skipping; plain text and markdown with
   heading-based sections; `nomic-embed-text` embeddings; `find` and `read` tools.
2. **Linking**: section and file links using top-k plus a margin over baseline; the
   `related` tool with reasons; file cards (one LLM call per file); `overview`.
3. **Evaluation**: a question set over real files with expected answers; recall@5 and
   token-cost measurement; builds to compare configurations.
4. **Code**: tree-sitter sections for the first language; import, call and define links;
   function summaries for similar-functionality links.
5. **Web UI**: sources, add with folder browser and job progress, similarity map,
   related lists, builds comparison.
6. **More inputs**: chat logs and transcripts.

Verify each milestone live (real service, real files, a real MCP client session) before
moving on.

## 9. Environment lessons (from the first prototype)

- **Always set `num_ctx` on Ollama calls.** Ollama's default context is 4096 tokens, and it
  **silently truncates** longer prompts - no error, just cut-off output. Check
  `journalctl -u ollama` for `truncated = 1`.
- **Thinking-capable models** (qwen3.5): pass `think=False` when you need plain output,
  otherwise the whole token budget can go to hidden reasoning and `content` comes back
  empty.
- **Probe the embedding dimension** from the model (embed one string and measure it)
  rather than configuring it by hand; a wrong dimension silently breaks a vector index.
- **GPU fallback is silent.** After an NVIDIA driver upgrade without a reboot, Ollama fell
  back to 100% CPU with no error. Check `ollama ps` (PROCESSOR column) and `nvidia-smi`.
- **No system `pip` or `uv`** on PATH - use a project `.venv` (`python3 -m venv`).
- **Docling** (PDF/DOCX/PPTX) is slow (~10 minutes per patent PDF without GPU) and pulls in
  torch - irrelevant while inputs are text-only, but keep it in mind before adding it back.
- **Long ingest jobs must not block reads.** One global lock held for a whole ingest froze
  the UI and agent searches; use finer-grained locking, or a store that handles concurrent
  readers.
- **Static web UI caching**: serve `index.html` with `Cache-Control: no-cache` and hashed
  assets as immutable, or browsers keep showing a stale build.
- **Cytoscape.js** (if used for graph views) needs its container element to exist when it
  initialises - render the container unconditionally and hide it while loading.

## 10. Working agreements with the user

- **Log hitches in a `HITCHES.md`** at the project root (newest first): environment and
  setup problems, how they were diagnosed, and their status - plus a short entry for each
  completed phase. This is a standing instruction.
- **Plan each larger phase before building it**, and check open decisions with the user.
- **Verify in the real app.** For the web UI use the `claude-in-chrome` browser tools; the
  user's browser is snap Chromium, and it **must be open** for the extension to connect.
  Report what was and wasn't verified.
- **Commits**: only when asked; end messages with the co-author line the session provides.
- Prefer **measured** comparisons over assumptions when choosing models or parameters.
