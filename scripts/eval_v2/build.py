"""Eval v2: build a robust retrieval question set from the indexed corpus.

Stages (each resumable; state lives in OUT_DIR as JSON lines):

  sample     stratified sections: wiki prose, own notes/docs, code; topics for multi-file
             questions; seeds for unanswerable questions
  needs      Claude sees the passage(s) and writes an abstract *information need* - no names,
             titles, numbers or rare terms from the passage
  questions  Claude sees only the needs (blind) and phrases realistic queries in varied
             styles: questions, requests, terse keyword-style queries
  tier       lexical difficulty: where keyword search (BM25) ranks the source -
             easy (top 3), medium (4-20), hard (not in top 20)
  pool       top-10 sections from every system (builds x modes), pooled per question
  judge      Claude grades every pooled section 0/1/2 (graded relevance, TREC-style)

Usage:
  python scripts/eval_v2/build.py OUT_DIR all|sample|needs|questions|tier|pool|judge [--project PATH]

Without --project the scripts use the global test index (~/.local/share/semantic-map).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_cli  # noqa: E402

from semantic_map.config import load_settings  # noqa: E402
from semantic_map.engine import Engine  # noqa: E402
from semantic_map.project import project_settings  # noqa: E402
from semantic_map.search import find, keyword_ranking  # noqa: E402

GEN_MODEL = "sonnet"
JUDGE_MODEL = "sonnet"
WORKERS = 4
QUOTAS = {"wiki": 260, "notes": 110, "code": 90}
N_MULTI = 50
N_UNANSWERABLE = 40
PASSAGE_CHARS = 2000
CODE_EXT = {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".c", ".h", ".cc",
            ".cpp", ".hpp", ".cu", ".cuh", ".sh", ".rb", ".cs", ".kt", ".swift", ".scala", ".lua"}

SYSTEM = ("You build test data for evaluating a search engine over a personal file collection. "
          "Output only the requested JSON.")

NEEDS_PROMPT = """For each passage below, write the INFORMATION NEED that this passage satisfies.

The need is what a person (or a coding agent working on their behalf) wants to know or find,
described conceptually. Rules:
- Do NOT use names, titles, acronyms, numbers, dates, or distinctive/rare terms that appear in
  the passage. Use everyday, generic wording - as someone would who doesn't yet know the
  passage's vocabulary.
- The need must be specific enough that THIS passage is a clearly good answer, not just
  anything on the general topic.
- For code: describe the behaviour or responsibility of the code as a developer looking for
  where it lives - never function, class, variable, file or library names.
- Mark usable=false for boilerplate, bare lists/tables, licences, fragments without a clear
  point, or auto-generated text.
- kind: "fact" (a specific piece of information), "concept" (an explanation), "howto"
  (a procedure), or "navigation" (where something is implemented/written down).

{passages}"""

MULTI_PROMPT = """Below are excerpts from several files that share a topic. Write ONE information need that
can only be answered well by looking at SEVERAL of these files together - e.g. a comparison,
an overview across them, or how they connect.

Rules: no names, titles, acronyms, numbers or rare terms from the excerpts; everyday wording;
list the ids of the files that are genuinely needed (at least 2). usable=false if no such
need makes sense.

Topic: {label}

{passages}"""

UNANSWERABLE_PROMPT = """This collection contains files on these topics:
{topics}

Write {n} information needs that sound like they could belong to this collection (same broad
domains, same kind of person asking) but whose answer is very unlikely to be in it - adjacent
subjects, different sub-fields, or specific situations the topics above don't cover. Use
everyday wording. Make about a third of them code/navigation needs ("where is X handled")
for functionality a typical project of this kind would NOT contain."""

QUESTIONS_PROMPT = """Below are information needs. You have NOT seen the documents that answer them. For each
need, write what a person or a coding agent would actually type into a search tool over
their own files.

Vary the style across the list, roughly:
- 50% natural questions ("how do ...", "what happens when ...")
- 30% requests ("find where ...", "show me the notes on ...")
- 20% terse queries of 3-7 generic words (no names or rare terms)
Do not add specifics that are not in the need. Keep each under 25 words.

{needs}"""

HARDEN_PROMPT = """Rewrite each search query so it asks for exactly the same thing but WITHOUT using any of its
listed forbidden words (or their variants: plurals, other word forms, close spellings).
Use plain everyday words, describe concepts instead of naming them, and keep the same style
(question / request / terse). Do not add new specifics. Keep each under 25 words.

