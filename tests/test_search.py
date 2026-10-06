from types import SimpleNamespace

from semantic_map.db import Database
from semantic_map.search import confidence, rare_query

GEMMA = {"embed_backend": "ollama", "embed_model": "embeddinggemma:latest", "dims": 768,
         "model_dims": 768, "metrics": None}


def test_confidence_per_model_defaults():
    assert confidence(GEMMA, 0.30) == "none"
    assert confidence(GEMMA, 0.42) == "low"
    assert confidence(GEMMA, 0.60) == "high"
    assert confidence(GEMMA, None) is None
    # truncated vectors and unmeasured models: no label, similarity only
    assert confidence({**GEMMA, "dims": 256}, 0.30) is None
    assert confidence({**GEMMA, "embed_model": "some-new-model"}, 0.30) is None


def test_confidence_calibrated_build_wins():
    build = {**GEMMA, "metrics": '{"confidence": {"none": 0.5, "high": 0.7}}'}
    assert confidence(build, 0.45) == "none"
    assert confidence(build, 0.65) == "low"


def test_rare_query_keeps_only_rare_terms(tmp_path):
    db = Database(tmp_path / "t.db")
    with db.tx() as c:
        c.execute("INSERT INTO sources(id, path, kind, size, mtime, sha256, added_at, updated_at) "
                  "VALUES (1, '/p/a.py', 'code', 1, 0, 'x', 0, 0)")
        texts = ["the parser parses config files"] * 40 + \
                ["def load_settings(): parse the config file"] + \
                ["call load_settings to get the config"] * 5 + \
                ["frobnicate the widget"]
        for i, t in enumerate(texts):
            c.execute("INSERT INTO sections(source_id, ordinal, start_line, end_line, text) "
                      "VALUES (1, ?, 1, 1, ?)", (i, t))
    engine = SimpleNamespace(db=db)
    # "config"/"parser" are common; "load_settings" is an identifier in 6 sections (rare
    # enough for an identifier); "frobnicate" is a plain word in 1 section
    assert rare_query(engine, "where does load_settings parse the config?") == '"load_settings"'
    assert rare_query(engine, "how to frobnicate a config") == '"frobnicate"'
    assert rare_query(engine, "how is the config parsed") is None


def test_words_keep_non_ascii_and_drop_german_stopwords():
    from semantic_map.relate import words
    assert words("Die Präsentation über Größenordnungen wurde überarbeitet") == \
        ["präsentation", "größenordnungen", "überarbeitet"]
