"""Split files into sections along their natural structure, keeping exact line ranges.

- markdown: by heading (heading path kept), YAML front matter skipped
- text: paragraphs grouped to a target size
- code: top-level blocks (a blank line followed by an unindented line) grouped to a target
  size - a language-agnostic stand-in until syntax-tree splitting lands
Oversized blocks are cut at paragraph or line boundaries; tiny neighbours are merged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Section:
    heading: str
    start_line: int  # 1-based, inclusive
    end_line: int    # 1-based, inclusive
    text: str


def _blocks(lines: list[str], start: int, end: int, boundary) -> list[tuple[int, int]]:
    """Cut lines[start:end] into (start, end) blocks wherever boundary(i) is true."""
    out, s = [], start
    for i in range(start + 1, end):
        if boundary(i):
            out.append((s, i))
            s = i
    out.append((s, end))
    return out


def _group(lines: list[str], spans: list[tuple[int, int]], target: int) -> list[tuple[int, int]]:
    """Group consecutive spans until about `target` chars; split spans over 2x target by line."""
    out: list[tuple[int, int]] = []
    cur_s, cur_e, size = None, None, 0
    for s, e in spans:
        n = sum(len(x) + 1 for x in lines[s:e])
        if n > 2 * target:  # oversized: flush, then cut by lines
            if cur_s is not None:
                out.append((cur_s, cur_e))
                cur_s, size = None, 0
            ls, acc = s, 0
            for i in range(s, e):
                acc += len(lines[i]) + 1
                if acc >= target:
                    out.append((ls, i + 1))
                    ls, acc = i + 1, 0
            if ls < e:
                out.append((ls, e))
            continue
        if cur_s is not None and size + n > target:
            out.append((cur_s, cur_e))
            cur_s, size = None, 0
        if cur_s is None:
            cur_s = s
        cur_e, size = e, size + n
    if cur_s is not None:
        out.append((cur_s, cur_e))
    return out


def _sections(lines, spans, heading="") -> list[Section]:
    out = []
    for s, e in spans:
        text = "\n".join(lines[s:e]).strip()
        if text:
            out.append(Section(heading, s + 1, e, text))
    return out


def split_text(text: str, target: int) -> list[Section]:
    lines = text.splitlines()
    paras = _blocks(lines, 0, len(lines), lambda i: not lines[i - 1].strip() and lines[i].strip())
    return _sections(lines, _group(lines, paras, target))


def split_code(text: str, target: int) -> list[Section]:
    lines = text.splitlines()
    tops = _blocks(lines, 0, len(lines),
                   lambda i: not lines[i - 1].strip() and lines[i][:1] not in ("", " ", "\t"))
    return _sections(lines, _group(lines, tops, target))


def split_markdown(text: str, target: int) -> list[Section]:
    lines = text.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":  # YAML front matter
        for i in range(1, min(len(lines), 200)):
            if lines[i].strip() in ("---", "..."):
                start = i + 1
                break

    # Heading blocks: (heading path, start, end)
    blocks: list[tuple[str, int, int]] = []
    path: list[tuple[int, str]] = []
    in_fence, cur_head, cur_start = False, "", start
    for i in range(start, len(lines)):
        if FENCE.match(lines[i]):
            in_fence = not in_fence
        m = None if in_fence else HEADING.match(lines[i])
        if m:
            blocks.append((cur_head, cur_start, i))
            level = len(m.group(1))
            path = [p for p in path if p[0] < level] + [(level, m.group(2))]
            cur_head, cur_start = " > ".join(t for _, t in path), i
    blocks.append((cur_head, cur_start, len(lines)))

    out: list[Section] = []
    for head, s, e in blocks:
        if not "\n".join(lines[s:e]).strip():
            continue
        paras = _blocks(lines, s, e, lambda i: not lines[i - 1].strip() and lines[i].strip())
        out.extend(_sections(lines, _group(lines, paras, target), head))

    # Merge tiny sections (e.g. a heading with one line) into the previous one.
    merged: list[Section] = []
    for sec in out:
        if merged and len(sec.text) < target // 4 and len(merged[-1].text) + len(sec.text) < target:
            prev = merged[-1]
            merged[-1] = Section(prev.heading, prev.start_line, sec.end_line,
                                 prev.text + "\n\n" + sec.text)
        else:
            merged.append(sec)
    return merged


def split_email(text: str, target: int) -> list[Section]:
    """Body split like text; every section is headed by subject / sender / date, so each
    chunk of a long thread still says which message it came from."""
    head, _, _ = text.partition("\n\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines() if ": " in line)
    heading = " | ".join(v for v in (fields.get("Subject"), fields.get("From"), fields.get("Date")) if v)
    secs = split_text(text, target)
    return [Section(heading, s.start_line, s.end_line, s.text) for s in secs]


def split(kind: str, text: str, target: int) -> list[Section]:
    if kind == "email":
        return split_email(text, target)
    if kind == "data":  # one compact description section (see extract.py)
        n = len(text.splitlines())
        return [Section("", 1, max(1, n), text.strip())] if text.strip() else []
    if kind in ("markdown", "notebook"):
        return split_markdown(text, target)
    if kind == "code":
        return split_code(text, target)
    return split_text(text, target)
