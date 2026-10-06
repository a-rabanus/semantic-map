"""Benchmark embedding throughput across runtimes and models on a fixed corpus.

Usage:
    python scripts/bench_embed.py CORPUS.jsonl OUT_DIR [--only NAME ...] [--limit N]

Runs each configuration in CONFIGS over the corpus and records wall time, tokens/s,
sections/s, peak GPU memory and GPU utilisation (sampled with nvidia-smi). Embeddings are
saved per configuration so runtimes can be compared for agreement afterwards
(`--analyse-only` re-runs just the comparison).
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import numpy as np

OLLAMA = "http://127.0.0.1:11434"

MODELS = {
    # name: (ollama tag, HF id, document prefix, num_ctx, HF kwargs)
    "nomic": ("nomic-embed-text", "nomic-ai/nomic-embed-text-v1.5", "search_document: ", 2048,
              {"trust_remote_code": True}),
    "qwen3-0.6b": ("qwen3-embedding:0.6b", "Qwen/Qwen3-Embedding-0.6B", "", 8192,
                   {"tokenizer_kwargs": {"padding_side": "left"}}),
    "qwen3-4b": ("qwen3-embedding:4b", "Qwen/Qwen3-Embedding-4B", "", 8192,
                 {"tokenizer_kwargs": {"padding_side": "left"}}),
    # HF weights are gated; Ollama only. Tokens counted by Ollama.
    "embeddinggemma": ("embeddinggemma", None, "title: none | text: ", 2048, {}),
}


@dataclass
class Config:
    name: str
    model: str
    runtime: str  # "ollama" | "st"
    batch: int
    concurrency: int = 1
    device: str = "cuda"
    limit: int | None = None  # cap sections (for slow configs)
    extra: dict = field(default_factory=dict)


CONFIGS = [
    Config("ollama-nomic-b1", "nomic", "ollama", 1, limit=500),
    Config("ollama-nomic-b32", "nomic", "ollama", 32),
    Config("ollama-nomic-b128", "nomic", "ollama", 128),
    Config("ollama-nomic-b32-c4", "nomic", "ollama", 32, concurrency=4),
    Config("ollama-qwen3-b32", "qwen3-0.6b", "ollama", 32),
    Config("ollama-qwen3-b32-c4", "qwen3-0.6b", "ollama", 32, concurrency=4),
    Config("ollama-qwen3_4b-b32", "qwen3-4b", "ollama", 32, limit=1500),
    Config("ollama-gemma-b32", "embeddinggemma", "ollama", 32),
    Config("st-nomic-fp16-b32", "nomic", "st", 32),
    Config("st-nomic-fp16-b128", "nomic", "st", 128),
    Config("st-qwen3-fp16-b32", "qwen3-0.6b", "st", 32),
    Config("st-qwen3-fp16-b64", "qwen3-0.6b", "st", 64),
    Config("st-nomic-cpu-b32", "nomic", "st", 32, device="cpu", limit=300),
    Config("st-nomic-fp16-b64-len1024", "nomic", "st", 64, extra={"max_seq": 1024}),
    Config("st-qwen3-fp16-b16-len1024", "qwen3-0.6b", "st", 16, extra={"max_seq": 1024}),
    Config("st-qwen3-fp16-b32-len1024", "qwen3-0.6b", "st", 32, extra={"max_seq": 1024}),
]


class GpuSampler:
    """Samples GPU memory and utilisation every 200 ms with nvidia-smi."""

    def __init__(self) -> None:
        self.samples: list[tuple[int, int]] = []
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self):
        self._proc = subprocess.Popen(
            ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu",
             "--format=csv,noheader,nounits", "-lms", "200"],
            stdout=subprocess.PIPE, text=True)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        return self

    def _read(self) -> None:
        for line in self._proc.stdout:
            try:
                mem, util = (int(x) for x in line.strip().split(","))
                self.samples.append((mem, util))
            except ValueError:
                pass

    def __exit__(self, *exc) -> None:
        self._proc.terminate()
        self._proc.wait()

    def summary(self) -> dict:
        if not self.samples:
            return {}
        mem = [m for m, _ in self.samples]
        util = [u for _, u in self.samples]
        return {"gpu_mem_peak_mib": max(mem), "gpu_mem_start_mib": mem[0],
                "gpu_util_mean": round(float(np.mean(util)), 1)}


def ollama_unload_all() -> None:
    ps = httpx.get(f"{OLLAMA}/api/ps").json().get("models", [])
    for m in ps:
        httpx.post(f"{OLLAMA}/api/generate", json={"model": m["name"], "keep_alive": 0}, timeout=60)
    time.sleep(1)


def ollama_processor(tag: str) -> str:
    out = subprocess.run(["ollama", "ps"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith(tag):
            return line
    return ""


def run_ollama(cfg: Config, texts: list[str]) -> tuple[np.ndarray, dict]:
    tag, _, _, num_ctx, _ = MODELS[cfg.model]
    client = httpx.Client(timeout=600)
    ollama_unload_all()

    def embed(batch: list[str]) -> tuple[list, int]:
        r = client.post(f"{OLLAMA}/api/embed", json={
            "model": tag, "input": batch, "truncate": False,
            "options": {"num_ctx": num_ctx}, "keep_alive": "10m"})
        r.raise_for_status()
        body = r.json()
        return body["embeddings"], body.get("prompt_eval_count", 0)

    t0 = time.perf_counter()
    embed(["warm up"])
    load_s = time.perf_counter() - t0
    processor = ollama_processor(tag)

    batches = [texts[i:i + cfg.batch] for i in range(0, len(texts), cfg.batch)]
    t0 = time.perf_counter()
    with ThreadPoolExecutor(cfg.concurrency) as pool:
        results = list(pool.map(embed, batches))
    wall = time.perf_counter() - t0
    vecs = np.array([v for embs, _ in results for v in embs], dtype=np.float32)
    return vecs, {"load_s": round(load_s, 2), "wall_s": wall,
                  "ollama_prompt_tokens": sum(n for _, n in results),
                  "ollama_ps": processor}


def run_st(cfg: Config, texts: list[str]) -> tuple[np.ndarray, dict]:
    import torch
    from sentence_transformers import SentenceTransformer

    _, hf_id, _, num_ctx, kwargs = MODELS[cfg.model]
    ollama_unload_all()  # free VRAM held by Ollama
    t0 = time.perf_counter()
    model_kwargs = {"torch_dtype": torch.float16} if cfg.device == "cuda" else {}
    model = SentenceTransformer(hf_id, device=cfg.device, model_kwargs=model_kwargs, **kwargs)
    # Batches pad to their longest input: cap length so long code sections can't exhaust VRAM.
    model.max_seq_length = cfg.extra.get("max_seq", min(num_ctx, 2048))
    model.encode(["warm up"])
    load_s = time.perf_counter() - t0
    if cfg.device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    vecs = model.encode(texts, batch_size=cfg.batch, convert_to_numpy=True,
                        normalize_embeddings=False)
    wall = time.perf_counter() - t0
    extra = {"load_s": round(load_s, 2), "wall_s": wall}
    if cfg.device == "cuda":
        extra["torch_peak_alloc_mib"] = round(torch.cuda.max_memory_allocated() / 2**20)
    del model
    if cfg.device == "cuda":
        torch.cuda.empty_cache()
    return vecs.astype(np.float32), extra


def token_counts(model: str, texts: list[str]) -> list[int]:
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(MODELS[model][1], trust_remote_code=True)
    return [len(ids) for ids in tok(texts, add_special_tokens=True)["input_ids"]]


def normalise(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def knn(v: np.ndarray, k: int = 10) -> np.ndarray:
    v = normalise(v)
    sims = v @ v.T
    np.fill_diagonal(sims, -1)
    return np.argsort(-sims, axis=1)[:, :k]


def largest(arrays) -> np.ndarray | None:
    return max(arrays, key=len, default=None)


def analyse(out: Path, rng: np.random.Generator) -> dict:
    """Agreement between runtimes for the same model, and similarity baselines per model."""
    rows = [json.loads(line) for line in (out / "results.jsonl").open()]
    rows = [r for r in rows if "error" not in r and (out / f"vecs-{r['config']}.npy").exists()]
    report: dict = {"agreement": {}, "baseline": {}}
    for model in MODELS:
        def pick(runtime: str) -> np.ndarray | None:
            return largest(np.load(out / f"vecs-{r['config']}.npy") for r in rows
                           if r["model"] == model and r["runtime"] == runtime and r["device"] == "cuda")  # noqa: B023 - called within this iteration
        o, s = pick("ollama"), pick("st")
        if o is not None and s is not None:
            n = min(len(o), len(s))
            cos = np.sum(normalise(o[:n]) * normalise(s[:n]), axis=1)
            ko, ks = knn(o[:n]), knn(s[:n])
            overlap = np.mean([len(set(a) & set(b)) / 10 for a, b in zip(ko, ks)])
            report["agreement"][model] = {
                "n": n, "cos_mean": round(float(cos.mean()), 4), "cos_min": round(float(cos.min()), 4),
                "top10_neighbour_overlap": round(float(overlap), 3)}
        v = s if s is not None else o
        if v is None:
            continue
        v = normalise(v)
        i, j = rng.integers(0, len(v), 20000), rng.integers(0, len(v), 20000)
        mask = i != j
        raw = np.sum(v[i] * v[j], axis=1)[mask]
        c = normalise(v - v.mean(axis=0))
        centred = np.sum(c[i] * c[j], axis=1)[mask]
        nn = np.sort(v @ v.T, axis=1)[:, -2]  # nearest non-self neighbour
        report["baseline"][model] = {
            "random_pair_cos_mean": round(float(raw.mean()), 3),
            "random_pair_cos_p95": round(float(np.percentile(raw, 95)), 3),
            "centred_random_pair_cos_mean": round(float(centred.mean()), 3),
            "centred_random_pair_cos_p95": round(float(np.percentile(centred, 95)), 3),
            "nearest_neighbour_cos_median": round(float(np.median(nn)), 3)}
    return report


def environment() -> dict:
    def sh(*cmd: str) -> str:
        return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()

    env = {"platform": platform.platform(), "python": platform.python_version(),
           "ollama": sh("ollama", "--version"),
           "gpu": sh("nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"),
           "cpu_threads": sh("nproc")}
    try:
        import sentence_transformers
        import torch
        import transformers
        env.update(torch=torch.__version__, torch_cuda=torch.version.cuda,
                   sentence_transformers=sentence_transformers.__version__,
                   transformers=transformers.__version__)
    except ImportError:
        pass
    return env


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--only", nargs="*", help="config names to run")
    ap.add_argument("--limit", type=int, help="cap sections for every config")
    ap.add_argument("--analyse-only", action="store_true")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    records = [json.loads(line) for line in args.corpus.open()]
    np.random.default_rng(0).shuffle(records)
    if args.limit:
        records = records[: args.limit]
    (args.out / "environment.json").write_text(json.dumps(environment(), indent=2))
    (args.out / "order.json").write_text(json.dumps([r["id"] for r in records]))

    if not args.analyse_only:
        tokens: dict[str, list[int]] = {}
        for cfg in CONFIGS:
            if args.only and cfg.name not in args.only:
                continue
            prefix = MODELS[cfg.model][2]
            recs = records[: cfg.limit] if cfg.limit else records
            texts = [prefix + r["text"] for r in recs]
            if cfg.model not in tokens and MODELS[cfg.model][1]:
                tokens[cfg.model] = token_counts(cfg.model, [prefix + r["text"] for r in records])
            n_tok = sum(tokens.get(cfg.model, [])[: len(texts)])
            print(f"== {cfg.name}: {len(texts)} sections", flush=True)
            try:
                with GpuSampler() as gpu:
                    runner = run_ollama if cfg.runtime == "ollama" else run_st
                    vecs, extra = runner(cfg, texts)
            except Exception as e:  # record failures, keep going
                row = {"config": cfg.name, "error": repr(e)}
                print("   FAILED:", e, flush=True)
            else:
                np.save(args.out / f"vecs-{cfg.name}.npy", vecs)
                wall = extra.pop("wall_s")
                n_tok = n_tok or extra.get("ollama_prompt_tokens", 0)
                row = {"config": cfg.name, "model": cfg.model, "runtime": cfg.runtime,
                       "device": cfg.device, "batch": cfg.batch, "concurrency": cfg.concurrency,
                       "sections": len(texts), "tokens": n_tok, "dim": int(vecs.shape[1]),
                       "wall_s": round(wall, 2), "tokens_per_s": round(n_tok / wall),
                       "sections_per_s": round(len(texts) / wall, 1),
                       **extra, **gpu.summary()}
                print("  ", {k: row[k] for k in ("wall_s", "tokens_per_s", "sections_per_s")},
                      gpu.summary(), flush=True)
            with (args.out / "results.jsonl").open("a") as f:
                f.write(json.dumps(row) + "\n")

    report = analyse(args.out, np.random.default_rng(0))
    (args.out / "analysis.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
