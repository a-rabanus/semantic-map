"""Score retrieval systems on the judged eval-v2 set.

Usage:
  python scripts/eval_v2/score.py OUT_DIR [--reference "default:semantic"] [--boot 2000] [--project PATH]

Per system (index build x search mode, plus keyword-only), over answerable questions:
  nDCG@10    graded (gain 2^g - 1; ideal from every judged section of the question)
  succ@5     a grade-2 section in the top 5 sections
  rec@10     share of all grade-2 sections found in the top 10
  file@5     a file containing a grade-2 section among the top 5 files
  gold@5     the passage the question was generated from in the top 5 (v1-style, single gold)
Breakdowns by lexical tier, stratum and query style; bootstrap 95% CIs; paired differences
against a reference system. Unanswerable questions (pool judged all 0): AUROC of the top-1
similarity for telling them apart from answerable ones. Unjudged retrieved sections count as
0 and are reported as "judged@10" coverage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import add_index_args, build_exists, jl_read, open_engine, resolve, systems  # noqa: E402

from semantic_map.search import find  # noqa: E402

METRICS = ("nDCG@10", "succ@5", "rec@10", "file@5", "gold@5")


def ndcg(gains: list[float], ideal: list[float], k: int = 10) -> float:
    dcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains[:k]))
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(sorted(ideal, reverse=True)[:k]))
    return dcg / idcg if idcg else 0.0


def boot_ci(values: np.ndarray, n: int, rng: np.random.Generator) -> tuple[float, float]:
    if len(values) == 0:
        return (float("nan"), float("nan"))
    idx = rng.integers(0, len(values), (n, len(values)))
    means = values[idx].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--reference", default="default:semantic")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument("--calibrate", action="store_true",
                    help="store each build's 'nothing relevant' thresholds (from its semantic "
                         "system) in the build's metrics, used by find's confidence label")
    add_index_args(ap)
    args = ap.parse_args()
    engine = open_engine(args)
    rng = np.random.default_rng(0)

    qs = {q["id"]: q for q in jl_read(args.out / "questions.jsonl")}
    judged = {j["id"]: j for j in jl_read(args.out / "judgments.jsonl")}
    # Hand-written questions (web UI "Eval questions" page): their own marks are the judgments.
    for h in jl_read(engine.settings.human_questions_path):
        qs[h["id"]] = {"id": h["id"], "question": h["question"], "type": "human", "stratum": "human",
                       "tier": "human", "style": "natural", "gold": [g for g in h["grades"] if g["grade"] == 2]}
        judged[h["id"]] = {"id": h["id"], "grades": h["grades"]}
    # grade per current section id (anchors survive re-ingest)
    grades: dict[str, dict[int, int]] = {}
    for qid, j in judged.items():
        g = {}
        for c in j["grades"]:
            sid = resolve(engine, c)
            if sid:
                g[sid] = max(g.get(sid, 0), c["grade"])
        grades[qid] = g
    paths = {r["id"]: r["path"] for r in engine.db.all(
        "SELECT s.id, src.path FROM sections s JOIN sources src ON src.id = s.source_id")}

    answerable = [q for q in qs.values() if q["id"] in grades and max(grades[q["id"]].values(), default=0) == 2]
    unanswerable = [q for q in qs.values() if q["id"] in grades and q["type"] == "unanswerable"
                    and max(grades[q["id"]].values(), default=0) == 0]
    relabelled = [q["id"] for q in qs.values() if q["type"] == "unanswerable" and q["id"] in grades
                  and max(grades[q["id"]].values(), default=0) == 2]
    no_relevant = [q["id"] for q in qs.values() if q["type"] != "unanswerable" and q["id"] in grades
                   and max(grades[q["id"]].values(), default=0) < 2]
    print(f"answerable {len(answerable)}, verified unanswerable {len(unanswerable)}, "
          f"'unanswerable' that had an answer {len(relabelled)}, generated questions with no "
          f"grade-2 section in the pool {len(no_relevant)}", flush=True)

    cache_path = args.out / "rankings.json"
    cache: dict = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    per_q: dict[str, dict[str, dict[str, float]]] = defaultdict(dict)
    top_sim: dict[str, dict[str, float]] = defaultdict(dict)
    coverage: dict[str, list[float]] = defaultdict(list)
    skipped: list[str] = []
    for name, build, mode in systems(engine):  # a snapshot: builds deleted mid-run are skipped
        gone = False
        for q in answerable + unanswerable:
            key = f"{name}|{q['question']}"
            res = cache.get(key)
            if res is None:
                try:
                    res = find(engine, q["question"], k=10, mode=mode, build=build, sections_per_file=10)
                except Exception:
                    if build_exists(engine, build):
                        raise
                    gone = True  # LanceDB raises "Not found" once the build's table is dropped
                    break
                cache[key] = {"results": [{"path": f["path"], "sections": [
                    {"score": s["score"], "section_id": s["section_id"], "similarity": s.get("similarity")}
                    for s in f["sections"]]} for f in res["results"]]}
                res = cache[key]
            secs = sorted(((s["score"], s["section_id"], s.get("similarity")) for f in res["results"]
                           for s in f["sections"]), reverse=True)[:10]
            sims = [s for _, _, s in secs if s is not None]
            top_sim[name][q["id"]] = max(sims) if sims else 0.0
            if q in unanswerable:
                continue
            g = grades[q["id"]]
            gains = [g.get(sid, 0) for _, sid, _ in secs]
            coverage[name].append(sum(1 for _, sid, _ in secs if sid in g) / max(1, len(secs)))
            rel2 = {sid for sid, v in g.items() if v == 2}
            files_top5 = []
            for f in res["results"]:
                if f["path"] not in files_top5:
                    files_top5.append(f["path"])
            files_top5 = files_top5[:5]
            gold_ids = {resolve(engine, a) for a in q["gold"]} - {None}
            per_q[name][q["id"]] = {
                "nDCG@10": ndcg(gains, list(g.values())),
                "succ@5": float(any(v == 2 for v in gains[:5])),
                "rec@10": len(rel2 & {sid for _, sid, _ in secs}) / len(rel2),
                "file@5": float(any(paths.get(sid) in files_top5 for sid in rel2)),
                "gold@5": float(bool(gold_ids & {sid for _, sid, _ in secs[:5]})) if gold_ids else float("nan"),
            }
        if gone or not build_exists(engine, build):
            for d in (per_q, top_sim, coverage):
                d.pop(name, None)
            skipped.append(name)
            print(f"  skipped {name}: its build was deleted during the run", flush=True)
            continue
        cache_path.write_text(json.dumps(cache))
        print(f"  scored {name}", flush=True)

    def table(subset: list[dict], title: str) -> list[str]:
        ids = [q["id"] for q in subset]
        lines = [f"### {title} (n={len(ids)})", "",
                 "| system | " + " | ".join(METRICS) + " | judged@10 |",
                 "|---|" + "---|" * (len(METRICS) + 1)]
        for name in per_q:
            cells = []
            for m in METRICS:
                v = np.array([per_q[name][i][m] for i in ids if not math.isnan(per_q[name][i][m])])
                if len(v) == 0:
                    cells.append("-")
                    continue
                lo, hi = boot_ci(v, args.boot, rng)
                cells.append(f"{v.mean():.3f} [{lo:.2f}-{hi:.2f}]")
            cov = np.mean([c for c in coverage[name]]) if coverage[name] else 0
            lines.append(f"| {name} | " + " | ".join(cells) + f" | {cov:.2f} |")
        return lines + [""]

    report = ["# Eval v2 - retrieval results", "",
              f"{len(answerable)} answerable questions (pooled, graded 0-2 by Claude), "
              f"{len(unanswerable)} verified-unanswerable. Values: mean [bootstrap 95% CI].", ""]
    if skipped:
        report += [f"Skipped (build deleted during the run): {', '.join(skipped)}", ""]
    report += table(answerable, "All answerable")
    for tier in ("easy", "medium", "hard"):
        report += table([q for q in answerable if q.get("tier") == tier], f"Lexical tier: {tier}")
    for st in ("wiki", "notes", "code", "multi", "human"):
        report += table([q for q in answerable if q["stratum"] == st], f"Stratum: {st}")
    styles = {"natural": "natural", "natural question": "natural", "question": "natural",
              "request": "request", "terse": "terse"}
    for st in ("natural", "request", "terse"):
        report += table([q for q in answerable if styles.get(q.get("style"), "natural") == st], f"Style: {st}")

    ref = args.reference
    if ref in per_q:
        report += [f"### Paired differences vs {ref} (all answerable; succ@5 and nDCG@10)", "",
                   "| system | Δ succ@5 [95% CI] | Δ nDCG@10 [95% CI] |", "|---|---|---|"]
        ids = [q["id"] for q in answerable]
        for name in per_q:
            if name == ref:
                continue
            cells = []
            for m in ("succ@5", "nDCG@10"):
                d = np.array([per_q[name][i][m] - per_q[ref][i][m] for i in ids])
                lo, hi = boot_ci(d, args.boot, rng)
                sig = " *" if lo > 0 or hi < 0 else ""
                cells.append(f"{d.mean():+.3f} [{lo:+.3f} to {hi:+.3f}]{sig}")
            report.append(f"| {name} | " + " | ".join(cells) + " |")
        report += ["", "\\* = 95% CI excludes 0.", ""]

    if unanswerable:
        report += ["### Can the top similarity flag unanswerable questions? (AUROC; 0.5 = no)", "",
                   "| system | AUROC | mean top-1 sim answerable | mean top-1 sim unanswerable |",
                   "|---|---|---|---|"]
        for name in top_sim:
            a = np.array([top_sim[name][q["id"]] for q in answerable])
            u = np.array([top_sim[name][q["id"]] for q in unanswerable])
            if not a.any():
                continue
            auroc = float(np.mean([(x > y) + 0.5 * (x == y) for x in a for y in u]))
            report.append(f"| {name} | {auroc:.3f} | {a.mean():.3f} | {u.mean():.3f} |")
        report.append("")
        report += ["### Confidence thresholds per build (from its semantic system)", "",
                   "`none` below the 0.5th percentile of answerable top-1 similarity; `high` from "
                   "just above the highest unanswerable one.", "",
                   "| build | none < | high >= | answerable flagged none | unanswerable flagged none |",
                   "|---|---|---|---|---|"]
        for name, build, mode in systems(engine):
            if mode != "semantic" or name not in top_sim:
                continue
            a = np.array([top_sim[name][q["id"]] for q in answerable])
            u = np.array([top_sim[name][q["id"]] for q in unanswerable])
            cal = {"none": round(float(np.percentile(a, 0.5)), 3), "high": round(float(u.max()) + 0.01, 3),
                   "answerable": len(a), "unanswerable": len(u), "eval": str(args.out)}
            report.append(f"| {build['name']} | {cal['none']} | {cal['high']} | "
                          f"{(a < cal['none']).sum()}/{len(a)} | {(u < cal['none']).sum()}/{len(u)} |")
            if args.calibrate and len(u) >= 10 and build_exists(engine, build):
                engine.update_metrics(build["id"], confidence=cal)
        report += ["", "Stored in the builds' metrics." if args.calibrate else
                   "Not stored (pass --calibrate); find uses measured per-model defaults.", ""]
    (args.out / "report.md").write_text("\n".join(report))
    (args.out / "scores.json").write_text(json.dumps({
        "per_question": per_q, "relabelled_unanswerable": relabelled, "no_relevant": no_relevant,
        "fingerprint": hashlib.sha1((args.out / "judgments.jsonl").read_bytes()).hexdigest()[:12]}))
    print("\n".join(report))


if __name__ == "__main__":
    main()
