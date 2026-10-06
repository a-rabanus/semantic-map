"""Retrieval evaluation of a build against a question set.

Questions file (JSON lines): {"question": str, "path": str, "start": int?, "end": int?}
`path` is the file that should be found; `start`/`end` (1-based lines), when given, mark
the passage that answers it - a returned section counts as a hit if it overlaps that range.

Metrics per mode (keyword / semantic / hybrid): file@1, file@5, file@10, MRR@10 over files,
and section@5 when line ranges are given.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .engine import Engine
from .jobs import Progress
from .search import find


def load_questions(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        if line.strip():
            q = json.loads(line)
            if q.get("question") and q.get("path"):
                out.append(q)
    return out


def evaluate(engine: Engine, build: dict, questions: list[dict], progress: Progress | None = None,
             modes: tuple[str, ...] = ("keyword", "semantic", "hybrid", "auto")) -> dict:
    stats = {m: {"file@1": 0.0, "file@5": 0.0, "file@10": 0.0, "mrr@10": 0.0, "section@5": 0.0,
                 "n_section": 0, "seconds": 0.0} for m in modes}
    if progress:
        progress.set_total(len(questions))
    for q in questions:
        target = str(Path(q["path"]).expanduser())
        for mode in modes:
            t0 = time.perf_counter()
            res = find(engine, q["question"], k=10, mode=mode, build=build, sections_per_file=10)
            s = stats[mode]
            s["seconds"] += time.perf_counter() - t0
            paths = [f["path"] for f in res["results"]]
            if target in paths:
                rank = paths.index(target) + 1
                s["file@1"] += rank <= 1
                s["file@5"] += rank <= 5
                s["file@10"] += 1
                s["mrr@10"] += 1 / rank
            if q.get("start") and q.get("end"):
                s["n_section"] += 1
                # top-5 sections overall, in rank order across files
                secs = sorted(((sec["score"], f["path"], sec["lines"]) for f in res["results"]
                               for sec in f["sections"]), reverse=True)[:5]
                for _, p, lines in secs:
                    a, b = (int(x) for x in lines.split("-"))
                    if p == target and a <= q["end"] and b >= q["start"]:
                        s["section@5"] += 1
                        break
        if progress:
            progress.step(q["question"][:80])
    n = max(1, len(questions))
    out = {}
    for mode, s in stats.items():
        out[mode] = {
            "file@1": round(s["file@1"] / n, 3), "file@5": round(s["file@5"] / n, 3),
            "file@10": round(s["file@10"] / n, 3), "mrr@10": round(s["mrr@10"] / n, 3),
            "section@5": round(s["section@5"] / s["n_section"], 3) if s["n_section"] else None,
            "ms_per_query": round(1000 * s["seconds"] / n, 1),
        }
    return {"questions": len(questions), "modes": out, "at": time.time()}
