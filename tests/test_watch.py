import time
from pathlib import Path

import pytest

from semantic_map import inotify

pytestmark = pytest.mark.skipif(not inotify.available(), reason="Linux inotify only")


def test_single_instance_watches_many_dirs(tmp_path: Path):
    events = []
    ino = inotify.Inotify(lambda d, name, mask: events.append((d, name)))
    import threading
    threading.Thread(target=ino.run, daemon=True).start()
    dirs = [tmp_path / f"d{i}" for i in range(300)]  # > the 128-instance limit watchdog runs into
    for d in dirs:
        d.mkdir()
        ino.add(str(d))
    ino.add(str(dirs[0]))  # idempotent
    assert ino.count() == 300
    (dirs[250] / "new.md").write_text("hello")
    ino.remove(str(dirs[1]))
    (dirs[1] / "ignored.md").write_text("x")
    for _ in range(50):
        if any(name == "new.md" for _, name in events):
            break
        time.sleep(0.05)
    ino.close()
    assert (str(dirs[250]), "new.md") in events
    assert not any(name == "ignored.md" for _, name in events)
