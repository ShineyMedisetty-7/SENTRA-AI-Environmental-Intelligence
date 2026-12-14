"""Scheduled background jobs powered by APScheduler."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func

from core.config import BACKEND_DIR
from core.redis_client import redis_store
from database import SessionLocal
from models.event import Event
from models.sensor import SensorReading
from services.mongo_service import mongo_repo

logger = logging.getLogger("sentra.scheduler")

scheduler = AsyncIOScheduler(timezone="UTC")
JOB_HISTORY: dict[str, dict] = {}


def _record_job(job_id: str, result: dict) -> dict:
    entry = {
        "job_id": job_id,
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "result": result,
    }
    JOB_HISTORY[job_id] = entry
    redis_store.set_json(f"job:last:{job_id}", entry, ttl_seconds=3600)
    return entry


def job_cleanup_expired_snapshots() -> dict:
    """Remove camera snapshots older than SNAPSHOT_RETENTION_DAYS."""
    snap_dir = BACKEND_DIR / "data" / "snapshots"
    retention_days = max(1, int(os.getenv("SNAPSHOT_RETENTION_DAYS", "7")))
    cutoff = time.time() - retention_days * 86400
    removed = 0
    if snap_dir.is_dir():
        for path in snap_dir.glob("CAM-1_*.jpg"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return _record_job("cleanup_expired_snapshots", {"removed_files": removed})


def job_check_stale_sensors() -> dict:
    """Check whether ESP32 sensor readings are stale and cache status in Redis."""
    db = SessionLocal()
    try:
        latest_ts = db.query(func.max(SensorReading.recorded_at)).scalar()
        if latest_ts is None:
            result = {"state": "no_readings", "stale": True}
        else:
            if latest_ts.tzinfo is None:
                latest_ts = latest_ts.replace(tzinfo=timezone.utc)
            age_s = round((datetime.now(timezone.utc) - latest_ts).total_seconds(), 2)
            result = {"state": "ok" if age_s < 120 else "stale", "age_seconds": age_s}
        redis_store.set_json("sensors:health_check", result, ttl_seconds=180)
        return _record_job("check_stale_sensors", result)
    finally:
        db.close()


def job_aggregate_daily_metrics() -> dict:
    """Aggregate daily PostgreSQL event counts and persist a summary snapshot in MongoDB."""
    db = SessionLocal()
    try:
        today_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        since = datetime.now(timezone.utc) - timedelta(days=1)
        rows = (
            db.query(Event.event_type, func.count(Event.id))
            .filter(Event.timestamp >= since.replace(tzinfo=None))
            .group_by(Event.event_type)
            .all()
        )
        summary = {
            "total_last_24h": sum(int(c) for _, c in rows),
            "by_type": {t: int(c) for t, c in rows},
        }
        mongo_repo.upsert_daily_metric_snapshot(today_key, summary)
        return _record_job("aggregate_daily_metrics", summary)
    finally:
        db.close()


JOB_FUNCTIONS = {
    "cleanup_expired_snapshots": job_cleanup_expired_snapshots,
    "check_stale_sensors": job_check_stale_sensors,
    "aggregate_daily_metrics": job_aggregate_daily_metrics,
}


def start_scheduler() -> None:
    if scheduler.running:
        return
    scheduler.add_job(
        job_cleanup_expired_snapshots,
        "interval",
        minutes=30,
        id="cleanup_expired_snapshots",
        replace_existing=True,
    )
    scheduler.add_job(
        job_check_stale_sensors,
        "interval",
        minutes=2,
        id="check_stale_sensors",
        replace_existing=True,
    )
    scheduler.add_job(
        job_aggregate_daily_metrics,
        "interval",
        minutes=15,
        id="aggregate_daily_metrics",
        replace_existing=True,
    )
    scheduler.add_job(
        job_aggregate_daily_metrics,
        CronTrigger(hour=0, minute=5, timezone="UTC"),
        id="daily_midnight_rollup_cron",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("SENTRA APScheduler started with 3 scheduled jobs.")


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
