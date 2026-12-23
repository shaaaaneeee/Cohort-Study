"""The MCP server app: the cohort-builder tools at /mcp, plus /health."""

import logging
from collections.abc import Callable, Sequence
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import __version__
from app.config import Settings, get_settings
from app.db import databricks_runner
from app.logs import configure_logging, request_logging
from app.mcp_server import build_mcp

log = logging.getLogger(__name__)


class BearerToken:
    """Require "Authorization: Bearer <token>" on /mcp when MCP_TOKEN is set."""

    def __init__(self, app: ASGIApp, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = dict(scope.get("headers") or [])
        if scope["type"] == "http" and headers.get(b"authorization") != self.expected:
            await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    run: Callable[[str], tuple[list[str], Sequence[Any]]] | None = None,
    dialect: Any = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    run = run or databricks_runner(settings)
    from app.cohort import DATABRICKS
    mcp = build_mcp(run, dialect or DATABRICKS, settings.output_schemas)

    app = FastAPI(title="Cohort builder MCP server", version=__version__,
                  docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            run("SELECT 1")
            status = "ok"
        except Exception:
            log.warning("health check: warehouse unavailable", exc_info=True)
            status = "unavailable"
        return JSONResponse(status_code=200 if status == "ok" else 503,
                            content={"status": status, "version": __version__})

    app.middleware("http")(request_logging)
    if settings.cors_origins:
        # Genie Code calls /mcp from the workspace page in the browser.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["*"],  # Genie Code sends Databricks headers beyond the MCP ones
            allow_credentials=True,
            expose_headers=["X-Request-ID", "Mcp-Session-Id"],
            max_age=600,
        )
    endpoint: ASGIApp = mcp
    if settings.mcp_token:
        endpoint = BearerToken(mcp, settings.mcp_token.get_secret_value())
    app.mount("/mcp", endpoint)
    app.add_middleware(TrailingSlash)
    return app


class TrailingSlash:
    """Serves POST /mcp as /mcp/ instead of redirecting (a redirect behind a proxy can point
    at the wrong host, and some clients drop the Authorization header when they follow it)."""

    def __init__(self, app: ASGIApp, path: str = "/mcp"):
        self.app, self.path = app, path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == self.path:
            scope = {**scope, "path": self.path + "/", "raw_path": (self.path + "/").encode()}
        await self.app(scope, receive, send)
