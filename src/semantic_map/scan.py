"""Walk a folder and decide which files to index.

Skipped: built-in excluded directories, anything matched by .gitignore files (nested ones
included), likely secrets (never indexed - search results would hand them to any agent),
browser profiles (logins, cookies, history), binaries, files over the size limit, and
unsupported types.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path

import pathspec

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", ".tox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", "dist", "build", "target",
    ".idea", ".vscode", ".next", ".nuxt", "coverage", ".gradle", "site-packages", ".ipynb_checkpoints",
    ".semantic-map",  # a project's own index
}
SECRET_PATTERNS = [
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "id_dsa*", "*credential*", "*secret*", ".netrc", ".pgpass", "*.kdbx",
    ".npmrc", ".pypirc", "*.keystore", "*.jks", ".htpasswd", "*token*.json",
]
MARKDOWN = {".md", ".markdown", ".mdx"}
TEXT = {".txt", ".rst", ".org", ".adoc", ".tex", ".typ", ".csv", ".tsv", ".log", ".jsonl", ".ndjson"}
CODE = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
    ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".scala", ".lua", ".r",
    ".jl", ".sh", ".bash", ".zsh", ".sql", ".html", ".css", ".scss", ".vue", ".svelte",
    ".yaml", ".yml", ".toml", ".json", ".ini", ".cfg", ".proto", ".graphql", ".dart", ".m",
    ".cu", ".cuh",
}
CONVERTED = {".pdf": "pdf", ".ipynb": "notebook", ".eml": "email", ".msg": "email"}  # extracted to text
CONVERTED_MAX_BYTES = 100_000_000
# A folder holding any of these is a browser profile: passwords, cookies, history. Never indexed.
BROWSER_PROFILE_MARKERS = {"key4.db", "logins.json", "cookies.sqlite", "places.sqlite",
                           "Login Data", "Cookies", "Web Data", "History"}
GENERATED = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
             "Cargo.lock", "composer.lock", "Gemfile.lock", "go.sum"}
NAMED = {"Dockerfile": "code", "Makefile": "code", "README": "text", "LICENSE": "text"}


def kind_of(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in CONVERTED:
        return CONVERTED[suffix]
    if suffix in MARKDOWN:
        return "markdown"
    if suffix in TEXT:
        return "text"
    if suffix in CODE:
        return "code"
    return NAMED.get(path.name)


def is_secret(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, p) for p in SECRET_PATTERNS)


def looks_binary(path: Path) -> bool:
    with path.open("rb") as f:
        return b"\0" in f.read(8192)


@dataclass
class ScanResult:
    files: list[tuple[Path, str]] = field(default_factory=list)  # (path, kind)
    dirs: list[Path] = field(default_factory=list)  # directories walked (what the watcher watches)
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


def check_file(path: Path, max_bytes: int, result: ScanResult) -> str | None:
    if is_secret(path.name):
        result.skip("secret")
        return None
    if path.name in GENERATED or path.name.endswith((".min.js", ".min.css", ".map")):
        result.skip("generated")
        return None
    kind = kind_of(path)
    if kind is None:
        result.skip("unsupported type")
        return None
    try:
        limit = CONVERTED_MAX_BYTES if kind in ("pdf", "notebook", "email") else max_bytes
        if path.stat().st_size > limit:
            result.skip("too large")
            return None
        if kind not in ("pdf", "email") and looks_binary(path):  # .msg is a binary OLE container
            result.skip("binary")
            return None
    except OSError:
        result.skip("unreadable")
        return None
    return kind


def scan(root: Path, max_bytes: int) -> ScanResult:
    result = ScanResult()
    root = root.resolve()
    if root.is_file():
        if kind := check_file(root, max_bytes, result):
            result.files.append((root, kind))
        return result

    specs: list[tuple[Path, pathspec.PathSpec]] = []  # (dir, spec) for ancestors with .gitignore
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        if BROWSER_PROFILE_MARKERS & set(filenames):
            result.skip("browser profile")
            dirnames[:] = []
            continue
        result.dirs.append(here)
        specs = [(d, s) for d, s in specs if here == d or d in here.parents]
        gi = here / ".gitignore"
        if gi.is_file():
            try:
                specs.append((here, pathspec.GitIgnoreSpec.from_lines(gi.read_text(errors="replace").splitlines())))
            except Exception:  # noqa: BLE001 - a broken .gitignore shouldn't stop the scan
                pass

        def ignored(p: Path, is_dir: bool) -> bool:
            for d, spec in specs:  # noqa: B023 - called within this iteration
                rel = p.relative_to(d).as_posix() + ("/" if is_dir else "")
                if spec.match_file(rel):
                    return True
            return False

        keep = []
        for name in sorted(dirnames):
            p = here / name
            if name in SKIP_DIRS or p.is_symlink():
                result.skip("excluded directory")
            elif ignored(p, True):
                result.skip("gitignored")
            else:
                keep.append(name)
        dirnames[:] = keep

        for name in sorted(filenames):
            p = here / name
            if p.is_symlink():
                result.skip("symlink")
            elif ignored(p, False):
                result.skip("gitignored")
            elif kind := check_file(p, max_bytes, result):
                result.files.append((p, kind))
    return result
