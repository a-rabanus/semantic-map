"""Measure retrieval quality: keyword (FTS5/BM25), vector, and hybrid search.

Usage:
    python scripts/eval_retrieval.py CORPUS.jsonl QUESTIONS.jsonl BENCH_RUN_DIR OUT_DIR

Uses the section vectors saved by bench_embed.py (one full-corpus configuration per model)
and embeds the questions through Ollama with each model's query prefix. Variants per model:
raw cosine, mean-centred, Matryoshka truncation (512/256 dims), int8-quantised vectors, and
hybrid (reciprocal rank fusion with FTS5). Metrics: section hit@1/5/10, MRR@10 and
file hit@5 (sections grouped by file, best score per file).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from pathlib import Path

import httpx
import numpy as np

OLLAMA = "http://127.0.0.1:11434"
QWEN_INSTRUCT = ("Instruct: Given a web search query, retrieve relevant passages that answer "
                 "the query\nQuery: ")
MODELS = {
    # model key (as in bench_embed results): (ollama tag, query prefix)
    "nomic": ("nomic-embed-text", "search_query: "),
    "qwen3-0.6b": ("qwen3-embedding:0.6b", QWEN_INSTRUCT),
    "qwen3-4b": ("qwen3-embedding:4b", QWEN_INSTRUCT),
    "embeddinggemma": ("embeddinggemma", "task: search result | query: "),
}
RRF_K = 60
TOP = 100


def load_corpus(path: Path, order_file: Path | None) -> list[dict]:
    recs = [json.loads(line) for line in path.open()]
    if order_file and order_file.exists():
        by_id = {r["id"]: r for r in recs}
        return [by_id[i] for i in json.loads(order_file.read_text())]
    np.random.default_rng(0).shuffle(recs)  # same order bench_embed.py used
    return recs


def normalise(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def embed_queries(tag: str, prefix: str, questions: list[str]) -> tuple[np.ndarray, float]:
    t0 = time.perf_counter()
    r = httpx.post(f"{OLLAMA}/api/embed", timeout=600, json={
        "model": tag, "input": [prefix + q for q in questions], "options": {"num_ctx": 2048}})
    r.raise_for_status()
    return np.array(r.json()["embeddings"], dtype=np.float32), time.perf_counter() - t0


def fts_index(recs: list[dict]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE s USING fts5(text, tokenize='porter unicode61')")
    db.executemany("INSERT INTO s(rowid, text) VALUES (?, ?)",
                   ((i, r["text"]) for i, r in enumerate(recs)))
    return db


def fts_search(db: sqlite3.Connection, q: str) -> list[int]:
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
    if not words:
        return []
    match = " OR ".join(f'"{w}"' for w in words)
    rows = db.execute("SELECT rowid FROM s WHERE s MATCH ? ORDER BY bm25(s) LIMIT ?",
                      (match, TOP)).fetchall()
    return [r[0] for r in rows]


def rrf(*rankings: list[int], weights: tuple[float, ...] | None = None) -> list[int]:
    scores: dict[int, float] = {}
    for w, ranking in zip(weights or [1.0] * len(rankings), rankings):
        for rank, idx in enumerate(ranking):
            scores[idx] = scores.get(idx, 0) + w / (RRF_K + rank + 1)
    return sorted(scores, key=scores.get, reverse=True)


def rerank(semantic: list[int], keyword: list[int], w: float) -> list[int]:
    """Semantic candidates only; a keyword match adds a bonus that re-orders them."""
    kw_rank = {idx: r for r, idx in enumerate(keyword)}
    def score(item):
        r, idx = item
        s = 1 / (RRF_K + r + 1)
        if idx in kw_rank:
            s += w / (RRF_K + kw_rank[idx] + 1)
        return s
    return [idx for _, idx in sorted(enumerate(semantic), key=score, reverse=True)]


def metrics(rankings: list[list[int]], targets: list[int], paths: list[str],
            target_paths: list[str]) -> dict:
    hit1 = hit5 = hit10 = mrr = fhit5 = 0.0
    for ranking, t, tp in zip(rankings, targets, target_paths):
        top10 = ranking[:10]
        if top10[:1] == [t]:
            hit1 += 1
        hit5 += t in ranking[:5]
        hit10 += t in top10
        if t in top10:
            mrr += 1 / (top10.index(t) + 1)
        files: list[str] = []
        for idx in ranking:
            if paths[idx] not in files:
                files.append(paths[idx])
            if len(files) == 5:
                break
        fhit5 += tp in files
    n = max(1, len(targets))
    return {"sec@1": hit1 / n, "sec@5": hit5 / n, "sec@10": hit10 / n, "mrr@10": mrr / n,
            "file@5": fhit5 / n}


def with_hard(rankings, targets, paths, target_paths, hard: list[int]) -> dict:
    """Metrics on all questions, plus sec@5 on the 'hard' subset keyword search misses."""
    out = metrics(rankings, targets, paths, target_paths)
    sub = metrics([rankings[i] for i in hard], [targets[i] for i in hard], paths,
                  [target_paths[i] for i in hard])
    out["hard_sec@5"] = sub["sec@5"]
    out["hard_mrr@10"] = sub["mrr@10"]
    return out


def vector_rankings(docs: np.ndarray, queries: np.ndarray) -> list[list[int]]:
    sims = queries @ docs.T
    return [list(row) for row in np.argsort(-sims, axis=1)[:, :TOP]]


def int8(v: np.ndarray) -> np.ndarray:
    scale = np.abs(v).max(axis=0, keepdims=True) / 127
    return np.round(v / scale).astype(np.int8).astype(np.float32) * scale


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("questions", type=Path)
    ap.add_argument("run", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    recs = load_corpus(args.corpus, args.run / "order.json")
    id_to_idx = {r["id"]: i for i, r in enumerate(recs)}
    paths = [r["path"] for r in recs]
    qs = [json.loads(line) for line in args.questions.open()]
    questions = [q["question"] for q in qs]
    targets = [id_to_idx[q["section_id"]] for q in qs]
    target_paths = [q["path"] for q in qs]

    db = fts_index(recs)
    fts = [fts_search(db, q) for q in questions]
    hard = [i for i, (f, t) in enumerate(zip(fts, targets)) if t not in f[:5]]
    print(f"hard subset (keyword misses top-5): {len(hard)} questions")
    results = [{"model": "-", "variant": "keyword (FTS5 bm25)", "dims": "-",
                **with_hard(fts, targets, paths, target_paths, hard)}]

    runs = [json.loads(line) for line in (args.run / "results.jsonl").open()]
    for model, (tag, prefix) in MODELS.items():
        full = [r for r in runs if r.get("model") == model and r.get("sections") == len(recs)
                and r.get("device") == "cuda" and "error" not in r]
        if not full:
            print(f"skip {model}: no full-corpus vectors")
            continue
        docs = np.load(args.run / f"vecs-{full[0]['config']}.npy")
        queries, q_s = embed_queries(tag, prefix, questions)
        print(f"{model}: {len(questions)} queries embedded in {q_s:.2f}s", flush=True)

        def add(variant: str, d: np.ndarray, q: np.ndarray, dims) -> list[list[int]]:
            ranking = vector_rankings(normalise(d), normalise(q))
            results.append({"model": model, "variant": variant, "dims": dims,  # noqa: B023 - called within this iteration
                            **with_hard(ranking, targets, paths, target_paths, hard)})
            return ranking

        full_dim = docs.shape[1]
        vec = add("vector", docs, queries, full_dim)
        mean = normalise(docs).mean(axis=0)
        add("vector, mean-centred", normalise(docs) - mean, normalise(queries) - mean, full_dim)
        for d in (512, 256):
            if d < full_dim:
                add("vector, truncated", docs[:, :d], queries[:, :d], d)
        add("vector, int8", int8(normalise(docs)), queries, full_dim)
        hybrid = [rrf(v, f) for v, f in zip(vec, fts)]
        results.append({"model": model, "variant": "hybrid RRF (equal)", "dims": full_dim,
                        **with_hard(hybrid, targets, paths, target_paths, hard)})
        for w in (1.0, 0.5):
            rer = [rerank(v, f, w) for v, f in zip(vec, fts)]
            results.append({"model": model, "variant": f"semantic, keyword re-rank w={w}", "dims": full_dim,
                            **with_hard(rer, targets, paths, target_paths, hard)})

    (args.out / "retrieval.json").write_text(json.dumps(results, indent=2))
    lines = ["| model | variant | dims | sec@1 | sec@5 | sec@10 | MRR@10 | file@5 | "
             f"hard sec@5 (n={len(hard)}) | hard MRR |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['model']} | {r['variant']} | {r['dims']} | " + " | ".join(
            f"{r[k]:.2f}" for k in ("sec@1", "sec@5", "sec@10", "mrr@10", "file@5", "hard_sec@5",
                                    "hard_mrr@10")) + " |")
    table = "\n".join(lines)
    (args.out / "retrieval.md").write_text(
        f"{len(questions)} questions over {len(recs)} sections.\n\n{table}\n")
    print(table)


if __name__ == "__main__":
    main()
