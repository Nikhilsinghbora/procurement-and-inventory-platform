import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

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


app = create_app()