{items}"""

JUDGE_PROMPT = """Search query: "{question}"

Grade how relevant each candidate passage is to this query:
2 = directly answers it / is exactly the place the searcher is looking for
1 = partially relevant: useful context, related part, or answers only part of it
0 = not relevant (same broad topic is not enough)

Judge only by the passage text. Return a grade for every candidate id.

{candidates}"""


def jl_read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def jl_write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def anchor(row: dict) -> dict:
    """A stable reference to a section: survives re-ingest (ids may change; text hash won't)."""
    return {"path": row["path"], "start": row["start_line"], "end": row["end_line"],
            "heading": row["heading"], "text_sha": hashlib.sha1(row["text"].encode()).hexdigest()[:16],
            "section_id": row["id"]}


def stratum(path: str, kind: str) -> str | None:
    if "/corpora/wikipedia/" in path:
        return "wiki"
    if kind == "code" and Path(path).suffix.lower() in CODE_EXT:
        return "code"
    if kind in ("markdown", "text", "pdf", "notebook"):
        return "notes"
    return None


# ---- stages ---------------------------------------------------------------------------------

def stage_sample(engine: Engine, out: Path) -> None:
    rng = random.Random(42)
    rows = engine.db.all(
        "SELECT s.id, s.heading, s.start_line, s.end_line, s.text, src.path, src.kind "
        "FROM sections s JOIN sources src ON src.id = s.source_id WHERE length(s.text) >= 400")
    by: dict[str, dict[str, list[dict]]] = {k: {} for k in QUOTAS}
    for r in rows:
        st = stratum(r["path"], r["kind"])
        if st and not r["text"].lstrip().startswith("---") and "licen" not in r["path"].lower():
            by[st].setdefault(r["path"], []).append(r)
    items = []
    for st, quota in QUOTAS.items():
        files = list(by[st])
        rng.shuffle(files)
        for path in files[:quota]:  # one section per file
            r = rng.choice(by[st][path])
            items.append({"id": f"{st}-{len(items)}", "type": "single", "stratum": st,
                          "passage": r["text"][:PASSAGE_CHARS], "gold": [anchor(r)]})
    print("sampled:", {st: sum(1 for i in items if i["stratum"] == st) for st in QUOTAS})

    # Multi-file: topics (hyperedges) with 3-8 files; their most central sections.
    from semantic_map.relate import Relations
    rel = Relations(engine)
    hg = rel.hypergraph()
    topics = [h for h in hg["hyperedges"] if 3 <= h["order"] <= 8]
    rng.shuffle(topics)
    for h in topics[:N_MULTI]:
        t = rel.topic(h["id"])
        per_file, seen = [], set()
        for ex in t["examples"]:
            if ex["source_id"] not in seen:
                seen.add(ex["source_id"])
                row = engine.db.one("SELECT s.*, src.path FROM sections s JOIN sources src ON "
                                    "src.id = s.source_id WHERE s.id=?", (ex["id"],))
                per_file.append(row)
            if len(per_file) == 5:
                break
        if len(per_file) >= 2:
            items.append({"id": f"multi-{len(items)}", "type": "multi", "stratum": "multi",
                          "topic": t["label"], "files": [anchor(r) for r in per_file],
                          "passages": [r["text"][:700] for r in per_file]})
    labels = sorted({h["label"] for h in hg["hyperedges"]})
    items.append({"id": "unanswerable-seed", "type": "unanswerable-seed", "stratum": "none",
                  "topics": labels})
    jl_write(out / "sample.jsonl", items)
    print(f"multi-file seeds: {sum(1 for i in items if i['type'] == 'multi')}; topic labels: {len(labels)}")


NEED_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "usable": {"type": "boolean"},
                                     "kind": {"type": "string"}, "need": {"type": "string"}},
    "required": ["id", "usable", "kind", "need"]}}}, "required": ["items"]}
MULTI_SCHEMA = {"type": "object", "properties": {
    "usable": {"type": "boolean"}, "need": {"type": "string"},
    "needed_ids": {"type": "array", "items": {"type": "integer"}}},
    "required": ["usable", "need", "needed_ids"]}
UNANS_SCHEMA = {"type": "object", "properties": {"needs": {"type": "array", "items": {"type": "string"}}},
                "required": ["needs"]}


