"""Application factory, authentication boundary, and request diagnostics."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from secrets import compare_digest
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from decisionflow.api.documents import router as documents_router
from decisionflow.api.knowledge import router as knowledge_router
from decisionflow.api.memory import router as memory_router
from decisionflow.api.projects import router as projects_router
from decisionflow.api.research import router as research_router
from decisionflow.api.runs import router as runs_router
from decisionflow.config import Settings
from decisionflow.knowledge.retrieval import RetrievalService
from decisionflow.logging import configure_logging
from decisionflow.persistence.database import Database

logger = logging.getLogger("decisionflow.http")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


class RequestBoundary:
    """Authenticate every HTTP route except exact liveness; log safe metadata."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = perf_counter()
        headers = Headers(scope=scope)
        candidate = headers.get("x-request-id", "")
        request_id = candidate if REQUEST_ID.fullmatch(candidate) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        status = 500
        response_started = False
        error_type: str | None = None

        async def send_response(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            authorization = headers.getlist("authorization")
            scheme, _, supplied = (authorization[0] if len(authorization) == 1 else "").partition(
                " "
            )
            authorized = (
                compare_digest(supplied.encode(), self.token) and scheme.lower() == "bearer"
            )
            if scope["path"] != "/health" and not authorized:
                response = JSONResponse(
                    {"detail": "Unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send_response)
            else:
                await self.app(scope, receive, send_response)
        except Exception as exc:
            error_type = type(exc).__name__
            if response_started:
                raise
            await JSONResponse({"detail": "Internal server error"}, status_code=500)(
                scope, receive, send_response
            )
        finally:
            route = scope.get("route")
            logger.info(
                "http_request",
                extra={
                    "request_id": request_id,
                    "method": scope["method"],
                    "route": getattr(route, "path", "unmatched"),
                    "status": status,
                    "duration_ms": round((perf_counter() - started) * 1000, 3),
                    "error_type": error_type,
                },
            )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Require an operator token at API startup, even in mock mode."""
    settings = settings if settings is not None else Settings()
    if (
        settings.operator_api_token is None
        or not settings.operator_api_token.get_secret_value().strip()
    ):
        raise ValueError("OPERATOR_API_TOKEN is required to start the API")
    configure_logging()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        database = Database(settings)
        application.state.database = database
        application.state.knowledge = RetrievalService(database, settings)
        # Startup validates readiness but leaves liveness available on dependency failure.
        application.state.startup_ready = await database.ready()
        try:
            yield
        finally:
            await database.close()
            application.state.database = None
            application.state.knowledge = None

    app = FastAPI(
        title="DecisionFlow", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.include_router(projects_router)
    app.include_router(memory_router)
    app.include_router(knowledge_router)
    app.include_router(documents_router)
    app.include_router(runs_router)
    app.include_router(research_router)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        return JSONResponse({"detail": "Database unavailable"}, status_code=503)

    @app.exception_handler(asyncio.TimeoutError)
    async def database_timeout(request: Request, exc: TimeoutError) -> JSONResponse:
        return JSONResponse({"detail": "Database unavailable"}, status_code=503)

    app.add_middleware(RequestBoundary, token=settings.operator_api_token.get_secret_value())

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        database: Database | None = getattr(app.state, "database", None)
        healthy = database is not None and await database.ready()
        return JSONResponse(
            {"status": "ready" if healthy else "not_ready"}, status_code=200 if healthy else 503
        )

    @app.get("/openapi.json", include_in_schema=False)
    async def schema() -> JSONResponse:
        document = app.openapi()
        document.setdefault("components", {}).setdefault("securitySchemes", {})["OperatorToken"] = {
            "type": "http",
            "scheme": "bearer",
        }
        document["security"] = [{"OperatorToken": []}]
        document["paths"]["/health"]["get"]["security"] = []
        return JSONResponse(document)

    @app.get("/docs", include_in_schema=False)
    async def docs() -> Response:
        # Embed the schema so the browser need not authenticate a second fetch.
        # The docs request itself still requires an Authorization header.
        schema_response = await schema()
        document = json.dumps(json.loads(bytes(schema_response.body))).replace("<", "\\u003c")
        html = get_swagger_ui_html(openapi_url="/openapi.json", title="DecisionFlow API")
        return HTMLResponse(
            bytes(html.body).decode().replace("url: '/openapi.json',", f"spec: {document},")
        )

    return app
