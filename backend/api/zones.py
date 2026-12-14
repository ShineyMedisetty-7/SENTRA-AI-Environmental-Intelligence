"""RESTful Zone / Room management endpoints demonstrating SQL JOINs and normalization."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.sanitizer import sanitize_plain_text
from core.security import require_roles
from database import db_transaction, get_db
from models.event import Event
from models.room import Room
from models.sensor import Sensor
from models.user import User

router = APIRouter(prefix="/zones", tags=["Zones"])


class ZoneCreate(BaseModel):
    zone_code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=100)
    floor: str = Field(default="Ground", min_length=1, max_length=50)
    capacity: int = Field(default=10, ge=1, le=500)

    @field_validator("zone_code")
    @classmethod
    def upper_code(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("name", "floor")
    @classmethod
    def sanitize_text_fields(cls, value: str) -> str:
        return sanitize_plain_text(value) or ""


class ZoneUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    floor: str | None = Field(default=None, min_length=1, max_length=50)
    capacity: int | None = Field(default=None, ge=1, le=500)


@router.get("/")
def list_zones(db: Session = Depends(get_db)):
    """List zones with sensor counts and event counts computed via SQL LEFT JOIN + GROUP BY."""
    sensor_counts = (
        db.query(Sensor.room_id, func.count(Sensor.sensor_id).label("sensor_count"))
        .group_by(Sensor.room_id)
        .subquery()
    )
    event_counts = (
        db.query(Event.room_id, func.count(Event.id).label("event_count"))
        .group_by(Event.room_id)
        .subquery()
    )

    rows = (
        db.query(
            Room,
            func.coalesce(sensor_counts.c.sensor_count, 0).label("sensor_count"),
            func.coalesce(event_counts.c.event_count, 0).label("event_count"),
        )
        .outerjoin(sensor_counts, Room.room_id == sensor_counts.c.room_id)
        .outerjoin(event_counts, Room.room_id == event_counts.c.room_id)
        .order_by(Room.zone_code.asc())
        .all()
    )

    return {
        "status": "success",
        "zones": [
            {
                "room_id": room.room_id,
                "zone_code": room.zone_code,
                "name": room.name,
                "floor": room.floor,
                "capacity": room.capacity,
                "sensor_count": int(s_count),
                "event_count": int(e_count),
                "created_at": room.created_at.isoformat() if room.created_at else None,
            }
            for room, s_count, e_count in rows
        ],
    }


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_zone(
    payload: ZoneCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "operator")),
):
    existing = db.query(Room).filter(Room.zone_code == payload.zone_code).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Zone '{payload.zone_code}' already exists.",
        )

    with db_transaction(db):
        room = Room(
            zone_code=payload.zone_code,
            name=payload.name.strip(),
            floor=payload.floor.strip(),
            capacity=payload.capacity,
        )
        db.add(room)
        db.flush()

    db.refresh(room)
    return {
        "status": "success",
        "zone": {
            "room_id": room.room_id,
            "zone_code": room.zone_code,
            "name": room.name,
            "floor": room.floor,
            "capacity": room.capacity,
        },
    }


@router.patch("/{zone_code}")
def update_zone(
    zone_code: str,
    payload: ZoneUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "operator")),
):
    room = db.query(Room).filter(Room.zone_code == zone_code.upper()).first()
    if room is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Zone not found."
        )

    with db_transaction(db):
        for k, v in payload.model_dump(exclude_unset=True).items():
            setattr(room, k, v.strip() if isinstance(v, str) else v)

    db.refresh(room)
    return {
        "status": "success",
        "zone": {
            "room_id": room.room_id,
            "zone_code": room.zone_code,
            "name": room.name,
            "floor": room.floor,
            "capacity": room.capacity,
        },
    }


@router.delete("/{zone_code}", status_code=status.HTTP_204_NO_CONTENT)
def delete_zone(
    zone_code: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    room = db.query(Room).filter(Room.zone_code == zone_code.upper()).first()
    if room is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Zone not found."
        )
    if room.sensors:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete zone while active sensors are assigned to it.",
        )
    with db_transaction(db):
        db.delete(room)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
