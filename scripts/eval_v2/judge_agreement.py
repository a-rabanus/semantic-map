"""Cross-check the Claude judge with a different model family (local, via Ollama).

Usage:
  python scripts/eval_v2/judge_agreement.py OUT_DIR [--n 40] [--model qwen3.5:9b]

Re-grades the pooled candidates of N random judged questions and reports exact agreement,
quadratic-weighted Cohen's kappa, and agreement on "answers it" (grade 2) - the label the
headline metrics depend on.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import JUDGE_PROMPT, J_SCHEMA, jl_read, resolve  # noqa: E402

from semantic_map.config import load_settings  # noqa: E402
from semantic_map.engine import Engine  # noqa: E402


def weighted_kappa(a: list[int], b: list[int], k: int = 3) -> float:
    o = np.zeros((k, k))
    for x, y in zip(a, b):
        o[x, y] += 1
    w = np.array([[(i - j) ** 2 / (k - 1) ** 2 for j in range(k)] for i in range(k)])
    e = np.outer(o.sum(1), o.sum(0)) / o.sum()
    return 1 - (w * o).sum() / (w * e).sum()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--model", default="qwen3.5:9b")
    args = ap.parse_args()
    engine = Engine(load_settings())
    qs = {q["id"]: q for q in jl_read(args.out / "questions.jsonl")}
    judged = jl_read(args.out / "judgments.jsonl")
    random.Random(5).shuffle(judged)
    claude, local = [], []
    client = httpx.Client(timeout=600)
    for j in judged[: args.n]:
        cands = []
        for i, c in enumerate(j["grades"]):
            sid = resolve(engine, c)
            row = engine.db.one("SELECT text FROM sections WHERE id=?", (sid,)) if sid else None
            head = c["path"].split("/")[-1] + (f" > {c['heading']}" if c["heading"] else "")
            cands.append(f"### candidate id {i} ({head})\n{(row['text'] if row else '')[:700]}")
        prompt = JUDGE_PROMPT.format(question=qs[j["id"]]["question"], candidates="\n\n".join(cands))
        r = client.post("http://127.0.0.1:11434/api/chat", json={
            "model": args.model, "stream": False, "think": False, "format": J_SCHEMA,
            "options": {"num_ctx": 32768, "temperature": 0},
            "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        grades = {g["id"]: max(0, min(2, g["grade"])) for g in json.loads(r.json()["message"]["content"])["grades"]}
        for i, c in enumerate(j["grades"]):
            claude.append(c["grade"])
            local.append(grades.get(i, 0))
        print(f"  {j['id']}: {len(j['grades'])} candidates", flush=True)
    a, b = np.array(claude), np.array(local)
    both2 = ((a == 2) & (b == 2)).sum()
    report = {
        "questions": args.n, "judgments": len(a), "local_model": args.model,
        "exact_agreement": round(float((a == b).mean()), 3),
        "weighted_kappa": round(float(weighted_kappa(claude, local)), 3),
        "grade2_claude": int((a == 2).sum()), "grade2_local": int((b == 2).sum()),
        "grade2_both": int(both2),
        "grade2_precision_of_local_vs_claude": round(float(both2 / max(1, (b == 2).sum())), 3),
        "grade2_recall_of_local_vs_claude": round(float(both2 / max(1, (a == 2).sum())), 3),
        "confusion_claude_rows_local_cols": [[int(((a == i) & (b == k)).sum()) for k in range(3)] for i in range(3)],
    }
    (args.out / "judge_agreement.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
