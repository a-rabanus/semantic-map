"""Embedding backends behind one small interface.

Models need different input prefixes for documents and queries; `profile_for` knows the
common ones. Vectors are always returned L2-normalised, optionally truncated to fewer
dimensions (Matryoshka-trained models keep most of their quality when truncated).
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import httpx
import numpy as np

from .config import Settings


@dataclass(frozen=True)
class Profile:
    doc_prefix: str = ""
    query_prefix: str = ""
    num_ctx: int = 2048


QWEN_QUERY = ("Instruct: Given a web search query, retrieve relevant passages that answer "
              "the query\nQuery: ")
PROFILES = {
    "nomic-embed-text": Profile("search_document: ", "search_query: ", 2048),
    "qwen3-embedding": Profile("", QWEN_QUERY, 8192),
    "embeddinggemma": Profile("title: none | text: ", "task: search result | query: ", 2048),
}


def profile_for(model: str) -> Profile:
    base = model.split("/")[-1].split(":")[0].lower()
    for name, profile in PROFILES.items():
        if base.startswith(name):
            return profile
    return Profile()


class Backend(Protocol):
    def embed(self, texts: list[str], num_ctx: int) -> np.ndarray: ...


class OllamaBackend:
    def __init__(self, url: str, model: str) -> None:
        self.url, self.model = url.rstrip("/"), model
        self.client = httpx.Client(timeout=600)

    def embed(self, texts: list[str], num_ctx: int) -> np.ndarray:
        # truncate=True: Ollama cuts inputs longer than num_ctx instead of failing the batch.
        r = self.client.post(f"{self.url}/api/embed", json={
            "model": self.model, "input": texts, "truncate": True,
            "options": {"num_ctx": num_ctx}, "keep_alive": "10m"})
        r.raise_for_status()
        return np.asarray(r.json()["embeddings"], dtype=np.float32)


class OpenAIBackend:
    def __init__(self, base_url: str, model: str, api_key: str = "") -> None:
        self.url, self.model = base_url.rstrip("/"), model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(timeout=600, headers=headers)

    def embed(self, texts: list[str], num_ctx: int) -> np.ndarray:
        r = self.client.post(f"{self.url}/embeddings", json={"model": self.model, "input": texts})
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        return np.asarray([d["embedding"] for d in data], dtype=np.float32)


class Embedder:
    def __init__(self, backend: str, model: str, dims: int, settings: Settings) -> None:
        self.model = model
        self.profile = profile_for(model)
        if backend == "ollama":
            self.backend: Backend = OllamaBackend(settings.ollama_url, model)
        elif backend == "openai":
            self.backend = OpenAIBackend(settings.openai_base_url, model, settings.openai_api_key)
        else:
            raise ValueError(f"unknown embed backend {backend!r}")
        self.batch = settings.embed_batch
        self._model_dims = 0
        self.dims = dims
        self._query_cache: OrderedDict[str, np.ndarray] = OrderedDict()  # agents repeat queries

    @property
    def model_dims(self) -> int:
        """Probe the model's native dimension once (never trust configuration for this)."""
        if not self._model_dims:
            self._model_dims = int(self.backend.embed(["dimension probe"], self.profile.num_ctx).shape[1])
        return self._model_dims

    @property
    def out_dims(self) -> int:
        return min(self.dims, self.model_dims) if self.dims else self.model_dims

    def _finish(self, v: np.ndarray) -> np.ndarray:
        v = v[:, : self.out_dims]
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

    def embed_documents(self, texts: list[str],
                        before_batch: Callable[[], None] | None = None) -> np.ndarray:
        """Embed in small batches; `before_batch` lets the caller yield to queries in between."""
        out = []
        for i in range(0, len(texts), self.batch):
            if before_batch:
                before_batch()
            out.append(self.backend.embed([self.profile.doc_prefix + t for t in texts[i:i + self.batch]],
                                          self.profile.num_ctx))
        return self._finish(np.concatenate(out)) if out else np.zeros((0, self.out_dims), np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        if (hit := self._query_cache.get(text)) is not None:
            self._query_cache.move_to_end(text)
            return hit
        vec = self._finish(self.backend.embed([self.profile.query_prefix + text],
                                              self.profile.num_ctx))[0]
        self._query_cache[text] = vec
        if len(self._query_cache) > 512:
            self._query_cache.popitem(last=False)
        return vec
