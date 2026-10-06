"""Command line: `serve` runs the service; every other command is an HTTP client of it."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .config import config_path, load_settings


def _client() -> httpx.Client:
    return httpx.Client(base_url=load_settings().url, timeout=60)


def _call(method: str, path: str, **kw) -> dict:
    try:
        r = _client().request(method, path, **kw)
    except httpx.ConnectError:
        sys.exit(f"semantic-map service not reachable at {load_settings().url} - start it with "
                 "`semantic-map serve`")
    if r.status_code >= 400:
        sys.exit(f"error {r.status_code}: {r.text}")
    return r.json()


def cmd_add(args) -> None:
    out = _call("POST", "/api/roots", json={"path": args.path})
    print(f"added {out['root']['path']} (job {out['job_id']})")
    if args.wait:
        _wait(out["job_id"])


def _wait(job_id: int) -> None:
    while True:
        job = next(j for j in _call("GET", "/api/jobs", params={"limit": 200}) if j["id"] == job_id)
        print(f"\r{job['status']}: {job['done']}/{job['total']} {(job['current'] or '')[-60:]:<60}",
              end="", flush=True)
        if job["status"] in ("done", "failed", "cancelled"):
            print()
            print(json.dumps(job["summary"], indent=2) if job["summary"] else "")
            for e in job["errors"] or []:
                print("  !", e)
            return
        time.sleep(1)


def _service_up(url: str) -> bool:
    try:
        return httpx.get(f"{url}/api/status", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _ask(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f"{prompt} [Y/n] ").strip().lower() in ("", "y", "yes")


def cmd_quickstart(args) -> None:
    """One command from nothing to an MCP-ready index of a folder (and all its subfolders)."""
    s = load_settings()
    folder = args.folder
    if not folder:
        if not sys.stdin.isatty():
            sys.exit("usage: semantic-map quickstart FOLDER")
        folder = input("Folder to index (all subfolders are included) [.]: ").strip() or "."
    root = Path(folder).expanduser().resolve()
    if not root.exists():
        sys.exit(f"not found: {root}")

    # 1. Model server and embedding model.
    print(f"1/5 model server: {s.ollama_url}")
    try:
        httpx.get(f"{s.ollama_url}/api/version", timeout=3).raise_for_status()
    except httpx.HTTPError:
        sys.exit("   Ollama is not reachable. Install it from https://ollama.com and start it, "
                 "or set embed_backend/openai_base_url in the config.")
    tags = [m["name"] for m in httpx.get(f"{s.ollama_url}/api/tags", timeout=5).json()["models"]]
    if not any(t.split(":")[0] == s.embed_model.split(":")[0] for t in tags):
        if not _ask(f"   embedding model {s.embed_model!r} is missing - pull it now?", args.yes):
            sys.exit(f"   run: ollama pull {s.embed_model}")
        subprocess.run(["ollama", "pull", s.embed_model], check=True)
    print(f"   ok - embedding model {s.embed_model}")

    # 2. Web UI assets (only needed in a source checkout; installed wheels ship them).
    dist = Path(__file__).parent / "web_dist" / "index.html"
    web_src = Path(__file__).resolve().parents[2] / "web"
    print("2/5 web UI")
    if dist.exists():
        print("   ok - built")
    elif (web_src / "package.json").exists() and shutil.which("npm"):
        print("   building (npm install && npm run build) ...")
        subprocess.run(["npm", "install", "--silent"], cwd=web_src, check=True)
        subprocess.run(["npm", "run", "build", "--silent"], cwd=web_src, check=True)
    else:
        print("   not built (needs Node/npm) - search, MCP and CLI still work")

    # 3. The service (started in the background if it isn't running).
    print(f"3/5 service: {s.url}")
    if not _service_up(s.url):
        s.data_dir.mkdir(parents=True, exist_ok=True)
        log = (s.data_dir / "service.log").open("a")
        subprocess.Popen([sys.executable, "-m", "semantic_map", "serve"], stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        for _ in range(60):
            if _service_up(s.url):
                break
            time.sleep(0.5)
        else:
            sys.exit(f"   service did not start - see {s.data_dir / 'service.log'}")
        print(f"   started in the background (log: {s.data_dir / 'service.log'})")
    else:
        print("   ok - already running")

    # 4. Ingest the folder tree.
    print(f"4/5 indexing {root} (and all subfolders)")
    out = _call("POST", "/api/roots", json={"path": str(root)})
    _wait(out["job_id"])

    # 5. Connect agents.
    mcp_url = f"{s.url}/mcp"
    print(f"5/5 MCP server: {mcp_url}")
    if args.register_claude:
        if shutil.which("claude"):
            subprocess.run(["claude", "mcp", "add", "--transport", "http", "--scope", "user",
                            "semantic-map", mcp_url], check=False)
        else:
            print("   `claude` not found on PATH - skipped registration")
    st = _call("GET", "/api/status")
    print(f"""
