"""Queries: `find` (semantic + keyword) and `read`.

`find` runs vector search and SQLite FTS5 (BM25) - by default only for the query's rare words
and identifiers - fuses the rankings with reciprocal rank fusion, and groups sections by
file. Results are pointers + short snippets, with a confidence label from the best similarity.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .engine import Engine
from .lang import GERMAN

RRF_K = 60
CANDIDATES = 100
SNIPPET_CHARS = 240
STOP = {"the", "and", "for", "with", "that", "this", "what", "which", "how", "does", "are",
        "was", "were", "from", "into", "when", "where", "why", "who", "can", "its", "about"} | GERMAN


def fts_query(q: str) -> str | None:
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2 and w not in STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) or None


def scope_path(engine: Engine, scope: str) -> Path:
    """A scope folder: absolute, or relative to the project (e.g. "emails/")."""
    p = Path(scope).expanduser()
    if not p.is_absolute() and engine.settings.project is not None:
        p = engine.settings.project / p
    return p


def scope_ids(engine: Engine, scope: str | None) -> list[int] | None:
    """Source ids under a folder (path prefix), or None for no restriction."""
    if not scope:
        return None
    prefix = str(scope_path(engine, scope)).rstrip("/") + "/"
    return [r["id"] for r in engine.db.all("SELECT id FROM sources WHERE path LIKE ? ESCAPE '\\'",
                                           (prefix.replace("%", "\\%").replace("_", "\\_") + "%",))]


def term_df(engine: Engine, term: str) -> int:
    """Number of sections containing a term (FTS document frequency)."""
    try:
        return engine.db.scalar("SELECT COUNT(*) FROM sections_fts WHERE sections_fts MATCH ?",
                                (f'"{term}"',)) or 0
    except Exception:  # noqa: BLE001 - a term FTS can't parse is simply not rare
        return 0


# Rare-term channel limits (measured on eval v2 + an identifier slice, 12.8k sections):
# plain words count as rare only when nearly unique (a section limit of 5 there) - looser
# limits pulled in paraphrase distractors; identifier-shaped tokens (snake_case, camelCase,
# dotted, with digits) may be more common, since a name is used where it's called too.
RARE_WORD = (3, 0.0004)     # (minimum, share of sections)
RARE_IDENT = (20, 0.002)
IDENT_SHAPE = re.compile(r"_|\.|\d|[a-z][A-Z]")


def rare_query(engine: Engine, q: str, word: tuple[int, float] = RARE_WORD,
               ident: tuple[int, float] = RARE_IDENT) -> str | None:
    """FTS query over only the query's rare terms (names, identifiers, error strings, unusual
    words): common words would let keyword search pull in paraphrase distractors."""
    total = engine.db.scalar("SELECT COUNT(*) FROM sections") or 1
    rare = []
    for token in dict.fromkeys(re.findall(r"\w+(?:\.\w+)*", q)):
        term = token.lower()
        if len(term) <= 2 or term in STOP:
            continue
        lo, share = ident if IDENT_SHAPE.search(token) else word
        if 0 < term_df(engine, term) <= max(lo, share * total):
            rare.append(term)
    return " OR ".join(f'"{w}"' for w in rare) or None


def keyword_ranking(engine: Engine, q: str, k: int = CANDIDATES,
                    scope: list[int] | None = None, match: str | None = None) -> list[int]:
    """BM25 ranking for the query's words (or for a prepared FTS `match` expression)."""
    match = match or fts_query(q)
    if not match or scope == []:
        return []
    if scope is None:
        rows = engine.db.all("SELECT rowid FROM sections_fts WHERE sections_fts MATCH ? "
                             "ORDER BY bm25(sections_fts, 1.0, 2.0) LIMIT ?", (match, k))
    else:
        marks = ",".join("?" * len(scope))
        rows = engine.db.all(
            f"SELECT f.rowid FROM sections_fts f JOIN sections s ON s.id = f.rowid "
            f"WHERE sections_fts MATCH ? AND s.source_id IN ({marks}) "
            f"ORDER BY bm25(sections_fts, 1.0, 2.0) LIMIT ?", (match, *scope, k))
    return [r["rowid"] for r in rows]


