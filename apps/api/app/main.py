"""
FastAPI application entry point.

Provides REST API for the WoW Combat Log AI Analyzer.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db import engine
from app.migrations import require_current_schema
from app.routers import demo, reports
from app.services.wcl_client import WCLClient

logger = logging.getLogger(__name__)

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
    yield
    if wcl_client:
        await wcl_client.close()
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

# CORS middleware for frontend dev server
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(reports.router)
app.include_router(demo.router)


@app.get("/api/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/status")
async def service_status():
    """Report configuration presence, never credentials or a connectivity claim."""
    return {
        "wcl_configured": bool(settings.wcl_client_id and settings.wcl_client_secret),
        "gemini_configured": bool(settings.gemini_api_key),
        "demo_available": True,
    }
