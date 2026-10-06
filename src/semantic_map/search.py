"""Queries: hybrid `find` (keyword + semantic) and `read`.

`find` runs SQLite FTS5 (BM25) and vector search, fuses the two rankings with reciprocal
rank fusion, and groups sections by file. Results are pointers + short snippets.
"""

from __future__ import annotations

import re
from pathlib import Path

from .engine import Engine

RRF_K = 60
CANDIDATES = 100
SNIPPET_CHARS = 240
STOP = {"the", "and", "for", "with", "that", "this", "what", "which", "how", "does", "are",
        "was", "were", "from", "into", "when", "where", "why", "who", "can", "its", "about"}


def fts_query(q: str) -> str | None:
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2 and w not in STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) or None


def scope_ids(engine: Engine, scope: str | None) -> list[int] | None:
    """Source ids under a folder (path prefix), or None for no restriction."""
    if not scope:
        return None
    prefix = str(Path(scope).expanduser()).rstrip("/") + "/"
    return [r["id"] for r in engine.db.all("SELECT id FROM sources WHERE path LIKE ? ESCAPE '\\'",
                                           (prefix.replace("%", "\\%").replace("_", "\\_") + "%",))]


def keyword_ranking(engine: Engine, q: str, k: int = CANDIDATES,
                    scope: list[int] | None = None) -> list[int]:
    match = fts_query(q)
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


IDENTIFIER = re.compile(r"[_./\\:#()\[\]\"'`]|[a-z][A-Z]|\d")


def resolve_mode(q: str, mode: str) -> str:
    """`auto`: keyword+semantic for identifier-like or very short queries (names, paths, code,
    error strings), semantic only for natural-language questions. Measured: keyword fusion
    helps exact-term queries but pushes paraphrased answers out of the top 5 (see
    docs/decisions.md, 2026-10-05 retrieval benchmark)."""
    if mode != "auto":
        return mode
    if IDENTIFIER.search(q) or len(re.findall(r"\w+", q)) <= 2:
        return "hybrid"
    return "semantic"


def find(engine: Engine, q: str, k: int = 10, mode: str = "semantic",
         sections_per_file: int = 3, build: dict | None = None, scope: str | None = None) -> dict:
    """Search; `build` defaults to the active build (evaluation passes others); `scope`
    restricts results to files under a folder."""
    requested = mode
    mode = resolve_mode(q, mode)
    ids = scope_ids(engine, scope)
    keyword = keyword_ranking(engine, q, scope=ids) if mode in ("hybrid", "keyword") else []
    semantic, sims = (semantic_ranking(engine, q, build=build, scope=ids)
                      if mode in ("hybrid", "semantic") else ([], {}))
    scores: dict[int, float] = {}
    channels: dict[int, list[str]] = {}
    for name, ranking in (("keyword", keyword), ("semantic", semantic)):
        for rank, sid in enumerate(ranking):
            scores[sid] = scores.get(sid, 0.0) + 1 / (RRF_K + rank + 1)
            channels.setdefault(sid, []).append(name)
    ranked = sorted(scores, key=scores.get, reverse=True)
    if not ranked:
        return {"query": q, "mode": mode, "requested_mode": requested, "results": []}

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
    return {"query": q, "mode": mode, "requested_mode": requested, "results": list(files.values())}


def format_find(out: dict) -> str:
    """Compact text for agents: one line per file, one per section (ids to `read`)."""
    if not out["results"]:
        return f"No matches for {out['query']!r}."
    lines = []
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
