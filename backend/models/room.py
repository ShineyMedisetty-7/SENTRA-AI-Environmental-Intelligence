"""Normalized Room / Zone ORM model for SENTRA."""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Index, Integer, String
from sqlalchemy.orm import relationship

from database import Base


class Room(Base):
    """Physical or logical monitored zone/room."""

    __tablename__ = "rooms"
    __table_args__ = (
        Index("ix_rooms_zone_code", "zone_code"),
    )

    room_id = Column(Integer, primary_key=True, index=True)
    zone_code = Column(String(32), unique=True, nullable=False)
    name = Column(String(100), nullable=False)
    floor = Column(String(50), nullable=False, default="Ground")
    capacity = Column(Integer, nullable=False, default=10)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    sensors = relationship("Sensor", back_populates="room", lazy="selectin")
    events = relationship("Event", back_populates="room", lazy="selectin")
