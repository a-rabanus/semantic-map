"""Compare search modes on eval v2 plus a synthetic identifier-lookup slice (no LLM calls).

Usage:
  python scripts/eval_v2/modes.py OUT_DIR [--rare 3:0.0004/20:0.002,...] [--project PATH]

Section-level fusion as in `search.find` (RRF over keyword and semantic rankings), scored on
the top 10 sections:
- eval v2 answerable questions (judged pools; sections a mode retrieves that were never
  judged count as 0 - reported as judged@10),
- an identifier slice built from the index itself: names defined in code (`def name`,
  `class Name`, `function name`), queried tersely ("name") and as a sentence ("where is
  `name` implemented?"); the defining section is the answer. Names must be rare (in at most
  20 sections) and at least 5 characters.
Metrics: succ@5 (an answer in the top 5 sections) and nDCG@10, with bootstrap 95% CIs.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import add_index_args, jl_read, open_engine, resolve
from score import boot_ci, ndcg

from semantic_map import search

DEFINES = re.compile(r"^\s*(?:async\s+)?(?:def|class|function|fn|func)\s+([A-Za-z_][A-Za-z0-9_]{4,})", re.M)


def identifier_slice(engine, n: int = 150, seed: int = 3) -> list[dict]:
    rows = engine.db.all("SELECT s.id, s.text FROM sections s JOIN sources src ON src.id = s.source_id "
                         "WHERE src.kind = 'code'")
    random.Random(seed).shuffle(rows)
    out, seen = [], set()
    for r in rows:
        names = [m for m in DEFINES.findall(r["text"]) if m.lower() not in seen and not m.startswith("__")]
        if not names:
            continue
        name = names[0]
        if not 0 < search.term_df(engine, name.lower()) <= 20:
            continue
        seen.add(name.lower())
        out.append({"id": f"ident-{r['id']}", "name": name, "grades": {r["id"]: 2}})
        if len(out) >= n:
            break
    queries = []
    for x in out:
        queries.append({**x, "style": "terse", "question": x["name"]})
        queries.append({**x, "id": x["id"] + "-q", "style": "sentence",
                        "question": f"where is {x['name']} implemented?"})
    return queries


def rrf(*rankings: list[int]) -> list[int]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, sid in enumerate(ranking):
            scores[sid] = scores.get(sid, 0.0) + 1 / (search.RRF_K + rank + 1)
    return sorted(scores, key=scores.get, reverse=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--rare", default="3:0.0004/20:0.002,5:0.0004/50:0.004",
                    help="variants of the rare-term limits: words MIN:SHARE / identifiers MIN:SHARE")
    ap.add_argument("--boot", type=int, default=1000)
    add_index_args(ap)
    args = ap.parse_args()
    engine = open_engine(args)
    rng = np.random.default_rng(0)
    build = engine.active_build()

    qs = {q["id"]: q for q in jl_read(args.out / "questions.jsonl")}
    evalset = []
    for j in jl_read(args.out / "judgments.jsonl"):
        g = {}
        for c in j["grades"]:
            if (sid := resolve(engine, c)):
                g[sid] = max(g.get(sid, 0), c["grade"])
        if max(g.values(), default=0) == 2:
            q = qs[j["id"]]
            evalset.append({"id": q["id"], "question": q["question"], "grades": g,
                            "tier": q.get("tier"), "style": "eval"})
    idents = identifier_slice(engine)
    print(f"{len(evalset)} eval questions, {len(idents)} identifier queries "
          f"({len(idents) // 2} names); build {build['name']}", flush=True)

    def limits(v: str) -> tuple[tuple[int, float], tuple[int, float]]:
        w, i = (tuple(float(x) for x in part.split(":")) for part in v.split("/"))
        return (int(w[0]), w[1]), (int(i[0]), i[1])

    variants = {f"rare {v}": limits(v) for v in args.rare.split(",")}
    modes = ["semantic", "hybrid", *variants]
    results: dict[str, dict[str, dict]] = {m: {} for m in modes}
    cache_path = args.out / f"semantic-rankings-build{build['id']}.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    for i, q in enumerate(evalset + idents):
        if q["question"] not in cache:
            cache[q["question"]] = search.semantic_ranking(engine, q["question"], build=build)[0]
        sem = cache[q["question"]]
        kw = search.keyword_ranking(engine, q["question"])
        ranked = {"semantic": sem, "hybrid": rrf(kw, sem)}
        for name, (w, ident) in variants.items():
            match = search.rare_query(engine, q["question"], word=w, ident=ident)
            ranked[name] = rrf(search.keyword_ranking(engine, q["question"], match=match), sem) \
                if match else sem
        for m in modes:
            top = ranked[m][:10]
            gains = [q["grades"].get(s, 0) for s in top]
            results[m][q["id"]] = {"succ@5": float(2 in gains[:5]),
                                   "nDCG@10": ndcg(gains, list(q["grades"].values())),
                                   "judged": sum(s in q["grades"] for s in top) / max(1, len(top))}
        if i % 200 == 0:
            print(f"  {i}/{len(evalset) + len(idents)}", flush=True)

    cache_path.write_text(json.dumps(cache))
    subsets = {"eval v2 all": evalset,
               "eval v2 hard": [q for q in evalset if q["tier"] == "hard"],
               "eval v2 easy": [q for q in evalset if q["tier"] == "easy"],
               "identifier terse": [q for q in idents if q["style"] == "terse"],
               "identifier sentence": [q for q in idents if q["style"] == "sentence"]}
    lines = [f"# Search modes - eval v2 + identifier slice (build {build['name']})", ""]
    for title, sub in subsets.items():
        lines += [f"### {title} (n={len(sub)})", "", "| mode | succ@5 | nDCG@10 | judged@10 |",
                  "|---|---|---|---|"]
        for m in modes:
            cells = []
            for metric in ("succ@5", "nDCG@10"):
                v = np.array([results[m][q["id"]][metric] for q in sub])
                lo, hi = boot_ci(v, args.boot, rng)
                cells.append(f"{v.mean():.3f} [{lo:.2f}-{hi:.2f}]")
            judged = np.mean([results[m][q["id"]]["judged"] for q in sub])
            lines.append(f"| {m} | " + " | ".join(cells) + f" | {judged:.2f} |")
        lines.append("")
    (args.out / "modes.md").write_text("\n".join(lines))
    (args.out / "modes.json").write_text(json.dumps(results))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
