"""Settings: defaults < user config < project config < environment variables.

User config: $SEMANTIC_MAP_CONFIG, else $XDG_CONFIG_HOME/semantic-map/config.toml (model and
server preferences shared by all projects).
Project mode (the default): the index of a project lives in <project>/.semantic-map/, and an
optional <project>/.semantic-map/config.toml overrides settings for that project only.
Environment variables: SEMANTIC_MAP_<FIELD> (upper case), e.g. SEMANTIC_MAP_PORT=7400.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


def _xdg(var: str, fallback: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / fallback)


PROJECT_DIR = ".semantic-map"


@dataclass
class Settings:
    data_dir: Path = _xdg("XDG_DATA_HOME", ".local/share") / "semantic-map"
    project: Path | None = None  # set in project mode: the only folder this index covers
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

    # Watch indexed folders and re-ingest changed files automatically.
    watch: bool = True
    watch_debounce_s: float = 3.0     # wait for this much quiet before rescanning a folder
    watch_max_delay_s: float = 30.0   # ...but never longer than this during continuous changes
    watch_poll_minutes: float = 10.0  # fallback rescan interval if a folder can't be watched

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


def load_settings(project: Path | None = None) -> Settings:
    """Settings for a project (index in <project>/.semantic-map), or - without a project -
    the user-level global index (used by the benchmark/eval tooling)."""
    values: dict = {}
    path = config_path()
    if path.exists():
        values.update(tomllib.loads(path.read_text()))
    if project is not None:
        for key in ("data_dir", "eval_questions", "human_questions"):  # never inherit global paths
            values.pop(key, None)
        local = project / PROJECT_DIR / "config.toml"
        if local.exists():
            values.update(tomllib.loads(local.read_text()))
    for f in fields(Settings):
        env = os.environ.get(f"SEMANTIC_MAP_{f.name.upper()}")
        if env is not None:
            values[f.name] = env
    settings = Settings()
    if project is not None:
        settings.project = project
        settings.data_dir = project / PROJECT_DIR
    for f in fields(Settings):
        if f.name == "project" or (project is not None and f.name == "data_dir"):
            continue
        if f.name in values:
            default = getattr(settings, f.name)
            raw = values[f.name]
            if isinstance(default, Path):
                value = Path(raw).expanduser()
            elif isinstance(default, bool) and isinstance(raw, str):
                value = raw.strip().lower() in ("1", "true", "yes", "on")
            else:
                value = type(default)(raw)
            setattr(settings, f.name, value)
    return settings
