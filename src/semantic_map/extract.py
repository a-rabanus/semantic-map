"""Turn a file's bytes into indexable text.

Most kinds are plain text. Converted kinds (PDF, notebook) and data files produce derived
text; it is stored in the blob store too, so `read` returns exactly what was indexed.

- pdf: the text layer of each page (scanned PDFs without one yield nothing), pages
  separated by "--- page N ---" lines
- notebook: markdown and code cells in order; outputs dropped (often huge, rarely useful)
- email (.eml, Outlook .msg): a header block (subject, from, to, cc, date, attachment names)
  then the body - the plain-text part if there is one, else the HTML part as text
- data (CSV/TSV/JSONL, large JSON): one compact description - header/structure plus a few
  sample records - so the file is findable without its rows flooding search and topics
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
from email import policy
from email.parser import BytesParser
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
    if kind == "email":
        return _msg(data) if path.suffix.lower() == ".msg" else _eml(data)
    return data.decode("utf-8", errors="replace")


def _html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style).*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])>", "\n", markup)
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()


def _email_text(headers: dict[str, str], attachments: list[str], body: str) -> str:
    lines = [f"{k}: {v}" for k, v in headers.items() if v]
    if attachments:
        lines.append("Attachments: " + ", ".join(attachments))
    return "\n".join(lines) + "\n\n" + body.strip() + "\n"


def _eml(data: bytes) -> str:
    msg = BytesParser(policy=policy.default).parsebytes(data)
    headers = {k: str(msg.get(k, "") or "").strip() for k in ("Subject", "From", "To", "Cc", "Date")}
    part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        try:
            body = part.get_content()
        except (LookupError, UnicodeError):
            body = part.get_payload(decode=True).decode("utf-8", errors="replace")
        if part.get_content_type() == "text/html":
            body = _html_to_text(body)
    attachments = [a.get_filename() for a in msg.iter_attachments() if a.get_filename()]
    return _email_text(headers, attachments, body)


# Outlook .msg: MAPI properties stored as OLE streams named __substg1.0_<tag><type>.
MSG_PROPS = {"Subject": "0037", "From": "0C1A", "From address": "0C1F", "To": "0E04",
             "Cc": "0E03", "Body": "1000", "Html": "1013", "Headers": "007D"}


def _msg(data: bytes) -> str:
    import olefile

    ole = olefile.OleFileIO(data)
    try:
        def prop(tag: str, prefix: str = "") -> str:
            for typ, enc in (("001F", "utf-16-le"), ("001E", "latin-1"), ("0102", "utf-8")):
                name = f"{prefix}__substg1.0_{tag}{typ}"
                if ole.exists(name):
                    return ole.openstream(name).read().decode(enc, errors="replace").rstrip("\0")
            return ""

        sender = prop(MSG_PROPS["From"]) or prop("0042")  # sender name, else "sent representing" name
        address = prop(MSG_PROPS["From address"]) or prop("0065")
        transport = prop(MSG_PROPS["Headers"])
        date = re.search(r"(?im)^Date:\s*(.+)$", transport)
        headers = {"Subject": prop(MSG_PROPS["Subject"]),
                   "From": f"{sender} <{address}>" if sender and address and "@" in address else sender or address,
                   "To": prop(MSG_PROPS["To"]), "Cc": prop(MSG_PROPS["Cc"]),
                   "Date": date.group(1).strip() if date else ""}
        body = prop(MSG_PROPS["Body"]) or _html_to_text(prop(MSG_PROPS["Html"]))
        attachments = []
        for entry in ole.listdir(streams=False, storages=True):
            if entry and entry[0].startswith("__attach_version1.0_") and len(entry) == 1:
                name = prop("3707", entry[0] + "/") or prop("3704", entry[0] + "/")
                if name:
                    attachments.append(name)
        return _email_text(headers, attachments, body)
    finally:
        ole.close()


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
