# Eval v2 - a robust retrieval question set

Status: **in progress 2026-10-06** - pipeline built and running; scoring next; human
questions pending (entered by the user on the web UI's "Eval questions" page).

## Why

Eval v1 (150 single-passage questions written by a local LLM that saw the passage)
saturated: keyword search alone found 99% of the right files; only 15 questions were hard
paraphrases, so model and search-mode choices rested on noise.

## Method (`scripts/eval_v2/`)

1. **Stratified sampling** from the indexed corpus: one section per file - Wikipedia prose,
   the user's notes/docs/PDFs/notebooks, code - plus topic hyperedges (3-8 files) as seeds for
   multi-file questions, plus the list of topic labels as seed for unanswerable questions.
2. **Needs, not questions** (Claude, sees the passage): an abstract information need without
   names, titles, numbers or rare terms; code needs describe behaviour, never identifiers.
3. **Blind phrasing** (Claude, sees only the needs): realistic queries in mixed styles -
   natural questions, requests, terse keyword-style queries.
4. **Lexical tiers**: easy / medium / hard by the BM25 rank of the source (top 3 / 4-20 / not in
   top 20).
5. **Hardening**: steps 2-3 still left most questions easy (needs keep distinctive content
   words). Easy questions get a lexical-avoidance rewrite: the question words shared with
   the source passage, rarest first, are forbidden. Stored as variants (`variant_of`), which
   also gives a paired "same need, with/without the passage's vocabulary" comparison.
6. **Pooling**: top-10 sections from every system (each build x semantic/hybrid/auto, plus
   keyword) and the source section.
7. **Graded judging** (Claude): every pooled section 0/1/2. Relevance is no longer "the one
   source passage" - equally good sections count.
8. **Scoring** (`score.py`): nDCG@10, success@5 (a grade-2 section in top 5), recall@10 of
   grade-2 sections, file@5, and v1-style gold@5; by tier, stratum and style; bootstrap 95%
   CIs and paired differences against the default system; AUROC of top-1 similarity for
   verified-unanswerable questions. Rankings are cached; unjudged retrieved sections count
   as 0 and judged@10 coverage is reported (new systems need incremental judging).
9. **Human questions**: the UI page pools semantic + keyword candidates, the user marks
   sections answers/partly/not; stored with stable anchors and scored as their own stratum.

Anchors (path + line range + text hash) let judgments survive re-ingest when section ids change.

Development-only tooling: Claude is called through headless `claude -p` (no tools, minimal
system prompt, JSON schema); usage-limit errors wait and resume. The service itself stays
local-only.
