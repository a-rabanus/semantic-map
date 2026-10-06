import json
from pathlib import Path

from semantic_map.extract import classify, extract
from semantic_map.scan import scan
from semantic_map.split import split


def test_csv_becomes_one_data_section(tmp_path: Path):
    p = tmp_path / "prices.csv"
    p.write_text("date,open,close\n" + "\n".join(f"2024-01-{i:02d},1,2" for i in range(1, 29)))
    kind = classify(p, "text", p.stat().st_size)
    assert kind == "data"
    text = extract(p, kind, p.read_bytes())
    assert "Columns (3): date, open, close" in text
    assert text.count("2024-01-") == 5  # header + sample only, not every row
    assert len(split(kind, text, 1600)) == 1


def test_small_json_stays_code_large_json_is_data(tmp_path: Path):
    small = tmp_path / "config.json"
    small.write_text('{"a": 1}')
    assert classify(small, "code", small.stat().st_size) == "code"
    big = tmp_path / "dump.json"
    big.write_text(json.dumps({"items": [{"id": i, "name": "x" * 50} for i in range(3000)]}))
    assert classify(big, "code", big.stat().st_size) == "data"
    text = extract(big, "data", big.read_bytes())
    assert "items:" in text and "list of 3000" in text


def test_notebook_keeps_cells_drops_outputs(tmp_path: Path):
    nb = {"cells": [
        {"cell_type": "markdown", "source": ["# Analysis\n", "We fit a model."]},
        {"cell_type": "code", "source": "model.fit(x)", "outputs": [{"text": "HUGE OUTPUT"}]},
    ]}
    p = tmp_path / "a.ipynb"
    p.write_text(json.dumps(nb))
    text = extract(p, "notebook", p.read_bytes())
    assert "# Analysis" in text and "model.fit(x)" in text and "HUGE OUTPUT" not in text
    secs = split("notebook", text, 1600)
    assert secs[0].heading == "Analysis"


def test_browser_profiles_are_never_scanned(tmp_path: Path):
    prof = tmp_path / "Old Firefox Data" / "abc.default"
    prof.mkdir(parents=True)
    (prof / "key4.db").write_bytes(b"\0secret")
    (prof / "prefs.js").write_text("user_pref('x', 1);")
    (prof / "notes.txt").write_text("history-ish text")
    (tmp_path / "keep.md").write_text("# keep\n")
    r = scan(tmp_path, 1_000_000)
    assert [p.name for p, _ in r.files] == ["keep.md"]
    assert r.skipped["browser profile"] == 1


def _eml(tmp_path: Path, html_only: bool = False) -> Path:
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"] = "Palette feedback for the landing page"
    msg["From"] = "Client <client@example.com>"
    msg["To"] = "me@example.com"
    msg["Date"] = "Mon, 05 Oct 2026 10:00:00 +0200"
    if html_only:
        msg.set_content("<p>Please make the <b>accent</b> warmer.</p><script>x()</script>", subtype="html")
    else:
        msg.set_content("Please make the accent colour warmer.\n\nThanks!")
        msg.add_alternative("<p>HTML version</p>", subtype="html")
    msg.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="brief.pdf")
    p = tmp_path / ("html.eml" if html_only else "mail.eml")
    p.write_bytes(bytes(msg))
    return p


def test_eml_headers_body_attachments(tmp_path: Path):
    p = _eml(tmp_path)
    text = extract(p, "email", p.read_bytes())
    assert text.startswith("Subject: Palette feedback for the landing page\nFrom: Client <client@example.com>")
    assert "Attachments: brief.pdf" in text
    assert "accent colour warmer" in text and "HTML version" not in text  # plain part preferred
    secs = split("email", text, 1600)
    assert secs[0].heading.startswith("Palette feedback for the landing page | Client")


def test_eml_html_only_becomes_text(tmp_path: Path):
    p = _eml(tmp_path, html_only=True)
    text = extract(p, "email", p.read_bytes())
    assert "Please make the accent warmer." in " ".join(text.split())
    assert "<p>" not in text and "x()" not in text


def test_scan_picks_up_emails_and_reports_dirs(tmp_path: Path):
    (tmp_path / "mail").mkdir()
    _eml(tmp_path / "mail")
    r = scan(tmp_path, 1_000_000)
    assert [(p.name, k) for p, k in r.files] == [("mail.eml", "email")]
    assert set(r.dirs) == {tmp_path, tmp_path / "mail"}
