"""HTTP API (JSON under /api) used by the web UI and the CLI."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import search
from .engine import Engine
from .relate import Relations

WEB_DIST = Path(__file__).parent / "web_dist"


def _int(request: Request, name: str, default: int) -> int:
    try:
        return int(request.query_params.get(name, default))
    except ValueError:
        raise HTTPException(400, f"{name} must be an integer")


async def _body(request: Request) -> dict:
    try:
        return await request.json()
    except json.JSONDecodeError:
        raise HTTPException(400, "invalid JSON body")


def routes(engine: Engine, relations: Relations) -> list[Route]:
    async def status(request: Request):
        return JSONResponse(await run_in_threadpool(engine.status))

    async def list_sources(request: Request):
        limit, offset = _int(request, "limit", 100), _int(request, "offset", 0)
        q = request.query_params.get("q", "").strip()
        root = request.query_params.get("root")
        where, params = [], []
        if q:
            where.append("path LIKE ?")
            params.append(f"%{q}%")
        if root:
            where.append("root_id = ?")
            params.append(int(root))
        sql_where = f"WHERE {' AND '.join(where)}" if where else ""
        sort = {"path": "path", "size": "size DESC", "updated": "updated_at DESC",
                "sections": "n_sections DESC"}.get(request.query_params.get("sort", "path"), "path")
        rows = engine.db.all(f"SELECT id, root_id, path, kind, size, n_sections, status, error, "
                             f"updated_at FROM sources {sql_where} ORDER BY {sort} LIMIT ? OFFSET ?",
                             (*params, limit, offset))
        total = engine.db.scalar(f"SELECT COUNT(*) FROM sources {sql_where}", params)
        return JSONResponse({"total": total, "items": rows})

    async def get_source(request: Request):
        sid = request.path_params["id"]
        src = engine.db.one("SELECT * FROM sources WHERE id=?", (sid,))
        if not src:
            raise HTTPException(404, "no such source")
        src["sections"] = engine.db.all(
            "SELECT id, ordinal, heading, start_line, end_line, substr(text, 1, 300) AS preview, "
            "length(text) AS chars FROM sections WHERE source_id=? ORDER BY ordinal", (sid,))
        return JSONResponse(src)

    async def delete_source(request: Request):
        ok = await run_in_threadpool(engine.delete_source, request.path_params["id"])
        if not ok:
            raise HTTPException(404, "no such source")
        return JSONResponse({"deleted": True})

    async def list_roots(request: Request):
        return JSONResponse(engine.db.all(
            "SELECT r.*, (SELECT COUNT(*) FROM sources s WHERE s.root_id=r.id) AS sources, "
            "(SELECT COALESCE(SUM(size),0) FROM sources s WHERE s.root_id=r.id) AS bytes "
            "FROM roots r ORDER BY r.path"))

    async def add_root(request: Request):
        body = await _body(request)
        try:
            out = await run_in_threadpool(engine.add_path, body.get("path", ""))
        except FileNotFoundError as e:
            raise HTTPException(404, f"path not found: {e}")
        except PermissionError as e:
            raise HTTPException(403, str(e))
        return JSONResponse(out, status_code=201)

    async def rescan_root(request: Request):
        force = request.query_params.get("force") == "1"
        return JSONResponse({"job_id": engine.rescan(request.path_params["id"], force=force)})

    async def delete_root(request: Request):
        if engine.settings.project is not None:
            raise HTTPException(409, "project mode: the index always covers the whole project")
        n = await run_in_threadpool(engine.delete_root, request.path_params["id"])
        return JSONResponse({"deleted_sources": n})

    async def list_jobs(request: Request):
        rows = engine.db.all("SELECT id FROM jobs ORDER BY id DESC LIMIT ?", (_int(request, "limit", 50),))
        return JSONResponse([engine.jobs.get(r["id"]) for r in rows])

    async def cancel_job(request: Request):
        engine.jobs.cancel(request.path_params["id"])
        return JSONResponse({"cancelled": True})

    async def find(request: Request):
        q = request.query_params.get("q", "").strip()
        if not q:
            raise HTTPException(400, "q is required")
        mode = request.query_params.get("mode", "rare")
        scope = request.query_params.get("scope") or None
        k = _int(request, "k", 10)
        out = await run_in_threadpool(lambda: search.find(engine, q, k, mode, scope=scope))
        return JSONResponse(out)

    async def get_section(request: Request):
        out = await run_in_threadpool(search.read_section, engine, request.path_params["id"])
        if not out:
            raise HTTPException(404, "no such section")
        return JSONResponse(out)

    async def browse(request: Request):
        """List a directory on the service machine (folder picker for adding sources)."""
        raw = request.query_params.get("path") or str(engine.settings.project or Path.home())
        p = Path(raw).expanduser().resolve()
        if not engine.inside_project(p):
            raise HTTPException(403, f"outside the project {engine.settings.project}")
        if not p.is_dir():
            raise HTTPException(404, "not a directory")
        show_hidden = request.query_params.get("hidden") == "1"
        dirs, files = [], 0
        try:
            with os.scandir(p) as it:
                for e in it:
                    if e.name.startswith(".") and not show_hidden:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        dirs.append(e.name)
                    elif e.is_file(follow_symlinks=False):
                        files += 1
        except PermissionError:
            raise HTTPException(403, "permission denied")
        roots = {r["path"] for r in engine.db.all("SELECT path FROM roots")}
        return JSONResponse({"path": str(p), "parent": str(p.parent) if p != p.parent else None,
                             "dirs": sorted(dirs, key=str.lower), "files": files,
                             "is_root": str(p) in roots, "home": str(Path.home())})

    async def folders(request: Request):
        """Folders holding indexed files, up to `depth` levels below each root, with file
        counts - the choices for a scope filter (paths relative to their root)."""
        depth = _int(request, "depth", 2)

        def collect():
            counts: dict[tuple[str, str], int] = {}
            for r in engine.db.all("SELECT r.path AS root, s.path FROM sources s "
                                   "JOIN roots r ON r.id = s.root_id"):
                parts = Path(r["path"]).relative_to(r["root"]).parts[:-1]
                for d in range(1, min(depth, len(parts)) + 1):
                    key = (r["root"], "/".join(parts[:d]))
                    counts[key] = counts.get(key, 0) + 1
            return [{"root": root, "folder": f, "path": f"{root}/{f}", "files": n}
                    for (root, f), n in sorted(counts.items())]
        return JSONResponse(await run_in_threadpool(collect))

    async def related(request: Request):
        out = await run_in_threadpool(relations.related, request.path_params["id"], _int(request, "k", 10),
                                      request.query_params.get("scope") or None)
        return JSONResponse(out)

    async def add_link(request: Request):
        body = await _body(request)
        try:
            out = await run_in_threadpool(relations.link, int(body["a"]), int(body["b"]), body.get("note", ""))
        except (KeyError, ValueError, TypeError) as e:
            raise HTTPException(400, f"need source ids a and b: {e}")
        engine.events.publish({"type": "links_changed"})
        return JSONResponse(out, status_code=201)

    async def delete_link(request: Request):
        ok = await run_in_threadpool(relations.unlink, request.path_params["id"])
        if not ok:
            raise HTTPException(404, "no such link")
        engine.events.publish({"type": "links_changed"})
        return JSONResponse({"deleted": True})

    async def graph(request: Request):
        out = await run_in_threadpool(relations.map, _int(request, "k", 5), _int(request, "max_nodes", 5000),
                                      request.query_params.get("scope") or None)
        return JSONResponse(out)

    async def hypergraph(request: Request):
        scope = request.query_params.get("scope") or None
        return JSONResponse(await run_in_threadpool(lambda: relations.hypergraph(scope=scope)))

    async def topic(request: Request):
        out = await run_in_threadpool(relations.topic, request.path_params["id"])
        if out is None:
            raise HTTPException(404, "no such topic")
        return JSONResponse(out)

    async def overview(request: Request):
        scope = request.query_params.get("scope") or None
        return JSONResponse(await run_in_threadpool(lambda: relations.overview(scope=scope)))

    async def list_builds(request: Request):
        def collect():
            out = []
            for b in engine.builds():
                b["metrics"] = json.loads(b["metrics"]) if b["metrics"] else {}
                b["coverage"] = engine.build_coverage(b["id"])
                out.append(b)
            from .evaluate import load_questions
            qpath = engine.settings.questions_path
            return {"builds": out, "questions": {"path": str(qpath), "count": len(load_questions(qpath))}}
        return JSONResponse(await run_in_threadpool(collect))

    async def create_build(request: Request):
        body = await _body(request)
        model = (body.get("model") or "").strip()
        if not model:
            raise HTTPException(400, "model is required")
        backend = body.get("backend") or engine.settings.embed_backend
        dims = int(body.get("dims") or 0)
        context = body.get("context") or "file"
        name = (body.get("name") or "").strip() or \
            f"{model}{f'-{dims}d' if dims else ''}{'-pathctx' if body.get('context') == 'path' else ''}"
        if engine.db.scalar("SELECT 1 FROM builds WHERE name=?", (name,)):
            raise HTTPException(409, f"a build named {name!r} exists")
        try:
            build = await run_in_threadpool(
                lambda: engine.create_build(name, backend, model, dims, context=context))
        except Exception as e:  # noqa: BLE001 - model unreachable/unknown
            raise HTTPException(400, f"could not use model {model!r}: {e}")
        job_id = engine.jobs.submit("index_build", {"build_id": build["id"]})
        return JSONResponse({"build": build, "job_id": job_id}, status_code=201)

    async def activate_build(request: Request):
        try:
            await run_in_threadpool(engine.activate_build, request.path_params["id"])
        except KeyError:
            raise HTTPException(404, "no such build")
        return JSONResponse({"active": request.path_params["id"]})

    async def index_build(request: Request):
        return JSONResponse({"job_id": engine.jobs.submit("index_build", {"build_id": request.path_params["id"]})})

    async def eval_build(request: Request):
        qpath = engine.settings.questions_path
        if not qpath.exists():
            raise HTTPException(400, f"no eval questions at {qpath}")
        return JSONResponse({"job_id": engine.jobs.submit(
            "eval", {"build_id": request.path_params["id"], "questions": str(qpath)})})

    async def delete_build(request: Request):
        try:
            await run_in_threadpool(engine.delete_build, request.path_params["id"])
        except KeyError:
            raise HTTPException(404, "no such build")
        except ValueError as e:
            raise HTTPException(409, str(e))
        return JSONResponse({"deleted": True})

    async def models(request: Request):
        """Embedding-capable models available on the Ollama server."""
        import httpx

        def collect():
            url = engine.settings.ollama_url
            try:
                tags = httpx.get(f"{url}/api/tags", timeout=5).json()["models"]
            except httpx.HTTPError as e:
                return {"error": f"ollama unreachable: {e}", "models": []}
            out = []
            for m in tags:
                try:
                    info = httpx.post(f"{url}/api/show", json={"model": m["name"]}, timeout=10).json()
                except httpx.HTTPError:
                    continue
                if "embedding" in info.get("capabilities", []):
                    details = info.get("details", {})
                    out.append({"name": m["name"], "size": m.get("size"),
                                "parameters": details.get("parameter_size"),
                                "quantization": details.get("quantization_level")})
            return {"models": out}
        return JSONResponse(await run_in_threadpool(collect))

    def _human_rows() -> list[dict]:
        path = engine.settings.human_questions_path
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]

    def _human_write(rows: list[dict]) -> None:
        path = engine.settings.human_questions_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        tmp.replace(path)

    async def human_list(request: Request):
        return JSONResponse({"path": str(engine.settings.human_questions_path), "items": _human_rows()})

    async def human_add(request: Request):
        """Save a hand-written question with graded sections (2 answers, 1 partly relevant)."""
        import hashlib

        body = await _body(request)
        question = (body.get("question") or "").strip()
        marks = [m for m in body.get("marks", []) if m.get("grade") in (1, 2)]
        if not question or not any(m["grade"] == 2 for m in marks):
            raise HTTPException(400, "need a question and at least one section marked as answering it")
        grades = []
        for m in marks:
            row = engine.db.one("SELECT s.id, s.heading, s.start_line, s.end_line, s.text, src.path FROM "
                                "sections s JOIN sources src ON src.id = s.source_id WHERE s.id=?",
                                (int(m["section_id"]),))
            if row:
                grades.append({"path": row["path"], "start": row["start_line"], "end": row["end_line"],
                               "heading": row["heading"], "section_id": row["id"], "grade": m["grade"],
                               "text_sha": hashlib.sha1(row["text"].encode()).hexdigest()[:16]})
        rows = _human_rows()
        rows.append({"id": f"human-{int(time.time() * 1000)}", "question": question,
                     "note": body.get("note", ""), "grades": grades, "created_at": time.time()})
        await run_in_threadpool(_human_write, rows)
        return JSONResponse(rows[-1], status_code=201)

    async def human_delete(request: Request):
        qid = request.path_params["qid"]
        rows = _human_rows()
        keep = [r for r in rows if r["id"] != qid]
        if len(keep) == len(rows):
            raise HTTPException(404, "no such question")
        await run_in_threadpool(_human_write, keep)
        return JSONResponse({"deleted": True})

    async def events(request: Request):
        q = engine.events.subscribe()

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(event)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                engine.events.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return [
        Route("/api/status", status),
        Route("/api/sources", list_sources),
        Route("/api/sources/{id:int}", get_source),
        Route("/api/sources/{id:int}", delete_source, methods=["DELETE"]),
        Route("/api/roots", list_roots),
        Route("/api/roots", add_root, methods=["POST"]),
        Route("/api/roots/{id:int}/rescan", rescan_root, methods=["POST"]),
        Route("/api/roots/{id:int}", delete_root, methods=["DELETE"]),
        Route("/api/jobs", list_jobs),
        Route("/api/jobs/{id:int}/cancel", cancel_job, methods=["POST"]),
        Route("/api/find", find),
        Route("/api/sections/{id:int}", get_section),
        Route("/api/fs", browse),
        Route("/api/events", events),
        Route("/api/folders", folders),
        Route("/api/sources/{id:int}/related", related),
        Route("/api/links", add_link, methods=["POST"]),
        Route("/api/links/{id:int}", delete_link, methods=["DELETE"]),
        Route("/api/map", graph),
        Route("/api/overview", overview),
        Route("/api/hypergraph", hypergraph),
        Route("/api/topics/{id:int}", topic),
        Route("/api/builds", list_builds),
        Route("/api/builds", create_build, methods=["POST"]),
        Route("/api/builds/{id:int}/activate", activate_build, methods=["POST"]),
        Route("/api/builds/{id:int}/index", index_build, methods=["POST"]),
        Route("/api/builds/{id:int}/eval", eval_build, methods=["POST"]),
        Route("/api/builds/{id:int}", delete_build, methods=["DELETE"]),
        Route("/api/models", models),
        Route("/api/eval/human", human_list),
        Route("/api/eval/human", human_add, methods=["POST"]),
        Route("/api/eval/human/{qid}", human_delete, methods=["DELETE"]),
    ]


async def spa(request: Request) -> Response:
    """Serve the built web UI: hashed assets immutable, index.html never cached."""
    rel = request.path_params.get("path", "")
    if rel.startswith("api/") or rel == "mcp":
        raise HTTPException(404)
    target = (WEB_DIST / rel).resolve()
    if rel and target.is_file() and WEB_DIST.resolve() in target.parents:
        immutable = rel.startswith("assets/")
        return FileResponse(target, headers={
            "Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache"})
    index = WEB_DIST / "index.html"
    if not index.exists():
        return Response("Web UI not built. Run: cd web && npm install && npm run build",
                        media_type="text/plain", status_code=503)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
