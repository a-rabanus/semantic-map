"""Turn a file's bytes into indexable text.

Most kinds are plain text. Converted kinds (PDF, notebook) and data files produce derived
text; it is stored in the blob store too, so `read` returns exactly what was indexed.

- pdf: the text layer of each page (scanned PDFs without one yield nothing), pages
  separated by "--- page N ---" lines
- notebook: markdown and code cells in order; outputs dropped (often huge, rarely useful)
- data (CSV/TSV/JSONL, large JSON): one compact description - header/structure plus a few
  sample records - so the file is findable without its rows flooding search and topics
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

DATA_SAMPLE_ROWS = 5
JSON_DATA_BYTES = 100_000  # JSON larger than this is treated as data, not config


def classify(path: Path, kind: str, size: int) -> str:
    """Refine the scanner's kind with size-dependent rules."""
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv", ".jsonl", ".ndjson"):
        return "data"
    if suffix == ".json" and size > JSON_DATA_BYTES:
        return "data"
    return kind


def extract(path: Path, kind: str, data: bytes) -> str:
    if kind == "pdf":
        return _pdf(data)
    if kind == "notebook":
        return _notebook(data)
    if kind == "data":
        return _data(path, data)
    return data.decode("utf-8", errors="replace")


def _pdf(data: bytes) -> str:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    pages = []
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            text = page.get_textpage().get_text_range()
            pages.append(f"--- page {i + 1} ---\n{text.strip()}")
            page.close()
    finally:
        pdf.close()
    return "\n\n".join(pages) if any(p.split("\n", 1)[1].strip() for p in pages) else ""


def _notebook(data: bytes) -> str:
    nb = json.loads(data)
    out = []
    for cell in nb.get("cells", []):
        src = cell.get("source", "")
        src = "".join(src) if isinstance(src, list) else src
        if not src.strip():
            continue
        if cell.get("cell_type") == "code":
            out.append(f"```python\n{src.rstrip()}\n```")
        else:
            out.append(src.rstrip())
    return "\n\n".join(out)


def _describe_json(value, depth: int = 0) -> str:
    """A short structural sketch of a JSON value: keys and types, a few levels deep."""
    pad = "  " * depth
    if isinstance(value, dict):
        lines = []
        for k, v in list(value.items())[:25]:
            if isinstance(v, (dict, list)) and depth < 2:
                lines.append(f"{pad}{k}:\n{_describe_json(v, depth + 1)}")
            else:
                lines.append(f"{pad}{k}: {type(v).__name__} = {str(v)[:60]}")
        return "\n".join(lines)
    if isinstance(value, list):
        head = f"{pad}list of {len(value)}"
        return head + ("\n" + _describe_json(value[0], depth + 1) if value and depth < 2 else "")
    return f"{pad}{type(value).__name__} = {str(value)[:60]}"


def _data(path: Path, data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    suffix = path.suffix.lower()
    lines = [f"Data file {path.name} ({len(data):,} bytes)."]
    if suffix in (".csv", ".tsv"):
        rows = list(csv.reader(io.StringIO(text[:200_000]), delimiter="\t" if suffix == ".tsv" else ","))
        n = text.count("\n")
        if rows:
            lines.append(f"Columns ({len(rows[0])}): {', '.join(rows[0][:60])}")
            lines.append(f"About {n:,} rows. Sample:")
            lines += [", ".join(r[:20]) for r in rows[1:1 + DATA_SAMPLE_ROWS]]
    elif suffix in (".jsonl", ".ndjson"):
        records = [ln for ln in text.splitlines() if ln.strip()]
        lines.append(f"{len(records):,} JSON records. First record structure:")
        try:
            lines.append(_describe_json(json.loads(records[0])))
        except (json.JSONDecodeError, IndexError):
            lines += [r[:300] for r in records[:DATA_SAMPLE_ROWS]]
    else:
        try:
            lines.append("Structure:\n" + _describe_json(json.loads(text)))
        except json.JSONDecodeError:
            lines.append(text[:1500])
    return "\n".join(lines)
