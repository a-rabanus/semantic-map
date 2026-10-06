"""Minimal Linux inotify binding: one inotify instance, many directory watches.

watchdog's Linux observer opens one inotify instance per scheduled watch, and the default
per-user instance limit is 128 - so it can't watch thousands of individual directories.
Here a single instance holds all watches (limit: fs.inotify.max_user_watches, often 65,536+).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import struct
import threading
from collections.abc import Callable

IN_MODIFY = 0x002
IN_ATTRIB = 0x004
IN_CLOSE_WRITE = 0x008
IN_MOVED_FROM = 0x040
IN_MOVED_TO = 0x080
IN_CREATE = 0x100
IN_DELETE = 0x200
IN_DELETE_SELF = 0x400
IN_MOVE_SELF = 0x800
IN_IGNORED = 0x8000
IN_ONLYDIR = 0x01000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000

CHANGE_MASK = (IN_MODIFY | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE
               | IN_DELETE_SELF | IN_MOVE_SELF | IN_ONLYDIR)
_EVENT = struct.Struct("iIII")  # wd, mask, cookie, len


def available() -> bool:
    return hasattr(os, "uname") and os.uname().sysname == "Linux"


class Inotify:
    """Watch directories; call `on_event(path_of_watched_dir, name, mask)` from a thread."""

    def __init__(self, on_event: Callable[[str, str, int], None]) -> None:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        self._add = libc.inotify_add_watch
        self._add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._rm = libc.inotify_rm_watch
        self._rm.argtypes = [ctypes.c_int, ctypes.c_int]
        self.fd = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1 failed")
        self.on_event = on_event
        self._wd_path: dict[int, str] = {}
        self._path_wd: dict[str, int] = {}
        self._lock = threading.Lock()
        self._stop = False

    def add(self, path: str) -> None:
        with self._lock:
            if path in self._path_wd:
                return
            wd = self._add(self.fd, os.fsencode(path), CHANGE_MASK)
            if wd < 0:
                err = ctypes.get_errno()
                raise OSError(err, f"inotify_add_watch({path}): {os.strerror(err)}")
            self._wd_path[wd] = path
            self._path_wd[path] = wd

    def remove(self, path: str) -> None:
        with self._lock:
            wd = self._path_wd.pop(path, None)
            if wd is not None:
                self._wd_path.pop(wd, None)
                self._rm(self.fd, wd)

    def count(self) -> int:
        return len(self._path_wd)

    def run(self) -> None:
        """Read events until close(); runs in its own thread."""
        while not self._stop:
            try:
                ready, _, _ = select.select([self.fd], [], [], 1.0)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                return
            offset = 0
            while offset + _EVENT.size <= len(data):
                wd, mask, _cookie, length = _EVENT.unpack_from(data, offset)
                name = data[offset + _EVENT.size: offset + _EVENT.size + length].rstrip(b"\0")
                offset += _EVENT.size + length
                with self._lock:
                    path = self._wd_path.get(wd)
                    if mask & IN_IGNORED and path is not None:  # watch gone (dir deleted/unmounted)
                        self._wd_path.pop(wd, None)
                        self._path_wd.pop(path, None)
                if path is not None:
                    self.on_event(path, os.fsdecode(name), mask)

    def close(self) -> None:
        self._stop = True
        try:
            os.close(self.fd)
        except OSError:
            pass
