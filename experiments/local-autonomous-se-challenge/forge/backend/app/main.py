"""Forge CI/CD API — application factory and wiring.

Run with: uvicorn app.main:app
"""

from __future__ import annotations

import contextlib
import logging
import secrets as pysecrets
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.bootstrap import ensure_admin
from app.config import Settings, get_settings
from app.database import Database
from app.executor import Executor
from app.loghub import LogHub
from app.otel import setup_tracing, shutdown_tracing
from app.pipelines import PipelineError
from app.runners import make_runner
from app.routers import auth, logs, pipelines, projects, runs, secrets, sbom, system, users
from app.security import RateLimiter
from app.vault import SecretVault, VaultError

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    async def lifespan(application: FastAPI) -> None:  # type: ignore[no-untyped-def]
        setup_tracing(settings, application)
        await application.state.database.init()
        async with application.state.database.session() as session:
            await ensure_admin(session, settings)

        if settings.master_key:
            vault = SecretVault.from_b64(settings.master_key)
        else:
            vault = SecretVault.ephemeral()
            log.warning(
                "FORGE_MASTER_KEY not set — using an ephemeral vault key; "
                "stored secrets will NOT survive a restart"
            )

        hub = LogHub()
        runner = make_runner(settings)
        executor = Executor(application.state.database, settings, vault, hub, runner)
        await executor.recover_stale()

        application.state.vault = vault
        application.state.hub = hub
        application.state.runner = runner
        application.state.executor = executor
        log.info("forge api ready (runner=%s, db=%s)", runner.name,
                 settings.database_url.split("://")[0])
        try:
            yield  # type: ignore[unreachable]  # lifespan continuation
        finally:
            await executor.stop()
            await application.state.database.dispose()
            shutdown_tracing()

    app = FastAPI(
        title="Forge CI/CD API",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.database = Database(settings.database_url)
    app.state.limiter = RateLimiter(settings.login_rate_limit, 60.0)

    # --- middleware ---
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # --- error handling (no stack traces leak to clients) ---
    @app.exception_handler(PipelineError)
    async def pipeline_error_handler(request: Request, exc: PipelineError):
        return JSONResponse(status_code=400, content={
            "detail": "invalid pipeline definition", "errors": exc.errors,
        })

    @app.exception_handler(VaultError)
    async def vault_error_handler(request: Request, exc: VaultError):
        log.error("vault error: %s", exc)
        return JSONResponse(status_code=500, content={"detail": "secret vault error"})

    @app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "internal server error"})

    # --- health ---
    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    async def readyz(request: Request):
        try:
            async with request.app.state.database.session() as session:
                await session.execute(text("SELECT 1"))
            return {"status": "ready"}
        except Exception:
            return JSONResponse(status_code=503, content={"status": "not ready"})

    # --- routers ---
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(users.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")
    app.include_router(pipelines.router, prefix="/api/v1")
    app.include_router(runs.router, prefix="/api/v1")
    app.include_router(secrets.router, prefix="/api/v1")
    app.include_router(logs.router, prefix="/api/v1")
    app.include_router(sbom.router, prefix="/api/v1")
    app.include_router(system.router, prefix="/api/v1")
    app.include_router(logs.ws_router)  # /ws/runs/{run_id}

    return app


app = create_app()