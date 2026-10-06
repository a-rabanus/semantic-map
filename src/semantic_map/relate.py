"""Relations between files: computed at query time from section vectors.

- File vector = normalised mean of its section vectors.
- Similarity is measured after **mean-centring** (subtract the corpus mean vector): raw
  cosine between unrelated texts sits around 0.5-0.7 for most embedding models, which makes
  fixed thresholds meaningless and lets generic "hub" files look close to everything.
- A pair is a link when its centred similarity clears an adaptive threshold: a high
  percentile of random-pair similarities in this corpus ("margin over baseline").
- Reasons: the best-matching section pair and distinctive shared terms.
- Clusters for `overview` and the map: spherical k-means on centred file vectors, labelled
  by distinctive words from file names and headings.

The index is rebuilt lazily when sources change. It holds all vectors in memory - fine up
to a few hundred thousand sections; larger corpora will need a persisted file-vector table.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .engine import Engine
from .lang import GERMAN, WORD

log = logging.getLogger(__name__)

STOP = set("""a about above after again against all also am an and any are as at be because been before
being below between both but by can could did do does doing down during each few for from
further had has have having he her here hers him his how i if in into is it its itself just
me more most my no nor not now of off on once only or other our out over own same she should
so some such than that the their them then there these they this those through to too under
until up very was we were what when where which while who whom why will with would you your
new used use using one two may also many first well like based see however within known
often called introduction overview history references notes example examples displaystyle
mathbf mathrm textstyle frac null true false none self return import""".split()) | GERMAN  # noqa: SIM905 - a word block reads better than a list


def words(text: str) -> list[str]:
    """Content words for labels and shared terms (no stopwords, numbers or LaTeX debris)."""
    return [w for w in (m.lower() for m in WORD.findall(text))
            if w not in STOP and len(w) > 3 and not any(c.isdigit() for c in w)]


@dataclass
class RelationIndex:
    build_id: int
    version: int
    source_ids: np.ndarray        # (F,)
    file_vecs: np.ndarray         # (F, d) centred + normalised
    sec_ids: np.ndarray           # (S,)
    sec_sources: np.ndarray       # (S,)
    sec_vecs: np.ndarray          # (S, d) centred + normalised
    mean: np.ndarray              # (d,) section mean used for centring
    threshold: float              # link threshold on centred file similarity
    baseline: dict
    clusters: np.ndarray          # (F,) cluster id per file
    cluster_labels: list[str]
    row_of: dict[int, int]        # source_id -> row in file arrays
    hyperedges: list[dict]        # topics spanning files (see _hyperedges)
    file_edges: dict[int, list[int]]  # source_id -> hyperedge ids it belongs to


def _normalise(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def _kmeans(x: np.ndarray, k: int, iters: int = 25, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Spherical k-means (cosine) with k-means++ seeding. Returns (labels, centres)."""
    rng = np.random.default_rng(seed)
    x = x.astype(np.float32)
    n = len(x)
    centres = np.empty((k, x.shape[1]), np.float32)
    centres[0] = x[rng.integers(n)]
    dist = np.maximum(1 - x @ centres[0], 0)  # distance to the nearest chosen centre so far
    for j in range(1, k):
        p = dist ** 2
        centres[j] = x[rng.choice(n, p=p / p.sum())] if p.sum() > 0 else x[rng.integers(n)]
        dist = np.minimum(dist, np.maximum(1 - x @ centres[j], 0))
    labels = np.full(n, -1, dtype=np.int64)
    for _ in range(iters):
        new = np.argmax(x @ centres.T, axis=1)
        if np.array_equal(new, labels):
            break
        labels = new
        sums = np.zeros_like(centres)
        np.add.at(sums, labels, x)
        empty = ~sums.any(axis=1)
        centres = np.where(empty[:, None], centres, _normalise(sums))
    return labels, centres