def stage_needs(engine: Engine, out: Path) -> None:
    sample = jl_read(out / "sample.jsonl")
    done = {n["id"] for n in jl_read(out / "needs.jsonl")}
    singles = [s for s in sample if s["type"] == "single" and s["id"] not in done]
    batches = [singles[i:i + 8] for i in range(0, len(singles), 8)]

    def run_batch(batch):
        text = "\n\n".join(f"### id: {s['id']}\n{s['passage']}" for s in batch)
        res = claude_cli.call(NEEDS_PROMPT.format(passages=text), NEED_SCHEMA, SYSTEM, GEN_MODEL)
        by_id = {s["id"]: s for s in batch}
        return [{"id": r["id"], "type": "single", "stratum": by_id[r["id"]]["stratum"],
                 "usable": r["usable"], "kind": r["kind"], "need": r["need"].strip(),
                 "gold": by_id[r["id"]]["gold"]} for r in res["items"] if r["id"] in by_id]

    def run_multi(s):
        text = "\n\n".join(f"### file id {i}: {a['path'].split('/')[-1]}\n{p}"
                           for i, (a, p) in enumerate(zip(s["files"], s["passages"])))
        r = claude_cli.call(MULTI_PROMPT.format(label=s["topic"], passages=text), MULTI_SCHEMA,
                            SYSTEM, GEN_MODEL)
        needed = [s["files"][i] for i in r["needed_ids"] if 0 <= i < len(s["files"])]
        return [{"id": s["id"], "type": "multi", "stratum": "multi", "kind": "concept",
                 "usable": r["usable"] and len(needed) >= 2, "need": r["need"].strip(), "gold": needed}]

    def run_unans(s):
        r = claude_cli.call(UNANSWERABLE_PROMPT.format(topics="; ".join(s["topics"]), n=N_UNANSWERABLE),
                            UNANS_SCHEMA, SYSTEM, GEN_MODEL)
        return [{"id": f"unans-{i}", "type": "unanswerable", "stratum": "none", "kind": "unanswerable",
                 "usable": True, "need": n.strip(), "gold": []} for i, n in enumerate(r["needs"])]

    jobs = [(run_batch, b) for b in batches]
    jobs += [(run_multi, s) for s in sample if s["type"] == "multi" and s["id"] not in done]
    if not any(i.startswith("unans-") for i in done):
        jobs += [(run_unans, s) for s in sample if s["type"] == "unanswerable-seed"]
    print(f"needs: {len(jobs)} calls to make")
    with ThreadPoolExecutor(WORKERS) as pool, (out / "needs.jsonl").open("a") as f:
        for i, rows in enumerate(pool.map(lambda j: j[0](j[1]), jobs)):
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            if i % 10 == 0:
                print(f"  {i + 1}/{len(jobs)} calls, {claude_cli.STATS}", flush=True)


Q_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "question": {"type": "string"},
                                     "style": {"type": "string"}},
    "required": ["id", "question", "style"]}}}, "required": ["items"]}


def stage_questions(engine: Engine, out: Path) -> None:
    needs = [n for n in jl_read(out / "needs.jsonl") if n["usable"]]
    done = {q["id"] for q in jl_read(out / "questions.jsonl")}
    todo = [n for n in needs if n["id"] not in done]
    random.Random(7).shuffle(todo)  # mix strata in each blind batch
    batches = [todo[i:i + 20] for i in range(0, len(todo), 20)]

    def run(batch):
        text = "\n".join(f"- id {n['id']}: {n['need']}" for n in batch)
        res = claude_cli.call(QUESTIONS_PROMPT.format(needs=text), Q_SCHEMA, SYSTEM, GEN_MODEL)
        by_id = {n["id"]: n for n in batch}
        return [{**by_id[r["id"]], "question": r["question"].strip(), "style": r["style"]}
                for r in res["items"] if r["id"] in by_id]

    print(f"questions: {len(batches)} calls")
    with ThreadPoolExecutor(WORKERS) as pool, (out / "questions.jsonl").open("a") as f:
        for rows in pool.map(run, batches):
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()


def resolve(engine: Engine, a: dict) -> int | None:
    """Current section id for an anchor: same id if text matches, else same path + overlap."""
    row = engine.db.one("SELECT s.id, s.text FROM sections s WHERE s.id=?", (a["section_id"],))
    if row and hashlib.sha1(row["text"].encode()).hexdigest()[:16] == a["text_sha"]:
        return row["id"]
    rows = engine.db.all("SELECT s.id, s.start_line, s.end_line FROM sections s JOIN sources src ON "
                         "src.id = s.source_id WHERE src.path=? AND s.start_line <= ? AND s.end_line >= ?",
                         (a["path"], a["end"], a["start"]))
    return rows[0]["id"] if rows else None


