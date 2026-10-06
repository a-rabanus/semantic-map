"""Generate retrieval eval questions from corpus sections with a local LLM (Ollama).

Usage:
    python scripts/make_eval_questions.py CORPUS.jsonl OUT.jsonl [--n 150] [--path-filter wikipedia]
        [--model qwen3.5:9b]

For each sampled section the model writes one question that the section answers, phrased
in its own words (no copied distinctive phrases, no article title), so retrieval is tested
on meaning rather than wording. Output lines:
    {"qid", "question", "section_id", "path", "model"}
Sections the model judges unanswerable (boilerplate, lists) are skipped and counted.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import httpx

OLLAMA = "http://127.0.0.1:11434"

PROMPT = """You write test questions for a search engine.

Read the passage below. Write ONE question that a curious person might type into a search
box, which this passage answers well.

Rules:
- Paraphrase. Do not copy distinctive phrases or rare terms from the passage when a
  plain-language description works; never use the article's title.
- The question must be answerable from this passage alone and specific enough that the
  passage is clearly a good answer.
- If the passage is boilerplate, a bare list, code, or has no substantive content, set
  "usable" to false.

Passage (from "{title}"):
\"\"\"
{text}
\"\"\"
"""

SCHEMA = {
    "type": "object",
    "properties": {"usable": {"type": "boolean"}, "question": {"type": "string"}},
    "required": ["usable", "question"],
}


def title_of(path: str) -> str:
    return Path(path).stem


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=150)
    ap.add_argument("--path-filter", default="wikipedia")
    ap.add_argument("--min-chars", type=int, default=800)
    ap.add_argument("--model", default="qwen3.5:9b")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    recs = [json.loads(line) for line in args.corpus.open()]
    pool = [r for r in recs if args.path_filter in r["path"] and r["kind"] == "prose"
            and len(r["text"]) >= args.min_chars and not r["text"].lstrip().startswith("---")]
    rng = random.Random(args.seed)
    rng.shuffle(pool)
    # At most one question per article, so file-level recall isn't dominated by long articles.
    seen_paths: set[str] = set()
    sample = []
    for r in pool:
        if r["path"] not in seen_paths:
            seen_paths.add(r["path"])
            sample.append(r)

    client = httpx.Client(timeout=300)
    written = skipped = failed = 0
    t0 = time.perf_counter()
    with args.out.open("w") as f:
        for r in sample:
            if written >= args.n:
                break
            try:
                resp = client.post(f"{OLLAMA}/api/chat", json={
                    "model": args.model, "stream": False, "think": False, "format": SCHEMA,
                    "options": {"num_ctx": 4096, "temperature": 0.3, "seed": args.seed},
                    "messages": [{"role": "user", "content": PROMPT.format(
                        title=title_of(r["path"]), text=r["text"][:3000])}],
                })
                resp.raise_for_status()
                out = json.loads(resp.json()["message"]["content"])
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("failed:", r["id"], repr(e)[:120], flush=True)
                continue
            if not out.get("usable") or len(out.get("question", "")) < 15:
                skipped += 1
                continue
            f.write(json.dumps({"qid": written, "question": out["question"].strip(),
                                "section_id": r["id"], "path": r["path"],
                                "model": args.model}) + "\n")
            written += 1
            if written % 25 == 0:
                print(f"{written} questions, {time.perf_counter() - t0:.0f}s", flush=True)
    print(f"done: {written} questions, {skipped} skipped as unusable, {failed} failed, "
          f"{time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