class Relations:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._index: RelationIndex | None = None
        self._lock = threading.Lock()

    def index(self) -> RelationIndex | None:
        build = self.engine.active_build()
        version = self.engine.data_version
        idx = self._index
        if idx and idx.build_id == build["id"] and idx.version == version:
            return idx
        with self._lock:
            idx = self._index
            if idx and idx.build_id == build["id"] and idx.version == version:
                return idx
            self._index = self._build(build["id"], version)
            return self._index

    def _build(self, build_id: int, version: int) -> RelationIndex | None:
        t0 = time.perf_counter()
        sec_ids, sec_sources, vecs = self.engine.vectors.all_vectors(build_id)
        if len(sec_ids) < 2:
            return None
        mean = _normalise(vecs).mean(axis=0)
        sec_c = _normalise(_normalise(vecs) - mean)

        order = np.argsort(sec_sources, kind="stable")
        sec_ids, sec_sources, vecs, sec_c = sec_ids[order], sec_sources[order], vecs[order], sec_c[order]
        source_ids, starts = np.unique(sec_sources, return_index=True)
        sums = np.add.reduceat(_normalise(vecs), starts, axis=0)
        file_vecs = _normalise(_normalise(sums) - mean)

        rng = np.random.default_rng(0)
        f = len(source_ids)
        if f > 2:
            i, j = rng.integers(0, f, 20000), rng.integers(0, f, 20000)
            m = i != j
            rand = np.sum(file_vecs[i[m]] * file_vecs[j[m]], axis=1)
            threshold = float(np.percentile(rand, 97))
            baseline = {"random_mean": round(float(rand.mean()), 3),
                        "random_p97": round(threshold, 3)}
        else:
            threshold, baseline = 0.3, {}

        k = int(min(40, max(2, round(math.sqrt(f / 2))))) if f >= 6 else 1
        clusters = _kmeans(file_vecs, k)[0] if k > 1 else np.zeros(f, dtype=np.int64)
        labels = self._label_clusters(source_ids, clusters, k)
        hyperedges = self._hyperedges(sec_ids, sec_sources, sec_c)
        file_edges: dict[int, list[int]] = {}
        for h in hyperedges:
            for sid, _ in h["files"]:
                file_edges.setdefault(sid, []).append(h["id"])
        log.info("relation index: %d files, %d sections, %d clusters, %d hyperedges, "
                 "threshold %.3f (%.1fs)", f, len(sec_ids), k, len(hyperedges), threshold,
                 time.perf_counter() - t0)
        return RelationIndex(build_id, version, source_ids, file_vecs, sec_ids, sec_sources, sec_c,
                             mean, threshold, baseline, clusters, labels,
                             {int(s): r for r, s in enumerate(source_ids)}, hyperedges, file_edges)

    def _hyperedges(self, sec_ids: np.ndarray, sec_sources: np.ndarray, sec_c: np.ndarray) -> list[dict]:
        """Topics as hyperedges: tight groups of sections, each connecting the files they come from.

        Sections are clustered (spherical k-means on centred vectors, k ~ sqrt(sections)); a
        section counts as a member only if it sits close to its topic centre (above the 40th
        percentile of all section-to-centre similarities), so loosely attached sections don't
        drag unrelated files in. A topic becomes a hyperedge when its members span >= 2 files.
        Coherence = mean member similarity to the centre (higher = tighter topic).
        """
        n = len(sec_ids)
        if n < 8:
            return []
        k = int(min(400, max(8, round(math.sqrt(n)))))
        labels, centres = _kmeans(sec_c, k, seed=1)
        sim = np.sum(sec_c * centres[labels], axis=1)
        tau = float(np.percentile(sim, 40))
        raw = []
        for t in range(k):
            members = np.where((labels == t) & (sim >= tau))[0]
            if not len(members):
                continue
            files = Counter(int(s) for s in sec_sources[members])
            if len(files) < 2:
                continue
            raw.append((t, members, files, float(sim[members].mean())))
        texts = {r["id"]: r["text"] for r in self.engine.db.all(
            "SELECT id, substr(heading || ' ' || text, 1, 800) AS text FROM sections")}
        tf = []
        for _, members, _, _ in raw:
            c = Counter()
            for i in members:
                c.update(set(words(texts.get(int(sec_ids[i]), ""))))
            tf.append(c)
        df = Counter(w for c in tf for w in c)
        out = []
        for (t, members, files, coherence), counts in zip(raw, tf):
            top = sorted(counts, key=lambda w: counts[w] * math.log(1 + len(tf) / df[w]), reverse=True)[:4]
            out.append({"id": len(out), "label": ", ".join(top) or f"topic {t}",
                        "files": sorted(files.items(), key=lambda x: -x[1]),
                        "sections": len(members), "coherence": round(coherence, 3),
                        "section_ids": [int(sec_ids[i]) for i in members[np.argsort(-sim[members])][:20]]})
        return out

    def _label_clusters(self, source_ids: np.ndarray, clusters: np.ndarray, k: int) -> list[str]:
        """c-TF-IDF over file names and section headings."""
        heads: dict[int, list[str]] = {}
        for r in self.engine.db.all("SELECT s.source_id, s.heading, src.path FROM sections s "
                                    "JOIN sources src ON src.id = s.source_id"):
            heads.setdefault(r["source_id"], [Path(r["path"]).stem]).append(r["heading"])
        tf = [Counter() for _ in range(k)]
        for sid, c in zip(source_ids, clusters):
            text = " ".join(dict.fromkeys(heads.get(int(sid), [])))
            tf[c].update(set(words(text.replace("_", " "))))
        df = Counter(w for counts in tf for w in counts)
        labels = []
        for counts in tf:
            scored = sorted(counts, key=lambda w: counts[w] * math.log(1 + k / df[w]), reverse=True)
            labels.append(", ".join(scored[:4]) or "misc")
        return labels

    # ---- queries ---------------------------------------------------------------------------

    def scope_rows(self, idx: RelationIndex, scope: str | None) -> np.ndarray | None:
        """Rows of the files under a folder (absolute or project-relative), or None = all."""
        if not scope:
            return None
        from .search import scope_ids

        ids = scope_ids(self.engine, scope) or []
        return np.array(sorted(idx.row_of[i] for i in ids if i in idx.row_of), dtype=np.int64)

    def related(self, source_id: int, k: int = 10, scope: str | None = None) -> dict:
        """Files related to a file; `scope` limits candidates to files under a folder."""
        idx = self.index()
        manual = self.manual_links(source_id)
        if idx is None or source_id not in idx.row_of:
            return {"source_id": source_id, "related": [], "manual": manual, "threshold": None}
        row = idx.row_of[source_id]
        sims = idx.file_vecs @ idx.file_vecs[row]
        rows = self.scope_rows(idx, scope)
        if rows is not None:
            keep = np.zeros(len(sims), dtype=bool)
            keep[rows] = True
            sims[~keep] = -2
        sims[row] = -2
        top = [r for r in np.argsort(-sims)[: k * 2] if sims[r] > -2]
        mine = idx.sec_sources == source_id
        my_ids, my_vecs = idx.sec_ids[mine], idx.sec_vecs[mine]
        out = []
        for r in top:
            if len(out) >= k:
                break
            other = int(idx.source_ids[r])
            theirs = idx.sec_sources == other
            pair = my_vecs @ idx.sec_vecs[theirs].T
            a, b = np.unravel_index(int(np.argmax(pair)), pair.shape)
            out.append({"source_id": other, "similarity": round(float(sims[r]), 3),
                        "linked": bool(sims[r] >= idx.threshold),
                        "cluster": int(idx.clusters[r]),
                        "evidence": {"section": int(my_ids[a]), "other_section": int(idx.sec_ids[theirs][b]),
                                     "section_similarity": round(float(pair[a, b]), 3)}})
        self._describe(out)
        mine_edges = set(idx.file_edges.get(source_id, []))
        for item in out:
            shared = mine_edges & set(idx.file_edges.get(item["source_id"], []))
            item["shared_topics"] = [idx.hyperedges[h]["label"] for h in sorted(shared)][:3]
        return {"source_id": source_id, "related": out, "manual": manual,
                "topics": [{"id": h, "label": idx.hyperedges[h]["label"],
                            "files": len(idx.hyperedges[h]["files"])} for h in sorted(mine_edges)],
                "threshold": round(idx.threshold, 3), "baseline": idx.baseline}

    def _describe(self, items: list[dict]) -> None:
        """Attach paths, section locations and shared distinctive terms."""
        if not items:
            return
        ids = {i["evidence"]["section"] for i in items} | {i["evidence"]["other_section"] for i in items}
        marks = ",".join("?" * len(ids))
        secs = {r["id"]: r for r in self.engine.db.all(
            f"SELECT s.id, s.heading, s.start_line, s.end_line, s.text, src.path FROM sections s "
            f"JOIN sources src ON src.id = s.source_id WHERE s.id IN ({marks})", list(ids))}
        for item in items:
            a, b = secs.get(item["evidence"]["section"]), secs.get(item["evidence"]["other_section"])
            if not a or not b:
                continue
            item["path"] = b["path"]
            item["name"] = Path(b["path"]).name
            item["evidence"]["section_loc"] = f"L{a['start_line']}-{a['end_line']}"
            item["evidence"]["section_heading"] = a["heading"]
            item["evidence"]["other_loc"] = f"L{b['start_line']}-{b['end_line']}"
            item["evidence"]["other_heading"] = b["heading"]
            item["evidence"]["shared_terms"] = self.shared_terms(a["text"], b["text"])
            item["reason"] = self.reason(item)

    def shared_terms(self, a: str, b: str, n: int = 5) -> list[str]:
        common = set(words(a)) & set(words(b))
        if not common:
            return []
        db = self.engine.db
        total = db.scalar("SELECT COUNT(*) FROM sections") or 1
        scored = []
        for w in common:
            # FTS document frequency (porter-stemmed index; prefix query approximates the stem)
            try:
                df = db.scalar("SELECT COUNT(*) FROM sections_fts WHERE sections_fts MATCH ?",
                               (f'"{w}"',)) or 1
            except Exception:  # noqa: BLE001
                df = total
            scored.append((math.log(total / df), w))
        return [w for _, w in sorted(scored, reverse=True)[:n]]

    @staticmethod
    def reason(item: dict) -> str:
        e = item["evidence"]
        terms = ", ".join(e.get("shared_terms") or []) or "overall meaning"
        here = e.get("section_heading") or e.get("section_loc")
        there = e.get("other_heading") or e.get("other_loc")
        return f"both cover {terms}; closest: {here} ↔ {there} (sim {e['section_similarity']:.2f})"

    def manual_links(self, source_id: int) -> list[dict]:
        rows = self.engine.db.all(
            "SELECT l.id, l.note, l.created_at, CASE WHEN l.a_source=? THEN l.b_source ELSE l.a_source END "
            "AS other FROM links l WHERE l.a_source=? OR l.b_source=?", (source_id,) * 3)
        for r in rows:
            src = self.engine.db.one("SELECT path FROM sources WHERE id=?", (r["other"],))
            r["path"] = src["path"] if src else None
            r["name"] = Path(src["path"]).name if src else None
        return rows

    def link(self, a: int, b: int, note: str = "") -> dict:
        a, b = sorted((a, b))
        if a == b:
            raise ValueError("cannot link a file to itself")
        with self.engine.db.tx() as c:
            c.execute("INSERT INTO links(a_source, b_source, note, created_at) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT(a_source, b_source) DO UPDATE SET note=excluded.note",
                      (a, b, note, time.time()))
        return self.engine.db.one("SELECT * FROM links WHERE a_source=? AND b_source=?", (a, b))

    def unlink(self, link_id: int) -> bool:
        with self.engine.db.tx() as c:
            return bool(c.execute("DELETE FROM links WHERE id=?", (link_id,)).rowcount)

    def map(self, k: int = 5, max_nodes: int = 5000, scope: str | None = None) -> dict:
        """Nodes = files, edges = each file's top-k neighbours above the link threshold.
        `scope` keeps only files under a folder (edges among them)."""
        idx = self.index()
        if idx is None:
            return {"nodes": [], "edges": [], "clusters": [], "threshold": None}
        rows = self.scope_rows(idx, scope)
        if rows is None:
            rows = np.arange(len(idx.source_ids))
        total = len(rows)
        rows = rows[:max_nodes]
        f = len(rows)
        vecs = idx.file_vecs[rows]
        meta = {r["id"]: r for r in self.engine.db.all(
            "SELECT id, path, kind, size, n_sections, root_id FROM sources")}
        edges: dict[tuple[int, int], float] = {}
        for start in range(0, f if f > 1 else 0, 1024):
            block = vecs[start:start + 1024] @ vecs.T
            for i, row in enumerate(block):
                gi = start + i
                row[gi] = -1
                for j in np.argpartition(-row, min(k, f - 1))[:k]:
                    if row[j] >= idx.threshold:
                        key = (min(gi, int(j)), max(gi, int(j)))
                        edges[key] = float(row[j])
        nodes = []
        for r in rows:
            sid = int(idx.source_ids[r])
            m = meta.get(sid)
            if m:
                nodes.append({"id": sid, "name": Path(m["path"]).name, "path": m["path"], "kind": m["kind"],
                              "size": m["size"], "sections": m["n_sections"], "root": m["root_id"],
                              "cluster": int(idx.clusters[r])})
        shown = {int(idx.source_ids[r]) for r in rows}
        manual = [{"source": r["a_source"], "target": r["b_source"], "note": r["note"]}
                  for r in self.engine.db.all("SELECT a_source, b_source, note FROM links")
                  if r["a_source"] in shown and r["b_source"] in shown]
        counts = Counter(int(c) for c in idx.clusters[rows])
        return {
            "nodes": nodes,
            "edges": [{"source": int(idx.source_ids[rows[a]]), "target": int(idx.source_ids[rows[b]]),
                       "weight": round(w, 3)} for (a, b), w in edges.items()],
            "manual": manual,
            "clusters": [{"id": c, "label": idx.cluster_labels[c], "size": counts.get(c, 0)}
                         for c in range(len(idx.cluster_labels))],
            "threshold": round(idx.threshold, 3), "baseline": idx.baseline,
            "truncated": total > max_nodes, "scope": scope,
        }

    def hypergraph(self, max_files_per_edge: int = 60, k_dyads: int = 3,
                   scope: str | None = None) -> dict:
        """Files as nodes, topics as hyperedges (n-ary), plus strong pairwise links (dyads).
        `scope`: only files under a folder; topics keep their members there (>= 2 files)."""
        idx = self.index()
        if idx is None:
            return {"nodes": [], "hyperedges": [], "dyads": [], "manual": []}
        pairwise = self.map(k=k_dyads, scope=scope)
        shown = {n["id"] for n in pairwise["nodes"]}
        edges = []
        for h in idx.hyperedges:
            files = [(sid, n) for sid, n in h["files"] if sid in shown]
            if len(files) < 2:
                continue
            edges.append({"id": h["id"], "label": h["label"], "coherence": h["coherence"],
                          "sections": h["sections"], "order": len(files),
                          "members": [sid for sid, _ in files[:max_files_per_edge]],
                          "weights": [n for _, n in files[:max_files_per_edge]],
                          "truncated": len(files) > max_files_per_edge})
        topics_of: dict[int, int] = Counter(sid for e in edges for sid in e["members"])
        for node in pairwise["nodes"]:
            node["topics"] = topics_of.get(node["id"], 0)
        return {"nodes": pairwise["nodes"], "hyperedges": edges, "dyads": pairwise["edges"],
                "manual": pairwise["manual"], "threshold": pairwise["threshold"],
                "baseline": pairwise["baseline"], "scope": scope}

    def topic(self, topic_id: int) -> dict | None:
        idx = self.index()
        if idx is None or not 0 <= topic_id < len(idx.hyperedges):
            return None
        h = idx.hyperedges[topic_id]
        paths = {r["id"]: r["path"] for r in self.engine.db.all("SELECT id, path FROM sources")}
        marks = ",".join("?" * len(h["section_ids"]))
        secs = self.engine.db.all(
            f"SELECT s.id, s.source_id, s.heading, s.start_line, s.end_line, substr(s.text, 1, 240) "
            f"AS preview FROM sections s WHERE s.id IN ({marks})", h["section_ids"]) if marks else []
        order = {sid: i for i, sid in enumerate(h["section_ids"])}
        secs.sort(key=lambda r: order[r["id"]])
        return {"id": h["id"], "label": h["label"], "coherence": h["coherence"], "sections": h["sections"],
                "files": [{"source_id": sid, "path": paths.get(sid), "sections": n} for sid, n in h["files"]],
                "examples": secs}

    def overview(self, files_per_cluster: int = 6, scope: str | None = None) -> dict:
        """Clusters (topics) with their most central files - a compact map for agents.

        With `scope` (a folder), clusters are recomputed over the files under it, and topics
        keep only their members there (dropped below 2 files)."""
        idx = self.index()
        if idx is None:
            return {"clusters": [], "topics": [], "files": 0, "scope": scope}
        paths = {r["id"]: r["path"] for r in self.engine.db.all("SELECT id, path FROM sources")}
        rows = self.scope_rows(idx, scope)
        if rows is None:
            rows, clusters, labels = np.arange(len(idx.source_ids)), idx.clusters, idx.cluster_labels
        else:
            f = len(rows)
            k = int(min(40, max(2, round(math.sqrt(f / 2))))) if f >= 6 else 1
            local = _kmeans(idx.file_vecs[rows], k)[0] if k > 1 else np.zeros(f, dtype=np.int64)
            labels = self._label_clusters(idx.source_ids[rows], local, k)
            clusters = np.full(len(idx.source_ids), -1, dtype=np.int64)
            clusters[rows] = local
        out = []
        for c, label in enumerate(labels):
            members = np.where(clusters == c)[0]
            if not len(members):
                continue
            centre = _normalise(idx.file_vecs[members].sum(axis=0))
            central = members[np.argsort(-(idx.file_vecs[members] @ centre))][:files_per_cluster]
            out.append({"cluster": c, "label": label, "files": len(members),
                        "examples": [paths.get(int(idx.source_ids[r])) for r in central]})
        out.sort(key=lambda x: -x["files"])
        inside = {int(idx.source_ids[r]) for r in rows}
        topics = []
        for h in idx.hyperedges:
            files = [sid for sid, _ in h["files"] if sid in inside]
            if len(files) >= 2:
                topics.append((h["coherence"] * math.log(1 + len(files)), h, files))
        topics.sort(key=lambda t: -t[0])
        return {"clusters": out, "files": len(rows), "scope": scope,
                "topics": [{"id": h["id"], "label": h["label"], "files": len(files),
                            "coherence": h["coherence"],
                            "examples": [paths.get(sid) for sid in files[:4]]}
                           for _, h, files in topics[:25]]}
