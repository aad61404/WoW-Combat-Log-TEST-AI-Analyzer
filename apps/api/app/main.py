"""
FastAPI application entry point.

Provides REST API for the WoW Combat Log AI Analyzer.
"""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.requests import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import engine, get_session
from app.migrations import require_current_schema
from app.routers import demo, reports
from app.services.wcl_client import WCLClient

logger = logging.getLogger(__name__)
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
EXPOSED_HEADERS = ["X-Request-ID"]

# Global WCL client instance (shared across requests)
wcl_client: WCLClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle — startup and shutdown."""
    global wcl_client
    async with engine.connect() as connection:
        await connection.run_sync(require_current_schema)
    wcl_client = WCLClient()
    logger.info("WCL client initialized")
    try:
        yield
    finally:
        client = wcl_client
        wcl_client = None
        if client:
            await client.close()
            logger.info("WCL client closed")
        await engine.dispose()


app = FastAPI(
    title="WoW Combat Log AI Analyzer",
    description=(
        "Analyze Warcraft Logs reports with deterministic rule-based analysis "
        "and AI-powered coaching."
    ),
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, _exc: Exception):
    """Return a correlated public error while the middleware records the traceback."""
    request_id = getattr(request.state, "request_id", uuid4().hex)
    headers = {"X-Request-ID": request_id}
    origin = request.headers.get("origin")
    if origin in settings.cors_origins:
        # ServerErrorMiddleware creates this response outside normal CORS handling.
        headers.update(
            {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Expose-Headers": ", ".join(EXPOSED_HEADERS),
                "Vary": "Origin",
            }
        )
    return JSONResponse(
        status_code=500,
        content={"detail": "服務發生未預期錯誤，請稍後重試。", "request_id": request_id},
        headers=headers,
    )


# CORS middleware for frontend dev server
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=EXPOSED_HEADERS,
)


@app.middleware("http")
async def request_observability(request: Request, call_next):
    """Attach a safe correlation ID and log one bounded-cardinality request summary."""
    supplied_id = request.headers.get("x-request-id", "")
    request_id = supplied_id if REQUEST_ID_PATTERN.fullmatch(supplied_id) else uuid4().hex
    request.state.request_id = request_id
    started = perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        route = getattr(request.scope.get("route"), "path", "<unmatched>")
        logger.exception(
            "request_failed request_id=%s method=%s route=%s duration_ms=%.1f",
            request_id,
            request.method,
            route,
            (perf_counter() - started) * 1000,
        )
        raise
    route = getattr(request.scope.get("route"), "path", "<unmatched>")
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request_complete request_id=%s method=%s route=%s status=%d duration_ms=%.1f",
        request_id,
        request.method,
        route,
        response.status_code,
        (perf_counter() - started) * 1000,
    )
    return response


# Include routers
app.include_router(reports.router)
app.include_router(demo.router)


@app.get("/api/health")
async def health_check():
    """Process liveness check; it intentionally does not depend on the database."""
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/ready")
async def readiness_check(
    session: Annotated[AsyncSession, Depends(get_session)],
):
    """Readiness check used by orchestrators before routing application traffic."""
    try:
        await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        logger.warning("Readiness database check failed (%s)", type(exc).__name__)
        raise HTTPException(503, "服務尚未就緒，請稍後重試。") from exc
    return {"status": "ready", "database": "ok"}


@app.get("/api/status")
async def service_status():
    """Report configuration presence, never credentials or a connectivity claim."""
    return {
        "wcl_configured": bool(settings.wcl_client_id and settings.wcl_client_secret),
        "gemini_configured": bool(settings.gemini_api_key),
        "demo_available": True,
    }