H_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "question": {"type": "string"}},
    "required": ["id", "question"]}}}, "required": ["items"]}
N_HARDEN = 200


def overlap_terms(engine: Engine, question: str, passage: str) -> list[str]:
    """Question words that also occur in the source passage, rarest first (what BM25 latches onto)."""
    from semantic_map.relate import words
    shared = set(words(question)) & set(words(passage))
    total = engine.db.scalar("SELECT COUNT(*) FROM sections") or 1
    scored = []
    for w in shared:
        try:
            df = engine.db.scalar("SELECT COUNT(*) FROM sections_fts WHERE sections_fts MATCH ?", (f'"{w}"',))
        except Exception:  # noqa: BLE001
            df = total
        scored.append((math.log(total / max(1, df)), w))
    return [w for idf, w in sorted(scored, reverse=True) if idf > 1.0]


def stage_harden(engine: Engine, out: Path) -> None:
    """Lexical-avoidance rewrites of easy questions: same need, without the passage's words."""
    qs = jl_read(out / "questions.jsonl")
    have = {q.get("variant_of") for q in qs if q.get("variant_of")}
    rng = random.Random(11)
    easy = [q for q in qs if q.get("tier") == "easy" and not q.get("variant_of") and q["id"] not in have]
    rng.shuffle(easy)
    picks = []
    for q in easy[:N_HARDEN]:
        sid = resolve(engine, q["gold"][0]) if q["gold"] else None
        row = engine.db.one("SELECT text FROM sections WHERE id=?", (sid,)) if sid else None
        terms = overlap_terms(engine, q["question"], row["text"] if row else "")
        if terms:
            picks.append((q, terms[:12]))
    batches = [picks[i:i + 15] for i in range(0, len(picks), 15)]

    def run(batch):
        text = "\n".join(f"- id {q['id']}: \"{q['question']}\"  forbidden: {', '.join(t)}" for q, t in batch)
        res = claude_cli.call(HARDEN_PROMPT.format(items=text), H_SCHEMA, SYSTEM, GEN_MODEL)
        by_id = {q["id"]: (q, t) for q, t in batch}
        rows = []
        for r in res["items"]:
            if r["id"] in by_id:
                q, t = by_id[r["id"]]
                rows.append({**{k: v for k, v in q.items() if k not in ("tier", "keyword_rank")},
                             "id": q["id"] + "-h", "variant_of": q["id"], "forbidden": t,
                             "question": r["question"].strip()})
        return rows

    print(f"harden: {len(picks)} questions in {len(batches)} calls")
    with ThreadPoolExecutor(WORKERS) as pool, (out / "questions.jsonl").open("a") as f:
        for rows in pool.map(run, batches):
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()


def stage_tier(engine: Engine, out: Path) -> None:
    qs = jl_read(out / "questions.jsonl")
    for q in qs:
        if q.get("tier"):
            continue
        if q["type"] == "unanswerable":
            q["tier"] = "none"
            continue
        ranking = keyword_ranking(engine, q["question"], k=100)
        gold_ids = [g for g in (resolve(engine, a) for a in q["gold"]) if g]
        ranks = [ranking.index(g) + 1 for g in gold_ids if g in ranking]
        best = min(ranks) if ranks else None
        q["keyword_rank"] = best
        q["tier"] = "easy" if best and best <= 3 else "medium" if best and best <= 20 else "hard"
    jl_write(out / "questions.jsonl", qs)
    from collections import Counter
    print("tiers:", Counter((q["stratum"], q["tier"]) for q in qs))
    print("tiers total:", Counter(q["tier"] for q in qs))


def add_index_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--project", help="evaluate this project's index (default: the global test index)")


def open_engine(args: argparse.Namespace) -> Engine:
    return Engine(project_settings(args.project) if args.project else load_settings())


MODES = ("semantic", "hybrid", "rare")


def systems(engine: Engine) -> list[tuple[str, dict, str]]:
    """Every build x search mode, plus keyword-only. A snapshot: callers should use
    `build_exists` before each system, since builds can be deleted from the UI mid-run."""
    return [(f"{b['name']}:{mode}", b, mode) for b in engine.builds()
            for mode in MODES] + [("keyword", engine.active_build(), "keyword")]