def semantic_ranking(engine: Engine, q: str, k: int = CANDIDATES, build: dict | None = None,
                     scope: list[int] | None = None) -> tuple[list[int], dict[int, float]]:
    build = build or engine.active_build()
    if scope == []:
        return [], {}
    engine.query_started()
    try:
        vec = engine.embedder(build).embed_query(q)
    finally:
        engine.query_finished()
    where = f"source_id IN ({','.join(str(i) for i in scope)})" if scope else None
    hits = engine.vectors.search(build["id"], vec, k, where=where)
    return [h[0] for h in hits], {h[0]: h[2] for h in hits}


def snippet(text: str, q: str) -> str:
    """A short excerpt around the first query word found, else the start."""
    flat = " ".join(text.split())
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 3 and w not in STOP]
    pos = min((p for w in words if (p := flat.lower().find(w)) >= 0), default=0)
    start = max(0, pos - SNIPPET_CHARS // 3)
    out = flat[start:start + SNIPPET_CHARS]
    return ("…" if start else "") + out + ("…" if start + SNIPPET_CHARS < len(flat) else "")


def resolve_mode(q: str, mode: str) -> str:
    """`auto` is kept as an alias of `rare`, which replaced its identifier heuristic: rare
    matched semantic on paraphrased questions and hybrid on identifier lookups (see
    docs/decisions.md, 2026-10-06 search modes)."""
    return "rare" if mode == "auto" else mode


# "Is anything here relevant?" from the best raw cosine similarity between the query and a
# section. Scales differ per model, so thresholds are per model: (below = none, from = high).
# Measured on eval v2 (docs/decisions.md, 2026-10-06): for embeddinggemma, 0.38 flags 11 of
# 14 unanswerable questions and 2 of 646 answerable ones; no unanswerable question reached 0.48.
# Answerable questions in between still had an answer in the top 5 ~85% of the time, so
# `low` means "check before relying", not "nothing here". A build's calibrated
# metrics["confidence"] (written by scripts/eval_v2/score.py) takes precedence.
CONFIDENCE_DEFAULTS = {"embeddinggemma": (0.38, 0.48), "nomic-embed-text": (0.62, 0.70)}


def confidence_thresholds(build: dict) -> tuple[float, float] | None:
    metrics = build.get("metrics")
    metrics = json.loads(metrics) if isinstance(metrics, str) else metrics or {}
    if c := metrics.get("confidence"):
        return c["none"], c["high"]
    if build.get("embed_backend") == "ollama" and build.get("dims") == build.get("model_dims"):
        return CONFIDENCE_DEFAULTS.get(build["embed_model"].split(":")[0])
    return None  # unmeasured model or truncated vectors: similarity only, no label


def confidence(build: dict, top: float | None) -> str | None:
    """"high" | "low" | "none", or None when the build's model has no measured thresholds."""
    t = confidence_thresholds(build)
    if t is None or top is None:
        return None
    return "none" if top < t[0] else "high" if top >= t[1] else "low"


def find(engine: Engine, q: str, k: int = 10, mode: str = "rare",
         sections_per_file: int = 3, build: dict | None = None, scope: str | None = None) -> dict:
    """Search; `build` defaults to the active build (evaluation passes others); `scope`
    restricts results to files under a folder."""
    requested = mode
    mode = resolve_mode(q, mode)
    build = build or engine.active_build()
    ids = scope_ids(engine, scope)
    rare = rare_query(engine, q) if mode == "rare" else None
    if mode in ("hybrid", "keyword"):
        keyword = keyword_ranking(engine, q, scope=ids)
    elif rare:
        keyword = keyword_ranking(engine, q, scope=ids, match=rare)
    else:
        keyword = []
    semantic, sims = (semantic_ranking(engine, q, build=build, scope=ids)
                      if mode in ("hybrid", "semantic", "rare") else ([], {}))
    top = round(max(sims.values()), 3) if sims else None
    label = confidence(build, top) if mode != "keyword" else None
    if rare and keyword and label is not None:
        # An exact match for a rare word or name lifts the label one level: identifier
        # questions score low on similarity although the project covers them - but one rare
        # word can also sit in an unrelated list ("lasagne recipe" -> a file of categories).
        label = {"none": "low", "low": "high"}.get(label, label)
    head = {"query": q, "mode": mode, "requested_mode": requested, "top_similarity": top,
            "confidence": label, "rare_terms": re.findall(r'"([^"]+)"', rare) if rare else []}
    scores: dict[int, float] = {}
    channels: dict[int, list[str]] = {}
    for name, ranking in (("keyword", keyword), ("semantic", semantic)):
        for rank, sid in enumerate(ranking):
            scores[sid] = scores.get(sid, 0.0) + 1 / (RRF_K + rank + 1)
            channels.setdefault(sid, []).append(name)
    ranked = sorted(scores, key=scores.get, reverse=True)
    if not ranked:
        return {**head, "results": []}

    marks = ",".join("?" * len(ranked))
    rows = {r["id"]: r for r in engine.db.all(
        f"SELECT s.id, s.source_id, s.heading, s.start_line, s.end_line, s.text, "
        f"src.path, src.kind FROM sections s JOIN sources src ON src.id = s.source_id "
        f"WHERE s.id IN ({marks})", ranked)}
    files: dict[int, dict] = {}
    for sid in ranked:
        r = rows.get(sid)
        if r is None:  # vector row for a section deleted moments ago
            continue
        f = files.get(r["source_id"])
        if f is None:
            if len(files) >= k:
                continue
            f = files[r["source_id"]] = {
                "source_id": r["source_id"], "path": r["path"], "name": Path(r["path"]).name,
                "kind": r["kind"], "score": round(scores[sid], 5), "sections": []}
        if len(f["sections"]) < sections_per_file:
            f["sections"].append({
                "section_id": sid, "heading": r["heading"],
                "lines": f"{r['start_line']}-{r['end_line']}",
                "snippet": snippet(r["text"], q), "score": round(scores[sid], 5),
                "similarity": round(sims[sid], 3) if sid in sims else None,
                "channels": channels[sid]})
    return {**head, "results": list(files.values())}


def format_find(out: dict) -> str:
    """Compact text for agents: one line per file, one per section (ids to `read`), after a
    warning line when the best match is weak or nothing looks relevant."""
    if not out["results"]:
        return f"No matches for {out['query']!r}."
    lines = []
    sim = out.get("top_similarity")
    if out.get("confidence") == "none":
        lines.append(f"Nothing clearly relevant (best similarity {sim:.2f}) - this project "
                     f"probably doesn't cover it. Closest matches:")
    elif out.get("confidence") == "low":
        lines.append(f"Only weak matches (best similarity {sim:.2f}) - check before relying on them:")
    for i, f in enumerate(out["results"], 1):
        lines.append(f"{i}. {f['path']} [{f['kind']}]")
        for sec in f["sections"]:
            head = f" {sec['heading']}" if sec["heading"] else ""
            lines.append(f"   #{sec['section_id']} L{sec['lines']}{head} "
                         f"({'+'.join(sec['channels'])}): {sec['snippet']}")
    return "\n".join(lines)


def read_section(engine: Engine, section_id: int) -> dict | None:
    return engine.db.one(
        "SELECT s.id AS section_id, s.source_id, s.heading, s.start_line, s.end_line, s.text, "
        "src.path FROM sections s JOIN sources src ON src.id = s.source_id WHERE s.id=?",
        (section_id,))


def read_lines(engine: Engine, path: str, start: int, end: int) -> dict | None:
    """Read a line range of an indexed file from its stored copy (what was indexed)."""
    src = engine.db.one("SELECT id, path, sha256, text_sha FROM sources WHERE path=?",
                        (str(Path(path).expanduser()),))
    if src is None:
        return None
    sha = src["text_sha"] or src["sha256"]  # extracted text for PDFs/notebooks/data files
    blob = engine.settings.blob_dir / sha[:2] / sha
    lines = blob.read_text(errors="replace").splitlines()
    start = max(1, start)
    end = min(len(lines), end)
    return {"source_id": src["id"], "path": src["path"], "start_line": start, "end_line": end,
            "text": "\n".join(lines[start - 1:end])}
