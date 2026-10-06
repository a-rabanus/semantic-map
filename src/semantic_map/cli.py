"""semantic-map: a semantic index of one project folder, for LLM agents.

Every command works on a project: `--project PATH`, or the current directory. The index
lives in <project>/.semantic-map/ and covers that folder (and its subfolders) only.

  quickstart [PATH]   check setup, index the project, print how to connect agents
  mcp                 MCP server over stdio - what agents (Hermes, Claude Code, ...) run
  serve               web UI + HTTP API + MCP over HTTP for the project
  index               (re)index now, in the foreground
  find / read         search and read from the terminal
  status / doctor     index state / check model server and model

`--global` uses the user-level shared index instead (benchmark and eval tooling).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .config import Settings, config_path, load_settings
from .project import NotAProject, project_settings


def _settings(args) -> Settings:
    if getattr(args, "global_index", False):
        return load_settings()
    try:
        return project_settings(getattr(args, "project", None))
    except NotAProject as e:
        sys.exit(str(e))


def _engine(args):
    from .engine import Engine
    return Engine(_settings(args))


def _exe() -> str:
    """Absolute path of this executable, for agent configs (it may not be on PATH)."""
    here = Path(sys.argv[0])
    if here.name == "semantic-map" and here.exists():
        return str(here.resolve())
    return shutil.which("semantic-map") or str(Path(sys.executable).with_name("semantic-map"))


def _ask(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f"{prompt} [Y/n] ").strip().lower() in ("", "y", "yes")


def _check_model(s: Settings, assume_yes: bool) -> None:
    if s.embed_backend != "ollama":
        return
    try:
        httpx.get(f"{s.ollama_url}/api/version", timeout=3).raise_for_status()
    except httpx.HTTPError:
        sys.exit(f"Ollama is not reachable at {s.ollama_url}. Install it from https://ollama.com "
                 "and start it (or configure an OpenAI-compatible embeddings endpoint).")
    tags = [m["name"] for m in httpx.get(f"{s.ollama_url}/api/tags", timeout=5).json()["models"]]
    if not any(t.split(":")[0] == s.embed_model.split(":")[0] for t in tags):
        if not _ask(f"embedding model {s.embed_model!r} is missing - pull it now?", assume_yes):
            sys.exit(f"run: ollama pull {s.embed_model}")
        subprocess.run(["ollama", "pull", s.embed_model], check=True)


def _index_now(engine, show: bool = True) -> dict | None:
    """Run (or, if another process is the indexer, request) a scan and wait for it."""
    s = engine.settings
    engine.settings.watch = False  # one-shot: no watcher in this process
    engine.start()
    root_id = engine._project_root_id() if s.project else None
    if engine.role == "indexer":
        job_id = engine.startup_job
    else:
        job_id = engine.request_scan(root_id, trigger="index") if root_id else None
        if show:
            print("another process is indexing this project; waiting for it to pick up the scan")
    try:
        while job_id:
            job = engine.jobs.get(job_id)
            if show:
                print(f"\r{job['status']}: {job['done']}/{job['total']} {(job['current'] or '')[-60:]:<60}",
                      end="", flush=True)
            if job["status"] in ("done", "failed", "cancelled"):
                if show:
                    print()
                    for e in job["errors"] or []:
                        print("  !", e)
                return job["summary"]
            time.sleep(0.5)
    finally:
        engine.stop()
    return None


# ---- commands ----------------------------------------------------------------------------------

def cmd_quickstart(args) -> None:
    if args.folder:
        args.project = args.folder
    s = _settings(args)
    print(f"Project: {s.project}\nIndex:   {s.data_dir}\n")
    print("1/3 model server")
    _check_model(s, args.yes)
    print(f"   ok - {s.embed_backend}: {s.embed_model}")
    print("2/3 indexing the project (all subfolders)")
    from .engine import Engine
    engine = Engine(s)
    summary = _index_now(engine)
    st = engine.status()
    print(f"   {st['sources']:,} files, {st['sections']:,} sections"
          + (f"  ({ {k: v for k, v in (summary or {}).items() if k in ('added', 'updated', 'removed')} })"
             if summary else ""))
    exe, proj = _exe(), str(s.project)
    print("3/3 connect your agent - it starts the index itself (stdio MCP), keeps it up to date "
          "while it works, and sees only this project:\n")
    print("  Hermes Agent - add to ~/.hermes/config.yaml:")
    print(f"""    mcp_servers:
      {re.sub(r'[^a-z0-9_]', '_', s.project.name.lower())}_map:
        command: "{exe}"
        args: ["mcp", "--project", "{proj}"]
""")
    print("  Claude Code (run inside the project):")
    print(f"    claude mcp add semantic-map -- {exe} mcp --project {proj}\n")
    print("  Any other MCP client: stdio command")
    print(f"    {exe} mcp --project {proj}\n")
    print(f"  Web UI for you:  {exe} serve --project {proj}")
    if args.register_claude:
        if shutil.which("claude"):
            subprocess.run(["claude", "mcp", "add", "semantic-map", "--", exe, "mcp", "--project", proj],
                           cwd=proj, check=False)
        else:
            print("  (`claude` not on PATH - skipped --register-claude)")


def cmd_mcp(args) -> None:
    """MCP server over stdio for one project. stdout carries the protocol: log to stderr."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .mcp_tools import build_mcp
    from .relate import Relations
    engine = _engine(args)
    mcp = build_mcp(engine, Relations(engine))
    engine.start()  # indexer (watching + catch-up scan) unless another process already is
    try:
        mcp.run("stdio")
    finally:
        engine.stop()


