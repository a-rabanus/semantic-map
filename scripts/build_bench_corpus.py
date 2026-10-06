"""Build a benchmark corpus of ~400-token sections from local folders.

Usage:
    python scripts/build_bench_corpus.py OUT.jsonl --prose DIR [DIR ...] --code DIR [DIR ...]

Prose files (.md, .txt, .rst) are split at blank lines and grouped to a target size;
code files (.py) are split at top-level def/class lines and grouped the same way.
Each output line: {"id", "kind", "path", "start", "end", "text"}.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

PROSE_EXT = {".md", ".txt", ".rst"}
CODE_EXT = {".py"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "build", "dist"}
TARGET_CHARS = 1600  # ~400 tokens
MAX_FILE_BYTES = 2_000_000
TOP_LEVEL = re.compile(r"^(def |class |async def |@)")


def iter_files(root: Path, exts: set[str]):
    for p in sorted(root.rglob("*")):
        if (p.is_file() and p.suffix in exts and not SKIP_DIRS & set(p.parts)
                and p.stat().st_size <= MAX_FILE_BYTES):
            yield p


def blocks(lines: list[str], kind: str):
    """Yield (start, end, text) blocks: paragraphs for prose, top-level units for code."""
    start = 0
    for i, line in enumerate(lines):
        boundary = (
            (kind == "prose" and not line.strip())
            or (kind == "code" and i > 0 and TOP_LEVEL.match(line) and not lines[i - 1].startswith("@"))
        )
        if boundary and i > start:
            yield start, i, "\n".join(lines[start:i])
            start = i
    if start < len(lines):
        yield start, len(lines), "\n".join(lines[start:])


def sections(path: Path, kind: str):
    lines = path.read_text(errors="replace").splitlines()
    buf, buf_start, buf_end = [], 0, 0
    for start, end, text in blocks(lines, kind):
        if not text.strip():
            continue
        # Hard-split oversized blocks.
        while len(text) > TARGET_CHARS * 2:
            yield start, end, text[: TARGET_CHARS * 2]
            text = text[TARGET_CHARS * 2 :]
        if buf and sum(map(len, buf)) + len(text) > TARGET_CHARS:
            yield buf_start, buf_end, "\n".join(buf)
            buf = []
        if not buf:
            buf_start = start
        buf.append(text)
        buf_end = end
    if buf:
        yield buf_start, buf_end, "\n".join(buf)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--prose", type=Path, nargs="*", default=[])
    ap.add_argument("--code", type=Path, nargs="*", default=[])
    ap.add_argument("--max-code-chars", type=int, default=1_500_000)
    args = ap.parse_args()

    n, chars = 0, {"prose": 0, "code": 0}
    with args.out.open("w") as f:
        for kind, roots, exts in (("prose", args.prose, PROSE_EXT), ("code", args.code, CODE_EXT)):
            for root in roots:
                for path in iter_files(root, exts):
                    for start, end, text in sections(path, kind):
                        if kind == "code" and chars["code"] >= args.max_code_chars:
                            break
                        if len(text.strip()) < 40:
                            continue
                        rec = {"id": n, "kind": kind, "path": str(path),
                               "start": start + 1, "end": end, "text": text}
                        f.write(json.dumps(rec) + "\n")
                        n += 1
                        chars[kind] += len(text)
    print(f"{n} sections, prose {chars['prose']:,} chars, code {chars['code']:,} chars -> {args.out}")


if __name__ == "__main__":
    main()
