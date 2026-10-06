"""The engine: owns storage and models, ingests files, and answers queries.

One Engine lives inside the service process. Ingestion runs on the job worker thread;
queries run on request threads and only read.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import Settings
from .db import Database, now
from .embed import Embedder
from .extract import classify, extract
from .jobs import EventBus, JobRunner, Progress
from .scan import scan
from .split import split
from .vectors import VectorStore

log = logging.getLogger(__name__)
FLUSH_SECTIONS = 256


@dataclass
class _Pending:
    """Sections waiting to be embedded, grouped by source so a source is marked indexed
    only once all its sections are stored."""
    sources: list[tuple[int, str, list[tuple[int, str]]]] = field(default_factory=list)
    n: int = 0
    context: str = "file"  # the build's embedding context mode

    def add(self, source_id: int, sha: str, items: list[tuple[int, str]]) -> None:
        self.sources.append((source_id, sha, items))
        self.n += len(items)


class Engine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(settings.db_path)
        self.vectors = VectorStore(settings.vector_dir)
        self.events = EventBus()
        self.jobs = JobRunner(self.db, self.events)
        self.jobs.register("scan", self._job_scan)
        self.jobs.register("index_build", self._job_index_build)
        self.jobs.register("eval", self._job_eval)
        self.jobs.on_finish = self.changed
        self.watcher = None  # set when this process becomes the indexer and settings.watch is on
        self.role = "reader"  # "indexer" once this process holds the project's indexer lock
        self.startup_job: int | None = None
        self._lock = None
        self._stopped = threading.Event()
        if settings.project is not None:
            self._ensure_project_root()
        self._embedders: dict[int, Embedder] = {}
        self._embedder_lock = threading.Lock()
        # Ingest yields to queries: the model server embeds one request at a time, so a query
        # behind a batch of documents would wait. Queries mark themselves in flight; the
        # worker waits (bounded) for them before each batch.
        self._queries = 0
        self._queries_lock = threading.Lock()
        self._no_queries = threading.Event()
        self._no_queries.set()

    def start(self) -> None:
        """Become the indexer (jobs + watcher) if no other process is; otherwise serve queries
        and retry every 10 s, taking over when the current indexer exits."""
        from .project import IndexerLock

        self._lock = IndexerLock(self.settings)
        if not self._become_indexer():
            log.info("another process indexes %s; serving queries only", self.settings.data_dir)
            threading.Thread(target=self._wait_for_lock, name="indexer-lock", daemon=True).start()

    def _become_indexer(self) -> bool:
        if not self._lock.acquire():
            return False
        self.role = "indexer"
        self.jobs.start()
        if self.settings.watch:
            from .watch import Watcher
            self.watcher = Watcher(self)
            self.watcher.start()
        elif self.settings.project is not None:  # no watcher: still catch up once on start
            self.startup_job = self.request_scan(self._project_root_id(), trigger="startup")
        log.info("indexing %s", self.settings.project or self.settings.data_dir)
        return True

    def _wait_for_lock(self) -> None:
        while not self._stopped.wait(10):
            if self._become_indexer():
                return

    def stop(self) -> None:
        self._stopped.set()
        if self.watcher:
            self.watcher.stop()
        if self._lock:
            self._lock.release()

    @property
    def data_version(self) -> int:
        """Bumped whenever sources change - shared through the database, so caches in every
        process sharing this index notice changes made by the indexer process."""
        return int(self.db.scalar("SELECT value FROM meta WHERE key='data_version'") or 0)

    def changed(self) -> None:
        with self.db.tx() as c:
            c.execute("INSERT INTO meta(key, value) VALUES ('data_version', '1') ON CONFLICT(key) "
                      "DO UPDATE SET value = CAST(value AS INTEGER) + 1")
        self.events.publish({"type": "sources_changed"})

    # ---- project mode --------------------------------------------------------------------------

    def _ensure_project_root(self) -> None:
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO roots(path, added_at) VALUES (?, ?)",
                      (str(self.settings.project), now()))

    def _project_root_id(self) -> int:
        return self.db.scalar("SELECT id FROM roots WHERE path=?", (str(self.settings.project),))

    def inside_project(self, path: Path) -> bool:
        project = self.settings.project
        return project is None or path == project or project in path.parents

    # ---- builds -------------------------------------------------------------------------

    def builds(self) -> list[dict]:
        return self.db.all("SELECT * FROM builds ORDER BY id")

    def active_build(self) -> dict:
        build = self.db.one("SELECT * FROM builds WHERE active=1")
        if build is None:
            build = self.create_build("default", self.settings.embed_backend,
                                      self.settings.embed_model, self.settings.embed_dims,
                                      activate=True)
        return build

    def create_build(self, name: str, backend: str, model: str, dims: int,
                     activate: bool = False, context: str = "file") -> dict:
        if context not in ("file", "path"):
            raise ValueError("context must be 'file' or 'path'")
        probe = Embedder(backend, model, dims, self.settings)
        model_dims = probe.model_dims  # fails loudly if the model is unreachable
        with self.db.tx() as c:
            if activate:
                c.execute("UPDATE builds SET active=0")
            build_id = c.execute(
                "INSERT INTO builds(name, embed_backend, embed_model, dims, model_dims, active, "
                "created_at, context) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (name, backend, model, probe.out_dims, model_dims, int(activate), now(),
                 context)).lastrowid
        return self.db.one("SELECT * FROM builds WHERE id=?", (build_id,))

    def update_metrics(self, build_id: int, **values) -> None:
        with self.db.tx() as c:
            row = c.execute("SELECT metrics FROM builds WHERE id=?", (build_id,)).fetchone()
            metrics = json.loads(row["metrics"]) if row and row["metrics"] else {}
            metrics.update(values)
            c.execute("UPDATE builds SET metrics=? WHERE id=?", (json.dumps(metrics), build_id))

    def activate_build(self, build_id: int) -> None:
        with self.db.tx() as c:
            if not c.execute("SELECT 1 FROM builds WHERE id=?", (build_id,)).fetchone():
                raise KeyError(build_id)
            c.execute("UPDATE builds SET active = (id = ?)", (build_id,))
        self.changed()

    def delete_build(self, build_id: int) -> None:
        b = self.db.one("SELECT * FROM builds WHERE id=?", (build_id,))
        if b is None:
            raise KeyError(build_id)
        if b["active"]:
            raise ValueError("cannot delete the active build - activate another first")
        with self.db.tx() as c:
            c.execute("DELETE FROM builds WHERE id=?", (build_id,))
        self.vectors.drop(build_id)
        self._embedders.pop(build_id, None)

    def build_coverage(self, build_id: int) -> dict:
        total = self.db.scalar("SELECT COUNT(*) FROM sources")
        done = self.db.scalar(
            "SELECT COUNT(*) FROM build_sources b JOIN sources s ON s.id=b.source_id "
            "WHERE b.build_id=? AND b.sha256=s.sha256", (build_id,))
        return {"sources": total, "indexed": done, "vectors": self.vectors.count(build_id),
                "disk_bytes": self.vectors.disk_bytes(build_id)}

    def query_started(self) -> None:
        with self._queries_lock:
            self._queries += 1
            self._no_queries.clear()

    def query_finished(self) -> None:
        with self._queries_lock:
            self._queries -= 1
            if self._queries <= 0:
                self._queries = 0
                self._no_queries.set()

    def _yield_to_queries(self) -> None:
        self._no_queries.wait(timeout=5)

    def embedder(self, build: dict) -> Embedder:
        with self._embedder_lock:
            e = self._embedders.get(build["id"])
            if e is None:
                e = Embedder(build["embed_backend"], build["embed_model"], build["dims"], self.settings)
                e._model_dims = build["model_dims"]
                self._embedders[build["id"]] = e
            return e

    # ---- adding and removing -------------------------------------------------------------

    def add_path(self, path: str) -> dict:
        p = Path(path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(str(p))
        if not self.inside_project(p):
            raise PermissionError(f"{p} is outside the project {self.settings.project}")
        if self.settings.project is not None:  # the whole project is indexed already: just rescan
            root_id = self._project_root_id()
            job_id = self.request_scan(root_id, trigger="add") or 0
            return {"root": self.db.one("SELECT * FROM roots WHERE id=?", (root_id,)), "job_id": job_id}
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO roots(path, added_at) VALUES (?, ?)", (str(p), now()))
            root = dict(c.execute("SELECT * FROM roots WHERE path=?", (str(p),)).fetchone())
        job_id = self.jobs.submit("scan", {"root_id": root["id"], "path": root["path"]})
        return {"root": root, "job_id": job_id}

    def request_scan(self, root_id: int, trigger: str) -> int | None:
        """Queue a rescan unless one for this root is already waiting (then return that one)."""
        for job in self.db.all("SELECT id, params FROM jobs WHERE kind='scan' AND status='queued'"):
            if json.loads(job["params"]).get("root_id") == root_id:
                return job["id"]
        path = self.db.scalar("SELECT path FROM roots WHERE id=?", (root_id,))
        if path is None:
            return None
        return self.jobs.submit("scan", {"root_id": root_id, "path": path, "trigger": trigger})

    def rescan(self, root_id: int, force: bool = False) -> int:
        """Re-scan a root; `force` reprocesses unchanged files too (after extractor changes)."""
        path = self.db.scalar("SELECT path FROM roots WHERE id=?", (root_id,))
        return self.jobs.submit("scan", {"root_id": root_id, "path": path, "force": force})

    def delete_source(self, source_id: int) -> bool:
        with self.db.tx() as c:
            n = c.execute("DELETE FROM sources WHERE id=?", (source_id,)).rowcount
        for b in self.builds():
            self.vectors.delete_sources(b["id"], [source_id])
        self.changed()
        return bool(n)

    def delete_root(self, root_id: int) -> int:
        ids = [r["id"] for r in self.db.all("SELECT id FROM sources WHERE root_id=?", (root_id,))]
        with self.db.tx() as c:
            c.execute("DELETE FROM sources WHERE root_id=?", (root_id,))
            c.execute("DELETE FROM roots WHERE id=?", (root_id,))
        for b in self.builds():
            self.vectors.delete_sources(b["id"], ids)
        if self.watcher:
            self.watcher.update(root_id, [])
        self.changed()
        return len(ids)

    # ---- ingest ----------------------------------------------------------------------------

    def _store_blob(self, sha: str, data: bytes) -> None:
        path = self.settings.blob_dir / sha[:2] / sha
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)

    @staticmethod
    def embed_text(path: str, heading: str, text: str, context: str = "file") -> str:
        """Section text with its context for embedding.

        context "file": file name > heading path. context "path": the last three folders too
        (projects/notes are organised in folders; this lets folder names inform the vector).
        """
        p = Path(path)
        name = "/".join([*p.parent.parts[-3:], p.name]) if context == "path" else p.name
        title = name + (f" > {heading}" if heading else "")
        return f"{title}\n{text}"

    def _flush(self, build: dict, pending: _Pending, progress: Progress) -> None:
        if not pending.n:
            return
        progress.note(f"embedding {pending.n} sections")
        texts = [t for _, _, items in pending.sources for _, t in items]
        section_ids = [sid for _, _, items in pending.sources for sid, _ in items]
        source_ids = [src for src, _, items in pending.sources for _ in items]
        vecs = self.embedder(build).embed_documents(texts, before_batch=self._yield_to_queries)
        self.vectors.add(build["id"], section_ids, source_ids, vecs)
        with self.db.tx() as c:
            c.executemany("INSERT OR REPLACE INTO build_sources(build_id, source_id, sha256) "
                          "VALUES (?, ?, ?)", [(build["id"], s, sha) for s, sha, _ in pending.sources])
        pending.sources.clear()
        pending.n = 0

    def _queue_existing(self, source: dict, pending: _Pending) -> None:
        rows = self.db.all("SELECT id, heading, text FROM sections WHERE source_id=? ORDER BY ordinal",
                           (source["id"],))
        context = pending.context
        pending.add(source["id"], source["sha256"],
                    [(r["id"], self.embed_text(source["path"], r["heading"], r["text"], context))
                     for r in rows])

    def _ingest_file(self, path: Path, kind: str, root_id: int | None, build: dict,
                     pending: _Pending, force: bool = False) -> str:
        """Ingest one file; returns what happened: unchanged | reembed | updated | added | error."""
        st = path.stat()
        row = self.db.one("SELECT * FROM sources WHERE path=?", (str(path),))
        indexed = row and self.db.scalar(
            "SELECT 1 FROM build_sources WHERE build_id=? AND source_id=? AND sha256=?",
            (build["id"], row["id"], row["sha256"]))
        if row and indexed and not force and row["size"] == st.st_size and row["mtime"] == st.st_mtime:
            return "unchanged"

        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if row and row["sha256"] == sha and not force:
            with self.db.tx() as c:
                c.execute("UPDATE sources SET mtime=?, size=?, root_id=COALESCE(root_id, ?) WHERE id=?",
                          (st.st_mtime, st.st_size, root_id, row["id"]))
            if indexed:
                return "unchanged"
            self.vectors.delete_sources(build["id"], [row["id"]])
            self._queue_existing(row, pending)
            return "reembed"

        self._store_blob(sha, data)
        kind = classify(path, kind, st.st_size)
        text = extract(path, kind, data)
        text_sha = None
        if kind in ("pdf", "notebook", "data", "email"):  # derived text: keep so `read` matches the index
            raw = text.encode("utf-8")
            text_sha = hashlib.sha256(raw).hexdigest()
            self._store_blob(text_sha, raw)
        sections = split(kind, text, self.settings.section_target_chars)
        t = now()
        with self.db.tx() as c:
            if row:
                source_id = row["id"]
                c.execute("DELETE FROM sections WHERE source_id=?", (source_id,))
                c.execute("DELETE FROM build_sources WHERE source_id=?", (source_id,))
                c.execute("UPDATE sources SET kind=?, size=?, mtime=?, sha256=?, text_sha=?, "
                          "status='active', error=NULL, n_sections=?, updated_at=?, "
                          "root_id=COALESCE(root_id, ?) WHERE id=?",
                          (kind, st.st_size, st.st_mtime, sha, text_sha, len(sections), t,
                           root_id, source_id))
            else:
                source_id = c.execute(
                    "INSERT INTO sources(root_id, path, kind, size, mtime, sha256, text_sha, "
                    "n_sections, added_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (root_id, str(path), kind, st.st_size, st.st_mtime, sha, text_sha,
                     len(sections), t, t)
                ).lastrowid
            items = []
            for i, s in enumerate(sections):
                sid = c.execute("INSERT INTO sections(source_id, ordinal, heading, start_line, "
                                "end_line, text) VALUES (?, ?, ?, ?, ?, ?)",
                                (source_id, i, s.heading, s.start_line, s.end_line, s.text)).lastrowid
                items.append((sid, self.embed_text(str(path), s.heading, s.text, pending.context)))
        if row:
            for b in self.builds():
                self.vectors.delete_sources(b["id"], [source_id])
        pending.add(source_id, sha, items)
        return "updated" if row else "added"

    def _job_scan(self, params: dict, progress: Progress) -> dict:
        root = self.db.one("SELECT * FROM roots WHERE id=?", (params["root_id"],))
        if root is None:
            return {"error": "root no longer exists"}
        build = self.active_build()
        progress.note("scanning folder")
        result = scan(Path(root["path"]), self.settings.max_file_bytes)
        progress.set_total(len(result.files))
        counts: dict[str, int] = {}
        pending = _Pending(context=build.get("context") or "file")
        seen: set[str] = set()
        for path, kind in result.files:
            seen.add(str(path))
            try:
                what = self._ingest_file(path, kind, root["id"], build, pending,
                                         force=bool(params.get("force")))
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the scan
                what = "error"
                progress.error(f"{path}: {type(e).__name__}: {e}")
            counts[what] = counts.get(what, 0) + 1
            if pending.n >= FLUSH_SECTIONS:
                self._flush(build, pending, progress)
            progress.step(str(path))
        self._flush(build, pending, progress)

        gone = [r["id"] for r in self.db.all("SELECT id, path FROM sources WHERE root_id=?",
                                            (root["id"],)) if r["path"] not in seen]
        if gone:
            with self.db.tx() as c:
                c.executemany("DELETE FROM sources WHERE id=?", [(g,) for g in gone])
            for b in self.builds():
                self.vectors.delete_sources(b["id"], gone)
        with self.db.tx() as c:
            c.execute("UPDATE roots SET last_scan_at=? WHERE id=?", (now(), root["id"]))
        if self.watcher:
            self.watcher.update(root["id"], result.dirs)
        changed = bool(gone) or any(counts.get(k) for k in ("added", "updated", "reembed", "error"))
        if changed:
            progress.note("optimising index")
            self.vectors.maintain(build["id"])
        return {"files": len(result.files), **counts, "removed": len(gone),
                "skipped": result.skipped, "changed": changed,
                **({"trigger": params["trigger"]} if params.get("trigger") else {})}

    def _job_index_build(self, params: dict, progress: Progress) -> dict:
        """Bring a build up to date with the current sources (incremental)."""
        build = self.db.one("SELECT * FROM builds WHERE id=?", (params["build_id"],))
        if build is None:
            return {"error": "build no longer exists"}
        stale = self.db.all(
            "SELECT s.* FROM sources s LEFT JOIN build_sources b ON b.source_id=s.id AND "
            "b.build_id=? WHERE b.sha256 IS NULL OR b.sha256 != s.sha256 ORDER BY s.id",
            (build["id"],))
        progress.set_total(len(stale))
        self.vectors.delete_sources(build["id"], [s["id"] for s in stale])
        pending = _Pending(context=build.get("context") or "file")
        t0 = now()
        for s in stale:
            self._queue_existing(s, pending)
            if pending.n >= FLUSH_SECTIONS:
                self._flush(build, pending, progress)
            progress.step(s["path"])
        self._flush(build, pending, progress)
        self.vectors.maintain(build["id"])
        seconds = round(now() - t0, 1)
        if len(stale) == self.db.scalar("SELECT COUNT(*) FROM sources"):  # a full (re)index
            sections = self.db.scalar("SELECT COUNT(*) FROM sections")
            chars = self.db.scalar("SELECT COALESCE(SUM(length(text)), 0) FROM sections")
            self.update_metrics(build["id"], index_seconds=seconds, index_sections=sections,
                                index_chars=chars, index_at=now())
        return {"sources": len(stale), "seconds": seconds}

    def _job_eval(self, params: dict, progress: Progress) -> dict:
        from .evaluate import evaluate, load_questions

        build = self.db.one("SELECT * FROM builds WHERE id=?", (params["build_id"],))
        if build is None:
            return {"error": "build no longer exists"}
        questions = load_questions(Path(params["questions"]))
        if not questions:
            raise ValueError(f"no questions in {params['questions']}")
        result = evaluate(self, build, questions, progress)
        self.update_metrics(build["id"], eval=result)
        return {"questions": len(questions), "rare section@5": result["modes"]["rare"]["section@5"],
                "rare file@5": result["modes"]["rare"]["file@5"],
                "semantic file@5": result["modes"]["semantic"]["file@5"],
                "keyword file@5": result["modes"]["keyword"]["file@5"]}

    # ---- status ----------------------------------------------------------------------------

    def status(self) -> dict:
        try:
            r = httpx.get(f"{self.settings.ollama_url}/api/version", timeout=2)
            ollama = r.json().get("version") if r.status_code == 200 else f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            ollama = f"unreachable ({type(e).__name__})"
        build = self.db.one("SELECT * FROM builds WHERE active=1")
        return {
            "sources": self.db.scalar("SELECT COUNT(*) FROM sources"),
            "sections": self.db.scalar("SELECT COUNT(*) FROM sections"),
            "roots": self.db.scalar("SELECT COUNT(*) FROM roots"),
            "bytes": self.db.scalar("SELECT COALESCE(SUM(size), 0) FROM sources"),
            "active_build": build,
            "vectors": self.vectors.count(build["id"]) if build else 0,
            "jobs_running": self.db.scalar("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')"),
            "ollama": ollama,
            "data_dir": str(self.settings.data_dir),
            "project": str(self.settings.project) if self.settings.project else None,
            "role": self.role,
            "watch": self.watcher.stats() if self.watcher else None,
            "data_version": self.data_version,  # lets UIs of non-indexer processes poll for changes
        }
