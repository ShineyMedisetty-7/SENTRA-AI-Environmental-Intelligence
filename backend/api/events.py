"""RESTful Event CRUD, filtering/ordering/grouping, SQL JOINs, and transactions."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.sanitizer import sanitize_plain_text
from core.security import require_roles
from database import db_transaction, get_db
from models.event import Event
from models.room import Room
from models.user import User

router = APIRouter(prefix="/events", tags=["Events"])


class EventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=64)
    location: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    person_id: int | None = Field(default=None, ge=0)
    room_id: int | None = Field(default=None, ge=1)
    severity: Literal["normal", "warning", "critical"] = "normal"
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("event_type")
    @classmethod
    def normalize_event_type(cls, value: str) -> str:
        cleaned = sanitize_plain_text(value) or ""
        if not cleaned:
            raise ValueError("event_type cannot be blank.")
        return cleaned

    @field_validator("location", "description")
    @classmethod
    def clean_optional_text(cls, value: str | None) -> str | None:
        return sanitize_plain_text(value)


class EventUpdate(BaseModel):
    event_type: str | None = Field(default=None, min_length=1, max_length=64)
    location: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    severity: Literal["normal", "warning", "critical"] | None = None
    room_id: int | None = Field(default=None, ge=1)


def serialize_event(event: Event) -> dict:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "location": event.location,
        "description": event.description,
        "person_id": event.person_id,
        "room_id": event.room_id,
        "severity": event.severity or "normal",
        "confidence": event.confidence,
        "snapshot_path": event.snapshot_path,
        "timestamp": event.timestamp,
    }


@router.get("/")
def get_events(
    event_type: str | None = Query(default=None, max_length=64),
    location: str | None = Query(default=None, max_length=120),
    severity: str | None = Query(default=None, max_length=20),
    search: str | None = Query(default=None, max_length=120),
    sort_by: Literal["timestamp", "id", "event_type"] = "timestamp",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    query = db.query(Event)

    if event_type:
        query = query.filter(Event.event_type == event_type.strip())
    if location:
        query = query.filter(Event.location.ilike(f"%{location.strip()}%"))
    if severity:
        query = query.filter(Event.severity == severity.strip().lower())
    if search:
        term = f"%{search.strip()}%"
        query = query.filter(
            (Event.event_type.ilike(term))
            | (Event.location.ilike(term))
            | (Event.description.ilike(term))
        )

    sort_col = {
        "timestamp": Event.timestamp,
        "id": Event.id,
        "event_type": Event.event_type,
    }[sort_by]
    order_expr = sort_col.asc() if order == "asc" else sort_col.desc()

    total = query.count()
    events = query.order_by(order_expr, Event.id.desc()).offset(offset).limit(limit).all()

    return {
        "status": "success",
        "total": total,
        "limit": limit,
        "offset": offset,
        "events": [serialize_event(event) for event in events],
    }


@router.get("/stats")
def get_event_stats(db: Session = Depends(get_db)):
    """Aggregated PostgreSQL GROUP BY + LEFT JOIN statistics across event types and rooms."""
    by_type_rows = (
        db.query(
            Event.event_type,
            func.count(Event.id).label("total"),
            func.max(Event.timestamp).label("latest_at"),
        )
        .group_by(Event.event_type)
        .order_by(func.count(Event.id).desc())
        .all()
    )

    by_room_rows = (
        db.query(
            Room.zone_code,
            Room.name,
            func.count(Event.id).label("event_count"),
        )
        .outerjoin(Event, Event.room_id == Room.room_id)
        .group_by(Room.room_id, Room.zone_code, Room.name)
        .order_by(Room.zone_code.asc())
        .all()
    )

    return {
        "status": "success",
        "by_type": [
            {
                "event_type": row.event_type,
                "count": int(row.total),
                "latest_at": row.latest_at.isoformat() if row.latest_at else None,
            }
            for row in by_type_rows
        ],
        "by_room": [
            {
                "zone_code": row.zone_code,
                "room_name": row.name,
                "event_count": int(row.event_count),
            }
            for row in by_room_rows
        ],
    }


@router.get("/{event_id}")
def get_event(event_id: int, db: Session = Depends(get_db)):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found."
        )
    return {"status": "success", "event": serialize_event(event)}


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_event(event_data: EventCreate, db: Session = Depends(get_db)):
    try:
        room_id = event_data.room_id
        if room_id is not None:
            room = db.query(Room).filter(Room.room_id == room_id).first()
            if room is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Referenced room_id {room_id} does not exist.",
                )

        with db_transaction(db):
            new_event = Event(
                event_type=event_data.event_type,
                location=event_data.location,
                description=event_data.description,
                person_id=event_data.person_id,
                room_id=room_id,
                severity=event_data.severity,
                confidence=event_data.confidence,
            )
            db.add(new_event)
            db.flush()

        db.refresh(new_event)
        return {
            "status": "success",
            "message": "Event created successfully",
            "event": serialize_event(new_event),
        }

    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create event due to a database error.",
        ) from exc


@router.patch("/{event_id}")
def update_event(
    event_id: int,
    payload: EventUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "operator")),
):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found."
        )

    updates = payload.model_dump(exclude_unset=True)
    if "room_id" in updates and updates["room_id"] is not None:
        room = db.query(Room).filter(Room.room_id == updates["room_id"]).first()
        if room is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Room not found."
            )

    with db_transaction(db):
        for key, value in updates.items():
            setattr(event, key, value)

    db.refresh(event)
    return {"status": "success", "event": serialize_event(event)}


@router.delete("/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(
    event_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found."
        )
    with db_transaction(db):
        db.delete(event)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
