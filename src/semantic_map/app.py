"""The service: one Starlette process serving the HTTP API, MCP at /mcp, and the web UI."""

from __future__ import annotations

import contextlib
import logging

from starlette.applications import Starlette
from starlette.routing import Route

from .api import routes, spa
from .config import Settings, load_settings
from .engine import Engine
from .mcp_tools import build_mcp
from .relate import Relations


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or load_settings()
    engine = Engine(settings)
    relations = Relations(engine)
    mcp = build_mcp(engine, relations)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", host=settings.host)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        engine.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            engine.stop()

    app = Starlette(
        routes=[*routes(engine, relations), *mcp_app.routes,
                Route("/", spa), Route("/{path:path}", spa)],
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.relations = relations
    return app


def serve(settings: Settings | None = None) -> None:
    import uvicorn

    settings = settings or load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")
