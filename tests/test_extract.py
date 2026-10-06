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
