"""MCP tools for agents: pointers and short snippets, never long generated text."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from starlette.concurrency import run_in_threadpool

from . import search
from .engine import Engine
from .relate import Relations

INSTRUCTIONS = """semantic-map indexes this project's files (code, docs, notes, emails, PDFs) and
links them by meaning; the index updates itself when files change. Use `find` to locate the
few files/sections relevant to a task before opening anything (it handles both questions and
exact names); then `read` just the sections you need. Results are pointers (path, line range,
section id) with short snippets - open the file yourself if you need more. If `find` says
nothing clearly relevant was found, the project most likely doesn't contain it. `overview`
and `related` take a `scope` folder to look at one part of the project."""


def build_mcp(engine: Engine, relations: Relations) -> MCPServer:
    mcp = MCPServer("semantic-map", instructions=INSTRUCTIONS)

    @mcp.tool()
    async def find(query: str, k: int = 8, mode: str = "rare", scope: str | None = None) -> str:
        """Find files and sections relevant to a query, by meaning and keywords.

        Args:
            query: natural-language description or keywords (names, error strings work too).
            k: maximum number of files to return.
            mode: "rare" (default: by meaning, plus exact matches for the query's rare words,
                names and identifiers - works for questions and for lookups), "semantic"
                (meaning only), "hybrid" (meaning + all words), or "keyword".
            scope: optional folder path - only search files under it.
        Returns ranked files, each with up to 3 matching sections as
        `#section_id Lstart-end heading (channels): snippet` - pass the id to `read`.
        A first line warns when the best match is weak or nothing looks relevant - then the
        project probably doesn't contain what you're looking for.
        """
        out = await run_in_threadpool(lambda: search.find(engine, query, k, mode, scope=scope))
        return search.format_find(out)

    @mcp.tool()
    async def read(section_id: int | None = None, path: str | None = None,
                   start_line: int | None = None, end_line: int | None = None) -> str:
        """Read one section by id, or a line range of an indexed file (as indexed).

        Pass either section_id, or path with start_line and end_line.
        """
        if section_id is not None:
            out = await run_in_threadpool(search.read_section, engine, section_id)
        elif path and start_line and end_line:
            out = await run_in_threadpool(search.read_lines, engine, path, start_line, end_line)
        else:
            return "error: pass section_id, or path + start_line + end_line"
        if not out:
            return "error: not found"
        head = f" {out['heading']}" if out.get("heading") else ""
        return f"{out['path']} L{out['start_line']}-{out['end_line']}{head}\n\n{out['text']}"

    def resolve(path: str | None, source_id: int | None, section_id: int | None) -> int | None:
        if source_id is not None:
            return source_id
        if section_id is not None:
            return engine.db.scalar("SELECT source_id FROM sections WHERE id=?", (section_id,))
        if path:
            exact = engine.db.scalar("SELECT id FROM sources WHERE path=?", (path,))
            if exact:
                return exact
            rows = engine.db.all("SELECT id FROM sources WHERE path LIKE ? LIMIT 2", (f"%{path}",))
            return rows[0]["id"] if len(rows) == 1 else None
        return None

    @mcp.tool()
    async def related(path: str | None = None, source_id: int | None = None,
                      section_id: int | None = None, k: int = 8, scope: str | None = None) -> str:
        """Files related by meaning to a file (by path, path suffix, or source id) or to the
        file containing a section id - each with the reason and the closest section pair.
        Also lists links the user made by hand. `scope`: only consider files under this
        folder (absolute or relative to the project, e.g. "docs/")."""
        sid = resolve(path, source_id, section_id)
        if sid is None:
            return "error: file not found in the index (give a full path or a unique path suffix)"
        out = await run_in_threadpool(relations.related, sid, k, scope)
        here = engine.db.scalar("SELECT path FROM sources WHERE id=?", (sid,))
        lines = [(f"Related to {here} by meaning (computed; 'strong' = similarity above this "
                  f"corpus's baseline {out['threshold']}):")]
        for r in out["related"]:
            e = r["evidence"]
            mark = "strong" if r["linked"] else "weak"
            topics = f"; shared topics: {' | '.join(r['shared_topics'])}" if r.get("shared_topics") else ""
            lines.append(f"- {r.get('path')} sim {r['similarity']:.2f} ({mark}): {r.get('reason', '')}; "
                         f"sections #{e['section']} ↔ #{e['other_section']}{topics}")
        if out["manual"]:
            lines.append("Links the user made by hand:")
        for m in out["manual"]:
            lines.append(f"- {m['path']} (manual link #{m['id']}): {m['note'] or 'no note'}")
        return "\n".join(lines)

    @mcp.tool()
    async def overview(scope: str | None = None) -> str:
        """A compact map of the project: topic clusters with their most central files, and
        topics spanning several files. `scope`: only the files under this folder (absolute
        or relative to the project, e.g. "emails/")."""
        out = await run_in_threadpool(lambda: relations.overview(scope=scope))
        where = f" under {scope}" if scope else ""
        if not out.get("files"):
            return f"No indexed files{where}."
        lines = [f"{out.get('files', 0)} files{where} in {len(out['clusters'])} clusters:"]
        for c in out["clusters"]:
            lines.append(f"[{c['label']}] {c['files']} files, e.g. " + "; ".join(c["examples"][:4]))
        if out.get("topics"):
            lines.append("\nTopics spanning several files (most coherent first):")
            for t in out["topics"][:15]:
                lines.append(f"- {t['label']} ({t['files']} files, coherence {t['coherence']}): "
                             + "; ".join(p for p in t["examples"] if p))
        return "\n".join(lines)

    @mcp.tool()
    async def link(a: str, b: str, note: str = "") -> str:
        """Record a manual link between two indexed files (paths or unique path suffixes)."""
        ia, ib = resolve(a, None, None), resolve(b, None, None)
        if ia is None or ib is None:
            return "error: both files must be in the index (full path or unique suffix)"
        row = await run_in_threadpool(relations.link, ia, ib, note)
        engine.events.publish({"type": "links_changed"})
        return f"linked (link #{row['id']})"

    @mcp.tool()
    async def unlink(link_id: int) -> str:
        """Remove a manual link by its id (shown by `related`)."""
        ok = await run_in_threadpool(relations.unlink, link_id)
        return "removed" if ok else "error: no such link"

    @mcp.tool()
    async def add(path: str) -> dict:
        """Add a file or folder to the index (runs in the background; returns a job id)."""
        try:
            out = await run_in_threadpool(engine.add_path, path)
        except FileNotFoundError:
            return {"error": f"path not found: {path}"}
        except PermissionError as e:
            return {"error": str(e)}
        return {"job_id": out["job_id"], "root": out["root"]["path"]}

    @mcp.tool()
    async def status() -> dict:
        """Index size, active build (embedding model), running jobs, model server health."""
        return await run_in_threadpool(engine.status)

    return mcp