def _free_port(host: str, preferred: int) -> int:
    for port in [preferred, *range(preferred + 1, preferred + 50)]:
        with socket.socket() as sock:
            if sock.connect_ex((host, port)) != 0:
                return port
    raise SystemExit("no free port found")


def cmd_serve(args) -> None:
    s = _settings(args)
    if args.port:
        s.port = args.port
    elif s.project is not None:
        s.port = _free_port(s.host, s.port)
    from .app import serve
    print(f"semantic-map for {s.project or 'the global index'}: {s.url}  (MCP over HTTP: {s.url}/mcp)",
          flush=True)
    serve(s)


def cmd_index(args) -> None:
    summary = _index_now(_engine(args))
    if summary:
        print(json.dumps({k: v for k, v in summary.items() if k != "trigger"}, indent=2))


def cmd_find(args) -> None:
    from .search import find, format_find
    out = find(_engine(args), args.query, k=args.k, mode=args.mode, scope=args.scope)
    if args.json:
        print(json.dumps(out, indent=2))
        return
    if not out["results"]:
        print("no matches (is the project indexed? run `semantic-map index`)")
    elif out.get("confidence") in ("none", "low"):
        print(format_find(out).splitlines()[0])
    for i, f in enumerate(out["results"], 1):
        print(f"{i}. {f['path']}  ({f['score']:.4f})")
        for sec in f["sections"]:
            head = f" [{sec['heading']}]" if sec["heading"] else ""
            print(f"   #{sec['section_id']} L{sec['lines']}{head} {'+'.join(sec['channels'])}")
            print(f"      {sec['snippet'][:160]}")


def cmd_read(args) -> None:
    from .search import read_section
    out = read_section(_engine(args), args.section_id)
    sys.exit("no such section") if out is None else print(out["text"])


def cmd_status(args) -> None:
    st = _engine(args).status()
    st.pop("watch", None)
    print(json.dumps(st, indent=2, default=str))


def cmd_doctor(args) -> None:
    """Check the things that silently go wrong: model server, model, GPU, embedding dims."""
    s = _settings(args)
    ok = True

    def check(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok &= good
        print(f"{'✓' if good else '✗'} {name}: {detail}")

    print(f"user config: {config_path()} ({'found' if config_path().exists() else 'not found, using defaults'})")
    print(f"project:     {s.project or '(global index)'}\nindex dir:   {s.data_dir}")
    if s.embed_backend == "ollama":
        try:
            v = httpx.get(f"{s.ollama_url}/api/version", timeout=3).json()["version"]
            check("ollama", True, f"{s.ollama_url} version {v}")
            tags = [m["name"] for m in httpx.get(f"{s.ollama_url}/api/tags", timeout=5).json()["models"]]
            have = any(t.split(":")[0] == s.embed_model.split(":")[0] for t in tags)
            check("embedding model", have,
                  s.embed_model + ("" if have else f" missing - run `ollama pull {s.embed_model}`"))
            if have:
                from .embed import Embedder
                e = Embedder("ollama", s.embed_model, s.embed_dims, s)
                check("embedding dims", True, f"model {e.model_dims}, stored {e.out_dims}")
                ps = subprocess.run(["ollama", "ps"], capture_output=True, text=True).stdout
                line = next((ln for ln in ps.splitlines() if ln.startswith(s.embed_model.split(":")[0])), "")
                cols = re.split(r"\s{2,}", line.strip())  # columns are separated by 2+ spaces
                check("model placement", "GPU" in line or not shutil.which("nvidia-smi"),
                      f"{cols[3]} ({cols[2]})" if len(cols) > 3 else "not loaded")
        except httpx.HTTPError as e:
            check("ollama", False, f"{s.ollama_url} unreachable ({type(e).__name__})")
    sys.exit(0 if ok else 1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="semantic-map", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def project_args(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--project", help="project folder (default: current directory)")
        p.add_argument("--global", dest="global_index", action="store_true",
                       help="use the user-level shared index instead of a project")
        return p

    p = sub.add_parser("quickstart", help="check setup, index a project, print agent configs")
    p.add_argument("folder", nargs="?", help="project folder (default: current directory)")
    p.add_argument("-y", "--yes", action="store_true", help="answer yes (e.g. pull a missing model)")
    p.add_argument("--register-claude", action="store_true",
                   help="also register the stdio MCP server with Claude Code for this project")
    project_args(p)
    project_args(sub.add_parser("mcp", help="MCP server over stdio (what agents run)"))
    p = project_args(sub.add_parser("serve", help="web UI + HTTP API + MCP over HTTP"))
    p.add_argument("--port", type=int, help="port (default 7341, or the next free one)")
    project_args(sub.add_parser("index", help="(re)index the project now"))
    p = project_args(sub.add_parser("find", help="search"))
    p.add_argument("query")
    p.add_argument("-k", type=int, default=8)
    p.add_argument("--mode", default="rare", choices=["rare", "semantic", "hybrid", "keyword", "auto"])
    p.add_argument("--scope", help="only files under this folder")
    p.add_argument("--json", action="store_true")
    p = project_args(sub.add_parser("read", help="print a section"))
    p.add_argument("section_id", type=int)
    project_args(sub.add_parser("status", help="index status"))
    project_args(sub.add_parser("doctor", help="check model server and model"))
    args = ap.parse_args()
    {"quickstart": cmd_quickstart, "mcp": cmd_mcp, "serve": cmd_serve, "index": cmd_index,
     "find": cmd_find, "read": cmd_read, "status": cmd_status, "doctor": cmd_doctor}[args.cmd](args)


if __name__ == "__main__":
    main()
