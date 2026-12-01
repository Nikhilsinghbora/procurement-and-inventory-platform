import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api.routes import (
    audit,
    auth,
    inventory,
    materials,
    org,
    performance,
    procurement,
    purchasing,
    receiving,
    requisitions,
    rfqs,
    suppliers,
    system,
    users,
)
from app.core.config import get_settings
from app.core.context import client_ip_var, request_id_var
from app.core.db import engine
from app.core.errors import register_error_handlers


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.5.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request_id_var.set(rid)
        client_ip_var.set(request.client.host if request.client else None)
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response

    register_error_handlers(app)

    @app.exception_handler(IntegrityError)
    async def _integrity(_: Request, exc: IntegrityError):
        # Concurrent duplicate (e.g. same idempotency key / unique code) or DB constraint hit.
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "integrity_conflict",
                    "message": "The request conflicts with existing data or a data-integrity rule",
                    "details": {
                        "constraint": getattr(
                            getattr(exc.orig, "diag", None), "constraint_name", None
                        )
                    },
                }
            },
        )

    def _busy(code: str, message: str) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            headers={"Retry-After": "2"},
            content={"error": {"code": code, "message": message, "details": {}}},
        )

    @app.exception_handler(PoolTimeout)
    async def _pool_timeout(_: Request, exc: PoolTimeout):
        # Every DB connection of this worker is busy: fail fast and let the client retry,
        # instead of a 500 after a long wait (load test, decisions D58).
        return _busy("server_busy", "The server is busy. Please retry in a moment.")

    @app.exception_handler(OperationalError)
    async def _db_unavailable(_: Request, exc: OperationalError):
        # Connection lost / database unreachable: transient, not a business-rule violation.
        return _busy("database_unavailable", "The database is temporarily unavailable.")

    @app.exception_handler(DBAPIError)
    async def _dbapi(_: Request, exc: DBAPIError):
        # e.g. the append-only trigger rejecting an UPDATE/DELETE on ledger/audit tables
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "database_rule_violation",
                    "message": str(
                        getattr(exc.orig, "diag", None)
                        and exc.orig.diag.message_primary
                        or "Database rule violation"
                    ),
                    "details": {},
                }
            },
        )

    for module in (
        auth,
        users,
        org,
        materials,
        inventory,
        audit,
        requisitions,
        procurement,
        suppliers,
        rfqs,
        purchasing,
        receiving,
        performance,
        system,
    ):
        app.include_router(module.router, prefix="/api/v1")

    @app.get("/api/health", tags=["health"])
    def health():
        with engine.connect() as conn:
            conn.execute(text("select 1"))
        return {"status": "ok"}

    return app


# uvicorn configures only its own loggers; without this, the app's INFO lines (emails sent
# with the log backend, password-reset links in dev) are dropped.
for _name in ("app", "apex"):
    _log = logging.getLogger(_name)
    if not _log.handlers:
        _h = logging.StreamHandler()
        _h.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        _log.addHandler(_h)
        _log.setLevel(logging.INFO)

app = create_app()
