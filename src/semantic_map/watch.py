"""Automatic re-ingest when files change (created, modified, moved, deleted).

Linux: one inotify instance with one non-recursive watch per directory the scanner actually
indexes - excluded trees (.git, node_modules, .venv, gitignored folders) cost no watches.
(A recursive watch on a big home folder can exhaust the kernel limit: ~37k dirs in
~/Documents vs ~2.6k indexed; and watchdog's Linux observer opens one inotify instance per
watch, hitting the default limit of 128 instances.) Nested roots share watches.
macOS/Windows: watchdog with one recursive watch per root (their native APIs are recursive).

The watched set is refreshed after every scan of a root. A change marks its root dirty; once
the root has been quiet for `watch_debounce_s` (or after `watch_max_delay_s` of continuous
changes) a normal rescan is queued. Rescans are cheap - unchanged files are skipped by
size/mtime/hash - and `.gitignore`/secret rules apply exactly as for a manual scan. On start
every root gets a catch-up rescan for changes made while the service was down. If a
directory can't be watched (watch limit), its root falls back to a periodic rescan every
`watch_poll_minutes`.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import inotify

if TYPE_CHECKING:
    from .engine import Engine

log = logging.getLogger(__name__)


class Watcher:
    def __init__(self, engine: "Engine") -> None:
        self.engine = engine
        s = engine.settings
        self.debounce, self.max_delay = s.watch_debounce_s, s.watch_max_delay_s
        self.poll_s = s.watch_poll_minutes * 60
        self.ignore = str(s.data_dir)  # our own writes never trigger rescans
        self._root_dirs: dict[int, set[str]] = {}  # root_id -> watched dirs
        self._dir_roots: dict[str, set[int]] = {}  # dir -> roots watching it (nested roots)
        self._dirty: dict[int, tuple[float, float]] = {}  # root_id -> (first, last) event time
        self._polling: dict[int, float] = {}  # root_id -> last poll time (fallback)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.backend = "inotify" if inotify.available() else "watchdog"
        self._ino: inotify.Inotify | None = None
        self._observer = None
        self._recursive: dict[int, object] = {}  # watchdog: root_id -> watch handle

    # ---- lifecycle ---------------------------------------------------------------------------

    def start(self) -> None:
        if self.backend == "inotify":
            self._ino = inotify.Inotify(self._on_inotify)
            threading.Thread(target=self._ino.run, name="inotify", daemon=True).start()
        else:
            from watchdog.observers import Observer
            self._observer = Observer()
            self._observer.start()
        threading.Thread(target=self._loop, name="watch", daemon=True).start()
        # Catch-up: rescan every root once; each scan then reports its directories via update().
        for root in self.engine.db.all("SELECT id FROM roots"):
            self.engine.request_scan(root["id"], trigger="startup")
        log.info("watcher started (%s)", self.backend)

    def stop(self) -> None:
        self._stop.set()
        if self._ino:
            self._ino.close()
        if self._observer:
            self._observer.stop()

    # ---- watched set ---------------------------------------------------------------------------

    def update(self, root_id: int, dirs: list[Path]) -> None:
        """Make the watched set of a root exactly `dirs` (called after each scan; [] = forget)."""
        if self.backend == "watchdog":
            self._update_recursive(root_id, dirs)
            return
        wanted = {str(d) for d in dirs}
        failed = 0
        with self._lock:
            current = self._root_dirs.setdefault(root_id, set())
            for d in current - wanted:
                roots = self._dir_roots.get(d, set())
                roots.discard(root_id)
                if not roots:
                    self._dir_roots.pop(d, None)
                    self._ino.remove(d)
            current &= wanted
            for d in wanted - current:
                if d not in self._dir_roots:
                    try:
                        self._ino.add(d)
                    except OSError as e:  # e.g. ENOSPC: fs.inotify.max_user_watches reached
                        failed += 1
                        if failed == 1:
                            log.warning("cannot watch %s (%s); root %s falls back to polling every "
                                        "%.0f min", d, e, root_id, self.poll_s / 60)
                        continue
                self._dir_roots.setdefault(d, set()).add(root_id)
                current.add(d)
            if failed:
                self._polling.setdefault(root_id, time.monotonic())
            else:
                self._polling.pop(root_id, None)
            if not dirs:
                self._root_dirs.pop(root_id, None)

    def _update_recursive(self, root_id: int, dirs: list[Path]) -> None:
        from watchdog.events import FileSystemEventHandler

        watcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:
                if event.event_type not in ("opened", "closed_no_write"):
                    watcher.touch(root_id, str(event.src_path))

        with self._lock:
            if not dirs:
                handle = self._recursive.pop(root_id, None)
                if handle is not None:
                    self._observer.unschedule(handle)
                self._root_dirs.pop(root_id, None)
                return
            self._root_dirs[root_id] = {str(d) for d in dirs}
            if root_id not in self._recursive:
                root = self.engine.db.scalar("SELECT path FROM roots WHERE id=?", (root_id,))
                try:
                    self._recursive[root_id] = self._observer.schedule(Handler(), root, recursive=True)
                except OSError as e:
                    log.warning("cannot watch %s (%s); falling back to polling", root, e)
                    self._polling.setdefault(root_id, time.monotonic())

    # ---- events --------------------------------------------------------------------------------

    def _on_inotify(self, directory: str, name: str, mask: int) -> None:
        path = f"{directory}/{name}" if name else directory
        for root_id in list(self._dir_roots.get(directory, ())):
            self.touch(root_id, path)

    def touch(self, root_id: int, path: str) -> None:
        if path.startswith(self.ignore):
            return
        now = time.monotonic()
        with self._lock:
            first, _ = self._dirty.get(root_id, (now, now))
            self._dirty[root_id] = (first, now)

    def stats(self) -> dict:
        with self._lock:
            return {"backend": self.backend,
                    "watched_dirs": self._ino.count() if self._ino else len(self._recursive),
                    "roots_watched": len(self._root_dirs), "roots_polling": sorted(self._polling),
                    "pending": sorted(self._dirty)}

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            now = time.monotonic()
            due = []
            with self._lock:
                for root_id, (first, last) in list(self._dirty.items()):
                    if now - last >= self.debounce or now - first >= self.max_delay:
                        due.append((root_id, "file change"))
                        del self._dirty[root_id]
                for root_id, last_poll in list(self._polling.items()):
                    if now - last_poll >= self.poll_s:
                        due.append((root_id, "poll"))
                        self._polling[root_id] = now
            for root_id, trigger in due:
                try:
                    self.engine.request_scan(root_id, trigger=trigger)
                except Exception:  # noqa: BLE001 - keep watching whatever happens
                    log.exception("could not queue rescan of root %s", root_id)
