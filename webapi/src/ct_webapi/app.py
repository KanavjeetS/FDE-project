"""The BFF application: every router under /api, the error shapes, the pool and the action client.

`create_app(settings)` is what `python -m ct_webapi` serves on 127.0.0.1 (see __main__.py). Tests
pass a fake pool and a fake action client. The pool is opened at start and closed at stop.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError

from ct_webapi import __version__, db
from ct_webapi.actions_client import ActionsClient
from ct_webapi.auth import Revocations
from ct_webapi.config import Settings
from ct_webapi.errors import ApiError, api_error_handler, validation_handler
from ct_webapi.limits import BURST, RATE_PER_S, BodyLimit, TokenBucket
from ct_webapi.local_boundary import LocalDevBoundary
from ct_webapi.routes import (
    actions,
    admin,
    events,
    exceptions,
    inbox,
    purchase_orders,
    session,
    suppliers,
)


def create_app(
    settings: Settings,
    *,
    pool: Any | None = None,
    actions: ActionsClient | None = None,
) -> FastAPI:
    owned_pool: Any = pool if pool is not None else db.make_pool(settings)
    client = (
        actions
        if actions is not None
        else ActionsClient(settings.actions_url, settings.actions_token)
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        owned_pool.open()
        try:
            yield
        finally:
            owned_pool.close()
            client.close()

    app = FastAPI(
        title="ct-webapi",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.pool = owned_pool
    app.state.actions = client
    app.state.chain_cache = None
    app.state.revoked = Revocations()
    app.state.buckets = {
        "precheck": TokenBucket(rate=RATE_PER_S, burst=BURST),
        "session": TokenBucket(rate=RATE_PER_S, burst=BURST),
    }
    app.add_middleware(BodyLimit)
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    for router in _routers():
        app.include_router(router)

    @app.middleware("http")
    async def _headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(LocalDevBoundary)  # outermost: reject before parsing, DB or session mint
    return app


async def _api_error(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, ApiError):
        raise TypeError("api error handler got another exception")
    return await api_error_handler(request, exc)


async def _validation_error(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, RequestValidationError):
        raise TypeError("validation handler got another exception")
    return await validation_handler(request, exc)


def _routers() -> list[Any]:
    return [
        session.router,
        inbox.router,
        exceptions.router,
        events.router,
        suppliers.router,
        purchase_orders.router,
        admin.router,
        actions.router,
    ]
