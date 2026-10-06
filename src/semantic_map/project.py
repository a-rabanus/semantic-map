"""Project mode: one index per project folder, stored inside it.

`<project>/.semantic-map/` holds the database, vectors and copies of indexed text; a
`.gitignore` containing `*` keeps it out of the project's git without touching the project's
own `.gitignore`. Several processes may open the same project (an agent's stdio MCP server,
the web UI, the CLI): the first to take `indexer.lock` runs ingest and the file watcher;
the others serve queries only and take over when the indexer exits.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import PROJECT_DIR, Settings, load_settings


class NotAProject(ValueError):
    pass


def resolve_project(path: str | os.PathLike | None) -> Path:
    """The project folder: the given path, else the current directory. Refuses folders that
    would index far more than a project (home, filesystem root)."""
    root = Path(path or os.getcwd()).expanduser().resolve()
    if not root.is_dir():
        raise NotAProject(f"not a folder: {root}")
    if root == Path.home().resolve() or root == Path(root.anchor):
        raise NotAProject(f"{root} is not a project folder - pass the folder of one project "
                          "(e.g. `--project ~/work/client-site`)")
    return root


def project_settings(path: str | os.PathLike | None) -> Settings:
    root = resolve_project(path)
    data = root / PROJECT_DIR
    data.mkdir(exist_ok=True)
    ignore = data / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# semantic-map index - local, never committed\n*\n")
    return load_settings(project=root)


class IndexerLock:
    """Advisory lock: exactly one process per project runs jobs and the watcher."""

    def __init__(self, settings: Settings) -> None:
        self.path = settings.data_dir / "indexer.lock"
        self._fd: int | None = None

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock(fd)
        except OSError:  # held by another process (BlockingIOError / PermissionError)
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            _unlock(self._fd)
            os.close(self._fd)
            self._fd = None


if sys.platform == "win32":
    import msvcrt

    # Windows locks byte ranges, not files: lock the first byte (it may lie past the end of
    # the file). LK_NBLCK fails at once with OSError when another process holds it.
    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)
