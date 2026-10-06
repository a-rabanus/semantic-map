from pathlib import Path

from semantic_map.scan import scan
from semantic_map.split import split_code, split_markdown, split_text

MD = """---
title: x
---

# Title

Intro paragraph.

## Setup

Install it.

```python
# not a heading
x = 1
```

## Usage

""" + ("Long text. " * 300) + "\n"


def test_markdown_headings_and_lines():
    secs = split_markdown(MD, 800)
    heads = [s.heading for s in secs]
    assert heads[0] == "Title"
    # tiny sections ("Setup" is two short lines + code) merge into the previous one
    assert "Title > Setup" not in heads
    assert "Install it." in secs[0].text
    assert all("not a heading" not in h for h in heads)  # fenced code is not a heading
    assert any(h == "Title > Usage" for h in heads)
    lines = MD.splitlines()
    for s in secs:
        # each section's text is exactly its line range
        assert s.text == "\n".join(lines[s.start_line - 1:s.end_line]).strip()
    # front matter skipped
    assert secs[0].start_line > 3


def test_text_grouping():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 50 for i in range(20))
    secs = split_text(text, 1000)
    assert len(secs) > 3
    assert all(len(s.text) <= 2000 for s in secs)
    assert secs[0].start_line == 1


def test_code_top_level_blocks():
    code = "import os\n\n" + "\n\n".join(
        f"def f{i}():\n    return {i}\n" + "    # pad\n" * 30 for i in range(10))
    secs = split_code(code, 600)
    assert len(secs) > 2
    assert secs[0].text.startswith("import os")


def test_scan_rules(tmp_path: Path):
    (tmp_path / "notes.md").write_text("# hi\n")
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    (tmp_path / "id_rsa").write_text("key\n")
    (tmp_path / "img.png").write_bytes(b"\x89PNG\0\0")
    (tmp_path / "bin.txt").write_bytes(b"abc\0def")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("1")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".gitignore").write_text("ignored.md\n")
    (tmp_path / "sub" / "ignored.md").write_text("no\n")
    (tmp_path / "sub" / "kept.md").write_text("yes\n")
    (tmp_path / "package-lock.json").write_text("{}")

    r = scan(tmp_path, 1_000_000)
    names = sorted(p.name for p, _ in r.files)
    assert names == ["a.py", "kept.md", "notes.md"]
    assert r.skipped["secret"] == 2
    assert r.skipped["gitignored"] == 1
    assert r.skipped["binary"] == 1
    assert r.skipped["generated"] == 1
