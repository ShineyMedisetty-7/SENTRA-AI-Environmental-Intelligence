"""Event ORM model with composite indexes and optional normalized Room FK."""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import relationship

from database import Base


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_type_ts", "event_type", "timestamp"),
        Index("ix_events_room_ts", "room_id", "timestamp"),
    )

    id = Column(Integer, primary_key=True, index=True)

    event_type = Column(String, nullable=False, index=True)
    location = Column(String, nullable=True)
    description = Column(String, nullable=True)

    person_id = Column(Integer, nullable=True, index=True)

    timestamp = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        nullable=True,
        index=True,
    )

    # Identifies the source of imported historical events.
    # New live events will have NULL here.
    legacy_source = Column(String(100), nullable=True)

    # Normalized foreign key to rooms and enriched telemetry fields.
    room_id = Column(Integer, ForeignKey("rooms.room_id"), nullable=True, index=True)
    severity = Column(String(20), nullable=True, default="normal")
    confidence = Column(Float, nullable=True)
    snapshot_path = Column(String(255), nullable=True)

    room = relationship("Room", back_populates="events")
