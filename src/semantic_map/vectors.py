"""Vector storage: one LanceDB table per build, keyed by section id.

Derived data: everything here can be rebuilt from SQLite. Below INDEX_MIN_ROWS searches are
exact (brute force); above it an IVF index is (re)built after large ingests.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path

import lancedb
import numpy as np
import pyarrow as pa

INDEX_MIN_ROWS = 50_000


class VectorStore:
    def __init__(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        # Several processes may share an index (one indexer, any number of readers): re-check
        # the table version at most every second instead of pinning the version first opened.
        self.db = lancedb.connect(str(path), read_consistency_interval=timedelta(seconds=1))
        self._lock = threading.Lock()  # serialise writers; LanceDB readers don't block

    @staticmethod
    def table_name(build_id: int) -> str:
        return f"build_{build_id}"

    def _table(self, build_id: int, dims: int | None = None):
        name = self.table_name(build_id)
        if name in self.db.list_tables().tables:
            return self.db.open_table(name)
        if dims is None:
            return None
        schema = pa.schema([("section_id", pa.int64()), ("source_id", pa.int64()),
                            ("vector", pa.list_(pa.float32(), dims))])
        return self.db.create_table(name, schema=schema)

    def add(self, build_id: int, section_ids: list[int], source_ids: list[int],
            vectors: np.ndarray) -> None:
        if not section_ids:
            return
        with self._lock:
            table = self._table(build_id, vectors.shape[1])
            table.add(pa.table({
                "section_id": pa.array(section_ids, pa.int64()),
                "source_id": pa.array(source_ids, pa.int64()),
                "vector": pa.FixedSizeListArray.from_arrays(
                    pa.array(vectors.astype(np.float32).ravel()), vectors.shape[1]),
            }))

    def delete_sources(self, build_id: int, source_ids: list[int]) -> None:
        table = self._table(build_id)
        if table is None or not source_ids:
            return
        with self._lock:
            for i in range(0, len(source_ids), 500):
                chunk = ",".join(str(int(s)) for s in source_ids[i:i + 500])
                table.delete(f"source_id IN ({chunk})")

    def search(self, build_id: int, vector: np.ndarray, k: int,
               where: str | None = None) -> list[tuple[int, int, float]]:
        """Return (section_id, source_id, cosine similarity) best first."""
        table = self._table(build_id)
        if table is None:
            return []
        q = table.search(vector.astype(np.float32)).distance_type("cosine").limit(k)
        if where:
            q = q.where(where, prefilter=True)
        rows = q.select(["section_id", "source_id", "_distance"]).to_list()
        return [(r["section_id"], r["source_id"], 1.0 - r["_distance"]) for r in rows]

    def vectors_for(self, build_id: int, where: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """All (section_ids, source_ids, vectors) matching a filter."""
        table = self._table(build_id)
        if table is None:
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 0), np.float32)
        t = table.search().where(where).select(["section_id", "source_id", "vector"]) \
            .limit(None).to_arrow()
        return (t["section_id"].to_numpy(), t["source_id"].to_numpy(),
                np.stack(t["vector"].to_numpy(zero_copy_only=False)).astype(np.float32)
                if t.num_rows else np.zeros((0, 0), np.float32))

    def all_vectors(self, build_id: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        table = self._table(build_id)
        if table is None:
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros((0, 0), np.float32)
        t = table.to_arrow()
        vecs = t["vector"].combine_chunks()
        dims = vecs.type.list_size
        return (t["section_id"].to_numpy(), t["source_id"].to_numpy(),
                vecs.values.to_numpy().reshape(-1, dims).astype(np.float32))

    def count(self, build_id: int) -> int:
        table = self._table(build_id)
        return table.count_rows() if table is not None else 0

    def maintain(self, build_id: int) -> None:
        """Compact after ingest; build an ANN index once the table is large."""
        table = self._table(build_id)
        if table is None:
            return
        with self._lock:
            # Compact fragments and drop old table versions (every append creates one; without
            # cleanup the index grew to 4x its data size). Keep 30 s for in-flight readers.
            table.optimize(cleanup_older_than=timedelta(seconds=30))
            n = table.count_rows()
            if n >= INDEX_MIN_ROWS:
                table.create_index(metric="cosine", vector_column_name="vector",
                                   index_type="IVF_HNSW_SQ", replace=True)

    def disk_bytes(self, build_id: int) -> int:
        path = Path(self.db.uri) / f"{self.table_name(build_id)}.lance"
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.exists() else 0

    def drop(self, build_id: int) -> None:
        name = self.table_name(build_id)
        if name in self.db.list_tables().tables:
            self.db.drop_table(name)
