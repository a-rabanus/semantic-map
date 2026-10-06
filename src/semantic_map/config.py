"""Settings: defaults, overridden by a TOML config file, overridden by environment variables.

Config file: $SEMANTIC_MAP_CONFIG, else $XDG_CONFIG_HOME/semantic-map/config.toml.
Environment variables: SEMANTIC_MAP_<FIELD> (upper case), e.g. SEMANTIC_MAP_PORT=7400.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


def _xdg(var: str, fallback: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / fallback)


@dataclass
class Settings:
    data_dir: Path = _xdg("XDG_DATA_HOME", ".local/share") / "semantic-map"
    host: str = "127.0.0.1"
    port: int = 7341

    # Model backend: "ollama" or "openai" (any OpenAI-compatible /v1/embeddings endpoint).
    embed_backend: str = "ollama"
    embed_model: str = "embeddinggemma"
    embed_dims: int = 0  # 0 = the model's full dimension
    embed_batch: int = 16  # small batches keep queries responsive during ingest (Ollama has one slot)
    ollama_url: str = "http://127.0.0.1:11434"
    openai_base_url: str = "http://127.0.0.1:8080/v1"
    openai_api_key: str = ""

    # Sectioning and ingest limits.
    section_target_chars: int = 1600
    max_file_bytes: int = 5_000_000

    # Retrieval eval questions (JSON lines: question, path, optional start/end lines).
    eval_questions: Path = Path("")

    # Hand-written eval questions with relevance marks (entered on the web UI's Eval page).
    human_questions: Path = Path("")

    @property
    def human_questions_path(self) -> Path:
        return self.human_questions if str(self.human_questions) not in ("", ".") else \
            self.data_dir / "human-questions.jsonl"

    @property
    def questions_path(self) -> Path:
        return self.eval_questions if str(self.eval_questions) not in ("", ".") else \
            self.data_dir / "eval-questions.jsonl"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "semantic-map.db"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def vector_dir(self) -> Path:
        return self.data_dir / "vectors"

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


def config_path() -> Path:
    if p := os.environ.get("SEMANTIC_MAP_CONFIG"):
        return Path(p)
    return _xdg("XDG_CONFIG_HOME", ".config") / "semantic-map" / "config.toml"


def load_settings() -> Settings:
    values: dict = {}
    path = config_path()
    if path.exists():
        values.update(tomllib.loads(path.read_text()))
    for f in fields(Settings):
        env = os.environ.get(f"SEMANTIC_MAP_{f.name.upper()}")
        if env is not None:
            values[f.name] = env
    settings = Settings()
    for f in fields(Settings):
        if f.name in values:
            default = getattr(settings, f.name)
            raw = values[f.name]
            setattr(settings, f.name, type(default)(raw) if not isinstance(default, Path)
                    else Path(raw).expanduser())
    return settings
