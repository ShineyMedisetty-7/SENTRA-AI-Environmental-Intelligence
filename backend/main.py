"""SENTRA FastAPI Application Entrypoint."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import models  # noqa: F401 - ensures all ORM tables register on Base.metadata
from api.ai import router as ai_router
from api.auth import router as auth_router
from api.environment import router as environment_router
from api.events import router as events_router
from api.intelligence import router as intelligence_router
from api.jobs import router as jobs_router
from api.mongo_logs import router as mongo_router
from api.payments import router as payments_router
from api.sensors import router as sensors_router
from api.ssr import router as ssr_router
from api.uploads import router as uploads_router
from api.ws import router as ws_router, ws_manager
from api.zones import router as zones_router
from camera_service import router as camera_router, shutdown_camera
from core.config import settings
from core.middleware import (
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from core.redis_client import redis_store
from core.seed import seed_initial_data
from database import Base, SessionLocal, ensure_schema_compatibility, engine
from services.mongo_service import mongo_repo
from services.scheduler import start_scheduler, stop_scheduler


def init_database() -> None:
    """Create tables, migrate legacy columns safely, and seed baseline rows."""
    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility(engine)
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()


init_database()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ws_manager.set_loop(asyncio.get_running_loop())
    if settings.enable_scheduler:
        start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()
        await asyncio.to_thread(shutdown_camera)


app = FastAPI(
    title=settings.app_name,
    description="SENTRA environmental monitoring and intelligence API",
    version="2.0.0",
    lifespan=lifespan,
)

# Middleware stack (outermost executes first)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# REST, SSR, and WebSocket Routers
app.include_router(auth_router)
app.include_router(events_router)
app.include_router(zones_router)
app.include_router(environment_router)
app.include_router(intelligence_router)
app.include_router(camera_router)
app.include_router(sensors_router)
app.include_router(ai_router)
app.include_router(uploads_router)
app.include_router(mongo_router)
app.include_router(payments_router)
app.include_router(jobs_router)
app.include_router(ssr_router)
app.include_router(ws_router)


@app.get("/")
def root():
    return {
        "project": "SENTRA",
        "version": "2.0.0",
        "status": "running",
        "message": "SENTRA Backend is working",
    }


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "environment": settings.app_env,
        "camera": "/camera/status",
        "events": "/events/",
        "redis": redis_store.ping(),
        "mongodb": mongo_repo.backend,
    }