Ready: {st['sources']:,} files, {st['sections']:,} sections indexed.

  Web UI        {s.url}
  Claude Code   claude mcp add --transport http semantic-map {mcp_url}
  Other clients any MCP client with streamable HTTP: {mcp_url}
  Tools         find, read, related, overview, add, link, unlink, status
  Try it        semantic-map find "what did I write about ..."
""")


def cmd_find(args) -> None:
    out = _call("GET", "/api/find", params={"q": args.query, "k": args.k, "mode": args.mode})
    if args.json:
        print(json.dumps(out, indent=2))
        return
    for i, f in enumerate(out["results"], 1):
        print(f"{i}. {f['path']}  ({f['score']:.4f})")
        for s in f["sections"]:
            head = f" [{s['heading']}]" if s["heading"] else ""
            print(f"   #{s['section_id']} L{s['lines']}{head} {'+'.join(s['channels'])}")
            print(f"      {s['snippet'][:160]}")


def cmd_read(args) -> None:
    print(_call("GET", f"/api/sections/{args.section_id}")["text"])


def cmd_status(args) -> None:
    print(json.dumps(_call("GET", "/api/status"), indent=2))


def cmd_doctor(args) -> None:
    """Check the things that silently go wrong: model server, model, GPU, embedding dims."""
    s = load_settings()
    ok = True

    def check(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok &= good
        print(f"{'✓' if good else '✗'} {name}: {detail}")

    print(f"config file: {config_path()} ({'found' if config_path().exists() else 'not found, using defaults'})")
    print(f"data dir:    {s.data_dir}")
    if s.embed_backend == "ollama":
        try:
            v = httpx.get(f"{s.ollama_url}/api/version", timeout=3).json()["version"]
            check("ollama", True, f"{s.ollama_url} version {v}")
            tags = [m["name"] for m in httpx.get(f"{s.ollama_url}/api/tags", timeout=5).json()["models"]]
            have = any(t.split(":")[0] == s.embed_model.split(":")[0] for t in tags)
            check("embedding model", have, s.embed_model + ("" if have else f" missing - run `ollama pull {s.embed_model}`"))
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
    try:
        st = httpx.get(f"{s.url}/api/status", timeout=3).json()
        check("service", True, f"{s.url} - {st['sources']} sources, {st['sections']} sections")
    except httpx.HTTPError:
        check("service", False, f"{s.url} not running")
    sys.exit(0 if ok else 1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="semantic-map", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the service (HTTP API, MCP at /mcp, web UI)")
    p = sub.add_parser("quickstart", help="check setup, start the service, index a folder tree, "
                                          "print how to connect agents")
    p.add_argument("folder", nargs="?", help="folder to index (prompted if omitted)")
    p.add_argument("-y", "--yes", action="store_true", help="answer yes (e.g. pull a missing model)")
    p.add_argument("--register-claude", action="store_true",
                   help="register the MCP server with Claude Code (`claude mcp add`, user scope)")
    p = sub.add_parser("add", help="add a file or folder")
    p.add_argument("path")
    p.add_argument("--wait", action="store_true", help="wait for the ingest job to finish")
    p = sub.add_parser("find", help="search")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=8)
    p.add_argument("--mode", default="semantic", choices=["semantic", "auto", "hybrid", "keyword"])
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("read", help="print a section")
    p.add_argument("section_id", type=int)
    sub.add_parser("status", help="index status")
    sub.add_parser("doctor", help="check model server, model, GPU and service")
    args = ap.parse_args()

    if args.cmd == "serve":
        from .app import serve
        serve()
    else:
        {"quickstart": cmd_quickstart, "add": cmd_add, "find": cmd_find, "read": cmd_read, "status": cmd_status,
         "doctor": cmd_doctor}[args.cmd](args)


if __name__ == "__main__":
    main()