def build_exists(engine: Engine, build: dict) -> bool:
    return bool(engine.db.scalar("SELECT 1 FROM builds WHERE id=?", (build["id"],)))


def stage_pool(engine: Engine, out: Path) -> None:
    qs = jl_read(out / "questions.jsonl")
    done = {p["id"] for p in jl_read(out / "pools.jsonl")}
    systs = systems(engine)
    with (out / "pools.jsonl").open("a") as f:
        for i, q in enumerate(qs):
            if q["id"] in done:
                continue
            cand: dict[int, dict] = {}
            for name, build, mode in systs:
                if not build_exists(engine, build):
                    continue
                res = find(engine, q["question"], k=10, mode=mode, build=build, sections_per_file=10)
                secs = sorted(((s["score"], s["section_id"]) for fh in res["results"] for s in fh["sections"]),
                              reverse=True)[:10]
                for _, sid in secs:
                    cand.setdefault(sid, {"systems": []})["systems"].append(name)
            for a in q["gold"]:
                sid = resolve(engine, a)
                if sid:
                    cand.setdefault(sid, {"systems": []})["systems"].append("gold")
            rows = []
            for sid, c in cand.items():
                r = engine.db.one("SELECT s.id, s.heading, s.start_line, s.end_line, s.text, src.path "
                                  "FROM sections s JOIN sources src ON src.id=s.source_id WHERE s.id=?", (sid,))
                if r:
                    rows.append({**anchor(r), "systems": c["systems"]})
            f.write(json.dumps({"id": q["id"], "candidates": rows}, ensure_ascii=False) + "\n")
            if i % 50 == 0:
                print(f"  pooled {i}/{len(qs)}", flush=True)
    sizes = [len(p["candidates"]) for p in jl_read(out / "pools.jsonl")]
    print(f"pools: {len(sizes)} questions, mean {sum(sizes) / max(1, len(sizes)):.1f} candidates")


J_SCHEMA = {"type": "object", "properties": {"grades": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "integer"}, "grade": {"type": "integer"}},
    "required": ["id", "grade"]}}}, "required": ["grades"]}


def stage_judge(engine: Engine, out: Path) -> None:
    qs = {q["id"]: q for q in jl_read(out / "questions.jsonl")}
    pools = jl_read(out / "pools.jsonl")
    done = {j["id"] for j in jl_read(out / "judgments.jsonl")}
    todo = [p for p in pools if p["id"] not in done]
    texts = {}

    def run(p):
        q = qs[p["id"]]
        cands = []
        for i, c in enumerate(p["candidates"]):
            sid = resolve(engine, c)
            row = engine.db.one("SELECT text FROM sections WHERE id=?", (sid,)) if sid else None
            body = (row["text"] if row else "")[:700]
            head = f"{c['path'].split('/')[-1]}" + (f" > {c['heading']}" if c["heading"] else "")
            cands.append(f"### candidate id {i} ({head})\n{body}")
        texts[p["id"]] = len(cands)
        res = claude_cli.call(JUDGE_PROMPT.format(question=q["question"], candidates="\n\n".join(cands)),
                              J_SCHEMA, SYSTEM, JUDGE_MODEL)
        grades = {g["id"]: max(0, min(2, g["grade"])) for g in res["grades"]}
        return {"id": p["id"], "judge": JUDGE_MODEL,
                "grades": [{**c, "grade": grades.get(i, 0), "graded": i in grades}
                           for i, c in enumerate(p["candidates"])]}

    print(f"judge: {len(todo)} calls")
    with ThreadPoolExecutor(WORKERS) as pool, (out / "judgments.jsonl").open("a") as f:
        for i, row in enumerate(pool.map(run, todo)):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            if i % 25 == 0:
                print(f"  judged {i + 1}/{len(todo)}, {claude_cli.STATS}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("stage", choices=["all", "sample", "needs", "questions", "tier", "harden", "pool", "judge"])
    add_index_args(ap)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    engine = open_engine(args)
    stages = {"sample": stage_sample, "needs": stage_needs, "questions": stage_questions,
              "tier": stage_tier, "harden": stage_harden, "pool": stage_pool, "judge": stage_judge}
    for name, fn in stages.items():
        if args.stage in ("all", name):
            print(f"== {name}", flush=True)
            fn(engine, args.out)
    print("claude usage:", claude_cli.STATS)


if __name__ == "__main__":
    main()
