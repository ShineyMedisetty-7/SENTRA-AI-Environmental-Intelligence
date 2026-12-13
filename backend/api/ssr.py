"""Server-Side Rendering (SSR) endpoints powered by FastAPI Jinja2Templates."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.config import BACKEND_DIR
from core.redis_client import redis_store
from database import get_db
from models.event import Event
from models.room import Room
from models.sensor import Sensor
from services.mongo_service import mongo_repo

router = APIRouter(prefix="/ssr", tags=["Server-Side Rendering"])

templates = Jinja2Templates(directory=str(BACKEND_DIR / "templates"))


@router.get("/status", response_class=HTMLResponse)
def ssr_status_page(request: Request, db: Session = Depends(get_db)):
    zones = db.query(Room).order_by(Room.zone_code.asc()).all()
    total_events = db.query(func.count(Event.id)).scalar() or 0
    total_sensors = db.query(func.count(Sensor.sensor_id)).filter(Sensor.is_active.is_(True)).scalar() or 0

    return templates.TemplateResponse(
        request=request,
        name="status.html",
        context={
            "title": "System Status",
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "system_status": "OPERATIONAL",
            "total_events": total_events,
            "total_zones": len(zones),
            "total_sensors": total_sensors,
            "redis_backend": redis_store.backend,
            "mongo_backend": mongo_repo.backend,
            "zones": zones,
        },
    )


@router.get("/report", response_class=HTMLResponse)
def ssr_report_page(request: Request, db: Session = Depends(get_db)):
    grouped = (
        db.query(Event.event_type, func.count(Event.id).label("cnt"))
        .group_by(Event.event_type)
        .order_by(func.count(Event.id).desc())
        .all()
    )
    recent = (
        db.query(Event)
        .order_by(Event.timestamp.desc(), Event.id.desc())
        .limit(25)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="report.html",
        context={
            "title": "Activity Report",
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "event_summary": [
                {"event_type": row.event_type, "count": int(row.cnt)}
                for row in grouped
            ],
            "recent_events": recent,
        },
    )
